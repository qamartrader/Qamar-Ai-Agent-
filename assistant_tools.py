"""Read-only free assistant tools (clock, live prices, web search, weather, and sandboxed folder read)."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

PROJECT_ROOT = Path(__file__).resolve().parent

_BLOCKED_NAMES = {"ai_key.txt", ".env", "cookies", "login data", "local state"}
_SKIP_DIRS = {".venv", "__pycache__", ".git", "qamar-browser", "models"}

_WEATHER_CODES = {
    0: "saaf aasman",
    1: "zyada saaf",
    2: "halke badal",
    3: "badal chhaye hue",
    45: "dhund",
    48: "ghani dhund",
    51: "halki boonda bandi",
    61: "halki barish",
    63: "barish",
    65: "tez barish",
    80: "barish ke jhonke",
    95: "garaj chamak ke saath barish",
}

OPENAI_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_time",
            "description": "Get the laptop's current date and time in Asia/Karachi timezone.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_price",
            "description": "Get real-time live market price. Uses Exness live terminal for Gold (XAU/USD) and free CoinGecko API for Bitcoin/crypto.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Asset symbol e.g. 'Gold', 'XAU/USD', 'Bitcoin', 'BTC', 'ETH'"}
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web using free DuckDuckGo search for any general question, fact, or live update.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Search query text"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_news",
            "description": "Get today's latest news headlines for any topic using free search.",
            "parameters": {
                "type": "object",
                "properties": {"topic": {"type": "string", "description": "News topic e.g. 'Gold XAUUSD', 'Pakistan', 'crypto'"}},
                "required": ["topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get live current weather for a city using free Open-Meteo API. Defaults to Karachi.",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string", "description": "City name, default Karachi"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files inside the Qamar AI project folder (read-only).",
            "parameters": {
                "type": "object",
                "properties": {"subdir": {"type": "string", "description": "Relative subfolder path, default '.'"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text/code/config file inside the project folder (read-only; secrets blocked).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside the project folder"},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                    "max_lines": {"type": "integer", "description": "Max lines to read (default 60)"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Search text inside files in the Qamar AI project folder (read-only).",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Text to search for"}},
                "required": ["query"],
            },
        },
    },
]


def _is_sensitive_path(rel_path: Path) -> bool:
    parts_low = {p.lower() for p in rel_path.parts}
    if any(b in parts_low for b in _BLOCKED_NAMES) or "qamar-browser" in parts_low:
        return True
    name = rel_path.name.lower()
    return name.endswith(".key") or "secret" in name or "password" in name or "api_key" in name


def _safe_resolve(rel: str, project_root: Path) -> Path | None:
    root = project_root.resolve()
    raw = str(rel or ".").strip().lstrip("/\\")
    try:
        candidate = (root / raw).resolve()
    except Exception:
        return None
    if candidate != root and root not in candidate.parents:
        return None
    if candidate != root:
        rel_p = candidate.relative_to(root)
        if _is_sensitive_path(rel_p):
            return None
    return candidate


def _scrub_secrets(text: str) -> str:
    return re.sub(r"\bnvapi-[A-Za-z0-9_\-]{8,}\b", "[REDACTED_KEY]", str(text))


def build_startup_folder_map(
    project_root: Path = PROJECT_ROOT,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Builds a compact read-only summary of the project folder, config, and recent trades."""
    root = project_root.resolve()
    files: list[str] = []
    for p in sorted(root.iterdir(), key=lambda x: x.name.lower()):
        if p.name in _SKIP_DIRS or p.name.startswith("."):
            continue
        if p.is_file() and not _is_sensitive_path(p.relative_to(root)):
            files.append(p.name)
        elif p.is_dir():
            files.append(p.name + "/")

    cfg = config or {}
    cfg_summary = {
        "agent_name": cfg.get("agent_name", "Qamar AI agent FX"),
        "symbol": cfg.get("terminal", {}).get("symbol", "XAU/USD"),
        "strategy": cfg.get("strategy", {}).get("name", "liquidity_trap"),
        "risk_level": cfg.get("risk", {}).get("level", "Normal"),
        "lots": cfg.get("risk", {}).get("lots", {}),
        "tpsl_fidelity": cfg.get("trading", {}).get("tpsl_fidelity", "strict"),
        "trailing": {
            "trigger_pct": cfg.get("trading", {}).get("trailing_trigger_pct", 0.50),
            "lock_pct": cfg.get("trading", {}).get("trailing_lock_pct", 0.30),
        },
        "news_filter": {
            "enabled": cfg.get("news_filter", {}).get("enabled", True),
            "before_min": cfg.get("news_filter", {}).get("minutes_before", 15),
            "after_min": cfg.get("news_filter", {}).get("minutes_after", 30),
        },
    }

    recent_trades: list[dict[str, Any]] = []
    log_path = root / "trades_log.jsonl"
    if log_path.exists():
        try:
            lines = [ln.strip() for ln in log_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            for raw in lines[-5:]:
                try:
                    ev = json.loads(raw)
                    recent_trades.append(
                        {
                            "t": ev.get("timestamp"),
                            "event": ev.get("event"),
                            "side": ev.get("side"),
                            "result": ev.get("result"),
                            "price": ev.get("entry") or ev.get("price") or ev.get("close_price"),
                        }
                    )
                except Exception:
                    continue
        except Exception:
            pass

    return {
        "folder_name": root.name,
        "files": files[:35],
        "config_summary": cfg_summary,
        "recent_trades_summary": recent_trades,
    }


class AssistantTools:
    """Executes free live info tools and read-only project inspection safely."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        project_root: Path = PROJECT_ROOT,
        live_price_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.config = config
        self.project_root = project_root.resolve()
        self.live_price_provider = live_price_provider
        tcfg = config.get("tools", {})
        self.enabled = bool(tcfg.get("enabled", True))
        self.default_city = str(tcfg.get("default_weather_city", "Karachi")).strip() or "Karachi"
        self.tz_name = str(tcfg.get("timezone", "Asia/Karachi")).strip() or "Asia/Karachi"
        self.max_results = max(1, min(5, int(tcfg.get("max_search_results", 3))))
        self.allow_folder_read = bool(tcfg.get("allow_folder_read", True))
        self.folder_map = build_startup_folder_map(self.project_root, config)

    def get_time(self) -> dict[str, Any]:
        tz = ZoneInfo(self.tz_name)
        now = datetime.now(tz)
        return {
            "timezone": self.tz_name,
            "date": now.strftime("%Y-%m-%d"),
            "weekday": now.strftime("%A"),
            "time_12h": now.strftime("%I:%M %p"),
            "time_24h": now.strftime("%H:%M:%S"),
        }

    def get_price(self, symbol: str) -> dict[str, Any]:
        sym = str(symbol or "").strip()
        low = sym.lower()
        if any(k in low for k in ("gold", "xau", "sona")):
            snap = self.live_price_provider() if self.live_price_provider is not None else {}
            live_px = snap.get("live_price")
            return {
                "symbol": "XAU/USD (Gold)",
                "source": "Exness live terminal",
                "price": live_px,
                "spread": snap.get("spread"),
            }

        coin_map = {
            "btc": "bitcoin",
            "bitcoin": "bitcoin",
            "eth": "ethereum",
            "ethereum": "ethereum",
            "sol": "solana",
            "solana": "solana",
            "bnb": "binancecoin",
        }
        coin_id = next((v for k, v in coin_map.items() if k in low), low or "bitcoin")
        try:
            resp = requests.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": coin_id, "vs_currencies": "usd", "include_24hr_change": "true"},
                timeout=6,
            )
            resp.raise_for_status()
            data = resp.json().get(coin_id) or {}
            return {
                "symbol": coin_id.upper(),
                "source": "CoinGecko",
                "price_usd": data.get("usd"),
                "change_24h_pct": round(float(data["usd_24h_change"]), 2) if data.get("usd_24h_change") is not None else None,
            }
        except Exception as exc:
            return {"symbol": sym or coin_id, "error": f"Price fetch failed: {exc}"}

    def web_search(self, query: str) -> dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            return {"results": []}
        try:
            from ddgs import DDGS  # type: ignore

            rows = list(DDGS().text(q, max_results=self.max_results))
            cleaned = [
                {
                    "title": str(r.get("title", ""))[:120],
                    "snippet": str(r.get("body", ""))[:220],
                }
                for r in rows[: self.max_results]
            ]
            if cleaned:
                return {"query": q, "results": cleaned}
        except Exception as exc:
            err = str(exc)
        else:
            err = ""

        # Lightweight DuckDuckGo Instant Answer fallback
        try:
            r = requests.get(
                "https://api.duckduckgo.com/",
                params={"q": q, "format": "json", "no_html": "1", "skip_disambig": "1"},
                timeout=6,
            )
            r.raise_for_status()
            data = r.json()
            abstract = str(data.get("AbstractText") or "").strip()
            topics = [t.get("Text", "")[:180] for t in (data.get("RelatedTopics") or []) if isinstance(t, dict) and t.get("Text")][: self.max_results]
            return {"query": q, "summary": abstract[:260], "results": topics or ([abstract] if abstract else []), "note": err}
        except Exception as exc2:
            return {"query": q, "error": f"Search failed: {exc2}"}

    def get_news(self, topic: str) -> dict[str, Any]:
        today = datetime.now(ZoneInfo(self.tz_name)).strftime("%Y-%m-%d")
        t = str(topic or "world market").strip()
        try:
            from ddgs import DDGS  # type: ignore

            rows = list(DDGS().news(f"{t}", max_results=self.max_results))
            if rows:
                return {
                    "topic": t,
                    "date": today,
                    "news": [
                        {
                            "title": str(r.get("title", ""))[:120],
                            "date": str(r.get("date", ""))[:32],
                            "source": str(r.get("source", ""))[:40],
                            "snippet": str(r.get("body", ""))[:180],
                        }
                        for r in rows[: self.max_results]
                    ],
                }
        except Exception:
            pass
        return self.web_search(f"{t} {today} latest news")

    def get_weather(self, city: str = "") -> dict[str, Any]:
        target = str(city or self.default_city).strip() or self.default_city
        try:
            geo = requests.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": target, "count": 1, "language": "en", "format": "json"},
                timeout=6,
            )
            geo.raise_for_status()
            results = geo.json().get("results") or []
            if not results:
                return {"city": target, "error": "City not found"}
            loc = results[0]
            wx = requests.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": loc["latitude"],
                    "longitude": loc["longitude"],
                    "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
                    "timezone": "auto",
                },
                timeout=6,
            )
            wx.raise_for_status()
            cur = wx.json().get("current") or {}
            code = int(cur.get("weather_code", 0))
            return {
                "city": loc.get("name", target),
                "country": loc.get("country", ""),
                "temp_c": cur.get("temperature_2m"),
                "humidity_pct": cur.get("relative_humidity_2m"),
                "wind_kmh": cur.get("wind_speed_10m"),
                "condition": _WEATHER_CODES.get(code, f"code {code}"),
            }
        except Exception as exc:
            return {"city": target, "error": f"Weather fetch failed: {exc}"}

    def list_files(self, subdir: str = ".") -> dict[str, Any]:
        if not self.allow_folder_read:
            return {"error": "Folder read disabled"}
        target = _safe_resolve(subdir, self.project_root)
        if target is None or not target.exists() or not target.is_dir():
            return {"error": "Directory not accessible inside project folder"}
        items: list[str] = []
        for entry in sorted(target.iterdir(), key=lambda x: x.name.lower()):
            if entry.name in _SKIP_DIRS:
                continue
            rel = entry.relative_to(self.project_root)
            if _is_sensitive_path(rel):
                continue
            items.append(entry.name + ("/" if entry.is_dir() else ""))
        return {"folder": str(target.relative_to(self.project_root)), "entries": items[:60]}

    def read_file(self, path: str, start_line: int = 1, max_lines: int = 60) -> dict[str, Any]:
        if not self.allow_folder_read:
            return {"error": "Folder read disabled"}
        target = _safe_resolve(path, self.project_root)
        if target is None or not target.exists() or not target.is_file():
            return {"error": "File not accessible inside project folder"}
        try:
            lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception as exc:
            return {"error": f"Could not read file: {exc}"}
        s = max(1, int(start_line or 1))
        lim = max(1, min(100, int(max_lines or 60)))
        slice_lines = lines[s - 1 : s - 1 + lim]
        return {
            "path": str(target.relative_to(self.project_root)),
            "start_line": s,
            "total_lines": len(lines),
            "content": _scrub_secrets("\n".join(slice_lines))[:2800],
        }

    def search_files(self, query: str) -> dict[str, Any]:
        if not self.allow_folder_read:
            return {"error": "Folder read disabled"}
        q = str(query or "").strip()
        if not q:
            return {"matches": []}
        q_low = q.lower()
        matches: list[dict[str, Any]] = []
        for path in sorted(self.project_root.rglob("*")):
            if any(part in _SKIP_DIRS for part in path.parts):
                continue
            if not path.is_file() or path.suffix.lower() not in {".py", ".yaml", ".md", ".bat", ".txt", ".jsonl"}:
                continue
            rel = path.relative_to(self.project_root)
            if _is_sensitive_path(rel):
                continue
            try:
                for idx, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
                    if q_low in line.lower():
                        matches.append({"file": str(rel), "line": idx, "text": _scrub_secrets(line.strip())[:140]})
                        if len(matches) >= 12:
                            return {"query": q, "matches": matches}
            except Exception:
                continue
        return {"query": q, "matches": matches}

    def execute(self, name: str, raw_args: str | dict[str, Any] = "{}") -> str:
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
        except Exception:
            args = {}

        handlers: dict[str, Callable[..., dict[str, Any]]] = {
            "get_time": lambda: self.get_time(),
            "get_price": lambda: self.get_price(str(args.get("symbol", "Gold"))),
            "web_search": lambda: self.web_search(str(args.get("query", ""))),
            "get_news": lambda: self.get_news(str(args.get("topic", "market"))),
            "get_weather": lambda: self.get_weather(str(args.get("city", self.default_city))),
            "list_files": lambda: self.list_files(str(args.get("subdir", "."))),
            "read_file": lambda: self.read_file(
                str(args.get("path", "")),
                int(args.get("start_line", 1)),
                int(args.get("max_lines", 60)),
            ),
            "search_files": lambda: self.search_files(str(args.get("query", ""))),
        }
        fn = handlers.get(str(name).strip())
        if fn is None:
            return json.dumps({"error": f"Unknown tool: {name}"})
        try:
            res = fn()
        except Exception as exc:
            res = {"error": str(exc)}
        return json.dumps(res, ensure_ascii=False, default=str)
