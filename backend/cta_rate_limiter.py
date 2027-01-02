"""Thread-safe hard rate limiter for the CTA Train Tracker API (30/min, 50,000/day)."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
from typing import Callable

from backend.cta_logging import get_logger

_log = get_logger("rate_limiter")

# Hard policy caps (must stay decoupled from config/*.py).
RATE_LIMIT_SPEC_VERSION = "1.0.0"
MAX_TX_PER_MINUTE = 30
WINDOW_SECONDS = 60.0
MAX_TX_PER_DAY = 50_000
DEFAULT_MIN_INTERVAL_SECONDS = 0.0
DEFAULT_STATE_FILE = Path(__file__).resolve().parent.parent / ".cta_rate_state.json"


class RateLimitExceededError(RuntimeError):
    def __init__(self, message: str, reason: str, retry_after_seconds: float) -> None:
        super().__init__(message)
        self.reason = reason
        self.retry_after_seconds = max(0.0, retry_after_seconds)


@dataclass(frozen=True)
class RateLimitSnapshot:
    tx_last_minute: int
    max_per_minute: int
    tx_today: int
    max_per_day: int
    utc_day: str
    seconds_until_next_slot: float
    total_acquired: int
    total_blocked: int


class RateLimiter:
    """Strict sliding-window (30/min) and UTC daily (50,000/day) transaction gate."""

    def __init__(
        self,
        max_per_minute: int = MAX_TX_PER_MINUTE,
        window_seconds: float = WINDOW_SECONDS,
        max_per_day: int = MAX_TX_PER_DAY,
        min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
        state_file: Path | None = DEFAULT_STATE_FILE,
        persist_state: bool = True,
        monotonic_fn: Callable[[], float] = time.monotonic,
        wall_time_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if not 1 <= max_per_minute <= MAX_TX_PER_MINUTE:
            raise ValueError(f"max_per_minute must be 1..{MAX_TX_PER_MINUTE} (got {max_per_minute})")
        if not 1 <= max_per_day <= MAX_TX_PER_DAY:
            raise ValueError(f"max_per_day must be 1..{MAX_TX_PER_DAY} (got {max_per_day})")
        if window_seconds < WINDOW_SECONDS:
            raise ValueError(f"window_seconds must be >= {WINDOW_SECONDS}s (got {window_seconds}s)")
        if min_interval_seconds < 0.0:
            raise ValueError("min_interval_seconds cannot be negative")

        self.max_per_minute = max_per_minute
        self.window_seconds = float(window_seconds)
        self.max_per_day = max_per_day
        self.min_interval_seconds = float(min_interval_seconds)
        self.state_file = Path(state_file) if state_file is not None else None
        self.persist_state = bool(persist_state and self.state_file is not None)
        self._monotonic, self._wall_time, self._sleep = monotonic_fn, wall_time_fn, sleep_fn
        self._lock = threading.Lock()
        self._minute_timestamps: deque[float] = deque()
        self._audit_monotonic: deque[float] = deque(maxlen=2_000)
        self._utc_day = self._current_utc_day()
        self._tx_today = self._total_acquired = self._total_blocked = 0
        self._last_tx_monotonic: float | None = None
        if self.persist_state:
            self._load_daily_state()

    def _current_utc_day(self) -> str:
        return datetime.fromtimestamp(self._wall_time(), tz=timezone.utc).strftime("%Y-%m-%d")

    def _seconds_until_next_utc_day(self) -> float:
        now = datetime.fromtimestamp(self._wall_time(), tz=timezone.utc)
        next_day = datetime(now.year, now.month, now.day, tzinfo=timezone.utc).timestamp() + 86_400.0
        return max(1.0, next_day - now.timestamp())

    def _roll_day_if_needed_locked(self) -> None:
        day = self._current_utc_day()
        if day != self._utc_day:
            self._utc_day, self._tx_today = day, 0
            if self.persist_state:
                self._save_daily_state_locked()

    def _prune_window_locked(self, now_mono: float) -> None:
        cutoff = now_mono - self.window_seconds
        while self._minute_timestamps and self._minute_timestamps[0] <= cutoff:
            self._minute_timestamps.popleft()

    def _retry_after_locked(self, now_mono: float) -> tuple[str | None, float]:
        self._roll_day_if_needed_locked()
        self._prune_window_locked(now_mono)
        if self._tx_today >= self.max_per_day:
            return "per_day", self._seconds_until_next_utc_day()
        wait, reason = 0.0, None
        if len(self._minute_timestamps) >= self.max_per_minute:
            w = self._minute_timestamps[0] + self.window_seconds - now_mono
            if w > wait:
                wait, reason = w, "per_minute"
        if self.min_interval_seconds > 0.0 and self._last_tx_monotonic is not None:
            w = self._last_tx_monotonic + self.min_interval_seconds - now_mono
            if w > wait:
                wait, reason = w, "per_minute"
        return (reason, max(0.0, wait)) if reason is not None else (None, 0.0)

    def _load_daily_state(self) -> None:
        if self.state_file is None or not self.state_file.exists():
            return
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict) and raw.get("utc_day") == self._utc_day:
            cnt = raw.get("tx_today")
            if isinstance(cnt, int) and cnt >= 0:
                self._tx_today = cnt

    def _save_daily_state_locked(self) -> None:
        # Atomic PID-scoped temp write + replace() so restarts cannot lose or corrupt daily count.
        if self.state_file is None:
            return
        payload = {"utc_day": self._utc_day, "tx_today": self._tx_today,
                   "max_per_day": self.max_per_day, "max_per_minute": self.max_per_minute}
        tmp = self.state_file.parent / f"{self.state_file.name}.{os.getpid()}.tmp"
        try:
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.state_file)
        except OSError as exc:
            _log.warning("Could not persist daily rate-limit state to %s: %s", self.state_file, exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _record_locked(self, now_mono: float) -> None:
        self._minute_timestamps.append(now_mono)
        self._audit_monotonic.append(now_mono)
        self._last_tx_monotonic = now_mono
        self._tx_today += 1
        self._total_acquired += 1
        if self.persist_state:
            self._save_daily_state_locked()

    def acquire(self) -> None:
        """Reserve one quota slot immediately or raise RateLimitExceededError."""
        with self._lock:
            now_mono = self._monotonic()
            reason, retry = self._retry_after_locked(now_mono)
            if reason is not None:
                self._total_blocked += 1
                _log.warning("Blocked CTA API tx (%s); retry=%.2fs (1m=%d/%d, day=%d/%d)",
                             reason, retry, len(self._minute_timestamps), self.max_per_minute,
                             self._tx_today, self.max_per_day)
                msg = (f"Daily CTA API limit reached ({self._tx_today}/{self.max_per_day}). Retry in {retry:.0f}s."
                       if reason == "per_day"
                       else f"Per-minute CTA API limit reached ({len(self._minute_timestamps)}/{self.max_per_minute} in {self.window_seconds:.0f}s). Wait {retry:.2f}s.")
                raise RateLimitExceededError(msg, reason, retry)
            self._record_locked(now_mono)

    def try_acquire(self) -> bool:
        try:
            self.acquire()
            return True
        except RateLimitExceededError:
            return False

    def wait_and_acquire(self, max_wait_seconds: float | None = None) -> None:
        """Sleep until a per-minute slot opens; never waits past the daily cap."""
        deadline = self._monotonic() + max(0.0, max_wait_seconds) if max_wait_seconds is not None else None
        while True:
            with self._lock:
                now_mono = self._monotonic()
                reason, retry = self._retry_after_locked(now_mono)
                if reason is None:
                    self._record_locked(now_mono)
                    return
                if reason == "per_day":
                    self._total_blocked += 1
                    raise RateLimitExceededError(f"Daily CTA API limit reached ({self._tx_today}/{self.max_per_day}).", reason, retry)
                if deadline is not None and now_mono + retry > deadline:
                    self._total_blocked += 1
                    raise RateLimitExceededError(f"Would exceed max_wait_seconds ({max_wait_seconds:.2f}s) waiting {retry:.2f}s.", reason, retry)
            self._sleep(max(0.01, retry))

    def snapshot(self) -> RateLimitSnapshot:
        with self._lock:
            reason, retry = self._retry_after_locked(self._monotonic())
            return RateLimitSnapshot(
                len(self._minute_timestamps), self.max_per_minute, self._tx_today, self.max_per_day,
                self._utc_day, retry if reason is not None else 0.0, self._total_acquired, self._total_blocked,
            )

    def get_audit_timestamps(self) -> list[float]:
        with self._lock:
            return list(self._audit_monotonic)
