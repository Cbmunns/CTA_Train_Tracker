"""High-level user-tweakable configuration for the Chicago CTA 'L' Active Train Map.

Contains the primary thresholds, colors, marker/label scales, Smooth Mode speeds,
UI defaults, and Simulation Mode fleet settings intended for easy adjustment.

Low-level geometry, arc-tessellation, spatial-grid, pixel-offset, and internal
kinematic solver constants live separately in ``cta_internals_config.py``.

IMPORTANT SECURITY & QUOTA SEPARATION:
- API credentials (``CTA_API_KEY``) live ONLY in gitignored ``credentials.py``
  (loaded dynamically by ``cta_api.py``). NEVER store secrets here.
- Hard API transaction calls, endpoint URLs (``CTA_POSITIONS_URL``), HTTP transport,
  minimum safe poll interval, and non-negotiable API rate-limit caps
  (``MAX_TX_PER_MINUTE = 30``, ``MAX_TX_PER_DAY = 50_000``, ``WINDOW_SECONDS = 60.0``)
  live strictly in ``cta_rate_limiter.py`` and ``cta_api.py`` and are intentionally
  kept SEPARATE from all configuration files.

Each variable below is labeled with:
- **What** it controls (including units).
- **Where** (modules / functions) it affects.
"""

from __future__ import annotations

from typing import Dict, Tuple


# =============================================================================
# 1. CORE SPATIAL DEFINITIONS & MAP FRAMING
# =============================================================================

# What:  Distance radius (statute miles) defining when a train is considered "at" a station.
# Where: cta_geometry.py (re-exported via cta_data.py), cta_motion.py (Rule 1 station gate),
#        cta_bunching.py (find_bunched_edge_details node adjacency & double-count guard).
AT_STATION_MILES: float = 0.02

# What:  Minimum GPS coordinate delta (degrees, ~1 m) treated as real train movement.
# Where: cta_geometry.py (re-exported via cta_data.py), cta_bunching.py (MovementTracker),
#        cta_motion.py (sync_trains movement detection for Rule 1 & Rule 2).
MOVEMENT_EPS_DEG: float = 1e-5

# What:  Bounding box (degrees) framing the full CTA rail network at zoom = 1.0.
# Where: cta_network.py (re-exported via cta_data.py), cta_renderer.py (MapViewport & grid).
MAP_LAT_MIN: float = 41.705
MAP_LAT_MAX: float = 42.088
MAP_LON_MIN: float = -87.925
MAP_LON_MAX: float = -87.585

# What:  Center coordinates (degrees) of the elevated Loop box for outward lane normals.
# Where: cta_network.py (re-exported via cta_data.py), cta_geometry.py (compute_corridor_lanes).
LOOP_CENTER_LAT: float = 41.8809
LOOP_CENTER_LON: float = -87.6282


# =============================================================================
# 2. STATUS THRESHOLDS & COLOR PALETTE
# =============================================================================

# What:  Projected arrival threshold (seconds) at or below which a train is marked "Due".
# Where: cta_api.py (format_arrival_countdown), cta_bunching.py (is_train_due),
#        cta_widgets.py (build_sidebar_key_table legend copy).
DUE_THRESHOLD_SECONDS: float = 30.0

# What:  Last-moved age thresholds (seconds) separating Fresh (< 45s), Aging (45-89s), Stale (>= 90s).
# Where: cta_bunching.py (age_color, classify_train_tag), cta_widgets.py (sidebar legend copy).
AGE_AGING_SECONDS: int = 45
AGE_STALE_SECONDS: int = 90

# What:  Seconds threshold at which the zoomed in-dot age counter switches from seconds to "Xm".
# Where: cta_renderer.py (format_center_age_counter).
CENTER_COUNTER_MAX_SECONDS: int = 1000

# What:  Status indicator hex colors across map rings, direction arrows, sidebar rows, and legends.
# Where: cta_widgets.py, cta_bunching.py, cta_renderer.py, cta_sidebar.py, cta_map_app.py.
COLOR_FRESH: str = "#15803D"                 # Green  (moved < AGE_AGING_SECONDS)
COLOR_AGING: str = "#CA8A04"                 # Yellow (moved AGE_AGING_SECONDS .. AGE_STALE_SECONDS - 1)
COLOR_STALE: str = "#DC2626"                 # Red    (moved >= AGE_STALE_SECONDS)
COLOR_DELAYED: str = "#7E22CE"               # Purple (isDly = 1)
COLOR_HOLDING: str = "#D97706"               # Amber  (Smooth Mode: holding at unverified station gate)
COLOR_BUNCHING: str = "#EFFF00"              # Neon yellow (Bunching: 2+ same-direction trains on edge)
COLOR_BUNCHING_ACTIVE_BG: str = "#D9EB00"    # Active press background for Bunching toolbar toggle
COLOR_NEAREST_STATION_RING: str = "#0EA5E9"  # Blue dashed ring around selected train's nearest station
COLOR_NEXT_STATION_RING: str = "#16A34A"     # Green dashed ring around selected train's next station

# What:  Clean white-background map & desktop UI surface colors (do NOT revert to beige printed-map theme).
# Where: cta_map_app.py, cta_renderer.py, cta_sidebar.py, cta_widgets.py, cta_labels.py.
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
# 3. TRAIN MARKERS, LABELS & ZOOM VISIBILITY TIERS
# =============================================================================

# What:  Size multipliers for active train circles (+25%), overlapping half-circles (+50%),
#        and G/Y/R last-moved-age direction arrows (+50%).
# Where: cta_renderer.py (compute_train_radius, _draw_train_marker, _draw_train_callout).
TRAIN_SIZE_SCALE: float = 1.25
HALF_CIRCLE_SIZE_SCALE: float = 1.50
ARROW_SIZE_SCALE: float = 1.50

# What:  Minimum zoom levels for in-dot age counters and one-way Loop direction chevrons.
# Where: cta_renderer.py (_draw_train_marker, _draw_static_map_layer).
TRAIN_COUNTER_MIN_ZOOM: float = 2.2
LOOP_ARROWS_MIN_ZOOM: float = 2.8

# What:  Progressive zoom tiers for Stations = "Auto" mode (terminals -> transfers -> spaced -> all).
# Where: cta_labels.py (select_labeled_stations).
AUTO_LABEL_ZOOM_TERMINALS_ONLY: float = 1.5
AUTO_LABEL_ZOOM_TRANSFERS: float = 2.6
AUTO_LABEL_ZOOM_ALL: float = 4.5

# What:  Maximum leader-line reach (px), leader display threshold (px), and E/W rotation angle (deg).
# Where: cta_labels.py (compute_station_label_layout), cta_renderer.py (_draw_station_labels).
MAX_LEADER_REACH_PX: float = 42.0
LEADER_MIN_DISP_PX: float = 14.0
LABEL_ROTATION_ANGLE_DEG: float = 45.0


# =============================================================================
# 4. SMOOTH MODE KINEMATICS (USER-FACING SPEEDS & RULES)
# =============================================================================

# What:  Linear acceleration / deceleration ramp (mph per second; ~0 -> 28 mph in 5s).
# Where: cta_motion.py (SmoothMotionController.step_all, sync_trains).
MAX_ACCEL_MPH_PER_SEC: float = 5.6

# What:  Nominal, maximum catch-up, and minimum ETA-padding cruising speeds (mph).
# Where: cta_motion.py (SmoothMotionController._compute_target_cruise_mps, step_all, sync_trains).
NORMAL_CRUISE_MPH: float = 32.0
MAX_TOP_SPEED_MPH: float = 55.0
MIN_CRUISE_MPH: float = 12.0

# What:  Hard +/- delta threshold (miles) from current true last location at which Smooth Mode
#        trains come to a complete stop (> +0.25 mi ahead) or accelerate to 3x speed (< -0.25 mi behind),
#        plus station-distance catch (>= 2 stations away) that warps directly to last true location.
# Where: cta_motion.py (SmoothMotionController._compute_target_cruise_mps, sync_trains, step_all).
FAR_DELTA_THRESHOLD_MILES: float = 0.25
FAR_BEHIND_SPEED_MULTIPLIER: float = 3.0
SMOOTH_WARP_STATIONS_GAP: float = 2.0

# What:  Rule 2 anti-pass lead cap (miles) ahead of a faster-updating chasing train, rolling update
#        comparison window (seconds), and teleport hard-reset threshold (miles).
# Where: cta_motion.py (SmoothMotionController._compute_anti_pass_ceilings, sync_trains).
LEAD_PASS_BUFFER_MILES: float = 0.05
MOVE_WINDOW_SECONDS: float = 180.0
HARD_RESET_GAP_MILES: float = 3.5


# =============================================================================
# 5. DESKTOP WINDOW, SIDEBAR, ZOOM & FRAME RATE
# =============================================================================

# What:  Window title, font families, initial window geometry, and sidebar default width (px).
# Where: cta_map_app.py, cta_sidebar.py, cta_renderer.py, cta_widgets.py.
APP_TITLE: str = "Chicago CTA 'L' Active Train Map"
UI_FONT_FAMILY: str = "Segoe UI"
TELEMETRY_FONT_FAMILY: str = "Consolas"
WINDOW_DEFAULT_GEOMETRY: str = "1440x880"
SIDEBAR_DEFAULT_WIDTH: int = 660

# What:  Active Trains Treeview column headers and default pixel widths.
# Where: frontend/cta_sidebar.py (ActiveTrainsSidebar).
SIDEBAR_TREE_COLUMNS: Dict[str, Tuple[str, int]] = {
    "run": ("Run", 46),
    "line": ("Line", 50),
    "dir": ("Direction / Dest", 110),
    "nearest": ("Nearest Sta", 100),
    "next_sta": ("Next Sta", 100),
    "eta": ("ETA", 120),
    "age": ("Age", 60),
}

# What:  Zoom limits and preset Loop focus target (lat, lon, zoom).
# Where: cta_renderer.py (MapViewport.zoom_by, focus_loop).
ZOOM_MIN: float = 0.75
ZOOM_MAX: float = 28.0
LOOP_FOCUS_LAT: float = 41.8798
LOOP_FOCUS_LON: float = -87.6298
LOOP_FOCUS_ZOOM: float = 7.6

# What:  Client-side animation frame target (ms; 16 ms ~= 60 fps) and static tick interval (ms).
#        (Does NOT alter CTA API polling cadence or rate-limit caps.)
# Where: cta_map_app.py (_toggle_smooth_mode, _tick_loop).
SMOOTH_FRAME_TARGET_MS: int = 16
STATIC_TICK_INTERVAL_MS: int = 1000


# =============================================================================
# 6. SIMULATION MODE DEFAULTS (LOCAL MOCK PAYLOADS ONLY)
# =============================================================================

# What:  Default RNG seed, fleet size per line, starting run numbers, and speed range (mph).
# Where: cta_simulator.py (CTATrainSimulator.__init__, advance).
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
SIM_SPEED_MPH_MIN: float = 22.0
SIM_SPEED_MPH_MAX: float = 34.0
SIM_DELAYED_SPEED_FACTOR: float = 0.25
