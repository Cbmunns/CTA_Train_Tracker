"""Zero-dependency Chicago timezone (America/Chicago) helpers for CTA timestamps.

CTA Train Tracker API timestamps (``tmst``, ``prdt``, ``arrT``) are emitted in
Chicago local time without an offset. Using an explicit America/Chicago tzinfo
prevents off-by-1-hour countdown and age bugs across DST transitions or when the
app runs on a machine outside Central Time.

Uses Python's stdlib ``zoneinfo.ZoneInfo("America/Chicago")`` when OS tzdata is
available, falling back cleanly to a pure-stdlib US Central DST ``tzinfo``
(2nd Sunday in March 02:00 CST -> 1st Sunday in November 02:00 CDT) on Windows
environments where the optional third-party ``tzdata`` package is not installed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_ZERO = timedelta(0)
_HOUR = timedelta(hours=1)
_CST_OFFSET = timedelta(hours=-6)


def _nth_sunday(year: int, month: int, n: int) -> datetime:
    """Return naive 02:00 local date of the ``n``-th Sunday in ``(year, month)``."""
    first = datetime(year, month, 1, 2, 0)
    # weekday(): Monday=0 .. Sunday=6
    days_to_sunday = (6 - first.weekday()) % 7
    return first + timedelta(days=days_to_sunday + 7 * (n - 1))


class _USCentralFallbackTz(tzinfo):
    """Pure-stdlib America/Chicago tzinfo following post-2007 US DST & PEP 495 fold rules."""

    def dst(self, dt: Optional[datetime]) -> timedelta:
        if dt is None or dt.tzinfo is None:
            return _ZERO
        start = _nth_sunday(dt.year, 3, 2)      # 2nd Sunday in March, 02:00 CST
        end_wall = _nth_sunday(dt.year, 11, 1)  # 1st Sunday in November, 02:00 wall
        ambig_start = end_wall - _HOUR          # 1st Sunday in November, 01:00 wall
        naive = dt.replace(tzinfo=None)
        if naive < start or naive >= end_wall:
            return _ZERO
        if ambig_start <= naive < end_wall:
            return _ZERO if dt.fold == 1 else _HOUR
        return _HOUR

    def utcoffset(self, dt: Optional[datetime]) -> timedelta:
        return _CST_OFFSET + self.dst(dt)

    def tzname(self, dt: Optional[datetime]) -> str:
        return "CDT" if self.dst(dt) != _ZERO else "CST"

    def fromutc(self, dt: datetime) -> datetime:
        if not isinstance(dt, datetime):
            raise TypeError("fromutc() requires a datetime argument")
        if dt.tzinfo is not self:
            raise ValueError("dt.tzinfo is not self")
        utc_naive = dt.replace(tzinfo=None, fold=0)
        # Exact UTC transition instants for post-2007 US Central Time:
        #   Spring forward: 2nd Sun Mar 02:00 CST = 08:00 UTC
        #   Fall back:      1st Sun Nov 02:00 CDT = 07:00 UTC (repeated hour 07:00..08:00 UTC)
        dst_start_utc = _nth_sunday(utc_naive.year, 3, 2) - _CST_OFFSET
        dst_end_utc = _nth_sunday(utc_naive.year, 11, 1) - (_CST_OFFSET + _HOUR)
        fold_end_utc = dst_end_utc + _HOUR
        if dst_start_utc <= utc_naive < dst_end_utc:
            return (utc_naive + _CST_OFFSET + _HOUR).replace(tzinfo=self, fold=0)
        fold = 1 if dst_end_utc <= utc_naive < fold_end_utc else 0
        return (utc_naive + _CST_OFFSET).replace(tzinfo=self, fold=fold)

    def __repr__(self) -> str:
        return "USCentralFallbackTz('America/Chicago')"


def _load_chicago_tz() -> tzinfo:
    try:
        return ZoneInfo("America/Chicago")
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return _USCentralFallbackTz()


CHICAGO_TZ: tzinfo = _load_chicago_tz()


def chicago_now() -> datetime:
    """Return the current timezone-aware Chicago (America/Chicago) datetime."""
    return datetime.now(tz=CHICAGO_TZ)


def ensure_chicago_tz(dt: datetime) -> datetime:
    """Ensure ``dt`` is timezone-aware in ``CHICAGO_TZ``.

    Naive datetimes are interpreted as Chicago local time (matching CTA API
    strings and deterministic unit-test fixtures). Aware datetimes in other
    zones are converted to ``CHICAGO_TZ``.
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=CHICAGO_TZ)
    return dt.astimezone(CHICAGO_TZ)


def seconds_between(later: datetime, earlier: datetime) -> float:
    """Return ``(later - earlier).total_seconds()``, safely normalizing tzinfo."""
    return (ensure_chicago_tz(later) - ensure_chicago_tz(earlier)).total_seconds()
