"""Viewport camera projection, marker geometry, and two-layer Tkinter map renderer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from config import cta_config as cfg
from config import cta_internals_config as icfg
from backend.cta_api import TrainPosition, format_age_timer, format_arrival_countdown, train_key
from engine.cta_bunching import (
    age_color,
    compute_station_next_trains,
    format_station_arrivals_card,
)
from engine.cta_data import (
    CHICAGO_RIVER_LINES,
    CTA_LINES,
    DISPLAY_TRACK_SEQUENCES,
    GEO_LABELS,
    LAKE_MICHIGAN_POLYGON,
    LOOP_ONE_WAY_ARROWS,
    MAP_LAT_MAX,
    MAP_LAT_MIN,
    MAP_LON_MAX,
    MAP_LON_MIN,
    STATIONS,
    STATION_BY_ID,
    compass_label,
    compute_corridor_lanes,
    get_display_latlon,
    get_real_edge_display_points,
    project_train_to_screen_lane,
)
from engine.cta_labels import (
    LabelLayoutResult,
    StationLabelInput,
    choose_callout_box,
    compute_station_label_layout,
)
from engine.cta_motion import SmoothMotionResult, format_smooth_offset


# ---------------------------------------------------------------------------
# Pure Marker Sizing & Overlap Helpers
# ---------------------------------------------------------------------------
def compute_train_radius(line_width: int) -> float:
    """Return train circle radius scaled by ``cfg.TRAIN_SIZE_SCALE`` across all zoom levels."""
    base_r = max(
        icfg.TRAIN_BASE_RADIUS_MIN_PX,
        min(
            icfg.TRAIN_BASE_RADIUS_MAX_PX,
            line_width * icfg.TRAIN_BASE_RADIUS_LW_MULT + icfg.TRAIN_BASE_RADIUS_OFFSET_PX,
        ),
    )
    return base_r * cfg.TRAIN_SIZE_SCALE


def right_side_unit_vector(heading_deg: float) -> Tuple[float, float]:
    """Return screen-space unit vector pointing to the RIGHT of ``heading_deg``."""
    rad = math.radians(heading_deg)
    fx = math.sin(rad)
    fy = -math.cos(rad)
    return (-fy, fx)


def right_half_circle_arc_start(heading_deg: float) -> float:
    """Return Tk ``create_arc`` start angle for the right-side semicircle (``extent=-180``)."""
    return (90.0 - heading_deg) % 360.0


def find_overlapping_same_line_indices(
    items: List[Tuple[str, float, float, float]],
    touch_margin: float = icfg.TRAIN_OVERLAP_TOUCH_MARGIN_PX,
) -> Set[int]:
    """Return indices of trains visually touching/overlapping another train on the same line."""
    by_route: Dict[str, List[Tuple[int, float, float, float]]] = {}
    for idx, (code, x, y, r) in enumerate(items):
        by_route.setdefault(code, []).append((idx, x, y, r))

    overlapping: Set[int] = set()
    for group in by_route.values():
        n = len(group)
        if n < 2:
            continue
        for i in range(n):
            idx_i, xi, yi, ri = group[i]
            for j in range(i + 1, n):
                idx_j, xj, yj, rj = group[j]
                limit = ri + rj + touch_margin
                dx = xj - xi
                dy = yj - yi
                if dx * dx + dy * dy <= limit * limit:
                    overlapping.add(idx_i)
                    overlapping.add(idx_j)
    return overlapping


def format_center_age_counter(age_seconds: int) -> str:
    """Format compact in-dot counter showing seconds since last observed movement."""
    if age_seconds < 0:
        return ""
    if age_seconds < cfg.CENTER_COUNTER_MAX_SECONDS:
        return str(age_seconds)
    return f"{age_seconds // 60}m"


# ---------------------------------------------------------------------------
# Frame Render State
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class RenderState:
    """Immutable snapshot of dynamic/static inputs required to render one map frame."""

    visible_routes: Tuple[str, ...]
    visible_route_set: Set[str]
    sta_mode: str
    trains: Sequence[TrainPosition]
    selected_train: Optional[TrainPosition]
    selected_train_key: Optional[str]
    hovered_train_key: Optional[str]
    hovered_station_id: Optional[str]
    pinned_station_ids: Set[str]
    smooth_mode: bool
    smooth_results: Dict[str, SmoothMotionResult]
    show_bunching: bool
    active_bunched_refs: Sequence[Tuple[str, int, int]]
    seg_match_fn: Callable[[TrainPosition], Tuple[int, int, float, float]]
    last_moved_fn: Callable[[str], Optional[datetime]]
    now: datetime
    selected_station_id: Optional[str] = None
    on_hint_change: Optional[Callable[[str], None]] = None


# ---------------------------------------------------------------------------
# Map Camera / Viewport Transform
# ---------------------------------------------------------------------------
class MapViewport:
    """Manages geographic center, zoom level, and screen <-> lat/lon projections."""

    def __init__(self) -> None:
        self.center_lat: float = (MAP_LAT_MIN + MAP_LAT_MAX) / 2.0
        self.center_lon: float = (MAP_LON_MIN + MAP_LON_MAX) / 2.0
        self.zoom: float = 1.0
        self.cos_lat: float = icfg.CHICAGO_COS_LAT

    def base_scale_for(self, w: int, h: int) -> float:
        lon_span = (MAP_LON_MAX - MAP_LON_MIN) * self.cos_lat
        lat_span = MAP_LAT_MAX - MAP_LAT_MIN
        return min((w - icfg.MAP_FIT_PAD_X_PX) / lon_span, (h - icfg.MAP_FIT_PAD_Y_PX) / lat_span)

    def make_projector(self, w: int, h: int) -> Callable[[float, float], Tuple[float, float]]:
        """Return a fast zero-Tcl-call ``(lat, lon) -> (x, y)`` closure for one redraw."""
        cw, ch = max(200, w), max(200, h)
        scale = self.base_scale_for(cw, ch) * self.zoom
        lon_scale = self.cos_lat * scale
        half_w = cw * 0.5
        half_h = ch * 0.5
        c_lat = self.center_lat
        c_lon = self.center_lon

        def _proj(lat: float, lon: float) -> Tuple[float, float]:
            return (half_w + (lon - c_lon) * lon_scale, half_h - (lat - c_lat) * scale)

        return _proj

    def geo_to_screen(self, lat: float, lon: float, w: int, h: int) -> Tuple[float, float]:
        cw, ch = max(200, w), max(200, h)
        scale = self.base_scale_for(cw, ch) * self.zoom
        x = cw * 0.5 + (lon - self.center_lon) * self.cos_lat * scale
        y = ch * 0.5 - (lat - self.center_lat) * scale
        return x, y

    def screen_to_geo(self, x: float, y: float, w: int, h: int) -> Tuple[float, float]:
        cw, ch = max(200, w), max(200, h)
        scale = self.base_scale_for(cw, ch) * self.zoom
        lon = self.center_lon + (x - cw * 0.5) / (self.cos_lat * scale)
        lat = self.center_lat - (y - ch * 0.5) / scale
        return lat, lon

    def fit_to_network(self) -> None:
        self.center_lat = (MAP_LAT_MIN + MAP_LAT_MAX) / 2.0
        self.center_lon = (MAP_LON_MIN + MAP_LON_MAX) / 2.0
        self.zoom = 1.0

    def focus_loop(self) -> None:
        self.center_lat = cfg.LOOP_FOCUS_LAT
        self.center_lon = cfg.LOOP_FOCUS_LON
        self.zoom = cfg.LOOP_FOCUS_ZOOM

    def zoom_by(
        self,
        factor: float,
        w: int,
        h: int,
        pivot_xy: Optional[Tuple[float, float]] = None,
    ) -> bool:
        old_zoom = self.zoom
        new_zoom = max(cfg.ZOOM_MIN, min(cfg.ZOOM_MAX, old_zoom * factor))
        if abs(new_zoom - old_zoom) < 1e-6:
            return False
        if pivot_xy is not None:
            px, py = pivot_xy
            lat_before, lon_before = self.screen_to_geo(px, py, w, h)
            self.zoom = new_zoom
            lat_after, lon_after = self.screen_to_geo(px, py, w, h)
            self.center_lat += lat_before - lat_after
            self.center_lon += lon_before - lon_after
        else:
            self.zoom = new_zoom
        return True


# ---------------------------------------------------------------------------
# Two-Layer Map Canvas Renderer
# ---------------------------------------------------------------------------
class MapCanvasRenderer:
    """Renders cached static network layers and fast dynamic train/bunching layers."""

    def __init__(self, canvas: tk.Canvas, viewport: MapViewport) -> None:
        self.canvas = canvas
        self.viewport = viewport
        self.train_hit_targets: List[Tuple[str, float, float, float, TrainPosition]] = []
        self.station_hit_targets: List[Tuple[str, float, float, float, float, str]] = []
        self.station_label_hit_targets: List[Tuple[str, float, float, float, float, str]] = []
        self.dynamic_station_label_hit_targets: List[Tuple[str, float, float, float, float, str]] = []
        self.last_screen_polylines: Dict[str, List[List[Tuple[float, float]]]] = {}
        self.last_station_line_pos: Dict[str, Dict[str, Tuple[float, float]]] = {}
        self.static_visual_boxes: List[Tuple[float, float, float, float]] = []
        self.static_track_segs_by_route: Dict[str, List[Tuple[Tuple[float, float], Tuple[float, float]]]] = {}
        self.bunched_edge_geom_cache: Dict[
            Tuple[str, int, int],
            Tuple[List[int], Optional[Tuple[float, float, float, float]]],
        ] = {}
        self.static_layer_key: Optional[Tuple[object, ...]] = None
        self.last_line_width: int = icfg.LINE_WIDTH_MIN
        self._label_fonts: Dict[Tuple[int, bool], tkfont.Font] = {}
        self._counter_measure_cache: Dict[Tuple[str, int], Tuple[float, float]] = {}
        self._station_card_cache: Optional[Tuple[Tuple[object, ...], str]] = None

    def get_label_font(self, size: int, bold: bool) -> tkfont.Font:
        key = (size, bold)
        fnt = self._label_fonts.get(key)
        if fnt is None:
            fnt = tkfont.Font(
                family=cfg.UI_FONT_FAMILY,
                size=size,
                weight="bold" if bold else "normal",
            )
            self._label_fonts[key] = fnt
        return fnt

    def measure_label_text(self, text: str, size: int, bold: bool) -> Tuple[float, float]:
        fnt = self.get_label_font(size, bold)
        return float(fnt.measure(text)), float(fnt.metrics("linespace"))

    def find_train_at(self, x: float, y: float) -> Optional[str]:
        best_key: Optional[str] = None
        best_d = float("inf")
        for key, tx, ty, radius, _tr in self.train_hit_targets:
            d = math.hypot(x - tx, y - ty)
            if d <= max(icfg.TRAIN_HIT_MIN_RADIUS_PX, radius + icfg.TRAIN_HIT_EXTRA_PAD_PX) and d < best_d:
                best_d = d
                best_key = key
        return best_key

    def find_station_at(
        self,
        x: float,
        y: float,
        pad: float = icfg.STATION_HIT_PAD_PX,
        include_labels: bool = True,
    ) -> Optional[str]:
        best_sid: Optional[str] = None
        best_d = float("inf")
        for sid, x0, y0, x1, y1, _name in self.station_hit_targets:
            if (x0 - pad) <= x <= (x1 + pad) and (y0 - pad) <= y <= (y1 + pad):
                d = math.hypot(x - (x0 + x1) * 0.5, y - (y0 + y1) * 0.5)
                if d < best_d:
                    best_d = d
                    best_sid = sid
        if best_sid is not None or not include_labels:
            return best_sid

        label_pad = 2.0
        for targets in (self.dynamic_station_label_hit_targets, self.station_label_hit_targets):
            for sid, x0, y0, x1, y1, _name in targets:
                if (x0 - label_pad) <= x <= (x1 + label_pad) and (y0 - label_pad) <= y <= (y1 + label_pad):
                    d = math.hypot(x - (x0 + x1) * 0.5, y - (y0 + y1) * 0.5)
                    if d < best_d:
                        best_d = d
                        best_sid = sid
            if best_sid is not None:
                return best_sid
        return None

    @staticmethod
    def _station_capsule_endpoints(
        pts: List[Tuple[float, float]],
    ) -> Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float]]:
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

    def redraw(
        self,
        state: Optional[RenderState] = None,
        *,
        force_static: bool = False,
        **legacy_kwargs: object,
    ) -> None:
        if state is not None:
            if legacy_kwargs:
                unexpected = ", ".join(sorted(legacy_kwargs))
                raise TypeError(f"Unexpected keyword arguments with RenderState: {unexpected}")
        else:
            state = RenderState(**legacy_kwargs)  # type: ignore[arg-type]

        c = self.canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 50 or h < 50:
            return

        proj = self.viewport.make_projector(w, h)
        static_key: Tuple[object, ...] = (
            w, h, round(self.viewport.center_lat, 6), round(self.viewport.center_lon, 6),
            round(self.viewport.zoom, 4), state.visible_routes, state.sta_mode,
        )

        if force_static or static_key != self.static_layer_key:
            c.delete("all")
            self.static_layer_key = static_key
            self._draw_static_map_layer(w, h, state.visible_routes, state.sta_mode, proj, state.on_hint_change)
        else:
            c.delete("dynamic")

        self._draw_dynamic_train_layer(w=w, h=h, proj=proj, state=state)

    def _draw_background_and_water(
        self,
        c: tk.Canvas,
        w: int,
        h: int,
        proj: Callable[[float, float], Tuple[float, float]],
    ) -> List[Tuple[float, float, float, float]]:
        grid_step = icfg.GRID_STEP_DEG
        lon_g = math.floor(MAP_LON_MIN / grid_step) * grid_step
        while lon_g <= MAP_LON_MAX + 0.08:
            x, _ = proj(MAP_LAT_MIN, lon_g)
            if -20 <= x <= w + 20:
                c.create_line(x, 0, x, h, fill=cfg.COLOR_GRID_LINE, width=1, tags="static")
            lon_g += grid_step
        lat_g = math.floor(MAP_LAT_MIN / grid_step) * grid_step
        while lat_g <= MAP_LAT_MAX + 0.08:
            _, y = proj(lat_g, MAP_LON_MIN)
            if -20 <= y <= h + 20:
                c.create_line(0, y, w, y, fill=cfg.COLOR_GRID_LINE, width=1, tags="static")
            lat_g += grid_step

        lake_pts = [coord for lat, lon in LAKE_MICHIGAN_POLYGON for coord in proj(lat, lon)]
        c.create_polygon(lake_pts, fill=cfg.COLOR_LAKE_FILL, outline=cfg.COLOR_LAKE_OUTLINE, width=1.5, tags="static")

        river_w = max(2, int(2.5 * min(2.0, self.viewport.zoom ** 0.4)))
        for river in CHICAGO_RIVER_LINES:
            rpts = [coord for lat, lon in river for coord in proj(lat, lon)]
            c.create_line(rpts, fill=cfg.COLOR_RIVER_LINE, width=river_w, capstyle=tk.ROUND, joinstyle=tk.ROUND, tags="static")

        geo_label_boxes: List[Tuple[float, float, float, float]] = []
        for text, lat, lon, fsize in GEO_LABELS:
            x, y = proj(lat, lon)
            if -40 <= x <= w + 40 and -20 <= y <= h + 20:
                tid = c.create_text(
                    x, y, text=text,
                    fill=cfg.COLOR_GEO_LABEL_LAND if text != "LAKE MICHIGAN" else cfg.COLOR_GEO_LABEL_LAKE,
                    font=(cfg.UI_FONT_FAMILY, fsize, "bold"), tags="static",
                )
                gbb = c.bbox(tid)
                if gbb:
                    geo_label_boxes.append((float(gbb[0]), float(gbb[1]), float(gbb[2]), float(gbb[3])))
        return geo_label_boxes

    @staticmethod
    def _draw_route_stroke(
        c: tk.Canvas,
        flat: List[int],
        code: str,
        line_width: int,
        tags: object,
    ) -> None:
        line = CTA_LINES[code]
        if code == "y":
            c.create_line(
                flat, fill=cfg.COLOR_YELLOW_TRACK_OUTLINE, width=line_width,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags,
            )
            c.create_line(
                flat, fill=line.color, width=max(1, line_width - 2),
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags,
            )
        else:
            c.create_line(
                flat, fill=line.color, width=line_width,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags,
            )

    @classmethod
    def _draw_track_lanes(
        cls,
        c: tk.Canvas,
        route_polys: Dict[str, List[List[Tuple[float, float]]]],
        line_width: int,
    ) -> None:
        for code in icfg.TRACK_DRAW_ORDER:
            if code not in route_polys:
                continue
            drawable_flats: List[List[int]] = []
            for screen_pts in route_polys[code]:
                pts_to_draw = (
                    screen_pts.drawable_points()
                    if hasattr(screen_pts, "drawable_points")
                    else screen_pts
                )
                if len(pts_to_draw) < 2:
                    continue
                drawable_flats.append(
                    [coord for px, py in pts_to_draw for coord in (round(px), round(py))]
                )

            for flat in drawable_flats:
                c.create_line(
                    flat, fill=cfg.COLOR_MAP_BG, width=line_width + 2,
                    capstyle=tk.ROUND, joinstyle=tk.ROUND, tags="static",
                )
            for flat in drawable_flats:
                cls._draw_route_stroke(c, flat, code, line_width, "static")

    def _draw_station_nodes(
        self,
        c: tk.Canvas,
        w: int,
        h: int,
        station_line_pos: Dict[str, Dict[str, Tuple[float, float]]],
        line_width: int,
    ) -> Tuple[List[StationLabelInput], List[Tuple[float, float, float, float]]]:
        node_r = max(
            icfg.STATION_NODE_RADIUS_MIN_PX,
            min(icfg.STATION_NODE_RADIUS_MAX_PX, line_width * icfg.STATION_NODE_RADIUS_LW_MULT),
        )
        station_inputs: List[StationLabelInput] = []
        node_boxes: List[Tuple[float, float, float, float]] = []
        self.station_hit_targets = []

        for sta in STATIONS:
            per_line = station_line_pos.get(sta.station_id)
            if not per_line:
                continue
            pts = list(per_line.values())
            lines_here = tuple(per_line.keys())
            p_a, p_b, (cx, cy) = self._station_capsule_endpoints(pts)
            if cx < -40 or cx > w + 40 or cy < -40 or cy > h + 40:
                continue

            span = math.hypot(p_b[0] - p_a[0], p_b[1] - p_a[1])
            if len(lines_here) >= 2 and span >= 1.5:
                pill_outer = max(node_r * 2.15, line_width + 3.6)
                c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], fill=cfg.COLOR_TEXT_PRIMARY, width=pill_outer + 2.6, capstyle=tk.ROUND, tags=("static", "station_node"))
                c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], fill=cfg.COLOR_MAP_BG, width=pill_outer - 0.6, capstyle=tk.ROUND, tags=("static", "station_node"))
                half_pad = (pill_outer + 2.6) * 0.5
                bbox = (min(p_a[0], p_b[0]) - half_pad, min(p_a[1], p_b[1]) - half_pad, max(p_a[0], p_b[0]) + half_pad, max(p_a[1], p_b[1]) + half_pad)
            else:
                tx_s, ty_s = pts[0]
                r = node_r + (icfg.TERMINAL_NODE_RADIUS_BONUS_PX if sta.is_terminal else 0.0)
                outline_col = cfg.COLOR_TEXT_PRIMARY if (sta.is_terminal or sta.is_transfer) else CTA_LINES[lines_here[0]].color
                c.create_oval(
                    tx_s - r, ty_s - r, tx_s + r, ty_s + r,
                    fill=cfg.COLOR_MAP_BG, outline=outline_col,
                    width=2.0 if (sta.is_terminal or sta.is_transfer) else 1.5, tags=("static", "station_node"),
                )
                bbox = (tx_s - r - 1, ty_s - r - 1, tx_s + r + 1, ty_s + r + 1)

            node_boxes.append(bbox)
            self.station_hit_targets.append((sta.station_id, bbox[0], bbox[1], bbox[2], bbox[3], sta.name))
            station_inputs.append(
                StationLabelInput(
                    station_id=sta.station_id, name=sta.name, lines=lines_here,
                    is_terminal=sta.is_terminal, is_transfer=sta.is_transfer,
                    cx=cx, cy=cy, bbox=bbox,
                )
            )
        return station_inputs, node_boxes

    def _draw_station_labels(self, c: tk.Canvas, layout: LabelLayoutResult) -> None:
        self.station_label_hit_targets = []
        for item in layout.items:
            if item.displacement <= cfg.LEADER_MIN_DISP_PX:
                continue
            bx0, by0, bx1, by1 = item.box
            c.create_line(
                item.station_cx, item.station_cy,
                max(bx0, min(bx1, item.station_cx)), max(by0, min(by1, item.station_cy)),
                fill=cfg.COLOR_LEADER_LINE, width=1, dash=(2, 2), tags="static",
            )

        for item in layout.items:
            if item.angle != 0.0:
                row = item.rows[0]
                tid = c.create_text(
                    item.anchor_x, item.anchor_y,
                    text=row.text, anchor=item.tk_anchor, angle=item.angle,
                    fill=row.text_color,
                    font=(cfg.UI_FONT_FAMILY, item.font_size, "bold" if row.bold else "normal"),
                    tags="static",
                )
                if row.station_id:
                    bb = c.bbox(tid)
                    hit_box = (
                        (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
                        if bb
                        else item.box
                    )
                    self.station_label_hit_targets.append(
                        (row.station_id, hit_box[0], hit_box[1], hit_box[2], hit_box[3], row.text)
                    )
            else:
                bx0, by0, bx1, by1 = item.box
                c.create_rectangle(
                    bx0, by0, bx1, by1,
                    fill=cfg.COLOR_MAP_BG,
                    outline=cfg.COLOR_SASH if item.is_multi else "",
                    width=1 if item.is_multi else 0,
                    tags="static",
                )
                single_row = len(item.rows) == 1
                for row_idx, row in enumerate(item.rows):
                    row_y0 = by0 + 2.0 + row_idx * item.line_h
                    row_cy = row_y0 + item.line_h * 0.5
                    text_x = bx0 + 3.0
                    if item.is_multi:
                        dx = bx0 + 6.0
                        c.create_oval(
                            dx - 2.8, row_cy - 2.8, dx + 2.8, row_cy + 2.8,
                            fill=CTA_LINES[row.primary_line].color,
                            outline=cfg.COLOR_YELLOW_SWATCH_OUTLINE if row.primary_line == "y" else "",
                            width=0.8 if row.primary_line == "y" else 0,
                            tags="static",
                        )
                        text_x = bx0 + item.swatch_w + 2.0
                    c.create_text(
                        text_x, row_cy,
                        text=row.text, anchor=tk.W, fill=row.text_color,
                        font=(cfg.UI_FONT_FAMILY, item.font_size, "bold" if row.bold else "normal"),
                        tags="static",
                    )
                    if row.station_id:
                        if single_row:
                            self.station_label_hit_targets.append(
                                (row.station_id, bx0, by0, bx1, by1, row.text)
                            )
                        else:
                            self.station_label_hit_targets.append(
                                (row.station_id, bx0, row_y0, bx1, row_y0 + item.line_h, row.text)
                            )

    def _cache_static_obstacles(
        self,
        w: int,
        h: int,
        node_boxes: List[Tuple[float, float, float, float]],
        geo_label_boxes: List[Tuple[float, float, float, float]],
        layout: LabelLayoutResult,
        route_polys: Dict[str, List[List[Tuple[float, float]]]],
    ) -> None:
        self.static_visual_boxes = list(node_boxes) + geo_label_boxes + [item.box for item in layout.items]
        self.static_track_segs_by_route = {}
        for r_code, polys in route_polys.items():
            segs_here: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
            for poly in polys:
                pts_src = poly.drawable_points() if hasattr(poly, "drawable_points") else poly
                for i in range(len(pts_src) - 1):
                    p1, p2 = pts_src[i], pts_src[i + 1]
                    if max(p1[0], p2[0]) < -20 or min(p1[0], p2[0]) > w + 20:
                        continue
                    if max(p1[1], p2[1]) < -20 or min(p1[1], p2[1]) > h + 20:
                        continue
                    segs_here.append((p1, p2))
            self.static_track_segs_by_route[r_code] = segs_here

    def _draw_static_map_layer(
        self,
        w: int,
        h: int,
        visible_routes: Tuple[str, ...],
        sta_mode: str,
        proj: Callable[[float, float], Tuple[float, float]],
        on_hint_change: Optional[Callable[[str], None]] = None,
    ) -> None:
        c = self.canvas
        zoom = self.viewport.zoom
        geo_label_boxes = self._draw_background_and_water(c, w, h, proj)

        line_width = max(
            icfg.LINE_WIDTH_MIN,
            min(
                icfg.LINE_WIDTH_MAX,
                int(round(icfg.LINE_WIDTH_BASE + icfg.LINE_WIDTH_ZOOM_SLOPE * min(icfg.LINE_WIDTH_ZOOM_CAP, zoom))),
            ),
        )
        self.last_line_width = line_width
        lane_gap_px = float(line_width) + (
            icfg.LANE_GAP_LOW_ZOOM_PAD_PX if zoom < icfg.LANE_GAP_ZOOM_THRESHOLD else icfg.LANE_GAP_HIGH_ZOOM_PAD_PX
        )
        corner_radius_px = max(
            icfg.CORNER_RADIUS_MIN_PX,
            min(icfg.CORNER_RADIUS_MAX_PX, icfg.CORNER_RADIUS_BASE_PX + zoom * icfg.CORNER_RADIUS_ZOOM_SLOPE),
        )

        route_polys, station_line_pos, _edge_orders = compute_corridor_lanes(
            visible_routes=visible_routes,
            geo_to_screen=proj,
            lane_gap_px=lane_gap_px,
            corner_radius_px=corner_radius_px,
        )
        self.last_screen_polylines = route_polys
        self.last_station_line_pos = station_line_pos
        self.bunched_edge_geom_cache.clear()

        self._draw_track_lanes(c, route_polys, line_width)
        if zoom >= cfg.LOOP_ARROWS_MIN_ZOOM:
            self._draw_loop_direction_arrows(c, route_polys, line_width)
        self._draw_loop_transfer_links(c, station_line_pos, visible_routes, line_width)

        station_inputs, node_boxes = self._draw_station_nodes(c, w, h, station_line_pos, line_width)
        layout = compute_station_label_layout(
            visible_stations=station_inputs,
            route_polys=route_polys,
            node_boxes=node_boxes,
            sta_mode=sta_mode,
            zoom=zoom,
            line_width=line_width,
            viewport_w=w,
            viewport_h=h,
            measure_fn=self.measure_label_text,
        )

        if on_hint_change is not None:
            if sta_mode == "All" and layout.hidden_count > 0:
                shown = layout.total_candidates - layout.hidden_count
                on_hint_change(f"Showing {shown}/{layout.total_candidates} stops — zoom in for more")
            else:
                on_hint_change("Hover/click train or click station")

        self._draw_station_labels(c, layout)
        self._cache_static_obstacles(w, h, node_boxes, geo_label_boxes, layout, route_polys)

    @staticmethod
    def _draw_loop_direction_arrows(
        c: tk.Canvas,
        route_polys: Dict[str, List[List[Tuple[float, float]]]],
        line_width: int,
    ) -> None:
        chev_size = max(2.4, min(4.2, line_width * 0.62))
        stroke_w = max(1.3, chev_size * 0.36)

        for code, edge_pairs in LOOP_ONE_WAY_ARROWS.items():
            polys = route_polys.get(code)
            seqs = DISPLAY_TRACK_SEQUENCES.get(code)
            if not polys or not seqs:
                continue
            seq = seqs[0]
            raw_pts = getattr(polys[0], "raw_points", polys[0])
            if len(raw_pts) != len(seq):
                continue

            for a_id, b_id in edge_pairs:
                for i in range(len(seq) - 1):
                    if seq[i] == a_id and seq[i + 1] == b_id:
                        p1, p2 = raw_pts[i], raw_pts[i + 1]
                        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                        seg_len = math.hypot(dx, dy)
                        if seg_len < icfg.LOOP_ARROW_MIN_SEG_LEN_PX:
                            break
                        cos_a, sin_a = dx / seg_len, dy / seg_len
                        fracs = (0.38, 0.62) if seg_len > icfg.LOOP_ARROW_DOUBLE_SEG_LEN_PX else (0.5,)
                        for t in fracs:
                            mx = p1[0] + dx * t
                            my = p1[1] + dy * t
                            lx0, ly0 = -chev_size * 0.52, -chev_size * 0.62
                            lx1, ly1 = chev_size * 0.52, 0.0
                            lx2, ly2 = -chev_size * 0.52, chev_size * 0.62
                            c.create_line(
                                mx + lx0 * cos_a - ly0 * sin_a,
                                my + lx0 * sin_a + ly0 * cos_a,
                                mx + lx1 * cos_a - ly1 * sin_a,
                                my + lx1 * sin_a + ly1 * cos_a,
                                mx + lx2 * cos_a - ly2 * sin_a,
                                my + lx2 * sin_a + ly2 * cos_a,
                                fill=cfg.COLOR_MAP_BG,
                                width=stroke_w,
                                capstyle=tk.ROUND,
                                joinstyle=tk.ROUND,
                                tags=("static", "loop_direction_arrow"),
                            )
                        break

    @staticmethod
    def _draw_loop_transfer_links(
        c: tk.Canvas,
        station_line_pos: Dict[str, Dict[str, Tuple[float, float]]],
        visible_routes: Tuple[str, ...],
        line_width: int,
    ) -> None:
        if "red" not in visible_routes or "blue" not in visible_routes:
            return

        jb = station_line_pos.get("40070", {}).get("blue")
        jr = station_line_pos.get("40560", {}).get("red")
        if jb and jr and math.hypot(jr[0] - jb[0], jr[1] - jb[1]) >= 8.0:
            c.create_line(
                jb[0], jb[1], jr[0], jr[1],
                fill=cfg.COLOR_TEXT_PRIMARY,
                width=max(1.8, line_width * 0.36),
                tags=("static", "loop_transfer_link"),
            )

        wb = station_line_pos.get("40370", {}).get("blue")
        lr = station_line_pos.get("41660", {}).get("red")
        if wb and lr and math.hypot(lr[0] - wb[0], lr[1] - wb[1]) >= 12.0:
            ctrl_x = (wb[0] + lr[0]) * 0.5
            ctrl_y = (wb[1] + lr[1]) * 0.5 - 6.0
            curve_pts: List[float] = []
            steps = 6
            for k in range(steps + 1):
                t = k / steps
                omt = 1.0 - t
                px = omt * omt * wb[0] + 2.0 * omt * t * ctrl_x + t * t * lr[0]
                py = omt * omt * wb[1] + 2.0 * omt * t * ctrl_y + t * t * lr[1]
                curve_pts.extend((px, py))
            c.create_line(
                curve_pts,
                fill=cfg.COLOR_TRANSFER_PEDWAY,
                width=max(1.4, line_width * 0.30),
                dash=(3, 3),
                capstyle=tk.ROUND,
                tags=("static", "loop_transfer_link"),
            )

    @staticmethod
    def _ring_style(
        is_sel: bool,
        is_hov: bool,
        is_holding: bool,
        is_delayed: bool,
        is_half: bool,
    ) -> Optional[Tuple[float, str, float, Tuple[int, ...]]]:
        if is_sel or is_hov:
            return (3.5 if is_half else 4.0, cfg.COLOR_TEXT_PRIMARY, 2.5, ())
        if is_holding:
            return (2.8 if is_half else 3.5, cfg.COLOR_HOLDING, 2.2, (3, 2))
        if is_delayed:
            return (2.5 if is_half else 3.0, cfg.COLOR_DELAYED, 2.0, ())
        return None

    def _draw_train_marker(
        self,
        tr: TrainPosition,
        key: str,
        tx: float,
        ty: float,
        lane_heading: float,
        r: float,
        is_sel: bool,
        is_hov: bool,
        is_half: bool,
        last_moved_ts: Optional[datetime],
        now: datetime,
        is_holding: bool = False,
    ) -> None:
        c = self.canvas
        rad = math.radians(lane_heading)
        dx, dy = math.sin(rad), -math.cos(rad)
        px, py = right_side_unit_vector(lane_heading)
        ring = self._ring_style(is_sel, is_hov, is_holding, tr.is_delayed, is_half)
        _age_txt, age_sec = format_age_timer(last_moved_ts, now)
        arrow_color = age_color(age_sec)

        if is_half:
            eff_r = r * cfg.HALF_CIRCLE_SIZE_SCALE
            htx, hty = tx + px * 0.8, ty + py * 0.8
            arc_start = right_half_circle_arc_start(lane_heading)
            if ring is not None:
                pad_px, col, wid, dash = ring
                hr = eff_r + pad_px
                ring_kw: Dict[str, object] = {
                    "start": arc_start, "extent": -180, "style": tk.CHORD,
                    "fill": "", "outline": col, "width": wid, "tags": "dynamic",
                }
                if dash:
                    ring_kw["dash"] = dash
                c.create_arc(htx - hr, hty - hr, htx + hr, hty + hr, **ring_kw)
            c.create_arc(
                htx - eff_r, hty - eff_r, htx + eff_r, hty + eff_r,
                start=arc_start, extent=-180, style=tk.CHORD,
                fill=tr.line_color, outline=cfg.COLOR_MAP_BG, width=1.8, tags="dynamic",
            )
            arrow_len = max(5.5, eff_r * 0.56) * cfg.ARROW_SIZE_SCALE
            arrow_w = max(4.0, eff_r * 0.42) * cfg.ARROW_SIZE_SCALE
            cx_edge = htx + px * (eff_r * 0.32)
            cy_edge = hty + py * (eff_r * 0.32)
            c.create_polygon(
                cx_edge + dx * (eff_r + arrow_len * 0.65), cy_edge + dy * (eff_r + arrow_len * 0.65),
                cx_edge + dx * (eff_r - 2.0) + px * arrow_w, cy_edge + dy * (eff_r - 2.0) + py * arrow_w,
                cx_edge + dx * (eff_r - 2.0) - px * (arrow_w * 0.6), cy_edge + dy * (eff_r - 2.0) - py * (arrow_w * 0.6),
                fill=arrow_color, outline=cfg.COLOR_MAP_BG, width=0.9, tags=("dynamic", "train_arrow"),
            )
            center_x = htx + px * (eff_r * 0.42)
            center_y = hty + py * (eff_r * 0.42)
            self.train_hit_targets.append((key, center_x, center_y, eff_r * 0.85, tr))
            counter_max_w = (eff_r - 1.5) * 1.15
            counter_size = 8 if eff_r >= 15.0 else (7 if eff_r >= 11.5 else 6)
        else:
            if ring is not None:
                pad_px, col, wid, dash = ring
                rr = r + pad_px
                ring_kw = {"fill": "", "outline": col, "width": wid, "tags": "dynamic"}
                if dash:
                    ring_kw["dash"] = dash
                c.create_oval(tx - rr, ty - rr, tx + rr, ty + rr, **ring_kw)
            c.create_oval(tx - r, ty - r, tx + r, ty + r, fill=tr.line_color, outline=cfg.COLOR_MAP_BG, width=2.0, tags="dynamic")
            arrow_len = max(5.5, r * 0.62) * cfg.ARROW_SIZE_SCALE
            arrow_w = max(4.2, r * 0.48) * cfg.ARROW_SIZE_SCALE
            c.create_polygon(
                tx + dx * (r + arrow_len), ty + dy * (r + arrow_len),
                tx + dx * (r - 1.5) + px * arrow_w, ty + dy * (r - 1.5) + py * arrow_w,
                tx + dx * (r - 1.5) - px * arrow_w, ty + dy * (r - 1.5) - py * arrow_w,
                fill=arrow_color, outline=cfg.COLOR_MAP_BG, width=0.9, tags=("dynamic", "train_arrow"),
            )
            center_x, center_y = tx, ty
            self.train_hit_targets.append((key, tx, ty, r, tr))
            counter_max_w = (r - 2.2) * 1.9
            counter_size = 8 if r >= 12.0 else (7 if r >= 9.5 else 6)

        if self.viewport.zoom >= cfg.TRAIN_COUNTER_MIN_ZOOM:
            counter_txt = format_center_age_counter(age_sec)
            if counter_txt:
                cache_key = (counter_txt, counter_size)
                dims = self._counter_measure_cache.get(cache_key)
                if dims is None:
                    if len(self._counter_measure_cache) >= 512:
                        self._counter_measure_cache.clear()
                    dims = self.measure_label_text(counter_txt, counter_size, True)
                    self._counter_measure_cache[cache_key] = dims
                tw, th = dims
                if tw <= counter_max_w and th <= (counter_max_w + 2.0):
                    c.create_text(
                        center_x, center_y, text=counter_txt, anchor=tk.CENTER,
                        fill=tr.text_color, font=(cfg.UI_FONT_FAMILY, counter_size, "bold"), tags="dynamic",
                    )

    def _draw_selected_station_highlights(
        self,
        c: tk.Canvas,
        selected_train: TrainPosition,
        station_line_pos: Dict[str, Dict[str, Tuple[float, float]]],
        line_width: int,
        proj: Callable[[float, float], Tuple[float, float]],
    ) -> None:
        for sid, ring_color in (
            (selected_train.nearest_station_id, cfg.COLOR_NEAREST_STATION_RING),
            (selected_train.next_station_id, cfg.COLOR_NEXT_STATION_RING),
        ):
            per_line = station_line_pos.get(sid)
            if per_line:
                p_a, p_b, _ = self._station_capsule_endpoints(list(per_line.values()))
                for col, wid, dash in (
                    (ring_color, max(20.0, line_width + 13.0), (4, 3)),
                    (cfg.COLOR_MAP_BG, max(15.0, line_width + 8.0), ()),
                    (cfg.COLOR_TEXT_PRIMARY, max(8.0, line_width + 4.0), ()),
                    (cfg.COLOR_MAP_BG, max(5.0, line_width + 1.0), ()),
                ):
                    kwargs: Dict[str, object] = {"fill": col, "width": wid, "capstyle": tk.ROUND, "tags": "dynamic"}
                    if dash:
                        kwargs["dash"] = dash
                    c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], **kwargs)
            elif sid in STATION_BY_ID:
                sx, sy = proj(*get_display_latlon(sid))
                c.create_oval(sx - 11, sy - 11, sx + 11, sy + 11, outline=ring_color, width=2.5, dash=(3, 2), tags="dynamic")

    def _draw_off_mode_station_pins(
        self,
        c: tk.Canvas,
        w: int,
        sta_mode: str,
        hovered_station_id: Optional[str],
        pinned_station_ids: Set[str],
        station_line_pos: Dict[str, Dict[str, Tuple[float, float]]],
        line_width: int,
    ) -> List[Tuple[float, float, float, float]]:
        dynamic_label_boxes: List[Tuple[float, float, float, float]] = []
        self.dynamic_station_label_hit_targets = []
        if sta_mode != "Off":
            return dynamic_label_boxes

        active_sids = [sid for sid in sorted(pinned_station_ids) if sid in station_line_pos]
        if (
            hovered_station_id
            and hovered_station_id in station_line_pos
            and hovered_station_id not in active_sids
        ):
            active_sids.append(hovered_station_id)

        for sid in active_sids:
            sta = STATION_BY_ID.get(sid)
            per_line = station_line_pos.get(sid)
            if sta is None or not per_line:
                continue
            is_pinned = sid in pinned_station_ids
            p_a, p_b, (scx, scy) = self._station_capsule_endpoints(list(per_line.values()))
            c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], fill=cfg.COLOR_TEXT_PRIMARY if is_pinned else cfg.COLOR_TEXT_SUBTLE, width=max(12.0, line_width + 7.0), capstyle=tk.ROUND, tags="dynamic")
            c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], fill=cfg.COLOR_MAP_BG, width=max(8.0, line_width + 3.0), capstyle=tk.ROUND, tags="dynamic")
            lbl_anchor = tk.SW if scx < w - 180 else tk.SE
            lbl_x = max(p_a[0], p_b[0]) + 10.0 if scx < w - 180 else min(p_a[0], p_b[0]) - 10.0
            lbl_y = max(20.0, scy - 8.0)
            t_id = c.create_text(
                lbl_x, lbl_y, text=sta.name, anchor=lbl_anchor,
                fill=cfg.COLOR_TEXT_PRIMARY, font=(cfg.UI_FONT_FAMILY, 8, "bold" if is_pinned else "normal"), tags="dynamic",
            )
            bb = c.bbox(t_id)
            if bb:
                rbox = (bb[0] - 5, bb[1] - 2, bb[2] + 5, bb[3] + 2)
                rect = c.create_rectangle(
                    *rbox,
                    fill=cfg.COLOR_MAP_BG, outline=cfg.COLOR_TEXT_PRIMARY if is_pinned else cfg.COLOR_TEXT_MUTED,
                    width=1.5 if is_pinned else 1.0, tags="dynamic",
                )
                c.tag_lower(rect, t_id)
                dynamic_label_boxes.append((float(rbox[0]), float(rbox[1]), float(rbox[2]), float(rbox[3])))
                if is_pinned:
                    self.dynamic_station_label_hit_targets.append(
                        (sid, float(rbox[0]), float(rbox[1]), float(rbox[2]), float(rbox[3]), sta.name)
                    )
        return dynamic_label_boxes

    def _draw_callout_card(
        self,
        c: tk.Canvas,
        w: int,
        h: int,
        anchor_x: float,
        anchor_y: float,
        card_txt: str,
        border_color: str,
        obstacles: Sequence[Tuple[float, float, float, float]],
        track_segments: Sequence[Tuple[Tuple[float, float], Tuple[float, float]]],
        line_width: int,
        box_tag: str,
        text_tag: str,
    ) -> None:
        """Measure, position, and draw a floating obstacle-free callout card with optional leader."""
        card_fnt = self.get_label_font(8, True)
        lines = card_txt.split("\n")
        box_w = max(float(card_fnt.measure(ln)) for ln in lines) + 18.0
        box_h = float(card_fnt.metrics("linespace")) * len(lines) + 14.0

        bx0, by0, bx1, by1 = choose_callout_box(
            anchor_x=anchor_x,
            anchor_y=anchor_y,
            box_w=box_w,
            box_h=box_h,
            viewport_w=w,
            viewport_h=h,
            obstacle_boxes=obstacles,
            track_segments=track_segments,
            track_pad=max(
                icfg.TRACK_CLEARANCE_MIN_PX,
                line_width * icfg.TRACK_CLEARANCE_LW_MULT + icfg.TRACK_CLEARANCE_OFFSET_PX,
            ),
        )[0]

        lx = max(bx0, min(bx1, anchor_x))
        ly = max(by0, min(by1, anchor_y))
        if math.hypot(lx - anchor_x, ly - anchor_y) > icfg.CALLOUT_LEADER_MIN_DIST_PX:
            c.create_line(
                anchor_x, anchor_y, lx, ly,
                fill=border_color, width=1.4, dash=(3, 2), tags="dynamic",
            )

        c.create_rectangle(
            bx0, by0, bx1, by1,
            fill=cfg.COLOR_MAP_BG, outline=border_color, width=2.5,
            tags=("dynamic", box_tag),
        )
        c.create_text(
            bx0 + 9.0, by0 + 7.0, text=card_txt, anchor=tk.NW,
            fill=cfg.COLOR_TEXT_PRIMARY, font=(cfg.UI_FONT_FAMILY, 8, "bold"),
            tags=("dynamic", text_tag),
        )

    def _draw_train_callout(
        self,
        c: tk.Canvas,
        w: int,
        h: int,
        callout_target: Tuple[TrainPosition, float, float, float],
        positioned: List[Tuple[TrainPosition, str, float, float, float, float, bool, bool, bool]],
        overlapping_idxs: Set[int],
        dynamic_label_boxes: List[Tuple[float, float, float, float]],
        line_width: int,
        smooth_mode: bool,
        smooth_results: Dict[str, SmoothMotionResult],
        last_moved_ts: Optional[datetime],
        now: datetime,
    ) -> None:
        tr, tx, ty, lane_heading = callout_target
        arr_txt = format_arrival_countdown(tr.arrival_time, now, tr.is_approaching, tr.is_delayed)
        age_txt, _ = format_age_timer(tr.prediction_time, now)
        prdt_txt = tr.prediction_time.strftime("%H:%M:%S") if tr.prediction_time else "N/A"
        moved_age_txt, _ = format_age_timer(last_moved_ts, now)
        cardinal = compass_label(lane_heading)
        smooth_line = ""
        if smooth_mode:
            sm = smooth_results.get(train_key(tr))
            if sm is not None:
                off_txt = format_smooth_offset(sm.offset_from_true_miles)
                if sm.holding_station_name:
                    smooth_line = f"\nSmooth: Holding at {sm.holding_station_name} (Δ {off_txt} vs true)"
                else:
                    smooth_line = f"\nSmooth: {sm.speed_mph:.1f} mph ({sm.phase}, Δ {off_txt} vs true)"
        card_txt = (
            f"Train #{tr.run_number} — {tr.line_name}\n"
            f"Dir: [{cardinal}] {tr.direction_label}\n"
            f"Nearest: {tr.nearest_station_name} ({tr.nearest_station_miles:.2f} mi)\n"
            f"Next: {tr.next_station_name}\n"
            f"ETA: {arr_txt}\n"
            f"Prediction Time: {prdt_txt} ({age_txt})\n"
            f"Last Moved: {moved_age_txt}{smooth_line}"
        )

        same_color_train_boxes = self._build_train_obstacle_boxes(
            positioned, overlapping_idxs, route_filter=tr.route_code
        )

        self._draw_callout_card(
            c=c,
            w=w,
            h=h,
            anchor_x=tx,
            anchor_y=ty,
            card_txt=card_txt,
            border_color=tr.line_color,
            obstacles=self.static_visual_boxes + dynamic_label_boxes + same_color_train_boxes,
            track_segments=self.static_track_segs_by_route.get(tr.route_code, ()),
            line_width=line_width,
            box_tag="train_callout",
            text_tag="train_callout_text",
        )

    def _draw_station_callout(
        self,
        c: tk.Canvas,
        w: int,
        h: int,
        station_id: str,
        visible_route_set: Set[str],
        station_line_pos: Dict[str, Dict[str, Tuple[float, float]]],
        trains: Sequence[TrainPosition],
        positioned: List[Tuple[TrainPosition, str, float, float, float, float, bool, bool, bool]],
        overlapping_idxs: Set[int],
        dynamic_label_boxes: List[Tuple[float, float, float, float]],
        line_width: int,
        seg_match_fn: Callable[[TrainPosition], Tuple[int, int, float, float]],
        now: datetime,
    ) -> None:
        sta = STATION_BY_ID.get(station_id)
        per_line = station_line_pos.get(station_id)
        if sta is None or not per_line:
            return

        p_a, p_b, (scx, scy) = self._station_capsule_endpoints(list(per_line.values()))
        visible_sta_routes = [r for r in sta.lines if r in visible_route_set]
        accent_color = (
            CTA_LINES[visible_sta_routes[0]].color
            if len(visible_sta_routes) == 1 and visible_sta_routes[0] in CTA_LINES
            else cfg.COLOR_TEXT_PRIMARY
        )
        border_color = (
            cfg.COLOR_YELLOW_TRACK_OUTLINE
            if len(visible_sta_routes) == 1 and visible_sta_routes[0] == "y"
            else accent_color
        )

        # Highlight the clicked station node/capsule clearly on top of static tracks
        c.create_line(
            p_a[0], p_a[1], p_b[0], p_b[1],
            fill=border_color, width=max(16.0, line_width + 10.0),
            capstyle=tk.ROUND, tags=("dynamic", "station_callout_highlight"),
        )
        c.create_line(
            p_a[0], p_a[1], p_b[0], p_b[1],
            fill=cfg.COLOR_MAP_BG, width=max(11.0, line_width + 5.0),
            capstyle=tk.ROUND, tags=("dynamic", "station_callout_highlight"),
        )
        c.create_line(
            p_a[0], p_a[1], p_b[0], p_b[1],
            fill=cfg.COLOR_TEXT_PRIMARY, width=max(6.0, line_width + 1.0),
            capstyle=tk.ROUND, tags=("dynamic", "station_callout_highlight"),
        )

        card_key: Tuple[object, ...] = (
            station_id, int(now.timestamp()), id(trains), tuple(visible_sta_routes),
        )
        if self._station_card_cache is not None and self._station_card_cache[0] == card_key:
            card_txt = self._station_card_cache[1]
        else:
            arrivals = compute_station_next_trains(
                station_id=station_id,
                trains=trains,
                seg_match_fn=seg_match_fn,
                now=now,
                visible_route_set=visible_route_set,
                per_direction=3,
            )
            card_txt = format_station_arrivals_card(
                station_id=station_id,
                arrivals=arrivals,
                visible_route_set=visible_route_set,
            )
            self._station_card_cache = (card_key, card_txt)
        if not card_txt:
            return

        # Avoid covering labels, nodes, ALL visible trains, and same-color track lines
        # (other-colored lines are intentionally excluded so the popup may cover them).
        all_train_boxes = self._build_train_obstacle_boxes(positioned, overlapping_idxs)

        same_color_tracks: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
        for r_code in visible_sta_routes:
            same_color_tracks.extend(self.static_track_segs_by_route.get(r_code, ()))

        self._draw_callout_card(
            c=c,
            w=w,
            h=h,
            anchor_x=scx,
            anchor_y=scy,
            card_txt=card_txt,
            border_color=border_color,
            obstacles=self.static_visual_boxes + dynamic_label_boxes + all_train_boxes,
            track_segments=same_color_tracks,
            line_width=line_width,
            box_tag="station_callout",
            text_tag="station_callout_text",
        )

    @staticmethod
    def _build_train_obstacle_boxes(
        positioned: List[Tuple[TrainPosition, str, float, float, float, float, bool, bool, bool]],
        overlapping_idxs: Set[int],
        route_filter: Optional[str] = None,
    ) -> List[Tuple[float, float, float, float]]:
        boxes: List[Tuple[float, float, float, float]] = []
        for idx_t, (tr_t, _k_t, ptx, pty, _hdg_t, pr_t, _sel_t, _hov_t, _hold_t) in enumerate(positioned):
            if route_filter is not None and tr_t.route_code != route_filter:
                continue
            pad_r = (
                pr_t * cfg.HALF_CIRCLE_SIZE_SCALE if idx_t in overlapping_idxs else pr_t
            ) + icfg.CALLOUT_TRAIN_OBSTACLE_PAD_PX
            boxes.append((ptx - pad_r, pty - pad_r, ptx + pad_r, pty + pad_r))
        return boxes

    @staticmethod
    def _polyline_midpoint_and_normal(
        pts: List[Tuple[float, float]],
    ) -> Optional[Tuple[float, float, float, float]]:
        if len(pts) < 2:
            return None
        seg_lens = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
        total = sum(seg_lens)
        if total < 1e-6:
            return None
        half = total * 0.5
        acc = 0.0
        for i, slen in enumerate(seg_lens):
            if acc + slen >= half or i == len(seg_lens) - 1:
                p0, p1 = pts[i], pts[i + 1]
                t = 0.0 if slen < 1e-6 else (half - acc) / slen
                mx = p0[0] + (p1[0] - p0[0]) * t
                my = p0[1] + (p1[1] - p0[1]) * t
                ux = (p1[0] - p0[0]) / max(slen, 1e-6)
                uy = (p1[1] - p0[1]) / max(slen, 1e-6)
                nx, ny = -uy, ux
                if ny > 0.25 or (abs(ny) <= 0.25 and nx < 0.0):
                    nx, ny = -nx, -ny
                return mx, my, nx, ny
            acc += slen
        return None

    def _draw_bunching_highlights(
        self,
        c: tk.Canvas,
        bunched_edges: Sequence[Tuple[str, int, int]],
        route_polys: Dict[str, List[List[Tuple[float, float]]]],
        line_width: int,
    ) -> None:
        hl_tags = ("dynamic", "bunching_highlight")
        for ref in bunched_edges:
            code, seg_idx, edge_idx = ref
            cached = self.bunched_edge_geom_cache.get(ref)
            if cached is None:
                pts = get_real_edge_display_points(code, seg_idx, edge_idx, route_polys)
                if len(pts) < 2:
                    continue
                flat = [coord for px, py in pts for coord in (round(px), round(py))]
                mid = self._polyline_midpoint_and_normal(pts)
                cached = (flat, mid)
                self.bunched_edge_geom_cache[ref] = cached
            else:
                flat, mid = cached

            c.create_line(
                flat, fill=cfg.COLOR_TEXT_PRIMARY, width=line_width + icfg.BUNCHING_RIM_EXTRA_WIDTH_PX,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=hl_tags,
            )
            c.create_line(
                flat, fill=cfg.COLOR_BUNCHING, width=line_width + icfg.BUNCHING_FILL_EXTRA_WIDTH_PX,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=hl_tags,
            )
            c.create_line(
                flat, fill=cfg.COLOR_MAP_BG, width=line_width + icfg.BUNCHING_HALO_EXTRA_WIDTH_PX,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=hl_tags,
            )
            self._draw_route_stroke(c, flat, code, line_width, hl_tags)

            if mid is not None:
                mx, my, nx, ny = mid
                tip_dist = line_width * 0.5 + icfg.BUNCHING_ARROW_TIP_OFFSET_PX
                tail_dist = tip_dist + icfg.BUNCHING_ARROW_LENGTH_PX
                tx_a, ty_a = mx + nx * tip_dist, my + ny * tip_dist
                sx_a, sy_a = mx + nx * tail_dist, my + ny * tail_dist
                c.create_line(
                    sx_a, sy_a, tx_a, ty_a,
                    fill=cfg.COLOR_TEXT_PRIMARY, width=icfg.BUNCHING_ARROW_OUTLINE_WIDTH_PX,
                    arrow=tk.LAST, arrowshape=(10, 12, 5.5),
                    capstyle=tk.ROUND, tags=("dynamic", "bunching_arrow_outline"),
                )
                c.create_line(
                    sx_a, sy_a, tx_a, ty_a,
                    fill=cfg.COLOR_BUNCHING, width=icfg.BUNCHING_ARROW_FILL_WIDTH_PX,
                    arrow=tk.LAST, arrowshape=(9, 11, 4.2),
                    capstyle=tk.ROUND, tags=("dynamic", "bunching_arrow"),
                )

        if c.find_withtag("station_node"):
            c.tag_lower("bunching_highlight", "station_node")

    def _draw_dynamic_train_layer(
        self,
        *,
        w: int,
        h: int,
        proj: Callable[[float, float], Tuple[float, float]],
        state: Optional[RenderState] = None,
        **legacy_kwargs: object,
    ) -> None:
        if state is not None:
            if legacy_kwargs:
                unexpected = ", ".join(sorted(legacy_kwargs))
                raise TypeError(f"Unexpected keyword arguments with RenderState: {unexpected}")
        else:
            if "visible_routes" not in legacy_kwargs:
                legacy_kwargs["visible_routes"] = tuple(sorted(legacy_kwargs.get("visible_route_set", ())))  # type: ignore[arg-type]
            state = RenderState(**legacy_kwargs)  # type: ignore[arg-type]

        visible_route_set = state.visible_route_set
        sta_mode = state.sta_mode
        trains = state.trains
        selected_train = state.selected_train
        selected_train_key = state.selected_train_key
        hovered_train_key = state.hovered_train_key
        selected_station_id = state.selected_station_id
        hovered_station_id = state.hovered_station_id
        pinned_station_ids = state.pinned_station_ids if state.pinned_station_ids is not None else set()
        smooth_mode = state.smooth_mode
        smooth_results = state.smooth_results if state.smooth_results is not None else {}
        show_bunching = state.show_bunching
        active_bunched_refs = state.active_bunched_refs
        seg_match_fn = state.seg_match_fn
        last_moved_fn = state.last_moved_fn
        now = state.now

        c = self.canvas
        route_polys = self.last_screen_polylines
        station_line_pos = self.last_station_line_pos
        line_width = self.last_line_width
        self.train_hit_targets = []

        if selected_train is not None:
            self._draw_selected_station_highlights(c, selected_train, station_line_pos, line_width, proj)

        train_r = compute_train_radius(line_width)
        hovered_callout: Optional[Tuple[TrainPosition, float, float, float]] = None
        selected_callout: Optional[Tuple[TrainPosition, float, float, float]] = None

        positioned: List[Tuple[TrainPosition, str, float, float, float, float, bool, bool, bool]] = []
        overlap_inputs: List[Tuple[str, float, float, float]] = []
        for tr in trains:
            if tr.route_code not in visible_route_set:
                continue
            key = train_key(tr)
            is_holding = False
            if smooth_mode:
                sm = smooth_results.get(key)
                if sm is not None:
                    seg_match = sm.cached_match
                    is_holding = sm.holding_station_id is not None
                else:
                    seg_match = seg_match_fn(tr)
            else:
                seg_match = seg_match_fn(tr)

            tx, ty, lane_heading = project_train_to_screen_lane(
                raw_lat=tr.lat, raw_lon=tr.lon, route_code=tr.route_code,
                heading_deg=tr.heading, route_screen_polylines=route_polys,
                geo_to_screen=proj, cached_match=seg_match,
            )
            if tx < -40 or tx > w + 40 or ty < -40 or ty > h + 40:
                continue
            is_sel = key == selected_train_key
            is_hov = key == hovered_train_key
            r = train_r + (icfg.TRAIN_HIGHLIGHT_RADIUS_BONUS_PX if (is_sel or is_hov) else 0.0)
            positioned.append((tr, key, tx, ty, lane_heading, r, is_sel, is_hov, is_holding))
            overlap_inputs.append((tr.route_code, tx, ty, r))

        if show_bunching and active_bunched_refs:
            visible_bunched = [ref for ref in active_bunched_refs if ref[0] in visible_route_set]
            if visible_bunched:
                self._draw_bunching_highlights(c, visible_bunched, route_polys, line_width)

        overlapping_idxs = find_overlapping_same_line_indices(overlap_inputs)

        for idx, (tr, key, tx, ty, lane_heading, r, is_sel, is_hov, is_holding) in enumerate(positioned):
            self._draw_train_marker(
                tr, key, tx, ty, lane_heading, r, is_sel, is_hov,
                idx in overlapping_idxs, last_moved_fn(key), now, is_holding=is_holding,
            )
            if is_hov:
                hovered_callout = (tr, tx, ty, lane_heading)
            if is_sel:
                selected_callout = (tr, tx, ty, lane_heading)

        callout_target = hovered_callout or selected_callout

        dynamic_label_boxes = self._draw_off_mode_station_pins(
            c, w, sta_mode, hovered_station_id, pinned_station_ids, station_line_pos, line_width,
        )

        if callout_target is not None:
            self._draw_train_callout(
                c, w, h, callout_target, positioned, overlapping_idxs,
                dynamic_label_boxes, line_width, smooth_mode, smooth_results,
                last_moved_fn(train_key(callout_target[0])), now,
            )
        elif selected_station_id is not None:
            self._draw_station_callout(
                c, w, h, selected_station_id, visible_route_set, station_line_pos,
                trains, positioned, overlapping_idxs, dynamic_label_boxes,
                line_width, seg_match_fn, now,
            )
