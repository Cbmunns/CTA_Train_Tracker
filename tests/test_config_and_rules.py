"""Tests for high/low-level config separation, hard API isolation, timezone, logging, and rules doc."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import tempfile
import unittest

from config import cta_config, cta_internals_config
from backend.cta_api import (
    API_SPEC_VERSION,
    DEFAULT_POLL_INTERVAL_SECONDS,
    MIN_SAFE_POLL_INTERVAL_SECONDS,
)
from backend.cta_logging import RedactingFilter, RedactingFormatter, configure_logging, redact_secrets
from backend.cta_rate_limiter import (
    MAX_TX_PER_DAY,
    MAX_TX_PER_MINUTE,
    RATE_LIMIT_SPEC_VERSION,
    RateLimiter,
    WINDOW_SECONDS,
)
from backend.cta_time import CHICAGO_TZ, _USCentralFallbackTz, chicago_now, ensure_chicago_tz, seconds_between

# Parity lock: must match production constants in cta_rate_limiter.py & cta_api.py.
EXPECTED_RATE_LIMIT_SPEC_VERSION = "1.0.0"
EXPECTED_API_SPEC_VERSION = "1.1.0"

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestParityAndConstants(unittest.TestCase):
    def test_spec_versions_match_production(self) -> None:
        self.assertEqual(RATE_LIMIT_SPEC_VERSION, EXPECTED_RATE_LIMIT_SPEC_VERSION)
        self.assertEqual(API_SPEC_VERSION, EXPECTED_API_SPEC_VERSION)

    def test_hard_limits_and_default_polling_cadence(self) -> None:
        self.assertEqual(MAX_TX_PER_MINUTE, 30)
        self.assertEqual(MAX_TX_PER_DAY, 50_000)
        self.assertEqual(WINDOW_SECONDS, 60.0)
        self.assertGreaterEqual(MIN_SAFE_POLL_INTERVAL_SECONDS, 2.0)

        tx_per_min = 60.0 / DEFAULT_POLL_INTERVAL_SECONDS
        tx_per_day = 86_400.0 / DEFAULT_POLL_INTERVAL_SECONDS
        self.assertLessEqual(tx_per_min, 30.0)
        self.assertLessEqual(tx_per_day, 50_000.0)

        # Even at the fastest allowed poll slider setting (2s), steady-state stays within hard caps.
        max_slider_tx_per_min = 60.0 / MIN_SAFE_POLL_INTERVAL_SECONDS
        max_slider_tx_per_day = 86_400.0 / MIN_SAFE_POLL_INTERVAL_SECONDS
        self.assertLessEqual(max_slider_tx_per_min, MAX_TX_PER_MINUTE)
        self.assertLessEqual(max_slider_tx_per_day, MAX_TX_PER_DAY)

    def test_cannot_configure_limits_above_policy(self) -> None:
        with self.assertRaises(ValueError):
            RateLimiter(max_per_minute=31, persist_state=False)
        with self.assertRaises(ValueError):
            RateLimiter(max_per_day=50_001, persist_state=False)
        with self.assertRaises(ValueError):
            RateLimiter(window_seconds=30.0, persist_state=False)


class TestCentralizedConfigAndRules(unittest.TestCase):
    """Validates high/low config separation, cross-module parity, and hard API/key isolation."""

    def test_both_configs_exclude_api_key_and_hard_api_transaction_mechanics(self) -> None:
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
        for mod in (cta_config, cta_internals_config):
            for attr in forbidden_attrs:
                self.assertFalse(
                    hasattr(mod, attr),
                    f"{mod.__name__} must NOT expose API/quota symbol {attr!r}",
                )

            src = Path(mod.__file__).read_text(encoding="utf-8")
            tree = ast.parse(src)
            imported_modules = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported_modules.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported_modules.add(node.module.split(".")[0])
            for forbidden_mod in ("urllib", "credentials", "cta_api", "cta_rate_limiter", "backend"):
                self.assertNotIn(forbidden_mod, imported_modules)

        # High-level and low-level config files should have disjoint constant names.
        high_names = {k for k in vars(cta_config) if k.isupper()}
        low_names = {k for k in vars(cta_internals_config) if k.isupper()}
        self.assertEqual(high_names & low_names, set(), "Duplicate constants across high/low config files")

        # Hard rate limiter must remain completely decoupled from both config files.
        rl_src = (_PROJECT_ROOT / "backend" / "cta_rate_limiter.py").read_text(encoding="utf-8")
        self.assertNotIn("cta_config", rl_src)
        self.assertNotIn("cta_internals_config", rl_src)

    def test_all_modules_reference_centralized_config_values(self) -> None:
        from backend import cta_simulator
        from engine import cta_geometry, cta_labels, cta_motion, cta_network
        from frontend import cta_map_app, cta_widgets

        # Spatial & map bounds parity (high-level + low-level)
        self.assertEqual(cta_geometry.AT_STATION_MILES, cta_config.AT_STATION_MILES)
        self.assertEqual(cta_geometry.MOVEMENT_EPS_DEG, cta_config.MOVEMENT_EPS_DEG)
        self.assertEqual(cta_geometry._CHICAGO_COS_LAT, cta_internals_config.CHICAGO_COS_LAT)
        self.assertEqual(cta_map_app._CHICAGO_COS_LAT, cta_internals_config.CHICAGO_COS_LAT)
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

        # Status colors parity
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
        self.assertEqual(cta_motion.FAR_DELTA_THRESHOLD_MILES, cta_config.FAR_DELTA_THRESHOLD_MILES)
        self.assertEqual(cta_motion.FAR_BEHIND_SPEED_MULTIPLIER, cta_config.FAR_BEHIND_SPEED_MULTIPLIER)
        self.assertEqual(cta_motion.SMOOTH_WARP_STATIONS_GAP, cta_config.SMOOTH_WARP_STATIONS_GAP)
        self.assertEqual(cta_motion.LEAD_PASS_BUFFER_MILES, cta_config.LEAD_PASS_BUFFER_MILES)
        self.assertEqual(cta_motion.MOVE_WINDOW_SECONDS, cta_config.MOVE_WINDOW_SECONDS)
        self.assertEqual(cta_motion.STATION_STOP_EPS_MILES, cta_internals_config.STATION_STOP_EPS_MILES)
        self.assertIs(cta_simulator._DEFAULT_TRAINS_PER_LINE, cta_config.SIM_DEFAULT_TRAINS_PER_LINE)
        self.assertIs(cta_simulator._RUN_START_BY_LINE, cta_config.SIM_RUN_START_BY_LINE)

    def test_rules_and_definitions_doc_covers_all_core_functions(self) -> None:
        rules_path = _PROJECT_ROOT / "docs" / "rules_and_definitions.md"
        self.assertTrue(rules_path.exists(), "docs/rules_and_definitions.md must exist")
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

    def test_chicago_timezone_dst_and_normalization(self) -> None:
        now = chicago_now()
        self.assertIsNotNone(now.tzinfo)

        # Winter CST (-06:00) vs Summer CDT (-05:00)
        winter = datetime(2026, 1, 15, 12, 0, 0, tzinfo=CHICAGO_TZ)
        summer = datetime(2026, 7, 15, 12, 0, 0, tzinfo=CHICAGO_TZ)
        self.assertEqual(winter.utcoffset(), timedelta(hours=-6))
        self.assertEqual(summer.utcoffset(), timedelta(hours=-5))

        # Naive and UTC timestamps compare cleanly via seconds_between()
        naive_chi = datetime(2026, 1, 15, 12, 0, 0)
        utc_same = datetime(2026, 1, 15, 18, 0, 30, tzinfo=timezone.utc)
        self.assertAlmostEqual(seconds_between(utc_same, naive_chi), 30.0, places=3)
        self.assertEqual(ensure_chicago_tz(naive_chi).tzinfo, CHICAGO_TZ)

        # Fallback tzinfo must handle PEP 495 fold and UTC round-trips across both DST transitions.
        fb = _USCentralFallbackTz()
        # Fall-back day: 2026-11-01 (02:00 CDT -> 01:00 CST at 07:00 UTC)
        for h, exp_h, exp_name, exp_fold in (
            (5, 0, "CDT", 0),
            (6, 1, "CDT", 0),
            (7, 1, "CST", 1),
            (8, 2, "CST", 0),
            (9, 3, "CST", 0),
        ):
            u = datetime(2026, 11, 1, h, 30, tzinfo=timezone.utc)
            local = u.astimezone(fb)
            self.assertEqual((local.hour, local.tzname(), local.fold), (exp_h, exp_name, exp_fold))
            self.assertEqual(local.astimezone(timezone.utc), u)

        ambig_cdt = datetime(2026, 11, 1, 1, 30, tzinfo=fb, fold=0)
        ambig_cst = datetime(2026, 11, 1, 1, 30, tzinfo=fb, fold=1)
        self.assertEqual(ambig_cdt.utcoffset(), timedelta(hours=-5))
        self.assertEqual(ambig_cst.utcoffset(), timedelta(hours=-6))

        # Spring-forward day: 2026-03-08 (02:00 CST -> 03:00 CDT at 08:00 UTC)
        for h, exp_h, exp_name in (
            (6, 0, "CST"),
            (7, 1, "CST"),
            (8, 3, "CDT"),
            (9, 4, "CDT"),
        ):
            u = datetime(2026, 3, 8, h, 30, tzinfo=timezone.utc)
            local = u.astimezone(fb)
            self.assertEqual((local.hour, local.tzname(), local.fold), (exp_h, exp_name, 0))
            self.assertEqual(local.astimezone(timezone.utc), u)

    def test_logging_redacts_api_keys_in_messages_and_files(self) -> None:
        raw_url = "https://lapi.transitchicago.com/api/1.0/ttpositions.aspx?key=SUPER_SECRET_999&rt=red"
        scrubbed = redact_secrets(raw_url)
        self.assertNotIn("SUPER_SECRET_999", scrubbed)
        self.assertIn("key=***REDACTED***", scrubbed)

        rec = logging.LogRecord("cta.test", logging.INFO, "", 0, "Request %s (count=%d, dt=%.1f)", (raw_url, 3, 1.5), None)
        self.assertTrue(RedactingFilter().filter(rec))
        msg = rec.getMessage()
        self.assertNotIn("SUPER_SECRET_999", msg)
        self.assertIn("count=3, dt=1.5", msg)

        # Exception arguments and tracebacks must also be redacted.
        exc_arg = RuntimeError(f"Failed fetching {raw_url}")
        rec_exc_arg = logging.LogRecord("cta.test", logging.ERROR, "", 0, "API err: %s", (exc_arg,), None)
        self.assertTrue(RedactingFilter().filter(rec_exc_arg))
        self.assertNotIn("SUPER_SECRET_999", rec_exc_arg.getMessage())
        self.assertIn("key=***REDACTED***", rec_exc_arg.getMessage())

        try:
            raise RuntimeError(f"Boom at {raw_url}")
        except RuntimeError as exc:
            rec_tb = logging.LogRecord(
                "cta.test", logging.ERROR, "", 0, "Worker failed", (), (type(exc), exc, exc.__traceback__)
            )
        formatted_tb = RedactingFormatter("%(levelname)s: %(message)s").format(rec_tb)
        self.assertNotIn("SUPER_SECRET_999", formatted_tb)
        self.assertIn("key=***REDACTED***", formatted_tb)

        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "cta.log"
            logger = configure_logging(verbose=True, log_file=log_path)
            try:
                logger.info("Fetching %s", raw_url)
                logger.error("Failed: %s", RuntimeError(raw_url))
                for h in logger.handlers:
                    h.flush()
                contents = log_path.read_text(encoding="utf-8")
                self.assertNotIn("SUPER_SECRET_999", contents)
                self.assertIn("***REDACTED***", contents)
            finally:
                for h in list(logger.handlers):
                    logger.removeHandler(h)
                    h.close()
                logger.addHandler(logging.NullHandler())
