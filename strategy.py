"""Trading strategies: Institutional Liquidity Trap (Dual-Zone) aur Same Level Rule."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Candle:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float

    @property
    def color(self) -> str:
        if self.close > self.open:
            return "green"
        if self.close < self.open:
            return "red"
        return "doji"

    @property
    def body_high(self) -> float:
        return max(self.open, self.close)

    @property
    def body_low(self) -> float:
        return min(self.open, self.close)


@dataclass(frozen=True)
class Level:
    kind: str  # "support" | "resistance"
    price: float
    start_idx: int
    end_idx: int
    candle_count: int


@dataclass(frozen=True)
class DualZone:
    """Wick + Body dual-boundary institutional zone with exact half-wick midpoint."""

    kind: str  # "support" | "resistance"
    body_line: float  # Order Fill Threshold
    wick_line: float  # Stop Sweep Threshold
    start_idx: int
    end_idx: int
    candle_count: int

    @property
    def half_wick(self) -> float:
        """Exact midpoint between candle body boundary and extreme wick tip."""
        return round((float(self.body_line) + float(self.wick_line)) / 2.0, 3)


@dataclass(frozen=True)
class WickTrendline:
    """Color-irrelevant Anchor 1 -> Anchor 2 extreme-wick trendline for 3rd-test liquidity traps."""

    kind: str  # "support" | "resistance"
    idx1: int
    price1: float
    idx2: int
    price2: float

    def value_at(self, idx: int) -> float:
        if self.idx2 == self.idx1:
            return float(self.price2)
        slope = (self.price2 - self.price1) / float(self.idx2 - self.idx1)
        return float(self.price1) + slope * float(idx - self.idx1)


@dataclass(frozen=True)
class TrapSignal:
    side: str  # "buy" | "sell"
    level_kind: str
    level_price: float
    setup_idx: int
    tp: float
    sl: float
    reason: str
    swift_exit_candles: int = 0
    stagnation_exit_candles: int = 0


def is_fflc_chop(candles: list[Candle], *, min_window: int = 4) -> bool:
    """
    Detects FFLC (alternating single-candle R-G-R-G noise with no consecutive same-color pairs)
    so horizontal structural levels and continuation breakouts skip unconfirmed chop.
    """
    if len(candles) < min_window:
        return False
    tail = [c.color for c in candles[-min_window:]]
    if any(c not in ("green", "red") for c in tail):
        return False
    return all(tail[i] != tail[i - 1] for i in range(1, len(tail)))


def _same_color_runs(candles: list[Candle]) -> list[tuple[str, int, int]]:
    """Consecutive green/red candle runs: [(color, start_idx, end_idx), ...]."""
    runs: list[tuple[str, int, int]] = []
    run_color: str | None = None
    run_start = 0
    for idx, candle in enumerate(candles):
        c = candle.color
        if c not in ("green", "red"):
            if run_color is not None:
                runs.append((run_color, run_start, idx - 1))
                run_color = None
            continue
        if c == run_color:
            continue
        if run_color is not None:
            runs.append((run_color, run_start, idx - 1))
        run_color = c
        run_start = idx
    if run_color is not None:
        runs.append((run_color, run_start, len(candles) - 1))
    return runs


def aggregate_candles(candles: list[Candle], minutes: int) -> list[Candle]:
    """Aggregates 1m candles into higher-timeframe OHLC candles (e.g. M5, M15, H1)."""
    if minutes <= 1:
        return list(candles)
    bucket_sec = minutes * 60
    grouped: list[Candle] = []
    cur_bucket: int | None = None
    cur_items: list[Candle] = []

    for c in candles:
        epoch = int(c.timestamp.timestamp())
        b = epoch - (epoch % bucket_sec)
        if cur_bucket is None or b == cur_bucket:
            cur_bucket = b
            cur_items.append(c)
        else:
            grouped.append(
                Candle(
                    timestamp=datetime.fromtimestamp(cur_bucket, tz=cur_items[0].timestamp.tzinfo),
                    open=cur_items[0].open,
                    high=max(x.high for x in cur_items),
                    low=min(x.low for x in cur_items),
                    close=cur_items[-1].close,
                )
            )
            cur_bucket = b
            cur_items = [c]

    if cur_items and cur_bucket is not None:
        grouped.append(
            Candle(
                timestamp=datetime.fromtimestamp(cur_bucket, tz=cur_items[0].timestamp.tzinfo),
                open=cur_items[0].open,
                high=max(x.high for x in cur_items),
                low=min(x.low for x in cur_items),
                close=cur_items[-1].close,
            )
        )
    return grouped


def detect_macro_bias(candles: list[Candle]) -> str:
    """Determines macro market condition ('uptrend', 'downtrend', or 'range') via pure pivots."""
    levels = detect_levels(candles, min_candles=2)
    supports = [l.price for l in levels if l.kind == "support"]
    resistances = [l.price for l in levels if l.kind == "resistance"]
    if len(supports) >= 2 and len(resistances) >= 2:
        if resistances[-1] > resistances[-2] and supports[-1] > supports[-2]:
            return "uptrend"
        if resistances[-1] < resistances[-2] and supports[-1] < supports[-2]:
            return "downtrend"
    return "range"


def detect_levels(candles: list[Candle], min_candles: int = 2) -> list[Level]:
    """
    Turning points ki pehli 2+ same-colour candles se alternating S/R levels nikalta hai.
    - 2+ green candles -> support (low par)
    - 2+ red candles -> resistance (high par)
    - 1 candle se level nahi lagta; levels baari baari (alternate) bante hain.
    """
    if min_candles < 2:
        min_candles = 2
    levels: list[Level] = []
    expected_kind: str | None = None

    for color, start_idx, end_idx in _same_color_runs(candles):
        count = end_idx - start_idx + 1
        if count < min_candles:
            continue
        kind = "support" if color == "green" else "resistance"
        if expected_kind is not None and kind != expected_kind:
            continue

        segment = candles[start_idx : end_idx + 1]
        price = (
            min(c.low for c in segment)
            if kind == "support"
            else max(c.high for c in segment)
        )
        levels.append(
            Level(
                kind=kind,
                price=round(float(price), 3),
                start_idx=start_idx,
                end_idx=end_idx,
                candle_count=count,
            )
        )
        expected_kind = "resistance" if kind == "support" else "support"

    return levels


def detect_dual_zones(candles: list[Candle], min_candles: int = 2) -> list[DualZone]:
    """Builds Dual-Boundary (wick_line + body_line) zones from turning points."""
    levels = detect_levels(candles, min_candles=min_candles)
    zones: list[DualZone] = []
    for lvl in levels:
        # Include the adjacent pivot peak/trough candle if it extends the turning extreme
        ext_start = max(0, lvl.start_idx - 1) if lvl.start_idx > 0 else lvl.start_idx
        segment = candles[lvl.start_idx : lvl.end_idx + 1]
        ext_segment = candles[ext_start : lvl.end_idx + 1]
        if lvl.kind == "resistance":
            wick_line = max(c.high for c in ext_segment)
            body_line = max(c.body_high for c in segment)
            if ext_segment[0].high > max(c.high for c in segment):
                body_line = max(body_line, ext_segment[0].body_high)
            body_line = min(body_line, wick_line)
        else:
            wick_line = min(c.low for c in ext_segment)
            body_line = min(c.body_low for c in segment)
            if ext_segment[0].low < min(c.low for c in segment):
                body_line = min(body_line, ext_segment[0].body_low)
            body_line = max(body_line, wick_line)

        zones.append(
            DualZone(
                kind=lvl.kind,
                body_line=round(float(body_line), 3),
                wick_line=round(float(wick_line), 3),
                start_idx=lvl.start_idx,
                end_idx=lvl.end_idx,
                candle_count=lvl.candle_count,
            )
        )
    return zones


def _nearest_opposite_level(
    levels: list[Level],
    target_kind: str,
    before_idx: int,
    price_cmp: Any,
) -> Level | None:
    for lvl in reversed(levels):
        if lvl.kind == target_kind and lvl.end_idx < before_idx and price_cmp(lvl.price):
            return lvl
    return None


def _check_resistance_trap(
    candles: list[Candle],
    levels: list[Level],
    res: Level,
    live_price: float,
    *,
    level_tolerance: float,
    breakout_buffer: float,
    crowd_sl_buffer: float,
    min_tp_distance: float,
    consumed_keys: set[tuple[int, int]],
) -> tuple[TrapSignal | None, tuple[int, int] | None]:
    if live_price < res.price + breakout_buffer:
        return None, None

    tp = round(res.price + crowd_sl_buffer, 2)
    if tp - live_price < min_tp_distance:
        return None, None

    for setup_idx in range(len(candles) - 1, res.end_idx, -1):
        key = (res.end_idx, setup_idx)
        if key in consumed_keys:
            continue

        c = candles[setup_idx]
        if c.color != "red":
            continue
        if c.high < res.price - level_tolerance:
            continue
        if c.close > res.price + level_tolerance:
            continue

        lookback_start = max(res.end_idx, setup_idx - 5)
        recent_before = candles[lookback_start:setup_idx]
        if not recent_before or min(x.low for x in recent_before) >= res.price - level_tolerance:
            continue
        if candles[setup_idx - 1].close > res.price + level_tolerance:
            continue

        sup = _nearest_opposite_level(levels, "support", setup_idx, lambda p: p < res.price)
        if sup is None:
            continue
        sl = round(sup.price, 2)
        if sl >= live_price:
            continue

        after_setup = candles[setup_idx + 1 :]
        if any(x.low <= sl for x in after_setup):
            continue

        return (
            TrapSignal(
                side="buy",
                level_kind="resistance",
                level_price=res.price,
                setup_idx=setup_idx,
                tp=tp,
                sl=sl,
                reason=f"same-level-resistance-trap@{res.price:.2f}",
            ),
            key,
        )
    return None, None


def _check_support_trap(
    candles: list[Candle],
    levels: list[Level],
    sup: Level,
    live_price: float,
    *,
    level_tolerance: float,
    breakout_buffer: float,
    crowd_sl_buffer: float,
    min_tp_distance: float,
    consumed_keys: set[tuple[int, int]],
) -> tuple[TrapSignal | None, tuple[int, int] | None]:
    if live_price > sup.price - breakout_buffer:
        return None, None

    tp = round(sup.price - crowd_sl_buffer, 2)
    if live_price - tp < min_tp_distance:
        return None, None

    for setup_idx in range(len(candles) - 1, sup.end_idx, -1):
        key = (sup.end_idx, setup_idx)
        if key in consumed_keys:
            continue

        c = candles[setup_idx]
        if c.color != "green":
            continue
        if c.low > sup.price + level_tolerance:
            continue
        if c.close < sup.price - level_tolerance:
            continue

        lookback_start = max(sup.end_idx, setup_idx - 5)
        recent_before = candles[lookback_start:setup_idx]
        if not recent_before or max(x.high for x in recent_before) <= sup.price + level_tolerance:
            continue
        if candles[setup_idx - 1].close < sup.price - level_tolerance:
            continue

        res = _nearest_opposite_level(levels, "resistance", setup_idx, lambda p: p > sup.price)
        if res is None:
            continue
        sl = round(res.price, 2)
        if sl <= live_price:
            continue

        after_setup = candles[setup_idx + 1 :]
        if any(x.high >= sl for x in after_setup):
            continue

        return (
            TrapSignal(
                side="sell",
                level_kind="support",
                level_price=sup.price,
                setup_idx=setup_idx,
                tp=tp,
                sl=sl,
                reason=f"same-level-support-trap@{sup.price:.2f}",
            ),
            key,
        )
    return None, None


def detect_trap_signal(
    candles: list[Candle],
    levels: list[Level],
    current_price: float | None = None,
    *,
    level_tolerance: float = 0.50,
    breakout_buffer: float = 0.15,
    crowd_sl_buffer: float = 2.00,
    min_tp_distance: float = 0.50,
    consumed_keys: set[tuple[int, int]] | None = None,
) -> tuple[TrapSignal | None, tuple[int, int] | None]:
    """Same Level Rule: resistance trap -> BUY, support trap -> SELL."""
    if not candles or not levels:
        return None, None

    live_price = float(current_price if current_price is not None else candles[-1].close)
    used = consumed_keys if consumed_keys is not None else set()

    for lvl in reversed(levels):
        if lvl.kind == "resistance":
            sig, key = _check_resistance_trap(
                candles, levels, lvl, live_price,
                level_tolerance=level_tolerance,
                breakout_buffer=breakout_buffer,
                crowd_sl_buffer=crowd_sl_buffer,
                min_tp_distance=min_tp_distance,
                consumed_keys=used,
            )
        else:
            sig, key = _check_support_trap(
                candles, levels, lvl, live_price,
                level_tolerance=level_tolerance,
                breakout_buffer=breakout_buffer,
                crowd_sl_buffer=crowd_sl_buffer,
                min_tp_distance=min_tp_distance,
                consumed_keys=used,
            )
        if sig is not None:
            return sig, key

    return None, None


def _build_asymmetrical_tp_sl(
    side: str,
    entry: float,
    extreme_wick: float,
    *,
    sl_wick_buffer: float,
    min_sl_distance: float,
    max_sl_distance: float,
    rr_ratio: float,
) -> tuple[float, float] | None:
    """Places SL beyond sweep/reaction extreme wick, enforces max risk ceiling, computes 1:5+ TP."""
    if side == "sell":
        raw_sl = extreme_wick + sl_wick_buffer
        sl_dist = raw_sl - entry
        if sl_dist <= 0 or sl_dist > max_sl_distance:
            return None
        if sl_dist < min_sl_distance:
            sl_dist = min_sl_distance
            raw_sl = entry + sl_dist
        tp = round(entry - sl_dist * rr_ratio, 2)
        return tp, round(raw_sl, 2)

    raw_sl = extreme_wick - sl_wick_buffer
    sl_dist = entry - raw_sl
    if sl_dist <= 0 or sl_dist > max_sl_distance:
        return None
    if sl_dist < min_sl_distance:
        sl_dist = min_sl_distance
        raw_sl = entry - sl_dist
    tp = round(entry + sl_dist * rr_ratio, 2)
    return tp, round(raw_sl, 2)


def _select_pattern_tp_sl(
    side: str,
    entry: float,
    primary_extreme: float,
    local_extreme: float,
    *,
    sl_wick_buffer: float,
    min_sl_distance: float,
    max_sl_distance: float,
    rr_ratio: float,
) -> tuple[float, float] | None:
    """Prefers macro pattern extreme SL, falling back to local trigger swing inside max risk ceiling."""
    tp_sl = _build_asymmetrical_tp_sl(
        side,
        entry,
        primary_extreme,
        sl_wick_buffer=sl_wick_buffer,
        min_sl_distance=min_sl_distance,
        max_sl_distance=max_sl_distance,
        rr_ratio=rr_ratio,
    )
    if tp_sl is not None:
        return tp_sl
    return _build_asymmetrical_tp_sl(
        side,
        entry,
        local_extreme,
        sl_wick_buffer=sl_wick_buffer,
        min_sl_distance=min_sl_distance,
        max_sl_distance=max_sl_distance,
        rr_ratio=rr_ratio,
    )


def _collect_boundary_anchors(
    candles: list[Candle],
    zones: list[DualZone],
    kind: str,
    last_idx: int,
    *,
    max_lookback: int = 60,
    min_gap_before_end: int = 3,
) -> list[tuple[int, float]]:
    """Returns deduplicated structural high ('resistance') or low ('support') anchors, newest first."""
    start_bound = max(0, last_idx - max_lookback)
    candidates: list[tuple[int, float]] = []
    seen: set[tuple[int, float]] = set()

    for z in reversed(zones):
        if z.kind != kind or z.end_idx >= last_idx - min_gap_before_end:
            continue
        seg = candles[z.start_idx : z.end_idx + 1]
        if not seg:
            continue
        if kind == "resistance":
            idx = max(range(z.start_idx, z.end_idx + 1), key=lambda i: candles[i].high)
            price = float(z.wick_line)
        else:
            idx = min(range(z.start_idx, z.end_idx + 1), key=lambda i: candles[i].low)
            price = float(z.wick_line)
        key = (idx, round(price, 3))
        if idx >= start_bound and key not in seen:
            seen.add(key)
            candidates.append((idx, price))

    for i in range(last_idx - min_gap_before_end, start_bound - 1, -1):
        w_start = max(0, i - 2)
        w_end = min(last_idx, i + 3)
        window = candles[w_start:w_end]
        if not window:
            continue
        if kind == "resistance":
            price = float(candles[i].high)
            if price < max(c.high for c in window):
                continue
        else:
            price = float(candles[i].low)
            if price > min(c.low for c in window):
                continue
        key = (i, round(price, 3))
        if key not in seen:
            seen.add(key)
            candidates.append((i, price))

    return candidates


def _find_w_pattern_state(
    candles: list[Candle],
    zones: list[DualZone],
    last_idx: int,
    *,
    level_tolerance: float,
    breakout_buffer: float,
    min_swing_size: float,
) -> tuple[str | None, float | None, int | None, float | None]:
    """
    Detects Bullish Double-Sweep W-Pattern:
      H_key -> L1 -> H_mid (50%-92% retracement) -> L2 (deliberate gap > L1) -> H_key test/breach.
    Returns ('breach'|'pending'|None, h_key, i_h0, l2).
    """
    last_c = candles[last_idx]
    anchors = _collect_boundary_anchors(candles, zones, "resistance", last_idx, min_gap_before_end=4)
    pending_hit: tuple[str, float, int, float] | None = None

    for i_h0, h_key in anchors:
        if last_idx - i_h0 < 4:
            continue
        # Scan candidate intermediate bounce peaks H_mid after L1 and before L2.
        for i_hmid in range(last_idx - 2, i_h0 + 1, -1):
            pre_bounce = candles[i_h0 + 1 : i_hmid]
            post_bounce = candles[i_hmid + 1 : last_idx]
            if not pre_bounce or not post_bounce:
                continue

            l1 = min(c.low for c in pre_bounce)
            swing = h_key - l1
            if swing < min_swing_size:
                continue

            h_mid = candles[i_hmid].high
            retrace = (h_mid - l1) / swing
            if not (0.50 <= retrace <= 0.94) or h_mid > h_key - 0.05:
                continue

            i_l2_rel = min(range(len(post_bounce)), key=lambda k: post_bounce[k].low)
            i_l2 = i_hmid + 1 + i_l2_rel
            l2 = float(candles[i_l2].low)

            # Deliberate structural gap above L1 while still forming a real second dip.
            if l2 < l1 + 0.05 or (l2 - l1) > 0.45 * swing:
                continue
            if (h_mid - l2) < 0.40 * (h_mid - l1):
                continue

            # H_key must not have already broken/closed prior to the final leg.
            if any(c.close > h_key + breakout_buffer for c in candles[i_h0 + 1 : i_l2 + 1]):
                continue

            after_l2 = candles[i_l2 + 1 : last_idx]
            if any(c.close > h_key + breakout_buffer for c in after_l2):
                continue

            if last_c.color == "green" and last_c.close > h_key + breakout_buffer:
                return "breach", h_key, i_h0, l2

            test_window = candles[i_l2 + 1 : last_idx + 1]
            near_tol = max(level_tolerance, 0.15 * swing)
            if test_window and max(c.high for c in test_window) >= h_key - near_tol and last_c.close >= l2 + 0.50 * (h_key - l2):
                if pending_hit is None:
                    pending_hit = ("pending", h_key, i_h0, l2)

    return pending_hit if pending_hit is not None else (None, None, None, None)


def _find_m_pattern_state(
    candles: list[Candle],
    zones: list[DualZone],
    last_idx: int,
    *,
    level_tolerance: float,
    breakout_buffer: float,
    min_swing_size: float,
) -> tuple[str | None, float | None, int | None, float | None]:
    """
    Detects Bearish Double-Sweep M-Pattern:
      L_key -> H1 -> L_mid (>50% retracement) -> H2 (retest near/above H1) -> L_key test/breach.
    Returns ('breach'|'pending'|None, l_key, i_l0, h2).
    """
    last_c = candles[last_idx]
    anchors = _collect_boundary_anchors(candles, zones, "support", last_idx, min_gap_before_end=4)
    pending_hit: tuple[str, float, int, float] | None = None

    for i_l0, l_key in anchors:
        if last_idx - i_l0 < 4:
            continue
        for i_lmid in range(last_idx - 2, i_l0 + 1, -1):
            pre_pullback = candles[i_l0 + 1 : i_lmid]
            post_pullback = candles[i_lmid + 1 : last_idx]
            if not pre_pullback or not post_pullback:
                continue

            h1 = max(c.high for c in pre_pullback)
            swing = h1 - l_key
            if swing < min_swing_size:
                continue

            l_mid = candles[i_lmid].low
            retrace = (h1 - l_mid) / swing
            if not (0.50 <= retrace <= 0.94) or l_mid < l_key + 0.05:
                continue

            i_h2_rel = max(range(len(post_pullback)), key=lambda k: post_pullback[k].high)
            i_h2 = i_lmid + 1 + i_h2_rel
            h2 = float(candles[i_h2].high)

            if h2 < h1 - max(level_tolerance, 0.25 * swing):
                continue
            if (h2 - l_mid) < 0.40 * (h1 - l_mid):
                continue

            if any(c.close < l_key - breakout_buffer for c in candles[i_l0 + 1 : i_h2 + 1]):
                continue

            after_h2 = candles[i_h2 + 1 : last_idx]
            if any(c.close < l_key - breakout_buffer for c in after_h2):
                continue

            if last_c.color == "red" and last_c.close < l_key - breakout_buffer:
                return "breach", l_key, i_l0, h2

            test_window = candles[i_h2 + 1 : last_idx + 1]
            near_tol = max(level_tolerance, 0.15 * swing)
            if test_window and min(c.low for c in test_window) <= l_key + near_tol and last_c.close <= h2 - 0.50 * (h2 - l_key):
                if pending_hit is None:
                    pending_hit = ("pending", l_key, i_l0, h2)

    return pending_hit if pending_hit is not None else (None, None, None, None)


def _detect_single_sweep_v_or_a(
    candles: list[Candle],
    zones: list[DualZone],
    entry: float,
    last_idx: int,
    *,
    w_state: str | None,
    w_level: float | None,
    m_state: str | None,
    m_level: float | None,
    level_tolerance: float,
    sl_wick_buffer: float,
    min_sl_distance: float,
    max_sl_distance: float,
    rr_ratio: float,
    swift_exit_candles: int,
    min_swing_size: float,
    used: set[tuple[str, int, int]],
) -> tuple[TrapSignal | None, tuple[str, int, int] | None]:
    """
    Single-Sweep V-Pattern & A-Pattern:
    - V-Pattern (BUY): Decline to support -> sharp rally to R -> single non-breaching RED candle -> BUY.
    - A-Pattern (SELL): Rally to resistance -> sharp drop to S -> single non-breaching GREEN candle -> SELL.
    Strictly suppressed if a Double-Sweep W/M false-rejection trap is pending at that boundary.
    """
    if last_idx < 3:
        return None, None

    last_c = candles[last_idx]
    prev_c = candles[last_idx - 1]
    no_breach_tol = 0.05

    # --- V-Pattern (Bullish Single-Sweep) ---
    if last_c.color == "red" and prev_c.color == "green":
        res_anchors = _collect_boundary_anchors(candles, zones, "resistance", last_idx, min_gap_before_end=2)
        for i_r, r_level in res_anchors:
            key_v = ("V", i_r, last_idx)
            if key_v in used:
                continue
            if w_state == "pending" and w_level is not None and abs(w_level - r_level) <= max(level_tolerance, 0.50):
                continue

            mid_slice = candles[i_r + 1 : last_idx]
            if len(mid_slice) < 2:
                continue
            s_low = min(c.low for c in mid_slice)
            swing = r_level - s_low
            if swing < min_swing_size:
                continue
            touch_tol = min(level_tolerance, 0.40 * swing)
            if last_c.high < r_level - touch_tol or last_c.high > r_level + no_breach_tol or last_c.close > r_level:
                continue
            # Resistance boundary must remain unbreached across the bounce until this bait candle.
            if any(c.high > r_level + no_breach_tol for c in mid_slice):
                continue

            local_low = min(prev_c.low, last_c.low)
            tp_sl = _select_pattern_tp_sl(
                "buy",
                entry,
                s_low,
                local_low,
                sl_wick_buffer=sl_wick_buffer,
                min_sl_distance=min_sl_distance,
                max_sl_distance=max_sl_distance,
                rr_ratio=rr_ratio,
            )
            if tp_sl is not None:
                return (
                    TrapSignal(
                        side="buy",
                        level_kind="resistance",
                        level_price=round(r_level, 2),
                        setup_idx=last_idx,
                        tp=tp_sl[0],
                        sl=tp_sl[1],
                        reason=f"v-pattern-sweep-buy@{r_level:.2f}",
                        swift_exit_candles=swift_exit_candles,
                    ),
                    key_v,
                )

    # --- A-Pattern (Bearish Single-Sweep) ---
    if last_c.color == "green" and prev_c.color == "red":
        sup_anchors = _collect_boundary_anchors(candles, zones, "support", last_idx, min_gap_before_end=2)
        for i_s, s_level in sup_anchors:
            key_a = ("A_SWEEP", i_s, last_idx)
            if key_a in used:
                continue
            if m_state == "pending" and m_level is not None and abs(m_level - s_level) <= max(level_tolerance, 0.50):
                continue

            mid_slice = candles[i_s + 1 : last_idx]
            if len(mid_slice) < 2:
                continue
            r_high = max(c.high for c in mid_slice)
            swing = r_high - s_level
            if swing < min_swing_size:
                continue
            touch_tol = min(level_tolerance, 0.40 * swing)
            if last_c.low > s_level + touch_tol or last_c.low < s_level - no_breach_tol or last_c.close < s_level:
                continue
            if any(c.low < s_level - no_breach_tol for c in mid_slice):
                continue

            local_high = max(prev_c.high, last_c.high)
            tp_sl = _select_pattern_tp_sl(
                "sell",
                entry,
                r_high,
                local_high,
                sl_wick_buffer=sl_wick_buffer,
                min_sl_distance=min_sl_distance,
                max_sl_distance=max_sl_distance,
                rr_ratio=rr_ratio,
            )
            if tp_sl is not None:
                return (
                    TrapSignal(
                        side="sell",
                        level_kind="support",
                        level_price=round(s_level, 2),
                        setup_idx=last_idx,
                        tp=tp_sl[0],
                        sl=tp_sl[1],
                        reason=f"a-pattern-sweep-sell@{s_level:.2f}",
                        swift_exit_candles=swift_exit_candles,
                    ),
                    key_a,
                )

    return None, None


def detect_wick_trendlines(
    candles: list[Candle],
    *,
    min_anchor_gap: int = 2,
    max_lookback: int = 60,
    tolerance: float = 0.25,
    pre_test_slack: int = 3,
) -> list[WickTrendline]:
    """
    Constructs Dual-Point Anchor trendlines using extreme candle wicks regardless of candle color.
    Connects Anchor 1 -> Anchor 2 across recent unsevered swing pivots for 3rd-test monitoring.
    """
    n = len(candles)
    if n < 5:
        return []

    start_idx = max(0, n - max_lookback)
    pivot_end = n - 2  # leave room for return + 3rd test
    res_pivots: list[tuple[int, float]] = []
    sup_pivots: list[tuple[int, float]] = []

    for i in range(start_idx, pivot_end):
        left_ok_h = i == 0 or candles[i].high >= candles[i - 1].high
        right_ok_h = candles[i].high > candles[i + 1].high
        if left_ok_h and right_ok_h:
            res_pivots.append((i, float(candles[i].high)))

        left_ok_l = i == 0 or candles[i].low <= candles[i - 1].low
        right_ok_l = candles[i].low < candles[i + 1].low
        if left_ok_l and right_ok_l:
            sup_pivots.append((i, float(candles[i].low)))

    lines: list[WickTrendline] = []
    pre_test_end = max(0, n - pre_test_slack)

    # Pair recent pivots Anchor 1 -> Anchor 2 (newest Anchor 2 first)
    for idx_b in range(len(res_pivots) - 1, 0, -1):
        i2, p2 = res_pivots[idx_b]
        for idx_a in range(idx_b - 1, -1, -1):
            i1, p1 = res_pivots[idx_a]
            if i2 - i1 < min_anchor_gap:
                continue
            cand = WickTrendline("resistance", i1, p1, i2, p2)
            broken = any(
                candles[k].close > cand.value_at(k) + tolerance
                or candles[k].high > cand.value_at(k) + tolerance * 1.5
                for k in range(i1 + 1, i2)
            )
            if not broken and pre_test_end > i2 + 1:
                broken = any(
                    candles[k].close > cand.value_at(k) + tolerance
                    for k in range(i2 + 1, pre_test_end)
                )
            if not broken:
                lines.append(cand)
                break

    for idx_b in range(len(sup_pivots) - 1, 0, -1):
        i2, p2 = sup_pivots[idx_b]
        for idx_a in range(idx_b - 1, -1, -1):
            i1, p1 = sup_pivots[idx_a]
            if i2 - i1 < min_anchor_gap:
                continue
            cand = WickTrendline("support", i1, p1, i2, p2)
            broken = any(
                candles[k].close < cand.value_at(k) - tolerance
                or candles[k].low < cand.value_at(k) - tolerance * 1.5
                for k in range(i1 + 1, i2)
            )
            if not broken and pre_test_end > i2 + 1:
                broken = any(
                    candles[k].close < cand.value_at(k) - tolerance
                    for k in range(i2 + 1, pre_test_end)
                )
            if not broken:
                lines.append(cand)
                break

    return lines


def _detect_double_trap_trendlines(
    candles: list[Candle],
    trendlines: list[WickTrendline],
    entry: float,
    last_idx: int,
    *,
    level_tolerance: float,
    breakout_buffer: float,
    sl_wick_buffer: float,
    min_sl_distance: float,
    max_sl_distance: float,
    rr_ratio: float,
    swift_exit_candles: int,
    used: set[tuple[str, int, int]],
) -> tuple[TrapSignal | None, tuple[str, int, int] | None, tuple[str, float] | None]:
    """
    Executes the 4-Step 3rd-Test Operator Alignment Protocol & Phase 1-4 Double Trap:
      - Step 2-3: Hold on initial retail bait candle touching Anchor 1->2 at 3rd test ('3rd-test-wait').
      - Step 4 (Phase 4): Enter only after stops beyond the wick line are swept and violently absorbed back inside.
    """
    if not trendlines or last_idx < 4:
        return None, None, None

    last_c = candles[last_idx]
    wait_hit: tuple[str, float] | None = None

    for line in trendlines:
        if line.idx2 >= last_idx - 1:
            continue
        lvl = line.value_at(last_idx)
        look_start = max(line.idx2 + 2, last_idx - 2)
        if look_start > last_idx:
            look_start = last_idx
        prior = candles[line.idx2 + 1 : look_start]
        if not prior:
            continue
        sweep_window = candles[look_start : last_idx + 1]

        if line.kind == "resistance":
            key_dt = ("DT", line.idx2, last_idx)
            pulled_away = any(
                candles[k].low < line.value_at(k) - level_tolerance
                for k in range(line.idx2 + 1, look_start)
            )
            already_broken = any(
                candles[k].close > line.value_at(k) + breakout_buffer
                for k in range(line.idx2 + 1, look_start)
            )
            if not pulled_away or already_broken:
                continue

            max_over = max(
                candles[k].high - line.value_at(k)
                for k in range(look_start, last_idx + 1)
            )
            if (
                key_dt not in used
                and max_over > breakout_buffer
                and last_c.color == "red"
                and last_c.close < lvl - breakout_buffer * 0.5
            ):
                max_wick = max(c.high for c in sweep_window)
                tp_sl = _build_asymmetrical_tp_sl(
                    "sell",
                    entry,
                    max_wick,
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="sell",
                            level_kind="resistance",
                            level_price=round(lvl, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"double-trap-resistance-sell@{lvl:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_dt,
                        None,
                    )

            if (
                wait_hit is None
                and max_over <= breakout_buffer
                and last_c.high >= lvl - level_tolerance
                and last_c.close <= lvl + breakout_buffer
            ):
                wait_hit = ("resistance", lvl)

        else:
            key_dt = ("DT", line.idx2, last_idx)
            pulled_away = any(
                candles[k].high > line.value_at(k) + level_tolerance
                for k in range(line.idx2 + 1, look_start)
            )
            already_broken = any(
                candles[k].close < line.value_at(k) - breakout_buffer
                for k in range(line.idx2 + 1, look_start)
            )
            if not pulled_away or already_broken:
                continue

            max_under = max(
                line.value_at(k) - candles[k].low
                for k in range(look_start, last_idx + 1)
            )
            if (
                key_dt not in used
                and max_under > breakout_buffer
                and last_c.color == "green"
                and last_c.close > lvl + breakout_buffer * 0.5
            ):
                min_wick = min(c.low for c in sweep_window)
                tp_sl = _build_asymmetrical_tp_sl(
                    "buy",
                    entry,
                    min_wick,
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="buy",
                            level_kind="support",
                            level_price=round(lvl, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"double-trap-support-buy@{lvl:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_dt,
                        None,
                    )

            if (
                wait_hit is None
                and max_under <= breakout_buffer
                and last_c.low <= lvl + level_tolerance
                and last_c.close >= lvl - breakout_buffer
            ):
                wait_hit = ("support", lvl)

    return None, None, wait_hit


def _detect_fake_retest_traps(
    candles: list[Candle],
    zones: list[DualZone],
    trendlines: list[WickTrendline],
    entry: float,
    last_idx: int,
    *,
    level_tolerance: float,
    breakout_buffer: float,
    max_spatial_gap: float,
    sl_wick_buffer: float,
    min_sl_distance: float,
    max_sl_distance: float,
    rr_ratio: float,
    swift_exit_candles: int,
    used: set[tuple[str, int, int]],
) -> tuple[TrapSignal | None, tuple[str, int, int] | None]:
    """
    4-Phase Fake Retest ('90% Trap') & Point 3 Breach-Return Detector:
      - Resistance Fake Retest -> SELL:
        Phase 1 Breakout (green close > level) -> Phase 2 Pullback touch ->
        Phase 3 Deceptive green retest close > level -> Phase 4 Red breakdown close < level.
      - Support Fake Breakdown Retest -> BUY: symmetric mirror hunting trapped breakdown sellers.
    """
    if last_idx < 4:
        return None, None

    last_c = candles[last_idx]
    touch_tol = min(level_tolerance, max_spatial_gap) if max_spatial_gap > 0 else level_tolerance
    sources: list[tuple[str, str, int, Any]] = []
    for ln in trendlines:
        sources.append(("FR_L", ln.kind, ln.idx2, ln.value_at))
    for z in reversed(zones):
        p = float(z.wick_line)
        sources.append(("FR_Z", z.kind, z.end_idx, lambda _idx, price=p: price))

    for src_tag, kind, anchor_end, level_fn in sources:
        win_start = max(anchor_end + 1, last_idx - 6)
        if last_idx - win_start < 3:
            continue

        lvl_last = float(level_fn(last_idx))
        if kind == "resistance":
            if last_c.color != "red" or last_c.close >= lvl_last - breakout_buffer:
                continue
            for i_ret in range(last_idx - 1, win_start, -1):
                c_ret = candles[i_ret]
                lvl_ret = float(level_fn(i_ret))
                if c_ret.color != "green" or c_ret.close <= lvl_ret:
                    continue
                if c_ret.low > lvl_ret + touch_tol or c_ret.low < lvl_ret - level_tolerance:
                    continue
                # Must not have already snapped cleanly below after i_ret before last_idx
                if any(candles[k].close < float(level_fn(k)) - breakout_buffer for k in range(i_ret + 1, last_idx)):
                    continue
                i_brk = next(
                    (
                        k
                        for k in range(i_ret - 1, win_start - 1, -1)
                        if candles[k].color == "green" and candles[k].close > float(level_fn(k)) + breakout_buffer
                    ),
                    None,
                )
                if i_brk is None:
                    continue
                # Verify intermediate pullback/retest dip touched near the level without unclosed spatial gap
                dipped = any(
                    candles[k].low <= float(level_fn(k)) + touch_tol
                    for k in range(i_brk + 1, i_ret + 1)
                )
                if not dipped:
                    continue
                key_fr = (src_tag, anchor_end, last_idx)
                if key_fr in used:
                    continue
                primary_high = max(c.high for c in candles[i_brk : last_idx + 1])
                local_high = max(c_ret.high, last_c.high)
                tp_sl = _select_pattern_tp_sl(
                    "sell",
                    entry,
                    primary_high,
                    local_high,
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="sell",
                            level_kind="resistance",
                            level_price=round(lvl_last, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"fake-retest-sell@{lvl_last:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_fr,
                    )
        else:
            if last_c.color != "green" or last_c.close <= lvl_last + breakout_buffer:
                continue
            for i_ret in range(last_idx - 1, win_start, -1):
                c_ret = candles[i_ret]
                lvl_ret = float(level_fn(i_ret))
                if c_ret.color != "red" or c_ret.close >= lvl_ret:
                    continue
                if c_ret.high < lvl_ret - touch_tol or c_ret.high > lvl_ret + level_tolerance:
                    continue
                if any(candles[k].close > float(level_fn(k)) + breakout_buffer for k in range(i_ret + 1, last_idx)):
                    continue
                i_brk = next(
                    (
                        k
                        for k in range(i_ret - 1, win_start - 1, -1)
                        if candles[k].color == "red" and candles[k].close < float(level_fn(k)) - breakout_buffer
                    ),
                    None,
                )
                if i_brk is None:
                    continue
                bounced = any(
                    candles[k].high >= float(level_fn(k)) - touch_tol
                    for k in range(i_brk + 1, i_ret + 1)
                )
                if not bounced:
                    continue
                key_fr = (src_tag, anchor_end, last_idx)
                if key_fr in used:
                    continue
                primary_low = min(c.low for c in candles[i_brk : last_idx + 1])
                local_low = min(c_ret.low, last_c.low)
                tp_sl = _select_pattern_tp_sl(
                    "buy",
                    entry,
                    primary_low,
                    local_low,
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="buy",
                            level_kind="support",
                            level_price=round(lvl_last, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"fake-retest-buy@{lvl_last:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_fr,
                    )

    return None, None


def _detect_break_and_retest(
    candles: list[Candle],
    zones: list[DualZone],
    entry: float,
    last_idx: int,
    *,
    level_tolerance: float,
    breakout_buffer: float,
    max_spatial_gap: float,
    sl_wick_buffer: float,
    min_sl_distance: float,
    max_sl_distance: float,
    rr_ratio: float,
    swift_exit_candles: int,
    used: set[tuple[str, int, int]],
) -> tuple[TrapSignal | None, tuple[str, int, int] | None]:
    """
    Execution Path B: 3-Candle Break-and-Retest Continuation on 2-candle / half-wick validated zones.
      1. Structural Break candle closes cleanly beyond broken boundary.
      2. Retest candle tests broken boundary (within spatial gap) without reclaiming across it.
      3. Continuation confirming candle expands past Retest candle extreme -> enter with break.
    Skips alternating FFLC single-candle churn.
    """
    if last_idx < 3 or not zones or is_fflc_chop(candles, min_window=4):
        return None, None

    c_brk, c_ret, c_cont = candles[last_idx - 2], candles[last_idx - 1], candles[last_idx]
    touch_tol = min(level_tolerance, max_spatial_gap) if max_spatial_gap > 0 else level_tolerance

    for zone in reversed(zones):
        if zone.end_idx >= last_idx - 2:
            continue
        lvl = zone.half_wick
        key_br = ("BR", zone.end_idx, last_idx)
        if key_br in used:
            continue

        if zone.kind == "support":
            break_floor = min(lvl, zone.wick_line)
            if (
                c_brk.color == "red"
                and c_brk.open >= lvl - level_tolerance
                and c_brk.close < break_floor - breakout_buffer
                and c_ret.high >= break_floor - touch_tol
                and c_ret.close <= max(lvl, zone.body_line) + 0.05
                and c_cont.color == "red"
                and c_cont.close < break_floor - breakout_buffer
                and c_cont.close < c_ret.low
            ):
                tp_sl = _select_pattern_tp_sl(
                    "sell",
                    entry,
                    max(zone.wick_line, c_ret.high),
                    max(c_ret.high, c_cont.high),
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="sell",
                            level_kind="support",
                            level_price=round(lvl, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"break-retest-sell@{lvl:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_br,
                    )
        else:
            break_ceil = max(lvl, zone.wick_line)
            if (
                c_brk.color == "green"
                and c_brk.open <= lvl + level_tolerance
                and c_brk.close > break_ceil + breakout_buffer
                and c_ret.low <= break_ceil + touch_tol
                and c_ret.close >= min(lvl, zone.body_line) - 0.05
                and c_cont.color == "green"
                and c_cont.close > break_ceil + breakout_buffer
                and c_cont.close > c_ret.high
            ):
                tp_sl = _select_pattern_tp_sl(
                    "buy",
                    entry,
                    min(zone.wick_line, c_ret.low),
                    min(c_ret.low, c_cont.low),
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="buy",
                            level_kind="resistance",
                            level_price=round(lvl, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"break-retest-buy@{lvl:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_br,
                    )

    return None, None


def _detect_unenticed_break_reversal(
    candles: list[Candle],
    zones: list[DualZone],
    entry: float,
    last_idx: int,
    *,
    level_tolerance: float,
    breakout_buffer: float,
    sl_wick_buffer: float,
    min_sl_distance: float,
    max_sl_distance: float,
    rr_ratio: float,
    swift_exit_candles: int,
    used: set[tuple[str, int, int]],
) -> tuple[TrapSignal | None, tuple[str, int, int] | None]:
    """
    Core Trap Rule (Section 2.2):
      - Consecutive red breakdown past support without an initial green counter-candle trap
        lacks retail sell-stop fuel and reverses sharply upward on the next green candle -> BUY.
      - Symmetric consecutive green breakout past resistance without an initial red trap
        lacks retail buy-stop fuel and reverses sharply downward on the next red candle -> SELL.
    """
    if last_idx < 3 or not zones:
        return None, None

    c_b1, c_b2, c_rev = candles[last_idx - 2], candles[last_idx - 1], candles[last_idx]
    for zone in reversed(zones):
        if zone.end_idx >= last_idx - 2:
            continue
        key_ur = ("UR", zone.end_idx, last_idx)
        if key_ur in used:
            continue

        if zone.kind == "support":
            if (
                c_b1.color == "red"
                and c_b2.color == "red"
                and c_b1.open >= zone.wick_line - level_tolerance
                and c_b2.close < zone.wick_line - breakout_buffer
                and c_rev.color == "green"
                and c_rev.close > zone.wick_line + breakout_buffer * 0.5
            ):
                primary_low = min(c_b1.low, c_b2.low, c_rev.low)
                local_low = min(c_b2.low, c_rev.low)
                tp_sl = _select_pattern_tp_sl(
                    "buy",
                    entry,
                    primary_low,
                    local_low,
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="buy",
                            level_kind="support",
                            level_price=round(zone.wick_line, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"unenticed-reversal-buy@{zone.wick_line:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_ur,
                    )
        else:
            if (
                c_b1.color == "green"
                and c_b2.color == "green"
                and c_b1.open <= zone.wick_line + level_tolerance
                and c_b2.close > zone.wick_line + breakout_buffer
                and c_rev.color == "red"
                and c_rev.close < zone.wick_line - breakout_buffer * 0.5
            ):
                primary_high = max(c_b1.high, c_b2.high, c_rev.high)
                local_high = max(c_b2.high, c_rev.high)
                tp_sl = _select_pattern_tp_sl(
                    "sell",
                    entry,
                    primary_high,
                    local_high,
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="sell",
                            level_kind="resistance",
                            level_price=round(zone.wick_line, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"unenticed-reversal-sell@{zone.wick_line:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_ur,
                    )

    return None, None


def _apply_level_to_level_tp_shave(
    sig: TrapSignal,
    zones: list[DualZone],
    entry: float,
    *,
    level_tp_offset: float,
    min_tp_distance: float = 0.50,
) -> TrapSignal:
    """Caps TP slightly ahead of distant opposing structural levels so spread/wicks still fill."""
    if level_tp_offset <= 0 or not zones:
        return sig
    sl_dist = abs(entry - sig.sl)
    min_barrier_dist = max(min_tp_distance, sl_dist * 2.0)

    if sig.side == "buy":
        barriers = [
            float(z.half_wick)
            for z in zones
            if z.kind == "resistance" and (entry + min_barrier_dist) <= z.half_wick < sig.tp
        ]
        if not barriers:
            return sig
        nearest = min(barriers)
        shave = min(level_tp_offset, 0.12 * (nearest - entry))
        capped_tp = round(nearest - shave, 2)
        if (entry + min_tp_distance) <= capped_tp < sig.tp:
            return replace(sig, tp=capped_tp)
        return sig

    barriers = [
        float(z.half_wick)
        for z in zones
        if z.kind == "support" and sig.tp < z.half_wick <= (entry - min_barrier_dist)
    ]
    if not barriers:
        return sig
    nearest = max(barriers)
    shave = min(level_tp_offset, 0.12 * (entry - nearest))
    capped_tp = round(nearest + shave, 2)
    if sig.tp < capped_tp <= (entry - min_tp_distance):
        return replace(sig, tp=capped_tp)
    return sig


def detect_liquidity_trap_signal(
    candles: list[Candle],
    zones: list[DualZone],
    current_price: float | None = None,
    *,
    level_tolerance: float = 0.50,
    breakout_buffer: float = 0.15,
    sl_wick_buffer: float = 0.30,
    min_sl_distance: float = 1.00,
    max_sl_distance: float = 5.00,
    rr_ratio: float = 5.0,
    swift_exit_candles: int = 3,
    stagnation_exit_candles: int = 0,
    min_swing_size: float = 1.00,
    max_spatial_gap: float = 0.35,
    level_tp_offset: float = 0.0,
    allow_vwam: bool = False,
    allow_bounce: bool = True,
    allow_trendlines: bool = False,
    allow_fake_retest: bool = False,
    allow_break_retest: bool = False,
    allow_unenticed_reversal: bool = False,
    trendlines: list[WickTrendline] | None = None,
    consumed_keys: set[tuple[str, int, int]] | None = None,
    status_note: list[str] | None = None,
) -> tuple[TrapSignal | None, tuple[str, int, int] | None]:
    """
    Institutional Liquidity Sweep, Break-Retest, Fake Retest & Wick Trendline Strategy:
    - Double-Sweep W / M Patterns (wait for mandatory full breach; forbid premature trap entries)
    - 4-Phase Fake Retest ('90% Trap' breakout -> dip -> retest -> institutional sweep)
    - 3-Step Break-and-Retest Continuation on validated half-wick levels
    - Un-enticed consecutive same-color breakout/breakdown reversal
    - Scenario B Fakeout / Liquidity Sweep Snap-Back inside DualZone
    - Anchor 1->2 Wick Trendline 3rd-Test Manipulation Wait & Phase 1-4 Double Trap Reversal
    - Single-Sweep V / A Patterns (BUY on single non-breaching red@res; SELL on single green@sup)
    - Level-to-Level TP offset shaving ahead of distant opposing structural barriers
    """
    sig, key = _detect_liquidity_trap_signal_inner(
        candles,
        zones,
        current_price,
        level_tolerance=level_tolerance,
        breakout_buffer=breakout_buffer,
        sl_wick_buffer=sl_wick_buffer,
        min_sl_distance=min_sl_distance,
        max_sl_distance=max_sl_distance,
        rr_ratio=rr_ratio,
        swift_exit_candles=swift_exit_candles,
        min_swing_size=min_swing_size,
        max_spatial_gap=max_spatial_gap,
        allow_vwam=allow_vwam,
        allow_bounce=allow_bounce,
        allow_trendlines=allow_trendlines,
        allow_fake_retest=allow_fake_retest,
        allow_break_retest=allow_break_retest,
        allow_unenticed_reversal=allow_unenticed_reversal,
        trendlines=trendlines,
        consumed_keys=consumed_keys,
        status_note=status_note,
    )
    if sig is not None:
        if level_tp_offset > 0 and candles:
            entry = float(current_price if current_price is not None else candles[-1].close)
            sig = _apply_level_to_level_tp_shave(sig, zones, entry, level_tp_offset=level_tp_offset)
        if stagnation_exit_candles > 0 and sig.stagnation_exit_candles == 0:
            sig = replace(sig, stagnation_exit_candles=int(stagnation_exit_candles))
    return sig, key


def _detect_liquidity_trap_signal_inner(
    candles: list[Candle],
    zones: list[DualZone],
    current_price: float | None = None,
    *,
    level_tolerance: float = 0.50,
    breakout_buffer: float = 0.15,
    sl_wick_buffer: float = 0.30,
    min_sl_distance: float = 1.00,
    max_sl_distance: float = 5.00,
    rr_ratio: float = 5.0,
    swift_exit_candles: int = 3,
    min_swing_size: float = 1.00,
    max_spatial_gap: float = 0.35,
    allow_vwam: bool = False,
    allow_bounce: bool = True,
    allow_trendlines: bool = False,
    allow_fake_retest: bool = False,
    allow_break_retest: bool = False,
    allow_unenticed_reversal: bool = False,
    trendlines: list[WickTrendline] | None = None,
    consumed_keys: set[tuple[str, int, int]] | None = None,
    status_note: list[str] | None = None,
) -> tuple[TrapSignal | None, tuple[str, int, int] | None]:
    if len(candles) < 3:
        return None, None

    used = consumed_keys if consumed_keys is not None else set()
    last_idx = len(candles) - 1
    last_c = candles[last_idx]
    entry = float(current_price if current_price is not None else last_c.close)

    w_state, w_level, w_idx, w_l2 = (None, None, None, None)
    m_state, m_level, m_idx, m_h2 = (None, None, None, None)

    if allow_vwam:
        w_state, w_level, w_idx, w_l2 = _find_w_pattern_state(
            candles,
            zones,
            last_idx,
            level_tolerance=level_tolerance,
            breakout_buffer=breakout_buffer,
            min_swing_size=min_swing_size,
        )
        m_state, m_level, m_idx, m_h2 = _find_m_pattern_state(
            candles,
            zones,
            last_idx,
            level_tolerance=level_tolerance,
            breakout_buffer=breakout_buffer,
            min_swing_size=min_swing_size,
        )

        if status_note is not None:
            if w_state == "pending" and m_state == "pending":
                status_note[:] = ["W/M-wait"]
            elif w_state == "pending":
                status_note[:] = ["W-wait"]
            elif m_state == "pending":
                status_note[:] = ["M-wait"]
            else:
                status_note[:] = []

        if w_state == "breach" and w_level is not None and w_idx is not None and w_l2 is not None:
            key_w = ("W", w_idx, last_idx)
            if key_w not in used:
                local_low = min(c.low for c in candles[max(0, last_idx - 1) : last_idx + 1])
                tp_sl = _select_pattern_tp_sl(
                    "buy",
                    entry,
                    w_l2,
                    local_low,
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="buy",
                            level_kind="resistance",
                            level_price=round(w_level, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"w-pattern-breach-buy@{w_level:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_w,
                    )

        if m_state == "breach" and m_level is not None and m_idx is not None and m_h2 is not None:
            key_m = ("M", m_idx, last_idx)
            if key_m not in used:
                local_high = max(c.high for c in candles[max(0, last_idx - 1) : last_idx + 1])
                tp_sl = _select_pattern_tp_sl(
                    "sell",
                    entry,
                    m_h2,
                    local_high,
                    sl_wick_buffer=sl_wick_buffer,
                    min_sl_distance=min_sl_distance,
                    max_sl_distance=max_sl_distance,
                    rr_ratio=rr_ratio,
                )
                if tp_sl is not None:
                    return (
                        TrapSignal(
                            side="sell",
                            level_kind="support",
                            level_price=round(m_level, 2),
                            setup_idx=last_idx,
                            tp=tp_sl[0],
                            sl=tp_sl[1],
                            reason=f"m-pattern-breach-sell@{m_level:.2f}",
                            swift_exit_candles=swift_exit_candles,
                        ),
                        key_m,
                    )
    elif status_note is not None:
        status_note[:] = []

    for zone in reversed(zones):
        if zone.end_idx >= last_idx:
            continue

        # --- Scenario B: Liquidity Sweep / Fake Breakout Snap-Back ---
        if zone.kind == "resistance":
            blocked_by_w = w_state == "pending" and w_level is not None and abs(w_level - zone.wick_line) <= max(level_tolerance, 0.50)
            key_b = ("B", zone.end_idx, last_idx)
            if not blocked_by_w and key_b not in used and last_c.color == "red" and last_c.close < zone.body_line:
                look_start = max(zone.end_idx + 1, last_idx - 2)
                sweep_window = candles[look_start : last_idx + 1]
                max_wick = max(c.high for c in sweep_window)
                if max_wick > zone.wick_line + breakout_buffer:
                    prior_start = max(0, look_start - 3)
                    prior = candles[prior_start:look_start]
                    if prior and min(c.low for c in prior) < zone.body_line:
                        tp_sl = _build_asymmetrical_tp_sl(
                            "sell", entry, max_wick,
                            sl_wick_buffer=sl_wick_buffer,
                            min_sl_distance=min_sl_distance,
                            max_sl_distance=max_sl_distance,
                            rr_ratio=rr_ratio,
                        )
                        if tp_sl is not None:
                            return (
                                TrapSignal(
                                    side="sell",
                                    level_kind="resistance",
                                    level_price=zone.wick_line,
                                    setup_idx=last_idx,
                                    tp=tp_sl[0],
                                    sl=tp_sl[1],
                                    reason=f"liquidity-sweep-resistance-sell@{zone.wick_line:.2f}",
                                    swift_exit_candles=swift_exit_candles,
                                ),
                                key_b,
                            )

        else:
            blocked_by_m = m_state == "pending" and m_level is not None and abs(m_level - zone.wick_line) <= max(level_tolerance, 0.50)
            key_b = ("B", zone.end_idx, last_idx)
            if not blocked_by_m and key_b not in used and last_c.color == "green" and last_c.close > zone.body_line:
                look_start = max(zone.end_idx + 1, last_idx - 2)
                sweep_window = candles[look_start : last_idx + 1]
                min_wick = min(c.low for c in sweep_window)
                if min_wick < zone.wick_line - breakout_buffer:
                    prior_start = max(0, look_start - 3)
                    prior = candles[prior_start:look_start]
                    if prior and max(c.high for c in prior) > zone.body_line:
                        tp_sl = _build_asymmetrical_tp_sl(
                            "buy", entry, min_wick,
                            sl_wick_buffer=sl_wick_buffer,
                            min_sl_distance=min_sl_distance,
                            max_sl_distance=max_sl_distance,
                            rr_ratio=rr_ratio,
                        )
                        if tp_sl is not None:
                            return (
                                TrapSignal(
                                    side="buy",
                                    level_kind="support",
                                    level_price=zone.wick_line,
                                    setup_idx=last_idx,
                                    tp=tp_sl[0],
                                    sl=tp_sl[1],
                                    reason=f"liquidity-sweep-support-buy@{zone.wick_line:.2f}",
                                    swift_exit_candles=swift_exit_candles,
                                ),
                                key_b,
                            )

    # --- 3rd-Test Spatial Gap Guard & Fake Retest / Double Trap Trendlines ---
    touch_gap_tol = min(level_tolerance, max_spatial_gap) if max_spatial_gap > 0 else level_tolerance
    active_lines = (
        trendlines
        if trendlines is not None
        else (detect_wick_trendlines(candles, tolerance=level_tolerance * 0.5) if (allow_trendlines or allow_fake_retest) else [])
    )

    if allow_fake_retest:
        retest_lines = list(active_lines)
        seen_rl = {(ln.kind, ln.idx1, ln.idx2) for ln in retest_lines}
        for ln in detect_wick_trendlines(candles, tolerance=level_tolerance * 0.5, pre_test_slack=7):
            k = (ln.kind, ln.idx1, ln.idx2)
            if k not in seen_rl:
                seen_rl.add(k)
                retest_lines.append(ln)
        sig_fr, key_fr = _detect_fake_retest_traps(
            candles,
            zones,
            retest_lines,
            entry,
            last_idx,
            level_tolerance=level_tolerance,
            breakout_buffer=breakout_buffer,
            max_spatial_gap=max_spatial_gap,
            sl_wick_buffer=sl_wick_buffer,
            min_sl_distance=min_sl_distance,
            max_sl_distance=max_sl_distance,
            rr_ratio=rr_ratio,
            swift_exit_candles=swift_exit_candles,
            used=used,
        )
        if sig_fr is not None:
            return sig_fr, key_fr

    if allow_break_retest:
        sig_br, key_br = _detect_break_and_retest(
            candles,
            zones,
            entry,
            last_idx,
            level_tolerance=level_tolerance,
            breakout_buffer=breakout_buffer,
            max_spatial_gap=max_spatial_gap,
            sl_wick_buffer=sl_wick_buffer,
            min_sl_distance=min_sl_distance,
            max_sl_distance=max_sl_distance,
            rr_ratio=rr_ratio,
            swift_exit_candles=swift_exit_candles,
            used=used,
        )
        if sig_br is not None:
            return sig_br, key_br

    if allow_unenticed_reversal:
        sig_ur, key_ur = _detect_unenticed_break_reversal(
            candles,
            zones,
            entry,
            last_idx,
            level_tolerance=level_tolerance,
            breakout_buffer=breakout_buffer,
            sl_wick_buffer=sl_wick_buffer,
            min_sl_distance=min_sl_distance,
            max_sl_distance=max_sl_distance,
            rr_ratio=rr_ratio,
            swift_exit_candles=swift_exit_candles,
            used=used,
        )
        if sig_ur is not None:
            return sig_ur, key_ur

    # --- 3rd-Test Wick Trendline Double Trap (Phase 1-4) ---
    vwam_w_state, vwam_w_level = w_state, w_level
    vwam_m_state, vwam_m_level = m_state, m_level
    if allow_trendlines:
        sig_dt, key_dt, wait_hit = _detect_double_trap_trendlines(
            candles,
            active_lines,
            entry,
            last_idx,
            level_tolerance=touch_gap_tol,
            breakout_buffer=breakout_buffer,
            sl_wick_buffer=sl_wick_buffer,
            min_sl_distance=min_sl_distance,
            max_sl_distance=max_sl_distance,
            rr_ratio=rr_ratio,
            swift_exit_candles=swift_exit_candles,
            used=used,
        )
        if sig_dt is not None:
            return sig_dt, key_dt
        if wait_hit is not None:
            wait_kind, wait_lvl = wait_hit
            if status_note is not None and not status_note:
                status_note[:] = ["3rd-test-wait"]
            if wait_kind == "resistance" and vwam_w_state is None:
                vwam_w_state, vwam_w_level = "pending", wait_lvl
            elif wait_kind == "support" and vwam_m_state is None:
                vwam_m_state, vwam_m_level = "pending", wait_lvl

    # --- Single-Sweep V / A Patterns ---
    if allow_vwam:
        sig_va, key_va = _detect_single_sweep_v_or_a(
            candles,
            zones,
            entry,
            last_idx,
            w_state=vwam_w_state,
            w_level=vwam_w_level,
            m_state=vwam_m_state,
            m_level=vwam_m_level,
            level_tolerance=touch_gap_tol,
            sl_wick_buffer=sl_wick_buffer,
            min_sl_distance=min_sl_distance,
            max_sl_distance=max_sl_distance,
            rr_ratio=rr_ratio,
            swift_exit_candles=swift_exit_candles,
            min_swing_size=min_swing_size,
            used=used,
        )
        if sig_va is not None:
            return sig_va, key_va

    # --- Scenario A: Optional Classic Zone Bounce (off when allow_bounce=False) ---
    if allow_bounce and zones:
        for zone in reversed(zones):
            if zone.end_idx >= last_idx or last_idx - zone.end_idx < 2:
                continue
            c1, c2 = candles[last_idx - 1], candles[last_idx]
            key_a = ("A", zone.end_idx, last_idx)
            if key_a in used:
                continue

            if zone.kind == "resistance":
                touched = max(c1.high, c2.high) >= zone.body_line - level_tolerance
                no_break = max(c1.high, c2.high) <= zone.wick_line + level_tolerance * 0.5
                two_red = c1.color == "red" and c2.color == "red" and c2.close < zone.body_line
                prior_start = max(0, last_idx - 5)
                came_from_below = min(c.low for c in candles[prior_start : last_idx - 1]) < zone.body_line - level_tolerance
                if touched and no_break and two_red and came_from_below:
                    extreme = max(zone.wick_line, c1.high, c2.high)
                    tp_sl = _build_asymmetrical_tp_sl(
                        "sell", entry, extreme,
                        sl_wick_buffer=sl_wick_buffer,
                        min_sl_distance=min_sl_distance,
                        max_sl_distance=max_sl_distance,
                        rr_ratio=rr_ratio,
                    )
                    if tp_sl is not None:
                        return (
                            TrapSignal(
                                side="sell",
                                level_kind="resistance",
                                level_price=zone.body_line,
                                setup_idx=last_idx,
                                tp=tp_sl[0],
                                sl=tp_sl[1],
                                reason=f"zone-bounce-resistance-sell@{zone.body_line:.2f}",
                                swift_exit_candles=swift_exit_candles,
                            ),
                            key_a,
                        )
            else:
                touched = min(c1.low, c2.low) <= zone.body_line + level_tolerance
                no_break = min(c1.low, c2.low) >= zone.wick_line - level_tolerance * 0.5
                two_green = c1.color == "green" and c2.color == "green" and c2.close > zone.body_line
                prior_start = max(0, last_idx - 5)
                came_from_above = max(c.high for c in candles[prior_start : last_idx - 1]) > zone.body_line + level_tolerance
                if touched and no_break and two_green and came_from_above:
                    extreme = min(zone.wick_line, c1.low, c2.low)
                    tp_sl = _build_asymmetrical_tp_sl(
                        "buy", entry, extreme,
                        sl_wick_buffer=sl_wick_buffer,
                        min_sl_distance=min_sl_distance,
                        max_sl_distance=max_sl_distance,
                        rr_ratio=rr_ratio,
                    )
                    if tp_sl is not None:
                        return (
                            TrapSignal(
                                side="buy",
                                level_kind="support",
                                level_price=zone.body_line,
                                setup_idx=last_idx,
                                tp=tp_sl[0],
                                sl=tp_sl[1],
                                reason=f"zone-bounce-support-buy@{zone.body_line:.2f}",
                                swift_exit_candles=swift_exit_candles,
                            ),
                            key_a,
                        )

    return None, None


class CandleBuilder:
    """Live polled price se 1-minute OHLC candles banata hai (optional JSONL cache persistence ke sath)."""

    def __init__(
        self,
        candle_seconds: int = 60,
        max_candles: int = 1000,
        cache_path: str | Path | None = None,
    ) -> None:
        self.candle_seconds = max(1, int(candle_seconds))
        self.max_candles = max_candles
        self.cache_path = Path(cache_path) if cache_path is not None else None
        self.candles: list[Candle] = []
        self._current: Candle | None = None
        if self.cache_path is not None:
            self.load_recent()

    def _append_cache(self, candle: Candle) -> None:
        if self.cache_path is None:
            return
        try:
            row = {
                "timestamp": candle.timestamp.isoformat(timespec="seconds"),
                "open": round(candle.open, 4),
                "high": round(candle.high, 4),
                "low": round(candle.low, 4),
                "close": round(candle.close, 4),
            }
            with self.cache_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        except Exception:
            pass

    def load_recent(
        self,
        *,
        max_age_minutes: int = 240,
        max_gap_minutes: int = 20,
        now: datetime | None = None,
    ) -> int:
        """Reloads contiguous recent closed M1 candles so restarts skip warm-up waits."""
        if self.cache_path is None or not self.cache_path.exists():
            return 0
        ref_now = now or datetime.now()
        cutoff = ref_now - timedelta(minutes=max_age_minutes)
        parsed: list[Candle] = []
        try:
            for raw in self.cache_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    ts = datetime.fromisoformat(str(data["timestamp"]))
                    if ref_now.tzinfo is not None and ts.tzinfo is None:
                        ts = ts.replace(tzinfo=ref_now.tzinfo)
                    elif ref_now.tzinfo is None and ts.tzinfo is not None:
                        ts = ts.replace(tzinfo=None)
                    if ts < cutoff or ts > ref_now + timedelta(minutes=2):
                        continue
                    parsed.append(
                        Candle(
                            timestamp=ts,
                            open=float(data["open"]),
                            high=float(data["high"]),
                            low=float(data["low"]),
                            close=float(data["close"]),
                        )
                    )
                except Exception:
                    continue
        except Exception:
            return 0

        if not parsed:
            return 0

        # Keep only the latest contiguous session tail without stale gaps
        contiguous: list[Candle] = [parsed[-1]]
        max_gap = timedelta(minutes=max_gap_minutes)
        if (ref_now - contiguous[0].timestamp) > max_gap:
            return 0
        for prev in reversed(parsed[:-1]):
            if contiguous[-1].timestamp - prev.timestamp <= max_gap and prev.timestamp < contiguous[-1].timestamp:
                contiguous.append(prev)
            else:
                break
        contiguous.reverse()
        self.candles = contiguous[-self.max_candles :]
        return len(self.candles)

    def _bucket_start(self, dt: datetime) -> datetime:
        epoch = int(dt.timestamp())
        aligned = epoch - (epoch % self.candle_seconds)
        return datetime.fromtimestamp(aligned, tz=dt.tzinfo)

    @property
    def current_candle(self) -> Candle | None:
        return self._current

    def update(self, price: float, now: datetime | None = None) -> Candle | None:
        ts = now or datetime.now()
        bucket = self._bucket_start(ts)
        p = float(price)

        if self._current is None:
            self._current = Candle(timestamp=bucket, open=p, high=p, low=p, close=p)
            return None

        if bucket == self._current.timestamp:
            self._current = Candle(
                timestamp=bucket,
                open=self._current.open,
                high=max(self._current.high, p),
                low=min(self._current.low, p),
                close=p,
            )
            return None

        if bucket > self._current.timestamp:
            closed = self._current
            self.candles.append(closed)
            if len(self.candles) > self.max_candles:
                self.candles = self.candles[-self.max_candles :]
            self._append_cache(closed)
            self._current = Candle(timestamp=bucket, open=p, high=p, low=p, close=p)
            return closed

        return None


class SameLevelStrategy:
    """Live price feed par 1m candles, S/R levels, aur Same Level Rule signals manage karta hai."""

    def __init__(self, config: dict[str, Any], *, cache_path: str | Path | None = None) -> None:
        scfg = config.get("strategy", {})
        self.min_level_candles = int(scfg.get("min_level_candles", 2))
        self.level_tolerance = float(scfg.get("level_tolerance", 0.50))
        self.breakout_buffer = float(scfg.get("breakout_buffer", 0.15))
        self.crowd_sl_buffer = float(scfg.get("crowd_sl_buffer", 2.00))
        self.min_tp_distance = float(scfg.get("min_tp_distance", 0.50))
        self.builder = CandleBuilder(
            candle_seconds=int(scfg.get("candle_seconds", 60)),
            cache_path=cache_path,
        )
        self.levels: list[Level] = detect_levels(self.builder.candles, min_candles=self.min_level_candles) if self.builder.candles else []
        self.consumed_keys: set[tuple[int, int]] = set()
        self.last_price: float | None = None

    def on_price(self, price: float, now: datetime | None = None) -> None:
        self.last_price = float(price)
        closed = self.builder.update(price, now=now)
        if closed is not None:
            self.levels = detect_levels(self.builder.candles, min_candles=self.min_level_candles)

    def evaluate(self, price: float | None = None) -> TrapSignal | None:
        if price is not None:
            self.last_price = float(price)
        if not self.builder.candles or not self.levels or self.last_price is None:
            return None

        sig, key = detect_trap_signal(
            self.builder.candles,
            self.levels,
            self.last_price,
            level_tolerance=self.level_tolerance,
            breakout_buffer=self.breakout_buffer,
            crowd_sl_buffer=self.crowd_sl_buffer,
            min_tp_distance=self.min_tp_distance,
            consumed_keys=self.consumed_keys,
        )
        if sig is not None and key is not None:
            self.consumed_keys.add(key)
        return sig

    def summary_text(self) -> str:
        n_candles = len(self.builder.candles)
        last_sup = next((l for l in reversed(self.levels) if l.kind == "support"), None)
        last_res = next((l for l in reversed(self.levels) if l.kind == "resistance"), None)
        s_txt = f"{last_sup.price:.2f}" if last_sup else "-"
        r_txt = f"{last_res.price:.2f}" if last_res else "-"
        return f"Candles:{n_candles} | S:{s_txt} | R:{r_txt}"


class LiquidityTrapStrategy:
    """Multi-timeframe Institutional Liquidity Sweep (V/A/W/M + Dual-Zone) + 1:5 R:R + Swift Exit."""

    def __init__(self, config: dict[str, Any], *, cache_path: str | Path | None = None) -> None:
        scfg = config.get("strategy", {})
        self.min_level_candles = int(scfg.get("min_level_candles", 2))
        self.macro_minutes = int(scfg.get("macro_minutes", 5))
        self.level_tolerance = float(scfg.get("level_tolerance", 0.50))
        self.breakout_buffer = float(scfg.get("breakout_buffer", 0.15))
        self.sl_wick_buffer = float(scfg.get("sl_wick_buffer", 0.30))
        self.min_sl_distance = float(scfg.get("min_sl_distance", 1.00))
        self.max_sl_distance = float(scfg.get("max_sl_distance", 5.00))
        tcfg = config.get("trading", {})
        self.rr_ratio = float(tcfg.get("rr_ratio", scfg.get("rr_ratio", 3.0)))
        self.swift_exit_candles = int(scfg.get("swift_exit_candles", 3))
        self.stagnation_exit_candles = int(scfg.get("stagnation_exit_candles", 4))
        self.vwam_patterns = bool(scfg.get("vwam_patterns", True))
        self.double_trap_trendlines = bool(scfg.get("double_trap_trendlines", True))
        self.fake_retest_traps = bool(scfg.get("fake_retest_traps", True))
        self.break_retest_continuations = bool(scfg.get("break_retest_continuations", True))
        self.unenticed_reversals = bool(scfg.get("unenticed_reversals", True))
        self.max_spatial_gap = float(scfg.get("max_spatial_gap", 0.35))
        self.forbid_late_candle_seconds = int(scfg.get("forbid_late_candle_seconds", 12))
        self.allow_naive_bounce = bool(scfg.get("allow_naive_bounce", False))
        self.min_swing_size = float(scfg.get("min_swing_size", 1.00))
        self.level_tp_offset = float(scfg.get("level_tp_offset", 2.00))
        self.mtf_scan = bool(scfg.get("mtf_scan", True))
        self.intrabar_entry = bool(scfg.get("intrabar_entry", True))
        raw_tfs = scfg.get("mtf_timeframes", [60, 30, 15, 5, 1])
        parsed_tfs: list[int] = []
        for tf_val in raw_tfs:
            try:
                iv = int(tf_val)
                if iv > 0 and iv not in parsed_tfs:
                    parsed_tfs.append(iv)
            except (TypeError, ValueError):
                continue
        self.mtf_timeframes: list[int] = parsed_tfs or [60, 30, 15, 5, 1]

        self.builder = CandleBuilder(
            candle_seconds=int(scfg.get("candle_seconds", 60)),
            cache_path=cache_path,
        )
        self.zones: list[DualZone] = []
        self.trendlines: list[WickTrendline] = []
        self.bias: str = "range"
        self.macro_tf: str = "1M"
        self.pattern_note: str = ""
        self.consumed_keys: set[tuple[str, int, int]] = set()
        self.last_price: float | None = None
        self._last_closed_marker: tuple[int, datetime] | None = None
        self._last_tick_ts: datetime | None = None
        if self.builder.candles:
            self._refresh_zones()

    def _map_macro_extreme_idx(
        self,
        m1: list[Candle],
        macro_ts: datetime,
        tf_min: int,
        kind: str,
    ) -> int:
        end_ts = macro_ts + timedelta(minutes=tf_min)
        indices = [i for i, c in enumerate(m1) if macro_ts <= c.timestamp < end_ts]
        if not indices:
            return 0
        if kind == "resistance":
            return max(indices, key=lambda i: m1[i].high)
        return min(indices, key=lambda i: m1[i].low)

    def _map_zones_to_m1(
        self,
        m1: list[Candle],
        macro: list[Candle],
        raw_zones: list[DualZone],
        tf_min: int,
    ) -> list[DualZone]:
        mapped: list[DualZone] = []
        for z in raw_zones:
            start_ts = macro[z.start_idx].timestamp
            end_ts = macro[z.end_idx].timestamp + timedelta(minutes=tf_min)
            m1_start = next((i for i, c in enumerate(m1) if c.timestamp >= start_ts), 0)
            m1_end = max(
                (i for i, c in enumerate(m1) if c.timestamp < end_ts),
                default=m1_start,
            )
            mapped.append(
                DualZone(
                    kind=z.kind,
                    body_line=z.body_line,
                    wick_line=z.wick_line,
                    start_idx=m1_start,
                    end_idx=m1_end,
                    candle_count=z.candle_count,
                )
            )
        return mapped

    def _refresh_zones(self) -> None:
        m1 = self.builder.candles
        h1 = aggregate_candles(m1, 60)
        m30 = aggregate_candles(m1, 30)
        m15 = aggregate_candles(m1, 15)
        m5 = aggregate_candles(m1, self.macro_minutes)

        if len(m15) >= 4:
            # Lock core structural levels strictly at >= 15M (no sub-15m level creation!)
            macro, tf_min = m15, 15
            self.macro_tf = "15M"
            if len(h1) >= 4:
                self.bias = detect_macro_bias(h1)
            elif len(m30) >= 4:
                self.bias = detect_macro_bias(m30)
            else:
                self.bias = detect_macro_bias(m15)
        elif len(m5) >= 4:
            macro, tf_min = m5, self.macro_minutes
            self.macro_tf = f"{self.macro_minutes}M"
            self.bias = detect_macro_bias(m5)
        else:
            macro, tf_min = m1, 1
            self.macro_tf = "1M"
            self.bias = detect_macro_bias(m1)

        raw_zones = detect_dual_zones(macro, min_candles=self.min_level_candles)
        if tf_min <= 1:
            self.zones = raw_zones
            self.trendlines = detect_wick_trendlines(m1, tolerance=self.level_tolerance * 0.5)
            return

        mapped_zones = self._map_zones_to_m1(m1, macro, raw_zones, tf_min)
        # Refine with validated 30M two-candle half-wick levels when >= 4 30M bars exist
        if tf_min == 15 and len(m30) >= 4:
            z30 = self._map_zones_to_m1(
                m1, m30, detect_dual_zones(m30, min_candles=self.min_level_candles), 30
            )
            seen_z = {(z.kind, round(z.half_wick, 2)) for z in mapped_zones}
            for z in z30:
                if (z.kind, round(z.half_wick, 2)) not in seen_z:
                    mapped_zones.insert(0, z)
        if self.mtf_scan:
            if len(m5) >= 3 and tf_min != 5:
                z5 = self._map_zones_to_m1(
                    m1, m5, detect_dual_zones(m5, min_candles=self.min_level_candles), 5
                )
                for z in z5:
                    if not any(
                        ez.kind == z.kind and abs(ez.half_wick - z.half_wick) <= 0.25
                        for ez in mapped_zones
                    ):
                        mapped_zones.append(z)
            for z in detect_dual_zones(m1, min_candles=self.min_level_candles):
                if not any(
                    ez.kind == z.kind and abs(ez.half_wick - z.half_wick) <= 0.25
                    for ez in mapped_zones
                ):
                    mapped_zones.append(z)
        self.zones = mapped_zones

        raw_lines = detect_wick_trendlines(macro, tolerance=self.level_tolerance * 0.5)
        mapped_lines: list[WickTrendline] = []
        seen: set[tuple[str, int, int]] = set()
        for ln in raw_lines:
            i1 = self._map_macro_extreme_idx(m1, macro[ln.idx1].timestamp, tf_min, ln.kind)
            i2 = self._map_macro_extreme_idx(m1, macro[ln.idx2].timestamp, tf_min, ln.kind)
            if i2 <= i1:
                continue
            key = (ln.kind, i1, i2)
            if key not in seen:
                seen.add(key)
                mapped_lines.append(WickTrendline(ln.kind, i1, ln.price1, i2, ln.price2))
        if tf_min < 15 or self.mtf_scan:
            for ln in detect_wick_trendlines(m1, tolerance=self.level_tolerance * 0.5):
                key = (ln.kind, ln.idx1, ln.idx2)
                if key not in seen:
                    seen.add(key)
                    mapped_lines.append(ln)
        self.trendlines = mapped_lines

    @staticmethod
    def _tf_label(tf_min: int) -> str:
        return "1H" if tf_min == 60 else f"{tf_min}M"

    def _scan_tf(
        self,
        tf_label: str,
        candles_tf: list[Candle],
        zones_tf: list[DualZone],
        lines_tf: list[WickTrendline],
        entry_price: float,
        note_out: list[str],
    ) -> tuple[TrapSignal | None, tuple[str, int, int] | None]:
        prefix = f"{tf_label}:"
        tf_used: set[tuple[str, int, int]] = {
            (k[0][len(prefix) :], k[1], k[2])
            for k in self.consumed_keys
            if isinstance(k[0], str) and k[0].startswith(prefix)
        }
        sig, raw_key = detect_liquidity_trap_signal(
            candles_tf,
            zones_tf,
            entry_price,
            level_tolerance=self.level_tolerance,
            breakout_buffer=self.breakout_buffer,
            sl_wick_buffer=self.sl_wick_buffer,
            min_sl_distance=self.min_sl_distance,
            max_sl_distance=self.max_sl_distance,
            rr_ratio=self.rr_ratio,
            swift_exit_candles=self.swift_exit_candles,
            stagnation_exit_candles=self.stagnation_exit_candles,
            min_swing_size=self.min_swing_size,
            max_spatial_gap=self.max_spatial_gap,
            level_tp_offset=self.level_tp_offset,
            allow_vwam=self.vwam_patterns,
            allow_bounce=self.allow_naive_bounce,
            allow_trendlines=self.double_trap_trendlines,
            allow_fake_retest=self.fake_retest_traps,
            allow_break_retest=self.break_retest_continuations,
            allow_unenticed_reversal=self.unenticed_reversals,
            trendlines=lines_tf,
            consumed_keys=tf_used,
            status_note=note_out,
        )
        if sig is not None and raw_key is not None:
            tagged_reason = sig.reason if f"[{tf_label}]" in sig.reason else f"[{tf_label}] {sig.reason}"
            tagged_sig = TrapSignal(
                side=sig.side,
                level_kind=sig.level_kind,
                level_price=sig.level_price,
                setup_idx=sig.setup_idx,
                tp=sig.tp,
                sl=sig.sl,
                reason=tagged_reason,
                swift_exit_candles=sig.swift_exit_candles,
                stagnation_exit_candles=sig.stagnation_exit_candles,
            )
            return tagged_sig, (f"{prefix}{raw_key[0]}", raw_key[1], raw_key[2])
        return None, None

    def on_price(self, price: float, now: datetime | None = None) -> None:
        self.last_price = float(price)
        self._last_tick_ts = now or datetime.now()
        closed = self.builder.update(price, now=self._last_tick_ts)
        if closed is not None:
            self._refresh_zones()

    def evaluate(self, price: float | None = None, now: datetime | None = None) -> TrapSignal | None:
        if price is not None:
            self.last_price = float(price)
        if now is not None:
            self._last_tick_ts = now
        m1 = self.builder.candles
        if len(m1) < 3 or self.last_price is None:
            return None
        if not self.zones and not self.trendlines:
            self._refresh_zones()
        if (
            not self.zones
            and not self.vwam_patterns
            and not self.double_trap_trendlines
            and not self.fake_retest_traps
            and not self.break_retest_continuations
            and not self.unenticed_reversals
        ):
            return None

        if (
            self.forbid_late_candle_seconds > 0
            and self._last_tick_ts is not None
            and self.builder.current_candle is not None
        ):
            elapsed = (self._last_tick_ts - self.builder.current_candle.timestamp).total_seconds()
            cutoff = max(1, self.builder.candle_seconds - self.forbid_late_candle_seconds)
            if cutoff <= elapsed < self.builder.candle_seconds:
                self.pattern_note = "late-sec-wait"
                return None

        cur = self.builder.current_candle
        has_live = self.intrabar_entry and cur is not None and cur.timestamp > m1[-1].timestamp
        if not has_live:
            marker = (len(m1), m1[-1].timestamp)
            if marker == self._last_closed_marker:
                return None
            self._last_closed_marker = marker

        live_m1 = m1 + [cur] if has_live else m1
        tf_order = self.mtf_timeframes if self.mtf_scan else [1]
        best_note: str = ""

        for tf_min in tf_order:
            tf_label = self._tf_label(tf_min)
            closed_tf = m1 if tf_min <= 1 else aggregate_candles(m1, tf_min)
            if len(closed_tf) < 3:
                continue
            zones_tf = (
                self.zones
                if tf_min <= 1
                else detect_dual_zones(closed_tf, min_candles=self.min_level_candles)
            )
            lines_tf = (
                self.trendlines
                if tf_min <= 1
                else detect_wick_trendlines(closed_tf, tolerance=self.level_tolerance * 0.5)
            )

            note_closed: list[str] = []
            sig, full_key = self._scan_tf(
                tf_label, closed_tf, zones_tf, lines_tf, self.last_price, note_closed
            )
            if sig is not None and full_key is not None:
                self.consumed_keys.add(full_key)
                self.pattern_note = ""
                return sig
            if note_closed and (tf_min == 1 or not best_note):
                best_note = note_closed[0]

            if has_live:
                live_tf = live_m1 if tf_min <= 1 else aggregate_candles(live_m1, tf_min)
                if len(live_tf) >= 3:
                    note_live: list[str] = []
                    sig_live, live_key = self._scan_tf(
                        tf_label, live_tf, zones_tf, lines_tf, self.last_price, note_live
                    )
                    if sig_live is not None and live_key is not None:
                        self.consumed_keys.add(live_key)
                        self.pattern_note = ""
                        return sig_live
                    if note_live and (tf_min == 1 or not best_note):
                        best_note = note_live[0]

        self.pattern_note = best_note
        return None

    def summary_text(self) -> str:
        n1 = len(self.builder.candles)
        last_sup = next((z for z in reversed(self.zones) if z.kind == "support"), None)
        last_res = next((z for z in reversed(self.zones) if z.kind == "resistance"), None)
        s_txt = f"{last_sup.wick_line:.2f}" if last_sup else "-"
        r_txt = f"{last_res.wick_line:.2f}" if last_res else "-"
        suffix = f" | {self.pattern_note}" if self.pattern_note else ""
        return f"M1:{n1} | {self.bias} | S:{s_txt} | R:{r_txt}{suffix}"


def build_strategy(
    config: dict[str, Any],
    *,
    cache_path: str | Path | None = None,
) -> LiquidityTrapStrategy | SameLevelStrategy:
    """Config ke mutabiq active trading strategy banata hai."""
    name = str(config.get("strategy", {}).get("name", "liquidity_trap")).strip().lower()
    if name == "same_level_rule":
        return SameLevelStrategy(config, cache_path=cache_path)
    return LiquidityTrapStrategy(config, cache_path=cache_path)
