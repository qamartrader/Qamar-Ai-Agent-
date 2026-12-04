"""Trade execution, TP/SL tasdeeq, trailing SL, aur post-loss rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import threading
import time
from typing import Any, Callable

from journal import Journal
from state import AgentState, format_lot
from terminal import ControlNotFoundError, ExnessTerminal, TerminalError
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
    learning_id: str = ""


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
        risk_gate: Any = None,
        learning_journal: Any = None,
        news_status_fn: Callable[[], str] | None = None,
        spread_fn: Callable[[], float | None] | None = None,
        ai_confidence_fn: Callable[[], int | None] | None = None,
        on_idle_pump: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self.terminal = terminal
        self.journal = journal
        self.voice = voice
        self.on_price = on_price
        self.candle_count_fn = candle_count_fn
        self.risk_gate = risk_gate
        self.learning_journal = learning_journal
        self.news_status_fn = news_status_fn
        self.spread_fn = spread_fn
        self.ai_confidence_fn = ai_confidence_fn
        self.on_idle_pump = on_idle_pump

        trading = config.get("trading", {})
        self.poll_seconds = float(trading.get("poll_seconds", 2))
        self.tp_distance = float(trading.get("tp_distance", 5.0))
        self.sl_distance = float(trading.get("sl_distance", 3.0))
        self.breakeven_trigger_pct = float(trading.get("breakeven_trigger_pct", 0.50))
        self.breakeven_offset = float(trading.get("breakeven_offset", 0.0))
        self.trailing_trigger_pct = float(trading.get("trailing_trigger_pct", 0.50))
        self.trailing_lock_pct = float(trading.get("trailing_lock_pct", 0.30))
        self.tpsl_fidelity = str(trading.get("tpsl_fidelity", "strict")).strip().lower() or "strict"
        self.entry_confirm_timeout_s = float(trading.get("entry_confirm_timeout_seconds", 10.0))
        self.tp_sl_retry_seconds = 10.0
        self.reconcile_interval_seconds = float(trading.get("reconcile_interval_seconds", 60.0))
        self.tpsl_retry_pause_s = float(trading.get("tpsl_retry_pause_seconds", 0.3))
        self.duplicate_cooldown_s = float(trading.get("duplicate_cooldown_seconds", 12.0))
        self._order_lock = threading.Lock()
        self._last_click_mono = 0.0
        self._last_click_sig: tuple[str, float | None, float | None] | None = None
        self._last_entry_positions: list[dict[str, Any]] = []
        self._entry_baseline_count: int = 0
        self.broker_unverified_halt: bool = False
        self.active_trade: Trade | None = None
        self.manual_trades: list[dict[str, Any]] = []
        self._last_known_balance: float | None = None
        self._tele_lock = threading.Lock()
        self._exec_failures_count: int = 0
        self._last_exec_error: str = ""
        self._last_exec_error_at: str = ""
        self._duplicate_attempts: int = 0
        self._last_slippage: float | None = None
        self._last_tp_sl_missing: bool = False
        self._tp_sl_missing_count: int = 0

    def _fail(
        self,
        status_msg: str,
        voice_msg: str,
        reason: str,
        *,
        event: str = "skip",
        **fields: Any,
    ) -> None:
        with self._tele_lock:
            if reason in ("volume_failed", "click_failed", "entry_unconfirmed", "tp_sl_failed"):
                self._exec_failures_count += 1
                self._last_exec_error = f"{reason}: {status_msg}"
                self._last_exec_error_at = datetime.now().isoformat(timespec="seconds")
            elif reason in ("duplicate_active_trade", "duplicate_open_position", "duplicate_signal_cooldown"):
                self._duplicate_attempts += 1
        self.state.set_status(status_msg)
        self.voice.say(voice_msg)
        self.journal.record(event, reason=reason, **fields)

    def trade_telemetry_snapshot(self) -> dict[str, Any]:
        """Thread-safe execution & reconciliation telemetry for TradeHealthMonitor."""
        with self._tele_lock:
            return {
                "exec_failures_count": self._exec_failures_count,
                "last_exec_error": self._last_exec_error,
                "last_exec_error_at": self._last_exec_error_at,
                "duplicate_attempts": self._duplicate_attempts,
                "last_slippage": self._last_slippage,
                "tp_sl_missing_count": self._tp_sl_missing_count,
                "broker_unverified_halt": self.broker_unverified_halt,
            }

    def _wait_for_entry(self, side: str, timeout_s: float = 10.0) -> float | None:
        """Positions list se gold range (1000..10000) mein asal entry price dhoondhta hai."""
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
        baseline = int(getattr(self, "_entry_baseline_count", 0) or 0)
        deadline = time.monotonic() + float(timeout_s)
        last_positions: list[dict[str, Any]] = []
        while True:
            last_positions = list(self.terminal.get_open_positions() or [])
            self._last_entry_positions = list(last_positions)
            count_ok = (len(last_positions) > baseline) if live_mode else bool(last_positions)
            if count_ok:
                candidates = last_positions[baseline:] if (live_mode and len(last_positions) > baseline) else last_positions
                for pos in candidates or last_positions:
                    op = pos.get("open_price")
                    if op is not None and GOLD_MIN_PRICE <= float(op) <= GOLD_MAX_PRICE:
                        return float(op)
                    for num in pos.get("numbers", []):
                        if GOLD_MIN_PRICE <= float(num) <= GOLD_MAX_PRICE:
                            return float(num)
            if time.monotonic() >= deadline:
                break
            time.sleep(min(0.5, max(0.01, deadline - time.monotonic())))

        if last_positions and (not live_mode or len(last_positions) > baseline):
            mid = self.terminal.get_mid_price()
            if mid is not None and GOLD_MIN_PRICE <= mid <= GOLD_MAX_PRICE:
                return float(mid)
        return None

    def _verify_broker_tpsl_attached(self) -> bool:
        """Confirms TP and SL exist on Exness row (fail-closed when live metadata missing)."""
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
        positions = list(self.terminal.get_open_positions() or [])
        if not positions:
            positions = list(self._last_entry_positions)
        has_meta = any(
            ("tp_price" in p or "sl_price" in p or "has_tp" in p or "has_sl" in p)
            for p in positions
        )
        if not live_mode and not has_meta:
            return True
        if live_mode and not positions:
            return False
        for pos in positions:
            tp_ok = bool(pos.get("has_tp")) if "has_tp" in pos else (pos.get("tp_price") is not None)
            sl_ok = bool(pos.get("has_sl")) if "has_sl" in pos else (pos.get("sl_price") is not None)
            if tp_ok and sl_ok:
                return True
        return False

    def _verify_broker_sl(
        self,
        expected_sl: float,
        tolerance: float = 0.25,
        *,
        current_positions: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Verifies broker row shows expected SL price (fail-closed when metadata present or live Exness)."""
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
        has_cur_meta = any(("sl_price" in p or "has_sl" in p) for p in (current_positions or []))
        if current_positions is not None and not has_cur_meta and not isinstance(self.terminal, ExnessTerminal):
            return True
        positions = list(self.terminal.get_open_positions() or [])
        saw_sl_field = False
        for pos in positions:
            sl_val = pos.get("sl_price")
            if sl_val is not None:
                saw_sl_field = True
                try:
                    if abs(float(sl_val) - float(expected_sl)) <= tolerance:
                        return True
                except (TypeError, ValueError):
                    pass
        if live_mode or saw_sl_field or has_cur_meta:
            return False
        return True

    def _verify_broker_tp(
        self,
        expected_tp: float,
        tolerance: float = 0.25,
        *,
        current_positions: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Verifies broker row shows expected TP price (fail-closed when metadata present or live Exness)."""
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
        has_cur_meta = any(("tp_price" in p or "has_tp" in p) for p in (current_positions or []))
        if current_positions is not None and not has_cur_meta and not isinstance(self.terminal, ExnessTerminal):
            return True
        positions = list(self.terminal.get_open_positions() or [])
        saw_tp_field = False
        for pos in positions:
            tp_val = pos.get("tp_price")
            if tp_val is not None:
                saw_tp_field = True
                try:
                    if abs(float(tp_val) - float(expected_tp)) <= tolerance:
                        return True
                except (TypeError, ValueError):
                    pass
        if live_mode or saw_tp_field or has_cur_meta:
            return False
        return True

    def _sync_risk_state_to_panel(self) -> None:
        if self.risk_gate is None:
            return
        try:
            snap = self.risk_gate.status_snapshot(rr_ratio=self.state.rr_ratio)
            self.state.set_risk_status(
                locked=bool(snap["locked"]),
                reason=str(snap["lock_reason"]),
                summary=str(snap["summary"]),
            )
        except Exception:
            pass

    def _fetch_positions_status(self) -> tuple[bool, list[dict[str, Any]], str | None]:
        st_fn = getattr(self.terminal, "get_open_positions_status", None)
        if callable(st_fn):
            st = st_fn()
            return bool(st.get("readable", True)), list(st.get("positions") or []), st.get("error")
        pos = self.terminal.get_open_positions()
        readable = bool(getattr(self.terminal, "last_positions_readable", True))
        err = getattr(self.terminal, "last_positions_error", None)
        return readable, list(pos or []), err

    def _verify_opened_trade_in_panel(
        self, trade: Trade, observed_positions: list[dict[str, Any]]
    ) -> bool | None:
        """Verifies side, lot size, and entry price of an opened trade against Exness panel row."""
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
        readable = bool(getattr(self.terminal, "last_positions_readable", True))
        if not readable:
            err = str(getattr(self.terminal, "last_positions_error", None) or "panel unreadable")
            if live_mode:
                self.broker_unverified_halt = True
            self.journal.record("reconcile_unknown", side=trade.side, entry=trade.entry, detail=err)
            if self.learning_journal is not None and trade.learning_id:
                self.learning_journal.mark_verification(
                    trade.learning_id, verified=None, note=f"unknown: {err}", status="unknown"
                )
            self.state.set_status("Exness panel unreadable - verification UNKNOWN", is_alert=True)
            return None

        if not observed_positions:
            if live_mode:
                self.broker_unverified_halt = True
            note = "MISMATCH: opened order not visible in Exness positions panel"
            self.journal.record("reconcile_mismatch", side=trade.side, entry=trade.entry, volume=trade.volume, detail=note)
            if self.learning_journal is not None and trade.learning_id:
                self.learning_journal.mark_verification(trade.learning_id, verified=False, note=note, status="mismatch")
            self.state.set_status(note, is_alert=True)
            self.voice.say("Warning! Opened trade does not match Exness panel.")
            return False

        matched = False
        mismatch_reasons: list[str] = []
        vol_tol = 0.002 if trade.volume < 0.01 else 0.005
        for pos in observed_positions:
            side_val = str(pos.get("side") or "").strip().lower()
            vol_val = pos.get("volume")
            entry_val: float | None = pos.get("open_price")
            if entry_val is None:
                for num in pos.get("numbers", []):
                    try:
                        nf = float(num)
                        if GOLD_MIN_PRICE <= nf <= GOLD_MAX_PRICE:
                            entry_val = nf
                            break
                    except (TypeError, ValueError):
                        pass
            if live_mode:
                side_ok = bool(side_val) and (side_val == trade.side.lower())
                vol_ok = (vol_val is not None) and (abs(float(vol_val) - trade.volume) <= vol_tol)
                entry_ok = (entry_val is not None) and (abs(float(entry_val) - trade.entry) <= 2.50)
            else:
                side_ok = (not side_val) or (side_val == trade.side.lower())
                vol_ok = (vol_val is None) or (abs(float(vol_val) - trade.volume) <= vol_tol)
                entry_ok = (entry_val is None) or (abs(float(entry_val) - trade.entry) <= 2.50)
            if side_ok and vol_ok and entry_ok:
                matched = True
                break
            mismatch_reasons.append(f"side={side_val or '?'} vol={vol_val} entry={entry_val}")

        if matched:
            self.broker_unverified_halt = False
            if self.learning_journal is not None and trade.learning_id:
                self.learning_journal.mark_verification(
                    trade.learning_id, verified=True, note="verified_in_terminal", status="open"
                )
            return True

        if live_mode:
            self.broker_unverified_halt = True
        note = f"MISMATCH vs Exness panel ({'; '.join(mismatch_reasons)})"
        self.journal.record(
            "reconcile_mismatch",
            side=trade.side,
            entry=trade.entry,
            volume=trade.volume,
            detail=note,
            verified_in_terminal=False,
        )
        if self.learning_journal is not None and trade.learning_id:
            self.learning_journal.mark_verification(trade.learning_id, verified=False, note=note, status="mismatch")
        self.state.set_status("MISMATCH: Opened trade differs from Exness panel!", is_alert=True)
        self.voice.say("Alert! Opened trade does not match Exness positions panel.")
        return False

    def open_trade(
        self,
        side: str,
        reason: str = "same-level",
        *,
        tp: float | None = None,
        sl: float | None = None,
        swift_exit_candles: int = 0,
        stagnation_exit_candles: int = 0,
        known_positions: list[dict[str, Any]] | None = None,
        ai_confidence: int | None = None,
        news_status: str | None = None,
        spread_at_entry: float | None = None,
        expected_price: float | None = None,
    ) -> Trade | None:
        """4 steps mein trade kholta hai: Guards -> Volume -> Click -> Entry tasdeeq -> TP/SL."""
        with self._order_lock:
            live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
            if self.broker_unverified_halt:
                self._fail(
                    "Broker verification alert active - press Reset to resume.",
                    "Broker verification failed earlier. Trading paused until Reset.",
                    "broker_unverified",
                    side=side,
                )
                return None
            if self.active_trade is not None:
                self.journal.record("skip", reason="duplicate_active_trade", side=side)
                return None

            if known_positions is not None:
                live_positions = list(known_positions)
            else:
                live_positions = self.terminal.get_open_positions() if live_mode else []
            if live_mode and live_positions:
                with self._tele_lock:
                    self._duplicate_attempts += 1
                self.state.set_status("Duplicate prevented: position already open on Exness.")
                self.journal.record("skip", reason="duplicate_open_position", side=side, open_count=len(live_positions))
                return None

            sig = (
                side.strip().lower(),
                round(float(tp), 2) if tp is not None else None,
                round(float(sl), 2) if sl is not None else None,
            )
            now_mono = time.monotonic()
            if self._last_click_sig == sig and (now_mono - self._last_click_mono) < self.duplicate_cooldown_s:
                with self._tele_lock:
                    self._duplicate_attempts += 1
                self.journal.record("skip", reason="duplicate_signal_cooldown", side=side)
                return None

            lots = self.state.current_lots()
            if self.risk_gate is not None:
                bal = self.terminal.get_balance()
                eq = self.terminal.get_equity() if hasattr(self.terminal, "get_equity") else None
                verdict = self.risk_gate.evaluate_entry(
                    lots,
                    live_positions,
                    balance=bal,
                    equity=eq,
                    active_trade=self.active_trade,
                )
                self._sync_risk_state_to_panel()
                if not verdict.allowed:
                    self._fail(
                        verdict.message,
                        "Trade blocked by risk safety gate.",
                        verdict.reason_code,
                        side=side,
                        volume=lots,
                    )
                    if self.risk_gate.is_locked or verdict.reason_code in ("balance_unknown", "daily_loss_unset"):
                        self.state.set_status(verdict.message, is_alert=True)
                    return None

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

            self._entry_baseline_count = len(live_positions)
            self._last_click_sig = sig
            self._last_click_mono = time.monotonic()
            try:
                self.terminal.click_trade_button(side)
            except (TerminalError, ControlNotFoundError) as exc:
                self._last_click_sig = None
                self._fail(
                    f"Trade button click failed: {exc}",
                    "Buy or Sell button not found, trade skipped.",
                    "click_failed",
                    side=side,
                    volume=lots,
                )
                return None

            entry = self._wait_for_entry(side, timeout_s=self.entry_confirm_timeout_s)
            if entry is None:
                try:
                    self.terminal.screenshot("error_entry_unconfirmed.png")
                except Exception:
                    pass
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

                last_exc: Exception | None = None
                attached = False
                for attempt in range(2):
                    try:
                        self.terminal.set_tp_sl(target_tp, target_sl)
                        if self._verify_broker_tpsl_attached():
                            attached = True
                            break
                        last_exc = TerminalError("Broker row did not confirm TP and SL")
                    except (TerminalError, ControlNotFoundError) as exc:
                        last_exc = exc
                    if attempt == 0 and self.tpsl_retry_pause_s > 0:
                        time.sleep(self.tpsl_retry_pause_s)
                if not attached:
                    raise last_exc or TerminalError("TP/SL attachment could not be verified")
            except (TerminalError, ControlNotFoundError):
                self.state.set_status("DANGER: TP/SL failed to attach - emergency closing!", is_alert=True)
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
                    self._last_click_sig = None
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
                with self._tele_lock:
                    self._exec_failures_count += 1
                    self._tp_sl_missing_count += 1
                    self._last_exec_error = "tp_sl_failed: Trade open without TP/SL"
                    self._last_exec_error_at = datetime.now().isoformat(timespec="seconds")
                self.voice.say("Danger! Trade is open without TP and SL. Please close it manually.")
                self.state.set_trade_info(f"DANGER {side.upper()} {format_lot(lots)} @ {entry:.2f} (No TP/SL)")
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
            learn_id = ""
            if self.learning_journal is not None:
                eff_conf = ai_confidence if ai_confidence is not None else (
                    self.ai_confidence_fn() if callable(self.ai_confidence_fn) else None
                )
                eff_news = news_status if news_status is not None else (
                    self.news_status_fn() if callable(self.news_status_fn) else "clear"
                )
                eff_spread = spread_at_entry if spread_at_entry is not None else (
                    self.spread_fn() if callable(self.spread_fn) else None
                )
                rec = self.learning_journal.record_open(
                    symbol=str(self.config.get("terminal", {}).get("symbol", "XAU/USD")),
                    side=side,
                    lot_size=lots,
                    entry_price=entry,
                    tp=target_tp,
                    sl=target_sl,
                    signal_reason=reason,
                    ai_confidence=eff_conf,
                    news_status=eff_news,
                    spread_at_entry=eff_spread,
                )
                learn_id = str(rec.get("trade_id", ""))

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
                learning_id=learn_id,
            )
            self.active_trade = trade
            with self._tele_lock:
                if expected_price is not None:
                    self._last_slippage = round(abs(float(entry) - float(expected_price)), 3)
                elif spread_at_entry is not None:
                    self._last_slippage = round(float(spread_at_entry), 3)
            verified = self._verify_opened_trade_in_panel(trade, self._last_entry_positions)
            if self.risk_gate is not None:
                self._sync_risk_state_to_panel()
            lot_str = format_lot(lots)
            self.voice.say(f"{side} trade opened, {lot_str} lot. TP and SL attached.")
            self.journal.record(
                "open",
                side=side,
                entry=entry,
                tp=target_tp,
                sl=target_sl,
                volume=lots,
                reason=reason,
                learning_id=learn_id or None,
                verified_in_terminal=verified,
            )
            if not self.state.is_alert:
                self.state.set_status(f"Trade open: {side.upper()} {lot_str} @ {entry:.2f}")
            self.state.set_trade_info(self._format_positions_banner())
            return trade

    def _sleep_interruptible(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while not self.state.stop_requested and time.monotonic() < end:
            if self.on_idle_pump is not None:
                try:
                    self.on_idle_pump()
                except Exception:
                    pass
            step = 0.1 if self.on_idle_pump is not None else 0.5
            time.sleep(min(step, max(0.0, end - time.monotonic())))

    def _close(self, trade: Trade, status: str, reason: str, price: float | None = None) -> str:
        trade.status = status
        if self.active_trade is trade:
            self.active_trade = None
        self._last_click_sig = None

        pnl_usd: float | None = None
        if price is not None and trade.entry > 0:
            pts = (float(price) - trade.entry) if trade.side.lower() == "buy" else (trade.entry - float(price))
            comm = float(getattr(self.risk_gate, "commission_per_lot", 0.0) or 0.0) * float(trade.volume)
            pnl_usd = round(pts * float(trade.volume) * 100.0 - comm, 2)

        if self.risk_gate is not None:
            bal = self.terminal.get_balance()
            eq = self.terminal.get_equity() if hasattr(self.terminal, "get_equity") else None
            is_be_close = bool(
                trade.breakeven_on
                and price is not None
                and abs(float(price) - trade.entry) <= 0.35
                and status != "closed-tp"
            )
            self.risk_gate.record_closed_trade(
                side=trade.side,
                entry=trade.entry,
                close_price=price,
                volume=trade.volume,
                result=status,
                explicit_pnl_usd=pnl_usd,
                balance=bal,
                equity=eq,
                at_breakeven=is_be_close,
            )
            self._sync_risk_state_to_panel()

        if self.learning_journal is not None and trade.learning_id:
            if status == "closed-unknown":
                self.learning_journal.record_close(
                    trade.learning_id,
                    exit_price=None,
                    pnl_usd=None,
                    outcome="unknown",
                    close_reason=reason,
                    status="unknown",
                )
            else:
                if status == "closed-tp" or (pnl_usd is not None and pnl_usd > 1e-6):
                    outcome = "win"
                elif status in ("closed-sl", "closed-stagnation") or (pnl_usd is not None and pnl_usd < -1e-6):
                    outcome = "loss"
                else:
                    outcome = "breakeven" if pnl_usd == 0 else "closed"
                self.learning_journal.record_close(
                    trade.learning_id,
                    exit_price=price,
                    pnl_usd=pnl_usd,
                    outcome=outcome,
                    close_reason=reason,
                    status="closed",
                )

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
            pnl_usd=pnl_usd,
        )
        self.state.set_trade_info(self._format_positions_banner())
        if status == "closed-tp":
            self.voice.say("Trade closed in profit. Take Profit hit.")
        elif status == "closed-sl":
            self.voice.say("Trade closed in loss. Stop Loss hit.")
        elif status == "closed-stagnation":
            self.voice.say("Trade closed early by immediate profitability rule.")
        else:
            self.voice.say(f"Trade closed: {reason}")
        return status

    def _apply_sl_with_confirm(
        self,
        trade: Trade,
        new_sl: float,
        price: float,
        fail_state: dict[str, Any],
        *,
        kind: str,
        tag: str,
        success_voice: str,
        log_label: str,
        current_positions: list[dict[str, Any]] | None = None,
    ) -> None:
        now_mono = time.monotonic()
        improves = (new_sl > trade.sl) if trade.side == "buy" else (new_sl < trade.sl)
        if not improves:
            return
        if fail_state["count"] >= 3 and (now_mono - fail_state["last_fail"]) < 30.0:
            return
        try:
            self.terminal.modify_position_sl(new_sl)
            confirmed = self._verify_broker_sl(new_sl, current_positions=current_positions)
            if not confirmed:
                if self.tpsl_retry_pause_s > 0:
                    time.sleep(min(0.2, self.tpsl_retry_pause_s))
                self.terminal.modify_position_sl(new_sl)
                confirmed = self._verify_broker_sl(new_sl, current_positions=current_positions)
            if not confirmed:
                fail_state["count"] += 1
                fail_state["last_fail"] = now_mono
                if bool(getattr(self.terminal, "is_live_terminal", False)):
                    self.broker_unverified_halt = True
                self.journal.record(
                    "error",
                    reason=f"{kind}_sl_unconfirmed",
                    side=trade.side,
                    requested_sl=new_sl,
                    current_sl=trade.sl,
                    price=price,
                )
                self.state.set_status(
                    f"ALERT: {log_label} SL {new_sl:.2f} NOT confirmed on Exness! Verify manually.",
                    is_alert=True,
                )
                self.voice.say(f"Warning! {log_label} stop loss update was not confirmed on broker terminal.")
                return

            old_sl = trade.sl
            trade.sl = new_sl
            first_time = (not trade.trailing_on) if kind == "trail" else (not trade.breakeven_on)
            trade.breakeven_on = True
            if kind == "trail":
                trade.trailing_on = True
            fail_state["count"] = 0
            self.state.set_trade_info(
                f"{trade.side.upper()} {format_lot(trade.volume)} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f} ({tag})"
            )
            self.journal.record(
                kind,
                side=trade.side,
                old_sl=old_sl,
                new_sl=new_sl,
                price=price,
                confirmed=True,
            )
            if first_time and success_voice:
                self.voice.say(success_voice)
        except (TerminalError, ControlNotFoundError) as exc:
            fail_state["count"] += 1
            fail_state["last_fail"] = now_mono
            print(f"[{log_label} warning] Could not move SL (keeping {trade.sl}): {exc}")
            if fail_state["count"] == 1 and kind == "trail":
                self.voice.say("Trailing SL update failed, keeping previous stop loss.")

    def _try_trailing(
        self,
        trade: Trade,
        price: float,
        fail_state: dict[str, Any],
        *,
        current_positions: list[dict[str, Any]] | None = None,
    ) -> None:
        pct = profit_pct_of_target(trade.side, trade.entry, trade.tp, price)
        candidates: list[float] = []
        be_active = self.breakeven_trigger_pct > 0 and pct >= self.breakeven_trigger_pct
        trail_active = self.trailing_trigger_pct > 0 and self.trailing_lock_pct > 0 and pct >= self.trailing_trigger_pct

        if be_active:
            be_offset = max(0.0, self.breakeven_offset)
            if trade.side == "buy":
                be_price = round(max(trade.entry, trade.entry + be_offset), 2)
            else:
                be_price = round(min(trade.entry, trade.entry - be_offset), 2)
            candidates.append(be_price)

        if trail_active:
            lock_price = trailing_lock_price(trade.side, trade.entry, trade.tp, self.trailing_lock_pct)
            if trade.side == "buy":
                lock_price = round(max(trade.entry, lock_price), 2)
            else:
                lock_price = round(min(trade.entry, lock_price), 2)
            candidates.append(lock_price)

        if not candidates:
            return

        effective_sl = max(candidates) if trade.side == "buy" else min(candidates)
        if trail_active:
            self._apply_sl_with_confirm(
                trade,
                effective_sl,
                price,
                fail_state,
                kind="trail",
                tag="Trail",
                success_voice="Trailing activated. Profit protected above cost-to-cost breakeven.",
                log_label="Trailing",
                current_positions=current_positions,
            )
            return

        if not trade.breakeven_on and not trade.trailing_on:
            self._apply_sl_with_confirm(
                trade,
                effective_sl,
                price,
                fail_state,
                kind="breakeven",
                tag="BE",
                success_voice="Cost-to-cost breakeven protection active.",
                log_label="Breakeven",
                current_positions=current_positions,
            )

    def _parse_pos_row(self, pos: dict[str, Any], *, fallback_side: str = "buy") -> dict[str, Any] | None:
        raw_side = str(pos.get("side") or "").strip().lower()
        side = raw_side if raw_side in ("buy", "sell") else fallback_side
        entry: float | None = None
        if pos.get("open_price") is not None:
            try:
                val = float(pos["open_price"])
                if GOLD_MIN_PRICE <= val <= GOLD_MAX_PRICE:
                    entry = val
            except (TypeError, ValueError):
                pass
        if entry is None:
            for num in pos.get("numbers", []):
                try:
                    val = float(num)
                    if GOLD_MIN_PRICE <= val <= GOLD_MAX_PRICE:
                        entry = val
                        break
                except (TypeError, ValueError):
                    pass
        if entry is None:
            return None
        vol_val = pos.get("volume")
        if vol_val is not None:
            try:
                vol = float(vol_val)
            except (TypeError, ValueError):
                vol = float(self.state.current_lots())
        else:
            vol = float(self.state.current_lots())
        tp_val = pos.get("tp_price")
        sl_val = pos.get("sl_price")
        upnl_val = pos.get("unrealized_pnl") if pos.get("unrealized_pnl") is not None else pos.get("pnl")
        return {
            "id": pos.get("id"),
            "side": side,
            "entry": round(float(entry), 2),
            "volume": round(float(vol), 4),
            "tp": round(float(tp_val), 2) if tp_val is not None else None,
            "sl": round(float(sl_val), 2) if sl_val is not None else None,
            "unrealized_pnl": round(float(upnl_val), 2) if upnl_val is not None else None,
            "raw": str(pos.get("raw", "")),
        }

    @staticmethod
    def _matches_trade_sig(
        row: dict[str, Any],
        *,
        side: str,
        entry: float,
        volume: float,
        row_id: str | None = None,
    ) -> bool:
        if row_id and row.get("id") and str(row["id"]) == str(row_id):
            return True
        if row.get("side") and side and str(row["side"]).lower() != str(side).lower():
            return False
        if abs(float(row["entry"]) - float(entry)) > 3.00:
            return False
        vol_tol = 0.002 if float(volume) < 0.01 else 0.005
        return abs(float(row["volume"]) - float(volume)) <= vol_tol

    def _format_positions_banner(self) -> str:
        parts: list[str] = []
        if self.active_trade is not None:
            t = self.active_trade
            if not self.manual_trades:
                return (
                    f"{t.side.upper()} {format_lot(t.volume)} | "
                    f"Entry {t.entry:.2f} | TP {t.tp:.2f} | SL {t.sl:.2f}"
                )
            parts.append(
                f"[A] {t.side.upper()} {format_lot(t.volume)}@{t.entry:.2f} TP{t.tp:.2f} SL{t.sl:.2f}"
            )
        for idx, m in enumerate(self.manual_trades):
            tp_s = f"{m['tp']:.2f}" if m.get("tp") is not None else "-"
            sl_s = f"{m['sl']:.2f}" if m.get("sl") is not None else "-"
            if len(self.manual_trades) == 1 and self.active_trade is None:
                return (
                    f"Manual {m['side'].upper()} {format_lot(m['volume'])} | "
                    f"Entry {m['entry']:.2f} | TP {tp_s} | SL {sl_s}"
                )
            parts.append(
                f"[M{idx + 1}] {m['side'].upper()} {format_lot(m['volume'])}@{m['entry']:.2f} TP{tp_s} SL{sl_s}"
            )
        if not parts:
            return "No open trade"
        return f"{len(parts)} Open: " + " | ".join(parts)

    def _read_broker_realized_pnl_for_manual(
        self,
        closed_manual: dict[str, Any],
        *,
        closed_rows: list[dict[str, Any]],
        current_balance: float | None,
        prev_balance: float | None,
        single_close: bool,
    ) -> tuple[float | None, float | None]:
        """Reads closed manual trade realized P/L from broker history/balance (NEVER guessed from price)."""
        for cr in closed_rows:
            parsed_c = self._parse_pos_row(cr, fallback_side=str(closed_manual.get("side", "buy")))
            if parsed_c is None:
                continue
            if self._matches_trade_sig(
                parsed_c,
                side=str(closed_manual["side"]),
                entry=float(closed_manual["entry"]),
                volume=float(closed_manual["volume"]),
                row_id=closed_manual.get("id"),
            ):
                rpnl = cr.get("realized_pnl")
                if rpnl is None:
                    rpnl = cr.get("unrealized_pnl")
                cpx = cr.get("close_price")
                if rpnl is not None:
                    return round(float(rpnl), 2), (round(float(cpx), 2) if cpx is not None else None)
        if single_close and current_balance is not None and prev_balance is not None:
            delta = round(float(current_balance) - float(prev_balance), 2)
            if abs(delta) > 1e-6:
                return delta, None
        return None, None

    def open_positions_summary(self, live_price: float | None = None) -> dict[str, Any]:
        """Returns consolidated agent + manual open positions summary (exposures, floating PnL, banner)."""
        trades_list: list[dict[str, Any]] = []
        total_lots = 0.0
        floating = 0.0
        if self.active_trade is not None:
            t = self.active_trade
            total_lots += float(t.volume)
            pts = None
            if live_price is not None:
                pts = round((float(live_price) - t.entry) if t.side == "buy" else (t.entry - float(live_price)), 2)
                floating += round(pts * float(t.volume) * 100.0, 2)
            trades_list.append(
                {
                    "source": "agent",
                    "side": t.side,
                    "entry": round(t.entry, 2),
                    "tp": round(t.tp, 2),
                    "sl": round(t.sl, 2),
                    "volume": t.volume,
                    "unrealized_points": pts,
                }
            )
        for m in self.manual_trades:
            vol = float(m.get("volume", 0.0) or 0.0)
            total_lots += vol
            if m.get("unrealized_pnl") is not None:
                floating += float(m["unrealized_pnl"])
            trades_list.append(
                {
                    "id": m.get("id"),
                    "source": "manual",
                    "side": m.get("side"),
                    "entry": m.get("entry"),
                    "tp": m.get("tp"),
                    "sl": m.get("sl"),
                    "volume": vol,
                    "unrealized_pnl": m.get("unrealized_pnl"),
                }
            )
        return {
            "open_positions_count": len(trades_list),
            "open_exposure_lots": round(total_lots, 4),
            "floating_pnl": round(floating, 2),
            "banner": self._format_positions_banner(),
            "open_trades": trades_list,
        }

    def sync_live_positions(
        self,
        positions: list[dict[str, Any]],
        *,
        balance: float | None = None,
        live_price: float | None = None,
    ) -> dict[str, Any]:
        """Continuously adopts user manual trades and catches manual closes on broker panel."""
        self.reconcile_positions(
            periodic=True,
            last_price=live_price,
            pre_fetched_positions=list(positions or []),
            balance=balance,
        )
        return self.open_positions_summary(live_price=live_price)

    def reconcile_positions(
        self,
        *,
        periodic: bool = False,
        last_price: float | None = None,
        pre_fetched_positions: list[dict[str, Any]] | None = None,
        balance: float | None = None,
    ) -> Trade | None:
        """
        Reconciles ALL open Exness positions:
        - Resumes/syncs agent trade (`active_trade` / open `agent` learning entry)
        - Adopts every other open row as user's manual trade (veto-only: never modifies manual TP/SL)
        - Updates panel banner, risk exposure, and broker-verified closed manual trade P/L.
        """
        if pre_fetched_positions is None:
            readable, positions, err = self._fetch_positions_status()
        else:
            readable = bool(getattr(self.terminal, "last_positions_readable", True))
            err = getattr(self.terminal, "last_positions_error", None)
            positions = list(pre_fetched_positions)

        if not readable:
            msg = f"Exness panel unreadable ({err or 'DOM missing'}) - trade status UNKNOWN"
            if self.active_trade is not None and self.learning_journal is not None and self.active_trade.learning_id:
                self.learning_journal.mark_verification(
                    self.active_trade.learning_id, verified=None, note=msg, status="unknown"
                )
            elif self.learning_journal is not None:
                for entry in self.learning_journal.open_entries(source="agent"):
                    self.learning_journal.record_close(
                        entry["trade_id"],
                        exit_price=None,
                        pnl_usd=None,
                        outcome="unknown",
                        close_reason=msg,
                        status="unknown",
                    )
            self.journal.record("reconcile_unknown", reason=err or "panel_unreadable", periodic=periodic)
            self.state.set_status("Exness panel unreadable - trade status UNKNOWN", is_alert=True)
            return self.active_trade

        cur_bal = balance if balance is not None else self.terminal.get_balance()
        prev_bal = self._last_known_balance
        if cur_bal is not None:
            self._last_known_balance = float(cur_bal)

        parsed_rows: list[dict[str, Any]] = []
        for raw_pos in positions:
            fb_side = self.active_trade.side if self.active_trade is not None else "buy"
            pr = self._parse_pos_row(raw_pos, fallback_side=fb_side)
            if pr is not None:
                parsed_rows.append(pr)

        matched_indices: set[int] = set()

        # 1) Sync existing in-memory agent active_trade
        if self.active_trade is not None:
            agent_idx: int | None = None
            for idx, r in enumerate(parsed_rows):
                if self._matches_trade_sig(
                    r,
                    side=self.active_trade.side,
                    entry=self.active_trade.entry,
                    volume=self.active_trade.volume,
                ):
                    agent_idx = idx
                    break
            if agent_idx is not None:
                matched_indices.add(agent_idx)
                pos_r = parsed_rows[agent_idx]
                if pos_r["tp"] is not None:
                    self.active_trade.tp = round(float(pos_r["tp"]), 2)
                if pos_r["sl"] is not None:
                    self.active_trade.sl = round(float(pos_r["sl"]), 2)
                self.journal.record(
                    "reconcile",
                    action="synced",
                    side=self.active_trade.side,
                    entry=self.active_trade.entry,
                    tp=self.active_trade.tp,
                    sl=self.active_trade.sl,
                )
            else:
                last_p = last_price if last_price is not None else self.terminal.get_mid_price()
                status, reason = self._classify_live_close(self.active_trade, last_p)
                self._close(self.active_trade, status, f"{reason} (reconciled)", last_p)
                self.journal.record("reconcile", action="cleared_closed", status=status, periodic=periodic)

        # 2) At startup / reconnect, resume open agent trade persisted in learning_journal (if active_trade is None)
        elif self.learning_journal is not None:
            open_agent_recs = self.learning_journal.open_entries(source="agent")
            resumed = False
            for rec in open_agent_recs:
                ep = float(rec.get("entry_price", 0.0) or 0.0)
                vol = float(rec.get("lot_size", 0.01) or 0.01)
                side_r = str(rec.get("side", "buy")).lower()
                found_idx: int | None = None
                for idx, r in enumerate(parsed_rows):
                    if idx in matched_indices:
                        continue
                    if self._matches_trade_sig(r, side=side_r, entry=ep, volume=vol):
                        found_idx = idx
                        break
                if found_idx is not None and not resumed:
                    matched_indices.add(found_idx)
                    pr = parsed_rows[found_idx]
                    def_tp, def_sl = compute_tp_sl(pr["side"], float(pr["entry"]), self.tp_distance, self.sl_distance)
                    target_tp = round(float(pr["tp"]), 2) if pr["tp"] is not None else round(float(rec.get("tp") or def_tp), 2)
                    target_sl = round(float(pr["sl"]), 2) if pr["sl"] is not None else round(float(rec.get("sl") or def_sl), 2)
                    st = "open"
                    if pr["tp"] is None or pr["sl"] is None:
                        try:
                            self.terminal.set_tp_sl(target_tp, target_sl)
                        except (TerminalError, ControlNotFoundError):
                            st = "unprotected"
                            self.state.set_status("DANGER: Reconciled trade missing TP/SL!", is_alert=True)
                            self.voice.say("Danger! Reconciled open trade is missing stop loss or take profit.")
                    recovered = Trade(
                        side=pr["side"],
                        entry=pr["entry"],
                        tp=target_tp,
                        sl=target_sl,
                        volume=pr["volume"],
                        opened_at=str(rec.get("entry_time") or datetime.now().isoformat(timespec="seconds")),
                        status=st,
                        learning_id=str(rec.get("trade_id", "")),
                    )
                    self.active_trade = recovered
                    resumed = True
                    self.journal.record(
                        "reconcile",
                        action="recovered",
                        side=recovered.side,
                        entry=recovered.entry,
                        tp=recovered.tp,
                        sl=recovered.sl,
                        status=st,
                    )
                elif not positions:
                    last_p = last_price if last_price is not None else self.terminal.get_mid_price()
                    pnl = None
                    out = "closed"
                    if last_p is not None and ep > 0:
                        pts = (float(last_p) - ep) if side_r == "buy" else (ep - float(last_p))
                        pnl = round(pts * vol * 100.0, 2)
                        out = "win" if pnl > 1e-6 else ("loss" if pnl < -1e-6 else "breakeven")
                    self.learning_journal.record_close(
                        rec["trade_id"],
                        exit_price=last_p,
                        pnl_usd=pnl,
                        outcome=out,
                        close_reason="reconciled closed in Exness panel",
                        status="closed",
                    )
            if not positions and open_agent_recs:
                self.journal.record("reconcile", action="cleared_stale_memory", count=len(open_agent_recs))

        # 3) Adopt ALL remaining unmatched Exness rows as user manual trades (Veto-only: NEVER modify TP/SL!)
        unmatched_rows = [r for idx, r in enumerate(parsed_rows) if idx not in matched_indices]
        prev_manual = list(self.manual_trades)
        new_manual: list[dict[str, Any]] = []
        used_prev: set[int] = set()

        for r in unmatched_rows:
            prev_match: dict[str, Any] | None = None
            for pidx, pm in enumerate(prev_manual):
                if pidx in used_prev:
                    continue
                if self._matches_trade_sig(
                    r,
                    side=str(pm["side"]),
                    entry=float(pm["entry"]),
                    volume=float(pm["volume"]),
                    row_id=pm.get("id"),
                ):
                    used_prev.add(pidx)
                    prev_match = pm
                    break

            learn_id = prev_match.get("learning_id", "") if prev_match else ""
            opened_at = prev_match.get("opened_at") if prev_match else datetime.now().isoformat(timespec="seconds")
            if prev_match is None:
                if self.learning_journal is not None:
                    for rec in self.learning_journal.open_entries(source="manual"):
                        if self._matches_trade_sig(
                            r,
                            side=str(rec.get("side", "buy")).lower(),
                            entry=float(rec.get("entry_price", 0.0) or 0.0),
                            volume=float(rec.get("lot_size", 0.01) or 0.01),
                        ):
                            learn_id = str(rec.get("trade_id", ""))
                            opened_at = str(rec.get("entry_time") or opened_at)
                            break
                    if not learn_id:
                        rec = self.learning_journal.record_open(
                            symbol=str(self.config.get("terminal", {}).get("symbol", "XAU/USD")),
                            side=r["side"],
                            lot_size=r["volume"],
                            entry_price=r["entry"],
                            tp=float(r["tp"] or 0.0),
                            sl=float(r["sl"] or 0.0),
                            signal_reason="manual-trade",
                            source="manual",
                        )
                        learn_id = str(rec.get("trade_id", ""))
                        self.learning_journal.mark_verification(
                            learn_id, verified=True, note="manual_adopted", status="open"
                        )
                self.journal.record(
                    "manual_open",
                    side=r["side"],
                    entry=r["entry"],
                    volume=r["volume"],
                    tp=r["tp"],
                    sl=r["sl"],
                    id=r.get("id"),
                )

            item = dict(r)
            item["opened_at"] = opened_at
            item["learning_id"] = learn_id
            new_manual.append(item)

        # 4) Detect closed manual trades & record broker realized P/L (NEVER guessed from price!)
        disappeared_manual = [pm for pidx, pm in enumerate(prev_manual) if pidx not in used_prev]
        if disappeared_manual:
            closed_fn = getattr(self.terminal, "get_closed_positions", None)
            closed_rows = list(closed_fn()) if callable(closed_fn) else []
            single_close = len(disappeared_manual) == 1
            eq_fn = getattr(self.terminal, "get_equity", None)
            cur_eq = eq_fn() if callable(eq_fn) else cur_bal
            for dm in disappeared_manual:
                realized_pnl, close_px = self._read_broker_realized_pnl_for_manual(
                    dm,
                    closed_rows=closed_rows,
                    current_balance=cur_bal,
                    prev_balance=prev_bal,
                    single_close=single_close,
                )
                if realized_pnl is not None:
                    res_tag = "closed-tp" if realized_pnl > 0.01 else ("closed-sl" if realized_pnl < -0.01 else "closed-be")
                    if self.risk_gate is not None:
                        self.risk_gate.record_closed_trade(
                            side=str(dm["side"]),
                            entry=float(dm["entry"]),
                            close_price=close_px,
                            volume=float(dm["volume"]),
                            result=res_tag,
                            explicit_pnl_usd=realized_pnl,
                            balance=cur_bal,
                            equity=cur_eq,
                            at_breakeven=(abs(realized_pnl) <= 0.01),
                        )
                        self._sync_risk_state_to_panel()
                    if self.learning_journal is not None and dm.get("learning_id"):
                        out_lbl = "win" if realized_pnl > 0.01 else ("loss" if realized_pnl < -0.01 else "breakeven")
                        self.learning_journal.record_close(
                            str(dm["learning_id"]),
                            exit_price=close_px,
                            pnl_usd=realized_pnl,
                            outcome=out_lbl,
                            close_reason="manual trade closed on broker",
                            status="closed",
                        )
                    self.journal.record(
                        "manual_close",
                        side=dm["side"],
                        entry=dm["entry"],
                        volume=dm["volume"],
                        close_price=close_px,
                        pnl_usd=realized_pnl,
                        result=res_tag,
                    )
                else:
                    if self.learning_journal is not None and dm.get("learning_id"):
                        self.learning_journal.record_close(
                            str(dm["learning_id"]),
                            exit_price=None,
                            pnl_usd=None,
                            outcome="unknown",
                            close_reason="manual close realized PnL unavailable from broker",
                            status="unknown",
                        )
                    self.journal.record(
                        "manual_close_unknown",
                        side=dm["side"],
                        entry=dm["entry"],
                        volume=dm["volume"],
                    )

        self.manual_trades = new_manual
        summary_data = self.open_positions_summary(live_price=last_price)
        self.state.set_trade_info(summary_data["banner"])
        if hasattr(self.state, "set_open_trades"):
            self.state.set_open_trades(summary_data["open_trades"])
        return self.active_trade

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
                            f"{trade.side.upper()} {format_lot(trade.volume)} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f}"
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
                readable, live_pos, err = self._fetch_positions_status()
                if not readable:
                    if self.learning_journal is not None and trade.learning_id:
                        self.learning_journal.mark_verification(
                            trade.learning_id, verified=None, note=f"unknown ({err or 'unreadable'})", status="unknown"
                        )
                    self.journal.record("reconcile_unknown", side=trade.side, entry=trade.entry, reason=err or "unreadable")
                    self.state.set_status("Exness panel unreadable - open trade status UNKNOWN", is_alert=True)
                    self._sleep_interruptible(self.poll_seconds)
                    continue
                if not live_pos:
                    status, reason = self._classify_live_close(trade, last_price)
                    return self._close(trade, status, reason, last_price)
                if self.risk_gate is not None:
                    bal = self.terminal.get_balance()
                    eq = self.terminal.get_equity() if hasattr(self.terminal, "get_equity") else None
                    self.risk_gate.update_account(
                        balance=bal,
                        equity=eq,
                        open_positions=live_pos,
                        active_trade=trade,
                        live_price=price,
                    )
                    self._sync_risk_state_to_panel()
                swift_res = self._check_swift_candle_exit(trade, price)
                if swift_res is not None:
                    return swift_res
                if price is not None:
                    self._try_trailing(trade, price, trail_fail_state, current_positions=live_pos)
                self._sleep_interruptible(self.poll_seconds)
                continue

            if price is None:
                self._sleep_interruptible(self.poll_seconds)
                continue

            if self.risk_gate is not None:
                bal = self.terminal.get_balance()
                eq = self.terminal.get_equity() if hasattr(self.terminal, "get_equity") else None
                self.risk_gate.update_account(
                    balance=bal,
                    equity=eq,
                    open_positions=[],
                    active_trade=trade,
                    live_price=price,
                )
                self._sync_risk_state_to_panel()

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

    def _has_open_position_for_user_edit(self, trade: Trade | None) -> bool:
        if trade is not None:
            return True
        if self.manual_trades:
            return True
        live_mode = bool(getattr(self.terminal, "is_live_terminal", False))
        if live_mode:
            return bool(self.terminal.get_open_positions())
        return False

    def apply_confirmed_tp_change(self, trade: Trade | None, new_tp: float, *, user_confirmed: bool = False) -> bool:
        """Modifies open trade TP ONLY after explicit user confirmation and verifies broker update."""
        if not user_confirmed or not self._has_open_position_for_user_edit(trade):
            return False
        new_tp_r = round(float(new_tp), 2)
        if hasattr(self.terminal, "modify_position_tp"):
            self.terminal.modify_position_tp(new_tp_r)
        if not self._verify_broker_tp(new_tp_r):
            return False
        if trade is not None:
            old_tp = trade.tp
            trade.tp = new_tp_r
            self.state.set_trade_info(
                f"{trade.side.upper()} {trade.volume:.2f} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f}"
            )
            self.journal.record("user_tp_modified", side=trade.side, old_tp=old_tp, new_tp=new_tp_r)
        else:
            old_tp = self.manual_trades[0].get("tp") if self.manual_trades else None
            side_m = str(self.manual_trades[0].get("side", "open")) if self.manual_trades else "open"
            if self.manual_trades:
                self.manual_trades[0]["tp"] = new_tp_r
            self.state.set_trade_info(self._format_positions_banner())
            self.journal.record("user_tp_modified", side=side_m, old_tp=old_tp, new_tp=new_tp_r)
        return True

    def apply_confirmed_sl_change(self, trade: Trade | None, new_sl: float, *, user_confirmed: bool = False) -> bool:
        """Modifies open trade SL ONLY after explicit user confirmation and verifies broker update."""
        if not user_confirmed or not self._has_open_position_for_user_edit(trade):
            return False
        new_sl_r = round(float(new_sl), 2)
        self.terminal.modify_position_sl(new_sl_r)
        if not self._verify_broker_sl(new_sl_r):
            return False
        if trade is not None:
            old_sl = trade.sl
            trade.sl = new_sl_r
            self.state.set_trade_info(
                f"{trade.side.upper()} {trade.volume:.2f} | Entry {trade.entry:.2f} | TP {trade.tp:.2f} | SL {trade.sl:.2f}"
            )
            self.journal.record("user_sl_modified", side=trade.side, old_sl=old_sl, new_sl=new_sl_r)
        else:
            old_sl = self.manual_trades[0].get("sl") if self.manual_trades else None
            side_m = str(self.manual_trades[0].get("side", "open")) if self.manual_trades else "open"
            if self.manual_trades:
                self.manual_trades[0]["sl"] = new_sl_r
            self.state.set_trade_info(self._format_positions_banner())
            self.journal.record("user_sl_modified", side=side_m, old_sl=old_sl, new_sl=new_sl_r)
        return True

    def apply_confirmed_close(self, trade: Trade | None, *, user_confirmed: bool = False, price: float | None = None) -> bool:
        """Closes open trade ONLY after explicit user confirmation."""
        if not user_confirmed or not self._has_open_position_for_user_edit(trade):
            return False
        if not self.terminal.close_first_position():
            return False
        if trade is not None:
            self._close(trade, "closed-user", "Closed on user confirmation", price)
        else:
            side_m = str(self.manual_trades[0].get("side", "open")) if self.manual_trades else "open"
            if self.manual_trades:
                self.manual_trades.pop(0)
            self.state.set_trade_info(self._format_positions_banner())
            self.journal.record("close", side=side_m, reason="Closed on user confirmation", close_price=price)
        return True

    def balance_below_point(self) -> bool:
        """Checks whether balance is at or below balance_point (fail-safe True if unreadable)."""
        rcfg = self.config.get("risk", {})
        bp = rcfg.get("balance_point")
        if bp is None and isinstance(rcfg.get("post_loss"), dict):
            bp = rcfg["post_loss"].get("balance_point")
        if bp is None:
            return False
        bal = self.terminal.get_balance()
        if bal is None:
            msg = "Balance read failed - FAIL-SAFE WAIT (balance check active)."
            print(f"[Balance check] {msg}")
            self.state.set_status(msg, is_alert=True)
            return True
        return float(bal) <= float(bp)
