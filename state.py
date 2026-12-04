"""Panel aur agent engine ke darmiyan thread-safe shared state."""

from __future__ import annotations

import threading
from typing import Any


def format_lot(lots: float) -> str:
    """Formats lot sizes cleanly (2 decimals normally, 3 decimals for micro lots like 0.005)."""
    val = float(lots)
    if abs(val * 100.0 - round(val * 100.0)) > 1e-5:
        return f"{val:.3f}"
    return f"{val:.2f}"


class AgentState:
    """Qamar AI agent FX ki maujooda haalat ko thread-safe tareeqe se rakhta hai."""

    def __init__(self, config: dict[str, Any]) -> None:
        self._lock = threading.RLock()
        risk_cfg = config.get("risk", {})
        self._lots: dict[str, float] = {
            str(k): float(v) for k, v in risk_cfg.get("lots", {"Normal": 0.01}).items()
        }
        default_level = str(risk_cfg.get("level", "Normal"))
        if default_level not in self._lots:
            default_level = "Normal" if "Normal" in self._lots else next(iter(self._lots))
        self._risk_level: str = default_level

        vcfg = config.get("voice", {})
        tcfg = config.get("tts", {})
        self._voice_on: bool = bool(vcfg.get("enabled", True))
        self._advisor_voice_on: bool = bool(vcfg.get("advisor_voice_enabled", True))
        mic_def = vcfg.get("mic_default", None)
        if mic_def is not None:
            if isinstance(mic_def, bool):
                default_mic = mic_def
            else:
                default_mic = str(mic_def).strip().lower() in ("on", "true", "yes", "1")
        elif "mic_enabled" in vcfg:
            default_mic = bool(vcfg.get("mic_enabled", False))
        else:
            default_mic = False
        self._mic_on: bool = default_mic
        self._news_filter_on: bool = bool(config.get("news_filter", {}).get("enabled", True))
        self._ai_on: bool = bool(config.get("ai", {}).get("enabled", True))
        self._chat_open: bool = False
        self._selected_voice: str = str(tcfg.get("voice", "ur-PK-AsadNeural")).strip() or "ur-PK-AsadNeural"
        self._running: bool = False
        self._stop_requested: bool = False
        self._status: str = "Ready - Press START"
        self._last_message: str = self._status
        self._is_alert: bool = False
        self._trade_info: str = "No open trade"
        self._open_trades: list[dict[str, Any]] = []
        self._risk_locked: bool = False
        self._risk_lock_reason: str = ""
        self._rr_ratio: float = round(
            float(config.get("trading", {}).get("rr_ratio", config.get("strategy", {}).get("rr_ratio", 3.0))),
            2,
        )
        cl_cfg = risk_cfg.get("consecutive_losses", {})
        max_cl = int(cl_cfg.get("max_losses", risk_cfg.get("max_consecutive_losses", 3)))
        dl_usd = risk_cfg.get("daily_loss_limit_usd")
        dl_txt = "Limit unset" if dl_usd is None else (f"Daily -${float(dl_usd):.2f}" if float(dl_usd) > 0 else "Daily OFF")
        self._risk_summary: str = (
            f"Lagatar losses: 0/{max_cl} | Ratio: 1:{self._rr_ratio:g} | {dl_txt}"
        )
        self._audit_snapshot: dict[str, Any] = {}

    def risk_level(self) -> str:
        with self._lock:
            return self._risk_level

    def set_risk_level(self, level: str) -> None:
        with self._lock:
            self._risk_level = str(level)

    def current_lots(self) -> float:
        with self._lock:
            if self._risk_level in self._lots:
                return float(self._lots[self._risk_level])
            return float(self._lots.get("Normal", 0.01))

    def lots_map(self) -> dict[str, float]:
        with self._lock:
            return dict(self._lots)

    @property
    def voice_on(self) -> bool:
        with self._lock:
            return self._voice_on

    def set_voice(self, enabled: bool) -> None:
        with self._lock:
            self._voice_on = bool(enabled)

    @property
    def advisor_voice_on(self) -> bool:
        with self._lock:
            return self._advisor_voice_on

    def set_advisor_voice(self, enabled: bool) -> None:
        with self._lock:
            self._advisor_voice_on = bool(enabled)

    @property
    def mic_on(self) -> bool:
        with self._lock:
            return self._mic_on

    def set_mic(self, enabled: bool) -> None:
        with self._lock:
            self._mic_on = bool(enabled)

    @property
    def news_filter_on(self) -> bool:
        with self._lock:
            return self._news_filter_on

    def set_news_filter(self, enabled: bool) -> None:
        with self._lock:
            self._news_filter_on = bool(enabled)

    @property
    def ai_on(self) -> bool:
        with self._lock:
            return self._ai_on

    def set_ai(self, enabled: bool) -> None:
        with self._lock:
            self._ai_on = bool(enabled)

    @property
    def chat_open(self) -> bool:
        with self._lock:
            return self._chat_open

    def set_chat_open(self, enabled: bool) -> None:
        with self._lock:
            self._chat_open = bool(enabled)

    @property
    def selected_voice(self) -> str:
        with self._lock:
            return self._selected_voice

    def set_selected_voice(self, voice_id: str) -> None:
        cleaned = str(voice_id or "").strip()
        if cleaned:
            with self._lock:
                self._selected_voice = cleaned

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def set_running(self, value: bool) -> None:
        with self._lock:
            self._running = bool(value)

    @property
    def stop_requested(self) -> bool:
        with self._lock:
            return self._stop_requested

    def request_stop(self) -> None:
        with self._lock:
            self._stop_requested = True

    def clear_stop(self) -> None:
        with self._lock:
            self._stop_requested = False

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def last_message(self) -> str:
        with self._lock:
            return self._last_message

    @property
    def is_alert(self) -> bool:
        with self._lock:
            return self._is_alert

    def set_status(self, text: str, *, is_alert: bool = False) -> None:
        with self._lock:
            self._status = str(text)
            self._last_message = str(text)
            self._is_alert = bool(is_alert)

    @property
    def trade_info(self) -> str:
        with self._lock:
            return self._trade_info

    def set_trade_info(self, text: str) -> None:
        with self._lock:
            self._trade_info = str(text)

    @property
    def open_trades(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._open_trades]

    def set_open_trades(self, trades: list[dict[str, Any]]) -> None:
        with self._lock:
            self._open_trades = [dict(item) for item in trades]

    @property
    def risk_locked(self) -> bool:
        with self._lock:
            return self._risk_locked

    @property
    def risk_lock_reason(self) -> str:
        with self._lock:
            return self._risk_lock_reason

    @property
    def risk_summary(self) -> str:
        with self._lock:
            return self._risk_summary

    @property
    def rr_ratio(self) -> float:
        with self._lock:
            return self._rr_ratio

    def set_rr_ratio(self, ratio: float) -> None:
        with self._lock:
            self._rr_ratio = round(float(ratio), 2)

    def set_risk_status(
        self,
        *,
        locked: bool,
        reason: str = "",
        summary: str = "",
    ) -> None:
        with self._lock:
            self._risk_locked = bool(locked)
            self._risk_lock_reason = str(reason or "")
            if summary:
                self._risk_summary = str(summary)

    @property
    def audit_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._audit_snapshot)

    def set_audit_snapshot(self, snapshot: dict[str, Any]) -> None:
        with self._lock:
            self._audit_snapshot = dict(snapshot or {})
