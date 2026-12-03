"""Deterministic Risk Gate & Decision Controller (Veto-Only Safety Layer for Qamar AI agent FX)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import threading
from typing import Any
from zoneinfo import ZoneInfo

from journal import Journal, account_slug, normalize_account_id

PROJECT_ROOT = Path(__file__).resolve().parent
GOLD_USD_PER_LOT_POINT = 100.0  # XAU/USD standard 100 oz/lot ($1/point per 0.01 lot)


@dataclass
class RiskVerdict:
    allowed: bool
    reason_code: str
    message: str


@dataclass
class DecisionOutcome:
    approved: bool
    decision: str  # "AGREE" | "DISAGREE" | "WAIT" | "VETO"
    reason_code: str
    message: str
    signal: Any = None


class RiskGate:
    """
    Deterministic safety gate (Sections 1 & 2):
    - Veto-only: can block new trades, NEVER opens trades or clears open-trade TP/SL.
    - Tracks Daily Loss (realized + floating), Equity Drawdown Peak Lock, Consecutive Losses,
      Max Open Positions, Max Total Exposure (lots), and Balance Point.
    - Daily realized counters reset per Asia/Karachi timezone; safety locks unlock ONLY via manual_reset().
    """

    def __init__(
        self,
        config: dict[str, Any],
        *,
        project_root: Path = PROJECT_ROOT,
        state_file: str | Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.config = config
        self.project_root = Path(project_root)
        self.account_id = "default"
        self._explicit_state_override = state_file is not None

        rcfg = config.get("risk", {})
        if state_file is not None:
            self.state_path: Path | None = Path(state_file)
        else:
            raw_sf = str(rcfg.get("state_file", "risk_state.json")).strip()
            if raw_sf:
                p = Path(raw_sf)
                self.state_path = p if p.is_absolute() else (self.project_root / p)
            else:
                self.state_path = None

        self.daily_loss_limit_pct = max(0.0, float(rcfg.get("daily_loss_limit_pct", 3.0)))
        self.equity_drawdown_lock_pct = max(0.0, float(rcfg.get("equity_drawdown_lock_pct", 5.0)))
        self.daily_reset_timezone = str(rcfg.get("daily_reset_timezone", "Asia/Karachi")).strip() or "Asia/Karachi"
        self.daily_reset_hour = max(0, min(23, int(rcfg.get("daily_reset_hour", 0))))
        cl_cfg = rcfg.get("consecutive_losses", {}) if isinstance(rcfg.get("consecutive_losses"), dict) else {}
        self.max_consecutive_losses = max(
            0, int(cl_cfg.get("max_losses", rcfg.get("max_consecutive_losses", 3)))
        )
        self.consec_lock_duration = str(cl_cfg.get("lock_duration", "day")).strip().lower() or "day"
        self.consec_cooldown_minutes = max(1, int(cl_cfg.get("cooldown_minutes", 60)))
        self.consec_lock_reset_mode = str(cl_cfg.get("lock_reset_mode", "manual")).strip().lower() or "manual"
        self.post_lock_mode = str(cl_cfg.get("post_lock_mode", "small_lot")).strip().lower() or "small_lot"
        low_def = float(rcfg.get("lots", {}).get("Low", 0.005))
        self.post_lock_first_trade_lot = max(0.001, float(cl_cfg.get("post_lock_first_trade_lot", low_def)))
        self.max_open_positions = max(1, int(rcfg.get("max_open_positions", 1)))
        self.max_total_exposure_lots = max(0.0, float(rcfg.get("max_total_exposure_lots", 0.05)))
        self.commission_per_lot = max(0.0, float(rcfg.get("commission_per_lot", 0.0)))

        try:
            self._tz = ZoneInfo(self.daily_reset_timezone)
        except Exception:
            self._tz = ZoneInfo("UTC")

        self.current_day: str = ""
        self.day_start_equity: float | None = None
        self.peak_equity: float | None = None
        self.last_equity: float | None = None
        self.last_balance: float | None = None
        self.last_floating_pnl: float = 0.0
        self.daily_realized_pnl: float = 0.0
        self.consecutive_losses: int = 0

        self.daily_loss_locked: bool = False
        self.drawdown_locked: bool = False
        self.consec_loss_locked: bool = False
        self.corrupt_state_locked: bool = False
        self.lock_reason: str = ""
        self.locked_at: str = ""
        self.consec_lock_day: str = ""
        self.consec_lock_until: str = ""
        self.post_lock_small_lot_pending: bool = False
        self.post_lock_confirm_pending: bool = False

        self._load_persisted_state()

    @property
    def is_locked(self) -> bool:
        with self._lock:
            return bool(
                self.daily_loss_locked
                or self.drawdown_locked
                or self.consec_loss_locked
                or self.corrupt_state_locked
            )

    def _now_local(self, now: datetime | None = None) -> datetime:
        if now is None:
            return datetime.now(self._tz)
        if now.tzinfo is None:
            return now.replace(tzinfo=self._tz)
        return now.astimezone(self._tz)

    def _trading_day_str(self, now: datetime | None = None) -> str:
        dt = self._now_local(now)
        shifted = dt - timedelta(hours=self.daily_reset_hour)
        return shifted.strftime("%Y-%m-%d")

    def _load_persisted_state(self) -> None:
        if self.state_path is None or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("risk_state payload is not a JSON object")
            self.current_day = str(data.get("current_day", ""))
            self.day_start_equity = float(data["day_start_equity"]) if data.get("day_start_equity") is not None else None
            self.peak_equity = float(data["peak_equity"]) if data.get("peak_equity") is not None else None
            self.last_equity = float(data["last_equity"]) if data.get("last_equity") is not None else None
            self.last_balance = float(data["last_balance"]) if data.get("last_balance") is not None else None
            self.daily_realized_pnl = float(data.get("daily_realized_pnl", 0.0) or 0.0)
            self.consecutive_losses = max(0, int(data.get("consecutive_losses", 0) or 0))
            self.daily_loss_locked = bool(data.get("daily_loss_locked", False))
            self.drawdown_locked = bool(data.get("drawdown_locked", False))
            self.consec_loss_locked = bool(data.get("consec_loss_locked", False))
            self.corrupt_state_locked = bool(data.get("corrupt_state_locked", False))
            self.lock_reason = str(data.get("lock_reason", "") or "")
            self.locked_at = str(data.get("locked_at", "") or "")
            self.consec_lock_day = str(data.get("consec_lock_day", "") or "")
            self.consec_lock_until = str(data.get("consec_lock_until", "") or "")
            self.post_lock_small_lot_pending = bool(data.get("post_lock_small_lot_pending", False))
            self.post_lock_confirm_pending = bool(data.get("post_lock_confirm_pending", False))
        except Exception as exc:
            # Fail-Safe: corrupt risk_state.json MUST pause trading until manual Reset!
            self.corrupt_state_locked = True
            self.lock_reason = f"Corrupt risk state file ({self.state_path.name}: {type(exc).__name__}) - Reset required"
            self.locked_at = self._now_local().isoformat(timespec="seconds")
            print(f"[RiskGate ALERT] {self.lock_reason}")

    def _save_persisted_state_locked(self) -> None:
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "current_day": self.current_day,
                "day_start_equity": self.day_start_equity,
                "peak_equity": self.peak_equity,
                "last_equity": self.last_equity,
                "last_balance": self.last_balance,
                "daily_realized_pnl": round(self.daily_realized_pnl, 4),
                "consecutive_losses": self.consecutive_losses,
                "daily_loss_locked": self.daily_loss_locked,
                "drawdown_locked": self.drawdown_locked,
                "consec_loss_locked": self.consec_loss_locked,
                "corrupt_state_locked": self.corrupt_state_locked,
                "lock_reason": self.lock_reason,
                "locked_at": self.locked_at,
                "consec_lock_day": self.consec_lock_day,
                "consec_lock_until": self.consec_lock_until,
                "post_lock_small_lot_pending": self.post_lock_small_lot_pending,
                "post_lock_confirm_pending": self.post_lock_confirm_pending,
            }
            self.state_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass

    def update_limits(self, **kwargs: Any) -> None:
        """Updates configurable risk limits live (from panel or config)."""
        with self._lock:
            if "daily_loss_limit_pct" in kwargs:
                self.daily_loss_limit_pct = max(0.0, float(kwargs["daily_loss_limit_pct"]))
            if "equity_drawdown_lock_pct" in kwargs:
                self.equity_drawdown_lock_pct = max(0.0, float(kwargs["equity_drawdown_lock_pct"]))
            cl_upd = kwargs.get("consecutive_losses") if isinstance(kwargs.get("consecutive_losses"), dict) else {}
            if "max_losses" in cl_upd:
                self.max_consecutive_losses = max(0, int(cl_upd["max_losses"]))
            elif "max_consecutive_losses" in kwargs:
                self.max_consecutive_losses = max(0, int(kwargs["max_consecutive_losses"]))
            if "lock_duration" in cl_upd:
                self.consec_lock_duration = str(cl_upd["lock_duration"]).strip().lower() or "day"
            if "cooldown_minutes" in cl_upd:
                self.consec_cooldown_minutes = max(1, int(cl_upd["cooldown_minutes"]))
            if "lock_reset_mode" in cl_upd:
                self.consec_lock_reset_mode = str(cl_upd["lock_reset_mode"]).strip().lower() or "manual"
            if "post_lock_mode" in cl_upd:
                self.post_lock_mode = str(cl_upd["post_lock_mode"]).strip().lower() or "small_lot"
            if "post_lock_first_trade_lot" in cl_upd:
                self.post_lock_first_trade_lot = max(0.001, float(cl_upd["post_lock_first_trade_lot"]))
            if "max_open_positions" in kwargs:
                self.max_open_positions = max(1, int(kwargs["max_open_positions"]))
            if "max_total_exposure_lots" in kwargs:
                self.max_total_exposure_lots = max(0.0, float(kwargs["max_total_exposure_lots"]))
            if "commission_per_lot" in kwargs:
                self.commission_per_lot = max(0.0, float(kwargs["commission_per_lot"]))
            if "daily_reset_hour" in kwargs:
                self.daily_reset_hour = max(0, min(23, int(kwargs["daily_reset_hour"])))
            if "daily_reset_timezone" in kwargs:
                tz_name = str(kwargs["daily_reset_timezone"]).strip()
                if tz_name:
                    try:
                        self._tz = ZoneInfo(tz_name)
                        self.daily_reset_timezone = tz_name
                    except Exception:
                        pass
            self._save_persisted_state_locked()

    def switch_account(self, new_account_id: str | None) -> bool:
        """Switches RiskGate persistence & baselines cleanly when Exness account changes."""
        with self._lock:
            norm = normalize_account_id(new_account_id)
            if norm == self.account_id:
                return False
            self._save_persisted_state_locked()
            self.account_id = norm
            if not self._explicit_state_override:
                raw_sf = str(self.config.get("risk", {}).get("state_file", "risk_state.json")).strip()
                if raw_sf:
                    base_p = Path(raw_sf)
                    if not base_p.is_absolute():
                        base_p = self.project_root / base_p
                    if norm == "default":
                        self.state_path = base_p
                    else:
                        slug = account_slug(norm)
                        self.state_path = base_p.parent / f"{base_p.stem}_{slug}{base_p.suffix or '.json'}"
            self.current_day = ""
            self.day_start_equity = None
            self.peak_equity = None
            self.last_equity = None
            self.last_balance = None
            self.last_floating_pnl = 0.0
            self.daily_realized_pnl = 0.0
            self.consecutive_losses = 0
            self.daily_loss_locked = False
            self.drawdown_locked = False
            self.consec_loss_locked = False
            self.corrupt_state_locked = False
            self.lock_reason = ""
            self.locked_at = ""
            self.consec_lock_day = ""
            self.consec_lock_until = ""
            self.post_lock_small_lot_pending = False
            self.post_lock_confirm_pending = False
            self._load_persisted_state()
            return True

    @staticmethod
    def _estimate_open_lots(open_positions: list[dict[str, Any]] | None) -> float:
        total = 0.0
        for pos in open_positions or []:
            vol = pos.get("volume")
            if vol is not None:
                try:
                    total += max(0.0, float(vol))
                    continue
                except (TypeError, ValueError):
                    pass
            nums = pos.get("numbers") or []
            for n in nums:
                try:
                    nf = float(n)
                    if 0.005 <= nf <= 50.0:
                        total += nf
                        break
                except (TypeError, ValueError):
                    pass
        return round(total, 4)

    @staticmethod
    def _estimate_floating_pnl(
        *,
        balance: float | None,
        equity: float | None,
        floating_pnl: float | None,
        open_positions: list[dict[str, Any]] | None,
        active_trade: Any = None,
        live_price: float | None = None,
    ) -> float:
        if floating_pnl is not None:
            return float(floating_pnl)

        pos_sum = 0.0
        saw_pos_pnl = False
        for pos in open_positions or []:
            up = pos.get("unrealized_pnl")
            if up is not None:
                try:
                    pos_sum += float(up)
                    saw_pos_pnl = True
                except (TypeError, ValueError):
                    pass
        if saw_pos_pnl:
            return pos_sum

        if equity is not None and balance is not None:
            return float(equity) - float(balance)

        if active_trade is not None and live_price is not None:
            side = str(getattr(active_trade, "side", "")).lower()
            entry = float(getattr(active_trade, "entry", 0.0))
            vol = float(getattr(active_trade, "volume", 0.01))
            if side in ("buy", "sell") and entry > 0:
                pts = (float(live_price) - entry) if side == "buy" else (entry - float(live_price))
                return pts * vol * GOLD_USD_PER_LOT_POINT
        return 0.0

    def _arm_post_lock_mode_locked(self) -> None:
        if self.post_lock_mode == "small_lot":
            self.post_lock_small_lot_pending = True
            self.post_lock_confirm_pending = False
        elif self.post_lock_mode == "confirm":
            self.post_lock_confirm_pending = True
            self.post_lock_small_lot_pending = False
        else:
            self.post_lock_small_lot_pending = False
            self.post_lock_confirm_pending = False

    def _check_auto_unlock_locked(self, now: datetime | None) -> None:
        if (
            not self.consec_loss_locked
            or self.daily_loss_locked
            or self.drawdown_locked
            or self.corrupt_state_locked
            or self.consec_lock_reset_mode != "auto"
        ):
            return
        should_unlock = False
        if self.consec_lock_duration == "day":
            day_str = self._trading_day_str(now)
            if self.consec_lock_day and day_str != self.consec_lock_day:
                should_unlock = True
        elif self.consec_lock_duration == "cooldown" and self.consec_lock_until:
            try:
                unlock_dt = datetime.fromisoformat(self.consec_lock_until)
                if unlock_dt.tzinfo is None:
                    unlock_dt = unlock_dt.replace(tzinfo=self._tz)
                if self._now_local(now) >= unlock_dt:
                    should_unlock = True
            except Exception:
                pass
        if should_unlock:
            self.consec_loss_locked = False
            self.consecutive_losses = 0
            self.consec_lock_day = ""
            self.consec_lock_until = ""
            self.lock_reason = ""
            self.locked_at = ""
            self._arm_post_lock_mode_locked()

    def _maybe_daily_reset_locked(self, now: datetime | None, base_equity: float | None) -> None:
        self._check_auto_unlock_locked(now)
        day_str = self._trading_day_str(now)
        if not self.current_day:
            self.current_day = day_str
            return
        if day_str != self.current_day:
            # New Asia/Karachi day resets daily realized counter only; manual locks remain locked!
            self.current_day = day_str
            self.daily_realized_pnl = 0.0
            if base_equity is not None and base_equity > 0:
                self.day_start_equity = float(base_equity)
            self._save_persisted_state_locked()

    def _evaluate_locks_locked(
        self,
        *,
        effective_day_pnl: float,
        effective_equity: float | None,
        now: datetime | None,
    ) -> None:
        now_iso = self._now_local(now).isoformat(timespec="seconds")

        if (
            not self.drawdown_locked
            and self.equity_drawdown_lock_pct > 0
            and self.peak_equity is not None
            and self.peak_equity > 0
            and effective_equity is not None
        ):
            dd_pct = ((self.peak_equity - effective_equity) / self.peak_equity) * 100.0
            if dd_pct >= self.equity_drawdown_lock_pct - 1e-9:
                self.drawdown_locked = True
                self.lock_reason = (
                    f"Equity drawdown lock ({dd_pct:.2f}% >= {self.equity_drawdown_lock_pct:.1f}%)"
                )
                self.locked_at = self.locked_at or now_iso

        if (
            not self.daily_loss_locked
            and self.daily_loss_limit_pct > 0
            and self.day_start_equity is not None
            and self.day_start_equity > 0
        ):
            limit_usd = self.day_start_equity * (self.daily_loss_limit_pct / 100.0)
            if effective_day_pnl <= (-limit_usd + 1e-9):
                self.daily_loss_locked = True
                self.lock_reason = (
                    f"Daily loss limit reached ({effective_day_pnl:+.2f} <= -{limit_usd:.2f} USD / {self.daily_loss_limit_pct:.1f}%)"
                )
                self.locked_at = self.locked_at or now_iso

        if (
            not self.consec_loss_locked
            and self.max_consecutive_losses > 0
            and self.consecutive_losses >= self.max_consecutive_losses
        ):
            self.consec_loss_locked = True
            self.consec_lock_day = self._trading_day_str(now)
            if self.consec_lock_duration == "cooldown":
                unlock_dt = self._now_local(now) + timedelta(minutes=self.consec_cooldown_minutes)
                self.consec_lock_until = unlock_dt.isoformat(timespec="seconds")
                wait_hint = f"{self.consec_cooldown_minutes} min cooldown"
            elif self.consec_lock_duration == "day":
                self.consec_lock_until = ""
                wait_hint = "midnight"
            else:
                self.consec_lock_until = ""
                wait_hint = "Reset"
            self.lock_reason = (
                f"Lagatar {self.consecutive_losses} losses - trading lock hai. "
                f"Dobara shuru karne ke liye Reset dabao ya {wait_hint} ka intezar karo."
            )
            self.locked_at = self.locked_at or now_iso

    def update_account(
        self,
        *,
        balance: float | None = None,
        equity: float | None = None,
        floating_pnl: float | None = None,
        open_positions: list[dict[str, Any]] | None = None,
        active_trade: Any = None,
        live_price: float | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Updates daily PnL, floating loss, and peak equity; triggers safety locks if breached."""
        with self._lock:
            if balance is not None:
                self.last_balance = float(balance)
            raw_eq = equity if equity is not None else balance

            flt = self._estimate_floating_pnl(
                balance=balance,
                equity=equity,
                floating_pnl=floating_pnl,
                open_positions=open_positions,
                active_trade=active_trade,
                live_price=live_price,
            )
            self.last_floating_pnl = flt

            self._maybe_daily_reset_locked(now, raw_eq)

            if self.day_start_equity is None and raw_eq is not None and raw_eq > 0:
                self.day_start_equity = float(raw_eq)
            if self.peak_equity is None and raw_eq is not None and raw_eq > 0:
                self.peak_equity = float(raw_eq)

            ledger_day_pnl = self.daily_realized_pnl + flt
            broker_day_pnl: float | None = None
            if raw_eq is not None and self.day_start_equity is not None:
                broker_day_pnl = float(raw_eq) - float(self.day_start_equity)

            # Use live broker delta when broker equity changed; add floating only when equity equals static balance
            if broker_day_pnl is not None and abs(broker_day_pnl) > 1e-6:
                effective_day_pnl = min(broker_day_pnl, ledger_day_pnl) if ledger_day_pnl < 0 else broker_day_pnl
                effective_equity = float(raw_eq)
            elif raw_eq is not None:
                effective_day_pnl = ledger_day_pnl
                static_eq = balance is not None and abs(float(raw_eq) - float(balance)) < 1e-6
                effective_equity = float(raw_eq) + (flt if (static_eq and flt != 0.0) else 0.0)
            elif self.day_start_equity is not None:
                effective_day_pnl = ledger_day_pnl
                effective_equity = float(self.day_start_equity) + ledger_day_pnl
            else:
                effective_day_pnl = ledger_day_pnl
                effective_equity = raw_eq

            if effective_equity is not None:
                self.last_equity = float(effective_equity)
                if self.peak_equity is None or effective_equity > self.peak_equity:
                    self.peak_equity = float(effective_equity)

            self._evaluate_locks_locked(
                effective_day_pnl=effective_day_pnl,
                effective_equity=effective_equity,
                now=now,
            )
            self._save_persisted_state_locked()
            return self.status_snapshot()

    def record_closed_trade(
        self,
        *,
        side: str,
        entry: float,
        close_price: float | None,
        volume: float,
        result: str,
        explicit_pnl_usd: float | None = None,
        balance: float | None = None,
        equity: float | None = None,
        now: datetime | None = None,
        at_breakeven: bool = False,
    ) -> float:
        """
        Records realized PnL & custom consecutive losses:
        - Realized loss increments counter
        - Win resets counter to 0
        - Breakeven (BE) close leaves counter unchanged
        """
        with self._lock:
            self._maybe_daily_reset_locked(now, equity or balance)
            if explicit_pnl_usd is not None:
                pnl_usd = float(explicit_pnl_usd)
            elif close_price is not None and entry > 0:
                s = side.strip().lower()
                pts = (float(close_price) - float(entry)) if s == "buy" else (float(entry) - float(close_price))
                pnl_usd = pts * float(volume) * GOLD_USD_PER_LOT_POINT - (self.commission_per_lot * float(volume))
            else:
                pnl_usd = 0.0

            self.daily_realized_pnl += pnl_usd
            res_l = str(result or "").lower()
            is_be = (
                bool(at_breakeven)
                or "breakeven" in res_l
                or res_l in ("closed-be", "be")
                or abs(pnl_usd) <= 0.05
            )
            if not is_be:
                is_loss = pnl_usd < -0.05 or any(w in res_l for w in ("sl", "loss", "stagnation"))
                is_win = pnl_usd > 0.05 or ("tp" in res_l and pnl_usd >= 0.0)
                if is_loss:
                    self.consecutive_losses += 1
                elif is_win:
                    self.consecutive_losses = 0

            self.update_account(balance=balance, equity=equity, floating_pnl=0.0, now=now)
            return pnl_usd

    def resolve_order_lots(self, requested_lots: float) -> float:
        """Applies post-lock small lot (e.g. 0.005) on the first trade after safety lock clears."""
        with self._lock:
            base = max(0.001, float(requested_lots))
            if self.post_lock_small_lot_pending:
                return round(min(base, self.post_lock_first_trade_lot), 4)
            return round(base, 4)

    def consume_post_lock_small_lot(self) -> None:
        with self._lock:
            if self.post_lock_small_lot_pending:
                self.post_lock_small_lot_pending = False
                self._save_persisted_state_locked()

    def confirm_post_lock_trade(self) -> None:
        with self._lock:
            self.post_lock_confirm_pending = False
            self._save_persisted_state_locked()

    def manual_reset(
        self,
        *,
        current_equity: float | None = None,
        current_balance: float | None = None,
        now: datetime | None = None,
    ) -> None:
        """Manual Reset unlocks trading, resets baselines, and arms post-lock next-trade safety mode."""
        with self._lock:
            was_locked = bool(
                self.daily_loss_locked
                or self.drawdown_locked
                or self.consec_loss_locked
                or self.corrupt_state_locked
            )
            self.daily_loss_locked = False
            self.drawdown_locked = False
            self.consec_loss_locked = False
            self.corrupt_state_locked = False
            self.lock_reason = ""
            self.locked_at = ""
            self.consec_lock_day = ""
            self.consec_lock_until = ""
            self.daily_realized_pnl = 0.0
            self.last_floating_pnl = 0.0
            self.consecutive_losses = 0
            self.current_day = self._trading_day_str(now)
            if was_locked:
                self._arm_post_lock_mode_locked()

            base = current_equity if current_equity is not None else (
                current_balance if current_balance is not None else self.last_equity
            )
            if base is not None and base > 0:
                self.day_start_equity = float(base)
                self.peak_equity = float(base)
                self.last_equity = float(base)
            if current_balance is not None:
                self.last_balance = float(current_balance)
            self._save_persisted_state_locked()

    def status_snapshot(self, *, rr_ratio: float | None = None) -> dict[str, Any]:
        with self._lock:
            day_pnl = self.daily_realized_pnl + self.last_floating_pnl
            if (
                self.last_equity is not None
                and self.day_start_equity is not None
                and abs(self.last_equity - self.day_start_equity) > 1e-6
            ):
                broker_pnl = self.last_equity - self.day_start_equity
                day_pnl = min(broker_pnl, day_pnl) if day_pnl < 0 else broker_pnl
            limit_usd = (
                self.day_start_equity * (self.daily_loss_limit_pct / 100.0)
                if (self.day_start_equity and self.daily_loss_limit_pct > 0)
                else 0.0
            )
            dd_pct = 0.0
            if self.peak_equity and self.peak_equity > 0 and self.last_equity is not None:
                dd_pct = max(0.0, ((self.peak_equity - self.last_equity) / self.peak_equity) * 100.0)

            eff_rr = round(
                float(
                    rr_ratio
                    if rr_ratio is not None
                    else self.config.get("trading", {}).get(
                        "rr_ratio", self.config.get("strategy", {}).get("rr_ratio", 3.0)
                    )
                ),
                2,
            )
            locked = bool(
                self.daily_loss_locked
                or self.drawdown_locked
                or self.consec_loss_locked
                or self.corrupt_state_locked
            )
            if locked:
                summary = f"LOCKED: {self.lock_reason} (Press Reset)"
            elif self.post_lock_confirm_pending:
                summary = f"Confirm 1st post-lock trade | Lagatar losses: {self.consecutive_losses}/{self.max_consecutive_losses} | Ratio: 1:{eff_rr:g}"
            elif self.post_lock_small_lot_pending:
                summary = (
                    f"1st post-lock lot {self.post_lock_first_trade_lot:g} | "
                    f"Lagatar losses: {self.consecutive_losses}/{self.max_consecutive_losses} | Ratio: 1:{eff_rr:g}"
                )
            else:
                lim_txt = f"-${limit_usd:.2f}" if limit_usd > 0 else f"{self.daily_loss_limit_pct:.1f}%"
                summary = (
                    f"Lagatar losses: {self.consecutive_losses}/{self.max_consecutive_losses} "
                    f"| Ratio: 1:{eff_rr:g} | Day {day_pnl:+.2f}/{lim_txt}"
                )
            return {
                "locked": locked,
                "daily_loss_locked": self.daily_loss_locked,
                "drawdown_locked": self.drawdown_locked,
                "consec_loss_locked": self.consec_loss_locked,
                "corrupt_state_locked": self.corrupt_state_locked,
                "lock_reason": self.lock_reason,
                "day_pnl": round(day_pnl, 2),
                "daily_limit_usd": round(limit_usd, 2),
                "daily_loss_limit_pct": self.daily_loss_limit_pct,
                "drawdown_pct": round(dd_pct, 2),
                "equity_drawdown_lock_pct": self.equity_drawdown_lock_pct,
                "consecutive_losses": self.consecutive_losses,
                "max_consecutive_losses": self.max_consecutive_losses,
                "lock_duration": self.consec_lock_duration,
                "cooldown_minutes": self.consec_cooldown_minutes,
                "lock_reset_mode": self.consec_lock_reset_mode,
                "post_lock_mode": self.post_lock_mode,
                "post_lock_first_trade_lot": self.post_lock_first_trade_lot,
                "post_lock_small_lot_pending": self.post_lock_small_lot_pending,
                "post_lock_confirm_pending": self.post_lock_confirm_pending,
                "max_open_positions": self.max_open_positions,
                "max_total_exposure_lots": self.max_total_exposure_lots,
                "rr_ratio": eff_rr,
                "summary": summary,
            }

    def evaluate_entry(
        self,
        proposed_lots: float,
        open_positions: list[dict[str, Any]] | None = None,
        *,
        balance: float | None = None,
        equity: float | None = None,
        floating_pnl: float | None = None,
        active_trade: Any = None,
        live_price: float | None = None,
        now: datetime | None = None,
    ) -> RiskVerdict:
        """
        Final deterministic risk veto check prior to trade execution.
        AI approval CANNOT override any check here.
        """
        with self._lock:
            self.update_account(
                balance=balance,
                equity=equity,
                floating_pnl=floating_pnl,
                open_positions=open_positions,
                active_trade=active_trade,
                live_price=live_price,
                now=now,
            )

            if self.corrupt_state_locked:
                return RiskVerdict(
                    False,
                    "corrupt_state_lock",
                    f"Corrupt risk state ({self.lock_reason}). Press Reset to resume.",
                )
            if self.drawdown_locked:
                return RiskVerdict(
                    False,
                    "equity_drawdown_lock",
                    f"Trading locked ({self.lock_reason}). Press Reset to resume.",
                )
            if self.daily_loss_locked:
                return RiskVerdict(
                    False,
                    "daily_loss_lock",
                    f"Daily loss limit reached ({self.lock_reason}). Press Reset to resume.",
                )
            if self.consec_loss_locked:
                return RiskVerdict(
                    False,
                    "consecutive_losses_lock",
                    f"Consecutive loss limit reached ({self.lock_reason}).",
                )
            if self.post_lock_confirm_pending:
                return RiskVerdict(
                    False,
                    "post_lock_confirmation",
                    "Post-lock rule: user confirmation ('haan' / Confirm button) required for 1st trade.",
                )

            rcfg = self.config.get("risk", {})
            pl_cfg = rcfg.get("post_loss", {}) if isinstance(rcfg.get("post_loss"), dict) else {}
            bp = rcfg.get("balance_point")
            if bp is None:
                bp = pl_cfg.get("balance_point")
            if bp is not None and balance is not None and float(balance) <= float(bp):
                return RiskVerdict(
                    False,
                    "balance_point",
                    f"Balance ({float(balance):.2f}) is below balance_point ({float(bp):.2f}).",
                )

            pos_list = list(open_positions or [])
            if len(pos_list) >= self.max_open_positions:
                return RiskVerdict(
                    False,
                    "max_open_positions",
                    f"Max open positions reached ({len(pos_list)}/{self.max_open_positions}).",
                )

            open_lots = self._estimate_open_lots(pos_list)
            total_lots = open_lots + max(0.0, float(proposed_lots))
            if self.max_total_exposure_lots > 0 and total_lots > (self.max_total_exposure_lots + 1e-6):
                return RiskVerdict(
                    False,
                    "max_total_exposure",
                    f"Total exposure {total_lots:.2f} > limit {self.max_total_exposure_lots:.2f} lots.",
                )

            return RiskVerdict(True, "ok", "Risk Gate passed")


class DecisionController:
    """
    Central deterministic coordinator:
    Strategy Engine -> Nemotron Advisor -> Decision Controller -> Risk Gate -> Execution.
    Logs every agree / disagree / WAIT decision cleanly without letting AI bypass risk rules.
    """

    def __init__(self, config: dict[str, Any], risk_gate: RiskGate, journal: Journal) -> None:
        self.config = config
        self.risk_gate = risk_gate
        self.journal = journal
        self._last_logged_key: tuple[str, str] | None = None

    def _log_decision(self, decision: str, reason_code: str, message: str, **extra: Any) -> None:
        key = (decision, reason_code)
        # Always log AGREE/DISAGREE/VETO and changed WAIT states; deduplicate identical consecutive WAITs
        if decision == "WAIT" and self._last_logged_key == key:
            return
        self._last_logged_key = key
        self.journal.record(
            "decision",
            decision=decision,
            reason=reason_code,
            detail=message[:120],
            **extra,
        )

    def evaluate_candidate(
        self,
        *,
        live_price: float | None,
        candles_count: int,
        spread: float | None,
        news_blocked: bool,
        news_reason: str = "",
        candidate_signal: Any,
        ai_enabled: bool,
        ai_meta: dict[str, Any] | None,
        ai_signal: Any,
        proposed_lots: float,
        open_positions: list[dict[str, Any]] | None,
        balance: float | None = None,
        equity: float | None = None,
        floating_pnl: float | None = None,
        active_trade: Any = None,
        now: datetime | None = None,
        require_spread: bool = False,
        require_balance: bool = False,
        account_verified: bool = True,
    ) -> DecisionOutcome:
        # 1) Hard Market / Account Data validation (Fail-Safe: missing data -> WAIT)
        if not account_verified:
            msg = "Exness account not verified yet - WAIT"
            self._log_decision("WAIT", "missing_data", msg)
            return DecisionOutcome(False, "WAIT", "missing_data", msg)
        if require_spread and spread is None:
            msg = "Missing live spread reading - WAIT"
            self._log_decision("WAIT", "missing_data", msg)
            return DecisionOutcome(False, "WAIT", "missing_data", msg)
        if require_balance and balance is None:
            msg = "Missing live account balance reading - WAIT"
            self._log_decision("WAIT", "missing_data", msg)
            return DecisionOutcome(False, "WAIT", "missing_data", msg)
        if live_price is None or not math.isfinite(float(live_price)) or float(live_price) <= 0 or candles_count < 1:
            msg = "Missing market data (price/candles) - WAIT"
            self._log_decision("WAIT", "missing_data", msg)
            return DecisionOutcome(False, "WAIT", "missing_data", msg)

        # 2) News Filter validation
        if news_blocked:
            msg = f"High-impact USD news window ({news_reason}) - WAIT"
            self._log_decision("WAIT", "news", msg)
            return DecisionOutcome(False, "WAIT", "news", msg)

        # 3) Spread + Commission check
        tcfg = self.config.get("trading", {})
        max_spread = float(tcfg.get("max_spread", 0.0) or 0.0)
        comm_points = round((self.risk_gate.commission_per_lot / GOLD_USD_PER_LOT_POINT), 4)
        eff_spread = (float(spread) + comm_points) if spread is not None else None
        if max_spread > 0 and eff_spread is not None and eff_spread > max_spread:
            msg = f"High spread/cost ({eff_spread:.2f} > {max_spread:.2f}) - WAIT"
            self._log_decision("WAIT", "high_spread", msg, spread=spread)
            return DecisionOutcome(False, "WAIT", "high_spread", msg)

        # 4) AI Validation (Invalid JSON reject + Disagreement + Low Confidence -> WAIT)
        chosen_signal = ai_signal if ai_enabled else candidate_signal
        if ai_enabled and ai_meta:
            st = str(ai_meta.get("status", "")).lower()
            conf = ai_meta.get("confidence")
            min_conf = int(self.config.get("ai", {}).get("min_confidence", 55))

            if st == "invalid-json":
                msg = f"AI invalid JSON rejected ({ai_meta.get('reason', '')})"
                self._log_decision("DISAGREE", "invalid_ai_json", msg)
                return DecisionOutcome(False, "DISAGREE", "invalid_ai_json", msg)

            if st == "vetoed":
                low_conf = conf is not None and int(conf) < min_conf
                rcode = "low_confidence" if low_conf else "ai_disagreement"
                msg = f"AI veto ({conf}%): {ai_meta.get('reason', '')}"
                self._log_decision("DISAGREE", rcode, msg, confidence=conf)
                return DecisionOutcome(False, "DISAGREE", rcode, msg)

            if st == "wait":
                rcode = "low_confidence" if (conf is not None and int(conf) < min_conf) else "ai_disagreement"
                msg = f"AI says WAIT ({conf}%): {ai_meta.get('reason', '')}"
                self._log_decision("WAIT", rcode, msg, confidence=conf)
                return DecisionOutcome(False, "WAIT", rcode, msg)

            if st == "rejected-bounds":
                msg = f"AI setup out of bounds: {ai_meta.get('reason', '')}"
                self._log_decision("WAIT", "weak_setup", msg, confidence=conf)
                return DecisionOutcome(False, "WAIT", "weak_setup", msg)

            ai_fail_open = bool(self.config.get("ai", {}).get("fail_open", False))
            if not ai_fail_open and st in ("error", "no-key"):
                msg = f"Qamar AI offline hai - trade ruka hai ({ai_meta.get('reason', st)})"
                self._log_decision("WAIT", "ai_offline", msg)
                return DecisionOutcome(False, "WAIT", "ai_offline", msg)

        if chosen_signal is None:
            msg = "Weak/no setup yet - WAIT"
            self._log_decision("WAIT", "weak_setup", msg)
            return DecisionOutcome(False, "WAIT", "weak_setup", msg)

        # 5) Final Deterministic Risk Gate Veto (AI CANNOT override RiskGate!)
        verdict = self.risk_gate.evaluate_entry(
            proposed_lots,
            open_positions,
            balance=balance,
            equity=equity,
            floating_pnl=floating_pnl,
            active_trade=active_trade,
            live_price=live_price,
            now=now,
        )
        if not verdict.allowed:
            self._log_decision("VETO", verdict.reason_code, verdict.message, side=chosen_signal.side)
            return DecisionOutcome(False, "VETO", verdict.reason_code, verdict.message)

        # 6) Approved by Strategy/AI + Decision Controller + Risk Gate
        self._log_decision(
            "AGREE",
            "approved",
            f"Trade approved: {chosen_signal.side.upper()} {chosen_signal.reason}",
            side=chosen_signal.side,
            price=live_price,
        )
        return DecisionOutcome(True, "AGREE", "approved", "Trade approved", signal=chosen_signal)
