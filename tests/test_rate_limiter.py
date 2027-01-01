"""Hard rate-limiter burst, sustained, concurrency, clock-rollback, and persistence tests."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import threading
import unittest

from backend.cta_api import CTAAPIError, CTATrainClient, RateLimitExceededError
from backend.cta_rate_limiter import RateLimiter
from tests._helpers import FakeClock, RecordingTransport, max_transactions_in_any_60s_window


class TestRateLimiterSimulation(unittest.TestCase):
    def test_rapid_burst_100_calls_blocks_after_30(self) -> None:
        clock = FakeClock()
        transport = RecordingTransport(clock)
        limiter = RateLimiter(
            persist_state=False,
            monotonic_fn=clock.monotonic,
            wall_time_fn=clock.wall_time,
            sleep_fn=clock.sleep,
        )
        client = CTATrainClient(
            rate_limiter=limiter,
            api_key="TEST_KEY_123",
            transport=transport,
        )

        allowed = 0
        blocked = 0
        for _ in range(100):
            try:
                client.fetch_train_positions(wait_for_slot=False)
                allowed += 1
            except RateLimitExceededError as exc:
                self.assertEqual(exc.reason, "per_minute")
                blocked += 1

        self.assertEqual(allowed, 30)
        self.assertEqual(blocked, 70)
        self.assertEqual(len(transport.tx_timestamps), 30)
        self.assertLessEqual(max_transactions_in_any_60s_window(transport.tx_timestamps), 30)

        clock.advance(59.9)
        with self.assertRaises(RateLimitExceededError):
            client.fetch_train_positions(wait_for_slot=False)

        clock.advance(0.2)
        result = client.fetch_train_positions(wait_for_slot=False)
        self.assertGreater(len(result.trains), 0)
        self.assertLessEqual(max_transactions_in_any_60s_window(transport.tx_timestamps), 30)

    def test_sustained_600_transactions_never_exceeds_30_per_minute(self) -> None:
        clock = FakeClock()
        transport = RecordingTransport(clock)
        limiter = RateLimiter(
            persist_state=False,
            monotonic_fn=clock.monotonic,
            wall_time_fn=clock.wall_time,
            sleep_fn=clock.sleep,
        )
        client = CTATrainClient(
            rate_limiter=limiter,
            api_key="TEST_KEY_123",
            transport=transport,
        )

        for _ in range(600):
            client.fetch_train_positions(wait_for_slot=True)

        self.assertEqual(len(transport.tx_timestamps), 600)
        peak = max_transactions_in_any_60s_window(transport.tx_timestamps)
        self.assertLessEqual(peak, 30, f"Peak transactions in 60s window was {peak}")

        elapsed = transport.tx_timestamps[-1] - transport.tx_timestamps[0]
        self.assertGreaterEqual(elapsed, 19 * 60.0)

    def test_jittered_manual_refresh_and_polling_never_exceeds_30(self) -> None:
        clock = FakeClock()
        transport = RecordingTransport(clock)
        limiter = RateLimiter(
            persist_state=False,
            monotonic_fn=clock.monotonic,
            wall_time_fn=clock.wall_time,
            sleep_fn=clock.sleep,
        )
        client = CTATrainClient(
            rate_limiter=limiter,
            api_key="TEST_KEY_123",
            transport=transport,
        )

        pattern = (0.5, 1.0, 0.7, 2.5, 0.5, 0.5, 4.0, 0.8)
        for idx in range(500):
            try:
                client.fetch_train_positions(wait_for_slot=False)
            except RateLimitExceededError:
                pass
            clock.advance(pattern[idx % len(pattern)])

        self.assertGreater(len(transport.tx_timestamps), 30)
        peak = max_transactions_in_any_60s_window(transport.tx_timestamps)
        self.assertLessEqual(peak, 30, f"Jittered traffic peaked at {peak}/min")

    def test_multithreaded_contention_strictly_capped_at_30(self) -> None:
        clock = FakeClock()
        transport = RecordingTransport(clock)
        limiter = RateLimiter(
            persist_state=False,
            monotonic_fn=clock.monotonic,
            wall_time_fn=clock.wall_time,
            sleep_fn=clock.sleep,
        )
        client = CTATrainClient(
            rate_limiter=limiter,
            api_key="TEST_KEY_123",
            transport=transport,
        )

        results_lock = threading.Lock()
        successes = 0
        failures = 0

        def worker() -> None:
            nonlocal successes, failures
            try:
                client.fetch_train_positions(wait_for_slot=False)
                with results_lock:
                    successes += 1
            except RateLimitExceededError:
                with results_lock:
                    failures += 1

        threads = [threading.Thread(target=worker) for _ in range(60)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(successes, 30)
        self.assertEqual(failures, 30)
        self.assertEqual(len(transport.tx_timestamps), 30)
        self.assertLessEqual(max_transactions_in_any_60s_window(transport.tx_timestamps), 30)

    def test_failed_http_calls_still_consume_quota(self) -> None:
        clock = FakeClock()
        transport = RecordingTransport(clock)
        limiter = RateLimiter(
            persist_state=False,
            monotonic_fn=clock.monotonic,
            wall_time_fn=clock.wall_time,
            sleep_fn=clock.sleep,
        )
        client = CTATrainClient(
            rate_limiter=limiter,
            api_key="TEST_KEY_123",
            transport=transport,
        )

        for _ in range(30):
            transport.fail_next_error = CTAAPIError("Simulated HTTP 503")
            with self.assertRaises(CTAAPIError):
                client.fetch_train_positions(wait_for_slot=False)

        with self.assertRaises(RateLimitExceededError):
            client.fetch_train_positions(wait_for_slot=False)
        self.assertEqual(len(transport.tx_timestamps), 30)

    def test_wall_clock_rollback_cannot_bypass_per_minute_limit(self) -> None:
        clock = FakeClock()
        limiter = RateLimiter(
            persist_state=False,
            monotonic_fn=clock.monotonic,
            wall_time_fn=clock.wall_time,
            sleep_fn=clock.sleep,
        )
        for _ in range(30):
            limiter.acquire()

        clock.jump_wall_time(-7200.0)
        with self.assertRaises(RateLimitExceededError):
            limiter.acquire()

    def test_daily_quota_persistence_and_midnight_rollover(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / ".cta_rate_state.json"
            start_utc = datetime(2026, 12, 28, 23, 50, 0, tzinfo=timezone.utc).timestamp()
            clock = FakeClock(start_wall=start_utc)

            day_str = datetime.fromtimestamp(start_utc, tz=timezone.utc).strftime("%Y-%m-%d")
            state_path.write_text(
                json.dumps({"utc_day": day_str, "tx_today": 49_998}),
                encoding="utf-8",
            )

            limiter = RateLimiter(
                state_file=state_path,
                persist_state=True,
                monotonic_fn=clock.monotonic,
                wall_time_fn=clock.wall_time,
                sleep_fn=clock.sleep,
            )
            limiter.acquire()
            limiter.acquire()
            with self.assertRaises(RateLimitExceededError) as ctx:
                limiter.acquire()
            self.assertEqual(ctx.exception.reason, "per_day")

            restarted = RateLimiter(
                state_file=state_path,
                persist_state=True,
                monotonic_fn=clock.monotonic,
                wall_time_fn=clock.wall_time,
                sleep_fn=clock.sleep,
            )
            with self.assertRaises(RateLimitExceededError):
                restarted.acquire()

            clock.advance(15 * 60.0)
            restarted.acquire()
            snap = restarted.snapshot()
            self.assertEqual(snap.tx_today, 1)
