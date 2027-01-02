"""Pure geographic, corridor-lane, and train-projection math for the CTA network."""

from __future__ import annotations

from bisect import bisect_left
import math
from typing import Dict, List, Optional, Sequence, Tuple

from config import cta_config as cfg
from config import cta_internals_config as icfg
from engine.cta_network import (
    CTA_LINES,
    CTAStation,
    DISPLAY_COORDS,
    DISPLAY_TRACK_SEQUENCES,
    GLOBAL_LANE_ORDER,
    LAKE_WEST_NODE_IDS,
    LINE_TRACKS,
    LOOP_CENTER_LAT,
    LOOP_CENTER_LON,
    LOOP_NODE_IDS,
    LOOP_ONE_WAY_ARROWS,
    LOOP_ORDER_INNER_TO_OUTER,
    NORTH_MAIN_NODE_IDS,
    ROOS_TRUNK_NODE_IDS,
    SE_STEM_NODE_IDS,
    STATIONS,
    STATIONS_BY_ROUTE,
    STATION_BY_ID,
    VIRTUAL_NODES,
    WELLS_STEM_NODE_IDS,
    Y_MERGE_DRAW_SLICE,
)

# Shared spatial constants (re-exported via cta_data.py for compatibility).
_CHICAGO_COS_LAT = icfg.CHICAGO_COS_LAT
AT_STATION_MILES = cfg.AT_STATION_MILES
MOVEMENT_EPS_DEG = cfg.MOVEMENT_EPS_DEG

# Routes that traverse the elevated Loop in a single one-way direction (+1 in LINE_TRACKS).
_ONE_WAY_LOOP_ROUTES = frozenset({"brn", "org", "p", "pink"})

# Official CTA Train Tracker API (Appendix C) operational trDr -> LINE_TRACKS index direction
# on all two-way track segments (outside the one-way Loop).
_TRDR_TO_DIR_SIGN: Dict[str, Dict[str, int]] = {
    "red":  {"1": -1, "5": 1},  # 1=Howard, 5=95th/Dan Ryan
    "blue": {"1": -1, "5": 1},  # 1=O'Hare, 5=Forest Park
    "brn":  {"1": -1, "5": 1},  # 1=Kimball, 5=Loop
    "g":    {"1": -1, "5": 1},  # 1=Harlem/Lake, 5=Ashland-63rd/Cottage Grove
    "org":  {"1": 1, "5": -1},  # 1=Loop, 5=Midway
    "p":    {"1": -1, "5": 1},  # 1=Linden, 5=Howard/Loop
    "pink": {"1": 1, "5": -1},  # 1=Loop, 5=54th/Cermak
    "y":    {"1": -1, "5": 1},  # 1=Dempster-Skokie, 5=Howard
}


def get_display_latlon(node_id: str) -> Tuple[float, float]:
    """Return normalized schematic (lat, lon) for drawing tracks & nodes."""
    if node_id in DISPLAY_COORDS:
        return DISPLAY_COORDS[node_id]
    if node_id in VIRTUAL_NODES:
        return VIRTUAL_NODES[node_id]
    sta = STATION_BY_ID[node_id]
    return sta.lat, sta.lon


def _canonical_edge(a: str, b: str) -> Tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _is_loop_edge(a: str, b: str) -> bool:
    return a in LOOP_NODE_IDS and b in LOOP_NODE_IDS


def _compute_edge_offset(
    edge_key: Tuple[str, str],
    route_code: str,
    edge_lines: Dict[Tuple[str, str], List[str]],
    lane_gap_px: float,
) -> float:
    """Return signed perpendicular pixel offset along ``_canonical_screen_normal``."""
    lines = edge_lines.get(edge_key, [route_code])
    if len(lines) <= 1:
        return 0.0
    idx = lines.index(route_code)
    return (idx - (len(lines) - 1) / 2.0) * lane_gap_px


class RoundedPolyline(list):
    """Screen-space polyline with smooth concentric rounded corners.

    Subclasses ``list`` of ``(x, y)`` tuples for 100% compatibility with
    existing callers while carrying:
    - ``node_indices``: maps each index in ``DISPLAY_TRACK_SEQUENCES`` to its
      exact point index in this tessellated polyline.
    - ``draw_slice``: ``(start, stop)`` sub-slice to draw on canvas so Loop and
      T-junction Y-merges never double-stroke their shared base stem.
    - ``raw_points``: un-filleted screen coordinates 1:1 with the display seq.
    """

    def __init__(
        self,
        points: List[Tuple[float, float]],
        node_indices: List[int],
        draw_slice: Tuple[int, int],
        raw_points: List[Tuple[float, float]],
    ) -> None:
        super().__init__(points)
        self.node_indices = node_indices
        self.draw_slice = draw_slice
        self.raw_points = raw_points
        self._edge_arc_cache: Dict[
            Tuple[int, int],
            Tuple[Tuple[float, ...], float, Tuple[float, ...]],
        ] = {}

    def drawable_points(self) -> List[Tuple[float, float]]:
        """Return the Y-merge trimmed slice suitable for single-width canvas rendering."""
        start, stop = self.draw_slice
        return list(self[start:stop])


def _compute_span_arc_table(
    poly: Sequence[Tuple[float, float]],
    p_start: int,
    p_stop: int,
) -> Tuple[Tuple[float, ...], float, Tuple[float, ...]]:
    """Build ``(cum_end_lengths, total_len, sub_bearings)`` for ``poly[p_start:p_stop]``."""
    cum_end_lengths: List[float] = []
    sub_bearings: List[float] = []
    acc = 0.0
    for k in range(p_start, p_stop - 1):
        p0, p1 = poly[k], poly[k + 1]
        sdx = p1[0] - p0[0]
        sdy = p1[1] - p0[1]
        acc += math.hypot(sdx, sdy)
        cum_end_lengths.append(acc)
        sub_bearings.append((math.degrees(math.atan2(sdx, -sdy)) + 360.0) % 360.0)
    return tuple(cum_end_lengths), acc, tuple(sub_bearings)


def _canonical_screen_normal(
    a_id: str,
    b_id: str,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    loop_cx: float,
    loop_cy: float,
) -> Tuple[float, float]:
    """Return deterministic unit normal vector for a canonical track edge."""
    dx = bx - ax
    dy = by - ay
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return (0.0, 0.0)
    n1 = (-dy / length, dx / length)
    n2 = (dy / length, -dx / length)

    if _is_loop_edge(a_id, b_id):
        out_x = (ax + bx) * 0.5 - loop_cx
        out_y = (ay + by) * 0.5 - loop_cy
        return n1 if (n1[0] * out_x + n1[1] * out_y) >= 0.0 else n2

    # Diagonal connector between SE Wabash and Roosevelt must orient East/Southeast
    # so Orange stays west/NW and Green stays east/SE with zero crossing.
    if (a_id == "_SE_BEND" and b_id == "_ROOS_N") or (a_id == "_ROOS_N" and b_id == "_SE_BEND"):
        return n1 if n1[0] >= 0.0 else n2

    if abs(dy) >= abs(dx):
        return n1 if n1[0] >= 0.0 else n2
    return n1 if n1[1] <= 0.0 else n2


def _intersect_lines(
    p1: Tuple[float, float],
    d1: Tuple[float, float],
    p2: Tuple[float, float],
    d2: Tuple[float, float],
    max_miter: float = icfg.DEFAULT_MAX_MITER_PX,
    fallback: Optional[Tuple[float, float]] = None,
) -> Tuple[float, float]:
    """Intersect two 2D lines with angle/miter clamping for clean corridor bends."""
    len1 = math.hypot(d1[0], d1[1])
    len2 = math.hypot(d2[0], d2[1])
    cross = d1[0] * d2[1] - d1[1] * d2[0]
    if len1 < 1e-6 or len2 < 1e-6:
        return ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
    if abs(cross) / (len1 * len2) < icfg.MITER_MIN_SIN_ANGLE:
        return ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
    t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / cross
    ix = p1[0] + t * d1[0]
    iy = p1[1] + t * d1[1]
    ref = fallback or p1
    if math.hypot(ix - ref[0], iy - ref[1]) > max_miter:
        return ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
    return (ix, iy)


def round_polyline_corners(
    pts: List[Tuple[float, float]],
    offsets: List[float],
    is_loop_flags: List[bool],
    lane_gap_px: float,
    base_corner_r: float,
    arc_steps: int = icfg.CORNER_ARC_STEPS,
) -> Tuple[List[Tuple[float, float]], List[int]]:
    """Tessellate sharp bends into mathematically concentric circular arcs.

    Returns ``(rounded_points, node_indices)`` where ``node_indices[i]`` gives
    the index in ``rounded_points`` corresponding to original vertex ``pts[i]``.
    """
    n = len(pts)
    if n < 2:
        return list(pts), list(range(n))

    out: List[Tuple[float, float]] = [pts[0]]
    node_indices: List[int] = [0]

    for i in range(1, n - 1):
        p_prev, p_curr, p_next = pts[i - 1], pts[i], pts[i + 1]
        v1x, v1y = p_prev[0] - p_curr[0], p_prev[1] - p_curr[1]
        v2x, v2y = p_next[0] - p_curr[0], p_next[1] - p_curr[1]
        l1 = math.hypot(v1x, v1y)
        l2 = math.hypot(v2x, v2y)
        if l1 < 1.5 or l2 < 1.5:
            out.append(p_curr)
            node_indices.append(len(out) - 1)
            continue

        u1x, u1y = v1x / l1, v1y / l1
        u2x, u2y = v2x / l2, v2y / l2
        dot = max(-1.0, min(1.0, u1x * u2x + u1y * u2y))
        angle = math.acos(dot)
        if angle > math.pi - 0.06 or angle < 0.25:
            out.append(p_curr)
            node_indices.append(len(out) - 1)
            continue

        is_lp = is_loop_flags[i]
        off = offsets[i]
        if is_lp:
            center_r = max(lane_gap_px * icfg.LOOP_CORNER_MIN_GAP_MULT, min(base_corner_r, icfg.LOOP_CORNER_RADIUS_CAP_PX))
            r_target = max(icfg.MIN_CORNER_RADIUS_PX, center_r + off)
        else:
            center_r = min(base_corner_r * icfg.OUTER_CORNER_RADIUS_SCALE, icfg.OUTER_CORNER_RADIUS_CAP_PX)
            r_target = max(icfg.MIN_CORNER_RADIUS_PX, center_r + off * icfg.OUTER_CORNER_OFFSET_SCALE)

        tan_half = math.tan((math.pi - angle) * 0.5)
        max_trim = min(l1, l2) * (icfg.LOOP_CORNER_MAX_TRIM_FRAC if is_lp else icfg.OUTER_CORNER_MAX_TRIM_FRAC)
        trim = min(r_target * tan_half, max_trim)
        if trim < icfg.MIN_CORNER_TRIM_PX or tan_half < 1e-6:
            out.append(p_curr)
            node_indices.append(len(out) - 1)
            continue

        r_eff = trim / tan_half
        ax, ay = p_curr[0] + u1x * trim, p_curr[1] + u1y * trim
        bx, by = p_curr[0] + u2x * trim, p_curr[1] + u2y * trim

        # Arc center along interior angle bisector
        bis_x, bis_y = u1x + u2x, u1y + u2y
        bis_len = math.hypot(bis_x, bis_y)
        sin_half = math.sin(angle * 0.5)
        if bis_len < 1e-6 or sin_half < 1e-6:
            out.append(p_curr)
            node_indices.append(len(out) - 1)
            continue

        dist_c = r_eff / sin_half
        cx = p_curr[0] + (bis_x / bis_len) * dist_c
        cy = p_curr[1] + (bis_y / bis_len) * dist_c

        a0 = math.atan2(ay - cy, ax - cx)
        a1 = math.atan2(by - cy, bx - cx)
        da = ((a1 - a0 + math.pi) % (2.0 * math.pi)) - math.pi

        start_idx = len(out)
        for step in range(arc_steps + 1):
            ang = a0 + da * (step / arc_steps)
            out.append((cx + r_eff * math.cos(ang), cy + r_eff * math.sin(ang)))
        node_indices.append(start_idx + (arc_steps // 2))

    out.append(pts[-1])
    node_indices.append(len(out) - 1)
    return out, node_indices


def _resolve_segment_offset(
    code: str,
    a_id: str,
    b_id: str,
    ek: Tuple[str, str],
    visible_set: set,
    edge_lines: Dict[Tuple[str, str], List[str]],
    west_lines: List[str],
    east_lines: List[str],
    g_north_off: float,
    pk_north_off: float,
    lane_gap_px: float,
) -> float:
    """Resolve signed perpendicular offset for one segment edge along its normal."""
    if (
        code == "blue"
        and (a_id == "40380" or b_id == "40380")
        and (
            a_id in ("_BLUE_CL_W", "_BLUE_CL_E")
            or b_id in ("_BLUE_CL_W", "_BLUE_CL_E")
        )
    ):
        # Blue runs directly underneath innermost Pink along Clark/Lake.
        return pk_north_off - lane_gap_px

    if code in ("brn", "p") and a_id in WELLS_STEM_NODE_IDS and b_id in WELLS_STEM_NODE_IDS:
        # North Wells stem locks pixel-exact to West Loop outer two lanes.
        if code in west_lines:
            idx = west_lines.index(code)
            return -(idx - (len(west_lines) - 1) / 2.0) * lane_gap_px
        return 0.0

    if code in ("org", "g") and a_id in SE_STEM_NODE_IDS and b_id in SE_STEM_NODE_IDS:
        # SE Wabash stem locks pixel-exact to East Loop Orange/Green lanes.
        if code in east_lines:
            idx = east_lines.index(code)
            return (idx - (len(east_lines) - 1) / 2.0) * lane_gap_px
        return 0.0

    if a_id in ROOS_TRUNK_NODE_IDS and b_id in ROOS_TRUNK_NODE_IDS:
        # Roosevelt vertical trunk: Red=0 (no slant from Harrison), Org=+1g, Grn=+2g.
        if code == "red":
            return 0.0
        if code == "org":
            return lane_gap_px if "red" in visible_set else 0.0
        if code == "g":
            return (
                (lane_gap_px if "red" in visible_set else 0.0)
                + (lane_gap_px if "org" in visible_set else 0.0)
            )
        return 0.0

    if a_id in NORTH_MAIN_NODE_IDS and b_id in NORTH_MAIN_NODE_IDS:
        # Fixed non-shifting vertical North Main spine: Brown=-1g, Purple=0, Red=+1g.
        if code == "brn":
            return -lane_gap_px
        if code == "p":
            return 0.0
        if code == "red":
            return lane_gap_px
        return 0.0

    if code in ("g", "pink") and a_id in LAKE_WEST_NODE_IDS and b_id in LAKE_WEST_NODE_IDS:
        # West Lake St (Ashland -> Morgan -> Clinton -> _PINK_STEP_W): Green straight, Pink 1 lane below.
        return g_north_off if code == "g" else (g_north_off - lane_gap_px)

    if code == "g" and (
        (a_id == "_PINK_STEP_W" and b_id == "_PINK_STEP_E")
        or (a_id == "_PINK_STEP_E" and b_id == "_LOOP_NW")
    ):
        return g_north_off

    if code == "pink" and (
        (a_id == "_PINK_STEP_E" and b_id == "_LOOP_NW")
        or (b_id == "_PINK_STEP_E" and a_id == "_LOOP_NW")
    ):
        # Pink NW stem locks pixel-exact to Pink's North Loop lane (Orange-style Y-merge).
        return pk_north_off

    return _compute_edge_offset(ek, code, edge_lines, lane_gap_px)


_Y_MERGE_STEM_DIRS: Dict[str, Tuple[float, float]] = {
    "_WELLS_JOIN": (0.0, -1.0),
    "_SE_JOIN": (0.0, 1.0),
    "_PINK_STEP_E": (-1.0, 0.0),
}


def _apply_y_merge_anti_foldback(
    seq: Tuple[str, ...],
    raw_pts: List[Tuple[float, float]],
    code: str,
    seg_idx: int,
    lane_gap_px: float,
) -> Tuple[int, int]:
    """Resolve Y-merge draw slice indices and clamp low-zoom stem foldback."""
    trim_spec = Y_MERGE_DRAW_SLICE.get((code, seg_idx))
    if trim_spec is None:
        return 0, len(seq) - 1

    s0, s1 = trim_spec
    seq_start = s0 if s0 >= 0 else len(seq) + s0
    seq_end = s1 if s1 >= 0 else len(seq) + s1
    end_nid = seq[seq_end]
    stem_dir = _Y_MERGE_STEM_DIRS.get(end_nid)
    if stem_dir is not None and seq_end >= 1:
        p_corner = raw_pts[seq_end - 1]
        p_end = raw_pts[seq_end]
        proj = (p_end[0] - p_corner[0]) * stem_dir[0] + (p_end[1] - p_corner[1]) * stem_dir[1]
        min_ahead = max(icfg.Y_MERGE_MIN_AHEAD_PX, lane_gap_px * icfg.Y_MERGE_MIN_AHEAD_GAP_MULT)
        if proj < min_ahead:
            raw_pts[seq_end] = (
                p_corner[0] + stem_dir[0] * min_ahead,
                p_corner[1] + stem_dir[1] * min_ahead,
            )
    return seq_start, seq_end


def compute_corridor_lanes(
    visible_routes: Tuple[str, ...],
    geo_to_screen,
    lane_gap_px: float = icfg.DEFAULT_LANE_GAP_PX,
    corner_radius_px: Optional[float] = None,
) -> Tuple[
    Dict[str, List[RoundedPolyline]],
    Dict[str, Dict[str, Tuple[float, float]]],
    Dict[Tuple[str, str], Tuple[str, ...]],
]:
    """Compute clean, non-crossing, concentric-rounded parallel track lanes."""
    loop_cx, loop_cy = geo_to_screen(LOOP_CENTER_LAT, LOOP_CENTER_LON)
    visible_set = set(visible_routes)
    base_corner_r = (
        corner_radius_px
        if corner_radius_px is not None
        else max(
            icfg.CORNER_RADIUS_MIN_PX,
            min(icfg.CORNER_RADIUS_MAX_PX, lane_gap_px * icfg.CORNER_RADIUS_DEFAULT_GAP_MULT),
        )
    )

    edge_sets: Dict[Tuple[str, str], set] = {}
    for code in visible_routes:
        for seq in DISPLAY_TRACK_SEQUENCES.get(code, ()):
            for i in range(len(seq) - 1):
                ek = _canonical_edge(seq[i], seq[i + 1])
                edge_sets.setdefault(ek, set()).add(code)

    edge_lines: Dict[Tuple[str, str], List[str]] = {}
    for ek, codes in edge_sets.items():
        order = LOOP_ORDER_INNER_TO_OUTER if _is_loop_edge(ek[0], ek[1]) else GLOBAL_LANE_ORDER
        edge_lines[ek] = sorted(codes, key=lambda c: order.index(c))

    # Precompute Loop lane references so approaching stems lock 0.00px flush.
    north_lines = edge_lines.get(_canonical_edge("40380", "40260"), [])
    west_lines = edge_lines.get(_canonical_edge("_LOOP_NW", "40730"), [])
    east_lines = edge_lines.get(_canonical_edge("40680", "_LOOP_SE"), [])
    g_north_off = (
        (north_lines.index("g") - (len(north_lines) - 1) / 2.0) * lane_gap_px
        if "g" in north_lines
        else 0.0
    )
    pk_north_off = (
        (north_lines.index("pink") - (len(north_lines) - 1) / 2.0) * lane_gap_px
        if "pink" in north_lines
        else -lane_gap_px
    )

    route_screen_polylines: Dict[str, List[RoundedPolyline]] = {}
    station_line_pos: Dict[str, Dict[str, Tuple[float, float]]] = {}

    for code in visible_routes:
        segs_out: List[RoundedPolyline] = []
        for seg_idx, seq in enumerate(DISPLAY_TRACK_SEQUENCES.get(code, ())):
            base_pts = [geo_to_screen(*get_display_latlon(nid)) for nid in seq]
            seg_lines: List[Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float]]] = []
            seg_offsets: List[float] = []

            for i in range(len(seq) - 1):
                a_id, b_id = seq[i], seq[i + 1]
                ax, ay = base_pts[i]
                bx, by = base_pts[i + 1]
                ek = _canonical_edge(a_id, b_id)
                nx, ny = _canonical_screen_normal(
                    ek[0], ek[1], ax, ay, bx, by, loop_cx, loop_cy
                )

                # Clean 1-lane Pink step strictly between _PINK_STEP_W and _PINK_STEP_E west of Wells.
                if code == "pink" and (
                    (a_id == "_PINK_STEP_W" and b_id == "_PINK_STEP_E")
                    or (a_id == "_PINK_STEP_E" and b_id == "_PINK_STEP_W")
                ):
                    off_w = g_north_off - lane_gap_px
                    off_e = pk_north_off
                    off_a, off_b = (off_w, off_e) if a_id == "_PINK_STEP_W" else (off_e, off_w)
                    seg_lines.append(
                        (
                            (ax + nx * off_a, ay + ny * off_a),
                            (bx + nx * off_b, by + ny * off_b),
                            (bx - ax, by - ay),
                        )
                    )
                    seg_offsets.append(off_e)
                    continue

                offset = _resolve_segment_offset(
                    code=code,
                    a_id=a_id,
                    b_id=b_id,
                    ek=ek,
                    visible_set=visible_set,
                    edge_lines=edge_lines,
                    west_lines=west_lines,
                    east_lines=east_lines,
                    g_north_off=g_north_off,
                    pk_north_off=pk_north_off,
                    lane_gap_px=lane_gap_px,
                )
                seg_lines.append(
                    (
                        (ax + nx * offset, ay + ny * offset),
                        (bx + nx * offset, by + ny * offset),
                        (bx - ax, by - ay),
                    )
                )
                seg_offsets.append(offset)

            raw_pts: List[Tuple[float, float]] = []
            node_offsets: List[float] = []
            is_loop_flags: List[bool] = []
            for i, nid in enumerate(seq):
                if i == 0:
                    pt = seg_lines[0][0]
                elif i == len(seq) - 1:
                    pt = seg_lines[-1][1]
                elif code == "pink" and nid == "_PINK_STEP_W":
                    pt = seg_lines[i][0] if seq[i + 1] == "_PINK_STEP_E" else seg_lines[i - 1][1]
                elif code == "pink" and nid == "_PINK_STEP_E" and (
                    seq[i - 1] == "_PINK_STEP_W" or seq[i + 1] == "_PINK_STEP_W"
                ):
                    pt = seg_lines[i - 1][1] if seq[i - 1] == "_PINK_STEP_W" else seg_lines[i][0]
                elif code == "blue" and nid == "_BLUE_CL_W":
                    # Extend Blue's NW diagonal cleanly past Green & Pink to exact y = yN_blue,
                    # then dead-straight parallel below Pink into Clark/Lake.
                    _, prev_end, prev_dir = seg_lines[i - 1]
                    next_start, next_end, next_dir = seg_lines[i]
                    ix, _ = _intersect_lines(
                        prev_end,
                        prev_dir,
                        next_start,
                        next_dir,
                        max_miter=max(icfg.BLUE_CL_MITER_MIN_PX, lane_gap_px * icfg.BLUE_CL_MITER_GAP_MULT),
                        fallback=base_pts[i],
                    )
                    pt = (min(ix, next_end[0] - 2.0), next_start[1])
                else:
                    _, prev_end, prev_dir = seg_lines[i - 1]
                    next_start, _, next_dir = seg_lines[i]
                    pt = _intersect_lines(
                        prev_end,
                        prev_dir,
                        next_start,
                        next_dir,
                        max_miter=max(icfg.NODE_MITER_MIN_PX, lane_gap_px * icfg.NODE_MITER_GAP_MULT),
                        fallback=base_pts[i],
                    )
                raw_pts.append(pt)
                avg_off = (
                    seg_offsets[0]
                    if i == 0
                    else (
                        seg_offsets[-1]
                        if i == len(seq) - 1
                        else (seg_offsets[i - 1] + seg_offsets[i]) * 0.5
                    )
                )
                node_offsets.append(avg_off)
                is_loop_flags.append(nid in LOOP_NODE_IDS)

                if nid in STATION_BY_ID and code in STATION_BY_ID[nid].lines:
                    station_line_pos.setdefault(nid, {})
                    if code not in station_line_pos[nid]:
                        station_line_pos[nid][code] = pt

            seq_start, seq_end = _apply_y_merge_anti_foldback(
                seq, raw_pts, code, seg_idx, lane_gap_px
            )

            rounded_pts, node_indices = round_polyline_corners(
                raw_pts,
                node_offsets,
                is_loop_flags,
                lane_gap_px=lane_gap_px,
                base_corner_r=base_corner_r,
            )

            segs_out.append(
                RoundedPolyline(
                    points=rounded_pts,
                    node_indices=node_indices,
                    draw_slice=(node_indices[seq_start], node_indices[seq_end] + 1),
                    raw_points=raw_pts,
                )
            )
        route_screen_polylines[code] = segs_out

    return route_screen_polylines, station_line_pos, {k: tuple(v) for k, v in edge_lines.items()}


def _project_point_to_segment(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> Tuple[float, float]:
    """Return ``(t, dist_sq)`` projecting point ``(px, py)`` onto segment AB."""
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    t = 0.0 if len_sq <= 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
    qx = ax + t * dx
    qy = ay + t * dy
    return t, (px - qx) ** 2 + (py - qy) ** 2


def _angular_diff_deg(a: float, b: float) -> float:
    """Return smallest unsigned angular difference in degrees ``[0, 180]``."""
    return abs(((a - b + 180.0) % 360.0) - 180.0)


def _align_heading(segment_bearing: float, target_heading: float) -> float:
    """Flip ``segment_bearing`` by 180° if opposite to ``target_heading``."""
    return (segment_bearing + 180.0) % 360.0 if _angular_diff_deg(segment_bearing, target_heading) > 90.0 else segment_bearing


def _find_closest_real_edge(
    lat: float,
    lon: float,
    route_code: str,
    heading_deg: float,
) -> Optional[Tuple[int, int, float, float, float, float, float, float]]:
    """Return ``(seg_idx, edge_idx, t, a_lat, a_lon, b_lat, b_lon, aligned_bearing)``."""
    edges = _REAL_TRACK_EDGES.get(route_code)
    if not edges:
        return None

    best_dist_sq = float("inf")
    best_seg = 0
    best_edge = 0
    best_t = 0.0
    best_a_lat = lat
    best_a_lon = lon
    best_b_lat = lat
    best_b_lon = lon
    best_bearing = heading_deg
    px, py = lon * _CHICAGO_COS_LAT, lat

    for seg_idx, edge_idx, a_lat, a_lon, b_lat, b_lon, ax, dx, dy, len_sq, seg_brng in edges:
        t = 0.0 if len_sq <= 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - a_lat) * dy) / len_sq))
        qx = ax + t * dx
        qy = a_lat + t * dy
        dist_sq = (px - qx) ** 2 + (py - qy) ** 2
        if dist_sq < best_dist_sq:
            best_dist_sq = dist_sq
            best_seg = seg_idx
            best_edge = edge_idx
            best_t = t
            best_a_lat = a_lat
            best_a_lon = a_lon
            best_b_lat = b_lat
            best_b_lon = b_lon
            best_bearing = seg_brng

    return (
        best_seg,
        best_edge,
        best_t,
        best_a_lat,
        best_a_lon,
        best_b_lat,
        best_b_lon,
        _align_heading(best_bearing, heading_deg),
    )


def match_train_to_real_segment(
    raw_lat: float,
    raw_lon: float,
    route_code: str,
    heading_deg: float,
) -> Tuple[int, int, float, float]:
    """Match a train's raw GPS coordinate onto ``(seg_idx, edge_idx, t, heading)``.

    Cacheable across 1-second UI ticks & hover redraws because GPS telemetry
    only changes when a fresh API poll arrives.
    """
    hit = _find_closest_real_edge(raw_lat, raw_lon, route_code, heading_deg)
    if hit is None:
        return 0, 0, 0.0, heading_deg
    seg_idx, edge_idx, t, _a_lat, _a_lon, _b_lat, _b_lon, aligned_bearing = hit
    return seg_idx, edge_idx, t, aligned_bearing


def project_train_to_screen_lane(
    raw_lat: float,
    raw_lon: float,
    route_code: str,
    heading_deg: float,
    route_screen_polylines: Dict[str, List[List[Tuple[float, float]]]],
    geo_to_screen,
    cached_match: Optional[Tuple[int, int, float, float]] = None,
    dir_sign: Optional[int] = None,
) -> Tuple[float, float, float]:
    """Project a train onto its own normalized, offset screen-space track lane."""
    screen_polys = route_screen_polylines.get(route_code, ())
    if not screen_polys:
        sx, sy = geo_to_screen(raw_lat, raw_lon)
        return sx, sy, heading_deg

    best_seg, best_edge, best_t, best_heading = (
        cached_match
        if cached_match is not None
        else match_train_to_real_segment(raw_lat, raw_lon, route_code, heading_deg)
    )

    disp_poly = screen_polys[best_seg] if 0 <= best_seg < len(screen_polys) else None
    disp_span = _REAL_TO_DISPLAY_SLICE.get((route_code, best_seg, best_edge)) if disp_poly is not None else None

    if disp_poly is not None and disp_span is not None:
        # Determine travel sign along the display polyline from dir_sign (or best_heading vs real edge).
        # Using polyline orientation directly avoids 180-deg arrow flips on sharp schematic corners.
        if dir_sign is not None:
            edge_dir = 1 if dir_sign >= 0 else -1
        else:
            real_fwd = get_real_edge_bearing(route_code, best_seg, best_edge)
            if real_fwd is not None:
                edge_dir = 1 if _angular_diff_deg(real_fwd, best_heading) <= 90.0 else -1
            else:
                edge_dir = 1

        ia, ib = disp_span
        node_idxs = getattr(disp_poly, "node_indices", None)
        if node_idxs is not None and ib < len(node_idxs):
            p_start, p_stop = node_idxs[ia], node_idxs[ib] + 1
        else:
            p_start, p_stop = ia, ib + 1
        n_sub = p_stop - p_start - 1
        if n_sub > 0:
            arc_cache = getattr(disp_poly, "_edge_arc_cache", None)
            if arc_cache is not None:
                span_key = (p_start, p_stop)
                arc_data = arc_cache.get(span_key)
                if arc_data is None:
                    arc_data = _compute_span_arc_table(disp_poly, p_start, p_stop)
                    arc_cache[span_key] = arc_data
            else:
                arc_data = _compute_span_arc_table(disp_poly, p_start, p_stop)

            cum_end_lengths, total_len, sub_bearings = arc_data
            target_d = best_t * total_len
            k = bisect_left(cum_end_lengths, target_d)
            if k >= n_sub:
                k = n_sub - 1
            prev_acc = 0.0 if k == 0 else cum_end_lengths[k - 1]
            slen = cum_end_lengths[k] - prev_acc
            local_t = 0.0 if slen < 1e-6 else max(0.0, min(1.0, (target_d - prev_acc) / slen))
            p0, p1 = disp_poly[p_start + k], disp_poly[p_start + k + 1]
            sx = p0[0] + local_t * (p1[0] - p0[0])
            sy = p0[1] + local_t * (p1[1] - p0[1])
            scr_brng = sub_bearings[k]
            oriented = scr_brng if edge_dir >= 0 else (scr_brng + 180.0) % 360.0
            return sx, sy, oriented

    # Fallback: nearest point on the rendered offset screen polyline
    raw_sx, raw_sy = geo_to_screen(raw_lat, raw_lon)
    best_px, best_py, best_d2, best_brng = raw_sx, raw_sy, float("inf"), best_heading
    for poly in screen_polys:
        for i in range(len(poly) - 1):
            ax, ay = poly[i]
            bx, by = poly[i + 1]
            t, d2 = _project_point_to_segment(raw_sx, raw_sy, ax, ay, bx, by)
            if d2 < best_d2:
                best_d2 = d2
                best_px = ax + t * (bx - ax)
                best_py = ay + t * (by - ay)
                scr_brng = (math.degrees(math.atan2(bx - ax, -(by - ay))) + 360.0) % 360.0
                best_brng = _align_heading(scr_brng, best_heading)
    return best_px, best_py, best_brng


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two WGS84 coordinates in statute miles."""
    radius_mi = icfg.EARTH_RADIUS_MILES
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return 2.0 * radius_mi * math.asin(min(1.0, math.sqrt(a)))


def bearing_degrees(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compass bearing (0=N, 90=E, 180=S, 270=W) from point 1 to point 2."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_lambda = math.radians(lon2 - lon1)
    y = math.sin(d_lambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lambda)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def compass_label(heading: float) -> str:
    """Convert a 0..360 degree heading into an 8-wind compass direction."""
    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    idx = int(((heading % 360.0) + 22.5) // 45.0) % 8
    return dirs[idx]


def nearest_station(
    lat: float,
    lon: float,
    route_code: Optional[str] = None,
) -> Tuple[CTAStation, float]:
    """Return ``(nearest_station, distance_miles)`` using pre-indexed line lookup."""
    candidates = STATIONS_BY_ROUTE.get(route_code) if route_code else None
    if not candidates:
        candidates = STATIONS

    best_station = candidates[0]
    best_dist = haversine_miles(lat, lon, best_station.lat, best_station.lon)
    for station in candidates[1:]:
        dist = haversine_miles(lat, lon, station.lat, station.lon)
        if dist < best_dist:
            best_dist = dist
            best_station = station
    return best_station, best_dist


def snap_to_line_track(
    lat: float,
    lon: float,
    route_code: str,
    heading_deg: float = 0.0,
) -> Tuple[float, float, float]:
    """Project a train's raw lat/lon onto the nearest segment of its real GPS track."""
    hit = _find_closest_real_edge(lat, lon, route_code, heading_deg)
    if hit is None:
        return lat, lon, heading_deg
    _seg_idx, _edge_idx, t, a_lat, a_lon, b_lat, b_lon, aligned_bearing = hit
    return a_lat + t * (b_lat - a_lat), a_lon + t * (b_lon - a_lon), aligned_bearing


def format_direction_label(
    route_code: str,
    tr_dr: str,
    dest_name: str,
    heading_deg: float = 0.0,
) -> str:
    """Return a readable direction string like ``N → Howard`` or ``NW → O'Hare``."""
    line = CTA_LINES.get(route_code)
    if tr_dr == "1" and line:
        cardinal = line.dir1_label
    elif tr_dr == "5" and line:
        cardinal = line.dir5_label
    elif heading_deg:
        cardinal = compass_label(heading_deg)
    else:
        cardinal = compass_label(0.0)

    clean_dest = (dest_name or "").strip()
    return f"{cardinal} → {clean_dest}" if clean_dest else cardinal


def validate_map_data() -> List[str]:
    """Validate internal consistency of stations, colors, tracks, and display topology."""
    errors: List[str] = []
    valid_nodes = set(STATION_BY_ID) | set(VIRTUAL_NODES)

    for code, line in CTA_LINES.items():
        if not (len(line.color) == 7 and line.color.startswith("#")):
            errors.append(f"Line {code} has invalid color {line.color!r}")
        real_segs = LINE_TRACKS.get(code, ())
        if not real_segs:
            errors.append(f"Line {code} has no track segments")
        disp_segs = DISPLAY_TRACK_SEQUENCES.get(code, ())
        if len(disp_segs) != len(real_segs):
            errors.append(
                f"Line {code} segment count mismatch: LINE_TRACKS={len(real_segs)} vs DISPLAY={len(disp_segs)}"
            )
        for seg_idx, seg in enumerate(real_segs):
            if len(seg) < 2:
                errors.append(f"Line {code} segment {seg_idx} has fewer than 2 stations")
            for sid in seg:
                if sid not in STATION_BY_ID:
                    errors.append(f"Line {code} references unknown station ID {sid}")
            if seg_idx < len(disp_segs):
                for e_idx in range(len(seg) - 1):
                    if (code, seg_idx, e_idx) not in _REAL_TO_DISPLAY_SLICE:
                        errors.append(
                            f"Line {code} seg {seg_idx} edge {seg[e_idx]}->{seg[e_idx + 1]} "
                            f"missing monotonic match in DISPLAY_TRACK_SEQUENCES"
                        )
        for seg_idx, dseq in enumerate(disp_segs):
            for nid in dseq:
                if nid not in valid_nodes:
                    errors.append(f"DISPLAY_TRACK_SEQUENCES[{code}][{seg_idx}] unknown node {nid!r}")

    for (code, seg_idx), (s0, s1) in Y_MERGE_DRAW_SLICE.items():
        disp_segs = DISPLAY_TRACK_SEQUENCES.get(code, ())
        if seg_idx < 0 or seg_idx >= len(disp_segs):
            errors.append(f"Y_MERGE_DRAW_SLICE references invalid segment ({code}, {seg_idx})")
            continue
        seq_len = len(disp_segs[seg_idx])
        i0 = s0 if s0 >= 0 else seq_len + s0
        i1 = s1 if s1 >= 0 else seq_len + s1
        if not (0 <= i0 < i1 < seq_len):
            errors.append(f"Y_MERGE_DRAW_SLICE[({code}, {seg_idx})] out of bounds: ({i0}, {i1}) for len {seq_len}")

    for code, pairs in LOOP_ONE_WAY_ARROWS.items():
        if code not in DISPLAY_TRACK_SEQUENCES:
            errors.append(f"LOOP_ONE_WAY_ARROWS unknown route {code!r}")
            continue
        dseq = DISPLAY_TRACK_SEQUENCES[code][0]
        for a_id, b_id in pairs:
            if not any(dseq[i] == a_id and dseq[i + 1] == b_id for i in range(len(dseq) - 1)):
                errors.append(f"LOOP_ONE_WAY_ARROWS[{code}] edge {a_id}->{b_id} not in display seq")

    for sta in STATIONS:
        if not (
            icfg.VALIDATION_LAT_MIN <= sta.lat <= icfg.VALIDATION_LAT_MAX
            and icfg.VALIDATION_LON_MIN <= sta.lon <= icfg.VALIDATION_LON_MAX
        ):
            errors.append(f"Station {sta.name} ({sta.station_id}) out of Chicago bounds")
        for code in sta.lines:
            if code not in CTA_LINES:
                errors.append(f"Station {sta.name} references unknown line {code}")
    return errors


# Precomputed real-track edge geometry and monotonic real->display slice index.
# Built once at import time so GPS matching & 60 fps lane projection do zero trig/scans.
def _build_real_track_edges() -> Dict[
    str,
    Tuple[Tuple[int, int, float, float, float, float, float, float, float, float, float], ...],
]:
    out: Dict[
        str,
        Tuple[Tuple[int, int, float, float, float, float, float, float, float, float, float], ...],
    ] = {}
    for code, segments in LINE_TRACKS.items():
        items = []
        for s_idx, real_seq in enumerate(segments):
            for e_idx in range(len(real_seq) - 1):
                a_sta = STATION_BY_ID[real_seq[e_idx]]
                b_sta = STATION_BY_ID[real_seq[e_idx + 1]]
                ax = a_sta.lon * _CHICAGO_COS_LAT
                bx = b_sta.lon * _CHICAGO_COS_LAT
                dx = bx - ax
                dy = b_sta.lat - a_sta.lat
                len_sq = dx * dx + dy * dy
                seg_brng = bearing_degrees(a_sta.lat, a_sta.lon, b_sta.lat, b_sta.lon)
                items.append(
                    (s_idx, e_idx, a_sta.lat, a_sta.lon, b_sta.lat, b_sta.lon, ax, dx, dy, len_sq, seg_brng)
                )
        out[code] = tuple(items)
    return out


def _build_real_to_display_slice() -> Dict[Tuple[str, int, int], Tuple[int, int]]:
    mapping: Dict[Tuple[str, int, int], Tuple[int, int]] = {}
    for code, real_segs in LINE_TRACKS.items():
        disp_segs = DISPLAY_TRACK_SEQUENCES.get(code, ())
        for s_idx, real_seq in enumerate(real_segs):
            if s_idx >= len(disp_segs):
                continue
            disp_seq = disp_segs[s_idx]
            cursor = 0
            for e_idx in range(len(real_seq) - 1):
                a_id = real_seq[e_idx]
                b_id = real_seq[e_idx + 1]
                try:
                    ia = disp_seq.index(a_id, cursor)
                    ib = disp_seq.index(b_id, ia + 1)
                except ValueError:
                    continue
                mapping[(code, s_idx, e_idx)] = (ia, ib)
                cursor = ib
    return mapping


_REAL_TRACK_EDGES = _build_real_track_edges()
_REAL_TO_DISPLAY_SLICE = _build_real_to_display_slice()
_REAL_EDGE_BEARINGS: Dict[Tuple[str, int, int], float] = {
    (code, s_idx, e_idx): brng
    for code, items in _REAL_TRACK_EDGES.items()
    for s_idx, e_idx, _a_lat, _a_lon, _b_lat, _b_lon, _ax, _dx, _dy, _len_sq, brng in items
}
_REAL_EDGE_MILES: Dict[Tuple[str, int, int], float] = {
    (code, s_idx, e_idx): haversine_miles(a_lat, a_lon, b_lat, b_lon)
    for code, items in _REAL_TRACK_EDGES.items()
    for s_idx, e_idx, a_lat, a_lon, b_lat, b_lon, _ax, _dx, _dy, _len_sq, _brng in items
}


def get_real_edge_bearing(route_code: str, seg_idx: int, edge_idx: int) -> Optional[float]:
    """Return forward compass bearing (deg) of a precomputed real-track edge."""
    return _REAL_EDGE_BEARINGS.get((route_code, seg_idx, edge_idx))


def get_real_edge_miles(route_code: str, seg_idx: int, edge_idx: int) -> Optional[float]:
    """Return real-world length (statute miles) of a precomputed real-track edge."""
    return _REAL_EDGE_MILES.get((route_code, seg_idx, edge_idx))


def is_one_way_loop_edge(route_code: str, a_id: str, b_id: str) -> bool:
    """Return True if ``(a_id, b_id)`` is a one-way elevated Loop edge on ``route_code``.

    Interior Loop edges (both endpoints in ``LOOP_NODE_IDS``) and dedicated Loop exit
    legs (``a_id in LOOP_NODE_IDS`` leaving to a hub) are strictly one-way (``+1``).
    Entry stems (``a_id not in LOOP_NODE_IDS``, e.g. Clinton -> Clark/Lake on Pink or
    Merchandise Mart -> Washington/Wells on Brown) remain two-way so outbound trains
    snapping to those shared street corridors still point outbound.
    """
    _ = b_id
    return route_code in _ONE_WAY_LOOP_ROUTES and a_id in LOOP_NODE_IDS


def infer_track_direction_sign(
    route_code: str,
    seg_idx: int,
    edge_idx: int,
    heading_deg: float,
    tr_dr: str = "",
    next_station_id: str = "",
    observed_heading_deg: Optional[float] = None,
) -> int:
    """Return authoritative travel direction (``+1`` or ``-1``) along ``LINE_TRACKS``.

    Priority:
    1. One-way Loop interior/exit edges (Brown CCW, Orange/Purple/Pink CW) are ``+1``.
    2. Observed GPS displacement direction (``observed_heading_deg``) when clearly
       aligned with the track edge (``<= 60°``) — overrides stale/mislabeled API ``trDr``.
    3. Official CTA ``tr_dr`` (``"1"`` vs ``"5"``), unless BOTH unambiguous
       ``next_station_id`` AND a non-zero aligned ``heading_deg`` agree against it.
    4. Unambiguous ``next_station_id`` ahead/behind ``edge_idx``.
    5. Compass alignment of ``heading_deg`` against the edge's forward bearing.
    """
    segs = LINE_TRACKS.get(route_code)
    if segs and 0 <= seg_idx < len(segs):
        seq = segs[seg_idx]
        if 0 <= edge_idx < len(seq) - 1:
            if is_one_way_loop_edge(route_code, seq[edge_idx], seq[edge_idx + 1]):
                return 1

    fwd_brng = get_real_edge_bearing(route_code, seg_idx, edge_idx)

    # 2. Observed real GPS displacement along this track edge overrides stale API trDr.
    if observed_heading_deg is not None and fwd_brng is not None:
        obs_diff = _angular_diff_deg(fwd_brng, observed_heading_deg)
        if obs_diff <= 60.0:
            return 1
        if obs_diff >= 120.0:
            return -1

    next_sign: Optional[int] = None
    if next_station_id and segs and 0 <= seg_idx < len(segs):
        seq = segs[seg_idx]
        matches = [i for i, sid in enumerate(seq) if sid == next_station_id]
        if matches:
            all_fwd = all(i > edge_idx for i in matches)
            all_bwd = all(i <= edge_idx for i in matches)
            if all_fwd and not all_bwd:
                next_sign = 1
            elif all_bwd and not all_fwd:
                next_sign = -1

    hdg_sign: Optional[int] = None
    if fwd_brng is not None and abs(heading_deg) > 1e-6:
        hdg_diff = _angular_diff_deg(fwd_brng, heading_deg)
        if hdg_diff <= 55.0:
            hdg_sign = 1
        elif hdg_diff >= 125.0:
            hdg_sign = -1

    tr_dr_clean = (tr_dr or "").strip()
    if tr_dr_clean:
        dr_sign = _TRDR_TO_DIR_SIGN.get(route_code, {}).get(tr_dr_clean)
        if dr_sign is not None:
            # Cross-check against stale/inverted API trDr (common on Pink/Loop turnarounds):
            # if both nextStaId and a non-zero aligned heading agree against trDr, trust them.
            if next_sign is not None and hdg_sign is not None and next_sign == hdg_sign and next_sign != dr_sign:
                return next_sign
            return dr_sign

    if next_sign is not None:
        return next_sign

    if fwd_brng is None:
        return 1
    return 1 if _angular_diff_deg(fwd_brng, heading_deg) <= 90.0 else -1


def get_real_edge_display_points(
    route_code: str,
    seg_idx: int,
    edge_idx: int,
    route_screen_polylines: Dict[str, List[List[Tuple[float, float]]]],
) -> List[Tuple[float, float]]:
    """Return rounded screen-space points spanning one real-track edge."""
    screen_polys = route_screen_polylines.get(route_code, ())
    if seg_idx < 0 or seg_idx >= len(screen_polys):
        return []
    disp_span = _REAL_TO_DISPLAY_SLICE.get((route_code, seg_idx, edge_idx))
    if disp_span is None:
        return []
    disp_poly = screen_polys[seg_idx]
    ia, ib = disp_span
    node_idxs = getattr(disp_poly, "node_indices", None)
    if node_idxs is not None and ib < len(node_idxs):
        p_start, p_stop = node_idxs[ia], node_idxs[ib] + 1
    else:
        p_start, p_stop = ia, ib + 1
    return list(disp_poly[p_start:p_stop])
