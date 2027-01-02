"""High-level user-tweakable CTA Train Map settings (no API keys or hard quota caps)."""
from __future__ import annotations

# --- Spatial definitions & map bounding box ---
AT_STATION_MILES: float = 0.02        # Radius (mi) counting a train as "at" a station
MOVEMENT_EPS_DEG: float = 1e-5        # Min GPS delta (~1 m) treated as real movement
MAP_LAT_MIN: float = 41.705
MAP_LAT_MAX: float = 42.088
MAP_LON_MIN: float = -87.925
MAP_LON_MAX: float = -87.585
LOOP_CENTER_LAT: float = 41.8809      # Loop box center for outward lane normals
LOOP_CENTER_LON: float = -87.6282

# --- Status thresholds & colors (white map theme) ---
DUE_THRESHOLD_SECONDS: float = 30.0
AGE_AGING_SECONDS: int = 45           # Fresh < 45s | Aging 45-89s | Stale >= 90s
AGE_STALE_SECONDS: int = 90
CENTER_COUNTER_MAX_SECONDS: int = 1000  # Switch in-dot counter to "Xm" at >= 1000s

COLOR_FRESH = "#15803D"
COLOR_AGING = "#CA8A04"
COLOR_STALE = "#DC2626"
COLOR_DELAYED = "#7E22CE"
COLOR_HOLDING = "#D97706"
COLOR_BUNCHING = "#EFFF00"
COLOR_BUNCHING_ACTIVE_BG = "#D9EB00"
COLOR_NEAREST_STATION_RING = "#0EA5E9"
COLOR_NEXT_STATION_RING = "#16A34A"

COLOR_MAP_BG = "#FFFFFF"
COLOR_UI_BG = "#F8FAFC"
COLOR_HEADER_BG = "#0F172A"
COLOR_HEADER_FG = "#FFFFFF"
COLOR_TELEMETRY_FG = "#CBD5E1"
COLOR_BORDER = "#E2E8F0"
COLOR_SASH = "#CBD5E1"
COLOR_TEXT_PRIMARY = "#0F172A"
COLOR_TEXT_SECONDARY = "#334155"
COLOR_TEXT_MUTED = "#64748B"
COLOR_TEXT_SUBTLE = "#475569"
COLOR_TEXT_LABEL = "#1E293B"
COLOR_BTN_BG = "#F1F5F9"
COLOR_BTN_PRIMARY_BG = "#1D4ED8"
COLOR_BTN_PRIMARY_ACTIVE_BG = "#1E40AF"
COLOR_SMOOTH_ON_BG = "#0284C7"
COLOR_SMOOTH_ON_ACTIVE_BG = "#0369A1"
COLOR_MODE_SIM_BADGE_BG = "#F59E0B"
COLOR_MODE_SIM_BTN_BG = "#059669"
COLOR_MODE_LIVE_BADGE_BG = "#16A34A"
COLOR_MODE_LIVE_BTN_BG = "#D97706"
COLOR_STATUS_ERROR_FG = "#B91C1C"
COLOR_STATUS_ERROR_BG = "#FEE2E2"
COLOR_GRID_LINE = "#F3F4F6"
COLOR_LAKE_FILL = "#EAF4FB"
COLOR_LAKE_OUTLINE = "#BCDDF4"
COLOR_RIVER_LINE = "#D5EAF7"
COLOR_GEO_LABEL_LAND = "#94A3B8"
COLOR_GEO_LABEL_LAKE = "#64A3C8"
COLOR_LEADER_LINE = "#94A3B8"
COLOR_YELLOW_TRACK_OUTLINE = "#9A7B00"
COLOR_YELLOW_SWATCH_OUTLINE = "#713F12"
COLOR_TRANSFER_PEDWAY = "#64748B"

# --- Official CTA brand colors (fill, contrasting text) & readable label tints ---
LINE_BRAND_COLORS: dict[str, tuple[str, str]] = {
    "red": ("#C60C30", "#FFFFFF"), "blue": ("#00A1DE", "#FFFFFF"),
    "brn": ("#62361B", "#FFFFFF"), "g": ("#009B3A", "#FFFFFF"),
    "org": ("#F9461C", "#FFFFFF"), "p": ("#522398", "#FFFFFF"),
    "pink": ("#E27EA6", "#1F2937"), "y": ("#F9E300", "#1F2937"),
}
LINE_LABEL_TEXT_COLOR: dict[str, str] = {
    "red": "#A80826", "blue": "#0077A8", "brn": "#5A3017", "g": "#007A2E",
    "org": "#C9330F", "p": "#4B1F8C", "pink": "#B0386B", "y": "#8A6D00",
}

# --- Markers, station labels & zoom visibility tiers ---
TRAIN_SIZE_SCALE: float = 1.25
HALF_CIRCLE_SIZE_SCALE: float = 1.50
ARROW_SIZE_SCALE: float = 1.50
TRAIN_COUNTER_MIN_ZOOM: float = 2.2
LOOP_ARROWS_MIN_ZOOM: float = 2.8
AUTO_LABEL_ZOOM_TERMINALS_ONLY: float = 1.5
AUTO_LABEL_ZOOM_TRANSFERS: float = 2.6
AUTO_LABEL_ZOOM_ALL: float = 4.5
MAX_LEADER_REACH_PX: float = 42.0
LEADER_MIN_DISP_PX: float = 14.0
LABEL_ROTATION_ANGLE_DEG: float = 45.0

# --- Smooth Mode kinematics (linear accel, +/-0.25 mi guardrails, Rule 2 anti-pass) ---
MAX_ACCEL_MPH_PER_SEC: float = 5.6
NORMAL_CRUISE_MPH: float = 32.0
MAX_TOP_SPEED_MPH: float = 55.0
MIN_CRUISE_MPH: float = 12.0
FAR_DELTA_THRESHOLD_MILES: float = 0.25
FAR_BEHIND_SPEED_MULTIPLIER: float = 3.0
SMOOTH_WARP_STATIONS_GAP: float = 2.0
LEAD_PASS_BUFFER_MILES: float = 0.05
MOVE_WINDOW_SECONDS: float = 180.0
HARD_RESET_GAP_MILES: float = 3.5

# --- Window, sidebar, zoom & frame cadence ---
APP_TITLE = "Chicago CTA 'L' Active Train Map"
UI_FONT_FAMILY = "Segoe UI"
TELEMETRY_FONT_FAMILY = "Consolas"
WINDOW_DEFAULT_GEOMETRY = "1440x880"
SIDEBAR_DEFAULT_WIDTH: int = 660
SIDEBAR_TREE_COLUMNS: dict[str, tuple[str, int]] = {
    "run": ("Run", 46), "line": ("Line", 50), "dir": ("Direction / Dest", 110),
    "nearest": ("Nearest Sta", 100), "next_sta": ("Next Sta", 100),
    "eta": ("ETA", 120), "age": ("Age", 60),
}
ZOOM_MIN: float = 0.75
ZOOM_MAX: float = 28.0
LOOP_FOCUS_LAT: float = 41.8798
LOOP_FOCUS_LON: float = -87.6298
LOOP_FOCUS_ZOOM: float = 7.6
SMOOTH_FRAME_TARGET_MS: int = 16
STATIC_TICK_INTERVAL_MS: int = 1000

# --- Simulation Mode fleet defaults (local mock payloads only) ---
SIM_DEFAULT_SEED: int = 42
SIM_DEFAULT_TRAINS_PER_LINE: dict[str, int] = {
    "red": 10, "blue": 10, "brn": 6, "g": 7, "org": 5, "p": 5, "pink": 5, "y": 2,
}
SIM_RUN_START_BY_LINE: dict[str, int] = {
    "red": 801, "blue": 101, "brn": 401, "g": 601, "org": 701, "p": 501, "pink": 301, "y": 901,
}
SIM_SPEED_MPH_MIN: float = 22.0
SIM_SPEED_MPH_MAX: float = 34.0
SIM_DELAYED_SPEED_FACTOR: float = 0.25
