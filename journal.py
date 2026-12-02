"""Har trade waqia trades_log.jsonl mein mehfooz karne wala journal."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import threading
from typing import Any


class Journal:
    """Har waqia (open, close, trail, skip, error, post_loss) JSONL line mein likhta hai."""

    def __init__(self, path: str | Path = "trades_log.jsonl") -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, event: str, **fields: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "event": event,
            **fields,
        }
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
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
