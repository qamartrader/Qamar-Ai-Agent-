"""Qamar AI agent FX — Non-blocking Self-Audit Engine (AI, System, Trade & Risk Health Monitors)."""

from __future__ import annotations

from collections import deque
import ctypes
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import socket
import threading
import time
from typing import Any, Callable

STATUS_HEALTHY = "HEALTHY"
STATUS_WARNING = "WARNING"
STATUS_CRITICAL = "CRITICAL"
STATUS_OFFLINE = "OFFLINE"

_SEVERITY_RANK = {
    STATUS_HEALTHY: 0,
    STATUS_WARNING: 1,
    STATUS_OFFLINE: 2,
    STATUS_CRITICAL: 3,
}


def _worse_status(a: str, b: str) -> str:
    return a if _SEVERITY_RANK.get(a, 0) >= _SEVERITY_RANK.get(b, 0) else b


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _FileTime(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", ctypes.c_ulong),
        ("dwHighDateTime", ctypes.c_ulong),
    ]


def _ft_to_int(ft: _FileTime) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


class _OSMetricsReader:
    """Reads real CPU, RAM, and disk metrics using stdlib + Win32 APIs / Linux /proc (no external deps)."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = Path(project_root)
        self._prev_cpu_sample: tuple[int, int, int] | None = None
        self._prev_proc_cpu: tuple[int, int] | None = None

    @staticmethod
    def parse_proc_stat_cpu(text: str) -> tuple[int, int] | None:
        """Extracts (idle_jiffies, total_jiffies) from Linux /proc/stat first 'cpu ' line."""
        for line in str(text or "").splitlines():
            if line.startswith("cpu "):
                parts = line.split()[1:]
                nums: list[int] = []
                for p in parts[:8]:
                    try:
                        nums.append(int(p))
                    except ValueError:
                        return None
                if len(nums) >= 4:
                    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                    total = sum(nums)
                    return (idle, total)
        return None

    @staticmethod
    def parse_proc_meminfo(text: str) -> tuple[float, float, float] | None:
        """Parses Linux /proc/meminfo into (ram_used_pct, available_mb, total_mb)."""
        kb: dict[str, int] = {}
        for line in str(text or "").splitlines():
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            tok = rest.strip().split()
            if not tok:
                continue
            try:
                kb[key.strip()] = int(tok[0])
            except ValueError:
                continue
        total_kb = kb.get("MemTotal", 0)
        if total_kb <= 0:
            return None
        avail_kb = kb.get("MemAvailable")
        if avail_kb is None:
            avail_kb = kb.get("MemFree", 0) + kb.get("Buffers", 0) + kb.get("Cached", 0)
        used_kb = max(0, total_kb - max(0, avail_kb))
        pct = round(min(100.0, max(0.0, (used_kb / float(total_kb)) * 100.0)), 1)
        avail_mb = round(max(0, avail_kb) / 1024.0, 1)
        total_mb = round(total_kb / 1024.0, 1)
        return pct, avail_mb, total_mb

    def read_cpu_pct(self) -> float | None:
        if os.name != "nt":
            proc_stat = Path("/proc/stat")
            if proc_stat.is_file():
                try:
                    cur = self.parse_proc_stat_cpu(proc_stat.read_text(encoding="utf-8", errors="replace"))
                    if cur is not None:
                        prev = self._prev_proc_cpu
                        self._prev_proc_cpu = cur
                        if prev is not None:
                            d_total = cur[1] - prev[1]
                            d_idle = cur[0] - prev[0]
                            if d_total > 0:
                                busy = max(0, d_total - max(0, d_idle))
                                return round(min(100.0, max(0.0, (busy / float(d_total)) * 100.0)), 1)
                        return None
                except Exception:
                    pass
            try:
                load1 = os.getloadavg()[0]
                cpus = os.cpu_count() or 1
                return round(min(100.0, max(0.0, (load1 / float(cpus)) * 100.0)), 1)
            except Exception:
                return None
        try:
            idle_ft, kernel_ft, user_ft = _FileTime(), _FileTime(), _FileTime()
            ok = ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle_ft),
                ctypes.byref(kernel_ft),
                ctypes.byref(user_ft),
            )
            if not ok:
                return None
            idle = _ft_to_int(idle_ft)
            kernel = _ft_to_int(kernel_ft)
            user = _ft_to_int(user_ft)
            prev = self._prev_cpu_sample
            self._prev_cpu_sample = (idle, kernel, user)
            if prev is None:
                return None
            d_idle = idle - prev[0]
            d_total = (kernel - prev[1]) + (user - prev[2])
            if d_total <= 0:
                return None
            busy = max(0, d_total - max(0, d_idle))
            return round(min(100.0, max(0.0, (busy / float(d_total)) * 100.0)), 1)
        except Exception:
            return None

    def read_ram(self) -> tuple[float | None, float | None, float | None]:
        """Returns (ram_used_pct, available_mb, total_mb)."""
        if os.name == "nt":
            try:
                mem = _MemoryStatusEx()
                mem.dwLength = ctypes.sizeof(_MemoryStatusEx)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                    total_mb = round(mem.ullTotalPhys / (1024.0 * 1024.0), 1)
                    avail_mb = round(mem.ullAvailPhys / (1024.0 * 1024.0), 1)
                    pct = round(float(mem.dwMemoryLoad), 1)
                    return pct, avail_mb, total_mb
            except Exception:
                return None, None, None
        else:
            meminfo = Path("/proc/meminfo")
            if meminfo.is_file():
                try:
                    parsed = self.parse_proc_meminfo(meminfo.read_text(encoding="utf-8", errors="replace"))
                    if parsed is not None:
                        return parsed
                except Exception:
                    return None, None, None
        return None, None, None

    def read_disk_free_gb(self) -> tuple[float | None, float | None]:
        """Returns (free_gb, used_pct)."""
        try:
            usage = shutil.disk_usage(self.project_root)
            free_gb = round(usage.free / (1024.0 ** 3), 2)
            used_pct = round((usage.used / float(usage.total)) * 100.0, 1) if usage.total > 0 else None
            return free_gb, used_pct
        except Exception:
            return None, None


def default_internet_probe(timeout_s: float = 2.0) -> bool:
    """Lightweight TCP reachability check to public DNS hosts (non-blocking w.r.t trading loop)."""
    for host in ("1.1.1.1", "8.8.8.8"):
        try:
            with socket.create_connection((host, 53), timeout=float(timeout_s)):
                return True
        except OSError:
            continue
    return False


class AIHealthMonitor:
    """Evaluates Qamar AI models, API connectivity, latency, JSON validity, and Voice AI health."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self._error_count = 0
        self._last_tele_err_total = 0
        self._last_tele_voice_err_total = 0
        self._history: deque[dict[str, Any]] = deque(maxlen=40)
        self._last_status: str | None = None

    def check(
        self,
        *,
        ai_advisor: Any,
        voice: Any = None,
        ai_enabled: bool = True,
        probe_result: dict[str, Any] | None = None,
        now_iso: str,
    ) -> dict[str, Any]:
        sa = self.config.get("self_audit", {})
        lat_warn = float(sa.get("ai_latency_warn_ms", 5000.0))
        fail_warn = int(sa.get("ai_failure_warn_count", 2))
        fail_crit = int(sa.get("ai_failure_critical_count", 4))

        tele = ai_advisor.telemetry_snapshot() if hasattr(ai_advisor, "telemetry_snapshot") else {}
        voice_tele = voice.get_voice_ai_telemetry() if (voice is not None and hasattr(voice, "get_voice_ai_telemetry")) else {}

        err_total = int(tele.get("decision_failures", 0) or 0)
        voice_err_total = int(voice_tele.get("llm_error_count", 0) or 0)
        if err_total > self._last_tele_err_total:
            self._error_count += (err_total - self._last_tele_err_total)
            self._last_tele_err_total = err_total
        if voice_err_total > self._last_tele_voice_err_total:
            self._error_count += (voice_err_total - self._last_tele_voice_err_total)
            self._last_tele_voice_err_total = voice_err_total

        has_key = bool(tele.get("has_api_key", False))
        api_conn = tele.get("api_connected")
        prim_st = str(tele.get("primary_status", "UNVERIFIED"))
        sec_st = str(tele.get("secondary_status", "UNVERIFIED"))
        consec_fail = int(tele.get("consecutive_failures", 0) or 0)
        timeouts = int(tele.get("timeout_errors", 0) or 0)
        bad_json = int(tele.get("invalid_json_errors", 0) or 0)
        last_lat = tele.get("last_latency_ms")
        avg_lat = tele.get("avg_latency_ms")
        fail_rate = float(tele.get("failure_rate_pct", 0.0) or 0.0)
        fail_open = bool(tele.get("fail_open", False))

        warnings: list[str] = []
        status = STATUS_HEALTHY
        block_ai_entries = False

        if not ai_enabled:
            status = STATUS_OFFLINE
            warnings.append("Qamar AI Advisor is turned OFF.")
        elif not has_key:
            status = STATUS_OFFLINE
            block_ai_entries = not fail_open
            warnings.append("AI API key is missing.")
        elif api_conn is False or consec_fail >= fail_crit or prim_st == "MISSING_MODEL":
            status = STATUS_OFFLINE if api_conn is False else STATUS_CRITICAL
            block_ai_entries = not fail_open
            reason = tele.get("last_error") or (probe_result or {}).get("reason") or prim_st
            warnings.append(f"AI offline / failing repeatedly ({reason}).")
        elif api_conn is None:
            # Never mark unverified connectivity as HEALTHY
            status = STATUS_WARNING
            warnings.append("AI API connectivity has not been verified yet.")

        if ai_enabled and has_key:
            if prim_st in ("TIMEOUT", "NETWORK", "ERROR") and status != STATUS_OFFLINE:
                status = _worse_status(status, STATUS_CRITICAL if sec_st != "OK" else STATUS_WARNING)
                warnings.append(f"Primary AI issue ({prim_st}); fallback={sec_st}.")
                if sec_st != "OK" and not fail_open:
                    block_ai_entries = True
            if sec_st in ("MISSING_MODEL", "ERROR", "TIMEOUT", "NETWORK"):
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"Secondary AI model issue ({sec_st}).")
            if timeouts > 0 and consec_fail > 0:
                status = _worse_status(status, STATUS_WARNING if consec_fail < fail_crit else STATUS_CRITICAL)
                warnings.append(f"API timeout errors detected ({timeouts}).")
            if bad_json > 0 and prim_st == "INVALID_JSON":
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"Invalid AI JSON responses recorded ({bad_json}).")
            if consec_fail >= fail_warn and consec_fail < fail_crit:
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"Repeated AI failures: {consec_fail} in a row.")
            lat_check = avg_lat if avg_lat is not None else last_lat
            if lat_check is not None and float(lat_check) > lat_warn:
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"High AI latency ({float(lat_check):.0f}ms > {lat_warn:.0f}ms).")
            elif fail_rate >= 30.0 and int(tele.get("total_calls", 0) or 0) >= 3:
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"Elevated AI failure frequency ({fail_rate:.0f}%).")

        v_st = str(voice_tele.get("voice_ai_status", "IDLE"))
        if v_st == "ERROR":
            status = _worse_status(status, STATUS_WARNING)
            warnings.append(f"Voice AI error: {voice_tele.get('last_llm_error') or 'LLM issue'}")
        if int(voice_tele.get("tts_recent_missed", 0) or 0) > 0:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append(f"Voice TTS missed chunks ({voice_tele.get('tts_recent_missed')}).")

        if self._last_status in (STATUS_OFFLINE, STATUS_CRITICAL, STATUS_WARNING) and status == STATUS_HEALTHY:
            self._history.append({"timestamp": now_iso, "event": "ai_recovered", "from": self._last_status})
        elif status != self._last_status and status in (STATUS_OFFLINE, STATUS_CRITICAL):
            self._history.append({"timestamp": now_iso, "event": f"ai_{status.lower()}", "warnings": list(warnings)})
        self._last_status = status

        diagnostics = {
            "ai_enabled": ai_enabled,
            "has_api_key": has_key,
            "api_connected": api_conn,
            "primary_model": tele.get("primary_model", ""),
            "primary_status": prim_st,
            "secondary_model": tele.get("secondary_model", ""),
            "secondary_status": sec_st,
            "last_latency_ms": last_lat,
            "avg_latency_ms": avg_lat,
            "timeout_errors": timeouts,
            "invalid_json_errors": bad_json,
            "decision_failures": err_total,
            "failure_rate_pct": fail_rate,
            "consecutive_failures": consec_fail,
            "voice_ai_status": v_st,
            "voice_latency_ms": voice_tele.get("last_llm_latency_ms"),
            "tts_missed_recent": voice_tele.get("tts_recent_missed", 0),
            "block_ai_entries": block_ai_entries,
            "last_success_at": tele.get("last_success_at", ""),
            "last_error": tele.get("last_error") or "",
        }
        return {
            "name": "AI HEALTH",
            "status": status,
            "last_check": now_iso,
            "error_count": self._error_count,
            "warnings": warnings,
            "diagnostics": diagnostics,
            "history": list(self._history)[-8:],
        }


class SystemHealthMonitor:
    """Monitors OS CPU/RAM/disk, uptime, worker thread health, internet, and Exness browser/Playwright status."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        project_root: Path,
        started_mono: float,
        internet_probe_fn: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config
        self.project_root = Path(project_root)
        self.started_mono = started_mono
        self._os = _OSMetricsReader(self.project_root)
        self._internet_probe_fn = internet_probe_fn or default_internet_probe
        self._last_internet_ok: bool | None = None
        self._last_internet_mono: float = 0.0
        self._app_exceptions: int = 0
        self._last_exception: str = ""
        self._last_cpu_pct: float | None = None
        self._history: deque[dict[str, Any]] = deque(maxlen=40)
        self._last_status: str | None = None
        self._was_browser_down: bool = False
        self._was_net_down: bool = False

    def record_exception(self, exc: Any) -> None:
        self._app_exceptions += 1
        self._last_exception = f"{type(exc).__name__}: {exc}"[:160]

    def check(
        self,
        *,
        terminal: Any,
        agent_running: bool,
        worker_alive: bool | None,
        now_iso: str,
        force_internet_probe: bool = False,
    ) -> dict[str, Any]:
        sa = self.config.get("self_audit", {})
        cpu_warn = float(sa.get("cpu_warn_pct", 85.0))
        cpu_crit = float(sa.get("cpu_critical_pct", 95.0))
        ram_warn = float(sa.get("ram_warn_pct", 85.0))
        ram_crit = float(sa.get("ram_critical_pct", 95.0))
        min_disk = float(sa.get("disk_min_free_gb", 1.0))
        net_iv = max(2.0, float(sa.get("internet_check_interval_seconds", 15.0)))

        cpu_sample = self._os.read_cpu_pct()
        if cpu_sample is not None:
            self._last_cpu_pct = cpu_sample
        cpu_pct = self._last_cpu_pct
        ram_pct, ram_avail_mb, ram_total_mb = self._os.read_ram()
        disk_free_gb, disk_used_pct = self._os.read_disk_free_gb()
        uptime_s = round(max(0.0, time.monotonic() - self.started_mono), 1)

        now_m = time.monotonic()
        if force_internet_probe or self._last_internet_ok is None or (now_m - self._last_internet_mono) >= net_iv:
            self._last_internet_mono = now_m
            try:
                net_ok = bool(self._internet_probe_fn())
            except Exception:
                net_ok = False
            if self._was_net_down and net_ok:
                self._history.append({"timestamp": now_iso, "event": "internet_recovered"})
            self._was_net_down = not net_ok
            self._last_internet_ok = net_ok

        browser_conn = getattr(terminal, "last_browser_connected", None) if terminal is not None else None
        browser_err = getattr(terminal, "last_browser_error", None) if terminal is not None else None
        disconnect_cnt = int(getattr(terminal, "browser_disconnect_count", 0) or 0) if terminal is not None else 0
        pos_readable = bool(getattr(terminal, "last_positions_readable", True)) if terminal is not None else False

        warnings: list[str] = []
        status = STATUS_HEALTHY
        err_cnt = self._app_exceptions + disconnect_cnt

        if self._last_internet_ok is False:
            status = STATUS_CRITICAL
            err_cnt += 1
            warnings.append("Internet connectivity interrupted.")
        elif self._last_internet_ok is None:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append("Internet reachability not yet verified.")

        if agent_running:
            if worker_alive is False:
                status = STATUS_CRITICAL
                err_cnt += 1
                warnings.append("Main agent worker thread stopped unexpectedly.")
            if browser_conn is False:
                status = STATUS_CRITICAL
                self._was_browser_down = True
                warnings.append(f"Exness browser disconnected ({browser_err or 'connection lost'}).")
            elif browser_conn is None:
                status = _worse_status(status, STATUS_WARNING)
                warnings.append("Playwright browser connection status not yet verified.")
            else:
                if self._was_browser_down:
                    self._history.append({"timestamp": now_iso, "event": "browser_recovered"})
                self._was_browser_down = False
            if not pos_readable:
                status = _worse_status(status, STATUS_WARNING)
                warnings.append("Exness DOM panel not readable.")
        else:
            if browser_conn is False:
                status = _worse_status(status, STATUS_WARNING)
                warnings.append("Agent stopped / Exness browser disconnected.")
            elif browser_conn is None:
                status = _worse_status(status, STATUS_WARNING)
                warnings.append("Agent stopped — browser connection idle.")

        if cpu_pct is None:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append("CPU reading warming up (unverified).")
        elif cpu_pct >= cpu_crit:
            status = _worse_status(status, STATUS_CRITICAL)
            warnings.append(f"Critical CPU usage ({cpu_pct:.1f}% >= {cpu_crit:.0f}%).")
        elif cpu_pct >= cpu_warn:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append(f"High CPU usage ({cpu_pct:.1f}% >= {cpu_warn:.0f}%).")

        if ram_pct is None:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append("RAM metrics unavailable.")
        elif ram_pct >= ram_crit:
            status = _worse_status(status, STATUS_CRITICAL)
            warnings.append(f"Critical RAM usage ({ram_pct:.1f}% >= {ram_crit:.0f}%).")
        elif ram_pct >= ram_warn:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append(f"High RAM usage ({ram_pct:.1f}% >= {ram_warn:.0f}%).")

        if disk_free_gb is not None and disk_free_gb < min_disk:
            status = _worse_status(status, STATUS_CRITICAL if disk_free_gb < 0.3 else STATUS_WARNING)
            warnings.append(f"Low disk space ({disk_free_gb:.2f} GB free < {min_disk:.1f} GB).")

        if self._app_exceptions > 0:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append(f"Application exceptions recorded ({self._app_exceptions}: {self._last_exception}).")

        if self._last_status in (STATUS_CRITICAL, STATUS_WARNING, STATUS_OFFLINE) and status == STATUS_HEALTHY:
            self._history.append({"timestamp": now_iso, "event": "system_recovered", "from": self._last_status})
        self._last_status = status

        diagnostics = {
            "cpu_pct": cpu_pct,
            "ram_pct": ram_pct,
            "ram_avail_mb": ram_avail_mb,
            "ram_total_mb": ram_total_mb,
            "disk_free_gb": disk_free_gb,
            "disk_used_pct": disk_used_pct,
            "uptime_seconds": uptime_s,
            "python_pid": os.getpid(),
            "agent_running": agent_running,
            "worker_alive": worker_alive,
            "internet_ok": self._last_internet_ok,
            "browser_connected": browser_conn,
            "browser_disconnect_count": disconnect_cnt,
            "browser_error": browser_err or "",
            "last_page_change": getattr(terminal, "last_page_change", "") if terminal is not None else "",
            "app_exceptions": self._app_exceptions,
            "last_exception": self._last_exception,
        }
        return {
            "name": "SYSTEM HEALTH",
            "status": status,
            "last_check": now_iso,
            "error_count": err_cnt,
            "warnings": warnings,
            "diagnostics": diagnostics,
            "history": list(self._history)[-8:],
        }


class TradeHealthMonitor:
    """Monitors broker sync, TP/SL protection, duplicate orders, slippage, spread, and journal integrity."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self._history: deque[dict[str, Any]] = deque(maxlen=40)
        self._had_discrepancy = False
        self._last_status: str | None = None

    def check(
        self,
        *,
        terminal: Any,
        engine: Any,
        learning_journal: Any,
        open_positions: list[dict[str, Any]],
        spread: float | None,
        agent_running: bool,
        now_iso: str,
    ) -> dict[str, Any]:
        max_spread = float(self.config.get("trading", {}).get("max_spread", 0.60) or 0.0)
        max_pos = int(self.config.get("risk", {}).get("max_open_positions", 1))
        live_mode = bool(getattr(terminal, "is_live_terminal", False)) if terminal is not None else False
        browser_conn = getattr(terminal, "last_browser_connected", None) if terminal is not None else None
        pos_readable = bool(getattr(terminal, "last_positions_readable", True)) if terminal is not None else False
        pos_err = getattr(terminal, "last_positions_error", None) if terminal is not None else None

        eng_tele = engine.trade_telemetry_snapshot() if hasattr(engine, "trade_telemetry_snapshot") else {}
        exec_fails = int(eng_tele.get("exec_failures_count", 0) or 0)
        dup_blocked = int(eng_tele.get("duplicate_attempts", 0) or 0)
        tp_sl_miss_hist = int(eng_tele.get("tp_sl_missing_count", 0) or 0)
        unverified_halt = bool(eng_tele.get("broker_unverified_halt", False))
        last_slip = eng_tele.get("last_slippage")

        active_trade = getattr(engine, "active_trade", None) if engine is not None else None
        manual_trades = list(getattr(engine, "manual_trades", []) or []) if engine is not None else []
        open_rows = list(open_positions or [])

        j_open = learning_journal.open_entries() if (learning_journal is not None and hasattr(learning_journal, "open_entries")) else []
        mismatches = [
            r for r in j_open if str(r.get("reconciliation_status", "")).lower() in ("mismatch", "unknown") or r.get("verified_in_terminal") is False
        ]
        # Discrepancy: local thinks trade open on broker while broker has 0 rows (when readable & connected)
        unreconciled_open = False
        if pos_readable and (browser_conn is True or not live_mode):
            if active_trade is not None and not open_rows:
                unreconciled_open = True
            elif not active_trade and not manual_trades and any(r.get("source") == "agent" for r in j_open) and not open_rows:
                unreconciled_open = True

        missing_tp_sl_rows = [
            p for p in open_rows if p.get("has_tp") is False or p.get("has_sl") is False
        ]
        unprotected_agent = active_trade is not None and str(getattr(active_trade, "status", "")).lower() == "unprotected"
        duplicate_live_orders = len(open_rows) > max_pos

        warnings: list[str] = []
        status = STATUS_HEALTHY
        err_cnt = exec_fails + len(mismatches) + len(missing_tp_sl_rows) + (1 if duplicate_live_orders else 0)

        if live_mode and (browser_conn is False or (not pos_readable)):
            status = STATUS_OFFLINE if browser_conn is False else STATUS_CRITICAL
            warnings.append(f"Exness trade feed unavailable ({pos_err or 'disconnected'}).")
        elif live_mode and not agent_running and browser_conn is None:
            status = STATUS_WARNING
            warnings.append("Broker open-trade state unverified while agent stopped.")

        if missing_tp_sl_rows or unprotected_agent:
            status = STATUS_CRITICAL
            warnings.append(f"CRITICAL: Open position missing TP/SL ({len(missing_tp_sl_rows) or 1} unprotected)!")
            self._had_discrepancy = True

        if unverified_halt:
            status = STATUS_CRITICAL
            warnings.append("Broker SL verification alert active — trading paused until Reset.")

        if duplicate_live_orders:
            status = STATUS_CRITICAL
            warnings.append(f"Duplicate/excess open orders detected on broker ({len(open_rows)} > limit {max_pos}).")

        if mismatches or unreconciled_open:
            status = STATUS_CRITICAL
            self._had_discrepancy = True
            warnings.append("Broker vs local journal discrepancy/mismatch detected.")
        elif self._had_discrepancy and pos_readable and (browser_conn is True or not live_mode) and not missing_tp_sl_rows:
            self._had_discrepancy = False
            self._history.append({"timestamp": now_iso, "event": "trade_reconciliation_recovered"})

        if dup_blocked > 0:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append(f"Duplicate order attempts blocked ({dup_blocked}).")
        if exec_fails > 0 and status == STATUS_HEALTHY:
            status = STATUS_WARNING
            warnings.append(f"Order execution failures recorded ({exec_fails}: {eng_tele.get('last_exec_error') or ''}).")
        if max_spread > 0 and spread is not None and float(spread) > max_spread:
            status = _worse_status(status, STATUS_WARNING)
            warnings.append(f"High spread ({float(spread):.2f} > max {max_spread:.2f}).")

        if self._last_status in (STATUS_CRITICAL, STATUS_OFFLINE, STATUS_WARNING) and status == STATUS_HEALTHY:
            self._history.append({"timestamp": now_iso, "event": "trade_health_recovered", "from": self._last_status})
        self._last_status = status

        agent_open_cnt = 1 if active_trade is not None else 0
        manual_open_cnt = len(manual_trades)
        if not agent_open_cnt and not manual_open_cnt and open_rows:
            manual_open_cnt = len(open_rows)

        diagnostics = {
            "broker_readable": pos_readable,
            "browser_connected": browser_conn,
            "open_positions_count": len(open_rows),
            "agent_open_trades": agent_open_cnt,
            "manual_open_trades": manual_open_cnt,
            "missing_tp_sl_count": len(missing_tp_sl_rows) + (1 if unprotected_agent else 0),
            "tp_sl_missing_total": tp_sl_miss_hist,
            "duplicate_live_orders": duplicate_live_orders,
            "duplicate_attempts_blocked": dup_blocked,
            "exec_failures_count": exec_fails,
            "last_exec_error": eng_tele.get("last_exec_error", ""),
            "last_slippage": last_slip,
            "spread": round(float(spread), 3) if spread is not None else None,
            "max_spread": max_spread,
            "journal_mismatches": len(mismatches),
            "unreconciled_open": unreconciled_open,
            "broker_unverified_halt": unverified_halt,
        }
        return {
            "name": "TRADE HEALTH",
            "status": status,
            "last_check": now_iso,
            "error_count": err_cnt,
            "warnings": warnings,
            "diagnostics": diagnostics,
            "history": list(self._history)[-8:],
        }


class RiskHealthMonitor:
    """Monitors RiskGate limits, file corruption, save failures, account switches, and lock protection."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self._history: deque[dict[str, Any]] = deque(maxlen=40)
        self._last_account: str | None = None
        self._last_status: str | None = None

    def check(
        self,
        *,
        risk_gate: Any,
        open_positions: list[dict[str, Any]],
        account_id: str,
        account_verified: bool,
        config_error: str | None,
        now_iso: str,
    ) -> dict[str, Any]:
        snap = risk_gate.status_snapshot() if hasattr(risk_gate, "status_snapshot") else {}
        corrupt = bool(snap.get("corrupt_state_locked", False))
        last_load_err = snap.get("last_load_error")
        last_save_err = snap.get("last_save_error")
        save_err_cnt = int(snap.get("save_error_count", 0) or 0)
        locked = bool(snap.get("locked", False))
        lock_reason = str(snap.get("lock_reason", "") or "")
        bal_unknown = bool(snap.get("balance_unknown", False))
        dl_unset = bool(snap.get("daily_loss_unset", False))
        dl_limit = snap.get("daily_loss_limit_usd")
        day_pnl = float(snap.get("day_pnl", 0.0) or 0.0)
        dd_pct = float(snap.get("drawdown_pct", 0.0) or 0.0)
        dd_lim = float(snap.get("equity_drawdown_lock_pct", 5.0) or 0.0)
        consec = int(snap.get("consecutive_losses", 0) or 0)
        max_consec = int(snap.get("max_consecutive_losses", 3) or 0)
        max_pos = int(snap.get("max_open_positions", 1) or 1)
        max_exp = float(snap.get("max_total_exposure_lots", 0.05) or 0.0)
        rr_ratio = float(snap.get("rr_ratio", 3.0) or 3.0)

        open_lots = 0.0
        for p in open_positions or []:
            try:
                if p.get("volume") is not None:
                    open_lots += float(p["volume"])
            except (TypeError, ValueError):
                pass
        open_lots = round(open_lots, 4)

        if self._last_account is not None and account_id != self._last_account:
            self._history.append(
                {"timestamp": now_iso, "event": "account_switched", "from": self._last_account, "to": account_id}
            )
        self._last_account = account_id

        invalid_cfg_reasons: list[str] = []
        if config_error:
            invalid_cfg_reasons.append(str(config_error))
        if not (1.0 <= rr_ratio <= 10.0):
            invalid_cfg_reasons.append(f"Invalid rr_ratio {rr_ratio}")
        if dl_limit is not None and float(dl_limit) < 0:
            invalid_cfg_reasons.append("Negative daily_loss_limit_usd")

        risk_state_verified = bool(
            not corrupt
            and last_save_err is None
            and not invalid_cfg_reasons
            and not dl_unset
        )

        warnings: list[str] = []
        status = STATUS_HEALTHY
        err_cnt = (1 if corrupt else 0) + save_err_cnt + (1 if invalid_cfg_reasons else 0) + (0 if account_verified else 1)

        if corrupt or last_load_err:
            status = STATUS_CRITICAL
            warnings.append(f"Risk state file corrupted: {last_load_err or lock_reason}")
        if last_save_err:
            status = STATUS_CRITICAL
            warnings.append(f"Risk state persistence failed: {last_save_err}")
        if invalid_cfg_reasons:
            status = STATUS_CRITICAL
            warnings.append(f"Invalid risk config: {'; '.join(invalid_cfg_reasons)}")
        if dl_unset:
            status = STATUS_CRITICAL
            warnings.append("Daily Loss Limit ($) unset — entries blocked.")
        if not account_verified or str(account_id).upper() == "UNKNOWN":
            status = STATUS_CRITICAL
            warnings.append("Account identity UNKNOWN — entries blocked.")
        if locked:
            status = STATUS_CRITICAL
            warnings.append(f"Risk limit reached ({lock_reason}).")
        elif bal_unknown:
            status = STATUS_CRITICAL
            warnings.append("Balance unknown — trading paused for safety.")

        if status == STATUS_HEALTHY:
            if dl_limit and float(dl_limit) > 0 and day_pnl <= -(float(dl_limit) * 0.75):
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"Approaching Daily Loss Limit ({day_pnl:+.2f} / -${float(dl_limit):.2f}).")
            if dd_lim > 0 and dd_pct >= (dd_lim * 0.75):
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"Elevated drawdown ({dd_pct:.2f}% / {dd_lim:.1f}%).")
            if max_consec > 1 and consec >= (max_consec - 1):
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"Consecutive losses {consec}/{max_consec} (1 away from lock).")
            if max_exp > 0 and open_lots > (max_exp + 1e-6):
                status = _worse_status(status, STATUS_WARNING)
                warnings.append(f"Exposure {open_lots:.3f} exceeds max {max_exp:.3f} lots.")

        if self._last_status in (STATUS_CRITICAL, STATUS_WARNING) and status == STATUS_HEALTHY:
            self._history.append({"timestamp": now_iso, "event": "risk_health_recovered", "from": self._last_status})
        self._last_status = status

        diagnostics = {
            "account_id": account_id,
            "account_verified": account_verified,
            "risk_state_account": snap.get("account_id", account_id),
            "state_file": snap.get("state_file", ""),
            "risk_state_verified": risk_state_verified and not bal_unknown,
            "corrupt_state": corrupt,
            "last_save_error": last_save_err or "",
            "save_error_count": save_err_cnt,
            "day_pnl": day_pnl,
            "daily_loss_limit_usd": dl_limit,
            "drawdown_pct": dd_pct,
            "drawdown_limit_pct": dd_lim,
            "consecutive_losses": consec,
            "max_consecutive_losses": max_consec,
            "open_positions_count": len(open_positions or []),
            "max_open_positions": max_pos,
            "open_lots": open_lots,
            "max_total_exposure_lots": max_exp,
            "current_day": snap.get("current_day", ""),
            "daily_reset_timezone": snap.get("daily_reset_timezone", "Asia/Karachi"),
            "daily_reset_hour": snap.get("daily_reset_hour", 0),
            "is_locked": locked,
            "lock_reason": lock_reason,
            "rr_ratio": rr_ratio,
        }
        return {
            "name": "RISK HEALTH",
            "status": status,
            "last_check": now_iso,
            "error_count": err_cnt,
            "warnings": warnings,
            "diagnostics": diagnostics,
            "history": list(self._history)[-8:],
        }


class SelfAuditEngine:
    """
    Continuous, non-blocking, monitoring-only Self-Audit coordinator for Qamar AI agent FX.
    Never places trades, never modifies manual positions, and never alters strategy or RiskGate locks.
    """

    def __init__(
        self,
        config: dict[str, Any],
        *,
        project_root: Path,
        state: Any = None,
        ai_advisor: Any = None,
        terminal: Any = None,
        trade_engine: Any = None,
        risk_gate: Any = None,
        learning_journal: Any = None,
        journal: Any = None,
        voice: Any = None,
        context_provider: Callable[[], dict[str, Any]] | None = None,
        on_alert: Callable[[str, str, str], None] | None = None,
        internet_probe_fn: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config
        self.project_root = Path(project_root)
        self.state = state
        self.ai_advisor = ai_advisor
        self.terminal = terminal
        self.trade_engine = trade_engine
        self.risk_gate = risk_gate
        self.learning_journal = learning_journal
        self.journal = journal
        self.voice = voice
        self.context_provider = context_provider
        self.on_alert = on_alert

        sa = config.get("self_audit", {})
        self.enabled = bool(sa.get("enabled", True))
        self.fast_interval_s = max(0.5, float(sa.get("fast_check_interval_seconds", 5.0)))
        self.ai_interval_s = max(2.0, float(sa.get("ai_check_interval_seconds", 30.0)))
        self.report_interval_s = max(10.0, float(sa.get("report_interval_seconds", 300.0)))
        self.alert_cooldown_s = max(5.0, float(sa.get("alert_cooldown_seconds", 120.0)))
        self.history_path = self.project_root / str(sa.get("history_file", "audit_history.jsonl"))
        self.reports_dir = self.project_root / str(sa.get("reports_dir", "audit_reports"))

        self.started_mono = time.monotonic()
        self.ai_monitor = AIHealthMonitor(config)
        self.system_monitor = SystemHealthMonitor(
            config,
            project_root=self.project_root,
            started_mono=self.started_mono,
            internet_probe_fn=internet_probe_fn,
        )
        self.trade_monitor = TradeHealthMonitor(config)
        self.risk_monitor = RiskHealthMonitor(config)

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_snapshot: dict[str, Any] = {}
        self._last_ai_probe: dict[str, Any] | None = None
        self._last_ai_probe_mono: float = 0.0
        self._last_report_mono: float = 0.0
        self._alert_state: dict[str, tuple[str, str]] = {}
        self._alert_time: dict[str, float] = {}
        self._last_report_path: str = ""
        self._last_report_error: str = ""

    def set_context_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self.context_provider = provider

    def set_alert_callback(self, cb: Callable[[str, str, str], None] | None) -> None:
        self.on_alert = cb

    def record_exception(self, exc: Any) -> None:
        self.system_monitor.record_exception(exc)

    def start(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                daemon=True,
                name="qamar-self-audit",
            )
            self._thread.start()

    def stop(self, timeout_s: float = 1.0) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=max(0.1, float(timeout_s)))

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            if not self._last_snapshot:
                return self.run_once(probe_ai=False, persist_report=False)
            return dict(self._last_snapshot)

    def should_block_ai_entries(self) -> tuple[bool, str]:
        snap = self.get_snapshot()
        ai_card = snap.get("cards", {}).get("ai", {})
        diag = ai_card.get("diagnostics", {})
        if diag.get("block_ai_entries"):
            warns = ai_card.get("warnings") or ["AI health unverified or offline"]
            return True, str(warns[0])
        return False, ""

    def should_block_risk_entries(self) -> tuple[bool, str]:
        snap = self.get_snapshot()
        risk_card = snap.get("cards", {}).get("risk", {})
        diag = risk_card.get("diagnostics", {})
        if diag.get("risk_state_verified") is False:
            warns = risk_card.get("warnings") or ["Risk state cannot be verified"]
            return True, str(warns[0])
        return False, ""

    def run_once(
        self,
        *,
        probe_ai: bool = False,
        force_internet_probe: bool = False,
        persist_report: bool = False,
    ) -> dict[str, Any]:
        """Executes one complete non-blocking audit cycle across AI, System, Trade, and Risk monitors."""
        now_dt = datetime.now()
        now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        now_m = time.monotonic()

        ctx = self.context_provider() if callable(self.context_provider) else {}
        ai_on = bool(ctx.get("ai_enabled", getattr(self.state, "ai_on", True)))
        agent_running = bool(ctx.get("agent_running", getattr(self.state, "running", False)))
        worker_alive = ctx.get("worker_alive")
        open_positions = list(ctx.get("open_positions", []) or [])
        spread = ctx.get("spread")
        account_id = str(ctx.get("account_id", getattr(self.risk_gate, "account_id", "default") or "default"))
        account_verified = bool(ctx.get("account_verified", True))
        config_error = ctx.get("config_error")

        if probe_ai and ai_on and self.ai_advisor is not None and hasattr(self.ai_advisor, "probe_connectivity"):
            if (now_m - self._last_ai_probe_mono) >= 1.0:
                self._last_ai_probe_mono = now_m
                self._last_ai_probe = self.ai_advisor.probe_connectivity()

        ai_card = self.ai_monitor.check(
            ai_advisor=self.ai_advisor,
            voice=self.voice,
            ai_enabled=ai_on,
            probe_result=self._last_ai_probe,
            now_iso=now_iso,
        )
        sys_card = self.system_monitor.check(
            terminal=self.terminal,
            agent_running=agent_running,
            worker_alive=worker_alive,
            now_iso=now_iso,
            force_internet_probe=force_internet_probe,
        )
        trade_card = self.trade_monitor.check(
            terminal=self.terminal,
            engine=self.trade_engine,
            learning_journal=self.learning_journal,
            open_positions=open_positions,
            spread=spread,
            agent_running=agent_running,
            now_iso=now_iso,
        )
        risk_card = self.risk_monitor.check(
            risk_gate=self.risk_gate,
            open_positions=open_positions,
            account_id=account_id,
            account_verified=account_verified,
            config_error=config_error,
            now_iso=now_iso,
        )

        cards = {
            "ai": ai_card,
            "system": sys_card,
            "trade": trade_card,
            "risk": risk_card,
        }
        overall = STATUS_HEALTHY
        for card in cards.values():
            overall = _worse_status(overall, str(card["status"]))

        snap = {
            "timestamp": now_iso,
            "overall": overall,
            "account_id": account_id,
            "uptime_seconds": sys_card["diagnostics"].get("uptime_seconds", 0.0),
            "intervals": {
                "fast_check_seconds": self.fast_interval_s,
                "ai_check_seconds": self.ai_interval_s,
                "internet_check_seconds": self.system_monitor.config.get("self_audit", {}).get("internet_check_interval_seconds", 15.0),
                "report_seconds": self.report_interval_s,
            },
            "cards": cards,
            "last_report_path": self._last_report_path,
            "last_report_error": self._last_report_error,
        }

        with self._lock:
            self._last_snapshot = snap

        if self.state is not None and hasattr(self.state, "set_audit_snapshot"):
            self.state.set_audit_snapshot(snap)

        self._process_alerts(cards, now_iso=now_iso)

        if persist_report or (now_m - self._last_report_mono) >= self.report_interval_s:
            self._last_report_mono = now_m
            self.save_daily_report(snap)

        return snap

    def _process_alerts(self, cards: dict[str, dict[str, Any]], *, now_iso: str) -> None:
        now_m = time.monotonic()
        for key, card in cards.items():
            cur_st = str(card["status"])
            warns = list(card.get("warnings") or [])
            msg = warns[0] if warns else f"{card['name']} {cur_st}"
            prev_st, prev_msg = self._alert_state.get(key, (STATUS_HEALTHY, ""))
            last_t = self._alert_time.get(key, 0.0)

            should_notify = False
            alert_kind = "warning"
            out_msg = ""

            if cur_st in (STATUS_CRITICAL, STATUS_OFFLINE):
                if cur_st != prev_st or msg != prev_msg or (now_m - last_t) >= self.alert_cooldown_s:
                    should_notify = True
                    alert_kind = "critical"
                    out_msg = f"Self-Audit {card['name']} {cur_st}: {msg}"
            elif prev_st in (STATUS_CRITICAL, STATUS_OFFLINE) and cur_st == STATUS_HEALTHY:
                should_notify = True
                alert_kind = "recovery"
                out_msg = f"Self-Audit {card['name']} RECOVERED: now HEALTHY."

            self._alert_state[key] = (cur_st, msg)
            if should_notify and out_msg:
                self._alert_time[key] = now_m
                if self.journal is not None:
                    try:
                        self.journal.record(
                            "self_audit_alert",
                            module=key,
                            status=cur_st,
                            kind=alert_kind,
                            message=out_msg,
                        )
                    except Exception:
                        pass
                if callable(self.on_alert):
                    try:
                        self.on_alert(key, cur_st, out_msg)
                    except Exception:
                        pass

    def save_daily_report(self, snapshot: dict[str, Any] | None = None) -> Path | None:
        """Writes rolling JSONL audit history + atomic daily Self-Audit summary JSON report."""
        snap = snapshot or self.get_snapshot()
        day_str = datetime.now().strftime("%Y-%m-%d")
        report_file = self.reports_dir / f"self_audit_{day_str}.json"
        try:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            compact = {
                "timestamp": snap.get("timestamp"),
                "overall": snap.get("overall"),
                "account_id": snap.get("account_id"),
                "statuses": {k: v.get("status") for k, v in (snap.get("cards") or {}).items()},
                "errors": {k: v.get("error_count") for k, v in (snap.get("cards") or {}).items()},
                "warnings": {k: v.get("warnings") for k, v in (snap.get("cards") or {}).items() if v.get("warnings")},
            }
            with self.history_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(compact, ensure_ascii=False) + "\n")

            self.reports_dir.mkdir(parents=True, exist_ok=True)
            daily_payload: dict[str, Any] = {
                "date": day_str,
                "account_id": snap.get("account_id"),
                "generated_at": snap.get("timestamp"),
                "checks_today": 1,
                "latest_overall": snap.get("overall"),
                "latest_cards": snap.get("cards"),
                "status_counts": {k: {c.get("status", "UNKNOWN"): 1} for k, c in (snap.get("cards") or {}).items()},
            }
            if report_file.exists():
                try:
                    prev = json.loads(report_file.read_text(encoding="utf-8"))
                    if isinstance(prev, dict) and prev.get("date") == day_str:
                        daily_payload["checks_today"] = int(prev.get("checks_today", 0) or 0) + 1
                        prev_counts = prev.get("status_counts") if isinstance(prev.get("status_counts"), dict) else {}
                        merged_counts: dict[str, dict[str, int]] = {}
                        for k, c in (snap.get("cards") or {}).items():
                            cur_map = dict(prev_counts.get(k) or {})
                            st = str(c.get("status", "UNKNOWN"))
                            cur_map[st] = int(cur_map.get(st, 0) or 0) + 1
                            merged_counts[k] = cur_map
                        daily_payload["status_counts"] = merged_counts
                except Exception:
                    pass
            tmp = report_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(daily_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            tmp.replace(report_file)
            self._last_report_path = str(report_file)
            self._last_report_error = ""
            return report_file
        except Exception as exc:
            self._last_report_error = f"{type(exc).__name__}: {exc}"
            return None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                now_m = time.monotonic()
                due_ai = (now_m - self._last_ai_probe_mono) >= self.ai_interval_s
                self.run_once(probe_ai=due_ai, persist_report=False)
            except Exception as exc:
                self.record_exception(exc)
            if self._stop_event.wait(timeout=self.fast_interval_s):
                break
