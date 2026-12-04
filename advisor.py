"""Proactive Trade Advisor: gives reasoned mashwara on open trades, never auto-executes."""

from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any


@dataclass(frozen=True)
class AdviceItem:
    action: str  # "close" | "modify_tp" | "modify_sl" | "hold"
    message: str
    reason: str
    consequence: str
    suggested_value: float | None = None
    created_at: float = 0.0

    @property
    def requires_confirmation(self) -> bool:
        return self.action in ("close", "modify_tp", "modify_sl")


_AFFIRMATIVE_RE = re.compile(
    r"(?<!\w)(?:haan|han|hanji|ji|jee|yes|yeah|yep|ok|okay|"
    r"kar\s*do|kardo|kar\s*dein|kardein|kar\s*de|karde|"
    r"close\s*kar\s*do|trail\s*kar\s*do|train\s*kar\s*do|"
    r"badal\s*do|set\s*kar\s*do|apply\s*kar\s*do|update\s*kar\s*do|ok\s*kar\s*do|"
    r"theek\s*hai|thik\s*hai|chalo|bilkul|"
    r"ہاں|جی|کر\s*دو|کر\s*دیں|ٹریل\s*کر\s*دو|ٹرین\s*کر\s*دو|بند\s*کر\s*دو|ٹھیک\s*ہے|اوکے|بالکل)(?!\w)",
    re.IGNORECASE,
)
_NEGATIVE_RE = re.compile(
    r"(?<!\w)(?:nahi|nahin|na|mat|rehne\s*do|no|dont|don't|mat\s*karo|ruko|cancel|"
    r"نہیں|مت|رہنے\s*دو|رکو)(?!\w)",
    re.IGNORECASE,
)

_URDU_DIGITS_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_ACTION_VERB_RE = re.compile(
    r"(?<!\w)(?:kar\s*do|kardo|kar\s*dein|kardein|kar\s*de|karde|karo|"
    r"set|laga\s*do|laga\s*de|lagao|rakh\s*do|rakh\s*de|rakho|"
    r"badal\s*do|badlo|update|modify|change|move|close|band|apply|"
    r"کر\s*دو|کر\s*دیں|کر\s*دے|کرو|لگا\s*دو|لگا\s*دے|لگاؤ|رکھ\s*دو|بدل\s*دو|سیٹ|کلوز|بند)(?!\w)",
    re.IGNORECASE,
)
_QUESTION_INTENT_RE = re.compile(
    r"[?\u061F]|(?<!\w)(?:kya|kyun|kitna|kitni|kab|kahan|kidhar|konsi|kon\s*si|kaun\s*si|"
    r"batao|bata|check|sahi\s*hai|hoga|chahiye|کیا|کیوں|کتنا|کتنی|بتاؤ|بتا)(?!\w)",
    re.IGNORECASE,
)
_NUM_SL_CMD_RE = re.compile(
    r"(?:(?<!\w)(?:sl|stop\s*loss|ایس\s*ایل|اسٹاپ\s*لاس|ایسن)(?!\w))"
    r"[^\d.\n]{0,24}?(\d{3,5}(?:\.\d{1,3})?)",
    re.IGNORECASE,
)
_NUM_TP_CMD_RE = re.compile(
    r"(?:(?<!\w)(?:tp|take\s*profit|ٹی\s*پی|ٹیک\s*پرافٹ)(?!\w))"
    r"[^\d.]{0,24}?(\d{3,5}(?:\.\d{1,3})?)",
    re.IGNORECASE,
)
_TRAIL_SL_CMD_RE = re.compile(
    r"(?:(?<!\w)(?:sl|stop\s*loss|trailing|ایس\s*ایل|اسٹاپ\s*لاس|ایسن)(?!\w)[^\n]{0,24}"
    r"(?:trail|train|trailing|breakeven|break\s*even|cost\s*to\s*cost|entry|ٹریل|ٹرین|انٹری)|"
    r"(?:trail|train|trailing|breakeven|break\s*even|ٹریل|ٹرین)[^\n]{0,20}"
    r"(?:sl|stop\s*loss|ایس\s*ایل|اسٹاپ\s*لاس|ایسن|kar\s*do|kardo|karo|کر\s*دو|کرو))",
    re.IGNORECASE,
)
_CLOSE_TRADE_CMD_RE = re.compile(
    r"(?:(?<!\w)(?:trade|position|order|sell|buy|ٹریڈ|پوزیشن|آرڈر)(?!\w)[^\n]{0,24}"
    r"(?:close|band|کلوز|بند)|"
    r"(?<!\w)(?:close|کلوز)(?!\w)\s*(?:kar\s*do|kardo|kar\s*dein|karo|کر\s*دو|کرو))",
    re.IGNORECASE,
)


def _normalize_digits(text: str) -> str:
    return str(text or "").translate(_URDU_DIGITS_TRANS).strip()


def is_user_confirmation(text: str) -> bool:
    """Returns True only on clear positive confirmation without refusal words."""
    clean = _normalize_digits(text)
    if not clean or _NEGATIVE_RE.search(clean):
        return False
    return bool(_AFFIRMATIVE_RE.search(clean))


class TradingAdvisor:
    """Evaluates live open trades to offer reasoned mashwara; awaits user 'haan' before acting."""

    def __init__(self, config: dict[str, Any]) -> None:
        acfg = config.get("advisor", {})
        self.enabled = bool(acfg.get("enabled", True))
        self.auto_advise_open_trade = bool(acfg.get("auto_advise_open_trade", True))
        self.advise_interval_seconds = max(10.0, float(acfg.get("advise_interval_seconds", 35)))
        self.require_user_confirmation = bool(acfg.get("require_user_confirmation", True))

        self.pending_advice: AdviceItem | None = None
        self._last_advised_at: float = 0.0
        self._last_advice_sig: tuple[str, float | None] | None = None

    def clear_pending(self) -> None:
        self.pending_advice = None

    def analyze_open_trade(self, snapshot: dict[str, Any]) -> AdviceItem | None:
        """Builds reasoned advice purely from real live price, candles, levels, and open trade."""
        if not self.enabled:
            return None
        trade = snapshot.get("open_trade")
        price = snapshot.get("live_price")
        if not trade or price is None:
            return None

        live_px = float(price)
        side = str(trade.get("side", "")).lower()
        entry = trade.get("entry")
        tp = trade.get("tp")
        sl = trade.get("sl")
        if side not in ("buy", "sell") or entry is None:
            return None
        entry_f = float(entry)
        pnl = (live_px - entry_f) if side == "buy" else (entry_f - live_px)
        candles = list(snapshot.get("recent_m1") or [])
        last_col = candles[-1].get("col") if candles else ""
        prev_col = candles[-2].get("col") if len(candles) >= 2 else ""
        sups = [float(x) for x in (snapshot.get("support_levels") or [])]
        ress = [float(x) for x in (snapshot.get("resistance_levels") or [])]
        bias = str(snapshot.get("bias", "range")).lower()
        now = time.monotonic()

        # Case 1: Approaching opposing level while in profit with reversal candle -> suggest close
        if side == "buy" and pnl >= 1.2 and ress:
            nearest_r = min((r for r in ress if r >= live_px - 1.0), default=None)
            if nearest_r is not None and abs(nearest_r - live_px) <= 1.2 and last_col == "red":
                reason = f"resistance {nearest_r:.2f} par red candle ban rahi hai aur momentum kam ho raha hai"
                consequence = "agar close na kiya to reversal se maujooda profit wapas ja sakta hai"
                msg = (
                    f"Mera mashwara hai ye buy trade abhi {pnl:+.2f} points par close kar dein, kyunke {reason}; "
                    f"{consequence}. Kya main close kar doon?"
                )
                return AdviceItem("close", msg, reason, consequence, round(live_px, 2), now)

        if side == "sell" and pnl >= 1.2 and sups:
            nearest_s = max((s for s in sups if s <= live_px + 1.0), default=None)
            if nearest_s is not None and abs(live_px - nearest_s) <= 1.2 and last_col == "green":
                reason = f"support {nearest_s:.2f} par green rejection candle ban rahi hai aur selling pressure kam ho raha hai"
                consequence = "agar close na kiya to bounce se profit kam ho sakta hai"
                msg = (
                    f"Mera mashwara hai ye sell trade abhi {pnl:+.2f} points par close kar dein, kyunke {reason}; "
                    f"{consequence}. Kya main close kar doon?"
                )
                return AdviceItem("close", msg, reason, consequence, round(live_px, 2), now)

        # Case 2: Strong continuation with headroom -> suggest increasing TP (or trailing SL)
        if tp is not None and pnl >= 2.0:
            tp_f = float(tp)
            dist_to_tp = (tp_f - live_px) if side == "buy" else (live_px - tp_f)
            if 0 < dist_to_tp <= 1.5 and last_col == prev_col == ("green" if side == "buy" else "red"):
                new_tp = round(tp_f + 4.0 if side == "buy" else tp_f - 4.0, 2)
                reason = f"momentum tez hai aur lagatar do {last_col} candles ke saath breakout strong lag raha hai"
                consequence = "agar TP na badhaya to jaldi exit hokar aage ki rally miss ho sakti hai"
                msg = (
                    f"TP ko {tp_f:.2f} se badha kar {new_tp:.2f} par rakhna chahiye, kyunke {reason}; "
                    f"{consequence}. Haan bolein to TP update kar doon?"
                )
                return AdviceItem("modify_tp", msg, reason, consequence, new_tp, now)

            if sl is not None and not trade.get("trailing_on"):
                trail_sl = round(entry_f + pnl * 0.35 if side == "buy" else entry_f - pnl * 0.35, 2)
                improves = (trail_sl > float(sl)) if side == "buy" else (trail_sl < float(sl))
                meaningful = abs(trail_sl - float(sl)) >= 0.40
                if improves and meaningful:
                    reason = f"trade {pnl:+.2f} points profit mein hai aur trailing SL risk zero ke qareeb le aayega"
                    consequence = "agar SL trail na kiya to achanak spike profit ko loss mein badal sakti hai"
                    msg = (
                        f"SL ko {trail_sl:.2f} par trail kar lena behtar hai, kyunke {reason}; "
                        f"{consequence}. Kya main SL trail kar doon?"
                    )
                    return AdviceItem("modify_sl", msg, reason, consequence, trail_sl, now)

        # Case 3: In drawdown / moving toward SL -> warn user & explain options WITHOUT changing SL/TP
        if pnl <= -1.2:
            sl_txt = f"{float(sl):.2f}" if sl is not None else "open"
            reason = f"market abhi entry {entry_f:.2f} ke khilaf {pnl:.2f} points chal rahi hai jabke SL {sl_txt} par laga hai"
            consequence = "agar structure toot gaya to SL hit ho sakta hai, lekin main khud se SL/TP bilkul nahi badal raha"
            msg = (
                f"Khabardar: {reason}; {consequence}. "
                f"Mera mashwara hai structure dekh kar hold ya manual close ka faisla karein — kya main abhi close kar doon?"
            )
            return AdviceItem("close", msg, reason, consequence, round(live_px, 2), now)

        # Case 4: Healthy hold recommendation
        support_or_bias = bias if bias != "range" else "intraday structure"
        reason = f"price {live_px:.2f} par hai aur {support_or_bias} abhi trade ke haq mein pakka khada hai"
        consequence = "agar yahan jaldi close kar diya to target move miss ho sakta hai"
        msg = (
            f"Yahan trade close mat karein, thoda aur rukna chahiye kyunke {reason}; {consequence}."
        )
        return AdviceItem("hold", msg, reason, consequence, None, now)

    def maybe_proactive_advice(self, snapshot: dict[str, Any]) -> AdviceItem | None:
        if not self.enabled or not self.auto_advise_open_trade:
            return None
        now = time.monotonic()
        if (now - self._last_advised_at) < self.advise_interval_seconds:
            return None
        item = self.analyze_open_trade(snapshot)
        if item is None:
            return None
        sig = (item.action, item.suggested_value)
        if sig == self._last_advice_sig and (now - self._last_advised_at) < self.advise_interval_seconds * 2:
            return None
        self._last_advised_at = now
        self._last_advice_sig = sig
        if item.requires_confirmation:
            self.pending_advice = item
        return item

    @staticmethod
    def _has_open_position(engine: Any) -> bool:
        if getattr(engine, "active_trade", None) is not None:
            return True
        if getattr(engine, "manual_trades", None):
            return True
        term = getattr(engine, "terminal", None)
        if term is not None and bool(getattr(term, "is_live_terminal", False)):
            try:
                return bool(term.get_open_positions())
            except Exception:
                return False
        return False

    @staticmethod
    def _open_trade_context(engine: Any, snapshot: dict[str, Any] | None) -> tuple[Any, dict[str, Any] | None, float | None]:
        trade = getattr(engine, "active_trade", None)
        snap = snapshot or {}
        live_price = snap.get("live_price")
        if trade is not None:
            info = {
                "side": trade.side,
                "entry": float(trade.entry),
                "tp": float(trade.tp),
                "sl": float(trade.sl),
            }
            return trade, info, float(live_price) if live_price is not None else None
        open_tr = snap.get("open_trade")
        if isinstance(open_tr, dict) and open_tr.get("entry") is not None:
            return None, open_tr, float(live_price) if live_price is not None else None
        manuals = getattr(engine, "manual_trades", None) or []
        if manuals and isinstance(manuals[0], dict):
            return None, manuals[0], float(live_price) if live_price is not None else None
        return None, None, float(live_price) if live_price is not None else None

    @staticmethod
    def parse_direct_trade_command(text: str) -> tuple[str, float | None] | None:
        """Parses explicit non-question trade modification/close commands in Urdu/English."""
        clean = _normalize_digits(text)
        if not clean or _NEGATIVE_RE.search(clean) or _QUESTION_INTENT_RE.search(clean):
            return None
        low = clean.lower()
        if any(tok in low for tok in ("call band", "mic band", "voice band", "awaz band", "کال بند")):
            return None
        if not _ACTION_VERB_RE.search(clean):
            return None

        m_sl = _NUM_SL_CMD_RE.search(clean)
        if m_sl:
            try:
                val = float(m_sl.group(1))
                if 500.0 <= val <= 20000.0:
                    return ("modify_sl", round(val, 2))
            except ValueError:
                pass

        m_tp = _NUM_TP_CMD_RE.search(clean)
        if m_tp:
            try:
                val = float(m_tp.group(1))
                if 500.0 <= val <= 20000.0:
                    return ("modify_tp", round(val, 2))
            except ValueError:
                pass

        if _CLOSE_TRADE_CMD_RE.search(clean):
            return ("close", None)

        if _TRAIL_SL_CMD_RE.search(clean):
            if re.search(r"(?:breakeven|break\s*even|cost\s*to\s*cost|entry|انٹری)", clean, re.IGNORECASE):
                return ("breakeven_sl", None)
            return ("trail_sl", None)

        return None

    def execute_direct_command(
        self,
        user_text: str,
        engine: Any,
        *,
        snapshot: dict[str, Any] | None = None,
    ) -> str | None:
        """Executes explicit user commands (SL/TP change, SL trail, trade close) and verifies on broker."""
        parsed = self.parse_direct_trade_command(user_text)
        if parsed is None:
            return None
        cmd, val = parsed
        if not self._has_open_position(engine):
            return "Abhi Exness par koi open XAU trade nahi hai, is liye koi tabdeeli nahi ki."

        trade, info, live_px = self._open_trade_context(engine, snapshot)
        if cmd == "close":
            try:
                ok = engine.apply_confirmed_close(trade, user_confirmed=True, price=live_px)
                if ok:
                    self.pending_advice = None
                    self._last_advised_at = time.monotonic()
                    return "Aapke kehne par trade Exness par close kar di hai."
                return "Trade close nahi ho saki, Exness terminal par position verify nahi hui."
            except Exception as exc:
                return f"Trade close mein masla aaya: {exc}"

        if cmd == "modify_tp" and val is not None:
            try:
                ok = engine.apply_confirmed_tp_change(trade, val, user_confirmed=True)
                if ok:
                    self.pending_advice = None
                    self._last_advised_at = time.monotonic()
                    return f"Aapke kehne par TP {val:.2f} par Exness terminal mein update kar diya hai."
                return "TP Exness terminal par confirm nahi ho saka — dubara check karein."
            except Exception as exc:
                return f"TP update nahi ho saka: {exc}"

        if cmd == "modify_sl" and val is not None:
            try:
                ok = engine.apply_confirmed_sl_change(trade, val, user_confirmed=True)
                if ok:
                    self.pending_advice = None
                    self._last_advised_at = time.monotonic()
                    return f"Aapke kehne par SL {val:.2f} par Exness terminal mein set kar diya hai."
                return "SL Exness terminal par confirm nahi ho saka — dubara check karein."
            except Exception as exc:
                return f"SL update nahi ho saka: {exc}"

        if cmd in ("trail_sl", "breakeven_sl"):
            if info is None or info.get("entry") is None or live_px is None:
                return "Live price ya trade entry maloom nahi, is liye trailing SL calculate nahi ho saka."
            side = str(info.get("side", "")).lower()
            entry_f = float(info["entry"])
            cur_sl = float(info["sl"]) if info.get("sl") is not None else None
            if side not in ("buy", "sell"):
                return "Trade side (BUY/SELL) clear nahi hai, is liye trailing SL set nahi ho saka."
            pnl = (live_px - entry_f) if side == "buy" else (entry_f - live_px)
            if pnl < 0.50:
                return f"Trade abhi sirf {pnl:+.2f} points par hai, profit kam hone ki wajah se SL trail nahi ho sakta."
            target_sl = round(entry_f, 2) if cmd == "breakeven_sl" else round(
                entry_f + pnl * 0.35 if side == "buy" else entry_f - pnl * 0.35, 2
            )
            if cur_sl is not None:
                improves = (target_sl > cur_sl) if side == "buy" else (target_sl < cur_sl)
                if not improves:
                    return f"Maujooda SL {cur_sl:.2f} pehle hi calculated trailing {target_sl:.2f} se behtar hai."
            try:
                ok = engine.apply_confirmed_sl_change(trade, target_sl, user_confirmed=True)
                if ok:
                    self.pending_advice = None
                    self._last_advised_at = time.monotonic()
                    return f"Aapke kehne par SL {target_sl:.2f} par Exness terminal mein trail kar diya hai."
                return "SL Exness terminal par trail nahi ho saka — broker row update confirm nahi hui."
            except Exception as exc:
                return f"SL trail nahi ho saka: {exc}"

        return None

    def execute_confirmed_advice(
        self,
        user_text: str,
        engine: Any,
        *,
        live_price: float | None = None,
    ) -> str | None:
        """Executes pending advice ONLY when user explicitly says yes/haan; never self-executes."""
        item = self.pending_advice
        if item is None:
            return None
        if not is_user_confirmation(user_text):
            if _NEGATIVE_RE.search(_normalize_digits(user_text)):
                self.pending_advice = None
                self._last_advised_at = time.monotonic()
                return "Theek hai, main koi change nahi kar raha — trade apni asli TP aur SL ke saath chalti rahegi."
            return None

        if not self._has_open_position(engine):
            self.pending_advice = None
            return "Abhi koi open trade nahi hai, is liye koi tabdeeli nahi ki."

        trade = getattr(engine, "active_trade", None)
        self.pending_advice = None
        self._last_advised_at = time.monotonic()
        try:
            if item.action == "close":
                ok = engine.apply_confirmed_close(trade, user_confirmed=True, price=live_price)
                return (
                    "Aapke kehne par trade Exness par close kar di hai."
                    if ok
                    else "Trade close nahi ho saki, Exness terminal par position check karein."
                )
            if item.action == "modify_tp" and item.suggested_value is not None:
                ok = engine.apply_confirmed_tp_change(trade, item.suggested_value, user_confirmed=True)
                return (
                    f"Aapke kehne par TP {item.suggested_value:.2f} par Exness terminal mein update kar diya hai."
                    if ok
                    else "TP update Exness terminal par confirm nahi ho saka."
                )
            if item.action == "modify_sl" and item.suggested_value is not None:
                ok = engine.apply_confirmed_sl_change(trade, item.suggested_value, user_confirmed=True)
                return (
                    f"Aapke kehne par SL {item.suggested_value:.2f} par Exness terminal mein trail kar diya hai."
                    if ok
                    else "SL Exness terminal par confirm nahi ho saka — broker row par update nahi hua."
                )
        except Exception as exc:
            return f"Tabdeeli Exness terminal par apply nahi ho saki: {exc}"
        return None
