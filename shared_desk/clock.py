"""Deterministic clock for the shared desk.

``SHARED_DESK_NOW`` makes the whole two-club timeline reproducible without
sleeping; every CLI subprocess reads it independently.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone


def now() -> int:
    forced = os.environ.get("SHARED_DESK_NOW")
    if forced:
        return int(float(forced))
    return int(time.time())


def iso(ts: int | float | None = None) -> str:
    value = now() if ts is None else int(ts)
    return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_local(ts: int | float) -> str:
    """Human label in UTC for scenario transcripts."""
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
