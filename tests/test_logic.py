"""Bina browser ke chalne wale logic aur file-rule tests (Qamar AI agent FX)."""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import agent  # noqa: E402
from config_loader import DEFAULT_CONFIG, load_config  # noqa: E402
from journal import Journal  # noqa: E402
from news_filter import NewsEvent, NewsFilter  # noqa: E402
from state import AgentState  # noqa: E402
from strategy import (  # noqa: E402
    Candle,
    CandleBuilder,
    DualZone,
    LiquidityTrapStrategy,
    SameLevelStrategy,
    TrapSignal,
    WickTrendline,
    aggregate_candles,
    build_strategy,
    detect_dual_zones,
    detect_levels,
    detect_liquidity_trap_signal,
    detect_macro_bias,
    detect_trap_signal,
    detect_wick_trendlines,
    is_fflc_chop,
)
from terminal import ControlNotFoundError, TerminalError, _parse_all_numbers, _parse_number  # noqa: E402
from trade_engine import (  # noqa: E402
    Trade,
    TradeEngine,
    compute_tp_sl,
    profit_pct_of_target,
    trailing_lock_price,
)


class FakeVoice:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def say(self, text: str) -> None:
        self.messages.append(text)


class FakeTerminal:
    def __init__(self) -> None:
        self.volume_set: float | None = None
        self.clicked_sides: list[str] = []
        self.positions: list[dict] = []
        self.mid_prices: list[float | None] = []
        self.balance: float | None = 100.0
        self.tp_sl_calls: list[tuple[float, float]] = []
        self.modified_sls: list[float] = []
        self.screenshots: list[str] = []
        self.closed_calls: int = 0

        self.fail_volume: bool = False
        self.fail_click: bool = False
        self.fail_tp_sl: bool = False
        self.fail_modify_sl: bool = False
        self.close_succeeds: bool = True

    def set_volume(self, lots: float) -> None:
        if self.fail_volume:
            raise TerminalError("Volume field error")
        self.volume_set = lots

    def click_trade_button(self, side: str) -> None:
        if self.fail_click:
            raise ControlNotFoundError(f"{side} button nahi mila")
        self.clicked_sides.append(side)

    def get_open_positions(self) -> list[dict]:
        return list(self.positions)

    def get_mid_price(self) -> float | None:
        if not self.mid_prices:
            return None
        if len(self.mid_prices) == 1:
            return self.mid_prices[0]
        return self.mid_prices.pop(0)

    def set_tp_sl(self, tp: float, sl: float) -> None:
        if self.fail_tp_sl:
            raise TerminalError("TP/SL field nahi mila")
        self.tp_sl_calls.append((tp, sl))

    def modify_position_sl(self, new_sl: float) -> None:
        if self.fail_modify_sl:
            raise TerminalError("Modify SL fail")
        self.modified_sls.append(new_sl)

    def close_first_position(self) -> bool:
        self.closed_calls += 1
        return self.close_succeeds

    def screenshot(self, path: str) -> None:
        self.screenshots.append(str(path))

    def get_balance(self) -> float | None:
        return self.balance


def _base_config() -> dict:
    return load_config(PROJECT_ROOT / "config.yaml")


# ---------------------------------------------------------------------------
# 1. Trade Math Tests
# ---------------------------------------------------------------------------

def test_compute_tp_sl_buy() -> None:
    tp, sl = compute_tp_sl("buy", 3675.10, 5.0, 3.0)
    assert tp == 3680.10 and sl == 3672.10


def test_compute_tp_sl_sell() -> None:
    tp, sl = compute_tp_sl("sell", 3675.10, 5.0, 3.0)
    assert tp == 3670.10 and sl == 3678.10


def test_compute_tp_sl_invalid_side() -> None:
    try:
        compute_tp_sl("hold", 3675.10, 5.0, 3.0)
        raise AssertionError("Expected ValueError")
    except ValueError:
        pass


def test_profit_pct_buy_stages() -> None:
    assert abs(profit_pct_of_target("buy", 3675.10, 3680.10, 3675.10) - 0.0) < 1e-6
    assert abs(profit_pct_of_target("buy", 3675.10, 3680.10, 3677.60) - 0.50) < 1e-6
    assert abs(profit_pct_of_target("buy", 3675.10, 3680.10, 3680.10) - 1.0) < 1e-6
    assert profit_pct_of_target("buy", 3675.10, 3680.10, 3674.10) < 0


def test_profit_pct_sell_stages() -> None:
    assert abs(profit_pct_of_target("sell", 3675.10, 3670.10, 3675.10) - 0.0) < 1e-6
    assert abs(profit_pct_of_target("sell", 3675.10, 3670.10, 3672.60) - 0.50) < 1e-6
    assert abs(profit_pct_of_target("sell", 3675.10, 3670.10, 3670.10) - 1.0) < 1e-6


def test_profit_pct_zero_target() -> None:
    assert profit_pct_of_target("buy", 3675.0, 3675.0, 3677.0) == 0.0


def test_trailing_lock_price_buy() -> None:
    assert trailing_lock_price("buy", 3675.10, 3680.10, 0.30) == 3676.60


def test_trailing_lock_price_sell() -> None:
    assert trailing_lock_price("sell", 3675.10, 3670.10, 0.30) == 3673.60


# ---------------------------------------------------------------------------
# 2. Price & Number Parsing Tests
# ---------------------------------------------------------------------------

def test_parse_number_comma_price() -> None:
    assert _parse_number("3,674.90") == 3674.90
    assert _parse_number("\u20663,628.95\u2069") == 3628.95


def test_parse_number_button_label() -> None:
    assert _parse_number("Buy 3,675.10") == 3675.10


def test_parse_number_empty_and_none() -> None:
    assert _parse_number("") is None
    assert _parse_number(None) is None


def test_parse_number_text_without_digits() -> None:
    assert _parse_number("Sell Gold XAU/USD") is None


def test_parse_all_numbers_position_row() -> None:
    nums = _parse_all_numbers("XAU/USD Buy 0.01 3,675.10 3,680.10 3,672.10 +2.50")
    assert 3675.10 in nums and 0.01 in nums and 2.50 in nums


# ---------------------------------------------------------------------------
# 3. News Filter Tests
# ---------------------------------------------------------------------------

def test_news_filter_filters_only_usd_high() -> None:
    cfg = _base_config()
    karachi = ZoneInfo("Asia/Karachi")
    base = datetime(2026, 11, 27, 18, 0, tzinfo=karachi)
    nf = NewsFilter.from_events(
        cfg,
        [
            NewsEvent("EUR Rate", "EUR", "High", base),
            NewsEvent("USD Speech", "USD", "Medium", base),
            NewsEvent("USD Minor", "USD", "Low", base),
            NewsEvent("USD NFP", "USD", "High", base + timedelta(hours=2)),
        ],
    )
    blocked, _, _ = nf.check(base)
    assert blocked is False
    blocked2, _, title = nf.check(base + timedelta(hours=2))
    assert blocked2 is True and title == "USD NFP"


def test_news_filter_window_15_before_30_after() -> None:
    cfg = _base_config()
    karachi = ZoneInfo("Asia/Karachi")
    ev_dt = datetime(2026, 11, 27, 18, 30, tzinfo=karachi)
    nf = NewsFilter.from_events(cfg, [NewsEvent("CPI", "USD", "High", ev_dt)])

    assert nf.check(ev_dt - timedelta(minutes=16))[0] is False
    assert nf.check(ev_dt - timedelta(minutes=15))[0] is True
    assert nf.check(ev_dt)[0] is True
    assert nf.check(ev_dt + timedelta(minutes=30))[0] is True
    assert nf.check(ev_dt + timedelta(minutes=31))[0] is False


def test_news_timezone_eastern_to_karachi() -> None:
    cfg = _base_config()
    nf = NewsFilter(cfg, preload_events=[])
    dt_karachi = nf._parse_datetime("01-15-2026", "8:30am")
    assert dt_karachi is not None
    # January is EST (UTC-5); Asia/Karachi is UTC+5 => +10 hours => 18:30
    assert dt_karachi.hour == 18 and dt_karachi.minute == 30


def test_news_skips_all_day_and_tentative() -> None:
    cfg = _base_config()
    nf = NewsFilter(cfg, preload_events=[])
    assert nf._parse_datetime("11-27-2026", "All Day") is None
    assert nf._parse_datetime("11-27-2026", "Tentative") is None


def test_news_next_event() -> None:
    cfg = _base_config()
    karachi = ZoneInfo("Asia/Karachi")
    now = datetime(2026, 11, 27, 15, 0, tzinfo=karachi)
    nf = NewsFilter.from_events(
        cfg,
        [
            NewsEvent("Past", "USD", "High", now - timedelta(hours=1)),
            NewsEvent("Later", "USD", "High", now + timedelta(hours=4)),
            NewsEvent("Soon", "USD", "High", now + timedelta(hours=1)),
        ],
    )
    nxt = nf.next_event(now)
    assert nxt is not None and nxt.title == "Soon"


def test_news_fail_closed_behavior() -> None:
    cfg = _base_config()
    cfg["news_filter"]["fail_closed"] = True
    nf_closed = NewsFilter(cfg, preload_events=None)
    nf_closed.last_error = "timeout"
    blocked, _, title = nf_closed.check()
    assert blocked is True and "fail-closed" in (title or "")

    cfg["news_filter"]["fail_closed"] = False
    nf_open = NewsFilter(cfg, preload_events=None)
    nf_open.last_error = "timeout"
    assert nf_open.check()[0] is False


# ---------------------------------------------------------------------------
# 4. State & Lots Tests
# ---------------------------------------------------------------------------

def test_state_default_and_lots() -> None:
    state = AgentState(_base_config())
    assert state.risk_level() == "Normal"
    assert state.current_lots() == 0.01
    state.set_risk_level("Medium")
    assert state.current_lots() == 0.02
    state.set_risk_level("High")
    assert state.current_lots() == 0.03
    state.set_risk_level("Low")
    assert state.current_lots() == 0.005


def test_state_unknown_level_fallback() -> None:
    state = AgentState(_base_config())
    state.set_risk_level("UnknownLevel")
    assert state.current_lots() == 0.01


def test_state_toggles_and_stop() -> None:
    state = AgentState(_base_config())
    assert state.voice_on is True
    state.set_voice(False)
    assert state.voice_on is False
    assert state.news_filter_on is True
    state.set_news_filter(False)
    assert state.news_filter_on is False
    assert state.stop_requested is False
    state.request_stop()
    assert state.stop_requested is True
    state.clear_stop()
    assert state.stop_requested is False


# ---------------------------------------------------------------------------
# 5. Config Tests (Section 6 compliance + deep merge)
# ---------------------------------------------------------------------------

def test_config_matches_section_6() -> None:
    cfg = _base_config()
    assert cfg["agent_name"] == "Qamar AI agent FX"
    assert cfg["terminal"]["url"] == "https://my.exness.market/webtrading/"
    assert cfg["terminal"]["symbol"] == "XAU/USD"
    assert cfg["terminal"]["browser_profile_dir"] == "qamar-browser"
    assert cfg["trading"]["random_test_mode"] is False
    assert cfg["trading"]["auto_start"] is True
    assert cfg["trading"]["trade_cooldown_seconds"] == 10
    assert cfg["trading"]["poll_seconds"] == 2
    assert cfg["trading"]["max_spread"] == 0.60
    assert cfg["trading"]["tp_distance"] == 5.0
    assert cfg["trading"]["sl_distance"] == 3.0
    assert cfg["trading"]["breakeven_trigger_pct"] == 0.50
    assert cfg["trading"]["breakeven_offset"] == 0.0
    assert cfg["trading"]["rr_ratio"] == 3.0
    assert cfg["trading"]["entry_confirm_timeout_seconds"] == 10.0
    assert cfg["trading"]["trailing_trigger_pct"] == 0.50
    assert cfg["trading"]["trailing_lock_pct"] == 0.30
    assert cfg["strategy"]["name"] == "liquidity_trap"
    assert cfg["strategy"]["min_level_candles"] == 2
    assert cfg["strategy"]["max_sl_distance"] == 5.0
    assert cfg["strategy"]["rr_ratio"] == 3.0
    assert cfg["strategy"]["swift_exit_candles"] == 3
    assert cfg["strategy"]["vwam_patterns"] is True
    assert cfg["strategy"]["double_trap_trendlines"] is True
    assert cfg["strategy"]["fake_retest_traps"] is True
    assert cfg["strategy"]["break_retest_continuations"] is True
    assert cfg["strategy"]["unenticed_reversals"] is True
    assert cfg["strategy"]["max_spatial_gap"] == 0.35
    assert cfg["strategy"]["forbid_late_candle_seconds"] == 5
    assert cfg["strategy"]["mtf_scan"] is True
    assert cfg["strategy"]["intrabar_entry"] is True
    assert cfg["strategy"]["stagnation_exit_candles"] == 4
    assert cfg["strategy"]["level_tp_offset"] == 2.00
    assert cfg["strategy"]["allow_naive_bounce"] is False
    assert cfg["strategy"]["min_swing_size"] == 1.00
    assert cfg["risk"]["lots"] == {"Normal": 0.01, "Medium": 0.02, "High": 0.03, "Low": 0.005}
    assert cfg["risk"]["post_loss_action"] == "none"
    assert cfg["risk"]["balance_point"] is None
    assert "daily_loss_limit_pct" not in cfg["risk"]
    assert cfg["risk"]["daily_loss_limit_usd"] == 14.01
    assert cfg["risk"]["equity_drawdown_lock_pct"] == 5.0
    assert cfg["risk"]["daily_reset_timezone"] == "Asia/Karachi"
    assert cfg["risk"]["daily_reset_hour"] == 0
    assert cfg["risk"]["max_consecutive_losses"] == 3
    assert cfg["risk"]["consecutive_losses"]["max_losses"] == 3
    for removed_k in ("cooldown_minutes", "lock_duration", "lock_reset_mode", "post_lock_mode", "post_lock_first_trade_lot"):
        assert removed_k not in cfg["risk"]["consecutive_losses"]
    assert cfg["risk"]["max_open_positions"] == 1
    assert cfg["risk"]["max_total_exposure_lots"] == 0.05
    assert cfg["ai"]["fail_open"] is False
    assert cfg["news_filter"]["minutes_before"] == 15
    assert cfg["news_filter"]["minutes_after"] == 30
    assert cfg["news_filter"]["currencies"] == ["USD"]
    assert cfg["news_filter"]["impact"] == "High"
    assert cfg["news_filter"]["fail_closed"] is True
    assert cfg["voice"]["enabled"] is True
    assert cfg["voice"]["advisor_voice_enabled"] is True
    assert cfg["voice"]["speed"] == 1.05
    assert cfg["voice"]["mic_default"] == "off"
    assert cfg["voice"]["mic_enabled"] is False
    assert cfg["voice"]["auto_commentary"] is False
    assert cfg["voice"]["single_speech_lock"] is True
    assert cfg["voice"]["chat_and_voice_same_history"] is True
    assert cfg["voice"]["stt_language"] == "auto"
    assert "band karo" in cfg["voice"]["stop_phrases"]
    assert cfg["trading"]["tpsl_fidelity"] == "strict"
    assert cfg["tts"]["engine"] == "edge"
    assert cfg["tts"]["voice"] == "ur-PK-AsadNeural"
    assert "urdu_voice" not in cfg["tts"] and "english_voice" not in cfg["tts"]
    v = cfg["voice"]
    vo = cfg["voice_optimization"]
    assert vo["tts_retry"] == 2
    assert vo["tts_retry_delay_seconds"] == 1.0
    assert v["stt_model"] == "small"
    assert v["stt_beam_size"] == 5
    assert v["stt_best_of"] == 5
    assert v["stt_temperature"] == 0.0
    assert v["stt_confirm_threshold"] == 0.45
    assert v["silence_end_ms"] == 1200
    assert v["narration_interval_seconds"] == 60
    assert v["commentary_silence_seconds"] == 60
    assert cfg["tools"]["enabled"] is True
    assert cfg["tools"]["default_weather_city"] == "Karachi"
    assert cfg["advisor"]["enabled"] is True
    assert cfg["advisor"]["require_user_confirmation"] is True


def test_config_deep_merge_partial_yaml() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "partial.yaml"
        p.write_text('agent_name: "Qamar AI agent FX"\ntrading:\n  poll_seconds: 5\n', encoding="utf-8")
        cfg = load_config(p)
        assert cfg["trading"]["poll_seconds"] == 5
        assert cfg["trading"]["tp_distance"] == DEFAULT_CONFIG["trading"]["tp_distance"]
        assert cfg["risk"]["lots"]["High"] == 0.03


def test_config_missing_and_invalid() -> None:
    try:
        load_config("nonexistent_config_12345.yaml")
        raise AssertionError("Expected FileNotFoundError")
    except FileNotFoundError:
        pass

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "bad.yaml"
        p.write_text("trading:\n  tp_distance: -1\n", encoding="utf-8")
        try:
            load_config(p)
            raise AssertionError("Expected ValueError")
        except ValueError:
            pass


# ---------------------------------------------------------------------------
# 6. Journal Tests
# ---------------------------------------------------------------------------

def test_journal_record_and_read() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        j = Journal(Path(tmp) / "trades_log.jsonl")
        j.record("open", side="buy", entry=3675.10, volume=0.01)
        j.record("close", result="closed-tp")
        rows = j.read_all()
        assert len(rows) == 2
        assert rows[0]["event"] == "open" and "timestamp" in rows[0]
        assert rows[1]["result"] == "closed-tp"


# ---------------------------------------------------------------------------
# 7. Trade Engine + Mock Terminal Tests
# ---------------------------------------------------------------------------

def _make_engine(tmp_dir: str) -> tuple[TradeEngine, FakeTerminal, Journal, FakeVoice, AgentState]:
    cfg = _base_config()
    cfg["trading"]["poll_seconds"] = 0.01
    state = AgentState(cfg)
    term = FakeTerminal()
    journal = Journal(Path(tmp_dir) / "trades_log.jsonl")
    voice = FakeVoice()
    engine = TradeEngine(cfg, state, term, journal, voice)
    return engine, term, journal, voice, state


def test_engine_open_trade_uses_actual_entry_price() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, voice, _ = _make_engine(tmp)
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,675.50", "numbers": [0.01, 3675.50]}]
        trade = engine.open_trade("buy")
        assert trade is not None
        assert trade.entry == 3675.50
        assert trade.tp == 3680.50 and trade.sl == 3672.50
        assert term.volume_set == 0.01
        assert term.clicked_sides == ["buy"]
        assert journal.read_all()[-1]["event"] == "open"
        assert len(voice.messages) >= 1


def test_engine_open_trade_volume_fail_cancels() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        term.fail_volume = True
        trade = engine.open_trade("buy")
        assert trade is None
        assert term.clicked_sides == []
        assert journal.read_all()[-1]["event"] == "skip"


def test_engine_open_trade_unconfirmed_entry_no_double_click() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        term.positions = []
        # Speed up _wait_for_entry for unit test
        orig = engine._wait_for_entry
        engine._wait_for_entry = lambda side, timeout_s=0.05: orig(side, timeout_s=0.05)  # type: ignore
        trade = engine.open_trade("sell")
        assert trade is None
        assert len(term.clicked_sides) == 1
        assert journal.read_all()[-1]["reason"] == "entry_unconfirmed"


def test_engine_case6_tp_sl_fail_closes_position() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,675.00", "numbers": [0.01, 3675.00]}]
        term.fail_tp_sl = True
        term.close_succeeds = True
        trade = engine.open_trade("buy")
        assert trade is None
        assert term.closed_calls == 1
        assert "error_tp_sl_failed.png" in term.screenshots[0]
        events = [r["event"] for r in journal.read_all()]
        assert "error" in events and "close" in events
        assert journal.read_all()[-1]["result"] == "closed-unprotected"


def test_engine_case6_tp_sl_fail_close_fails_sets_khatra() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, _, voice, state = _make_engine(tmp)
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,675.00", "numbers": [0.01, 3675.00]}]
        term.fail_tp_sl = True
        term.close_succeeds = False
        trade = engine.open_trade("buy")
        assert trade is not None and trade.status == "unprotected"
        assert "DANGER" in state.status and state.is_alert is True
        assert any("close it manually" in m.lower() for m in voice.messages)


def test_engine_trailing_at_50_pct_and_tp_hit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        trade = Trade("buy", 3675.10, 3680.10, 3672.10, 0.01, "2026-11-27T12:00:00")
        term.mid_prices = [3677.60, 3680.20]
        result = engine.monitor_trade(trade)
        assert result == "closed-tp"
        assert trade.trailing_on is True
        assert trade.sl == 3676.60
        assert term.modified_sls == [3676.60]
        events = [r["event"] for r in journal.read_all()]
        assert events == ["trail", "close"]


def test_engine_trailing_fail_keeps_old_sl() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, _, _, _ = _make_engine(tmp)
        term.fail_modify_sl = True
        trade = Trade("buy", 3675.10, 3680.10, 3672.10, 0.01, "2026-11-27T12:00:00")
        term.mid_prices = [3677.60, 3672.00]
        result = engine.monitor_trade(trade)
        assert result == "closed-sl"
        assert trade.sl == 3672.10 and trade.trailing_on is False


def test_engine_kill_switch_stops_monitor() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, _, _, state = _make_engine(tmp)
        trade = Trade("buy", 3675.10, 3680.10, 3672.10, 0.01, "2026-11-27T12:00:00")
        term.mid_prices = [3675.50]
        state.request_stop()
        assert engine.monitor_trade(trade) == "stopped / kill switch"


def test_engine_on_trade_closed_and_balance_point() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        assert engine.on_trade_closed("closed-tp") == "continue"
        assert engine.on_trade_closed("closed-sl") == "continue"
        assert journal.read_all()[-1]["event"] == "post_loss"

        assert engine.balance_below_point() is False
        engine.config["risk"]["balance_point"] = 50.0
        term.balance = 45.0
        assert engine.balance_below_point() is True
        term.balance = None
        assert engine.balance_below_point() is True


def test_decide_entry_modes() -> None:
    cfg = _base_config()
    assert agent.decide_entry(cfg) == (None, "waiting-candles")

    strat = SameLevelStrategy(cfg)
    assert agent.decide_entry(cfg, strat, 3625.0) == (None, "waiting-setup")

    # Build a full resistance trap sequence via CandleBuilder
    base = datetime(2026, 11, 27, 10, 0)
    strat.builder.candles = [
        _c(base, 0, 3620.0, 3623.0, 3619.5, 3622.5),  # green -> support 3619.5
        _c(base, 1, 3622.5, 3626.0, 3622.0, 3625.5),  # green
        _c(base, 2, 3629.5, 3630.0, 3627.5, 3628.0),  # red -> resistance 3630.0
        _c(base, 3, 3628.0, 3628.2, 3625.5, 3626.0),  # red
        _c(base, 4, 3626.0, 3629.8, 3625.8, 3629.4),  # green bounce toward R
        _c(base, 5, 3629.6, 3629.9, 3628.0, 3628.4),  # red at R (sellers trap!)
    ]
    strat.levels = detect_levels(strat.builder.candles)
    sig, reason = agent.decide_entry(cfg, strat, 3630.25)
    assert sig is not None and sig.side == "buy"
    assert sig.tp == 3632.00 and sig.sl == 3619.50
    assert "resistance-trap" in reason


def _c(base: datetime, minute: int, o: float, h: float, l: float, c: float) -> Candle:
    return Candle(base + timedelta(minutes=minute), o, h, l, c)


def test_strategy_two_plus_candles_create_levels() -> None:
    base = datetime(2026, 11, 27, 10, 0)
    candles = [
        _c(base, 0, 3620.0, 3622.0, 3619.0, 3621.5),  # green 1
        _c(base, 1, 3621.5, 3624.0, 3621.0, 3623.5),  # green 2 -> support
        _c(base, 2, 3623.5, 3626.0, 3623.0, 3625.5),  # green 3 (3 candles)
        _c(base, 3, 3625.5, 3627.0, 3624.0, 3624.5),  # red 1
        _c(base, 4, 3624.5, 3625.0, 3622.5, 3623.0),  # red 2 -> resistance
    ]
    levels = detect_levels(candles)
    assert len(levels) == 2
    assert levels[0].kind == "support" and levels[0].price == 3619.0 and levels[0].candle_count == 3
    assert levels[1].kind == "resistance" and levels[1].price == 3627.0 and levels[1].candle_count == 2


def test_strategy_one_candle_does_not_create_level() -> None:
    base = datetime(2026, 11, 27, 10, 0)
    candles = [
        _c(base, 0, 3620.0, 3622.0, 3619.5, 3621.5),  # 1 green only
        _c(base, 1, 3621.5, 3622.0, 3620.0, 3620.5),  # 1 red only
        _c(base, 2, 3620.5, 3622.5, 3620.0, 3621.8),  # 1 green only
    ]
    assert detect_levels(candles) == []


def test_strategy_levels_alternate() -> None:
    base = datetime(2026, 11, 27, 10, 0)
    candles = [
        _c(base, 0, 3620.0, 3622.0, 3619.0, 3621.5),  # green
        _c(base, 1, 3621.5, 3624.0, 3621.0, 3623.5),  # green -> support
        _c(base, 2, 3623.5, 3623.8, 3622.0, 3622.5),  # 1 red only (ignored)
        _c(base, 3, 3622.5, 3625.0, 3622.0, 3624.5),  # green
        _c(base, 4, 3624.5, 3626.0, 3624.0, 3625.5),  # green (should NOT make 2nd support)
        _c(base, 5, 3625.5, 3627.5, 3624.5, 3625.0),  # red
        _c(base, 6, 3625.0, 3625.2, 3623.0, 3623.5),  # red -> resistance
        _c(base, 7, 3623.5, 3625.0, 3622.8, 3624.8),  # green
        _c(base, 8, 3624.8, 3626.2, 3624.5, 3626.0),  # green -> support
    ]
    levels = detect_levels(candles)
    assert [l.kind for l in levels] == ["support", "resistance", "support"]


def test_strategy_resistance_trap_buy() -> None:
    base = datetime(2026, 11, 27, 10, 0)
    candles = [
        _c(base, 0, 3620.5, 3623.0, 3620.0, 3622.5),  # support = 3620.0
        _c(base, 1, 3622.5, 3626.0, 3622.0, 3625.5),
        _c(base, 2, 3629.5, 3630.0, 3627.5, 3628.0),  # resistance = 3630.0
        _c(base, 3, 3628.0, 3628.2, 3625.5, 3626.0),
        _c(base, 4, 3626.0, 3629.6, 3625.8, 3629.2),  # move toward resistance
        _c(base, 5, 3629.5, 3629.8, 3628.2, 3628.5),  # red candle at resistance
    ]
    levels = detect_levels(candles)
    sig, key = detect_trap_signal(candles, levels, current_price=3630.25)
    assert sig is not None and key is not None
    assert sig.side == "buy"
    assert sig.tp == 3632.00  # crowd SL above resistance
    assert sig.sl == 3620.00  # crowd TP at support


def test_strategy_support_trap_sell() -> None:
    base = datetime(2026, 11, 27, 10, 0)
    candles = [
        _c(base, 0, 3629.5, 3630.0, 3627.5, 3628.0),  # resistance = 3630.0
        _c(base, 1, 3628.0, 3628.2, 3624.5, 3625.0),
        _c(base, 2, 3620.5, 3623.0, 3620.0, 3622.5),  # support = 3620.0
        _c(base, 3, 3622.5, 3625.0, 3622.0, 3624.5),
        _c(base, 4, 3624.5, 3624.8, 3620.4, 3620.8),  # move down toward support
        _c(base, 5, 3620.5, 3621.8, 3620.2, 3621.5),  # green candle at support
    ]
    levels = detect_levels(candles)
    sig, key = detect_trap_signal(candles, levels, current_price=3619.75)
    assert sig is not None and key is not None
    assert sig.side == "sell"
    assert sig.tp == 3618.00  # crowd SL below support
    assert sig.sl == 3630.00  # crowd TP at resistance


def test_strategy_multi_level_and_consumed_no_retrigger() -> None:
    base = datetime(2026, 11, 27, 10, 0)
    candles = [
        _c(base, 0, 3615.5, 3618.0, 3615.0, 3617.5),  # S1 = 3615.0
        _c(base, 1, 3617.5, 3621.0, 3617.0, 3620.5),
        _c(base, 2, 3625.5, 3626.0, 3623.0, 3623.5),  # R1 = 3626.0
        _c(base, 3, 3623.5, 3624.0, 3621.0, 3621.5),
        _c(base, 4, 3619.5, 3622.0, 3619.0, 3621.5),  # S2 = 3619.0
        _c(base, 5, 3621.5, 3624.0, 3621.0, 3623.5),
        _c(base, 6, 3629.5, 3630.0, 3627.5, 3628.0),  # R2 = 3630.0
        _c(base, 7, 3628.0, 3628.2, 3625.5, 3626.0),
        _c(base, 8, 3625.0, 3625.8, 3623.0, 3625.6),  # move toward R1 (3626.0)
        _c(base, 9, 3625.7, 3625.9, 3624.2, 3624.5),  # red at R1
    ]
    levels = detect_levels(candles)
    assert len(levels) == 4
    consumed: set[tuple[int, int]] = set()
    sig, key = detect_trap_signal(candles, levels, current_price=3626.25, consumed_keys=consumed)
    assert sig is not None and sig.side == "buy" and sig.level_price == 3626.0
    assert sig.tp == 3628.00 and sig.sl == 3619.00

    assert key is not None
    consumed.add(key)
    sig2, _ = detect_trap_signal(candles, levels, current_price=3626.25, consumed_keys=consumed)
    assert sig2 is None


def test_strategy_candle_builder_1m_from_live_prices() -> None:
    builder = CandleBuilder(candle_seconds=60)
    t0 = datetime(2026, 11, 27, 10, 0, 5)
    assert builder.update(3620.0, t0) is None
    assert builder.update(3621.5, t0 + timedelta(seconds=20)) is None
    assert builder.update(3619.8, t0 + timedelta(seconds=35)) is None
    assert builder.update(3621.0, t0 + timedelta(seconds=50)) is None
    closed = builder.update(3621.2, t0 + timedelta(seconds=60))
    assert closed is not None
    assert (closed.open, closed.high, closed.low, closed.close, closed.color) == (
        3620.0, 3621.5, 3619.8, 3621.0, "green"
    )


def test_engine_open_trade_uses_strategy_tp_sl_and_slippage_guard() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, _, _, _ = _make_engine(tmp)
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,630.25", "numbers": [0.01, 3630.25]}]
        trade = engine.open_trade("buy", reason="same-level", tp=3632.00, sl=3620.00)
        assert trade is not None
        assert trade.tp == 3632.00 and trade.sl == 3620.00
        assert term.tp_sl_calls == [(3632.00, 3620.00)]

        # Slippage past strategy TP triggers protective close after previous trade closes
        engine._close(trade, "closed-tp", "done")
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,633.00", "numbers": [0.01, 3633.00]}]
        bad_trade = engine.open_trade("buy", reason="same-level", tp=3632.00, sl=3620.00)
        assert bad_trade is None
        assert term.closed_calls == 1


# ---------------------------------------------------------------------------
# 8. Qamar Browser & File Content Rules (Section 14 & 15)
# ---------------------------------------------------------------------------

def test_spelling_consistency() -> None:
    forbidden = "k" + "amar"
    for ext in ("*.py", "*.bat", "*.yaml", "*.md"):
        for path in PROJECT_ROOT.rglob(ext):
            if ".venv" in path.parts or "models" in path.parts or "qamar-browser" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            assert forbidden not in text, f"Forbidden typo mila in {path}"


def test_no_legacy_browser_artifacts() -> None:
    legacy_fn = "chrome_" + "debug"
    legacy_num = "922" + "2"
    for ext in ("*.py", "*.bat", "*.yaml", "*.md"):
        for path in PROJECT_ROOT.rglob(ext):
            if ".venv" in path.parts or "models" in path.parts or path.name == "DESIGN.md":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            assert legacy_fn not in text, f"Purana {legacy_fn} mila in {path}"
            assert legacy_num not in text, f"Purana {legacy_num} mila in {path}"


def test_no_user_facing_debug_or_port_words() -> None:
    user_facing_files = [
        "risk_panel.py",
        "agent.py",
        "voice.py",
        "live_voice.py",
        "advisor.py",
        "assistant_tools.py",
        "trade_engine.py",
        "news_filter.py",
        "state.py",
        "strategy.py",
        "ai_advisor.py",
        "journal.py",
        "config_loader.py",
        "config.yaml",
        "README.md",
        "run_agent.bat",
        "run_agent_v2.bat",
        "qamar_browser.bat",
        "diagnose.bat",
        "make_desktop_icon.bat",
        "install.sh",
        "run_agent.sh",
        "qamar_browser.sh",
        "diagnose.sh",
        "make_desktop_icon.sh",
    ]
    pattern = re.compile(r"\b(?:debug|port)\b", re.IGNORECASE)
    for rel in user_facing_files:
        text = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        assert not pattern.search(text), f"User-facing debug/port word mila in {rel}"


def test_news_filter_refresh_xml_parsing() -> None:
    xml_body = b"""<?xml version="1.0" encoding="UTF-8"?>
    <weeklyevents>
      <event>
        <title>Non-Farm Employment Change</title>
        <country>USD</country>
        <date>01-15-2026</date>
        <time>8:30am</time>
        <impact>High</impact>
      </event>
      <event>
        <title>Minor Speech</title>
        <country>USD</country>
        <date>01-15-2026</date>
        <time>10:00am</time>
        <impact>Medium</impact>
      </event>
      <event>
        <title>EUR Bank Holiday</title>
        <country>EUR</country>
        <date>01-15-2026</date>
        <time>All Day</time>
        <impact>High</impact>
      </event>
    </weeklyevents>"""

    class _FakeResp:
        content = xml_body

        @staticmethod
        def raise_for_status() -> None:
            return None

    cfg = _base_config()
    nf = NewsFilter(cfg)
    with patch("news_filter.requests.get", return_value=_FakeResp()):
        assert nf.refresh() is True
    assert nf.last_error is None
    nxt = nf.next_event(datetime(2026, 1, 15, 0, 0, tzinfo=ZoneInfo("Asia/Karachi")))
    assert nxt is not None and nxt.title == "Non-Farm Employment Change"
    assert nxt.dt.hour == 18 and nxt.dt.minute == 30


def test_news_filter_refresh_failure_keeps_old_events() -> None:
    cfg = _base_config()
    karachi = ZoneInfo("Asia/Karachi")
    ev = NewsEvent("Existing NFP", "USD", "High", datetime(2026, 11, 27, 18, 30, tzinfo=karachi))
    nf = NewsFilter.from_events(cfg, [ev])
    with patch("news_filter.requests.get", side_effect=ConnectionError("offline")):
        assert nf.refresh() is False
    assert nf.last_error is not None
    assert nf.check(datetime(2026, 11, 27, 18, 30, tzinfo=karachi))[0] is True


def test_voice_off_and_fallback() -> None:
    from voice import Voice

    cfg = _base_config()
    state = AgentState(cfg)
    v = Voice(cfg, state, enable_audio_io=False)
    state.set_voice(False)
    v.say("Khamosh rehna chahiye")
    assert v._queue.empty() is True
    v._engine = None
    v._speak_once("Fallback message")
    v.stop()


def test_no_legacy_tts_anywhere() -> None:
    legacy_tts = "py" + "ttsx3"
    for ext in ("*.py", "*.txt", "*.bat"):
        for path in PROJECT_ROOT.rglob(ext):
            if ".venv" in path.parts or path.name == "test_logic.py":
                continue
            txt = path.read_text(encoding="utf-8", errors="ignore").lower()
            assert legacy_tts not in txt, f"Old robotic {legacy_tts} mila in {path}"


def test_engine_sell_trailing_and_tp_hit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        trade = Trade("sell", 3675.10, 3670.10, 3678.10, 0.01, "2026-11-27T12:00:00")
        term.mid_prices = [3672.60, 3670.00]
        result = engine.monitor_trade(trade)
        assert result == "closed-tp"
        assert trade.trailing_on is True
        assert trade.sl == 3673.60
        assert term.modified_sls == [3673.60]
        assert journal.read_all()[0]["event"] == "trail"


def test_engine_unprotected_retry_recovers_tp_sl() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, _, _, state = _make_engine(tmp)
        engine.tp_sl_retry_seconds = 0.0
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,675.00", "numbers": [0.01, 3675.00]}]
        term.mid_prices = [3680.50]
        trade = Trade("buy", 3675.00, 3680.00, 3672.00, 0.01, "2026-11-27T12:00:00", status="unprotected")
        state.set_status("KHATRA: trade khuli hai, TP/SL nahi laga!", is_alert=True)
        result = engine.monitor_trade(trade)
        assert result == "closed-tp"
        assert term.tp_sl_calls == [(3680.00, 3672.00)]
        assert state.is_alert is False


def test_terminal_constants_and_stealth_script() -> None:
    import terminal

    assert terminal.LOCATE_TIMEOUT_MS == 3000
    assert terminal.LOCATE_RETRIES == 3
    assert terminal.LOCATE_RETRY_WAIT_S == 2
    assert "navigator" in terminal.STEALTH_INIT_SCRIPT
    assert "webdriver" in terminal.STEALTH_INIT_SCRIPT
    assert "window.chrome.runtime" in terminal.STEALTH_INIT_SCRIPT


def test_qamar_link_matches_between_terminal_and_helper() -> None:
    import qamar_browser
    import terminal

    assert terminal._QAMAR_LINK == qamar_browser._QAMAR_LINK == 9223


def test_terminal_uses_installed_chrome_and_stealth() -> None:
    src = (PROJECT_ROOT / "terminal.py").read_text(encoding="utf-8")
    assert 'channel="chrome"' in src
    assert "STEALTH_INIT_SCRIPT" in src
    assert "Qamar browser - XAU/USD" in src


def test_qamar_browser_helper_and_bat_rules() -> None:
    helper_src = (PROJECT_ROOT / "qamar_browser.py").read_text(encoding="utf-8")
    assert "chrome.exe" in helper_src and "qamar-browser" in helper_src
    bat_src = (PROJECT_ROOT / "qamar_browser.bat").read_text(encoding="utf-8")
    assert "qamar_browser.py" in bat_src and "agent.py" not in bat_src


def test_all_bat_files_have_crlf_endings() -> None:
    bats = list(PROJECT_ROOT.glob("*.bat"))
    assert len(bats) >= 5
    for bat in bats:
        raw = bat.read_bytes()
        assert b"\r\n" in raw, f"CRLF missing in {bat.name}"
        stripped = raw.replace(b"\r\n", b"")
        assert b"\n" not in stripped, f"Unix LF found in {bat.name}"


def test_logo_assets_exist() -> None:
    assert (PROJECT_ROOT / "logo.png").stat().st_size > 100
    assert (PROJECT_ROOT / "logo.ico").stat().st_size > 100


# ---------------------------------------------------------------------------
# 9. Agent Lock Tests
# ---------------------------------------------------------------------------

def test_agent_lock_lifecycle_and_stale_recovery() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        lock_file = Path(tmp) / "agent.lock"
        assert agent._take_lock(lock_file, pid=1111) is True
        assert lock_file.read_text(encoding="utf-8") == "1111"

        # Fresh lock blocks second agent
        assert agent._take_lock(lock_file, pid=2222) is False

        # Stale lock (> 60s) is replaced
        old_t = time.time() - (agent.LOCK_STALE_SECONDS + 10)
        os.utime(lock_file, (old_t, old_t))
        assert agent._take_lock(lock_file, pid=3333) is True
        assert lock_file.read_text(encoding="utf-8") == "3333"

        # Drop lock allows re-acquire
        agent._drop_lock(lock_file)
        assert not lock_file.exists()
        assert agent._take_lock(lock_file, pid=4444) is True


def test_live_monitor_waits_until_position_actually_closes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        term.is_live_terminal = True  # type: ignore

        polls = {"n": 0}

        def _fake_positions() -> list[dict]:
            polls["n"] += 1
            # First 2 polls still open even though price >= TP, 3rd poll closed on Exness
            if polls["n"] < 3:
                return [{"raw": "XAU/USD Buy 0.01 3,675.10", "numbers": [3675.10, 0.01]}]
            return []

        term.get_open_positions = _fake_positions  # type: ignore
        term.mid_prices = [3680.50, 3680.60, 3680.60]
        trade = Trade("buy", 3675.10, 3680.10, 3672.10, 0.01, "2026-11-27T12:00:00")
        result = engine.monitor_trade(trade)
        assert polls["n"] == 3
        assert result == "closed-tp"
        assert journal.read_all()[-1]["event"] == "close"


def test_agent_loop_strict_single_trade_and_reanalysis_after_close() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["trading"]["poll_seconds"] = 0.01
        cfg["trading"]["trade_cooldown_seconds"] = 0.0
        cfg["strategy"]["name"] = "same_level_rule"
        a = agent.Agent(PROJECT_ROOT / "config.yaml", project_root=Path(tmp), user_settings_path=Path(tmp) / "us.json")
        a.config = cfg
        a.state = AgentState(cfg)
        a.voice = FakeVoice()  # type: ignore
        a.journal = Journal(Path(tmp) / "loop.jsonl")
        a.news = NewsFilter.from_events(cfg, [])
        a.strategy = SameLevelStrategy(cfg)

        class _SeqTerminal(FakeTerminal):
            is_live_terminal = True

            def __init__(self) -> None:
                super().__init__()
                self.step = 0

            def get_open_positions(self) -> list[dict]:
                self.step += 1
                # Steps 1-2: pehle se open position baghair TP/SL -> next trade BLOCKED!
                if self.step <= 2:
                    return [{"raw": "XAU/USD Buy 0.01 3,625.00 Add Add", "numbers": [3625.00, 0.01], "has_tp": False, "has_sl": False}]
                # Steps 3-5: position closed -> openTrade #1 -> monitor sees open then close!
                if self.step == 3:
                    return []
                if self.step == 4:
                    return [{"raw": "XAU/USD Buy 0.01 3,630.25", "numbers": [3630.25, 0.01], "has_tp": True, "has_sl": True}]
                if self.step == 5:
                    return [{"raw": "XAU/USD Buy 0.01 3,630.25", "numbers": [3630.25, 0.01], "has_tp": True, "has_sl": True}]
                a.state.request_stop()
                return []

        seq_term = _SeqTerminal()
        seq_term.mid_prices = [3630.25] * 10
        a._lock_path = Path(tmp) / "agent.lock"
        a.state.set_ai(False)
        a.terminal = seq_term  # type: ignore
        a.engine = TradeEngine(cfg, a.state, seq_term, a.journal, a.voice, on_price=a.strategy.on_price)

        base = datetime(2026, 11, 27, 10, 0)
        a.strategy.builder.candles = [
            _c(base, 0, 3620.5, 3623.0, 3620.0, 3622.5),
            _c(base, 1, 3622.5, 3626.0, 3622.0, 3625.5),
            _c(base, 2, 3629.5, 3630.0, 3627.5, 3628.0),
            _c(base, 3, 3628.0, 3628.2, 3625.5, 3626.0),
            _c(base, 4, 3626.0, 3629.6, 3625.8, 3629.2),
            _c(base, 5, 3629.5, 3629.8, 3628.2, 3628.5),
        ]
        a.strategy.levels = detect_levels(a.strategy.builder.candles)
        a._loop()

        # Exactly 1 new trade opened ONLY after the unprotected existing trade closed!
        assert seq_term.clicked_sides == ["buy"]
        assert seq_term.tp_sl_calls == [(3632.00, 3620.00)]
        events = [r["event"] for r in a.journal.read_all()]
        assert "open" in events and "close" in events


def test_risk_panel_glass_ui_controls() -> None:
    from risk_panel import RiskPanel

    cfg = _base_config()
    state = AgentState(cfg)
    flags = {"started": 0, "killed": 0, "sent": [], "ptt": []}
    nf = NewsFilter.from_events(
        cfg,
        [NewsEvent("Average Hourly Earnings m/m", "USD", "High", datetime(2026, 12, 4, 23, 40, tzinfo=ZoneInfo("Asia/Karachi")))],
    )
    with tempfile.TemporaryDirectory() as tmp:
        settings_path = Path(tmp) / "user_settings.json"
        panel = RiskPanel(
            cfg,
            state,
            on_start=lambda: flags.__setitem__("started", flags["started"] + 1),
            on_kill=lambda: flags.__setitem__("killed", flags["killed"] + 1),
            news_filter=nf,
            on_chat_send=lambda txt: flags["sent"].append(txt),
            on_ptt_start=lambda: flags["ptt"].append("down"),
            on_ptt_stop=lambda: flags["ptt"].append("up"),
            user_settings_path=settings_path,
        )
        try:
            # Voice picker dropdown & Sun lo removed cleanly; single voice Asad fixed
            assert state.selected_voice == "ur-PK-AsadNeural"
            assert not hasattr(panel, "_voice_combo")
            assert not hasattr(panel, "_preview_btn_ids")

            panel.select_risk("High")
            assert state.risk_level() == "High" and state.current_lots() == 0.03
            panel.select_risk("Low")
            assert state.risk_level() == "Low" and state.current_lots() == 0.005

            panel.toggle_voice()
            assert state.voice_on is False
            panel.toggle_voice()
            assert state.voice_on is True
            # Default Mic is OFF; header Muse Mic & CONTROLS Mic & Chat Call stay synced
            assert state.mic_on is False
            panel.toggle_mic()
            assert state.mic_on is True
            panel.toggle_mic()
            assert state.mic_on is False
            panel.toggle_news()
            assert state.news_filter_on is False

            # Header Chat switch replaces static LIVE pill & opens/closes Chat without killing voice
            assert "Chat" in panel.canvas.itemcget(panel._chat_btn_ids["lbl"], "text")
            assert panel._call_mic_btn_ids
            panel._refresh_status()
            assert panel.canvas.itemcget(panel._status_text, "fill") == "#15803d"

            panel.toggle_chat()
            assert state.chat_open is True and panel._chat_win is not None
            assert panel._chat_mic_btn is not None
            panel._chat_mic_btn.invoke()
            assert state.mic_on is True and "On Call" in panel._chat_mic_btn.cget("text")
            panel._chat_mic_btn.invoke()
            assert state.mic_on is False and "Call" in panel._chat_mic_btn.cget("text")
            panel.push_chat_message({"id": "u1", "role": "user", "text": "Gold price?\u0905", "source": "chat"})
            panel.push_chat_message({"id": "a1", "role": "agent", "text": "Gold abhi \u0905 3639 par hai.", "source": "chat"})
            panel._drain_chat_queue()
            chat_txt = panel._chat_text_widget.get("1.0", "end")  # type: ignore[union-attr]
            assert "Gold price?" in chat_txt and "Gold abhi" in chat_txt
            assert not re.search(r"[\u0900-\u097F]", chat_txt)

            panel._chat_entry_var.set("Time kya hai?")  # type: ignore[union-attr]
            panel._send_chat_input()
            assert flags["sent"] == ["Time kya hai?"]
            panel._on_ptt_press()
            panel._on_ptt_release()
            assert flags["ptt"] == ["down", "up"]

            # Closing Chat leaves Voice & Trading uninterrupted
            panel.toggle_chat()
            assert state.chat_open is False and panel._chat_win is None
            assert state.voice_on is True and flags["killed"] == 0

            panel._handle_start_click()
            assert flags["started"] == 1
            state.set_running(True)
            state.set_status("Scanning (Candles:1 | S:- | R:-)")
            panel._refresh_status()
            assert "RUNNING" in panel.canvas.itemcget(panel._start_btn_ids["txt"], "text")

            state.set_status("DANGER: Trade is open without TP/SL!", is_alert=True)
            panel._refresh_status()
            assert panel.canvas.itemcget(panel._status_text, "fill") == "#991b1b"
        finally:
            panel._on_window_close()
        assert flags["killed"] == 1


def test_liquidity_trap_dual_zone_geometry() -> None:
    base = datetime(2026, 11, 30, 10, 0)
    candles = [
        _c(base, 0, 3622.0, 3623.0, 3619.5, 3620.0),  # push down into low 3619.5
        _c(base, 1, 3620.2, 3622.5, 3620.0, 3622.0),  # green 1
        _c(base, 2, 3622.0, 3626.0, 3621.8, 3625.5),  # green 2 -> support zone
        _c(base, 3, 3625.5, 3630.5, 3625.0, 3629.5),  # push up into peak 3630.5
        _c(base, 4, 3629.4, 3629.8, 3627.0, 3627.5),  # red 1
        _c(base, 5, 3627.5, 3627.8, 3625.0, 3625.5),  # red 2 -> resistance zone
    ]
    zones = detect_dual_zones(candles)
    assert len(zones) == 2
    sup, res = zones[0], zones[1]
    assert sup.kind == "support" and sup.wick_line == 3619.5 and sup.body_line == 3620.0
    assert res.kind == "resistance" and res.wick_line == 3630.5 and res.body_line == 3629.5


def test_liquidity_trap_multi_timeframe_aggregation_and_bias() -> None:
    base = datetime(2026, 11, 30, 10, 0)
    m1 = [_c(base, i, 3620.0 + i * 0.2, 3620.5 + i * 0.2, 3619.8 + i * 0.2, 3620.3 + i * 0.2) for i in range(10)]
    m5 = aggregate_candles(m1, 5)
    assert len(m5) == 2
    assert m5[0].open == 3620.0 and m5[0].close == m1[4].close
    assert m5[0].high == max(x.high for x in m1[:5])
    assert m5[0].low == min(x.low for x in m1[:5])

    # Uptrend HH + HL sequence
    trend = [
        _c(base, 0, 3610.0, 3613.0, 3609.0, 3612.0),  # S1 = 3609
        _c(base, 1, 3612.0, 3615.0, 3611.5, 3614.5),
        _c(base, 2, 3614.5, 3616.0, 3613.0, 3613.5),  # R1 = 3616
        _c(base, 3, 3613.5, 3614.0, 3611.5, 3612.0),
        _c(base, 4, 3612.0, 3615.0, 3611.0, 3614.5),  # S2 = 3611 (> 3609)
        _c(base, 5, 3614.5, 3618.0, 3614.0, 3617.5),
        _c(base, 6, 3617.5, 3620.0, 3616.5, 3617.0),  # R2 = 3620 (> 3616)
        _c(base, 7, 3617.0, 3617.2, 3615.0, 3615.5),
    ]
    assert detect_macro_bias(trend) == "uptrend"


def test_liquidity_trap_scenario_a_exact_bounce_sell_and_buy() -> None:
    base = datetime(2026, 11, 30, 10, 0)
    # Resistance zone at body=3629.5, wick=3630.0 -> 2 red bounce candles without breaking 3630.0 -> SELL
    candles_sell = [
        _c(base, 0, 3620.0, 3623.0, 3619.5, 3622.5),  # S
        _c(base, 1, 3622.5, 3626.0, 3622.0, 3625.5),
        _c(base, 2, 3629.5, 3630.0, 3627.5, 3628.0),  # R (body=3629.5, wick=3630.0)
        _c(base, 3, 3628.0, 3628.5, 3625.5, 3626.0),
        _c(base, 4, 3626.0, 3628.8, 3625.8, 3628.5),  # approach from below
        _c(base, 5, 3629.4, 3629.9, 3628.2, 3628.4),  # reaction red 1 (no break)
        _c(base, 6, 3628.4, 3628.7, 3627.4, 3627.6),  # reaction red 2 -> SELL
    ]
    zones_s = detect_dual_zones(candles_sell)
    sig_s, key_s = detect_liquidity_trap_signal(candles_sell, zones_s, current_price=3627.6)
    assert sig_s is not None and key_s is not None
    assert sig_s.side == "sell" and "zone-bounce" in sig_s.reason
    assert sig_s.sl == 3630.30  # 3630.0 + 0.30 wick buffer
    assert abs((3627.6 - sig_s.tp) - 5.0 * (sig_s.sl - 3627.6)) < 0.05  # 1:5 R:R

    # Support zone at body=3620.5, wick=3620.0 -> 2 green bounce candles without breaking 3620.0 -> BUY
    candles_buy = [
        _c(base, 0, 3629.5, 3630.0, 3627.5, 3628.0),  # R
        _c(base, 1, 3628.0, 3628.2, 3624.5, 3625.0),
        _c(base, 2, 3620.5, 3623.0, 3620.0, 3622.5),  # S (body=3620.5, wick=3620.0)
        _c(base, 3, 3622.5, 3625.0, 3622.0, 3624.5),
        _c(base, 4, 3624.5, 3624.8, 3621.2, 3621.5),  # approach from above
        _c(base, 5, 3620.6, 3621.9, 3620.1, 3621.7),  # reaction green 1 (no break)
        _c(base, 6, 3621.7, 3622.8, 3621.5, 3622.6),  # reaction green 2 -> BUY
    ]
    zones_b = detect_dual_zones(candles_buy)
    sig_b, key_b = detect_liquidity_trap_signal(candles_buy, zones_b, current_price=3622.6)
    assert sig_b is not None and key_b is not None
    assert sig_b.side == "buy" and "zone-bounce" in sig_b.reason
    assert sig_b.sl == 3619.70
    assert abs((sig_b.tp - 3622.6) - 5.0 * (3622.6 - sig_b.sl)) < 0.05


def test_liquidity_trap_scenario_b_fakeout_sweep_sell_and_buy() -> None:
    base = datetime(2026, 11, 30, 10, 0)
    # Resistance sweep above 3630.0 then snap-back close inside body 3629.5 -> SELL
    candles_r = [
        _c(base, 0, 3620.0, 3623.0, 3619.5, 3622.5),
        _c(base, 1, 3622.5, 3626.0, 3622.0, 3625.5),
        _c(base, 2, 3629.5, 3630.0, 3627.5, 3628.0),  # R wick=3630.0, body=3629.5
        _c(base, 3, 3628.0, 3628.2, 3625.5, 3626.0),
        _c(base, 4, 3626.0, 3629.0, 3625.8, 3628.8),  # approach from below
        _c(base, 5, 3628.8, 3631.2, 3628.6, 3630.6),  # fake breakout into void space (sweep=3631.2)
        _c(base, 6, 3630.6, 3630.9, 3628.2, 3628.5),  # aggressive close back inside (< 3629.5) -> SELL!
    ]
    zones_r = detect_dual_zones(candles_r)
    sig_r, _ = detect_liquidity_trap_signal(candles_r, zones_r, current_price=3628.5)
    assert sig_r is not None and sig_r.side == "sell"
    assert "liquidity-sweep" in sig_r.reason
    assert sig_r.sl == 3631.50  # 3631.2 + 0.30 beyond sweep wick
    assert sig_r.tp == round(3628.5 - 5.0 * (3631.50 - 3628.5), 2)  # 1:5 R:R = 3613.50
    assert sig_r.swift_exit_candles == 3

    # Support sweep below 3620.0 then snap-back close inside > 3620.5 -> BUY
    candles_s = [
        _c(base, 0, 3629.5, 3630.0, 3627.5, 3628.0),
        _c(base, 1, 3628.0, 3628.2, 3624.5, 3625.0),
        _c(base, 2, 3620.5, 3623.0, 3620.0, 3622.5),  # S wick=3620.0, body=3620.5
        _c(base, 3, 3622.5, 3625.0, 3622.0, 3624.5),
        _c(base, 4, 3624.5, 3624.8, 3621.0, 3621.2),  # approach from above
        _c(base, 5, 3621.2, 3621.4, 3618.8, 3619.2),  # fake breakdown into void space (sweep=3618.8)
        _c(base, 6, 3619.2, 3621.8, 3619.0, 3621.5),  # aggressive close back inside (> 3620.5) -> BUY!
    ]
    zones_s = detect_dual_zones(candles_s)
    sig_s, _ = detect_liquidity_trap_signal(candles_s, zones_s, current_price=3621.5)
    assert sig_s is not None and sig_s.side == "buy"
    assert "liquidity-sweep" in sig_s.reason
    assert sig_s.sl == 3618.50
    assert sig_s.tp == round(3621.5 + 5.0 * (3621.5 - 3618.50), 2)


def test_liquidity_trap_rejects_excessive_risk_above_5_dollars() -> None:
    base = datetime(2026, 11, 30, 10, 0)
    candles = [
        _c(base, 0, 3620.0, 3623.0, 3619.5, 3622.5),
        _c(base, 1, 3622.5, 3626.0, 3622.0, 3625.5),
        _c(base, 2, 3629.5, 3630.0, 3627.5, 3628.0),
        _c(base, 3, 3628.0, 3628.2, 3625.5, 3626.0),
        _c(base, 4, 3626.0, 3629.0, 3625.8, 3628.8),
        _c(base, 5, 3628.8, 3637.0, 3628.6, 3635.5),  # huge 8.0 spike exceeding $5 ceiling
        _c(base, 6, 3635.5, 3635.7, 3628.2, 3628.5),
    ]
    zones = detect_dual_zones(candles)
    sig, _ = detect_liquidity_trap_signal(candles, zones, current_price=3628.5, max_sl_distance=5.0)
    assert sig is None


def test_liquidity_trap_swift_3_candle_profit_exit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        candle_count = {"n": 10}
        engine.candle_count_fn = lambda: candle_count["n"]
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,621.50", "numbers": [0.01, 3621.50]}]
        trade = engine.open_trade("buy", reason="liquidity-sweep", tp=3636.50, sl=3618.50, swift_exit_candles=3)
        assert trade is not None and trade.swift_exit_candles == 3 and trade.entry_candle_idx == 10

        def _advancing_mid() -> float:
            candle_count["n"] += 1
            # Holds mid-way through candle 3..5 without closing early under strict TP/SL fidelity, then hits full TP!
            return 3625.00 if candle_count["n"] < 15 else 3636.80

        term.get_mid_price = _advancing_mid  # type: ignore
        result = engine.monitor_trade(trade)
        assert result == "closed-tp"
        assert candle_count["n"] == 15
        assert "TP hit" in journal.read_all()[-1]["reason"]


def test_build_strategy_switcher_and_mtf_no_premature_trigger() -> None:
    cfg = _base_config()
    assert isinstance(build_strategy(cfg), LiquidityTrapStrategy)
    cfg2 = _base_config()
    cfg2["strategy"]["name"] = "same_level_rule"
    assert isinstance(build_strategy(cfg2), SameLevelStrategy)

    # Forming an M5 zone at the end of 20 M1 candles must not trigger on its own forming candles
    strat = LiquidityTrapStrategy(cfg)
    base = datetime(2026, 11, 30, 10, 0)
    for i in range(25):
        p = 3620.0 + (i % 6)
        strat.on_price(p, now=base + timedelta(minutes=i))
    for z in strat.zones:
        assert z.end_idx < len(strat.builder.candles)


def test_vwam_v_pattern_single_sweep_buy() -> None:
    base = datetime(2026, 11, 30, 12, 0)
    # R=3628.0 -> drop to support S=3624.0 -> sharp single rally to 3627.9 -> 1 non-breaching red candle -> BUY
    candles = [
        _c(base, 0, 3626.5, 3628.0, 3626.2, 3627.8),  # R anchor 3628.0
        _c(base, 1, 3627.8, 3627.9, 3625.5, 3625.7),  # aggressive drop
        _c(base, 2, 3625.7, 3625.8, 3624.0, 3624.3),  # support low 3624.0
        _c(base, 3, 3624.3, 3626.8, 3624.2, 3626.6),  # sharp V rejection upward
        _c(base, 4, 3626.6, 3627.8, 3626.5, 3627.7),  # pushes straight back to R
        _c(base, 5, 3627.7, 3627.95, 3627.0, 3627.2), # single non-breaching red bait candle
    ]
    zones = detect_dual_zones(candles)
    sig, key = detect_liquidity_trap_signal(
        candles, zones, current_price=3627.2, allow_vwam=True, allow_bounce=False
    )
    assert sig is not None and key is not None
    assert sig.side == "buy"
    assert "v-pattern-sweep-buy" in sig.reason
    assert sig.sl == 3623.70  # 3624.0 - 0.30 wick buffer (<= $5 risk ceiling)
    assert abs((sig.tp - 3627.2) - 5.0 * (3627.2 - sig.sl)) < 0.05


def test_vwam_a_pattern_single_sweep_sell() -> None:
    base = datetime(2026, 11, 30, 12, 0)
    # S=3624.0 -> rally to resistance R=3628.0 -> sharp single drop to 3624.1 -> 1 non-breaching green candle -> SELL
    candles = [
        _c(base, 0, 3625.5, 3625.8, 3624.0, 3624.2),  # S anchor 3624.0
        _c(base, 1, 3624.2, 3626.5, 3624.1, 3626.3),  # rally to R
        _c(base, 2, 3626.3, 3628.0, 3626.2, 3627.7),  # resistance high 3628.0
        _c(base, 3, 3627.7, 3627.8, 3625.2, 3625.4),  # sharp A rejection downward
        _c(base, 4, 3625.4, 3625.5, 3624.2, 3624.3),  # pushes straight back to S
        _c(base, 5, 3624.3, 3625.0, 3624.05, 3624.8), # single non-breaching green bait candle
    ]
    zones = detect_dual_zones(candles)
    sig, key = detect_liquidity_trap_signal(
        candles, zones, current_price=3624.8, allow_vwam=True, allow_bounce=False
    )
    assert sig is not None and key is not None
    assert sig.side == "sell"
    assert "a-pattern-sweep-sell" in sig.reason
    assert sig.sl == 3628.30  # 3628.0 + 0.30 wick buffer
    assert abs((3624.8 - sig.tp) - 5.0 * (sig.sl - 3624.8)) < 0.05


def test_vwam_w_pattern_forbids_red_trap_and_triggers_on_breach() -> None:
    base = datetime(2026, 11, 30, 12, 0)
    # W-pattern: H_key=3630.0 -> L1=3622.0 -> H_mid=3627.2 (65% retracement) -> L2=3623.0 (gap > L1)
    candles = [
        _c(base, 0, 3628.5, 3630.0, 3628.0, 3628.2),  # H_key = 3630.0
        _c(base, 1, 3628.2, 3628.4, 3624.5, 3624.8),
        _c(base, 2, 3624.8, 3625.0, 3622.0, 3622.4),  # L1 = 3622.0
        _c(base, 3, 3622.4, 3627.2, 3622.3, 3626.8),  # H_mid = 3627.2 (65% of 8.0 move)
        _c(base, 4, 3626.8, 3626.9, 3623.0, 3623.5),  # L2 = 3623.0 (structural gap +1.0 above L1)
        _c(base, 5, 3623.5, 3629.6, 3623.4, 3629.4),  # rally toward H_key
        _c(base, 6, 3629.4, 3629.9, 3628.5, 3628.7),  # FALSE RED TRAP at H_key -> MUST NOT BUY OR SELL!
    ]
    zones = detect_dual_zones(candles)
    note: list[str] = []
    sig_trap, _ = detect_liquidity_trap_signal(
        candles, zones, current_price=3628.7, allow_vwam=True, allow_bounce=False, status_note=note
    )
    assert sig_trap is None
    assert note == ["W-wait"]

    # Mandatory breach candle closes cleanly above H_key + breakout_buffer (3630.15) -> BUY!
    candles_breach = candles + [_c(base, 7, 3628.7, 3631.4, 3628.6, 3631.0)]
    sig_buy, _ = detect_liquidity_trap_signal(
        candles_breach, zones, current_price=3631.0, allow_vwam=True, allow_bounce=False
    )
    assert sig_buy is not None and sig_buy.side == "buy"
    assert "w-pattern-breach-buy" in sig_buy.reason
    assert sig_buy.level_price == 3630.0
    assert 3626.0 <= sig_buy.sl < 3631.0


def test_vwam_m_pattern_forbids_green_trap_and_triggers_on_breach() -> None:
    base = datetime(2026, 11, 30, 12, 0)
    # M-pattern: L_key=3620.0 -> H1=3628.0 -> L_mid=3623.2 (60% retracement) -> H2=3628.2 -> green trap @ L_key -> breach SELL
    candles = [
        _c(base, 0, 3621.5, 3622.0, 3620.0, 3621.8),  # L_key = 3620.0
        _c(base, 1, 3621.8, 3626.0, 3621.6, 3625.8),
        _c(base, 2, 3625.8, 3628.0, 3625.5, 3627.6),  # H1 = 3628.0
        _c(base, 3, 3627.6, 3627.7, 3623.2, 3623.6),  # L_mid = 3623.2 (60% pullback)
        _c(base, 4, 3623.6, 3628.2, 3623.5, 3627.5),  # H2 = 3628.2 (retest / slight trap breach above H1)
        _c(base, 5, 3627.5, 3627.6, 3620.4, 3620.6),  # drop to L_key
        _c(base, 6, 3620.6, 3621.8, 3620.1, 3621.4),  # FALSE GREEN TRAP at L_key -> MUST NOT BUY OR SELL!
    ]
    zones = detect_dual_zones(candles)
    note: list[str] = []
    sig_trap, _ = detect_liquidity_trap_signal(
        candles, zones, current_price=3621.4, allow_vwam=True, allow_bounce=False, status_note=note
    )
    assert sig_trap is None
    assert note == ["M-wait"]

    # Mandatory breach candle closes cleanly below L_key - breakout_buffer (3619.85) -> SELL!
    candles_breach = candles + [_c(base, 7, 3621.4, 3621.5, 3618.7, 3619.0)]
    sig_sell, _ = detect_liquidity_trap_signal(
        candles_breach, zones, current_price=3619.0, allow_vwam=True, allow_bounce=False
    )
    assert sig_sell is not None and sig_sell.side == "sell"
    assert "m-pattern-breach-sell" in sig_sell.reason
    assert sig_sell.level_price == 3620.0
    assert 3619.0 < sig_sell.sl <= 3624.0


def test_liquidity_trap_strategy_live_vwam_integration() -> None:
    cfg = _base_config()
    strat = LiquidityTrapStrategy(cfg)
    assert strat.vwam_patterns is True and strat.allow_naive_bounce is False
    base = datetime(2026, 11, 30, 12, 0)
    seq = [
        (3628.5, 3630.0, 3628.0, 3628.2),
        (3628.2, 3628.4, 3624.5, 3624.8),
        (3624.8, 3625.0, 3622.0, 3622.4),
        (3622.4, 3627.2, 3622.3, 3626.8),
        (3626.8, 3626.9, 3623.0, 3623.5),
        (3623.5, 3629.6, 3623.4, 3629.4),
        (3629.4, 3629.9, 3628.5, 3628.7),  # red trap -> W-wait
        (3628.7, 3631.4, 3628.6, 3631.0),  # breach -> BUY
    ]
    strat.builder.candles = [_c(base, i, o, h, l, c) for i, (o, h, l, c) in enumerate(seq[:7])]
    strat._refresh_zones()
    assert strat.evaluate(3628.7) is None
    assert "W-wait" in strat.summary_text()

    strat.builder.candles.append(_c(base, 7, *seq[7]))
    strat._refresh_zones()
    sig = strat.evaluate(3631.0)
    assert sig is not None and sig.side == "buy" and "w-pattern-breach-buy" in sig.reason


def test_vwam_blocks_naive_bounce_and_swift_exit_ignores_tiny_spread() -> None:
    cfg = _base_config()
    strat = LiquidityTrapStrategy(cfg)
    base = datetime(2026, 11, 30, 12, 0)
    # 2 consecutive red candles at resistance (retail bounce): V needs green->red single candle,
    # and allow_naive_bounce=False must NOT fade it into a retail SELL!
    strat.builder.candles = [
        _c(base, 0, 3620.0, 3623.0, 3619.5, 3622.5),
        _c(base, 1, 3622.5, 3626.0, 3622.0, 3625.5),
        _c(base, 2, 3629.5, 3630.0, 3627.5, 3628.0),
        _c(base, 3, 3628.0, 3628.5, 3625.5, 3626.0),
        _c(base, 4, 3626.0, 3628.8, 3625.8, 3628.5),
        _c(base, 5, 3629.4, 3629.9, 3628.2, 3628.4),
        _c(base, 6, 3628.4, 3628.7, 3627.4, 3627.6),
    ]
    strat._refresh_zones()
    assert strat.evaluate(3627.6) is None

    # Strict TP/SL fidelity must NEVER early-close a trade before TP/SL
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, _, _, _ = _make_engine(tmp)
        candle_count = {"n": 13}
        engine.candle_count_fn = lambda: candle_count["n"]
        trade = Trade("buy", 3621.50, 3636.50, 3618.50, 0.01, "2026-11-30T12:00:00", swift_exit_candles=3, entry_candle_idx=10)
        assert engine._check_swift_candle_exit(trade, 3621.60) is None
        assert engine._check_swift_candle_exit(trade, 3622.20) is None


def test_wick_trendline_color_irrelevant_and_double_trap_resistance_sell() -> None:
    base = datetime(2026, 11, 30, 14, 0)
    # Anchor 1 (idx 0): RED candle highest wick 3628.0
    # Anchor 2 (idx 2): GREEN candle highest wick 3630.0 (color irrelevant; slope +1.0/candle)
    candles_wait = [
        _c(base, 0, 3627.0, 3628.0, 3625.0, 3625.5),  # red Anchor 1
        _c(base, 1, 3625.5, 3626.0, 3623.0, 3624.5),
        _c(base, 2, 3624.5, 3630.0, 3624.3, 3629.0),  # green Anchor 2
        _c(base, 3, 3629.0, 3629.2, 3625.0, 3626.5),  # pull away below line (3631.0)
        _c(base, 4, 3626.5, 3631.0, 3626.4, 3630.8),  # return toward 3rd test
        _c(base, 5, 3631.5, 3632.9, 3631.0, 3631.8),  # Phase 1 retail red bait @ line=3633.0 -> HOLD!
    ]
    lines = detect_wick_trendlines(candles_wait)
    assert any(ln.kind == "resistance" and ln.idx1 == 0 and ln.idx2 == 2 for ln in lines)

    note: list[str] = []
    sig_wait, _ = detect_liquidity_trap_signal(
        candles_wait, [], current_price=3631.8, allow_vwam=True, allow_bounce=False,
        allow_trendlines=True, status_note=note,
    )
    assert sig_wait is None
    assert note == ["3rd-test-wait"]

    # Phase 2-3 upward sweep past line(6)=3634.0 -> Phase 4 violent red snap-back below line(7)=3635.0
    candles_full = candles_wait + [
        _c(base, 6, 3631.8, 3635.2, 3631.7, 3634.5),  # sweep + breakout long bait
        _c(base, 7, 3634.5, 3634.8, 3631.2, 3631.6),  # violent Phase 4 reversal -> SELL
    ]
    sig_sell, _ = detect_liquidity_trap_signal(
        candles_full, [], current_price=3631.6, allow_vwam=True, allow_bounce=False, allow_trendlines=True
    )
    assert sig_sell is not None and sig_sell.side == "sell"
    assert "double-trap-resistance-sell" in sig_sell.reason
    assert sig_sell.sl == 3635.50  # 3635.2 + 0.30 wick buffer
    assert abs((3631.6 - sig_sell.tp) - 5.0 * (sig_sell.sl - 3631.6)) < 0.05


def test_wick_trendline_double_trap_support_buy() -> None:
    base = datetime(2026, 11, 30, 14, 0)
    # Anchor 1 (idx 0): RED candle lowest wick 3620.0; Anchor 2 (idx 2): GREEN lowest wick 3621.0
    candles_wait = [
        _c(base, 0, 3623.0, 3623.5, 3620.0, 3621.0),  # red Anchor 1
        _c(base, 1, 3621.0, 3626.0, 3622.0, 3625.5),  # bounce low above Anchor 2
        _c(base, 2, 3625.5, 3626.0, 3621.0, 3625.0),  # green Anchor 2
        _c(base, 3, 3625.0, 3627.0, 3624.0, 3626.0),  # bounce above line(3)=3621.5
        _c(base, 4, 3626.0, 3626.1, 3622.5, 3622.7),
        _c(base, 5, 3622.6, 3623.4, 3622.55, 3623.1), # Phase 1 green bait @ line(5)=3622.5 -> HOLD!
    ]
    note: list[str] = []
    sig_wait, _ = detect_liquidity_trap_signal(
        candles_wait, [], current_price=3623.1, allow_vwam=True, allow_bounce=False,
        allow_trendlines=True, status_note=note,
    )
    assert sig_wait is None
    assert note == ["3rd-test-wait"]

    candles_full = candles_wait + [
        _c(base, 6, 3623.1, 3623.2, 3621.4, 3621.7),  # sweep below line(6)=3623.0
        _c(base, 7, 3621.7, 3625.5, 3621.6, 3625.0),  # Phase 4 violent reversal above line(7)=3623.5 -> BUY
    ]
    sig_buy, _ = detect_liquidity_trap_signal(
        candles_full, [], current_price=3625.0, allow_vwam=True, allow_bounce=False, allow_trendlines=True
    )
    assert sig_buy is not None and sig_buy.side == "buy"
    assert "double-trap-support-buy" in sig_buy.reason
    assert sig_buy.sl == 3621.10  # 3621.4 - 0.30 wick buffer
    assert abs((sig_buy.tp - 3625.0) - 5.0 * (3625.0 - sig_buy.sl)) < 0.05


def test_spread_guard_blocks_high_spread_in_agent_loop() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["trading"]["poll_seconds"] = 0.01
        cfg["trading"]["max_spread"] = 0.60
        a = agent.Agent(PROJECT_ROOT / "config.yaml", project_root=Path(tmp), user_settings_path=Path(tmp) / "us.json")
        a.config = cfg
        a.state = AgentState(cfg)
        a.voice = FakeVoice()  # type: ignore
        a.journal = Journal(Path(tmp) / "spread.jsonl")
        a.news = NewsFilter.from_events(cfg, [])

        class _WideSpreadTerminal(FakeTerminal):
            def __init__(self) -> None:
                super().__init__()
                self.polls = 0

            def get_spread(self) -> float:
                self.polls += 1
                if self.polls >= 2:
                    a.state.request_stop()
                return 1.25  # wider than 0.60 max_spread

        term = _WideSpreadTerminal()
        term.mid_prices = [3630.0] * 5
        a._lock_path = Path(tmp) / "agent.lock"
        a.state.set_ai(False)
        a.terminal = term  # type: ignore
        a.engine = TradeEngine(cfg, a.state, term, a.journal, a.voice)
        a._loop()
        assert term.clicked_sides == []
        assert "high spread" in a.state.status.lower()


def test_fake_retest_90_percent_trap_resistance_and_support() -> None:
    base = datetime(2026, 11, 30, 15, 0)
    # Resistance Fake Retest (SELL): Anchor1=3630.0, Anchor2=3630.0 -> Breakout -> Dip -> Green Retest -> Flush SELL
    candles_res = [
        _c(base, 0, 3628.0, 3630.0, 3627.5, 3628.5),  # Anchor 1 R=3630.0
        _c(base, 1, 3628.5, 3628.7, 3626.0, 3626.5),
        _c(base, 2, 3626.5, 3630.0, 3626.4, 3628.0),  # Anchor 2 R=3630.0
        _c(base, 3, 3628.0, 3628.5, 3627.0, 3628.2),
        _c(base, 4, 3628.2, 3631.5, 3628.1, 3631.0),  # Phase 1 green breakout > 3630.15
        _c(base, 5, 3631.0, 3631.2, 3629.7, 3630.1),  # Phase 2 red sweep dip to level
        _c(base, 6, 3630.1, 3631.4, 3630.05, 3630.8), # Phase 3 green retest (90% trap) cleanly touching <= +0.35
        _c(base, 7, 3630.8, 3630.9, 3628.9, 3629.1),  # Phase 4 red breakdown < 3629.85 -> SELL!
    ]
    sig_sell, key_sell = detect_liquidity_trap_signal(
        candles_res, [], current_price=3629.1,
        allow_vwam=True, allow_bounce=False, allow_trendlines=True, allow_fake_retest=True,
    )
    assert sig_sell is not None and key_sell is not None
    assert sig_sell.side == "sell" and "fake-retest-sell" in sig_sell.reason
    assert sig_sell.sl == 3631.80  # 3631.5 + 0.30 wick buffer (<= $5 risk)
    assert abs((3629.1 - sig_sell.tp) - 5.0 * (sig_sell.sl - 3629.1)) < 0.05

    # Support Fake Breakdown Retest (BUY): Anchor1=3620.0, Anchor2=3620.0 -> Breakdown -> Bounce -> Red Retest -> Flush BUY
    candles_sup = [
        _c(base, 0, 3622.0, 3622.5, 3620.0, 3621.5),  # Anchor 1 S=3620.0
        _c(base, 1, 3621.5, 3624.0, 3621.3, 3623.5),
        _c(base, 2, 3623.5, 3623.6, 3620.0, 3622.0),  # Anchor 2 S=3620.0
        _c(base, 3, 3622.0, 3623.0, 3621.8, 3621.9),
        _c(base, 4, 3621.9, 3622.0, 3618.5, 3619.0),  # Phase 1 red breakdown < 3619.85
        _c(base, 5, 3619.0, 3620.3, 3618.8, 3619.9),  # Phase 2 green sweep bounce
        _c(base, 6, 3619.9, 3620.05, 3618.7, 3619.2), # Phase 3 red retest closing < 3620.0 (90% sellers trap)
        _c(base, 7, 3619.2, 3621.2, 3619.1, 3620.9),  # Phase 4 green flush > 3620.15 -> BUY!
    ]
    sig_buy, key_buy = detect_liquidity_trap_signal(
        candles_sup, [], current_price=3620.9,
        allow_vwam=True, allow_bounce=False, allow_trendlines=True, allow_fake_retest=True,
    )
    assert sig_buy is not None and key_buy is not None
    assert sig_buy.side == "buy" and "fake-retest-buy" in sig_buy.reason
    assert sig_buy.sl == 3618.20  # 3618.5 - 0.30 wick buffer
    assert abs((sig_buy.tp - 3620.9) - 5.0 * (3620.9 - sig_buy.sl)) < 0.05


def test_spatial_gap_rejects_incomplete_touch() -> None:
    base = datetime(2026, 11, 30, 15, 0)
    # Leaves 0.45 spatial gap below 3630.0 (> max_spatial_gap=0.35) -> must NOT count as valid 3rd-test touch!
    candles_gap = [
        _c(base, 0, 3628.0, 3630.0, 3627.5, 3628.5),
        _c(base, 1, 3628.5, 3628.7, 3626.0, 3626.5),
        _c(base, 2, 3626.5, 3630.0, 3626.4, 3628.0),
        _c(base, 3, 3628.0, 3628.2, 3625.5, 3626.2),
        _c(base, 4, 3626.2, 3629.55, 3626.0, 3629.0),  # 0.45 gap < 3630.0
        _c(base, 5, 3629.0, 3629.55, 3628.0, 3628.2),  # 0.45 gap -> spatial gap unclosed!
    ]
    note: list[str] = []
    sig, _ = detect_liquidity_trap_signal(
        candles_gap, [], current_price=3628.2,
        max_spatial_gap=0.35, allow_vwam=True, allow_bounce=False,
        allow_trendlines=True, allow_fake_retest=True, status_note=note,
    )
    assert sig is None
    assert note == []


def test_late_second_candle_entry_forbidden_until_fresh_open() -> None:
    cfg = _base_config()
    strat = LiquidityTrapStrategy(cfg)
    base = datetime(2026, 11, 30, 15, 0)
    # Build closed W-pattern right up to breach at 15:04 candle
    seq = [
        (3628.5, 3630.0, 3628.0, 3628.2),
        (3628.2, 3628.4, 3624.5, 3624.8),
        (3624.8, 3625.0, 3622.0, 3622.4),
        (3622.4, 3627.2, 3622.3, 3626.8),
        (3626.8, 3626.9, 3623.0, 3623.5),
        (3623.5, 3629.6, 3623.4, 3629.4),
        (3629.4, 3629.9, 3628.5, 3628.7),
    ]
    strat.builder.candles = [_c(base, i, o, h, l, c) for i, (o, h, l, c) in enumerate(seq)]
    strat._refresh_zones()

    # Open 15:07 candle and simulate tick arriving late at second 55 (forbidden zone >= 48s)
    strat.on_price(3628.7, now=base + timedelta(minutes=7, seconds=5))
    strat.on_price(3631.4, now=base + timedelta(minutes=7, seconds=20))
    strat.on_price(3631.0, now=base + timedelta(minutes=7, seconds=55))
    # Close 15:07 cleanly inside builder so signal is ready, while current tick is at 15:08:55!
    strat.on_price(3631.0, now=base + timedelta(minutes=8, seconds=55))
    assert strat.evaluate() is None
    assert strat.pattern_note == "late-sec-wait"

    # Next tick at fresh second 2 of 15:08 (or second 2 of 15:09) clears late-sec block cleanly
    sig = strat.evaluate(3631.0, now=base + timedelta(minutes=8, seconds=2))
    assert sig is not None and sig.side == "buy" and "w-pattern-breach-buy" in sig.reason


def test_candle_builder_cache_persistence_and_stale_gap_prune() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "candles_cache.jsonl"
        b1 = CandleBuilder(candle_seconds=60, cache_path=cache)
        now_base = datetime.now().replace(second=0, microsecond=0) - timedelta(minutes=12)
        # Write 1 old session block (>40 min gap) + 6 fresh contiguous candles ending 2m ago
        old_start = now_base - timedelta(minutes=55)
        for p, dt in [(3600.0, old_start), (3601.0, old_start + timedelta(minutes=1))]:
            b1._append_cache(Candle(dt, p, p + 1, p - 0.5, p + 0.5))
        for i in range(6):
            dt = now_base + timedelta(minutes=i * 2)
            b1.update(3620.0 + i, now=dt)
        b1.update(3626.0, now=now_base + timedelta(minutes=12))  # closes 6th candle
        assert cache.exists()

        b2 = CandleBuilder(candle_seconds=60, cache_path=cache)
        # Old gap >20 min is pruned; recent 6 contiguous candles reload automatically
        assert len(b2.candles) == 6
        assert b2.candles[0].timestamp >= now_base

        # LiquidityTrapStrategy seeded from cache populates zones without re-firing old candle
        cfg = _base_config()
        strat = LiquidityTrapStrategy(cfg, cache_path=cache)
        assert len(strat.builder.candles) == 6
        assert strat.evaluate(3625.0) is None  # old cached last candle does not spuriously fire


def test_agent_lock_clears_dead_pid_when_enabled() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        lock_file = Path(tmp) / "agent.lock"
        # Simulate crash left by dead PID 999999 (<60s old)
        lock_file.write_text("999999", encoding="utf-8")
        assert agent._take_lock(lock_file, check_dead_pid=True) is True
        assert lock_file.read_text(encoding="utf-8") == str(os.getpid())

        # Live PID cannot be evicted even with check_dead_pid=True (unless same PID)
        assert agent._take_lock(lock_file, pid=os.getpid() + 1, check_dead_pid=True) is False


def test_risk_panel_auto_start_flag_from_config() -> None:
    from risk_panel import RiskPanel

    cfg = _base_config()
    state = AgentState(cfg)
    panel = RiskPanel(cfg, state, on_start=lambda: None, on_kill=lambda: None)
    try:
        assert panel.auto_start is True
        panel2 = RiskPanel(cfg, state, on_start=lambda: None, on_kill=lambda: None, auto_start=False)
        assert panel2.auto_start is False
        panel2.root.destroy()
    finally:
        panel.root.destroy()


def test_fflc_chop_and_half_wick_15m_locking() -> None:
    base = datetime(2026, 11, 30, 10, 0)
    fflc = [
        _c(base, 0, 3620.0, 3621.0, 3619.5, 3620.5),  # green
        _c(base, 1, 3620.5, 3620.8, 3619.8, 3620.0),  # red
        _c(base, 2, 3620.0, 3621.2, 3619.9, 3620.9),  # green
        _c(base, 3, 3620.9, 3621.0, 3620.0, 3620.2),  # red
    ]
    assert is_fflc_chop(fflc, min_window=4) is True
    assert detect_levels(fflc, min_candles=2) == []

    z = DualZone("support", body_line=3620.6, wick_line=3620.0, start_idx=0, end_idx=1, candle_count=2)
    assert z.half_wick == 3620.3

    # Feed 65 minutes so 4+ M15 candles exist -> locks macro_tf strictly to '15M'
    cfg = _base_config()
    strat = LiquidityTrapStrategy(cfg)
    for m in range(66):
        price = 3620.0 + ((m // 15) % 2) * 4.0 + (m % 5) * 0.2
        strat.on_price(price, now=base + timedelta(minutes=m))
    assert strat.macro_tf == "15M"


def test_break_and_retest_continuation_buy_and_sell() -> None:
    base = datetime(2026, 11, 30, 16, 0)
    # 2 green candles create support zone (wick=3625.0, body=3625.5, half_wick=3625.25), then break -> retest -> sell
    candles_sell = [
        _c(base, 0, 3625.5, 3627.5, 3625.0, 3627.2),
        _c(base, 1, 3627.2, 3629.0, 3627.0, 3628.8),
        _c(base, 2, 3628.8, 3629.0, 3626.0, 3626.2),
        _c(base, 3, 3626.2, 3626.3, 3624.1, 3624.3),  # Break below 3625.0
        _c(base, 4, 3624.3, 3625.1, 3624.2, 3624.8),  # Retest holding below broken support
        _c(base, 5, 3624.8, 3624.9, 3623.3, 3623.5),  # Continuation red < c_ret.low -> SELL!
    ]
    zones_s = detect_dual_zones(candles_sell)
    sig_s, key_s = detect_liquidity_trap_signal(
        candles_sell, zones_s, current_price=3623.5,
        allow_vwam=True, allow_bounce=False, allow_break_retest=True, stagnation_exit_candles=4,
    )
    assert sig_s is not None and key_s is not None
    assert sig_s.side == "sell" and "break-retest-sell" in sig_s.reason
    assert sig_s.stagnation_exit_candles == 4
    assert sig_s.sl == 3625.40  # 3625.1 + 0.30
    assert abs((3623.5 - sig_s.tp) - 5.0 * (sig_s.sl - 3623.5)) < 0.05

    # 2 red candles create resistance zone (wick=3630.0, body=3629.5, half_wick=3629.75), then break -> retest -> buy
    candles_buy = [
        _c(base, 0, 3629.5, 3630.0, 3627.5, 3628.0),
        _c(base, 1, 3628.0, 3628.2, 3626.2, 3626.5),
        _c(base, 2, 3626.5, 3629.2, 3626.4, 3629.0),
        _c(base, 3, 3629.0, 3630.8, 3628.9, 3630.6),  # Break above 3630.0
        _c(base, 4, 3630.6, 3630.7, 3629.9, 3630.1),  # Retest holding above broken resistance
        _c(base, 5, 3630.1, 3631.6, 3630.0, 3631.4),  # Continuation green > c_ret.high -> BUY!
    ]
    zones_b = detect_dual_zones(candles_buy)
    sig_b, key_b = detect_liquidity_trap_signal(
        candles_buy, zones_b, current_price=3631.4,
        allow_vwam=True, allow_bounce=False, allow_break_retest=True, stagnation_exit_candles=4,
    )
    assert sig_b is not None and key_b is not None
    assert sig_b.side == "buy" and "break-retest-buy" in sig_b.reason
    assert sig_b.sl == 3629.60  # 3629.9 - 0.30
    assert abs((sig_b.tp - 3631.4) - 5.0 * (3631.4 - sig_b.sl)) < 0.05


def test_strict_tpsl_fidelity_never_early_closes_or_moves_sl_before_50pct() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        candle_count = {"n": 10}
        engine.candle_count_fn = lambda: candle_count["n"]
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,630.00", "numbers": [0.01, 3630.00]}]
        trade = engine.open_trade(
            "buy", reason="break-retest-buy", tp=3650.00, sl=3625.00,
            swift_exit_candles=3, stagnation_exit_candles=4,
        )
        assert trade is not None and trade.tp == 3650.00 and trade.sl == 3625.00

        # Moves into drawdown (-0.70) for 5 candles -> strict fidelity MUST NOT early-close; then hits SL faithfully
        term.mid_prices = [3629.30, 3629.20, 3629.40, 3629.10, 3624.80]
        def _mid_step() -> float:
            candle_count["n"] += 1
            return term.mid_prices.pop(0) if len(term.mid_prices) > 1 else term.mid_prices[0]

        term.get_mid_price = _mid_step  # type: ignore
        result = engine.monitor_trade(trade)
        assert result == "closed-sl"
        assert term.modified_sls == []  # SL never moved closer without 50% trailing or user approval


def test_unenticed_consecutive_red_breakdown_and_green_breakout_reversal() -> None:
    base = datetime(2026, 11, 30, 17, 0)
    # Consecutive 2 RED candles break support (wick=3625.0, body=3625.5) with zero green counter-candle -> next GREEN reverses -> BUY!
    candles_buy = [
        _c(base, 0, 3625.5, 3627.5, 3625.0, 3627.0),  # support green 1
        _c(base, 1, 3627.0, 3628.0, 3626.8, 3627.8),  # support green 2
        _c(base, 2, 3625.4, 3625.45, 3624.4, 3624.5), # RED break 1
        _c(base, 3, 3624.5, 3624.6, 3623.6, 3623.8),  # RED break 2 (< 3624.85, un-enticed!)
        _c(base, 4, 3623.8, 3625.6, 3623.7, 3625.3),  # GREEN snaps back above 3625.0 -> BUY
    ]
    zones_b = detect_dual_zones(candles_buy)
    sig_b, key_b = detect_liquidity_trap_signal(
        candles_buy, zones_b, current_price=3625.3,
        allow_vwam=True, allow_bounce=False, allow_unenticed_reversal=True,
    )
    assert sig_b is not None and key_b is not None
    assert sig_b.side == "buy" and "unenticed-reversal-buy" in sig_b.reason
    assert sig_b.sl == 3623.30  # 3623.6 - 0.30

    # Symmetric: consecutive 2 GREEN candles break resistance (wick=3630.0, body=3629.5) -> RED reversal -> SELL!
    candles_sell = [
        _c(base, 0, 3629.5, 3630.0, 3627.5, 3628.0),  # res red 1
        _c(base, 1, 3628.0, 3628.2, 3627.0, 3627.4),  # res red 2
        _c(base, 2, 3629.6, 3630.6, 3629.55, 3630.5), # GREEN break 1
        _c(base, 3, 3630.5, 3631.4, 3630.4, 3631.2),  # GREEN break 2 (> 3630.15, un-enticed!)
        _c(base, 4, 3631.2, 3631.3, 3629.5, 3629.7),  # RED snaps back below 3630.0 -> SELL
    ]
    zones_s = detect_dual_zones(candles_sell)
    sig_s, key_s = detect_liquidity_trap_signal(
        candles_sell, zones_s, current_price=3629.7,
        allow_vwam=True, allow_bounce=False, allow_unenticed_reversal=True,
    )
    assert sig_s is not None and key_s is not None
    assert sig_s.side == "sell" and "unenticed-reversal-sell" in sig_s.reason
    assert sig_s.sl == 3631.70  # 3631.4 + 0.30


def test_level_to_level_tp_shave_ahead_of_opposing_barrier() -> None:
    base = datetime(2026, 11, 30, 17, 30)
    # Distant opposing resistance barrier at half_wick=3640.0 sits ahead of 1:5 TP (3644.0)
    # BUY @ 3621.50, SL = 3617.00 (sl_dist=4.50, 1:5 TP=3644.00) -> shaved by $2.00 to 3638.00!
    candles = [
        _c(base, 0, 3640.0, 3640.2, 3638.0, 3638.5),  # red 1
        _c(base, 1, 3638.5, 3638.7, 3635.0, 3635.5),  # red 2 -> resistance half_wick = (3640.0+3640.2)/2 -> let's use exact:
    ]
    # Construct exact DualZone opposing barrier alongside support sweep setup:
    candles_s = [
        _c(base, 0, 3629.5, 3630.0, 3627.5, 3628.0),
        _c(base, 1, 3628.0, 3628.2, 3624.5, 3625.0),
        _c(base, 2, 3620.5, 3623.0, 3620.0, 3622.5),  # Support wick=3620.0, body=3620.5
        _c(base, 3, 3622.5, 3625.0, 3622.0, 3624.5),
        _c(base, 4, 3624.5, 3624.8, 3621.0, 3621.2),
        _c(base, 5, 3621.2, 3621.4, 3617.5, 3618.2),  # sweep low 3617.5 -> SL=3617.20 (dist=4.30 -> 1:5 TP=3643.00)
        _c(base, 6, 3618.2, 3621.8, 3618.0, 3621.5),  # snap back -> BUY @ 3621.50
    ]
    zones = detect_dual_zones(candles_s) + [
        DualZone("resistance", body_line=3640.0, wick_line=3640.0, start_idx=0, end_idx=1, candle_count=2)
    ]
    sig, _ = detect_liquidity_trap_signal(
        candles_s, zones, current_price=3621.5, level_tp_offset=2.00
    )
    assert sig is not None and sig.side == "buy"
    assert sig.sl == 3617.20
    assert sig.tp == 3638.00  # shaved $2.00 ahead of 3640.00 opposing barrier (vs uncapped 3643.00)


def test_strict_fidelity_trailing_only_at_50pct_and_confirmed_changes_only() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        trade = Trade("buy", 3620.00, 3640.00, 3616.00, 0.01, "2026-11-30T17:00:00")
        # 25% of 20.0 (+5.0 = 3625) must NOT pull SL closer under strict fidelity; only 50%+ trails SL to 3626.00!
        term.mid_prices = [3625.00, 3630.50, 3640.50]
        result = engine.monitor_trade(trade)
        assert result == "closed-tp"
        assert trade.trailing_on is True
        assert term.modified_sls == [3626.00]
        events = [r["event"] for r in journal.read_all()]
        assert events == ["trail", "close"]

        # Confirmed-only guard: refuses without user_confirmed=True
        t2 = Trade("buy", 3620.00, 3640.00, 3616.00, 0.01, "2026-11-30T17:10:00")
        assert engine.apply_confirmed_tp_change(t2, 3645.00, user_confirmed=False) is False
        assert t2.tp == 3640.00
        assert engine.apply_confirmed_tp_change(t2, 3645.00, user_confirmed=True) is True
        assert t2.tp == 3645.00


def test_risk_panel_guide_button_and_dialog() -> None:
    from risk_panel import RiskPanel

    cfg = _base_config()
    state = AgentState(cfg)
    panel = RiskPanel(cfg, state, on_start=lambda: None, on_kill=lambda: None)
    try:
        assert panel.canvas.itemcget(panel._guide_btn_ids["txt"], "text") == "? Guide"
        panel.open_guide()
        assert panel._guide_win is not None and panel._guide_win.winfo_exists()
        body = panel._guide_body_text()
        assert "QUICK USER GUIDE" in body and "KILL SWITCH" in body and "W-wait" in body
        panel.close_guide()
        assert panel._guide_win is None
    finally:
        panel._on_window_close()


def test_ai_advisor_parse_payload_approve_veto_and_autonomous_bounds() -> None:
    from ai_advisor import AIAdvisor, mask_api_key, parse_ai_decision, resolve_api_key, save_api_key
    from strategy import TrapSignal

    dec = parse_ai_decision(
        "<think>Checking liquidity sweep.</think>\n```json\n"
        '{"action": "approve", "confidence": 86, "tp": 3640.0, "sl": 3622.0, "reason": "Clean W-breach"}\n```'
    )
    assert dec.action == "APPROVE" and dec.confidence == 86 and dec.tp == 3640.0

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cfg = _base_config()
        cfg["ai"]["api_key"] = ""
        save_api_key("nvapi-test-secret-9876", cfg, project_root=tmp_path)
        assert resolve_api_key(cfg, project_root=tmp_path) == "nvapi-test-secret-9876"
        assert mask_api_key("nvapi-test-secret-9876") == "***...9876"

        strat = LiquidityTrapStrategy(cfg)
        base = datetime(2026, 11, 30, 18, 0)
        strat.builder.candles = [
            _c(base, i, 3624.0 + (i % 2) * 0.5, 3625.5, 3623.0, 3624.5 + (i % 2) * 0.6)
            for i in range(6)
        ]
        strat._refresh_zones()

        advisor = AIAdvisor(cfg, project_root=tmp_path)
        cand = TrapSignal("buy", "support", 3623.0, 5, 3638.0, 3622.0, "v-pattern-sweep-buy@3623.00", 3, 4)

        class _FakeResp:
            def __init__(self, content: str) -> None:
                self._content = content

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"choices": [{"message": {"content": self._content}}]}

        captured_urls: list[str] = []
        captured_models: list[str] = []
        captured_think: list[bool] = []

        # 1) Approve rule setup
        def _fake_approve(url: str, *, headers=None, json=None, timeout=None):  # noqa: ANN001
            captured_urls.append(url)
            captured_models.append(json["model"])
            captured_think.append(bool(json.get("chat_template_kwargs", {}).get("enable_thinking")))
            return _FakeResp('{"action": "APPROVE", "confidence": 85, "tp": null, "sl": null, "reason": "Strong sweep"}')

        with patch("ai_advisor.requests.post", side_effect=_fake_approve):
            sig_ok, meta_ok = advisor.evaluate(strat, 3625.0, cand, spread=0.20)
        assert captured_urls == ["https://integrate.api.nvidia.com/v1/chat/completions"]
        assert captured_models == ["nvidia/nemotron-3.5-super-vl-120b-a12b"]
        assert captured_think == [False]
        assert sig_ok is not None and "+ai(85%)" in sig_ok.reason and meta_ok["status"] == "approved"

        # 1b) Fallback to alt_model on primary timeout/network exception
        fallback_models: list[str] = []

        def _fake_fallback(url: str, *, headers=None, json=None, timeout=None):  # noqa: ANN001
            fallback_models.append(json["model"])
            if len(fallback_models) == 1:
                import requests as _req
                raise _req.Timeout("slow primary")
            return _FakeResp('{"action": "APPROVE", "confidence": 81, "tp": null, "sl": null, "reason": "Bolt fallback"}')

        with patch("ai_advisor.requests.post", side_effect=_fake_fallback):
            sig_fb, meta_fb = advisor.evaluate(strat, 3625.0, cand, spread=0.20)
        assert fallback_models == ["nvidia/nemotron-3.5-super-vl-120b-a12b", "nvidia/nemotron-3.5-bolt-e4b"]
        assert sig_fb is not None and meta_fb["status"] == "approved"

        # 2) Veto rule setup
        with patch("ai_advisor.requests.post", return_value=_FakeResp('{"action": "WAIT", "confidence": 40, "reason": "Trap risk"}')):
            sig_veto, meta_veto = advisor.evaluate(strat, 3625.0, cand, spread=0.20)
        assert sig_veto is None and meta_veto["status"] == "vetoed"

        # 3) Autonomous high-confidence BUY within $5 SL bound
        advisor._last_consulted_marker = None
        with patch("ai_advisor.requests.post", return_value=_FakeResp('{"action": "BUY", "confidence": 82, "tp": 3640.0, "sl": 3622.0, "reason": "Fakeout"}')):
            sig_auto, meta_auto = advisor.evaluate(strat, 3625.0, None, spread=0.20)
        assert sig_auto is not None and sig_auto.side == "buy" and sig_auto.sl == 3622.0
        assert meta_auto["status"] == "ai-entry"

        # 4) Reject autonomous signal if AI SL exceeds $5 ceiling
        strat.builder.candles.append(_c(base, 6, 3625.0, 3626.0, 3624.5, 3625.5))
        with patch("ai_advisor.requests.post", return_value=_FakeResp('{"action": "BUY", "confidence": 90, "tp": 3660.0, "sl": 3615.0, "reason": "Too wide"}')):
            sig_bad, meta_bad = advisor.evaluate(strat, 3625.0, None, spread=0.20)
        assert sig_bad is None and meta_bad["status"] == "rejected-bounds"


def test_ai_advisor_panel_toggle_and_key_dialog() -> None:
    from risk_panel import RiskPanel

    cfg = _base_config()
    state = AgentState(cfg)
    panel = RiskPanel(cfg, state, on_start=lambda: None, on_kill=lambda: None)
    try:
        assert state.ai_on is True
        panel.toggle_ai()
        assert state.ai_on is False
        assert panel.canvas.itemcget(panel._ai_key_btn_ids["txt"], "text") == "AI Key"
        guide_txt = panel._guide_body_text()
        assert "QAMAR AI" in guide_txt
        panel_src = (PROJECT_ROOT / "risk_panel.py").read_text(encoding="utf-8")
        assert "nvidia" not in panel_src.lower()
        assert "nemotron" not in panel_src.lower()
        assert "nvapi" not in panel_src.lower()
        with tempfile.TemporaryDirectory() as tmp:
            panel.open_ai_key_dialog(project_root=Path(tmp))
            assert panel._ai_win is not None and panel._ai_win.winfo_exists()
            panel.close_ai_key_dialog()
            assert panel._ai_win is None
    finally:
        panel._on_window_close()


def test_mtf_all_timeframes_intrabar_and_non_empty_sr() -> None:
    cfg = _base_config()
    strat = LiquidityTrapStrategy(cfg)
    base = datetime(2026, 11, 30, 10, 0)
    # Build 65+ minutes including 2-candle swings so S: and R: are both populated even when 15M locks
    for m in range(66):
        dt = base + timedelta(minutes=m)
        if m < 30:
            o, c = 3642.0 - (m * 0.25), 3641.2 - (m * 0.25)
        elif m < 62:
            o, c = 3634.5 - ((m - 30) * 0.15), 3634.8 - ((m - 30) * 0.15)
        elif m < 64:
            o, c = 3628.0 + (m - 62) * 1.1, 3629.5 + (m - 62) * 1.1
        else:
            o, c = 3631.8, 3631.0 - (m - 64) * 0.4
        strat.on_price(o, now=dt + timedelta(seconds=5))
        strat.on_price(c, now=dt + timedelta(seconds=50))
    assert strat.macro_tf == "15M"
    summary = strat.summary_text()
    assert "S:-" not in summary and "R:-" not in summary

    # Live intrabar trigger: sweep below W pattern or M5/M1 turning zone without waiting 60s for candle close
    strat2 = LiquidityTrapStrategy(cfg)
    seq = [
        (3628.5, 3630.0, 3628.0, 3628.2),
        (3628.2, 3628.4, 3624.5, 3624.8),
        (3624.8, 3625.0, 3622.0, 3622.4),
        (3622.4, 3627.2, 3622.3, 3626.8),
        (3626.8, 3626.9, 3623.0, 3623.5),
        (3623.5, 3629.6, 3623.4, 3629.4),
        (3629.4, 3629.9, 3628.5, 3628.7),
    ]
    strat2.builder.candles = [_c(base, i, o, h, l, c) for i, (o, h, l, c) in enumerate(seq)]
    strat2._refresh_zones()
    # Feed live tick inside forming minute 7 (second 10) breaking 3630 -> must fire immediately intrabar!
    strat2.on_price(3628.7, now=base + timedelta(minutes=7, seconds=2))
    strat2.on_price(3631.4, now=base + timedelta(minutes=7, seconds=10))
    sig_intra = strat2.evaluate(now=base + timedelta(minutes=7, seconds=10))
    assert sig_intra is not None and sig_intra.side == "buy"
    assert "[1M]" in sig_intra.reason or "[5M]" in sig_intra.reason


def test_live_voice_components_streaming_barge_in_and_narration() -> None:
    import types
    from live_voice import (
        LiveVoiceEngine,
        NeuralTTS,
        StreamingSentenceBuffer,
        build_grounded_narration_fallback,
        is_stop_command,
        sanitize_spoken_text,
    )

    # 1) Sentence splitter keeps prices like 3628.45 intact + strips non-Latin scripts
    buf = StreamingSentenceBuffer()
    s1 = buf.push("Gold abhi 3628.")
    assert s1 == []
    s2 = buf.push("45 par chal raha hai. Resistance ")
    assert s2 == ["Gold abhi 3628.45 par chal raha hai."]
    s3 = buf.push("3632.10 ke bilkul qareeb hai!")
    assert s3 == ["Resistance 3632.10 ke bilkul qareeb hai!"]
    assert sanitize_spoken_text("Gold \u092a\u094d\u0930\u093e\u0907\u0938 XAU/USD **3629.10** \u06c1\u06d2") == "Gold XAU/USD 3629.10 \u06c1\u06d2"
    assert is_stop_command("Achha bas karo ab") is True
    assert is_stop_command("Band karo bhai") is True
    assert is_stop_command("Gold resistance touch karega kya?") is False

    # 2) NeuralTTS single-voice Edge initialization (ur-PK-AsadNeural)
    cfg = _base_config()
    tts = NeuralTTS(cfg, project_root=PROJECT_ROOT)
    assert tts.active_voice == "ur-PK-AsadNeural"
    backend = tts.initialize(allow_download=False)
    assert backend in ("edge", "console")

    # 3) LiveVoiceEngine Q&A streaming + barge-in + grounded narration + stop command keeps trading alive
    state = AgentState(cfg)
    assert state.mic_on is False
    state.set_mic(True)
    state.set_running(True)
    snap_state = {
        "symbol": "XAU/USD",
        "live_price": 3631.50,
        "support_levels": [3628.20],
        "resistance_levels": [3634.80],
        "open_trade": {
            "side": "buy",
            "entry": 3629.00,
            "tp": 3644.00,
            "sl": 3629.25,
            "volume": 0.01,
            "breakeven_on": True,
            "trailing_on": False,
            "unrealized_points": 2.50,
        },
        "pattern_note": "",
    }
    fb = build_grounded_narration_fallback(snap_state)
    assert "3629.0" in fb and "2.50" in fb and "3629.25" in fb

    eng = LiveVoiceEngine(cfg, state, state_provider=lambda: snap_state, enable_audio_io=False)
    spoken_log: list[str] = []
    eng.tts.speak = lambda txt, **kw: spoken_log.append(txt) or True  # type: ignore
    try:
        # Mock streaming Nemotron chunks
        def _fake_stream(*, user_text=None, snapshot=None, cancel_event=None, prompt_kind="chat", event_note=""):  # noqa: ANN001
            yield "Gold abhi 3631.50 par chal raha hai."
            yield "Mera buy trade 2.50 points profit mein hai."

        eng.llm.stream_reply = _fake_stream  # type: ignore
        keep_going = eng.handle_user_transcript("Gold ka haal batao?")
        assert keep_going is True
        deadline = time.monotonic() + 2.0
        while len(spoken_log) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert any("3631.50" in line for line in spoken_log)

        # Barge-in clears pending items cleanly
        eng._speak_queue.put("Pending sentence 1")
        eng.interrupt()
        assert eng._cancel_speech.is_set() is True

        # Voice stop phrase turns OFF voice call ONLY without stopping trading
        assert eng.handle_user_transcript("band karo") is False
        assert state.voice_on is False
        assert state.stop_requested is False
    finally:
        eng.stop()


def test_agent_voice_state_includes_active_trade_and_mtf() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["trading"]["auto_start"] = False
        a = agent.Agent(cache_path=Path(tmp) / "c.jsonl", project_root=Path(tmp), user_settings_path=Path(tmp) / "us.json")
        a.voice.stop()
        a.voice = FakeVoice()  # type: ignore
        base = datetime(2026, 12, 1, 10, 0)
        for m in range(6):
            a.strategy.on_price(3620.0 + m * 0.4, now=base + timedelta(minutes=m))
        a.engine.active_trade = Trade("buy", 3621.00, 3636.00, 3618.00, 0.01, "2026-12-01T10:05:00", breakeven_on=True)
        snap = a._build_voice_state()
        assert snap["live_price"] == 3622.0
        assert snap["open_trade"]["side"] == "buy"
        assert snap["open_trade"]["unrealized_points"] == 1.0
        assert snap["open_trade"]["breakeven_on"] is True
        assert "5M" in snap["higher_timeframes"]

        a.engine.active_trade = None
        a._last_positions = [{"raw": "XAU/USD\nSell\n0.02\n3,637.55\n+28.00", "open_price": 3637.55, "has_tp": False, "has_sl": False}]
        snap2 = a._build_voice_state()
        assert snap2["open_trade"] is not None and snap2["open_trade"]["side"] == "sell"
        assert snap2["open_trade"]["entry"] == 3637.55
        assert snap2["open_trade"]["unrealized_points"] == round(3637.55 - 3622.0, 2)


def test_bilingual_urdu_english_voice_routing_and_fallbacks() -> None:
    from live_voice import BilingualTTS, roman_to_urdu_tts

    s_ur = "Gold abhi tees sau untalis par hai, market support se upar ja rahi hai."
    s_en = "Gold is breaking above resistance with strong bullish momentum."
    urdu_script = roman_to_urdu_tts(s_ur)
    assert "تیس" in urdu_script and "انتالیس" in urdu_script and "Gold" in urdu_script and "support" in urdu_script

    cfg = _base_config()
    with tempfile.TemporaryDirectory() as tmp:
        tts = BilingualTTS(cfg, user_settings_path=Path(tmp) / "us.json")
        tts.tts_retry_delay_seconds = 0.05  # speed up offline retry verification
        called: list[tuple[str, str]] = []
        tts._stream_edge_tts = lambda text, voice, **kw: called.append((voice, text)) or True  # type: ignore
        tts._initialized = True

        assert tts.speak(s_ur, enabled_fn=lambda: True) is True
        assert tts.speak(s_en, enabled_fn=lambda: True) is True
        assert all(v == "ur-PK-AsadNeural" for v, _ in called), f"Non-Asad voice used: {called}"

        # Retries ONLY ur-PK-AsadNeural 2 times (3 calls total), queues deferred chunk without switching voice
        attempts = {"n": 0}
        tts = BilingualTTS(cfg, user_settings_path=Path(tmp) / "us2.json")
        tts.tts_retry_delay_seconds = 0.02
        tts._initialized = True

        def _always_fail(txt: str, voice: str, **_kw):
            attempts["n"] += 1
            assert voice == "ur-PK-AsadNeural"
            raise TimeoutError("edge temporary offline")

        tts._fetch_edge_pcm = _always_fail  # type: ignore[method-assign]
        res = tts.synthesize_chunk(s_ur)
        assert res is None
        assert attempts["n"] == 3, f"Expected 1 initial + 2 retries = 3 calls, got {attempts['n']}"
        assert s_ur in tts.pop_deferred_chunks()


def test_assistant_tools_live_queries_and_sandboxed_folder_read() -> None:
    from assistant_tools import AssistantTools

    cfg = _base_config()
    tools = AssistantTools(cfg, project_root=PROJECT_ROOT, live_price_provider=lambda: {"live_price": 3639.0, "spread": 0.2})

    t_res = tools.get_time()
    assert t_res["timezone"] == "Asia/Karachi" and ":" in t_res["time_24h"]

    g_res = tools.get_price("Gold")
    assert g_res["price"] == 3639.0 and g_res["source"] == "Exness live terminal"

    class _FakeHttpResp:
        def __init__(self, data: dict) -> None:
            self._d = data

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._d

    with patch("assistant_tools.requests.get", return_value=_FakeHttpResp({"bitcoin": {"usd": 60123, "usd_24h_change": 1.5}})):
        btc = tools.get_price("Bitcoin")
    assert btc["price_usd"] == 60123

    # Sandbox security: inside folder works; outside folder & secrets blocked
    ls_res = tools.list_files(".")
    assert "agent.py" in ls_res["entries"] and "ai_key.txt" not in ls_res["entries"]
    assert "error" in tools.read_file("../outside.txt")
    assert "error" in tools.read_file("ai_key.txt")
    cfg_read = tools.read_file("config.yaml", 1, 20)
    assert "content" in cfg_read and "nvapi-" not in cfg_read["content"]
    assert "files" in tools.folder_map and "config_summary" in tools.folder_map


def test_advisor_reasoned_mashwara_and_strict_user_confirmation() -> None:
    from advisor import TradingAdvisor

    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,625.00", "numbers": [0.01, 3625.00]}]
        trade = engine.open_trade("buy", reason="test", tp=3645.00, sl=3621.00)
        assert trade is not None
        engine.active_trade = trade

        adv = TradingAdvisor(_base_config())
        snap = {
            "live_price": 3628.20,
            "bias": "bullish",
            "support_levels": [3624.50],
            "resistance_levels": [3628.80],
            "recent_m1": [{"col": "green"}, {"col": "red"}],
            "open_trade": {"side": "buy", "entry": 3625.00, "tp": 3645.00, "sl": 3621.00, "trailing_on": False},
        }
        item = adv.analyze_open_trade(snap)
        assert item is not None and item.action == "close"
        assert "kyunke" in item.message and "Kya main close kar doon?" in item.message
        adv.pending_advice = item

        # Advisor NEVER auto-executes when user says no or before confirmation
        assert trade.status == "open" and term.closed_calls == 0
        no_reply = adv.execute_confirmed_advice("nahi mat close karo", engine, live_price=3628.20)
        assert no_reply is not None and term.closed_calls == 0 and trade.status == "open"

        # User explicitly confirms -> executes cleanly
        adv.pending_advice = item
        yes_reply = adv.execute_confirmed_advice("haan close kar do", engine, live_price=3628.20)
        assert yes_reply is not None and term.closed_calls == 1

        # Config validation forbids disabling strict tpsl_fidelity
        bad_cfg_path = Path(tmp) / "bad.yaml"
        bad_cfg_path.write_text('trading:\n  tpsl_fidelity: "off"\n', encoding="utf-8")
        try:
            load_config(bad_cfg_path)
            raise AssertionError("Expected strict tpsl_fidelity error")
        except ValueError:
            pass



def test_bilingual_tts_cancel_skips_fallback_cleanly() -> None:
    import threading
    from live_voice import BilingualTTS

    tts = BilingualTTS({"tts": {"engine": "edge", "voice": "ur-PK-AsadNeural"}})
    tts._initialized = True
    cancel = threading.Event()

    def _interrupting_edge(*_a, **_kw) -> bool:
        cancel.set()
        raise RuntimeError("socket interrupted during barge-in")

    tts._fetch_edge_pcm = _interrupting_edge  # type: ignore[method-assign]
    ok = tts.speak("Gold abhi tees sau untalis par hai.", cancel_event=cancel, enabled_fn=None)
    assert ok is False, "Interrupted Asad Edge TTS must return False without retries or fallback voice"
    assert len(tts._deferred_chunks) == 0
    assert tts.speak("Hello world", cancel_event=cancel) is False
    assert tts._aborted(None, lambda: False) is True

    from live_voice import _LIVE_TOOL_INTENT_RE

    assert _LIVE_TOOL_INTENT_RE.search("Bitcoin ka price kya hai?")
    assert _LIVE_TOOL_INTENT_RE.search("Karachi ka mausam kaisa hai?")
    assert _LIVE_TOOL_INTENT_RE.search("Time kya hai?")
    assert _LIVE_TOOL_INTENT_RE.search("Mere folder mein kya hai?")
    assert not _LIVE_TOOL_INTENT_RE.search("Kya main abhi hold karoon?")


def test_mic_toggle_releases_stream_and_blocks_utterances() -> None:
    import types
    import numpy as np
    from live_voice import LiveVoiceEngine, LocalVADMic

    cfg = _base_config()
    state = AgentState(cfg)
    assert state.mic_on is False
    state.set_mic(True)

    engine = LiveVoiceEngine(cfg, state, enable_audio_io=False)
    try:
        # Stop call thread from consuming queue prematurely by emptying on mic OFF
        engine.set_mic_enabled(False)
        before_q = engine._utterance_queue.qsize()
        engine._enqueue_utterance(np.zeros(4800, dtype=np.float32))
        assert engine._utterance_queue.qsize() == before_q, "Mic OFF must block utterances"

        # Verify LocalVADMic genuinely releases sounddevice InputStream when mic_on becomes False
        events: dict[str, int] = {"enter": 0, "exit": 0}
        mic_active = {"on": True}

        class _FakeStream:
            def __enter__(self):
                events["enter"] += 1
                return self

            def __exit__(self, *_a):
                events["exit"] += 1

            def read(self, n: int):
                time.sleep(0.02)
                return np.zeros((n, 1), dtype=np.int16), False

        fake_sd = types.ModuleType("sounddevice")
        fake_sd.InputStream = lambda **_kw: _FakeStream()  # type: ignore[attr-defined]

        mic = LocalVADMic(
            cfg,
            on_utterance=lambda _x: None,
            on_barge_in=lambda: None,
            speaker_active=engine.tts.is_speaking,
            active_fn=lambda: mic_active["on"],
        )
        with patch.dict(sys.modules, {"sounddevice": fake_sd}):
            mic.start()
            deadline = time.monotonic() + 2.0
            while events["enter"] < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert events["enter"] >= 1
            mic_active["on"] = False
            deadline = time.monotonic() + 2.0
            while events["exit"] < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert events["exit"] >= 1, "Turning Mic OFF must close hardware InputStream"
            mic.stop()
            if mic._thread is not None:
                mic._thread.join(timeout=2.0)
    finally:
        engine.stop()


def test_voice_optimization_chunking_retry_fallback_and_anti_echo() -> None:
    import threading
    import numpy as np
    from live_voice import BilingualTTS, LiveVoiceEngine, LocalVADMic, split_into_voice_chunks

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        vo = cfg["voice_optimization"]
        assert vo["barge_in_min_voice_ms"] == 400
        assert vo["barge_in_threshold_while_playing"] == "high"
        assert vo["chunk_max_words"] == 15
        assert vo["prefetch_next_chunk"] is True
        assert vo["tts_retry"] == 2
        assert vo["tts_retry_delay_seconds"] == 1.0
        assert cfg["voice"]["silence_end_ms"] == 1200
        assert vo["never_skip_chunk"] is True
        assert vo["min_audio_buffer_ms"] == 1000
        vo["voice_log_file"] = str(Path(tmp) / "voice_log.jsonl")

        bad_vo = Path(tmp) / "bad_vo.yaml"
        bad_vo.write_text("voice_optimization:\n  barge_in_min_voice_ms: 20\n", encoding="utf-8")
        try:
            load_config(bad_vo)
            raise AssertionError("Expected error for barge_in_min_voice_ms < 100")
        except ValueError:
            pass

        # Natural chunking: splits at full stop, comma, aur/lekin, preserves decimals & all words
        long_text = (
            "Gold abhi 3639.50 par chal raha hai aur support 3632.00 bilkul qareeb hai, "
            "lekin resistance 3648.00 par strong pressure dikha raha hai aur candle close ka intezar hai."
        )
        chunks = split_into_voice_chunks(long_text, max_words=15)
        assert len(chunks) >= 2
        assert all(len(ch.split()) <= 15 for ch in chunks), f"Chunk exceeded 15 words: {chunks}"
        assert "3639.50" in " ".join(chunks) and "3648.00" in " ".join(chunks)
        assert " ".join(chunks).split() == long_text.split(), "Chunking must not drop any words"

        # Anti-echo & 400ms+ gate over 5 minutes (10,000 x 30ms frames) of speaker bleed
        mic = LocalVADMic(
            cfg,
            on_utterance=lambda _x: None,
            on_barge_in=lambda: None,
            speaker_active=threading.Event(),
            active_fn=lambda: True,
        )
        assert mic.barge_in_min_frames >= 13  # ~400ms+ (14 * 30ms = 420ms)
        false_hits = 0
        for step in range(10000):
            # Initial 300ms burst + loud speaker bleed (rms 650 vs speaker 6000)
            age_ms = (step % 100) * 30.0
            if mic._is_speech_frame(
                None,
                b"\x00\x00" * mic.frame_samples,
                rms=650.0,
                speaking_out=True,
                playback_age_ms=age_ms,
                speaker_rms_i16=6000.0,
                barge_run=0,
            ):
                false_hits += 1
        assert false_hits == 0, f"Echo triggered {false_hits} false speech frames during 5m playback"
        # Loud sustained human voice (>= 300ms / continuous) passes after echo guard
        assert mic._is_speech_frame(
            None,
            b"\x00\x00" * mic.frame_samples,
            rms=2500.0,
            speaking_out=True,
            playback_age_ms=500.0,
            speaker_rms_i16=4000.0,
            barge_run=4,
        ) is True

        # Retry within 1s gap on Edge Asad ONLY -> never switches voice when offline
        tts = BilingualTTS(cfg, project_root=Path(tmp), user_settings_path=Path(tmp) / "us.json")
        tts.tts_retry_delay_seconds = 0.02
        tts._initialized = True
        calls = {"n": 0}

        def _flaky_edge(_txt: str, voice: str, **_kw):
            calls["n"] += 1
            assert voice == "ur-PK-AsadNeural"
            if calls["n"] == 1:
                raise RuntimeError("transient hiccup")
            return np.zeros(24000, dtype=np.float32), 24000  # 1000ms buffer

        tts._fetch_edge_pcm = _flaky_edge  # type: ignore[method-assign]
        res_retry = tts.synthesize_chunk("Gold abhi support par hai.", retry_limit=2)
        assert res_retry is not None and res_retry["status"] == "RETRY_SPOKEN" and res_retry["buffer_ms"] >= 1000.0
        assert res_retry["engine"] == "edge:ur-PK-AsadNeural"

        # Persistent Edge failure keeps chunk in queue cleanly & returns None (never another voice)
        fail_voices: list[str] = []

        def _offline_edge(_txt: str, voice: str, **_kw):
            fail_voices.append(voice)
            raise TimeoutError("network down")

        tts._fetch_edge_pcm = _offline_edge  # type: ignore[method-assign]
        res_fb = tts.synthesize_chunk("Market resistance par ja rahi hai.", retry_limit=2)
        assert res_fb is None
        assert fail_voices == ["ur-PK-AsadNeural"] * 3
        assert "Market resistance par ja rahi hai." in tts.pop_deferred_chunks()

        # Pre-fetch queue delivers all chunks of a multi-chunk answer with zero MISSED
        state = AgentState(cfg)
        state.set_mic(True)
        eng = LiveVoiceEngine(cfg, state, project_root=Path(tmp), enable_audio_io=False)
        played_chunks: list[str] = []
        try:
            eng.tts._initialized = True
            eng.tts._fetch_edge_pcm = lambda *_a, **_kw: (np.zeros(24000, dtype=np.float32), 24000)  # type: ignore[method-assign]
            eng.tts._play_pcm = lambda s, sr, **_kw: played_chunks.append(f"{len(s)}@{sr}") or True  # type: ignore[method-assign]
            eng.say(long_text)
            deadline = time.monotonic() + 3.0
            while len(eng.voice_log) < len(chunks) and time.monotonic() < deadline:
                time.sleep(0.03)
            assert len(played_chunks) == len(chunks)
            assert all(entry["status"] in ("SPOKEN", "RETRY_SPOKEN") for entry in eng.voice_log)
            assert not any(entry["status"] == "MISSED" for entry in eng.voice_log)
            assert Path(vo["voice_log_file"]).exists()
        finally:
            eng.stop()


def test_kill_shutdown_stops_audio_first_clears_queues_daemon_threads_and_tree_kills() -> None:
    import json
    import subprocess
    import threading
    import types
    import numpy as np
    from live_voice import register_audio_subprocess, terminate_audio_subprocesses

    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = Path(tmp) / "cfg.yaml"
        v_log = Path(tmp) / "voice_log.jsonl"
        cfg_path.write_text(
            f"voice:\n  enabled: true\nvoice_optimization:\n  voice_log_file: {json.dumps(str(v_log))}\n",
            encoding="utf-8",
        )
        cfg = load_config(cfg_path)
        sf = cfg["safety"]
        assert sf["shutdown_timeout_seconds"] == 1
        assert sf["kill_audio_first"] is True
        assert sf["audio_threads_daemon"] is True
        assert sf["clear_tts_queue_on_stop"] is True
        assert sf["kill_child_audio_processes"] is True

        # Verify audio threads are all strictly daemon=True
        a = agent.Agent(config_path=cfg_path, cache_path=Path(tmp) / "candles.jsonl")
        a.state.set_mic(True)
        live = a.voice.live_engine
        assert all(
            t.daemon is True
            for t in threading.enumerate()
            if t.name.startswith(("qamar-tts", "qamar-call", "qamar-narrator", "qamar-synth"))
        )

        # Simulate active playing OutputStream + queued chunks + child subprocess
        aborted = {"count": 0}
        playing_started = threading.Event()
        playing_release = threading.Event()

        class _BlockingStream:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return None

            def write(self, _blk):
                playing_started.set()
                playing_release.wait(timeout=3.0)

            def abort(self, **_kw):
                aborted["count"] += 1
                playing_release.set()

            def stop(self, **_kw):
                playing_release.set()

            def close(self, **_kw):
                playing_release.set()

        fake_sd = types.ModuleType("sounddevice")
        fake_sd.OutputStream = lambda **_kw: _BlockingStream()  # type: ignore[attr-defined]

        # Spawn dummy child subprocess & register for tree-kill verification
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
        register_audio_subprocess(proc)

        live.tts._initialized = True
        live.tts._fetch_edge_pcm = lambda *_a, **_kw: (np.zeros(48000, dtype=np.float32), 24000)  # type: ignore[method-assign]

        try:
            with patch.dict(sys.modules, {"sounddevice": fake_sd}):
                for idx in range(5):
                    a.voice.say(f"Sentence number {idx + 1} abhi market support par chal rahi hai.")
                assert playing_started.wait(timeout=4.0), "Fake stream failed to start"

                t0 = time.perf_counter()
                a.on_kill()
                kill_s = time.perf_counter() - t0
                assert kill_s < 1.2, f"Kill shutdown exceeded 1s target: {kill_s:.2f}s"
                assert aborted["count"] >= 1, "Active OutputStream.abort() must be called on kill"
                assert a.state.stop_requested is True
                assert live._speak_queue.empty() and live._pcm_queue.empty()
                assert proc.poll() is not None, "Registered child audio process must be terminated on kill"

                # Calling voice.say after kill must NOT enqueue anything
                a.voice.say("Should never be spoken after kill")
                assert live._speak_queue.empty()

                # Verify audit log message exists
                log_lines = v_log.read_text(encoding="utf-8")
                assert "voice stopped, queue cleared, audio processes terminated" in log_lines

                # Restart cleanly gives a single fresh LiveVoiceEngine without stale queued text
                old_live = a.voice.live_engine
                a.voice.restart()
                assert a.voice.live_engine is not old_live
                assert a.voice.live_engine._stop_all.is_set() is False
        finally:
            a.shutdown()
            terminate_audio_subprocesses(timeout_s=0.3)
            if proc.poll() is None:
                proc.kill()


def test_pronunciation_numbers_dictionary_and_word_routing() -> None:
    import numpy as np  # type: ignore
    from live_voice import _ROMAN_TO_URDU_MAP, _ROMAN_URDU_MARKERS
    from tts_pronunciation import PronunciationManager, number_to_urdu_words, trim_and_concat_pcm

    assert number_to_urdu_words("4000", mode="roman") == "chaar hazaar"
    assert number_to_urdu_words("4000", mode="urdu") == "چار ہزار"
    assert number_to_urdu_words("3639", mode="roman") == "teen hazaar chhe sau untalis"
    assert number_to_urdu_words("3639.50", mode="roman") == "teen hazaar chhe sau untalis point paanch zero"
    assert number_to_urdu_words("3,639.04", mode="roman") == "teen hazaar chhe sau untalis point zero chaar"
    assert number_to_urdu_words("100", mode="urdu") == "سو"
    assert number_to_urdu_words("1000", mode="urdu") == "ہزار"
    assert number_to_urdu_words("100000", mode="urdu") == "لاکھ"

    with tempfile.TemporaryDirectory() as tmp:
        dpath = Path(tmp) / "dict.json"
        dpath.write_text('{"Gold": {"say_as": "Gold"}, "4000": {"say_as": "chaar hazaar"}}', encoding="utf-8")
        mgr = PronunciationManager(dpath)
        spans = mgr.route_word_spans(
            "Gold abhi 3639 par hai, support se upar ja raha hai, TP 3617 aur SL 3642 hai.",
            roman_map=_ROMAN_TO_URDU_MAP,
            roman_markers=_ROMAN_URDU_MARKERS,
        )
        assert len(spans) == 1, f"Single voice must emit exactly 1 unified span, got {len(spans)}"
        unified = spans[0][1]
        assert "Gold" in unified and "support" in unified
        assert "take profit" in unified and "stop loss" in unified
        assert "تین ہزار چھ سو انتالیس" in unified
        assert "تین ہزار چھ سو سترہ" in unified
        assert "تین ہزار چھ سو بیالیس" in unified
        assert not re.search(r"[\u0900-\u097F]", unified)

        # Hot-reload dictionary override check + 4000 -> چار ہزار
        mgr.add_entry("XAU", say_as="Gold")
        prepared2 = mgr.prepare_single_voice_text(
            "Market 4000 pe phir rahi hai, XAU strong hai.",
            roman_map=_ROMAN_TO_URDU_MAP,
        )
        assert "Gold" in prepared2 and "چار ہزار" in prepared2 and "پھر" in prepared2

    # Silence trimming + crossfade seam concatenation
    sig = np.concatenate([np.zeros(4800, dtype=np.float32), np.full(2400, 0.25, dtype=np.float32), np.zeros(4800, dtype=np.float32)])
    joined, out_sr = trim_and_concat_pcm([(sig, 24000), (sig * -1.0, 24000)], target_sr=24000)
    assert out_sr == 24000 and len(joined) < len(sig) * 2


def test_single_asad_voice_zero_devanagari_and_zero_legacy_refs() -> None:
    import numpy as np  # type: ignore
    from live_voice import BilingualTTS
    from user_settings import get_user_voice

    # 1) Strict static audit: ZERO references to old voices in live_voice.py, voice.py, config.yaml
    forbidden_pat = re.compile(r"Uzma|Swara|Madhur|Aria|Kokoro", re.I)
    for fname in ("live_voice.py", "voice.py", "config.yaml"):
        content = (PROJECT_ROOT / fname).read_text(encoding="utf-8")
        assert not forbidden_pat.search(content), f"Forbidden legacy voice reference found in {fname}"

    cfg = _base_config()
    config_yaml_before = (PROJECT_ROOT / "config.yaml").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        settings_path = Path(tmp) / "user_settings.json"
        tts = BilingualTTS(cfg, project_root=PROJECT_ROOT, user_settings_path=settings_path)
        assert tts.active_voice == "ur-PK-AsadNeural"
        assert get_user_voice(cfg, settings_path=settings_path) == "ur-PK-AsadNeural"

        seen_calls: list[tuple[str, str]] = []
        tts._initialized = True
        tts._fetch_edge_pcm = lambda txt, voice, **_kw: (seen_calls.append((txt, voice)) or np.zeros(2400, dtype=np.float32), 24000)  # type: ignore[method-assign]
        res = tts.synthesize_chunk("Market chaar hazaar pe phir rahi hai.")
        assert res is not None and seen_calls
        edge_txt, edge_voice = seen_calls[-1]
        assert edge_voice == "ur-PK-AsadNeural"
        assert "چار ہزار" in edge_txt
        assert not re.search(r"[\u0900-\u097F]", edge_txt)
    assert (PROJECT_ROOT / "config.yaml").read_text(encoding="utf-8") == config_yaml_before


def test_typed_chat_and_spoken_mic_sync_without_confusion() -> None:
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    cfg["voice"]["narration_enabled"] = False
    cfg["voice"]["call_enabled"] = False
    state = AgentState(cfg)
    events: list[dict[str, object]] = []

    with tempfile.TemporaryDirectory() as tmp:
        settings_path = Path(tmp) / "user_settings.json"
        eng = LiveVoiceEngine(
            cfg,
            state,
            enable_audio_io=False,
            user_settings_path=settings_path,
            on_chat_message=lambda item: events.append(dict(item)),
        )
        try:
            def _fake_stream(*, user_text=None, **_kw):
                yield f"Jawab for: {user_text}"

            eng.llm.stream_reply = _fake_stream  # type: ignore[method-assign]

            # 1) Typed message works EVEN when Voice (Live Call) is OFF
            state.set_voice(False)
            assert eng.handle_user_transcript("Gold ka price kya hai?", source="chat") is True
            assert eng._speak_queue.empty(), "Typed reply must not speak aloud when Voice toggle is OFF"

            # 2) Spoken question when Voice + Mic toggles are ON both syncs to Chat and queues audio
            state.set_voice(True)
            state.set_mic(True)
            assert eng.handle_user_transcript("Time kya hai?", source="voice") is True
            hist = eng.get_chat_history()
            assert [m["role"] for m in hist] == ["user", "agent", "user", "agent"]
            assert hist[0]["text"] == "Gold ka price kya hai?" and hist[0]["source"] == "chat"
            assert "Gold ka price kya hai?" in hist[1]["text"]
            assert hist[2]["text"] == "Time kya hai?" and hist[2]["source"] == "voice"
            assert "Time kya hai?" in hist[3]["text"]
            assert len(events) >= 4
        finally:
            eng.stop()


def test_mic_off_silence_auto_commentary_and_chat_only_mode() -> None:
    """Voice/Advisor separation: Voice OFF mutes all audio; Mic OFF allows Advisor speech without Mic listening."""
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    state = AgentState(cfg)
    assert state.mic_on is False
    state.set_running(True)

    with tempfile.TemporaryDirectory() as tmp:
        eng = LiveVoiceEngine(cfg, state, enable_audio_io=False, user_settings_path=Path(tmp) / "us.json")
        try:
            played: list[str] = []
            eng.tts.synthesize_chunk = lambda txt, **_kw: played.append(txt) or {"samples": __import__("numpy").zeros(600, dtype=__import__("numpy").float32), "sr": 24000, "status": "SPOKEN", "engine": "edge"}  # type: ignore[method-assign]
            eng.tts._play_pcm = lambda *_a, **_kw: True  # type: ignore[method-assign]
            eng.llm.stream_reply = lambda *, user_text=None, **_kw: iter([f"Silent reply: {user_text}"])  # type: ignore[method-assign]

            # Mic OFF does NOT disable Voice output, and turning Voice OFF silences everything
            assert eng.can_listen_mic() is False
            assert eng.can_speak_audio() is True and eng.can_speak_advisor() is True
            eng.set_voice_enabled(False)
            assert eng.can_speak_audio() is False

            eng.say("Market update test.")
            eng.notify_event("candle_closed", "Candle closed.")
            eng._speak_streaming_prompt(prompt_kind="narration")
            eng.handle_user_transcript("Gold ka price kya hai?", source="chat")

            time.sleep(0.08)
            assert eng._speak_queue.empty() and eng._pcm_queue.empty()
            assert played == [], f"No audio allowed when Voice is OFF, got {played}"
            hist = eng.get_chat_history()
            assert any("Silent reply: Gold ka price kya hai?" in m["text"] for m in hist)
        finally:
            eng.stop()


def test_mic_muse_toggle_starts_and_stop_all_speech_cuts_immediately() -> None:
    """Mic OFF does NOT cut speaker; Voice OFF / stop_all_speech cuts active playback immediately (<0.8s)."""
    import threading
    import types
    import numpy as np
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    cfg["voice"]["narration_enabled"] = False
    state = AgentState(cfg)
    with tempfile.TemporaryDirectory() as tmp:
        eng = LiveVoiceEngine(cfg, state, project_root=Path(tmp), enable_audio_io=False, user_settings_path=Path(tmp) / "us.json")
        aborted = {"n": 0}
        started = threading.Event()
        release = threading.Event()

        class _Stream:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return None

            def write(self, _b):
                started.set()
                release.wait(timeout=2.0)

            def abort(self, **_kw):
                aborted["n"] += 1
                release.set()

            def stop(self, **_kw):
                release.set()

            def close(self, **_kw):
                release.set()

        fake_sd = types.ModuleType("sounddevice")
        fake_sd.OutputStream = lambda **_kw: _Stream()  # type: ignore[attr-defined]
        eng.tts._initialized = True
        eng.tts._fetch_edge_pcm = lambda *_a, **_kw: (np.zeros(48000, dtype=np.float32), 24000)  # type: ignore[method-assign]

        try:
            with patch.dict(sys.modules, {"sounddevice": fake_sd}):
                assert eng.set_mic_enabled(True) is True
                assert eng.can_speak_audio() is True
                eng.say("Market support ke paas hai aur bullish momentum chal raha hai.")
                assert started.wait(timeout=3.0)

                # Turning Mic OFF stops listening ONLY — active speaker stream MUST stay intact
                assert eng.set_mic_enabled(False) is False
                assert eng.can_listen_mic() is False
                assert eng.can_speak_audio() is True

                # Turning Voice OFF cuts playback via stop_all_speech() immediately
                t0 = time.perf_counter()
                assert eng.set_voice_enabled(False) is False
                elapsed = time.perf_counter() - t0
                assert elapsed < 0.8
                assert aborted["n"] >= 1
                assert eng.can_speak_audio() is False
                assert eng._speak_queue.empty() and eng._pcm_queue.empty()
        finally:
            release.set()
            eng.stop()


def test_single_speech_lock_and_state_machine_chat_vs_commentary() -> None:
    """Strict state machine: IDLE/SPEAKING_CHAT/SPEAKING_COMMENTARY, 60s wait, immediate chat abort, single stream."""
    import threading
    import types
    import numpy as np
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    cfg["voice"]["narration_enabled"] = False
    state = AgentState(cfg)
    state.set_mic(True)

    with tempfile.TemporaryDirectory() as tmp:
        eng = LiveVoiceEngine(cfg, state, project_root=Path(tmp), enable_audio_io=False, user_settings_path=Path(tmp) / "us.json")
        concurrency = {"active": 0, "max": 0}
        played_texts: list[str] = []
        comm_started = threading.Event()
        comm_release = threading.Event()
        lock = threading.Lock()

        class _GateStream:
            def __init__(self) -> None:
                self.closed = threading.Event()

            def __enter__(self):
                with lock:
                    concurrency["active"] += 1
                    concurrency["max"] = max(concurrency["max"], concurrency["active"])
                return self

            def __exit__(self, *_a):
                with lock:
                    concurrency["active"] -= 1

            def write(self, _blk):
                if eng.speech_state == "SPEAKING_COMMENTARY":
                    comm_started.set()
                    comm_release.wait(timeout=1.5)
                else:
                    self.closed.wait(timeout=0.05)

            def abort(self, **_kw):
                self.closed.set()
                comm_release.set()

            def stop(self, **_kw):
                self.closed.set()
                comm_release.set()

            def close(self, **_kw):
                self.closed.set()
                comm_release.set()

        fake_sd = types.ModuleType("sounddevice")
        fake_sd.OutputStream = lambda **_kw: _GateStream()  # type: ignore[attr-defined]
        eng.tts._initialized = True
        eng.tts._fetch_edge_pcm = lambda txt, _v, **_kw: played_texts.append(txt) or (np.full(12000, 0.1, dtype=np.float32), 24000)  # type: ignore[method-assign]

        try:
            # 1) Direct transition rules
            assert eng.speech_state == "IDLE"
            assert eng.transition_speech_state("SPEAKING_CHAT") is True
            assert eng.transition_speech_state("SPEAKING_COMMENTARY") is False, "Never jump directly CHAT -> COMMENTARY"
            assert eng.transition_speech_state("IDLE") is True
            assert eng.transition_speech_state("SPEAKING_COMMENTARY") is False, "Must wait 60s quiet after chat before commentary"

            # Simulate >= 60s quiet elapsed -> commentary permitted cleanly
            with eng._state_lock:
                eng._last_chat_activity_mono = time.monotonic() - 65.0

            with patch.dict(sys.modules, {"sounddevice": fake_sd}):
                eng.say("Gold support teen hazaar chhe sau untalis par hai.", kind="commentary")
                assert comm_started.wait(timeout=3.0), "Commentary did not enter playback"
                assert eng.speech_state == "SPEAKING_COMMENTARY"

                # 2) User chat arrives mid-commentary -> commentary MUST abort immediately & chat speaks next
                eng.llm.stream_reply = lambda **_kw: iter(["Gold abhi chaar hazaar pe hai."])  # type: ignore[method-assign]
                assert eng.handle_user_transcript("Gold rate?", source="chat") is True
                deadline = time.monotonic() + 3.0
                while not any("چار ہزار" in t for t in played_texts) and time.monotonic() < deadline:
                    time.sleep(0.02)
                assert any("چار ہزار" in t for t in played_texts)
                assert concurrency["max"] == 1
                assert eng.can_start_commentary() is False, "Commentary must stay blocked right after chat"
        finally:
            eng.stop()


def test_10_bilingual_sentences_single_asad_voice() -> None:
    """Acceptance: 10 bilingual sentences speak exclusively via ur-PK-AsadNeural with zero other voices."""
    import numpy as np
    from live_voice import BilingualTTS

    cfg = _base_config()
    sentences = [
        "Market chaar hazaar pe phir rahi hai.",
        "Gold abhi 3639.50 par chal raha hai.",
        "Support level 3632.00 bilkul qareeb hai.",
        "Resistance 3648.00 par strong seller zone hai.",
        "TP hit hua aur profit lock ho gaya.",
        "SL strict rakhein taake loss limit mein rahe.",
        "XAU/USD spread abhi 0.25 points hai.",
        "Buy trade is holding cleanly above support.",
        "Wait for candle close before entering sell.",
        "Aaj 10 percent move unexpected thi lekin sab safe hai.",
    ]
    seen_voices: list[str] = []
    seen_texts: list[str] = []

    with tempfile.TemporaryDirectory() as tmp:
        tts = BilingualTTS(cfg, project_root=Path(tmp), user_settings_path=Path(tmp) / "us.json")
        tts._initialized = True
        tts._fetch_edge_pcm = lambda txt, voice, **_kw: (seen_voices.append(voice), seen_texts.append(txt), (np.zeros(2400, dtype=np.float32), 24000))[-1]  # type: ignore[method-assign]

        for sent in sentences:
            chunk = tts.synthesize_chunk(sent)
            assert chunk is not None
            assert chunk["voice"] == "ur-PK-AsadNeural"
            assert chunk["engine"] == "edge:ur-PK-AsadNeural"

        assert len(seen_voices) == 10
        assert set(seen_voices) == {"ur-PK-AsadNeural"}
        assert "چار ہزار" in seen_texts[0]
        assert "تین ہزار چھ سو انتالیس پوائنٹ پانچ زیرو" in seen_texts[1]
        assert "take profit" in seen_texts[4]
        assert "stop loss" in seen_texts[5]
        assert "gold dollar" in seen_texts[6]
        assert "percent" in seen_texts[9]
        assert all(not re.search(r"[\u0900-\u097F]", t) for t in seen_texts)


def test_stt_small_noise_filter_low_conf_confirm_and_1s_pause_vad() -> None:
    """Acceptance: STT small+base fallback, beam=5/best_of=5/temp=0, noise suppression, confirm Q, 1.0s pause VAD."""
    import threading
    import types
    import numpy as np
    from live_voice import LiveVoiceEngine, LocalSTT, LocalVADMic, preprocess_mic_audio

    cfg = _base_config()
    stt = LocalSTT(cfg)
    assert stt.model_name == "small"
    assert stt.fallback_model_name == "base"
    assert stt.beam_size == 5 and stt.best_of == 5 and stt.temperature == 0.0
    assert stt.confirm_threshold == 0.45
    for kw in ("Exness", "gold", "support", "resistance", "take profit", "stop loss", "chaar hazaar"):
        assert kw in stt.initial_prompt

    # 1) Noise filter suppresses DC + stationary hum while preserving signal energy
    t = np.linspace(0, 1.0, 16000, dtype=np.float32)
    noisy = 0.05 + 0.02 * np.sin(2 * np.pi * 50 * t) + 0.25 * np.sin(2 * np.pi * 600 * t)
    cleaned = preprocess_mic_audio(noisy, 16000)
    assert abs(float(np.mean(cleaned))) < 0.005

    # 2) Small load fails -> graceful fallback to base + low-confidence triggers confirm prompt
    call_kwargs: list[dict[str, Any]] = []

    class _FakeSeg:
        def __init__(self, text: str, avg_logprob: float, no_speech_prob: float = 0.05) -> None:
            self.text = text
            self.avg_logprob = avg_logprob
            self.no_speech_prob = no_speech_prob

    class _FakeWhisperModel:
        def __init__(self, name: str, **_kw):
            if name == "small":
                raise RuntimeError("small model download unavailable")
            self.name = name

        def transcribe(self, _audio, **kw):
            call_kwargs.append({"model": self.name, **kw})
            return ([_FakeSeg("gold char hazar", avg_logprob=-1.6, no_speech_prob=0.10)], None)

    fake_fw = types.SimpleNamespace(WhisperModel=_FakeWhisperModel)
    with patch.dict(sys.modules, {"faster_whisper": fake_fw}):
        text, conf = stt.transcribe_with_confidence(noisy)
    assert text == "gold char hazar"
    assert conf < stt.confirm_threshold
    assert call_kwargs[-1]["model"] == "base"
    assert call_kwargs[-1]["beam_size"] == 5 and call_kwargs[-1]["best_of"] == 5 and call_kwargs[-1]["temperature"] == 0.0

    # 3) Engine asks confirmation instead of guessing when confidence < threshold; confirming runs original query
    cfg_eng = _base_config()
    cfg_eng["voice"]["narration_enabled"] = False
    state = AgentState(cfg_eng)
    eng = LiveVoiceEngine(cfg_eng, state, enable_audio_io=False)
    try:
        llm_seen: list[str] = []
        eng.llm.stream_reply = lambda *, user_text=None, **_kw: llm_seen.append(str(user_text)) or iter([f"Done {user_text}"])  # type: ignore[method-assign]
        eng.handle_user_transcript(text, source="voice", confidence=conf)
        hist = eng.get_chat_history()
        assert len(hist) == 2
        assert "Aap ne ye kaha tha ke 'gold char hazar'?" in hist[1]["text"]
        assert llm_seen == [], "Must NOT guess or call Nemotron before user confirms"

        # User confirms "Haan" -> executes confirmed query cleanly
        eng.handle_user_transcript("Haan", source="voice", confidence=0.92)
        assert llm_seen == ["gold char hazaar"] or llm_seen == ["gold char hazar"]
    finally:
        eng.stop()

    # 4) VAD with >= 800ms silence_end_ms (1200ms = 40 frames) survives 1.0s (33 frames) breath pause
    emitted: list[Any] = []
    vad_mic = LocalVADMic(
        cfg,
        on_utterance=lambda pcm: emitted.append(pcm),
        on_barge_in=lambda: None,
        speaker_active=threading.Event(),
        active_fn=lambda: True,
    )
    assert vad_mic.silence_end_ms >= 800 and vad_mic.silence_end_frames >= 35
    box: dict[str, Any] = {
        "preroll": __import__("collections").deque(maxlen=10),
        "voiced_frames": [],
        "in_speech": False,
        "silence_run": 0,
        "barge_run": 0,
    }
    speech_frame = np.full(vad_mic.frame_samples, 3000, dtype=np.int16)
    silent_frame = np.zeros(vad_mic.frame_samples, dtype=np.int16)
    for _ in range(10):
        vad_mic._process_vad_frame(None, speech_frame, box)
    assert box["in_speech"] is True
    for _ in range(33):  # 33 * 30ms = 990ms ~ 1.0s breath pause
        vad_mic._process_vad_frame(None, silent_frame, box)
    assert box["in_speech"] is True and len(emitted) == 0, "1.0s breath pause must NOT cut sentence prematurely"
    for _ in range(10):
        vad_mic._process_vad_frame(None, speech_frame, box)
    for _ in range(vad_mic.silence_end_frames):
        vad_mic._process_vad_frame(None, silent_frame, box)
    assert len(emitted) == 1, "Complete utterance must emit ONCE after >= 1.2s end silence"


def test_commentary_dedup_brief_one_sentence_and_mic_off_gate() -> None:
    """Commentary muted when Advisor Voice OFF, speaks even when Mic OFF, deduped on unchanged state, 1 sentence."""
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    state = AgentState(cfg)
    eng = LiveVoiceEngine(cfg, state, enable_audio_io=False)
    try:
        # Advisor Voice OFF -> zero commentary even if Mic or Voice is ON
        eng.set_advisor_voice_enabled(False)
        eng.say("Gold abhi support par hai.", kind="commentary")
        assert eng._speak_queue.empty() and eng.speech_state == "IDLE"

        # Advisor Voice ON (with Mic OFF!) -> commentary dedup skips identical sentence & keeps 1 sentence only
        assert state.mic_on is False
        eng.set_advisor_voice_enabled(True)
        with eng._state_lock:
            eng._last_chat_activity_mono = time.monotonic() - 120.0
        queued_msgs: list[str] = []
        orig_put = eng._speak_queue.put
        eng._speak_queue.put = lambda x: (queued_msgs.append(str(x)), orig_put(x))  # type: ignore[method-assign]
        eng.say("Gold support pe hai. Dusra jumla extra.", kind="commentary")
        hist = eng.get_chat_history()
        assert len(hist) == 1 and "Dusra jumla" not in hist[0]["text"]
        assert len(queued_msgs) == 1 and "Dusra jumla" not in queued_msgs[0]

        # Same sentence repeated shortly after is deduped cleanly
        before_q = len(queued_msgs)
        eng.say("Gold support pe hai.", kind="commentary")
        assert len(queued_msgs) == before_q
    finally:
        eng.stop()


def test_chat_and_voice_unified_single_conversation() -> None:
    """Acceptance Test 5: Typing when Mic ON calls LLM ONCE and updates BOTH shared Chat & TTS identically."""
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    cfg["voice"]["narration_enabled"] = False
    state = AgentState(cfg)
    state.set_mic(True)

    with tempfile.TemporaryDirectory() as tmp:
        eng = LiveVoiceEngine(cfg, state, project_root=Path(tmp), enable_audio_io=False, user_settings_path=Path(tmp) / "us.json")
        try:
            llm_calls = {"n": 0}

            def _single_reply(*, user_text=None, **_kw):
                llm_calls["n"] += 1
                yield f"Gold abhi 3640 par hai ({llm_calls['n']})."

            eng.llm.stream_reply = _single_reply  # type: ignore[method-assign]
            spoken_chunks: list[str] = []
            eng.tts.synthesize_chunk = lambda txt, **_kw: spoken_chunks.append(txt) or {"samples": __import__("numpy").zeros(1200, dtype=__import__("numpy").float32), "sr": 24000, "status": "SPOKEN", "engine": "edge"}  # type: ignore[method-assign]
            eng.tts._play_pcm = lambda *_a, **_kw: True  # type: ignore[method-assign]

            assert eng.handle_user_transcript("gold ka price?", source="chat") is True
            deadline = time.monotonic() + 2.0
            while not spoken_chunks and time.monotonic() < deadline:
                time.sleep(0.02)

            assert llm_calls["n"] == 1, "Chat + Voice must execute a SINGLE shared LLM reply"
            hist = eng.get_chat_history()
            assert len(hist) == 2 and "3640" in hist[1]["text"]
            assert any("3640" in ch for ch in spoken_chunks)
        finally:
            eng.stop()


def test_risk_gate_daily_loss_floating_karachi_reset_and_caps() -> None:
    """Unit test: daily realized+floating loss, Karachi midnight reset rule, exposure & consecutive losses."""
    from zoneinfo import ZoneInfo
    from risk_gate import RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["risk"]["daily_loss_limit_usd"] = 14.01
        cfg["risk"]["equity_drawdown_lock_pct"] = 5.0
        cfg["risk"]["max_consecutive_losses"] = 2
        cfg["risk"]["max_open_positions"] = 1
        cfg["risk"]["max_total_exposure_lots"] = 0.03
        sf = Path(tmp) / "risk_state.json"

        pkt = ZoneInfo("Asia/Karachi")
        t1 = datetime(2026, 12, 2, 14, 0, tzinfo=pkt)
        rg = RiskGate(cfg, project_root=Path(tmp), state_file=sf)

        # $466.96 equity -> 3% limit = $14.01
        rg.update_account(balance=466.96, equity=466.96, now=t1)
        assert rg.evaluate_entry(0.01, [], balance=466.96, equity=466.96, now=t1).allowed is True

        # Max exposure check: 0.04 > 0.03 cap -> vetoed
        v_exp = rg.evaluate_entry(0.04, [], balance=466.96, equity=466.96, now=t1)
        assert not v_exp.allowed and v_exp.reason_code == "max_total_exposure"

        # Floating loss -$14.50 breaches -$14.01 -> locks new entries while open position stays intact
        v_day = rg.evaluate_entry(
            0.01, [], balance=466.96, equity=452.46, floating_pnl=-14.50, now=t1
        )
        assert not v_day.allowed and v_day.reason_code == "daily_loss_lock"
        assert rg.is_locked is True

        # Karachi midnight passes (next day) -> daily PnL resets to 0.0, BUT triggered safety lock MUST persist!
        t2 = datetime(2026, 12, 3, 0, 5, tzinfo=pkt)
        snap_next = rg.update_account(balance=466.96, equity=466.96, now=t2)
        assert snap_next["locked"] is True, "Karachi reset must NOT auto-unlock safety lock"

        # Fresh RiskGate loading persisted state also stays locked until manual_reset()
        rg_reloaded = RiskGate(cfg, project_root=Path(tmp), state_file=sf)
        assert rg_reloaded.is_locked is True
        rg_reloaded.manual_reset(current_equity=466.96, current_balance=466.96, now=t2)
        assert rg_reloaded.is_locked is False

        # Consecutive losses lock test
        rg_reloaded.update_limits(daily_loss_limit_usd=100.0, equity_drawdown_lock_pct=20.0, max_consecutive_losses=2)
        rg_reloaded.record_closed_trade(side="buy", entry=3630.0, close_price=3627.0, volume=0.01, result="closed-sl", explicit_pnl_usd=-3.0, balance=463.96, equity=463.96, now=t2)
        assert rg_reloaded.is_locked is False
        rg_reloaded.record_closed_trade(side="buy", entry=3630.0, close_price=3627.0, volume=0.01, result="closed-sl", explicit_pnl_usd=-3.0, balance=460.96, equity=460.96, now=t2)
        assert rg_reloaded.consec_loss_locked is True and rg_reloaded.is_locked is True


def test_broker_tpsl_failure_retry_and_spread_commission() -> None:
    """Unit test: TP/SL placement retries before emergency close + spread/commission gate."""
    from risk_gate import DecisionController, RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        engine.tpsl_retry_pause_s = 0.0
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,625.00", "numbers": [0.01, 3625.00]}]
        attempts = {"n": 0}

        def _flaky_tpsl(tp: float, sl: float) -> None:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise TerminalError("temporary UI lag")

        term.set_tp_sl = _flaky_tpsl  # type: ignore[method-assign]
        t = engine.open_trade("buy", reason="retry-test", tp=3640.0, sl=3622.0)
        assert t is not None and attempts["n"] == 2, "TP/SL should succeed cleanly on retry"

        # Spread + commission cost exceeding max_spread -> WAIT
        cfg = _base_config()
        cfg["trading"]["max_spread"] = 0.60
        cfg["risk"]["commission_per_lot"] = 15.0  # $15/lot = 0.15 XAU/USD points
        rg = RiskGate(cfg, project_root=Path(tmp), state_file=Path(tmp) / "rs.json")
        dc = DecisionController(cfg, rg, journal)
        cand = TrapSignal("buy", "support", 3625.0, 5, 3640.0, 3622.0, "test", 3, 4)
        out = dc.evaluate_candidate(
            live_price=3626.0,
            candles_count=5,
            spread=0.50,  # 0.50 + 0.15 = 0.65 > 0.60
            news_blocked=False,
            candidate_signal=cand,
            ai_enabled=False,
            ai_meta=None,
            ai_signal=cand,
            proposed_lots=0.01,
            open_positions=[],
            balance=500.0,
            equity=500.0,
        )
        assert not out.approved and out.decision == "WAIT" and out.reason_code == "high_spread"


def test_historical_simulation_risk_gate_and_strategy() -> None:
    """Historical bar simulation: Strategy -> DecisionController -> RiskGate without changing strategy.py."""
    from risk_gate import DecisionController, RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["risk"]["daily_loss_limit_usd"] = 14.01
        strat = LiquidityTrapStrategy(cfg)
        base = datetime(2026, 12, 1, 9, 0)
        # Feed 45 candles simulating a clean M1/M5 price path (no random data)
        prices = [
            3620.0, 3619.2, 3620.8, 3621.5, 3621.0,
            3620.3, 3619.6, 3620.4, 3621.8, 3622.4,
            3621.9, 3620.8, 3619.4, 3620.5, 3622.1,
        ]
        for idx, p in enumerate(prices):
            strat.on_price(p, now=base + timedelta(minutes=idx))
            strat.on_price(p + 0.35, now=base + timedelta(minutes=idx, seconds=30))
        journal = Journal(Path(tmp) / "sim_log.jsonl")
        rg = RiskGate(cfg, project_root=Path(tmp), state_file=Path(tmp) / "sim_risk.json")
        dc = DecisionController(cfg, rg, journal)
        rg.update_account(balance=466.96, equity=466.96, now=base + timedelta(minutes=16))

        # Run candidate evaluation & simulate a losing streak hitting daily limit
        sig = strat.evaluate(3622.4, now=base + timedelta(minutes=16))
        out1 = dc.evaluate_candidate(
            live_price=3622.4,
            candles_count=len(strat.builder.candles),
            spread=0.20,
            news_blocked=False,
            candidate_signal=sig,
            ai_enabled=False,
            ai_meta=None,
            ai_signal=sig,
            proposed_lots=0.01,
            open_positions=[],
            balance=466.96,
            equity=466.96,
            now=base + timedelta(minutes=17),
        )
        assert out1.decision in ("AGREE", "WAIT")

        # Hit daily limit in simulation -> forced signal MUST still be vetoed!
        rg.record_closed_trade(
            side="buy", entry=3625.0, close_price=3610.0, volume=0.01, result="closed-sl",
            explicit_pnl_usd=-15.0, balance=451.96, equity=451.96, now=base + timedelta(minutes=20),
        )
        forced = TrapSignal("buy", "support", 3620.0, 5, 3635.0, 3617.0, "sim-trap", 3, 4)
        out2 = dc.evaluate_candidate(
            live_price=3620.5,
            candles_count=len(strat.builder.candles),
            spread=0.20,
            news_blocked=False,
            candidate_signal=forced,
            ai_enabled=False,
            ai_meta=None,
            ai_signal=forced,
            proposed_lots=0.01,
            open_positions=[],
            balance=451.96,
            equity=451.96,
            now=base + timedelta(minutes=21),
        )
        assert not out2.approved and out2.decision == "VETO" and out2.reason_code == "daily_loss_lock"


def test_acceptance_1_daily_loss_limit_keeps_open_tpsl_and_manual_reset() -> None:
    """Acceptance 1: 3% daily loss locks new trades, keeps open TP/SL untouched, unlocks ONLY via manual Reset."""
    from risk_gate import RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, state = _make_engine(tmp)
        rg = RiskGate(engine.config, project_root=Path(tmp), state_file=Path(tmp) / "rs.json")
        engine.risk_gate = rg

        term.balance = 466.96
        term.equity = 466.96
        term.get_equity = lambda: term.equity  # type: ignore[attr-defined]
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,625.00", "numbers": [0.01, 3625.00], "tp_price": 3640.0, "sl_price": 3622.0, "has_tp": True, "has_sl": True}]
        rg.update_account(balance=466.96, equity=466.96)

        open_t = engine.open_trade("buy", reason="acc1", tp=3640.0, sl=3622.0)
        assert open_t is not None
        # Floating drawdown hits 3% limit (-$14.01) while trade stays open
        term.equity = 452.50
        rg.update_account(balance=466.96, equity=452.50, active_trade=open_t, live_price=3610.50)
        assert rg.daily_loss_locked is True
        # Open trade TP & SL MUST remain untouched
        assert open_t.tp == 3640.0 and open_t.sl == 3622.0

        # Next trade attempt blocked until manual Reset
        engine._close(open_t, "closed-sl", "SL hit", 3622.0)
        term.balance = 452.50
        blocked_t = engine.open_trade("buy", reason="acc1-blocked", tp=3640.0, sl=3622.0)
        assert blocked_t is None and state.risk_locked is True

        rg.manual_reset(current_equity=452.50, current_balance=452.50)
        assert rg.is_locked is False
        resumed_t = engine.open_trade("buy", reason="acc1-resumed", tp=3640.0, sl=3622.0)
        assert resumed_t is not None


def test_acceptance_2_equity_drawdown_lock_keeps_tpsl_and_manual_reset() -> None:
    """Acceptance 2: 5% equity drawdown from peak locks trading while keeping open TP/SL untouched."""
    from risk_gate import RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        rg = RiskGate(cfg, project_root=Path(tmp), state_file=Path(tmp) / "dd.json")
        rg.update_account(balance=500.0, equity=520.0)  # peak = 520.0
        # 5% drop of 520 = 26.0 -> equity 494.0 triggers drawdown lock
        rg.update_account(balance=500.0, equity=493.5)
        assert rg.drawdown_locked is True and rg.is_locked is True
        v = rg.evaluate_entry(0.01, [], balance=493.5, equity=493.5)
        assert not v.allowed and v.reason_code == "equity_drawdown_lock"
        # Unlock ONLY via manual_reset
        rg.manual_reset(current_equity=493.5, current_balance=493.5)
        assert rg.drawdown_locked is False and rg.is_locked is False
        assert rg.evaluate_entry(0.01, [], balance=493.5, equity=493.5).allowed is True


def test_acceptance_3_ai_disagreement_and_no_risk_override() -> None:
    """Acceptance 3: AI disagreement -> WAIT; AI APPROVE cannot override RiskGate veto; missing data -> WAIT."""
    from risk_gate import DecisionController, RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        journal = Journal(Path(tmp) / "acc3.jsonl")
        rg = RiskGate(cfg, project_root=Path(tmp), state_file=Path(tmp) / "r3.json")
        dc = DecisionController(cfg, rg, journal)
        cand = TrapSignal("buy", "support", 3625.0, 5, 3640.0, 3622.0, "trap", 3, 4)

        # Missing price -> WAIT
        out_missing = dc.evaluate_candidate(
            live_price=None, candles_count=10, spread=0.2, news_blocked=False,
            candidate_signal=cand, ai_enabled=False, ai_meta=None, ai_signal=cand,
            proposed_lots=0.01, open_positions=[],
        )
        assert not out_missing.approved and out_missing.decision == "WAIT" and out_missing.reason_code == "missing_data"

        # AI veto -> DISAGREE
        out_dis = dc.evaluate_candidate(
            live_price=3625.5, candles_count=10, spread=0.2, news_blocked=False,
            candidate_signal=cand, ai_enabled=True,
            ai_meta={"status": "vetoed", "confidence": 42, "reason": "Weak structure"},
            ai_signal=None, proposed_lots=0.01, open_positions=[],
        )
        assert not out_dis.approved and out_dis.decision == "DISAGREE"

        # Force RiskGate lock, then send strong AI APPROVE (confidence 96%) -> STILL VETOED!
        rg.update_account(balance=500.0, equity=500.0)
        rg.update_account(balance=500.0, equity=470.0)
        assert rg.is_locked is True
        out_override = dc.evaluate_candidate(
            live_price=3625.5, candles_count=10, spread=0.2, news_blocked=False,
            candidate_signal=cand, ai_enabled=True,
            ai_meta={"status": "approved", "confidence": 96, "reason": "AI insists BUY"},
            ai_signal=cand, proposed_lots=0.01, open_positions=[], balance=470.0, equity=470.0,
        )
        assert not out_override.approved and out_override.decision == "VETO"


def test_acceptance_4_ai_invalid_json_always_rejected_even_fail_open() -> None:
    """Acceptance 4: Invalid AI JSON must be rejected (never fail-open into guessing a trade)."""
    from ai_advisor import AIAdvisor, InvalidAIDecisionError, parse_ai_decision
    from risk_gate import DecisionController, RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["ai"]["fail_open"] = True
        cfg["ai"]["api_key"] = "nvapi-test-key"
        strat = LiquidityTrapStrategy(cfg)
        base = datetime(2026, 12, 1, 10, 0)
        strat.builder.candles = [_c(base, i, 3624.0, 3625.0, 3623.0, 3624.5) for i in range(6)]
        adv = AIAdvisor(cfg, project_root=Path(tmp))
        cand = TrapSignal("buy", "support", 3623.0, 5, 3638.0, 3622.0, "trap", 3, 4)

        try:
            parse_ai_decision("Not valid JSON at all: buy 3630")
            raise AssertionError("Expected InvalidAIDecisionError")
        except InvalidAIDecisionError:
            pass

        class _BrokenResp:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"choices": [{"message": {"content": "{broken_json_response"}}]}

        with patch("ai_advisor.requests.post", return_value=_BrokenResp()):
            sig, meta = adv.evaluate(strat, 3625.0, cand, spread=0.2)
        assert sig is None and meta["status"] == "invalid-json"

        journal = Journal(Path(tmp) / "acc4.jsonl")
        rg = RiskGate(cfg, project_root=Path(tmp), state_file=Path(tmp) / "r4.json")
        dc = DecisionController(cfg, rg, journal)
        out = dc.evaluate_candidate(
            live_price=3625.0, candles_count=6, spread=0.2, news_blocked=False,
            candidate_signal=cand, ai_enabled=True, ai_meta=meta, ai_signal=sig,
            proposed_lots=0.01, open_positions=[],
        )
        assert not out.approved and out.decision == "DISAGREE" and out.reason_code == "invalid_ai_json"


def test_acceptance_5_be_and_trailing_sl_confirmed_on_broker_terminal() -> None:
    """Acceptance 5: BE/Trailing SL requires numeric confirmation on broker row; alerts if unconfirmed."""
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, state = _make_engine(tmp)
        engine.tpsl_retry_pause_s = 0.0
        term.is_live_terminal = True  # type: ignore[attr-defined]
        broker_row = {"raw": "XAU/USD Buy 0.01 3,625.00", "numbers": [0.01, 3625.00], "tp_price": 3640.0, "sl_price": 3622.0, "has_tp": True, "has_sl": True}
        term.get_open_positions = lambda: [dict(broker_row)]  # type: ignore[method-assign]

        trade = Trade("buy", 3625.0, 3640.0, 3622.0, 0.01, "2026-12-01T10:00:00", status="open")
        fail_state = {"count": 0, "last_fail": 0.0}

        # Case A: Broker ignores modify_position_sl (sl_price stays 3622.0) -> alert + must NOT mark trailing_on
        engine._try_trailing(trade, 3633.0, fail_state)  # >= 50% TP (lock_price = 3629.50)
        assert trade.trailing_on is False and trade.sl == 3622.0
        assert state.is_alert is True

        # Case B: Broker confirms updated SL on row -> marks trailing_on + updates SL to 3629.50
        def _confirming_modify(new_sl: float) -> None:
            broker_row["sl_price"] = round(float(new_sl), 2)

        term.modify_position_sl = _confirming_modify  # type: ignore[method-assign]
        engine._try_trailing(trade, 3633.0, fail_state)
        assert trade.trailing_on is True and trade.sl == 3629.50


def test_acceptance_6_duplicate_order_and_concurrent_click_prevented() -> None:
    """Acceptance 6: Double click / concurrent signals open at most ONE trade."""
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, _, _, _ = _make_engine(tmp)
        term.positions = [{"raw": "XAU/USD Buy 0.01 3,625.00", "numbers": [0.01, 3625.00]}]
        results: list[Trade | None] = []

        def _worker() -> None:
            results.append(engine.open_trade("buy", reason="dup", tp=3640.0, sl=3622.0))

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)

        opened = [r for r in results if r is not None]
        assert len(opened) == 1, f"Expected strictly 1 trade opened, got {len(opened)}"
        assert len(term.clicked_sides) == 1, f"Duplicate click fired: {term.clicked_sides}"


def test_acceptance_7_browser_reconnect_reconciles_without_duplicating() -> None:
    """Acceptance 7: Browser reconnect reconciles recorded bot trade cleanly without duplicating entry."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["trading"]["auto_start"] = False
        a = agent.Agent(cache_path=Path(tmp) / "c.jsonl", project_root=Path(tmp), user_settings_path=Path(tmp) / "us.json")
        a.voice.stop()
        a.voice = FakeVoice()  # type: ignore

        fake_term = FakeTerminal()
        fake_term.mid_prices = [3631.0, 3632.0]
        fake_term.is_live_terminal = True  # type: ignore[attr-defined]
        fake_term.positions = [
            {"raw": "XAU/USD Buy 0.01 3,628.00", "side": "buy", "volume": 0.01, "numbers": [0.01, 3628.00], "tp_price": 3643.0, "sl_price": 3625.0, "has_tp": True, "has_sl": True}
        ]
        # Mark trade as opened by bot in isolated LearningJournal so reconnect resumes it (unknown positions become manual_trades)
        from journal import LearningJournal
        lj_tmp = LearningJournal(Path(tmp))
        lj_tmp.record_open(symbol="XAU/USD", side="buy", lot_size=0.01, entry_price=3628.0, tp=3643.0, sl=3625.0, signal_reason="pre-reconnect")
        a.learning_journal = lj_tmp
        a.engine.learning_journal = lj_tmp
        reconnected = {"ok": False}

        def _reconnect() -> None:
            reconnected["ok"] = True

        fake_term.reconnect = _reconnect  # type: ignore[attr-defined]
        a.terminal = fake_term  # type: ignore[assignment]
        a.engine.terminal = fake_term

        assert a.engine.active_trade is None
        cont = a._handle_terminal_error(TerminalError("Target closed"))
        assert cont is True and reconnected["ok"] is True
        assert a.engine.active_trade is not None
        assert a.engine.active_trade.entry == 3628.0 and a.engine.active_trade.tp == 3643.0 and a.engine.active_trade.sl == 3625.0
        # Attempting another open_trade while reconciled trade is active must be rejected
        assert a.engine.open_trade("buy", reason="after-reconnect", tp=3645.0, sl=3625.0) is None
        assert len(fake_term.clicked_sides) == 0


def test_acceptance_8_panel_risk_controls_reset_and_regression() -> None:
    """Acceptance 8: RiskPanel shows Reset & Risk dialog, preserves forbidden-word filter, and documents BE truth."""
    from risk_panel import RiskPanel

    cfg = _base_config()
    state = AgentState(cfg)
    reset_calls = {"n": 0}
    saved_payloads: list[dict[str, Any]] = []

    panel = RiskPanel(
        cfg,
        state,
        on_start=lambda: None,
        on_kill=lambda: None,
        on_risk_reset=lambda: reset_calls.__setitem__("n", reset_calls["n"] + 1) or state.set_risk_status(locked=False, reason="", summary="Risk: Reset OK"),
        on_risk_limits_save=lambda upd: saved_payloads.append(upd),
    )
    try:
        state.set_risk_status(locked=True, reason="Daily loss limit reached", summary="LOCKED: Daily loss limit (Press Reset)")
        panel._refresh_status()
        assert "LOCKED:" in panel.canvas.itemcget(panel._risk_text, "text")
        panel._handle_risk_reset()
        assert reset_calls["n"] == 1 and state.risk_locked is False

        panel.open_risk_settings_dialog()
        assert panel._risk_win is not None and panel._risk_win.winfo_exists()
        panel.close_risk_settings_dialog()

        panel_src = (PROJECT_ROOT / "risk_panel.py").read_text(encoding="utf-8").lower()
        assert "nvidia" not in panel_src and "nemotron" not in panel_src and "nvapi" not in panel_src
        readme_src = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        assert "strict" in readme_src and "25%" in readme_src and "Reset" in readme_src
        from check_docs_vs_config import check_docs_vs_config
        assert check_docs_vs_config(PROJECT_ROOT) == []
        for uf in ("README.md", "DESIGN.md", "config.yaml", "check_docs_vs_config.py"):
            utext = (PROJECT_ROOT / uf).read_text(encoding="utf-8")
            assert not re.search(r"\b(?:debug|port)\b", utext, re.IGNORECASE), f"Forbidden debug/port term in {uf}"
    finally:
        panel.root.destroy()


def test_memory_section8_persistence_and_caution() -> None:
    """Section 8 Memory test: persists profit + loss trades across restart and flags repeat setup losses."""
    from journal import LearningJournal

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        lj1 = LearningJournal(tmp_path)
        t_win = lj1.record_open(
            symbol="XAU/USD", side="buy", lot_size=0.01, entry_price=3625.0,
            tp=3640.0, sl=3622.0, signal_reason="[15M] break-retest-buy@3625.00",
            ai_confidence=84, news_status="clear", spread_at_entry=0.22,
        )
        lj1.mark_verification(t_win["trade_id"], verified=True, note="verified", status="open")
        lj1.record_close(t_win["trade_id"], exit_price=3640.0, pnl_usd=15.0, outcome="win", close_reason="TP hit")

        t_loss1 = lj1.record_open(
            symbol="XAU/USD", side="sell", lot_size=0.01, entry_price=3642.0,
            tp=3627.0, sl=3645.0, signal_reason="[15M] double-trap-sell@3642.00",
            ai_confidence=70, news_status="clear", spread_at_entry=0.25,
        )
        lj1.record_close(t_loss1["trade_id"], exit_price=3645.0, pnl_usd=-3.0, outcome="loss", close_reason="SL hit")
        t_loss2 = lj1.record_open(
            symbol="XAU/USD", side="sell", lot_size=0.01, entry_price=3644.0,
            tp=3629.0, sl=3647.0, signal_reason="[15M] double-trap-sell@3644.00",
            ai_confidence=68, news_status="clear", spread_at_entry=0.28,
        )
        lj1.record_close(t_loss2["trade_id"], exit_price=3647.0, pnl_usd=-3.0, outcome="loss", close_reason="SL hit")

        # Simulated restart: load fresh LearningJournal from disk
        lj2 = LearningJournal(tmp_path)
        entries = lj2.read_all()
        assert len(entries) == 3
        assert entries[0]["pnl_usd"] == 15.0 and entries[0]["verified_in_terminal"] is True
        assert entries[1]["pnl_usd"] == -3.0 and entries[2]["pnl_usd"] == -3.0
        assert entries[0]["ai_confidence"] == 84 and entries[0]["spread_at_entry"] == 0.22

        caution = lj2.check_setup_caution("sell", "[5M] double-trap-sell@3650.00")
        assert caution["caution"] is True and caution["streak"] == 2
        assert "loss" in caution["message"].lower()


def test_reconciliation_section8_terminal_verify_60s_sync_and_unknown() -> None:
    """Section 8 Reconciliation test: verifies open trade, detects MISMATCH, syncs close & handles unreadable panel."""
    from journal import LearningJournal

    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, state = _make_engine(tmp)
        lj = LearningJournal(Path(tmp))
        engine.learning_journal = lj
        term.is_live_terminal = True  # type: ignore[attr-defined]
        term.positions = []
        orig_click = term.click_trade_button

        def _click_opens_row(s: str) -> None:
            orig_click(s)
            term.positions = [
                {"raw": "XAU/USD Buy 0.01 3,628.00", "side": "buy", "volume": 0.01, "numbers": [0.01, 3628.00], "tp_price": 3643.0, "sl_price": 3625.0, "has_tp": True, "has_sl": True}
            ]

        term.click_trade_button = _click_opens_row  # type: ignore[method-assign]
        trade = engine.open_trade("buy", reason="[5M] break-retest-buy@3628.00", tp=3643.0, sl=3625.0, ai_confidence=80, spread_at_entry=0.20)
        assert trade is not None and lj.read_all()[0]["verified_in_terminal"] is True
        assert journal.read_all()[-1]["verified_in_terminal"] is True

        # Panel unreadable -> marks UNKNOWN (does NOT pretend closed or profit!)
        term.last_positions_readable = False  # type: ignore[attr-defined]
        term.last_positions_error = "DOM selector missing"  # type: ignore[attr-defined]
        term.positions = []
        res_u = engine.reconcile_positions(periodic=True, last_price=3635.0)
        assert res_u is trade and engine.active_trade is trade
        assert lj.read_all()[0]["reconciliation_status"] == "unknown"

        # Panel readable again and position is gone -> reconciles closed immediately!
        term.last_positions_readable = True  # type: ignore[attr-defined]
        term.last_positions_error = None  # type: ignore[attr-defined]
        term.positions = []
        res_c = engine.reconcile_positions(periodic=True, last_price=3643.0)
        assert res_c is None and engine.active_trade is None
        assert lj.read_all()[0]["reconciliation_status"] == "closed"
        assert lj.read_all()[0]["outcome"] == "win"


def test_account_switch_section8_isolated_memory_and_baselines() -> None:
    """Section 8 Account switch test: separates journals & risk baselines per account_id with zero mixing."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cfg = _base_config()
        cfg["trading"]["auto_start"] = False
        a = agent.Agent(cache_path=tmp_path / "c.jsonl")
        a.voice.stop()
        a.voice = FakeVoice()  # type: ignore
        a.learning_journal = __import__("journal").LearningJournal(tmp_path)
        a.risk_gate.project_root = tmp_path
        a.engine.learning_journal = a.learning_journal

        acc_box = {"id": "#1111111"}
        fake_term = FakeTerminal()
        fake_term.get_account_id = lambda: acc_box["id"]  # type: ignore[attr-defined]
        a.terminal = fake_term  # type: ignore[assignment]
        a.engine.terminal = fake_term

        # Connect Account #1111111 & save 1 trade
        a.sync_account(force=True)
        a.learning_journal.record_open(
            symbol="XAU/USD", side="buy", lot_size=0.01, entry_price=3620.0, tp=3635.0, sl=3617.0, signal_reason="acc1-setup"
        )
        assert len(a.learning_journal.read_all()) == 1

        # Switch to Account #2222222 -> fresh empty journal, zero contamination!
        acc_box["id"] = "#2222222"
        a.sync_account()
        assert a._active_account_id == "#2222222"
        assert len(a.learning_journal.read_all()) == 0
        assert (tmp_path / "learning_journal_2222222.jsonl").exists()
        assert any("#2222222" in m and "0 trades" in m for m in a.voice.messages)

        # Switch back to #1111111 -> remembers original 1 trade!
        acc_box["id"] = "#1111111"
        a.sync_account()
        assert len(a.learning_journal.read_all()) == 1


def test_page_change_section8_dom_rescan_and_safe_pause() -> None:
    """Section 8 Page change test: DOM rescan fallback recovers changed selectors; missing layout pauses cleanly."""
    from terminal import ExnessTerminal

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["terminal"]["dom_retry_wait_seconds"] = 0.01
        term = ExnessTerminal(cfg)
        term.page_change_log_path = Path(tmp) / "page_changes.jsonl"

        class _FakeLoc:
            def __init__(self, text: str = "", visible: bool = True, fail: bool = False) -> None:
                self._text = text
                self._visible = visible
                self._fail = fail

            @property
            def first(self):
                return self

            def wait_for(self, **_kw) -> None:
                if self._fail or not self._visible:
                    raise TimeoutError("selector changed")

            def inner_text(self, **_kw) -> str:
                return self._text

            def is_visible(self) -> bool:
                return self._visible

            def count(self) -> int:
                return 0 if self._fail else 1

            def nth(self, _idx: int):
                return self

        class _FakePage:
            url = "https://my.exness.market/webtrading/"

            def __init__(self, rescan_ok: bool) -> None:
                self.rescan_ok = rescan_ok

            def is_closed(self) -> bool:
                return False

            def locator(self, sel: str, **kw):
                if sel == "button" and "has_text" not in kw and self.rescan_ok:
                    return _FakeLoc("Buy 3630.50", visible=True, fail=False)
                return _FakeLoc(fail=True)

            def get_by_role(self, *_a, **_kw):
                return _FakeLoc(fail=True)

        # Case A: primary selectors fail -> DOM rescan recovers button + logs page change
        term._page = _FakePage(rescan_ok=True)  # type: ignore[assignment]
        found = term.find_trade_button("buy", retries=2)
        assert "3630.50" in found.inner_text()
        log_lines = term.page_change_log_path.read_text(encoding="utf-8")
        assert "selector_fallback" in log_lines

        # Case B: rescan also finds nothing -> raises ControlNotFoundError cleanly without blind clicking
        term._page = _FakePage(rescan_ok=False)  # type: ignore[assignment]
        try:
            term.find_trade_button("buy", retries=2)
            raise AssertionError("Expected ControlNotFoundError")
        except ControlNotFoundError as exc:
            assert "layout changed" in str(exc).lower()
        assert "layout_changed_paused" in term.page_change_log_path.read_text(encoding="utf-8")


def test_failsafe_section8_offline_news_ai_missing_data_and_bad_config() -> None:
    """Section 8 Fail-Safe test: offline news blocks 30m, bad config pauses @ 0.01, missing live data -> WAIT."""
    from ai_advisor import AIAdvisor
    from config_loader import load_config_safe
    from risk_gate import DecisionController, RiskGate

    # 1) Offline ForexFactory triggers 30m safe pause even when cached events exist
    cfg = _base_config()
    assert cfg["news_filter"]["fail_closed"] is True
    ev_old = NewsEvent("Old Event", "USD", "High", datetime(2026, 1, 1, 10, 0, tzinfo=ZoneInfo("Asia/Karachi")))
    nf = NewsFilter(cfg, preload_events=[ev_old])
    with patch("news_filter.requests.get", side_effect=ConnectionError("no internet")):
        assert nf.refresh() is False
    blocked, resume_at, title = nf.check()
    assert blocked is True and resume_at is not None and "fail-closed" in (title or "")

    # 2) Missing or invalid config -> fail-safe paused 0.01 defaults
    with tempfile.TemporaryDirectory() as tmp:
        bad_p = Path(tmp) / "broken_config.yaml"
        bad_p.write_text("trading: [invalid: yaml", encoding="utf-8")
        safe_cfg, err = load_config_safe(bad_p)
        assert err is not None
        assert safe_cfg["risk"]["lots"]["Normal"] == 0.01
        assert safe_cfg["trading"]["auto_start"] is False
        assert safe_cfg["safety"].get("config_error_paused") is True

        # 3) Missing candles / price / spread / balance -> WAIT even with fail_open=True
        strat = LiquidityTrapStrategy(cfg)
        adv = AIAdvisor(cfg, project_root=Path(tmp))
        sig_ai, meta_ai = adv.evaluate(strat, 3625.0, None, spread=0.2)
        assert sig_ai is None and meta_ai["status"] == "wait"

        rg = RiskGate(cfg, project_root=Path(tmp), state_file=Path(tmp) / "rs.json")
        dc = DecisionController(cfg, rg, Journal(Path(tmp) / "j.jsonl"))
        cand = TrapSignal("buy", "support", 3625.0, 5, 3640.0, 3622.0, "trap", 3, 4)
        out_no_spread = dc.evaluate_candidate(
            live_price=3626.0, candles_count=10, spread=None, news_blocked=False,
            candidate_signal=cand, ai_enabled=False, ai_meta=None, ai_signal=cand,
            proposed_lots=0.01, open_positions=[], balance=500.0, equity=500.0, require_spread=True,
        )
        assert not out_no_spread.approved and out_no_spread.decision == "WAIT" and out_no_spread.reason_code == "missing_data"


def test_docs_section8_check_docs_vs_config_matches() -> None:
    """Section 8 Docs test: config.yaml matches README.md & DESIGN.md cleanly and catches drift."""
    import shutil
    from check_docs_vs_config import check_docs_vs_config

    errors = check_docs_vs_config(PROJECT_ROOT)
    assert errors == [], f"Docs vs config mismatches found: {errors}"

    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        for name in ("config.yaml", "README.md", "DESIGN.md"):
            shutil.copy2(PROJECT_ROOT / name, tp / name)
        # Inject deliberate doc drift and verify script detects it
        (tp / "DESIGN.md").write_text("# Broken\nDaily loss limit: Nahi lagana\n", encoding="utf-8")
        drift = check_docs_vs_config(tp)
        assert len(drift) >= 1


def test_live_readiness_1_custom_consecutive_losses_modes_and_per_account() -> None:
    """Live Readiness 1 (2026-12-04): Zero cooldown after loss, manual-only Reset, normal lot resume, per-account."""
    from zoneinfo import ZoneInfo
    from risk_gate import DecisionController, RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        cfg["risk"]["daily_loss_limit_usd"] = 100.0
        cfg["risk"]["equity_drawdown_lock_pct"] = 25.0
        rg = RiskGate(cfg, project_root=Path(tmp))
        rg.switch_account("111001")
        rg.update_account(balance=500.0, equity=500.0)

        # BE close does NOT increase or clear streak; win resets streak to 0
        rg.record_closed_trade(side="buy", entry=3620.0, close_price=3617.0, volume=0.01, result="closed-sl", explicit_pnl_usd=-3.0, balance=497.0, equity=497.0)
        assert rg.consecutive_losses == 1
        # Zero cooldown after loss -> immediate next entry allowed while under consecutive limit
        dc = DecisionController(cfg, rg, Journal(Path(tmp) / "j.jsonl"))
        cand = TrapSignal("buy", "support", 3620.0, 4, 3629.0, 3617.0, "trap", 3, 4)
        imm = dc.evaluate_candidate(
            live_price=3620.0, candles_count=10, spread=0.2, news_blocked=False,
            candidate_signal=cand, ai_enabled=False, ai_meta=None, ai_signal=cand,
            proposed_lots=0.01, open_positions=[], balance=497.0, equity=497.0,
        )
        assert imm.approved is True

        rg.record_closed_trade(side="buy", entry=3620.0, close_price=3620.0, volume=0.01, result="closed-sl", explicit_pnl_usd=0.0, balance=497.0, equity=497.0, at_breakeven=True)
        assert rg.consecutive_losses == 1
        rg.record_closed_trade(side="buy", entry=3620.0, close_price=3630.0, volume=0.01, result="closed-tp", explicit_pnl_usd=10.0, balance=507.0, equity=507.0)
        assert rg.consecutive_losses == 0

        # Account switch isolates streak per account
        rg.record_closed_trade(side="buy", entry=3620.0, close_price=3617.0, volume=0.01, result="closed-sl", explicit_pnl_usd=-3.0, balance=504.0, equity=504.0)
        rg.record_closed_trade(side="buy", entry=3620.0, close_price=3617.0, volume=0.01, result="closed-sl", explicit_pnl_usd=-3.0, balance=501.0, equity=501.0)
        assert rg.consecutive_losses == 2
        rg.switch_account("222002")
        rg.update_account(balance=500.0, equity=500.0)
        assert rg.consecutive_losses == 0 and rg.is_locked is False
        rg.switch_account("111001")
        assert rg.consecutive_losses == 2
        pre_snap = rg.status_snapshot(rr_ratio=3.0)
        assert "Lagatar losses: 2/3" in pre_snap["summary"] and "Ratio: 1:3" in pre_snap["summary"]

        # 3rd consecutive loss triggers manual-only lock (no cooldown, no auto-unlock after midnight)
        rg.record_closed_trade(side="buy", entry=3620.0, close_price=3617.0, volume=0.01, result="closed-sl", explicit_pnl_usd=-3.0, balance=498.0, equity=498.0)
        assert rg.consec_loss_locked is True and rg.is_locked is True
        snap = rg.status_snapshot(rr_ratio=3.0)
        assert "LOCKED:" in snap["summary"] and "Lagatar 3 losses" in snap["summary"]

        pkt = ZoneInfo("Asia/Karachi")
        rg.update_account(balance=498.0, equity=498.0, now=datetime(2026, 12, 5, 0, 5, tzinfo=pkt))
        assert rg.consec_loss_locked is True, "Manual reset only — midnight must not auto-unlock"

        # Manual reset unlocks cleanly & normal configured lot applies (zero post-lock small-lot or confirm hook)
        rg.manual_reset(current_equity=498.0, current_balance=498.0)
        assert rg.is_locked is False
        assert not hasattr(rg, "resolve_order_lots")
        assert not hasattr(rg, "post_lock_confirm_pending")


def test_live_readiness_2_breakeven_50pct_cost_to_cost_and_trailing() -> None:
    """Live Readiness 2: 25% skipped, 50% cost-to-cost BE (SL = entry), and 50%+ trailing protection without moving backwards."""
    with tempfile.TemporaryDirectory() as tmp:
        engine, term, journal, _, _ = _make_engine(tmp)
        engine.trailing_trigger_pct = 0.75  # Isolate 50% BE first, then 75% trailing
        term.is_live_terminal = True  # type: ignore[attr-defined]
        broker_row = {"raw": "XAU/USD Buy 0.01 3,620.00", "numbers": [0.01, 3620.0], "sl_price": 3617.0, "tp_price": 3630.0, "has_tp": True, "has_sl": True}
        term.get_open_positions = lambda: [dict(broker_row)]  # type: ignore[method-assign]
        term.modify_position_sl = lambda new_sl: broker_row.__setitem__("sl_price", round(float(new_sl), 2))  # type: ignore[method-assign]

        trade = Trade("buy", 3620.0, 3630.0, 3617.0, 0.01, "2026-12-03T12:00:00", status="open")
        fail_state = {"count": 0, "last_fail": 0.0}

        # 25% & 45% must NOT move SL (25% BE completely removed)
        engine._try_trailing(trade, 3622.50, fail_state, current_positions=[broker_row])
        assert trade.sl == 3617.0 and trade.breakeven_on is False
        engine._try_trailing(trade, 3624.50, fail_state, current_positions=[broker_row])
        assert trade.sl == 3617.0 and trade.breakeven_on is False

        # 50% moves Buy SL strictly to cost-to-cost entry (3620.00 >= entry)
        engine._try_trailing(trade, 3625.00, fail_state, current_positions=[broker_row])
        assert trade.breakeven_on is True and trade.sl == 3620.0

        # 75% moves SL forward to 30% trailing lock (3623.00), never backward
        engine._try_trailing(trade, 3627.50, fail_state, current_positions=[broker_row])
        assert trade.trailing_on is True and trade.sl == 3623.0


def test_live_readiness_3_custom_rr_ratio_live_validation_and_persistence() -> None:
    """Live Readiness 3: Custom TP/SL Ratio defaults to 1:3, rejects <1 or >10, and persists across restart."""
    import shutil
    from agent import Agent
    from strategy import LiquidityTrapStrategy
    from user_settings import get_user_rr_ratio, set_user_rr_ratio

    with tempfile.TemporaryDirectory() as tmp:
        cfg_file = Path(tmp) / "config.yaml"
        shutil.copy2(PROJECT_ROOT / "config.yaml", cfg_file)
        settings_file = Path(tmp) / "user_settings.json"

        agent = Agent(cfg_file, user_settings_path=settings_file, project_root=Path(tmp))
        assert agent.strategy.rr_ratio == 3.0 and agent.state.rr_ratio == 3.0

        # Invalid out-of-range ratios MUST be rejected while keeping current ratio
        for bad in (0.5, 11.0):
            raised = False
            try:
                agent.on_risk_limits_save({"rr_ratio": bad})
            except ValueError:
                raised = True
            assert raised and agent.strategy.rr_ratio == 3.0

        # Live change to 1:5 applies to strategy, state, and config.yaml
        agent.on_risk_limits_save({"rr_ratio": 5.0})
        assert agent.strategy.rr_ratio == 5.0
        assert agent.state.rr_ratio == 5.0
        assert "Ratio: 1:5" in agent.state.risk_summary

        # Restart Agent -> custom ratio survives via config.yaml + user_settings.json
        agent_reloaded = Agent(cfg_file, user_settings_path=settings_file, project_root=Path(tmp))
        assert agent_reloaded.strategy.rr_ratio == 5.0
        assert agent_reloaded.state.rr_ratio == 5.0

        # Verify custom settings persistence helper
        set_user_rr_ratio(2.0, settings_path=settings_file)
        cfg2 = load_config(cfg_file)
        assert get_user_rr_ratio(cfg2, settings_path=settings_file) == 2.0

        # Default ratio 3.0 cleanly inside LiquidityTrapStrategy
        strat = LiquidityTrapStrategy(_base_config())
        assert strat.rr_ratio == 3.0


def test_live_readiness_4_ai_fail_open_false_offline_waits() -> None:
    """Live Readiness 4: ai.fail_open=False (default) puts offline/no-key AI into WAIT instead of blind trade."""
    from ai_advisor import AIAdvisor
    from risk_gate import DecisionController, RiskGate
    from strategy import LiquidityTrapStrategy

    with tempfile.TemporaryDirectory() as tmp:
        cfg = _base_config()
        assert cfg["ai"]["fail_open"] is False
        adv = AIAdvisor(cfg, project_root=Path(tmp))
        strat = LiquidityTrapStrategy(cfg)
        base = datetime(2026, 12, 3, 10, 0)
        for i in range(6):
            strat.builder.candles.append(_c(base, i, 3620.0 + i * 0.2, 3621.0 + i * 0.2, 3619.5 + i * 0.2, 3620.2 + i * 0.2))
        cand = TrapSignal("buy", "support", 3620.0, 5, 3629.0, 3617.0, "trap", 3, 4)

        sig, meta = adv.evaluate(strat, 3620.5, cand, spread=0.2)
        assert sig is None and meta["fail_open"] is False and "offline hai" in meta["reason"]

        rg = RiskGate(cfg, project_root=Path(tmp), state_file=Path(tmp) / "rs.json")
        dc = DecisionController(cfg, rg, Journal(Path(tmp) / "j.jsonl"))
        out = dc.evaluate_candidate(
            live_price=3620.5, candles_count=6, spread=0.2, news_blocked=False,
            candidate_signal=cand, ai_enabled=True, ai_meta=meta, ai_signal=sig,
            proposed_lots=0.01, open_positions=[], balance=500.0, equity=500.0,
        )
        assert not out.approved and out.decision == "WAIT" and out.reason_code == "ai_offline"


def test_live_readiness_5_fail_closed_gaps_volume_005_and_entry_10s() -> None:
    """Live Readiness 5: Broker fail-closed verify, corrupt state lock, partial config guard, 0.005 lot format, 10s entry + screenshot."""
    from config_loader import audit_partial_config, load_config_safe
    from risk_gate import RiskGate
    from state import format_lot
    from terminal import ExnessTerminal

    with tempfile.TemporaryDirectory() as tmp:
        # A) Corrupt risk_state.json -> starts LOCKED + alert instead of clean silent pass
        bad_state = Path(tmp) / "bad_rs.json"
        bad_state.write_text("{CORRUPT-JSON", encoding="utf-8")
        cfg = _base_config()
        rg = RiskGate(cfg, project_root=Path(tmp), state_file=bad_state)
        assert rg.corrupt_state_locked is True and rg.is_locked is True
        rg.manual_reset(current_equity=500.0, current_balance=500.0)
        assert rg.corrupt_state_locked is False and rg.is_locked is False

        # B) Partial config missing critical sections -> paused alert
        partial_cfg = Path(tmp) / "partial.yaml"
        partial_cfg.write_text("agent_name: Qamar AI agent FX\ntrading:\n  poll_seconds: 2\n", encoding="utf-8")
        _, crit_errs = audit_partial_config({"agent_name": "Qamar AI agent FX", "trading": {"poll_seconds": 2}})
        assert crit_errs
        loaded_p, p_err = load_config_safe(partial_cfg)
        assert p_err is not None and loaded_p["safety"]["config_error_paused"] is True

        # C) 0.005 safe lot format & Terminal set_volume precision
        assert format_lot(0.005) == "0.005" and format_lot(0.01) == "0.01"
        term_dummy = ExnessTerminal(cfg)
        captured: list[tuple[str, float]] = []

        class _FakeInp:
            def input_value(self, timeout: int = 3000) -> str:
                return "0.005"

        term_dummy._find_first_available_input = lambda labels: _FakeInp()  # type: ignore[method-assign]
        term_dummy._fill_and_verify = lambda fld, target, fmt, tol, name, **kw: captured.append((fmt, float(target)))  # type: ignore[method-assign]
        term_dummy.set_volume(0.005)
        assert captured == [(".3f", 0.005)]

        # D) Live broker verification fail-closed on missing metadata & 10s unconfirmed entry screenshot
        engine, term, journal, _, _ = _make_engine(tmp)
        term.is_live_terminal = True  # type: ignore[attr-defined]
        engine.entry_confirm_timeout_s = 0.05
        # Missing metadata in live mode -> fail-closed
        term.positions = [{"raw": "XAU/USD Buy", "numbers": [3620.0]}]
        assert engine._verify_broker_tpsl_attached() is False
        assert engine._verify_broker_sl(3621.0) is False

        # Entry count didn't exceed baseline -> waits cleanly, screenshots error_entry_unconfirmed.png, no trade open
        shots: list[str] = []
        term.positions = []
        term.screenshot = lambda name: shots.append(name)  # type: ignore[method-assign]
        opened = engine.open_trade("buy", reason="no-confirm-test", tp=3630.0, sl=3617.0, known_positions=[])
        assert opened is None and "error_entry_unconfirmed.png" in shots


def test_2026_12_04_usd_migration_and_zero_balance_b6_guard() -> None:
    """2026-12-04 §1.1: One-time % -> $ migration, unset limit pause, and Zero-Balance B6 block + alert."""
    import json
    from risk_gate import RiskGate

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "risk_state_999.json").write_text(json.dumps({"day_start_equity": 466.96}), encoding="utf-8")
        legacy_cfg = _base_config()
        legacy_cfg["risk"].pop("daily_loss_limit_usd", None)
        legacy_cfg["risk"]["daily_loss_limit_pct"] = 3.0

        rg = RiskGate(legacy_cfg, project_root=root, state_file=root / "rs.json")
        assert rg.daily_loss_limit_usd == 14.01
        assert "daily_loss_limit_pct" not in legacy_cfg["risk"]

        # Also verify load_config() one-time YAML migration writes USD & strips daily_loss_limit_pct
        yaml_mig = root / "legacy.yaml"
        raw_txt = (PROJECT_ROOT / "config.yaml").read_text(encoding="utf-8").replace(
            "daily_loss_limit_usd: 14.01", "daily_loss_limit_pct: 3.0"
        )
        yaml_mig.write_text(raw_txt, encoding="utf-8")
        migrated_cfg = load_config(yaml_mig)
        assert migrated_cfg["risk"]["daily_loss_limit_usd"] == 14.01
        assert "daily_loss_limit_pct" not in migrated_cfg["risk"]

        # Unreadable / zero balance MUST NOT silently disarm the dollar daily loss limit (B6)
        snap_zero = rg.update_account(balance=0.0, equity=0.0)
        assert snap_zero["balance_unknown"] is True
        assert "Balance unknown" in snap_zero["summary"]
        v0 = rg.evaluate_entry(0.01, [], balance=0.0, equity=0.0)
        assert not v0.allowed and v0.reason_code == "balance_unknown"

        v_none = rg.evaluate_entry(0.01, [], balance=None, equity=None)
        assert not v_none.allowed and v_none.reason_code == "balance_unknown"

        # Migration without any known equity leaves limit unset and forces entry pause until set
        root2 = Path(tmp) / "no_eq"
        root2.mkdir()
        no_eq_cfg = _base_config()
        no_eq_cfg["risk"].pop("daily_loss_limit_usd", None)
        no_eq_cfg["risk"]["daily_loss_limit_pct"] = 3.0
        rg2 = RiskGate(no_eq_cfg, project_root=root2, state_file=root2 / "rs2.json")
        assert rg2.daily_loss_limit_usd is None
        v_unset = rg2.evaluate_entry(0.01, [], balance=500.0, equity=500.0)
        assert not v_unset.allowed and v_unset.reason_code == "daily_loss_unset"


def test_2026_12_04_save_limits_panel_dialog_round_trip_and_persistence() -> None:
    """2026-12-04 §1.4 & §2: Simplified Risk dialog, Save Limits writes disk, refreshes UI & survives restart."""
    import shutil
    from risk_panel import RiskPanel

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg_file = root / "config.yaml"
        shutil.copy2(PROJECT_ROOT / "config.yaml", cfg_file)
        us_file = root / "user_settings.json"

        ag = agent.Agent(cfg_file, cache_path=root / "candles.jsonl", user_settings_path=us_file, project_root=root)
        ag.voice.stop()
        ag.voice = FakeVoice()  # type: ignore

        panel = RiskPanel(
            ag.config,
            ag.state,
            on_start=lambda: None,
            on_kill=lambda: None,
            on_risk_limits_save=ag.on_risk_limits_save,
            config_path=cfg_file,
        )
        ag.panel = panel
        try:
            panel.open_risk_settings_dialog()
            assert panel._risk_vars is not None
            # Reversed cooldown / post-lock dropdowns MUST be gone
            for removed_var in ("cooldown_minutes", "post_lock_first_trade_lot", "lock_duration", "lock_reset_mode", "post_lock_mode"):
                assert removed_var not in panel._risk_vars

            panel._risk_vars["rr_ratio"].set("4.5")
            panel._risk_vars["daily_loss_limit_usd"].set("25.50")
            panel._risk_vars["equity_drawdown_lock_pct"].set("7.5")
            panel._risk_vars["max_consecutive_losses"].set("5")
            panel._risk_vars["max_open_positions"].set("2")
            panel._risk_vars["max_total_exposure_lots"].set("0.06")
            assert panel._risk_save_fn is not None
            panel._risk_save_fn()

            # Panel status + Risk dialog text refresh immediately
            panel._refresh_status()
            risk_banner = panel.canvas.itemcget(panel._risk_text, "text")
            assert "Lagatar losses: 0/5" in risk_banner and "Ratio: 1:4.5" in risk_banner and "-$25.50" in risk_banner

            # Reopening dialog shows saved values (and preserves count_mode)
            panel.open_risk_settings_dialog()
            assert panel._risk_vars["daily_loss_limit_usd"].get() == "25.5"
            assert panel._risk_vars["max_consecutive_losses"].get() == "5"
            assert ag.config["risk"]["consecutive_losses"]["count_mode"] == "realized_loss_reset_on_win_ignore_be"

            # Fresh Agent restart reads persisted config.yaml + user_settings.json
            ag2 = agent.Agent(cfg_file, cache_path=root / "candles.jsonl", user_settings_path=us_file, project_root=root)
            ag2.voice.stop()
            assert ag2.risk_gate.daily_loss_limit_usd == 25.5
            assert ag2.risk_gate.equity_drawdown_lock_pct == 7.5
            assert ag2.risk_gate.max_consecutive_losses == 5
            assert ag2.risk_gate.max_open_positions == 2
            assert ag2.risk_gate.max_total_exposure_lots == 0.06
            assert ag2.strategy.rr_ratio == 4.5

            # Save error when config missing MUST surface visibly (never silent drop)
            cfg_file.unlink()
            missing_err = False
            try:
                ag.on_risk_limits_save({"daily_loss_limit_usd": 30.0})
            except Exception:
                missing_err = True
            assert missing_err and ag.state.is_alert is True
        finally:
            panel.root.destroy()


def test_2026_12_04_multi_position_manual_sync_and_account_unknown() -> None:
    """2026-12-04 §3: Account UNKNOWN pauses cleanly; adopts ALL manual positions untouched + broker close P/L."""
    from journal import LearningJournal

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = _base_config()
        cfg["trading"]["auto_start"] = False
        cfg_file = root / "config.yaml"
        import shutil
        shutil.copy2(PROJECT_ROOT / "config.yaml", cfg_file)

        ag = agent.Agent(cfg_file, cache_path=root / "c.jsonl", user_settings_path=root / "us.json", project_root=root)
        ag.voice.stop()
        ag.voice = FakeVoice()  # type: ignore

        fake_term = FakeTerminal()
        fake_term.is_live_terminal = True  # type: ignore[attr-defined]
        fake_term.account_id = None  # type: ignore[attr-defined]
        fake_term.get_account_id = lambda: fake_term.account_id  # type: ignore[attr-defined]
        fake_term.get_equity = lambda: fake_term.equity  # type: ignore[attr-defined]
        fake_term.balance = 500.0
        fake_term.equity = 500.0  # type: ignore[attr-defined]
        fake_term.closed_rows = []  # type: ignore[attr-defined]
        fake_term.get_closed_positions = lambda limit=20: list(fake_term.closed_rows)  # type: ignore[attr-defined]

        ag.terminal = fake_term  # type: ignore[assignment]
        ag.engine.terminal = fake_term

        # 1) Unreadable account ID -> UNKNOWN (never "default"), pauses entries & shows alert
        acc = ag.sync_account(force=True)
        assert acc == "UNKNOWN"
        assert "UNKNOWN" in ag.state.status and ag.state.is_alert is True

        # Switch to verified account and isolate learning journal
        fake_term.account_id = "227325635"  # type: ignore[attr-defined]
        lj = LearningJournal(root, account_id="227325635")
        ag.learning_journal = lj
        ag.engine.learning_journal = lj

        # 2) Two manual Exness positions open -> adopt BOTH untouched (no TP/SL mod, no close), list in open_trades
        fake_term.positions = [
            {"id": "M1", "raw": "XAU/USD Buy 0.01 3,620.00", "side": "buy", "volume": 0.01, "numbers": [0.01, 3620.00], "tp_price": 3635.0, "sl_price": 3615.0, "has_tp": True, "has_sl": True, "pnl": 2.5},
            {"id": "M2", "raw": "XAU/USD Sell 0.02 3,630.00", "side": "sell", "volume": 0.02, "numbers": [0.02, 3630.00], "tp_price": 3610.0, "sl_price": 3635.0, "has_tp": True, "has_sl": True, "pnl": -1.0},
        ]
        summary = ag.engine.sync_live_positions(fake_term.positions, live_price=3625.0)
        assert summary["open_positions_count"] == 2
        assert abs(summary["open_exposure_lots"] - 0.03) < 1e-6
        assert abs(summary["floating_pnl"] - 1.5) < 1e-6
        assert len(ag.engine.manual_trades) == 2
        assert len(ag.state.open_trades) == 2
        assert "[M1]" in ag.state.trade_info and "[M2]" in ag.state.trade_info
        assert len(fake_term.modified_sls) == 0 and fake_term.closed_calls == 0

        # 3) Close first manual trade on broker with verified -$4.20 P/L -> recorded without guessing from mid price
        fake_term.closed_rows = [
            {"id": "M1", "side": "buy", "volume": 0.01, "numbers": [0.01, 3620.00], "entry_price": 3620.0, "close_price": 3615.80, "realized_pnl": -4.20}
        ]
        fake_term.positions = [fake_term.positions[1]]
        summary2 = ag.engine.sync_live_positions(fake_term.positions, live_price=3615.80)
        assert summary2["open_positions_count"] == 1
        assert "Manual SELL" in ag.state.trade_info
        assert ag.risk_gate.daily_realized_pnl == -4.20
        assert ag.risk_gate.consecutive_losses == 1


def test_2026_12_04_advisor_voice_speaks_with_mic_off_and_surfaces_tts_errors() -> None:
    """2026-12-04 §4: Advisor speaks with Mic OFF; Advisor Voice switch controls advisor; Edge TTS errors alert panel+journal."""
    import numpy as np
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    cfg["advisor"]["advise_interval_seconds"] = 0.01
    state = AgentState(cfg)
    state.set_running(True)
    assert state.mic_on is False and state.voice_on is True and state.advisor_voice_on is True

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        j = Journal(root / "j.jsonl")
        spoken_texts: list[str] = []
        snap_data: dict[str, Any] = {
            "open_trade": {"side": "buy", "entry": 3620.0, "tp": 3635.0, "sl": 3617.0},
            "live_price": 3629.5,
            "market_bias": "bullish",
            "support_levels": [3618.0],
            "resistance_levels": [3632.0],
        }
        eng = LiveVoiceEngine(
            cfg,
            state,
            state_provider=lambda: snap_data,
            project_root=root,
            enable_audio_io=False,
            user_settings_path=root / "us.json",
            journal=j,
        )
        try:
            eng.tts._initialized = True
            eng.tts._fetch_edge_pcm = lambda txt, *_a, **_kw: (spoken_texts.append(txt) or (np.zeros(600, dtype=np.float32), 24000))  # type: ignore[method-assign]
            eng.tts._play_pcm = lambda *_a, **_kw: True  # type: ignore[method-assign]

            # 1) Mic is OFF -> Advisor speaks proactively through Edge Asad
            advice = eng.advisor.maybe_proactive_advice(snap_data)
            assert advice is not None
            eng.say(advice.message, kind="advisor")
            deadline = time.monotonic() + 2.5
            while not spoken_texts and time.monotonic() < deadline:
                time.sleep(0.02)
            assert len(spoken_texts) >= 1, "Advisor must speak when Voice & Advisor Voice ON even with Mic OFF"

            # 2) Turning Advisor Voice OFF stops advisor audio without affecting chat replies
            eng.set_advisor_voice_enabled(False)
            assert eng.can_speak_advisor() is False and eng.can_speak_audio() is True
            before_n = len(spoken_texts)
            eng.say("Ye proactive advisor audio nahi bolni chahiye.", kind="advisor")
            time.sleep(0.12)
            assert len(spoken_texts) == before_n

            # 3) Edge TTS failure surfaces panel alert + chat message + journal record
            eng.set_advisor_voice_enabled(True)
            eng.tts.tts_retry = 0
            eng.tts_retry = 0

            def _fail_edge(*_a, **_kw):
                raise RuntimeError("Edge WebSocket 503 failed")

            eng.tts._fetch_edge_pcm = _fail_edge  # type: ignore[method-assign]
            eng.say("Edge failure test alert message.", kind="advisor")
            deadline = time.monotonic() + 2.5
            while not state.is_alert and time.monotonic() < deadline:
                time.sleep(0.03)
            assert state.is_alert is True and "Edge TTS" in state.status
            hist = eng.get_chat_history()
            assert any(m.get("source") == "voice_error" for m in hist)
            assert "voice_tts_error" in j.path.read_text(encoding="utf-8")
        finally:
            eng.stop()


def test_2026_12_04_fast_chat_voice_sync_locks_text_to_audio_start_and_recovers() -> None:
    """Fast Sync: Agent/Advisor chat text waits for first speaker PCM block (~0ms skew) & falls back safely on error."""
    import types
    import numpy as np
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    cfg["voice"]["call_enabled"] = False
    cfg["voice"]["narration_enabled"] = False
    cfg["voice_optimization"]["chat_voice_sync"] = True
    cfg["voice_optimization"]["chat_voice_sync_timeout_seconds"] = 2.0
    state = AgentState(cfg)
    state.set_running(True)

    events: list[tuple[str, float, str]] = []
    ev_lock = threading.Lock()
    audio_done = threading.Event()

    class _SyncStream:
        def __init__(self) -> None:
            self._wrote_first = False

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def write(self, _blk):
            if not self._wrote_first:
                self._wrote_first = True
                with ev_lock:
                    events.append(("audio", time.perf_counter(), "pcm"))
                audio_done.set()

        def abort(self, **_kw):
            pass

        def stop(self, **_kw):
            pass

        def close(self, **_kw):
            pass

    fake_sd = types.ModuleType("sounddevice")
    fake_sd.OutputStream = lambda **_kw: _SyncStream()  # type: ignore[attr-defined]

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        eng = LiveVoiceEngine(
            cfg,
            state,
            project_root=root,
            enable_audio_io=True,
            user_settings_path=root / "us.json",
            on_chat_message=lambda msg: (
                ev_lock.acquire(),
                events.append(("chat", time.perf_counter(), str(msg.get("text", "")))),
                ev_lock.release(),
            )
            if msg.get("role") == "agent" and msg.get("source") != "voice_error"
            else None,
        )
        try:
            eng.tts._initialized = True
            eng.tts.warmup_connection = lambda: None  # type: ignore[method-assign]

            # 1) Simulate 180ms Edge download delay during streaming -> text MUST NOT arrive before audio starts!
            def _mock_stream_once(prepared_txt, _voice, *, on_audio_start=None, **_kw):
                time.sleep(0.18)
                with fake_sd.OutputStream() as st:
                    if on_audio_start is not None:
                        on_audio_start()
                    st.write(np.zeros((256, 1), dtype=np.float32))
                return {"status": "SPOKEN", "buffer_ms": 40.0, "first_audio_ms": 180.0, "error": ""}

            eng.tts._stream_edge_live_once = _mock_stream_once  # type: ignore[method-assign]

            with patch.dict(sys.modules, {"sounddevice": fake_sd}):
                eng.say("Advisor signal ready at 3630.", kind="advisor")
                # Immediately & at 60ms, chat text MUST still be waiting for audio start (no 1-10s lead gap!)
                time.sleep(0.06)
                assert len(eng.get_chat_history()) == 0, "Text leaked to chat before Asad audio started!"
                assert audio_done.wait(timeout=2.5)
                time.sleep(0.05)

            chat_evs = [e for e in events if e[0] == "chat"]
            audio_evs = [e for e in events if e[0] == "audio"]
            assert len(chat_evs) == 1 and len(audio_evs) == 1
            skew_s = abs(chat_evs[0][1] - audio_evs[0][1])
            assert skew_s < 0.06, f"Chat vs audio skew too large: {skew_s:.3f}s"

            # 2) If Edge TTS fails completely, held text still releases cleanly alongside TTS alert
            eng.tts.tts_retry = 0
            eng.tts_retry = 0

            def _offline_stream(*_a, **_kw):
                raise TimeoutError("Edge TTS first-audio timeout (>3.2s)")

            eng.tts._stream_edge_live_once = _offline_stream  # type: ignore[method-assign]
            eng.say("Fallback message if offline.", kind="advisor")
            deadline = time.monotonic() + 2.0
            while not any("Fallback message" in m.get("text", "") for m in eng.get_chat_history()) and time.monotonic() < deadline:
                time.sleep(0.02)
            assert any("Fallback message" in m.get("text", "") for m in eng.get_chat_history())
        finally:
            eng.stop()


def test_2026_12_04_streaming_edge_fast_timeout_and_retry_benchmark() -> None:
    """Validates tight first-audio timeouts, fast 250ms retry, and early first-clause buffer split."""
    from live_voice import BilingualTTS, StreamingSentenceBuffer

    cfg = _base_config()
    vo = cfg["voice_optimization"]
    assert vo["first_audio_timeout_seconds"] == 9.0
    assert vo["hedge_delay_seconds"] == 4.5
    assert vo["fast_retry_delay_seconds"] == 0.25
    assert vo["stream_playback"] is True
    assert vo["chat_voice_sync"] is True
    assert vo["chat_voice_sync_timeout_seconds"] == 12.0
    assert vo["first_chunk_max_words"] == 8

    with tempfile.TemporaryDirectory() as tmp:
        tts = BilingualTTS(cfg, project_root=Path(tmp), user_settings_path=Path(tmp) / "us.json")
        try:
            tts._initialized = True
            assert tts.first_audio_timeout_seconds == 9.0
            assert tts.hedge_delay_seconds == 4.5
            assert tts._retry_wait_seconds() == 0.25

            # First attempt times out fast, retry #1 succeeds strictly via ur-PK-AsadNeural and fires on_audio_start
            tries = {"n": 0}
            started = {"flag": False}

            def _flaky_stream(prepared, voice_name, *, on_audio_start=None, first_audio_timeout_s=9.0, **_kw):
                assert voice_name == "ur-PK-AsadNeural"
                tries["n"] += 1
                if tries["n"] == 1:
                    assert first_audio_timeout_s <= 9.5
                    raise TimeoutError("Edge stalled attempt 0")
                if on_audio_start is not None:
                    started["flag"] = True
                    on_audio_start()
                return {"status": "SPOKEN", "buffer_ms": 180.0, "first_audio_ms": 120.0, "error": ""}

            tts._stream_edge_live_once = _flaky_stream  # type: ignore[method-assign]
            hook_hit = {"n": 0}
            t0 = time.perf_counter()
            res = tts.speak_streaming(
                "Gold abhi support par hai.",
                retry_limit=2,
                on_audio_start=lambda: hook_hit.__setitem__("n", hook_hit["n"] + 1),
            )
            elapsed = time.perf_counter() - t0
            assert res["status"] == "RETRY_SPOKEN" and res["retries"] == 1
            assert started["flag"] is True and hook_hit["n"] == 1
            assert elapsed < 1.0, f"Retry wait too slow: {elapsed:.2f}s"

            # First clause in StreamingSentenceBuffer breaks earlier at comma / <= 8 words without splitting decimals
            sbuf = StreamingSentenceBuffer(chunk_max_words=15, first_chunk_max_words=8)
            out1 = sbuf.push("Gold 3639.50 par support le raha hai, ")
            assert out1 == ["Gold 3639.50 par support le raha hai,"]
        finally:
            tts.close()


def test_2026_12_04_edge_asad_crash_prevention_and_urdu_prep() -> None:
    """Verifies Urdu script mapping, short ID formatting, NoAudioReceived retry repair, and isolated connectors."""
    import inspect
    from live_voice import BilingualTTS, _ROMAN_TO_URDU_MAP, _ROMAN_URDU_MARKERS

    cfg = _base_config()
    with tempfile.TemporaryDirectory() as tmp:
        tts = BilingualTTS(cfg, project_root=Path(tmp), user_settings_path=Path(tmp) / "us.json")
        try:
            tts._initialized = True
            prep = lambda txt: tts.pronouncer.prepare_single_voice_text(
                txt, roman_map=_ROMAN_TO_URDU_MAP, roman_markers=_ROMAN_URDU_MARKERS
            )
            assert prep("Walaikum assalam!") == "وعلیکم السلام۔"
            assert prep("ibe kon si trade chal rahi hy") == "ابھی کون سی trade چل رہی ہے"
            acc_prep = prep("Account #17000155766 active hai.")
            assert acc_prep == "Account نمبر پانچ سات چھ چھ active ہے."
            assert "کروڑ" not in acc_prep
            assert prep("Alert!") == "خبردار، توجہ فرمائیں۔"
            assert prep("Hy!") == "ہے۔"
            assert tts._clean_for_edge(prep("Hy!"), repair_level=1) == "جی، ہے۔"
            assert tts._clean_for_edge("Check!", repair_level=1) == "جی، Check۔"

            fetch_src = inspect.getsource(tts._fetch_edge_pcm)
            stream_src = inspect.getsource(tts._stream_edge_live_once)
            assert "force_close=True" in fetch_src and "_async_get_connector" not in fetch_src
            assert "force_close=True" in stream_src and "_async_get_connector" not in stream_src

            # Retry auto-repairs unmapped ASCII cue with Urdu anchor when attempt 0 hits Edge NoAudioReceived
            seen_texts: list[str] = []

            def _repairing_stream(prepared, voice_name, **_kw):
                assert voice_name == "ur-PK-AsadNeural"
                seen_texts.append(prepared)
                if len(seen_texts) == 1:
                    raise RuntimeError("NoAudioReceived: No audio was received. Please verify that your parameters are correct.")
                return {"status": "SPOKEN", "buffer_ms": 140.0, "first_audio_ms": 90.0, "error": ""}

            tts._stream_edge_live_once = _repairing_stream  # type: ignore[method-assign]
            res = tts.speak_streaming("Check!", retry_limit=2)
            assert res["status"] == "RETRY_SPOKEN" and res["retries"] == 1
            assert seen_texts == ["Check۔", "جی، Check۔"]

            # Deferred multi-chunk _PendingChatSync: child timer stays held until parent releases
            from live_voice import _PendingChatSync
            emitted: list[str] = []
            s1 = _PendingChatSync(lambda: emitted.append("chunk1"), timeout_s=0.15)
            s2 = _PendingChatSync(lambda: emitted.append("chunk2"), timeout_s=0.12, prev_sync=s1)
            time.sleep(0.08)
            assert emitted == [], f"Emitted prematurely before parent release: {emitted}"
            s1.release()
            assert emitted == ["chunk1"]
            time.sleep(0.2)
            assert emitted == ["chunk1", "chunk2"]
        finally:
            tts.close()


def test_2026_12_04_cross_thread_command_applies_and_never_lies() -> None:
    """Commands from chat/voice dispatch onto Playwright worker thread, execute direct/confirmed changes, and never lie on failure."""
    from advisor import TradingAdvisor, is_user_confirmation
    from live_voice import LiveVoiceEngine
    from terminal import ExnessTerminal, TerminalError

    # 1) Parser checks: Urdu/English confirmations & direct commands vs read-only questions
    assert is_user_confirmation("kar do") is True
    assert is_user_confirmation("کر دو") is True
    assert is_user_confirmation("nahi mat karo") is False
    assert TradingAdvisor.parse_direct_trade_command("ایسن کو ٹرین کر دو") == ("trail_sl", None)
    assert TradingAdvisor.parse_direct_trade_command("SL 3752.50 par kar do") == ("modify_sl", 3752.50)
    assert TradingAdvisor.parse_direct_trade_command("TP ۳۷۴۱ set karo") == ("modify_tp", 3741.00)
    assert TradingAdvisor.parse_direct_trade_command("trade close kar do") == ("close", None)
    assert TradingAdvisor.parse_direct_trade_command("call band karo") is None
    assert TradingAdvisor.parse_direct_trade_command("SL kya hai?") is None

    # 2) Agent Playwright owner-thread marshaling & fail-closed broker verification
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = _base_config()
        cfg["trading"]["auto_start"] = False
        cfg["voice"]["call_enabled"] = False
        cfg["voice"]["narration_enabled"] = False
        a = agent.Agent(cache_path=root / "c.jsonl", project_root=root, user_settings_path=root / "us.json")
        try:
            # Verify ExnessTerminal refuses unsynchronized cross-thread call when no dispatcher exists
            term_bare = ExnessTerminal(cfg)
            term_bare._owner_thread_id = threading.get_ident() + 999999
            try:
                term_bare.modify_position_sl(3753.0)
                raise AssertionError("Expected TerminalError for unmarshaled cross-thread call")
            except TerminalError:
                pass

            # Start fake worker loop thread owning terminal calls
            stop_worker = threading.Event()
            worker_tids: list[int] = []
            seen_call_tids: list[int] = []

            class _LiveBrokerMock:
                is_live_terminal = True

                def __init__(self) -> None:
                    self.positions = [{"raw": "XAUUSD Sell 0.01", "side": "sell", "open_price": 3754.71, "tp_price": 3739.55, "sl_price": 3759.55, "has_tp": True, "has_sl": True}]
                    self.ignore_update = True
                    self.closed = 0

                def get_open_positions(self) -> list[dict]:
                    seen_call_tids.append(threading.get_ident())
                    return [dict(p) for p in self.positions]

                def modify_position_sl(self, new_sl: float) -> None:
                    seen_call_tids.append(threading.get_ident())
                    if not self.ignore_update:
                        self.positions[0]["sl_price"] = round(float(new_sl), 2)

                def modify_position_tp(self, new_tp: float) -> None:
                    seen_call_tids.append(threading.get_ident())
                    if not self.ignore_update:
                        self.positions[0]["tp_price"] = round(float(new_tp), 2)

                def close_first_position(self) -> bool:
                    seen_call_tids.append(threading.get_ident())
                    self.closed += 1
                    self.positions.clear()
                    return True

            broker = _LiveBrokerMock()
            a.terminal = broker  # type: ignore[assignment]
            a.engine.terminal = broker

            def _worker_sim() -> None:
                worker_tids.append(threading.get_ident())
                a.state.set_running(True)
                while not stop_worker.is_set():
                    a._sleep_poll(0.3)

            wt = threading.Thread(target=_worker_sim, daemon=True)
            a._worker_thread = wt
            wt.start()
            while not worker_tids:
                time.sleep(0.01)
            owner_tid = worker_tids[0]

            # Wrap broker modify through ExnessTerminal owner-thread dispatcher
            orig_mod_sl = broker.modify_position_sl
            broker.modify_position_sl = lambda sl: a.run_on_terminal_thread(lambda: orig_mod_sl(sl))  # type: ignore[method-assign]
            orig_mod_tp = broker.modify_position_tp
            broker.modify_position_tp = lambda tp: a.run_on_terminal_thread(lambda: orig_mod_tp(tp))  # type: ignore[method-assign]

            trade = Trade("sell", 3754.71, 3739.55, 3759.55, 0.01, "2026-12-04T21:28:37", status="open")
            a.engine.active_trade = trade

            # Case A: Broker refuses update -> apply_confirmed_sl_change MUST return False, keep SL 3759.55, and advisor MUST NOT lie
            assert a.engine.apply_confirmed_sl_change(trade, 3753.32, user_confirmed=True) is False
            assert trade.sl == 3759.55
            adv = TradingAdvisor(cfg)
            item = adv.analyze_open_trade(
                {"live_price": 3750.40, "open_trade": {"side": "sell", "entry": 3754.71, "tp": 3739.55, "sl": 3759.55, "trailing_on": False}}
            )
            assert item is not None and item.action == "modify_sl"
            adv.pending_advice = item
            honest_err = adv.execute_confirmed_advice("kar do", a.engine, live_price=3750.40)
            assert honest_err is not None and "confirm nahi ho saka" in honest_err and "kar diya hai" not in honest_err

            # Case B: Broker accepts update across threads -> executes strictly on worker_tid and confirms
            broker.ignore_update = False
            adv.pending_advice = adv.analyze_open_trade(
                {"live_price": 3750.40, "open_trade": {"side": "sell", "entry": 3754.71, "tp": 3739.55, "sl": 3759.55, "trailing_on": False}}
            )
            seen_call_tids.clear()
            ok_reply = adv.execute_confirmed_advice("kar do", a.engine, live_price=3750.40)
            assert ok_reply is not None and "trail kar diya hai" in ok_reply
            assert broker.positions[0]["sl_price"] == trade.sl
            assert abs(trade.sl - 3753.20) <= 0.1 and owner_tid in seen_call_tids

            # Case C: Direct Urdu/English command without pending_advice updates live position via LiveVoiceEngine
            eng = LiveVoiceEngine(
                cfg,
                a.state,
                state_provider=lambda: {"live_price": 3750.00, "open_trade": {"side": "sell", "entry": 3754.71, "tp": 3739.55, "sl": trade.sl}},
                trade_engine=a.engine,
                project_root=root,
                enable_audio_io=False,
                user_settings_path=root / "us.json",
            )
            try:
                eng.handle_user_transcript("TP 3741.50 kar do", source="chat")
                assert broker.positions[0]["tp_price"] == 3741.50 and trade.tp == 3741.50
                assert any("3741.50" in m.get("text", "") for m in eng.get_chat_history() if m.get("role") == "agent")
            finally:
                eng.stop()
        finally:
            stop_worker.set()
            a.state.request_stop()
            a.voice.stop()


def test_2026_12_04_full_answer_once_in_chat_before_choppy_append() -> None:
    """Multi-sentence LLM reply appears once as a complete answer in Live Chat (zero choppy append typing) synced with voice."""
    import types
    import numpy as np
    from live_voice import LiveVoiceEngine

    cfg = _base_config()
    cfg["voice"]["call_enabled"] = False
    cfg["voice"]["narration_enabled"] = False
    cfg["voice_optimization"]["chat_voice_sync"] = True
    cfg["voice_optimization"]["chat_voice_sync_timeout_seconds"] = 3.0
    state = AgentState(cfg)
    state.set_running(True)

    emitted_entries: list[dict] = []
    audio_starts: list[float] = []
    audio_done = threading.Event()

    class _MockStream:
        def __init__(self) -> None:
            self._wrote = False

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def write(self, _blk):
            if not self._wrote:
                self._wrote = True
                audio_starts.append(time.perf_counter())
            audio_done.set()

        def abort(self, **_kw):
            pass

        def stop(self, **_kw):
            pass

        def close(self, **_kw):
            pass

    fake_sd = types.ModuleType("sounddevice")
    fake_sd.OutputStream = lambda **_kw: _MockStream()  # type: ignore[attr-defined]

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        eng = LiveVoiceEngine(
            cfg,
            state,
            state_provider=lambda: {"live_price": 3750.0},
            project_root=root,
            enable_audio_io=True,
            user_settings_path=root / "us.json",
            on_chat_message=lambda msg: emitted_entries.append((time.perf_counter(), dict(msg))),  # type: ignore[arg-type]
        )
        try:
            eng.tts._initialized = True
            eng.tts.warmup_connection = lambda: None  # type: ignore[method-assign]
            spoken_chunks: list[str] = []

            def _mock_stream(prepared_txt, _voice, *, on_audio_start=None, **_kw):
                time.sleep(0.05)
                with fake_sd.OutputStream() as st:
                    if on_audio_start is not None:
                        on_audio_start()
                    st.write(np.zeros((256, 1), dtype=np.float32))
                spoken_chunks.append(prepared_txt)
                return {"status": "SPOKEN", "buffer_ms": 40.0, "first_audio_ms": 50.0, "error": ""}

            eng.tts._stream_edge_live_once = _mock_stream  # type: ignore[method-assign]

            def _mock_prefetch_pcm(prepared_txt, _voice, **_kw):
                time.sleep(0.03)
                spoken_chunks.append(prepared_txt)
                return np.zeros(256, dtype=np.float32), 24000

            eng.tts._fetch_edge_pcm = _mock_prefetch_pcm  # type: ignore[method-assign]

            def _four_sentences(**_kw):
                yield "Pehla jumla hai."
                yield "Doosra jumla hai."
                yield "Teesra jumla hai."
                yield "Chautha jumla hai."

            eng.llm.stream_reply = _four_sentences  # type: ignore[method-assign]

            with patch.dict(sys.modules, {"sounddevice": fake_sd}):
                eng.handle_user_transcript("Gold ka haal batao?", source="chat")
                deadline = time.monotonic() + 4.0
                while len(spoken_chunks) < 4 and time.monotonic() < deadline:
                    time.sleep(0.03)

            agent_msgs = [m for _, m in emitted_entries if m.get("role") == "agent"]
            agent_times = [t for t, m in emitted_entries if m.get("role") == "agent"]
            assert len(agent_msgs) == 1, f"Expected single complete reply, got choppy updates: {agent_msgs}"
            assert agent_msgs[0].get("append") is False
            assert agent_msgs[0]["text"] == "Pehla jumla hai. Doosra jumla hai. Teesra jumla hai. Chautha jumla hai."
            assert len(spoken_chunks) == 4 and len(audio_starts) >= 1
            assert abs(agent_times[0] - audio_starts[0]) < 0.1
        finally:
            eng.stop()


def test_self_audit_ai_timeout_offline_blocking_and_recovery() -> None:
    """Self-Audit AI monitor: unverified warning, timeout/offline blocking, telemetry, and recovery."""
    from ai_advisor import AIAdvisor
    from self_audit import SelfAuditEngine

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = _base_config()
        cfg["ai"]["enabled"] = True
        cfg["ai"]["api_key"] = "test-ai-key"
        cfg["self_audit"]["ai_failure_warn_count"] = 1
        cfg["self_audit"]["ai_failure_critical_count"] = 2
        j = Journal(root / "audit_ai.jsonl")
        state = AgentState(cfg)
        ai = AIAdvisor(cfg, project_root=root)
        alerts: list[tuple[str, str, str]] = []
        eng = SelfAuditEngine(
            cfg,
            project_root=root,
            state=state,
            ai_advisor=ai,
            journal=j,
            internet_probe_fn=lambda: True,
            on_alert=lambda mod, st, msg: alerts.append((mod, st, msg)),
        )

        # 1) Unverified startup connectivity must NEVER be marked HEALTHY
        snap0 = eng.run_once(probe_ai=False, persist_report=False)
        ai_card0 = snap0["cards"]["ai"]
        assert ai_card0["status"] == "WARNING", f"Expected WARNING before AI verify, got {ai_card0}"
        assert "not been verified" in " ".join(ai_card0["warnings"]).lower()

        # 2) Repeated timeouts escalate to CRITICAL/OFFLINE and block new AI-dependent entries
        ai._record_telemetry(
            slot="primary",
            ok=False,
            latency_ms=6100.0,
            err_kind="TIMEOUT",
            err_msg="Primary API timed out after 5s",
        )
        ai._record_telemetry(
            slot="primary",
            ok=False,
            latency_ms=6200.0,
            err_kind="TIMEOUT",
            err_msg="Primary API timed out twice",
        )
        snap1 = eng.run_once(probe_ai=False, persist_report=False)
        ai_card1 = snap1["cards"]["ai"]
        assert ai_card1["status"] in ("CRITICAL", "OFFLINE"), ai_card1
        assert ai_card1["diagnostics"]["timeout_errors"] >= 2
        blocked, blk_reason = eng.should_block_ai_entries()
        assert blocked is True and blk_reason
        assert any(mod == "ai" and st in ("CRITICAL", "OFFLINE") for mod, st, _ in alerts)

        # 3) Recovery across healthy calls clears block, drops fail rate below threshold, and logs recovery alert
        for _ in range(5):
            ai._record_telemetry(
                slot="primary",
                ok=True,
                latency_ms=220.0,
            )
        snap2 = eng.run_once(probe_ai=False, persist_report=False)
        ai_card2 = snap2["cards"]["ai"]
        assert ai_card2["status"] == "HEALTHY", ai_card2
        assert ai_card2["diagnostics"]["block_ai_entries"] is False
        assert eng.should_block_ai_entries()[0] is False
        assert any(e.get("event") == "ai_recovered" for e in ai_card2["history"])
        assert any(mod == "ai" and st == "HEALTHY" and "RECOVERED" in msg for mod, st, msg in alerts)


def test_self_audit_system_browser_internet_cpu_ram_and_recovery() -> None:
    """Self-Audit System monitor: CPU/RAM thresholds, browser disconnect, internet outage, recovery, no forced restart."""
    from self_audit import SelfAuditEngine

    class _FakeTerminal:
        is_live_terminal = True
        last_browser_connected: bool | None = True
        last_browser_error: str | None = None
        browser_disconnect_count: int = 0
        last_positions_readable: bool = True
        last_page_change: str = ""
        start_calls: int = 0
        close_calls: int = 0

        def start(self) -> None:
            self.start_calls += 1

        def close(self) -> None:
            self.close_calls += 1

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = _base_config()
        state = AgentState(cfg)
        state.set_running(True)
        term = _FakeTerminal()
        net_state = {"ok": True}
        alerts: list[tuple[str, str, str]] = []
        eng = SelfAuditEngine(
            cfg,
            project_root=root,
            state=state,
            terminal=term,
            internet_probe_fn=lambda: net_state["ok"],
            context_provider=lambda: {"agent_running": True, "worker_alive": True, "open_positions": []},
            on_alert=lambda mod, st, msg: alerts.append((mod, st, msg)),
        )

        # Healthy baseline under normal CPU/RAM/disk
        with patch.object(eng.system_monitor._os, "read_cpu_pct", return_value=24.0), patch.object(
            eng.system_monitor._os, "read_ram", return_value=(42.0, 8192.0, 16384.0)
        ), patch.object(eng.system_monitor._os, "read_disk_free_gb", return_value=(50.0, 35.0)):
            s0 = eng.run_once(force_internet_probe=True, persist_report=False)
            assert s0["cards"]["system"]["status"] == "HEALTHY", s0["cards"]["system"]

        # High CPU + RAM warnings
        with patch.object(eng.system_monitor._os, "read_cpu_pct", return_value=89.0), patch.object(
            eng.system_monitor._os, "read_ram", return_value=(91.0, 1200.0, 16384.0)
        ), patch.object(eng.system_monitor._os, "read_disk_free_gb", return_value=(50.0, 35.0)):
            s_warn = eng.run_once(persist_report=False)
            assert s_warn["cards"]["system"]["status"] == "WARNING", s_warn["cards"]["system"]
            warns_txt = " ".join(s_warn["cards"]["system"]["warnings"]).lower()
            assert "cpu" in warns_txt and "ram" in warns_txt

        # Internet failure + browser disconnect -> CRITICAL, zero auto-restart attempts
        net_state["ok"] = False
        term.last_browser_connected = False
        term.last_browser_error = "Target page closed"
        term.browser_disconnect_count = 1
        with patch.object(eng.system_monitor._os, "read_cpu_pct", return_value=20.0), patch.object(
            eng.system_monitor._os, "read_ram", return_value=(40.0, 8192.0, 16384.0)
        ), patch.object(eng.system_monitor._os, "read_disk_free_gb", return_value=(50.0, 35.0)):
            s_crit = eng.run_once(force_internet_probe=True, persist_report=False)
            assert s_crit["cards"]["system"]["status"] == "CRITICAL", s_crit["cards"]["system"]
            assert term.start_calls == 0 and term.close_calls == 0

        # Recovery after reconnection
        net_state["ok"] = True
        term.last_browser_connected = True
        term.last_browser_error = None
        with patch.object(eng.system_monitor._os, "read_cpu_pct", return_value=18.0), patch.object(
            eng.system_monitor._os, "read_ram", return_value=(39.0, 8192.0, 16384.0)
        ), patch.object(eng.system_monitor._os, "read_disk_free_gb", return_value=(50.0, 35.0)):
            s_rec = eng.run_once(force_internet_probe=True, persist_report=False)
            sys_rec = s_rec["cards"]["system"]
            assert sys_rec["status"] == "HEALTHY", sys_rec
            ev_names = {e.get("event") for e in sys_rec["history"]}
            assert "internet_recovered" in ev_names and "browser_recovered" in ev_names
            assert any(mod == "system" and st == "HEALTHY" and "RECOVERED" in msg for mod, st, msg in alerts)


def test_self_audit_trade_missing_tpsl_duplicate_mismatch_and_manual_preservation() -> None:
    """Self-Audit Trade monitor: missing TP/SL, duplicate orders, journal mismatch, recovery, manual read-only."""
    from journal import LearningJournal
    from self_audit import SelfAuditEngine

    class _FakeTerminal:
        is_live_terminal = True
        last_browser_connected = True
        last_positions_readable = True
        last_positions_error = None
        close_calls = 0

        def close_position(self, *_a, **_kw) -> None:
            self.close_calls += 1

    class _FakeEngine:
        active_trade = None
        manual_trades: list[dict[str, Any]] = []
        _tele = {
            "exec_failures_count": 0,
            "last_exec_error": "",
            "duplicate_attempts": 0,
            "tp_sl_missing_count": 0,
            "last_slippage": None,
            "broker_unverified_halt": False,
        }

        def trade_telemetry_snapshot(self) -> dict[str, Any]:
            return dict(self._tele)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = _base_config()
        cfg["risk"]["max_open_positions"] = 1
        lj = LearningJournal(root / "learning.json")
        term = _FakeTerminal()
        eng_mock = _FakeEngine()
        ctx_positions: list[dict[str, Any]] = [
            {"id": "M1", "side": "buy", "volume": 0.01, "has_tp": False, "has_sl": True},
        ]
        eng_mock.manual_trades = [{"id": "M1", "side": "buy"}]
        sa = SelfAuditEngine(
            cfg,
            project_root=root,
            terminal=term,
            trade_engine=eng_mock,
            learning_journal=lj,
            internet_probe_fn=lambda: True,
            context_provider=lambda: {"open_positions": ctx_positions, "spread": 0.20, "agent_running": True},
        )

        # 1) Missing TP/SL + manual position never modified/closed
        s_miss = sa.run_once(persist_report=False)
        tc = s_miss["cards"]["trade"]
        assert tc["status"] == "CRITICAL", tc
        assert tc["diagnostics"]["missing_tp_sl_count"] >= 1
        assert term.close_calls == 0

        # 2) Duplicate live orders + blocked duplicate attempt
        eng_mock._tele["duplicate_attempts"] = 1
        ctx_positions[:] = [
            {"id": "A1", "side": "buy", "volume": 0.01, "has_tp": True, "has_sl": True},
            {"id": "A2", "side": "buy", "volume": 0.01, "has_tp": True, "has_sl": True},
        ]
        s_dup = sa.run_once(persist_report=False)
        t_dup = s_dup["cards"]["trade"]
        assert t_dup["status"] == "CRITICAL", t_dup
        assert t_dup["diagnostics"]["duplicate_live_orders"] is True
        assert t_dup["diagnostics"]["duplicate_attempts_blocked"] == 1

        # 3) Local-vs-broker discrepancy followed by recovery
        ctx_positions[:] = []
        eng_mock.active_trade = Trade(
            side="buy",
            entry=3650.0,
            tp=3665.0,
            sl=3645.0,
            volume=0.01,
            opened_at="12:00:00",
        )
        s_mis = sa.run_once(persist_report=False)
        assert s_mis["cards"]["trade"]["status"] == "CRITICAL"
        assert s_mis["cards"]["trade"]["diagnostics"]["unreconciled_open"] is True

        # Clean reconciled recovery
        eng_mock.active_trade = None
        eng_mock.manual_trades = []
        eng_mock._tele["duplicate_attempts"] = 0
        s_ok = sa.run_once(persist_report=False)
        assert s_ok["cards"]["trade"]["status"] == "HEALTHY", s_ok["cards"]["trade"]
        assert any(e.get("event") in ("trade_reconciliation_recovered", "trade_health_recovered") for e in s_ok["cards"]["trade"]["history"])
        assert term.close_calls == 0


def test_self_audit_risk_corruption_save_fail_account_switch_and_veto() -> None:
    """Self-Audit Risk monitor: corrupt JSON file, save failure blocking entries, account switch, UNKNOWN block."""
    from risk_gate import RiskGate
    from self_audit import SelfAuditEngine

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = _base_config()
        cfg["risk"]["daily_loss_limit_usd"] = 50.0

        # 1) Corrupt risk state file
        bad_state = root / "risk_state_ACC1.json"
        bad_state.write_text("{corrupt_json", encoding="utf-8")
        gate_bad = RiskGate(cfg, project_root=root, state_file=bad_state)
        gate_bad.switch_account("ACC1")
        # Reload corrupt file cleanly for ACC1
        (root / "risk_state_ACC1.json").write_text("{corrupt_json", encoding="utf-8")
        gate_bad = RiskGate(cfg, project_root=root, state_file=bad_state)
        sa_bad = SelfAuditEngine(
            cfg,
            project_root=root,
            risk_gate=gate_bad,
            internet_probe_fn=lambda: True,
            context_provider=lambda: {"account_id": "ACC1", "account_verified": True, "open_positions": []},
        )
        sb = sa_bad.run_once(persist_report=False)
        assert sb["cards"]["risk"]["status"] == "CRITICAL", sb["cards"]["risk"]
        assert sb["cards"]["risk"]["diagnostics"]["corrupt_state"] is True
        assert sa_bad.should_block_risk_entries()[0] is True

        # 2) Failed risk-state persistence blocks RiskGate entries and flags Self-Audit CRITICAL
        gate = RiskGate(cfg, project_root=root, state_file=root / "risk_state_ACC2.json")
        ctx = {"account_id": "ACC2", "account_verified": True, "open_positions": [], "cfg_err": None}
        sa = SelfAuditEngine(
            cfg,
            project_root=root,
            risk_gate=gate,
            internet_probe_fn=lambda: True,
            context_provider=lambda: {
                "account_id": ctx["account_id"],
                "account_verified": ctx["account_verified"],
                "open_positions": ctx["open_positions"],
                "config_error": ctx["cfg_err"],
            },
        )
        with patch.object(Path, "write_text", side_effect=PermissionError("disk read-only")):
            gate.record_closed_trade(
                side="buy",
                entry=3650.0,
                close_price=3645.0,
                volume=0.01,
                result="sl",
                explicit_pnl_usd=-5.0,
                balance=995.0,
                equity=995.0,
            )
            veto = gate.evaluate_entry(0.01, [], balance=995.0, equity=995.0)
            assert not veto.allowed and veto.reason_code == "risk_save_failed", veto
            s_save = sa.run_once(persist_report=False)
            assert s_save["cards"]["risk"]["status"] == "CRITICAL", s_save["cards"]["risk"]
            assert "persistence failed" in " ".join(s_save["cards"]["risk"]["warnings"]).lower()
            assert sa.should_block_risk_entries()[0] is True

        # Recover save error + test account switch tracking
        gate.record_closed_trade(
            side="buy",
            entry=3650.0,
            close_price=3660.0,
            volume=0.01,
            result="tp",
            explicit_pnl_usd=10.0,
            balance=1005.0,
            equity=1005.0,
        )
        assert gate.last_save_error is None
        gate.switch_account("ACC3")
        ctx["account_id"] = "ACC3"
        s_sw = sa.run_once(persist_report=False)
        assert s_sw["cards"]["risk"]["status"] == "HEALTHY", s_sw["cards"]["risk"]
        assert any(e.get("event") == "account_switched" for e in s_sw["cards"]["risk"]["history"])

        # 3) UNKNOWN account identity alerts CRITICAL
        ctx["account_id"] = "UNKNOWN"
        ctx["account_verified"] = False
        s_unk = sa.run_once(persist_report=False)
        assert s_unk["cards"]["risk"]["status"] == "CRITICAL", s_unk["cards"]["risk"]
        assert "unknown" in " ".join(s_unk["cards"]["risk"]["warnings"]).lower()


def test_self_audit_persistence_dedup_alerts_and_dashboard_ui() -> None:
    """Self-Audit reports, alert deduplication, monitoring-only guarantee, and 4-card RiskPanel Dashboard."""
    import json
    import tkinter as tk
    from risk_panel import RiskPanel
    from self_audit import SelfAuditEngine

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = _base_config()
        cfg["self_audit"]["alert_cooldown_seconds"] = 300.0
        state = AgentState(cfg)
        j = Journal(root / "sa_journal.jsonl")
        alerts: list[tuple[str, str, str]] = []
        sa = SelfAuditEngine(
            cfg,
            project_root=root,
            state=state,
            journal=j,
            internet_probe_fn=lambda: False,
            on_alert=lambda mod, st, msg: alerts.append((mod, st, msg)),
        )
        snap = sa.run_once(force_internet_probe=True, persist_report=True)
        # Immediate repeat with identical CRITICAL warning must be deduplicated
        sa.run_once(persist_report=True)
        sys_alerts = [a for a in alerts if a[0] == "system"]
        assert len(sys_alerts) == 1, f"Duplicate critical alert fired: {sys_alerts}"

        # Daily summary JSON + JSONL history files written cleanly
        day_str = datetime.now().strftime("%Y-%m-%d")
        rep = root / "audit_reports" / f"self_audit_{day_str}.json"
        hist = root / "audit_history.jsonl"
        assert rep.exists() and hist.exists()
        payload = json.loads(rep.read_text(encoding="utf-8"))
        assert payload["checks_today"] == 2 and set(payload["latest_cards"].keys()) == {"ai", "system", "trade", "risk"}

        # Tkinter 4-card Self-Audit Dashboard verification (headless-safe)
        try:
            panel = RiskPanel(
                cfg,
                state,
                on_start=lambda: None,
                on_kill=lambda: None,
                auto_start=False,
                get_audit_snapshot=sa.get_snapshot,
                on_audit_refresh=lambda: sa.run_once(persist_report=False),
                on_audit_save_report=lambda: sa.save_daily_report(snap),
            )
        except tk.TclError:
            return
        try:
            panel.open_audit_dashboard()
            assert panel._audit_win is not None and panel._audit_win.winfo_exists()
            assert set(panel._audit_card_widgets.keys()) == {"ai", "system", "trade", "risk"}
            assert panel._audit_card_widgets["system"]["badge"].cget("text") == "CRITICAL"
            diag_txt = panel._audit_card_widgets["system"]["diag_lbl"].cget("text")
            assert "Internet Link" in diag_txt and "OFFLINE" in diag_txt
            assert panel.on_audit_save_report is not None and panel.on_audit_save_report() is not None
            panel.close_audit_dashboard()
            assert panel._audit_win is None
        finally:
            try:
                panel.root.destroy()
            except Exception:
                pass


def test_linux_install_scripts_lf_and_proc_metrics() -> None:
    """Verifies Linux installer/launcher scripts (LF line endings, README coverage) and /proc telemetry parsing."""
    from qamar_browser import find_chrome_executable
    from self_audit import _OSMetricsReader

    sh_files = ("install.sh", "run_agent.sh", "qamar_browser.sh", "diagnose.sh", "make_desktop_icon.sh")
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    gitattr = (PROJECT_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sh text eol=lf" in gitattr and "*.desktop text eol=lf" in gitattr

    for name in sh_files:
        p = PROJECT_ROOT / name
        assert p.is_file(), f"Missing Linux script: {name}"
        raw = p.read_bytes()
        assert b"\r" not in raw, f"Linux script {name} must use LF line endings (no CR)"
        assert raw.startswith(b"#!/usr/bin/env bash\n"), f"{name} missing bash shebang"
        assert name in readme, f"README.md missing Linux script reference: {name}"

    # Verify Linux /proc/stat and /proc/meminfo parsers
    s1 = _OSMetricsReader.parse_proc_stat_cpu("cpu  1000 0 200 8800 0 0 0 0 0 0\ncpu0 500 0 100 4400\n")
    s2 = _OSMetricsReader.parse_proc_stat_cpu("cpu  1300 0 300 9400 0 0 0 0 0 0\ncpu0 650 0 150 4700\n")
    assert s1 == (8800, 10000) and s2 == (9400, 11000)
    busy = (11000 - 10000) - (9400 - 8800)
    assert round((busy / 1000.0) * 100.0, 1) == 40.0

    mem = _OSMetricsReader.parse_proc_meminfo("MemTotal:       16384000 kB\nMemAvailable:    4096000 kB\n")
    assert mem == (75.0, 4000.0, 16000.0), f"Unexpected mem parse: {mem}"

    # Verify Linux Chrome lookup checks POSIX candidate binary names
    with patch("qamar_browser.os.name", "posix"), patch("qamar_browser.Path.is_file", return_value=False), patch(
        "qamar_browser.shutil.which",
        side_effect=lambda cmd: "/usr/bin/google-chrome-stable" if cmd == "google-chrome-stable" else None,
    ):
        assert find_chrome_executable() == "/usr/bin/google-chrome-stable"


def main() -> int:
    tests = [obj for name, obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)]
    passed = 0
    failed = 0
    for fn in tests:
        try:
            fn()
            passed += 1
        except Exception as exc:
            failed += 1
            print(f"[FAIL] {fn.__name__}: {exc}")
    print(f"{passed} passed, {failed} failed.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
