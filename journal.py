"""Har trade waqia trades_log.jsonl aur account-scoped learning_journal.jsonl mein mehfooz karne wala journal."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import threading
from typing import Any
import uuid


def normalize_account_id(raw_id: str | None) -> str:
    """Normalizes Exness account number into '#123456' format or 'default'."""
    txt = str(raw_id or "").strip()
    if not txt or txt.lower() == "default":
        return "default"
    digits = re.search(r"\d{4,14}", txt)
    if digits:
        return f"#{digits.group(0)}"
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", txt)
    return f"#{cleaned}" if cleaned else "default"


def account_slug(account_id: str | None) -> str:
    """Returns filesystem-safe account slug ('default' or digits)."""
    norm = normalize_account_id(account_id)
    if norm == "default":
        return "default"
    return re.sub(r"[^A-Za-z0-9_-]", "", norm.lstrip("#")) or "default"


def extract_setup_pattern(side: str, reason: str) -> str:
    """Normalizes strategy signal reason into a repeatable setup pattern key."""
    s = str(side or "").strip().lower() or "trade"
    r = str(reason or "").strip().lower()
    r = re.sub(r"^\[[^\]]+\]\s*", "", r)
    r = re.sub(r"\+ai\(\d+%\)", "", r)
    r = re.sub(r"@[\d.,]+", "", r)
    r = re.sub(r"\(\d+%\)", "", r)
    r = re.sub(r"\s+", "-", r).strip("-_ ")
    if not r:
        r = "setup"
    return f"{s}:{r[:48]}"


class Journal:
    """Har waqia (open, close, trail, skip, error, post_loss) JSONL line mein likhta hai."""

    def __init__(self, path: str | Path = "trades_log.jsonl", *, account_id: str | None = None) -> None:
        self.path = Path(path)
        self.account_id = normalize_account_id(account_id)
        self._lock = threading.Lock()

    def set_account(self, account_id: str | None) -> None:
        with self._lock:
            self.account_id = normalize_account_id(account_id)

    def record(self, event: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            acc = fields.pop("account_id", None) or self.account_id
            entry: dict[str, Any] = {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "event": event,
                "account_id": acc,
                **fields,
            }
            line = json.dumps(entry, ensure_ascii=False)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
            return entry

    def read_all(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self.path.exists():
                return []
            records: list[dict[str, Any]] = []
            for line in self.path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    records.append(json.loads(line))
            return records


class LearningJournal:
    """
    Persistent account-isolated trade memory (learning_journal.jsonl / learning_journal_<id>.jsonl).
    Advisory only: remembers full trade context & warns on repeat pattern losses; NEVER trades or blocks.
    """

    def __init__(
        self,
        base_dir: str | Path = ".",
        *,
        account_id: str | None = None,
        file_path: str | Path | None = None,
    ) -> None:
        self.base_dir = Path(base_dir)
        self._explicit_default_path = Path(file_path) if file_path is not None else (self.base_dir / "learning_journal.jsonl")
        self.account_id = normalize_account_id(account_id)
        self._lock = threading.RLock()
        self.path = self._resolve_path(self.account_id)
        self._entries: list[dict[str, Any]] = []
        self._load_locked()

    def _resolve_path(self, acc_id: str) -> Path:
        if acc_id == "default":
            return self._explicit_default_path
        slug = account_slug(acc_id)
        stem = self._explicit_default_path.stem
        suffix = self._explicit_default_path.suffix or ".jsonl"
        return self._explicit_default_path.parent / f"{stem}_{slug}{suffix}"

    def _load_locked(self) -> None:
        self._entries = []
        if not self.path.exists():
            return
        try:
            for raw in self.path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line:
                    continue
                rec = json.loads(line)
                if isinstance(rec, dict):
                    rec_acc = normalize_account_id(rec.get("account_id") or self.account_id)
                    if self.account_id == "default" or rec_acc == self.account_id:
                        self._entries.append(rec)
        except Exception:
            self._entries = []

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        lines = [json.dumps(e, ensure_ascii=False) + "\n" for e in self._entries]
        tmp_path.write_text("".join(lines), encoding="utf-8")
        tmp_path.replace(self.path)

    def switch_account(self, new_account_id: str | None) -> tuple[bool, int, str]:
        """Closes old account memory cleanly and loads isolated memory for new_account_id."""
        with self._lock:
            norm = normalize_account_id(new_account_id)
            if norm == self.account_id:
                return False, len(self._entries), norm
            # Flush old account before detaching memory
            if self._entries:
                self._save_locked()
            self._entries = []
            self.account_id = norm
            self.path = self._resolve_path(norm)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                self.path.write_text("", encoding="utf-8")
            self._load_locked()
            return True, len(self._entries), norm

    @property
    def entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._entries]

    def read_all(self) -> list[dict[str, Any]]:
        return self.entries

    def record_open(
        self,
        *,
        symbol: str = "XAU/USD",
        side: str,
        lot_size: float,
        entry_price: float,
        tp: float,
        sl: float,
        signal_reason: str,
        ai_confidence: int | None = None,
        news_status: str = "clear",
        spread_at_entry: float | None = None,
        trade_id: str | None = None,
        entry_time: str | None = None,
        source: str = "agent",
    ) -> dict[str, Any]:
        with self._lock:
            tid = trade_id or f"tr_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            side_u = str(side or "").strip().upper()
            rec: dict[str, Any] = {
                "trade_id": tid,
                "account_id": self.account_id,
                "source": str(source or "agent").strip().lower(),
                "symbol": symbol,
                "side": side_u,
                "lot_size": round(float(lot_size), 4),
                "entry_time": entry_time or datetime.now().isoformat(timespec="seconds"),
                "entry_price": round(float(entry_price), 2),
                "tp": round(float(tp), 2),
                "sl": round(float(sl), 2),
                "signal_reason": str(signal_reason or ""),
                "setup_pattern": extract_setup_pattern(side_u, signal_reason),
                "ai_confidence": int(ai_confidence) if ai_confidence is not None else None,
                "news_status": str(news_status or "clear"),
                "spread_at_entry": round(float(spread_at_entry), 4) if spread_at_entry is not None else None,
                "verified_in_terminal": None,
                "verification_note": "pending",
                "reconciliation_status": "open",
                "exit_time": None,
                "exit_price": None,
                "pnl_usd": None,
                "outcome": "open",
            }
            self._entries.append(rec)
            self._save_locked()
            return dict(rec)

    def _find_entry_locked(self, trade_id: str) -> dict[str, Any] | None:
        for rec in reversed(self._entries):
            if rec.get("trade_id") == trade_id:
                return rec
        return None

    def mark_verification(
        self,
        trade_id: str,
        *,
        verified: bool | None,
        note: str,
        status: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            rec = self._find_entry_locked(trade_id)
            if rec is None:
                return None
            rec["verified_in_terminal"] = verified
            rec["verification_note"] = str(note)
            if status is not None:
                rec["reconciliation_status"] = status
            self._save_locked()
            return dict(rec)

    def record_close(
        self,
        trade_id: str,
        *,
        exit_price: float | None,
        pnl_usd: float | None,
        outcome: str,
        close_reason: str = "",
        status: str = "closed",
        exit_time: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            rec = self._find_entry_locked(trade_id)
            if rec is None:
                return None
            if status == "unknown":
                rec["reconciliation_status"] = "unknown"
                rec["outcome"] = "unknown"
                rec["close_reason"] = close_reason or "panel unreadable"
            else:
                rec["reconciliation_status"] = status
                rec["exit_time"] = exit_time or datetime.now().isoformat(timespec="seconds")
                rec["exit_price"] = round(float(exit_price), 2) if exit_price is not None else None
                rec["pnl_usd"] = round(float(pnl_usd), 2) if pnl_usd is not None else None
                rec["outcome"] = str(outcome or "closed")
                if close_reason:
                    rec["close_reason"] = close_reason
            self._save_locked()
            return dict(rec)

    def open_entries(self, *, source: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for r in self._entries:
                if r.get("exit_time") is not None or r.get("reconciliation_status") not in ("open", "mismatch", "unknown"):
                    continue
                if source is not None and str(r.get("source", "agent")).lower() != source.lower():
                    continue
                out.append(dict(r))
            return out

    def closed_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._entries if r.get("reconciliation_status") == "closed"]

    def check_setup_caution(self, side: str, signal_reason: str) -> dict[str, Any]:
        """
        Checks past trades on this account for repeated losses on the same setup pattern.
        Returns advisory notice only (never places or vetoes trades).
        """
        pattern = extract_setup_pattern(side, signal_reason)
        with self._lock:
            closed = [r for r in self._entries if r.get("reconciliation_status") == "closed"]
        streak = 0
        last_pnl: float | None = None
        for rec in reversed(closed[-30:]):
            if rec.get("setup_pattern") != pattern:
                continue
            pnl = rec.get("pnl_usd")
            out = str(rec.get("outcome", "")).lower()
            is_loss = out == "loss" or "sl" in out or (pnl is not None and float(pnl) < -1e-6)
            is_win = out == "win" or "tp" in out or (pnl is not None and float(pnl) > 1e-6)
            if is_loss:
                streak += 1
                if last_pnl is None and pnl is not None:
                    last_pnl = float(pnl)
            elif is_win:
                break
        caution = streak >= 2
        msg = (
            f"Caution: Is pattern ({pattern}) par pichli {streak} baar loss hua hai."
            if caution
            else ""
        )
        return {
            "caution": caution,
            "streak": streak,
            "pattern": pattern,
            "last_pnl": last_pnl,
            "message": msg,
        }

    def summary_for_ai(self) -> dict[str, Any]:
        with self._lock:
            closed = [r for r in self._entries if r.get("reconciliation_status") == "closed"]
            wins = sum(1 for r in closed if str(r.get("outcome", "")).lower() == "win")
            losses = sum(1 for r in closed if str(r.get("outcome", "")).lower() == "loss")
            recent = [
                {
                    "side": r.get("side"),
                    "pattern": r.get("setup_pattern"),
                    "outcome": r.get("outcome"),
                    "pnl_usd": r.get("pnl_usd"),
                }
                for r in closed[-5:]
            ]
            return {
                "account_id": self.account_id,
                "remembered_trades": len(self._entries),
                "wins": wins,
                "losses": losses,
                "recent_closed": recent,
            }
