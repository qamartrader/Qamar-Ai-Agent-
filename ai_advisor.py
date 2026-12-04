"""Qamar AI live market advisor with strict institutional safety validation."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

import requests

from strategy import (
    DualZone,
    LiquidityTrapStrategy,
    TrapSignal,
    _apply_level_to_level_tp_shave,
    aggregate_candles,
    is_fflc_chop,
)

PROJECT_ROOT = Path(__file__).resolve().parent

SYSTEM_PROMPT = """You are Qamar AI, an institutional XAU/USD (Gold) live execution analyst.
Analyze the multi-timeframe (1M, 5M, 15M, 30M, 1H) OHLC + half-wick zone snapshot carefully:
- Pure price action only: liquidity sweeps (V/A/W/M), Double Trap trendlines, Fake Retest traps, Break-and-Retest continuations, and Un-enticed reversals across 1M, 5M, 15M, 30M, or 1H.
- When candidate_signal is present and aligns with any clean 1M/5M/15M/30M/1H sweep, breakout, or reversal without an immediate opposite wall, prefer APPROVE so fast setups are not missed. Only return WAIT if there is a clear active trap or dangerous chop right at entry.
- When candidate_signal is null and you spot a clean high-probability BUY or SELL on 1M, 5M, 15M, 30M, or 1H, output BUY or SELL with tight valid SL (between min_sl_distance and max_sl_distance, max $5.00 risk on 0.01 lot) and TP (>= 1:2 to 1:5 R:R).

Reply ONLY with valid JSON matching:
{"action": "APPROVE"|"BUY"|"SELL"|"WAIT", "confidence": 0-100, "tp": number_or_null, "sl": number_or_null, "reason": "short summary"}"""


@dataclass(frozen=True)
class AIDecision:
    action: str  # "APPROVE" | "BUY" | "SELL" | "WAIT"
    confidence: int
    tp: float | None
    sl: float | None
    reason: str


def resolve_api_key(config: dict[str, Any], *, project_root: Path = PROJECT_ROOT) -> str:
    """Resolves Qamar AI API key from environment, local ai_key.txt, or config."""
    for env_name in ("NVIDIA_API_KEY", "QAMAR_AI_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val

    ai_cfg = config.get("ai", {})
    key_file_name = str(ai_cfg.get("key_file", "ai_key.txt")).strip()
    if key_file_name:
        key_path = Path(key_file_name)
        if not key_path.is_absolute():
            key_path = project_root / key_path
        if key_path.exists():
            try:
                file_val = key_path.read_text(encoding="utf-8").strip()
                if file_val:
                    return file_val
            except Exception:
                pass

    return str(ai_cfg.get("api_key", "")).strip()


def save_api_key(
    api_key: str,
    config: dict[str, Any],
    *,
    project_root: Path = PROJECT_ROOT,
) -> Path:
    """Saves an API key cleanly into the local ai_key.txt file."""
    cleaned = str(api_key).strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")
    key_file_name = str(config.get("ai", {}).get("key_file", "ai_key.txt")).strip() or "ai_key.txt"
    key_path = Path(key_file_name)
    if not key_path.is_absolute():
        key_path = project_root / key_path
    key_path.write_text(cleaned + "\n", encoding="utf-8")
    return key_path


def mask_api_key(api_key: str) -> str:
    cleaned = str(api_key or "").strip()
    if not cleaned:
        return "Not set"
    if len(cleaned) <= 10:
        return "***"
    return f"***...{cleaned[-4:]}"


class InvalidAIDecisionError(ValueError):
    """Raised when AI returns invalid or unparseable JSON."""


def parse_ai_decision(raw_text: str) -> AIDecision:
    """Extracts a strictly validated JSON trading decision from raw LLM output."""
    text = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if "```" in text:
        text = re.sub(r"```(?:json)?", "", text, flags=re.IGNORECASE).replace("```", "").strip()

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise InvalidAIDecisionError("AI reply did not contain JSON.")

    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise InvalidAIDecisionError(f"Invalid AI JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise InvalidAIDecisionError("AI JSON root must be an object.")
    if "action" not in data:
        raise InvalidAIDecisionError("AI JSON missing 'action' field.")

    raw_action = str(data.get("action", "")).strip().upper()
    if raw_action not in ("APPROVE", "BUY", "SELL", "WAIT"):
        raise InvalidAIDecisionError(f"Invalid AI action: {raw_action!r}")

    if "confidence" not in data or data.get("confidence") is None:
        raise InvalidAIDecisionError("AI JSON missing 'confidence' field.")
    try:
        conf = int(round(float(data.get("confidence"))))
    except (TypeError, ValueError) as exc:
        raise InvalidAIDecisionError("Invalid AI confidence value.") from exc
    conf = max(0, min(100, conf))

    def _opt_float(val: Any) -> float | None:
        if val is None or val == "":
            return None
        try:
            return round(float(val), 2)
        except (TypeError, ValueError):
            return None

    reason = str(data.get("reason", "")).strip().replace("\n", " ")[:100]
    return AIDecision(
        action=raw_action,
        confidence=conf,
        tp=_opt_float(data.get("tp")),
        sl=_opt_float(data.get("sl")),
        reason=reason or "ai-signal",
    )


def build_market_snapshot(
    config: dict[str, Any],
    strategy: Any,
    live_price: float,
    *,
    spread: float | None = None,
    candidate_signal: TrapSignal | None = None,
) -> dict[str, Any]:
    """Builds a compact structured OHLC + institutional zone snapshot for the AI model."""
    scfg = config.get("strategy", {})
    candles = list(getattr(getattr(strategy, "builder", None), "candles", []))
    last_idx = max(0, len(candles) - 1)
    recent = [
        {
            "t": c.timestamp.strftime("%H:%M"),
            "o": round(c.open, 2),
            "h": round(c.high, 2),
            "l": round(c.low, 2),
            "c": round(c.close, 2),
            "col": c.color,
        }
        for c in candles[-12:]
    ]

    mtf_bars: dict[str, list[dict[str, Any]]] = {}
    for mins, label in ((5, "5M"), (15, "15M"), (30, "30M"), (60, "1H")):
        agg = aggregate_candles(candles, mins)
        if agg:
            mtf_bars[label] = [
                {
                    "t": b.timestamp.strftime("%H:%M"),
                    "o": round(b.open, 2),
                    "h": round(b.high, 2),
                    "l": round(b.low, 2),
                    "c": round(b.close, 2),
                    "col": b.color,
                }
                for b in agg[-6:]
            ]

    zones_raw = list(getattr(strategy, "zones", []))
    zones = [
        {
            "kind": z.kind,
            "body": round(z.body_line, 2),
            "half_wick": round(z.half_wick, 2),
            "wick": round(z.wick_line, 2),
        }
        for z in zones_raw[-6:]
    ]

    lines_raw = list(getattr(strategy, "trendlines", []))
    trendlines = [
        {
            "kind": ln.kind,
            "projected_now": round(ln.value_at(last_idx), 2),
        }
        for ln in lines_raw[-4:]
    ]

    cand_dict = None
    if candidate_signal is not None:
        cand_dict = {
            "side": candidate_signal.side,
            "reason": candidate_signal.reason,
            "level": round(candidate_signal.level_price, 2),
            "tp": round(candidate_signal.tp, 2),
            "sl": round(candidate_signal.sl, 2),
        }

    return {
        "symbol": config.get("terminal", {}).get("symbol", "XAU/USD"),
        "live_price": round(float(live_price), 2),
        "spread": round(float(spread), 2) if spread is not None else None,
        "macro_tf": getattr(strategy, "macro_tf", "1M"),
        "bias": getattr(strategy, "bias", "range"),
        "pattern_note": getattr(strategy, "pattern_note", ""),
        "risk_bounds": {
            "min_sl_distance": float(scfg.get("min_sl_distance", 1.00)),
            "max_sl_distance": float(scfg.get("max_sl_distance", 5.00)),
            "rr_ratio": float(config.get("trading", {}).get("rr_ratio", scfg.get("rr_ratio", 3.0))),
            "level_tp_offset": float(scfg.get("level_tp_offset", 2.00)),
        },
        "recent_m1_candles": recent,
        "higher_timeframes": mtf_bars,
        "zones": zones,
        "trendlines": trendlines,
        "candidate_signal": cand_dict,
    }


class AIAdvisor:
    """Qamar AI live decision advisor (confirm/veto + bounded autonomous MTF entries)."""

    def __init__(self, config: dict[str, Any], *, project_root: Path = PROJECT_ROOT) -> None:
        self.config = config
        self.project_root = project_root
        ai_cfg = config.get("ai", {})
        self.base_url = str(
            ai_cfg.get("base_url", "https://integrate.api.nvidia.com/v1/chat/completions")
        ).strip()
        self.model = str(ai_cfg.get("model", "nvidia/nemotron-3.5-super-vl-120b-a12b")).strip()
        self.alt_model = str(ai_cfg.get("alt_model", "nvidia/nemotron-3.5-bolt-e4b")).strip()
        self.enable_thinking = bool(ai_cfg.get("enable_thinking", False))
        self.mode = str(ai_cfg.get("mode", "hybrid")).strip().lower()
        self.allow_autonomous_entries = bool(ai_cfg.get("allow_autonomous_entries", True))
        self.min_confidence = int(ai_cfg.get("min_confidence", 55))
        self.autonomous_min_confidence = int(ai_cfg.get("autonomous_min_confidence", 68))
        self.consult_cooldown_seconds = float(ai_cfg.get("consult_cooldown_seconds", 15))
        self.min_rr = float(ai_cfg.get("min_rr", 2.0))
        self.timeout_seconds = float(ai_cfg.get("timeout_seconds", 10))
        self.fail_open = bool(ai_cfg.get("fail_open", False))

        self.last_error: str | None = None
        self.last_summary: str = "Qamar AI idle"
        self._last_consulted_marker: tuple[int, datetime] | None = None
        self._last_consult_ts: float = 0.0

        self._tele_lock = threading.Lock()
        self._tele_total_calls: int = 0
        self._tele_success_calls: int = 0
        self._tele_timeout_errors: int = 0
        self._tele_invalid_json_errors: int = 0
        self._tele_decision_failures: int = 0
        self._tele_consecutive_failures: int = 0
        self._tele_latencies_ms: deque[float] = deque(maxlen=20)
        self._tele_last_latency_ms: float | None = None
        self._tele_api_connected: bool | None = None
        self._tele_primary_status: str = "UNVERIFIED"
        self._tele_secondary_status: str = "UNVERIFIED"
        self._tele_last_error_at: str = ""
        self._tele_last_success_at: str = ""
        self._tele_events: deque[dict[str, Any]] = deque(maxlen=50)

    def get_api_key(self) -> str:
        return resolve_api_key(self.config, project_root=self.project_root)

    def has_api_key(self) -> bool:
        return bool(self.get_api_key())

    def _record_telemetry(
        self,
        *,
        slot: str,
        ok: bool,
        latency_ms: float | None,
        err_kind: str = "",
        err_msg: str = "",
    ) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._tele_lock:
            self._tele_total_calls += 1
            if latency_ms is not None:
                self._tele_last_latency_ms = round(float(latency_ms), 1)
                self._tele_latencies_ms.append(float(latency_ms))
            was_failing = self._tele_consecutive_failures > 0 or self._tele_api_connected is False
            if ok:
                self._tele_success_calls += 1
                self._tele_consecutive_failures = 0
                self._tele_api_connected = True
                self._tele_last_success_at = now_iso
                if slot == "primary":
                    self._tele_primary_status = "OK"
                else:
                    self._tele_secondary_status = "OK"
                if was_failing:
                    self._tele_events.append(
                        {"timestamp": now_iso, "event": "ai_recovered", "model_slot": slot, "latency_ms": self._tele_last_latency_ms}
                    )
            else:
                self._tele_consecutive_failures += 1
                self._tele_decision_failures += 1
                self._tele_last_error_at = now_iso
                if err_kind == "TIMEOUT":
                    self._tele_timeout_errors += 1
                    self._tele_api_connected = False
                elif err_kind == "INVALID_JSON":
                    self._tele_invalid_json_errors += 1
                    self._tele_api_connected = True
                elif err_kind in ("NETWORK", "HTTP", "NO_KEY"):
                    self._tele_api_connected = False
                if slot == "primary":
                    self._tele_primary_status = err_kind or "ERROR"
                else:
                    self._tele_secondary_status = err_kind or "ERROR"
                self._tele_events.append(
                    {"timestamp": now_iso, "event": "ai_error", "model_slot": slot, "kind": err_kind, "error": err_msg[:140]}
                )

    def probe_connectivity(self, timeout_s: float = 4.0) -> dict[str, Any]:
        """Lightweight API connectivity check without modifying strategy or forcing trade entries."""
        api_key = self.get_api_key()
        if not api_key:
            with self._tele_lock:
                self._tele_api_connected = False
                self._tele_primary_status = "NO_KEY"
            return {"connected": False, "reason": "API key missing", "latency_ms": None}
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            models_url = base[: -len("/chat/completions")] + "/models"
        else:
            models_url = base + "/models"
        headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
        t0 = time.perf_counter()
        try:
            resp = requests.get(models_url, headers=headers, timeout=max(1.0, float(timeout_s)))
            lat = round((time.perf_counter() - t0) * 1000.0, 1)
            if resp.status_code < 400:
                model_ids: set[str] = set()
                try:
                    payload = resp.json()
                    for item in payload.get("data", []) or []:
                        if isinstance(item, dict) and item.get("id"):
                            model_ids.add(str(item["id"]))
                except Exception:
                    pass
                now_iso = datetime.now().isoformat(timespec="seconds")
                with self._tele_lock:
                    was_down = self._tele_api_connected is False
                    self._tele_api_connected = True
                    self._tele_last_latency_ms = lat
                    self._tele_latencies_ms.append(lat)
                    self._tele_last_success_at = now_iso
                    if not model_ids or self.model in model_ids:
                        if self._tele_primary_status == "UNVERIFIED":
                            self._tele_primary_status = "OK"
                    else:
                        self._tele_primary_status = "MISSING_MODEL"
                    if self.alt_model:
                        if not model_ids or self.alt_model in model_ids:
                            if self._tele_secondary_status == "UNVERIFIED":
                                self._tele_secondary_status = "OK"
                        else:
                            self._tele_secondary_status = "MISSING_MODEL"
                    if was_down:
                        self._tele_consecutive_failures = 0
                        self._tele_events.append({"timestamp": now_iso, "event": "ai_probe_recovered", "latency_ms": lat})
                return {"connected": True, "latency_ms": lat, "models_found": len(model_ids)}
            msg = f"HTTP {resp.status_code}"
            now_iso = datetime.now().isoformat(timespec="seconds")
            with self._tele_lock:
                self._tele_api_connected = False
                self._tele_last_latency_ms = lat
                self._tele_last_error_at = now_iso
                self._tele_events.append({"timestamp": now_iso, "event": "ai_probe_error", "error": msg})
            return {"connected": False, "reason": msg, "latency_ms": lat}
        except requests.Timeout as exc:
            lat = round((time.perf_counter() - t0) * 1000.0, 1)
            self._record_telemetry(slot="primary", ok=False, latency_ms=lat, err_kind="TIMEOUT", err_msg=str(exc))
            return {"connected": False, "reason": f"Timeout ({exc})", "latency_ms": lat}
        except Exception as exc:
            lat = round((time.perf_counter() - t0) * 1000.0, 1)
            self._record_telemetry(slot="primary", ok=False, latency_ms=lat, err_kind="NETWORK", err_msg=str(exc))
            return {"connected": False, "reason": str(exc), "latency_ms": lat}

    def telemetry_snapshot(self) -> dict[str, Any]:
        """Thread-safe AI telemetry snapshot consumed by SelfAuditEngine."""
        with self._tele_lock:
            lats = list(self._tele_latencies_ms)
            avg_lat = round(sum(lats) / len(lats), 1) if lats else None
            tot = self._tele_total_calls
            fail_rate = round((self._tele_decision_failures / tot) * 100.0, 1) if tot > 0 else 0.0
            return {
                "has_api_key": self.has_api_key(),
                "primary_model": self.model,
                "primary_status": self._tele_primary_status if self.has_api_key() else "NO_KEY",
                "secondary_model": self.alt_model,
                "secondary_status": self._tele_secondary_status if self.has_api_key() else "NO_KEY",
                "api_connected": self._tele_api_connected if self.has_api_key() else False,
                "last_latency_ms": self._tele_last_latency_ms,
                "avg_latency_ms": avg_lat,
                "total_calls": tot,
                "success_calls": self._tele_success_calls,
                "timeout_errors": self._tele_timeout_errors,
                "invalid_json_errors": self._tele_invalid_json_errors,
                "decision_failures": self._tele_decision_failures,
                "failure_rate_pct": fail_rate,
                "consecutive_failures": self._tele_consecutive_failures,
                "last_error": self.last_error,
                "last_error_at": self._tele_last_error_at,
                "last_success_at": self._tele_last_success_at,
                "fail_open": self.fail_open,
                "recent_events": list(self._tele_events)[-10:],
            }

    def _call_model(self, model_name: str, api_key: str, snapshot: dict[str, Any]) -> AIDecision:
        slot = "secondary" if (self.alt_model and model_name == self.alt_model) else "primary"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(snapshot, separators=(",", ":"))},
            ],
            "temperature": 0.1,
            "top_p": 0.9,
            "max_tokens": 400 if not self.enable_thinking else 2048,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": self.enable_thinking},
        }
        t0 = time.perf_counter()
        try:
            resp = requests.post(self.base_url, headers=headers, json=payload, timeout=self.timeout_seconds)
            resp.raise_for_status()
            body = resp.json()
            choices = body.get("choices") or []
            if not choices:
                raise ValueError("Empty AI choices.")
            msg = choices[0].get("message", {}) or {}
            content = msg.get("content") or msg.get("reasoning_content") or ""
            dec = parse_ai_decision(str(content))
            self._record_telemetry(slot=slot, ok=True, latency_ms=(time.perf_counter() - t0) * 1000.0)
            return dec
        except requests.Timeout as exc:
            self._record_telemetry(
                slot=slot,
                ok=False,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                err_kind="TIMEOUT",
                err_msg=str(exc),
            )
            raise
        except InvalidAIDecisionError as exc:
            self._record_telemetry(
                slot=slot,
                ok=False,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                err_kind="INVALID_JSON",
                err_msg=str(exc),
            )
            raise
        except requests.RequestException as exc:
            self._record_telemetry(
                slot=slot,
                ok=False,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                err_kind="NETWORK",
                err_msg=str(exc),
            )
            raise
        except Exception as exc:
            self._record_telemetry(
                slot=slot,
                ok=False,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                err_kind="ERROR",
                err_msg=str(exc),
            )
            raise

    def consult(self, snapshot: dict[str, Any]) -> AIDecision:
        api_key = self.get_api_key()
        if not api_key:
            raise RuntimeError("Missing Qamar AI API key")
        try:
            decision = self._call_model(self.model, api_key, snapshot)
            self.last_error = None
            return decision
        except (requests.RequestException, ValueError):
            if self.alt_model and self.alt_model != self.model:
                decision = self._call_model(self.alt_model, api_key, snapshot)
                self.last_error = None
                return decision
            raise

    def _validate_autonomous_signal(
        self,
        decision: AIDecision,
        strategy: Any,
        live_price: float,
    ) -> tuple[TrapSignal | None, str]:
        side = decision.action.lower()
        if side not in ("buy", "sell"):
            return None, "non-directional"

        if decision.sl is None:
            return None, "missing-sl"

        scfg = self.config.get("strategy", {})
        min_sl = float(scfg.get("min_sl_distance", 1.00))
        max_sl = float(scfg.get("max_sl_distance", 5.00))
        rr_ratio = float(
            getattr(
                strategy,
                "rr_ratio",
                self.config.get("trading", {}).get("rr_ratio", scfg.get("rr_ratio", 3.0)),
            )
        )
        tp_offset = float(scfg.get("level_tp_offset", 2.00))
        swift_c = int(scfg.get("swift_exit_candles", 3))
        stag_c = int(scfg.get("stagnation_exit_candles", 4))

        entry = float(live_price)
        sl = round(float(decision.sl), 2)
        sl_dist = (entry - sl) if side == "buy" else (sl - entry)
        if sl_dist < min_sl or sl_dist > max_sl:
            return None, f"sl-out-of-bounds({sl_dist:.2f})"

        tp = decision.tp
        if tp is not None:
            tp_val = round(float(tp), 2)
            tp_dist = (tp_val - entry) if side == "buy" else (entry - tp_val)
            if tp_dist <= 0 or (tp_dist / sl_dist) < self.min_rr:
                tp = None
        if tp is None:
            tp = round(entry + sl_dist * rr_ratio, 2) if side == "buy" else round(entry - sl_dist * rr_ratio, 2)

        candles = list(getattr(getattr(strategy, "builder", None), "candles", []))
        setup_idx = max(0, len(candles) - 1)
        clean_reason = re.sub(r"[^a-zA-Z0-9_\- ]", "", decision.reason).strip()[:36] or "qamar-ai-setup"
        sig = TrapSignal(
            side=side,
            level_kind="ai",
            level_price=round(entry, 2),
            setup_idx=setup_idx,
            tp=round(float(tp), 2),
            sl=sl,
            reason=f"qamar-ai-{side}({decision.confidence}%)-{clean_reason}",
            swift_exit_candles=swift_c,
            stagnation_exit_candles=stag_c,
        )
        zones: list[DualZone] = list(getattr(strategy, "zones", []))
        if tp_offset > 0 and zones:
            sig = _apply_level_to_level_tp_shave(sig, zones, entry, level_tp_offset=tp_offset)
        return sig, "ok"

    def evaluate(
        self,
        strategy: Any,
        live_price: float,
        candidate_signal: TrapSignal | None,
        *,
        spread: float | None = None,
    ) -> tuple[TrapSignal | None, dict[str, Any]]:
        """
        Consults Qamar AI when enabled:
          - If candidate_signal exists: Qamar AI confirms or vetoes it.
          - If candidate_signal is None & allow_autonomous_entries=True: evaluates M1/M5/M15/M30/1H snapshots.
        """
        candles = list(getattr(getattr(strategy, "builder", None), "candles", []))
        if live_price is None or live_price <= 0 or len(candles) < 2:
            self.last_summary = "Missing live market data"
            return None, {"status": "wait", "reason": "missing-market-data"}

        if not self.has_api_key():
            with self._tele_lock:
                self._tele_api_connected = False
                self._tele_primary_status = "NO_KEY"
            if not self.fail_open:
                self.last_summary = "Qamar AI offline hai — trade ruka hai"
                return None, {
                    "status": "no-key",
                    "fail_open": False,
                    "reason": "Qamar AI offline hai — trade ruka hai (API key missing)",
                }
            self.last_summary = "Qamar AI key missing (fail-open)"
            return candidate_signal, {"status": "no-key", "fail_open": True, "reason": "Qamar AI key missing"}

        now_mono = time.monotonic()
        if candidate_signal is None:
            if not self.allow_autonomous_entries or len(candles) < 6:
                return None, {"status": "skip", "reason": "insufficient-candles"}
            higher_clean = any(
                len(agg := aggregate_candles(candles, tf)) >= 4 and not is_fflc_chop(agg, min_window=4)
                for tf in (5, 15, 30, 60)
            )
            if is_fflc_chop(candles, min_window=4) and not higher_clean:
                return None, {"status": "skip", "reason": "fflc-chop"}
            note = getattr(strategy, "pattern_note", "")
            if note in ("W-wait", "M-wait", "3rd-test-wait", "late-sec-wait"):
                return None, {"status": "skip", "reason": note}
            marker = (len(candles), candles[-1].timestamp)
            cooldown_elapsed = (
                self.consult_cooldown_seconds > 0
                and self._last_consult_ts > 0
                and (now_mono - self._last_consult_ts) >= self.consult_cooldown_seconds
            )
            if marker == self._last_consulted_marker and not cooldown_elapsed:
                return None, {"status": "cached", "reason": "already-consulted-candle"}
            self._last_consulted_marker = marker
            self._last_consult_ts = now_mono
        elif candles:
            self._last_consulted_marker = (len(candles), candles[-1].timestamp)
            self._last_consult_ts = now_mono

        snapshot = build_market_snapshot(
            self.config,
            strategy,
            live_price,
            spread=spread,
            candidate_signal=candidate_signal,
        )
        try:
            decision = self.consult(snapshot)
        except InvalidAIDecisionError as exc:
            self.last_error = str(exc)
            self.last_summary = "Qamar AI invalid JSON rejected"
            return None, {"status": "invalid-json", "reason": str(exc)}
        except Exception as exc:
            self.last_error = str(exc)
            if not self.fail_open:
                self.last_summary = "Qamar AI offline hai — trade ruka hai"
                return None, {
                    "status": "error",
                    "fail_open": False,
                    "reason": f"Qamar AI offline hai — trade ruka hai ({type(exc).__name__})",
                }
            self.last_summary = f"Qamar AI offline ({type(exc).__name__})"
            return candidate_signal, {"status": "error", "fail_open": True, "reason": str(exc)}

        if candidate_signal is not None:
            cand_dir = candidate_signal.side.upper()
            ok_dir = decision.action == "APPROVE" or decision.action == cand_dir
            if not ok_dir or decision.confidence < self.min_confidence:
                self.last_summary = f"Qamar AI veto ({decision.confidence}%)"
                return None, {
                    "status": "vetoed",
                    "action": decision.action,
                    "confidence": decision.confidence,
                    "reason": decision.reason,
                }
            self.last_summary = f"Qamar AI ok ({decision.confidence}%)"
            updated = TrapSignal(
                side=candidate_signal.side,
                level_kind=candidate_signal.level_kind,
                level_price=candidate_signal.level_price,
                setup_idx=candidate_signal.setup_idx,
                tp=candidate_signal.tp,
                sl=candidate_signal.sl,
                reason=f"{candidate_signal.reason}+ai({decision.confidence}%)",
                swift_exit_candles=candidate_signal.swift_exit_candles,
                stagnation_exit_candles=candidate_signal.stagnation_exit_candles,
            )
            return updated, {
                "status": "approved",
                "action": decision.action,
                "confidence": decision.confidence,
                "reason": decision.reason,
            }

        # Autonomous Qamar AI entry path (candidate_signal was None)
        if decision.action not in ("BUY", "SELL") or decision.confidence < self.autonomous_min_confidence:
            self.last_summary = f"Qamar AI wait ({decision.confidence}%)"
            return None, {
                "status": "wait",
                "action": decision.action,
                "confidence": decision.confidence,
                "reason": decision.reason,
            }

        sig, check_msg = self._validate_autonomous_signal(decision, strategy, live_price)
        if sig is None:
            self.last_summary = f"Qamar AI rejected ({check_msg})"
            return None, {
                "status": "rejected-bounds",
                "action": decision.action,
                "confidence": decision.confidence,
                "reason": check_msg,
            }
        self.last_summary = f"Qamar AI {sig.side.upper()} ({decision.confidence}%)"
        return sig, {
            "status": "ai-entry",
            "action": decision.action,
            "confidence": decision.confidence,
            "reason": decision.reason,
        }
