"""Interactive desktop map viewer for active Chicago CTA 'L' trains.

Visual design:
- White Chicago map with subtle Lake Michigan shoreline, Chicago River, and grid.
- All 8 CTA rail lines in official colors with non-crossing parallel corridor lanes.
- Single-line circular station nodes and multi-line oval transfer capsules.
- Collision-free station labels (progressive Auto zoom tiers, 45-degree E/W labels,
  compact on-map names, Loop outside-edge rules, interactive Off-mode hover/pin).
- Active live trains (scheduled runs strictly excluded) scaled up 25%, with
  1.5x G/Y/R last-moved-age arrows, 50% larger right-side half-circles when
  overlapping on the same line, zoom-gated centered last-moved age counters,
  real-GPS neon yellow Bunching highlights/arrows/counters, and obstacle-free
  highlight-only detail callouts.

Usage:
    python cta_map_app.py              # Live mode (prompts cleanly if credentials.py missing)
    python cta_map_app.py --simulate   # Simulation mode with realistic moving trains
"""

from __future__ import annotations

import argparse
import ctypes
from datetime import datetime
import math
import queue
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Dict, List, Optional, Set, Tuple

from cta_api import (
    CTAAPIError,
    CTATrainClient,
    CredentialsError,
    DEFAULT_CREDENTIALS_PATH,
    DEFAULT_POLL_INTERVAL_SECONDS,
    FetchResult,
    MIN_SAFE_POLL_INTERVAL_SECONDS,
    RateLimitExceededError,
    TrainPosition,
    format_age_timer,
    format_arrival_countdown,
    train_key,
)
from cta_config import (
    AGE_AGING_SECONDS,
    AGE_STALE_SECONDS,
    APP_TITLE,
    ARROW_SIZE_SCALE,
    BUNCHING_ARROW_FILL_WIDTH_PX,
    BUNCHING_ARROW_LENGTH_PX,
    BUNCHING_ARROW_OUTLINE_WIDTH_PX,
    BUNCHING_ARROW_TIP_OFFSET_PX,
    BUNCHING_FILL_EXTRA_WIDTH_PX,
    BUNCHING_FOCUS_MIN_ZOOM,
    BUNCHING_FOCUS_TARGET_ZOOM,
    BUNCHING_HALO_EXTRA_WIDTH_PX,
    BUNCHING_LOG_GEOMETRY,
    BUNCHING_RIM_EXTRA_WIDTH_PX,
    CALLOUT_LEADER_MIN_DIST_PX,
    CALLOUT_TRAIN_OBSTACLE_PAD_PX,
    CANVAS_DEFAULT_HEIGHT,
    CANVAS_DEFAULT_WIDTH,
    CANVAS_MIN_WIDTH,
    CENTER_COUNTER_MAX_SECONDS,
    CHICAGO_COS_LAT,
    COLOR_BORDER,
    COLOR_BTN_BG,
    COLOR_BTN_PRIMARY_ACTIVE_BG,
    COLOR_BTN_PRIMARY_BG,
    COLOR_BUNCHING_ACTIVE_BG,
    COLOR_GEO_LABEL_LAKE,
    COLOR_GEO_LABEL_LAND,
    COLOR_GRID_LINE,
    COLOR_HEADER_BG,
    COLOR_HEADER_FG,
    COLOR_LAKE_FILL,
    COLOR_LAKE_OUTLINE,
    COLOR_LEADER_LINE,
    COLOR_MAP_BG,
    COLOR_MODE_LIVE_BADGE_BG,
    COLOR_MODE_LIVE_BTN_BG,
    COLOR_MODE_SIM_BADGE_BG,
    COLOR_MODE_SIM_BTN_BG,
    COLOR_NEAREST_STATION_RING,
    COLOR_NEXT_STATION_RING,
    COLOR_RIVER_LINE,
    COLOR_SASH,
    COLOR_SMOOTH_ON_ACTIVE_BG,
    COLOR_SMOOTH_ON_BG,
    COLOR_STATUS_ERROR_BG,
    COLOR_STATUS_ERROR_FG,
    COLOR_TELEMETRY_FG,
    COLOR_TEXT_LABEL,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    COLOR_TEXT_SUBTLE,
    COLOR_TRANSFER_PEDWAY,
    COLOR_UI_BG,
    COLOR_YELLOW_SWATCH_OUTLINE,
    COLOR_YELLOW_TRACK_OUTLINE,
    CORNER_RADIUS_BASE_PX,
    CORNER_RADIUS_MAX_PX,
    CORNER_RADIUS_MIN_PX,
    CORNER_RADIUS_ZOOM_SLOPE,
    DRAG_CLICK_TOLERANCE_PX,
    DUE_THRESHOLD_SECONDS,
    GRID_STEP_DEG,
    HALF_CIRCLE_SIZE_SCALE,
    INITIAL_FIT_DELAY_MS,
    INITIAL_POLL_DELAY_SEC,
    INITIAL_TICK_DELAY_MS,
    LANE_GAP_HIGH_ZOOM_PAD_PX,
    LANE_GAP_LOW_ZOOM_PAD_PX,
    LANE_GAP_ZOOM_THRESHOLD,
    LINE_WIDTH_BASE,
    LINE_WIDTH_MAX,
    LINE_WIDTH_MIN,
    LINE_WIDTH_ZOOM_CAP,
    LINE_WIDTH_ZOOM_SLOPE,
    LOOP_ARROWS_MIN_ZOOM,
    LOOP_ARROW_DOUBLE_SEG_LEN_PX,
    LOOP_ARROW_MIN_SEG_LEN_PX,
    LOOP_FOCUS_LAT,
    LOOP_FOCUS_LON,
    LOOP_FOCUS_ZOOM,
    MAP_FIT_PAD_X_PX,
    MAP_FIT_PAD_Y_PX,
    SIDEBAR_DEFAULT_WIDTH,
    SIDEBAR_MIN_WIDTH,
    SIDEBAR_TREE_COLUMNS,
    SMOOTH_FRAME_TARGET_MS,
    STATIC_TICK_INTERVAL_MS,
    STATION_HIT_PAD_PX,
    STATION_NODE_RADIUS_LW_MULT,
    STATION_NODE_RADIUS_MAX_PX,
    STATION_NODE_RADIUS_MIN_PX,
    TELEMETRY_FONT_FAMILY,
    TERMINAL_NODE_RADIUS_BONUS_PX,
    TRACK_CLEARANCE_LW_MULT,
    TRACK_CLEARANCE_MIN_PX,
    TRACK_CLEARANCE_OFFSET_PX,
    TRACK_DRAW_ORDER,
    TRAIN_BASE_RADIUS_LW_MULT,
    TRAIN_BASE_RADIUS_MAX_PX,
    TRAIN_BASE_RADIUS_MIN_PX,
    TRAIN_BASE_RADIUS_OFFSET_PX,
    TRAIN_COUNTER_MIN_ZOOM,
    TRAIN_HIGHLIGHT_RADIUS_BONUS_PX,
    TRAIN_HIT_EXTRA_PAD_PX,
    TRAIN_HIT_MIN_RADIUS_PX,
    TRAIN_OVERLAP_TOUCH_MARGIN_PX,
    TRAIN_SIZE_SCALE,
    TREE_SELECT_MIN_ZOOM,
    TREE_SELECT_TARGET_ZOOM,
    UI_FONT_FAMILY,
    UI_REFRESH_INTERVAL_SEC,
    WINDOW_DEFAULT_GEOMETRY,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
    ZOOM_BUTTON_IN_FACTOR,
    ZOOM_BUTTON_OUT_FACTOR,
    ZOOM_MAX,
    ZOOM_MIN,
    ZOOM_WHEEL_FACTOR,
    ZOOM_WHEEL_LINUX_FACTOR,
)
from cta_data import (
    ALL_ROUTE_CODES,
    AT_STATION_MILES,
    CHICAGO_RIVER_LINES,
    CTA_LINES,
    DISPLAY_TRACK_SEQUENCES,
    GEO_LABELS,
    LAKE_MICHIGAN_POLYGON,
    LINE_TRACKS,
    LOOP_ONE_WAY_ARROWS,
    MAP_LAT_MAX,
    MAP_LAT_MIN,
    MAP_LON_MAX,
    MAP_LON_MIN,
    MOVEMENT_EPS_DEG,
    STATIONS,
    STATION_BY_ID,
    compass_label,
    compute_corridor_lanes,
    get_display_latlon,
    get_real_edge_bearing,
    get_real_edge_display_points,
    get_real_edge_miles,
    infer_track_direction_sign,
    is_one_way_loop_edge,
    match_train_to_real_segment,
    project_train_to_screen_lane,
)
from cta_labels import (
    LEADER_MIN_DISP_PX,
    LabelLayoutResult,
    StationLabelInput,
    choose_callout_box,
    compute_station_label_layout,
)
from cta_motion import SmoothMotionController, SmoothMotionResult, format_smooth_offset
from cta_rate_limiter import MAX_TX_PER_DAY, MAX_TX_PER_MINUTE, RateLimiter
from cta_simulator import CTATrainSimulator
from cta_widgets import (
    COLOR_AGING,
    COLOR_BUNCHING,
    COLOR_DELAYED,
    COLOR_FRESH,
    COLOR_HOLDING,
    COLOR_STALE,
    build_map_key_bar,
    build_sidebar_key_table,
)

# Local aliases for constants sourced from cta_config.py
_TRACK_DRAW_ORDER: Tuple[str, ...] = TRACK_DRAW_ORDER
_CHICAGO_COS_LAT = CHICAGO_COS_LAT


def compute_train_radius(line_width: int) -> float:
    """Return train circle radius scaled by ``TRAIN_SIZE_SCALE`` across all zoom levels."""
    base_r = max(
        TRAIN_BASE_RADIUS_MIN_PX,
        min(TRAIN_BASE_RADIUS_MAX_PX, line_width * TRAIN_BASE_RADIUS_LW_MULT + TRAIN_BASE_RADIUS_OFFSET_PX),
    )
    return base_r * TRAIN_SIZE_SCALE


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
    touch_margin: float = TRAIN_OVERLAP_TOUCH_MARGIN_PX,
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


def find_bunched_edge_details(
    matches: List[Tuple[str, str, int, int, float, float]],
    directions: Optional[Dict[str, Tuple[str, str]]] = None,
) -> Dict[Tuple[str, str, str], Tuple[Tuple[str, int, int], Set[str]]]:
    """Return active bunched directed edges mapped to ``(draw_ref, train_keys)``.

    Each input tuple is ``(train_key, route_code, seg_idx, edge_idx, t, aligned_heading)``.
    Optional ``directions`` maps ``train_key -> (tr_dr, next_station_id)`` so
    authoritative CTA operational direction (``trDr``) is used instead of raw
    compass heading alone (preventing opposite-direction trains from falsely
    bunching on curves, stations, or zero-heading reports).

    Bunching occurs ONLY when 2+ trains on the same line heading the **same
    direction** are both at or between the same station nodes. A train is
    considered **at** a station when within ``±AT_STATION_MILES`` (0.02 mi) of
    that station node, counting toward both compatible edges meeting that node.
    When all trains on a departing edge ``(u, v)`` are still confined to the
    shared start node ``u`` and are already bunched on the incoming edge
    ``(prev, u)``, ``(u, v)`` is suppressed to prevent double-counting.
    """
    edge_trains: Dict[Tuple[str, str, str], Set[str]] = {}
    edge_past_start: Dict[Tuple[str, str, str], bool] = {}
    draw_refs: Dict[Tuple[str, str, str], Tuple[str, int, int]] = {}
    incoming_edge: Dict[Tuple[str, str, str], Tuple[str, str, str]] = {}

    for t_key, code, seg_idx, edge_idx, t, aligned_hdg in matches:
        segs = LINE_TRACKS.get(code)
        if not segs or seg_idx < 0 or seg_idx >= len(segs):
            continue
        seq = segs[seg_idx]
        n_edges = len(seq) - 1
        if edge_idx < 0 or edge_idx >= n_edges:
            continue

        tr_dr, next_sid = directions.get(t_key, ("", "")) if directions is not None else ("", "")
        dir_sign = infer_track_direction_sign(
            code, seg_idx, edge_idx, aligned_hdg,
            tr_dr=tr_dr, next_station_id=next_sid,
        )

        edge_miles = get_real_edge_miles(code, seg_idx, edge_idx)
        dist_start = (t * edge_miles) if edge_miles is not None else float("inf")
        dist_end = ((1.0 - t) * edge_miles) if edge_miles is not None else float("inf")

        # List of (e_idx, past_directed_start_node)
        edges_here: List[Tuple[int, bool]] = [
            (edge_idx, (dist_start > AT_STATION_MILES) if dir_sign >= 0 else (dist_end > AT_STATION_MILES))
        ]
        if edge_miles is not None:
            if dist_start <= AT_STATION_MILES and edge_idx > 0:
                # At node seq[edge_idx]: end of edge_idx - 1 (past start if fwd, at start if rev)
                adj_a, adj_b = seq[edge_idx - 1], seq[edge_idx]
                if dir_sign >= 0 or not is_one_way_loop_edge(code, adj_a, adj_b):
                    edges_here.append((edge_idx - 1, dir_sign >= 0))
            if dist_end <= AT_STATION_MILES and edge_idx + 1 < n_edges:
                # At node seq[edge_idx + 1]: start of edge_idx + 1 (at start if fwd, past start if rev)
                adj_a, adj_b = seq[edge_idx + 1], seq[edge_idx + 2]
                if dir_sign >= 0 or not is_one_way_loop_edge(code, adj_a, adj_b):
                    edges_here.append((edge_idx + 1, dir_sign < 0))

        for e_idx, past_start in edges_here:
            a_id, b_id = seq[e_idx], seq[e_idx + 1]
            # Never emit a reverse direction on a one-way Loop edge.
            e_dir = 1 if is_one_way_loop_edge(code, a_id, b_id) else dir_sign
            if e_dir >= 0:
                dir_edge = (code, a_id, b_id)
                if e_idx > 0:
                    incoming_edge.setdefault(dir_edge, (code, seq[e_idx - 1], a_id))
            else:
                dir_edge = (code, b_id, a_id)
                if e_idx + 1 < n_edges and not is_one_way_loop_edge(code, seq[e_idx + 1], seq[e_idx + 2]):
                    incoming_edge.setdefault(dir_edge, (code, seq[e_idx + 2], b_id))
            edge_trains.setdefault(dir_edge, set()).add(t_key)
            if past_start:
                edge_past_start[dir_edge] = True
            draw_refs.setdefault(dir_edge, (code, seg_idx, e_idx))

    candidates = {
        dir_edge: t_keys
        for dir_edge, t_keys in edge_trains.items()
        if len(t_keys) >= 2
    }
    result: Dict[Tuple[str, str, str], Tuple[Tuple[str, int, int], Set[str]]] = {}
    for dir_edge, t_keys in candidates.items():
        if not edge_past_start.get(dir_edge, False):
            prev_edge = incoming_edge.get(dir_edge)
            if prev_edge is not None and t_keys.issubset(candidates.get(prev_edge, set())):
                continue
        result[dir_edge] = (draw_refs[dir_edge], t_keys)
    return result


def find_bunched_edges(
    matches: List[Tuple[str, int, int, float, float]],
) -> List[Tuple[str, int, int]]:
    """Return ``(route_code, seg_idx, edge_idx)`` edges experiencing bunching.

    Thin wrapper over ``find_bunched_edge_details`` for anonymous 5-tuple inputs
    ``(route_code, seg_idx, edge_idx, t, aligned_heading)``.
    """
    tagged = [
        (f"_anon:{idx}", code, seg_idx, edge_idx, t, hdg)
        for idx, (code, seg_idx, edge_idx, t, hdg) in enumerate(matches)
    ]
    return [draw_ref for draw_ref, _tkeys in find_bunched_edge_details(tagged).values()]


def format_center_age_counter(age_seconds: int) -> str:
    """Format compact in-dot counter showing seconds since last observed movement."""
    if age_seconds < 0:
        return ""
    if age_seconds < CENTER_COUNTER_MAX_SECONDS:
        return str(age_seconds)
    return f"{age_seconds // 60}m"


class CTAMapApp(tk.Tk):
    """Main Tkinter window for the Chicago CTA Live Train Tracker map."""

    def __init__(
        self,
        start_simulated: bool = False,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry(WINDOW_DEFAULT_GEOMETRY)
        self.minsize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.configure(bg=COLOR_UI_BG)

        self.poll_interval = max(MIN_SAFE_POLL_INTERVAL_SECONDS, float(poll_interval_seconds))
        self.rate_limiter = RateLimiter(
            max_per_minute=MAX_TX_PER_MINUTE,
            max_per_day=MAX_TX_PER_DAY,
        )
        self.api_client = CTATrainClient(rate_limiter=self.rate_limiter)
        self.simulator = CTATrainSimulator()
        self.sim_rate_limiter = RateLimiter(
            max_per_minute=MAX_TX_PER_MINUTE,
            max_per_day=MAX_TX_PER_DAY,
            persist_state=False,
        )
        self.sim_client = CTATrainClient(
            rate_limiter=self.sim_rate_limiter,
            api_key="SIMULATION_ONLY_KEY",
            transport=self._simulation_transport,
        )

        self.simulation_mode = bool(start_simulated)
        self.polling_active = True
        self.next_poll_at = time.monotonic() + INITIAL_POLL_DELAY_SEC
        self._fetch_in_flight = False
        self._result_queue: "queue.Queue[Tuple[str, object]]" = queue.Queue()

        # Train state, cached real-segment matches, movement tracking & bunching state
        self.trains: List[TrainPosition] = []
        self._train_seg_cache: Dict[Tuple[str, float, float, float, str, str], Tuple[int, int, float, float]] = {}
        self._train_movement: Dict[str, Tuple[float, float, datetime]] = {}
        self._active_bunched_edges: Dict[Tuple[str, str, str], Tuple[str, int, int]] = {}
        self._edge_bunching_counts: Dict[Tuple[str, str, str], int] = {}
        self._train_pair_bunching_counts: Dict[Tuple[str, str], int] = {}
        self._pair_last_edge: Dict[Tuple[str, str], Tuple[str, str, str]] = {}
        self._bunching_win: Optional[tk.Toplevel] = None
        self._bunching_edge_tree: Optional[ttk.Treeview] = None
        self._bunching_train_tree: Optional[ttk.Treeview] = None
        self.last_response_ts: Optional[datetime] = None
        self.status_message: str = "Initializing..."
        self.status_is_error: bool = False

        # View transform (lat/lon <-> canvas pixels)
        self.center_lat = (MAP_LAT_MIN + MAP_LAT_MAX) / 2.0
        self.center_lon = (MAP_LON_MIN + MAP_LON_MAX) / 2.0
        self.zoom = 1.0
        self._cos_lat = _CHICAGO_COS_LAT
        # (start_x, start_y, start_lat, start_lon, last_x, last_y)
        self._drag_state: Optional[Tuple[int, int, float, float, int, int]] = None

        # Filters, display toggles & selection state
        self.visible_lines: Dict[str, tk.BooleanVar] = {
            code: tk.BooleanVar(value=True) for code in ALL_ROUTE_CODES
        }
        self.station_label_mode = tk.StringVar(value="Auto")
        self.search_var = tk.StringVar(value="")
        self.selected_train_key: Optional[str] = None
        self.hovered_train_key: Optional[str] = None
        self.hovered_station_id: Optional[str] = None
        self.pinned_station_ids: Set[str] = set()
        self.sidebar_visible: bool = True
        self._sort_column: str = "line"
        self._sort_reverse: bool = False

        # Smooth Mode ETA-guided motion state (zero impact on API rate limiting)
        self.smooth_mode: bool = False
        self.show_bunching: bool = True
        self._motion_ctrl = SmoothMotionController()
        self._smooth_results: Dict[str, SmoothMotionResult] = {}
        self._last_anim_mono: float = time.monotonic()
        self._last_ui_refresh_mono: float = 0.0

        # Canvas caches & hit-test targets
        self._train_hit_targets: List[Tuple[str, float, float, float, TrainPosition]] = []
        self._station_hit_targets: List[Tuple[str, float, float, float, float, str]] = []
        self._last_screen_polylines: Dict[str, List[List[Tuple[float, float]]]] = {}
        self._last_station_line_pos: Dict[str, Dict[str, Tuple[float, float]]] = {}
        self._static_visual_boxes: List[Tuple[float, float, float, float]] = []
        self._static_track_segs_by_route: Dict[str, List[Tuple[Tuple[float, float], Tuple[float, float]]]] = {}
        self._bunched_edge_geom_cache: Dict[
            Tuple[str, int, int],
            Tuple[List[int], Optional[Tuple[float, float, float, float]]],
        ] = {}
        self._static_layer_key: Optional[Tuple[object, ...]] = None
        self._last_line_width: int = 3
        self._label_fonts: Dict[Tuple[int, bool], tkfont.Font] = {}
        self._fit_after_id: Optional[str] = None
        self._tick_after_id: Optional[str] = None

        self._credentials_missing = not DEFAULT_CREDENTIALS_PATH.exists()
        if not self.simulation_mode and self._credentials_missing:
            self.status_message = (
                "credentials.py not found — click 'Switch to Simulation' or copy "
                "credentials.example.py to credentials.py"
            )
            self.status_is_error = True

        self._build_ui()
        self._bind_events()
        self._fit_after_id = self.after(INITIAL_FIT_DELAY_MS, self._fit_map_to_network)
        self._tick_after_id = self.after(INITIAL_TICK_DELAY_MS, self._tick_loop)

    def destroy(self) -> None:
        if self._bunching_win is not None:
            try:
                self._bunching_win.destroy()
            except tk.TclError:
                pass
            self._bunching_win = None
        for attr in ("_fit_after_id", "_tick_after_id"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        super().destroy()

    def _get_label_font(self, size: int, bold: bool) -> tkfont.Font:
        key = (size, bold)
        fnt = self._label_fonts.get(key)
        if fnt is None:
            fnt = tkfont.Font(
                family=UI_FONT_FAMILY,
                size=size,
                weight="bold" if bold else "normal",
            )
            self._label_fonts[key] = fnt
        return fnt

    def _measure_label_text(self, text: str, size: int, bold: bool) -> Tuple[float, float]:
        fnt = self._get_label_font(size, bold)
        return float(fnt.measure(text)), float(fnt.metrics("linespace"))

    def _simulation_transport(self, _url: str, _timeout: float) -> str:
        self.simulator.advance(elapsed_seconds=self.poll_interval, now=datetime.now())
        return self.simulator.build_ctatt_json(now=datetime.now())

    def _train_key(self, tr: TrainPosition) -> str:
        return train_key(tr)

    def _find_train_by_key(self, key: Optional[str]) -> Optional[TrainPosition]:
        if not key:
            return None
        for tr in self.trains:
            if train_key(tr) == key:
                return tr
        return None

    def _get_cached_seg_match(self, tr: TrainPosition) -> Tuple[int, int, float, float]:
        cache_k = (tr.route_code, tr.lat, tr.lon, tr.heading, tr.tr_dr, tr.next_station_id)
        seg_match = self._train_seg_cache.get(cache_k)
        if seg_match is None:
            seg_idx, edge_idx, t, aligned_hdg = match_train_to_real_segment(
                tr.lat, tr.lon, tr.route_code, tr.heading
            )
            dir_sign = infer_track_direction_sign(
                tr.route_code, seg_idx, edge_idx, aligned_hdg,
                tr_dr=tr.tr_dr, next_station_id=tr.next_station_id,
            )
            fwd_brng = get_real_edge_bearing(tr.route_code, seg_idx, edge_idx)
            if fwd_brng is not None:
                aligned_hdg = fwd_brng if dir_sign >= 0 else (fwd_brng + 180.0) % 360.0
            seg_match = (seg_idx, edge_idx, t, aligned_hdg)
            self._train_seg_cache[cache_k] = seg_match
        return seg_match

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=COLOR_UI_BG)
        style.configure("TLabel", background=COLOR_UI_BG, foreground=COLOR_TEXT_PRIMARY)

        # Top header bar
        header = tk.Frame(self, bg=COLOR_HEADER_BG, height=52)
        header.pack(side=tk.TOP, fill=tk.X)
        header.pack_propagate(False)

        tk.Label(
            header,
            text="CHICAGO CTA 'L' ACTIVE TRAINS",
            bg=COLOR_HEADER_BG,
            fg=COLOR_HEADER_FG,
            font=(UI_FONT_FAMILY, 13, "bold"),
            padx=14,
        ).pack(side=tk.LEFT)

        self.mode_badge = tk.Label(header, text="", font=(UI_FONT_FAMILY, 9, "bold"), padx=10, pady=3)
        self.mode_badge.pack(side=tk.LEFT, padx=(4, 12))

        self.telemetry_lbl = tk.Label(
            header, text="", bg=COLOR_HEADER_BG, fg=COLOR_TELEMETRY_FG, font=(TELEMETRY_FONT_FAMILY, 10), padx=12
        )
        self.telemetry_lbl.pack(side=tk.RIGHT)

        # Controls toolbar
        toolbar = tk.Frame(self, bg=COLOR_MAP_BG, highlightbackground=COLOR_BORDER, highlightthickness=1)
        toolbar.pack(side=tk.TOP, fill=tk.X)

        self.mode_btn = tk.Button(
            toolbar,
            text="Switch Mode",
            command=self._toggle_mode,
            bg=COLOR_BTN_PRIMARY_BG,
            fg=COLOR_HEADER_FG,
            activebackground=COLOR_BTN_PRIMARY_ACTIVE_BG,
            activeforeground=COLOR_HEADER_FG,
            relief=tk.FLAT,
            padx=10,
            pady=4,
            font=(UI_FONT_FAMILY, 9, "bold"),
            cursor="hand2",
        )
        self.mode_btn.pack(side=tk.LEFT, padx=(10, 6), pady=6)

        self.refresh_btn = tk.Button(
            toolbar, text="Refresh Now", command=self._manual_refresh,
            bg=COLOR_BTN_BG, fg=COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=9, pady=3, font=(UI_FONT_FAMILY, 9), cursor="hand2",
        )
        self.refresh_btn.pack(side=tk.LEFT, padx=3, pady=6)

        self.pause_btn = tk.Button(
            toolbar, text="Pause", command=self._toggle_polling,
            bg=COLOR_BTN_BG, fg=COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=9, pady=3, font=(UI_FONT_FAMILY, 9), cursor="hand2",
        )
        self.pause_btn.pack(side=tk.LEFT, padx=3, pady=6)

        self.smooth_btn = tk.Button(
            toolbar, text="Smooth: Off", command=self._toggle_smooth_mode,
            bg=COLOR_BTN_BG, fg=COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=9, pady=3, font=(UI_FONT_FAMILY, 9, "bold"), cursor="hand2",
        )
        self.smooth_btn.pack(side=tk.LEFT, padx=3, pady=6)

        self.bunching_btn = tk.Button(
            toolbar, text="Bunching: On", command=self._toggle_bunching,
            bg=COLOR_BUNCHING, fg=COLOR_TEXT_PRIMARY,
            activebackground=COLOR_BUNCHING_ACTIVE_BG, activeforeground=COLOR_TEXT_PRIMARY,
            relief=tk.GROOVE, padx=9, pady=3, font=(UI_FONT_FAMILY, 9, "bold"), cursor="hand2",
        )
        self.bunching_btn.pack(side=tk.LEFT, padx=3, pady=6)

        self.bunching_log_btn = tk.Button(
            toolbar, text="Bunching Log (0)", command=self._open_bunching_log,
            bg=COLOR_BTN_BG, fg=COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=8, pady=3,
            font=(UI_FONT_FAMILY, 9), cursor="hand2",
        )
        self.bunching_log_btn.pack(side=tk.LEFT, padx=3, pady=6)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8, pady=6)

        for label, cmd in (
            ("Zoom +", lambda: self._zoom_by(ZOOM_BUTTON_IN_FACTOR)),
            ("Zoom -", lambda: self._zoom_by(ZOOM_BUTTON_OUT_FACTOR)),
            ("Loop", self._focus_loop),
            ("Reset View", self._fit_map_to_network),
        ):
            tk.Button(toolbar, text=label, command=cmd, relief=tk.GROOVE, bg=COLOR_MAP_BG, padx=7, pady=2).pack(side=tk.LEFT, padx=2)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8, pady=6)

        tk.Label(toolbar, text="Stations:", bg=COLOR_MAP_BG, fg=COLOR_TEXT_SUBTLE, font=(UI_FONT_FAMILY, 9)).pack(side=tk.LEFT, padx=(2, 2))
        sta_menu = ttk.Combobox(toolbar, textvariable=self.station_label_mode, values=("Auto", "All", "Off"), width=5, state="readonly")
        sta_menu.pack(side=tk.LEFT, padx=(0, 4))
        sta_menu.bind("<<ComboboxSelected>>", self._on_station_mode_changed)

        self.clear_pins_btn = tk.Button(
            toolbar, text="Clear Pins", command=self._clear_pinned_stations,
            bg=COLOR_BTN_BG, fg=COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=7, pady=2,
            font=(UI_FONT_FAMILY, 8), state=tk.DISABLED, cursor="hand2",
        )
        self.clear_pins_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.hint_lbl = tk.Label(
            toolbar, text="Hover/click train for details",
            bg=COLOR_MAP_BG, fg=COLOR_TEXT_MUTED, font=(UI_FONT_FAMILY, 8, "italic"),
        )
        self.hint_lbl.pack(side=tk.LEFT, padx=(2, 8))

        # Line filter bar
        filter_bar = tk.Frame(self, bg=COLOR_UI_BG, highlightbackground=COLOR_BORDER, highlightthickness=1)
        filter_bar.pack(side=tk.TOP, fill=tk.X)
        tk.Label(filter_bar, text="Lines:", bg=COLOR_UI_BG, fg=COLOR_TEXT_SECONDARY, font=(UI_FONT_FAMILY, 9, "bold"), padx=10).pack(side=tk.LEFT)
        for code in ALL_ROUTE_CODES:
            line = CTA_LINES[code]
            tk.Frame(filter_bar, bg=line.color, width=10, height=10).pack(side=tk.LEFT, padx=(8, 2), pady=5)
            tk.Checkbutton(
                filter_bar, text=line.name.replace(" Line", ""), variable=self.visible_lines[code],
                command=self._on_filter_changed, bg=COLOR_UI_BG, activebackground=COLOR_UI_BG,
                fg=COLOR_TEXT_PRIMARY, font=(UI_FONT_FAMILY, 9), cursor="hand2",
            ).pack(side=tk.LEFT, padx=(0, 2))

        tk.Button(filter_bar, text="All", command=lambda: self._set_all_lines(True), bg=COLOR_MAP_BG, relief=tk.GROOVE, font=(UI_FONT_FAMILY, 8), padx=6).pack(side=tk.LEFT, padx=(10, 2))
        tk.Button(filter_bar, text="None", command=lambda: self._set_all_lines(False), bg=COLOR_MAP_BG, relief=tk.GROOVE, font=(UI_FONT_FAMILY, 8), padx=6).pack(side=tk.LEFT, padx=2)

        # Main split area: Map section + Collapse Tab + Active Trains sidebar
        body = tk.Frame(self, bg=COLOR_UI_BG)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.paned = tk.PanedWindow(body, orient=tk.HORIZONTAL, bg=COLOR_SASH, sashwidth=4, sashrelief=tk.FLAT)
        self.paned.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.map_container = tk.Frame(self.paned, bg=COLOR_MAP_BG)
        self.canvas = tk.Canvas(
            self.map_container, bg=COLOR_MAP_BG, width=CANVAS_DEFAULT_WIDTH, height=CANVAS_DEFAULT_HEIGHT, highlightthickness=0, cursor="fleur",
        )
        self.canvas.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        build_map_key_bar(self.map_container)
        self.paned.add(self.map_container, minsize=CANVAS_MIN_WIDTH, stretch="always")

        self.sidebar_tab_btn = tk.Button(
            body, text="\u25B6\nT\nr\na\ni\nn\ns", command=self._toggle_sidebar,
            bg=COLOR_BORDER, fg=COLOR_TEXT_PRIMARY, activebackground=COLOR_SASH, activeforeground=COLOR_TEXT_PRIMARY,
            relief=tk.FLAT, bd=0, width=3, padx=1, pady=8, font=(UI_FONT_FAMILY, 8, "bold"), cursor="hand2",
        )
        self.sidebar_tab_btn.pack(side=tk.RIGHT, fill=tk.Y)

        self.sidebar = tk.Frame(self.paned, bg=COLOR_UI_BG, width=SIDEBAR_DEFAULT_WIDTH)
        self.paned.add(self.sidebar, minsize=SIDEBAR_MIN_WIDTH, width=SIDEBAR_DEFAULT_WIDTH)

        sb_header = tk.Frame(self.sidebar, bg=COLOR_UI_BG, padx=10, pady=8)
        sb_header.pack(fill=tk.X)
        self.train_count_lbl = tk.Label(sb_header, text="Active Trains (0)", bg=COLOR_UI_BG, fg=COLOR_TEXT_PRIMARY, font=(UI_FONT_FAMILY, 10, "bold"))
        self.train_count_lbl.pack(side=tk.LEFT)

        ttk.Entry(sb_header, textvariable=self.search_var, width=18).pack(side=tk.RIGHT)
        self.search_var.trace_add("write", lambda *_: self._refresh_sidebar())
        tk.Label(sb_header, text="Filter:", bg=COLOR_UI_BG, fg=COLOR_TEXT_MUTED, font=(UI_FONT_FAMILY, 9)).pack(side=tk.RIGHT, padx=(0, 4))

        # Sortable Active Trains Treeview
        table_frame = tk.Frame(self.sidebar, bg=COLOR_MAP_BG, highlightbackground=COLOR_BORDER, highlightthickness=1)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 8))

        columns = tuple(SIDEBAR_TREE_COLUMNS.keys())
        self.train_tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        self._tree_headings: Dict[str, Tuple[str, int]] = dict(SIDEBAR_TREE_COLUMNS)
        for col, (label, width) in self._tree_headings.items():
            self.train_tree.heading(col, text=label, command=lambda c=col: self._sort_by_column(c))
            self.train_tree.column(
                col,
                width=width,
                anchor=tk.CENTER if col == "due" else tk.W,
                stretch=(col in {"dir", "next_arr"}),
            )
        self._update_sort_headings()

        # Configure status row tag colors ONCE at startup (not every second).
        self.train_tree.tag_configure("fresh", foreground=COLOR_FRESH)
        self.train_tree.tag_configure("aging", foreground=COLOR_AGING)
        self.train_tree.tag_configure("stale", foreground=COLOR_STALE)
        self.train_tree.tag_configure("delayed", foreground=COLOR_DELAYED)

        vsb = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.train_tree.yview)
        self.train_tree.configure(yscrollcommand=vsb.set)
        self.train_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        # Selected train detail card + key table
        self.detail_card = tk.LabelFrame(
            self.sidebar, text=" Selected Train Details ",
            bg=COLOR_MAP_BG, fg=COLOR_TEXT_PRIMARY, font=(UI_FONT_FAMILY, 9, "bold"), padx=10, pady=8,
        )
        self.detail_card.pack(fill=tk.X, padx=10, pady=(0, 6))
        self.detail_text = tk.Label(
            self.detail_card, text="Click any train circle on the map or row above to inspect.",
            bg=COLOR_MAP_BG, fg=COLOR_TEXT_SECONDARY, font=(UI_FONT_FAMILY, 9), justify=tk.LEFT, anchor=tk.W, wraplength=390,
        )
        self.detail_text.pack(fill=tk.X)
        build_sidebar_key_table(self.sidebar)

        # Status bar
        status_bar = tk.Frame(self, bg=COLOR_BORDER, height=26)
        status_bar.pack(side=tk.BOTTOM, fill=tk.X)
        status_bar.pack_propagate(False)
        self.status_lbl = tk.Label(
            status_bar, text=self.status_message, bg=COLOR_BORDER, fg=COLOR_TEXT_LABEL,
            font=(UI_FONT_FAMILY, 9), anchor=tk.W, padx=10,
        )
        self.status_lbl.pack(fill=tk.BOTH, expand=True)

        self._update_mode_badge()

    def _bind_events(self) -> None:
        self.canvas.bind("<Configure>", lambda _e: self._redraw_map())
        self.canvas.bind("<ButtonPress-1>", self._on_mouse_down)
        self.canvas.bind("<B1-Motion>", self._on_mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_mouse_up)
        self.canvas.bind("<Motion>", self._on_mouse_move)
        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._on_mouse_wheel_linux(e, ZOOM_WHEEL_LINUX_FACTOR))
        self.canvas.bind("<Button-5>", lambda e: self._on_mouse_wheel_linux(e, 1.0 / ZOOM_WHEEL_LINUX_FACTOR))
        self.train_tree.bind("<<TreeviewSelect>>", self._on_tree_select)

    # ------------------------------------------------------------------
    # Controls & Mode Switches
    # ------------------------------------------------------------------
    def _toggle_sidebar(self) -> None:
        if self.sidebar_visible:
            self.paned.forget(self.sidebar)
            self.sidebar_visible = False
            self.sidebar_tab_btn.configure(text="\u25C0\nT\nr\na\ni\nn\ns")
        else:
            self.paned.add(self.sidebar, minsize=SIDEBAR_MIN_WIDTH, width=SIDEBAR_DEFAULT_WIDTH)
            self.sidebar_visible = True
            self.sidebar_tab_btn.configure(text="\u25B6\nT\nr\na\ni\nn\ns")
            self._refresh_sidebar()
            self._update_detail_card()
        self._redraw_map()

    def _update_mode_badge(self) -> None:
        if self.simulation_mode:
            self.mode_badge.configure(text="SIMULATION MODE", bg=COLOR_MODE_SIM_BADGE_BG, fg=COLOR_TEXT_PRIMARY)
            self.mode_btn.configure(text="Switch to Live API", bg=COLOR_MODE_SIM_BTN_BG)
        else:
            self.mode_badge.configure(text="LIVE CTA API", bg=COLOR_MODE_LIVE_BADGE_BG, fg=COLOR_HEADER_FG)
            self.mode_btn.configure(text="Switch to Simulation", bg=COLOR_MODE_LIVE_BTN_BG)

    def _toggle_mode(self) -> None:
        self.simulation_mode = not self.simulation_mode
        self.selected_train_key = None
        self.hovered_train_key = None
        self.trains = []
        self._train_seg_cache.clear()
        self._train_movement.clear()
        self._active_bunched_edges.clear()
        self._edge_bunching_counts.clear()
        self._train_pair_bunching_counts.clear()
        self._pair_last_edge.clear()
        self._refresh_bunching_log()
        self._motion_ctrl.reset()
        self._smooth_results = {}
        self._update_mode_badge()
        self.status_is_error = False
        self.status_message = (
            "Switched to Simulation Mode (uses local mock CTA payloads)."
            if self.simulation_mode
            else "Switched to Live CTA API Mode."
        )
        self.next_poll_at = time.monotonic()
        self._redraw_map()
        self._refresh_sidebar()

    def _toggle_polling(self) -> None:
        self.polling_active = not self.polling_active
        self.pause_btn.configure(text="Pause" if self.polling_active else "Resume")
        if self.polling_active:
            self.next_poll_at = time.monotonic() + 0.1

    def _toggle_bunching(self) -> None:
        self.show_bunching = not self.show_bunching
        if self.show_bunching:
            self.bunching_btn.configure(
                text="Bunching: On", bg=COLOR_BUNCHING, fg=COLOR_TEXT_PRIMARY,
                activebackground=COLOR_BUNCHING_ACTIVE_BG, activeforeground=COLOR_TEXT_PRIMARY,
            )
        else:
            self.bunching_btn.configure(
                text="Bunching: Off", bg=COLOR_BTN_BG, fg=COLOR_TEXT_PRIMARY,
                activebackground=COLOR_BORDER, activeforeground=COLOR_TEXT_PRIMARY,
            )
        self._redraw_map()

    @staticmethod
    def _format_edge_label(dir_edge: Tuple[str, str, str]) -> str:
        code, a_id, b_id = dir_edge
        line_short = CTA_LINES[code].short_name if code in CTA_LINES else code
        a_nm = STATION_BY_ID[a_id].name if a_id in STATION_BY_ID else a_id
        b_nm = STATION_BY_ID[b_id].name if b_id in STATION_BY_ID else b_id
        return f"{line_short}: {a_nm} → {b_nm}"

    @staticmethod
    def _format_train_label(t_key: str) -> str:
        code, run_no = t_key.split(":", 1) if ":" in t_key else ("?", t_key)
        line_short = CTA_LINES[code].short_name if code in CTA_LINES else code
        return f"{line_short} #{run_no}"

    @staticmethod
    def _format_train_pair_label(pair: Tuple[str, str]) -> str:
        fwd_key, rear_key = pair
        return f"{CTAMapApp._format_train_label(fwd_key)} (Fwd) ↔ {CTAMapApp._format_train_label(rear_key)} (Rear)"

    @staticmethod
    def _order_edge_trains_fwd_to_rear(
        dir_edge: Tuple[str, str, str],
        t_keys: Set[str],
        trains_by_key: Dict[str, TrainPosition],
    ) -> List[str]:
        """Order participating trains strictly from forward (lead) to rear along ``dir_edge``."""
        _code, from_id, to_id = dir_edge
        if from_id not in STATION_BY_ID or to_id not in STATION_BY_ID:
            return sorted(t_keys)
        a = STATION_BY_ID[from_id]
        b = STATION_BY_ID[to_id]
        dx = (b.lon - a.lon) * _CHICAGO_COS_LAT
        dy = b.lat - a.lat

        def _proj(tk_id: str) -> float:
            tr = trains_by_key.get(tk_id)
            if tr is None:
                return 0.0
            return ((tr.lon - a.lon) * _CHICAGO_COS_LAT) * dx + (tr.lat - a.lat) * dy

        return sorted(t_keys, key=lambda k: (-_proj(k), k))

    def _update_bunching_state(self, trains: List[TrainPosition]) -> None:
        """Evaluate bunching strictly from real last-location GPS coordinates.

        Each directed edge raises a flag when 2+ same-direction trains occupy it
        (counting novel events only once until the edge clears and retriggers).
        Pairs consecutive (forward, rear) trains together for the separate train
        trigger counter.
        """
        real_matches: List[Tuple[str, str, int, int, float, float]] = []
        trains_by_key: Dict[str, TrainPosition] = {}
        train_dirs: Dict[str, Tuple[str, str]] = {}
        for tr in trains:
            t_key = train_key(tr)
            trains_by_key[t_key] = tr
            train_dirs[t_key] = (tr.tr_dr, tr.next_station_id)
            seg_idx, edge_idx, t, aligned_hdg = self._get_cached_seg_match(tr)
            real_matches.append((t_key, tr.route_code, seg_idx, edge_idx, t, aligned_hdg))

        details = find_bunched_edge_details(real_matches, directions=train_dirs)
        new_active: Dict[Tuple[str, str, str], Tuple[str, int, int]] = {}
        for dir_edge, (draw_ref, t_keys) in details.items():
            new_active[dir_edge] = draw_ref
            if dir_edge not in self._active_bunched_edges:
                self._edge_bunching_counts[dir_edge] = self._edge_bunching_counts.get(dir_edge, 0) + 1
                ordered = self._order_edge_trains_fwd_to_rear(dir_edge, t_keys, trains_by_key)
                for i in range(len(ordered) - 1):
                    pair = (ordered[i], ordered[i + 1])
                    self._train_pair_bunching_counts[pair] = (
                        self._train_pair_bunching_counts.get(pair, 0) + 1
                    )
                    self._pair_last_edge[pair] = dir_edge

        self._active_bunched_edges = new_active
        self._refresh_bunching_log()

    def _reset_bunching_counts(self) -> None:
        self._edge_bunching_counts.clear()
        self._train_pair_bunching_counts.clear()
        self._pair_last_edge.clear()
        self._refresh_bunching_log()

    def _train_display_latlon(self, tr: TrainPosition) -> Tuple[float, float]:
        """Return display-space (lat, lon) matching where ``tr`` renders on screen."""
        seg_idx, edge_idx, t, _hdg = self._get_cached_seg_match(tr)
        segs = LINE_TRACKS.get(tr.route_code)
        if segs and 0 <= seg_idx < len(segs):
            seq = segs[seg_idx]
            if 0 <= edge_idx < len(seq) - 1:
                la, lo = get_display_latlon(seq[edge_idx])
                lb, lob = get_display_latlon(seq[edge_idx + 1])
                return (la + (lb - la) * t, lo + (lob - lo) * t)
        if tr.nearest_station_id in STATION_BY_ID:
            return get_display_latlon(tr.nearest_station_id)
        return tr.snapped_lat, tr.snapped_lon

    def _focus_bunched_edge(self, dir_edge: Tuple[str, str, str]) -> None:
        """Center and zoom the map onto a directed track edge."""
        code, from_id, to_id = dir_edge
        filter_changed = False
        if code in self.visible_lines and not self.visible_lines[code].get():
            self.visible_lines[code].set(True)
            filter_changed = True
        if from_id in STATION_BY_ID and to_id in STATION_BY_ID:
            lat_a, lon_a = get_display_latlon(from_id)
            lat_b, lon_b = get_display_latlon(to_id)
            self.center_lat = (lat_a + lat_b) * 0.5
            self.center_lon = (lon_a + lon_b) * 0.5
        elif from_id in STATION_BY_ID:
            self.center_lat, self.center_lon = get_display_latlon(from_id)
        if self.zoom < BUNCHING_FOCUS_MIN_ZOOM:
            self.zoom = BUNCHING_FOCUS_TARGET_ZOOM
        self._redraw_map(force_static=True)
        if filter_changed and self.sidebar_visible:
            self._refresh_sidebar()

    def _focus_train_pair(self, pair: Tuple[str, str]) -> None:
        """Center and zoom the map onto a bunched (forward, rear) train pair."""
        fwd_key, rear_key = pair
        tr_fwd = self._find_train_by_key(fwd_key)
        tr_rear = self._find_train_by_key(rear_key)
        if tr_fwd is not None and tr_rear is not None:
            filter_changed = False
            for code in (tr_fwd.route_code, tr_rear.route_code):
                if code in self.visible_lines and not self.visible_lines[code].get():
                    self.visible_lines[code].set(True)
                    filter_changed = True
            la, lo = self._train_display_latlon(tr_fwd)
            lb, lob = self._train_display_latlon(tr_rear)
            self.center_lat = (la + lb) * 0.5
            self.center_lon = (lo + lob) * 0.5
            self.selected_train_key = fwd_key
            if filter_changed and self.sidebar_visible:
                self._refresh_sidebar()
            self._sync_tree_selection(fwd_key)
            if self.zoom < BUNCHING_FOCUS_MIN_ZOOM:
                self.zoom = BUNCHING_FOCUS_TARGET_ZOOM
            self._redraw_map(force_static=True)
            self._update_detail_card()
            return
        last_edge = self._pair_last_edge.get(pair)
        if last_edge is not None:
            self._focus_bunched_edge(last_edge)

    def _refresh_bunching_log(self) -> None:
        total_events = sum(self._edge_bunching_counts.values())
        n_pairs = len(self._train_pair_bunching_counts)
        if hasattr(self, "bunching_log_btn"):
            label = (
                f"Bunching Log ({total_events}E · {n_pairs}P)"
                if total_events or n_pairs
                else "Bunching Log (0)"
            )
            self.bunching_log_btn.configure(text=label)

        if self._bunching_win is None or not self._bunching_win.winfo_exists():
            return
        if self._bunching_edge_tree is not None:
            for item in self._bunching_edge_tree.get_children():
                self._bunching_edge_tree.delete(item)
            sorted_edges = sorted(
                self._edge_bunching_counts.items(),
                key=lambda kv: (0 if kv[0] in self._active_bunched_edges else 1, -kv[1], kv[0]),
            )
            for dir_edge, count in sorted_edges:
                active_txt = "ACTIVE" if dir_edge in self._active_bunched_edges else "Cleared"
                iid = f"{dir_edge[0]}|{dir_edge[1]}|{dir_edge[2]}"
                self._bunching_edge_tree.insert(
                    "", tk.END, iid=iid, values=(self._format_edge_label(dir_edge), active_txt, count),
                )
        if self._bunching_train_tree is not None:
            for item in self._bunching_train_tree.get_children():
                self._bunching_train_tree.delete(item)
            sorted_pairs = sorted(
                self._train_pair_bunching_counts.items(),
                key=lambda kv: (-kv[1], kv[0]),
            )
            for pair, count in sorted_pairs:
                iid = f"{pair[0]}|{pair[1]}"
                self._bunching_train_tree.insert(
                    "", tk.END, iid=iid, values=(self._format_train_pair_label(pair), count),
                )

    def _open_bunching_log(self) -> None:
        if self._bunching_win is not None and self._bunching_win.winfo_exists():
            self._bunching_win.lift()
            self._refresh_bunching_log()
            return

        win = tk.Toplevel(self)
        win.title("Bunching Event Counters (Real Location Data)")
        win.geometry(BUNCHING_LOG_GEOMETRY)
        win.configure(bg=COLOR_UI_BG)
        self._bunching_win = win

        def _on_close() -> None:
            self._bunching_win = None
            self._bunching_edge_tree = None
            self._bunching_train_tree = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", _on_close)

        top = tk.Frame(win, bg=COLOR_UI_BG, padx=10, pady=8)
        top.pack(fill=tk.X)
        tk.Label(
            top,
            text="Novel Bunching Events — Click Any Row to Jump to Map Location",
            bg=COLOR_UI_BG, fg=COLOR_TEXT_PRIMARY, font=(UI_FONT_FAMILY, 9, "bold"),
        ).pack(side=tk.LEFT)
        tk.Button(
            top, text="Reset Counts", command=self._reset_bunching_counts,
            bg=COLOR_MAP_BG, fg=COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=8, pady=2,
            font=(UI_FONT_FAMILY, 8), cursor="hand2",
        ).pack(side=tk.RIGHT)

        panes = tk.PanedWindow(win, orient=tk.VERTICAL, bg=COLOR_SASH, sashwidth=4)
        panes.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        edge_frame = tk.LabelFrame(
            panes, text=" Edge Novel Bunching Events ",
            bg=COLOR_MAP_BG, fg=COLOR_TEXT_PRIMARY, font=(UI_FONT_FAMILY, 9, "bold"), padx=6, pady=6,
        )
        edge_tree = ttk.Treeview(edge_frame, columns=("edge", "status", "events"), show="headings")
        edge_tree.heading("edge", text="Directed Edge (Line: From → To)")
        edge_tree.heading("status", text="Flag")
        edge_tree.heading("events", text="Events")
        edge_tree.column("edge", width=380, anchor=tk.W)
        edge_tree.column("status", width=80, anchor=tk.CENTER)
        edge_tree.column("events", width=70, anchor=tk.CENTER)
        edge_tree.pack(fill=tk.BOTH, expand=True)
        panes.add(edge_frame, minsize=140, stretch="always")

        train_frame = tk.LabelFrame(
            panes, text=" Bunched Train Pairs (Forward / Rear) ",
            bg=COLOR_MAP_BG, fg=COLOR_TEXT_PRIMARY, font=(UI_FONT_FAMILY, 9, "bold"), padx=6, pady=6,
        )
        train_tree = ttk.Treeview(train_frame, columns=("pair", "events"), show="headings")
        train_tree.heading("pair", text="Forward / Rear Train Pair")
        train_tree.heading("events", text="Triggers")
        train_tree.column("pair", width=440, anchor=tk.W)
        train_tree.column("events", width=90, anchor=tk.CENTER)
        train_tree.pack(fill=tk.BOTH, expand=True)
        panes.add(train_frame, minsize=140, stretch="always")

        def _on_edge_click(event: tk.Event) -> None:
            iid = edge_tree.identify_row(event.y)
            if not iid:
                return
            parts = iid.split("|")
            if len(parts) == 3:
                self._focus_bunched_edge((parts[0], parts[1], parts[2]))

        def _on_pair_click(event: tk.Event) -> None:
            iid = train_tree.identify_row(event.y)
            if not iid:
                return
            parts = iid.split("|")
            if len(parts) == 2:
                self._focus_train_pair((parts[0], parts[1]))

        edge_tree.bind("<ButtonRelease-1>", _on_edge_click)
        train_tree.bind("<ButtonRelease-1>", _on_pair_click)

        self._bunching_edge_tree = edge_tree
        self._bunching_train_tree = train_tree
        self._refresh_bunching_log()

    def _toggle_smooth_mode(self) -> None:
        self.smooth_mode = not self.smooth_mode
        self._last_anim_mono = time.monotonic()
        if self.smooth_mode:
            self.smooth_btn.configure(
                text="Smooth: On", bg=COLOR_SMOOTH_ON_BG, fg=COLOR_HEADER_FG,
                activebackground=COLOR_SMOOTH_ON_ACTIVE_BG, activeforeground=COLOR_HEADER_FG,
            )
            now = datetime.now()
            self._motion_ctrl.reset()
            if self.trains:
                moved_map = {k: v[2] for k, v in self._train_movement.items()}
                self._motion_ctrl.sync_trains(
                    self.trains, now, initialize_at_eta=True, movement_timestamps=moved_map,
                )
                self._smooth_results = self._motion_ctrl.snapshot_results()
            if self._tick_after_id is not None:
                try:
                    self.after_cancel(self._tick_after_id)
                except tk.TclError:
                    pass
                self._tick_after_id = self.after(SMOOTH_FRAME_TARGET_MS, self._tick_loop)
        else:
            self.smooth_btn.configure(
                text="Smooth: Off", bg=COLOR_BTN_BG, fg=COLOR_TEXT_PRIMARY,
                activebackground=COLOR_BORDER, activeforeground=COLOR_TEXT_PRIMARY,
            )
            self._motion_ctrl.reset()
            self._smooth_results = {}
        self._redraw_map()
        if self.sidebar_visible:
            self._update_detail_card()

    def _manual_refresh(self) -> None:
        self._trigger_fetch(manual=True)

    def _on_filter_changed(self) -> None:
        self._redraw_map()
        self._refresh_sidebar()

    def _set_all_lines(self, value: bool) -> None:
        for var in self.visible_lines.values():
            var.set(value)
        self._on_filter_changed()

    def _on_station_mode_changed(self, _event: Optional[tk.Event] = None) -> None:
        if self.station_label_mode.get() != "Off":
            self.hovered_station_id = None
        self._update_clear_pins_button()
        self._redraw_map()

    def _clear_pinned_stations(self) -> None:
        if not self.pinned_station_ids:
            return
        self.pinned_station_ids.clear()
        self._update_clear_pins_button()
        self._redraw_map()

    def _update_clear_pins_button(self) -> None:
        count = len(self.pinned_station_ids)
        if self.station_label_mode.get() == "Off" and count > 0:
            self.clear_pins_btn.configure(text=f"Clear Pins ({count})", state=tk.NORMAL)
        elif count > 0:
            self.clear_pins_btn.configure(text=f"Clear Pins ({count})", state=tk.DISABLED)
        else:
            self.clear_pins_btn.configure(text="Clear Pins", state=tk.DISABLED)

    # ------------------------------------------------------------------
    # Projection, Smooth Pan & Zoom
    # ------------------------------------------------------------------
    def _base_scale_for(self, w: int, h: int) -> float:
        lon_span = (MAP_LON_MAX - MAP_LON_MIN) * self._cos_lat
        lat_span = MAP_LAT_MAX - MAP_LAT_MIN
        return min((w - MAP_FIT_PAD_X_PX) / lon_span, (h - MAP_FIT_PAD_Y_PX) / lat_span)

    def _base_scale(self) -> float:
        return self._base_scale_for(max(200, self.canvas.winfo_width()), max(200, self.canvas.winfo_height()))

    def _make_projector(self, w: int, h: int) -> Callable[[float, float], Tuple[float, float]]:
        """Return a fast zero-Tcl-call ``(lat, lon) -> (x, y)`` closure for one redraw."""
        cw, ch = max(200, w), max(200, h)
        scale = self._base_scale_for(cw, ch) * self.zoom
        lon_scale = self._cos_lat * scale
        half_w = cw * 0.5
        half_h = ch * 0.5
        c_lat = self.center_lat
        c_lon = self.center_lon

        def _proj(lat: float, lon: float) -> Tuple[float, float]:
            return (half_w + (lon - c_lon) * lon_scale, half_h - (lat - c_lat) * scale)

        return _proj

    def _geo_to_screen(self, lat: float, lon: float) -> Tuple[float, float]:
        w = max(200, self.canvas.winfo_width())
        h = max(200, self.canvas.winfo_height())
        scale = self._base_scale_for(w, h) * self.zoom
        x = w * 0.5 + (lon - self.center_lon) * self._cos_lat * scale
        y = h * 0.5 - (lat - self.center_lat) * scale
        return x, y

    def _screen_to_geo(self, x: float, y: float) -> Tuple[float, float]:
        w = max(200, self.canvas.winfo_width())
        h = max(200, self.canvas.winfo_height())
        scale = self._base_scale_for(w, h) * self.zoom
        lon = self.center_lon + (x - w * 0.5) / (self._cos_lat * scale)
        lat = self.center_lat - (y - h * 0.5) / scale
        return lat, lon

    def _fit_map_to_network(self) -> None:
        self.center_lat = (MAP_LAT_MIN + MAP_LAT_MAX) / 2.0
        self.center_lon = (MAP_LON_MIN + MAP_LON_MAX) / 2.0
        self.zoom = 1.0
        self._redraw_map()

    def _focus_loop(self) -> None:
        self.center_lat = LOOP_FOCUS_LAT
        self.center_lon = LOOP_FOCUS_LON
        self.zoom = LOOP_FOCUS_ZOOM
        self._redraw_map()

    def _zoom_by(self, factor: float, pivot_xy: Optional[Tuple[float, float]] = None) -> None:
        old_zoom = self.zoom
        new_zoom = max(ZOOM_MIN, min(ZOOM_MAX, old_zoom * factor))
        if abs(new_zoom - old_zoom) < 1e-6:
            return
        if pivot_xy is not None:
            px, py = pivot_xy
            lat_before, lon_before = self._screen_to_geo(px, py)
            self.zoom = new_zoom
            lat_after, lon_after = self._screen_to_geo(px, py)
            self.center_lat += lat_before - lat_after
            self.center_lon += lon_before - lon_after
        else:
            self.zoom = new_zoom
        self._redraw_map()

    def _on_mouse_down(self, event: tk.Event) -> None:
        self._drag_state = (event.x, event.y, self.center_lat, self.center_lon, event.x, event.y)

    def _on_mouse_drag(self, event: tk.Event) -> None:
        if self._drag_state is None:
            return
        x0, y0, lat0, lon0, last_x, last_y = self._drag_state
        step_dx = event.x - last_x
        step_dy = event.y - last_y
        if step_dx == 0 and step_dy == 0:
            return
        # Instant GPU/canvas-level pixel shift during active drag (60+ fps even in All mode);
        # static layout rebuilds cleanly once on mouse release.
        self.canvas.move("all", step_dx, step_dy)
        scale = self._base_scale() * self.zoom
        self.center_lon = lon0 - (event.x - x0) / (self._cos_lat * scale)
        self.center_lat = lat0 + (event.y - y0) / scale
        self._drag_state = (x0, y0, lat0, lon0, event.x, event.y)

    def _on_mouse_up(self, event: tk.Event) -> None:
        if self._drag_state is None:
            return
        x0, y0, _, _, _, _ = self._drag_state
        self._drag_state = None
        if abs(event.x - x0) <= DRAG_CLICK_TOLERANCE_PX and abs(event.y - y0) <= DRAG_CLICK_TOLERANCE_PX:
            hit_train = self._find_train_at(event.x, event.y)
            if hit_train is not None:
                self.selected_train_key = hit_train
                self._sync_tree_selection(hit_train)
            else:
                self.selected_train_key = None
                if self.station_label_mode.get() == "Off":
                    hit_sta = self._find_station_at(event.x, event.y)
                    if hit_sta is not None:
                        if hit_sta in self.pinned_station_ids:
                            self.pinned_station_ids.discard(hit_sta)
                        else:
                            self.pinned_station_ids.add(hit_sta)
                        self._update_clear_pins_button()
            self._redraw_map()
            self._update_detail_card()
        else:
            # Finalize pan with a clean full static+dynamic redraw.
            self._redraw_map(force_static=True)

    def _on_mouse_move(self, event: tk.Event) -> None:
        if self._drag_state is not None:
            return
        hit_train = self._find_train_at(event.x, event.y)
        hit_sta: Optional[str] = None
        if hit_train is None and self.station_label_mode.get() == "Off":
            hit_sta = self._find_station_at(event.x, event.y)

        if hit_train != self.hovered_train_key or hit_sta != self.hovered_station_id:
            self.hovered_train_key = hit_train
            self.hovered_station_id = hit_sta
            interactive = (hit_train is not None) or (hit_sta is not None)
            self.canvas.configure(cursor="hand2" if interactive else "fleur")
            self._redraw_map()

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        factor = ZOOM_WHEEL_FACTOR if event.delta > 0 else 1.0 / ZOOM_WHEEL_FACTOR
        self._zoom_by(factor, pivot_xy=(event.x, event.y))

    def _on_mouse_wheel_linux(self, event: tk.Event, factor: float) -> None:
        self._zoom_by(factor, pivot_xy=(event.x, event.y))

    def _find_train_at(self, x: float, y: float) -> Optional[str]:
        best_key: Optional[str] = None
        best_d = float("inf")
        for key, tx, ty, radius, _tr in self._train_hit_targets:
            d = math.hypot(x - tx, y - ty)
            if d <= max(TRAIN_HIT_MIN_RADIUS_PX, radius + TRAIN_HIT_EXTRA_PAD_PX) and d < best_d:
                best_d = d
                best_key = key
        return best_key

    def _find_station_at(self, x: float, y: float, pad: float = STATION_HIT_PAD_PX) -> Optional[str]:
        best_sid: Optional[str] = None
        best_d = float("inf")
        for sid, x0, y0, x1, y1, _name in self._station_hit_targets:
            if (x0 - pad) <= x <= (x1 + pad) and (y0 - pad) <= y <= (y1 + pad):
                d = math.hypot(x - (x0 + x1) * 0.5, y - (y0 + y1) * 0.5)
                if d < best_d:
                    best_d = d
                    best_sid = sid
        return best_sid

    def _on_tree_select(self, _event: tk.Event) -> None:
        sel = self.train_tree.selection()
        if not sel:
            return
        key = sel[0]
        self.selected_train_key = key
        tr = self._find_train_by_key(key)
        if tr is not None:
            d_lat, d_lon = (
                get_display_latlon(tr.nearest_station_id)
                if tr.nearest_station_id in STATION_BY_ID
                else (tr.snapped_lat, tr.snapped_lon)
            )
            self.center_lat = (tr.snapped_lat + d_lat) * 0.5
            self.center_lon = (tr.snapped_lon + d_lon) * 0.5
            if self.zoom < TREE_SELECT_MIN_ZOOM:
                self.zoom = TREE_SELECT_TARGET_ZOOM
        self._redraw_map()
        self._update_detail_card()

    def _sync_tree_selection(self, key: str) -> None:
        if self.train_tree.exists(key):
            self.train_tree.selection_set(key)
            self.train_tree.see(key)

    # ------------------------------------------------------------------
    # Rate-Limited Polling Loop
    # ------------------------------------------------------------------
    def _tick_loop(self) -> None:
        frame_start_mono = time.monotonic()
        did_redraw = self._drain_results()

        now_mono = time.monotonic()
        if self.polling_active and not self._fetch_in_flight and now_mono >= self.next_poll_at:
            self._trigger_fetch(manual=False)

        if self.smooth_mode and self.trains:
            dt = max(0.0, now_mono - self._last_anim_mono)
            self._last_anim_mono = now_mono
            self._smooth_results = self._motion_ctrl.step_all(dt, datetime.now())
            if self._drag_state is None:
                self._redraw_map()
                did_redraw = True
        else:
            self._last_anim_mono = now_mono

        # Keep telemetry bar & sidebar Treeview updates strictly at ~1 Hz even during
        # 60 fps Smooth Mode animation to avoid unnecessary CPU churn.
        if (now_mono - self._last_ui_refresh_mono) >= UI_REFRESH_INTERVAL_SEC or not self.smooth_mode:
            self._last_ui_refresh_mono = now_mono
            self._update_telemetry_bar()
            if self.sidebar_visible:
                self._refresh_sidebar()
                self._update_detail_card()
            if not did_redraw and not self.smooth_mode and self.trains and self._drag_state is None:
                self._redraw_map()

        if self.smooth_mode:
            # Drift-compensated 60 fps target (SMOOTH_FRAME_TARGET_MS minus frame work time)
            elapsed_ms = int((time.monotonic() - frame_start_mono) * 1000.0)
            next_ms = max(1, SMOOTH_FRAME_TARGET_MS - elapsed_ms)
        else:
            next_ms = STATIC_TICK_INTERVAL_MS
        self._tick_after_id = self.after(next_ms, self._tick_loop)

    def _trigger_fetch(self, manual: bool = False) -> None:
        if self._fetch_in_flight:
            return

        if not self.simulation_mode and not self.api_client.credentials_path.exists():
            self.status_message = (
                "credentials.py missing — add credentials.py to enable Live API, "
                "or click 'Switch to Simulation'."
            )
            self.status_is_error = True
            self.next_poll_at = time.monotonic() + self.poll_interval
            return

        self._fetch_in_flight = True
        self.next_poll_at = time.monotonic() + self.poll_interval
        client = self.sim_client if self.simulation_mode else self.api_client

        def worker() -> None:
            try:
                result = client.fetch_train_positions(wait_for_slot=False)
                self._result_queue.put(("ok", result))
            except RateLimitExceededError as exc:
                self._result_queue.put(("ratelimit", exc))
            except CredentialsError as exc:
                self._result_queue.put(("creds", exc))
            except CTAAPIError as exc:
                self._result_queue.put(("apierr", exc))
            except Exception as exc:  # pragma: no cover - defensive UI guard
                self._result_queue.put(("err", exc))

        threading.Thread(target=worker, daemon=True, name="cta-api-poll").start()
        if manual:
            self.status_message = "Requesting updated train positions..."
            self.status_is_error = False

    def _drain_results(self) -> bool:
        """Process completed background fetch results. Returns True if map redrew."""
        did_redraw = False
        while True:
            try:
                kind, payload = self._result_queue.get_nowait()
            except queue.Empty:
                break

            self._fetch_in_flight = False
            if kind == "ok":
                assert isinstance(payload, FetchResult)
                self.trains = payload.trains
                self._train_seg_cache.clear()
                self.last_response_ts = payload.response_timestamp or datetime.now()
                self._update_train_movement(self.trains, self.last_response_ts)
                self._update_bunching_state(self.trains)
                if self.smooth_mode:
                    self._motion_ctrl.sync_trains(self.trains, datetime.now(), initialize_at_eta=False)
                    self._smooth_results = self._motion_ctrl.snapshot_results()
                mode_word = "Simulated" if self.simulation_mode else "Live"
                ts_txt = self.last_response_ts.strftime("%H:%M:%S")
                sched_note = (
                    f", skipped {payload.skipped_scheduled_count} scheduled"
                    if payload.skipped_scheduled_count > 0
                    else ""
                )
                self.status_message = (
                    f"{mode_word} update at {ts_txt}: {len(self.trains)} live trains "
                    f"across all 8 lines (1 API transaction{sched_note})."
                )
                self.status_is_error = False
                if not self.smooth_mode:
                    self._redraw_map()
                    did_redraw = True
                if self.sidebar_visible:
                    self._refresh_sidebar()
                    self._update_detail_card()
            elif kind == "ratelimit":
                exc = payload
                assert isinstance(exc, RateLimitExceededError)
                self.next_poll_at = max(
                    self.next_poll_at, time.monotonic() + max(1.0, exc.retry_after_seconds)
                )
                self.status_message = f"Rate limit guard blocked request: {exc}"
                self.status_is_error = True
            elif kind == "creds":
                self.status_message = str(payload)
                self.status_is_error = True
            elif kind == "apierr":
                self.status_message = f"CTA API Error: {payload}"
                self.status_is_error = True
            else:
                self.status_message = f"Unexpected error: {payload}"
                self.status_is_error = True
        return did_redraw

    def _update_train_movement(self, trains: List[TrainPosition], obs_ts: datetime) -> None:
        """Record the timestamp when each train's reported lat/lon last changed."""
        updated: Dict[str, Tuple[float, float, datetime]] = {}
        for tr in trains:
            key = train_key(tr)
            prev = self._train_movement.get(key)
            if prev is None:
                updated[key] = (tr.lat, tr.lon, obs_ts)
            else:
                plat, plon, _moved_ts = prev
                if abs(tr.lat - plat) > MOVEMENT_EPS_DEG or abs(tr.lon - plon) > MOVEMENT_EPS_DEG:
                    updated[key] = (tr.lat, tr.lon, obs_ts)
                else:
                    updated[key] = prev
        self._train_movement = updated

    def _last_moved_ts(self, key: str) -> Optional[datetime]:
        """Return timestamp when the train's reported lat/lon last changed."""
        entry = self._train_movement.get(key)
        return entry[2] if entry is not None else None

    def _format_last_moved(self, key: str, now: datetime) -> str:
        """Format last observed coordinate change timestamp and age."""
        moved_ts = self._last_moved_ts(key)
        if moved_ts is None:
            return "N/A"
        age_txt, _ = format_age_timer(moved_ts, now)
        return f"{moved_ts.strftime('%H:%M:%S')} ({age_txt})"

    def _update_telemetry_bar(self) -> None:
        limiter = self.sim_rate_limiter if self.simulation_mode else self.rate_limiter
        snap = limiter.snapshot()
        next_s = max(0, int(round(self.next_poll_at - time.monotonic())))
        state_word = f"Next poll: {next_s}s" if self.polling_active else "PAUSED"
        self.telemetry_lbl.configure(
            text=(
                f"Rate Limit  1m: {snap.tx_last_minute}/{snap.max_per_minute}  |  "
                f"Day: {snap.tx_today}/{snap.max_per_day:,}  |  {state_word}"
            )
        )
        self.status_lbl.configure(
            text=self.status_message,
            fg=COLOR_STATUS_ERROR_FG if self.status_is_error else COLOR_TEXT_LABEL,
            bg=COLOR_STATUS_ERROR_BG if self.status_is_error else COLOR_BORDER,
        )

    # ------------------------------------------------------------------
    # Sidebar Table, Sorting & Detail Card
    # ------------------------------------------------------------------
    def _sort_by_column(self, col: str) -> None:
        if self._sort_column == col:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_column = col
            self._sort_reverse = False
        self._update_sort_headings()
        self._refresh_sidebar()

    def _update_sort_headings(self) -> None:
        arrow = " \u25BC" if self._sort_reverse else " \u25B2"
        for col, (label, _width) in self._tree_headings.items():
            self.train_tree.heading(col, text=f"{label}{arrow}" if col == self._sort_column else label)

    def _train_sort_key(self, tr: TrainPosition, now: datetime) -> Tuple[object, ...]:
        col = self._sort_column
        if col == "run":
            try:
                return (0, int(tr.run_number), tr.route_code)
            except ValueError:
                return (1, tr.run_number.lower(), tr.route_code)
        if col == "line":
            return (tr.line_name.lower(), tr.run_number.zfill(4))
        if col == "dir":
            return (tr.direction_label.lower(), tr.line_name.lower(), tr.run_number.zfill(4))
        if col == "nearest":
            return (tr.nearest_station_name.lower(), tr.nearest_station_miles, tr.run_number.zfill(4))
        if col == "next_arr":
            if tr.arrival_time is not None:
                eta = (tr.arrival_time - now).total_seconds()
            elif tr.is_approaching:
                eta = 0.0
            else:
                eta = float("inf")
            return (eta, tr.next_station_name.lower(), tr.run_number.zfill(4))
        if col == "due":
            is_due = self._is_train_due(tr, now)
            eta = (tr.arrival_time - now).total_seconds() if tr.arrival_time is not None else float("inf")
            return (0 if is_due else 1, eta, tr.line_name.lower(), tr.run_number.zfill(4))
        if col == "age":
            _txt, age_sec = format_age_timer(self._last_moved_ts(train_key(tr)), now)
            return (age_sec if age_sec >= 0 else 10**9, tr.line_name.lower(), tr.run_number.zfill(4))
        return (tr.route_code, tr.run_number.zfill(4))

    @staticmethod
    def _is_train_due(tr: TrainPosition, now: datetime) -> bool:
        """Return True if train is approaching or projected arrival is <= DUE_THRESHOLD_SECONDS."""
        if tr.is_approaching:
            return True
        return tr.arrival_time is not None and (tr.arrival_time - now).total_seconds() <= DUE_THRESHOLD_SECONDS

    @staticmethod
    def _age_color(age_sec: int) -> str:
        """Return Fresh (G), Aging (Y), or Stale (R) color for a last-moved age."""
        if age_sec >= AGE_STALE_SECONDS:
            return COLOR_STALE
        if age_sec >= AGE_AGING_SECONDS:
            return COLOR_AGING
        return COLOR_FRESH

    @staticmethod
    def _classify_train_tag(tr: TrainPosition, now: datetime, age_sec: int) -> str:
        """Return display tag priority: delayed > stale > aging > fresh."""
        if tr.is_delayed:
            return "delayed"
        if age_sec >= AGE_STALE_SECONDS:
            return "stale"
        if age_sec >= AGE_AGING_SECONDS:
            return "aging"
        return "fresh"

    def _filtered_trains(self, now: Optional[datetime] = None) -> List[TrainPosition]:
        q = self.search_var.get().strip().lower()
        items: List[TrainPosition] = []
        for tr in self.trains:
            if not self.visible_lines[tr.route_code].get():
                continue
            if q:
                blob = (
                    f"{tr.run_number} {tr.line_name} {tr.direction_label} "
                    f"{tr.nearest_station_name} {tr.next_station_name}"
                ).lower()
                if q not in blob:
                    continue
            items.append(tr)
        current = now or datetime.now()
        items.sort(key=lambda t: self._train_sort_key(t, current), reverse=self._sort_reverse)
        return items

    def _refresh_sidebar(self) -> None:
        if not self.sidebar_visible:
            return
        now = datetime.now()
        visible = self._filtered_trains(now=now)
        self.train_count_lbl.configure(text=f"Active Trains ({len(visible)})")

        current_order = list(self.train_tree.get_children())
        existing = set(current_order)
        seen: Set[str] = set()
        for idx, tr in enumerate(visible):
            key = train_key(tr)
            seen.add(key)
            arr_txt = format_arrival_countdown(tr.arrival_time, now, tr.is_approaching, tr.is_delayed)
            age_txt, age_sec = format_age_timer(self._last_moved_ts(key), now)
            due_txt = "Due" if self._is_train_due(tr, now) else ""
            values = (
                tr.run_number,
                CTA_LINES[tr.route_code].short_name,
                tr.direction_label,
                tr.nearest_station_name,
                f"{tr.next_station_name} · {arr_txt}",
                due_txt,
                age_txt,
            )
            tag = self._classify_train_tag(tr, now, age_sec)
            if key in existing:
                self.train_tree.item(key, values=values, tags=(tag,))
                if idx >= len(current_order) or current_order[idx] != key:
                    self.train_tree.move(key, "", idx)
                    if key in current_order:
                        current_order.remove(key)
                    current_order.insert(idx, key)
            else:
                self.train_tree.insert("", idx, iid=key, values=values, tags=(tag,))
                current_order.insert(idx, key)

        for old_key in existing - seen:
            self.train_tree.delete(old_key)

    def _update_detail_card(self) -> None:
        if not self.sidebar_visible:
            return
        if not self.selected_train_key:
            self.detail_text.configure(text="Click any train circle on the map or row above to inspect.")
            return
        match = self._find_train_by_key(self.selected_train_key)
        if match is None:
            self.detail_text.configure(text="Selected train is no longer active.")
            return

        now = datetime.now()
        arr_txt = format_arrival_countdown(match.arrival_time, now, match.is_approaching, match.is_delayed)
        age_txt, _ = format_age_timer(match.prediction_time, now)
        prdt_txt = match.prediction_time.strftime("%H:%M:%S") if match.prediction_time else "N/A"
        api_ts_txt = self.last_response_ts.strftime("%H:%M:%S") if self.last_response_ts else "N/A"
        moved_txt = self._format_last_moved(self.selected_train_key, now)
        flags_txt = [f for f, cond in (("APPROACHING", match.is_approaching), ("DELAYED", match.is_delayed)) if cond]
        status_line = " · ".join(flags_txt) if flags_txt else "In service"
        smooth_extra = ""
        if self.smooth_mode:
            sm = self._smooth_results.get(self.selected_train_key)
            if sm is not None:
                off_txt = format_smooth_offset(sm.offset_from_true_miles)
                if sm.holding_station_name:
                    smooth_extra = (
                        f"\nSmooth Mode: Holding at {sm.holding_station_name} "
                        f"(awaiting live check)  |  Δ vs true: {off_txt}"
                    )
                else:
                    smooth_extra = f"\nSmooth Mode: {sm.speed_mph:.1f} mph ({sm.phase})  |  Δ vs true: {off_txt}"

        self.detail_text.configure(
            text=(
                f"Run #{match.run_number}  |  {match.line_name} ({match.line_color})\n"
                f"Direction: {match.direction_label}  (heading {int(round(match.heading))}°)\n"
                f"Nearest Station: {match.nearest_station_name} ({match.nearest_station_miles:.2f} mi)\n"
                f"Next Station: {match.next_station_name}\n"
                f"Projected Arrival: {arr_txt}\n"
                f"Prediction Time (prdt): {prdt_txt}  (Age: {age_txt})\n"
                f"Last Moved (lat/lon): {moved_txt}\n"
                f"API Feed (tmst): {api_ts_txt}\n"
                f"Status: {status_line}{smooth_extra}"
            )
        )

    # ------------------------------------------------------------------
    # Map Drawing (Cached Static Layer + Fast Dynamic Train Layer)
    # ------------------------------------------------------------------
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

    def _redraw_map(self, force_static: bool = False) -> None:
        c = self.canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 50 or h < 50:
            return

        proj = self._make_projector(w, h)
        visible_routes = tuple(code for code in ALL_ROUTE_CODES if self.visible_lines[code].get())
        sta_mode = self.station_label_mode.get()
        static_key: Tuple[object, ...] = (
            w, h, round(self.center_lat, 6), round(self.center_lon, 6),
            round(self.zoom, 4), visible_routes, sta_mode,
        )

        if force_static or static_key != self._static_layer_key:
            c.delete("all")
            self._static_layer_key = static_key
            self._draw_static_map_layer(w, h, visible_routes, sta_mode, proj)
        else:
            c.delete("dynamic")

        self._draw_dynamic_train_layer(w, h, proj)

    def _draw_background_and_water(
        self,
        c: tk.Canvas,
        w: int,
        h: int,
        proj: Callable[[float, float], Tuple[float, float]],
    ) -> List[Tuple[float, float, float, float]]:
        """Draw subtle coordinate grid, Lake Michigan, Chicago River, and geo labels."""
        grid_step = GRID_STEP_DEG
        lon_g = math.floor(MAP_LON_MIN / grid_step) * grid_step
        while lon_g <= MAP_LON_MAX + 0.08:
            x, _ = proj(MAP_LAT_MIN, lon_g)
            if -20 <= x <= w + 20:
                c.create_line(x, 0, x, h, fill=COLOR_GRID_LINE, width=1, tags="static")
            lon_g += grid_step
        lat_g = math.floor(MAP_LAT_MIN / grid_step) * grid_step
        while lat_g <= MAP_LAT_MAX + 0.08:
            _, y = proj(lat_g, MAP_LON_MIN)
            if -20 <= y <= h + 20:
                c.create_line(0, y, w, y, fill=COLOR_GRID_LINE, width=1, tags="static")
            lat_g += grid_step

        lake_pts = [coord for lat, lon in LAKE_MICHIGAN_POLYGON for coord in proj(lat, lon)]
        c.create_polygon(lake_pts, fill=COLOR_LAKE_FILL, outline=COLOR_LAKE_OUTLINE, width=1.5, tags="static")

        river_w = max(2, int(2.5 * min(2.0, self.zoom ** 0.4)))
        for river in CHICAGO_RIVER_LINES:
            rpts = [coord for lat, lon in river for coord in proj(lat, lon)]
            c.create_line(rpts, fill=COLOR_RIVER_LINE, width=river_w, capstyle=tk.ROUND, joinstyle=tk.ROUND, tags="static")

        geo_label_boxes: List[Tuple[float, float, float, float]] = []
        for text, lat, lon, fsize in GEO_LABELS:
            x, y = proj(lat, lon)
            if -40 <= x <= w + 40 and -20 <= y <= h + 20:
                tid = c.create_text(
                    x, y, text=text,
                    fill=COLOR_GEO_LABEL_LAND if text != "LAKE MICHIGAN" else COLOR_GEO_LABEL_LAKE,
                    font=(UI_FONT_FAMILY, fsize, "bold"), tags="static",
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
        """Draw a single CTA route's colored track stroke (with Yellow outer border)."""
        line = CTA_LINES[code]
        if code == "y":
            c.create_line(
                flat, fill=COLOR_YELLOW_TRACK_OUTLINE, width=line_width,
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
        """Two-pass per-route rendering (white halos then colored strokes) using Y-merge trims."""
        for code in _TRACK_DRAW_ORDER:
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
                    flat, fill=COLOR_MAP_BG, width=line_width + 2,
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
        """Render single-line circles and multi-line transfer pills, recording hit targets."""
        node_r = max(
            STATION_NODE_RADIUS_MIN_PX,
            min(STATION_NODE_RADIUS_MAX_PX, line_width * STATION_NODE_RADIUS_LW_MULT),
        )
        station_inputs: List[StationLabelInput] = []
        node_boxes: List[Tuple[float, float, float, float]] = []
        self._station_hit_targets = []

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
                c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], fill=COLOR_TEXT_PRIMARY, width=pill_outer + 2.6, capstyle=tk.ROUND, tags=("static", "station_node"))
                c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], fill=COLOR_MAP_BG, width=pill_outer - 0.6, capstyle=tk.ROUND, tags=("static", "station_node"))
                half_pad = (pill_outer + 2.6) * 0.5
                bbox = (min(p_a[0], p_b[0]) - half_pad, min(p_a[1], p_b[1]) - half_pad, max(p_a[0], p_b[0]) + half_pad, max(p_a[1], p_b[1]) + half_pad)
            else:
                tx_s, ty_s = pts[0]
                r = node_r + (TERMINAL_NODE_RADIUS_BONUS_PX if sta.is_terminal else 0.0)
                outline_col = COLOR_TEXT_PRIMARY if (sta.is_terminal or sta.is_transfer) else CTA_LINES[lines_here[0]].color
                c.create_oval(
                    tx_s - r, ty_s - r, tx_s + r, ty_s + r,
                    fill=COLOR_MAP_BG, outline=outline_col,
                    width=2.0 if (sta.is_terminal or sta.is_transfer) else 1.5, tags=("static", "station_node"),
                )
                bbox = (tx_s - r - 1, ty_s - r - 1, tx_s + r + 1, ty_s + r + 1)

            node_boxes.append(bbox)
            self._station_hit_targets.append((sta.station_id, bbox[0], bbox[1], bbox[2], bbox[3], sta.name))
            station_inputs.append(
                StationLabelInput(
                    station_id=sta.station_id, name=sta.name, lines=lines_here,
                    is_terminal=sta.is_terminal, is_transfer=sta.is_transfer,
                    cx=cx, cy=cy, bbox=bbox,
                )
            )
        return station_inputs, node_boxes

    @staticmethod
    def _draw_station_labels(c: tk.Canvas, layout: LabelLayoutResult) -> None:
        """Render short leader lines and crisp horizontal / 45-deg station labels."""
        for item in layout.items:
            if item.displacement <= LEADER_MIN_DISP_PX:
                continue
            bx0, by0, bx1, by1 = item.box
            c.create_line(
                item.station_cx, item.station_cy,
                max(bx0, min(bx1, item.station_cx)), max(by0, min(by1, item.station_cy)),
                fill=COLOR_LEADER_LINE, width=1, dash=(2, 2), tags="static",
            )

        for item in layout.items:
            if item.angle != 0.0:
                row = item.rows[0]
                c.create_text(
                    item.anchor_x, item.anchor_y,
                    text=row.text, anchor=item.tk_anchor, angle=item.angle,
                    fill=row.text_color,
                    font=(UI_FONT_FAMILY, item.font_size, "bold" if row.bold else "normal"),
                    tags="static",
                )
            else:
                bx0, by0, bx1, by1 = item.box
                c.create_rectangle(
                    bx0, by0, bx1, by1,
                    fill=COLOR_MAP_BG,
                    outline=COLOR_SASH if item.is_multi else "",
                    width=1 if item.is_multi else 0,
                    tags="static",
                )
                for row_idx, row in enumerate(item.rows):
                    row_cy = by0 + 2.0 + row_idx * item.line_h + item.line_h * 0.5
                    text_x = bx0 + 3.0
                    if item.is_multi:
                        dx = bx0 + 6.0
                        c.create_oval(
                            dx - 2.8, row_cy - 2.8, dx + 2.8, row_cy + 2.8,
                            fill=CTA_LINES[row.primary_line].color,
                            outline=COLOR_YELLOW_SWATCH_OUTLINE if row.primary_line == "y" else "",
                            width=0.8 if row.primary_line == "y" else 0,
                            tags="static",
                        )
                        text_x = bx0 + item.swatch_w + 2.0
                    c.create_text(
                        text_x, row_cy,
                        text=row.text, anchor=tk.W, fill=row.text_color,
                        font=(UI_FONT_FAMILY, item.font_size, "bold" if row.bold else "normal"),
                        tags="static",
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
        """Cache static visual boxes & per-route viewport track segments for fast callout placement."""
        self._static_visual_boxes = list(node_boxes) + geo_label_boxes + [item.box for item in layout.items]
        self._static_track_segs_by_route = {}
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
            self._static_track_segs_by_route[r_code] = segs_here

    def _draw_static_map_layer(
        self,
        w: int,
        h: int,
        visible_routes: Tuple[str, ...],
        sta_mode: str,
        proj: Callable[[float, float], Tuple[float, float]],
    ) -> None:
        c = self.canvas
        geo_label_boxes = self._draw_background_and_water(c, w, h, proj)

        line_width = max(
            LINE_WIDTH_MIN,
            min(LINE_WIDTH_MAX, int(round(LINE_WIDTH_BASE + LINE_WIDTH_ZOOM_SLOPE * min(LINE_WIDTH_ZOOM_CAP, self.zoom)))),
        )
        self._last_line_width = line_width
        lane_gap_px = float(line_width) + (
            LANE_GAP_LOW_ZOOM_PAD_PX if self.zoom < LANE_GAP_ZOOM_THRESHOLD else LANE_GAP_HIGH_ZOOM_PAD_PX
        )
        corner_radius_px = max(
            CORNER_RADIUS_MIN_PX,
            min(CORNER_RADIUS_MAX_PX, CORNER_RADIUS_BASE_PX + self.zoom * CORNER_RADIUS_ZOOM_SLOPE),
        )

        route_polys, station_line_pos, _edge_orders = compute_corridor_lanes(
            visible_routes=visible_routes,
            geo_to_screen=proj,
            lane_gap_px=lane_gap_px,
            corner_radius_px=corner_radius_px,
        )
        self._last_screen_polylines = route_polys
        self._last_station_line_pos = station_line_pos
        self._bunched_edge_geom_cache.clear()

        self._draw_track_lanes(c, route_polys, line_width)
        if self.zoom >= LOOP_ARROWS_MIN_ZOOM:
            self._draw_loop_direction_arrows(c, route_polys, line_width)
        self._draw_loop_transfer_links(c, station_line_pos, visible_routes, line_width)

        station_inputs, node_boxes = self._draw_station_nodes(c, w, h, station_line_pos, line_width)
        layout = compute_station_label_layout(
            visible_stations=station_inputs,
            route_polys=route_polys,
            node_boxes=node_boxes,
            sta_mode=sta_mode,
            zoom=self.zoom,
            line_width=line_width,
            viewport_w=w,
            viewport_h=h,
            measure_fn=self._measure_label_text,
        )

        if sta_mode == "All" and layout.hidden_count > 0:
            shown = layout.total_candidates - layout.hidden_count
            self.hint_lbl.configure(text=f"Showing {shown}/{layout.total_candidates} stops — zoom in for more")
        else:
            self.hint_lbl.configure(text="Hover/click train for details")

        self._draw_station_labels(c, layout)
        self._cache_static_obstacles(w, h, node_boxes, geo_label_boxes, layout, route_polys)

    @staticmethod
    def _draw_loop_direction_arrows(
        c: tk.Canvas,
        route_polys: Dict[str, List[List[Tuple[float, float]]]],
        line_width: int,
    ) -> None:
        """Draw crisp white one-way chevrons on Brown (CCW) and Purple/Orange/Pink (CW)."""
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
                        if seg_len < LOOP_ARROW_MIN_SEG_LEN_PX:
                            break
                        cos_a, sin_a = dx / seg_len, dy / seg_len
                        fracs = (0.38, 0.62) if seg_len > LOOP_ARROW_DOUBLE_SEG_LEN_PX else (0.5,)
                        for t in fracs:
                            mx = p1[0] + dx * t
                            my = p1[1] + dy * t
                            # Local chevron vertices rotated along travel vector (cos_a, sin_a)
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
                                fill=COLOR_MAP_BG,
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
        """Draw subtle Loop interior transfer connectors (Jackson tunnel & Lake–Washington Pedway)."""
        if "red" not in visible_routes or "blue" not in visible_routes:
            return

        jb = station_line_pos.get("40070", {}).get("blue")
        jr = station_line_pos.get("40560", {}).get("red")
        if jb and jr and math.hypot(jr[0] - jb[0], jr[1] - jb[1]) >= 8.0:
            c.create_line(
                jb[0], jb[1], jr[0], jr[1],
                fill=COLOR_TEXT_PRIMARY,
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
                fill=COLOR_TRANSFER_PEDWAY,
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
        """Return ``(pad_px, outline_color, width, dash)`` for a train's outer status ring."""
        if is_sel or is_hov:
            return (3.5 if is_half else 4.0, COLOR_TEXT_PRIMARY, 2.5, ())
        if is_holding:
            return (2.8 if is_half else 3.5, COLOR_HOLDING, 2.2, (3, 2))
        if is_delayed:
            return (2.5 if is_half else 3.0, COLOR_DELAYED, 2.0, ())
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
        now: datetime,
        is_holding: bool = False,
    ) -> None:
        """Draw a single active train (full circle or 1.5x right-side half-circle)."""
        c = self.canvas
        rad = math.radians(lane_heading)
        dx, dy = math.sin(rad), -math.cos(rad)
        px, py = right_side_unit_vector(lane_heading)
        ring = self._ring_style(is_sel, is_hov, is_holding, tr.is_delayed, is_half)
        _age_txt, age_sec = format_age_timer(self._last_moved_ts(key), now)
        arrow_color = self._age_color(age_sec)

        if is_half:
            eff_r = r * HALF_CIRCLE_SIZE_SCALE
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
                fill=tr.line_color, outline=COLOR_MAP_BG, width=1.8, tags="dynamic",
            )
            arrow_len = max(5.5, eff_r * 0.56) * ARROW_SIZE_SCALE
            arrow_w = max(4.0, eff_r * 0.42) * ARROW_SIZE_SCALE
            cx_edge = htx + px * (eff_r * 0.32)
            cy_edge = hty + py * (eff_r * 0.32)
            c.create_polygon(
                cx_edge + dx * (eff_r + arrow_len * 0.65), cy_edge + dy * (eff_r + arrow_len * 0.65),
                cx_edge + dx * (eff_r - 2.0) + px * arrow_w, cy_edge + dy * (eff_r - 2.0) + py * arrow_w,
                cx_edge + dx * (eff_r - 2.0) - px * (arrow_w * 0.6), cy_edge + dy * (eff_r - 2.0) - py * (arrow_w * 0.6),
                fill=arrow_color, outline=COLOR_MAP_BG, width=0.9, tags=("dynamic", "train_arrow"),
            )
            center_x = htx + px * (eff_r * 0.42)
            center_y = hty + py * (eff_r * 0.42)
            self._train_hit_targets.append((key, center_x, center_y, eff_r * 0.85, tr))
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
            c.create_oval(tx - r, ty - r, tx + r, ty + r, fill=tr.line_color, outline=COLOR_MAP_BG, width=2.0, tags="dynamic")
            arrow_len = max(5.5, r * 0.62) * ARROW_SIZE_SCALE
            arrow_w = max(4.2, r * 0.48) * ARROW_SIZE_SCALE
            c.create_polygon(
                tx + dx * (r + arrow_len), ty + dy * (r + arrow_len),
                tx + dx * (r - 1.5) + px * arrow_w, ty + dy * (r - 1.5) + py * arrow_w,
                tx + dx * (r - 1.5) - px * arrow_w, ty + dy * (r - 1.5) - py * arrow_w,
                fill=arrow_color, outline=COLOR_MAP_BG, width=0.9, tags=("dynamic", "train_arrow"),
            )
            center_x, center_y = tx, ty
            self._train_hit_targets.append((key, tx, ty, r, tr))
            counter_max_w = (r - 2.2) * 1.9
            counter_size = 8 if r >= 12.0 else (7 if r >= 9.5 else 6)

        if self.zoom >= TRAIN_COUNTER_MIN_ZOOM:
            counter_txt = format_center_age_counter(age_sec)
            if counter_txt:
                tw, th = self._measure_label_text(counter_txt, counter_size, True)
                if tw <= counter_max_w and th <= (counter_max_w + 2.0):
                    c.create_text(
                        center_x, center_y, text=counter_txt, anchor=tk.CENTER,
                        fill=tr.text_color, font=(UI_FONT_FAMILY, counter_size, "bold"), tags="dynamic",
                    )

    def _draw_selected_station_highlights(
        self,
        c: tk.Canvas,
        selected_train: TrainPosition,
        station_line_pos: Dict[str, Dict[str, Tuple[float, float]]],
        line_width: int,
        proj: Callable[[float, float], Tuple[float, float]],
    ) -> None:
        """Draw blue (nearest) and green (next) station rings for the selected train."""
        for sid, ring_color in (
            (selected_train.nearest_station_id, COLOR_NEAREST_STATION_RING),
            (selected_train.next_station_id, COLOR_NEXT_STATION_RING),
        ):
            per_line = station_line_pos.get(sid)
            if per_line:
                p_a, p_b, _ = self._station_capsule_endpoints(list(per_line.values()))
                for col, wid, dash in (
                    (ring_color, max(20.0, line_width + 13.0), (4, 3)),
                    (COLOR_MAP_BG, max(15.0, line_width + 8.0), ()),
                    (COLOR_TEXT_PRIMARY, max(8.0, line_width + 4.0), ()),
                    (COLOR_MAP_BG, max(5.0, line_width + 1.0), ()),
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
        station_line_pos: Dict[str, Dict[str, Tuple[float, float]]],
        line_width: int,
    ) -> List[Tuple[float, float, float, float]]:
        """Render interactive hovered and pinned station callouts while Stations == 'Off'."""
        dynamic_label_boxes: List[Tuple[float, float, float, float]] = []
        if self.station_label_mode.get() != "Off":
            return dynamic_label_boxes

        active_sids = [sid for sid in sorted(self.pinned_station_ids) if sid in station_line_pos]
        if (
            self.hovered_station_id
            and self.hovered_station_id in station_line_pos
            and self.hovered_station_id not in active_sids
        ):
            active_sids.append(self.hovered_station_id)

        for sid in active_sids:
            sta = STATION_BY_ID.get(sid)
            per_line = station_line_pos.get(sid)
            if sta is None or not per_line:
                continue
            is_pinned = sid in self.pinned_station_ids
            p_a, p_b, (scx, scy) = self._station_capsule_endpoints(list(per_line.values()))
            c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], fill=COLOR_TEXT_PRIMARY if is_pinned else COLOR_TEXT_SUBTLE, width=max(12.0, line_width + 7.0), capstyle=tk.ROUND, tags="dynamic")
            c.create_line(p_a[0], p_a[1], p_b[0], p_b[1], fill=COLOR_MAP_BG, width=max(8.0, line_width + 3.0), capstyle=tk.ROUND, tags="dynamic")
            lbl_anchor = tk.SW if scx < w - 180 else tk.SE
            lbl_x = max(p_a[0], p_b[0]) + 10.0 if scx < w - 180 else min(p_a[0], p_b[0]) - 10.0
            lbl_y = max(20.0, scy - 8.0)
            t_id = c.create_text(
                lbl_x, lbl_y, text=sta.name, anchor=lbl_anchor,
                fill=COLOR_TEXT_PRIMARY, font=(UI_FONT_FAMILY, 8, "bold" if is_pinned else "normal"), tags="dynamic",
            )
            bb = c.bbox(t_id)
            if bb:
                rbox = (bb[0] - 5, bb[1] - 2, bb[2] + 5, bb[3] + 2)
                rect = c.create_rectangle(
                    *rbox,
                    fill=COLOR_MAP_BG, outline=COLOR_TEXT_PRIMARY if is_pinned else COLOR_TEXT_MUTED,
                    width=1.5 if is_pinned else 1.0, tags="dynamic",
                )
                c.tag_lower(rect, t_id)
                dynamic_label_boxes.append((float(rbox[0]), float(rbox[1]), float(rbox[2]), float(rbox[3])))
        return dynamic_label_boxes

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
        now: datetime,
    ) -> None:
        """Draw obstacle-free floating detail card for the hovered/selected train."""
        tr, tx, ty, lane_heading = callout_target
        arr_txt = format_arrival_countdown(tr.arrival_time, now, tr.is_approaching, tr.is_delayed)
        age_txt, _ = format_age_timer(tr.prediction_time, now)
        prdt_txt = tr.prediction_time.strftime("%H:%M:%S") if tr.prediction_time else "N/A"
        moved_age_txt, _ = format_age_timer(self._last_moved_ts(train_key(tr)), now)
        cardinal = compass_label(lane_heading)
        smooth_line = ""
        if self.smooth_mode:
            sm = self._smooth_results.get(train_key(tr))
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
        card_fnt = self._get_label_font(8, True)
        lines = card_txt.split("\n")
        text_w = max(float(card_fnt.measure(ln)) for ln in lines)
        text_h = float(card_fnt.metrics("linespace")) * len(lines)
        box_w = text_w + 18.0
        box_h = text_h + 14.0

        # Avoid covering static nodes, station/geo labels, pinned callouts, AND
        # trains/tracks of the SAME color line (other-color trains & lines may be covered).
        same_color_train_boxes: List[Tuple[float, float, float, float]] = []
        for idx_t, (tr_t, _k_t, ptx, pty, _hdg_t, pr_t, _sel_t, _hov_t, _hold_t) in enumerate(positioned):
            if tr_t.route_code != tr.route_code:
                continue
            pad_r = (pr_t * HALF_CIRCLE_SIZE_SCALE if idx_t in overlapping_idxs else pr_t) + CALLOUT_TRAIN_OBSTACLE_PAD_PX
            same_color_train_boxes.append((ptx - pad_r, pty - pad_r, ptx + pad_r, pty + pad_r))

        obstacles = self._static_visual_boxes + dynamic_label_boxes + same_color_train_boxes
        bx0, by0, bx1, by1 = choose_callout_box(
            anchor_x=tx,
            anchor_y=ty,
            box_w=box_w,
            box_h=box_h,
            viewport_w=w,
            viewport_h=h,
            obstacle_boxes=obstacles,
            track_segments=self._static_track_segs_by_route.get(tr.route_code, ()),
            track_pad=max(TRACK_CLEARANCE_MIN_PX, line_width * TRACK_CLEARANCE_LW_MULT + TRACK_CLEARANCE_OFFSET_PX),
        )[0]

        lx = max(bx0, min(bx1, tx))
        ly = max(by0, min(by1, ty))
        if math.hypot(lx - tx, ly - ty) > CALLOUT_LEADER_MIN_DIST_PX:
            c.create_line(
                tx, ty, lx, ly,
                fill=tr.line_color, width=1.4, dash=(3, 2), tags="dynamic",
            )

        c.create_rectangle(
            bx0, by0, bx1, by1,
            fill=COLOR_MAP_BG, outline=tr.line_color, width=2.5,
            tags=("dynamic", "train_callout"),
        )
        c.create_text(
            bx0 + 9.0, by0 + 7.0, text=card_txt, anchor=tk.NW,
            fill=COLOR_TEXT_PRIMARY, font=(UI_FONT_FAMILY, 8, "bold"),
            tags=("dynamic", "train_callout_text"),
        )

    @staticmethod
    def _polyline_midpoint_and_normal(
        pts: List[Tuple[float, float]],
    ) -> Optional[Tuple[float, float, float, float]]:
        """Return ``(mx, my, nx, ny)`` at the arc-length midpoint of ``pts``."""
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
                # Consistent outward perpendicular normal (prefers pointing up/right)
                nx, ny = -uy, ux
                if ny > 0.25 or (abs(ny) <= 0.25 and nx < 0.0):
                    nx, ny = -nx, -ny
                return mx, my, nx, ny
            acc += slen
        return None

    def _draw_bunching_highlights(
        self,
        c: tk.Canvas,
        bunched_edges: List[Tuple[str, int, int]],
        route_polys: Dict[str, List[List[Tuple[float, float]]]],
        line_width: int,
    ) -> None:
        """Highlight bunched edges in neon yellow with an outward pointing arrow."""
        hl_tags = ("dynamic", "bunching_highlight")
        for ref in bunched_edges:
            code, seg_idx, edge_idx = ref
            cached = self._bunched_edge_geom_cache.get(ref)
            if cached is None:
                pts = get_real_edge_display_points(code, seg_idx, edge_idx, route_polys)
                if len(pts) < 2:
                    continue
                flat = [coord for px, py in pts for coord in (round(px), round(py))]
                mid = self._polyline_midpoint_and_normal(pts)
                cached = (flat, mid)
                self._bunched_edge_geom_cache[ref] = cached
            else:
                flat, mid = cached

            # Crisp dark rim keeps neon yellow legible on the white map background.
            c.create_line(
                flat, fill=COLOR_TEXT_PRIMARY, width=line_width + BUNCHING_RIM_EXTRA_WIDTH_PX,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=hl_tags,
            )
            c.create_line(
                flat, fill=COLOR_BUNCHING, width=line_width + BUNCHING_FILL_EXTRA_WIDTH_PX,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=hl_tags,
            )
            c.create_line(
                flat, fill=COLOR_MAP_BG, width=line_width + BUNCHING_HALO_EXTRA_WIDTH_PX,
                capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=hl_tags,
            )
            self._draw_route_stroke(c, flat, code, line_width, hl_tags)

            if mid is not None:
                mx, my, nx, ny = mid
                tip_dist = line_width * 0.5 + BUNCHING_ARROW_TIP_OFFSET_PX
                tail_dist = tip_dist + BUNCHING_ARROW_LENGTH_PX
                tx_a, ty_a = mx + nx * tip_dist, my + ny * tip_dist
                sx_a, sy_a = mx + nx * tail_dist, my + ny * tail_dist
                # Dark outline backing + bright neon-yellow pointer arrow
                c.create_line(
                    sx_a, sy_a, tx_a, ty_a,
                    fill=COLOR_TEXT_PRIMARY, width=BUNCHING_ARROW_OUTLINE_WIDTH_PX,
                    arrow=tk.LAST, arrowshape=(10, 12, 5.5),
                    capstyle=tk.ROUND, tags=("dynamic", "bunching_arrow_outline"),
                )
                c.create_line(
                    sx_a, sy_a, tx_a, ty_a,
                    fill=COLOR_BUNCHING, width=BUNCHING_ARROW_FILL_WIDTH_PX,
                    arrow=tk.LAST, arrowshape=(9, 11, 4.2),
                    capstyle=tk.ROUND, tags=("dynamic", "bunching_arrow"),
                )

        # Keep station nodes/pills (and station labels) strictly above bunched track lines.
        if c.find_withtag("station_node"):
            c.tag_lower("bunching_highlight", "station_node")

    def _draw_dynamic_train_layer(
        self,
        w: int,
        h: int,
        proj: Callable[[float, float], Tuple[float, float]],
    ) -> None:
        c = self.canvas
        route_polys = self._last_screen_polylines
        station_line_pos = self._last_station_line_pos
        line_width = self._last_line_width
        self._train_hit_targets = []

        selected_train = self._find_train_by_key(self.selected_train_key)
        if selected_train is not None:
            self._draw_selected_station_highlights(c, selected_train, station_line_pos, line_width, proj)

        now = datetime.now()
        train_r = compute_train_radius(line_width)
        callout_target: Optional[Tuple[TrainPosition, float, float, float]] = None

        positioned: List[Tuple[TrainPosition, str, float, float, float, float, bool, bool, bool]] = []
        overlap_inputs: List[Tuple[str, float, float, float]] = []
        for tr in self.trains:
            if not self.visible_lines[tr.route_code].get():
                continue
            key = train_key(tr)
            is_holding = False
            if self.smooth_mode:
                sm = self._smooth_results.get(key)
                if sm is not None:
                    seg_match = sm.cached_match
                    is_holding = sm.holding_station_id is not None
                else:
                    seg_match = self._get_cached_seg_match(tr)
            else:
                seg_match = self._get_cached_seg_match(tr)

            tx, ty, lane_heading = project_train_to_screen_lane(
                raw_lat=tr.lat, raw_lon=tr.lon, route_code=tr.route_code,
                heading_deg=tr.heading, route_screen_polylines=route_polys,
                geo_to_screen=proj, cached_match=seg_match,
            )
            if tx < -40 or tx > w + 40 or ty < -40 or ty > h + 40:
                continue
            is_sel = key == self.selected_train_key
            is_hov = key == self.hovered_train_key
            r = train_r + (TRAIN_HIGHLIGHT_RADIUS_BONUS_PX if (is_sel or is_hov) else 0.0)
            positioned.append((tr, key, tx, ty, lane_heading, r, is_sel, is_hov, is_holding))
            overlap_inputs.append((tr.route_code, tx, ty, r))

        if self.show_bunching and self._active_bunched_edges:
            visible_bunched = [
                ref
                for ref in self._active_bunched_edges.values()
                if self.visible_lines[ref[0]].get()
            ]
            if visible_bunched:
                self._draw_bunching_highlights(c, visible_bunched, route_polys, line_width)

        overlapping_idxs = find_overlapping_same_line_indices(overlap_inputs)

        for idx, (tr, key, tx, ty, lane_heading, r, is_sel, is_hov, is_holding) in enumerate(positioned):
            self._draw_train_marker(
                tr, key, tx, ty, lane_heading, r, is_sel, is_hov,
                idx in overlapping_idxs, now, is_holding=is_holding,
            )
            if is_sel or is_hov:
                callout_target = (tr, tx, ty, lane_heading)

        dynamic_label_boxes = self._draw_off_mode_station_pins(c, w, station_line_pos, line_width)

        if callout_target is not None:
            self._draw_train_callout(
                c, w, h, callout_target, positioned, overlapping_idxs,
                dynamic_label_boxes, line_width, now,
            )


def enable_high_dpi() -> None:
    """Enable native Windows DPI awareness so Tk renders crisp sharp pixels."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main() -> None:
    enable_high_dpi()
    parser = argparse.ArgumentParser(description="Chicago CTA 'L' Active Train Map")
    parser.add_argument(
        "--simulate", action="store_true",
        help="Start immediately in Simulation Mode without needing credentials.py",
    )
    parser.add_argument(
        "--poll-seconds", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS,
        help="Polling interval in seconds (hard-capped at <= 30 tx/min).",
    )
    args = parser.parse_args()

    app = CTAMapApp(
        start_simulated=args.simulate,
        poll_interval_seconds=args.poll_seconds,
    )
    app.mainloop()


if __name__ == "__main__":
    main()
