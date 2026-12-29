"""Centralized adjustable configuration variables for the Chicago CTA 'L' Active Train Map.

Every tweakable threshold, color, sizing scale, animation constant, layout parameter,
and simulator default across the codebase lives in this single file so adjustments
remain consistent everywhere.

IMPORTANT SECURITY & QUOTA SEPARATION:
- API credentials (``CTA_API_KEY``) live ONLY in gitignored ``credentials.py``
  (loaded dynamically by ``cta_api.py``). NEVER store secrets here.
- Hard API transaction calls, endpoint URLs (``CTA_POSITIONS_URL``), HTTP transport,
  minimum safe poll interval, and non-negotiable API rate-limit caps
  (``MAX_TX_PER_MINUTE = 30``, ``MAX_TX_PER_DAY = 50_000``, ``WINDOW_SECONDS = 60.0``)
  live strictly in ``cta_rate_limiter.py`` and ``cta_api.py`` and are intentionally
  kept SEPARATE from this tweakable configuration file.

Each variable below is labeled with:
- **What** it controls (including units).
- **Where** (modules / functions) it affects.
"""

from __future__ import annotations

import math
from typing import Dict, Tuple


# =============================================================================
# 1. SPATIAL DEFINITIONS, MAP BOUNDS & GEOGRAPHIC CONSTANTS
# =============================================================================

# What:  Central Chicago latitude (degrees) used for local equirectangular lon scaling.
# Where: cta_geometry.py (track snapping/matching), cta_map_app.py (projection & bunching order).
CHICAGO_CENTER_LAT: float = 41.88
CHICAGO_COS_LAT: float = math.cos(math.radians(CHICAGO_CENTER_LAT))

# What:  Mean Earth radius (statute miles) for Haversine great-circle distance math.
# Where: cta_geometry.py (haversine_miles).
EARTH_RADIUS_MILES: float = 3958.7613

# What:  Distance radius (statute miles) defining when a train is considered "at" a station.
# Where: cta_geometry.py (re-exported via cta_data.py), cta_motion.py (Rule 1 station gate),
#        cta_map_app.py (find_bunched_edge_details node adjacency & double-count guard).
AT_STATION_MILES: float = 0.02

# What:  Minimum GPS coordinate delta (degrees, ~1 m) treated as real train movement.
# Where: cta_geometry.py (re-exported via cta_data.py), cta_map_app.py (_update_train_movement),
#        cta_motion.py (sync_trains movement detection for Rule 1 & Rule 2).
MOVEMENT_EPS_DEG: float = 1e-5

# What:  Bounding box (degrees) framing the full CTA rail network at zoom = 1.0.
# Where: cta_network.py (re-exported via cta_data.py), cta_map_app.py (_base_scale_for, _fit_map_to_network, grid).
MAP_LAT_MIN: float = 41.705
MAP_LAT_MAX: float = 42.088
MAP_LON_MIN: float = -87.925
MAP_LON_MAX: float = -87.585

# What:  Center coordinates (degrees) of the elevated Loop box for outward lane normals.
# Where: cta_network.py (re-exported via cta_data.py), cta_geometry.py (compute_corridor_lanes).
LOOP_CENTER_LAT: float = 41.8809
LOOP_CENTER_LON: float = -87.6282

# What:  Valid Chicago-area lat/lon bounds checked during static network validation.
# Where: cta_geometry.py (validate_map_data).
VALIDATION_LAT_MIN: float = 41.65
VALIDATION_LAT_MAX: float = 42.15
VALIDATION_LON_MIN: float = -88.0
VALIDATION_LON_MAX: float = -87.5

# What:  Maximum allowed schematic display drift (degrees) from real WGS84 station GPS.
# Where: test_cta_app.py (test_display_coords_stay_near_gps_and_tracks_straightened).
MAX_DISPLAY_COORD_DRIFT_DEG: float = 0.015


# =============================================================================
# 2. STATUS THRESHOLDS & COLOR PALETTE
# =============================================================================

# What:  Projected arrival threshold (seconds) at or below which a train is marked "Due".
# Where: cta_api.py (format_arrival_countdown), cta_map_app.py (_is_train_due),
#        cta_widgets.py (build_sidebar_key_table legend copy).
DUE_THRESHOLD_SECONDS: float = 30.0

# What:  Last-moved age thresholds (seconds) separating Fresh (< 45s), Aging (45-89s), Stale (>= 90s).
# Where: cta_map_app.py (_age_color, _classify_train_tag), cta_widgets.py (build_sidebar_key_table legend copy).
AGE_AGING_SECONDS: int = 45
AGE_STALE_SECONDS: int = 90

# What:  Seconds threshold at which the zoomed in-dot age counter switches from seconds to "Xm".
# Where: cta_map_app.py (format_center_age_counter).
CENTER_COUNTER_MAX_SECONDS: int = 1000

# What:  Consistent status indicator hex colors across map rings, direction arrows, sidebar rows, and keys.
# Where: cta_widgets.py (build_map_key_bar, build_sidebar_key_table), cta_map_app.py (_age_color, _ring_style,
#        _draw_bunching_highlights, Treeview tag_configure).
COLOR_FRESH: str = "#15803D"             # Green  (moved < AGE_AGING_SECONDS)
COLOR_AGING: str = "#CA8A04"             # Yellow (moved AGE_AGING_SECONDS .. AGE_STALE_SECONDS - 1)
COLOR_STALE: str = "#DC2626"             # Red    (moved >= AGE_STALE_SECONDS)
COLOR_DELAYED: str = "#7E22CE"           # Purple (isDly = 1)
COLOR_HOLDING: str = "#D97706"           # Amber  (Smooth Mode: holding at unverified station gate)
COLOR_BUNCHING: str = "#EFFF00"          # Neon yellow (Bunching: 2+ same-direction trains on edge)
COLOR_BUNCHING_ACTIVE_BG: str = "#D9EB00"  # Active press background for Bunching toolbar toggle
COLOR_NEAREST_STATION_RING: str = "#0EA5E9"  # Blue dashed ring around selected train's nearest station
COLOR_NEXT_STATION_RING: str = "#16A34A"     # Green dashed ring around selected train's next station

# What:  Clean white-background map & desktop UI surface colors (do NOT revert to beige printed-map theme).
# Where: cta_map_app.py (_build_ui, _draw_background_and_water, _draw_station_nodes, _draw_station_labels,
#        _draw_loop_transfer_links, _draw_train_callout), cta_widgets.py, cta_labels.py.
COLOR_MAP_BG: str = "#FFFFFF"
COLOR_UI_BG: str = "#F8FAFC"
COLOR_HEADER_BG: str = "#0F172A"
COLOR_HEADER_FG: str = "#FFFFFF"
COLOR_TELEMETRY_FG: str = "#CBD5E1"
COLOR_BORDER: str = "#E2E8F0"
COLOR_SASH: str = "#CBD5E1"
COLOR_TEXT_PRIMARY: str = "#0F172A"
COLOR_TEXT_SECONDARY: str = "#334155"
COLOR_TEXT_MUTED: str = "#64748B"
COLOR_TEXT_SUBTLE: str = "#475569"
COLOR_TEXT_LABEL: str = "#1E293B"
COLOR_BTN_BG: str = "#F1F5F9"
COLOR_BTN_PRIMARY_BG: str = "#1D4ED8"
COLOR_BTN_PRIMARY_ACTIVE_BG: str = "#1E40AF"
COLOR_SMOOTH_ON_BG: str = "#0284C7"
COLOR_SMOOTH_ON_ACTIVE_BG: str = "#0369A1"
COLOR_MODE_SIM_BADGE_BG: str = "#F59E0B"
COLOR_MODE_SIM_BTN_BG: str = "#059669"
COLOR_MODE_LIVE_BADGE_BG: str = "#16A34A"
COLOR_MODE_LIVE_BTN_BG: str = "#D97706"
COLOR_STATUS_ERROR_FG: str = "#B91C1C"
COLOR_STATUS_ERROR_BG: str = "#FEE2E2"
COLOR_GRID_LINE: str = "#F3F4F6"
COLOR_LAKE_FILL: str = "#EAF4FB"
COLOR_LAKE_OUTLINE: str = "#BCDDF4"
COLOR_RIVER_LINE: str = "#D5EAF7"
COLOR_GEO_LABEL_LAND: str = "#94A3B8"
COLOR_GEO_LABEL_LAKE: str = "#64A3C8"
COLOR_LEADER_LINE: str = "#94A3B8"
COLOR_YELLOW_TRACK_OUTLINE: str = "#9A7B00"
COLOR_YELLOW_SWATCH_OUTLINE: str = "#713F12"
COLOR_TRANSFER_PEDWAY: str = "#64748B"

# What:  Official CTA brand hex fill & contrasting text colors per route code.
# Where: cta_network.py (CTA_LINES construction), cta_widgets.py (map key sample glyphs).
LINE_BRAND_COLORS: Dict[str, Tuple[str, str]] = {
    "red": ("#C60C30", "#FFFFFF"),
    "blue": ("#00A1DE", "#FFFFFF"),
    "brn": ("#62361B", "#FFFFFF"),
    "g": ("#009B3A", "#FFFFFF"),
    "org": ("#F9461C", "#FFFFFF"),
    "p": ("#522398", "#FFFFFF"),
    "pink": ("#E27EA6", "#1F2937"),
    "y": ("#F9E300", "#1F2937"),
}

# What:  High-contrast readable text tints for color-coded multi-station labels on white.
# Where: cta_network.py (LINE_LABEL_TEXT_COLOR, readable_label_color), cta_labels.py.
LINE_LABEL_TEXT_COLOR: Dict[str, str] = {
    "red": "#A80826",
    "blue": "#0077A8",
    "brn": "#5A3017",
    "g": "#007A2E",
    "org": "#C9330F",
    "p": "#4B1F8C",
    "pink": "#B0386B",
    "y": "#8A6D00",
}


# =============================================================================
# 3. CORRIDOR GEOMETRY & TRACK RENDERING
# =============================================================================

# What:  Z-order from bottom to top when stroking CTA track lines on the map canvas.
# Where: cta_map_app.py (_draw_track_lanes).
TRACK_DRAW_ORDER: Tuple[str, ...] = ("blue", "red", "y", "brn", "p", "g", "org", "pink")

# What:  Default perpendicular spacing (px) between parallel shared-corridor lanes.
# Where: cta_geometry.py (compute_corridor_lanes default parameter).
DEFAULT_LANE_GAP_PX: float = 5.5

# What:  Dynamic track stroke width (px) formula across zoom levels:
#        clamp(LINE_WIDTH_MIN, LINE_WIDTH_MAX, round(BASE + SLOPE * min(ZOOM_CAP, zoom))).
# Where: cta_map_app.py (_draw_static_map_layer).
LINE_WIDTH_MIN: int = 3
LINE_WIDTH_MAX: int = 6
LINE_WIDTH_BASE: float = 3.0
LINE_WIDTH_ZOOM_SLOPE: float = 0.42
LINE_WIDTH_ZOOM_CAP: float = 6.0

# What:  Extra pixel padding added to line_width to compute parallel lane_gap_px at low vs high zoom.
# Where: cta_map_app.py (_draw_static_map_layer).
LANE_GAP_LOW_ZOOM_PAD_PX: float = 1.5
LANE_GAP_HIGH_ZOOM_PAD_PX: float = 2.1
LANE_GAP_ZOOM_THRESHOLD: float = 3.0

# What:  Concentric rounded-corner arc parameters (px and tessellation steps).
# Where: cta_map_app.py (_draw_static_map_layer), cta_geometry.py (compute_corridor_lanes, round_polyline_corners).
CORNER_RADIUS_MIN_PX: float = 7.0
CORNER_RADIUS_MAX_PX: float = 26.0
CORNER_RADIUS_BASE_PX: float = 8.0
CORNER_RADIUS_ZOOM_SLOPE: float = 2.5
CORNER_RADIUS_DEFAULT_GAP_MULT: float = 2.6
CORNER_ARC_STEPS: int = 6
LOOP_CORNER_MIN_GAP_MULT: float = 2.3
LOOP_CORNER_RADIUS_CAP_PX: float = 24.0
OUTER_CORNER_RADIUS_SCALE: float = 0.85
OUTER_CORNER_RADIUS_CAP_PX: float = 18.0
OUTER_CORNER_OFFSET_SCALE: float = 0.7
MIN_CORNER_RADIUS_PX: float = 4.0
LOOP_CORNER_MAX_TRIM_FRAC: float = 0.68
OUTER_CORNER_MAX_TRIM_FRAC: float = 0.45
MIN_CORNER_TRIM_PX: float = 2.0

# What:  Line-intersection miter clamp limits (px) and shallow-angle cutoff for parallel lane corners.
# Where: cta_geometry.py (_intersect_lines, compute_corridor_lanes).
DEFAULT_MAX_MITER_PX: float = 28.0
MITER_MIN_SIN_ANGLE: float = 0.28
NODE_MITER_MIN_PX: float = 18.0
NODE_MITER_GAP_MULT: float = 4.5
BLUE_CL_MITER_MIN_PX: float = 120.0
BLUE_CL_MITER_GAP_MULT: float = 14.0

# What:  Minimum ahead projection (px) preventing Y-merge stem foldback at low zoom.
# Where: cta_geometry.py (_apply_y_merge_anti_foldback).
Y_MERGE_MIN_AHEAD_PX: float = 6.0
Y_MERGE_MIN_AHEAD_GAP_MULT: float = 1.4

# What:  Coordinate grid spacing (degrees) drawn lightly on the white map canvas.
# Where: cta_map_app.py (_draw_background_and_water).
GRID_STEP_DEG: float = 0.05

# What:  Minimum zoom and segment lengths (px) controlling one-way Loop chevron arrows.
# Where: cta_map_app.py (_draw_static_map_layer, _draw_loop_direction_arrows).
LOOP_ARROWS_MIN_ZOOM: float = 2.8
LOOP_ARROW_MIN_SEG_LEN_PX: float = 18.0
LOOP_ARROW_DOUBLE_SEG_LEN_PX: float = 78.0


# =============================================================================
# 4. TRAIN MARKERS, BUNCHING VISUALS & STATION NODES
# =============================================================================

# What:  Minimum map zoom level at which centered last-moved age counters appear inside train dots.
# Where: cta_map_app.py (_draw_train_marker), test_cta_app.py.
TRAIN_COUNTER_MIN_ZOOM: float = 2.2

# What:  Size multipliers for active train circles (+25%), overlapping half-circles (+50%),
#        and G/Y/R last-moved-age direction arrows (+50%).
# Where: cta_map_app.py (compute_train_radius, _draw_train_marker, _draw_train_callout), test_cta_app.py.
TRAIN_SIZE_SCALE: float = 1.25
HALF_CIRCLE_SIZE_SCALE: float = 1.50
ARROW_SIZE_SCALE: float = 1.50

# What:  Base unscaled train dot radius (px) clamped from line_width before applying TRAIN_SIZE_SCALE.
# Where: cta_map_app.py (compute_train_radius).
TRAIN_BASE_RADIUS_MIN_PX: float = 6.2
TRAIN_BASE_RADIUS_MAX_PX: float = 9.5
TRAIN_BASE_RADIUS_LW_MULT: float = 1.42
TRAIN_BASE_RADIUS_OFFSET_PX: float = 1.8

# What:  Extra radius (px) added to hovered or selected train markers.
# Where: cta_map_app.py (_draw_dynamic_train_layer).
TRAIN_HIGHLIGHT_RADIUS_BONUS_PX: float = 2.5

# What:  Pixel margin added to circle radii when detecting overlapping same-line trains.
# Where: cta_map_app.py (find_overlapping_same_line_indices).
TRAIN_OVERLAP_TOUCH_MARGIN_PX: float = 1.0

# What:  Mouse hit-test padding (px) for clicking/hovering train markers and station nodes.
# Where: cta_map_app.py (_find_train_at, _find_station_at).
TRAIN_HIT_MIN_RADIUS_PX: float = 12.0
TRAIN_HIT_EXTRA_PAD_PX: float = 5.0
STATION_HIT_PAD_PX: float = 5.0

# What:  Station node circle radius bounds (px) and terminal bonus.
# Where: cta_map_app.py (_draw_station_nodes).
STATION_NODE_RADIUS_MIN_PX: float = 2.8
STATION_NODE_RADIUS_MAX_PX: float = 5.4
STATION_NODE_RADIUS_LW_MULT: float = 0.78
TERMINAL_NODE_RADIUS_BONUS_PX: float = 1.3

# What:  Bunching neon-yellow edge stroke widths (extra px over line_width) and pointer arrow dimensions.
# Where: cta_map_app.py (_draw_bunching_highlights).
BUNCHING_RIM_EXTRA_WIDTH_PX: int = 12
BUNCHING_FILL_EXTRA_WIDTH_PX: int = 10
BUNCHING_HALO_EXTRA_WIDTH_PX: int = 2
BUNCHING_ARROW_TIP_OFFSET_PX: float = 6.0
BUNCHING_ARROW_LENGTH_PX: float = 22.0
BUNCHING_ARROW_OUTLINE_WIDTH_PX: float = 5.0
BUNCHING_ARROW_FILL_WIDTH_PX: float = 2.8


# =============================================================================
# 5. SMOOTH MODE KINEMATICS ENGINE
# =============================================================================

# What:  Linear acceleration / deceleration ramp (mph per second; ~0 -> 28 mph in 10s).
# Where: cta_motion.py (SmoothMotionController.step_all, sync_trains), test_cta_app.py.
MAX_ACCEL_MPH_PER_SEC: float = 2.8

# What:  Nominal, maximum catch-up, and minimum ETA-padding cruising speeds (mph).
# Where: cta_motion.py (SmoothMotionController._compute_target_cruise_mps, step_all, sync_trains), test_cta_app.py.
NORMAL_CRUISE_MPH: float = 32.0
MAX_TOP_SPEED_MPH: float = 55.0
MIN_CRUISE_MPH: float = 12.0

# What:  Speed scaling multipliers when a train carries isDly=1 (delayed) or initializes mid-edge.
# Where: cta_motion.py (SmoothMotionController._compute_target_cruise_mps, sync_trains).
DELAYED_CRUISE_FACTOR: float = 0.45
DELAYED_MIN_CRUISE_FACTOR: float = 0.55
DELAYED_EXPIRED_ETA_MIN_MPH: float = 24.0
INIT_SPEED_FRACTION: float = 0.6

# What:  Gate braking snap tolerance (~1 ft, miles), max frame dt clamp (s), and teleport hard-reset gap (mi).
# Where: cta_motion.py (SmoothMotionController.step_all, sync_trains, _compute_anti_pass_ceilings), test_cta_app.py.
STATION_STOP_EPS_MILES: float = 0.0002
MAX_DT_SECONDS: float = 0.25
HARD_RESET_GAP_MILES: float = 3.5

# What:  Rule 2 anti-pass lead cap (miles) ahead of a faster-updating chasing train, rolling comparison
#        window (seconds), and closing-from-behind tolerance (miles).
# Where: cta_motion.py (SmoothMotionController._compute_anti_pass_ceilings, sync_trains), test_cta_app.py.
LEAD_PASS_BUFFER_MILES: float = 0.05
MOVE_WINDOW_SECONDS: float = 180.0
ANTI_PASS_BEHIND_EPS_MILES: float = 0.02

# What:  Internal kinematic braking envelope, ETA pacing, and bidirectional delta-to-zero trim tuning.
# Where: cta_motion.py (SmoothMotionController._compute_target_cruise_mps, step_all, _build_track_geometries).
BRAKE_SAFETY_FACTOR: float = 0.88         # Decel safety margin to reach 0 mph cleanly at gate_s
ETA_BUFFER_FACTOR: float = 1.15           # Slight buffer above raw ETA speed to stay ahead of poll lag
DELTA_DEADBAND_MILES: float = 0.005       # Deadband around 0.00 mi offset vs last true GPS
CATCHUP_HORIZON_SEC: float = 8.0          # Horizon (s) for closing lag behind true GPS
TRIM_HORIZON_SEC: float = 10.0            # Horizon (s) for trimming lead ahead of true GPS
TRIM_SOFT_LEAD_MILES: float = 0.12        # Lead (mi) where soft-floor speed trim engages
TRIM_FAR_LEAD_MILES: float = 0.25         # Lead (mi) where deeper gentle-creep floor engages
TRIM_SOFT_FLOOR_NEAR_FACTOR: float = 0.75 # Floor fraction of MIN_CRUISE_MPH for moderate lead
TRIM_SOFT_FLOOR_FAR_FACTOR: float = 0.50  # Floor fraction of MIN_CRUISE_MPH for far lead (~6 mph)
TRIM_GENTLE_ETA_THRESHOLD_SEC: float = 45.0  # Remaining ETA (s) above which gentle trim applies
ETA_EXPIRED_DELTA_FAST_MAX_MILES: float = 0.05  # Max ahead delta (mi) for fast gate approach after ETA expiry
ETA_CATCHUP_DELTA_MAX_MILES: float = 0.12       # Max ahead delta (mi) allowing ETA catch-up boost
ETA_SPEED_HYSTERESIS_MPH: float = 2.0           # Margin (mph) around base_mph for ETA catch-up/padding
MIN_TRACK_EDGE_MILES: float = 0.01              # Floor distance (mi) per edge in TrackSegmentGeometry


# =============================================================================
# 6. STATION LABEL & OBSTACLE-FREE CALLOUT LAYOUT SOLVER
# =============================================================================

# What:  Maximum leader-line reach (px) and minimum displacement (px) before drawing a leader line.
# Where: cta_labels.py (compute_station_label_layout, _build_collision_grids), cta_map_app.py (_draw_station_labels).
MAX_LEADER_REACH_PX: float = 42.0
LEADER_MIN_DISP_PX: float = 14.0

# What:  Spatial grid cell bit-shift (6 -> 64 px cells) and viewport culling margins (px).
# Where: cta_labels.py (_build_collision_grids, compute_station_label_layout).
SPATIAL_GRID_CELL_SHIFT: int = 6
LABEL_VIEWPORT_MARGIN_PAD_PX: float = 120.0
LABEL_VIEWPORT_EDGE_PAD_PX: float = 3.0

# What:  Progressive zoom thresholds and intermediate spacing (px) for Stations = "Auto" mode.
# Where: cta_labels.py (select_labeled_stations).
AUTO_LABEL_ZOOM_TERMINALS_ONLY: float = 1.5
AUTO_LABEL_ZOOM_TRANSFERS: float = 2.6
AUTO_LABEL_ZOOM_ALL: float = 4.5
AUTO_LABEL_CORRIDOR_MIN_SPACING_PX: float = 45.0

# What:  Disjoint different-line station clustering radii (px) across zoom tiers.
# Where: cta_labels.py (compute_station_label_layout, cluster_close_disjoint_stations).
CLUSTER_RADIUS_LOW_ZOOM_PX: float = 16.0
CLUSTER_RADIUS_MID_ZOOM_PX: float = 14.0
CLUSTER_RADIUS_HIGH_ZOOM_PX: float = 12.0
CLUSTER_ZOOM_MID: float = 3.0
CLUSTER_ZOOM_HIGH: float = 6.0

# What:  Station label font sizes (pt), E/W rotation angle (deg), and track/node clearance formulas (px).
# Where: cta_labels.py (compute_station_label_layout), cta_map_app.py (_draw_train_callout).
LABEL_FONT_ALL_SMALL_ZOOM: float = 1.8
LABEL_FONT_SIZE_COMPACT: int = 6
LABEL_FONT_SIZE_REGULAR: int = 7
LABEL_FONT_SIZE_MAJOR: int = 8
LABEL_ROTATION_ANGLE_DEG: float = 45.0
TRACK_CLEARANCE_MIN_PX: float = 4.0
TRACK_CLEARANCE_LW_MULT: float = 0.85
TRACK_CLEARANCE_OFFSET_PX: float = 2.0
LABEL_PAD_GAP_MIN_PX: float = 7.0
LABEL_PAD_GAP_OFFSET_PX: float = 2.0

# What:  Obstacle-free floating train callout search rings (px), penalties, and padding.
# Where: cta_labels.py (choose_callout_box), cta_map_app.py (_draw_train_callout).
CALLOUT_DEFAULT_TRACK_PAD_PX: float = 4.0
CALLOUT_VIEWPORT_MARGIN_PX: float = 6.0
CALLOUT_TRACK_HIT_PENALTY: float = 450.0
CALLOUT_DIST_WEIGHT: float = 0.05
CALLOUT_SEARCH_GAPS_PX: Tuple[float, ...] = (
    20.0, 38.0, 62.0, 92.0, 130.0, 175.0, 225.0, 285.0, 355.0,
)
CALLOUT_LEADER_MIN_DIST_PX: float = 6.0
CALLOUT_TRAIN_OBSTACLE_PAD_PX: float = 8.0


# =============================================================================
# 7. DESKTOP WINDOW, VIEWPORT, ZOOM, SIDEBAR & FRAME TIMING
# =============================================================================

# What:  Window title, font families, initial/minimum dimensions (px), and sidebar/popup sizes.
# Where: cta_map_app.py (CTAMapApp.__init__, _build_ui, _toggle_sidebar, _open_bunching_log), cta_widgets.py.
APP_TITLE: str = "Chicago CTA 'L' Active Train Map"
UI_FONT_FAMILY: str = "Segoe UI"
TELEMETRY_FONT_FAMILY: str = "Consolas"
WINDOW_DEFAULT_GEOMETRY: str = "1440x880"
WINDOW_MIN_WIDTH: int = 1080
WINDOW_MIN_HEIGHT: int = 680
CANVAS_DEFAULT_WIDTH: int = 860
CANVAS_DEFAULT_HEIGHT: int = 680
CANVAS_MIN_WIDTH: int = 620
SIDEBAR_DEFAULT_WIDTH: int = 520
SIDEBAR_MIN_WIDTH: int = 400
BUNCHING_LOG_GEOMETRY: str = "620x460"

# What:  Active Trains Treeview column headers and default pixel widths.
# Where: cta_map_app.py (_build_ui).
SIDEBAR_TREE_COLUMNS: Dict[str, Tuple[str, int]] = {
    "run": ("Run", 46),
    "line": ("Line", 50),
    "dir": ("Direction / Dest", 100),
    "nearest": ("Nearest Sta", 90),
    "next_arr": ("Next Sta & ETA", 132),
    "due": ("Due", 42),
    "age": ("Age", 60),
}

# What:  Map viewport padding (px), zoom bounds/step factors, preset Loop focus, and click-vs-drag threshold.
# Where: cta_map_app.py (_base_scale_for, _focus_loop, _zoom_by, _on_mouse_up, _on_mouse_wheel,
#        _on_tree_select, _focus_bunched_edge, _focus_train_pair).
MAP_FIT_PAD_X_PX: int = 80
MAP_FIT_PAD_Y_PX: int = 70
ZOOM_MIN: float = 0.75
ZOOM_MAX: float = 28.0
ZOOM_BUTTON_IN_FACTOR: float = 1.25
ZOOM_BUTTON_OUT_FACTOR: float = 0.8
ZOOM_WHEEL_FACTOR: float = 1.2
ZOOM_WHEEL_LINUX_FACTOR: float = 1.15
LOOP_FOCUS_LAT: float = 41.8798
LOOP_FOCUS_LON: float = -87.6298
LOOP_FOCUS_ZOOM: float = 7.6
TREE_SELECT_MIN_ZOOM: float = 2.2
TREE_SELECT_TARGET_ZOOM: float = 2.6
BUNCHING_FOCUS_MIN_ZOOM: float = 4.5
BUNCHING_FOCUS_TARGET_ZOOM: float = 5.0
DRAG_CLICK_TOLERANCE_PX: int = 5

# What:  Client-side UI timer intervals (ms / s) for startup fit, Smooth Mode 60 fps loop, and 1 Hz UI updates.
#        (Does NOT alter CTA API rate-limiting or hard quota enforcement.)
# Where: cta_map_app.py (CTAMapApp.__init__, _toggle_smooth_mode, _tick_loop).
INITIAL_FIT_DELAY_MS: int = 150
INITIAL_TICK_DELAY_MS: int = 200
INITIAL_POLL_DELAY_SEC: float = 0.2
SMOOTH_FRAME_TARGET_MS: int = 16
STATIC_TICK_INTERVAL_MS: int = 1000
UI_REFRESH_INTERVAL_SEC: float = 1.0


# =============================================================================
# 8. SIMULATION MODE DEFAULTS (LOCAL MOCK PAYLOADS ONLY)
# =============================================================================

# What:  Default RNG seed, fleet size per line, and starting run numbers for Simulation Mode.
# Where: cta_simulator.py (CTATrainSimulator.__init__).
SIM_DEFAULT_SEED: int = 42
SIM_DEFAULT_TRAINS_PER_LINE: Dict[str, int] = {
    "red": 10,
    "blue": 10,
    "brn": 6,
    "g": 7,
    "org": 5,
    "p": 5,
    "pink": 5,
    "y": 2,
}
SIM_RUN_START_BY_LINE: Dict[str, int] = {
    "red": 801,
    "blue": 101,
    "brn": 401,
    "g": 601,
    "org": 701,
    "p": 501,
    "pink": 301,
    "y": 901,
}

# What:  Simulated train kinematics, delay slowdown, approaching ETA, and prdt refresh stagger ranges.
# Where: cta_simulator.py (_SIM_EDGES, CTATrainSimulator.__init__, advance, build_ctatt_payload).
SIM_MIN_EDGE_MILES: float = 0.05
SIM_INIT_PROGRESS_MIN: float = 0.05
SIM_INIT_PROGRESS_MAX: float = 0.9
SIM_SPEED_MPH_MIN: float = 22.0
SIM_SPEED_MPH_MAX: float = 34.0
SIM_DELAYED_SPEED_FACTOR: float = 0.25
SIM_DELAYED_ETA_SPEED_FACTOR: float = 0.45
SIM_MIN_ETA_SPEED_MPH: float = 5.0
SIM_MIN_ETA_SECONDS: int = 10
SIM_APPROACHING_ETA_SECONDS: int = 35
SIM_INIT_STALE_MIN_SEC: int = 3
SIM_INIT_STALE_MAX_SEC: int = 35
SIM_INIT_REFRESH_MIN_SEC: float = 11.0
SIM_INIT_REFRESH_MAX_SEC: float = 26.0
SIM_NEXT_REFRESH_MIN_SEC: float = 12.0
SIM_NEXT_REFRESH_MAX_SEC: float = 28.0
