"""Unit & integration tests for the zero-dependency Web UI server and core refactorings."""

from __future__ import annotations

import json
import threading
import time
import unittest
from urllib.error import HTTPError
import urllib.request

from backend.cta_rate_limiter import MAX_TX_PER_DAY, MAX_TX_PER_MINUTE
from engine.cta_data import project_train_to_screen_lane
from web.server import (
    POLL_MAX,
    POLL_MIN,
    WEB_ZOOM_MAX,
    WEB_ZOOM_MIN,
    build_network_payload,
    create_server,
)


class TestWebServerAPI(unittest.TestCase):
    """End-to-end localhost tests against the simulated Web UI HTTP server."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server, cls.state = create_server(start_simulated=True, poll_interval_seconds=10.0, port=0)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        # Wait briefly for initial simulated train seed
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if cls.state.trains:
                break
            time.sleep(0.02)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.state.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def _get(self, path: str):
        with self.opener.open(f"{self.base_url}{path}", timeout=5) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")

    def _post_json(self, path: str, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.opener.open(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_static_assets_and_not_found(self) -> None:
        for path, mime_sub in (("/", "text/html"), ("/app.css", "text/css"), ("/app.js", "application/javascript")):
            status, body, ctype = self._get(path)
            self.assertEqual(status, 200)
            self.assertIn(mime_sub, ctype)
            self.assertGreater(len(body), 500)

        with self.assertRaises(HTTPError) as ctx:
            self._get("/does-not-exist")
        self.assertEqual(ctx.exception.code, 404)
        ctx.exception.close()

    def test_network_payload_is_lightweight_and_complete(self) -> None:
        status, raw, _ = self._get("/api/network")
        self.assertEqual(status, 200)
        self.assertLess(len(raw), 8192, "/api/network should stay lightweight (no baked world tracks)")
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data, build_network_payload())
        self.assertEqual(len(data["route_order"]), 8)
        self.assertEqual(len(data["lines"]), 8)
        tb = data["world"]["track_bounds"]
        self.assertLess(tb["lat_min"], tb["lat_max"])
        self.assertLess(tb["lon_min"], tb["lon_max"])
        self.assertEqual(data["thresholds"]["zoom_min"], WEB_ZOOM_MIN)
        self.assertEqual(data["thresholds"]["zoom_max"], WEB_ZOOM_MAX)

    def test_atomic_scene_with_state_and_zoom_clamping(self) -> None:
        qs = "w=1480&h=900&lat=41.8798&lon=-87.6298&zoom=7.6&routes=red,blue,brn,g,org,p,pink,y&sta_mode=Auto&include_state=1"
        status, raw, _ = self._get(f"/api/scene?{qs}")
        self.assertEqual(status, 200)
        payload = json.loads(raw.decode("utf-8"))
        self.assertIn("scene", payload)
        self.assertIn("state", payload)
        sc, st = payload["scene"], payload["state"]
        self.assertEqual(sc["line_width"], 6)
        self.assertGreater(len(sc["loop_arrows"]), 0)
        self.assertGreater(len(sc["labels"]), 0)
        self.assertGreater(len(sc["stations"]), 0)
        self.assertGreater(len(st["trains"]), 0)
        self.assertEqual(st["rate_limit"]["max_1m"], MAX_TX_PER_MINUTE)
        self.assertEqual(st["rate_limit"]["max_day"], MAX_TX_PER_DAY)

        # Extreme zoom query values clamp strictly to WEB_ZOOM_MIN..WEB_ZOOM_MAX
        _, raw_hi, _ = self._get("/api/scene?w=800&h=600&zoom=99")
        self.assertEqual(json.loads(raw_hi.decode("utf-8"))["zoom"], WEB_ZOOM_MAX)
        _, raw_lo, _ = self._get("/api/scene?w=800&h=600&zoom=0.1")
        self.assertEqual(json.loads(raw_lo.decode("utf-8"))["zoom"], WEB_ZOOM_MIN)

        # Missing dimensions return 400
        with self.assertRaises(HTTPError) as ctx:
            self._get("/api/scene")
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

    def test_station_arrivals_endpoint(self) -> None:
        status, raw, _ = self._get("/api/station/40190")
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["id"], "40190")
        self.assertEqual(data["name"], "Sox-35th")
        self.assertEqual(len(data["directions"]), 2)

        with self.assertRaises(HTTPError) as ctx:
            self._get("/api/station/999999")
        self.assertEqual(ctx.exception.code, 404)
        ctx.exception.close()

    def test_control_endpoint_toggles_clamping_and_validation(self) -> None:
        status, st = self._post_json("/api/control?w=1000&h=800&zoom=1.0", {"action": "set_poll_interval", "value": 0.1})
        self.assertEqual(status, 200)
        self.assertEqual(st["poll_interval"], POLL_MIN)

        status, st = self._post_json("/api/control", {"action": "set_poll_interval", "value": 999})
        self.assertEqual(status, 200)
        self.assertEqual(st["poll_interval"], POLL_MAX)

        prev_smooth = st["smooth_mode"]
        status, st = self._post_json("/api/control", {"action": "toggle_smooth"})
        self.assertEqual(status, 200)
        self.assertEqual(st["smooth_mode"], not prev_smooth)
        # Restore smooth_mode
        self._post_json("/api/control", {"action": "toggle_smooth"})

        # Invalid JSON returns 400
        req = urllib.request.Request(
            f"{self.base_url}/api/control",
            data=b"{not-valid-json",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as ctx:
            self.opener.open(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

    def test_project_train_out_of_range_cached_segment_does_not_crash(self) -> None:
        fake_polys = {"red": [[(0.0, 0.0), (100.0, 100.0)]]}
        x, y, hdg = project_train_to_screen_lane(
            41.88, -87.63, "red", 180.0,
            fake_polys,
            lambda _la, _lo: (50.0, 50.0),
            cached_match=(99, 0, 0.5, 180.0),
        )
        self.assertIsInstance(x, float)
        self.assertIsInstance(y, float)
        self.assertIsInstance(hdg, float)


if __name__ == "__main__":
    unittest.main()
