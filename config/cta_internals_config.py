"""Low-level engine, geometry, layout, and rendering constants for the CTA Train Map.

Holds internal algorithm tuning knobs (arc tessellation, miter limits, spatial grid
shift, braking safety margins, pixel hit pads, and simulator bounds) separated from
the high-level user-facing settings in ``cta_config.py``.

IMPORTANT SECURITY & QUOTA SEPARATION:
- API credentials (``CTA_API_KEY``) live ONLY in gitignored ``credentials.py``.
- Hard API transaction calls, endpoint URLs, HTTP transport, and non-negotiable
  API rate-limit caps (``MAX_TX_PER_MINUTE = 30``, ``MAX_TX_PER_DAY = 50_000``)
  live strictly in ``cta_rate_limiter.py`` and ``cta_api.py``.

Each variable below is labeled with:
- **What** it controls (including units).
- **Where** (modules / functions) it affects.
"""

from __future__ import annotations

import math
from typing import Tuple


# =============================================================================
# 1. GEOGRAPHIC PROJECTION & VALIDATION MATH
# =============================================================================

# What:  Central Chicago latitude (degrees) & cosine factor for local equirectangular lon scaling.
# Where: cta_geometry.py (track snapping/matching), cta_renderer.py (MapViewport), cta_bunching.py.
CHICAGO_CENTER_LAT: float = 41.88
CHICAGO_COS_LAT: float = math.cos(math.radians(CHICAGO_CENTER_LAT))

# What:  Mean Earth radius (statute miles) for Haversine great-circle distance calculations.
# Where: cta_geometry.py (haversine_miles).
EARTH_RADIUS_MILES: float = 3958.7613

# What:  Valid Chicago-area lat/lon bounds checked during static network validation.
# Where: cta_geometry.py (validate_map_data).
VALIDATION_LAT_MIN: float = 41.65
VALIDATION_LAT_MAX: float = 42.15
VALIDATION_LON_MIN: float = -88.0
VALIDATION_LON_MAX: float = -87.5

# What:  Maximum allowed schematic display drift (degrees) from real WGS84 station GPS.
# Where: tests/test_geometry_and_labels.py (display coordinate fidelity check).
MAX_DISPLAY_COORD_DRIFT_DEG: float = 0.015


# =============================================================================
# 2. CORRIDOR GEOMETRY, ROUNDED CORNERS & TRACK RENDERING
# =============================================================================

# What:  Z-order from bottom to top when stroking CTA track lines on the map canvas.
# Where: cta_renderer.py (MapCanvasRenderer._draw_track_lanes).
TRACK_DRAW_ORDER: Tuple[str, ...] = ("blue", "red", "y", "brn", "p", "g", "org", "pink")

# What:  Default perpendicular spacing (px) between parallel shared-corridor lanes.
# Where: cta_geometry.py (compute_corridor_lanes default parameter).
DEFAULT_LANE_GAP_PX: float = 5.5

# What:  Dynamic track stroke width (px) formula across zoom levels:
#        clamp(LINE_WIDTH_MIN, LINE_WIDTH_MAX, round(BASE + SLOPE * min(ZOOM_CAP, zoom))).
# Where: cta_renderer.py (MapCanvasRenderer._draw_static_map_layer).
LINE_WIDTH_MIN: int = 3
LINE_WIDTH_MAX: int = 6
LINE_WIDTH_BASE: float = 3.0
LINE_WIDTH_ZOOM_SLOPE: float = 0.42
LINE_WIDTH_ZOOM_CAP: float = 6.0

# What:  Extra pixel padding added to line_width to compute parallel lane_gap_px at low vs high zoom.
# Where: cta_renderer.py (MapCanvasRenderer._draw_static_map_layer).
LANE_GAP_LOW_ZOOM_PAD_PX: float = 1.5
LANE_GAP_HIGH_ZOOM_PAD_PX: float = 2.1
LANE_GAP_ZOOM_THRESHOLD: float = 3.0

# What:  Concentric rounded-corner arc parameters (px and tessellation steps).
# Where: cta_renderer.py (_draw_static_map_layer), cta_geometry.py (compute_corridor_lanes, round_polyline_corners).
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
# Where: cta_renderer.py (MapCanvasRenderer._draw_background_and_water).
GRID_STEP_DEG: float = 0.05

# What:  Minimum segment lengths (px) controlling single vs double one-way Loop chevron placement.
# Where: cta_renderer.py (MapCanvasRenderer._draw_loop_direction_arrows).
LOOP_ARROW_MIN_SEG_LEN_PX: float = 18.0
LOOP_ARROW_DOUBLE_SEG_LEN_PX: float = 78.0


# =============================================================================
# 3. MARKER, STATION NODE & BUNCHING PIXEL GEOMETRY
# =============================================================================

# What:  Base unscaled train dot radius (px) clamped from line_width before applying TRAIN_SIZE_SCALE.
# Where: cta_renderer.py (compute_train_radius).
TRAIN_BASE_RADIUS_MIN_PX: float = 6.2
TRAIN_BASE_RADIUS_MAX_PX: float = 9.5
TRAIN_BASE_RADIUS_LW_MULT: float = 1.42
TRAIN_BASE_RADIUS_OFFSET_PX: float = 1.8

# What:  Extra radius (px) added to hovered or selected train markers.
# Where: cta_renderer.py (MapCanvasRenderer._draw_dynamic_train_layer).
TRAIN_HIGHLIGHT_RADIUS_BONUS_PX: float = 2.5

# What:  Pixel margin added to circle radii when detecting overlapping same-line trains.
# Where: cta_renderer.py (find_overlapping_same_line_indices).
TRAIN_OVERLAP_TOUCH_MARGIN_PX: float = 1.0

# What:  Mouse hit-test padding (px) for clicking/hovering train markers and station nodes.
# Where: cta_renderer.py (MapCanvasRenderer.find_train_at, find_station_at).
TRAIN_HIT_MIN_RADIUS_PX: float = 12.0
TRAIN_HIT_EXTRA_PAD_PX: float = 5.0
STATION_HIT_PAD_PX: float = 5.0

# What:  Station node circle radius bounds (px) and terminal bonus.
# Where: cta_renderer.py (MapCanvasRenderer._draw_station_nodes).
STATION_NODE_RADIUS_MIN_PX: float = 2.8
STATION_NODE_RADIUS_MAX_PX: float = 5.4
STATION_NODE_RADIUS_LW_MULT: float = 0.78
TERMINAL_NODE_RADIUS_BONUS_PX: float = 1.3

# What:  Bunching neon-yellow edge stroke widths (extra px over line_width) and pointer arrow dimensions.
# Where: cta_renderer.py (MapCanvasRenderer._draw_bunching_highlights).
BUNCHING_RIM_EXTRA_WIDTH_PX: int = 12
BUNCHING_FILL_EXTRA_WIDTH_PX: int = 10
BUNCHING_HALO_EXTRA_WIDTH_PX: int = 2
BUNCHING_ARROW_TIP_OFFSET_PX: float = 6.0
BUNCHING_ARROW_LENGTH_PX: float = 22.0
BUNCHING_ARROW_OUTLINE_WIDTH_PX: float = 5.0
BUNCHING_ARROW_FILL_WIDTH_PX: float = 2.8


# =============================================================================
# 4. SMOOTH MODE KINEMATIC SOLVER INTERNALS
# =============================================================================

# What:  Speed scaling multipliers when a train carries isDly=1 (delayed) or initializes mid-edge.
# Where: cta_motion.py (SmoothMotionController._compute_target_cruise_mps, sync_trains).
DELAYED_CRUISE_FACTOR: float = 0.45
DELAYED_MIN_CRUISE_FACTOR: float = 0.55
DELAYED_EXPIRED_ETA_MIN_MPH: float = 24.0
INIT_SPEED_FRACTION: float = 0.6

# What:  Gate braking snap tolerance (~1 ft, miles), max frame dt clamp (s), background advance cap (s),
#        and closing-from-behind eps (mi).
# Where: cta_motion.py (SmoothMotionController.step_all, advance_by, sync_trains, _compute_anti_pass_ceilings).
STATION_STOP_EPS_MILES: float = 0.0002
MAX_DT_SECONDS: float = 0.25
MAX_ADVANCE_SECONDS: float = 5.0
ANTI_PASS_BEHIND_EPS_MILES: float = 0.02

# What:  Internal kinematic braking envelope, ETA pacing, and moderate delta-to-zero trim tuning
#        (within +/- FAR_DELTA_THRESHOLD_MILES).
# Where: cta_motion.py (SmoothMotionController._compute_target_cruise_mps, step_all, _build_track_geometries).
BRAKE_SAFETY_FACTOR: float = 0.88
ETA_BUFFER_FACTOR: float = 1.15
DELTA_DEADBAND_MILES: float = 0.005
CATCHUP_HORIZON_SEC: float = 8.0
TRIM_HORIZON_SEC: float = 10.0
TRIM_SOFT_LEAD_MILES: float = 0.12
TRIM_SOFT_FLOOR_NEAR_FACTOR: float = 0.75
TRIM_GENTLE_ETA_THRESHOLD_SEC: float = 45.0
ETA_EXPIRED_DELTA_FAST_MAX_MILES: float = 0.05
ETA_CATCHUP_DELTA_MAX_MILES: float = 0.12
ETA_SPEED_HYSTERESIS_MPH: float = 2.0
MIN_TRACK_EDGE_MILES: float = 0.01


# =============================================================================
# 5. LABEL & CALLOUT SOLVER INTERNALS
# =============================================================================

# What:  Spatial grid cell bit-shift (6 -> 64 px cells) and viewport culling margins (px).
# Where: cta_labels.py (_build_collision_grids, compute_station_label_layout).
SPATIAL_GRID_CELL_SHIFT: int = 6
LABEL_VIEWPORT_MARGIN_PAD_PX: float = 120.0
LABEL_VIEWPORT_EDGE_PAD_PX: float = 3.0

# What:  Minimum pixel spacing for intermediate corridor stops in Auto tier 3.
# Where: cta_labels.py (select_labeled_stations).
AUTO_LABEL_CORRIDOR_MIN_SPACING_PX: float = 45.0

# What:  Disjoint different-line station clustering radii (px) across zoom tiers.
# Where: cta_labels.py (compute_station_label_layout, cluster_close_disjoint_stations).
CLUSTER_RADIUS_LOW_ZOOM_PX: float = 16.0
CLUSTER_RADIUS_MID_ZOOM_PX: float = 14.0
CLUSTER_RADIUS_HIGH_ZOOM_PX: float = 12.0
CLUSTER_ZOOM_MID: float = 3.0
CLUSTER_ZOOM_HIGH: float = 6.0

# What:  Station label font sizes (pt) and track/node clearance formulas (px).
# Where: cta_labels.py (compute_station_label_layout), cta_renderer.py (_draw_train_callout).
LABEL_FONT_ALL_SMALL_ZOOM: float = 1.8
LABEL_FONT_SIZE_COMPACT: int = 6
LABEL_FONT_SIZE_REGULAR: int = 7
LABEL_FONT_SIZE_MAJOR: int = 8
TRACK_CLEARANCE_MIN_PX: float = 4.0
TRACK_CLEARANCE_LW_MULT: float = 0.85
TRACK_CLEARANCE_OFFSET_PX: float = 2.0
LABEL_PAD_GAP_MIN_PX: float = 7.0
LABEL_PAD_GAP_OFFSET_PX: float = 2.0

# What:  Obstacle-free floating train callout search rings (px), penalties, and padding.
# Where: cta_labels.py (choose_callout_box), cta_renderer.py (_draw_train_callout).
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
# 6. UI LAYOUT BOUNDS, ZOOM STEP FACTORS & STARTUP TIMERS
# =============================================================================

# What:  Minimum window/canvas/sidebar dimensions (px), column auto-size pads, and Bunching Log geometry.
# Where: frontend/cta_map_app.py, frontend/cta_sidebar.py.
WINDOW_MIN_WIDTH: int = 1080
WINDOW_MIN_HEIGHT: int = 680
CANVAS_DEFAULT_WIDTH: int = 740
CANVAS_DEFAULT_HEIGHT: int = 680
CANVAS_MIN_WIDTH: int = 540
SIDEBAR_MIN_WIDTH: int = 400
SIDEBAR_COL_CELL_PAD_PX: int = 14
SIDEBAR_COL_HEADER_PAD_PX: int = 20
SIDEBAR_COL_MIN_WIDTH_PX: int = 36
SIDEBAR_CHROME_PAD_PX: int = 42
BUNCHING_LOG_GEOMETRY: str = "620x460"

# What:  Viewport fit padding (px), zoom multipliers, focus thresholds, and drag-vs-click tolerance (px).
# Where: cta_renderer.py (MapViewport), cta_map_app.py (interaction handlers).
MAP_FIT_PAD_X_PX: int = 80
MAP_FIT_PAD_Y_PX: int = 70
ZOOM_BUTTON_IN_FACTOR: float = 1.25
ZOOM_BUTTON_OUT_FACTOR: float = 0.8
ZOOM_WHEEL_FACTOR: float = 1.2
ZOOM_WHEEL_LINUX_FACTOR: float = 1.15
TREE_SELECT_MIN_ZOOM: float = 2.2
TREE_SELECT_TARGET_ZOOM: float = 2.6
BUNCHING_FOCUS_MIN_ZOOM: float = 4.5
BUNCHING_FOCUS_TARGET_ZOOM: float = 5.0
DRAG_CLICK_TOLERANCE_PX: int = 5

# What:  Startup Tk scheduling delays (ms / s) and 1 Hz sidebar/telemetry refresh interval (s).
# Where: cta_map_app.py (CTAMapApp.__init__, _tick_loop).
INITIAL_FIT_DELAY_MS: int = 150
INITIAL_TICK_DELAY_MS: int = 200
INITIAL_POLL_DELAY_SEC: float = 0.2
UI_REFRESH_INTERVAL_SEC: float = 1.0


# =============================================================================
# 7. SIMULATION MODE INTERNAL BOUNDS
# =============================================================================

# What:  Simulator edge floor, initial progress bounds, ETA clamping, and prdt refresh stagger ranges.
# Where: cta_simulator.py (_SIM_EDGES, CTATrainSimulator.__init__, build_ctatt_payload, advance).
SIM_MIN_EDGE_MILES: float = 0.05
SIM_INIT_PROGRESS_MIN: float = 0.05
SIM_INIT_PROGRESS_MAX: float = 0.9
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
