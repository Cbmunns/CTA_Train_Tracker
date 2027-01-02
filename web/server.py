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
from urllib.parse import parse_qs, urlparse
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
from engine.cta_labels import (
    LabelLayoutResult,
    StationLabelInput,
    compute_station_label_layout,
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


def _zoom_metrics(zoom: float) -> Tuple[int, float, float]:
    """Return exact main-branch (line_width, lane_gap_px, corner_radius_px) for zoom."""
    line_width = max(
        icfg.LINE_WIDTH_MIN,
        min(
            icfg.LINE_WIDTH_MAX,
            int(round(icfg.LINE_WIDTH_BASE + icfg.LINE_WIDTH_ZOOM_SLOPE * min(icfg.LINE_WIDTH_ZOOM_CAP, zoom))),
        ),
    )
    lane_gap_px = float(line_width) + (
        icfg.LANE_GAP_LOW_ZOOM_PAD_PX if zoom < icfg.LANE_GAP_ZOOM_THRESHOLD else icfg.LANE_GAP_HIGH_ZOOM_PAD_PX
    )
    corner_radius_px = max(
        icfg.CORNER_RADIUS_MIN_PX,
        min(icfg.CORNER_RADIUS_MAX_PX, icfg.CORNER_RADIUS_BASE_PX + zoom * icfg.CORNER_RADIUS_ZOOM_SLOPE),
    )
    return line_width, lane_gap_px, corner_radius_px


def _make_viewport_projector(w: float, h: float, c_lat: float, c_lon: float, zoom: float):
    """Exact MapViewport projection closure matching frontend/cta_renderer.py."""
    cw, ch = max(200.0, float(w)), max(200.0, float(h))
    lon_span = (MAP_LON_MAX - MAP_LON_MIN) * icfg.CHICAGO_COS_LAT
    lat_span = MAP_LAT_MAX - MAP_LAT_MIN
    base_scale = min((cw - icfg.MAP_FIT_PAD_X_PX) / lon_span, (ch - icfg.MAP_FIT_PAD_Y_PX) / lat_span)
    scale = base_scale * zoom
    lon_scale = icfg.CHICAGO_COS_LAT * scale
    half_w, half_h = cw * 0.5, ch * 0.5

    def _proj(lat: float, lon: float) -> Tuple[float, float]:
        return (half_w + (lon - c_lon) * lon_scale, half_h - (lat - c_lat) * scale)

    return _proj, scale, lon_scale


def _measure_label_text(text: str, size_pt: int, bold: bool) -> Tuple[float, float]:
    """Fast font metric estimator matching browser Inter/Segoe UI at 96 dpi."""
    px = size_pt * 1.33
    avg = 0.59 if bold else 0.55
    w = 0.0
    for ch in text:
        if ch in "ilIj.,:;|!' ":
            w += px * 0.30
        elif ch in "mwMW—–":
            w += px * 0.86
        elif ch.isupper():
            w += px * (0.68 if bold else 0.64)
        else:
            w += px * avg
    return w + 2.0, px * 1.24


def _station_capsule_endpoints(pts: List[Tuple[float, float]]) -> Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float]]:
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    if len(pts) == 1:
        return pts[0], pts[0], pts[0]
    best_a, best_b, best_d2 = pts[0], pts[1], -1.0
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            d2 = (pts[i][0] - pts[j][0]) ** 2 + (pts[i][1] - pts[j][1]) ** 2
            if d2 > best_d2:
                best_d2, best_a, best_b = d2, pts[i], pts[j]
    return best_a, best_b, (cx, cy)


def _compute_screen_scene(
    w: int,
    h: int,
    c_lat: float,
    c_lon: float,
    zoom: float,
    visible_routes: Tuple[str, ...],
    sta_mode: str,
) -> Tuple[Dict[str, Any], Dict[str, List[List[Tuple[float, float]]]], Any]:
    """Compute exact main-branch screen-space tracks, transfers, Loop arrows, and labels."""
    proj, scale, lon_scale = _make_viewport_projector(w, h, c_lat, c_lon, zoom)
    line_width, lane_gap_px, corner_radius_px = _zoom_metrics(zoom)
    route_polys, station_line_pos, _ = compute_corridor_lanes(
        visible_routes=visible_routes,
        geo_to_screen=proj,
        lane_gap_px=lane_gap_px,
        corner_radius_px=corner_radius_px,
    )

    tracks: Dict[str, List[List[List[float]]]] = {}
    for code in icfg.TRACK_DRAW_ORDER:
        if code not in route_polys:
            continue
        segs = []
        for sp in route_polys[code]:
            pts = sp.drawable_points() if hasattr(sp, "drawable_points") else sp
            if len(pts) >= 2:
                segs.append([[round(px, 2), round(py, 2)] for px, py in pts])
        if segs:
            tracks[code] = segs

    # Exact main-branch one-way Loop direction chevrons
    loop_arrows = []
    if zoom >= cfg.LOOP_ARROWS_MIN_ZOOM:
        chev_size = max(2.4, min(4.2, line_width * 0.62))
        stroke_w = max(1.3, chev_size * 0.36)
        for code, pairs in LOOP_ONE_WAY_ARROWS.items():
            pls = route_polys.get(code)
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
                        if sl < icfg.LOOP_ARROW_MIN_SEG_LEN_PX:
                            break
                        ang = math.degrees(math.atan2(dy, dx))
                        fracs = (0.38, 0.62) if sl > icfg.LOOP_ARROW_DOUBLE_SEG_LEN_PX else (0.5,)
                        for t in fracs:
                            loop_arrows.append({
                                "route": code,
                                "x": round(x1 + dx * t, 2),
                                "y": round(y1 + dy * t, 2),
                                "angle": round(ang, 1),
                                "size": round(chev_size, 2),
                                "sw": round(stroke_w, 2),
                            })
                        break

    # Exact main-branch Loop Red <-> Blue pedestrian links
    transfer_links = []
    if "red" in visible_routes and "blue" in visible_routes:
        jb = station_line_pos.get("40070", {}).get("blue")
        jr = station_line_pos.get("40560", {}).get("red")
        if jb and jr and math.hypot(jr[0] - jb[0], jr[1] - jb[1]) >= 8.0:
            transfer_links.append({
                "kind": "solid",
                "sw": round(max(1.8, line_width * 0.36), 2),
                "points": [[round(jb[0], 2), round(jb[1], 2)], [round(jr[0], 2), round(jr[1], 2)]],
            })
        wb = station_line_pos.get("40370", {}).get("blue")
        lr = station_line_pos.get("41660", {}).get("red")
        if wb and lr and math.hypot(lr[0] - wb[0], lr[1] - wb[1]) >= 12.0:
            cx_m, cy_m = (wb[0] + lr[0]) * 0.5, (wb[1] + lr[1]) * 0.5 - 6.0
            pts_q = [
                [round((1 - t) ** 2 * wb[0] + 2 * (1 - t) * t * cx_m + t * t * lr[0], 2),
                 round((1 - t) ** 2 * wb[1] + 2 * (1 - t) * t * cy_m + t * t * lr[1], 2)]
                for k in range(7) for t in (k / 6.0,)
            ]
            transfer_links.append({
                "kind": "dashed",
                "sw": round(max(1.4, line_width * 0.30), 2),
                "points": pts_q,
            })

    # Exact main-branch station nodes & transfer pills
    node_r = max(
        icfg.STATION_NODE_RADIUS_MIN_PX,
        min(icfg.STATION_NODE_RADIUS_MAX_PX, line_width * icfg.STATION_NODE_RADIUS_LW_MULT),
    )
    pill_outer = max(node_r * 2.15, line_width + 3.6)
    station_inputs: List[StationLabelInput] = []
    node_boxes: List[Tuple[float, float, float, float]] = []
    stations_out = []
    for sta in STATIONS:
        per_line = station_line_pos.get(sta.station_id)
        if not per_line:
            continue
        pts = list(per_line.values())
        lines_here = tuple(per_line.keys())
        p_a, p_b, (cx, cy) = _station_capsule_endpoints(pts)
        if cx < -120 or cx > w + 120 or cy < -120 or cy > h + 120:
            continue
        span = math.hypot(p_b[0] - p_a[0], p_b[1] - p_a[1])
        is_pill = len(lines_here) >= 2 and span >= 1.5
        if is_pill:
            half_pad = (pill_outer + 2.6) * 0.5
            bbox = (min(p_a[0], p_b[0]) - half_pad, min(p_a[1], p_b[1]) - half_pad, max(p_a[0], p_b[0]) + half_pad, max(p_a[1], p_b[1]) + half_pad)
        else:
            tx_s, ty_s = pts[0]
            r = node_r + (icfg.TERMINAL_NODE_RADIUS_BONUS_PX if sta.is_terminal else 0.0)
            bbox = (tx_s - r - 1, ty_s - r - 1, tx_s + r + 1, ty_s + r + 1)
        node_boxes.append(bbox)
        station_inputs.append(
            StationLabelInput(
                station_id=sta.station_id, name=sta.name, lines=lines_here,
                is_terminal=sta.is_terminal, is_transfer=sta.is_transfer,
                cx=cx, cy=cy, bbox=bbox,
            )
        )
        stations_out.append({
            "id": sta.station_id,
            "name": sta.name,
            "lines": list(lines_here),
            "is_terminal": sta.is_terminal,
            "is_transfer": sta.is_transfer,
            "is_pill": is_pill,
            "x": round(cx, 2),
            "y": round(cy, 2),
            "pa": [round(p_a[0], 2), round(p_a[1], 2)],
            "pb": [round(p_b[0], 2), round(p_b[1], 2)],
            "r": round(node_r + (icfg.TERMINAL_NODE_RADIUS_BONUS_PX if sta.is_terminal else 0.0), 2),
            "pill_outer": round(pill_outer, 2),
        })

    # Exact main-branch collision-free station label solver (engine/cta_labels.py)
    layout: LabelLayoutResult = compute_station_label_layout(
        visible_stations=station_inputs,
        route_polys=route_polys,
        node_boxes=node_boxes,
        sta_mode=sta_mode,
        zoom=zoom,
        line_width=line_width,
        viewport_w=w,
        viewport_h=h,
        measure_fn=_measure_label_text,
    )
    labels_out = []
    for item in layout.items:
        bx0, by0, bx1, by1 = item.box
        labels_out.append({
            "rows": [
                {
                    "text": row.text,
                    "line": row.primary_line,
                    "color": row.text_color,
                    "bold": row.bold,
                    "sid": row.station_id,
                }
                for row in item.rows
            ],
            "box": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
            "ax": round(item.anchor_x, 2),
            "ay": round(item.anchor_y, 2),
            "anchor": item.tk_anchor,
            "angle": round(item.angle, 1),
            "font_px": round(item.font_size * 1.33, 2),
            "line_h": round(item.line_h, 2),
            "swatch_w": round(item.swatch_w, 2),
            "is_multi": item.is_multi,
            "sx": round(item.station_cx, 2),
            "sy": round(item.station_cy, 2),
            "leader": item.displacement > cfg.LEADER_MIN_DISP_PX,
        })

    # Lake Michigan extended far beyond any zoom/pan edge so no clipped water seam ever appears
    lake_pts = [proj(lat, lon) for lat, lon in LAKE_MICHIGAN_POLYGON]
    max_lx = max(p[0] for p in lake_pts) if lake_pts else w
    min_ly = min(p[1] for p in lake_pts) if lake_pts else 0
    max_ly = max(p[1] for p in lake_pts) if lake_pts else h
    ext_lake = []
    for px, py in lake_pts:
        nx = max(w + 4000.0, px + 4000.0) if px >= max_lx - 1.0 else px
        ny = min(-4000.0, py - 4000.0) if py <= min_ly + 1.0 else (max(h + 4000.0, py + 4000.0) if py >= max_ly - 1.0 else py)
        ext_lake.append([round(nx, 2), round(ny, 2)])
    river_lines = [[[round(proj(lat, lon)[0], 2), round(proj(lat, lon)[1], 2)] for lat, lon in seg] for seg in CHICAGO_RIVER_LINES]
    geo_labels = [
        {"text": t, "x": round(proj(la, lo)[0], 2), "y": round(proj(la, lo)[1], 2), "size": round(sz * 1.25, 1)}
        for t, la, lo, sz in GEO_LABELS
    ]

    scene = {
        "w": w, "h": h, "lat": round(c_lat, 6), "lon": round(c_lon, 6), "zoom": round(zoom, 4),
        "scale_lat": round(scale, 4), "scale_lon": round(lon_scale, 4),
        "line_width": line_width, "lane_gap": round(lane_gap_px, 2), "corner_radius": round(corner_radius_px, 2),
        "river_w": max(2, int(2.5 * min(2.0, zoom ** 0.4))),
        "tracks": tracks,
        "loop_arrows": loop_arrows,
        "transfer_links": transfer_links,
        "stations": stations_out,
        "labels": labels_out,
        "lake_polygon": ext_lake,
        "river_lines": river_lines,
        "geo_labels": geo_labels,
    }
    return scene, route_polys, proj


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
        "world": {
            "w": _MAP_W, "h": _MAP_H,
            "lat_min": MAP_LAT_MIN, "lat_max": MAP_LAT_MAX,
            "lon_min": MAP_LON_MIN, "lon_max": MAP_LON_MAX,
            "center_lat": round((MAP_LAT_MIN + MAP_LAT_MAX) * 0.5, 6),
            "center_lon": round((MAP_LON_MIN + MAP_LON_MAX) * 0.5, 6),
            "loop_lat": cfg.LOOP_FOCUS_LAT, "loop_lon": cfg.LOOP_FOCUS_LON,
            "loop_x": round(loop_fx, 2), "loop_y": round(loop_fy, 2), "loop_zoom": cfg.LOOP_FOCUS_ZOOM,
            "track_bounds": {
                "lat_min": round(min(s.lat for s in STATIONS) - 0.032, 5),
                "lat_max": round(max(s.lat for s in STATIONS) + 0.032, 5),
                "lon_min": round(min(s.lon for s in STATIONS) - 0.036, 5),
                "lon_max": round(max(s.lon for s in STATIONS) + 0.036, 5),
            },
        },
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
        self._scene_geom_key: Optional[Tuple] = None
        self._scene_geom: Tuple[Any, Any] = (_WORLD_POLYS, _ref_proj)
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
                sleep_s = 0.016 if self.smooth_mode else 0.25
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

    def get_scene_payload(
        self,
        w: int,
        h: int,
        c_lat: float,
        c_lon: float,
        zoom: float,
        visible_routes: Tuple[str, ...],
        sta_mode: str,
        include_state: bool = False,
    ) -> Dict[str, Any]:
        scene, route_polys, proj = _compute_screen_scene(w, h, c_lat, c_lon, zoom, visible_routes, sta_mode)
        with self._lock:
            self._scene_geom_key = (w, h, round(c_lat, 5), round(c_lon, 5), round(zoom, 3), visible_routes)
            self._scene_geom = (route_polys, proj)
        if include_state:
            state = self.build_state_payload((w, h, c_lat, c_lon, zoom, visible_routes))
            return {"scene": scene, "state": state}
        return scene

    def build_state_payload(
        self,
        view_params: Optional[Tuple[int, int, float, float, float, Tuple[str, ...]]] = None,
    ) -> Dict[str, Any]:
        now = chicago_now()
        with self._lock:
            if view_params is not None:
                vw, vh, vlat, vlon, vzoom, vroutes = view_params
                gkey = (vw, vh, round(vlat, 5), round(vlon, 5), round(vzoom, 3), vroutes)
                if gkey == self._scene_geom_key:
                    polys_use, proj_use = self._scene_geom
                else:
                    proj_use, _, _ = _make_viewport_projector(vw, vh, vlat, vlon, vzoom)
                    _, gap, rad = _zoom_metrics(vzoom)
                    polys_use, _, _ = compute_corridor_lanes(vroutes, proj_use, lane_gap_px=gap, corner_radius_px=rad)
                    self._scene_geom_key = gkey
                    self._scene_geom = (polys_use, proj_use)
            else:
                polys_use, proj_use = _WORLD_POLYS, _ref_proj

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
                    polys_use, proj_use, cached_match=(seg_idx, edge_idx, t, hdg),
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
                    "lat": round(tr.lat, 6),
                    "lon": round(tr.lon, 6),
                    "x": round(wx, 2),
                    "y": round(wy, 2),
                    "heading": round(lane_hdg, 1),
                    "smooth": smooth_info,
                })

            active_edges = []
            for de, ref in self.bunching_tracker.active_edges.items():
                if ref[0] not in polys_use:
                    continue
                epts = get_real_edge_display_points(ref[0], ref[1], ref[2], polys_use)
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

        @staticmethod
        def _parse_view_params(qs: Dict[str, List[str]]):
            if "w" not in qs or "h" not in qs:
                return None
            try:
                vw = max(200, min(4000, int(float(qs["w"][0]))))
                vh = max(200, min(4000, int(float(qs["h"][0]))))
                vlat = float(qs.get("lat", [str((MAP_LAT_MIN + MAP_LAT_MAX) * 0.5)])[0])
                vlon = float(qs.get("lon", [str((MAP_LON_MIN + MAP_LON_MAX) * 0.5)])[0])
                vzoom = max(0.9, min(12.0, float(qs.get("zoom", ["1.0"])[0])))
                raw_r = qs.get("routes", [",".join(ALL_ROUTE_CODES)])[0]
                vroutes = tuple(r for r in raw_r.split(",") if r in CTA_LINES)
                return (vw, vh, vlat, vlon, vzoom, vroutes)
            except ValueError:
                return None

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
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
            if path == "/api/scene":
                vp = self._parse_view_params(qs)
                if vp is None:
                    self._send_json({"error": "missing w/h"}, HTTPStatus.BAD_REQUEST)
                    return
                vw, vh, vlat, vlon, vzoom, vroutes = vp
                sta_mode = qs.get("sta_mode", ["Auto"])[0]
                if sta_mode not in ("Auto", "All", "Off"):
                    sta_mode = "Auto"
                inc_state = qs.get("include_state", ["0"])[0] == "1"
                self._send_json(app_state.get_scene_payload(vw, vh, vlat, vlon, vzoom, vroutes, sta_mode, include_state=inc_state))
                return
            if path == "/api/state":
                self._send_json(app_state.build_state_payload(self._parse_view_params(qs)))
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
