"""Qamar AI agent FX ke liye YAML configuration loader aur validation."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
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
        "entry_confirm_timeout_seconds": 10.0,
        "max_spread": 0.60,
        "tp_distance": 5.0,
        "sl_distance": 3.0,
        "rr_ratio": 3.0,
        "tpsl_fidelity": "strict",
        "breakeven_trigger_pct": 0.50,
        "breakeven_offset": 0.0,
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
        "rr_ratio": 3.0,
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
            "Low": 0.005,
        },
        "post_loss_action": "none",
        "balance_point": None,
        "post_loss": {
            "action": "none",
            "balance_point": None,
        },
        "daily_loss_limit_usd": None,
        "equity_drawdown_lock_pct": 5.0,
        "daily_reset_timezone": "Asia/Karachi",
        "daily_reset_hour": 0,
        "max_consecutive_losses": 3,
        "consecutive_losses": {
            "max_losses": 3,
            "count_mode": "realized_loss_reset_on_win_ignore_be",
        },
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
        "advisor_voice_enabled": True,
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
        "first_chunk_max_words": 8,
        "prefetch_next_chunk": True,
        "tts_retry": 2,
        "tts_retry_delay_seconds": 1.0,
        "fast_retry_delay_seconds": 0.25,
        "first_audio_timeout_seconds": 9.0,
        "hedge_delay_seconds": 4.5,
        "packet_idle_timeout_seconds": 2.5,
        "total_chunk_timeout_seconds": 18.0,
        "stream_playback": True,
        "stream_prebuffer_ms": 40,
        "chat_voice_sync": True,
        "chat_voice_sync_timeout_seconds": 12.0,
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
        "fail_open": False,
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
    "self_audit": {
        "enabled": True,
        "fast_check_interval_seconds": 5.0,
        "ai_check_interval_seconds": 30.0,
        "internet_check_interval_seconds": 15.0,
        "report_interval_seconds": 300.0,
        "alert_cooldown_seconds": 120.0,
        "cpu_warn_pct": 85.0,
        "cpu_critical_pct": 95.0,
        "ram_warn_pct": 85.0,
        "ram_critical_pct": 95.0,
        "disk_min_free_gb": 1.0,
        "ai_latency_warn_ms": 5000.0,
        "ai_failure_warn_count": 2,
        "ai_failure_critical_count": 4,
        "history_file": "audit_history.jsonl",
        "reports_dir": "audit_reports",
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
    dl_usd = risk_cfg.get("daily_loss_limit_usd")
    if dl_usd is not None and float(dl_usd) < 0:
        raise ValueError("Config error: risk.daily_loss_limit_usd cannot be negative.")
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
    tr_rr = float(trading.get("rr_ratio", strat.get("rr_ratio", 3.0)))
    st_rr = float(strat.get("rr_ratio", tr_rr))
    for rr_val, field_nm in ((tr_rr, "trading.rr_ratio"), (st_rr, "strategy.rr_ratio")):
        if not (1.0 <= rr_val <= 10.0):
            raise ValueError(f"Config error: {field_nm} must be between 1.0 and 10.0.")

    cl_cfg = risk_cfg.get("consecutive_losses", {})
    if isinstance(cl_cfg, dict):
        if int(cl_cfg.get("max_losses", risk_cfg.get("max_consecutive_losses", 3))) < 0:
            raise ValueError("Config error: risk.consecutive_losses.max_losses cannot be negative.")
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
    sa_cfg = cfg.get("self_audit", {})
    if float(sa_cfg.get("fast_check_interval_seconds", 5.0)) <= 0:
        raise ValueError("Config error: self_audit.fast_check_interval_seconds must be greater than 0.")
    if float(sa_cfg.get("ai_check_interval_seconds", 30.0)) <= 0:
        raise ValueError("Config error: self_audit.ai_check_interval_seconds must be greater than 0.")
    if float(sa_cfg.get("internet_check_interval_seconds", 15.0)) <= 0:
        raise ValueError("Config error: self_audit.internet_check_interval_seconds must be greater than 0.")
    if float(sa_cfg.get("report_interval_seconds", 300.0)) <= 0:
        raise ValueError("Config error: self_audit.report_interval_seconds must be greater than 0.")
    if str(trading.get("tpsl_fidelity", "strict")).strip().lower() != "strict":
        raise ValueError("Config error: trading.tpsl_fidelity must stay 'strict' (never turn off TP/SL fidelity).")


def _sync_aliases(loaded: dict[str, Any], merged: dict[str, Any]) -> None:
    """Keeps mirrored config sections (rr_ratio, lots.Low, post_loss, consecutive_losses) consistent."""
    rcfg = merged.setdefault("risk", {})
    lots = rcfg.setdefault("lots", {})
    if isinstance(lots, dict) and "low" in lots:
        lots["Low"] = float(lots.pop("low"))

    raw_tr = loaded.get("trading", {}) if isinstance(loaded.get("trading"), dict) else {}
    raw_st = loaded.get("strategy", {}) if isinstance(loaded.get("strategy"), dict) else {}
    if "rr_ratio" in raw_tr and "rr_ratio" not in raw_st:
        merged["strategy"]["rr_ratio"] = float(raw_tr["rr_ratio"])
    elif "rr_ratio" in raw_st and "rr_ratio" not in raw_tr:
        merged["trading"]["rr_ratio"] = float(raw_st["rr_ratio"])

    raw_rk = loaded.get("risk", {}) if isinstance(loaded.get("risk"), dict) else {}
    raw_pl = raw_rk.get("post_loss", {}) if isinstance(raw_rk.get("post_loss"), dict) else {}
    pl = rcfg.setdefault("post_loss", {"action": "none", "balance_point": None})
    if "action" in raw_pl and "post_loss_action" not in raw_rk:
        rcfg["post_loss_action"] = pl["action"]
    elif "post_loss_action" in raw_rk and "action" not in raw_pl:
        pl["action"] = rcfg["post_loss_action"]
    if "balance_point" in raw_pl and "balance_point" not in raw_rk:
        rcfg["balance_point"] = pl["balance_point"]
    elif "balance_point" in raw_rk and "balance_point" not in raw_pl:
        pl["balance_point"] = rcfg["balance_point"]

    raw_cl = raw_rk.get("consecutive_losses", {}) if isinstance(raw_rk.get("consecutive_losses"), dict) else {}
    cl = rcfg.setdefault("consecutive_losses", {})
    if isinstance(cl, dict):
        for dead_k in (
            "lock_duration",
            "cooldown_minutes",
            "lock_reset_mode",
            "post_lock_mode",
            "post_lock_first_trade_lot",
        ):
            cl.pop(dead_k, None)
        if "max_losses" in raw_cl and "max_consecutive_losses" not in raw_rk:
            rcfg["max_consecutive_losses"] = int(cl["max_losses"])
        elif "max_consecutive_losses" in raw_rk and "max_losses" not in raw_cl:
            cl["max_losses"] = int(rcfg["max_consecutive_losses"])


def _read_known_equity_for_migration(base_dir: Path) -> float | None:
    """Looks for live day_start_equity / last_equity across risk_state*.json for one-time %->$ migration."""
    candidates = sorted(
        base_dir.glob("risk_state*.json"),
        key=lambda p: (0 if p.name != "risk_state.json" else 1, -p.stat().st_mtime),
    )
    for sf in candidates:
        try:
            data = json.loads(sf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for key in ("day_start_equity", "last_equity", "last_balance"):
            val = data.get(key)
            if val is not None:
                try:
                    fv = float(val)
                    if fv > 0:
                        return fv
                except (TypeError, ValueError):
                    pass
    return None


def _migrate_legacy_risk_keys(cfg_path: Path, loaded: dict[str, Any], merged: dict[str, Any]) -> None:
    """One-time migration from legacy risk.daily_loss_limit_pct to risk.daily_loss_limit_usd and removal of dead keys."""
    raw_rk = loaded.get("risk", {})
    if not isinstance(raw_rk, dict):
        return
    rk_merged = merged.setdefault("risk", {})
    rk_merged.pop("daily_loss_limit_pct", None)

    legacy_pct = raw_rk.get("daily_loss_limit_pct")
    needs_pct_migration = "daily_loss_limit_usd" not in raw_rk and legacy_pct is not None
    if needs_pct_migration:
        pct_val = max(0.0, float(legacy_pct))
        if pct_val == 0.0:
            rk_merged["daily_loss_limit_usd"] = 0.0
        else:
            eq = _read_known_equity_for_migration(cfg_path.parent)
            rk_merged["daily_loss_limit_usd"] = round(eq * (pct_val / 100.0), 2) if eq else None

    dead_flat = ["daily_loss_limit_pct"]
    raw_cl = raw_rk.get("consecutive_losses", {})
    dead_cl = (
        [
            k
            for k in (
                "lock_duration",
                "cooldown_minutes",
                "lock_reset_mode",
                "post_lock_mode",
                "post_lock_first_trade_lot",
            )
            if k in raw_cl
        ]
        if isinstance(raw_cl, dict)
        else []
    )
    if (needs_pct_migration or "daily_loss_limit_pct" in raw_rk or dead_cl) and cfg_path.exists():
        try:
            if needs_pct_migration or "daily_loss_limit_pct" in raw_rk:
                save_config_section(
                    cfg_path,
                    "risk",
                    {"daily_loss_limit_usd": rk_merged.get("daily_loss_limit_usd")},
                    remove_keys=dead_flat,
                )
            if dead_cl:
                save_config_section(
                    cfg_path,
                    "risk",
                    {},
                    subsection="consecutive_losses",
                    remove_keys=dead_cl,
                )
        except Exception as exc:
            print(f"[Config migration warning] Could not persist migrated config keys: {exc}")


def audit_partial_config(raw_loaded: dict[str, Any]) -> tuple[list[str], list[str]]:
    """
    Compares parsed YAML against expected sections & critical safety keys.
    Returns (warnings, critical_missing).
    """
    warnings: list[str] = []
    critical_missing: list[str] = []

    critical_paths: tuple[tuple[str, ...], ...] = (
        ("risk",),
        ("risk", "lots"),
        ("risk", "lots", "Normal"),
        ("risk", "lots", "Medium"),
        ("risk", "lots", "High"),
        ("risk", "equity_drawdown_lock_pct"),
        ("news_filter",),
        ("news_filter", "minutes_before"),
        ("news_filter", "minutes_after"),
        ("news_filter", "currencies"),
        ("news_filter", "impact"),
    )
    for path in critical_paths:
        cur: Any = raw_loaded
        ok = True
        for part in path:
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if not ok:
            critical_missing.append(".".join(path))

    raw_rk = raw_loaded.get("risk") if isinstance(raw_loaded.get("risk"), dict) else {}
    if isinstance(raw_loaded.get("risk"), dict):
        if "daily_loss_limit_usd" not in raw_rk and "daily_loss_limit_pct" not in raw_rk:
            critical_missing.append("risk.daily_loss_limit_usd")

    for sec in ("terminal", "trading", "strategy", "risk", "news_filter", "voice", "tts", "ai", "safety"):
        if sec not in raw_loaded:
            warnings.append(f"Missing top-level config section '{sec}' (default applied)")

    return warnings, critical_missing


def load_config(path: str | Path = "config.yaml") -> dict[str, Any]:
    """Reads YAML config, merges defaults, migrates legacy keys once, and validates values."""
    cfg_path = Path(path).resolve()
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

    warnings, critical_missing = audit_partial_config(loaded)
    merged = _merge(DEFAULT_CONFIG, loaded)
    _sync_aliases(loaded, merged)
    _migrate_legacy_risk_keys(cfg_path, loaded, merged)
    _validate_config(merged)
    safety = merged.setdefault("safety", {})
    safety["config_warnings"] = warnings
    safety["critical_missing_config"] = critical_missing
    for w in warnings:
        print(f"[Config warning] {w}")
    return merged


def load_config_safe(path: str | Path = "config.yaml") -> tuple[dict[str, Any], str | None]:
    """
    Fail-safe config loader: if YAML is missing/invalid OR critical keys (lots, risk limits,
    news window) are missing, pauses trading safely on default 0.01 lot & logs warnings.
    """
    try:
        cfg = load_config(path)
        crit = list(cfg.get("safety", {}).get("critical_missing_config", []))
        if crit:
            cfg["trading"]["auto_start"] = False
            cfg.setdefault("safety", {})["config_error_paused"] = True
            return cfg, f"Missing critical config keys: {', '.join(crit)}"
        return cfg, None
    except Exception as exc:
        safe = deepcopy(DEFAULT_CONFIG)
        safe["risk"]["level"] = "Normal"
        safe["risk"]["lots"]["Normal"] = 0.01
        safe["trading"]["auto_start"] = False
        safe.setdefault("safety", {})["config_error_paused"] = True
        safe["safety"]["config_warnings"] = [f"Config load exception: {exc}"]
        return safe, f"{type(exc).__name__}: {exc}"


def save_config_section(
    path: str | Path,
    section: str,
    updates: dict[str, Any],
    *,
    subsection: str | None = None,
    remove_keys: list[str] | tuple[str, ...] | None = None,
) -> None:
    """Updates configurable YAML keys inside section (or section.subsection) while preserving comments."""
    cfg_path = Path(path).resolve()
    if not cfg_path.exists():
        raise FileNotFoundError(f"Config file not found for saving: {cfg_path}")
    rem_set = set(remove_keys or ())
    if not updates and not rem_set:
        return
    raw_lines = cfg_path.read_text(encoding="utf-8").splitlines(keepends=True)
    eol = "\r\n" if (raw_lines and raw_lines[0].endswith("\r\n")) else "\n"

    def _fmt_val(val: Any) -> str:
        if val is None:
            return "null"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, str):
            return f'"{val}"'
        return str(val)

    in_sec = False
    sec_indent = -1
    in_sub = subsection is None
    sub_indent = -1
    insert_idx = len(raw_lines)
    updated_keys: set[str] = set()
    delete_indices: set[int] = set()

    for idx, line in enumerate(raw_lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            hdr_m = re.match(r"^([A-Za-z0-9_]+):\s*(?:#.*)?$", stripped)
            if hdr_m:
                if hdr_m.group(1) == section:
                    in_sec = True
                    sec_indent = 0
                    insert_idx = idx + 1
                    continue
                if in_sec:
                    insert_idx = idx
                    break
                continue

        if not in_sec:
            continue

        if subsection is None:
            insert_idx = idx + 1
            if indent == 2:
                m = re.match(r"^(\s+)([A-Za-z0-9_]+):\s*([^#\r\n]*)(.*)$", line.rstrip("\r\n"))
                if m and not stripped.endswith(":"):
                    k = m.group(2)
                    if k in rem_set:
                        delete_indices.add(idx)
                    elif k in updates:
                        updated_keys.add(k)
                        line_eol = "\r\n" if line.endswith("\r\n") else "\n"
                        comment = f" {m.group(4).lstrip()}" if m.group(4).strip() else ""
                        raw_lines[idx] = f"{m.group(1)}{k}: {_fmt_val(updates[k])}{comment}{line_eol}"
        else:
            if re.match(rf"^{re.escape(subsection)}:\s*(?:#.*)?$", stripped) and indent > sec_indent:
                in_sub = True
                sub_indent = indent
                insert_idx = idx + 1
                continue
            if in_sub and sub_indent >= 0:
                if indent <= sub_indent:
                    insert_idx = idx
                    break
                insert_idx = idx + 1
                m = re.match(r"^(\s+)([A-Za-z0-9_]+):\s*([^#\r\n]*)(.*)$", line.rstrip("\r\n"))
                if m:
                    k = m.group(2)
                    if k in rem_set:
                        delete_indices.add(idx)
                    elif k in updates:
                        updated_keys.add(k)
                        line_eol = "\r\n" if line.endswith("\r\n") else "\n"
                        comment = f" {m.group(4).lstrip()}" if m.group(4).strip() else ""
                        raw_lines[idx] = f"{m.group(1)}{k}: {_fmt_val(updates[k])}{comment}{line_eol}"

    if not in_sec:
        raise ValueError(f"Config section '{section}:' not found in {cfg_path}")

    new_lines: list[str] = []
    missing = [(k, v) for k, v in updates.items() if k not in updated_keys]
    key_indent = "    " if subsection is not None else "  "
    for idx, line in enumerate(raw_lines):
        if idx == insert_idx and missing:
            if subsection is not None and sub_indent < 0:
                new_lines.append(f"  {subsection}:{eol}")
            for k, v in missing:
                new_lines.append(f"{key_indent}{k}: {_fmt_val(v)}{eol}")
        if idx not in delete_indices:
            new_lines.append(line)
    if insert_idx >= len(raw_lines) and missing:
        if subsection is not None and sub_indent < 0:
            new_lines.append(f"  {subsection}:{eol}")
        for k, v in missing:
            new_lines.append(f"{key_indent}{k}: {_fmt_val(v)}{eol}")

    rendered = "".join(new_lines)
    parsed_back = yaml.safe_load(rendered)
    if not isinstance(parsed_back, dict):
        raise ValueError(f"Refusing to write invalid YAML back to {cfg_path}")
    cfg_path.write_text(rendered, encoding="utf-8")


def save_risk_settings(path: str | Path, updates: dict[str, Any]) -> None:
    """Updates flat and nested risk settings + rr_ratio inside config.yaml while preserving comments."""
    nested_cl = updates.get("consecutive_losses")
    flat_risk = {
        k: v
        for k, v in updates.items()
        if k not in ("consecutive_losses", "rr_ratio", "daily_loss_limit_pct")
    }
    if isinstance(nested_cl, dict) and "max_losses" in nested_cl:
        flat_risk["max_consecutive_losses"] = int(nested_cl["max_losses"])
    if flat_risk:
        save_config_section(path, "risk", flat_risk, remove_keys=("daily_loss_limit_pct",))
    if isinstance(nested_cl, dict) and nested_cl:
        clean_cl = {
            k: v
            for k, v in nested_cl.items()
            if k not in ("lock_duration", "cooldown_minutes", "lock_reset_mode", "post_lock_mode", "post_lock_first_trade_lot")
        }
        save_config_section(
            path,
            "risk",
            clean_cl,
            subsection="consecutive_losses",
            remove_keys=("lock_duration", "cooldown_minutes", "lock_reset_mode", "post_lock_mode", "post_lock_first_trade_lot"),
        )
    if "rr_ratio" in updates:
        rr = float(updates["rr_ratio"])
        save_config_section(path, "trading", {"rr_ratio": rr})
        save_config_section(path, "strategy", {"rr_ratio": rr})
