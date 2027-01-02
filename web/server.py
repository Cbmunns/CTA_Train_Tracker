"""Zero-dependency local HTTP server bridging the existing Tk-free CTA engine to the Web UI.

Strictly binds to 127.0.0.1 and reuses config/, backend/, and engine/ unchanged:
- Hard rate limiter (<= 30 tx/min, <= 50k tx/day) stays enforced server-side.
- SmoothMotionController advances smoothly in a lightweight background loop.
- Static network geometry is served straight from engine.cta_network/cta_geometry.
"""
from __future__ import annotations

import argparse
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import webbrowser

from backend.cta_api import (
    CTAAPIError,
    CTATrainClient,
    CredentialsError,
    DEFAULT_CREDENTIALS_PATH,
    DEFAULT_POLL_INTERVAL_SECONDS,
    MIN_SAFE_POLL_INTERVAL_SECONDS,
    RateLimitExceededError,
    TrainPosition,
    format_age_timer,
    format_arrival_countdown,
    train_key,
)
from backend.cta_logging import configure_logging, get_logger
from backend.cta_rate_limiter import MAX_TX_PER_DAY, MAX_TX_PER_MINUTE, RateLimiter
from backend.cta_simulator import CTATrainSimulator
from backend.cta_time import chicago_now, seconds_between
from config import cta_config as cfg
from config import cta_internals_config as icfg
from engine.cta_bunching import (
    BunchingTracker,
    MovementTracker,
    age_color,
    classify_train_tag,
    compute_station_next_trains,
    format_edge_label,
    format_train_label,
    format_train_pair_label,
    is_train_due,
)
from engine.cta_data import (
    ALL_ROUTE_CODES,
    CHICAGO_RIVER_LINES,
    COMPACT_STATION_NAMES,
    CTA_LINES,
    DISPLAY_TRACK_SEQUENCES,
    GEO_LABELS,
    LAKE_MICHIGAN_POLYGON,
    LOOP_LABEL_SIDE,
    LOOP_ONE_WAY_ARROWS,
    MAP_LAT_MAX,
    MAP_LAT_MIN,
    MAP_LON_MAX,
    MAP_LON_MIN,
    STATIONS,
    STATION_BY_ID,
    compute_corridor_lanes,
    get_real_edge_bearing,
    get_real_edge_display_points,
    infer_track_direction_sign,
    match_train_to_real_segment,
    project_train_to_screen_lane,
)
from engine.cta_motion import SmoothMotionController, SmoothMotionResult, format_smooth_offset

_log = get_logger("web")
_STATIC_DIR = Path(__file__).resolve().parent / "static"
_MIME_TYPES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}
POLL_MIN = int(math.ceil(MIN_SAFE_POLL_INTERVAL_SECONDS))
POLL_MAX = int(DEFAULT_POLL_INTERVAL_SECONDS)


_MAP_W, _MAP_H = 1000.0, 1000.0
_MAP_PAD_X, _MAP_PAD_Y = 70.0, 60.0
_REF_SCALE = min(
    (_MAP_W - _MAP_PAD_X * 2) / ((MAP_LON_MAX - MAP_LON_MIN) * icfg.CHICAGO_COS_LAT),
    (_MAP_H - _MAP_PAD_Y * 2) / (MAP_LAT_MAX - MAP_LAT_MIN),
)
_REF_CX = (MAP_LON_MIN + MAP_LON_MAX) * 0.5
_REF_CY = (MAP_LAT_MIN + MAP_LAT_MAX) * 0.5


def _ref_proj(lat: float, lon: float) -> Tuple[float, float]:
    """Project WGS84 lat/lon into canonical 1000x1000 SVG world space."""
    return (
        _MAP_W * 0.5 + (lon - _REF_CX) * icfg.CHICAGO_COS_LAT * _REF_SCALE,
        _MAP_H * 0.5 - (lat - _REF_CY) * _REF_SCALE,
    )


# Precompute exact non-crossing rounded corridor lanes once using engine.cta_geometry.
_WORLD_POLYS, _WORLD_STA_POS, _ = compute_corridor_lanes(
    ALL_ROUTE_CODES, _ref_proj, lane_gap_px=7.2, corner_radius_px=18.0
)


def _polyline_mid_and_normal(pts: List[Tuple[float, float]]) -> Optional[List[float]]:
    if len(pts) < 2:
        return None
    lens = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
    tot = sum(lens)
    if tot < 1e-6:
        return None
    acc, half = 0.0, tot * 0.5
    for i, sl in enumerate(lens):
        if acc + sl >= half or i == len(lens) - 1:
            p0, p1 = pts[i], pts[i + 1]
            t = 0.0 if sl < 1e-6 else (half - acc) / sl
            ux, uy = (p1[0] - p0[0]) / max(sl, 1e-6), (p1[1] - p0[1]) / max(sl, 1e-6)
            nx, ny = -uy, ux
            if ny > 0.25 or (abs(ny) <= 0.25 and nx < 0.0):
                nx, ny = -nx, -ny
            return [round(p0[0] + (p1[0] - p0[0]) * t, 2), round(p0[1] + (p1[1] - p0[1]) * t, 2), round(nx, 3), round(ny, 3)]
        acc += sl
    return None


def _build_loop_arrows() -> List[Dict[str, Any]]:
    arrows = []
    for code, pairs in LOOP_ONE_WAY_ARROWS.items():
        pls = _WORLD_POLYS.get(code)
        seqs = DISPLAY_TRACK_SEQUENCES.get(code)
        if not pls or not seqs:
            continue
        seq = seqs[0]
        rpts = getattr(pls[0], "raw_points", pls[0])
        if len(rpts) != len(seq):
            continue
        for a, b in pairs:
            for i in range(len(seq) - 1):
                if seq[i] == a and seq[i + 1] == b:
                    (x1, y1), (x2, y2) = rpts[i], rpts[i + 1]
                    dx, dy = x2 - x1, y2 - y1
                    sl = math.hypot(dx, dy)
                    if sl < 4.0:
                        break
                    ang = math.degrees(math.atan2(dy, dx))
                    for t in ((0.38, 0.62) if sl > 28.0 else (0.5,)):
                        arrows.append({"route": code, "x": round(x1 + dx * t, 2), "y": round(y1 + dy * t, 2), "angle": round(ang, 1)})
                    break
    return arrows


def build_network_payload() -> Dict[str, Any]:
    """Export precomputed rounded SVG track geometry and static CTA data from engine/."""
    loop_fx, loop_fy = _ref_proj(cfg.LOOP_FOCUS_LAT, cfg.LOOP_FOCUS_LON)
    tracks_svg: Dict[str, List[List[List[float]]]] = {
        code: [
            [[round(px, 2), round(py, 2)] for px, py in (sp.drawable_points() if hasattr(sp, "drawable_points") else sp)]
            for sp in _WORLD_POLYS[code]
        ]
        for code in ALL_ROUTE_CODES
        if code in _WORLD_POLYS
    }
    transfer_links = []
    jb = _WORLD_STA_POS.get("40070", {}).get("blue")
    jr = _WORLD_STA_POS.get("40560", {}).get("red")
    if jb and jr:
        transfer_links.append({"kind": "solid", "points": [[round(jb[0], 2), round(jb[1], 2)], [round(jr[0], 2), round(jr[1], 2)]]})
    wb = _WORLD_STA_POS.get("40370", {}).get("blue")
    lr = _WORLD_STA_POS.get("41660", {}).get("red")
    if wb and lr:
        cx_m, cy_m = (wb[0] + lr[0]) * 0.5, (wb[1] + lr[1]) * 0.5 - 6.0
        pts_q = [[round((1 - t) ** 2 * wb[0] + 2 * (1 - t) * t * cx_m + t * t * lr[0], 2),
                  round((1 - t) ** 2 * wb[1] + 2 * (1 - t) * t * cy_m + t * t * lr[1], 2)]
                 for k in range(9) for t in (k / 8.0,)]
        transfer_links.append({"kind": "dashed", "points": pts_q})

    stations_out = []
    for s in STATIONS:
        pl = _WORLD_STA_POS.get(s.station_id)
        if not pl:
            continue
        pts = [[round(p[0], 2), round(p[1], 2)] for p in pl.values()]
        cx = round(sum(p[0] for p in pts) / len(pts), 2)
        cy = round(sum(p[1] for p in pts) / len(pts), 2)
        ba, bb, bd2 = pts[0], pts[0], -1.0
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                d2 = (pts[i][0] - pts[j][0]) ** 2 + (pts[i][1] - pts[j][1]) ** 2
                if d2 > bd2:
                    ba, bb, bd2 = pts[i], pts[j], d2
        compact = COMPACT_STATION_NAMES.get(s.name) or s.name.split(" (")[0].strip() or s.name
        stations_out.append({
            "id": s.station_id,
            "name": s.name,
            "compact": compact,
            "lines": list(s.lines),
            "is_terminal": s.is_terminal,
            "is_transfer": s.is_transfer,
            "loop_side": LOOP_LABEL_SIDE.get(s.station_id),
            "x": cx,
            "y": cy,
            "pa": ba,
            "pb": bb,
            "span": round(math.sqrt(max(0.0, bd2)), 2),
        })

    return {
        "world": {"w": _MAP_W, "h": _MAP_H, "loop_x": round(loop_fx, 2), "loop_y": round(loop_fy, 2), "loop_zoom": cfg.LOOP_FOCUS_ZOOM},
        "route_order": list(ALL_ROUTE_CODES),
        "draw_order": list(icfg.TRACK_DRAW_ORDER),
        "lines": {
            code: {
                "code": line.code,
                "name": line.name,
                "short": line.short_name,
                "color": line.color,
                "text_color": line.text_color,
                "label_color": cfg.LINE_LABEL_TEXT_COLOR.get(code, cfg.COLOR_TEXT_LABEL),
            }
            for code, line in CTA_LINES.items()
        },
        "tracks_svg": tracks_svg,
        "transfer_links": transfer_links,
        "loop_arrows": _build_loop_arrows(),
        "stations": stations_out,
        "lake_polygon": [[round(p[0], 2), round(p[1], 2)] for lat, lon in LAKE_MICHIGAN_POLYGON for p in (_ref_proj(lat, lon),)],
        "river_lines": [[[round(p[0], 2), round(p[1], 2)] for lat, lon in seg for p in (_ref_proj(lat, lon),)] for seg in CHICAGO_RIVER_LINES],
        "geo_labels": [
            {"text": t, "x": round(_ref_proj(la, lo)[0], 2), "y": round(_ref_proj(la, lo)[1], 2), "size": sz}
            for t, la, lo, sz in GEO_LABELS
        ],
        "thresholds": {
            "due_sec": cfg.DUE_THRESHOLD_SECONDS,
            "aging_sec": cfg.AGE_AGING_SECONDS,
            "stale_sec": cfg.AGE_STALE_SECONDS,
            "counter_min_zoom": 2.0,
            "loop_arrows_min_zoom": cfg.LOOP_ARROWS_MIN_ZOOM,
            "poll_min": POLL_MIN,
            "poll_max": POLL_MAX,
        },
        "colors": {
            "fresh": cfg.COLOR_FRESH,
            "aging": cfg.COLOR_AGING,
            "stale": cfg.COLOR_STALE,
            "delayed": cfg.COLOR_DELAYED,
            "holding": cfg.COLOR_HOLDING,
            "bunching": cfg.COLOR_BUNCHING,
            "nearest_ring": cfg.COLOR_NEAREST_STATION_RING,
            "next_ring": cfg.COLOR_NEXT_STATION_RING,
        },
    }


class CTAWebState:
    """Thread-safe server-side controller coordinating polling, tracking, and Smooth kinematics."""

    def __init__(
        self,
        start_simulated: bool = True,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        self._lock = threading.Lock()
        self._sim_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._fetch_in_flight = False
        self._mode_generation = 0

        self.simulation_mode = bool(start_simulated)
        self.polling_active = True
        self.poll_interval = max(MIN_SAFE_POLL_INTERVAL_SECONDS, float(poll_interval_seconds))
        self.smooth_mode = False
        self.show_bunching = True

        self.rate_limiter = RateLimiter(max_per_minute=MAX_TX_PER_MINUTE, max_per_day=MAX_TX_PER_DAY)
        self.api_client = CTATrainClient(rate_limiter=self.rate_limiter)
        self.simulator = CTATrainSimulator()
        self.sim_rate_limiter = RateLimiter(
            max_per_minute=MAX_TX_PER_MINUTE, max_per_day=MAX_TX_PER_DAY, persist_state=False
        )
        self.sim_client = CTATrainClient(
            rate_limiter=self.sim_rate_limiter,
            api_key="SIMULATION_ONLY_KEY",
            transport=self._simulation_transport,
        )

        self.trains: List[TrainPosition] = []
        self._seg_cache: Dict[Tuple, Tuple[int, int, float, float]] = {}
        self.movement_tracker = MovementTracker()
        self.bunching_tracker = BunchingTracker()
        self.motion_ctrl = SmoothMotionController()
        self.smooth_results: Dict[str, SmoothMotionResult] = {}
        self.last_response_ts: Optional[datetime] = None
        self.last_poll_started_mono: Optional[float] = None
        self.next_poll_at = time.monotonic() + 0.05
        self.rate_limit_until_mono = 0.0
        self.last_anim_mono = time.monotonic()
        self.status_message = "Initializing..."
        self.status_is_error = False

        if not self.simulation_mode and not DEFAULT_CREDENTIALS_PATH.exists():
            self.status_message = "credentials.py missing — switch to Simulation Mode or add credentials.py"
            self.status_is_error = True

        self._bg_thread = threading.Thread(target=self._loop, daemon=True, name="cta-web-loop")
        self._bg_thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _simulation_transport(self, _url: str, _timeout: float) -> str:
        now = chicago_now()
        with self._sim_lock:
            self.simulator.advance(elapsed_seconds=self.poll_interval, now=now)
            return self.simulator.build_ctatt_json(now=now)

    def _get_cached_seg_match(self, tr: TrainPosition) -> Tuple[int, int, float, float]:
        obs_hdg = self.movement_tracker.observed_heading(train_key(tr))
        ck = (tr.route_code, tr.lat, tr.lon, tr.heading, tr.tr_dr, tr.next_station_id,
              None if obs_hdg is None else round(obs_hdg, 1))
        match = self._seg_cache.get(ck)
        if match is None:
            si, ei, t, hdg = match_train_to_real_segment(tr.lat, tr.lon, tr.route_code, tr.heading)
            ds = infer_track_direction_sign(
                tr.route_code, si, ei, hdg,
                tr_dr=tr.tr_dr, next_station_id=tr.next_station_id, observed_heading_deg=obs_hdg,
            )
            fwd = get_real_edge_bearing(tr.route_code, si, ei)
            if fwd is not None:
                hdg = fwd if ds >= 0 else (fwd + 180.0) % 360.0
            match = self._seg_cache[ck] = (si, ei, t, hdg)
        return match

    def _loop(self) -> None:
        # Initial synchronous seed in simulation mode so first paint is instant
        if self.simulation_mode:
            self._trigger_fetch()
        while not self._stop_event.is_set():
            now_mono = time.monotonic()
            now = chicago_now()
            should_fetch = False
            with self._lock:
                if self.polling_active and not self._fetch_in_flight and now_mono >= self.next_poll_at:
                    should_fetch = True
                if self.trains:
                    dt = max(0.0, now_mono - self.last_anim_mono)
                    self.last_anim_mono = now_mono
                    self.smooth_results = self.motion_ctrl.advance_by(dt, now)
                else:
                    self.last_anim_mono = now_mono
                sleep_s = 0.06 if self.smooth_mode else 0.25
            if should_fetch:
                self._trigger_fetch()
            self._stop_event.wait(sleep_s)

    def _trigger_fetch(self) -> None:
        with self._lock:
            if self._fetch_in_flight:
                return
            if not self.simulation_mode and not self.api_client.credentials_path.exists():
                self.status_message = "credentials.py missing — switch to Simulation or add credentials.py"
                self.status_is_error = True
                self.next_poll_at = time.monotonic() + self.poll_interval
                return
            gen = self._mode_generation
            is_sim = self.simulation_mode
            self._fetch_in_flight = True
            now_mono = time.monotonic()
            self.last_poll_started_mono = now_mono
            self.next_poll_at = max(now_mono + self.poll_interval, self.rate_limit_until_mono)
            client = self.sim_client if is_sim else self.api_client

        def _worker() -> None:
            cur_now = chicago_now()
            try:
                res = client.fetch_train_positions(wait_for_slot=False)
                with self._lock:
                    if gen != self._mode_generation:
                        return
                    self.trains = res.trains
                    self._seg_cache.clear()
                    obs = res.response_timestamp or cur_now
                    self.last_response_ts = obs
                    self.movement_tracker.update(self.trains, obs)
                    self.bunching_tracker.update(self.trains, self._get_cached_seg_match)
                    self.motion_ctrl.sync_trains(
                        self.trains, cur_now, False,
                        movement_now=obs,
                        observed_headings=self.movement_tracker.observed_headings(),
                    )
                    self.smooth_results = self.motion_ctrl.snapshot_results()
                    sched = f", skipped {res.skipped_scheduled_count} scheduled" if res.skipped_scheduled_count else ""
                    self.status_message = (
                        f"{'Simulated' if is_sim else 'Live'} update {obs:%H:%M:%S} · "
                        f"{len(self.trains)} live trains (1 API tx{sched})"
                    )
                    self.status_is_error = False
            except RateLimitExceededError as exc:
                with self._lock:
                    if gen != self._mode_generation:
                        return
                    backoff = time.monotonic() + max(1.0, exc.retry_after_seconds)
                    self.rate_limit_until_mono = max(self.rate_limit_until_mono, backoff)
                    self.next_poll_at = max(self.next_poll_at, self.rate_limit_until_mono)
                    self.status_message = f"Rate limit guard: {exc}"
                    self.status_is_error = True
            except (CredentialsError, CTAAPIError) as exc:
                with self._lock:
                    if gen != self._mode_generation:
                        return
                    self.status_message = str(exc)
                    self.status_is_error = True
            except Exception as exc:
                _log.exception("Web poll worker error")
                with self._lock:
                    if gen != self._mode_generation:
                        return
                    self.status_message = f"Unexpected error: {exc}"
                    self.status_is_error = True
            finally:
                with self._lock:
                    if gen == self._mode_generation:
                        self._fetch_in_flight = False

        threading.Thread(target=_worker, daemon=True, name="cta-web-poll").start()

    def apply_control(self, action: str, value: Any = None) -> Dict[str, Any]:
        fetch_now = False
        with self._lock:
            if action == "toggle_mode":
                self.simulation_mode = not self.simulation_mode
                self._mode_generation += 1
                self._fetch_in_flight = False
                self.trains = []
                self._seg_cache.clear()
                self.last_response_ts = None
                self.movement_tracker.clear()
                self.bunching_tracker.reset_all()
                self.motion_ctrl.reset()
                self.smooth_results = {}
                self.rate_limit_until_mono = 0.0
                self.last_poll_started_mono = None
                self.next_poll_at = time.monotonic()
                self.status_is_error = False
                self.status_message = "Switched to Simulation Mode." if self.simulation_mode else "Switched to Live CTA API Mode."
                fetch_now = True
            elif action == "refresh":
                fetch_now = True
            elif action == "toggle_polling":
                self.polling_active = not self.polling_active
                if self.polling_active:
                    self.next_poll_at = time.monotonic() + 0.05
            elif action == "set_poll_interval":
                try:
                    sec = max(POLL_MIN, min(POLL_MAX, int(round(float(value)))))
                except (TypeError, ValueError):
                    sec = int(round(self.poll_interval))
                self.poll_interval = float(sec)
                nm = time.monotonic()
                if self.last_poll_started_mono is not None:
                    target = min(max(nm, self.last_poll_started_mono + self.poll_interval), nm + self.poll_interval)
                else:
                    target = min(self.next_poll_at, nm + self.poll_interval)
                self.next_poll_at = max(target, self.rate_limit_until_mono)
            elif action == "toggle_smooth":
                self.smooth_mode = not self.smooth_mode
            elif action == "toggle_bunching":
                self.show_bunching = not self.show_bunching
            elif action == "reset_bunching_counts":
                self.bunching_tracker.reset_counts()
        if fetch_now:
            self._trigger_fetch()
        return self.build_state_payload()

    def build_state_payload(self) -> Dict[str, Any]:
        now = chicago_now()
        with self._lock:
            limiter = self.sim_rate_limiter if self.simulation_mode else self.rate_limiter
            snap = limiter.snapshot()
            next_s = max(0, int(round(self.next_poll_at - time.monotonic())))
            trains_out: List[Dict[str, Any]] = []
            due_cnt = 0
            delayed_cnt = 0

            for tr in self.trains:
                k = train_key(tr)
                moved_ts = self.movement_tracker.last_moved_ts(k)
                age_txt, age_sec = format_age_timer(moved_ts, now)
                prdt_age_txt, _ = format_age_timer(tr.prediction_time, now)
                eta_full = format_arrival_countdown(tr.arrival_time, now, tr.is_approaching, tr.is_delayed)
                eta_sec = seconds_between(tr.arrival_time, now) if tr.arrival_time is not None else (0.0 if tr.is_approaching else 99999.0)
                due_flag = is_train_due(tr, now)
                if due_flag:
                    due_cnt += 1
                if tr.is_delayed:
                    delayed_cnt += 1

                sm = self.smooth_results.get(k) if self.smooth_mode else None
                if sm is not None:
                    seg_idx, edge_idx, t, hdg = sm.seg_idx, sm.edge_idx, sm.t, sm.heading_deg
                    is_holding = sm.holding_station_id is not None
                    smooth_info = {
                        "speed_mph": round(sm.speed_mph, 1),
                        "phase": sm.phase,
                        "holding_name": sm.holding_station_name,
                        "offset": format_smooth_offset(sm.offset_from_true_miles),
                    }
                else:
                    seg_idx, edge_idx, t, hdg = self._get_cached_seg_match(tr)
                    is_holding = False
                    smooth_info = None

                wx, wy, lane_hdg = project_train_to_screen_lane(
                    tr.lat, tr.lon, tr.route_code, tr.heading,
                    _WORLD_POLYS, _ref_proj, cached_match=(seg_idx, edge_idx, t, hdg),
                )
                trains_out.append({
                    "key": k,
                    "run": tr.run_number,
                    "route": tr.route_code,
                    "line_name": tr.line_name,
                    "line_short": CTA_LINES[tr.route_code].short_name,
                    "line_color": tr.line_color,
                    "text_color": tr.text_color,
                    "dir_label": tr.direction_label,
                    "dest_name": tr.dest_name,
                    "nearest_id": tr.nearest_station_id,
                    "nearest_name": tr.nearest_station_name,
                    "nearest_mi": round(tr.nearest_station_miles, 2),
                    "next_id": tr.next_station_id,
                    "next_name": tr.next_station_name,
                    "eta_label": eta_full,
                    "eta_sec": round(eta_sec, 1),
                    "is_due": due_flag,
                    "is_approaching": tr.is_approaching,
                    "is_delayed": tr.is_delayed,
                    "is_holding": is_holding,
                    "age_label": age_txt,
                    "age_sec": age_sec,
                    "age_color": age_color(age_sec),
                    "tag": classify_train_tag(tr, now, age_sec),
                    "prdt_label": tr.prediction_time.strftime("%H:%M:%S") if tr.prediction_time else "N/A",
                    "prdt_age": prdt_age_txt,
                    "moved_label": self.movement_tracker.format_last_moved(k, now),
                    "heading_raw": int(round(tr.heading)),
                    "x": round(wx, 2),
                    "y": round(wy, 2),
                    "heading": round(lane_hdg, 1),
                    "smooth": smooth_info,
                })

            active_edges = []
            for de, ref in self.bunching_tracker.active_edges.items():
                epts = get_real_edge_display_points(ref[0], ref[1], ref[2], _WORLD_POLYS)
                active_edges.append({
                    "route": de[0], "from": de[1], "to": de[2],
                    "label": format_edge_label(de),
                    "points": [[round(p[0], 2), round(p[1], 2)] for p in epts],
                    "mid": _polyline_mid_and_normal(epts),
                })
            edge_log = [
                {
                    "route": de[0], "from": de[1], "to": de[2],
                    "label": format_edge_label(de),
                    "active": de in self.bunching_tracker.active_edges,
                    "count": cnt,
                }
                for de, cnt in sorted(
                    self.bunching_tracker.edge_counts.items(),
                    key=lambda kv: (0 if kv[0] in self.bunching_tracker.active_edges else 1, -kv[1], kv[0]),
                )
            ]
            pair_log = [
                {
                    "fwd": pair[0], "rear": pair[1],
                    "label": format_train_pair_label(pair),
                    "count": cnt,
                    "last_edge": list(self.bunching_tracker.pair_last_edge[pair]) if pair in self.bunching_tracker.pair_last_edge else None,
                }
                for pair, cnt in sorted(self.bunching_tracker.train_pair_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            ]

            return {
                "simulation_mode": self.simulation_mode,
                "polling_active": self.polling_active,
                "poll_interval": int(round(self.poll_interval)),
                "smooth_mode": self.smooth_mode,
                "show_bunching": self.show_bunching,
                "status_message": self.status_message,
                "status_is_error": self.status_is_error,
                "api_ts": self.last_response_ts.strftime("%H:%M:%S") if self.last_response_ts else "N/A",
                "rate_limit": {
                    "tx_1m": snap.tx_last_minute,
                    "max_1m": snap.max_per_minute,
                    "tx_day": snap.tx_today,
                    "max_day": snap.max_per_day,
                    "next_poll_s": next_s,
                },
                "kpis": {
                    "active": len(trains_out),
                    "due": due_cnt,
                    "bunching": len(active_edges),
                    "delayed": delayed_cnt,
                    "edge_events": sum(self.bunching_tracker.edge_counts.values()),
                    "pair_events": len(self.bunching_tracker.train_pair_counts),
                },
                "trains": trains_out,
                "bunched_edges": active_edges,
                "bunching_log": {"edges": edge_log, "pairs": pair_log},
            }

    def build_station_payload(self, station_id: str) -> Optional[Dict[str, Any]]:
        sta = STATION_BY_ID.get(station_id)
        if sta is None:
            return None
        now = chicago_now()
        with self._lock:
            arrivals = compute_station_next_trains(
                station_id, self.trains, self._get_cached_seg_match, now, per_direction=3
            )
        dirs_out = []
        for bk in ("1", "5"):
            entries = arrivals.get(bk, [])
            cardinals = list(dict.fromkeys(
                CTA_LINES[r].dir1_label if bk == "1" else CTA_LINES[r].dir5_label
                for r in sta.lines if r in CTA_LINES
            ))
            items = []
            for e in entries:
                tr = e.train
                sec = max(0, int(round(e.eta_seconds)))
                if e.is_exact_eta:
                    eta_txt = "Due" if sec <= 0 else (f"Due ({sec}s)" if (tr.is_approaching or sec <= cfg.DUE_THRESHOLD_SECONDS) else (f"{sec}s" if sec < 60 else f"{sec // 60}m {sec % 60:02d}s"))
                else:
                    eta_txt = f"~{sec}s" if sec < 60 else f"~{max(1, int(round(sec / 60.0)))}m"
                items.append({
                    "key": train_key(tr),
                    "run": tr.run_number,
                    "line_short": CTA_LINES[tr.route_code].short_name,
                    "line_color": tr.line_color,
                    "dest": tr.dest_name,
                    "eta": f"{eta_txt}, Dly" if tr.is_delayed else eta_txt,
                    "is_due": e.is_exact_eta and (tr.is_approaching or sec <= cfg.DUE_THRESHOLD_SECONDS),
                    "is_delayed": tr.is_delayed,
                })
            dirs_out.append({"dir": "/".join(cardinals) or f"Dir {bk}", "trains": items})
        return {
            "id": sta.station_id,
            "name": sta.name,
            "lines": [{"code": r, "short": CTA_LINES[r].short_name, "color": CTA_LINES[r].color, "text_color": CTA_LINES[r].text_color}
                      for r in sta.lines if r in CTA_LINES],
            "directions": dirs_out,
        }


def _make_handler(app_state: CTAWebState, network_json: bytes):
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            pass

        def _send_bytes(self, data: bytes, ctype: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, obj: Any, status: int = 200) -> None:
            self._send_bytes(json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8", status)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in _MIME_TYPES:
                fname, ctype = _MIME_TYPES[path]
                fpath = _STATIC_DIR / fname
                if fpath.exists():
                    self._send_bytes(fpath.read_bytes(), ctype)
                    return
                self._send_json({"error": "missing static asset"}, HTTPStatus.NOT_FOUND)
                return
            if path == "/api/network":
                self._send_bytes(network_json, "application/json; charset=utf-8")
                return
            if path == "/api/state":
                self._send_json(app_state.build_state_payload())
                return
            if path.startswith("/api/station/"):
                sid = path.removeprefix("/api/station/").strip()
                payload = app_state.build_station_payload(sid)
                if payload is None:
                    self._send_json({"error": "unknown station"}, HTTPStatus.NOT_FOUND)
                else:
                    self._send_json(payload)
                return
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path != "/api/control":
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            except ValueError:
                self._send_json({"error": "invalid json"}, HTTPStatus.BAD_REQUEST)
                return
            state = app_state.apply_control(str(body.get("action", "")), body.get("value"))
            self._send_json(state)

    return _Handler


def _open_app_window(url: str) -> None:
    """Open url in standalone Edge/Chrome --app mode window when available, else default browser."""
    for exe in ("msedge", "chrome", "chromium"):
        bin_path = shutil.which(exe)
        if bin_path:
            try:
                subprocess.Popen([bin_path, f"--app={url}", "--window-size=1480,900"])
                return
            except OSError:
                pass
    webbrowser.open(url)


def create_server(
    start_simulated: bool = True,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    port: int = 0,
) -> Tuple[ThreadingHTTPServer, CTAWebState]:
    network_json = json.dumps(build_network_payload()).encode("utf-8")
    state = CTAWebState(start_simulated=start_simulated, poll_interval_seconds=poll_interval_seconds)
    server = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(state, network_json))
    return server, state


def main() -> None:
    ap = argparse.ArgumentParser(description="CTA 'L' Active Train Map — Modern Glass Web UI")
    ap.add_argument("--simulate", action="store_true", help="Start in Simulation Mode (no API key needed).")
    ap.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS, help="Polling interval (s, >= 2.0).")
    ap.add_argument("--port", type=int, default=0, help="Localhost port (default: random free port).")
    ap.add_argument("--no-browser", action="store_true", help="Do not automatically open the app window.")
    ap.add_argument("--verbose", action="store_true", help="Enable DEBUG logging.")
    args = ap.parse_args()
    configure_logging(verbose=args.verbose)

    server, state = create_server(
        start_simulated=args.simulate,
        poll_interval_seconds=args.poll_seconds,
        port=args.port,
    )
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"CTA 'L' Active Train Map Web UI running at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.25, lambda: _open_app_window(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.stop()
        server.server_close()


if __name__ == "__main__":
    main()
