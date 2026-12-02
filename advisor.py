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
    r"\b(?:haan|han|hanji|ji|yes|yeah|yep|kar\s*do|close\s*kar\s*do|badal\s*do|ok\s*kar\s*do|theek\s*hai)\b",
    re.IGNORECASE,
)
_NEGATIVE_RE = re.compile(
    r"\b(?:nahi|na|mat|rehne\s*do|no|dont|don't|mat\s*karo|ruko)\b",
    re.IGNORECASE,
)


def is_user_confirmation(text: str) -> bool:
    """Returns True only on clear positive confirmation without refusal words."""
    clean = str(text or "").strip()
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
                if improves:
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
            if _NEGATIVE_RE.search(str(user_text or "")):
                self.pending_advice = None
                return "Theek hai, main koi change nahi kar raha — trade apni asli TP aur SL ke saath chalti rahegi."
            return None

        trade = getattr(engine, "active_trade", None)
        if trade is None:
            self.pending_advice = None
            return "Abhi koi bot trade active nahi hai, is liye koi tabdeeli nahi ki."

        self.pending_advice = None
        try:
            if item.action == "close":
                ok = engine.apply_confirmed_close(trade, user_confirmed=True, price=live_price)
                return "Aapke kehne par trade close kar di hai." if ok else "Trade close nahi ho saki, terminal check karein."
            if item.action == "modify_tp" and item.suggested_value is not None:
                ok = engine.apply_confirmed_tp_change(trade, item.suggested_value, user_confirmed=True)
                return f"Aapke kehne par TP {item.suggested_value:.2f} par update kar diya hai." if ok else "TP update nahi ho saka."
            if item.action == "modify_sl" and item.suggested_value is not None:
                ok = engine.apply_confirmed_sl_change(trade, item.suggested_value, user_confirmed=True)
                return f"Aapke kehne par SL {item.suggested_value:.2f} par trail kar diya hai." if ok else "SL trail nahi ho saka."
        except Exception as exc:
            return f"Tabdeeli mein masla aaya: {exc}"
        return None
