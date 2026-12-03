"""Qamar AI agent FX ke liye YAML configuration loader aur validation."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG: dict[str, Any] = {
    "terminal": {
        "url": "https://my.exness.market/webtrading/",
        "symbol": "XAU/USD",
        "browser_profile_dir": "qamar-browser",
        "dom_retry_wait_seconds": 1.0,
    },
    "agent_name": "Qamar AI agent FX",
    "trading": {
        "random_test_mode": False,
        "auto_start": True,
        "trade_cooldown_seconds": 10,
        "poll_seconds": 2,
        "reconcile_interval_seconds": 60,
        "account_check_interval_seconds": 300,
        "max_spread": 0.60,
        "tp_distance": 5.0,
        "sl_distance": 3.0,
        "tpsl_fidelity": "strict",
        "breakeven_trigger_pct": 0.25,
        "breakeven_offset": 0.25,
        "trailing_trigger_pct": 0.50,
        "trailing_lock_pct": 0.30,
    },
    "strategy": {
        "name": "liquidity_trap",
        "candle_seconds": 60,
        "macro_minutes": 5,
        "min_level_candles": 2,
        "level_tolerance": 0.50,
        "breakout_buffer": 0.15,
        "crowd_sl_buffer": 2.00,
        "sl_wick_buffer": 0.30,
        "min_sl_distance": 1.00,
        "max_sl_distance": 5.00,
        "rr_ratio": 5.0,
        "swift_exit_candles": 3,
        "min_tp_distance": 0.50,
        "vwam_patterns": True,
        "double_trap_trendlines": True,
        "fake_retest_traps": True,
        "break_retest_continuations": True,
        "unenticed_reversals": True,
        "max_spatial_gap": 0.35,
        "forbid_late_candle_seconds": 5,
        "mtf_scan": True,
        "mtf_timeframes": [60, 30, 15, 5, 1],
        "intrabar_entry": True,
        "allow_naive_bounce": False,
        "min_swing_size": 1.00,
        "level_tp_offset": 2.00,
        "stagnation_exit_candles": 4,
    },
    "risk": {
        "level": "Normal",
        "lots": {
            "Normal": 0.01,
            "Medium": 0.02,
            "High": 0.03,
            "Low": 0.01,
        },
        "post_loss_action": "none",
        "balance_point": None,
        "daily_loss_limit_pct": 3.0,
        "equity_drawdown_lock_pct": 5.0,
        "daily_reset_timezone": "Asia/Karachi",
        "daily_reset_hour": 0,
        "max_consecutive_losses": 0,
        "max_open_positions": 1,
        "max_total_exposure_lots": 0.05,
        "commission_per_lot": 0.0,
        "state_file": "risk_state.json",
    },
    "news_filter": {
        "enabled": True,
        "minutes_before": 15,
        "minutes_after": 30,
        "currencies": ["USD"],
        "impact": "High",
        "calendar_url": "https://nfs.faireconomy.media/ff_calendar_thisweek.xml",
        "refresh_minutes": 60,
        "fail_closed": True,
    },
    "voice": {
        "enabled": True,
        "models_dir": "models/voice",
        "speed": 1.05,
        "narration_enabled": True,
        "narration_interval_seconds": 60,
        "commentary_silence_seconds": 60,
        "call_enabled": True,
        "mic_default": "off",
        "mic_enabled": False,
        "auto_commentary": False,
        "single_speech_lock": True,
        "stop_old_on_switch": True,
        "chat_and_voice_same_history": True,
        "auto_start_call": True,
        "stt_model": "small",
        "stt_compute_type": "int8",
        "stt_language": "auto",
        "stt_beam_size": 5,
        "stt_best_of": 5,
        "stt_temperature": 0.0,
        "stt_confirm_threshold": 0.45,
        "vad_aggressiveness": 2,
        "silence_end_ms": 1200,
        "max_utterance_seconds": 14.0,
        "sample_rate": 16000,
        "stop_phrases": ["stop", "band karo", "bas karo", "call band karo"],
    },
    "tts": {
        "engine": "edge",
        "voice": "ur-PK-AsadNeural",
        "pronunciation_dict": "pronunciation_dict.json",
        "speed": 1.05,
    },
    "voice_optimization": {
        "barge_in_min_voice_ms": 400,
        "barge_in_threshold_while_playing": "high",
        "echo_guard_ms": 300,
        "chunk_max_words": 15,
        "prefetch_next_chunk": True,
        "tts_retry": 2,
        "tts_retry_delay_seconds": 1.0,
        "never_skip_chunk": True,
        "min_audio_buffer_ms": 1000,
        "post_chunk_wait_ms": 150,
    },
    "tools": {
        "enabled": True,
        "default_weather_city": "Karachi",
        "timezone": "Asia/Karachi",
        "max_search_results": 3,
        "allow_folder_read": True,
    },
    "advisor": {
        "enabled": True,
        "auto_advise_open_trade": True,
        "advise_interval_seconds": 35,
        "require_user_confirmation": True,
    },
    "ai": {
        "enabled": True,
        "provider": "qamar_ai",
        "base_url": "https://integrate.api.nvidia.com/v1/chat/completions",
        "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "alt_model": "nvidia/nemotron-3.5-bolt-e4b",
        "enable_thinking": False,
        "mode": "hybrid",
        "allow_autonomous_entries": True,
        "min_confidence": 55,
        "autonomous_min_confidence": 68,
        "consult_cooldown_seconds": 15,
        "min_rr": 2.0,
        "timeout_seconds": 10,
        "fail_open": True,
        "key_file": "ai_key.txt",
        "api_key": "",
    },
    "safety": {
        "kill_switch_hotkey": "ctrl+shift+x",
        "shutdown_timeout_seconds": 1,
        "kill_audio_first": True,
        "audio_threads_daemon": True,
        "clear_tts_queue_on_stop": True,
        "kill_child_audio_processes": True,
    },
}


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Base defaults ko user override ke saath gehra (deep) merge karta hai."""
    merged = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _validate_config(cfg: dict[str, Any]) -> None:
    """Validates required configuration values and raises clear errors."""
    trading = cfg.get("trading", {})
    if float(trading.get("tp_distance", 0)) <= 0:
        raise ValueError("Config error: trading.tp_distance must be greater than 0.")
    if float(trading.get("sl_distance", 0)) <= 0:
        raise ValueError("Config error: trading.sl_distance must be greater than 0.")
    trigger = float(trading.get("trailing_trigger_pct", 0))
    lock = float(trading.get("trailing_lock_pct", 0))
    if not (0.0 < trigger <= 1.0):
        raise ValueError("Config error: trading.trailing_trigger_pct must be between 0 and 1.")
    if not (0.0 <= lock < 1.0):
        raise ValueError("Config error: trading.trailing_lock_pct must be between 0 and 1.")
    be_trigger = float(trading.get("breakeven_trigger_pct", 0.25))
    if not (0.0 <= be_trigger <= 1.0):
        raise ValueError("Config error: trading.breakeven_trigger_pct must be between 0 and 1.")
    if float(trading.get("breakeven_offset", 0.25)) < 0:
        raise ValueError("Config error: trading.breakeven_offset cannot be negative.")
    if float(trading.get("poll_seconds", 0)) <= 0:
        raise ValueError("Config error: trading.poll_seconds must be greater than 0.")
    if float(trading.get("trade_cooldown_seconds", -1)) < 0:
        raise ValueError("Config error: trading.trade_cooldown_seconds cannot be negative.")
    if float(trading.get("max_spread", 0)) < 0:
        raise ValueError("Config error: trading.max_spread cannot be negative.")

    risk_cfg = cfg.get("risk", {})
    lots = risk_cfg.get("lots", {})
    if not isinstance(lots, dict) or not lots:
        raise ValueError("Config error: risk.lots cannot be empty.")
    for name, val in lots.items():
        if float(val) <= 0:
            raise ValueError(f"Config error: risk.lots.{name} must be greater than 0.")
    if float(risk_cfg.get("daily_loss_limit_pct", 3.0)) < 0:
        raise ValueError("Config error: risk.daily_loss_limit_pct cannot be negative.")
    if float(risk_cfg.get("equity_drawdown_lock_pct", 5.0)) < 0:
        raise ValueError("Config error: risk.equity_drawdown_lock_pct cannot be negative.")
    if not (0 <= int(risk_cfg.get("daily_reset_hour", 0)) <= 23):
        raise ValueError("Config error: risk.daily_reset_hour must be between 0 and 23.")
    if int(risk_cfg.get("max_consecutive_losses", 0)) < 0:
        raise ValueError("Config error: risk.max_consecutive_losses cannot be negative.")
    if int(risk_cfg.get("max_open_positions", 1)) < 1:
        raise ValueError("Config error: risk.max_open_positions must be at least 1.")
    if float(risk_cfg.get("max_total_exposure_lots", 0.05)) < 0:
        raise ValueError("Config error: risk.max_total_exposure_lots cannot be negative.")
    if float(risk_cfg.get("commission_per_lot", 0.0)) < 0:
        raise ValueError("Config error: risk.commission_per_lot cannot be negative.")

    strat = cfg.get("strategy", {})
    if int(strat.get("min_level_candles", 2)) < 2:
        raise ValueError("Config error: strategy.min_level_candles must be at least 2.")
    if int(strat.get("candle_seconds", 60)) <= 0:
        raise ValueError("Config error: strategy.candle_seconds must be greater than 0.")
    if float(strat.get("crowd_sl_buffer", 0)) <= 0:
        raise ValueError("Config error: strategy.crowd_sl_buffer must be greater than 0.")
    if float(strat.get("max_sl_distance", 5.0)) <= 0:
        raise ValueError("Config error: strategy.max_sl_distance must be greater than 0.")
    if float(strat.get("rr_ratio", 5.0)) <= 0:
        raise ValueError("Config error: strategy.rr_ratio must be greater than 0.")
    if float(strat.get("min_swing_size", 1.0)) <= 0:
        raise ValueError("Config error: strategy.min_swing_size must be greater than 0.")
    if float(strat.get("max_spatial_gap", 0.35)) < 0:
        raise ValueError("Config error: strategy.max_spatial_gap cannot be negative.")
    if int(strat.get("forbid_late_candle_seconds", 12)) < 0:
        raise ValueError("Config error: strategy.forbid_late_candle_seconds cannot be negative.")
    if int(strat.get("stagnation_exit_candles", 4)) < 0:
        raise ValueError("Config error: strategy.stagnation_exit_candles cannot be negative.")

    ai_cfg = cfg.get("ai", {})
    if float(ai_cfg.get("timeout_seconds", 8)) <= 0:
        raise ValueError("Config error: ai.timeout_seconds must be greater than 0.")
    if float(ai_cfg.get("min_rr", 2.0)) < 1.0:
        raise ValueError("Config error: ai.min_rr must be at least 1.0.")

    v_cfg = cfg.get("voice", {})
    t_cfg = cfg.get("tts", {})
    vo_cfg = cfg.get("voice_optimization", {})
    if not str(t_cfg.get("voice", "")).strip():
        raise ValueError("Config error: tts.voice cannot be empty.")
    if float(v_cfg.get("speed", 1.05)) <= 0:
        raise ValueError("Config error: voice.speed must be greater than 0.")
    narr_iv = v_cfg.get("narration_interval_seconds", vo_cfg.get("narration_interval_seconds", 60))
    if int(narr_iv) < 5:
        raise ValueError("Config error: narration_interval_seconds must be at least 5.")
    if int(vo_cfg.get("barge_in_min_voice_ms", 400)) < 100:
        raise ValueError("Config error: voice_optimization.barge_in_min_voice_ms must be at least 100.")
    if int(vo_cfg.get("silence_end_ms", v_cfg.get("silence_end_ms", 1200))) < 200:
        raise ValueError("Config error: silence_end_ms must be at least 200ms.")
    if int(vo_cfg.get("chunk_max_words", 15)) < 4:
        raise ValueError("Config error: voice_optimization.chunk_max_words must be at least 4.")
    if int(vo_cfg.get("tts_retry", 2)) < 0:
        raise ValueError("Config error: voice_optimization.tts_retry cannot be negative.")
    if int(vo_cfg.get("min_audio_buffer_ms", 1000)) < 0:
        raise ValueError("Config error: voice_optimization.min_audio_buffer_ms cannot be negative.")
    s_cfg = cfg.get("safety", {})
    if float(s_cfg.get("shutdown_timeout_seconds", 1)) <= 0:
        raise ValueError("Config error: safety.shutdown_timeout_seconds must be greater than 0.")
    if str(trading.get("tpsl_fidelity", "strict")).strip().lower() != "strict":
        raise ValueError("Config error: trading.tpsl_fidelity must stay 'strict' (never turn off TP/SL fidelity).")


def load_config(path: str | Path = "config.yaml") -> dict[str, Any]:
    """Reads YAML config, merges defaults, and validates values."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise FileNotFoundError(f"Config file not found: {cfg_path}")

    raw_text = cfg_path.read_text(encoding="utf-8")
    try:
        loaded = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid config YAML ({cfg_path}): {exc}") from exc

    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ValueError(f"Config YAML must be a mapping (dict): {cfg_path}")

    merged = _merge(DEFAULT_CONFIG, loaded)
    _validate_config(merged)
    return merged


def load_config_safe(path: str | Path = "config.yaml") -> tuple[dict[str, Any], str | None]:
    """
    Fail-safe config loader: if YAML is missing or invalid, returns safe defaults
    (lot=0.01, auto_start=False, trading paused) and the error string instead of running half-parsed config.
    """
    try:
        return load_config(path), None
    except Exception as exc:
        safe = deepcopy(DEFAULT_CONFIG)
        safe["risk"]["level"] = "Normal"
        safe["risk"]["lots"]["Normal"] = 0.01
        safe["trading"]["auto_start"] = False
        safe.setdefault("safety", {})["config_error_paused"] = True
        return safe, f"{type(exc).__name__}: {exc}"


def save_risk_settings(path: str | Path, updates: dict[str, Any]) -> None:
    """Updates configurable risk values inside config.yaml while preserving comments."""
    import re

    cfg_path = Path(path)
    if not cfg_path.exists():
        return
    raw_lines = cfg_path.read_text(encoding="utf-8").splitlines(keepends=True)
    in_risk = False
    risk_end_idx = len(raw_lines)
    updated_keys: set[str] = set()

    def _fmt_val(val: Any) -> str:
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, str):
            return f'"{val}"'
        return str(val)

    for idx, line in enumerate(raw_lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0 and stripped.endswith(":"):
            if stripped == "risk:":
                in_risk = True
                continue
            if in_risk:
                risk_end_idx = idx
                break
        elif in_risk:
            m = re.match(r"^(\s+)([A-Za-z0-9_]+):\s*([^#\r\n]*)(.*)$", line.rstrip("\r\n"))
            if m and m.group(2) in updates:
                k = m.group(2)
                updated_keys.add(k)
                eol = "\r\n" if line.endswith("\r\n") else "\n"
                comment = f" {m.group(4).lstrip()}" if m.group(4).strip() else ""
                raw_lines[idx] = f"{m.group(1)}{k}: {_fmt_val(updates[k])}{comment}{eol}"

    missing = [(k, v) for k, v in updates.items() if k not in updated_keys]
    if missing:
        eol = "\r\n" if (raw_lines and raw_lines[0].endswith("\r\n")) else "\n"
        insert_lines = [f"  {k}: {_fmt_val(v)}{eol}" for k, v in missing]
        raw_lines[risk_end_idx:risk_end_idx] = insert_lines

    cfg_path.write_text("".join(raw_lines), encoding="utf-8")
