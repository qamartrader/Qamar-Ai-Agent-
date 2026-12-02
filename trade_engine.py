"""Trade execution, TP/SL tasdeeq, trailing SL, aur post-loss rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import time
from typing import Any, Callable

from journal import Journal
from state import AgentState
from terminal import ControlNotFoundError, TerminalError
from voice import Voice

GOLD_MIN_PRICE = 1000.0
GOLD_MAX_PRICE = 10000.0


def compute_tp_sl(
    side: str,
    entry: float,
    tp_distance: float,
    sl_distance: float,
) -> tuple[float, float]:
    """Entry price par buy/sell ke liye TP aur SL prices nikalta hai."""
    side_clean = side.strip().lower()
    if side_clean == "buy":
        return round(entry + tp_distance, 2), round(entry - sl_distance, 2)
    if side_clean == "sell":
        return round(entry - tp_distance, 2), round(entry + sl_distance, 2)
    raise ValueError(f"Ghalat trade side: {side}")


def profit_pct_of_target(side: str, entry: float, tp: float, price: float) -> float:
    """TP target ke hisaab se maujooda profit percentage (0.0 .. 1.0+) deta hai."""
    target = abs(tp - entry)
    if target == 0:
        return 0.0
    side_clean = side.strip().lower()
    if side_clean == "buy":
        return (price - entry) / target
    if side_clean == "sell":
        return (entry - price) / target
    raise ValueError(f"Ghalat trade side: {side}")


def trailing_lock_price(side: str, entry: float, tp: float, lock_pct: float) -> float:
    """Profit lock karne ke liye naya trailing SL price nikalta hai."""
    target = abs(tp - entry)
    side_clean = side.strip().lower()
    if side_clean == "buy":
        return round(entry + lock_pct * target, 2)
    if side_clean == "sell":
        return round(entry - lock_pct * target, 2)
    raise ValueError(f"Ghalat trade side: {side}")


@dataclass
class Trade:
    side: str
    entry: float
    tp: float
    sl: float
    volume: float
    opened_at: str
    trailing_on: bool = False
    breakeven_on: bool = False
    status: str = "open"
    swift_exit_candles: int = 0
    stagnation_exit_candles: int = 0
    entry_candle_idx: int = 0


class TradeEngine:
    """Exness terminal par ek waqt mein ek Gold trade kholta aur manage karta hai."""

    def __init__(
        self,
        config: dict[str, Any],
        state: AgentState,
        terminal: Any,
        journal: Journal,
        voice: Voice,
        *,
        on_price: Callable[[float], None] | None = None,
        candle_count_fn: Callable[[], int] | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self.terminal = terminal
        self.journal = journal
        self.voice = voice
        self.on_price = on_price
        self.candle_count_fn = candle_count_fn

        trading = config.get("trading", {})
        self.poll_seconds = float(trading.get("poll_seconds", 2))
        self.tp_distance = float(trading.get("tp_distance", 5.0))
        self.sl_distance = float(trading.get("sl_distance", 3.0))
        self.breakeven_trigger_pct = float(trading.get("breakeven_trigger_pct", 0.25))
        self.breakeven_offset = float(trading.get("breakeven_offset", 0.25))
        self.trailing_trigger_pct = float(trading.get("trailing_trigger_pct", 0.50))
        self.trailing_lock_pct = float(trading.get("trailing_lock_pct", 0.30))
        self.tpsl_fidelity = str(trading.get("tpsl_fidelity", "strict")).strip().lower() or "strict"
        self.tp_sl_retry_seconds = 10.0
        self.active_trade: Trade | None = None

    def _fail(
        self,
        status_msg: str,
        voice_msg: str,
        reason: str,
        *,
        event: str = "skip",
        **fields: Any,
    ) -> None:
        self.state.set_status(status_msg)
        self.voice.say(voice_msg)
        self.journal.record(event, reason=reason, **fields)

    def _wait_for_entry(self, side: str, timeout_s: float = 5.0) -> float | None:
        """Positions list se gold range (1000..10000) mein asal entry price dhoondhta hai."""
        deadline = time.monotonic() + timeout_s
        last_positions: list[dict[str, Any]] = []
        while True:
            last_positions = self.terminal.get_open_positions()
            for pos in last_positions:
                for num in pos.get("numbers", []):
                    if GOLD_MIN_PRICE <= float(num) <= GOLD_MAX_PRICE:
                        return float(num)
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)

        if last_positions:
            mid = self.terminal.get_mid_price()
            if mid is not None and GOLD_MIN_PRICE <= mid <= GOLD_MAX_PRICE:
                return float(mid)
        return None

    def open_trade(
        self,
        side: str,
        reason: str = "same-level",
        *,
        tp: float | None = None,
        sl: float | None = None,
        swift_exit_candles: int = 0,
        stagnation_exit_candles: int = 0,
    ) -> Trade | None:
        """4 steps mein trade kholta hai: Volume -> Click -> Entry tasdeeq -> TP/SL."""
        lots = self.state.current_lots()
        try:
            self.terminal.set_volume(lots)
        except (TerminalError, ControlNotFoundError) as exc:
            self._fail(
                f"Volume set failed: {exc}",
                "Failed to set volume, trade cancelled.",
                "volume_failed",
                side=side,
                volume=lots,
            )
            return None

        try:
            self.terminal.click_trade_button(side)
        except (TerminalError, ControlNotFoundError) as exc:
            self._fail(
                f"Trade button click failed: {exc}",
                "Buy or Sell button not found, trade skipped.",
                "click_failed",
                side=side,
                volume=lots,
            )
            return None

        entry = self._wait_for_entry(side, timeout_s=5.0)
        if entry is None:
            self._fail(
                "Entry price not confirmed - skipped without double click.",
                "Trade entry was not confirmed. Stopping to prevent duplicate orders.",
                "entry_unconfirmed",
                side=side,
                volume=lots,
            )
            return None

        if tp is not None and sl is not None:
            target_tp, target_sl = round(float(tp), 2), round(float(sl), 2)
        else:
            target_tp, target_sl = compute_tp_sl(side, entry, self.tp_distance, self.sl_distance)

        try:
            side_clean = side.strip().lower()
            if side_clean == "buy" and (target_tp <= entry or target_sl >= entry):
                raise TerminalError(
                    f"Slippage moved entry ({entry:.2f}) past TP/SL: TP={target_tp:.2f}, SL={target_sl:.2f}"
                )
            if side_clean == "sell" and (target_tp >= entry or target_sl <= entry):
                raise TerminalError(
                    f"Slippage moved entry ({entry:.2f}) past TP/SL: TP={target_tp:.2f}, SL={target_sl:.2f}"
                )
            self.terminal.set_tp_sl(target_tp, target_sl)
        except (TerminalError, ControlNotFoundError):
            self.voice.say("Danger! TP and SL failed to attach. Attempting to close trade.")
            self.journal.record(
                "error",
                reason="tp_sl_failed",
                side=side,
                entry=entry,
                tp=target_tp,
                sl=target_sl,
                volume=lots,
            )
            self.terminal.screenshot("error_tp_sl_failed.png")
            if self.terminal.close_first_position():
                self.journal.record(
                    "close",
                    result="closed-unprotected",
                    side=side,
                    entry=entry,
                    volume=lots,
                )
                self.state.set_status("Trade closed because TP/SL failed to attach.")
                return None

            self.state.set_status("DANGER: Trade is open without TP/SL!", is_alert=True)
            self.voice.say("Danger! Trade is open without TP and SL. Please close it manually.")
            self.state.set_trade_info(f"DANGER {side.upper()} {lots:.2f} @ {entry:.2f} (No TP/SL)")
            t_unprot = Trade(
                side=side,
                entry=entry,
                tp=target_tp,
                sl=target_sl,
                volume=lots,
                opened_at=datetime.now().isoformat(timespec="seconds"),
                trailing_on=False,
                status="unprotected",
            )
            self.active_trade = t_unprot
            return t_unprot

        entry_c_idx = self.candle_count_fn() if self.candle_count_fn is not None else 0
        trade = Trade(
            side=side,
            entry=entry,
            tp=target_tp,
            sl=target_sl,
            volume=lots,
            opened_at=datetime.now().isoformat(timespec="seconds"),
            trailing_on=False,
            status="open",
            swift_exit_candles=int(swift_exit_candles),
            stagnation_exit_candles=int(stagnation_exit_candles),
            entry_candle_idx=entry_c_idx,
        )
        self.active_trade = trade
        self.voice.say(f"{side} trade opened, {lots:.2f} lot. TP and SL attached.")
        self.journal.record(
            "open",
            side=side,
            entry=entry,
            tp=target_tp,
            sl=target_sl,
            volume=lots,
            reason=reason,
        )
        self.state.set_status(f"Trade open: {side.upper()} {lots:.2f} @ {entry:.2f}")
        self.state.set_trade_info(
            f"{side.upper()} {lots:.2f} | Entry {entry:.2f} | TP {target_tp:.2f} | SL {target_sl:.2f}"
        )
        return trade

    def _sleep_interruptible(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while not self.state.stop_requested and time.monotonic() < end:
            time.sleep(min(0.5, max(0.0, end - time.monotonic())))

    def _close(self, trade: Trade, status: str, reason: str, price: float | None = None) -> str:
        trade.status = status
        if self.active_trade is trade:
            self.active_trade = None
        self.journal.record(
            "close",
            result=status,
            reason=reason,
            side=trade.side,
            entry=trade.entry,
            tp=trade.tp,
            sl=trade.sl,
            volume=trade.volume,
            close_price=price,
        )
        self.state.set_trade_info("No open trade")
        if status == "closed-tp":
            self.voice.say("Trade closed in profit. Take Profit hit.")
        elif status == "closed-sl":
            self.voice.say("Trade closed in loss. Stop Loss hit.")
        elif status == "closed-stagnation":
            self.voice.say("Trade closed early by immediate profitability rule.")
        else:
            self.voice.say(f"Trade closed: {reason}")
        return status

    def _try_trailing(self, trade: Trade, price: float, fail_state: dict[str, Any]) -> None:
        pct = profit_pct_of_target(trade.side, trade.entry, trade.tp, price)
        now_mono = time.monotonic()

        # 50%+ TP -> Trailing Profit Lock (always prioritized over breakeven)
        if pct >= self.trailing_trigger_pct:
            lock_price = trailing_lock_price(trade.side, trade.entry, trade.tp, self.trailing_lock_pct)
            improves = (lock_price > trade.sl) if trade.side == "buy" else (lock_price < trade.sl)
            if not improves:
                return
            if fail_state["count"] >= 3 and (now_mono - fail_state["last_fail"]) < 30.0:
                return
            try:
                self.terminal.modify_position_sl(lock_price)
                old_sl = trade.sl
                trade.sl = lock_price
                first_time = not trade.trailing_on
                trade.trailing_on = True
                trade.breakeven_on = True
                fail_state["count"] = 0
                self.state.set_trade_info(
                    f"{trade.side.upper()} {trade.volume:.2f} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f} (Trail)"
                )
                self.journal.record(
                    "trail",
                    side=trade.side,
                    old_sl=old_sl,
                    new_sl=lock_price,
                    price=price,
                )
                if first_time:
                    self.voice.say("Trailing activated. Thirty percent profit locked.")
            except (TerminalError, ControlNotFoundError) as exc:
                fail_state["count"] += 1
                fail_state["last_fail"] = now_mono
                print(f"[Trailing warning] Could not move SL (keeping {trade.sl}): {exc}")
                if fail_state["count"] == 1:
                    self.voice.say("Trailing SL update failed, keeping previous stop loss.")
            return

        # Strict TP/SL fidelity: only the pre-approved 50-60% trailing rule moves SL automatically;
        # premature 25% breakeven pulls are skipped so attached SL is not moved closer unexpectedly.
        if self.tpsl_fidelity == "strict":
            return

        # 25%..49% TP -> Cost-to-Cost Breakeven SL protection
        if (
            not trade.breakeven_on
            and not trade.trailing_on
            and self.breakeven_trigger_pct > 0
            and pct >= self.breakeven_trigger_pct
        ):
            be_price = round(
                trade.entry + self.breakeven_offset if trade.side == "buy" else trade.entry - self.breakeven_offset,
                2,
            )
            improves = (be_price > trade.sl) if trade.side == "buy" else (be_price < trade.sl)
            if not improves:
                return
            if fail_state["count"] >= 3 and (now_mono - fail_state["last_fail"]) < 30.0:
                return
            try:
                self.terminal.modify_position_sl(be_price)
                old_sl = trade.sl
                trade.sl = be_price
                trade.breakeven_on = True
                fail_state["count"] = 0
                self.state.set_trade_info(
                    f"{trade.side.upper()} {trade.volume:.2f} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f} (BE)"
                )
                self.journal.record(
                    "breakeven",
                    side=trade.side,
                    old_sl=old_sl,
                    new_sl=be_price,
                    price=price,
                )
                self.voice.say("Cost-to-cost breakeven protection active.")
            except (TerminalError, ControlNotFoundError) as exc:
                fail_state["count"] += 1
                fail_state["last_fail"] = now_mono
                print(f"[Breakeven warning] Could not move SL (keeping {trade.sl}): {exc}")

    def _classify_live_close(self, trade: Trade, last_price: float | None) -> tuple[str, str]:
        if last_price is None:
            return "closed-manual", "Trade closed on Exness"
        if trade.side == "buy":
            if last_price >= trade.tp - 0.50 or (trade.trailing_on and last_price >= trade.sl and last_price > trade.entry):
                return "closed-tp", "Closed in profit / TP hit"
            if last_price <= trade.sl + 0.50 or last_price < trade.entry:
                return "closed-sl", "Closed in loss / SL hit"
            return "closed-tp", "Closed in profit"
        if last_price <= trade.tp + 0.50 or (trade.trailing_on and last_price <= trade.sl and last_price < trade.entry):
            return "closed-tp", "Closed in profit / TP hit"
        if last_price >= trade.sl - 0.50 or last_price > trade.entry:
            return "closed-sl", "Closed in loss / SL hit"
        return "closed-tp", "Closed in profit"

    def _check_swift_candle_exit(self, trade: Trade, price: float | None) -> str | None:
        if self.tpsl_fidelity == "strict":
            return None
        if self.candle_count_fn is None or price is None:
            return None
        elapsed = self.candle_count_fn() - trade.entry_candle_idx
        profit = (price - trade.entry) if trade.side == "buy" else (trade.entry - price)
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))

        if trade.swift_exit_candles > 0 and elapsed >= trade.swift_exit_candles and profit >= 0.50:
            if live_mode and not self.terminal.close_first_position():
                return None
            return self._close(
                trade,
                "closed-tp",
                f"Swift {trade.swift_exit_candles}-candle profit exit",
                price,
            )

        if (
            trade.stagnation_exit_candles > 0
            and not trade.trailing_on
            and elapsed >= trade.stagnation_exit_candles
            and profit <= 0.0
        ):
            if live_mode and not self.terminal.close_first_position():
                return None
            return self._close(
                trade,
                "closed-stagnation",
                f"Immediate profitability exit after {trade.stagnation_exit_candles} candles ({profit:+.2f})",
                price,
            )

        return None

    def monitor_trade(self, trade: Trade) -> str:
        """Monitors open trade until closed: trailing SL, swift 2-3 candle exit, TP/SL hit, or kill switch."""
        trail_fail_state: dict[str, Any] = {"count": 0, "last_fail": 0.0}
        last_tp_sl_retry = 0.0
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
        last_price: float | None = None

        while not self.state.stop_requested:
            if trade.status == "unprotected":
                if not self.terminal.get_open_positions():
                    return self._close(trade, "closed-manual", "Unprotected trade closed", last_price)
                now_mono = time.monotonic()
                if now_mono - last_tp_sl_retry >= self.tp_sl_retry_seconds:
                    last_tp_sl_retry = now_mono
                    try:
                        self.terminal.set_tp_sl(trade.tp, trade.sl)
                        trade.status = "open"
                        self.state.set_status(
                            f"TP/SL attached: {trade.side.upper()} @ {trade.entry:.2f}",
                            is_alert=False,
                        )
                        self.state.set_trade_info(
                            f"{trade.side.upper()} {trade.volume:.2f} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f}"
                        )
                        self.voice.say("TP and SL attached.")
                    except (TerminalError, ControlNotFoundError):
                        pass
                self._sleep_interruptible(self.poll_seconds)
                continue

            price = self.terminal.get_mid_price()
            if price is not None:
                last_price = price
                if self.on_price is not None:
                    try:
                        self.on_price(price)
                    except Exception:
                        pass

            if live_mode:
                if not self.terminal.get_open_positions():
                    status, reason = self._classify_live_close(trade, last_price)
                    return self._close(trade, status, reason, last_price)
                swift_res = self._check_swift_candle_exit(trade, price)
                if swift_res is not None:
                    return swift_res
                if price is not None:
                    self._try_trailing(trade, price, trail_fail_state)
                self._sleep_interruptible(self.poll_seconds)
                continue

            if price is None:
                self._sleep_interruptible(self.poll_seconds)
                continue

            swift_res = self._check_swift_candle_exit(trade, price)
            if swift_res is not None:
                return swift_res

            if trade.side == "buy":
                if price >= trade.tp:
                    return self._close(trade, "closed-tp", "TP hit", price)
                if price <= trade.sl:
                    return self._close(trade, "closed-sl", "SL hit", price)
            else:
                if price <= trade.tp:
                    return self._close(trade, "closed-tp", "TP hit", price)
                if price >= trade.sl:
                    return self._close(trade, "closed-sl", "SL hit", price)

            self._try_trailing(trade, price, trail_fail_state)
            self._sleep_interruptible(self.poll_seconds)

        return "stopped / kill switch"

    def on_trade_closed(self, result: str) -> str:
        """Loss ke baad config ke post_loss_action ke mutabiq faisla karta hai."""
        res_lower = (result or "").lower()
        if "sl" not in res_lower and "loss" not in res_lower and "stagnation" not in res_lower:
            return "continue"

        action = str(self.config.get("risk", {}).get("post_loss_action", "none")).strip().lower()
        self.journal.record("post_loss", result=result, action=action)
        if action == "none":
            self.voice.say("Trade closed in loss. Next trade will run normally.")
            return "continue"

        print(
            f"[Post-loss] Action '{action}' is not implemented yet - waiting for user rule, "
            "no martingale or recovery trick will run automatically."
        )
        return "continue"

    def apply_confirmed_tp_change(self, trade: Trade, new_tp: float, *, user_confirmed: bool = False) -> bool:
        """Modifies open trade TP ONLY after explicit user confirmation."""
        if not user_confirmed:
            return False
        new_tp_r = round(float(new_tp), 2)
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
        if live_mode and hasattr(self.terminal, "modify_position_tp"):
            self.terminal.modify_position_tp(new_tp_r)
        old_tp = trade.tp
        trade.tp = new_tp_r
        self.state.set_trade_info(
            f"{trade.side.upper()} {trade.volume:.2f} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f}"
        )
        self.journal.record("user_tp_modified", side=trade.side, old_tp=old_tp, new_tp=new_tp_r)
        return True

    def apply_confirmed_sl_change(self, trade: Trade, new_sl: float, *, user_confirmed: bool = False) -> bool:
        """Modifies open trade SL ONLY after explicit user confirmation."""
        if not user_confirmed:
            return False
        new_sl_r = round(float(new_sl), 2)
        self.terminal.modify_position_sl(new_sl_r)
        old_sl = trade.sl
        trade.sl = new_sl_r
        self.state.set_trade_info(
            f"{trade.side.upper()} {trade.volume:.2f} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f}"
        )
        self.journal.record("user_sl_modified", side=trade.side, old_sl=old_sl, new_sl=new_sl_r)
        return True

    def apply_confirmed_close(self, trade: Trade, *, user_confirmed: bool = False, price: float | None = None) -> bool:
        """Closes open trade ONLY after explicit user confirmation."""
        if not user_confirmed:
            return False
        if not self.terminal.close_first_position():
            return False
        self._close(trade, "closed-user", "Closed on user confirmation", price)
        return True

    def balance_below_point(self) -> bool:
        """Checks whether balance is at or below configured balance_point."""
        bp = self.config.get("risk", {}).get("balance_point")
        if bp is None:
            return False
        bal = self.terminal.get_balance()
        if bal is None:
            print("[Balance check] Could not read balance - skipping check.")
            return False
        return float(bal) <= float(bp)
