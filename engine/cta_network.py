"""Static Chicago CTA 'L' network data: lines, stations, track topology, and map shapes.

Real-world WGS84 GPS coordinates are preserved on ``STATIONS`` for Haversine
nearest-station math and live GPS snapping. Normalized display coordinates
live separately in ``DISPLAY_COORDS`` and ``VIRTUAL_NODES``.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Dict, List, Tuple

from config import cta_config as cfg

# Re-exported high-level config symbols for backwards compatibility via cta_data.py
LINE_LABEL_TEXT_COLOR = cfg.LINE_LABEL_TEXT_COLOR
LOOP_CENTER_LAT = cfg.LOOP_CENTER_LAT
LOOP_CENTER_LON = cfg.LOOP_CENTER_LON
MAP_LAT_MAX = cfg.MAP_LAT_MAX
MAP_LAT_MIN = cfg.MAP_LAT_MIN
MAP_LON_MAX = cfg.MAP_LON_MAX
MAP_LON_MIN = cfg.MAP_LON_MIN


@dataclass(frozen=True)
class CTALine:
    code: str
    name: str
    short_name: str
    color: str
    text_color: str
    dir1_label: str
    dir5_label: str


@dataclass(frozen=True)
class CTAStation:
    station_id: str
    name: str
    lat: float
    lon: float
    lines: Tuple[str, ...]
    is_terminal: bool = False
    is_transfer: bool = False


# Official CTA brand colors (sourced from cta_config.LINE_BRAND_COLORS)
CTA_LINES: Dict[str, CTALine] = {
    "red": CTALine("red", "Red Line", "Red", *cfg.LINE_BRAND_COLORS["red"], "N", "S"),
    "blue": CTALine("blue", "Blue Line", "Blue", *cfg.LINE_BRAND_COLORS["blue"], "NW", "W"),
    "brn": CTALine("brn", "Brown Line", "Brn", *cfg.LINE_BRAND_COLORS["brn"], "N", "S"),
    "g": CTALine("g", "Green Line", "Grn", *cfg.LINE_BRAND_COLORS["g"], "W", "S"),
    "org": CTALine("org", "Orange Line", "Org", *cfg.LINE_BRAND_COLORS["org"], "N", "SW"),
    "p": CTALine("p", "Purple Line", "Pur", *cfg.LINE_BRAND_COLORS["p"], "N", "S"),
    "pink": CTALine("pink", "Pink Line", "Pnk", *cfg.LINE_BRAND_COLORS["pink"], "E", "W"),
    "y": CTALine("y", "Yellow Line", "Yel", *cfg.LINE_BRAND_COLORS["y"], "N", "S"),
}

ALL_ROUTE_CODES: Tuple[str, ...] = ("red", "blue", "brn", "g", "org", "p", "pink", "y")

# Preferred label sides for Loop stations so labels sit cleanly outside the box.
LOOP_LABEL_SIDE: Dict[str, str] = {
    "40730": "left",   # Washington/Wells (west side)
    "40040": "left",   # Quincy (west side)
    "41700": "right",  # Washington/Wabash (east side)
    "40680": "right",  # Adams/Wabash (east side)
    "40260": "above",  # State/Lake (north side, aligned west of Red)
    "40380": "above",  # Clark/Lake (north side)
    "40850": "below",  # Harold Washington Library (south side)
    "40160": "below",  # LaSalle/Van Buren (south side)
}

# Compact on-map station label overrides (full official names remain in hover/sidebar).
COMPACT_STATION_NAMES: Dict[str, str] = {
    "Harold Washington Library": "HW Library",
    "Illinois Medical District": "IMD",
    "Conservatory-Central Park": "Conservatory",
    "35th-Bronzeville-IIT": "35th-IIT",
    "Cermak-McCormick Place": "Cermak-McCormick",
    "Cermak-Chinatown": "Chinatown",
    "LaSalle/Van Buren": "LaSalle/VB",
    "Merchandise Mart": "Merch Mart",
    "95th/Dan Ryan": "95th",
    "Dempster-Skokie": "Dempster-Skokie",
    "Oakton-Skokie": "Oakton",
}

_PAREN_QUALIFIER_RE = re.compile(r"\s*\([^)]*\)\s*$")


def readable_label_color(route_code: str) -> str:
    """Return a high-contrast text color matching ``route_code`` on white."""
    return cfg.LINE_LABEL_TEXT_COLOR.get(route_code, cfg.COLOR_TEXT_LABEL)


def compact_station_name(name: str, keep_qualifier: bool = False) -> str:
    """Return a concise on-map station label to minimize crowding.

    Strips redundant parenthetical line qualifiers like ``(Red)`` or ``(Green)``
    when the station sits clearly on its colored track, unless ``keep_qualifier``
    is True (e.g., when disambiguating stacked multi-line stations).
    """
    if name in COMPACT_STATION_NAMES:
        return COMPACT_STATION_NAMES[name]
    if not keep_qualifier:
        stripped = _PAREN_QUALIFIER_RE.sub("", name).strip()
        if stripped:
            return stripped
    return name


# Bounding box constants (MAP_LAT_MIN/MAX, MAP_LON_MIN/MAX) are imported from cta_config.py.

# All active CTA 'L' stations with approximate real-world lat/lon and parent map IDs.
STATIONS: Tuple[CTAStation, ...] = (
    # --- Shared North/Loop/South Transfer Hubs ---
    CTAStation("40900", "Howard", 42.0191, -87.6729, ("red", "p", "y"), is_terminal=True, is_transfer=True),
    CTAStation("40540", "Wilson", 41.9643, -87.6576, ("red", "p"), is_transfer=True),
    CTAStation("41320", "Belmont", 41.9398, -87.6534, ("red", "brn", "p"), is_transfer=True),
    CTAStation("41220", "Fullerton", 41.9251, -87.6529, ("red", "brn", "p"), is_transfer=True),
    CTAStation("40380", "Clark/Lake", 41.8857, -87.6309, ("blue", "brn", "g", "org", "p", "pink"), is_transfer=True),
    CTAStation("40260", "State/Lake", 41.8857, -87.6278, ("brn", "g", "org", "p", "pink"), is_transfer=True),
    CTAStation("41700", "Washington/Wabash", 41.8832, -87.6262, ("brn", "g", "org", "p", "pink"), is_transfer=True),
    CTAStation("40680", "Adams/Wabash", 41.8795, -87.6260, ("brn", "g", "org", "p", "pink"), is_transfer=True),
    CTAStation("40850", "Harold Washington Library", 41.8769, -87.6282, ("brn", "org", "p", "pink"), is_transfer=True),
    CTAStation("40160", "LaSalle/Van Buren", 41.8768, -87.6317, ("brn", "org", "p", "pink"), is_transfer=True),
    CTAStation("40040", "Quincy", 41.8787, -87.6338, ("brn", "org", "p", "pink"), is_transfer=True),
    CTAStation("40730", "Washington/Wells", 41.8827, -87.6338, ("brn", "org", "p", "pink"), is_transfer=True),
    CTAStation("41400", "Roosevelt", 41.8674, -87.6274, ("red", "g", "org"), is_transfer=True),
    CTAStation("40070", "Jackson (Blue)", 41.8782, -87.6293, ("blue",), is_transfer=True),
    CTAStation("40560", "Jackson (Red)", 41.8782, -87.6276, ("red",), is_transfer=True),
    CTAStation("41660", "Lake (Red)", 41.8848, -87.6278, ("red",), is_transfer=True),
    CTAStation("40170", "Ashland (Lake)", 41.8853, -87.6670, ("g", "pink"), is_transfer=True),
    CTAStation("41510", "Morgan", 41.8856, -87.6522, ("g", "pink"), is_transfer=True),
    CTAStation("41160", "Clinton (Lake)", 41.8857, -87.6418, ("g", "pink"), is_transfer=True),
    CTAStation("40460", "Merchandise Mart", 41.8889, -87.6339, ("brn", "p"), is_transfer=True),
    CTAStation("40710", "Chicago (Brown)", 41.8968, -87.6359, ("brn", "p")),
    CTAStation("40800", "Sedgwick", 41.9104, -87.6393, ("brn", "p")),
    CTAStation("40660", "Armitage", 41.9182, -87.6526, ("brn", "p")),
    CTAStation("40530", "Diversey", 41.9327, -87.6531, ("brn", "p")),
    CTAStation("41210", "Wellington", 41.9360, -87.6533, ("brn", "p")),

    # --- Red Line ---
    CTAStation("41190", "Jarvis", 42.0159, -87.6691, ("red",)),
    CTAStation("40100", "Morse", 42.0084, -87.6659, ("red",)),
    CTAStation("41300", "Loyola", 42.0011, -87.6611, ("red",)),
    CTAStation("40760", "Granville", 41.9937, -87.6592, ("red",)),
    CTAStation("40880", "Thorndale", 41.9903, -87.6591, ("red",)),
    CTAStation("41380", "Bryn Mawr", 41.9835, -87.6589, ("red",)),
    CTAStation("40340", "Berwyn", 41.9780, -87.6589, ("red",)),
    CTAStation("41200", "Argyle", 41.9735, -87.6585, ("red",)),
    CTAStation("40770", "Lawrence", 41.9691, -87.6585, ("red",)),
    CTAStation("40080", "Sheridan", 41.9538, -87.6549, ("red",)),
    CTAStation("41420", "Addison (Red)", 41.9474, -87.6536, ("red",)),
    CTAStation("40650", "North/Clybourn", 41.9107, -87.6492, ("red",)),
    CTAStation("40630", "Clark/Division", 41.9039, -87.6314, ("red",)),
    CTAStation("41450", "Chicago (Red)", 41.8967, -87.6282, ("red",)),
    CTAStation("40330", "Grand (Red)", 41.8917, -87.6280, ("red",)),
    CTAStation("41090", "Monroe (Red)", 41.8807, -87.6277, ("red",)),
    CTAStation("41490", "Harrison", 41.8740, -87.6275, ("red",)),
    CTAStation("41000", "Cermak-Chinatown", 41.8532, -87.6310, ("red",)),
    CTAStation("40190", "Sox-35th", 41.8312, -87.6306, ("red",)),
    CTAStation("41230", "47th (Red)", 41.8103, -87.6309, ("red",)),
    CTAStation("41170", "Garfield (Red)", 41.7954, -87.6312, ("red",)),
    CTAStation("40910", "63rd (Red)", 41.7805, -87.6310, ("red",)),
    CTAStation("40990", "69th", 41.7684, -87.6257, ("red",)),
    CTAStation("40240", "79th", 41.7504, -87.6251, ("red",)),
    CTAStation("41430", "87th", 41.7354, -87.6247, ("red",)),
    CTAStation("40450", "95th/Dan Ryan", 41.7224, -87.6243, ("red",), is_terminal=True),

    # --- Blue Line ---
    CTAStation("40890", "O'Hare", 41.9776, -87.9042, ("blue",), is_terminal=True),
    CTAStation("40820", "Rosemont", 41.9835, -87.8594, ("blue",)),
    CTAStation("40230", "Cumberland", 41.9842, -87.8380, ("blue",)),
    CTAStation("40750", "Harlem (O'Hare)", 41.9823, -87.8089, ("blue",)),
    CTAStation("41280", "Jefferson Park", 41.9706, -87.7609, ("blue",)),
    CTAStation("41330", "Montrose (Blue)", 41.9615, -87.7436, ("blue",)),
    CTAStation("40550", "Irving Park (Blue)", 41.9529, -87.7292, ("blue",)),
    CTAStation("41240", "Addison (Blue)", 41.9474, -87.7191, ("blue",)),
    CTAStation("40060", "Belmont (Blue)", 41.9381, -87.7124, ("blue",)),
    CTAStation("41020", "Logan Square", 41.9297, -87.7085, ("blue",)),
    CTAStation("40570", "California (Blue)", 41.9220, -87.6969, ("blue",)),
    CTAStation("40670", "Western (O'Hare)", 41.9162, -87.6874, ("blue",)),
    CTAStation("40590", "Damen (Blue)", 41.9097, -87.6774, ("blue",)),
    CTAStation("40320", "Division", 41.9034, -87.6665, ("blue",)),
    CTAStation("41410", "Chicago (Blue)", 41.8961, -87.6552, ("blue",)),
    CTAStation("40490", "Grand (Blue)", 41.8912, -87.6476, ("blue",)),
    CTAStation("40370", "Washington (Blue)", 41.8832, -87.6294, ("blue",)),
    CTAStation("40790", "Monroe (Blue)", 41.8807, -87.6294, ("blue",)),
    CTAStation("41340", "LaSalle", 41.8756, -87.6317, ("blue",)),
    CTAStation("40430", "Clinton (Blue)", 41.8755, -87.6410, ("blue",)),
    CTAStation("40350", "UIC-Halsted", 41.8755, -87.6497, ("blue",)),
    CTAStation("40470", "Racine", 41.8759, -87.6595, ("blue",)),
    CTAStation("40810", "Illinois Medical District", 41.8757, -87.6739, ("blue",)),
    CTAStation("40220", "Western (Forest Park)", 41.8755, -87.6884, ("blue",)),
    CTAStation("40250", "Kedzie-Homan", 41.8743, -87.7060, ("blue",)),
    CTAStation("40920", "Pulaski (Blue)", 41.8738, -87.7257, ("blue",)),
    CTAStation("40970", "Cicero (Blue)", 41.8716, -87.7452, ("blue",)),
    CTAStation("40010", "Austin (Blue)", 41.8709, -87.7768, ("blue",)),
    CTAStation("40180", "Oak Park (Blue)", 41.8721, -87.7916, ("blue",)),
    CTAStation("40980", "Harlem (Forest Park)", 41.8735, -87.8070, ("blue",)),
    CTAStation("40390", "Forest Park", 41.8742, -87.8173, ("blue",), is_terminal=True),

    # --- Brown Line ---
    CTAStation("41290", "Kimball", 41.9679, -87.7131, ("brn",), is_terminal=True),
    CTAStation("41180", "Kedzie (Brown)", 41.9660, -87.7088, ("brn",)),
    CTAStation("40870", "Francisco", 41.9660, -87.7016, ("brn",)),
    CTAStation("41010", "Rockwell", 41.9661, -87.6941, ("brn",)),
    CTAStation("41480", "Western (Brown)", 41.9662, -87.6885, ("brn",)),
    CTAStation("40090", "Damen (Brown)", 41.9663, -87.6786, ("brn",)),
    CTAStation("41500", "Montrose (Brown)", 41.9618, -87.6750, ("brn",)),
    CTAStation("41460", "Irving Park (Brown)", 41.9545, -87.6749, ("brn",)),
    CTAStation("41440", "Addison (Brown)", 41.9470, -87.6746, ("brn",)),
    CTAStation("41310", "Paulina", 41.9436, -87.6709, ("brn",)),
    CTAStation("40360", "Southport", 41.9437, -87.6636, ("brn",)),

    # --- Green Line ---
    CTAStation("40020", "Harlem/Lake", 41.8868, -87.8032, ("g",), is_terminal=True),
    CTAStation("41350", "Oak Park (Green)", 41.8870, -87.7938, ("g",)),
    CTAStation("40610", "Ridgeland", 41.8872, -87.7837, ("g",)),
    CTAStation("41260", "Austin (Green)", 41.8873, -87.7741, ("g",)),
    CTAStation("40280", "Central (Green)", 41.8874, -87.7657, ("g",)),
    CTAStation("40700", "Laramie", 41.8872, -87.7550, ("g",)),
    CTAStation("40480", "Cicero (Green)", 41.8865, -87.7447, ("g",)),
    CTAStation("40030", "Pulaski (Green)", 41.8854, -87.7254, ("g",)),
    CTAStation("41670", "Conservatory-Central Park", 41.8849, -87.7165, ("g",)),
    CTAStation("41070", "Kedzie (Green)", 41.8843, -87.7062, ("g",)),
    CTAStation("41360", "California (Green)", 41.8842, -87.6962, ("g",)),
    CTAStation("41710", "Damen (Green)", 41.8850, -87.6768, ("g",)),
    CTAStation("41690", "Cermak-McCormick Place", 41.8531, -87.6264, ("g",)),
    CTAStation("41120", "35th-Bronzeville-IIT", 41.8317, -87.6258, ("g",)),
    CTAStation("40300", "Indiana", 41.8217, -87.6214, ("g",)),
    CTAStation("41270", "43rd", 41.8165, -87.6190, ("g",)),
    CTAStation("41080", "47th (Green)", 41.8092, -87.6188, ("g",)),
    CTAStation("40130", "51st", 41.8021, -87.6185, ("g",)),
    CTAStation("40510", "Garfield (Green)", 41.7952, -87.6183, ("g",)),
    CTAStation("40940", "Halsted (Green)", 41.7789, -87.6442, ("g",)),
    CTAStation("40290", "Ashland/63rd", 41.7789, -87.6638, ("g",), is_terminal=True),
    CTAStation("41140", "King Drive", 41.7801, -87.6155, ("g",)),
    CTAStation("40720", "Cottage Grove", 41.7803, -87.6059, ("g",), is_terminal=True),

    # --- Orange Line ---
    CTAStation("40930", "Midway", 41.7866, -87.7379, ("org",), is_terminal=True),
    CTAStation("40960", "Pulaski (Orange)", 41.7998, -87.7245, ("org",)),
    CTAStation("41150", "Kedzie (Orange)", 41.8042, -87.7044, ("org",)),
    CTAStation("40310", "Western (Orange)", 41.8154, -87.6840, ("org",)),
    CTAStation("40120", "35th/Archer", 41.8294, -87.6806, ("org",)),
    CTAStation("41060", "Ashland (Orange)", 41.8392, -87.6653, ("org",)),
    CTAStation("41130", "Halsted (Orange)", 41.8468, -87.6481, ("org",)),

    # --- Purple Line ---
    CTAStation("41050", "Linden", 42.0732, -87.6907, ("p",), is_terminal=True),
    CTAStation("41250", "Central (Purple)", 42.0640, -87.6856, ("p",)),
    CTAStation("40400", "Noyes", 42.0583, -87.6833, ("p",)),
    CTAStation("40520", "Foster", 42.0542, -87.6836, ("p",)),
    CTAStation("40050", "Davis", 42.0477, -87.6835, ("p",)),
    CTAStation("40690", "Dempster", 42.0417, -87.6816, ("p",)),
    CTAStation("40270", "Main", 42.0335, -87.6795, ("p",)),
    CTAStation("40840", "South Blvd", 42.0276, -87.6783, ("p",)),

    # --- Pink Line ---
    CTAStation("40580", "54th/Cermak", 41.8518, -87.7567, ("pink",), is_terminal=True),
    CTAStation("40420", "Cicero (Pink)", 41.8518, -87.7453, ("pink",)),
    CTAStation("40600", "Kostner", 41.8538, -87.7332, ("pink",)),
    CTAStation("40150", "Pulaski (Pink)", 41.8537, -87.7243, ("pink",)),
    CTAStation("40780", "Central Park", 41.8538, -87.7148, ("pink",)),
    CTAStation("41040", "Kedzie (Pink)", 41.8540, -87.7054, ("pink",)),
    CTAStation("40440", "California (Pink)", 41.8542, -87.6948, ("pink",)),
    CTAStation("40740", "Western (Pink)", 41.8542, -87.6851, ("pink",)),
    CTAStation("40210", "Damen (Pink)", 41.8545, -87.6760, ("pink",)),
    CTAStation("40830", "18th", 41.8579, -87.6691, ("pink",)),
    CTAStation("41030", "Polk", 41.8716, -87.6695, ("pink",)),

    # --- Yellow Line ---
    CTAStation("40140", "Dempster-Skokie", 42.0389, -87.7519, ("y",), is_terminal=True),
    CTAStation("41680", "Oakton-Skokie", 42.0262, -87.7472, ("y",)),
)

STATION_BY_ID: Dict[str, CTAStation] = {s.station_id: s for s in STATIONS}

# Pre-indexed stations per route code for fast O(line_stops) nearest-station lookup.
STATIONS_BY_ROUTE: Dict[str, Tuple[CTAStation, ...]] = {
    code: tuple(s for s in STATIONS if code in s.lines)
    for code in ALL_ROUTE_CODES
}

# Ordered station-ID sequences representing real track topology for every line.
LINE_TRACKS: Dict[str, Tuple[Tuple[str, ...], ...]] = {
    "red": (
        (
            "40900", "41190", "40100", "41300", "40760", "40880", "41380",
            "40340", "41200", "40770", "40540", "40080", "41420", "41320",
            "41220", "40650", "40630", "41450", "40330", "41660", "41090",
            "40560", "41490", "41400", "41000", "40190", "41230", "41170",
            "40910", "40990", "40240", "41430", "40450",
        ),
    ),
    "blue": (
        (
            "40890", "40820", "40230", "40750", "41280", "41330", "40550",
            "41240", "40060", "41020", "40570", "40670", "40590", "40320",
            "41410", "40490", "40380", "40370", "40790", "40070", "41340",
            "40430", "40350", "40470", "40810", "40220", "40250", "40920",
            "40970", "40010", "40180", "40980", "40390",
        ),
    ),
    "brn": (
        (
            "41290", "41180", "40870", "41010", "41480", "40090", "41500",
            "41460", "41440", "41310", "40360", "41320", "41210", "40530",
            "41220", "40660", "40800", "40710", "40460",
            "40730", "40040", "40160", "40850", "40680", "41700", "40260",
            "40380", "40460",
        ),
    ),
    "g": (
        (
            "40020", "41350", "40610", "41260", "40280", "40700", "40480",
            "40030", "41670", "41070", "41360", "41710", "40170", "41510",
            "41160", "40380", "40260", "41700", "40680", "41400", "41690",
            "41120", "40300", "41270", "41080", "40130", "40510", "40940",
            "40290",
        ),
        (
            "40510", "41140", "40720",
        ),
    ),
    "org": (
        (
            "40930", "40960", "41150", "40310", "40120", "41060", "41130",
            "41400",
            "40850", "40160", "40040", "40730", "40380", "40260", "41700",
            "40680", "41400",
        ),
    ),
    "p": (
        (
            "41050", "41250", "40400", "40520", "40050", "40690", "40270",
            "40840", "40900", "40540", "41320", "41210", "40530", "41220",
            "40660", "40800", "40710", "40460",
            "40380", "40260", "41700", "40680", "40850", "40160", "40040",
            "40730", "40460",
        ),
    ),
    "pink": (
        (
            "40580", "40420", "40600", "40150", "40780", "41040", "40440",
            "40740", "40210", "40830", "41030", "40170", "41510", "41160",
            "40380", "40260", "41700", "40680", "40850", "40160", "40040",
            "40730", "41160",
        ),
    ),
    "y": (
        (
            "40140", "41680", "40900",
        ),
    ),
}

# Precomputed (lat, lon) polylines for each route (real GPS coordinates)
LINE_POLYLINES: Dict[str, List[List[Tuple[float, float]]]] = {
    code: [
        [(STATION_BY_ID[sid].lat, STATION_BY_ID[sid].lon) for sid in seg]
        for seg in segments
    ]
    for code, segments in LINE_TRACKS.items()
}

# Loop rectangle center (LOOP_CENTER_LAT/LON from cta_config.py) & virtual corner / Y-merge anchors.

VIRTUAL_NODES: Dict[str, Tuple[float, float]] = {
    "_LOOP_NW":     (41.8872, -87.6362),  # Lake & Wells junction tower
    "_LOOP_NE":     (41.8872, -87.6202),  # Lake & Wabash NE corner
    "_LOOP_SE":     (41.8746, -87.6202),  # Wabash & Van Buren SE corner
    "_LOOP_SW":     (41.8746, -87.6362),  # Wells & Van Buren SW corner
    "_WELLS_JOIN":  (41.8898, -87.6362),  # Exact vertical stem merge for Brown & Purple NW Y
    "_PINK_STEP_W": (41.8872, -87.6412),  # Clean 1-lane Pink step east of Clinton before Loop Y
    "_PINK_STEP_E": (41.8872, -87.6388),  # Exact horizontal stem merge for Pink NW Y
    "_SE_JOIN":     (41.8722, -87.6202),  # Exact vertical stem merge for Orange SE Y
    "_SE_BEND":     (41.8712, -87.6202),  # Concentric bend from Wabash into Roosevelt trunk
    "_ROOS_N":      (41.8678, -87.6254),  # Dense straight vertical (Red, Org, Grn) trunk start
    "_ROOS_S":      (41.8592, -87.6254),  # Dense straight vertical (Red, Org, Grn) trunk end
    "_BLUE_NW_B":   (41.9825, -87.7785),  # Kennedy E-W -> Milwaukee 45-deg bend
    "_BLUE_CL_W":   (41.8872, -87.6422),  # Blue NW diagonal crosses Green & Pink to Clark/Lake lane
    "_BLUE_CL_E":   (41.8872, -87.6298),  # Blue 90-deg turn south onto Dearborn St
    "_BLUE_SW":     (41.8712, -87.6298),  # Blue 90-deg turn straight west along Eisenhower
    "_BRN_RAV_N":   (41.9661, -87.6749),  # Brown Ravenswood NW 90-deg corner
    "_BRN_RAV_S":   (41.9398, -87.6749),  # Brown Ravenswood SW 90-deg corner (aligned with Belmont)
    "_RED_FULL_S":  (41.9212, -87.6560),  # Red merges onto fixed +1 column just south of Fullerton
    "_PINK_SW":     (41.8540, -87.6670),  # Pink Cermak -> Paulina 90-deg corner
    "_Y_SW":        (42.0191, -87.7495),  # Yellow Skokie Swift 90-deg corner
    "_G_63_JOIN":   (41.7845, -87.6186),  # Exact vertical stem merge for Green 63rd T-split
    "_G_63_T":      (41.7795, -87.6186),  # Green 63rd St T-junction
    "_RED_63_B":    (41.7745, -87.6309),  # Red Dan Ryan smooth shift south of 63rd
    "_RED_69_T":    (41.7720, -87.6250),
    "_RED_ST_N":    (41.8995, -87.6254),  # Red Clark/Division -> State St smooth bend
    "_WELLS_N":     (41.8942, -87.6362),  # Brown/Purple Wells St -> Sedgwick diagonal bend
    "_FULL_S":      (41.9154, -87.6560),  # Armitage -> Sedgwick diagonal bend
    "_G_SOUTH_B":   (41.8255, -87.6254),  # Green 35th-IIT -> Indiana step start
    "_G_SOUTH_E":   (41.8190, -87.6186),  # Green Indiana -> 43rd..Garfield straight vertical
}

# Normalized octilinear display coordinates (real GPS stays untouched on STATIONS).
DISPLAY_COORDS: Dict[str, Tuple[float, float]] = {
    # Loop box stations (spacious interior, State/Lake & HW Library vertically aligned west of Red)
    "40380": (41.8872, -87.6312),  # Clark/Lake
    "40260": (41.8872, -87.6269),  # State/Lake
    "41700": (41.8830, -87.6202),  # Washington/Wabash
    "40680": (41.8780, -87.6202),  # Adams/Wabash
    "40850": (41.8746, -87.6269),  # Harold Washington Library
    "40160": (41.8746, -87.6322),  # LaSalle/Van Buren
    "40040": (41.8780, -87.6362),  # Quincy
    "40730": (41.8830, -87.6362),  # Washington/Wells

    # North Main Shared (dead-straight vertical spine -87.6560 from Armitage -> Granville)
    "40460": (41.8914, -87.6362),  # Merchandise Mart
    "40710": (41.8992, -87.6410),  # Chicago (Brown)
    "40800": (41.9088, -87.6488),  # Sedgwick
    "40660": (41.9182, -87.6560),  # Armitage
    "41220": (41.9251, -87.6560),  # Fullerton
    "40530": (41.9302, -87.6560),  # Diversey
    "41210": (41.9350, -87.6560),  # Wellington
    "41320": (41.9398, -87.6560),  # Belmont

    # Red/Purple North (dead-straight vertical -87.6560 -> crisp NW diagonal to Howard)
    "41420": (41.9474, -87.6560),  # Addison (Red)
    "40080": (41.9538, -87.6560),  # Sheridan
    "40540": (41.9643, -87.6560),  # Wilson
    "40770": (41.9691, -87.6560),  # Lawrence
    "41200": (41.9735, -87.6560),  # Argyle
    "40340": (41.9780, -87.6560),  # Berwyn
    "41380": (41.9835, -87.6560),  # Bryn Mawr
    "40880": (41.9896, -87.6560),  # Thorndale
    "40760": (41.9937, -87.6560),  # Granville
    "41300": (42.0011, -87.6598),  # Loyola
    "40100": (42.0084, -87.6650),  # Morse
    "41190": (42.0145, -87.6695),  # Jarvis
    "40900": (42.0191, -87.6729),  # Howard

    # Red State St Subway (dead-straight vertical -87.6254) + collinear North/Clybourn -> Clark/Division
    "40650": (41.9110, -87.6395),  # North/Clybourn
    "40630": (41.9039, -87.6318),  # Clark/Division
    "41450": (41.8967, -87.6254),  # Chicago (Red)
    "40330": (41.8917, -87.6254),  # Grand (Red)
    "41660": (41.8846, -87.6254),  # Lake (Red)
    "41090": (41.8805, -87.6254),  # Monroe (Red)
    "40560": (41.8780, -87.6254),  # Jackson (Red)
    "41490": (41.8708, -87.6254),  # Harrison
    "41400": (41.8648, -87.6254),  # Roosevelt

    # Red Dan Ryan (straight upper & lower N-S)
    "41000": (41.8532, -87.6309),  # Cermak-Chinatown
    "40190": (41.8312, -87.6309),  # Sox-35th
    "41230": (41.8103, -87.6309),  # 47th (Red)
    "41170": (41.7954, -87.6309),  # Garfield (Red)
    "40910": (41.7825, -87.6309),  # 63rd (Red)
    "40990": (41.7684, -87.6250),  # 69th
    "40240": (41.7504, -87.6250),  # 79th
    "41430": (41.7354, -87.6250),  # 87th
    "40450": (41.7224, -87.6250),  # 95th/Dan Ryan

    # Blue Dearborn Subway (-87.6298) & Straight-West Eisenhower (41.8712)
    "40370": (41.8830, -87.6298),  # Washington (Blue)
    "40790": (41.8805, -87.6298),  # Monroe (Blue)
    "40070": (41.8780, -87.6298),  # Jackson (Blue)
    "41340": (41.8712, -87.6322),  # LaSalle (directly below LaSalle/VB)
    "40430": (41.8712, -87.6435),  # Clinton (Blue)
    "40350": (41.8712, -87.6510),  # UIC-Halsted
    "40470": (41.8712, -87.6595),  # Racine
    "40810": (41.8712, -87.6745),  # Illinois Medical District
    "40220": (41.8712, -87.6884),  # Western (Forest Park)
    "40250": (41.8712, -87.7060),  # Kedzie-Homan
    "40920": (41.8712, -87.7257),  # Pulaski (Blue)
    "40970": (41.8712, -87.7452),  # Cicero (Blue)
    "40010": (41.8712, -87.7768),  # Austin (Blue)
    "40180": (41.8712, -87.7916),  # Oak Park (Blue)
    "40980": (41.8712, -87.8070),  # Harlem (Forest Park)
    "40390": (41.8712, -87.8173),  # Forest Park

    # Blue O'Hare (straight horizontal Kennedy 41.9825 + crisp 45-deg Milwaukee diagonal)
    "40890": (41.9825, -87.9042),  # O'Hare
    "40820": (41.9825, -87.8594),  # Rosemont
    "40230": (41.9825, -87.8380),  # Cumberland
    "40750": (41.9825, -87.8089),  # Harlem (O'Hare)
    "41280": (41.9706, -87.7615),  # Jefferson Park
    "41330": (41.9615, -87.7485),  # Montrose (Blue)
    "40550": (41.9529, -87.7362),  # Irving Park (Blue)
    "41240": (41.9450, -87.7249),  # Addison (Blue)
    "40060": (41.9371, -87.7136),  # Belmont (Blue)
    "41020": (41.9293, -87.7025),  # Logan Square
    "40570": (41.9216, -87.6915),  # California (Blue)
    "40670": (41.9140, -87.6807),  # Western (O'Hare)
    "40590": (41.9065, -87.6700),  # Damen (Blue)
    "40320": (41.9012, -87.6624),  # Division
    "41410": (41.8961, -87.6551),  # Chicago (Blue)
    "40490": (41.8912, -87.6481),  # Grand (Blue)

    # Green Lake St West (straight horizontal 41.8872) & South (straight from Roosevelt -> 63rd T)
    "40020": (41.8872, -87.8032),  # Harlem/Lake
    "41350": (41.8872, -87.7938),  # Oak Park (Green)
    "40610": (41.8872, -87.7837),  # Ridgeland
    "41260": (41.8872, -87.7741),  # Austin (Green)
    "40280": (41.8872, -87.7657),  # Central (Green)
    "40700": (41.8872, -87.7550),  # Laramie
    "40480": (41.8872, -87.7447),  # Cicero (Green)
    "40030": (41.8872, -87.7254),  # Pulaski (Green)
    "41670": (41.8872, -87.7165),  # Conservatory-Central Park
    "41070": (41.8872, -87.7062),  # Kedzie (Green)
    "41360": (41.8872, -87.6962),  # California (Green)
    "41710": (41.8872, -87.6768),  # Damen (Green)
    "40170": (41.8872, -87.6670),  # Ashland (Lake)
    "41510": (41.8872, -87.6540),  # Morgan
    "41160": (41.8872, -87.6435),  # Clinton (Lake)
    "41690": (41.8531, -87.6254),  # Cermak-McCormick Place (straight vertical on +2 Roosevelt column)
    "41120": (41.8317, -87.6254),  # 35th-Bronzeville-IIT
    "40300": (41.8217, -87.6214),  # Indiana
    "41270": (41.8165, -87.6186),  # 43rd
    "41080": (41.8092, -87.6186),  # 47th (Green)
    "40130": (41.8021, -87.6186),  # 51st
    "40510": (41.7952, -87.6186),  # Garfield (Green)
    "40940": (41.7795, -87.6442),  # Halsted (Green)
    "40290": (41.7795, -87.6638),  # Ashland/63rd
    "41140": (41.7795, -87.6115),  # King Drive
    "40720": (41.7795, -87.6035),  # Cottage Grove

    # Brown Ravenswood (pure H 41.9661 -> pure V -87.6749 -> pure H 41.9398 straight into Belmont!)
    "41290": (41.9661, -87.7145),  # Kimball
    "41180": (41.9661, -87.7088),  # Kedzie (Brown)
    "40870": (41.9661, -87.7016),  # Francisco
    "41010": (41.9661, -87.6941),  # Rockwell
    "41480": (41.9661, -87.6885),  # Western (Brown)
    "40090": (41.9661, -87.6780),  # Damen (Brown)
    "41500": (41.9610, -87.6749),  # Montrose (Brown)
    "41460": (41.9540, -87.6749),  # Irving Park (Brown)
    "41440": (41.9470, -87.6749),  # Addison (Brown)
    "41310": (41.9398, -87.6692),  # Paulina
    "40360": (41.9398, -87.6625),  # Southport

    # Pink Cermak / Paulina (pure H 41.8540 -> pure V -87.6670 perpendicular over Blue)
    "40580": (41.8540, -87.7567),  # 54th/Cermak
    "40420": (41.8540, -87.7453),  # Cicero (Pink)
    "40600": (41.8540, -87.7332),  # Kostner
    "40150": (41.8540, -87.7243),  # Pulaski (Pink)
    "40780": (41.8540, -87.7148),  # Central Park
    "41040": (41.8540, -87.7054),  # Kedzie (Pink)
    "40440": (41.8540, -87.6948),  # California (Pink)
    "40740": (41.8540, -87.6851),  # Western (Pink)
    "40210": (41.8540, -87.6760),  # Damen (Pink)
    "40830": (41.8595, -87.6670),  # 18th
    "41030": (41.8752, -87.6670),  # Polk

    # Orange Midway (clean SW diagonal from Roosevelt)
    "40930": (41.7866, -87.7379),  # Midway
    "40960": (41.7968, -87.7215),  # Pulaski (Orange)
    "41150": (41.8058, -87.7044),  # Kedzie (Orange)
    "40310": (41.8168, -87.6895),  # Western (Orange)
    "40120": (41.8294, -87.6765),  # 35th/Archer
    "41060": (41.8392, -87.6635),  # Ashland (Orange)
    "41130": (41.8468, -87.6481),  # Halsted (Orange)

    # Purple Evanston (clean diagonal -> pure V -87.6834 -> clean diagonal to Linden)
    "41050": (42.0732, -87.6907),  # Linden
    "41250": (42.0645, -87.6865),  # Central (Purple)
    "40400": (42.0583, -87.6834),  # Noyes
    "40520": (42.0542, -87.6834),  # Foster
    "40050": (42.0477, -87.6834),  # Davis
    "40690": (42.0417, -87.6834),  # Dempster
    "40270": (42.0335, -87.6805),  # Main
    "40840": (42.0276, -87.6775),  # South Blvd

    # Yellow Skokie Swift (clean H from Howard -> 90-deg rounded N to Dempster-Skokie)
    "40140": (42.0389, -87.7495),  # Dempster-Skokie
    "41680": (42.0262, -87.7495),  # Oakton-Skokie
}

# Display sequences include octilinear corners, express pass-throughs, and Y-merge anchors.
# Returning hub stops remain at the tail so train projection maps every real LINE_TRACKS edge 1:1;
# Y_MERGE_DRAW_TRIM tells the canvas renderer where to stop/start drawing for seamless 1.0x Y-merges.
DISPLAY_TRACK_SEQUENCES: Dict[str, Tuple[Tuple[str, ...], ...]] = {
    "red": (
        (
            "40900", "41190", "40100", "41300", "40760", "40880", "41380",
            "40340", "41200", "40770", "40540", "40080", "41420", "41320",
            "41210", "40530", "41220", "_RED_FULL_S",
            "40650", "40630", "_RED_ST_N", "41450", "40330", "41660", "41090",
            "40560", "41490", "_ROOS_N", "41400", "_ROOS_S",
            "41000", "40190", "41230", "41170", "40910", "_RED_63_B", "_RED_69_T",
            "40990", "40240", "41430", "40450",
        ),
    ),
    "blue": (
        (
            "40890", "40820", "40230", "40750", "_BLUE_NW_B", "41280", "41330",
            "40550", "41240", "40060", "41020", "40570", "40670", "40590",
            "40320", "41410", "40490", "_BLUE_CL_W", "40380", "_BLUE_CL_E",
            "40370", "40790", "40070", "_BLUE_SW", "41340", "40430", "40350",
            "40470", "40810", "40220", "40250", "40920", "40970", "40010",
            "40180", "40980", "40390",
        ),
    ),
    "brn": (
        (
            "41290", "41180", "40870", "41010", "41480", "40090", "_BRN_RAV_N",
            "41500", "41460", "41440", "_BRN_RAV_S", "41310", "40360", "41320",
            "41210", "40530", "41220", "40660", "_FULL_S", "40800", "40710",
            "_WELLS_N", "40460", "_WELLS_JOIN", "_LOOP_NW", "40730", "40040",
            "_LOOP_SW", "40160", "40850", "_LOOP_SE", "40680", "41700",
            "_LOOP_NE", "40260", "40380", "_LOOP_NW", "_WELLS_JOIN", "40460",
        ),
    ),
    "g": (
        (
            "40020", "41350", "40610", "41260", "40280", "40700", "40480",
            "40030", "41670", "41070", "41360", "41710", "40170", "41510",
            "41160", "_PINK_STEP_W", "_PINK_STEP_E", "_LOOP_NW", "40380",
            "40260", "_LOOP_NE", "41700", "40680", "_LOOP_SE", "_SE_JOIN",
            "_SE_BEND", "_ROOS_N", "41400", "_ROOS_S", "41690", "41120",
            "_G_SOUTH_B", "40300", "_G_SOUTH_E", "41270", "41080", "40130",
            "40510", "_G_63_JOIN", "_G_63_T", "40940", "40290",
        ),
        (
            "40510", "_G_63_JOIN", "_G_63_T", "41140", "40720",
        ),
    ),
    "org": (
        (
            "40930", "40960", "41150", "40310", "40120", "41060", "41130",
            "_ROOS_S", "41400", "_ROOS_N", "_SE_BEND", "_SE_JOIN", "_LOOP_SE",
            "40850", "40160", "_LOOP_SW", "40040", "40730", "_LOOP_NW",
            "40380", "40260", "_LOOP_NE", "41700", "40680", "_LOOP_SE",
            "_SE_JOIN", "_SE_BEND", "_ROOS_N", "41400",
        ),
    ),
    "p": (
        (
            "41050", "41250", "40400", "40520", "40050", "40690", "40270",
            "40840", "40900",
            "41190", "40100", "41300", "40760", "40880", "41380", "40340",
            "41200", "40770", "40540", "40080", "41420", "41320",
            "41210", "40530", "41220", "40660", "_FULL_S", "40800", "40710",
            "_WELLS_N", "40460", "_WELLS_JOIN", "_LOOP_NW", "40380", "40260",
            "_LOOP_NE", "41700", "40680", "_LOOP_SE", "40850", "40160",
            "_LOOP_SW", "40040", "40730", "_LOOP_NW", "_WELLS_JOIN", "40460",
        ),
    ),
    "pink": (
        (
            "40580", "40420", "40600", "40150", "40780", "41040", "40440",
            "40740", "40210", "_PINK_SW", "40830", "41030", "40170", "41510",
            "41160", "_PINK_STEP_W", "_PINK_STEP_E", "_LOOP_NW", "40380",
            "40260", "_LOOP_NE", "41700", "40680", "_LOOP_SE", "40850",
            "40160", "_LOOP_SW", "40040", "40730", "_LOOP_NW", "_PINK_STEP_E",
            "_PINK_STEP_W", "41160",
        ),
    ),
    "y": (
        (
            "40140", "41680", "_Y_SW", "40900",
        ),
    ),
}

# Slice bounds (start_seq_idx, end_seq_idx_inclusive) for drawing tracks without retracing
# Y-junction stems (preventing 1.5x doubled stems while preserving full sequences for train projection).
Y_MERGE_DRAW_SLICE: Dict[Tuple[str, int], Tuple[int, int]] = {
    ("brn", 0):  (0, -2),   # stop cleanly at _WELLS_JOIN (exclude trailing 40460 retrace)
    ("p", 0):    (0, -2),   # stop cleanly at _WELLS_JOIN (exclude trailing 40460 retrace)
    ("pink", 0): (0, -3),   # stop cleanly at _PINK_STEP_E (exclude trailing _PINK_STEP_W, 41160)
    ("org", 0):  (0, -4),   # stop cleanly at _SE_JOIN (exclude trailing _SE_BEND, _ROOS_N, 41400)
    ("g", 1):    (1, -1),   # start cleanly at _G_63_JOIN (exclude leading 40510 retrace)
}

GLOBAL_LANE_ORDER: Tuple[str, ...] = ("y", "brn", "pink", "p", "red", "org", "g", "blue")
LOOP_ORDER_INNER_TO_OUTER: Tuple[str, ...] = ("pink", "org", "g", "p", "brn")

LOOP_NODE_IDS = frozenset(
    {
        "_LOOP_NW", "_LOOP_NE", "_LOOP_SE", "_LOOP_SW",
        "40380", "40260", "41700", "40680",
        "40850", "40160", "40040", "40730",
    }
)

# Fixed-column & zero-jog stem node sets for uniform parallel alignment.
WELLS_STEM_NODE_IDS = frozenset({"_WELLS_N", "40460", "_WELLS_JOIN", "_LOOP_NW"})
SE_STEM_NODE_IDS = frozenset({"_SE_BEND", "_SE_JOIN", "_LOOP_SE"})
LAKE_WEST_NODE_IDS = frozenset({"40170", "41510", "41160", "_PINK_STEP_W"})
ROOS_TRUNK_NODE_IDS = frozenset({"_ROOS_N", "41400", "_ROOS_S", "41690", "41120", "_G_SOUTH_B"})
NORTH_MAIN_NODE_IDS = frozenset(
    {
        "_FULL_S", "40660", "_RED_FULL_S", "41220", "40530", "41210", "41320",
        "41420", "40080", "40540", "40770", "41200", "40340", "41380", "40880", "40760",
    }
)

# Directed one-way Loop edges for crisp white directional chevrons:
# Brown runs counter-clockwise (outer); Purple, Orange, and Pink run clockwise.
LOOP_ONE_WAY_ARROWS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "brn":  (("40730", "40040"), ("40160", "40850"), ("40680", "41700"), ("40260", "40380")),
    "p":    (("40380", "40260"), ("41700", "40680"), ("40850", "40160"), ("40040", "40730")),
    "org":  (("40380", "40260"), ("41700", "40680"), ("40850", "40160"), ("40040", "40730")),
    "pink": (("40380", "40260"), ("41700", "40680"), ("40850", "40160"), ("40040", "40730")),
}

# Simplified Lake Michigan shoreline polygon
LAKE_MICHIGAN_POLYGON: Tuple[Tuple[float, float], ...] = (
    (42.095, -87.674), (42.075, -87.675), (42.055, -87.669), (42.035, -87.667),
    (42.018, -87.662), (41.995, -87.654), (41.972, -87.648), (41.948, -87.640),
    (41.925, -87.630), (41.908, -87.624), (41.893, -87.611), (41.883, -87.610),
    (41.868, -87.610), (41.855, -87.606), (41.832, -87.604), (41.810, -87.596),
    (41.792, -87.581), (41.765, -87.560), (41.730, -87.540), (41.695, -87.520),
    (41.695, -87.450), (42.095, -87.450),
)

# Subtle Chicago River reference line (flows cleanly between Clinton & Wells)
CHICAGO_RIVER_LINES: Tuple[Tuple[Tuple[float, float], ...], ...] = (
    (
        (41.975, -87.710), (41.950, -87.690), (41.928, -87.675),
        (41.906, -87.658), (41.893, -87.646), (41.8895, -87.6395),
        (41.8895, -87.622), (41.890, -87.609),
    ),
    (
        (41.8895, -87.6395), (41.874, -87.6395), (41.857, -87.640),
        (41.844, -87.654), (41.833, -87.678), (41.825, -87.715),
    ),
)

# Geographic reference labels shown softly on the white map
GEO_LABELS: Tuple[Tuple[str, float, float, int], ...] = (
    ("LAKE MICHIGAN", 41.915, -87.602, 10),
    ("CHICAGO", 41.882, -87.735, 11),
    ("EVANSTON", 42.049, -87.715, 9),
    ("SKOKIE", 42.038, -87.785, 8),
    ("OAK PARK", 41.896, -87.800, 8),
    ("O'HARE", 41.964, -87.900, 8),
    ("MIDWAY", 41.773, -87.742, 8),
    ("LOOP", 41.881, -87.629, 8),
)
