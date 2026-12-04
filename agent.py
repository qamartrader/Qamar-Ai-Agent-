"""Qamar AI agent FX - Main entry point, loop, agent lock aur safe shutdown."""

from __future__ import annotations

import ctypes
from datetime import datetime
import os
from pathlib import Path
import queue
import signal
import sys
import time
import threading
import traceback
from typing import Any, Callable

from ai_advisor import AIAdvisor
from config_loader import load_config, load_config_safe, save_risk_settings
from journal import Journal, LearningJournal, normalize_account_id
from news_filter import NewsFilter
from risk_gate import DecisionController, RiskGate
from risk_panel import RiskPanel
from state import AgentState
from strategy import (
    LiquidityTrapStrategy,
    SameLevelStrategy,
    TrapSignal,
    aggregate_candles,
    build_strategy,
)
from self_audit import SelfAuditEngine
from terminal import ControlNotFoundError, ExnessTerminal, TerminalError
from trade_engine import TradeEngine
from user_settings import get_user_rr_ratio, load_user_settings, save_user_settings, set_user_rr_ratio
from voice import Voice

PROJECT_ROOT = Path(__file__).resolve().parent
LOCK_FILE = "agent.lock"
LOCK_STALE_SECONDS = 60
LOCK_HEARTBEAT_SECONDS = 10


def decide_entry(
    config: dict[str, Any],
    strategy: LiquidityTrapStrategy | SameLevelStrategy | None = None,
    price: float | None = None,
) -> tuple[TrapSignal | None, str]:
    """Evaluates active price-action strategy (no random entries)."""
    if strategy is None:
        return None, "waiting-candles"
    signal_obj = strategy.evaluate(price)
    if signal_obj is not None:
        return signal_obj, signal_obj.reason
    return None, "waiting-setup"


def _is_pid_running(pid: int) -> bool:
    """Checks whether an OS process with the given PID is still active."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    process_query_limited = 0x1000
    still_active = 259
    handle = ctypes.windll.kernel32.OpenProcess(process_query_limited, False, int(pid))
    if not handle:
        return ctypes.GetLastError() == 5
    try:
        code = ctypes.c_ulong(0)
        if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return int(code.value) == still_active
        return False
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _take_lock(lock_path: Path, pid: int | None = None, *, check_dead_pid: bool = False) -> bool:
    """Atomic agent.lock banata hai; stale (>60s) ya dead-PID lock hata kar naya leta hai."""
    owner_pid = str(pid if pid is not None else os.getpid())
    for _ in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, owner_pid.encode("utf-8"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
                raw_pid = lock_path.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                continue
            except Exception:
                raw_pid = ""
            stale = age > LOCK_STALE_SECONDS
            if not stale and check_dead_pid and raw_pid.isdigit():
                existing_pid = int(raw_pid)
                if existing_pid != int(owner_pid) and not _is_pid_running(existing_pid):
                    stale = True
            if stale:
                try:
                    lock_path.unlink(missing_ok=True)
                except Exception:
                    return False
                continue
            return False
    return False


def _heartbeat_lock(lock_path: Path) -> None:
    """Chal rahe agent ke lock ka timestamp taaza rakhta hai."""
    try:
        if lock_path.exists():
            os.utime(lock_path, None)
    except Exception:
        pass


def _drop_lock(lock_path: Path) -> None:
    """Agent band hone par agent.lock mita deta hai."""
    try:
        lock_path.unlink(missing_ok=True)
    except Exception:
        pass


class Agent:
    """Qamar AI agent FX ka markazi controller."""

    def __init__(
        self,
        config_path: str | Path = PROJECT_ROOT / "config.yaml",
        *,
        cache_path: str | Path | None = None,
        user_settings_path: str | Path | None = None,
        project_root: Path | None = None,
    ) -> None:
        root_dir = Path(project_root).resolve() if project_root is not None else PROJECT_ROOT
        self._project_root = root_dir
        self._config_path = Path(config_path).resolve()
        self._user_settings_path = Path(user_settings_path) if user_settings_path is not None else None
        self.config, self._config_error = load_config_safe(self._config_path)
        user_rr = get_user_rr_ratio(self.config, settings_path=self._user_settings_path)
        self.config.setdefault("trading", {})["rr_ratio"] = user_rr
        self.config.setdefault("strategy", {})["rr_ratio"] = user_rr
        self.state = AgentState(self.config)
        self.state.set_rr_ratio(user_rr)
        self.journal = Journal(root_dir / "trades_log.jsonl")
        self.learning_journal = LearningJournal(root_dir)
        self.voice = Voice(self.config, self.state, journal=self.journal)
        self.news = NewsFilter(self.config)
        self.ai = AIAdvisor(self.config, project_root=root_dir)
        self.terminal = ExnessTerminal(self.config)
        if hasattr(self.terminal, "set_thread_dispatcher"):
            self.terminal.set_thread_dispatcher(self.run_on_terminal_thread)
        self._terminal_ops_queue: queue.Queue[tuple[Callable[[], Any], threading.Event, dict[str, Any]]] = queue.Queue()
        self.strategy = build_strategy(self.config, cache_path=cache_path)
        self.strategy.rr_ratio = user_rr
        self.risk_gate = RiskGate(self.config, project_root=root_dir)
        self.decision_ctrl = DecisionController(self.config, self.risk_gate, self.journal)
        self._last_spread: float | None = None
        self._last_ai_confidence: int | None = None
        self._last_news_status: str = "clear"
        self.engine = TradeEngine(
            self.config,
            self.state,
            self.terminal,
            self.journal,
            self.voice,
            on_price=self.strategy.on_price,
            candle_count_fn=lambda: len(self.strategy.builder.candles),
            risk_gate=self.risk_gate,
            learning_journal=self.learning_journal,
            news_status_fn=lambda: self._last_news_status,
            spread_fn=lambda: self._last_spread,
            ai_confidence_fn=lambda: self._last_ai_confidence,
            on_idle_pump=self.drain_terminal_ops,
        )

        self._lock_path = root_dir / LOCK_FILE
        self._worker_thread: threading.Thread | None = None
        self._shutdown_lock = threading.Lock()
        self._panel: RiskPanel | None = None
        self._reconnect_used = False
        self._news_announced = False
        self._balance_announced = False
        self._open_pos_announced = False
        self._risk_lock_announced = False
        self._active_account_id: str = "default"
        self._account_verified: bool = True
        self._unknown_account_announced: bool = False
        self._last_remembered_account_id: str = str(
            load_user_settings(self._user_settings_path).get("last_account_id", "") or ""
        )
        self._last_account_check_mono: float = 0.0
        self._last_reconcile_mono: float = 0.0
        self._last_caution_key: str = ""
        self._last_setup_caution: dict[str, Any] | None = None
        self._last_heartbeat = 0.0
        self._last_signal_info: dict[str, Any] | None = None
        self._last_positions: list[dict[str, Any]] = []
        self._last_candle_count: int = len(self.strategy.builder.candles)
        self._sync_risk_state()
        cfg_warnings = list(self.config.get("safety", {}).get("config_warnings", []) or [])
        if self._config_error:
            self.state.set_status(
                f"CONFIG ERROR (paused, safe 0.01 defaults): {self._config_error}",
                is_alert=True,
            )
        elif cfg_warnings:
            self.state.set_status(
                f"Ready (config notice: {cfg_warnings[0]})",
                is_alert=False,
            )
            self.journal.record("config_warning", warnings=cfg_warnings)
        if hasattr(self.voice, "set_state_provider"):
            self.voice.set_state_provider(self._build_voice_state)
        self.self_audit = SelfAuditEngine(
            self.config,
            project_root=root_dir,
            state=self.state,
            ai_advisor=self.ai,
            terminal=self.terminal,
            trade_engine=self.engine,
            risk_gate=self.risk_gate,
            learning_journal=self.learning_journal,
            journal=self.journal,
            voice=self.voice,
            context_provider=self._build_audit_context,
            on_alert=self._handle_audit_alert,
        )
        if hasattr(self.voice, "set_trade_engine"):
            self.voice.set_trade_engine(self.engine)
        if hasattr(self.voice, "get_active_voice"):
            self.state.set_selected_voice(self.voice.get_active_voice())

    def _voice_event(self, event_type: str, summary: str, payload: dict[str, Any] | None = None) -> None:
        fn = getattr(self.voice, "notify_event", None)
        if callable(fn):
            fn(event_type, summary, payload)
        elif event_type in ("signal",):
            self.voice.say(summary)

    def _build_voice_state(self) -> dict[str, Any]:
        """Builds a truthful real-time trading state snapshot for voice Q&A and narration."""
        candles = list(getattr(getattr(self.strategy, "builder", None), "candles", []))
        live_price = getattr(self.strategy, "last_price", None)
        zones = list(getattr(self.strategy, "zones", []))
        sup_levels = [round(z.half_wick, 2) for z in zones if z.kind == "support"][-3:]
        res_levels = [round(z.half_wick, 2) for z in zones if z.kind == "resistance"][-3:]

        higher_tfs: dict[str, dict[str, Any]] = {}
        for tf_min, lbl in ((5, "5M"), (15, "15M"), (30, "30M"), (60, "1H")):
            bars = aggregate_candles(candles, tf_min)
            if bars:
                b = bars[-1]
                higher_tfs[lbl] = {"close": round(b.close, 2), "color": b.color, "bars": len(bars)}

        active = getattr(self.engine, "active_trade", None)
        open_trades_list: list[dict[str, Any]] = []
        if active is not None:
            pnl_pts = None
            if live_price is not None:
                pnl_pts = round(
                    (float(live_price) - active.entry) if active.side == "buy" else (active.entry - float(live_price)),
                    2,
                )
            open_trades_list.append(
                {
                    "source": "agent",
                    "side": active.side,
                    "entry": round(active.entry, 2),
                    "tp": round(active.tp, 2),
                    "sl": round(active.sl, 2),
                    "volume": active.volume,
                    "breakeven_on": active.breakeven_on,
                    "trailing_on": active.trailing_on,
                    "unrealized_points": pnl_pts,
                }
            )
        for m in getattr(self.engine, "manual_trades", []):
            side_m = str(m.get("side", "open")).lower()
            entry_m = m.get("entry")
            pnl_pts = None
            if entry_m is not None and live_price is not None and side_m in ("buy", "sell"):
                pnl_pts = round(
                    (float(live_price) - float(entry_m)) if side_m == "buy" else (float(entry_m) - float(live_price)),
                    2,
                )
            open_trades_list.append(
                {
                    "source": "manual",
                    "side": side_m,
                    "entry": round(float(entry_m), 2) if entry_m is not None else None,
                    "tp": m.get("tp"),
                    "sl": m.get("sl"),
                    "volume": m.get("volume"),
                    "unrealized_pnl": m.get("unrealized_pnl"),
                    "unrealized_points": pnl_pts,
                    "raw": str(m.get("raw", ""))[:120],
                }
            )
        if not open_trades_list and self._last_positions:
            for p_raw in self._last_positions:
                raw_txt = str(p_raw.get("raw", ""))
                low_txt = raw_txt.lower()
                side_guess = "sell" if "sell" in low_txt else ("buy" if "buy" in low_txt else "open")
                open_px = p_raw.get("open_price")
                pnl_pts = None
                if open_px is not None and live_price is not None and side_guess in ("buy", "sell"):
                    pnl_pts = round(
                        (float(live_price) - float(open_px)) if side_guess == "buy" else (float(open_px) - float(live_price)),
                        2,
                    )
                open_trades_list.append(
                    {
                        "source": "manual",
                        "side": side_guess,
                        "entry": round(float(open_px), 2) if open_px is not None else None,
                        "has_tp": p_raw.get("has_tp"),
                        "has_sl": p_raw.get("has_sl"),
                        "volume": p_raw.get("volume"),
                        "unrealized_points": pnl_pts,
                        "raw": raw_txt[:120],
                    }
                )
        open_trade_dict = open_trades_list[0] if open_trades_list else None

        next_news = None
        try:
            now_local = datetime.now(self.news.local_tz)
            nxt = self.news.next_event(now_local)
            if nxt is not None:
                mins_away = round((nxt.dt - now_local).total_seconds() / 60.0, 1)
                next_news = {
                    "title": nxt.title,
                    "time": nxt.dt.strftime("%d %b %H:%M %Z"),
                    "minutes_away": mins_away,
                }
        except Exception:
            pass

        nearest_sup_dist = round(abs(float(live_price) - sup_levels[-1]), 2) if (live_price is not None and sup_levels) else None
        nearest_res_dist = round(abs(res_levels[-1] - float(live_price)), 2) if (live_price is not None and res_levels) else None

        return {
            "symbol": self.config.get("terminal", {}).get("symbol", "XAU/USD"),
            "live_price": round(float(live_price), 2) if live_price is not None else None,
            "spread": round(float(self._last_spread), 2) if self._last_spread is not None else None,
            "macro_tf": getattr(self.strategy, "macro_tf", "1M"),
            "bias": getattr(self.strategy, "bias", "range"),
            "pattern_note": getattr(self.strategy, "pattern_note", ""),
            "candle_count_m1": len(candles),
            "recent_m1": [
                {
                    "o": round(c.open, 2),
                    "h": round(c.high, 2),
                    "l": round(c.low, 2),
                    "c": round(c.close, 2),
                    "col": c.color,
                }
                for c in candles[-5:]
            ],
            "higher_timeframes": higher_tfs,
            "support_levels": sup_levels,
            "resistance_levels": res_levels,
            "nearest_support_distance": nearest_sup_dist,
            "nearest_resistance_distance": nearest_res_dist,
            "next_news": next_news,
            "open_trade": open_trade_dict,
            "open_trades": open_trades_list,
            "last_signal": self._last_signal_info,
            "risk": self.risk_gate.status_snapshot(rr_ratio=self.state.rr_ratio),
            "account_id": self._active_account_id,
            "account_verified": self._account_verified,
            "learning_memory": self.learning_journal.summary_for_ai(),
            "last_setup_caution": self._last_setup_caution,
            "agent_status": self.state.status,
            "running": self.state.running,
        }

    def sync_account(self, *, force: bool = False) -> str:
        """Detects active Exness account (#XXXX) and switches isolated journals/risk baselines cleanly."""
        self._last_account_check_mono = time.monotonic()
        acc_fn = getattr(self.terminal, "get_account_id", None)
        if not callable(acc_fn):
            return self._active_account_id
        try:
            raw_acc = acc_fn()
        except Exception:
            raw_acc = None
        norm = normalize_account_id(raw_acc)
        if not raw_acc or norm == "default":
            self._account_verified = False
            self._active_account_id = "UNKNOWN"
            msg = "Account UNKNOWN - Exness account identify hone tak new trades paused"
            self.state.set_status(msg, is_alert=True)
            return "UNKNOWN"
        self._account_verified = True
        self._unknown_account_announced = False
        if force or norm != self._active_account_id:
            if norm != self._last_remembered_account_id:
                self._last_remembered_account_id = norm
                try:
                    save_user_settings({"last_account_id": norm}, settings_path=self._user_settings_path)
                except Exception:
                    pass
            if norm != self._active_account_id:
                self._active_account_id = norm
                self.journal.set_account(norm)
                self.risk_gate.switch_account(norm)
                _, remembered, _ = self.learning_journal.switch_account(norm)
                self.engine.active_trade = None
                self.engine.manual_trades = []
                self.engine._last_known_balance = None
                self.journal.record("account_switched", account_id=norm, remembered_trades=remembered)
                try:
                    self.engine.reconcile_positions(periodic=False)
                except Exception as exc:
                    print(f"[Account switch reconcile warning] {exc}")
                self._sync_risk_state()
                msg = f"Account {norm} active hai - is account ki {remembered} trades yaad hain."
                self.state.set_status(msg)
                self.voice.say(msg)
        return self._active_account_id

    def _sync_risk_state(self) -> dict[str, Any]:
        snap = self.risk_gate.status_snapshot(rr_ratio=self.state.rr_ratio)
        self.state.set_risk_status(
            locked=bool(snap["locked"]),
            reason=str(snap["lock_reason"]),
            summary=str(snap["summary"]),
        )
        return snap

    def _safe_terminal_account(self) -> tuple[float | None, float | None]:
        bal: float | None = None
        eq: float | None = None
        try:
            bal = self.terminal.get_balance()
        except Exception:
            bal = None
        try:
            eq_fn = getattr(self.terminal, "get_equity", None)
            eq = eq_fn() if callable(eq_fn) else bal
        except Exception:
            eq = bal
        return bal, eq

    def on_risk_reset(self) -> None:
        """Manual Reset callback from panel button (only way to clear a safety lock)."""
        bal, eq = self._safe_terminal_account()
        self.risk_gate.manual_reset(current_equity=eq, current_balance=bal)
        self.engine.broker_unverified_halt = False
        self._risk_lock_announced = False
        self._sync_risk_state()
        self.journal.record("risk_reset", equity=eq, balance=bal)
        strat_name = self.config.get("strategy", {}).get("name", "liquidity_trap")
        if self.state.running:
            self.state.set_status(f"Risk reset - running {strat_name} (XAU/USD)", is_alert=False)
        else:
            self.state.set_status("Risk lock reset manually - Press START", is_alert=False)
        self.voice.say("Risk limit reset manually.")

    def on_risk_limits_save(self, updates: dict[str, Any]) -> None:
        """Updates configurable risk limits & custom TP/SL ratio live and persists them cleanly to disk."""
        clean_updates = dict(updates)
        new_ratio: float | None = None
        if "rr_ratio" in clean_updates:
            new_ratio = float(clean_updates.pop("rr_ratio"))
            if new_ratio < 1.0 or new_ratio > 10.0:
                raise ValueError("rr_ratio must be between 1.0 and 10.0")

        # Persist to config.yaml FIRST without swallowing failures
        try:
            save_risk_settings(self._config_path, updates)
        except Exception as exc:
            self.state.set_status(f"Save Limits failed: {exc}", is_alert=True)
            raise

        if new_ratio is not None:
            self.config.setdefault("trading", {})["rr_ratio"] = new_ratio
            self.config.setdefault("strategy", {})["rr_ratio"] = new_ratio
            self.strategy.rr_ratio = new_ratio
            self.state.set_rr_ratio(new_ratio)
            set_user_rr_ratio(new_ratio, settings_path=self._user_settings_path)

        rc = self.config.setdefault("risk", {})
        rc.pop("daily_loss_limit_pct", None)
        for k, v in clean_updates.items():
            if k == "consecutive_losses" and isinstance(v, dict):
                cl_dst = rc.setdefault("consecutive_losses", {})
                if isinstance(cl_dst, dict):
                    for dead_k in ("lock_duration", "cooldown_minutes", "lock_reset_mode", "post_lock_mode", "post_lock_first_trade_lot"):
                        cl_dst.pop(dead_k, None)
                    cl_dst.update(v)
            else:
                rc[k] = v

        self.risk_gate.update_limits(**clean_updates)
        self._sync_risk_state()
        self.journal.record("risk_config_updated", **{k: v for k, v in updates.items()})

    def _build_audit_context(self) -> dict[str, Any]:
        """Provides cached live context to SelfAuditEngine without calling Playwright cross-thread."""
        return {
            "ai_enabled": self.state.ai_on,
            "agent_running": self.state.running,
            "worker_alive": bool(self._worker_thread is not None and self._worker_thread.is_alive()),
            "open_positions": list(self._last_positions),
            "spread": self._last_spread,
            "account_id": self._active_account_id,
            "account_verified": self._account_verified,
            "config_error": self._config_error,
        }

    def _handle_audit_alert(self, module: str, status: str, message: str) -> None:
        """Routes critical/recovery Self-Audit alerts to panel status, chat, and advisor voice."""
        is_crit = str(status).upper() in ("CRITICAL", "OFFLINE")
        self.state.set_status(message, is_alert=is_crit)
        self._voice_event("alert", message, payload={"module": module, "status": status})

    def on_start(self) -> None:
        if self._config_error:
            msg = f"Cannot start: invalid config ({self._config_error}). Trading paused safely on 0.01 defaults."
            self.state.set_status(msg, is_alert=True)
            self.voice.say("Config error detected. Please fix config before starting.")
            return
        if self.state.running or (self._worker_thread is not None and self._worker_thread.is_alive()):
            return
        self.state.clear_stop()
        if hasattr(self.voice, "restart"):
            self.voice.restart()
        self.self_audit.start()
        self._reconnect_used = False
        self._news_announced = False
        self._balance_announced = False
        self._open_pos_announced = False
        self._worker_thread = threading.Thread(target=self._run, daemon=True, name="qamar-loop")
        self._worker_thread.start()

    def _stop_voice_first(self) -> None:
        """Stops all audio playback, TTS queues, mic, and child audio processes immediately."""
        stop_fn = getattr(self.voice, "stop", None)
        if callable(stop_fn):
            try:
                stop_fn()
                return
            except Exception:
                pass
        stop_call = getattr(self.voice, "stop_call", None)
        if callable(stop_call):
            try:
                stop_call()
            except Exception:
                pass
        try:
            from live_voice import terminate_audio_subprocesses

            terminate_audio_subprocesses(timeout_s=0.35)
        except Exception:
            pass

    def shutdown(self, *, close_panel: bool = False) -> None:
        """Single unified shutdown sequence: stop flags -> audio/queue/children -> trading/lock."""
        with self._shutdown_lock:
            self.state.request_stop()
            try:
                self.self_audit.stop()
            except Exception:
                pass
            kill_audio_first = bool(self.config.get("safety", {}).get("kill_audio_first", True))
            if kill_audio_first:
                self._stop_voice_first()

            timeout_s = max(0.2, float(self.config.get("safety", {}).get("shutdown_timeout_seconds", 1.0)))
            worker = self._worker_thread
            if worker is not None and worker.is_alive() and worker is not threading.current_thread():
                worker.join(timeout=timeout_s)

            if not kill_audio_first:
                self._stop_voice_first()

            if worker is None or not worker.is_alive() or worker is threading.current_thread():
                try:
                    self.terminal.close()
                except Exception:
                    pass
                _drop_lock(self._lock_path)

            self.state.set_running(False)
            if not self.state.is_alert:
                self.state.set_status("STOPPED")

            if close_panel and self._panel is not None:
                panel = self._panel
                try:
                    panel.root.after(0, panel._on_window_close)
                except Exception:
                    pass

    def on_kill(self) -> None:
        """KILL SWITCH / Ctrl+Shift+X / Panel close: silences audio instantly first (<1s)."""
        self.state.request_stop()
        self._stop_voice_first()
        if not self.state.is_alert:
            self.state.set_status("STOPPED (kill switch)" if self.state.running else "STOPPED")

    def run_with_panel(self, *, auto_start: bool | None = None) -> None:
        panel = RiskPanel(
            self.config,
            self.state,
            on_start=self.on_start,
            on_kill=self.on_kill,
            news_filter=self.news,
            auto_start=auto_start,
            on_chat_send=getattr(self.voice, "submit_typed_message", None),
            on_mic_change=getattr(self.voice, "set_mic_enabled", None),
            on_voice_toggle=getattr(self.voice, "set_voice_enabled", None),
            on_advisor_voice_toggle=getattr(self.voice, "set_advisor_voice_enabled", None),
            on_ptt_start=getattr(self.voice, "start_push_to_talk", None),
            on_ptt_stop=getattr(self.voice, "stop_push_to_talk", None),
            get_chat_history=getattr(self.voice, "get_chat_history", None),
            user_settings_path=self._user_settings_path,
            config_path=self._config_path,
            on_risk_reset=self.on_risk_reset,
            on_risk_limits_save=self.on_risk_limits_save,
            get_audit_snapshot=self.self_audit.get_snapshot,
            on_audit_refresh=lambda: self.self_audit.run_once(
                probe_ai=True,
                force_internet_probe=True,
                persist_report=True,
            ),
            on_audit_save_report=self.self_audit.save_daily_report,
        )
        self._panel = panel
        self.self_audit.start()
        if hasattr(self.voice, "add_chat_listener"):
            self.voice.add_chat_listener(panel.push_chat_message)
        exit_requested = threading.Event()

        def _trigger_exit_shutdown() -> None:
            exit_requested.set()
            self.on_kill()

        def _sig_handler(_sig: int, _frame: Any) -> None:
            _trigger_exit_shutdown()

        prev_handlers: dict[int, Any] = {}
        for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig_num = getattr(signal, sig_name, None)
            if sig_num is not None:
                try:
                    prev_handlers[sig_num] = signal.getsignal(sig_num)
                    signal.signal(sig_num, _sig_handler)
                except Exception:
                    pass

        # Periodic main-thread wakeup so Windows Ctrl+C / SIGBREAK closes Tk cleanly in <=100ms
        def _sig_poll() -> None:
            if exit_requested.is_set():
                panel._on_window_close()
                return
            try:
                panel.root.after(100, _sig_poll)
            except Exception:
                pass

        try:
            panel.root.after(100, _sig_poll)
        except Exception:
            pass

        console_handler_ref = None
        if os.name == "nt":
            try:
                HANDLER_ROUTINE = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

                @HANDLER_ROUTINE
                def _win_ctrl_handler(ctrl_type: int) -> bool:
                    # CTRL_C_EVENT(0), CTRL_BREAK_EVENT(1), CTRL_CLOSE_EVENT(2)
                    if ctrl_type in (0, 1, 2, 5, 6):
                        _trigger_exit_shutdown()
                        return True
                    return False

                if ctypes.windll.kernel32.SetConsoleCtrlHandler(_win_ctrl_handler, True):
                    console_handler_ref = _win_ctrl_handler
            except Exception:
                console_handler_ref = None

        try:
            panel.run()
        finally:
            self.shutdown(close_panel=False)
            self._panel = None
            if console_handler_ref is not None and os.name == "nt":
                try:
                    ctypes.windll.kernel32.SetConsoleCtrlHandler(console_handler_ref, False)
                except Exception:
                    pass
            for sig_num, old_h in prev_handlers.items():
                try:
                    signal.signal(sig_num, old_h)
                except Exception:
                    pass

    def drain_terminal_ops(self) -> None:
        """Executes queued browser/terminal actions on the Playwright owner thread."""
        while True:
            try:
                fn, done_ev, box = self._terminal_ops_queue.get_nowait()
            except queue.Empty:
                break
            try:
                box["result"] = fn()
            except Exception as exc:
                box["error"] = exc
            finally:
                done_ev.set()

    def run_on_terminal_thread(self, fn: Callable[[], Any], timeout_s: float = 20.0) -> Any:
        """Marshals Playwright actions from chat/voice threads onto the agent worker thread."""
        worker = self._worker_thread
        if worker is not None and threading.get_ident() == worker.ident:
            return fn()
        if worker is None or not worker.is_alive() or not self.state.running or self.state.stop_requested:
            raise TerminalError("Agent browser loop is stopped - press START first.")
        done_ev = threading.Event()
        box: dict[str, Any] = {}
        self._terminal_ops_queue.put((fn, done_ev, box))
        if not done_ev.wait(timeout=max(1.0, float(timeout_s))):
            raise TerminalError("Terminal action timed out waiting for Exness browser thread.")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def _sleep_poll(self, seconds: float, *, collect_candles: bool = False, poll_step: float = 2.0) -> None:
        end = time.monotonic() + max(0.0, seconds)
        last_sample = 0.0
        while not self.state.stop_requested and time.monotonic() < end:
            self.drain_terminal_ops()
            if collect_candles and (time.monotonic() - last_sample) >= poll_step:
                last_sample = time.monotonic()
                try:
                    p = self.terminal.get_mid_price()
                    if p is not None:
                        self.strategy.on_price(p)
                except Exception:
                    pass
            rem = max(0.0, end - time.monotonic())
            if rem <= 0:
                break
            try:
                fn, done_ev, box = self._terminal_ops_queue.get(timeout=min(0.1, rem))
            except queue.Empty:
                continue
            try:
                box["result"] = fn()
            except Exception as exc:
                box["error"] = exc
            finally:
                done_ev.set()

    def _run(self) -> None:
        if not _take_lock(self._lock_path, check_dead_pid=True):
            msg = "Another Qamar agent is already running (agent.lock exists)."
            self.state.set_status(msg, is_alert=True)
            self.voice.say(msg)
            return

        self.state.set_running(True)
        self.self_audit.start()
        self._last_heartbeat = time.monotonic()
        try:
            self.state.set_status("Loading news calendar...")
            self.news.refresh()

            self.state.set_status("Opening Qamar browser...")
            try:
                self.terminal.start()
            except (TerminalError, ControlNotFoundError) as exc:
                self.state.set_status(str(exc), is_alert=True)
                self.voice.say(str(exc))
                return

            try:
                self.sync_account(force=True)
                self.engine.reconcile_positions()
                self._last_reconcile_mono = time.monotonic()
                bal, eq = self._safe_terminal_account()
                self.risk_gate.update_account(
                    balance=bal,
                    equity=eq,
                    open_positions=self.terminal.get_open_positions(),
                    active_trade=self.engine.active_trade,
                )
                self._sync_risk_state()
            except Exception as rec_exc:
                print(f"[Reconcile startup warning] {rec_exc}")

            strat_name = self.config.get("strategy", {}).get("name", "liquidity_trap")
            self.state.set_status(f"Running - {strat_name} (XAU/USD)")
            if hasattr(self.voice, "start_call"):
                self.voice.start_call()
            self.voice.say(f"{self.config.get('agent_name', 'Qamar AI agent FX')} started.")
            self._loop()
        except Exception as exc:
            traceback.print_exc()
            self.state.set_status(f"Error: {exc}", is_alert=True)
        finally:
            self._shutdown()

    def _handle_terminal_error(self, exc: Exception) -> bool:
        """Reconnects once on terminal error; returns True to continue loop."""
        if isinstance(exc, ControlNotFoundError):
            self.state.set_status(str(exc), is_alert=True)
            self.voice.say(str(exc))
            return False

        if not self._reconnect_used:
            self._reconnect_used = True
            self.state.set_status("Connection lost - reconnecting to Qamar browser...")
            self.voice.say("Terminal connection lost, attempting to reconnect.")
            try:
                self.terminal.reconnect()
                try:
                    self.sync_account(force=True)
                    self.engine.reconcile_positions()
                    self._last_reconcile_mono = time.monotonic()
                    bal, eq = self._safe_terminal_account()
                    self.risk_gate.update_account(
                        balance=bal,
                        equity=eq,
                        open_positions=self.terminal.get_open_positions(),
                        active_trade=self.engine.active_trade,
                    )
                    self._sync_risk_state()
                except Exception as rec_exc:
                    print(f"[Reconcile reconnect warning] {rec_exc}")
                strat_name = self.config.get("strategy", {}).get("name", "liquidity_trap")
                self.state.set_status(f"Reconnected - {strat_name} (XAU/USD)")
                return True
            except Exception as rec_exc:
                self.state.set_status(f"STOPPED - Reconnect failed: {rec_exc}", is_alert=True)
                self.voice.say("Reconnect failed, stopping agent.")
                return False

        self.state.set_status(f"STOPPED - {exc}", is_alert=True)
        self.voice.say(str(exc))
        return False

    def _loop(self) -> None:
        if self._config_error:
            self.state.set_status(f"CONFIG ERROR - trading PAUSED: {self._config_error}", is_alert=True)
            return

        trading = self.config.get("trading", {})
        poll_s = float(trading.get("poll_seconds", 2))
        cooldown_s = float(trading.get("trade_cooldown_seconds", 30))
        reconcile_iv = max(5.0, float(trading.get("reconcile_interval_seconds", 60.0)))
        account_check_iv = max(15.0, float(trading.get("account_check_interval_seconds", 300.0)))
        is_exness_live = callable(getattr(self.terminal, "get_spread", None)) and callable(
            getattr(self.terminal, "get_account_metrics", None)
        )

        while not self.state.stop_requested:
            self.drain_terminal_ops()
            now_mono = time.monotonic()
            if now_mono - self._last_heartbeat >= LOCK_HEARTBEAT_SECONDS:
                _heartbeat_lock(self._lock_path)
                self._last_heartbeat = now_mono

            try:
                if (now_mono - self._last_account_check_mono) >= account_check_iv:
                    self.sync_account()

                mid_price = self.terminal.get_mid_price()
                if mid_price is not None:
                    self.strategy.on_price(mid_price)
                    cur_cnt = len(self.strategy.builder.candles)
                    if cur_cnt > self._last_candle_count:
                        self._last_candle_count = cur_cnt
                        last_c = self.strategy.builder.candles[-1]
                        self._voice_event(
                            "candle_closed",
                            f"Nayi M1 candle {last_c.color} par close hui, close {last_c.close:.2f}.",
                        )
                    tol = float(getattr(self.strategy, "level_tolerance", 0.50))
                    for z in reversed(list(getattr(self.strategy, "zones", []))):
                        if abs(mid_price - z.half_wick) <= tol:
                            self._voice_event(
                                "level_touch",
                                f"Gold {mid_price:.2f} par {z.kind} level {z.half_wick:.2f} ke qareeb aa gaya hai.",
                                {"kind": z.kind, "level": z.half_wick},
                            )
                            break

                positions = self.terminal.get_open_positions()
                readable = bool(getattr(self.terminal, "last_positions_readable", True))
                if is_exness_live and not readable:
                    err = getattr(self.terminal, "last_positions_error", None) or "panel DOM missing"
                    self.state.set_status("Exness panel unreadable - trading PAUSED (status unknown)", is_alert=True)
                    self.decision_ctrl._log_decision("WAIT", "missing_data", f"Exness panel unreadable: {err}")
                    self._sleep_poll(poll_s)
                    continue

                if not self._account_verified:
                    msg = "Account UNKNOWN - Exness account identify hone tak new trades paused"
                    self.state.set_status(msg, is_alert=True)
                    if not self._unknown_account_announced:
                        self.decision_ctrl._log_decision("WAIT", "missing_data", msg)
                        self.voice.say("Exness account number detect nahi hua, is liye trading ruki hai.")
                        self._unknown_account_announced = True
                    self._sleep_poll(poll_s)
                    continue

                if (now_mono - self._last_reconcile_mono) >= reconcile_iv:
                    self._last_reconcile_mono = now_mono
                    if self.engine.active_trade is not None or self.engine.manual_trades or self.learning_journal.open_entries():
                        self.engine.reconcile_positions(periodic=True, last_price=mid_price)

                self._last_positions = list(positions or [])
                bal, eq = self._safe_terminal_account()
                self.engine.sync_live_positions(self._last_positions, balance=bal, live_price=mid_price)
                snap = self.risk_gate.update_account(
                    balance=bal,
                    equity=eq,
                    open_positions=positions,
                    active_trade=self.engine.active_trade,
                    live_price=mid_price,
                )
                self._sync_risk_state()

                if snap.get("daily_loss_unset"):
                    msg = "Set Daily Loss Limit ($) in Risk dialog before trading"
                    self.state.set_status(msg, is_alert=True)
                    self.decision_ctrl._log_decision("VETO", "daily_loss_unset", msg)
                    self._sleep_poll(poll_s)
                    continue

                if snap.get("balance_unknown"):
                    msg = "Balance unknown — trading paused"
                    self.state.set_status(msg, is_alert=True)
                    self.decision_ctrl._log_decision("VETO", "balance_unknown", msg)
                    self._sleep_poll(poll_s)
                    continue

                if positions:
                    missing_tp_sl = any(
                        p.get("has_tp") is False or p.get("has_sl") is False for p in positions
                    )
                    if missing_tp_sl:
                        msg = f"Open trade missing TP/SL ({len(positions)} open) - waiting before next trade."
                    else:
                        msg = f"{len(positions)} position open - waiting until close before next trade."
                    self.state.set_status(msg)
                    if not self._open_pos_announced:
                        self.voice.say("A trade is already open. Waiting for it to close.")
                        self._open_pos_announced = True
                    self._sleep_poll(poll_s)
                    continue
                self._open_pos_announced = False

                if self.engine.broker_unverified_halt:
                    msg = "Broker verification alert active - press Reset to resume"
                    self.state.set_status(msg, is_alert=True)
                    if not self._risk_lock_announced:
                        self.decision_ctrl._log_decision("VETO", "broker_unverified", msg)
                        self._risk_lock_announced = True
                    self._sleep_poll(poll_s)
                    continue

                if self.risk_gate.is_locked:
                    lock_msg = f"{snap['lock_reason']} - press Reset on panel to resume"
                    self.state.set_status(lock_msg, is_alert=True)
                    if not self._risk_lock_announced:
                        self.decision_ctrl._log_decision("VETO", "risk_lock", snap["lock_reason"])
                        self.voice.say("Safety risk limit reached. New trades locked until manual Reset.")
                        self._risk_lock_announced = True
                    self._sleep_poll(poll_s)
                    continue
                self._risk_lock_announced = False

                self.news.maybe_refresh()
                if self.state.news_filter_on:
                    blocked, resume_at, title = self.news.check()
                    if blocked:
                        self._last_news_status = f"paused:{title}"
                        resume_str = resume_at.strftime("%H:%M") if resume_at else "later"
                        msg = f"Paused for news ({title}), resumes at {resume_str}"
                        self.state.set_status(msg, is_alert="unavailable" in str(title or "").lower())
                        self.decision_ctrl._log_decision("WAIT", "news", msg)
                        if not self._news_announced:
                            self.voice.say(f"Trading paused due to high impact news or calendar fail-safe, resuming at {resume_str}")
                            self._news_announced = True
                        self._sleep_poll(poll_s)
                        continue
                    self._last_news_status = "clear"
                    if self._news_announced:
                        self.voice.say("News window ended, trading resumed.")
                        self._news_announced = False
                else:
                    self._last_news_status = "filter_off"

                if self.engine.balance_below_point():
                    msg = "Balance is below balance point - new trades paused."
                    self.state.set_status(msg)
                    if not self._balance_announced:
                        self.decision_ctrl._log_decision("VETO", "balance_point", msg)
                        self.voice.say(msg)
                        self._balance_announced = True
                    self._sleep_poll(poll_s)
                    continue
                self._balance_announced = False

                if mid_price is None:
                    self.state.set_status("Waiting for live price...")
                    self.decision_ctrl._log_decision("WAIT", "missing_data", "Waiting for live price")
                    self._sleep_poll(poll_s)
                    continue

                spread_fn = getattr(self.terminal, "get_spread", None)
                spread = spread_fn() if callable(spread_fn) else None
                self._last_spread = spread
                if is_exness_live and spread is None:
                    self.state.set_status("Missing spread reading - WAIT (fail-safe)", is_alert=True)
                    self.decision_ctrl._log_decision("WAIT", "missing_data", "Missing live spread reading")
                    self._sleep_poll(poll_s)
                    continue

                if is_exness_live and bal is None:
                    self.state.set_status("Missing account balance reading - WAIT (fail-safe)", is_alert=True)
                    self.decision_ctrl._log_decision("WAIT", "missing_data", "Missing live balance reading")
                    self._sleep_poll(poll_s)
                    continue

                max_spread = float(trading.get("max_spread", 0.0) or 0.0)
                comm_pts = round(self.risk_gate.commission_per_lot / 100.0, 4)
                eff_spread = (float(spread) + comm_pts) if spread is not None else None
                if max_spread > 0 and eff_spread is not None and eff_spread > max_spread:
                    msg = f"Paused - high spread ({eff_spread:.2f} > {max_spread:.2f})"
                    self.state.set_status(msg)
                    self.decision_ctrl._log_decision("WAIT", "high_spread", msg, spread=spread)
                    self._sleep_poll(poll_s)
                    continue

                candidate_signal, reason = decide_entry(self.config, self.strategy, mid_price)
                ai_signal = candidate_signal
                ai_meta: dict[str, Any] | None = None
                self._last_ai_confidence = None
                if self.state.ai_on:
                    ai_signal, ai_meta = self.ai.evaluate(
                        self.strategy, mid_price, candidate_signal, spread=spread
                    )
                    if isinstance(ai_meta, dict) and ai_meta.get("confidence") is not None:
                        try:
                            self._last_ai_confidence = int(ai_meta["confidence"])
                        except (TypeError, ValueError):
                            pass

                outcome = self.decision_ctrl.evaluate_candidate(
                    live_price=mid_price,
                    candles_count=len(self.strategy.builder.candles),
                    spread=spread,
                    news_blocked=False,
                    candidate_signal=candidate_signal,
                    ai_enabled=self.state.ai_on,
                    ai_meta=ai_meta,
                    ai_signal=ai_signal,
                    proposed_lots=self.state.current_lots(),
                    open_positions=positions,
                    balance=bal,
                    equity=eq,
                    active_trade=self.engine.active_trade,
                    require_spread=is_exness_live,
                    require_balance=is_exness_live,
                    account_verified=self._account_verified,
                )

                if not outcome.approved or outcome.signal is None:
                    if outcome.reason_code == "ai_offline":
                        self.journal.record(
                            "ai_offline",
                            status=(ai_meta or {}).get("status"),
                            reason=outcome.message,
                            price=mid_price,
                        )
                        self.state.set_status("Qamar AI offline hai — trade ruka hai", is_alert=True)
                    elif outcome.reason_code == "invalid_ai_json":
                        self.journal.record(
                            "ai_veto",
                            confidence=(ai_meta or {}).get("confidence"),
                            reason="invalid-json",
                            price=mid_price,
                        )
                        self.state.set_status("Qamar AI invalid JSON rejected - WAIT")
                    elif ai_meta and str(ai_meta.get("status", "")).lower() == "vetoed":
                        self.journal.record(
                            "ai_veto",
                            confidence=ai_meta.get("confidence"),
                            reason=ai_meta.get("reason"),
                            price=mid_price,
                        )
                        self.state.set_status(
                            f"Qamar AI veto ({ai_meta.get('confidence')}%) - {ai_meta.get('reason')}"
                        )
                    elif outcome.decision == "VETO":
                        self._sync_risk_state()
                        self.state.set_status(outcome.message, is_alert=self.risk_gate.is_locked)
                    elif ai_meta and str(ai_meta.get("status", "")).lower() == "wait":
                        self.state.set_status(
                            f"Qamar AI WAIT ({ai_meta.get('confidence')}%) - {ai_meta.get('reason')}"
                        )
                    else:
                        ai_tag = (
                            f" | {self.ai.last_summary}"
                            if self.state.ai_on and self.ai.last_summary != "AI idle"
                            else ""
                        )
                        self.state.set_status(f"Scanning ({self.strategy.summary_text()}{ai_tag})")
                    self._sleep_poll(poll_s)
                    continue

                signal_obj = outcome.signal
                reason = signal_obj.reason

                # Self-Audit pre-entry safety guard (monitoring-only veto if AI validation
                # unavailable or risk state cannot be verified)
                risk_card = self.self_audit.risk_monitor.check(
                    risk_gate=self.risk_gate,
                    open_positions=positions,
                    account_id=self._active_account_id,
                    account_verified=self._account_verified,
                    config_error=self._config_error,
                    now_iso=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                )
                if risk_card.get("diagnostics", {}).get("risk_state_verified") is False:
                    r_msg = (risk_card.get("warnings") or ["Risk state cannot be verified"])[0]
                    self.decision_ctrl._log_decision("VETO", "risk_audit_block", str(r_msg))
                    self.state.set_status(str(r_msg), is_alert=True)
                    self._sleep_poll(poll_s)
                    continue

                if self.state.ai_on and not bool(self.config.get("ai", {}).get("fail_open", False)):
                    ai_card = self.self_audit.ai_monitor.check(
                        ai_advisor=self.ai,
                        voice=self.voice,
                        ai_enabled=self.state.ai_on,
                        now_iso=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    )
                    if ai_card.get("diagnostics", {}).get("block_ai_entries"):
                        a_msg = (ai_card.get("warnings") or ["AI health unverified or offline"])[0]
                        self.decision_ctrl._log_decision("VETO", "ai_audit_block", str(a_msg))
                        self.state.set_status(str(a_msg), is_alert=True)
                        self._sleep_poll(poll_s)
                        continue

                caution = self.learning_journal.check_setup_caution(signal_obj.side, reason)
                self._last_setup_caution = caution
                if caution["caution"]:
                    ckey = f"{signal_obj.setup_idx}:{caution['pattern']}"
                    if self._last_caution_key != ckey:
                        self._last_caution_key = ckey
                        self.journal.record(
                            "memory_caution",
                            pattern=caution["pattern"],
                            streak=caution["streak"],
                            message=caution["message"],
                        )
                        self.voice.say(caution["message"])

                if is_exness_live:
                    prev_acc = self._active_account_id
                    cur_acc = self.sync_account(force=True)
                    if cur_acc != prev_acc:
                        self._sleep_poll(poll_s)
                        continue

                self._last_signal_info = {
                    "side": signal_obj.side,
                    "level": round(signal_obj.level_price, 2),
                    "tp": round(signal_obj.tp, 2),
                    "sl": round(signal_obj.sl, 2),
                    "reason": reason,
                }
                self.journal.record(
                    "signal",
                    side=signal_obj.side,
                    level_kind=signal_obj.level_kind,
                    level_price=signal_obj.level_price,
                    tp=signal_obj.tp,
                    sl=signal_obj.sl,
                    price=mid_price,
                    reason=reason,
                )
                self._voice_event(
                    "signal",
                    f"{signal_obj.side} setup {signal_obj.level_price:.2f} par bana hai, TP {signal_obj.tp:.2f} aur SL {signal_obj.sl:.2f}.",
                )

                trade = self.engine.open_trade(
                    signal_obj.side,
                    reason=reason,
                    tp=signal_obj.tp,
                    sl=signal_obj.sl,
                    expected_price=mid_price,
                    swift_exit_candles=signal_obj.swift_exit_candles,
                    stagnation_exit_candles=signal_obj.stagnation_exit_candles,
                    known_positions=positions,
                    ai_confidence=self._last_ai_confidence,
                    news_status=self._last_news_status,
                    spread_at_entry=spread,
                )
                if trade is not None:
                    result = self.engine.monitor_trade(trade)
                    if self.state.stop_requested:
                        break
                    self.engine.on_trade_closed(result)
                    self._sync_risk_state()
                    res_l = str(result or "").lower()
                    is_loss_close = any(tok in res_l for tok in ("sl", "loss", "stagnation"))
                    if is_loss_close or cooldown_s <= 0:
                        self.state.set_status(f"Trade closed ({result}) - ready immediately (no loss cooldown)")
                    else:
                        self.state.set_status(
                            f"Trade closed ({result}) - re-analyzing market in {int(cooldown_s)}s"
                        )
                        self._sleep_poll(cooldown_s, collect_candles=True, poll_step=poll_s)
                else:
                    self._sleep_poll(poll_s)
            except (TerminalError, ControlNotFoundError) as exc:
                if not self._handle_terminal_error(exc):
                    break
            except Exception as exc:
                self.self_audit.record_exception(exc)
                traceback.print_exc()
                self.state.set_status(f"Loop warning: {exc}")
                self._sleep_poll(poll_s)

    def _shutdown(self) -> None:
        self.self_audit.stop()
        while True:
            try:
                _fn, done_ev, box = self._terminal_ops_queue.get_nowait()
            except queue.Empty:
                break
            box["error"] = TerminalError("Agent shutting down.")
            done_ev.set()
        self._stop_voice_first()
        try:
            self.terminal.close()
        except Exception:
            pass
        _drop_lock(self._lock_path)
        self.state.set_running(False)
        if not self.state.is_alert:
            self.state.set_status("STOPPED")


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    auto_start: bool | None = False if "--no-auto-start" in args else None
    Agent(cache_path=PROJECT_ROOT / "candles_cache.jsonl").run_with_panel(auto_start=auto_start)
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    if args is None or "--no-force-exit" not in args:
        # Ensure zero lingering Playwright/audio C-library threads keep python.exe alive after panel exit
        os._exit(0)


if __name__ == "__main__":
    main()
