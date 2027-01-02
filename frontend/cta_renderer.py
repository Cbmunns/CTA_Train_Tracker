"""Viewport camera transform and two-layer Tkinter map canvas renderer."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Sequence

from backend.cta_api import TrainPosition, format_age_timer, format_arrival_countdown, train_key
from config import cta_config as cfg, cta_internals_config as icfg
from engine.cta_bunching import age_color, compute_station_next_trains, format_station_arrivals_card
from engine.cta_data import (
    CHICAGO_RIVER_LINES, CTA_LINES, DISPLAY_TRACK_SEQUENCES, GEO_LABELS, LAKE_MICHIGAN_POLYGON,
    LOOP_ONE_WAY_ARROWS, MAP_LAT_MAX, MAP_LAT_MIN, MAP_LON_MAX, MAP_LON_MIN, STATIONS, STATION_BY_ID,
    compass_label, compute_corridor_lanes, get_display_latlon, get_real_edge_display_points, project_train_to_screen_lane,
)
from engine.cta_labels import LabelLayoutResult, StationLabelInput, choose_callout_box, compute_station_label_layout
from engine.cta_motion import SmoothMotionResult, format_smooth_offset


def compute_train_radius(line_width: int) -> float:
    return max(icfg.TRAIN_BASE_RADIUS_MIN_PX, min(icfg.TRAIN_BASE_RADIUS_MAX_PX, line_width * icfg.TRAIN_BASE_RADIUS_LW_MULT + icfg.TRAIN_BASE_RADIUS_OFFSET_PX)) * cfg.TRAIN_SIZE_SCALE


def right_side_unit_vector(heading_deg: float) -> tuple[float, float]:
    rad = math.radians(heading_deg)
    return math.cos(rad), math.sin(rad)


def right_half_circle_arc_start(heading_deg: float) -> float:
    return (90.0 - heading_deg) % 360.0


def find_overlapping_same_line_indices(items: list[tuple[str, float, float, float]], touch_margin: float = icfg.TRAIN_OVERLAP_TOUCH_MARGIN_PX) -> set[int]:
    by_route: dict[str, list[tuple[int, float, float, float]]] = {}
    for i, (c, x, y, r) in enumerate(items):
        by_route.setdefault(c, []).append((i, x, y, r))
    out: set[int] = set()
    for grp in by_route.values():
        for i in range(len(grp)):
            ii, xi, yi, ri = grp[i]
            for j in range(i + 1, len(grp)):
                ij, xj, yj, rj = grp[j]
                lim = ri + rj + touch_margin
                if (xj - xi) ** 2 + (yj - yi) ** 2 <= lim * lim:
                    out.update((ii, ij))
    return out


def format_center_age_counter(age_seconds: int) -> str:
    return "" if age_seconds < 0 else (str(age_seconds) if age_seconds < cfg.CENTER_COUNTER_MAX_SECONDS else f"{age_seconds // 60}m")


@dataclass(frozen=True)
class RenderState:
    visible_routes: tuple[str, ...]
    visible_route_set: set[str]
    sta_mode: str
    trains: Sequence[TrainPosition]
    selected_train: TrainPosition | None
    selected_train_key: str | None
    hovered_train_key: str | None
    hovered_station_id: str | None
    pinned_station_ids: set[str]
    smooth_mode: bool
    smooth_results: dict[str, SmoothMotionResult]
    show_bunching: bool
    active_bunched_refs: Sequence[tuple[str, int, int]]
    seg_match_fn: Callable[[TrainPosition], tuple[int, int, float, float]]
    last_moved_fn: Callable[[str], datetime | None]
    now: datetime
    selected_station_id: str | None = None
    on_hint_change: Callable[[str], None] | None = None


class MapViewport:
    """Geographic center/zoom state and zero-Tcl screen <-> lat/lon projections."""
    def __init__(self) -> None:
        self.center_lat = (MAP_LAT_MIN + MAP_LAT_MAX) * 0.5
        self.center_lon = (MAP_LON_MIN + MAP_LON_MAX) * 0.5
        self.zoom = 1.0
        self.cos_lat = icfg.CHICAGO_COS_LAT

    def base_scale_for(self, w: int, h: int) -> float:
        return min((w - icfg.MAP_FIT_PAD_X_PX) / ((MAP_LON_MAX - MAP_LON_MIN) * self.cos_lat), (h - icfg.MAP_FIT_PAD_Y_PX) / (MAP_LAT_MAX - MAP_LAT_MIN))

    def make_projector(self, w: int, h: int) -> Callable[[float, float], tuple[float, float]]:
        cw, ch = max(200, w), max(200, h)
        scale = self.base_scale_for(cw, ch) * self.zoom
        ls, hw, hh, clat, clon = self.cos_lat * scale, cw * 0.5, ch * 0.5, self.center_lat, self.center_lon
        return lambda lat, lon: (hw + (lon - clon) * ls, hh - (lat - clat) * scale)

    def geo_to_screen(self, lat: float, lon: float, w: int, h: int) -> tuple[float, float]:
        return self.make_projector(w, h)(lat, lon)

    def screen_to_geo(self, x: float, y: float, w: int, h: int) -> tuple[float, float]:
        cw, ch = max(200, w), max(200, h)
        scale = self.base_scale_for(cw, ch) * self.zoom
        return self.center_lat - (y - ch * 0.5) / scale, self.center_lon + (x - cw * 0.5) / (self.cos_lat * scale)

    def fit_to_network(self) -> None:
        self.center_lat, self.center_lon, self.zoom = (MAP_LAT_MIN + MAP_LAT_MAX) * 0.5, (MAP_LON_MIN + MAP_LON_MAX) * 0.5, 1.0

    def focus_loop(self) -> None:
        self.center_lat, self.center_lon, self.zoom = cfg.LOOP_FOCUS_LAT, cfg.LOOP_FOCUS_LON, cfg.LOOP_FOCUS_ZOOM

    def zoom_by(self, factor: float, w: int, h: int, pivot_xy: tuple[float, float] | None = None) -> bool:
        new_z = max(cfg.ZOOM_MIN, min(cfg.ZOOM_MAX, self.zoom * factor))
        if abs(new_z - self.zoom) < 1e-6:
            return False
        if pivot_xy is not None:
            lb, ob = self.screen_to_geo(*pivot_xy, w, h)
            self.zoom = new_z
            la, oa = self.screen_to_geo(*pivot_xy, w, h)
            self.center_lat += lb - la
            self.center_lon += ob - oa
        else:
            self.zoom = new_z
        return True


class MapCanvasRenderer:
    """Two-layer Tk Canvas renderer: cached static network layer + fast dynamic train layer."""
    def __init__(self, canvas: tk.Canvas, viewport: MapViewport) -> None:
        self.canvas, self.viewport = canvas, viewport
        self.train_hit_targets: list[tuple[str, float, float, float, TrainPosition]] = []
        self.station_hit_targets: list[tuple[str, float, float, float, float, str]] = []
        self.station_label_hit_targets: list[tuple[str, float, float, float, float, str]] = []
        self.dynamic_station_label_hit_targets: list[tuple[str, float, float, float, float, str]] = []
        self.last_screen_polylines = {}
        self.last_station_line_pos: dict[str, dict[str, tuple[float, float]]] = {}
        self.static_visual_boxes: list[tuple[float, float, float, float]] = []
        self.static_track_segs_by_route: dict[str, list[tuple[tuple[float, float], tuple[float, float]]]] = {}
        self.bunched_edge_geom_cache: dict[tuple[str, int, int], tuple[list[int], tuple[float, float, float, float] | None]] = {}
        self.static_layer_key: tuple[object, ...] | None = None
        self.last_line_width = icfg.LINE_WIDTH_MIN
        self._label_fonts: dict[tuple[int, bool], tkfont.Font] = {}
        self._counter_measure_cache: dict[tuple[str, int], tuple[float, float]] = {}

    def get_label_font(self, size: int, bold: bool) -> tkfont.Font:
        k = (size, bold)
        fnt = self._label_fonts.get(k)
        if fnt is None:
            fnt = self._label_fonts[k] = tkfont.Font(family=cfg.UI_FONT_FAMILY, size=size, weight="bold" if bold else "normal")
        return fnt

    def measure_label_text(self, text: str, size: int, bold: bool) -> tuple[float, float]:
        f = self.get_label_font(size, bold)
        return float(f.measure(text)), float(f.metrics("linespace"))

    def find_train_at(self, x: float, y: float) -> str | None:
        best_k, best_d = None, float("inf")
        for k, tx, ty, r, _ in self.train_hit_targets:
            d = math.hypot(x - tx, y - ty)
            if d <= max(icfg.TRAIN_HIT_MIN_RADIUS_PX, r + icfg.TRAIN_HIT_EXTRA_PAD_PX) and d < best_d:
                best_k, best_d = k, d
        return best_k

    def find_station_at(self, x: float, y: float, pad: float = icfg.STATION_HIT_PAD_PX, include_labels: bool = True) -> str | None:
        def _hit(targets, p: float) -> str | None:
            bs, bd = None, float("inf")
            for sid, x0, y0, x1, y1, _ in targets:
                if x0 - p <= x <= x1 + p and y0 - p <= y <= y1 + p:
                    d = math.hypot(x - (x0 + x1) * 0.5, y - (y0 + y1) * 0.5)
                    if d < bd:
                        bs, bd = sid, d
            return bs
        res = _hit(self.station_hit_targets, pad)
        if res is not None or not include_labels:
            return res
        return _hit(self.dynamic_station_label_hit_targets, 2.0) or _hit(self.station_label_hit_targets, 2.0)

    @staticmethod
    def _capsule_ends(pts: list[tuple[float, float]]):
        cx, cy = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        if len(pts) == 1:
            return pts[0], pts[0], pts[0]
        ba, bb, bd2 = pts[0], pts[1], -1.0
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                d2 = (pts[i][0] - pts[j][0]) ** 2 + (pts[i][1] - pts[j][1]) ** 2
                if d2 > bd2:
                    ba, bb, bd2 = pts[i], pts[j], d2
        return ba, bb, (cx, cy)

    def redraw(self, state: RenderState | None = None, *, force_static: bool = False, **legacy) -> None:
        if state is None:
            state = RenderState(**legacy)
        elif legacy:
            raise TypeError(f"Unexpected kwargs with RenderState: {', '.join(sorted(legacy))}")
        c, w, h = self.canvas, self.canvas.winfo_width(), self.canvas.winfo_height()
        if w < 50 or h < 50:
            return
        proj = self.viewport.make_projector(w, h)
        skey = (w, h, round(self.viewport.center_lat, 6), round(self.viewport.center_lon, 6),
                round(self.viewport.zoom, 4), state.visible_routes, state.sta_mode)
        if force_static or skey != self.static_layer_key:
            c.delete("all")
            self.static_layer_key = skey
            self._draw_static(w, h, state.visible_routes, state.sta_mode, proj, state.on_hint_change)
        else:
            c.delete("dynamic")
        self._draw_dynamic(w=w, h=h, proj=proj, state=state)

    @staticmethod
    def _stroke_route(c: tk.Canvas, flat: list[int], code: str, lw: int, tags: object) -> None:
        if code == "y":
            c.create_line(flat, fill=cfg.COLOR_YELLOW_TRACK_OUTLINE, width=lw, capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags)
            c.create_line(flat, fill=CTA_LINES[code].color, width=max(1, lw - 2), capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags)
        else:
            c.create_line(flat, fill=CTA_LINES[code].color, width=lw, capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags)

    def _draw_static(self, w: int, h: int, vis_routes: tuple[str, ...], sta_mode: str, proj, on_hint) -> None:
        c, z = self.canvas, self.viewport.zoom
        gs = icfg.GRID_STEP_DEG
        lg = math.floor(MAP_LON_MIN / gs) * gs
        while lg <= MAP_LON_MAX + 0.08:
            x, _ = proj(MAP_LAT_MIN, lg)
            if -20 <= x <= w + 20:
                c.create_line(x, 0, x, h, fill=cfg.COLOR_GRID_LINE, width=1, tags="static")
            lg += gs
        lat_g = math.floor(MAP_LAT_MIN / gs) * gs
        while lat_g <= MAP_LAT_MAX + 0.08:
            _, y = proj(lat_g, MAP_LON_MIN)
            if -20 <= y <= h + 20:
                c.create_line(0, y, w, y, fill=cfg.COLOR_GRID_LINE, width=1, tags="static")
            lat_g += gs
        c.create_polygon([v for lat, lon in LAKE_MICHIGAN_POLYGON for v in proj(lat, lon)],
                         fill=cfg.COLOR_LAKE_FILL, outline=cfg.COLOR_LAKE_OUTLINE, width=1.5, tags="static")
        rw = max(2, int(2.5 * min(2.0, z ** 0.4)))
        for river in CHICAGO_RIVER_LINES:
            c.create_line([v for lat, lon in river for v in proj(lat, lon)], fill=cfg.COLOR_RIVER_LINE, width=rw, capstyle=tk.ROUND, joinstyle=tk.ROUND, tags="static")
        geo_boxes = []
        for txt, lat, lon, fs in GEO_LABELS:
            x, y = proj(lat, lon)
            if -40 <= x <= w + 40 and -20 <= y <= h + 20:
                bb = c.bbox(c.create_text(x, y, text=txt, fill=cfg.COLOR_GEO_LABEL_LAKE if txt == "LAKE MICHIGAN" else cfg.COLOR_GEO_LABEL_LAND,
                                          font=(cfg.UI_FONT_FAMILY, fs, "bold"), tags="static"))
                if bb:
                    geo_boxes.append(tuple(float(v) for v in bb))

        lw = max(icfg.LINE_WIDTH_MIN, min(icfg.LINE_WIDTH_MAX, int(round(icfg.LINE_WIDTH_BASE + icfg.LINE_WIDTH_ZOOM_SLOPE * min(icfg.LINE_WIDTH_ZOOM_CAP, z)))))
        self.last_line_width = lw
        gap = float(lw) + (icfg.LANE_GAP_LOW_ZOOM_PAD_PX if z < icfg.LANE_GAP_ZOOM_THRESHOLD else icfg.LANE_GAP_HIGH_ZOOM_PAD_PX)
        cr = max(icfg.CORNER_RADIUS_MIN_PX, min(icfg.CORNER_RADIUS_MAX_PX, icfg.CORNER_RADIUS_BASE_PX + z * icfg.CORNER_RADIUS_ZOOM_SLOPE))
        polys, sta_pos, _ = compute_corridor_lanes(vis_routes, proj, gap, cr)
        self.last_screen_polylines, self.last_station_line_pos = polys, sta_pos
        self.bunched_edge_geom_cache.clear()

        for code in icfg.TRACK_DRAW_ORDER:
            if code not in polys:
                continue
            flats = [[v for px, py in (sp.drawable_points() if hasattr(sp, "drawable_points") else sp) for v in (round(px), round(py))]
                     for sp in polys[code] if len(sp.drawable_points() if hasattr(sp, "drawable_points") else sp) >= 2]
            for f in flats:
                c.create_line(f, fill=cfg.COLOR_MAP_BG, width=lw + 2, capstyle=tk.ROUND, joinstyle=tk.ROUND, tags="static")
            for f in flats:
                self._stroke_route(c, f, code, lw, "static")

        if z >= cfg.LOOP_ARROWS_MIN_ZOOM:
            self._draw_loop_arrows(c, polys, lw)
        if "red" in vis_routes and "blue" in vis_routes:
            jb, jr = sta_pos.get("40070", {}).get("blue"), sta_pos.get("40560", {}).get("red")
            if jb and jr and math.hypot(jr[0] - jb[0], jr[1] - jb[1]) >= 8.0:
                c.create_line(*jb, *jr, fill=cfg.COLOR_TEXT_PRIMARY, width=max(1.8, lw * 0.36), tags=("static", "loop_transfer_link"))
            wb, lr = sta_pos.get("40370", {}).get("blue"), sta_pos.get("41660", {}).get("red")
            if wb and lr and math.hypot(lr[0] - wb[0], lr[1] - wb[1]) >= 12.0:
                cx_m, cy_m = (wb[0] + lr[0]) * 0.5, (wb[1] + lr[1]) * 0.5 - 6.0
                pts_q = [v for k in range(7) for t in (k / 6.0,) for v in ((1 - t) ** 2 * wb[0] + 2 * (1 - t) * t * cx_m + t * t * lr[0], (1 - t) ** 2 * wb[1] + 2 * (1 - t) * t * cy_m + t * t * lr[1])]
                c.create_line(pts_q, fill=cfg.COLOR_TRANSFER_PEDWAY, width=max(1.4, lw * 0.30), dash=(3, 3), capstyle=tk.ROUND, tags=("static", "loop_transfer_link"))

        nr = max(icfg.STATION_NODE_RADIUS_MIN_PX, min(icfg.STATION_NODE_RADIUS_MAX_PX, lw * icfg.STATION_NODE_RADIUS_LW_MULT))
        sta_inputs, node_boxes = [], []
        self.station_hit_targets = []
        for s in STATIONS:
            pl = sta_pos.get(s.station_id)
            if not pl:
                continue
            pts, lhere = list(pl.values()), tuple(pl)
            pa, pb, (cx, cy) = self._capsule_ends(pts)
            if not (-40 <= cx <= w + 40 and -40 <= cy <= h + 40):
                continue
            if len(lhere) >= 2 and math.hypot(pb[0] - pa[0], pb[1] - pa[1]) >= 1.5:
                po = max(nr * 2.15, lw + 3.6)
                c.create_line(*pa, *pb, fill=cfg.COLOR_TEXT_PRIMARY, width=po + 2.6, capstyle=tk.ROUND, tags=("static", "station_node"))
                c.create_line(*pa, *pb, fill=cfg.COLOR_MAP_BG, width=po - 0.6, capstyle=tk.ROUND, tags=("static", "station_node"))
                hp = (po + 2.6) * 0.5
                bb = (min(pa[0], pb[0]) - hp, min(pa[1], pb[1]) - hp, max(pa[0], pb[0]) + hp, max(pa[1], pb[1]) + hp)
            else:
                tx, ty = pts[0]
                r = nr + (icfg.TERMINAL_NODE_RADIUS_BONUS_PX if s.is_terminal else 0.0)
                bold_n = s.is_terminal or s.is_transfer
                c.create_oval(tx - r, ty - r, tx + r, ty + r, fill=cfg.COLOR_MAP_BG,
                              outline=cfg.COLOR_TEXT_PRIMARY if bold_n else CTA_LINES[lhere[0]].color,
                              width=2.0 if bold_n else 1.5, tags=("static", "station_node"))
                bb = (tx - r - 1, ty - r - 1, tx + r + 1, ty + r + 1)
            node_boxes.append(bb)
            self.station_hit_targets.append((s.station_id, *bb, s.name))
            sta_inputs.append(StationLabelInput(s.station_id, s.name, lhere, s.is_terminal, s.is_transfer, cx, cy, bb))

        layout = compute_station_label_layout(sta_inputs, polys, node_boxes, sta_mode, z, lw, w, h, self.measure_label_text)
        if on_hint is not None:
            on_hint(f"Showing {layout.total_candidates - layout.hidden_count}/{layout.total_candidates} stops — zoom in for more"
                    if (sta_mode == "All" and layout.hidden_count > 0) else "Hover/click train or click station")
        self._draw_labels(c, layout)
        self.static_visual_boxes = list(node_boxes) + geo_boxes + [it.box for it in layout.items]
        self.static_track_segs_by_route = {
            rc: [(src[i], src[i + 1]) for p in pls for src in (p.drawable_points() if hasattr(p, "drawable_points") else p,)
                 for i in range(len(src) - 1) if max(src[i][0], src[i + 1][0]) >= -20 and min(src[i][0], src[i + 1][0]) <= w + 20
                 and max(src[i][1], src[i + 1][1]) >= -20 and min(src[i][1], src[i + 1][1]) <= h + 20]
            for rc, pls in polys.items()
        }

    def _draw_labels(self, c: tk.Canvas, layout: LabelLayoutResult) -> None:
        self.station_label_hit_targets = []
        for it in layout.items:
            if it.displacement > cfg.LEADER_MIN_DISP_PX:
                x0, y0, x1, y1 = it.box
                c.create_line(it.station_cx, it.station_cy, max(x0, min(x1, it.station_cx)), max(y0, min(y1, it.station_cy)),
                              fill=cfg.COLOR_LEADER_LINE, width=1, dash=(2, 2), tags="static")
        for it in layout.items:
            if it.angle != 0.0:
                row = it.rows[0]
                bb = c.bbox(c.create_text(it.anchor_x, it.anchor_y, text=row.text, anchor=it.tk_anchor, angle=it.angle,
                                          fill=row.text_color, font=(cfg.UI_FONT_FAMILY, it.font_size, "bold" if row.bold else "normal"), tags="static"))
                if row.station_id:
                    hb = tuple(float(v) for v in bb) if bb else it.box
                    self.station_label_hit_targets.append((row.station_id, *hb, row.text))
            else:
                x0, y0, x1, y1 = it.box
                c.create_rectangle(x0, y0, x1, y1, fill=cfg.COLOR_MAP_BG, outline=cfg.COLOR_SASH if it.is_multi else "",
                                   width=1 if it.is_multi else 0, tags="static")
                single = len(it.rows) == 1
                for ri, row in enumerate(it.rows):
                    ry0 = y0 + 2.0 + ri * it.line_h
                    rcy = ry0 + it.line_h * 0.5
                    tx = x0 + 3.0
                    if it.is_multi:
                        dx = x0 + 6.0
                        c.create_oval(dx - 2.8, rcy - 2.8, dx + 2.8, rcy + 2.8, fill=CTA_LINES[row.primary_line].color,
                                      outline=cfg.COLOR_YELLOW_SWATCH_OUTLINE if row.primary_line == "y" else "",
                                      width=0.8 if row.primary_line == "y" else 0, tags="static")
                        tx = x0 + it.swatch_w + 2.0
                    c.create_text(tx, rcy, text=row.text, anchor=tk.W, fill=row.text_color,
                                  font=(cfg.UI_FONT_FAMILY, it.font_size, "bold" if row.bold else "normal"), tags="static")
                    if row.station_id:
                        self.station_label_hit_targets.append((row.station_id, x0, y0 if single else ry0, x1, y1 if single else ry0 + it.line_h, row.text))

    @staticmethod
    def _draw_loop_arrows(c: tk.Canvas, polys, lw: int) -> None:
        cs = max(2.4, min(4.2, lw * 0.62))
        sw = max(1.3, cs * 0.36)
        for code, pairs in LOOP_ONE_WAY_ARROWS.items():
            pls, seqs = polys.get(code), DISPLAY_TRACK_SEQUENCES.get(code)
            if not pls or not seqs:
                continue
            seq, rpts = seqs[0], getattr(pls[0], "raw_points", pls[0])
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
                        ca, sa = dx / sl, dy / sl
                        for t in ((0.38, 0.62) if sl > icfg.LOOP_ARROW_DOUBLE_SEG_LEN_PX else (0.5,)):
                            mx, my = x1 + dx * t, y1 + dy * t
                            c.create_line(
                                mx - cs * 0.52 * ca + cs * 0.62 * sa, my - cs * 0.52 * sa - cs * 0.62 * ca,
                                mx + cs * 0.52 * ca, my + cs * 0.52 * sa,
                                mx - cs * 0.52 * ca - cs * 0.62 * sa, my - cs * 0.52 * sa + cs * 0.62 * ca,
                                fill=cfg.COLOR_MAP_BG, width=sw, capstyle=tk.ROUND, joinstyle=tk.ROUND,
                                tags=("static", "loop_direction_arrow"),
                            )
                        break

    def _draw_callout_card(
        self, c: tk.Canvas, w: int, h: int, ax: float, ay: float, txt: str, border: str,
        obstacles, segs, lw: int, box_tag: str, text_tag: str,
    ) -> None:
        fnt = self.get_label_font(8, True)
        lines = txt.split("\n")
        bw = max(float(fnt.measure(ln)) for ln in lines) + 18.0
        bh = float(fnt.metrics("linespace")) * len(lines) + 14.0
        x0, y0, x1, y1 = choose_callout_box(
            ax, ay, bw, bh, w, h, obstacles, segs,
            max(icfg.TRACK_CLEARANCE_MIN_PX, lw * icfg.TRACK_CLEARANCE_LW_MULT + icfg.TRACK_CLEARANCE_OFFSET_PX),
        )[0]
        lx, ly = max(x0, min(x1, ax)), max(y0, min(y1, ay))
        if math.hypot(lx - ax, ly - ay) > icfg.CALLOUT_LEADER_MIN_DIST_PX:
            c.create_line(ax, ay, lx, ly, fill=border, width=1.4, dash=(3, 2), tags="dynamic")
        c.create_rectangle(x0, y0, x1, y1, fill=cfg.COLOR_MAP_BG, outline=border, width=2.5, tags=("dynamic", box_tag))
        c.create_text(x0 + 9.0, y0 + 7.0, text=txt, anchor=tk.NW, fill=cfg.COLOR_TEXT_PRIMARY,
                      font=(cfg.UI_FONT_FAMILY, 8, "bold"), tags=("dynamic", text_tag))

    def _draw_bunching(self, c: tk.Canvas, refs: Sequence[tuple[str, int, int]], polys, lw: int) -> None:
        tags = ("dynamic", "bunching_highlight")
        for ref in refs:
            cached = self.bunched_edge_geom_cache.get(ref)
            if cached is None:
                pts = get_real_edge_display_points(*ref, polys)
                if len(pts) < 2:
                    continue
                flat = [v for px, py in pts for v in (round(px), round(py))]
                slens = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
                tot = sum(slens)
                mid = None
                if tot >= 1e-6:
                    acc, half = 0.0, tot * 0.5
                    for i, sl in enumerate(slens):
                        if acc + sl >= half or i == len(slens) - 1:
                            p0, p1 = pts[i], pts[i + 1]
                            t = 0.0 if sl < 1e-6 else (half - acc) / sl
                            ux, uy = (p1[0] - p0[0]) / max(sl, 1e-6), (p1[1] - p0[1]) / max(sl, 1e-6)
                            nx, ny = -uy, ux
                            if ny > 0.25 or (abs(ny) <= 0.25 and nx < 0.0):
                                nx, ny = -nx, -ny
                            mid = (p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t, nx, ny)
                            break
                        acc += sl
                cached = self.bunched_edge_geom_cache[ref] = (flat, mid)
            flat, mid = cached
            for col, wid in ((cfg.COLOR_TEXT_PRIMARY, lw + icfg.BUNCHING_RIM_EXTRA_WIDTH_PX),
                             (cfg.COLOR_BUNCHING, lw + icfg.BUNCHING_FILL_EXTRA_WIDTH_PX),
                             (cfg.COLOR_MAP_BG, lw + icfg.BUNCHING_HALO_EXTRA_WIDTH_PX)):
                c.create_line(flat, fill=col, width=wid, capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags)
            self._stroke_route(c, flat, ref[0], lw, tags)
            if mid is not None:
                mx, my, nx, ny = mid
                td = lw * 0.5 + icfg.BUNCHING_ARROW_TIP_OFFSET_PX
                sd = td + icfg.BUNCHING_ARROW_LENGTH_PX
                c.create_line(mx + nx * sd, my + ny * sd, mx + nx * td, my + ny * td, fill=cfg.COLOR_TEXT_PRIMARY,
                              width=icfg.BUNCHING_ARROW_OUTLINE_WIDTH_PX, arrow=tk.LAST, arrowshape=(10, 12, 5.5),
                              capstyle=tk.ROUND, tags=("dynamic", "bunching_arrow_outline"))
                c.create_line(mx + nx * sd, my + ny * sd, mx + nx * td, my + ny * td, fill=cfg.COLOR_BUNCHING,
                              width=icfg.BUNCHING_ARROW_FILL_WIDTH_PX, arrow=tk.LAST, arrowshape=(9, 11, 4.2),
                              capstyle=tk.ROUND, tags=("dynamic", "bunching_arrow"))
        if c.find_withtag("station_node"):
            # Keep neon-yellow bunching strokes below station dots; pointer arrows stay on top.
            c.tag_lower("bunching_highlight", "station_node")

    def _draw_train_marker(self, tr: TrainPosition, key: str, tx: float, ty: float, hdg: float, r: float,
                           is_sel: bool, is_hov: bool, is_half: bool, moved_ts: datetime | None, now: datetime, is_holding: bool) -> None:
        c = self.canvas
        rad = math.radians(hdg)
        dx, dy = math.sin(rad), -math.cos(rad)
        px, py = right_side_unit_vector(hdg)
        ring = ((3.5 if is_half else 4.0, cfg.COLOR_TEXT_PRIMARY, 2.5, ()) if (is_sel or is_hov)
                else ((2.8 if is_half else 3.5, cfg.COLOR_HOLDING, 2.2, (3, 2)) if is_holding
                      else ((2.5 if is_half else 3.0, cfg.COLOR_DELAYED, 2.0, ()) if tr.is_delayed else None)))
        _, age_sec = format_age_timer(moved_ts, now)
        acol = age_color(age_sec)

        if is_half:
            er = r * cfg.HALF_CIRCLE_SIZE_SCALE
            hx, hy, astart = tx + px * 0.8, ty + py * 0.8, right_half_circle_arc_start(hdg)
            if ring is not None:
                kw = {"start": astart, "extent": -180, "style": tk.CHORD, "fill": "", "outline": ring[1], "width": ring[2], "tags": "dynamic"}
                if ring[3]:
                    kw["dash"] = ring[3]
                hr = er + ring[0]
                c.create_arc(hx - hr, hy - hr, hx + hr, hy + hr, **kw)
            c.create_arc(hx - er, hy - er, hx + er, hy + er, start=astart, extent=-180, style=tk.CHORD,
                         fill=tr.line_color, outline=cfg.COLOR_MAP_BG, width=1.8, tags="dynamic")
            al, aw = max(5.5, er * 0.56) * cfg.ARROW_SIZE_SCALE, max(4.0, er * 0.42) * cfg.ARROW_SIZE_SCALE
            ex, ey = hx + px * (er * 0.32), hy + py * (er * 0.32)
            c.create_polygon(ex + dx * (er + al * 0.65), ey + dy * (er + al * 0.65),
                             ex + dx * (er - 2.0) + px * aw, ey + dy * (er - 2.0) + py * aw,
                             ex + dx * (er - 2.0) - px * aw * 0.6, ey + dy * (er - 2.0) - py * aw * 0.6,
                             fill=acol, outline=cfg.COLOR_MAP_BG, width=0.9, tags=("dynamic", "train_arrow"))
            cx_d, cy_d, cmax, csz = hx + px * (er * 0.42), hy + py * (er * 0.42), (er - 1.5) * 1.15, (8 if er >= 15.0 else (7 if er >= 11.5 else 6))
            self.train_hit_targets.append((key, cx_d, cy_d, er * 0.85, tr))
        else:
            if ring is not None:
                kw = {"fill": "", "outline": ring[1], "width": ring[2], "tags": "dynamic"}
                if ring[3]:
                    kw["dash"] = ring[3]
                rr = r + ring[0]
                c.create_oval(tx - rr, ty - rr, tx + rr, ty + rr, **kw)
            c.create_oval(tx - r, ty - r, tx + r, ty + r, fill=tr.line_color, outline=cfg.COLOR_MAP_BG, width=2.0, tags="dynamic")
            al, aw = max(5.5, r * 0.62) * cfg.ARROW_SIZE_SCALE, max(4.2, r * 0.48) * cfg.ARROW_SIZE_SCALE
            c.create_polygon(tx + dx * (r + al), ty + dy * (r + al),
                             tx + dx * (r - 1.5) + px * aw, ty + dy * (r - 1.5) + py * aw,
                             tx + dx * (r - 1.5) - px * aw, ty + dy * (r - 1.5) - py * aw,
                             fill=acol, outline=cfg.COLOR_MAP_BG, width=0.9, tags=("dynamic", "train_arrow"))
            cx_d, cy_d, cmax, csz = tx, ty, (r - 2.2) * 1.9, (8 if r >= 12.0 else (7 if r >= 9.5 else 6))
            self.train_hit_targets.append((key, tx, ty, r, tr))

        if self.viewport.zoom >= cfg.TRAIN_COUNTER_MIN_ZOOM:
            ctxt = format_center_age_counter(age_sec)
            if ctxt:
                ck = (ctxt, csz)
                dims = self._counter_measure_cache.get(ck)
                if dims is None:
                    if len(self._counter_measure_cache) >= 512:
                        self._counter_measure_cache.clear()
                    dims = self._counter_measure_cache[ck] = self.measure_label_text(ctxt, csz, True)
                if dims[0] <= cmax and dims[1] <= cmax + 2.0:
                    c.create_text(cx_d, cy_d, text=ctxt, anchor=tk.CENTER, fill=tr.text_color,
                                  font=(cfg.UI_FONT_FAMILY, csz, "bold"), tags="dynamic")

    def _draw_dynamic(self, *, w: int, h: int, proj, state: RenderState) -> None:
        c, polys, sta_pos, lw = self.canvas, self.last_screen_polylines, self.last_station_line_pos, self.last_line_width
        self.train_hit_targets = []
        vis = state.visible_route_set
        if state.selected_train is not None:
            for sid, rcol in ((state.selected_train.nearest_station_id, cfg.COLOR_NEAREST_STATION_RING),
                              (state.selected_train.next_station_id, cfg.COLOR_NEXT_STATION_RING)):
                pl = sta_pos.get(sid)
                if pl:
                    pa, pb, _ = self._capsule_ends(list(pl.values()))
                    for col, wid, dash in ((rcol, max(20.0, lw + 13.0), (4, 3)), (cfg.COLOR_MAP_BG, max(15.0, lw + 8.0), ()),
                                           (cfg.COLOR_TEXT_PRIMARY, max(8.0, lw + 4.0), ()), (cfg.COLOR_MAP_BG, max(5.0, lw + 1.0), ())):
                        kw = {"fill": col, "width": wid, "capstyle": tk.ROUND, "tags": "dynamic"}
                        if dash:
                            kw["dash"] = dash
                        c.create_line(*pa, *pb, **kw)
                elif sid in STATION_BY_ID:
                    sx, sy = proj(*get_display_latlon(sid))
                    c.create_oval(sx - 11, sy - 11, sx + 11, sy + 11, outline=rcol, width=2.5, dash=(3, 2), tags="dynamic")

        train_r = compute_train_radius(lw)
        positioned, ov_in = [], []
        for tr in state.trains:
            if tr.route_code not in vis:
                continue
            k, sm, hold = train_key(tr), (state.smooth_results.get(train_key(tr)) if state.smooth_mode else None), False
            if sm is not None:
                match, hold = sm.cached_match, sm.holding_station_id is not None
            else:
                match = state.seg_match_fn(tr)
            tx, ty, hdg = project_train_to_screen_lane(tr.lat, tr.lon, tr.route_code, tr.heading, polys, proj, cached_match=match)
            if not (-40 <= tx <= w + 40 and -40 <= ty <= h + 40):
                continue
            is_sel, is_hov = k == state.selected_train_key, k == state.hovered_train_key
            r = train_r + (icfg.TRAIN_HIGHLIGHT_RADIUS_BONUS_PX if (is_sel or is_hov) else 0.0)
            positioned.append((tr, k, tx, ty, hdg, r, is_sel, is_hov, hold))
            ov_in.append((tr.route_code, tx, ty, r))

        if state.show_bunching and state.active_bunched_refs:
            v_bunched = [ref for ref in state.active_bunched_refs if ref[0] in vis]
            if v_bunched:
                self._draw_bunching(c, v_bunched, polys, lw)

        ov_idxs = find_overlapping_same_line_indices(ov_in)
        hov_c = sel_c = None
        for idx, (tr, k, tx, ty, hdg, r, is_sel, is_hov, hold) in enumerate(positioned):
            self._draw_train_marker(tr, k, tx, ty, hdg, r, is_sel, is_hov, idx in ov_idxs, state.last_moved_fn(k), state.now, hold)
            if is_hov:
                hov_c = (tr, tx, ty, hdg)
            if is_sel:
                sel_c = (tr, tx, ty, hdg)

        dyn_boxes: list[tuple[float, float, float, float]] = []
        self.dynamic_station_label_hit_targets = []
        if state.sta_mode == "Off":
            sids = [sid for sid in sorted(state.pinned_station_ids) if sid in sta_pos]
            if state.hovered_station_id and state.hovered_station_id in sta_pos and state.hovered_station_id not in sids:
                sids.append(state.hovered_station_id)
            for sid in sids:
                sta, pl = STATION_BY_ID.get(sid), sta_pos.get(sid)
                if not sta or not pl:
                    continue
                pinned = sid in state.pinned_station_ids
                pa, pb, (scx, scy) = self._capsule_ends(list(pl.values()))
                c.create_line(*pa, *pb, fill=cfg.COLOR_TEXT_PRIMARY if pinned else cfg.COLOR_TEXT_SUBTLE, width=max(12.0, lw + 7.0), capstyle=tk.ROUND, tags="dynamic")
                c.create_line(*pa, *pb, fill=cfg.COLOR_MAP_BG, width=max(8.0, lw + 3.0), capstyle=tk.ROUND, tags="dynamic")
                lx = max(pa[0], pb[0]) + 10.0 if scx < w - 180 else min(pa[0], pb[0]) - 10.0
                tid = c.create_text(lx, max(20.0, scy - 8.0), text=sta.name, anchor=tk.SW if scx < w - 180 else tk.SE,
                                    fill=cfg.COLOR_TEXT_PRIMARY, font=(cfg.UI_FONT_FAMILY, 8, "bold" if pinned else "normal"), tags="dynamic")
                bb = c.bbox(tid)
                if bb:
                    rb = (bb[0] - 5, bb[1] - 2, bb[2] + 5, bb[3] + 2)
                    c.tag_lower(c.create_rectangle(*rb, fill=cfg.COLOR_MAP_BG, outline=cfg.COLOR_TEXT_PRIMARY if pinned else cfg.COLOR_TEXT_MUTED,
                                                   width=1.5 if pinned else 1.0, tags="dynamic"), tid)
                    fbox = tuple(float(v) for v in rb)
                    dyn_boxes.append(fbox)
                    if pinned:
                        self.dynamic_station_label_hit_targets.append((sid, *fbox, sta.name))

        # Highlight priority: hovered > selected train callout > clicked station 3+3 arrivals card.
        target = hov_c or sel_c
        if target is not None:
            tr, tx, ty, hdg = target
            arr = format_arrival_countdown(tr.arrival_time, state.now, tr.is_approaching, tr.is_delayed)
            age, _ = format_age_timer(tr.prediction_time, state.now)
            prdt = tr.prediction_time.strftime("%H:%M:%S") if tr.prediction_time else "N/A"
            mage, _ = format_age_timer(state.last_moved_fn(train_key(tr)), state.now)
            sm_ln = ""
            if state.smooth_mode and (sm := state.smooth_results.get(train_key(tr))) is not None:
                off = format_smooth_offset(sm.offset_from_true_miles)
                sm_ln = f"\nSmooth: Holding at {sm.holding_station_name} (Δ {off} vs true)" if sm.holding_station_name else f"\nSmooth: {sm.speed_mph:.1f} mph ({sm.phase}, Δ {off} vs true)"
            txt = (f"Train #{tr.run_number} — {tr.line_name}\nDir: [{compass_label(hdg)}] {tr.direction_label}\n"
                   f"Nearest: {tr.nearest_station_name} ({tr.nearest_station_miles:.2f} mi)\nNext: {tr.next_station_name}\n"
                   f"ETA: {arr}\nPrediction Time: {prdt} ({age})\nLast Moved: {mage}{sm_ln}")
            tboxes = [(ptx - pr_p, pty - pr_p, ptx + pr_p, pty + pr_p)
                      for i, (tt, _, ptx, pty, _, pr, *_) in enumerate(positioned)
                      if tt.route_code == tr.route_code
                      for pr_p in ((pr * cfg.HALF_CIRCLE_SIZE_SCALE if i in ov_idxs else pr) + icfg.CALLOUT_TRAIN_OBSTACLE_PAD_PX,)]
            self._draw_callout_card(c, w, h, tx, ty, txt, tr.line_color, self.static_visual_boxes + dyn_boxes + tboxes,
                                    self.static_track_segs_by_route.get(tr.route_code, ()), lw, "train_callout", "train_callout_text")
        elif state.selected_station_id is not None:
            sta, pl = STATION_BY_ID.get(state.selected_station_id), sta_pos.get(state.selected_station_id)
            if not sta or not pl:
                return
            pa, pb, (scx, scy) = self._capsule_ends(list(pl.values()))
            vsr = [r for r in sta.lines if r in vis]
            bcol = cfg.COLOR_YELLOW_TRACK_OUTLINE if (len(vsr) == 1 and vsr[0] == "y") else (CTA_LINES[vsr[0]].color if (len(vsr) == 1 and vsr[0] in CTA_LINES) else cfg.COLOR_TEXT_PRIMARY)
            for col, wid in ((bcol, max(16.0, lw + 10.0)), (cfg.COLOR_MAP_BG, max(11.0, lw + 5.0)), (cfg.COLOR_TEXT_PRIMARY, max(6.0, lw + 1.0))):
                c.create_line(*pa, *pb, fill=col, width=wid, capstyle=tk.ROUND, tags=("dynamic", "station_callout_highlight"))
            arrs = compute_station_next_trains(state.selected_station_id, state.trains, state.seg_match_fn, state.now, vis, 3)
            txt = format_station_arrivals_card(state.selected_station_id, arrs, vis)
            if not txt:
                return
            tboxes = [(ptx - pr_p, pty - pr_p, ptx + pr_p, pty + pr_p)
                      for i, (_, _, ptx, pty, _, pr, *_) in enumerate(positioned)
                      for pr_p in ((pr * cfg.HALF_CIRCLE_SIZE_SCALE if i in ov_idxs else pr) + icfg.CALLOUT_TRAIN_OBSTACLE_PAD_PX,)]
            same_tr = [seg for rc in vsr for seg in self.static_track_segs_by_route.get(rc, ())]
            self._draw_callout_card(c, w, h, scx, scy, txt, bcol, self.static_visual_boxes + dyn_boxes + tboxes,
                                    same_tr, lw, "station_callout", "station_callout_text")
