"""Synchronized validation test suite for the CTA Active Train Map app.

Tests exercise the EXACT production ``RateLimiter``, ``CTATrainClient``,
response parser, credentials loader, track geometry, and train simulator.

Every simulated transaction passes through ``CTATrainClient.fetch_train_positions``
with a recording fake transport and deterministic clock so we can verify that
NO sliding 60-second window EVER exceeds 30 transactions per minute and NO UTC
day EVER exceeds 50,000 transactions.

IMPORTANT: Always update this file at the same time as ``cta_rate_limiter.py``
or ``cta_api.py`` and keep the ``EXPECTED_*_SPEC_VERSION`` constants matched.

Run with:
    python -m unittest -v test_cta_app.py
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import unittest
from typing import List

import cta_config
from cta_api import (
    API_SPEC_VERSION,
    CTAAPIError,
    CTATrainClient,
    CredentialsError,
    DEFAULT_POLL_INTERVAL_SECONDS,
    MIN_SAFE_POLL_INTERVAL_SECONDS,
    RateLimitExceededError,
    format_age_timer,
    format_arrival_countdown,
    load_api_key,
    parse_positions_response,
    train_key,
)
from cta_data import (
    ALL_ROUTE_CODES,
    CTA_LINES,
    DISPLAY_COORDS,
    GLOBAL_LANE_ORDER,
    LINE_TRACKS,
    LOOP_LABEL_SIDE,
    LOOP_ORDER_INNER_TO_OUTER,
    STATIONS,
    STATIONS_BY_ROUTE,
    STATION_BY_ID,
    compact_station_name,
    compute_corridor_lanes,
    format_direction_label,
    get_display_latlon,
    match_train_to_real_segment,
    nearest_station,
    project_train_to_screen_lane,
    readable_label_color,
    snap_to_line_track,
    validate_map_data,
)
from cta_motion import (
    MAX_ACCEL_MPH_PER_SEC,
    MAX_TOP_SPEED_MPH,
    MIN_CRUISE_MPH,
    NORMAL_CRUISE_MPH,
    STATION_STOP_EPS_MILES,
    SmoothMotionController,
    TRACK_GEOMETRIES,
    estimate_eta_position,
    format_smooth_offset,
)
from cta_labels import (
    MAX_LEADER_REACH_PX,
    StationLabelInput,
    box_overlap_area,
    cluster_close_disjoint_stations,
    compute_station_label_layout,
    determine_station_axis,
    rotated_45_label_bbox,
    segment_intersects_rect,
    select_labeled_stations,
)
from cta_map_app import (
    TRAIN_COUNTER_MIN_ZOOM,
    TRAIN_SIZE_SCALE,
    compute_train_radius,
    format_center_age_counter,
)
from cta_rate_limiter import (
    MAX_TX_PER_DAY,
    MAX_TX_PER_MINUTE,
    RATE_LIMIT_SPEC_VERSION,
    RateLimiter,
    WINDOW_SECONDS,
)
from cta_simulator import CTATrainSimulator

# Parity lock: must match production constants in cta_rate_limiter.py & cta_api.py.
EXPECTED_RATE_LIMIT_SPEC_VERSION = "1.0.0"
EXPECTED_API_SPEC_VERSION = "1.1.0"


class FakeClock:
    """Thread-safe simulated monotonic + wall clock."""

    def __init__(self, start_mono: float = 1_000.0, start_wall: float = 1_767_000_000.0) -> None:
        self._lock = threading.Lock()
        self._mono = float(start_mono)
        self._wall = float(start_wall)

    def monotonic(self) -> float:
        with self._lock:
            return self._mono

    def wall_time(self) -> float:
        with self._lock:
            return self._wall

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._mono += seconds
            self._wall += seconds

    def sleep(self, seconds: float) -> None:
        self.advance(max(0.0, seconds))

    def jump_wall_time(self, delta_seconds: float) -> None:
        with self._lock:
            self._wall += delta_seconds


class RecordingTransport:
    """Simulated HTTP transport capturing the exact timestamp of every transaction."""

    def __init__(self, clock: FakeClock, simulator: CTATrainSimulator | None = None) -> None:
        self._clock = clock
        self._simulator = simulator or CTATrainSimulator(seed=7)
        self._lock = threading.Lock()
        self.tx_timestamps: List[float] = []
        self.urls: List[str] = []
        self.fail_next_error: Exception | None = None

    def __call__(self, url: str, _timeout: float) -> str:
        with self._lock:
            self.tx_timestamps.append(self._clock.monotonic())
            self.urls.append(url)
            if self.fail_next_error is not None:
                err = self.fail_next_error
                self.fail_next_error = None
                raise err
        self._simulator.advance(10.0)
        return self._simulator.build_ctatt_json()


def max_transactions_in_any_60s_window(timestamps: List[float], window: float = 60.0) -> int:
    """Return the peak number of transactions occurring within any ``window`` seconds."""
    if not timestamps:
        return 0
    ordered = sorted(timestamps)
    left = 0
    peak = 0
    for right, ts in enumerate(ordered):
        while ordered[right] - ordered[left] >= window:
            left += 1
        peak = max(peak, right - left + 1)
    return peak


class TestParityAndConstants(unittest.TestCase):
    def test_spec_versions_match_production(self) -> None:
        self.assertEqual(RATE_LIMIT_SPEC_VERSION, EXPECTED_RATE_LIMIT_SPEC_VERSION)
        self.assertEqual(API_SPEC_VERSION, EXPECTED_API_SPEC_VERSION)

    def test_hard_limits_and_default_polling_cadence(self) -> None:
        self.assertEqual(MAX_TX_PER_MINUTE, 30)
        self.assertEqual(MAX_TX_PER_DAY, 50_000)
        self.assertEqual(WINDOW_SECONDS, 60.0)
        self.assertGreaterEqual(MIN_SAFE_POLL_INTERVAL_SECONDS, 2.0)

        # Default 10s poll across all 8 lines = 1 tx per poll
        tx_per_min = 60.0 / DEFAULT_POLL_INTERVAL_SECONDS
        tx_per_day = 86_400.0 / DEFAULT_POLL_INTERVAL_SECONDS
        self.assertLessEqual(tx_per_min, 30.0)
        self.assertLessEqual(tx_per_day, 50_000.0)

    def test_cannot_configure_limits_above_policy(self) -> None:
        with self.assertRaises(ValueError):
            RateLimiter(max_per_minute=31, persist_state=False)
        with self.assertRaises(ValueError):
            RateLimiter(max_per_day=50_001, persist_state=False)
        with self.assertRaises(ValueError):
            RateLimiter(window_seconds=30.0, persist_state=False)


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

        # Advance 59.9s -> still blocked
        clock.advance(59.9)
        with self.assertRaises(RateLimitExceededError):
            client.fetch_train_positions(wait_for_slot=False)

        # Advance past 60.0s -> slots reopen cleanly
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

        # 600 tx at max 30/min must span at least 19 full minutes (1,140s).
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

        # Simulate 500 irregular requests every 0.5s to 4.0s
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

        # Fail all 30 allowed transactions
        for _ in range(30):
            transport.fail_next_error = CTAAPIError("Simulated HTTP 503")
            with self.assertRaises(CTAAPIError):
                client.fetch_train_positions(wait_for_slot=False)

        # 31st call must still be blocked by the rate limiter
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

        # Roll wall clock back 2 hours; monotonic clock did not move.
        clock.jump_wall_time(-7200.0)
        with self.assertRaises(RateLimitExceededError):
            limiter.acquire()

    def test_daily_quota_persistence_and_midnight_rollover(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / ".cta_rate_state.json"
            start_utc = datetime(2026, 12, 28, 23, 50, 0, tzinfo=timezone.utc).timestamp()
            clock = FakeClock(start_wall=start_utc)

            # Seed persisted state near the 50,000 daily ceiling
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
            limiter.acquire()  # 49,999
            limiter.acquire()  # 50,000
            with self.assertRaises(RateLimitExceededError) as ctx:
                limiter.acquire()
            self.assertEqual(ctx.exception.reason, "per_day")

            # Simulate restart on same UTC day -> still blocked
            restarted = RateLimiter(
                state_file=state_path,
                persist_state=True,
                monotonic_fn=clock.monotonic,
                wall_time_fn=clock.wall_time,
                sleep_fn=clock.sleep,
            )
            with self.assertRaises(RateLimitExceededError):
                restarted.acquire()

            # Cross UTC midnight -> counter resets cleanly
            clock.advance(15 * 60.0)
            restarted.acquire()
            snap = restarted.snapshot()
            self.assertEqual(snap.tx_today, 1)


class TestCredentialsAndClient(unittest.TestCase):
    def test_missing_credentials_blocks_without_consuming_quota(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "credentials.py"
            clock = FakeClock()
            transport = RecordingTransport(clock)
            limiter = RateLimiter(
                persist_state=False,
                monotonic_fn=clock.monotonic,
                wall_time_fn=clock.wall_time,
            )
            client = CTATrainClient(
                rate_limiter=limiter,
                credentials_path=missing,
                transport=transport,
            )

            with self.assertRaises(CredentialsError):
                client.fetch_train_positions()
            self.assertEqual(len(transport.tx_timestamps), 0)
            self.assertEqual(limiter.snapshot().tx_today, 0)

    def test_placeholder_and_valid_credentials_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            creds = Path(tmpdir) / "credentials.py"
            creds.write_text('CTA_API_KEY = "YOUR_CTA_API_KEY_HERE"\n', encoding="utf-8")
            with self.assertRaises(CredentialsError):
                load_api_key(creds)

            creds.write_text('CTA_API_KEY = "abc123validkey"\n', encoding="utf-8")
            self.assertEqual(load_api_key(creds), "abc123validkey")

    def test_single_transaction_requests_all_8_lines(self) -> None:
        clock = FakeClock()
        transport = RecordingTransport(clock)
        limiter = RateLimiter(
            persist_state=False,
            monotonic_fn=clock.monotonic,
            wall_time_fn=clock.wall_time,
        )
        client = CTATrainClient(
            rate_limiter=limiter,
            api_key="SECRET_KEY_XYZ",
            transport=transport,
        )
        res = client.fetch_train_positions()
        self.assertEqual(len(transport.urls), 1)
        self.assertIn("rt=red,blue,brn,g,org,p,pink,y", transport.urls[0])
        self.assertIn("outputType=JSON", transport.urls[0])
        self.assertNotIn("SECRET_KEY_XYZ", res.raw_url_redacted)
        self.assertEqual(res.transaction_count, 1)

    def test_route_validation_and_deduplication_before_quota(self) -> None:
        clock = FakeClock()
        transport = RecordingTransport(clock)
        limiter = RateLimiter(
            persist_state=False,
            monotonic_fn=clock.monotonic,
            wall_time_fn=clock.wall_time,
        )
        client = CTATrainClient(
            rate_limiter=limiter,
            api_key="TEST_KEY_123",
            transport=transport,
            routes=("pnk", "pink", "red", "RED"),
        )
        self.assertEqual(client.routes, ("pink", "red"))

        with self.assertRaises(ValueError):
            client.fetch_train_positions(routes=())
        with self.assertRaises(ValueError):
            client.fetch_train_positions(routes=("red", "invalid_line"))
        # Invalid route arguments must never consume a rate-limit slot.
        self.assertEqual(len(transport.tx_timestamps), 0)
        self.assertEqual(limiter.snapshot().tx_today, 0)

        res = client.fetch_train_positions(routes=("pnk", "pink", "red"))
        self.assertIn("rt=pink,red", transport.urls[0])
        self.assertEqual(limiter.snapshot().tx_today, 1)
        if res.trains:
            self.assertEqual(train_key(res.trains[0]), f"{res.trains[0].route_code}:{res.trains[0].run_number}")


class TestParserGeometryAndSimulator(unittest.TestCase):
    def test_parse_single_dict_train_and_pnk_normalization(self) -> None:
        payload = json.dumps(
            {
                "ctatt": {
                    "tmst": "2026-12-28T16:45:00",
                    "errCd": "0",
                    "errNm": None,
                    "route": {
                        "@name": "pnk",
                        "train": {
                            "rn": "312",
                            "destSt": "30114",
                            "destNm": "54th/Cermak",
                            "trDr": "5",
                            "nextStaId": "41030",
                            "nextStpId": "30159",
                            "nextStaNm": "Polk",
                            "prdt": "2026-12-28T16:44:45",
                            "arrT": "2026-12-28T16:46:15",
                            "isApp": "0",
                            "isDly": "1",
                            "flags": None,
                            "lat": 41.8716,
                            "lon": -87.6695,
                            "heading": 180,
                        },
                    },
                }
            }
        )
        res = parse_positions_response(payload)
        self.assertEqual(len(res.trains), 1)
        tr = res.trains[0]
        self.assertEqual(tr.route_code, "pink")
        self.assertEqual(tr.run_number, "312")
        self.assertTrue(tr.is_delayed)
        self.assertFalse(tr.is_approaching)
        self.assertEqual(tr.nearest_station_name, "Polk")
        self.assertFalse(tr.is_scheduled)

    def test_scheduled_trains_strictly_excluded_from_live_results(self) -> None:
        payload = json.dumps(
            {
                "ctatt": {
                    "tmst": "2026-12-28T16:45:00",
                    "errCd": "0",
                    "errNm": None,
                    "route": [
                        {
                            "@name": "red",
                            "train": [
                                {
                                    "rn": "801",
                                    "destSt": "40900",
                                    "destNm": "Howard",
                                    "trDr": "1",
                                    "nextStaId": "41400",
                                    "nextStpId": "30270",
                                    "nextStaNm": "Roosevelt",
                                    "prdt": "2026-12-28T16:44:50",
                                    "arrT": "2026-12-28T16:46:00",
                                    "isApp": "0",
                                    "isSch": "0",
                                    "isDly": "0",
                                    "flags": None,
                                    "lat": 41.8674,
                                    "lon": -87.6278,
                                    "heading": 0,
                                },
                                {
                                    "rn": "899",
                                    "destSt": "40450",
                                    "destNm": "95th/Dan Ryan",
                                    "trDr": "5",
                                    "nextStaId": "41400",
                                    "nextStpId": "30271",
                                    "nextStaNm": "Roosevelt",
                                    "prdt": "2026-12-28T16:44:50",
                                    "arrT": "2026-12-28T16:47:00",
                                    "isApp": "0",
                                    "isSch": "1",
                                    "isDly": "0",
                                    "flags": None,
                                    "lat": 41.8740,
                                    "lon": -87.6278,
                                    "heading": 180,
                                },
                                {
                                    "rn": "898",
                                    "destSt": "40450",
                                    "destNm": "95th/Dan Ryan",
                                    "trDr": "5",
                                    "nextStaId": "41400",
                                    "nextStpId": "30271",
                                    "nextStaNm": "Roosevelt",
                                    "prdt": "2026-12-28T16:44:50",
                                    "arrT": "2026-12-28T16:48:00",
                                    "isApp": "0",
                                    "isDly": "0",
                                    "flags": "Scheduled run",
                                    "lat": 41.8807,
                                    "lon": -87.6278,
                                    "heading": 180,
                                },
                            ],
                        }
                    ],
                }
            }
        )
        res = parse_positions_response(payload)
        self.assertEqual([t.run_number for t in res.trains], ["801"])
        self.assertEqual(res.skipped_scheduled_count, 2)
        self.assertTrue(all(not t.is_scheduled for t in res.trains))

    def test_station_off_mode_hover_pin_persist_and_clear(self) -> None:
        from cta_map_app import CTAMapApp

        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            app.trains = []
            app._fit_map_to_network()
            app.station_label_mode.set("Off")
            app._on_station_mode_changed()
            c = app.canvas

            def dynamic_texts() -> List[str]:
                return [
                    c.itemcget(i, "text")
                    for i in c.find_withtag("dynamic")
                    if c.type(i) == "text"
                ]

            # Start with no station labels in Off mode
            self.assertEqual(dynamic_texts(), [])
            self.assertEqual(str(app.clear_pins_btn["state"]), "disabled")

            # Hover Howard (40900) -> displays name temporarily
            app.hovered_station_id = "40900"
            app._redraw_map()
            self.assertIn("Howard", dynamic_texts())

            # Unhover -> disappears
            app.hovered_station_id = None
            app._redraw_map()
            self.assertEqual(dynamic_texts(), [])

            # Click Howard node -> pinned and stays visible; Clear Pins enables
            app.pinned_station_ids.add("40900")
            app._update_clear_pins_button()
            app._redraw_map()
            self.assertIn("Howard", dynamic_texts())
            self.assertEqual(str(app.clear_pins_btn["state"]), "normal")

            # Switch to All -> shows all stations; Clear Pins disabled, memory preserved
            app.station_label_mode.set("All")
            app._on_station_mode_changed()
            self.assertIn("40900", app.pinned_station_ids)
            self.assertEqual(str(app.clear_pins_btn["state"]), "disabled")

            # Switch back to Off -> all static labels hidden, Howard remembered & shown!
            app.station_label_mode.set("Off")
            app._on_station_mode_changed()
            self.assertEqual(dynamic_texts(), ["Howard"])
            self.assertEqual(str(app.clear_pins_btn["state"]), "normal")

            # Clear Pins -> wipes all pinned station names
            app._clear_pinned_stations()
            self.assertEqual(app.pinned_station_ids, set())
            self.assertEqual(dynamic_texts(), [])
            self.assertEqual(str(app.clear_pins_btn["state"]), "disabled")

            # Sidebar hide/show tab toggles Active Trains panel cleanly
            self.assertTrue(app.sidebar_visible)
            self.assertEqual(len(app.paned.panes()), 2)
            app._toggle_sidebar()
            self.assertFalse(app.sidebar_visible)
            self.assertEqual(len(app.paned.panes()), 1)
            self.assertIn("\u25C0", app.sidebar_tab_btn.cget("text"))
            app._toggle_sidebar()
            self.assertTrue(app.sidebar_visible)
            self.assertEqual(len(app.paned.panes()), 2)
            self.assertIn("\u25B6", app.sidebar_tab_btn.cget("text"))
        finally:
            app.destroy()

    def test_sidebar_column_sorting_and_status_colors(self) -> None:
        from cta_map_app import (
            COLOR_AGING,
            COLOR_DELAYED,
            COLOR_FRESH,
            COLOR_STALE,
            CTAMapApp,
        )
        from cta_simulator import CTATrainSimulator

        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            sim = CTATrainSimulator(seed=21)
            app.trains = parse_positions_response(sim.build_ctatt_json()).trains
            self.assertGreater(len(app.trains), 10)

            # Verify every column header sorts ascending & toggles descending cleanly
            for col in ("run", "line", "dir", "nearest", "next_arr", "due", "age"):
                app._sort_by_column(col)
                self.assertEqual(app._sort_column, col)
                self.assertFalse(app._sort_reverse)
                self.assertIn("\u25B2", app.train_tree.heading(col, "text"))

                app._sort_by_column(col)
                self.assertTrue(app._sort_reverse)
                self.assertIn("\u25BC", app.train_tree.heading(col, "text"))

            # Verify run sorts numerically ascending (not lexicographically)
            app._sort_column = "run"
            app._sort_reverse = False
            app._refresh_sidebar()
            runs = [int(app.train_tree.item(iid, "values")[0]) for iid in app.train_tree.get_children()]
            self.assertEqual(runs, sorted(runs))

            # Verify updated color palette constants (Due is a column, not a color tag)
            self.assertEqual(str(app.train_tree.tag_configure("fresh", "foreground")), COLOR_FRESH)
            self.assertEqual(str(app.train_tree.tag_configure("aging", "foreground")), COLOR_AGING)
            self.assertEqual(str(app.train_tree.tag_configure("stale", "foreground")), COLOR_STALE)
            self.assertEqual(str(app.train_tree.tag_configure("delayed", "foreground")), COLOR_DELAYED)
            self.assertEqual(str(app.train_tree.tag_configure("due", "foreground")), "")

            # Verify tag classification priority: delayed > stale > aging > fresh
            now = datetime(2026, 12, 28, 18, 0, 0)
            base = app.trains[0]
            from dataclasses import replace
            t_fresh = replace(base, is_delayed=False, is_approaching=False, arrival_time=now + timedelta(seconds=120))
            t_due = replace(base, is_delayed=False, is_approaching=True, arrival_time=now + timedelta(seconds=15))
            t_dly = replace(base, is_delayed=True, is_approaching=True, arrival_time=now + timedelta(seconds=10))
            self.assertEqual(app._classify_train_tag(t_fresh, now, 10), "fresh")
            self.assertEqual(app._classify_train_tag(t_fresh, now, 60), "aging")
            self.assertEqual(app._classify_train_tag(t_fresh, now, 95), "stale")
            self.assertEqual(app._classify_train_tag(t_due, now, 10), "fresh")
            self.assertEqual(app._classify_train_tag(t_due, now, 95), "stale")
            self.assertEqual(app._classify_train_tag(t_dly, now, 10), "delayed")
            self.assertFalse(app._is_train_due(t_fresh, now))
            self.assertTrue(app._is_train_due(t_due, now))
        finally:
            app.destroy()

    def test_overlapping_same_line_trains_render_right_side_half_circles(self) -> None:
        from dataclasses import replace
        from cta_map_app import (
            CTAMapApp,
            find_overlapping_same_line_indices,
            right_half_circle_arc_start,
            right_side_unit_vector,
        )

        # 1. Right-side unit vector checks for N, E, S, W headings
        self.assertAlmostEqual(right_side_unit_vector(0.0)[0], 1.0, places=4)     # N -> right is East (+x)
        self.assertAlmostEqual(right_side_unit_vector(90.0)[1], 1.0, places=4)    # E -> right is South (+y)
        self.assertAlmostEqual(right_side_unit_vector(180.0)[0], -1.0, places=4)  # S -> right is West (-x)
        self.assertAlmostEqual(right_side_unit_vector(270.0)[1], -1.0, places=4)  # W -> right is North (-y)

        # 2. Tk arc start angles (paired with extent=-180 sweeps clockwise over right half)
        self.assertAlmostEqual(right_half_circle_arc_start(0.0), 90.0)     # N -> 90 to -90 (right/E)
        self.assertAlmostEqual(right_half_circle_arc_start(90.0), 0.0)     # E -> 0 to -180 (right/S)
        self.assertAlmostEqual(right_half_circle_arc_start(180.0), 270.0)  # S -> 270 to 90 (right/W)
        self.assertAlmostEqual(right_half_circle_arc_start(270.0), 180.0)  # W -> 180 to 0 (right/N)

        # 3. Only SAME-line overlapping trains trigger half-circles
        self.assertEqual(
            find_overlapping_same_line_indices([
                ("red", 100.0, 100.0, 10.0),
                ("red", 105.0, 100.0, 10.0),   # overlaps red #0
                ("blue", 102.0, 100.0, 10.0),  # different line -> NOT overlapping
                ("red", 200.0, 100.0, 10.0),   # far away -> NOT overlapping
            ]),
            {0, 1},
        )

        # 4. End-to-end canvas check: two opposing Red trains at same spot draw 2 arc semicircles
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            sim = CTATrainSimulator(seed=5)
            base_red = next(t for t in parse_positions_response(sim.build_ctatt_json()).trains if t.route_code == "red")
            nb = replace(base_red, run_number="801", lat=41.8807, lon=-87.6278, heading=0.0, track_heading=0.0, is_delayed=False)
            sb = replace(base_red, run_number="802", lat=41.8807, lon=-87.6278, heading=180.0, track_heading=180.0, is_delayed=False)
            app.trains = [nb, sb]
            app.selected_train_key = None
            app.hovered_train_key = None
            app._redraw_map()
            arcs = [i for i in app.canvas.find_withtag("dynamic") if app.canvas.type(i) == "arc"]
            self.assertEqual(len(arcs), 2)
            # Verify half-circles are 50% larger than regular train circles
            from cta_map_app import HALF_CIRCLE_SIZE_SCALE
            expected_half_r = compute_train_radius(app._last_line_width) * HALF_CIRCLE_SIZE_SCALE
            self.assertEqual(HALF_CIRCLE_SIZE_SCALE, 1.50)
            for arc_id in arcs:
                x0, y0, x1, y1 = app.canvas.coords(arc_id)
                self.assertAlmostEqual((x1 - x0) * 0.5, expected_half_r, places=2)
                self.assertAlmostEqual((y1 - y0) * 0.5, expected_half_r, places=2)
        finally:
            app.destroy()

    def test_parse_cta_api_error_code(self) -> None:
        payload = json.dumps(
            {
                "ctatt": {
                    "tmst": "2026-12-28T16:45:00",
                    "errCd": "100",
                    "errNm": "Invalid API key",
                }
            }
        )
        with self.assertRaises(CTAAPIError) as ctx:
            parse_positions_response(payload)
        self.assertEqual(ctx.exception.error_code, "100")

    def test_map_data_integrity_and_geometry(self) -> None:
        errors = validate_map_data()
        self.assertEqual(errors, [], f"Map data validation errors: {errors}")

        # Verify Clark/Lake lookup & snapping
        cl = STATION_BY_ID["40380"]
        sta, dist = nearest_station(cl.lat, cl.lon, route_code="red")
        self.assertIn("red", sta.lines)
        self.assertGreaterEqual(dist, 0.0)

        snapped_lat, snapped_lon, hdg = snap_to_line_track(41.9474, -87.6536, "red", 180.0)
        self.assertAlmostEqual(snapped_lat, 41.9474, places=3)
        self.assertAlmostEqual(snapped_lon, -87.6536, places=3)
        self.assertTrue(0.0 <= hdg < 360.0)

        dir_str = format_direction_label("red", "1", "Howard", 0.0)
        self.assertEqual(dir_str, "N → Howard")

    def test_timers_and_countdown_formatting(self) -> None:
        now = datetime(2026, 12, 28, 16, 45, 30)
        age_txt, age_sec = format_age_timer(now - timedelta(seconds=18), now)
        self.assertEqual(age_txt, "18s ago")
        self.assertEqual(age_sec, 18)

        age_txt2, age_sec2 = format_age_timer(now - timedelta(seconds=75), now)
        self.assertEqual(age_txt2, "1:15 ago")
        self.assertEqual(age_sec2, 75)

        arr_txt = format_arrival_countdown(now + timedelta(seconds=95), now)
        self.assertIn("in 1m 35s", arr_txt)

        due_txt = format_arrival_countdown(now + timedelta(seconds=10), now, is_approaching=True)
        self.assertIn("Due", due_txt)

    def test_simulator_produces_all_8_lines_and_valid_payloads(self) -> None:
        sim = CTATrainSimulator(seed=99)
        for _ in range(5):
            sim.advance(10.0)
        raw = sim.build_ctatt_json()
        res = parse_positions_response(raw)
        seen_lines = {t.route_code for t in res.trains}
        self.assertEqual(seen_lines, set(ALL_ROUTE_CODES))
        for tr in res.trains:
            self.assertIn(tr.line_color, {CTA_LINES[c].color for c in ALL_ROUTE_CODES})

    def test_display_coords_stay_near_gps_and_tracks_straightened(self) -> None:
        # Every overridden display coordinate stays close to its true GPS station.
        for sid, (d_lat, d_lon) in DISPLAY_COORDS.items():
            self.assertIn(sid, STATION_BY_ID)
            real = STATION_BY_ID[sid]
            self.assertLess(
                abs(d_lat - real.lat),
                cta_config.MAX_DISPLAY_COORD_DRIFT_DEG,
                f"{real.name} lat drift too large",
            )
            self.assertLess(
                abs(d_lon - real.lon),
                cta_config.MAX_DISPLAY_COORD_DRIFT_DEG,
                f"{real.name} lon drift too large",
            )

        # Verify key corridors are normalized perfectly straight (N-S or E-W)
        state_st_lons = {get_display_latlon(sid)[1] for sid in ("41450", "40330", "41660", "41090", "40560", "41490", "41400")}
        self.assertEqual(len(state_st_lons), 1)
        lake_st_lats = {get_display_latlon(sid)[0] for sid in ("40020", "40170", "41510", "41160", "40380", "40260")}
        self.assertEqual(len(lake_st_lats), 1)
        north_main_lons = {get_display_latlon(sid)[1] for sid in ("40660", "41220", "40530", "41210", "41320")}
        self.assertEqual(len(north_main_lons), 1)

    def test_corridor_lanes_non_crossing_and_station_centered(self) -> None:
        def simple_proj(lat: float, lon: float) -> tuple[float, float]:
            return (lon * 1000.0, -lat * 1000.0)

        polys, sta_line_pos, edge_orders = compute_corridor_lanes(
            visible_routes=ALL_ROUTE_CODES,
            geo_to_screen=simple_proj,
            lane_gap_px=6.0,
        )

        # Shared North Main (Fullerton-Belmont): brn < p < red consistently
        for ek in (("41210", "41320"), ("40530", "41210"), ("40530", "41220")):
            self.assertEqual(edge_orders[ek], ("brn", "p", "red"))

        # Shared Lake St (Ashland-Morgan-Clinton): pink < g consistently
        self.assertEqual(edge_orders[("40170", "41510")], ("pink", "g"))
        self.assertEqual(edge_orders[("41160", "41510")], ("pink", "g"))

        # Shared Loop North & East edges: concentric inner->outer order (pink, org, g, p, brn)
        self.assertEqual(LOOP_ORDER_INNER_TO_OUTER, ("pink", "org", "g", "p", "brn"))
        self.assertEqual(edge_orders[("40260", "40380")], LOOP_ORDER_INNER_TO_OUTER)
        self.assertEqual(edge_orders[("40680", "41700")], LOOP_ORDER_INNER_TO_OUTER)

        # Belmont & Fullerton preserve exact level horizontal pills and fixed non-shifting
        # columns: brn (-6px) < p (0px) < red (+6px)
        for hub_id in ("41220", "41320"):
            hub_pts = sta_line_pos[hub_id]
            self.assertEqual(set(hub_pts.keys()), {"red", "brn", "p"})
            self.assertAlmostEqual(hub_pts["p"][0] - hub_pts["brn"][0], 6.0, places=2)
            self.assertAlmostEqual(hub_pts["red"][0] - hub_pts["p"][0], 6.0, places=2)
            self.assertAlmostEqual(hub_pts["brn"][1], hub_pts["p"][1], places=2)
            self.assertAlmostEqual(hub_pts["p"][1], hub_pts["red"][1], places=2)
        for local_id in ("40530", "41210"):
            loc_pts = sta_line_pos[local_id]
            self.assertEqual(set(loc_pts.keys()), {"brn", "p"})
            self.assertAlmostEqual(loc_pts["p"][0] - loc_pts["brn"][0], 6.0, places=2)
            self.assertAlmostEqual(loc_pts["brn"][1], loc_pts["p"][1], places=2)

        # Brown leaves Belmont straight west to Southport & Paulina (same latitude, zero overlap!)
        self.assertAlmostEqual(get_display_latlon("41320")[0], get_display_latlon("40360")[0], places=4)
        self.assertAlmostEqual(get_display_latlon("41320")[0], get_display_latlon("41310")[0], places=4)

        # State/Lake (40260) on North edge has 5 distinct, strictly concentric vertical lane positions
        # and is vertically aligned with Harold Washington Library (40850) just west of Red.
        sl_pts = sta_line_pos["40260"]
        self.assertEqual(set(sl_pts.keys()), set(LOOP_ORDER_INNER_TO_OUTER))
        for i in range(len(LOOP_ORDER_INNER_TO_OUTER) - 1):
            a_pt = sl_pts[LOOP_ORDER_INNER_TO_OUTER[i]]
            b_pt = sl_pts[LOOP_ORDER_INNER_TO_OUTER[i + 1]]
            self.assertAlmostEqual(a_pt[1] - b_pt[1], 6.0, places=2)
        self.assertAlmostEqual(get_display_latlon("40260")[1], get_display_latlon("40850")[1], places=4)
        self.assertLess(get_display_latlon("40260")[1], get_display_latlon("41660")[1])

        # Clark/Lake stacks all 6 lines vertically with Blue directly 1 lane (6px) below Pink!
        cl_pts = sta_line_pos["40380"]
        self.assertEqual(set(cl_pts.keys()), {"blue", "pink", "org", "g", "p", "brn"})
        self.assertAlmostEqual(cl_pts["blue"][1] - cl_pts["pink"][1], 6.0, places=2)

        # Roosevelt vertical trunk runs cleanly side-by-side in (Red, Orange, Green) order,
        # with Red dead-straight vertical through Harrison & Roosevelt (zero slant) and Green
        # continuing straight vertical through Cermak-McCormick & 35th-IIT.
        for ek in (("41400", "_ROOS_N"), ("41400", "_ROOS_S")):
            self.assertEqual(edge_orders[ek], ("red", "org", "g"))
        roos_pts = sta_line_pos["41400"]
        self.assertEqual(set(roos_pts.keys()), {"red", "org", "g"})
        self.assertAlmostEqual(roos_pts["org"][0] - roos_pts["red"][0], 6.0, places=2)
        self.assertAlmostEqual(roos_pts["g"][0] - roos_pts["org"][0], 6.0, places=2)
        self.assertAlmostEqual(sta_line_pos["41490"]["red"][0], roos_pts["red"][0], places=2)
        self.assertAlmostEqual(sta_line_pos["41690"]["g"][0], roos_pts["g"][0], places=2)
        self.assertAlmostEqual(sta_line_pos["41120"]["g"][0], roos_pts["g"][0], places=2)

        # Harrison is single-line Red west of Orange and Green
        self.assertEqual(set(sta_line_pos["41490"].keys()), {"red"})

        # Red North/Clybourn (40650) is offset cleanly east (right) of Sedgwick (40800)
        # and runs collinearly from Clark/Division (40630) to Fullerton (41220).
        cd_lat, cd_lon = get_display_latlon("40630")
        nc_lat, nc_lon = get_display_latlon("40650")
        fu_lat, fu_lon = get_display_latlon("41220")
        sed_lon = get_display_latlon("40800")[1]
        arm_lon = get_display_latlon("40660")[1]
        self.assertGreater(nc_lon - sed_lon, 0.006)
        self.assertGreater(nc_lon - arm_lon, 0.012)
        # Collinearity check along Clark/Division -> North/Clybourn -> Fullerton
        t = (nc_lat - cd_lat) / (fu_lat - cd_lat)
        expected_nc_lon = cd_lon + t * (fu_lon - cd_lon)
        self.assertAlmostEqual(nc_lon, expected_nc_lon, places=2)

        # Single-line station (95th/Dan Ryan) is centered right on Red line endpoint
        red_end = polys["red"][0][-1]
        self.assertAlmostEqual(sta_line_pos["40450"]["red"][0], red_end[0], places=3)
        self.assertAlmostEqual(sta_line_pos["40450"]["red"][1], red_end[1], places=3)

        # Train lane projector places a train directly on its own offset lane
        sim = CTATrainSimulator(seed=12)
        res = parse_positions_response(sim.build_ctatt_json())
        for tr in res.trains:
            sx, sy, hdg = project_train_to_screen_lane(
                tr.lat, tr.lon, tr.route_code, tr.heading, polys, simple_proj
            )
            self.assertTrue(0.0 <= hdg < 360.0)
            # Distance to its own route's rendered polyline must be tiny (< 1px)
            min_d = float("inf")
            for seg in polys[tr.route_code]:
                for i in range(len(seg) - 1):
                    ax, ay = seg[i]
                    bx, by = seg[i + 1]
                    dx, dy = bx - ax, by - ay
                    l2 = dx * dx + dy * dy
                    t = 0.0 if l2 <= 1e-9 else max(0.0, min(1.0, ((sx - ax) * dx + (sy - ay) * dy) / l2))
                    d = ((sx - (ax + t * dx)) ** 2 + (sy - (ay + t * dy)) ** 2) ** 0.5
                    min_d = min(min_d, d)
            self.assertLess(min_d, 1.0, f"Train {tr.run_number} ({tr.route_code}) drifted off its lane: {min_d:.2f}px")

        # Sanity: every route appears in GLOBAL_LANE_ORDER
        self.assertEqual(set(GLOBAL_LANE_ORDER), set(ALL_ROUTE_CODES))

    def test_loop_arrows_transfer_links_y_merges_and_rounded_corridors(self) -> None:
        from cta_data import LOOP_ONE_WAY_ARROWS, RoundedPolyline
        from cta_map_app import CTAMapApp

        # 1. Straight-west Eisenhower Blue corridor (LaSalle -> Clinton -> Forest Park)
        eisenhower_lats = {
            get_display_latlon(sid)[0]
            for sid in ("41340", "40430", "40350", "40470", "40810", "40220", "40390")
        }
        self.assertEqual(len(eisenhower_lats), 1)

        # 2. Y-merge trimmed drawable slices never retrace base stems, while full
        #    RoundedPolylines retain returning hub stations for train projection.
        def loop_proj(lat: float, lon: float) -> tuple[float, float]:
            return (lon * 12000.0, -lat * 12000.0)

        polys, _, _ = compute_corridor_lanes(
            visible_routes=ALL_ROUTE_CODES,
            geo_to_screen=loop_proj,
            lane_gap_px=8.0,
            corner_radius_px=24.0,
        )
        for code in ("brn", "p", "pink", "org"):
            poly = polys[code][0]
            self.assertIsInstance(poly, RoundedPolyline)
            self.assertGreater(len(poly), len(poly.raw_points), f"{code} corners should be rounded")
            self.assertLess(len(poly.drawable_points()), len(poly), f"{code} Y-merge should trim retraced tail")
        # Green 63rd East branch trims leading Garfield stem retrace
        self.assertLess(len(polys["g"][1].drawable_points()), len(polys["g"][1]))

        # 3. End-to-end GUI check: Loop view renders one-way direction chevrons & transfer links
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()

            # City-wide zoom: no cluttered tiny Loop direction arrows
            app._fit_map_to_network()
            self.assertEqual(len(app.canvas.find_withtag("loop_direction_arrow")), 0)

            # Loop zoom: one-way arrows on Brown/Purple/Orange/Pink + 2 transfer links (Jackson & Lake-Wash)
            app._focus_loop()
            arrows = app.canvas.find_withtag("loop_direction_arrow")
            self.assertGreaterEqual(len(arrows), sum(len(v) for v in LOOP_ONE_WAY_ARROWS.values()))
            links = app.canvas.find_withtag("loop_transfer_link")
            self.assertEqual(len(links), 2)

            # Hiding Red hides Loop Red-Blue transfer links cleanly
            app.visible_lines["red"].set(False)
            app._redraw_map(force_static=True)
            self.assertEqual(len(app.canvas.find_withtag("loop_transfer_link")), 0)
        finally:
            app.destroy()

    def test_smart_station_labels_axis_loop_and_clustering(self) -> None:
        # 1. Loop side rules: west=left, east=right, north=above, south=below
        self.assertEqual(LOOP_LABEL_SIDE["40730"], "left")   # Washington/Wells
        self.assertEqual(LOOP_LABEL_SIDE["40040"], "left")   # Quincy
        self.assertEqual(LOOP_LABEL_SIDE["41700"], "right")  # Washington/Wabash
        self.assertEqual(LOOP_LABEL_SIDE["40680"], "right")  # Adams/Wabash
        self.assertEqual(LOOP_LABEL_SIDE["40260"], "above")  # State/Lake (north edge)
        self.assertEqual(LOOP_LABEL_SIDE["40380"], "above")  # Clark/Lake
        self.assertEqual(LOOP_LABEL_SIDE["40850"], "below")  # Harold Washington Library
        self.assertEqual(LOOP_LABEL_SIDE["40160"], "below")  # LaSalle/Van Buren

        # 2. Compact on-map station names & high-contrast colors
        self.assertEqual(compact_station_name("Addison (Red)"), "Addison")
        self.assertEqual(compact_station_name("Addison (Red)", keep_qualifier=True), "Addison (Red)")
        self.assertEqual(compact_station_name("Harold Washington Library"), "HW Library")
        self.assertEqual(compact_station_name("Illinois Medical District"), "IMD")
        self.assertEqual(compact_station_name("Conservatory-Central Park"), "Conservatory")
        for code in ALL_ROUTE_CODES:
            col = readable_label_color(code)
            self.assertTrue(col.startswith("#") and len(col) == 7)
            self.assertGreater(len(STATIONS_BY_ROUTE[code]), 0)

        # 3. Track segment vs label rect intersection & 45-degree rotated AABB
        self.assertTrue(segment_intersects_rect((0.0, 50.0), (200.0, 50.0), (40.0, 45.0, 100.0, 55.0)))
        self.assertFalse(segment_intersects_rect((0.0, 50.0), (200.0, 50.0), (40.0, 10.0, 100.0, 25.0)))
        bb_sw = rotated_45_label_bbox(150.0, 150.0, 54.0, 13.0, "sw", pad=0.0)
        self.assertLess(bb_sw[1], 110.0)
        self.assertAlmostEqual(bb_sw[3], 150.0, places=2)

        # 4. Axis detection on normalized CTA tracks
        def simple_proj(lat: float, lon: float) -> tuple[float, float]:
            return (lon * 1000.0, -lat * 1000.0)

        polys, _, _ = compute_corridor_lanes(ALL_ROUTE_CODES, simple_proj, lane_gap_px=6.0)
        self.assertEqual(determine_station_axis("40030", polys), "ew")  # Pulaski (Green)
        self.assertEqual(determine_station_axis("40240", polys), "ns")  # 79th (Red)

        # 5. Progressive Auto zoom tiers filter cleanly without sudden cliff
        inputs = [
            StationLabelInput("t1", "Howard", ("red",), True, True, 100.0, 100.0, (95.0, 95.0, 105.0, 105.0)),
            StationLabelInput("x1", "Belmont", ("red", "brn"), False, True, 100.0, 200.0, (95.0, 195.0, 105.0, 205.0)),
            StationLabelInput("s1", "Morse", ("red",), False, False, 100.0, 120.0, (95.0, 115.0, 105.0, 125.0)),
            StationLabelInput("s2", "Loyola", ("red",), False, False, 100.0, 260.0, (95.0, 255.0, 105.0, 265.0)),
        ]
        self.assertEqual([s.station_id for s in select_labeled_stations(inputs, "Auto", 1.0)], ["t1"])
        self.assertEqual([s.station_id for s in select_labeled_stations(inputs, "Auto", 2.0)], ["t1", "x1"])
        # At zoom 3.5: s1 is only 20px from t1 (skipped), s2 is 60px from x1 (included!)
        self.assertEqual([s.station_id for s in select_labeled_stations(inputs, "Auto", 3.5)], ["t1", "x1", "s2"])
        self.assertEqual(len(select_labeled_stations(inputs, "Auto", 5.0)), 4)

        # 6. Close stations on different lines cluster vertically; opposite Loop sides never merge
        sample = [
            StationLabelInput("40070", "Jackson (Blue)", ("blue",), False, True, 100.0, 100.0, (96.0, 96.0, 104.0, 104.0)),
            StationLabelInput("40560", "Jackson (Red)", ("red",), False, True, 106.0, 101.0, (102.0, 97.0, 110.0, 105.0)),
            StationLabelInput("41490", "Harrison", ("red",), False, False, 106.0, 120.0, (102.0, 116.0, 110.0, 124.0)),
            StationLabelInput("40730", "Washington/Wells", ("brn",), False, True, 300.0, 100.0, (296.0, 96.0, 304.0, 104.0)),
            StationLabelInput("41700", "Washington/Wabash", ("g",), False, True, 310.0, 100.0, (306.0, 96.0, 314.0, 104.0)),
        ]
        clusters = cluster_close_disjoint_stations(sample, threshold_px=16.0)
        names_by_cluster = [{e.name for e in grp} for grp in clusters]
        self.assertIn({"Jackson (Blue)", "Jackson (Red)"}, names_by_cluster)
        for grp in names_by_cluster:
            self.assertFalse({"Washington/Wells", "Washington/Wabash"}.issubset(grp))

        # 7. Real production solver caps leader reach and rotates E/W labels to 45 degrees
        ew_sta = StationLabelInput("40030", "Pulaski (Green)", ("g",), False, False, 200.0, 200.0, (196.0, 196.0, 204.0, 204.0))
        layout = compute_station_label_layout(
            visible_stations=[ew_sta],
            route_polys=polys,
            node_boxes=[ew_sta.bbox],
            sta_mode="All",
            zoom=2.0,
            line_width=4,
            viewport_w=500,
            viewport_h=500,
            measure_fn=lambda txt, sz, _b: (len(txt) * sz * 0.6, sz + 4.0),
        )
        self.assertEqual(len(layout.items), 1)
        self.assertEqual(layout.items[0].angle, 45.0)
        self.assertLessEqual(layout.items[0].displacement, MAX_LEADER_REACH_PX)
        self.assertEqual(layout.items[0].rows[0].text, "Pulaski")

    def test_rendered_station_labels_zero_overlap_against_neighbors_and_tracks(self) -> None:
        from cta_map_app import CTAMapApp

        geo_labels = {
            "LAKE MICHIGAN", "CHICAGO", "EVANSTON", "SKOKIE",
            "OAK PARK", "O'HARE", "MIDWAY", "LOOP",
        }
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()

            for view_name, setup_fn, sta_mode, min_labels in (
                ("Default/Auto", app._fit_map_to_network, "Auto", 8),
                ("Default/All", app._fit_map_to_network, "All", 60),
                ("Loop/Auto", app._focus_loop, "Auto", 20),
                ("Loop/All", app._focus_loop, "All", 20),
            ):
                setup_fn()
                app.station_label_mode.set(sta_mode)
                app._redraw_map()
                c = app.canvas

                tracks = []
                for polys in app._last_screen_polylines.values():
                    for poly in polys:
                        for i in range(len(poly) - 1):
                            tracks.append((poly[i], poly[i + 1]))

                labels = []
                for item in c.find_all():
                    if c.type(item) == "text":
                        txt = c.itemcget(item, "text")
                        if txt in geo_labels:
                            continue
                        bb = c.bbox(item)
                        if bb:
                            labels.append((txt, bb))

                self.assertGreaterEqual(len(labels), min_labels, f"{view_name} placed too few labels")
                for i in range(len(labels)):
                    for j in range(i + 1, len(labels)):
                        ov = box_overlap_area(labels[i][1], labels[j][1])
                        self.assertEqual(
                            ov, 0.0,
                            f"{view_name}: label overlap between {labels[i][0]!r} and {labels[j][0]!r}",
                        )
                for txt, bb in labels:
                    for p1, p2 in tracks:
                        self.assertFalse(
                            segment_intersects_rect(p1, p2, bb, pad=1.5),
                            f"{view_name}: label {txt!r} overlaps a track segment",
                        )

                # Every drawn leader line must respect the tight MAX_LEADER_REACH_PX cap
                for item in c.find_withtag("static"):
                    if c.type(item) == "line" and str(c.itemcget(item, "fill")).upper() == "#94A3B8":
                        co = c.coords(item)
                        if len(co) >= 4:
                            ldr_len = ((co[2] - co[0]) ** 2 + (co[3] - co[1]) ** 2) ** 0.5
                            self.assertLessEqual(
                                ldr_len, MAX_LEADER_REACH_PX + 1.0,
                                f"{view_name}: leader line exceeded cap ({ldr_len:.1f}px)",
                            )

            # Verify cached real-segment match is populated and reused across redraws
            sim = CTATrainSimulator(seed=3)
            app.trains = parse_positions_response(sim.build_ctatt_json()).trains
            app._train_seg_cache.clear()
            app._fit_map_to_network()
            self.assertEqual(len(app._train_seg_cache), len(app.trains))

            # Verify smooth drag panning shifts canvas items without static rebuild until mouse-up
            class _Ev:
                def __init__(self, x: int, y: int) -> None:
                    self.x, self.y = x, y

            key_before = app._static_layer_key
            app._on_mouse_down(_Ev(300, 300))
            app._on_mouse_drag(_Ev(340, 320))
            self.assertEqual(app._static_layer_key, key_before)
            app._on_mouse_up(_Ev(340, 320))
            self.assertNotEqual(app._static_layer_key, key_before)

            # Verify collapsed sidebar genuinely skips tree refresh until expanded
            app._refresh_sidebar()
            self.assertGreater(len(app.train_tree.get_children()), 0)
            app._toggle_sidebar()
            self.assertFalse(app.sidebar_visible)
            prev_children = app.train_tree.get_children()
            app.trains = []
            app._refresh_sidebar()
            self.assertEqual(app.train_tree.get_children(), prev_children)
            app._toggle_sidebar()
            self.assertTrue(app.sidebar_visible)
            self.assertEqual(len(app.train_tree.get_children()), 0)
        finally:
            app.destroy()

    def test_trains_scaled_up_center_counter_and_highlight_only_callout(self) -> None:
        # 1. Verify +25% train size scaling across all line widths
        self.assertEqual(TRAIN_SIZE_SCALE, 1.25)
        for lw in (3, 4, 5, 6):
            base_r = max(6.2, min(9.5, lw * 1.42 + 1.8))
            self.assertAlmostEqual(compute_train_radius(lw), base_r * 1.25, places=4)

        # 2. Compact centered second counter formatting
        self.assertEqual(format_center_age_counter(-1), "")
        self.assertEqual(format_center_age_counter(0), "0")
        self.assertEqual(format_center_age_counter(14), "14")
        self.assertEqual(format_center_age_counter(125), "125")
        self.assertEqual(format_center_age_counter(1200), "20m")

        # 3. End-to-end: no always-on train labels; counter hidden zoomed out, shown zoomed in;
        #    full callout appears ONLY when a train is highlighted.
        from cta_map_app import CTAMapApp
        import time

        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            deadline = time.monotonic() + 3.0
            while not app.trains and time.monotonic() < deadline:
                app._drain_results()
                app.update()
                time.sleep(0.05)

            app.station_label_mode.set("Off")
            app.selected_train_key = None
            app.hovered_train_key = None

            # Default zoom: NO floating labels AND NO in-dot counters
            app._fit_map_to_network()
            self.assertLess(app.zoom, TRAIN_COUNTER_MIN_ZOOM)
            app._redraw_map()
            c = app.canvas
            low_zoom_texts = [
                c.itemcget(i, "text")
                for i in c.find_all()
                if c.type(i) == "text"
                and c.itemcget(i, "text") not in {
                    "LAKE MICHIGAN", "CHICAGO", "EVANSTON", "SKOKIE",
                    "OAK PARK", "O'HARE", "MIDWAY", "LOOP",
                }
            ]
            self.assertEqual(low_zoom_texts, [])

            # Loop zoom: in-dot numeric counters appear, NO floating multi-line callouts
            app._focus_loop()
            self.assertGreaterEqual(app.zoom, TRAIN_COUNTER_MIN_ZOOM)
            app._redraw_map()
            loop_texts = [
                c.itemcget(i, "text")
                for i in c.find_all()
                if c.type(i) == "text"
                and c.itemcget(i, "text") not in {
                    "LAKE MICHIGAN", "CHICAGO", "EVANSTON", "SKOKIE",
                    "OAK PARK", "O'HARE", "MIDWAY", "LOOP",
                }
            ]
            self.assertGreater(len(loop_texts), 0)
            for txt in loop_texts:
                self.assertNotIn("\n", txt)
                self.assertTrue(txt.isdigit() or txt.endswith("m"), f"Unexpected train text: {txt!r}")

            # Highlight a train back in city view -> rich callout card appears with [dir] designator
            app._fit_map_to_network()
            first = app.trains[0]
            app.selected_train_key = app._train_key(first)
            app._redraw_map()
            card_texts = [
                c.itemcget(i, "text")
                for i in c.find_all()
                if c.type(i) == "text" and f"Train #{first.run_number}" in c.itemcget(i, "text")
            ]
            self.assertEqual(len(card_texts), 1)
            self.assertIn("Dir: [", card_texts[0])
            self.assertIn("Prediction Time:", card_texts[0])
            self.assertIn("Last Moved:", card_texts[0])
        finally:
            app.destroy()


class TestSmoothModeMotion(unittest.TestCase):
    """Validates ETA-guided smooth motion, linear accel/decel, and station gating."""

    @staticmethod
    def _make_red_train(
        lat: float,
        lon: float,
        next_sid: str,
        prdt: datetime,
        arr_t: datetime,
        heading: float = 180.0,
        is_app: bool = False,
        is_dly: bool = False,
        run_number: str = "801",
    ):
        from cta_api import TrainPosition

        return TrainPosition(
            run_number=run_number,
            route_code="red",
            line_name="Red Line",
            line_color="#C60C30",
            text_color="#FFFFFF",
            dest_station_id="40450",
            dest_name="95th/Dan Ryan",
            tr_dr="5",
            direction_label="S → 95th/Dan Ryan",
            next_station_id=next_sid,
            next_stop_id="30001",
            next_station_name=STATION_BY_ID[next_sid].name,
            nearest_station_id=next_sid,
            nearest_station_name=STATION_BY_ID[next_sid].name,
            nearest_station_miles=0.2,
            prediction_time=prdt,
            arrival_time=arr_t,
            response_timestamp=prdt,
            is_approaching=is_app,
            is_delayed=is_dly,
            flags=None,
            lat=lat,
            lon=lon,
            snapped_lat=lat,
            snapped_lon=lon,
            heading=heading,
            track_heading=heading,
            is_scheduled=False,
        )

    def test_eta_position_interpolation_clamped_before_gate(self) -> None:
        t0 = datetime(2026, 12, 28, 20, 0, 0)
        t_arr = t0 + timedelta(seconds=60)
        self.assertAlmostEqual(estimate_eta_position(1.0, 2.0, t0, t_arr, t0, +1), 1.0, places=5)
        self.assertAlmostEqual(
            estimate_eta_position(1.0, 2.0, t0, t_arr, t0 + timedelta(seconds=30), +1),
            1.5, places=5,
        )
        # Past ETA must clamp AT the unverified gate station (2.0), never past it
        self.assertAlmostEqual(
            estimate_eta_position(1.0, 2.0, t0, t_arr, t0 + timedelta(seconds=95), +1),
            2.0, places=5,
        )
        # Negative direction (-1) clamps properly too
        self.assertAlmostEqual(
            estimate_eta_position(2.0, 1.0, t0, t_arr, t0 + timedelta(seconds=30), -1),
            1.5, places=5,
        )
        self.assertAlmostEqual(
            estimate_eta_position(2.0, 1.0, t0, t_arr, t0 + timedelta(seconds=120), -1),
            1.0, places=5,
        )

    def test_linear_accel_braking_gate_hold_and_smooth_resume(self) -> None:
        # Red Line Southbound: Cermak-Chinatown (41000) -> Sox-35th (40190) -> 47th (41230)
        s_cermak = STATION_BY_ID["41000"]
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        geom = TRACK_GEOMETRIES[("red", 0)]
        idx_sox = geom.station_ids.index("40190")
        idx_47 = geom.station_ids.index("41230")
        sox_s = geom.station_s[idx_sox]

        now = datetime(2026, 12, 28, 20, 0, 0)
        ctrl = SmoothMotionController()
        tr = self._make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.02,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.02,
            next_sid="40190",
            prdt=now,
            arr_t=now + timedelta(seconds=100),
            heading=180.0,
        )
        ctrl.sync_trains([tr], now, initialize_at_eta=False)
        key = "red:801"

        # Step smoothly for 300 seconds with NO new live update confirming Sox-35th passed.
        dt = 0.2
        prev_speed = ctrl.get_state(key).speed_mps * 3600.0
        saw_accel = False
        saw_brake = False
        for step in range(1500):
            cur_t = now + timedelta(seconds=(step + 1) * dt)
            res = ctrl.step_all(dt, cur_t)[key]
            st = ctrl.get_state(key)
            # Acceleration / deceleration must stay strictly within linear limit (+tiny float epsilon)
            dv = abs(res.speed_mph - prev_speed)
            self.assertLessEqual(dv, MAX_ACCEL_MPH_PER_SEC * dt + 0.05)
            if res.phase == "Accelerating":
                saw_accel = True
            if res.phase == "Braking":
                saw_brake = True
            prev_speed = res.speed_mph
            # STRICT GATE: NEVER pass Sox-35th without live verification!
            self.assertLessEqual(st.s_miles, sox_s + STATION_STOP_EPS_MILES)

        self.assertTrue(saw_accel, "Expected smooth acceleration phase")
        self.assertTrue(saw_brake, "Expected linear braking approaching station")
        st_hold = ctrl.get_state(key)
        res_hold = ctrl.get_result(key)
        self.assertEqual(st_hold.holding_at_station_id, "40190")
        self.assertAlmostEqual(res_hold.speed_mph, 0.0, places=3)
        self.assertEqual(res_hold.phase, "Holding")

        # Repeated poll STILL showing train before Sox-35th -> must STAY holding!
        t_later = now + timedelta(seconds=310)
        tr_same = self._make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.9,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.9,
            next_sid="40190",
            prdt=t_later,
            arr_t=t_later + timedelta(seconds=5),
            heading=180.0,
        )
        ctrl.sync_trains([tr_same], t_later)
        res_still = ctrl.step_all(0.2, t_later + timedelta(seconds=0.2))[key]
        self.assertEqual(res_still.holding_station_id, "40190")
        self.assertAlmostEqual(res_still.speed_mph, 0.0, places=3)

        # Live poll verifies train HAS passed Sox-35th (now heading to 47th) -> resumes smoothly from 0!
        t_pass = now + timedelta(seconds=320)
        tr_passed = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.12,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.12,
            next_sid="41230",
            prdt=t_pass,
            arr_t=t_pass + timedelta(seconds=120),
            heading=180.0,
        )
        ctrl.sync_trains([tr_passed], t_pass)
        # Position must NOT jump forward onto 0.12 of the next edge!
        self.assertAlmostEqual(ctrl.get_state(key).s_miles, sox_s, places=3)
        res_resume = ctrl.step_all(0.2, t_pass + timedelta(seconds=0.2))[key]
        self.assertIsNone(res_resume.holding_station_id)
        self.assertGreater(res_resume.speed_mph, 0.0)
        self.assertLessEqual(res_resume.speed_mph, MAX_ACCEL_MPH_PER_SEC * 0.2 + 0.05)
        self.assertLess(ctrl.get_state(key).s_miles, geom.station_s[idx_47])

    def test_top_speed_catchup_and_eta_padding(self) -> None:
        # Train lagging behind live GPS closes gap at up to MAX_TOP_SPEED_MPH.
        # Train far ahead of ETA slows gently down toward MIN_CRUISE_MPH to pad timing.
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        now = datetime(2026, 12, 28, 20, 0, 0)

        ctrl_fast = SmoothMotionController()
        tr_fast = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=30), heading=180.0,
        )
        ctrl_fast.sync_trains([tr_fast], now)
        max_seen_mph = 0.0
        for i in range(120):
            r = ctrl_fast.step_all(0.2, now + timedelta(seconds=i * 0.2))["red:801"]
            max_seen_mph = max(max_seen_mph, r.speed_mph)
        self.assertGreater(max_seen_mph, NORMAL_CRUISE_MPH + 5.0)
        self.assertLessEqual(max_seen_mph, MAX_TOP_SPEED_MPH + 0.01)

        ctrl_pad = SmoothMotionController()
        tr_pad = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=420), heading=180.0,
        )
        ctrl_pad.sync_trains([tr_pad], now)
        for i in range(80):
            r = ctrl_pad.step_all(0.2, now + timedelta(seconds=i * 0.2))["red:801"]
        self.assertLess(r.speed_mph, NORMAL_CRUISE_MPH - 8.0)
        self.assertGreaterEqual(r.speed_mph, MIN_CRUISE_MPH - 0.1)

    def test_loop_repeated_hub_station_never_unlocks_entire_loop(self) -> None:
        from cta_motion import _resolve_gate_station

        geom = TRACK_GEOMETRIES[("brn", 0)]
        # Brown Line has 40460 (Merchandise Mart) at index 18 AND index 27
        self.assertEqual(geom.station_ids[18], "40460")
        self.assertEqual(geom.station_ids[27], "40460")
        # Within +/-0.02 mi of index 18 -> still AT Merchandise Mart (18), not unlocked!
        gate_at, _gs_at, _sid_at = _resolve_gate_station(
            geom, edge_idx=18, verified_s=geom.station_s[18] + 0.02,
            dir_sign=+1, next_station_id="40460",
        )
        self.assertEqual(gate_at, 18)
        # Strictly past index 18 (> 0.02 mi): stale next_station_id="40460" must NOT unlock index 27!
        gate_idx, _gs, gate_sid = _resolve_gate_station(
            geom, edge_idx=18, verified_s=geom.station_s[18] + 0.03,
            dir_sign=+1, next_station_id="40460",
        )
        self.assertEqual(gate_idx, 19)
        self.assertEqual(gate_sid, geom.station_ids[19])

    def test_gui_smooth_mode_toggle_and_holding_ring(self) -> None:
        from cta_map_app import CTAMapApp
        from cta_widgets import COLOR_HOLDING

        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            sim = CTATrainSimulator(seed=5)
            app.trains = parse_positions_response(sim.build_ctatt_json()).trains
            self.assertFalse(app.smooth_mode)
            self.assertEqual(app.smooth_btn.cget("text"), "Smooth: Off")

            # Toggle ON -> initializes motion controller & switches button label
            app._toggle_smooth_mode()
            self.assertTrue(app.smooth_mode)
            self.assertEqual(app.smooth_btn.cget("text"), "Smooth: On")
            self.assertEqual(len(app._smooth_results), len(app.trains))

            # Advance until at least one train reaches its gate & holds -> amber ring drawn
            t_cur = datetime.now()
            for step in range(400):
                t_cur += timedelta(seconds=0.25)
                app._smooth_results = dict(app._motion_ctrl.step_all(0.25, t_cur))
            holding_count = sum(1 for r in app._smooth_results.values() if r.holding_station_id is not None)
            self.assertGreater(holding_count, 0)
            app._redraw_map()
            amber_rings = [
                i for i in app.canvas.find_withtag("dynamic")
                if app.canvas.type(i) in ("oval", "arc")
                and str(app.canvas.itemcget(i, "outline")).upper() == COLOR_HOLDING.upper()
            ]
            self.assertGreater(len(amber_rings), 0)

            # Toggle OFF -> cleanly clears smooth motion state
            app._toggle_smooth_mode()
            self.assertFalse(app.smooth_mode)
            self.assertEqual(app.smooth_btn.cget("text"), "Smooth: Off")
            self.assertEqual(len(app._smooth_results), 0)
        finally:
            app.destroy()

    def test_smooth_signed_offset_distance_and_callout_avoids_visuals(self) -> None:
        from cta_labels import choose_callout_box
        from cta_map_app import CTAMapApp

        # 1. Signed +/- formatter & live motion offset sign
        self.assertEqual(format_smooth_offset(0.0), "+0.00 mi")
        self.assertEqual(format_smooth_offset(0.146), "+0.15 mi")
        self.assertEqual(format_smooth_offset(-0.072), "-0.07 mi")

        s_cermak = STATION_BY_ID["41000"]
        s_sox = STATION_BY_ID["40190"]
        now = datetime(2026, 12, 28, 20, 0, 0)
        ctrl = SmoothMotionController()
        tr = self._make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.02,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.02,
            next_sid="40190",
            prdt=now, arr_t=now + timedelta(seconds=90), heading=180.0,
        )
        ctrl.sync_trains([tr], now)
        res = ctrl.step_all(0.25, now + timedelta(seconds=0.25))["red:801"]
        for i in range(40):
            res = ctrl.step_all(0.25, now + timedelta(seconds=(i + 2) * 0.25))["red:801"]
        # Moving ahead of initial true position -> positive offset!
        self.assertGreater(res.offset_from_true_miles, 0.01)

        # Now feed a true GPS position strictly ahead of smooth position -> negative offset!
        t2 = now + timedelta(seconds=15)
        tr_ahead = self._make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.75,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.75,
            next_sid="40190",
            prdt=t2, arr_t=t2 + timedelta(seconds=40), heading=180.0,
        )
        ctrl.sync_trains([tr_ahead], t2)
        res_behind = ctrl.get_result("red:801")
        self.assertLess(res_behind.offset_from_true_miles, -0.05)

        # 2. Pure callout placer strictly avoids obstacles and tracks inside viewport
        obs = [(400.0, 260.0, 620.0, 340.0), (220.0, 260.0, 370.0, 360.0)]
        tracks = [((0.0, 300.0), (900.0, 300.0))]
        box, is_clear = choose_callout_box(
            anchor_x=385.0, anchor_y=300.0, box_w=180.0, box_h=90.0,
            viewport_w=900, viewport_h=600,
            obstacle_boxes=obs, track_segments=tracks, track_pad=4.0,
        )
        self.assertTrue(is_clear)
        self.assertGreaterEqual(box[0], 0.0)
        self.assertLessEqual(box[2], 900.0)
        for ob in obs:
            self.assertEqual(box_overlap_area(box, ob), 0.0)
        for p1, p2 in tracks:
            self.assertFalse(segment_intersects_rect(p1, p2, box, pad=4.0))

        # 3. End-to-end GUI check: selected train ID card avoids visuals & shows Δ vs true
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            sim = CTATrainSimulator(seed=7)
            app.trains = parse_positions_response(sim.build_ctatt_json()).trains
            app.station_label_mode.set("All")
            app._fit_map_to_network()
            app._toggle_smooth_mode()

            t_cur = datetime.now()
            for _ in range(12):
                t_cur += timedelta(seconds=0.1)
                app._smooth_results = dict(app._motion_ctrl.step_all(0.1, t_cur))

            target = app.trains[0]
            app.selected_train_key = app._train_key(target)
            app._redraw_map()
            app._update_detail_card()

            c = app.canvas
            callouts = list(c.find_withtag("train_callout"))
            self.assertEqual(len(callouts), 1)
            cb = tuple(float(v) for v in c.coords(callouts[0]))
            # Must stay inside canvas bounds
            self.assertGreaterEqual(cb[0], 0.0)
            self.assertGreaterEqual(cb[1], 0.0)
            self.assertLessEqual(cb[2], c.winfo_width())
            self.assertLessEqual(cb[3], c.winfo_height())
            # Must not overlap any static station node, label, or geo label
            for vb in app._static_visual_boxes:
                self.assertEqual(box_overlap_area(cb, vb), 0.0)
            # Must not overlap any SAME-COLOR rendered track segment
            # (other-color lines & trains are allowed to be covered).
            for p1, p2 in app._static_track_segs_by_route.get(target.route_code, ()):
                self.assertFalse(segment_intersects_rect(p1, p2, cb, pad=3.5))
            # Callout text & sidebar detail card both include signed +/- offset vs true
            callout_txt = c.itemcget(c.find_withtag("train_callout_text")[0], "text")
            self.assertRegex(callout_txt, r"Δ [+-]\d+\.\d{2} mi vs true")
            self.assertRegex(app.detail_text.cget("text"), r"Δ vs true: [+-]\d+\.\d{2} mi")
        finally:
            app.destroy()

    def test_smooth_trains_actively_converge_delta_toward_zero(self) -> None:
        # 1. Negative delta (smooth behind true GPS) -> accelerates up to close gap to 0
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        now = datetime(2026, 12, 28, 20, 0, 0)
        ctrl = SmoothMotionController()
        tr_start = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=160), heading=180.0,
        )
        ctrl.sync_trains([tr_start], now)
        # True GPS jumps 0.35 mi ahead (smooth is now -0.35 mi behind true)
        tr_ahead = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.28,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.28,
            next_sid="41230",
            prdt=now + timedelta(seconds=1), arr_t=now + timedelta(seconds=130), heading=180.0,
        )
        ctrl.sync_trains([tr_ahead], now + timedelta(seconds=1))
        delta_before = ctrl.get_result("red:801").offset_from_true_miles
        self.assertLess(delta_before, -0.25)
        max_mph = 0.0
        for i in range(100):
            r = ctrl.step_all(0.2, now + timedelta(seconds=1 + i * 0.2))["red:801"]
            max_mph = max(max_mph, r.speed_mph)
        delta_after = ctrl.get_result("red:801").offset_from_true_miles
        self.assertGreater(max_mph, NORMAL_CRUISE_MPH + 15.0)
        self.assertLess(abs(delta_after), abs(delta_before) * 0.45)

        # 2. Positive delta (smooth ahead of true GPS) -> actively slows down below cruise!
        ctrl2 = SmoothMotionController()
        tr2 = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=160), heading=180.0,
        )
        ctrl2.sync_trains([tr2], now)
        # Artificially place smooth train +0.30 mi ahead of verified true GPS
        st2 = ctrl2.get_state("red:801")
        st2.s_miles = st2.verified_s_miles + 0.30
        st2.speed_mps = NORMAL_CRUISE_MPH / 3600.0
        for i in range(60):
            r2 = ctrl2.step_all(0.2, now + timedelta(seconds=i * 0.2))["red:801"]
        self.assertEqual(r2.phase, "Padding")
        self.assertLess(r2.speed_mph, MIN_CRUISE_MPH)

    def test_monotonic_loop_return_edge_projection_and_snapshot(self) -> None:
        def simple_proj(lat: float, lon: float) -> tuple[float, float]:
            return (lon * 6000.0, -lat * 6000.0)

        polys, _, _ = compute_corridor_lanes(ALL_ROUTE_CODES, simple_proj, lane_gap_px=6.0)

        # Verify every real edge on all 4 Loop lines (including returning hub legs)
        # projects cleanly within < 1px of its offset lane.
        for code in ("brn", "p", "org", "pink"):
            seq = LINE_TRACKS[code][0]
            last_edge = len(seq) - 2
            a_sta = STATION_BY_ID[seq[last_edge]]
            b_sta = STATION_BY_ID[seq[last_edge + 1]]
            mid_lat = (a_sta.lat + b_sta.lat) * 0.5
            mid_lon = (a_sta.lon + b_sta.lon) * 0.5
            sx, sy, hdg = project_train_to_screen_lane(
                mid_lat, mid_lon, code, 0.0, polys, simple_proj,
                cached_match=(0, last_edge, 0.5, 0.0),
            )
            self.assertTrue(0.0 <= hdg < 360.0)
            min_d = float("inf")
            for seg in polys[code]:
                for i in range(len(seg) - 1):
                    ax, ay = seg[i]
                    bx, by = seg[i + 1]
                    dx, dy = bx - ax, by - ay
                    l2 = dx * dx + dy * dy
                    t = 0.0 if l2 <= 1e-9 else max(0.0, min(1.0, ((sx - ax) * dx + (sy - ay) * dy) / l2))
                    d = ((sx - (ax + t * dx)) ** 2 + (sy - (ay + t * dy)) ** 2) ** 0.5
                    min_d = min(min_d, d)
            self.assertLess(min_d, 1.0, f"Loop return leg on {code} drifted {min_d:.2f}px off lane")

        # Verify SmoothMotionController.snapshot_results() returns an independent snapshot copy
        s_sox = STATION_BY_ID["40190"]
        now = datetime(2026, 12, 28, 20, 0, 0)
        ctrl = SmoothMotionController()
        tr = self._make_red_train(
            lat=s_sox.lat, lon=s_sox.lon, next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=90), heading=180.0,
        )
        ctrl.sync_trains([tr], now)
        snap = ctrl.snapshot_results()
        self.assertEqual(set(snap.keys()), {"red:801"})
        self.assertEqual(snap["red:801"], ctrl.get_result("red:801"))
        snap.clear()
        self.assertIsNotNone(ctrl.get_result("red:801"))

    def test_movement_tracking_and_timestamp_labels(self) -> None:
        from cta_map_app import CTAMapApp, MOVEMENT_EPS_DEG

        app = CTAMapApp(start_simulated=True)
        try:
            app.update_idletasks()
            s_sox = STATION_BY_ID["40190"]
            t0 = datetime(2026, 12, 29, 12, 0, 0)
            t1 = t0 + timedelta(seconds=15)
            t2 = t0 + timedelta(seconds=35)

            # First poll initializes movement timestamp to t0
            tr0 = self._make_red_train(
                lat=s_sox.lat, lon=s_sox.lon, next_sid="41230",
                prdt=t0, arr_t=t0 + timedelta(seconds=90),
            )
            tr_other = self._make_red_train(
                lat=s_sox.lat + 0.01, lon=s_sox.lon, next_sid="41230",
                prdt=t0, arr_t=t0 + timedelta(seconds=90), run_number="803",
            )
            app._update_train_movement([tr0, tr_other], t0)
            self.assertEqual(app._train_movement["red:801"][2], t0)
            self.assertIn("red:803", app._train_movement)

            # Same coordinates (or sub-threshold jitter) keep original last-moved time even with newer tmst
            tr1 = self._make_red_train(
                lat=s_sox.lat + MOVEMENT_EPS_DEG * 0.5, lon=s_sox.lon, next_sid="41230",
                prdt=t1, arr_t=t1 + timedelta(seconds=80),
            )
            app._update_train_movement([tr1], t1)
            self.assertEqual(app._train_movement["red:801"][2], t0)
            # Dropped train is pruned
            self.assertNotIn("red:803", app._train_movement)

            # Meaningful coordinate change bumps last-moved timestamp to t2
            tr2 = self._make_red_train(
                lat=s_sox.lat - 0.002, lon=s_sox.lon, next_sid="41230",
                prdt=t2, arr_t=t2 + timedelta(seconds=60),
            )
            app.trains = [tr2]
            app.last_response_ts = t2
            app.selected_train_key = "red:801"
            app._update_train_movement(app.trains, t2)
            self.assertEqual(app._train_movement["red:801"][2], t2)

            # Sidebar detail card clearly distinguishes all three timestamps
            app._update_detail_card()
            detail = app.detail_text.cget("text")
            self.assertIn("Prediction Time (prdt):", detail)
            self.assertIn("Last Moved (lat/lon):", detail)
            self.assertIn("API Feed (tmst):", detail)
            self.assertIn(t2.strftime("%H:%M:%S"), detail)
            self.assertNotIn("Location Timestamp:", detail)

            # In-dot counter reflects last-moved age, not prediction age, when zoomed in
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.station_label_mode.set("Off")
            app.update()
            now_real = datetime.now()
            tr_counter = self._make_red_train(
                lat=s_sox.lat - 0.002, lon=s_sox.lon, next_sid="41230",
                prdt=now_real - timedelta(seconds=5),
                arr_t=now_real + timedelta(seconds=60),
            )
            app.trains = [tr_counter]
            app._train_movement = {"red:801": (tr_counter.lat, tr_counter.lon, now_real - timedelta(seconds=42))}
            app.selected_train_key = None
            app.center_lat = tr_counter.lat
            app.center_lon = tr_counter.lon
            app.zoom = 6.0
            app._redraw_map()
            dot_texts = [
                app.canvas.itemcget(i, "text")
                for i in app.canvas.find_all()
                if app.canvas.type(i) == "text"
                and app.canvas.itemcget(i, "text").isdigit()
            ]
            self.assertEqual(len(dot_texts), 1)
            self.assertGreaterEqual(int(dot_texts[0]), 40)

            # Hover/selected callout shows predicted time clock value and last moved age
            app.selected_train_key = "red:801"
            app._redraw_map()
            card_texts = [
                app.canvas.itemcget(i, "text")
                for i in app.canvas.find_all()
                if app.canvas.type(i) == "text" and "Train #801" in app.canvas.itemcget(i, "text")
            ]
            self.assertEqual(len(card_texts), 1)
            self.assertIn(f"Prediction Time: {tr_counter.prediction_time.strftime('%H:%M:%S')}", card_texts[0])
            self.assertIn("Last Moved:", card_texts[0])

            # Sidebar Age column displays, sorts, and tags rows using last-moved age
            tr_fresh_moved = self._make_red_train(
                lat=s_sox.lat + 0.01, lon=s_sox.lon, next_sid="41230",
                prdt=now_real - timedelta(seconds=100),  # stale prdt
                arr_t=now_real + timedelta(seconds=120),
                run_number="805",
            )
            tr_stale_moved = self._make_red_train(
                lat=s_sox.lat - 0.002, lon=s_sox.lon, next_sid="41230",
                prdt=now_real - timedelta(seconds=3),    # fresh prdt
                arr_t=now_real + timedelta(seconds=120),
                run_number="801",
            )
            app.trains = [tr_stale_moved, tr_fresh_moved]
            app._train_movement = {
                "red:801": (tr_stale_moved.lat, tr_stale_moved.lon, now_real - timedelta(seconds=95)),
                "red:805": (tr_fresh_moved.lat, tr_fresh_moved.lon, now_real - timedelta(seconds=8)),
            }
            app._sort_column = "age"
            app._sort_reverse = False
            app._refresh_sidebar()
            order = list(app.train_tree.get_children())
            self.assertEqual(order, ["red:805", "red:801"])
            self.assertEqual(app.train_tree.item("red:805", "tags"), ("fresh",))
            self.assertEqual(app.train_tree.item("red:801", "tags"), ("stale",))
            self.assertEqual(app.train_tree.item("red:805", "values")[5], "")
            self.assertEqual(app.train_tree.item("red:801", "values")[5], "")
            age_col_805 = app.train_tree.item("red:805", "values")[6]
            age_col_801 = app.train_tree.item("red:801", "values")[6]
            self.assertTrue(age_col_805.endswith("s ago") and int(age_col_805.split("s")[0]) < 20)
            self.assertIn(":", age_col_801)  # >= 95s -> formatted as m:ss ago

            # Due appears in its own column without overriding row location-age color
            from dataclasses import replace as _replace
            tr_due_stale = _replace(tr_stale_moved, is_approaching=True, arrival_time=now_real + timedelta(seconds=12))
            app.trains = [tr_due_stale, tr_fresh_moved]
            app._sort_column = "due"
            app._sort_reverse = False
            app._refresh_sidebar()
            self.assertEqual(list(app.train_tree.get_children()), ["red:801", "red:805"])
            self.assertEqual(app.train_tree.item("red:801", "values")[5], "Due")
            self.assertEqual(app.train_tree.item("red:801", "tags"), ("stale",))

            # Direction arrows use G/Y/R strictly from last-moved age (both full & half circles)
            from cta_map_app import ARROW_SIZE_SCALE
            from cta_widgets import COLOR_AGING, COLOR_FRESH, COLOR_STALE
            self.assertEqual(ARROW_SIZE_SCALE, 1.50)
            app.selected_train_key = None
            app.center_lat = tr_counter.lat
            app.center_lon = tr_counter.lon
            app.zoom = 6.0
            for moved_sec, expected_color, is_half in (
                (10, COLOR_FRESH, False),
                (60, COLOR_AGING, False),
                (95, COLOR_STALE, True),
            ):
                app.trains = [tr_due_stale] if not is_half else [
                    tr_due_stale,
                    _replace(tr_due_stale, run_number="809"),
                ]
                app._train_movement = {
                    "red:801": (tr_due_stale.lat, tr_due_stale.lon, now_real - timedelta(seconds=moved_sec)),
                    "red:809": (tr_due_stale.lat, tr_due_stale.lon, now_real - timedelta(seconds=moved_sec)),
                }
                app._redraw_map()
                arrow_ids = list(app.canvas.find_withtag("train_arrow"))
                self.assertEqual(len(arrow_ids), 2 if is_half else 1)
                for aid in arrow_ids:
                    self.assertEqual(str(app.canvas.itemcget(aid, "fill")), expected_color)

            # Mode switch clears movement history
            app._toggle_mode()
            self.assertEqual(app._train_movement, {})
        finally:
            app.destroy()

    def test_strict_gate_and_anti_pass_lead_buffer(self) -> None:
        from cta_motion import LEAD_PASS_BUFFER_MILES, _resolve_gate_station

        s_cermak = STATION_BY_ID["41000"]
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        geom = TRACK_GEOMETRIES[("red", 0)]
        idx_cermak = geom.station_ids.index("41000")
        idx_sox = geom.station_ids.index("40190")
        sox_s = geom.station_s[idx_sox]

        # 1. Strict Rule 1: next_station_id jumping ahead to 47th (41230) must NOT skip
        # Sox-35th (40190) while last-moved location is still before Sox-35th.
        gate_idx, _gs, gate_sid = _resolve_gate_station(
            geom,
            edge_idx=idx_cermak,
            verified_s=sox_s - 0.15,
            dir_sign=+1,
            next_station_id="41230",
        )
        self.assertEqual(gate_idx, idx_sox)
        self.assertEqual(gate_sid, "40190")

        # At Sox-35th (0.00 mi) or within +/-0.02 mi (e.g. +0.01 mi) -> still AT Sox-35th
        # regardless of whether match_train_to_real_segment chose edge idx_cermak or idx_sox!
        for e_test, offset in ((idx_cermak, 0.0), (idx_cermak, 0.01), (idx_sox, 0.0), (idx_sox, 0.01)):
            gate_idx_at, _gs_at, gate_sid_at = _resolve_gate_station(
                geom,
                edge_idx=e_test,
                verified_s=sox_s + offset,
                dir_sign=+1,
                next_station_id="41230",
            )
            self.assertEqual(gate_idx_at, idx_sox)
            self.assertEqual(gate_sid_at, "40190")

        # Strictly AFTER Sox-35th (> +0.02 mi) -> gate advances to 47th.
        for e_test in (idx_cermak, idx_sox):
            gate_idx2, _gs2, gate_sid2 = _resolve_gate_station(
                geom,
                edge_idx=e_test,
                verified_s=sox_s + 0.03,
                dir_sign=+1,
                next_station_id="41230",
            )
            self.assertEqual(gate_idx2, idx_sox + 1)
            self.assertEqual(gate_sid2, "41230")

        # End-to-end: train holding at Sox-35th receiving a poll AT Sox-35th stays held!
        t_hold_chk = datetime(2026, 12, 29, 11, 55, 0)
        ctrl_at = SmoothMotionController()
        tr_before = self._make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.90,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.90,
            next_sid="40190",
            prdt=t_hold_chk, arr_t=t_hold_chk + timedelta(seconds=10),
            heading=180.0, run_number="801",
        )
        ctrl_at.sync_trains([tr_before], t_hold_chk)
        for i in range(150):
            ctrl_at.step_all(0.2, t_hold_chk + timedelta(seconds=i * 0.2))
        tr_exactly_at = self._make_red_train(
            lat=s_sox.lat, lon=s_sox.lon,
            next_sid="41230",
            prdt=t_hold_chk + timedelta(seconds=30),
            arr_t=t_hold_chk + timedelta(seconds=105),
            heading=180.0, run_number="801",
        )
        ctrl_at.sync_trains([tr_exactly_at], t_hold_chk + timedelta(seconds=30))
        self.assertEqual(ctrl_at.get_state("red:801").gate_station_id, "40190")
        res_at = ctrl_at.step_all(0.2, t_hold_chk + timedelta(seconds=30.2))["red:801"]
        self.assertEqual(res_at.holding_station_id, "40190")
        self.assertAlmostEqual(res_at.speed_mph, 0.0, places=3)

        # Once strictly AFTER Sox-35th -> gate unlocks to 47th!
        tr_past = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.05,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.05,
            next_sid="41230",
            prdt=t_hold_chk + timedelta(seconds=40),
            arr_t=t_hold_chk + timedelta(seconds=115),
            heading=180.0, run_number="801",
        )
        ctrl_at.sync_trains([tr_past], t_hold_chk + timedelta(seconds=40))
        self.assertEqual(ctrl_at.get_state("red:801").gate_station_id, "41230")

        # 2. Rule 2: faster-updating chasing train pushes held train at most +0.05 mi
        now = datetime(2026, 12, 29, 12, 0, 0)
        ctrl = SmoothMotionController()
        lead_tr = self._make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.90,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.90,
            next_sid="41230",  # even with premature API next_sid!
            prdt=now, arr_t=now + timedelta(seconds=10),
            heading=180.0, run_number="801",
        )
        chaser_start = self._make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.72,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.72,
            next_sid="40190",
            prdt=now, arr_t=now + timedelta(seconds=60),
            heading=180.0, run_number="802",
        )
        ctrl.sync_trains([lead_tr, chaser_start], now)

        # Equal update frequency: lead must remain strictly held at Sox-35th even as chaser approaches
        for i in range(60):
            ctrl.step_all(0.2, now + timedelta(seconds=i * 0.2))
        self.assertLessEqual(ctrl.get_state("red:801").s_miles, sox_s + STATION_STOP_EPS_MILES)

        # Advance lead to hold right at Sox-35th with NO movement update; chaser updates twice!
        t1 = now + timedelta(seconds=15)
        chaser_mid = self._make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.98,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.98,
            next_sid="40190",
            prdt=t1, arr_t=t1 + timedelta(seconds=5),
            heading=180.0, run_number="802",
        )
        ctrl.sync_trains([lead_tr, chaser_mid], t1)
        for i in range(60):
            ctrl.step_all(0.2, t1 + timedelta(seconds=i * 0.2))
        # Chaser is also gated at Sox-35th (cannot pass Sox-35th yet) -> lead MUST stay held at Sox-35th!
        self.assertLessEqual(ctrl.get_state("red:801").s_miles, sox_s + STATION_STOP_EPS_MILES)

        # Chaser updates past Sox-35th onto [Sox-35th, 47th] while lead stays unmoved
        t2 = now + timedelta(seconds=30)
        chaser_past = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.22,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.22,
            next_sid="41230",
            prdt=t2, arr_t=t2 + timedelta(seconds=80),
            heading=180.0, run_number="802",
        )
        ctrl.sync_trains([lead_tr, chaser_past], t2)
        for i in range(300):
            ctrl.step_all(0.2, t2 + timedelta(seconds=i * 0.2))
            st_l = ctrl.get_state("red:801")
            st_c = ctrl.get_state("red:802")
            if st_l.s_miles > sox_s + STATION_STOP_EPS_MILES:
                # Whenever pushed past Sox-35th, lead stays at most 0.05 mi ahead of chaser!
                self.assertLessEqual(
                    st_l.s_miles - st_c.s_miles,
                    LEAD_PASS_BUFFER_MILES + STATION_STOP_EPS_MILES,
                )

        st_lead_after = ctrl.get_state("red:801")
        st_chaser_after = ctrl.get_state("red:802")
        self.assertGreater(st_lead_after.s_miles, sox_s + 0.02)
        self.assertLessEqual(
            st_lead_after.s_miles - st_chaser_after.s_miles,
            LEAD_PASS_BUFFER_MILES + STATION_STOP_EPS_MILES,
        )

        # Once lead's own last-moved location updates, anti-pass push state clears
        t3 = now + timedelta(seconds=90)
        lead_moved = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.30,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.30,
            next_sid="41230",
            prdt=t3, arr_t=t3 + timedelta(seconds=70),
            heading=180.0, run_number="801",
        )
        ctrl.sync_trains([lead_moved, chaser_past], t3)
        self.assertEqual(ctrl.get_state("red:801").active_pushers, set())
        self.assertIsNone(ctrl.get_state("red:801").push_limit_s_miles)

    def test_bunching_highlight_arrow_and_toggle(self) -> None:
        from cta_data import get_real_edge_bearing
        from cta_map_app import CTAMapApp, find_bunched_edges
        from cta_widgets import COLOR_BUNCHING

        # Edge 25 on Red Line is Sox-35th (40190) -> 47th (41230)
        e_idx = LINE_TRACKS["red"][0].index("40190")
        fwd = get_real_edge_bearing("red", 0, e_idx)
        rev = (fwd + 180.0) % 360.0

        # 1. Two trains strictly between same stations heading same direction -> bunching
        self.assertEqual(
            find_bunched_edges([
                ("red", 0, e_idx, 0.2, fwd),
                ("red", 0, e_idx, 0.7, fwd),
            ]),
            [("red", 0, e_idx)],
        )

        # 2. Opposite directions on same edge -> NOT bunching
        self.assertEqual(
            find_bunched_edges([
                ("red", 0, e_idx, 0.2, fwd),
                ("red", 0, e_idx, 0.7, rev),
            ]),
            [],
        )

        # 3. One train within +/-0.02 mi of start node (on previous edge) + one between nodes -> bunching
        from cta_data import AT_STATION_MILES, get_real_edge_miles
        self.assertEqual(AT_STATION_MILES, 0.02)
        prev_len = get_real_edge_miles("red", 0, e_idx - 1)
        t_within = 1.0 - (0.015 / prev_len)   # 0.015 mi before node -> AT station
        t_outside = 1.0 - (0.030 / prev_len)  # 0.030 mi before node -> NOT at station
        self.assertEqual(
            find_bunched_edges([
                ("red", 0, e_idx - 1, t_within, fwd),
                ("red", 0, e_idx, 0.4, fwd),
            ]),
            [("red", 0, e_idx)],
        )
        self.assertEqual(
            find_bunched_edges([
                ("red", 0, e_idx - 1, t_outside, fwd),
                ("red", 0, e_idx, 0.4, fwd),
            ]),
            [],
        )
        # Two trains BOTH sitting at the exact same intermediate station node do NOT
        # double-trigger both incoming and departing edges (incoming edge only!).
        self.assertEqual(
            find_bunched_edges([
                ("red", 0, e_idx - 1, 1.0, fwd),
                ("red", 0, e_idx, 0.0, fwd),
            ]),
            [("red", 0, e_idx - 1)],
        )

        # 4. End-to-end GUI check: neon yellow highlight, pointer arrow, and toolbar toggle
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        now = datetime.now()
        t_a = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.25,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.25,
            next_sid="41230", prdt=now, arr_t=now + timedelta(seconds=90),
            heading=180.0, run_number="801",
        )
        t_b = self._make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.65,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.65,
            next_sid="41230", prdt=now, arr_t=now + timedelta(seconds=40),
            heading=180.0, run_number="802",
        )
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            self.assertTrue(app.show_bunching)
            self.assertEqual(app.bunching_btn.cget("text"), "Bunching: On")

            app.trains = [t_a, t_b]
            app._update_bunching_state(app.trains)
            app._redraw_map()
            hl = list(app.canvas.find_withtag("bunching_highlight"))
            self.assertGreaterEqual(len(hl), 4)
            hl_fills = [str(app.canvas.itemcget(i, "fill")).upper() for i in hl]
            self.assertIn(COLOR_BUNCHING.upper(), hl_fills)
            arrows = list(app.canvas.find_withtag("bunching_arrow"))
            self.assertEqual(len(arrows), 1)
            self.assertEqual(str(app.canvas.itemcget(arrows[0], "fill")).upper(), COLOR_BUNCHING.upper())

            # Station nodes stay strictly ABOVE highlighted bunching track lines (while arrows stay above)
            all_ids = list(app.canvas.find_all())
            station_nodes = list(app.canvas.find_withtag("station_node"))
            self.assertGreater(len(station_nodes), 0)
            max_hl_pos = max(all_ids.index(i) for i in hl)
            min_sta_pos = min(all_ids.index(i) for i in station_nodes)
            max_sta_pos = max(all_ids.index(i) for i in station_nodes)
            self.assertLess(max_hl_pos, min_sta_pos)
            self.assertGreater(all_ids.index(arrows[0]), max_sta_pos)

            # Novel event counter: edge & paired (fwd, rear) train counts increment ONCE while flag stays raised
            dir_edge = ("red", "40190", "41230")
            pair_key = ("red:802", "red:801")  # 802 is at 0.65 (forward), 801 is at 0.25 (rear)
            self.assertEqual(app._edge_bunching_counts, {dir_edge: 1})
            self.assertEqual(app._train_pair_bunching_counts, {pair_key: 1})
            self.assertEqual(app._pair_last_edge, {pair_key: dir_edge})
            self.assertEqual(app.bunching_log_btn.cget("text"), "Bunching Log (1E · 1P)")

            # Repeated poll while still bunched does NOT double-count
            app._update_bunching_state([t_a, t_b])
            self.assertEqual(app._edge_bunching_counts[dir_edge], 1)
            self.assertEqual(app._train_pair_bunching_counts, {pair_key: 1})

            # Smooth Mode moving trains onto a different edge does NOT change bunching state
            from cta_motion import SmoothMotionResult
            app.smooth_mode = True
            app._smooth_results = {
                "red:801": SmoothMotionResult(
                    seg_idx=0, edge_idx=e_idx + 1, t=0.5, heading_deg=180.0,
                    speed_mph=30.0, phase="Cruising", holding_station_id=None, holding_station_name=None,
                ),
                "red:802": SmoothMotionResult(
                    seg_idx=0, edge_idx=e_idx + 2, t=0.5, heading_deg=180.0,
                    speed_mph=30.0, phase="Cruising", holding_station_id=None, holding_station_name=None,
                ),
            }
            app._update_bunching_state([t_a, t_b])
            self.assertIn(dir_edge, app._active_bunched_edges)
            self.assertEqual(app._edge_bunching_counts[dir_edge], 1)
            app.smooth_mode = False
            app._smooth_results = {}

            # Toggle Bunching OFF -> removes both highlight and arrow (preserves counts & flag)
            app._toggle_bunching()
            self.assertFalse(app.show_bunching)
            self.assertEqual(app.bunching_btn.cget("text"), "Bunching: Off")
            self.assertEqual(len(app.canvas.find_withtag("bunching_highlight")), 0)
            self.assertEqual(len(app.canvas.find_withtag("bunching_arrow")), 0)
            self.assertEqual(app._edge_bunching_counts[dir_edge], 1)

            # Toggle Bunching back ON -> restores highlight and arrow
            app._toggle_bunching()
            self.assertTrue(app.show_bunching)
            self.assertEqual(app.bunching_btn.cget("text"), "Bunching: On")
            self.assertGreaterEqual(len(app.canvas.find_withtag("bunching_highlight")), 4)
            self.assertEqual(len(app.canvas.find_withtag("bunching_arrow")), 1)

            # Flip second train to opposite direction (tr_dr="1", northbound) -> flag clears & highlight disappears
            # Even if both trains report heading=0.0 (stale/stopped in subway) or identical GPS at a station,
            # opposite operational directions (tr_dr="1" vs "5") must NEVER trigger or maintain bunching!
            from dataclasses import replace as _replace
            t_b_north_zero_hdg = _replace(t_b, tr_dr="1", next_station_id="40190", heading=0.0)
            t_a_south_zero_hdg = _replace(t_a, tr_dr="5", next_station_id="41230", heading=0.0)
            app.trains = [t_a_south_zero_hdg, t_b_north_zero_hdg]
            app._update_bunching_state(app.trains)
            app._redraw_map()
            self.assertEqual(len(app.canvas.find_withtag("bunching_highlight")), 0)
            self.assertEqual(len(app.canvas.find_withtag("bunching_arrow")), 0)
            self.assertNotIn(dir_edge, app._active_bunched_edges)

            # Even at identical station coordinates with identical heading=0.0, opposite tr_dr never bunches!
            t_s_same_pos = _replace(t_a, lat=s_sox.lat, lon=s_sox.lon, tr_dr="5", heading=0.0)
            t_n_same_pos = _replace(t_b, lat=s_sox.lat, lon=s_sox.lon, tr_dr="1", next_station_id="41000", heading=0.0)
            app.trains = [t_s_same_pos, t_n_same_pos]
            app._update_bunching_state(app.trains)
            self.assertEqual(app._active_bunched_edges, {})
            self.assertEqual(app._edge_bunching_counts[dir_edge], 1)

            # Also verify opposite-direction Orange/Pink trains (trDr 1=Loop vs 5=Midway/54th) never bunch
            from cta_data import infer_track_direction_sign
            self.assertEqual(infer_track_direction_sign("org", 0, 2, 0.0, tr_dr="1"), 1)
            self.assertEqual(infer_track_direction_sign("org", 0, 2, 0.0, tr_dr="5"), -1)
            self.assertEqual(infer_track_direction_sign("pink", 0, 2, 0.0, tr_dr="1"), 1)
            self.assertEqual(infer_track_direction_sign("pink", 0, 2, 0.0, tr_dr="5"), -1)
            # One-way Loop edge on Brown is always +1 regardless of trDr
            self.assertEqual(infer_track_direction_sign("brn", 0, 20, 0.0, tr_dr="1"), 1)
            self.assertEqual(infer_track_direction_sign("brn", 0, 20, 0.0, tr_dr="5"), 1)

            # Retrigger after clearing -> counts increment to 2!
            app.trains = [t_a, t_b]
            app._update_bunching_state(app.trains)
            self.assertEqual(app._edge_bunching_counts[dir_edge], 2)
            self.assertEqual(app._train_pair_bunching_counts, {pair_key: 2})

            # Bunching Log window populates edge & paired train tables and jumps map on click
            app._open_bunching_log()
            self.assertEqual(list(app._bunching_edge_tree.get_children()), ["red|40190|41230"])
            self.assertEqual(list(app._bunching_train_tree.get_children()), ["red:802|red:801"])
            pair_text = app._bunching_train_tree.item("red:802|red:801", "values")[0]
            self.assertIn("(Fwd)", pair_text)
            self.assertIn("(Rear)", pair_text)

            # Clicking edge navigates map to midpoint of Sox-35th & 47th and zooms in
            from cta_data import get_display_latlon
            app.zoom = 1.0
            app.center_lat = 41.95
            app.visible_lines["red"].set(False)
            app._focus_bunched_edge(dir_edge)
            self.assertTrue(app.visible_lines["red"].get())
            self.assertGreaterEqual(app.zoom, 4.5)
            la, lo = get_display_latlon("40190")
            lb, lo_b = get_display_latlon("41230")
            self.assertAlmostEqual(app.center_lat, (la + lb) * 0.5, places=4)
            self.assertAlmostEqual(app.center_lon, (lo + lo_b) * 0.5, places=4)

            # Clicking train pair centers on rendered display midpoint and selects forward train
            app.zoom = 1.0
            app.center_lat = 41.95
            app.selected_train_key = None
            app._focus_train_pair(pair_key)
            self.assertGreaterEqual(app.zoom, 4.5)
            self.assertEqual(app.selected_train_key, "red:802")
            da_lat, da_lon = app._train_display_latlon(t_a)
            db_lat, db_lon = app._train_display_latlon(t_b)
            self.assertAlmostEqual(app.center_lat, (da_lat + db_lat) * 0.5, places=4)
            self.assertAlmostEqual(app.center_lon, (da_lon + db_lon) * 0.5, places=4)

            app._reset_bunching_counts()
            self.assertEqual(app._edge_bunching_counts, {})
            self.assertEqual(app._train_pair_bunching_counts, {})
            self.assertEqual(app._pair_last_edge, {})
            self.assertIn(dir_edge, app._active_bunched_edges)
        finally:
            app.destroy()


class TestCentralizedConfigAndRules(unittest.TestCase):
    """Validates single-source-of-truth config parity and hard API/key isolation."""

    def test_config_excludes_api_key_and_hard_api_transaction_mechanics(self) -> None:
        forbidden_attrs = (
            "CTA_API_KEY",
            "DEFAULT_CREDENTIALS_PATH",
            "PLACEHOLDER_KEYS",
            "CTA_POSITIONS_URL",
            "MAX_TX_PER_MINUTE",
            "MAX_TX_PER_DAY",
            "WINDOW_SECONDS",
            "RATE_LIMIT_SPEC_VERSION",
            "API_SPEC_VERSION",
            "MIN_SAFE_POLL_INTERVAL_SECONDS",
            "DEFAULT_HTTP_TIMEOUT_SECONDS",
            "DEFAULT_STATE_FILE",
            "urlopen",
            "Request",
        )
        for attr in forbidden_attrs:
            self.assertFalse(
                hasattr(cta_config, attr),
                f"cta_config.py must NOT expose API/quota symbol {attr!r}",
            )

        # Ensure cta_config.py has zero imports of urllib, credentials, cta_api, or cta_rate_limiter.
        import ast

        cfg_src = Path(cta_config.__file__).read_text(encoding="utf-8")
        tree = ast.parse(cfg_src)
        imported_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module.split(".")[0])
        for forbidden_mod in ("urllib", "credentials", "cta_api", "cta_rate_limiter"):
            self.assertNotIn(forbidden_mod, imported_modules)

        # Hard rate limiter itself must remain completely decoupled from tweakable cta_config.
        rl_src = (Path(__file__).resolve().parent / "cta_rate_limiter.py").read_text(encoding="utf-8")
        self.assertNotIn("cta_config", rl_src)

    def test_all_modules_reference_centralized_config_values(self) -> None:
        import cta_geometry
        import cta_labels
        import cta_map_app
        import cta_motion
        import cta_network
        import cta_simulator
        import cta_widgets

        # Spatial & map bounds parity
        self.assertEqual(cta_geometry.AT_STATION_MILES, cta_config.AT_STATION_MILES)
        self.assertEqual(cta_geometry.MOVEMENT_EPS_DEG, cta_config.MOVEMENT_EPS_DEG)
        self.assertEqual(cta_geometry._CHICAGO_COS_LAT, cta_config.CHICAGO_COS_LAT)
        self.assertEqual(cta_map_app._CHICAGO_COS_LAT, cta_config.CHICAGO_COS_LAT)
        self.assertEqual(cta_network.MAP_LAT_MIN, cta_config.MAP_LAT_MIN)
        self.assertEqual(cta_network.MAP_LAT_MAX, cta_config.MAP_LAT_MAX)
        self.assertEqual(cta_network.MAP_LON_MIN, cta_config.MAP_LON_MIN)
        self.assertEqual(cta_network.MAP_LON_MAX, cta_config.MAP_LON_MAX)
        self.assertEqual(cta_network.LOOP_CENTER_LAT, cta_config.LOOP_CENTER_LAT)
        self.assertEqual(cta_network.LOOP_CENTER_LON, cta_config.LOOP_CENTER_LON)
        self.assertIs(cta_network.LINE_LABEL_TEXT_COLOR, cta_config.LINE_LABEL_TEXT_COLOR)
        for code, (fill_col, txt_col) in cta_config.LINE_BRAND_COLORS.items():
            self.assertEqual(cta_network.CTA_LINES[code].color, fill_col)
            self.assertEqual(cta_network.CTA_LINES[code].text_color, txt_col)

        # Status colors & thresholds parity
        for color_name in (
            "COLOR_FRESH",
            "COLOR_AGING",
            "COLOR_STALE",
            "COLOR_DELAYED",
            "COLOR_HOLDING",
            "COLOR_BUNCHING",
        ):
            self.assertEqual(getattr(cta_widgets, color_name), getattr(cta_config, color_name))
            self.assertEqual(getattr(cta_map_app, color_name), getattr(cta_config, color_name))

        # Train sizing, labels, kinematics & simulator parity
        self.assertEqual(cta_map_app.TRAIN_COUNTER_MIN_ZOOM, cta_config.TRAIN_COUNTER_MIN_ZOOM)
        self.assertEqual(cta_map_app.TRAIN_SIZE_SCALE, cta_config.TRAIN_SIZE_SCALE)
        self.assertEqual(cta_map_app.HALF_CIRCLE_SIZE_SCALE, cta_config.HALF_CIRCLE_SIZE_SCALE)
        self.assertEqual(cta_map_app.ARROW_SIZE_SCALE, cta_config.ARROW_SIZE_SCALE)
        self.assertEqual(cta_labels.MAX_LEADER_REACH_PX, cta_config.MAX_LEADER_REACH_PX)
        self.assertEqual(cta_labels.LEADER_MIN_DISP_PX, cta_config.LEADER_MIN_DISP_PX)
        self.assertEqual(cta_motion.MAX_ACCEL_MPH_PER_SEC, cta_config.MAX_ACCEL_MPH_PER_SEC)
        self.assertEqual(cta_motion.NORMAL_CRUISE_MPH, cta_config.NORMAL_CRUISE_MPH)
        self.assertEqual(cta_motion.MAX_TOP_SPEED_MPH, cta_config.MAX_TOP_SPEED_MPH)
        self.assertEqual(cta_motion.MIN_CRUISE_MPH, cta_config.MIN_CRUISE_MPH)
        self.assertEqual(cta_motion.LEAD_PASS_BUFFER_MILES, cta_config.LEAD_PASS_BUFFER_MILES)
        self.assertEqual(cta_motion.MOVE_WINDOW_SECONDS, cta_config.MOVE_WINDOW_SECONDS)
        self.assertIs(cta_simulator._DEFAULT_TRAINS_PER_LINE, cta_config.SIM_DEFAULT_TRAINS_PER_LINE)
        self.assertIs(cta_simulator._RUN_START_BY_LINE, cta_config.SIM_RUN_START_BY_LINE)

    def test_rules_and_definitions_doc_covers_all_core_functions(self) -> None:
        rules_path = Path(__file__).resolve().parent / "rules_and_definitions.md"
        self.assertTrue(rules_path.exists(), "rules_and_definitions.md must exist")
        text = rules_path.read_text(encoding="utf-8")
        for section in (
            "## 1. API Access, Credentials & Hard Rate Limiting",
            "## 2. Data Ingestion, Live Filtering & Movement Tracking",
            "## 3. Network Topology, Corridor Geometry & Projection",
            "## 4. Smooth Mode Kinematics Engine",
            "## 5. Real-GPS Bunching Detection & Event Logging",
            "## 6. Station Labeling & Obstacle-Free Train Callouts",
            "## 7. Train Visuals, Sidebar Classification & UI Rendering",
            "## 8. Configuration Governance, Privacy & Test Parity",
        ):
            self.assertIn(section, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
