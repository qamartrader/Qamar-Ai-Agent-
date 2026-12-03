"""ForexFactory XML calendar par mabni high-impact news filter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Any
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

USER_AGENT = "trading-agent/1.0"
REQUEST_TIMEOUT_S = 20


def _resolve_timezone(name: str, label: str) -> tuple[Any, bool]:
    try:
        return ZoneInfo(name), False
    except ZoneInfoNotFoundError:
        print(f"[News warning] Timezone '{name}' ({label}) not found - using UTC fallback (check tzdata).")
        return timezone.utc, True


@dataclass(frozen=True)
class NewsEvent:
    title: str
    country: str
    impact: str
    dt: datetime


class NewsFilter:
    """High-impact USD news se pehle/baad nayi trades rokta hai."""

    def __init__(self, config: dict[str, Any], *, preload_events: list[NewsEvent] | None = None) -> None:
        nf = config.get("news_filter", {})
        self.minutes_before = int(nf.get("minutes_before", 15))
        self.minutes_after = int(nf.get("minutes_after", 30))
        self.currencies = {str(c).strip().upper() for c in nf.get("currencies", ["USD"])}
        self.impact = str(nf.get("impact", "High")).strip().lower()
        self.calendar_url = str(
            nf.get("calendar_url", "https://nfs.faireconomy.media/ff_calendar_thisweek.xml")
        )
        self.refresh_minutes = int(nf.get("refresh_minutes", 60))
        self.fail_closed = bool(nf.get("fail_closed", True))
        self.fail_pause_minutes = max(5, int(nf.get("fail_pause_minutes", 30)))

        self.local_tz, self.tz_fallback = _resolve_timezone("Asia/Karachi", "Karachi")
        self.eastern_tz, eastern_fb = _resolve_timezone("America/New_York", "Eastern")
        self.tz_fallback = self.tz_fallback or eastern_fb

        self._lock = threading.Lock()
        self._events: list[NewsEvent] = []
        self.last_error: str | None = None
        self._fail_pause_until: datetime | None = None
        self._last_refresh_mono: float | None = None

        if preload_events is not None:
            self._events = self._filter_events(preload_events)
            self._last_refresh_mono = time.monotonic()

    @classmethod
    def from_events(cls, config: dict[str, Any], events: list[NewsEvent | dict[str, Any]]) -> "NewsFilter":
        """Tests ke liye seedhe events se NewsFilter banata hai (network download nahi)."""
        instance = cls(config, preload_events=[])
        parsed: list[NewsEvent] = []
        for item in events:
            if isinstance(item, NewsEvent):
                dt = item.dt
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=instance.local_tz)
                else:
                    dt = dt.astimezone(instance.local_tz)
                parsed.append(NewsEvent(item.title, item.country, item.impact, dt))
            elif isinstance(item, dict):
                dt_val = item.get("dt")
                if isinstance(dt_val, datetime):
                    dt = dt_val.replace(tzinfo=instance.local_tz) if dt_val.tzinfo is None else dt_val.astimezone(instance.local_tz)
                else:
                    dt = instance._parse_datetime(str(item.get("date", "")), str(item.get("time", "")))
                    if dt is None:
                        continue
                parsed.append(
                    NewsEvent(
                        title=str(item.get("title", "News")),
                        country=str(item.get("country", "")),
                        impact=str(item.get("impact", "")),
                        dt=dt,
                    )
                )
        instance._events = instance._filter_events(parsed)
        return instance

    def _filter_events(self, events: list[NewsEvent]) -> list[NewsEvent]:
        filtered = [
            ev
            for ev in events
            if ev.country.strip().upper() in self.currencies
            and ev.impact.strip().lower() == self.impact
        ]
        filtered.sort(key=lambda e: e.dt)
        return filtered

    def _parse_datetime(self, date_str: str, time_str: str) -> datetime | None:
        d_clean = (date_str or "").strip()
        t_clean = (time_str or "").strip().lower()
        if not d_clean or not t_clean or "all day" in t_clean or "tentative" in t_clean:
            return None

        parsed_dt: datetime | None = None
        for fmt in ("%m-%d-%Y %I:%M%p", "%Y-%m-%d %I:%M%p", "%m-%d-%Y %H:%M", "%Y-%m-%d %H:%M"):
            try:
                parsed_dt = datetime.strptime(f"{d_clean} {t_clean}", fmt)
                break
            except ValueError:
                continue
        if parsed_dt is None:
            return None

        eastern_dt = parsed_dt.replace(tzinfo=self.eastern_tz)
        return eastern_dt.astimezone(self.local_tz)

    def refresh(self) -> bool:
        """ForexFactory XML calendar download karke relevant events update karta hai."""
        try:
            resp = requests.get(
                self.calendar_url,
                timeout=REQUEST_TIMEOUT_S,
                headers={"User-Agent": USER_AGENT},
            )
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
            events: list[NewsEvent] = []
            for node in root.findall(".//event"):
                title = (node.findtext("title") or "").strip()
                country = (node.findtext("country") or "").strip()
                impact = (node.findtext("impact") or "").strip()
                date_str = node.findtext("date") or ""
                time_str = node.findtext("time") or ""
                if country.upper() not in self.currencies or impact.lower() != self.impact:
                    continue
                dt = self._parse_datetime(date_str, time_str)
                if dt is None:
                    continue
                events.append(NewsEvent(title=title, country=country, impact=impact, dt=dt))

            with self._lock:
                self._events = self._filter_events(events)
                self.last_error = None
                self._fail_pause_until = None
                self._last_refresh_mono = time.monotonic()
            return True
        except Exception as exc:
            with self._lock:
                self.last_error = str(exc)
                if self.fail_closed:
                    self._fail_pause_until = datetime.now(self.local_tz) + timedelta(minutes=self.fail_pause_minutes)
            print(f"[News warning] Calendar refresh failed (fail-safe pause active={self.fail_closed}): {exc}")
            return False

    def maybe_refresh(self) -> None:
        with self._lock:
            last = self._last_refresh_mono
        if last is None or (time.monotonic() - last) >= self.refresh_minutes * 60:
            self.refresh()

    def _normalize_now(self, now: datetime | None) -> datetime:
        if now is None:
            return datetime.now(self.local_tz)
        if now.tzinfo is None:
            return now.replace(tzinfo=self.local_tz)
        return now.astimezone(self.local_tz)

    def check(self, now: datetime | None = None) -> tuple[bool, datetime | None, str | None]:
        """Batata hai ke abhi news block hai ya nahi: (blocked, resume_at, title)."""
        current = self._normalize_now(now)
        with self._lock:
            events = list(self._events)
            last_error = self.last_error
            pause_until = self._fail_pause_until

        if self.fail_closed and (last_error or (pause_until is not None and current < pause_until)):
            resume = pause_until if (pause_until is not None and current < pause_until) else (
                current + timedelta(minutes=self.fail_pause_minutes)
            )
            return True, resume, f"calendar unavailable (fail-closed {self.fail_pause_minutes}m pause)"

        active_title: str | None = None
        resume_at: datetime | None = None
        before_td = timedelta(minutes=self.minutes_before)
        after_td = timedelta(minutes=self.minutes_after)

        for ev in events:
            start = ev.dt - before_td
            end = ev.dt + after_td
            if start <= current <= end:
                if resume_at is None or end > resume_at:
                    resume_at = end
                    active_title = ev.title

        if resume_at is not None:
            return True, resume_at, active_title
        return False, None, None

    def next_event(self, now: datetime | None = None) -> NewsEvent | None:
        """Aane wala pehla high-impact event wapas karta hai."""
        current = self._normalize_now(now)
        with self._lock:
            for ev in self._events:
                if ev.dt >= current:
                    return ev
        return None
