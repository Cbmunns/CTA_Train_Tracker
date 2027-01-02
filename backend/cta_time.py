"""America/Chicago timezone helpers with pure-stdlib PEP 495 DST fallback."""
from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_ZERO, _HOUR, _CST = timedelta(0), timedelta(hours=1), timedelta(hours=-6)


def _nth_sunday(year: int, month: int, n: int) -> datetime:
    first = datetime(year, month, 1, 2, 0)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


class _USCentralFallbackTz(tzinfo):
    def dst(self, dt: datetime | None) -> timedelta:
        if dt is None or dt.tzinfo is None:
            return _ZERO
        start, end = _nth_sunday(dt.year, 3, 2), _nth_sunday(dt.year, 11, 1)
        naive = dt.replace(tzinfo=None)
        if naive < start or naive >= end:
            return _ZERO
        if end - _HOUR <= naive < end:
            return _ZERO if dt.fold == 1 else _HOUR
        return _HOUR

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return _CST + self.dst(dt)

    def tzname(self, dt: datetime | None) -> str:
        return "CDT" if self.dst(dt) != _ZERO else "CST"

    def fromutc(self, dt: datetime) -> datetime:
        # Post-2007 US Central DST: spring forward 2nd Sun Mar 08:00 UTC; fall back 1st Sun Nov 07:00 UTC.
        if not isinstance(dt, datetime):
            raise TypeError("fromutc() requires a datetime argument")
        if dt.tzinfo is not self:
            raise ValueError("dt.tzinfo is not self")
        u = dt.replace(tzinfo=None, fold=0)
        dst_start = _nth_sunday(u.year, 3, 2) - _CST
        dst_end = _nth_sunday(u.year, 11, 1) - (_CST + _HOUR)
        if dst_start <= u < dst_end:
            return (u + _CST + _HOUR).replace(tzinfo=self, fold=0)
        return (u + _CST).replace(tzinfo=self, fold=1 if dst_end <= u < dst_end + _HOUR else 0)

    def __repr__(self) -> str:
        return "USCentralFallbackTz('America/Chicago')"


try:
    CHICAGO_TZ: tzinfo = ZoneInfo("America/Chicago")
except (ZoneInfoNotFoundError, KeyError, ValueError):
    CHICAGO_TZ = _USCentralFallbackTz()


def chicago_now() -> datetime:
    return datetime.now(tz=CHICAGO_TZ)


def ensure_chicago_tz(dt: datetime) -> datetime:
    return dt.replace(tzinfo=CHICAGO_TZ) if dt.tzinfo is None else dt.astimezone(CHICAGO_TZ)


def seconds_between(later: datetime, earlier: datetime) -> float:
    return (ensure_chicago_tz(later) - ensure_chicago_tz(earlier)).total_seconds()
