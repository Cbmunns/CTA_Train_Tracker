"""Interactive desktop map viewer coordinator for active Chicago CTA 'L' trains.

Coordinates:
- ``cta_renderer.py``  (MapViewport & two-layer Tkinter MapCanvasRenderer)
- ``cta_bunching.py``  (MovementTracker, BunchingTracker, train classification/sorting)
- ``cta_sidebar.py``   (ActiveTrainsSidebar & BunchingLogWindow)
- ``cta_motion.py``    (SmoothMotionController ~60 fps ETA kinematics)
- ``cta_api.py`` / ``cta_rate_limiter.py`` (strictly rate-limited CTA API client)
- ``cta_time.py`` / ``cta_logging.py`` (America/Chicago timestamps & redacted logging)

Usage:
    python cta_map_app.py              # Live mode (prompts cleanly if credentials.py missing)
    python cta_map_app.py --simulate   # Simulation mode with realistic moving trains
"""

from __future__ import annotations

import argparse
import ctypes
from datetime import datetime
import math
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Dict, List, Optional, Set, Tuple

from config import cta_config as cfg
from config import cta_internals_config as icfg
from backend.cta_api import (
    CTAAPIError,
    CTATrainClient,
    CredentialsError,
    DEFAULT_CREDENTIALS_PATH,
    DEFAULT_POLL_INTERVAL_SECONDS,
    FetchResult,
    MIN_SAFE_POLL_INTERVAL_SECONDS,
    RateLimitExceededError,
    TrainPosition,
    train_key,
)
from engine.cta_bunching import (
    BunchingTracker,
    DirectedEdge,
    MovementTracker,
    age_color,
    classify_train_tag,
    find_bunched_edge_details,
    find_bunched_edges,
    format_edge_label,
    format_train_label,
    format_train_pair_label,
    is_train_due,
    order_edge_trains_fwd_to_rear,
)
from engine.cta_data import (
    ALL_ROUTE_CODES,
    CTA_LINES,
    LINE_TRACKS,
    MOVEMENT_EPS_DEG,
    STATION_BY_ID,
    get_display_latlon,
    get_real_edge_bearing,
    infer_track_direction_sign,
    match_train_to_real_segment,
)
from backend.cta_logging import configure_logging, get_logger
from engine.cta_motion import SmoothMotionController, SmoothMotionResult
from backend.cta_rate_limiter import MAX_TX_PER_DAY, MAX_TX_PER_MINUTE, RateLimiter
from frontend.cta_renderer import (
    MapCanvasRenderer,
    MapViewport,
    compute_train_radius,
    find_overlapping_same_line_indices,
    format_center_age_counter,
    right_half_circle_arc_start,
    right_side_unit_vector,
)
from frontend.cta_sidebar import ActiveTrainsSidebar, BunchingLogWindow
from backend.cta_simulator import CTATrainSimulator
from backend.cta_time import chicago_now
from frontend.cta_widgets import (
    COLOR_AGING,
    COLOR_BUNCHING,
    COLOR_DELAYED,
    COLOR_FRESH,
    COLOR_HOLDING,
    COLOR_STALE,
    build_map_key_bar,
)

_log = get_logger("app")

# Backwards-compatible module-level re-exports
TRAIN_COUNTER_MIN_ZOOM = cfg.TRAIN_COUNTER_MIN_ZOOM
TRAIN_SIZE_SCALE = cfg.TRAIN_SIZE_SCALE
HALF_CIRCLE_SIZE_SCALE = cfg.HALF_CIRCLE_SIZE_SCALE
ARROW_SIZE_SCALE = cfg.ARROW_SIZE_SCALE
_TRACK_DRAW_ORDER = icfg.TRACK_DRAW_ORDER
_CHICAGO_COS_LAT = icfg.CHICAGO_COS_LAT

# Safe UI poll-interval slider bounds derived directly from cta_api hard minimums (2..10s, 1s step).
POLL_SLIDER_MIN_SECONDS: int = int(math.ceil(MIN_SAFE_POLL_INTERVAL_SECONDS))
POLL_SLIDER_MAX_SECONDS: int = int(DEFAULT_POLL_INTERVAL_SECONDS)


class CTAMapApp(tk.Tk):
    """Main Tkinter window coordinating polling, analytics, rendering, and sidebar UI."""

    def __init__(
        self,
        start_simulated: bool = False,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        super().__init__()
        self.title(cfg.APP_TITLE)
        self._apply_initial_geometry()
        self.minsize(icfg.WINDOW_MIN_WIDTH, icfg.WINDOW_MIN_HEIGHT)
        self.configure(bg=cfg.COLOR_UI_BG)

        self.poll_interval = max(MIN_SAFE_POLL_INTERVAL_SECONDS, float(poll_interval_seconds))
        self.rate_limiter = RateLimiter(
            max_per_minute=MAX_TX_PER_MINUTE,
            max_per_day=MAX_TX_PER_DAY,
        )
        self.api_client = CTATrainClient(rate_limiter=self.rate_limiter)
        self.simulator = CTATrainSimulator()
        self._sim_lock = threading.Lock()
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

        # Polling & concurrency state (mode_generation guards against stale in-flight polls)
        self.simulation_mode = bool(start_simulated)
        self.polling_active = True
        self.next_poll_at = time.monotonic() + icfg.INITIAL_POLL_DELAY_SEC
        self._last_poll_started_mono: Optional[float] = None
        self._rate_limit_until_mono: float = 0.0
        init_slider_sec = max(
            POLL_SLIDER_MIN_SECONDS,
            min(POLL_SLIDER_MAX_SECONDS, int(round(self.poll_interval))),
        )
        self.poll_interval_var = tk.IntVar(value=init_slider_sec)
        self._last_slider_sec: int = init_slider_sec
        self._mode_generation: int = 0
        self._in_flight_generation: Optional[int] = None
        self._live_fetch_lock = threading.Lock()
        self._sim_fetch_lock = threading.Lock()
        self._result_queue: "queue.Queue[Tuple[int, str, object]]" = queue.Queue()
        self._closing: bool = False

        # Domain trackers & train state
        self.trains: List[TrainPosition] = []
        self._train_seg_cache: Dict[Tuple[str, float, float, float, str, str], Tuple[int, int, float, float]] = {}
        self.movement_tracker = MovementTracker()
        self.bunching_tracker = BunchingTracker()
        self.last_response_ts: Optional[datetime] = None
        self.status_message: str = "Initializing..."
        self.status_is_error: bool = False

        # Viewport, drag & filter/selection state
        self.viewport = MapViewport()
        self._drag_state: Optional[Tuple[int, int, float, float, int, int]] = None
        self.visible_lines: Dict[str, tk.BooleanVar] = {
            code: tk.BooleanVar(value=True) for code in ALL_ROUTE_CODES
        }
        self.station_label_mode = tk.StringVar(value="Auto")
        self.search_var = tk.StringVar(value="")
        self.selected_train_key: Optional[str] = None
        self.hovered_train_key: Optional[str] = None
        self.selected_station_id: Optional[str] = None
        self.hovered_station_id: Optional[str] = None
        self.pinned_station_ids: Set[str] = set()
        self._user_adjusted_sash: bool = False
        self._sash_drag_start_x: Optional[int] = None

        # Smooth Mode ETA-guided motion state (zero impact on API rate limiting)
        self.smooth_mode: bool = False
        self.show_bunching: bool = True
        self._motion_ctrl = SmoothMotionController()
        self._smooth_results: Dict[str, SmoothMotionResult] = {}
        self._last_anim_mono: float = time.monotonic()
        self._last_ui_refresh_mono: float = 0.0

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
        self.renderer = MapCanvasRenderer(self.canvas, self.viewport)
        self.bunching_log_window = BunchingLogWindow(
            master=self,
            tracker=self.bunching_tracker,
            on_edge_click=self._focus_bunched_edge,
            on_pair_click=self._focus_train_pair,
            on_reset_counts=self._reset_bunching_counts,
        )
        self._bind_events()
        self._fit_after_id = self.after(icfg.INITIAL_FIT_DELAY_MS, self._fit_map_to_network)
        self._tick_after_id = self.after(icfg.INITIAL_TICK_DELAY_MS, self._tick_loop)
        _log.info(
            "Started CTA Active Train Map (mode=%s, poll=%.1fs)",
            "simulation" if self.simulation_mode else "live",
            self.poll_interval,
        )

    # ------------------------------------------------------------------
    # Compatibility Properties (delegate cleanly to extracted components)
    # ------------------------------------------------------------------
    @property
    def _fetch_in_flight(self) -> bool:
        return self._in_flight_generation == self._mode_generation

    @_fetch_in_flight.setter
    def _fetch_in_flight(self, value: bool) -> None:
        self._in_flight_generation = self._mode_generation if value else None

    @property
    def center_lat(self) -> float:
        return self.viewport.center_lat

    @center_lat.setter
    def center_lat(self, value: float) -> None:
        self.viewport.center_lat = value

    @property
    def center_lon(self) -> float:
        return self.viewport.center_lon

    @center_lon.setter
    def center_lon(self, value: float) -> None:
        self.viewport.center_lon = value

    @property
    def zoom(self) -> float:
        return self.viewport.zoom

    @zoom.setter
    def zoom(self, value: float) -> None:
        self.viewport.zoom = value

    @property
    def _static_layer_key(self) -> Optional[Tuple[object, ...]]:
        return self.renderer.static_layer_key

    @property
    def _last_line_width(self) -> int:
        return self.renderer.last_line_width

    @property
    def _last_screen_polylines(self):
        return self.renderer.last_screen_polylines

    @property
    def _static_visual_boxes(self):
        return self.renderer.static_visual_boxes

    @property
    def _static_track_segs_by_route(self):
        return self.renderer.static_track_segs_by_route

    @property
    def _train_movement(self) -> Dict[str, Tuple[float, float, datetime]]:
        return self.movement_tracker.records

    @_train_movement.setter
    def _train_movement(self, value: Dict[str, Tuple[float, float, datetime]]) -> None:
        self.movement_tracker.records = value

    @property
    def _active_bunched_edges(self):
        return self.bunching_tracker.active_edges

    @property
    def _edge_bunching_counts(self):
        return self.bunching_tracker.edge_counts

    @property
    def _train_pair_bunching_counts(self):
        return self.bunching_tracker.train_pair_counts

    @property
    def _pair_last_edge(self):
        return self.bunching_tracker.pair_last_edge

    @property
    def sidebar_visible(self) -> bool:
        return self.sidebar_panel.visible

    @sidebar_visible.setter
    def sidebar_visible(self, value: bool) -> None:
        self.sidebar_panel.visible = value

    @property
    def _sort_column(self) -> str:
        return self.sidebar_panel.sort_column

    @_sort_column.setter
    def _sort_column(self, value: str) -> None:
        self.sidebar_panel.sort_column = value

    @property
    def _sort_reverse(self) -> bool:
        return self.sidebar_panel.sort_reverse

    @_sort_reverse.setter
    def _sort_reverse(self, value: bool) -> None:
        self.sidebar_panel.sort_reverse = value

    @property
    def train_tree(self) -> ttk.Treeview:
        return self.sidebar_panel.train_tree

    @property
    def detail_text(self) -> tk.Label:
        return self.sidebar_panel.detail_text

    @property
    def _bunching_edge_tree(self) -> Optional[ttk.Treeview]:
        return self.bunching_log_window.edge_tree

    @property
    def _bunching_train_tree(self) -> Optional[ttk.Treeview]:
        return self.bunching_log_window.train_tree

    # Static helper pass-throughs for backwards compatibility
    _is_train_due = staticmethod(is_train_due)
    _age_color = staticmethod(age_color)
    _classify_train_tag = staticmethod(classify_train_tag)
    _format_edge_label = staticmethod(format_edge_label)
    _format_train_label = staticmethod(format_train_label)
    _format_train_pair_label = staticmethod(format_train_pair_label)
    _order_edge_trains_fwd_to_rear = staticmethod(order_edge_trains_fwd_to_rear)

    def destroy(self) -> None:
        self._closing = True
        if hasattr(self, "bunching_log_window"):
            self.bunching_log_window.destroy()
        for attr in ("_fit_after_id", "_tick_after_id"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        super().destroy()

    def _simulation_transport(self, _url: str, _timeout: float) -> str:
        step_sec = self.poll_interval
        now = chicago_now()
        with self._sim_lock:
            self.simulator.advance(elapsed_seconds=step_sec, now=now)
            return self.simulator.build_ctatt_json(now=now)

    def _train_key(self, tr: TrainPosition) -> str:
        return train_key(tr)

    def _find_train_by_key(self, key: Optional[str]) -> Optional[TrainPosition]:
        if not key:
            return None
        for tr in self.trains:
            if train_key(tr) == key:
                return tr
        return None

    def _visible_routes_tuple(self) -> Tuple[str, ...]:
        return tuple(code for code in ALL_ROUTE_CODES if self.visible_lines[code].get())

    def _get_cached_seg_match(self, tr: TrainPosition) -> Tuple[int, int, float, float]:
        obs_hdg = self.movement_tracker.observed_heading(train_key(tr))
        obs_key = None if obs_hdg is None else round(obs_hdg, 1)
        cache_k = (tr.route_code, tr.lat, tr.lon, tr.heading, tr.tr_dr, tr.next_station_id, obs_key)
        seg_match = self._train_seg_cache.get(cache_k)
        if seg_match is None:
            seg_idx, edge_idx, t, aligned_hdg = match_train_to_real_segment(
                tr.lat, tr.lon, tr.route_code, tr.heading
            )
            dir_sign = infer_track_direction_sign(
                tr.route_code, seg_idx, edge_idx, aligned_hdg,
                tr_dr=tr.tr_dr, next_station_id=tr.next_station_id,
                observed_heading_deg=obs_hdg,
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
        style.configure("TFrame", background=cfg.COLOR_UI_BG)
        style.configure("TLabel", background=cfg.COLOR_UI_BG, foreground=cfg.COLOR_TEXT_PRIMARY)

        header = tk.Frame(self, bg=cfg.COLOR_HEADER_BG, height=52)
        header.pack(side=tk.TOP, fill=tk.X)
        header.pack_propagate(False)

        tk.Label(
            header,
            text="CHICAGO CTA 'L' ACTIVE TRAINS",
            bg=cfg.COLOR_HEADER_BG,
            fg=cfg.COLOR_HEADER_FG,
            font=(cfg.UI_FONT_FAMILY, 13, "bold"),
            padx=14,
        ).pack(side=tk.LEFT)

        self.mode_badge = tk.Label(header, text="", font=(cfg.UI_FONT_FAMILY, 9, "bold"), padx=10, pady=3)
        self.mode_badge.pack(side=tk.LEFT, padx=(4, 12))

        self.telemetry_lbl = tk.Label(
            header, text="", bg=cfg.COLOR_HEADER_BG, fg=cfg.COLOR_TELEMETRY_FG,
            font=(cfg.TELEMETRY_FONT_FAMILY, 10), padx=12,
        )
        self.telemetry_lbl.pack(side=tk.RIGHT)

        toolbar = tk.Frame(self, bg=cfg.COLOR_MAP_BG, highlightbackground=cfg.COLOR_BORDER, highlightthickness=1)
        toolbar.pack(side=tk.TOP, fill=tk.X)

        self.mode_btn = tk.Button(
            toolbar, text="Switch Mode", command=self._toggle_mode,
            bg=cfg.COLOR_BTN_PRIMARY_BG, fg=cfg.COLOR_HEADER_FG,
            activebackground=cfg.COLOR_BTN_PRIMARY_ACTIVE_BG, activeforeground=cfg.COLOR_HEADER_FG,
            relief=tk.FLAT, padx=10, pady=4, font=(cfg.UI_FONT_FAMILY, 9, "bold"), cursor="hand2",
        )
        self.mode_btn.pack(side=tk.LEFT, padx=(10, 6), pady=6)

        self.refresh_btn = tk.Button(
            toolbar, text="Refresh Now", command=self._manual_refresh,
            bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=9, pady=3,
            font=(cfg.UI_FONT_FAMILY, 9), cursor="hand2",
        )
        self.refresh_btn.pack(side=tk.LEFT, padx=3, pady=6)

        self.pause_btn = tk.Button(
            toolbar, text="Pause", command=self._toggle_polling,
            bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=9, pady=3,
            font=(cfg.UI_FONT_FAMILY, 9), cursor="hand2",
        )
        self.pause_btn.pack(side=tk.LEFT, padx=3, pady=6)

        self.smooth_btn = tk.Button(
            toolbar, text="Smooth: Off", command=self._toggle_smooth_mode,
            bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=9, pady=3,
            font=(cfg.UI_FONT_FAMILY, 9, "bold"), cursor="hand2",
        )
        self.smooth_btn.pack(side=tk.LEFT, padx=3, pady=6)

        self.bunching_btn = tk.Button(
            toolbar, text="Bunching: On", command=self._toggle_bunching,
            bg=cfg.COLOR_BUNCHING, fg=cfg.COLOR_TEXT_PRIMARY,
            activebackground=cfg.COLOR_BUNCHING_ACTIVE_BG, activeforeground=cfg.COLOR_TEXT_PRIMARY,
            relief=tk.GROOVE, padx=9, pady=3, font=(cfg.UI_FONT_FAMILY, 9, "bold"), cursor="hand2",
        )
        self.bunching_btn.pack(side=tk.LEFT, padx=3, pady=6)

        self.bunching_log_btn = tk.Button(
            toolbar, text="Bunching Log (0)", command=self._open_bunching_log,
            bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=8, pady=3,
            font=(cfg.UI_FONT_FAMILY, 9), cursor="hand2",
        )
        self.bunching_log_btn.pack(side=tk.LEFT, padx=3, pady=6)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8, pady=6)

        for label, cmd in (
            ("Zoom +", lambda: self._zoom_by(icfg.ZOOM_BUTTON_IN_FACTOR)),
            ("Zoom -", lambda: self._zoom_by(icfg.ZOOM_BUTTON_OUT_FACTOR)),
            ("Loop", self._focus_loop),
            ("Reset View", self._fit_map_to_network),
        ):
            tk.Button(toolbar, text=label, command=cmd, relief=tk.GROOVE, bg=cfg.COLOR_MAP_BG, padx=7, pady=2).pack(side=tk.LEFT, padx=2)

        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8, pady=6)

        tk.Label(toolbar, text="Stations:", bg=cfg.COLOR_MAP_BG, fg=cfg.COLOR_TEXT_SUBTLE, font=(cfg.UI_FONT_FAMILY, 9)).pack(side=tk.LEFT, padx=(2, 2))
        sta_menu = ttk.Combobox(toolbar, textvariable=self.station_label_mode, values=("Auto", "All", "Off"), width=5, state="readonly")
        sta_menu.pack(side=tk.LEFT, padx=(0, 4))
        sta_menu.bind("<<ComboboxSelected>>", self._on_station_mode_changed)

        self.clear_pins_btn = tk.Button(
            toolbar, text="Clear Pins", command=self._clear_pinned_stations,
            bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=7, pady=2,
            font=(cfg.UI_FONT_FAMILY, 8), state=tk.DISABLED, cursor="hand2",
        )
        self.clear_pins_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.hint_lbl = tk.Label(
            toolbar, text="Hover/click train or click station",
            bg=cfg.COLOR_MAP_BG, fg=cfg.COLOR_TEXT_MUTED, font=(cfg.UI_FONT_FAMILY, 8, "italic"),
        )
        self.hint_lbl.pack(side=tk.LEFT, padx=(2, 8))

        filter_bar = tk.Frame(self, bg=cfg.COLOR_UI_BG, highlightbackground=cfg.COLOR_BORDER, highlightthickness=1)
        filter_bar.pack(side=tk.TOP, fill=tk.X)
        tk.Label(filter_bar, text="Lines:", bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_SECONDARY, font=(cfg.UI_FONT_FAMILY, 9, "bold"), padx=10).pack(side=tk.LEFT)
        for code in ALL_ROUTE_CODES:
            line = CTA_LINES[code]
            tk.Frame(filter_bar, bg=line.color, width=10, height=10).pack(side=tk.LEFT, padx=(8, 2), pady=5)
            tk.Checkbutton(
                filter_bar, text=line.name.replace(" Line", ""), variable=self.visible_lines[code],
                command=self._on_filter_changed, bg=cfg.COLOR_UI_BG, activebackground=cfg.COLOR_UI_BG,
                fg=cfg.COLOR_TEXT_PRIMARY, font=(cfg.UI_FONT_FAMILY, 9), cursor="hand2",
            ).pack(side=tk.LEFT, padx=(0, 2))

        tk.Button(filter_bar, text="All", command=lambda: self._set_all_lines(True), bg=cfg.COLOR_MAP_BG, relief=tk.GROOVE, font=(cfg.UI_FONT_FAMILY, 8), padx=6).pack(side=tk.LEFT, padx=(10, 2))
        tk.Button(filter_bar, text="None", command=lambda: self._set_all_lines(False), bg=cfg.COLOR_MAP_BG, relief=tk.GROOVE, font=(cfg.UI_FONT_FAMILY, 8), padx=6).pack(side=tk.LEFT, padx=2)

        poll_ctrl = tk.Frame(filter_bar, bg=cfg.COLOR_UI_BG)
        poll_ctrl.pack(side=tk.RIGHT, padx=(8, 10))
        tk.Label(
            poll_ctrl, text="Poll:", bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_SECONDARY,
            font=(cfg.UI_FONT_FAMILY, 9, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 4))
        self.poll_slider = tk.Scale(
            poll_ctrl,
            from_=POLL_SLIDER_MIN_SECONDS,
            to=POLL_SLIDER_MAX_SECONDS,
            resolution=1,
            orient=tk.HORIZONTAL,
            variable=self.poll_interval_var,
            command=self._on_poll_slider_changed,
            showvalue=False,
            length=105,
            sliderlength=14,
            highlightthickness=0,
            bd=0,
            bg=cfg.COLOR_UI_BG,
            troughcolor=cfg.COLOR_BORDER,
            activebackground=cfg.COLOR_BTN_PRIMARY_BG,
            cursor="hand2",
        )
        self.poll_slider.pack(side=tk.LEFT, padx=(0, 4))
        self.poll_value_lbl = tk.Label(
            poll_ctrl,
            text=f"{int(round(self.poll_interval))}s",
            bg=cfg.COLOR_UI_BG,
            fg=cfg.COLOR_TEXT_PRIMARY,
            font=(cfg.TELEMETRY_FONT_FAMILY, 9, "bold"),
            width=3,
            anchor=tk.E,
        )
        self.poll_value_lbl.pack(side=tk.LEFT)

        body = tk.Frame(self, bg=cfg.COLOR_UI_BG)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.paned = tk.PanedWindow(body, orient=tk.HORIZONTAL, bg=cfg.COLOR_SASH, sashwidth=4, sashrelief=tk.FLAT)
        self.paned.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.map_container = tk.Frame(self.paned, bg=cfg.COLOR_MAP_BG)
        self.canvas = tk.Canvas(
            self.map_container, bg=cfg.COLOR_MAP_BG,
            width=icfg.CANVAS_DEFAULT_WIDTH, height=icfg.CANVAS_DEFAULT_HEIGHT,
            highlightthickness=0, cursor="fleur",
        )
        self.canvas.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.map_key_bar = build_map_key_bar(self.map_container)
        self.paned.add(self.map_container, minsize=icfg.CANVAS_MIN_WIDTH, stretch="always")

        self.sidebar_tab_btn = tk.Button(
            body, text="\u25B6\nT\nr\na\ni\nn\ns", command=self._toggle_sidebar,
            bg=cfg.COLOR_BORDER, fg=cfg.COLOR_TEXT_PRIMARY,
            activebackground=cfg.COLOR_SASH, activeforeground=cfg.COLOR_TEXT_PRIMARY,
            relief=tk.FLAT, bd=0, width=3, padx=1, pady=8, font=(cfg.UI_FONT_FAMILY, 8, "bold"), cursor="hand2",
        )
        self.sidebar_tab_btn.pack(side=tk.RIGHT, fill=tk.Y)

        self.sidebar_panel = ActiveTrainsSidebar(
            parent=self.paned,
            search_var=self.search_var,
            on_search_changed=self._refresh_sidebar,
            on_sort_changed=self._refresh_sidebar,
            on_select_train=self._on_sidebar_train_selected,
            on_columns_resized=self._auto_fit_sidebar_pane,
        )
        self.sidebar = self.sidebar_panel.frame
        self.paned.add(self.sidebar, minsize=icfg.SIDEBAR_MIN_WIDTH, width=cfg.SIDEBAR_DEFAULT_WIDTH)
        self.paned.bind("<ButtonPress-1>", self._on_paned_press, add="+")
        self.paned.bind("<ButtonRelease-1>", self._on_paned_release, add="+")

        status_bar = tk.Frame(self, bg=cfg.COLOR_BORDER, height=26)
        status_bar.pack(side=tk.BOTTOM, fill=tk.X)
        status_bar.pack_propagate(False)
        self.status_lbl = tk.Label(
            status_bar, text=self.status_message, bg=cfg.COLOR_BORDER, fg=cfg.COLOR_TEXT_LABEL,
            font=(cfg.UI_FONT_FAMILY, 9), anchor=tk.W, padx=10,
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
        self.canvas.bind("<Button-4>", lambda e: self._on_mouse_wheel_linux(e, icfg.ZOOM_WHEEL_LINUX_FACTOR))
        self.canvas.bind("<Button-5>", lambda e: self._on_mouse_wheel_linux(e, 1.0 / icfg.ZOOM_WHEEL_LINUX_FACTOR))
        self.bind("<Escape>", self._on_escape_key)
        self.bind("<ButtonPress-1>", self._on_window_click, add="+")

    def _apply_initial_geometry(self) -> None:
        """Size window cleanly to fit both full map and full sidebar within screen bounds."""
        try:
            w_str, h_str = cfg.WINDOW_DEFAULT_GEOMETRY.lower().split("x", 1)
            req_w, req_h = int(w_str), int(h_str)
        except (ValueError, AttributeError):
            req_w, req_h = 1440, 880
        scr_w = max(icfg.WINDOW_MIN_WIDTH, int(self.winfo_screenwidth()))
        scr_h = max(icfg.WINDOW_MIN_HEIGHT, int(self.winfo_screenheight()))
        init_w = max(icfg.WINDOW_MIN_WIDTH, min(req_w, scr_w - 40))
        init_h = max(icfg.WINDOW_MIN_HEIGHT, min(req_h, scr_h - 80))
        self.geometry(f"{init_w}x{init_h}")

    def _on_paned_press(self, event: tk.Event) -> None:
        if len(self.paned.panes()) < 2:
            self._sash_drag_start_x = None
            return
        try:
            ident = self.paned.identify(event.x, event.y)
            if ident and "sash" in str(ident):
                self._sash_drag_start_x = int(self.paned.sash_coord(0)[0])
            else:
                self._sash_drag_start_x = None
        except tk.TclError:
            self._sash_drag_start_x = None

    def _on_paned_release(self, _event: tk.Event) -> None:
        if self._sash_drag_start_x is None or len(self.paned.panes()) < 2:
            return
        try:
            cur_x = int(self.paned.sash_coord(0)[0])
            if abs(cur_x - self._sash_drag_start_x) > 1:
                self._user_adjusted_sash = True
        except tk.TclError:
            pass
        self._sash_drag_start_x = None

    def _auto_fit_sidebar_pane(self) -> None:
        """Size the PanedWindow sash so all sidebar columns and full map fit side-by-side."""
        if (
            self._closing
            or self._user_adjusted_sash
            or not hasattr(self, "sidebar_panel")
            or not self.sidebar_panel.visible
            or not self.sidebar_panel.auto_size_columns
            or len(self.paned.panes()) < 2
        ):
            return
        paned_w = int(self.paned.winfo_width())
        if paned_w < icfg.CANVAS_MIN_WIDTH + icfg.SIDEBAR_MIN_WIDTH:
            return
        needed_sb_w = self.sidebar_panel.required_width()
        max_sb_w = max(icfg.SIDEBAR_MIN_WIDTH, paned_w - icfg.CANVAS_MIN_WIDTH)
        target_sb_w = max(icfg.SIDEBAR_MIN_WIDTH, min(needed_sb_w, max_sb_w))
        target_sash_x = max(icfg.CANVAS_MIN_WIDTH, paned_w - target_sb_w)
        try:
            cur_sash_x = int(self.paned.sash_coord(0)[0])
            if abs(cur_sash_x - target_sash_x) > 2:
                self.paned.sash_place(0, target_sash_x, 0)
        except tk.TclError:
            pass

    def _on_escape_key(self, _event: Optional[tk.Event] = None) -> None:
        if self.selected_station_id is not None or self.selected_train_key is not None:
            self.selected_station_id = None
            self.selected_train_key = None
            self._redraw_map()
            self._update_detail_card()

    def _on_window_click(self, event: tk.Event) -> None:
        if self.selected_station_id is not None and event.widget is not self.canvas:
            self.selected_station_id = None
            self._redraw_map()

    # ------------------------------------------------------------------
    # Controls, Mode Switching & Bunching Navigation
    # ------------------------------------------------------------------
    def _toggle_sidebar(self) -> None:
        if self.sidebar_panel.visible:
            self.paned.forget(self.sidebar)
            self.sidebar_panel.visible = False
            self.sidebar_tab_btn.configure(text="\u25C0\nT\nr\na\ni\nn\ns")
        else:
            self.paned.add(self.sidebar, minsize=icfg.SIDEBAR_MIN_WIDTH, width=cfg.SIDEBAR_DEFAULT_WIDTH)
            self.sidebar_panel.visible = True
            self.sidebar_tab_btn.configure(text="\u25B6\nT\nr\na\ni\nn\ns")
            now = chicago_now()
            self._refresh_sidebar(now=now)
            self._update_detail_card(now=now)
            self._auto_fit_sidebar_pane()
        self._redraw_map()

    def _update_mode_badge(self) -> None:
        if self.simulation_mode:
            self.mode_badge.configure(text="SIMULATION MODE", bg=cfg.COLOR_MODE_SIM_BADGE_BG, fg=cfg.COLOR_TEXT_PRIMARY)
            self.mode_btn.configure(text="Switch to Live API", bg=cfg.COLOR_MODE_SIM_BTN_BG)
        else:
            self.mode_badge.configure(text="LIVE CTA API", bg=cfg.COLOR_MODE_LIVE_BADGE_BG, fg=cfg.COLOR_HEADER_FG)
            self.mode_btn.configure(text="Switch to Simulation", bg=cfg.COLOR_MODE_LIVE_BTN_BG)

    def _toggle_mode(self) -> None:
        self.simulation_mode = not self.simulation_mode
        # Increment generation so any in-flight poll from the prior mode is discarded safely.
        self._mode_generation += 1
        self._in_flight_generation = None
        self.selected_train_key = None
        self.hovered_train_key = None
        self.selected_station_id = None
        self.trains = []
        self.last_response_ts = None
        self._train_seg_cache.clear()
        self.movement_tracker.clear()
        self.bunching_tracker.reset_all()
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
        _log.info("Switched mode to %s (generation=%d)", "simulation" if self.simulation_mode else "live", self._mode_generation)
        self.next_poll_at = time.monotonic()
        self._last_poll_started_mono = None
        self._rate_limit_until_mono = 0.0
        self._redraw_map()
        self._refresh_sidebar()

    def _on_poll_slider_changed(self, raw_value: str) -> None:
        try:
            sec = int(round(float(raw_value)))
        except (TypeError, ValueError):
            return
        if sec == self._last_slider_sec:
            return
        self.set_poll_interval(sec)

    def set_poll_interval(self, seconds: int) -> float:
        """Clamp UI poll interval to [2, 10]s (1s steps) and update next_poll_at safely."""
        clamped = max(
            POLL_SLIDER_MIN_SECONDS,
            min(POLL_SLIDER_MAX_SECONDS, int(round(seconds))),
        )
        new_interval = max(MIN_SAFE_POLL_INTERVAL_SECONDS, float(clamped))
        self.poll_interval = new_interval
        self._last_slider_sec = clamped
        if self.poll_interval_var.get() != clamped:
            self.poll_interval_var.set(clamped)
        if hasattr(self, "poll_value_lbl"):
            self.poll_value_lbl.configure(text=f"{clamped}s")

        now_mono = time.monotonic()
        if self._last_poll_started_mono is not None:
            target_next = max(now_mono, self._last_poll_started_mono + new_interval)
            target_next = min(target_next, now_mono + new_interval)
        else:
            target_next = min(self.next_poll_at, now_mono + new_interval)
        self.next_poll_at = max(target_next, self._rate_limit_until_mono)
        if hasattr(self, "telemetry_lbl"):
            self._update_telemetry_bar()
        return self.poll_interval

    def _toggle_polling(self) -> None:
        self.polling_active = not self.polling_active
        self.pause_btn.configure(text="Pause" if self.polling_active else "Resume")
        if self.polling_active:
            self.next_poll_at = time.monotonic() + 0.1

    def _toggle_bunching(self) -> None:
        self.show_bunching = not self.show_bunching
        if self.show_bunching:
            self.bunching_btn.configure(
                text="Bunching: On", bg=cfg.COLOR_BUNCHING, fg=cfg.COLOR_TEXT_PRIMARY,
                activebackground=cfg.COLOR_BUNCHING_ACTIVE_BG, activeforeground=cfg.COLOR_TEXT_PRIMARY,
            )
        else:
            self.bunching_btn.configure(
                text="Bunching: Off", bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY,
                activebackground=cfg.COLOR_BORDER, activeforeground=cfg.COLOR_TEXT_PRIMARY,
            )
        self._redraw_map()

    def _update_bunching_state(self, trains: List[TrainPosition]) -> None:
        self.bunching_tracker.update(trains, self._get_cached_seg_match)
        self._refresh_bunching_log()

    def _reset_bunching_counts(self) -> None:
        self.bunching_tracker.reset_counts()
        self._refresh_bunching_log()

    def _train_display_latlon(self, tr: TrainPosition) -> Tuple[float, float]:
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

    def _focus_bunched_edge(self, dir_edge: DirectedEdge) -> None:
        code, from_id, to_id = dir_edge
        filter_changed = False
        if code in self.visible_lines and not self.visible_lines[code].get():
            self.visible_lines[code].set(True)
            filter_changed = True
        if from_id in STATION_BY_ID and to_id in STATION_BY_ID:
            lat_a, lon_a = get_display_latlon(from_id)
            lat_b, lon_b = get_display_latlon(to_id)
            self.viewport.center_lat = (lat_a + lat_b) * 0.5
            self.viewport.center_lon = (lon_a + lon_b) * 0.5
        elif from_id in STATION_BY_ID:
            self.viewport.center_lat, self.viewport.center_lon = get_display_latlon(from_id)
        if self.viewport.zoom < icfg.BUNCHING_FOCUS_MIN_ZOOM:
            self.viewport.zoom = icfg.BUNCHING_FOCUS_TARGET_ZOOM
        self._redraw_map(force_static=True)
        if filter_changed and self.sidebar_panel.visible:
            self._refresh_sidebar()

    def _focus_train_pair(self, pair: Tuple[str, str]) -> None:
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
            self.viewport.center_lat = (la + lb) * 0.5
            self.viewport.center_lon = (lo + lob) * 0.5
            self.selected_train_key = fwd_key
            if filter_changed and self.sidebar_panel.visible:
                self._refresh_sidebar()
            self.sidebar_panel.sync_selection(fwd_key)
            if self.viewport.zoom < icfg.BUNCHING_FOCUS_MIN_ZOOM:
                self.viewport.zoom = icfg.BUNCHING_FOCUS_TARGET_ZOOM
            self._redraw_map(force_static=True)
            self._update_detail_card()
            return
        last_edge = self.bunching_tracker.pair_last_edge.get(pair)
        if last_edge is not None:
            self._focus_bunched_edge(last_edge)

    def _refresh_bunching_log(self) -> None:
        total_events = sum(self.bunching_tracker.edge_counts.values())
        n_pairs = len(self.bunching_tracker.train_pair_counts)
        if hasattr(self, "bunching_log_btn"):
            label = (
                f"Bunching Log ({total_events}E · {n_pairs}P)"
                if total_events or n_pairs
                else "Bunching Log (0)"
            )
            self.bunching_log_btn.configure(text=label)
        if hasattr(self, "bunching_log_window"):
            self.bunching_log_window.refresh()

    def _open_bunching_log(self) -> None:
        self.bunching_log_window.open()

    def _toggle_smooth_mode(self) -> None:
        self.smooth_mode = not self.smooth_mode
        now_mono = time.monotonic()
        now = chicago_now()
        if self.smooth_mode:
            self.smooth_btn.configure(
                text="Smooth: On", bg=cfg.COLOR_SMOOTH_ON_BG, fg=cfg.COLOR_HEADER_FG,
                activebackground=cfg.COLOR_SMOOTH_ON_ACTIVE_BG, activeforeground=cfg.COLOR_HEADER_FG,
            )
            if self.trains:
                if not self._smooth_results:
                    self._motion_ctrl.sync_trains(
                        self.trains,
                        now,
                        initialize_at_eta=False,
                        movement_timestamps=self.movement_tracker.movement_timestamps(),
                        movement_now=self.last_response_ts or now,
                    )
                    self._smooth_results = self._motion_ctrl.snapshot_results()
                else:
                    dt = max(0.0, now_mono - self._last_anim_mono)
                    if dt > 0.0:
                        self._smooth_results = self._motion_ctrl.advance_by(dt, now)
            self._last_anim_mono = now_mono
            if self._tick_after_id is not None:
                try:
                    self.after_cancel(self._tick_after_id)
                except tk.TclError:
                    pass
                self._tick_after_id = self.after(cfg.SMOOTH_FRAME_TARGET_MS, self._tick_loop)
        else:
            self.smooth_btn.configure(
                text="Smooth: Off", bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY,
                activebackground=cfg.COLOR_BORDER, activeforeground=cfg.COLOR_TEXT_PRIMARY,
            )
            # Keep _motion_ctrl and _smooth_results persistent across Realtime <-> Smooth switches.
        self._redraw_map(now=now)
        if self.sidebar_panel.visible:
            self._update_detail_card(now=now)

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
    # Pan, Zoom & Mouse Interactions
    # ------------------------------------------------------------------
    def _fit_map_to_network(self) -> None:
        if self._fit_after_id is not None:
            try:
                self.after_cancel(self._fit_after_id)
            except tk.TclError:
                pass
            self._fit_after_id = None
        self._auto_fit_sidebar_pane()
        self.viewport.fit_to_network()
        self._redraw_map()

    def _focus_loop(self) -> None:
        self.viewport.focus_loop()
        self._redraw_map()

    def _zoom_by(self, factor: float, pivot_xy: Optional[Tuple[float, float]] = None) -> None:
        w = max(200, self.canvas.winfo_width())
        h = max(200, self.canvas.winfo_height())
        if self.viewport.zoom_by(factor, w, h, pivot_xy=pivot_xy):
            self._redraw_map()

    def _on_mouse_down(self, event: tk.Event) -> None:
        self._drag_state = (event.x, event.y, self.viewport.center_lat, self.viewport.center_lon, event.x, event.y)

    def _on_mouse_drag(self, event: tk.Event) -> None:
        if self._drag_state is None:
            return
        x0, y0, lat0, lon0, last_x, last_y = self._drag_state
        step_dx = event.x - last_x
        step_dy = event.y - last_y
        if step_dx == 0 and step_dy == 0:
            return
        self.canvas.move("all", step_dx, step_dy)
        w = max(200, self.canvas.winfo_width())
        h = max(200, self.canvas.winfo_height())
        scale = self.viewport.base_scale_for(w, h) * self.viewport.zoom
        self.viewport.center_lon = lon0 - (event.x - x0) / (self.viewport.cos_lat * scale)
        self.viewport.center_lat = lat0 + (event.y - y0) / scale
        self._drag_state = (x0, y0, lat0, lon0, event.x, event.y)

    def _on_mouse_up(self, event: tk.Event) -> None:
        if self._drag_state is None:
            return
        x0, y0, _, _, _, _ = self._drag_state
        self._drag_state = None
        if abs(event.x - x0) <= icfg.DRAG_CLICK_TOLERANCE_PX and abs(event.y - y0) <= icfg.DRAG_CLICK_TOLERANCE_PX:
            hit_train = self.renderer.find_train_at(event.x, event.y)
            if hit_train is not None:
                self.selected_train_key = hit_train
                self.selected_station_id = None
                self.sidebar_panel.sync_selection(hit_train)
            else:
                self.selected_train_key = None
                hit_sta = self.renderer.find_station_at(event.x, event.y)
                if hit_sta is not None:
                    self.selected_station_id = (
                        None if self.selected_station_id == hit_sta else hit_sta
                    )
                    if self.station_label_mode.get() == "Off":
                        if hit_sta in self.pinned_station_ids:
                            self.pinned_station_ids.discard(hit_sta)
                        else:
                            self.pinned_station_ids.add(hit_sta)
                        self._update_clear_pins_button()
                else:
                    self.selected_station_id = None
            self._redraw_map()
            self._update_detail_card()
        else:
            self._redraw_map(force_static=True)

    def _on_mouse_move(self, event: tk.Event) -> None:
        if self._drag_state is not None:
            return
        hit_train = self.renderer.find_train_at(event.x, event.y)
        any_sta = self.renderer.find_station_at(event.x, event.y) if hit_train is None else None
        hit_sta: Optional[str] = (
            self.renderer.find_station_at(event.x, event.y, include_labels=False)
            if (hit_train is None and self.station_label_mode.get() == "Off")
            else None
        )

        interactive = (hit_train is not None) or (any_sta is not None)
        desired_cursor = "hand2" if interactive else "fleur"
        if str(self.canvas.cget("cursor")) != desired_cursor:
            self.canvas.configure(cursor=desired_cursor)

        if hit_train != self.hovered_train_key or hit_sta != self.hovered_station_id:
            self.hovered_train_key = hit_train
            self.hovered_station_id = hit_sta
            self._redraw_map()

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        factor = icfg.ZOOM_WHEEL_FACTOR if event.delta > 0 else 1.0 / icfg.ZOOM_WHEEL_FACTOR
        self._zoom_by(factor, pivot_xy=(event.x, event.y))

    def _on_mouse_wheel_linux(self, event: tk.Event, factor: float) -> None:
        self._zoom_by(factor, pivot_xy=(event.x, event.y))

    def _on_sidebar_train_selected(self, key: str) -> None:
        self.selected_train_key = key
        self.selected_station_id = None
        tr = self._find_train_by_key(key)
        if tr is not None:
            d_lat, d_lon = (
                get_display_latlon(tr.nearest_station_id)
                if tr.nearest_station_id in STATION_BY_ID
                else (tr.snapped_lat, tr.snapped_lon)
            )
            self.viewport.center_lat = (tr.snapped_lat + d_lat) * 0.5
            self.viewport.center_lon = (tr.snapped_lon + d_lon) * 0.5
            if self.viewport.zoom < icfg.TREE_SELECT_MIN_ZOOM:
                self.viewport.zoom = icfg.TREE_SELECT_TARGET_ZOOM
        self._redraw_map()
        self._update_detail_card()

    # ------------------------------------------------------------------
    # Rate-Limited Polling Loop & Main Tick
    # ------------------------------------------------------------------
    def _tick_loop(self) -> None:
        if self._closing:
            return
        frame_start_mono = time.monotonic()
        try:
            now = chicago_now()
            did_redraw = self._drain_results(now=now)

            now_mono = time.monotonic()
            if self.polling_active and not self._fetch_in_flight and now_mono >= self.next_poll_at:
                self._trigger_fetch(manual=False)

            if self.trains:
                dt = max(0.0, now_mono - self._last_anim_mono)
                self._last_anim_mono = now_mono
                self._smooth_results = self._motion_ctrl.advance_by(dt, now)
                if self.smooth_mode and self._drag_state is None:
                    self._redraw_map(now=now)
                    did_redraw = True
            else:
                self._last_anim_mono = now_mono

            if (now_mono - self._last_ui_refresh_mono) >= icfg.UI_REFRESH_INTERVAL_SEC or not self.smooth_mode:
                self._last_ui_refresh_mono = now_mono
                self._update_telemetry_bar()
                if self.sidebar_panel.visible:
                    self._refresh_sidebar(now=now)
                    self._update_detail_card(now=now)
                if not did_redraw and not self.smooth_mode and self.trains and self._drag_state is None:
                    self._redraw_map(now=now)
        except tk.TclError:
            if self._closing:
                return
            _log.exception("Tk error in UI tick loop")
        except Exception:
            _log.exception("Unexpected error in UI tick loop")
        finally:
            if not self._closing:
                if self.smooth_mode:
                    elapsed_ms = int((time.monotonic() - frame_start_mono) * 1000.0)
                    next_ms = max(1, cfg.SMOOTH_FRAME_TARGET_MS - elapsed_ms)
                else:
                    next_ms = cfg.STATIC_TICK_INTERVAL_MS
                try:
                    self._tick_after_id = self.after(next_ms, self._tick_loop)
                except tk.TclError:
                    self._tick_after_id = None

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

        fetch_lock = self._sim_fetch_lock if self.simulation_mode else self._live_fetch_lock
        if not fetch_lock.acquire(blocking=False):
            return

        gen = self._mode_generation
        self._in_flight_generation = gen
        now_mono = time.monotonic()
        self._last_poll_started_mono = now_mono
        self.next_poll_at = max(now_mono + self.poll_interval, self._rate_limit_until_mono)
        client = self.sim_client if self.simulation_mode else self.api_client

        def worker() -> None:
            try:
                result = client.fetch_train_positions(wait_for_slot=False)
                self._result_queue.put((gen, "ok", result))
            except RateLimitExceededError as exc:
                self._result_queue.put((gen, "ratelimit", exc))
            except CredentialsError as exc:
                self._result_queue.put((gen, "creds", exc))
            except CTAAPIError as exc:
                self._result_queue.put((gen, "apierr", exc))
            except Exception as exc:  # pragma: no cover - defensive UI guard
                self._result_queue.put((gen, "err", (exc, (type(exc), exc, exc.__traceback__))))
            finally:
                fetch_lock.release()

        try:
            threading.Thread(target=worker, daemon=True, name="cta-api-poll").start()
        except Exception:
            fetch_lock.release()
            self._in_flight_generation = None
            raise
        if manual:
            self.status_message = "Requesting updated train positions..."
            self.status_is_error = False

    def _drain_results(self, now: Optional[datetime] = None) -> bool:
        """Process completed background fetch results. Returns True if map redrew."""
        did_redraw = False
        cur_now = now or chicago_now()
        while True:
            try:
                gen, kind, payload = self._result_queue.get_nowait()
            except queue.Empty:
                break

            if gen != self._mode_generation:
                _log.debug(
                    "Discarding stale in-flight poll result (result_gen=%d, current_gen=%d, kind=%s)",
                    gen,
                    self._mode_generation,
                    kind,
                )
                continue

            if self._in_flight_generation == gen:
                self._in_flight_generation = None

            if kind == "ok":
                if not isinstance(payload, FetchResult):
                    _log.error("Unexpected payload type for 'ok' result: %s", type(payload).__name__)
                    continue
                self.trains = payload.trains
                self._train_seg_cache.clear()
                obs_ts = payload.response_timestamp or cur_now
                self.last_response_ts = obs_ts
                self.movement_tracker.update(self.trains, obs_ts)
                self._update_bunching_state(self.trains)
                self._motion_ctrl.sync_trains(
                    self.trains,
                    cur_now,
                    initialize_at_eta=False,
                    movement_now=obs_ts,
                    observed_headings=self.movement_tracker.observed_headings(),
                )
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
                    self._redraw_map(now=cur_now)
                    did_redraw = True
                if self.sidebar_panel.visible:
                    self._refresh_sidebar(now=cur_now)
                    self._update_detail_card(now=cur_now)
            elif kind == "ratelimit":
                if not isinstance(payload, RateLimitExceededError):
                    _log.error("Unexpected payload type for 'ratelimit' result: %s", type(payload).__name__)
                    continue
                exc = payload
                backoff_until = time.monotonic() + max(1.0, exc.retry_after_seconds)
                self._rate_limit_until_mono = max(self._rate_limit_until_mono, backoff_until)
                self.next_poll_at = max(self.next_poll_at, self._rate_limit_until_mono)
                self.status_message = f"Rate limit guard blocked request: {exc}"
                self.status_is_error = True
                _log.warning("Rate limit guard blocked request: %s", exc)
            elif kind == "creds":
                self.status_message = str(payload)
                self.status_is_error = True
                _log.error("Credentials error: %s", payload)
            elif kind == "apierr":
                self.status_message = f"CTA API Error: {payload}"
                self.status_is_error = True
                _log.error("CTA API error: %s", payload)
            else:
                if isinstance(payload, tuple) and len(payload) == 2:
                    err_obj, exc_info = payload
                else:
                    err_obj, exc_info = payload, None
                self.status_message = f"Unexpected error: {err_obj}"
                self.status_is_error = True
                _log.error("Unexpected background fetch error: %s", err_obj, exc_info=exc_info)
        return did_redraw

    # ------------------------------------------------------------------
    # Thin Delegation Helpers (movement, telemetry, sidebar, rendering)
    # ------------------------------------------------------------------
    def _update_train_movement(self, trains: List[TrainPosition], obs_ts: datetime) -> None:
        self.movement_tracker.update(trains, obs_ts)

    def _last_moved_ts(self, key: str) -> Optional[datetime]:
        return self.movement_tracker.last_moved_ts(key)

    def _format_last_moved(self, key: str, now: datetime) -> str:
        return self.movement_tracker.format_last_moved(key, now)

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
            fg=cfg.COLOR_STATUS_ERROR_FG if self.status_is_error else cfg.COLOR_TEXT_LABEL,
            bg=cfg.COLOR_STATUS_ERROR_BG if self.status_is_error else cfg.COLOR_BORDER,
        )

    def _sort_by_column(self, col: str) -> None:
        self.sidebar_panel.sort_by_column(col)

    def _refresh_sidebar(self, now: Optional[datetime] = None) -> None:
        self.sidebar_panel.refresh(
            trains=self.trains,
            visible_route_set=set(self._visible_routes_tuple()),
            last_moved_fn=self.movement_tracker.last_moved_ts,
            now=now or chicago_now(),
        )

    def _update_detail_card(self, now: Optional[datetime] = None) -> None:
        cur_now = now or chicago_now()
        match = self._find_train_by_key(self.selected_train_key)
        moved_txt = (
            self.movement_tracker.format_last_moved(self.selected_train_key, cur_now)
            if self.selected_train_key
            else "N/A"
        )
        sm = self._smooth_results.get(self.selected_train_key) if self.selected_train_key else None
        self.sidebar_panel.update_detail_card(
            selected_key=self.selected_train_key,
            match=match,
            last_response_ts=self.last_response_ts,
            moved_txt=moved_txt,
            smooth_mode=self.smooth_mode,
            smooth_result=sm,
            now=cur_now,
        )

    def _redraw_map(self, force_static: bool = False, now: Optional[datetime] = None) -> None:
        visible_routes = self._visible_routes_tuple()
        self.renderer.redraw(
            visible_routes=visible_routes,
            visible_route_set=set(visible_routes),
            sta_mode=self.station_label_mode.get(),
            trains=self.trains,
            selected_train=self._find_train_by_key(self.selected_train_key),
            selected_train_key=self.selected_train_key,
            hovered_train_key=self.hovered_train_key,
            selected_station_id=self.selected_station_id,
            hovered_station_id=self.hovered_station_id,
            pinned_station_ids=self.pinned_station_ids,
            smooth_mode=self.smooth_mode,
            smooth_results=self._smooth_results,
            show_bunching=self.show_bunching,
            active_bunched_refs=list(self.bunching_tracker.active_edges.values()),
            seg_match_fn=self._get_cached_seg_match,
            last_moved_fn=self.movement_tracker.last_moved_ts,
            now=now or chicago_now(),
            on_hint_change=lambda txt: self.hint_lbl.configure(text=txt),
            force_static=force_static,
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
    parser = argparse.ArgumentParser(description=cfg.APP_TITLE)
    parser.add_argument(
        "--simulate", action="store_true",
        help="Start immediately in Simulation Mode without needing credentials.py",
    )
    parser.add_argument(
        "--poll-seconds", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS,
        help="Polling interval in seconds (hard-capped at <= 30 tx/min).",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="Enable verbose DEBUG logging to stderr.",
    )
    parser.add_argument(
        "--log-file", type=Path, default=None,
        help="Optional rotating log file path (API keys are always redacted).",
    )
    args = parser.parse_args()
    configure_logging(verbose=args.verbose, log_file=args.log_file)

    app = CTAMapApp(
        start_simulated=args.simulate,
        poll_interval_seconds=args.poll_seconds,
    )
    app.mainloop()


if __name__ == "__main__":
    main()
