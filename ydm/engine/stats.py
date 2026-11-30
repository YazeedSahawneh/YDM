"""Download analytics: how much came down when, how fast, what kind of files, and the network's ups and downs.

Kept in %APPDATA%\\YDM\\stats.json, apart from the download list, so clearing the list keeps the history.
  minutes  {epoch minute: bytes}     the last 2 days     (the "last hour" chart)
  hours    {epoch hour: bytes}       the last 120 days   (the "24 hours" / "7 days" charts)
  days     {"YYYY-MM-DD": bytes}     forever             (the "30 days" chart, totals)
  records  one per finished download: name, type, size, time spent, average and peak speed
  events   network changes: offline / online / changed, with the network's name and address
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from ..config import CATEGORY_NAMES, category_for

KEEP_MINUTES = 2 * 24 * 60
KEEP_HOURS = 120 * 24
KEEP_RECORDS = 3000
KEEP_EVENTS = 300
SPANS = {"hour": (60, 60), "day": (24, 3600), "week": (7 * 24, 3600), "month": (30, 86400)}   # (buckets, seconds each)


def _day(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d")


class Stats:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._dirty = False
        self.minutes: dict[int, int] = {}
        self.hours: dict[int, int] = {}
        self.days: dict[str, int] = {}
        self.records: list[dict] = []
        self.events: list[dict] = []
        self.peak = 0.0                           # the fastest total speed ever seen (bytes/s)
        self.peak_at = 0.0
        self._load()

    # ------------------------------------------------------------- recording
    def add_bytes(self, n: int, now: float | None = None) -> None:
        if n <= 0:
            return
        now = time.time() if now is None else now
        m, h, d = int(now // 60), int(now // 3600), _day(now)
        with self._lock:
            self.minutes[m] = self.minutes.get(m, 0) + n
            self.hours[h] = self.hours.get(h, 0) + n
            self.days[d] = self.days.get(d, 0) + n
            self._dirty = True

    def note_speed(self, bps: float, now: float | None = None) -> None:
        if bps > self.peak:
            self.peak, self.peak_at = bps, time.time() if now is None else now
            self._dirty = True

    def record(self, item) -> None:
        """A download finished: what it was, how long it took, how fast it went."""
        name = item.filename or item.title or ""
        rec = {
            "id": item.id, "name": name, "ext": (name.rsplit(".", 1)[-1].lower() if "." in name else ""),
            "category": "Video" if item.kind == "video" else category_for(name),
            "size": max(0, item.total), "seconds": round(item.active_seconds, 1),
            "avg": (item.total / item.active_seconds) if item.active_seconds > 0 and item.total > 0 else 0.0,
            "peak": item.peak_speed, "finished": item.finished or time.time(),
            "host": _host(item.url), "kind": item.kind,
        }
        with self._lock:
            self.records = [r for r in self.records if r.get("id") != item.id]
            self.records.append(rec)
            self.records = self.records[-KEEP_RECORDS:]
            self._dirty = True

    def backfill(self, items) -> int:
        """Finished downloads from before the analytics existed: their type and size count (speed unknown)."""
        with self._lock:
            known = {r.get("id") for r in self.records}
        added = 0
        for item in items:
            if item.status == "Completed" and item.id not in known and item.total > 0:
                name = item.filename or item.title or ""
                with self._lock:
                    self.records.append({
                        "id": item.id, "name": name, "ext": name.rsplit(".", 1)[-1].lower() if "." in name else "",
                        "category": "Video" if item.kind == "video" else category_for(name),
                        "size": item.total, "seconds": 0, "avg": 0.0, "peak": 0.0,
                        "finished": item.finished or item.added, "host": _host(item.url), "kind": item.kind,
                        "old": True})
                added += 1
        if added:
            with self._lock:
                self.records.sort(key=lambda r: r.get("finished", 0))
                self.records = self.records[-KEEP_RECORDS:]
                self._dirty = True
        return added

    def event(self, kind: str, detail: str = "", network: str = "", address: str = "") -> None:
        with self._lock:
            self.events.append({"t": time.time(), "kind": kind, "detail": detail, "network": network,
                                "address": address})
            self.events = self.events[-KEEP_EVENTS:]
            self._dirty = True

    # --------------------------------------------------------------- reading
    def series(self, span: str, now: float | None = None) -> list[tuple[float, int]]:
        """[(start time, bytes)] oldest first: the last hour by minute, 24 h / 7 days by hour, 30 days by day."""
        now = time.time() if now is None else now
        count, step = SPANS[span]
        with self._lock:
            if span == "hour":
                cur = int(now // 60)
                return [((cur - i) * 60, self.minutes.get(cur - i, 0)) for i in range(count - 1, -1, -1)]
            if span in ("day", "week"):
                cur = int(now // 3600)
                return [((cur - i) * 3600, self.hours.get(cur - i, 0)) for i in range(count - 1, -1, -1)]
            today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
            out = []
            for i in range(count - 1, -1, -1):
                d = today - timedelta(days=i)
                out.append((d.timestamp(), self.days.get(d.strftime("%Y-%m-%d"), 0)))
            return out

    def total_since(self, since: float) -> int:
        """Bytes downloaded since a moment (whole days before today come from the daily totals)."""
        with self._lock:
            if time.time() - since <= 2 * 86400:
                return sum(v for k, v in self.minutes.items() if k * 60 >= since)
            day = _day(since)
            return sum(v for k, v in self.days.items() if k >= day)

    def total(self) -> int:
        with self._lock:
            return sum(self.days.values())

    def by_type(self) -> list[dict]:
        """Per file type: how many and how many bytes, the biggest first."""
        with self._lock:
            recs = list(self.records)
        out = {c: {"category": c, "count": 0, "bytes": 0} for c in CATEGORY_NAMES}
        for r in recs:
            c = out.setdefault(r.get("category") or "Other", {"category": r.get("category"), "count": 0, "bytes": 0})
            c["count"] += 1
            c["bytes"] += r.get("size", 0)
        return sorted((v for v in out.values() if v["count"]), key=lambda v: -v["bytes"])

    def speeds(self) -> dict:
        """Average speed (all bytes over all time spent, measured downloads only) and the fastest one."""
        with self._lock:
            recs = [r for r in self.records if r.get("seconds", 0) > 0 and r.get("size", 0) > 0]
            peak, peak_at = self.peak, self.peak_at
        size = sum(r["size"] for r in recs)
        secs = sum(r["seconds"] for r in recs)
        fastest = max(recs, key=lambda r: r.get("avg", 0), default=None)
        return {"average": size / secs if secs else 0.0, "peak": peak, "peak_at": peak_at,
                "fastest": fastest, "measured": len(recs)}

    def recent(self, n: int = 50) -> list[dict]:
        with self._lock:
            return list(reversed(self.records[-n:]))

    def recent_events(self, n: int = 30) -> list[dict]:
        with self._lock:
            return list(reversed(self.events[-n:]))

    def hosts(self, n: int = 6) -> list[tuple[str, int, int]]:
        with self._lock:
            recs = list(self.records)
        agg: dict[str, list[int]] = {}
        for r in recs:
            a = agg.setdefault(r.get("host") or "?", [0, 0])
            a[0] += r.get("size", 0)
            a[1] += 1
        return sorted(((h, b, c) for h, (b, c) in agg.items()), key=lambda x: -x[1])[:n]

    def clear(self) -> None:
        with self._lock:
            self.minutes, self.hours, self.days, self.records, self.events = {}, {}, {}, [], []
            self.peak = self.peak_at = 0.0
            self._dirty = True

    # ----------------------------------------------------------- persistence
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        try:
            self.minutes = {int(k): int(v) for k, v in data.get("minutes", {}).items()}
            self.hours = {int(k): int(v) for k, v in data.get("hours", {}).items()}
            self.days = {str(k): int(v) for k, v in data.get("days", {}).items()}
            self.records = [r for r in data.get("records", []) if isinstance(r, dict)]
            self.events = [e for e in data.get("events", []) if isinstance(e, dict)]
            self.peak = float(data.get("peak", 0.0))
            self.peak_at = float(data.get("peak_at", 0.0))
        except (TypeError, ValueError):
            pass                                  # keep what parsed; a broken file must not stop YDM
        self._trim()

    def _trim(self) -> None:
        now = time.time()
        m0, h0 = int(now // 60) - KEEP_MINUTES, int(now // 3600) - KEEP_HOURS
        self.minutes = {k: v for k, v in self.minutes.items() if k >= m0}
        self.hours = {k: v for k, v in self.hours.items() if k >= h0}

    def save(self, force: bool = False) -> None:
        if not (self._dirty or force):
            return
        with self._lock:
            self._trim()
            payload = {"version": 1, "minutes": self.minutes, "hours": self.hours, "days": self.days,
                       "records": self.records, "events": self.events, "peak": self.peak, "peak_at": self.peak_at}
            self._dirty = False
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass


def _host(url: str) -> str:
    from urllib.parse import urlparse
    try:
        return (urlparse(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""
