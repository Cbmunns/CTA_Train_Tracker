"""Thread-safe hard rate limiter for the CTA Train Tracker API.

Enforces two strict, non-negotiable caps before ANY outbound API transaction:
  1. Per-minute sliding window cap: MAX_TX_PER_MINUTE = 30 transactions / 60s
  2. Daily rolling calendar cap:    MAX_TX_PER_DAY    = 50,000 transactions / day

Notes:
- Uses a monotonic clock for the 60-second sliding window so wall-clock
  adjustments cannot bypass the per-minute limit.
- Persists the daily transaction count to a local JSON state file so restarts
  cannot accidentally exceed the CTA daily quota.
- Accepts injectable ``monotonic_fn``, ``wall_time_fn``, and ``sleep_fn`` so
  ``test_cta_app.py`` can simulate thousands of transactions deterministically
  against this exact production code.
- IMPORTANT: Whenever this module is updated, update ``test_cta_app.py`` in the
  same change and keep ``RATE_LIMIT_SPEC_VERSION`` synchronized.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
from typing import Callable, Deque, List, Optional

from backend.cta_logging import get_logger

_log = get_logger("rate_limiter")

RATE_LIMIT_SPEC_VERSION = "1.0.0"

# Hard caps mandated by application policy and CTA Train Tracker API quota.
MAX_TX_PER_MINUTE = 30
WINDOW_SECONDS = 60.0
MAX_TX_PER_DAY = 50_000

# Default minimum spacing between consecutive transactions (extra burst guard).
# 2.0s spacing guarantees <= 30 tx/min even before the sliding window triggers;
# the sliding window itself remains the primary hard enforcement mechanism.
DEFAULT_MIN_INTERVAL_SECONDS = 0.0

DEFAULT_STATE_FILE = Path(__file__).resolve().parent.parent / ".cta_rate_state.json"


class RateLimitExceededError(RuntimeError):
    """Raised when an API call cannot proceed without violating rate limits."""

    def __init__(self, message: str, reason: str, retry_after_seconds: float) -> None:
        super().__init__(message)
        self.reason = reason  # "per_minute" or "per_day"
        self.retry_after_seconds = max(0.0, retry_after_seconds)


@dataclass(frozen=True)
class RateLimitSnapshot:
    """Point-in-time telemetry snapshot of rate limiter usage."""

    tx_last_minute: int
    max_per_minute: int
    tx_today: int
    max_per_day: int
    utc_day: str
    seconds_until_next_slot: float
    total_acquired: int
    total_blocked: int


class RateLimiter:
    """Strict sliding-window (30/min) and daily (50,000/day) transaction gate."""

    def __init__(
        self,
        max_per_minute: int = MAX_TX_PER_MINUTE,
        window_seconds: float = WINDOW_SECONDS,
        max_per_day: int = MAX_TX_PER_DAY,
        min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
        state_file: Optional[Path] = DEFAULT_STATE_FILE,
        persist_state: bool = True,
        monotonic_fn: Callable[[], float] = time.monotonic,
        wall_time_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_per_minute <= 0 or max_per_minute > MAX_TX_PER_MINUTE:
            raise ValueError(
                f"max_per_minute must be between 1 and {MAX_TX_PER_MINUTE} "
                f"(got {max_per_minute})"
            )
        if max_per_day <= 0 or max_per_day > MAX_TX_PER_DAY:
            raise ValueError(
                f"max_per_day must be between 1 and {MAX_TX_PER_DAY} "
                f"(got {max_per_day})"
            )
        if window_seconds < WINDOW_SECONDS:
            raise ValueError(
                f"window_seconds must be at least {WINDOW_SECONDS}s "
                f"(got {window_seconds}s)"
            )
        if min_interval_seconds < 0.0:
            raise ValueError("min_interval_seconds cannot be negative")

        self.max_per_minute = max_per_minute
        self.window_seconds = float(window_seconds)
        self.max_per_day = max_per_day
        self.min_interval_seconds = float(min_interval_seconds)
        self.state_file = Path(state_file) if state_file is not None else None
        self.persist_state = bool(persist_state and self.state_file is not None)

        self._monotonic = monotonic_fn
        self._wall_time = wall_time_fn
        self._sleep = sleep_fn
        self._lock = threading.Lock()

        # Sliding window of monotonic timestamps for acquired transactions.
        self._minute_timestamps: Deque[float] = deque()
        # Full audit trail of recent monotonic timestamps (up to last 2,000).
        self._audit_monotonic: Deque[float] = deque(maxlen=2_000)

        self._utc_day = self._current_utc_day()
        self._tx_today = 0
        self._total_acquired = 0
        self._total_blocked = 0
        self._last_tx_monotonic: Optional[float] = None

        if self.persist_state:
            self._load_daily_state()

    def _current_utc_day(self) -> str:
        return datetime.fromtimestamp(self._wall_time(), tz=timezone.utc).strftime(
            "%Y-%m-%d"
        )

    def _seconds_until_next_utc_day(self) -> float:
        now = datetime.fromtimestamp(self._wall_time(), tz=timezone.utc)
        next_day = datetime(
            now.year, now.month, now.day, tzinfo=timezone.utc
        ).timestamp() + 86_400.0
        return max(1.0, next_day - now.timestamp())

    def _roll_day_if_needed_locked(self) -> None:
        current_day = self._current_utc_day()
        if current_day != self._utc_day:
            self._utc_day = current_day
            self._tx_today = 0
            if self.persist_state:
                self._save_daily_state_locked()

    def _prune_window_locked(self, now_mono: float) -> None:
        cutoff = now_mono - self.window_seconds
        while self._minute_timestamps and self._minute_timestamps[0] <= cutoff:
            self._minute_timestamps.popleft()

    def _retry_after_locked(self, now_mono: float) -> tuple[Optional[str], float]:
        self._roll_day_if_needed_locked()
        self._prune_window_locked(now_mono)

        if self._tx_today >= self.max_per_day:
            return "per_day", self._seconds_until_next_utc_day()

        wait_seconds = 0.0
        reason: Optional[str] = None

        if len(self._minute_timestamps) >= self.max_per_minute:
            oldest = self._minute_timestamps[0]
            window_wait = (oldest + self.window_seconds) - now_mono
            if window_wait > wait_seconds:
                wait_seconds = window_wait
                reason = "per_minute"

        if self.min_interval_seconds > 0.0 and self._last_tx_monotonic is not None:
            spacing_wait = (self._last_tx_monotonic + self.min_interval_seconds) - now_mono
            if spacing_wait > wait_seconds:
                wait_seconds = spacing_wait
                reason = "per_minute"

        if reason is not None:
            return reason, max(0.0, wait_seconds)
        return None, 0.0

    def _load_daily_state(self) -> None:
        if self.state_file is None or not self.state_file.exists():
            return
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        saved_day = raw.get("utc_day")
        saved_count = raw.get("tx_today")
        if saved_day == self._utc_day and isinstance(saved_count, int) and saved_count >= 0:
            self._tx_today = saved_count

    def _save_daily_state_locked(self) -> None:
        if self.state_file is None:
            return
        payload = {
            "utc_day": self._utc_day,
            "tx_today": self._tx_today,
            "max_per_day": self.max_per_day,
            "max_per_minute": self.max_per_minute,
        }
        tmp_path = self.state_file.parent / f"{self.state_file.name}.{os.getpid()}.tmp"
        try:
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp_path.replace(self.state_file)
        except OSError as exc:
            # Never crash the app if the state file is temporarily unwritable.
            _log.warning("Could not persist daily rate-limit state to %s: %s", self.state_file, exc)
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _record_acquisition_locked(self, now_mono: float) -> None:
        self._minute_timestamps.append(now_mono)
        self._audit_monotonic.append(now_mono)
        self._last_tx_monotonic = now_mono
        self._tx_today += 1
        self._total_acquired += 1
        if self.persist_state:
            self._save_daily_state_locked()

    def acquire(self) -> None:
        """Reserve one transaction slot or raise RateLimitExceededError immediately."""
        with self._lock:
            now_mono = self._monotonic()
            reason, retry_after = self._retry_after_locked(now_mono)
            if reason is not None:
                self._total_blocked += 1
                _log.warning(
                    "Blocked CTA API transaction (%s); retry_after=%.2fs (1m=%d/%d, day=%d/%d)",
                    reason,
                    retry_after,
                    len(self._minute_timestamps),
                    self.max_per_minute,
                    self._tx_today,
                    self.max_per_day,
                )
                if reason == "per_day":
                    raise RateLimitExceededError(
                        f"Daily CTA API limit reached ({self._tx_today}/{self.max_per_day}). "
                        f"Try again in {retry_after:.0f}s.",
                        reason=reason,
                        retry_after_seconds=retry_after,
                    )
                raise RateLimitExceededError(
                    f"Per-minute CTA API limit reached "
                    f"({len(self._minute_timestamps)}/{self.max_per_minute} in last "
                    f"{self.window_seconds:.0f}s). Wait {retry_after:.2f}s.",
                    reason=reason,
                    retry_after_seconds=retry_after,
                )

            self._record_acquisition_locked(now_mono)

    def try_acquire(self) -> bool:
        """Non-blocking slot acquisition. Returns True if permitted, False otherwise."""
        try:
            self.acquire()
            return True
        except RateLimitExceededError:
            return False

    def wait_and_acquire(self, max_wait_seconds: Optional[float] = None) -> None:
        """Wait until a per-minute slot opens (never waits past daily cap)."""
        deadline: Optional[float] = None
        if max_wait_seconds is not None:
            deadline = self._monotonic() + max(0.0, max_wait_seconds)

        while True:
            with self._lock:
                now_mono = self._monotonic()
                reason, retry_after = self._retry_after_locked(now_mono)
                if reason is None:
                    self._record_acquisition_locked(now_mono)
                    return
                if reason == "per_day":
                    self._total_blocked += 1
                    raise RateLimitExceededError(
                        f"Daily CTA API limit reached ({self._tx_today}/{self.max_per_day}).",
                        reason=reason,
                        retry_after_seconds=retry_after,
                    )
                if deadline is not None and now_mono + retry_after > deadline:
                    self._total_blocked += 1
                    raise RateLimitExceededError(
                        f"Would exceed max_wait_seconds ({max_wait_seconds:.2f}s) "
                        f"waiting {retry_after:.2f}s for next rate-limit slot.",
                        reason=reason,
                        retry_after_seconds=retry_after,
                    )
            self._sleep(max(0.01, retry_after))

    def snapshot(self) -> RateLimitSnapshot:
        """Return current rate-limit usage telemetry."""
        with self._lock:
            now_mono = self._monotonic()
            reason, retry_after = self._retry_after_locked(now_mono)
            return RateLimitSnapshot(
                tx_last_minute=len(self._minute_timestamps),
                max_per_minute=self.max_per_minute,
                tx_today=self._tx_today,
                max_per_day=self.max_per_day,
                utc_day=self._utc_day,
                seconds_until_next_slot=retry_after if reason is not None else 0.0,
                total_acquired=self._total_acquired,
                total_blocked=self._total_blocked,
            )

    def get_audit_timestamps(self) -> List[float]:
        """Return a copy of recorded monotonic transaction timestamps."""
        with self._lock:
            return list(self._audit_monotonic)
