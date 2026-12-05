"""Wall-clock helpers shared by all devices. All stored timestamps are UTC epoch milliseconds; schedules (rules) use
the Pi's local time, so the dashboard shows that clock and its timezone."""

from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path


def now_ms() -> int:
    return int(time.time() * 1000)


def system_timezone() -> str:
    """The Pi's timezone name, e.g. "Asia/Colombo" (as set by `timedatectl set-timezone`), else its abbreviation."""
    if tz := os.environ.get("TZ", "").lstrip(":"):
        return tz
    try:
        target = str(Path("/etc/localtime").resolve())
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    try:
        return Path("/etc/timezone").read_text().strip() or time.tzname[0]
    except OSError:
        return time.tzname[0]


def local_clock(now: datetime | None = None) -> dict:
    """The Pi's local time, timezone and UTC offset, for the dashboard."""
    now = (now or datetime.now()).astimezone()
    offset = now.utcoffset()
    return {
        "now": now.strftime("%Y-%m-%d %H:%M"),
        "timezone": system_timezone(),
        "utc_offset_min": 0 if offset is None else round(offset.total_seconds() / 60),
    }
