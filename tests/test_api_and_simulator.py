"""Tests for credentials loading, CTA API client, JSON parser, timers, and simulator."""

from __future__ import annotations

from datetime import datetime, timedelta
import http.client
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

from backend.cta_api import (
    CTAAPIError,
    CTATrainClient,
    CredentialsError,
    default_http_transport,
    format_age_timer,
    format_arrival_countdown,
    load_api_key,
    parse_cta_timestamp,
    parse_positions_response,
    train_key,
)
from engine.cta_data import ALL_ROUTE_CODES, CTA_LINES
from backend.cta_rate_limiter import RateLimiter
from backend.cta_simulator import CTATrainSimulator
from backend.cta_time import CHICAGO_TZ
from tests._helpers import FakeClock, RecordingTransport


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
        self.assertEqual(len(transport.tx_timestamps), 0)
        self.assertEqual(limiter.snapshot().tx_today, 0)

        res = client.fetch_train_positions(routes=("pnk", "pink", "red"))
        self.assertIn("rt=pink,red", transport.urls[0])
        self.assertEqual(limiter.snapshot().tx_today, 1)
        if res.trains:
            self.assertEqual(train_key(res.trains[0]), f"{res.trains[0].route_code}:{res.trains[0].run_number}")


class TestParserAndSimulator(unittest.TestCase):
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
        self.assertEqual(tr.prediction_time.tzinfo, CHICAGO_TZ)
        self.assertEqual(tr.arrival_time.tzinfo, CHICAGO_TZ)
        self.assertEqual(parse_cta_timestamp("2026-12-28T16:45:00").tzinfo, CHICAGO_TZ)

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

    def test_timers_and_countdown_formatting(self) -> None:
        now = datetime(2026, 12, 28, 16, 45, 30, tzinfo=CHICAGO_TZ)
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

    def test_parser_rejects_nan_corrupt_coords_and_deduplicates_train_keys(self) -> None:
        payload = json.dumps(
            {
                "ctatt": {
                    "tmst": "2026-12-28T16:45:00",
                    "errCd": "0",
                    "route": [
                        {
                            "@name": "red",
                            "train": [
                                {"rn": "901", "lat": "nan", "lon": "-87.6278", "isSch": "0"},
                                {"rn": "902", "lat": "inf", "lon": "-87.6278", "isSch": "0"},
                                {"rn": "903", "lat": "bad", "lon": "-87.6278", "isSch": "0"},
                                {"rn": "904", "lat": "0.0", "lon": "-87.6278", "isSch": "0"},
                                {"rn": "905", "lat": "95.0", "lon": "-87.6278", "isSch": "0"},
                                {
                                    "rn": "801",
                                    "lat": "41.8674",
                                    "lon": "-87.6278",
                                    "prdt": "2026-12-28T16:44:10",
                                    "nextStaId": "41400",
                                    "nextStaNm": "Roosevelt",
                                    "heading": "not-a-num",
                                    "isSch": "0",
                                },
                                {
                                    "rn": "801",
                                    "lat": "41.8740",
                                    "lon": "-87.6278",
                                    "prdt": "2026-12-28T16:44:50",
                                    "nextStaId": "40560",
                                    "nextStaNm": "Jackson",
                                    "heading": "0",
                                    "isSch": "0",
                                },
                            ],
                        }
                    ],
                }
            }
        )
        res = parse_positions_response(payload)
        self.assertEqual([t.run_number for t in res.trains], ["801"])
        self.assertEqual(res.trains[0].next_station_name, "Jackson")
        self.assertAlmostEqual(res.trains[0].lat, 41.8740, places=4)

    def test_default_http_transport_wraps_network_errors_without_leaking_key(self) -> None:
        secret_url = "https://lapi.transitchicago.com/api/1.0/ttpositions.aspx?key=TOP_SECRET_777&rt=red"
        for exc in (
            TimeoutError(f"timed out reading {secret_url}"),
            http.client.IncompleteRead(b"partial"),
            OSError(f"connection reset on {secret_url}"),
            HTTPError(secret_url, 503, f"Unavailable ({secret_url})", hdrs=None, fp=None),
        ):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch("backend.cta_api.urlopen", side_effect=exc):
                    with self.assertRaises(CTAAPIError) as ctx:
                        default_http_transport(secret_url, timeout=2.0)
                self.assertNotIn("TOP_SECRET_777", str(ctx.exception))
                self.assertIsNone(ctx.exception.__cause__)
