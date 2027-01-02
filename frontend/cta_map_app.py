"""Interactive desktop map viewer coordinator for active Chicago CTA 'L' trains."""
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

from backend.cta_api import (
    CTAAPIError, CTATrainClient, CredentialsError, DEFAULT_CREDENTIALS_PATH, DEFAULT_POLL_INTERVAL_SECONDS,
    FetchResult, MIN_SAFE_POLL_INTERVAL_SECONDS, RateLimitExceededError, TrainPosition, train_key,
)
from backend.cta_logging import configure_logging, get_logger
from backend.cta_rate_limiter import MAX_TX_PER_DAY, MAX_TX_PER_MINUTE, RateLimiter
from backend.cta_simulator import CTATrainSimulator
from backend.cta_time import chicago_now
from config import cta_config as cfg, cta_internals_config as icfg
from engine.cta_bunching import BunchingTracker, DirectedEdge, MovementTracker
from engine.cta_data import (
    ALL_ROUTE_CODES, CTA_LINES, LINE_TRACKS, STATION_BY_ID, get_display_latlon,
    get_real_edge_bearing, infer_track_direction_sign, match_train_to_real_segment,
)
from engine.cta_motion import SmoothMotionController, SmoothMotionResult
from frontend.cta_renderer import MapCanvasRenderer, MapViewport, RenderState, compute_train_radius
from frontend.cta_sidebar import ActiveTrainsSidebar, BunchingLogWindow
from frontend.cta_widgets import (
    COLOR_AGING, COLOR_BUNCHING, COLOR_DELAYED, COLOR_FRESH, COLOR_HOLDING, COLOR_STALE, build_map_key_bar,
)

_log = get_logger("app")
TRAIN_COUNTER_MIN_ZOOM = cfg.TRAIN_COUNTER_MIN_ZOOM
TRAIN_SIZE_SCALE = cfg.TRAIN_SIZE_SCALE
HALF_CIRCLE_SIZE_SCALE = cfg.HALF_CIRCLE_SIZE_SCALE
ARROW_SIZE_SCALE = cfg.ARROW_SIZE_SCALE
_CHICAGO_COS_LAT = icfg.CHICAGO_COS_LAT
POLL_SLIDER_MIN_SECONDS = int(math.ceil(MIN_SAFE_POLL_INTERVAL_SECONDS))
POLL_SLIDER_MAX_SECONDS = int(DEFAULT_POLL_INTERVAL_SECONDS)


class CTAMapApp(tk.Tk):
    """Main window coordinating polling, rate limits, trackers, rendering, and sidebar UI."""
    def __init__(self, start_simulated: bool = False, poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS) -> None:
        super().__init__()
        self.title(cfg.APP_TITLE)
        self._apply_initial_geometry()
        self.minsize(icfg.WINDOW_MIN_WIDTH, icfg.WINDOW_MIN_HEIGHT)
        self.configure(bg=cfg.COLOR_UI_BG)

        self.poll_interval = max(MIN_SAFE_POLL_INTERVAL_SECONDS, float(poll_interval_seconds))
        self.rate_limiter = RateLimiter(max_per_minute=MAX_TX_PER_MINUTE, max_per_day=MAX_TX_PER_DAY)
        self.api_client = CTATrainClient(rate_limiter=self.rate_limiter)
        self.simulator = CTATrainSimulator()
        self._sim_lock = threading.Lock()
        self.sim_rate_limiter = RateLimiter(max_per_minute=MAX_TX_PER_MINUTE, max_per_day=MAX_TX_PER_DAY, persist_state=False)
        self.sim_client = CTATrainClient(rate_limiter=self.sim_rate_limiter, api_key="SIMULATION_ONLY_KEY", transport=self._simulation_transport)

        self.simulation_mode = bool(start_simulated)
        self.polling_active = True
        self.next_poll_at = time.monotonic() + icfg.INITIAL_POLL_DELAY_SEC
        self._last_poll_started_mono: float | None = None
        self._rate_limit_until_mono = 0.0
        init_sec = max(POLL_SLIDER_MIN_SECONDS, min(POLL_SLIDER_MAX_SECONDS, int(round(self.poll_interval))))
        self.poll_interval_var = tk.IntVar(value=init_sec)
        self._last_slider_sec = init_sec
        self._mode_generation = 0
        self._in_flight_generation: int | None = None
        self._live_fetch_lock, self._sim_fetch_lock = threading.Lock(), threading.Lock()
        self._result_queue: queue.Queue[tuple[int, str, object]] = queue.Queue()
        self._closing = False

        self.trains: list[TrainPosition] = []
        self._train_seg_cache: dict[tuple, tuple[int, int, float, float]] = {}
        self.movement_tracker = MovementTracker()
        self.bunching_tracker = BunchingTracker()
        self.last_response_ts: datetime | None = None
        self.status_message, self.status_is_error = "Initializing...", False

        self.viewport = MapViewport()
        self._drag_state = None
        self.visible_lines = {c: tk.BooleanVar(value=True) for c in ALL_ROUTE_CODES}
        self.station_label_mode = tk.StringVar(value="Auto")
        self.search_var = tk.StringVar(value="")
        self.selected_train_key = self.hovered_train_key = self.selected_station_id = self.hovered_station_id = None
        self.pinned_station_ids: set[str] = set()
        self._user_adjusted_sash = False
        self._sash_drag_start_x: int | None = None

        self.smooth_mode, self.show_bunching = False, True
        self._motion_ctrl = SmoothMotionController()
        self._smooth_results: dict[str, SmoothMotionResult] = {}
        self._last_anim_mono, self._last_ui_refresh_mono = time.monotonic(), 0.0
        self._fit_after_id = self._tick_after_id = None
        self._last_telemetry_text = self._last_status_render = self._last_hint_text = None

        self._credentials_missing = not DEFAULT_CREDENTIALS_PATH.exists()
        if not self.simulation_mode and self._credentials_missing:
            self.status_message = "credentials.py not found — click 'Switch to Simulation' or copy credentials.example.py to credentials.py"
            self.status_is_error = True

        self._build_ui()
        self.renderer = MapCanvasRenderer(self.canvas, self.viewport)
        self.bunching_log_window = BunchingLogWindow(self, self.bunching_tracker, self._focus_bunched_edge, self._focus_train_pair, self._reset_bunching_counts)
        self._bind_events()
        self._fit_after_id = self.after(icfg.INITIAL_FIT_DELAY_MS, self._fit_map_to_network)
        self._tick_after_id = self.after(icfg.INITIAL_TICK_DELAY_MS, self._tick_loop)

    # ------------------------------------------------------------------
    # Compatibility properties forwarding to extracted components
    # ------------------------------------------------------------------
    @property
    def _fetch_in_flight(self) -> bool: return self._in_flight_generation == self._mode_generation
    @_fetch_in_flight.setter
    def _fetch_in_flight(self, v: bool) -> None: self._in_flight_generation = self._mode_generation if v else None
    @property
    def center_lat(self) -> float: return self.viewport.center_lat
    @center_lat.setter
    def center_lat(self, v: float) -> None: self.viewport.center_lat = v
    @property
    def center_lon(self) -> float: return self.viewport.center_lon
    @center_lon.setter
    def center_lon(self, v: float) -> None: self.viewport.center_lon = v
    @property
    def zoom(self) -> float: return self.viewport.zoom
    @zoom.setter
    def zoom(self, v: float) -> None: self.viewport.zoom = v
    @property
    def _static_layer_key(self): return self.renderer.static_layer_key
    @property
    def _last_line_width(self) -> int: return self.renderer.last_line_width
    @property
    def _last_screen_polylines(self): return self.renderer.last_screen_polylines
    @property
    def _static_visual_boxes(self): return self.renderer.static_visual_boxes
    @property
    def _static_track_segs_by_route(self): return self.renderer.static_track_segs_by_route
    @property
    def _train_movement(self): return self.movement_tracker.records
    @_train_movement.setter
    def _train_movement(self, v) -> None: self.movement_tracker.records = v
    @property
    def _active_bunched_edges(self): return self.bunching_tracker.active_edges
    @property
    def sidebar_visible(self) -> bool: return self.sidebar_panel.visible
    @sidebar_visible.setter
    def sidebar_visible(self, v: bool) -> None: self.sidebar_panel.visible = v
    @property
    def _sort_column(self) -> str: return self.sidebar_panel.sort_column
    @_sort_column.setter
    def _sort_column(self, v: str) -> None: self.sidebar_panel.sort_column = v
    @property
    def _sort_reverse(self) -> bool: return self.sidebar_panel.sort_reverse
    @_sort_reverse.setter
    def _sort_reverse(self, v: bool) -> None: self.sidebar_panel.sort_reverse = v
    @property
    def train_tree(self) -> ttk.Treeview: return self.sidebar_panel.train_tree
    @property
    def detail_text(self) -> tk.Label: return self.sidebar_panel.detail_text
    @property
    def _bunching_edge_tree(self) -> ttk.Treeview | None: return self.bunching_log_window.edge_tree
    @property
    def _bunching_train_tree(self) -> ttk.Treeview | None: return self.bunching_log_window.train_tree

    def destroy(self) -> None:
        self._closing = True
        if hasattr(self, "bunching_log_window"):
            self.bunching_log_window.destroy()
        for attr in ("_fit_after_id", "_tick_after_id"):
            aid = getattr(self, attr, None)
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        super().destroy()

    def _simulation_transport(self, _url: str, _timeout: float) -> str:
        now = chicago_now()
        with self._sim_lock:
            self.simulator.advance(elapsed_seconds=self.poll_interval, now=now)
            return self.simulator.build_ctatt_json(now=now)

    def _train_key(self, tr: TrainPosition) -> str:
        return train_key(tr)

    def _find_train_by_key(self, key: str | None) -> TrainPosition | None:
        return next((tr for tr in self.trains if key and train_key(tr) == key), None)

    def _visible_routes_tuple(self) -> tuple[str, ...]:
        return tuple(c for c in ALL_ROUTE_CODES if self.visible_lines[c].get())

    def _get_cached_seg_match(self, tr: TrainPosition) -> tuple[int, int, float, float]:
        obs = self.movement_tracker.observed_heading(train_key(tr))
        ck = (tr.route_code, tr.lat, tr.lon, tr.heading, tr.tr_dr, tr.next_station_id, None if obs is None else round(obs, 1))
        m = self._train_seg_cache.get(ck)
        if m is None:
            si, ei, t, hdg = match_train_to_real_segment(tr.lat, tr.lon, tr.route_code, tr.heading)
            ds = infer_track_direction_sign(tr.route_code, si, ei, hdg, tr_dr=tr.tr_dr, next_station_id=tr.next_station_id, observed_heading_deg=obs)
            fwd = get_real_edge_bearing(tr.route_code, si, ei)
            if fwd is not None:
                hdg = fwd if ds >= 0 else (fwd + 180.0) % 360.0
            m = self._train_seg_cache[ck] = (si, ei, t, hdg)
        return m

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=cfg.COLOR_UI_BG)
        style.configure("TLabel", background=cfg.COLOR_UI_BG, foreground=cfg.COLOR_TEXT_PRIMARY)

        hdr = tk.Frame(self, bg=cfg.COLOR_HEADER_BG, height=52)
        hdr.pack(side=tk.TOP, fill=tk.X)
        hdr.pack_propagate(False)
        tk.Label(hdr, text="CHICAGO CTA 'L' ACTIVE TRAINS", bg=cfg.COLOR_HEADER_BG, fg=cfg.COLOR_HEADER_FG,
                 font=(cfg.UI_FONT_FAMILY, 13, "bold"), padx=14).pack(side=tk.LEFT)
        self.mode_badge = tk.Label(hdr, text="", font=(cfg.UI_FONT_FAMILY, 9, "bold"), padx=10, pady=3)
        self.mode_badge.pack(side=tk.LEFT, padx=(4, 12))
        self.telemetry_lbl = tk.Label(hdr, text="", bg=cfg.COLOR_HEADER_BG, fg=cfg.COLOR_TELEMETRY_FG, font=(cfg.TELEMETRY_FONT_FAMILY, 10), padx=12)
        self.telemetry_lbl.pack(side=tk.RIGHT)

        tb = tk.Frame(self, bg=cfg.COLOR_MAP_BG, highlightbackground=cfg.COLOR_BORDER, highlightthickness=1)
        tb.pack(side=tk.TOP, fill=tk.X)
        def _btn(text, cmd, bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY, bold=False, relief=tk.GROOVE, px=9, py=3, padx=3, **kw):
            b = tk.Button(tb, text=text, command=cmd, bg=bg, fg=fg, relief=relief, padx=px, pady=py,
                          font=(cfg.UI_FONT_FAMILY, 9, "bold") if bold else (cfg.UI_FONT_FAMILY, 9), cursor="hand2", **kw)
            b.pack(side=tk.LEFT, padx=padx, pady=6)
            return b
        self.mode_btn = _btn("Switch Mode", self._toggle_mode, cfg.COLOR_BTN_PRIMARY_BG, cfg.COLOR_HEADER_FG, True, tk.FLAT, 10, 4, (10, 6),
                             activebackground=cfg.COLOR_BTN_PRIMARY_ACTIVE_BG, activeforeground=cfg.COLOR_HEADER_FG)
        self.refresh_btn = _btn("Refresh Now", self._manual_refresh)
        self.pause_btn = _btn("Pause", self._toggle_polling)
        self.smooth_btn = _btn("Smooth: Off", self._toggle_smooth_mode, bold=True)
        self.bunching_btn = _btn("Bunching: On", self._toggle_bunching, cfg.COLOR_BUNCHING, cfg.COLOR_TEXT_PRIMARY, True,
                                 activebackground=cfg.COLOR_BUNCHING_ACTIVE_BG, activeforeground=cfg.COLOR_TEXT_PRIMARY)
        self.bunching_log_btn = _btn("Bunching Log (0)", self._open_bunching_log, px=8)
        ttk.Separator(tb, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8, pady=6)
        for lbl, cmd in (("Zoom +", lambda: self._zoom_by(icfg.ZOOM_BUTTON_IN_FACTOR)), ("Zoom -", lambda: self._zoom_by(icfg.ZOOM_BUTTON_OUT_FACTOR)),
                         ("Loop", self._focus_loop), ("Reset View", self._fit_map_to_network)):
            tk.Button(tb, text=lbl, command=cmd, relief=tk.GROOVE, bg=cfg.COLOR_MAP_BG, padx=7, pady=2).pack(side=tk.LEFT, padx=2)
        ttk.Separator(tb, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8, pady=6)
        tk.Label(tb, text="Stations:", bg=cfg.COLOR_MAP_BG, fg=cfg.COLOR_TEXT_SUBTLE, font=(cfg.UI_FONT_FAMILY, 9)).pack(side=tk.LEFT, padx=2)
        sta_cb = ttk.Combobox(tb, textvariable=self.station_label_mode, values=("Auto", "All", "Off"), width=5, state="readonly")
        sta_cb.pack(side=tk.LEFT, padx=(0, 4))
        sta_cb.bind("<<ComboboxSelected>>", self._on_station_mode_changed)
        self.clear_pins_btn = tk.Button(tb, text="Clear Pins", command=self._clear_pinned_stations, bg=cfg.COLOR_BTN_BG,
                                        fg=cfg.COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=7, pady=2, font=(cfg.UI_FONT_FAMILY, 8), state=tk.DISABLED, cursor="hand2")
        self.clear_pins_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.hint_lbl = tk.Label(tb, text="Hover/click train or click station", bg=cfg.COLOR_MAP_BG, fg=cfg.COLOR_TEXT_MUTED, font=(cfg.UI_FONT_FAMILY, 8, "italic"))
        self.hint_lbl.pack(side=tk.LEFT, padx=(2, 8))

        fb = tk.Frame(self, bg=cfg.COLOR_UI_BG, highlightbackground=cfg.COLOR_BORDER, highlightthickness=1)
        fb.pack(side=tk.TOP, fill=tk.X)
        tk.Label(fb, text="Lines:", bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_SECONDARY, font=(cfg.UI_FONT_FAMILY, 9, "bold"), padx=10).pack(side=tk.LEFT)
        for code in ALL_ROUTE_CODES:
            line = CTA_LINES[code]
            tk.Frame(fb, bg=line.color, width=10, height=10).pack(side=tk.LEFT, padx=(8, 2), pady=5)
            tk.Checkbutton(fb, text=line.name.replace(" Line", ""), variable=self.visible_lines[code], command=self._on_filter_changed,
                           bg=cfg.COLOR_UI_BG, activebackground=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_PRIMARY, font=(cfg.UI_FONT_FAMILY, 9), cursor="hand2").pack(side=tk.LEFT, padx=(0, 2))
        tk.Button(fb, text="All", command=lambda: self._set_all_lines(True), bg=cfg.COLOR_MAP_BG, relief=tk.GROOVE, font=(cfg.UI_FONT_FAMILY, 8), padx=6).pack(side=tk.LEFT, padx=(10, 2))
        tk.Button(fb, text="None", command=lambda: self._set_all_lines(False), bg=cfg.COLOR_MAP_BG, relief=tk.GROOVE, font=(cfg.UI_FONT_FAMILY, 8), padx=6).pack(side=tk.LEFT, padx=2)
        pctrl = tk.Frame(fb, bg=cfg.COLOR_UI_BG)
        pctrl.pack(side=tk.RIGHT, padx=(8, 10))
        tk.Label(pctrl, text="Poll:", bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_SECONDARY, font=(cfg.UI_FONT_FAMILY, 9, "bold")).pack(side=tk.LEFT, padx=(0, 4))
        self.poll_slider = tk.Scale(pctrl, from_=POLL_SLIDER_MIN_SECONDS, to=POLL_SLIDER_MAX_SECONDS, resolution=1, orient=tk.HORIZONTAL,
                                    variable=self.poll_interval_var, command=self._on_poll_slider_changed, showvalue=False, length=105,
                                    sliderlength=14, highlightthickness=0, bd=0, bg=cfg.COLOR_UI_BG, troughcolor=cfg.COLOR_BORDER,
                                    activebackground=cfg.COLOR_BTN_PRIMARY_BG, cursor="hand2")
        self.poll_slider.pack(side=tk.LEFT, padx=(0, 4))
        self.poll_value_lbl = tk.Label(pctrl, text=f"{int(round(self.poll_interval))}s", bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_PRIMARY,
                                       font=(cfg.TELEMETRY_FONT_FAMILY, 9, "bold"), width=3, anchor=tk.E)
        self.poll_value_lbl.pack(side=tk.LEFT)

        body = tk.Frame(self, bg=cfg.COLOR_UI_BG)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.paned = tk.PanedWindow(body, orient=tk.HORIZONTAL, bg=cfg.COLOR_SASH, sashwidth=4, sashrelief=tk.FLAT)
        self.paned.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.map_container = tk.Frame(self.paned, bg=cfg.COLOR_MAP_BG)
        self.canvas = tk.Canvas(self.map_container, bg=cfg.COLOR_MAP_BG, width=icfg.CANVAS_DEFAULT_WIDTH,
                                height=icfg.CANVAS_DEFAULT_HEIGHT, highlightthickness=0, cursor="fleur")
        self.canvas.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.map_key_bar = build_map_key_bar(self.map_container)
        self.paned.add(self.map_container, minsize=icfg.CANVAS_MIN_WIDTH, stretch="always")
        self.sidebar_tab_btn = tk.Button(body, text="\u25B6\nT\nr\na\ni\nn\ns", command=self._toggle_sidebar,
                                         bg=cfg.COLOR_BORDER, fg=cfg.COLOR_TEXT_PRIMARY, activebackground=cfg.COLOR_SASH,
                                         activeforeground=cfg.COLOR_TEXT_PRIMARY, relief=tk.FLAT, bd=0, width=3, padx=1, pady=8,
                                         font=(cfg.UI_FONT_FAMILY, 8, "bold"), cursor="hand2")
        self.sidebar_tab_btn.pack(side=tk.RIGHT, fill=tk.Y)
        self.sidebar_panel = ActiveTrainsSidebar(self.paned, self.search_var, self._refresh_sidebar, self._refresh_sidebar,
                                                 self._on_sidebar_train_selected, self._auto_fit_sidebar_pane)
        self.sidebar = self.sidebar_panel.frame
        self.paned.add(self.sidebar, minsize=icfg.SIDEBAR_MIN_WIDTH, width=cfg.SIDEBAR_DEFAULT_WIDTH)
        self.paned.bind("<ButtonPress-1>", self._on_paned_press, add="+")
        self.paned.bind("<ButtonRelease-1>", self._on_paned_release, add="+")

        sb = tk.Frame(self, bg=cfg.COLOR_BORDER, height=26)
        sb.pack(side=tk.BOTTOM, fill=tk.X)
        sb.pack_propagate(False)
        self.status_lbl = tk.Label(sb, text=self.status_message, bg=cfg.COLOR_BORDER, fg=cfg.COLOR_TEXT_LABEL, font=(cfg.UI_FONT_FAMILY, 9), anchor=tk.W, padx=10)
        self.status_lbl.pack(fill=tk.BOTH, expand=True)
        self._update_mode_badge()

    def _bind_events(self) -> None:
        self.canvas.bind("<Configure>", lambda _e: self._redraw_map())
        self.canvas.bind("<ButtonPress-1>", self._on_mouse_down)
        self.canvas.bind("<B1-Motion>", self._on_mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_mouse_up)
        self.canvas.bind("<Motion>", self._on_mouse_move)
        self.canvas.bind("<MouseWheel>", lambda e: self._zoom_by(icfg.ZOOM_WHEEL_FACTOR if e.delta > 0 else 1.0 / icfg.ZOOM_WHEEL_FACTOR, (e.x, e.y)))
        self.canvas.bind("<Button-4>", lambda e: self._zoom_by(icfg.ZOOM_WHEEL_LINUX_FACTOR, (e.x, e.y)))
        self.canvas.bind("<Button-5>", lambda e: self._zoom_by(1.0 / icfg.ZOOM_WHEEL_LINUX_FACTOR, (e.x, e.y)))
        self.bind("<Escape>", self._on_escape_key)
        self.bind("<ButtonPress-1>", self._on_window_click, add="+")

    def _apply_initial_geometry(self) -> None:
        try:
            ws, hs = cfg.WINDOW_DEFAULT_GEOMETRY.lower().split("x", 1)
            rw, rh = int(ws), int(hs)
        except (ValueError, AttributeError):
            rw, rh = 1440, 880
        sw, sh = max(icfg.WINDOW_MIN_WIDTH, int(self.winfo_screenwidth())), max(icfg.WINDOW_MIN_HEIGHT, int(self.winfo_screenheight()))
        self.geometry(f"{max(icfg.WINDOW_MIN_WIDTH, min(rw, sw - 40))}x{max(icfg.WINDOW_MIN_HEIGHT, min(rh, sh - 80))}")

    def _on_paned_press(self, e: tk.Event) -> None:
        self._sash_drag_start_x = None
        if len(self.paned.panes()) >= 2:
            try:
                if "sash" in str(self.paned.identify(e.x, e.y) or ""):
                    self._sash_drag_start_x = int(self.paned.sash_coord(0)[0])
            except tk.TclError:
                pass

    def _on_paned_release(self, _e: tk.Event) -> None:
        if self._sash_drag_start_x is not None and len(self.paned.panes()) >= 2:
            try:
                if abs(int(self.paned.sash_coord(0)[0]) - self._sash_drag_start_x) > 1:
                    self._user_adjusted_sash = True
            except tk.TclError:
                pass
        self._sash_drag_start_x = None

    def _auto_fit_sidebar_pane(self) -> None:
        if (self._closing or self._user_adjusted_sash or not hasattr(self, "sidebar_panel")
                or not self.sidebar_panel.visible or not self.sidebar_panel.auto_size_columns or len(self.paned.panes()) < 2):
            return
        pw = int(self.paned.winfo_width())
        if pw < icfg.CANVAS_MIN_WIDTH + icfg.SIDEBAR_MIN_WIDTH:
            return
        target_sb = max(icfg.SIDEBAR_MIN_WIDTH, min(self.sidebar_panel.required_width(), max(icfg.SIDEBAR_MIN_WIDTH, pw - icfg.CANVAS_MIN_WIDTH)))
        target_x = max(icfg.CANVAS_MIN_WIDTH, pw - target_sb)
        try:
            if abs(int(self.paned.sash_coord(0)[0]) - target_x) > 2:
                self.paned.sash_place(0, target_x, 0)
        except tk.TclError:
            pass

    def _on_escape_key(self, _e: tk.Event | None = None) -> None:
        if self.selected_station_id is not None or self.selected_train_key is not None:
            self.selected_station_id = self.selected_train_key = None
            self._redraw_map()
            self._update_detail_card()

    def _on_window_click(self, event: tk.Event) -> None:
        if self.selected_station_id is not None and event.widget is not self.canvas:
            self.selected_station_id = None
            self._redraw_map()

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
            self._refresh_sidebar(now)
            self._update_detail_card(now)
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
        self._mode_generation += 1
        self._in_flight_generation = self.selected_train_key = self.hovered_train_key = self.selected_station_id = self.last_response_ts = None
        self.trains = []
        self._train_seg_cache.clear()
        self.movement_tracker.clear()
        self.bunching_tracker.reset_all()
        self._refresh_bunching_log()
        self._motion_ctrl.reset()
        self._smooth_results = {}
        self._update_mode_badge()
        self.status_is_error = False
        self.status_message = "Switched to Simulation Mode (uses local mock CTA payloads)." if self.simulation_mode else "Switched to Live CTA API Mode."
        self.next_poll_at, self._last_poll_started_mono, self._rate_limit_until_mono = time.monotonic(), None, 0.0
        self._redraw_map()
        self._refresh_sidebar()

    def _on_poll_slider_changed(self, raw: str) -> None:
        try:
            sec = int(round(float(raw)))
        except (TypeError, ValueError):
            return
        if sec != self._last_slider_sec:
            self.set_poll_interval(sec)

    def set_poll_interval(self, seconds: int) -> float:
        clamped = max(POLL_SLIDER_MIN_SECONDS, min(POLL_SLIDER_MAX_SECONDS, int(round(seconds))))
        self.poll_interval = max(MIN_SAFE_POLL_INTERVAL_SECONDS, float(clamped))
        self._last_slider_sec = clamped
        if self.poll_interval_var.get() != clamped:
            self.poll_interval_var.set(clamped)
        if hasattr(self, "poll_value_lbl"):
            self.poll_value_lbl.configure(text=f"{clamped}s")
        nm = time.monotonic()
        target = min(max(nm, self._last_poll_started_mono + self.poll_interval), nm + self.poll_interval) if self._last_poll_started_mono is not None else min(self.next_poll_at, nm + self.poll_interval)
        self.next_poll_at = max(target, self._rate_limit_until_mono)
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
        self.bunching_btn.configure(
            text="Bunching: On" if self.show_bunching else "Bunching: Off",
            bg=cfg.COLOR_BUNCHING if self.show_bunching else cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY,
            activebackground=cfg.COLOR_BUNCHING_ACTIVE_BG if self.show_bunching else cfg.COLOR_BORDER, activeforeground=cfg.COLOR_TEXT_PRIMARY,
        )
        self._redraw_map()

    def _update_bunching_state(self, trains: list[TrainPosition]) -> None:
        self.bunching_tracker.update(trains, self._get_cached_seg_match)
        self._refresh_bunching_log()

    def _reset_bunching_counts(self) -> None:
        self.bunching_tracker.reset_counts()
        self._refresh_bunching_log()

    def _train_display_latlon(self, tr: TrainPosition) -> tuple[float, float]:
        si, ei, t, _ = self._get_cached_seg_match(tr)
        segs = LINE_TRACKS.get(tr.route_code)
        if segs and 0 <= si < len(segs) and 0 <= ei < len(segs[si]) - 1:
            (la, lo), (lb, lob) = get_display_latlon(segs[si][ei]), get_display_latlon(segs[si][ei + 1])
            return la + (lb - la) * t, lo + (lob - lo) * t
        return get_display_latlon(tr.nearest_station_id) if tr.nearest_station_id in STATION_BY_ID else (tr.snapped_lat, tr.snapped_lon)

    def _focus_bunched_edge(self, de: DirectedEdge) -> None:
        code, fid, tid = de
        changed = code in self.visible_lines and not self.visible_lines[code].get()
        if changed:
            self.visible_lines[code].set(True)
        if fid in STATION_BY_ID and tid in STATION_BY_ID:
            (la, lo), (lb, lob) = get_display_latlon(fid), get_display_latlon(tid)
            self.viewport.center_lat, self.viewport.center_lon = (la + lb) * 0.5, (lo + lob) * 0.5
        elif fid in STATION_BY_ID:
            self.viewport.center_lat, self.viewport.center_lon = get_display_latlon(fid)
        if self.viewport.zoom < icfg.BUNCHING_FOCUS_MIN_ZOOM:
            self.viewport.zoom = icfg.BUNCHING_FOCUS_TARGET_ZOOM
        self._redraw_map(force_static=True)
        if changed and self.sidebar_panel.visible:
            self._refresh_sidebar()

    def _focus_train_pair(self, pair: tuple[str, str]) -> None:
        tf, tr = self._find_train_by_key(pair[0]), self._find_train_by_key(pair[1])
        if tf is not None and tr is not None:
            changed = False
            for c in (tf.route_code, tr.route_code):
                if c in self.visible_lines and not self.visible_lines[c].get():
                    self.visible_lines[c].set(True)
                    changed = True
            (la, lo), (lb, lob) = self._train_display_latlon(tf), self._train_display_latlon(tr)
            self.viewport.center_lat, self.viewport.center_lon, self.selected_train_key = (la + lb) * 0.5, (lo + lob) * 0.5, pair[0]
            if changed and self.sidebar_panel.visible:
                self._refresh_sidebar()
            self.sidebar_panel.sync_selection(pair[0])
            if self.viewport.zoom < icfg.BUNCHING_FOCUS_MIN_ZOOM:
                self.viewport.zoom = icfg.BUNCHING_FOCUS_TARGET_ZOOM
            self._redraw_map(force_static=True)
            self._update_detail_card()
        elif (last_e := self.bunching_tracker.pair_last_edge.get(pair)) is not None:
            self._focus_bunched_edge(last_e)

    def _refresh_bunching_log(self) -> None:
        te, np = sum(self.bunching_tracker.edge_counts.values()), len(self.bunching_tracker.train_pair_counts)
        if hasattr(self, "bunching_log_btn"):
            self.bunching_log_btn.configure(text=f"Bunching Log ({te}E · {np}P)" if (te or np) else "Bunching Log (0)")
        if hasattr(self, "bunching_log_window"):
            self.bunching_log_window.refresh()

    def _open_bunching_log(self) -> None:
        self.bunching_log_window.open()

    def _toggle_smooth_mode(self) -> None:
        self.smooth_mode = not self.smooth_mode
        nm, now = time.monotonic(), chicago_now()
        if self.smooth_mode:
            self.smooth_btn.configure(text="Smooth: On", bg=cfg.COLOR_SMOOTH_ON_BG, fg=cfg.COLOR_HEADER_FG,
                                      activebackground=cfg.COLOR_SMOOTH_ON_ACTIVE_BG, activeforeground=cfg.COLOR_HEADER_FG)
            if self.trains:
                if not self._smooth_results:
                    self._motion_ctrl.sync_trains(self.trains, now, False, self.movement_tracker.movement_timestamps(), self.last_response_ts or now)
                    self._smooth_results = self._motion_ctrl.snapshot_results()
                elif (dt := max(0.0, nm - self._last_anim_mono)) > 0.0:
                    self._smooth_results = self._motion_ctrl.advance_by(dt, now)
            self._last_anim_mono = nm
            if self._tick_after_id is not None:
                try:
                    self.after_cancel(self._tick_after_id)
                except tk.TclError:
                    pass
                self._tick_after_id = self.after(cfg.SMOOTH_FRAME_TARGET_MS, self._tick_loop)
        else:
            self.smooth_btn.configure(text="Smooth: Off", bg=cfg.COLOR_BTN_BG, fg=cfg.COLOR_TEXT_PRIMARY,
                                      activebackground=cfg.COLOR_BORDER, activeforeground=cfg.COLOR_TEXT_PRIMARY)
        self._redraw_map(now=now)
        if self.sidebar_panel.visible:
            self._update_detail_card(now)

    def _manual_refresh(self) -> None:
        self._trigger_fetch(manual=True)

    def _on_filter_changed(self) -> None:
        self._redraw_map()
        self._refresh_sidebar()

    def _set_all_lines(self, value: bool) -> None:
        for v in self.visible_lines.values():
            v.set(value)
        self._on_filter_changed()

    def _on_station_mode_changed(self, _e: tk.Event | None = None) -> None:
        if self.station_label_mode.get() != "Off":
            self.hovered_station_id = None
        self._update_clear_pins_button()
        self._redraw_map()

    def _clear_pinned_stations(self) -> None:
        if self.pinned_station_ids:
            self.pinned_station_ids.clear()
            self._update_clear_pins_button()
            self._redraw_map()

    def _update_clear_pins_button(self) -> None:
        n = len(self.pinned_station_ids)
        self.clear_pins_btn.configure(text=f"Clear Pins ({n})" if n else "Clear Pins",
                                      state=tk.NORMAL if (n and self.station_label_mode.get() == "Off") else tk.DISABLED)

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

    def _zoom_by(self, factor: float, pivot_xy: tuple[float, float] | None = None) -> None:
        if self.viewport.zoom_by(factor, max(200, self.canvas.winfo_width()), max(200, self.canvas.winfo_height()), pivot_xy):
            self._redraw_map()

    def _on_mouse_down(self, e: tk.Event) -> None:
        self._drag_state = (e.x, e.y, self.viewport.center_lat, self.viewport.center_lon, e.x, e.y)

    def _on_mouse_drag(self, e: tk.Event) -> None:
        if self._drag_state is None:
            return
        x0, y0, lat0, lon0, lx, ly = self._drag_state
        dx, dy = e.x - lx, e.y - ly
        if dx or dy:
            self.canvas.move("all", dx, dy)
            scale = self.viewport.base_scale_for(max(200, self.canvas.winfo_width()), max(200, self.canvas.winfo_height())) * self.viewport.zoom
            self.viewport.center_lon = lon0 - (e.x - x0) / (self.viewport.cos_lat * scale)
            self.viewport.center_lat = lat0 + (e.y - y0) / scale
            self._drag_state = (x0, y0, lat0, lon0, e.x, e.y)

    def _on_mouse_up(self, e: tk.Event) -> None:
        if self._drag_state is None:
            return
        x0, y0 = self._drag_state[0], self._drag_state[1]
        self._drag_state = None
        if abs(e.x - x0) <= icfg.DRAG_CLICK_TOLERANCE_PX and abs(e.y - y0) <= icfg.DRAG_CLICK_TOLERANCE_PX:
            ht = self.renderer.find_train_at(e.x, e.y)
            if ht is not None:
                self.selected_train_key, self.selected_station_id = ht, None
                self.sidebar_panel.sync_selection(ht)
            else:
                self.selected_train_key = None
                hs = self.renderer.find_station_at(e.x, e.y)
                self.selected_station_id = None if (hs is None or self.selected_station_id == hs) else hs
                if hs is not None and self.station_label_mode.get() == "Off":
                    self.pinned_station_ids.symmetric_difference_update({hs})
                    self._update_clear_pins_button()
            self._redraw_map()
            self._update_detail_card()
        else:
            self._redraw_map(force_static=True)

    def _on_mouse_move(self, e: tk.Event) -> None:
        if self._drag_state is not None:
            return
        ht = self.renderer.find_train_at(e.x, e.y)
        any_s = self.renderer.find_station_at(e.x, e.y) if ht is None else None
        hs = self.renderer.find_station_at(e.x, e.y, include_labels=False) if (ht is None and self.station_label_mode.get() == "Off") else None
        cur = "hand2" if (ht is not None or any_s is not None) else "fleur"
        if str(self.canvas.cget("cursor")) != cur:
            self.canvas.configure(cursor=cur)
        if ht != self.hovered_train_key or hs != self.hovered_station_id:
            self.hovered_train_key, self.hovered_station_id = ht, hs
            self._redraw_map()

    def _on_sidebar_train_selected(self, key: str) -> None:
        self.selected_train_key, self.selected_station_id = key, None
        tr = self._find_train_by_key(key)
        if tr is not None:
            dl, do = get_display_latlon(tr.nearest_station_id) if tr.nearest_station_id in STATION_BY_ID else (tr.snapped_lat, tr.snapped_lon)
            self.viewport.center_lat, self.viewport.center_lon = (tr.snapped_lat + dl) * 0.5, (tr.snapped_lon + do) * 0.5
            if self.viewport.zoom < icfg.TREE_SELECT_MIN_ZOOM:
                self.viewport.zoom = icfg.TREE_SELECT_TARGET_ZOOM
        self._redraw_map()
        self._update_detail_card()

    def _tick_loop(self) -> None:
        """Main resilient tick loop: 16 ms in Smooth Mode, 1000 ms in Realtime Mode."""
        if self._closing:
            return
        t0 = time.monotonic()
        try:
            now = chicago_now()
            did_redraw = self._drain_results(now)
            nm = time.monotonic()
            if self.polling_active and not self._fetch_in_flight and nm >= self.next_poll_at:
                self._trigger_fetch(False)
            if self.trains:
                dt = max(0.0, nm - self._last_anim_mono)
                self._last_anim_mono = nm
                self._smooth_results = self._motion_ctrl.advance_by(dt, now)
                if self.smooth_mode and self._drag_state is None:
                    self._redraw_map(now=now)
                    did_redraw = True
            else:
                self._last_anim_mono = nm
            if (nm - self._last_ui_refresh_mono) >= icfg.UI_REFRESH_INTERVAL_SEC or not self.smooth_mode:
                self._last_ui_refresh_mono = nm
                self._update_telemetry_bar()
                if self.sidebar_panel.visible:
                    self._refresh_sidebar(now)
                    self._update_detail_card(now)
                if not did_redraw and not self.smooth_mode and self.trains and self._drag_state is None:
                    self._redraw_map(now=now)
        except tk.TclError:
            if not self._closing:
                _log.exception("Tk error in UI tick loop")
        except Exception:
            _log.exception("Unexpected error in UI tick loop")
        finally:
            if not self._closing:
                ms = max(1, cfg.SMOOTH_FRAME_TARGET_MS - int((time.monotonic() - t0) * 1000.0)) if self.smooth_mode else cfg.STATIC_TICK_INTERVAL_MS
                try:
                    self._tick_after_id = self.after(ms, self._tick_loop)
                except tk.TclError:
                    self._tick_after_id = None

    def _trigger_fetch(self, manual: bool = False) -> None:
        """Launch a single-flight background poll tagged with _mode_generation."""
        if self._fetch_in_flight:
            return
        if not self.simulation_mode and not self.api_client.credentials_path.exists():
            self.status_message = "credentials.py missing — add credentials.py to enable Live API, or click 'Switch to Simulation'."
            self.status_is_error = True
            self.next_poll_at = time.monotonic() + self.poll_interval
            return
        lock = self._sim_fetch_lock if self.simulation_mode else self._live_fetch_lock
        if not lock.acquire(blocking=False):
            return
        gen, nm = self._mode_generation, time.monotonic()
        self._in_flight_generation, self._last_poll_started_mono = gen, nm
        self.next_poll_at = max(nm + self.poll_interval, self._rate_limit_until_mono)
        client = self.sim_client if self.simulation_mode else self.api_client

        def worker() -> None:
            try:
                self._result_queue.put((gen, "ok", client.fetch_train_positions(wait_for_slot=False)))
            except RateLimitExceededError as exc:
                self._result_queue.put((gen, "ratelimit", exc))
            except CredentialsError as exc:
                self._result_queue.put((gen, "creds", exc))
            except CTAAPIError as exc:
                self._result_queue.put((gen, "apierr", exc))
            except Exception as exc:  # pragma: no cover
                self._result_queue.put((gen, "err", (exc, (type(exc), exc, exc.__traceback__))))
            finally:
                lock.release()

        try:
            threading.Thread(target=worker, daemon=True, name="cta-api-poll").start()
        except Exception:
            lock.release()
            self._in_flight_generation = None
            raise
        if manual:
            self.status_message, self.status_is_error = "Requesting updated train positions...", False

    def _drain_results(self, now: datetime | None = None) -> bool:
        """Consume worker queue results, discarding stale polls from prior Live/Sim modes."""
        did_redraw, cur_now = False, now or chicago_now()
        while True:
            try:
                gen, kind, payload = self._result_queue.get_nowait()
            except queue.Empty:
                break
            if gen != self._mode_generation:
                continue
            if self._in_flight_generation == gen:
                self._in_flight_generation = None
            if kind == "ok" and isinstance(payload, FetchResult):
                self.trains = payload.trains
                self._train_seg_cache.clear()
                obs = payload.response_timestamp or cur_now
                self.last_response_ts = obs
                self.movement_tracker.update(self.trains, obs)
                self._update_bunching_state(self.trains)
                self._motion_ctrl.sync_trains(self.trains, cur_now, False, movement_now=obs, observed_headings=self.movement_tracker.observed_headings())
                self._smooth_results = self._motion_ctrl.snapshot_results()
                sched = f", skipped {payload.skipped_scheduled_count} scheduled" if payload.skipped_scheduled_count > 0 else ""
                self.status_message = f"{'Simulated' if self.simulation_mode else 'Live'} update at {obs:%H:%M:%S}: {len(self.trains)} live trains across all 8 lines (1 API transaction{sched})."
                self.status_is_error = False
                if not self.smooth_mode:
                    self._redraw_map(now=cur_now)
                    did_redraw = True
                if self.sidebar_panel.visible:
                    self._refresh_sidebar(cur_now)
                    self._update_detail_card(cur_now)
            elif kind == "ratelimit" and isinstance(payload, RateLimitExceededError):
                self._rate_limit_until_mono = max(self._rate_limit_until_mono, time.monotonic() + max(1.0, payload.retry_after_seconds))
                self.next_poll_at = max(self.next_poll_at, self._rate_limit_until_mono)
                self.status_message, self.status_is_error = f"Rate limit guard blocked request: {payload}", True
                _log.warning("Rate limit guard blocked request: %s", payload)
            elif kind in ("creds", "apierr"):
                self.status_message, self.status_is_error = (str(payload) if kind == "creds" else f"CTA API Error: {payload}"), True
                _log.error("%s: %s", "Credentials error" if kind == "creds" else "CTA API error", payload)
            elif kind not in ("ok", "ratelimit"):
                err, ei = payload if (isinstance(payload, tuple) and len(payload) == 2) else (payload, None)
                self.status_message, self.status_is_error = f"Unexpected error: {err}", True
                _log.error("Unexpected background fetch error: %s", err, exc_info=ei)
        return did_redraw

    def _update_telemetry_bar(self) -> None:
        snap = (self.sim_rate_limiter if self.simulation_mode else self.rate_limiter).snapshot()
        sw = f"Next poll: {max(0, int(round(self.next_poll_at - time.monotonic())))}s" if self.polling_active else "PAUSED"
        txt = f"Rate Limit  1m: {snap.tx_last_minute}/{snap.max_per_minute}  |  Day: {snap.tx_today}/{snap.max_per_day:,}  |  {sw}"
        if txt != self._last_telemetry_text:
            self.telemetry_lbl.configure(text=txt)
            self._last_telemetry_text = txt
        ss = (self.status_message, cfg.COLOR_STATUS_ERROR_FG if self.status_is_error else cfg.COLOR_TEXT_LABEL,
              cfg.COLOR_STATUS_ERROR_BG if self.status_is_error else cfg.COLOR_BORDER)
        if ss != self._last_status_render:
            self.status_lbl.configure(text=ss[0], fg=ss[1], bg=ss[2])
            self._last_status_render = ss

    def _sort_by_column(self, col: str) -> None:
        self.sidebar_panel.sort_by_column(col)

    def _refresh_sidebar(self, now: datetime | None = None) -> None:
        self.sidebar_panel.refresh(self.trains, set(self._visible_routes_tuple()), self.movement_tracker.last_moved_ts, now or chicago_now())

    def _update_detail_card(self, now: datetime | None = None) -> None:
        cn = now or chicago_now()
        k = self.selected_train_key
        self.sidebar_panel.update_detail_card(
            k, self._find_train_by_key(k), self.last_response_ts,
            self.movement_tracker.format_last_moved(k, cn) if k else "N/A",
            self.smooth_mode, self._smooth_results.get(k) if k else None, cn,
        )

    def _update_hint_label(self, txt: str) -> None:
        if txt != self._last_hint_text:
            self.hint_lbl.configure(text=txt)
            self._last_hint_text = txt

    def _redraw_map(self, force_static: bool = False, now: datetime | None = None) -> None:
        vr = self._visible_routes_tuple()
        self.renderer.redraw(RenderState(
            vr, set(vr), self.station_label_mode.get(), self.trains, self._find_train_by_key(self.selected_train_key),
            self.selected_train_key, self.hovered_train_key, self.hovered_station_id, self.pinned_station_ids,
            self.smooth_mode, self._smooth_results, self.show_bunching, list(self.bunching_tracker.active_edges.values()),
            self._get_cached_seg_match, self.movement_tracker.last_moved_ts, now or chicago_now(),
            self.selected_station_id, self._update_hint_label,
        ), force_static=force_static)


def enable_high_dpi() -> None:
    for fn in (lambda: ctypes.windll.shcore.SetProcessDpiAwareness(1), lambda: ctypes.windll.user32.SetProcessDPIAware()):
        try:
            fn()
            return
        except Exception:
            pass


def main() -> None:
    enable_high_dpi()
    ap = argparse.ArgumentParser(description=cfg.APP_TITLE)
    ap.add_argument("--simulate", action="store_true", help="Start in Simulation Mode (no credentials.py needed).")
    ap.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS, help="Polling interval (s, >= 2.0).")
    ap.add_argument("--verbose", action="store_true", help="Enable DEBUG logging.")
    ap.add_argument("--log-file", type=Path, default=None, help="Optional rotating log file (keys redacted).")
    args = ap.parse_args()
    configure_logging(verbose=args.verbose, log_file=args.log_file)
    CTAMapApp(start_simulated=args.simulate, poll_interval_seconds=args.poll_seconds).mainloop()


if __name__ == "__main__":
    main()
