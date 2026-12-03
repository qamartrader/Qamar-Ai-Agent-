"""Single-voice configuration helpers (Asad ur-PK-AsadNeural) & lightweight local settings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ASAD_VOICE_ID = "ur-PK-AsadNeural"

DEFAULT_VOICE_CATALOG: list[dict[str, str]] = [
    {"id": ASAD_VOICE_ID, "label": "Urdu Male (Asad)", "lang": "ur"},
]


def default_user_settings_path() -> Path:
    """Returns per-user profile settings path inside the active OS user home directory."""
    return Path.home() / ".qamar_ai_agent_fx" / "user_settings.json"


def get_voice_catalog(_config: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Always returns the single Asad voice catalog."""
    return [dict(v) for v in DEFAULT_VOICE_CATALOG]


def load_user_settings(settings_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(settings_path) if settings_path is not None else default_user_settings_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return dict(data) if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_user_settings(updates: dict[str, Any], settings_path: str | Path | None = None) -> Path:
    path = Path(settings_path) if settings_path is not None else default_user_settings_path()
    current = load_user_settings(path)
    current.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def get_user_voice(
    config: dict[str, Any],
    *,
    settings_path: str | Path | None = None,
) -> str:
    """Always resolves to the single configured Edge voice (ur-PK-AsadNeural)."""
    _ = settings_path
    v = str(config.get("tts", {}).get("voice", ASAD_VOICE_ID)).strip()
    return v or ASAD_VOICE_ID


def set_user_voice(voice_id: str | None = None, *, settings_path: str | Path | None = None) -> Path:
    """Persists the single fixed Asad voice."""
    _ = voice_id
    return save_user_settings({"selected_voice": ASAD_VOICE_ID}, settings_path=settings_path)


def get_user_rr_ratio(
    config: dict[str, Any],
    *,
    settings_path: str | Path | None = None,
) -> float:
    """Returns persisted custom TP/SL ratio (1.0..10.0) if saved, else config default."""
    saved = load_user_settings(settings_path).get("rr_ratio")
    if saved is not None:
        try:
            rv = float(saved)
            if 1.0 <= rv <= 10.0:
                return round(rv, 2)
        except (TypeError, ValueError):
            pass
    tcfg = config.get("trading", {})
    scfg = config.get("strategy", {})
    raw = tcfg.get("rr_ratio", scfg.get("rr_ratio", 3.0))
    try:
        rv = float(raw)
        return round(min(10.0, max(1.0, rv)), 2)
    except (TypeError, ValueError):
        return 3.0


def set_user_rr_ratio(ratio: float, *, settings_path: str | Path | None = None) -> Path:
    """Persists user custom TP/SL ratio cleanly in user_settings.json."""
    rv = round(float(ratio), 2)
    if not (1.0 <= rv <= 10.0):
        raise ValueError("Ratio must be between 1.0 and 10.0.")
    return save_user_settings({"rr_ratio": rv}, settings_path=settings_path)
