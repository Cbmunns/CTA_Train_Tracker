"""Pure geographic, corridor-lane, and train-projection math for the CTA network."""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

from cta_network import (
    CTA_LINES,
    CTAStation,
    DISPLAY_COORDS,
    DISPLAY_TRACK_SEQUENCES,
    GLOBAL_LANE_ORDER,
    LAKE_WEST_NODE_IDS,
    LINE_POLYLINES,
    LINE_TRACKS,
    LOOP_CENTER_LAT,
    LOOP_CENTER_LON,
    LOOP_NODE_IDS,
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

# Cosine of Chicago's central latitude for local equirectangular projections.
_CHICAGO_COS_LAT = math.cos(math.radians(41.88))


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

    def drawable_points(self) -> List[Tuple[float, float]]:
        """Return the Y-merge trimmed slice suitable for single-width canvas rendering."""
        start, stop = self.draw_slice
        return list(self[start:stop])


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
    max_miter: float = 28.0,
    fallback: Optional[Tuple[float, float]] = None,
) -> Tuple[float, float]:
    """Intersect two 2D lines with angle/miter clamping for clean corridor bends."""
    len1 = math.hypot(d1[0], d1[1])
    len2 = math.hypot(d2[0], d2[1])
    cross = d1[0] * d2[1] - d1[1] * d2[0]
    if len1 < 1e-6 or len2 < 1e-6:
        return ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
    if abs(cross) / (len1 * len2) < 0.28:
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
    arc_steps: int = 6,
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
            center_r = max(lane_gap_px * 2.3, min(base_corner_r, 24.0))
            r_target = max(4.0, center_r + off)
        else:
            center_r = min(base_corner_r * 0.85, 18.0)
            r_target = max(4.0, center_r + off * 0.7)

        tan_half = math.tan((math.pi - angle) * 0.5)
        max_trim = min(l1, l2) * (0.68 if is_lp else 0.45)
        trim = min(r_target * tan_half, max_trim)
        if trim < 2.0 or tan_half < 1e-6:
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


def compute_corridor_lanes(
    visible_routes: Tuple[str, ...],
    geo_to_screen,
    lane_gap_px: float = 5.5,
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
        else max(7.0, min(26.0, lane_gap_px * 2.6))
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
                offset = 0.0

                if (
                    code == "blue"
                    and (a_id == "40380" or b_id == "40380")
                    and (
                        a_id in ("_BLUE_CL_W", "_BLUE_CL_E")
                        or b_id in ("_BLUE_CL_W", "_BLUE_CL_E")
                    )
                ):
                    # Blue runs directly underneath innermost Pink along Clark/Lake.
                    offset = pk_north_off - lane_gap_px
                elif code in ("brn", "p") and a_id in WELLS_STEM_NODE_IDS and b_id in WELLS_STEM_NODE_IDS:
                    # North Wells stem locks pixel-exact to West Loop outer two lanes.
                    if code in west_lines:
                        idx = west_lines.index(code)
                        offset = -(idx - (len(west_lines) - 1) / 2.0) * lane_gap_px
                elif code in ("org", "g") and a_id in SE_STEM_NODE_IDS and b_id in SE_STEM_NODE_IDS:
                    # SE Wabash stem locks pixel-exact to East Loop Orange/Green lanes.
                    if code in east_lines:
                        idx = east_lines.index(code)
                        offset = (idx - (len(east_lines) - 1) / 2.0) * lane_gap_px
                elif a_id in ROOS_TRUNK_NODE_IDS and b_id in ROOS_TRUNK_NODE_IDS:
                    # Roosevelt vertical trunk: Red=0 (no slant from Harrison), Org=+1g, Grn=+2g.
                    if code == "red":
                        offset = 0.0
                    elif code == "org":
                        offset = lane_gap_px if "red" in visible_set else 0.0
                    elif code == "g":
                        offset = (
                            (lane_gap_px if "red" in visible_set else 0.0)
                            + (lane_gap_px if "org" in visible_set else 0.0)
                        )
                elif a_id in NORTH_MAIN_NODE_IDS and b_id in NORTH_MAIN_NODE_IDS:
                    # Fixed non-shifting vertical North Main spine: Brown=-1g, Purple=0, Red=+1g.
                    if code == "brn":
                        offset = -lane_gap_px
                    elif code == "p":
                        offset = 0.0
                    elif code == "red":
                        offset = lane_gap_px
                elif code in ("g", "pink") and a_id in LAKE_WEST_NODE_IDS and b_id in LAKE_WEST_NODE_IDS:
                    # West Lake St (Ashland -> Morgan -> Clinton -> _PINK_STEP_W): Green straight, Pink 1 lane below.
                    offset = g_north_off if code == "g" else (g_north_off - lane_gap_px)
                elif code == "g" and (
                    (a_id == "_PINK_STEP_W" and b_id == "_PINK_STEP_E")
                    or (a_id == "_PINK_STEP_E" and b_id == "_LOOP_NW")
                ):
                    offset = g_north_off
                elif code == "pink" and (
                    (a_id == "_PINK_STEP_E" and b_id == "_LOOP_NW")
                    or (b_id == "_PINK_STEP_E" and a_id == "_LOOP_NW")
                ):
                    # Pink NW stem locks pixel-exact to Pink's North Loop lane (Orange-style Y-merge).
                    offset = pk_north_off
                elif code == "pink" and (
                    (a_id == "_PINK_STEP_W" and b_id == "_PINK_STEP_E")
                    or (a_id == "_PINK_STEP_E" and b_id == "_PINK_STEP_W")
                ):
                    # Clean 1-lane step strictly between _PINK_STEP_W and _PINK_STEP_E west of Wells.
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
                else:
                    offset = _compute_edge_offset(ek, code, edge_lines, lane_gap_px)

                p_start = (ax + nx * offset, ay + ny * offset)
                p_end = (bx + nx * offset, by + ny * offset)
                seg_lines.append((p_start, p_end, (bx - ax, by - ay)))
                seg_offsets.append(offset)

            raw_pts: List[Tuple[float, float]] = []
            node_offsets: List[float] = []
            is_loop_flags: List[bool] = []
            for i in range(len(seq)):
                nid = seq[i]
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
                        max_miter=max(120.0, lane_gap_px * 14.0),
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
                        max_miter=max(18.0, lane_gap_px * 4.5),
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

            # Resolve Y-merge draw trim bounds (in seq indices) + low-zoom anti-foldback guard.
            trim_spec = Y_MERGE_DRAW_SLICE.get((code, seg_idx))
            seq_start = 0
            seq_end = len(seq) - 1
            if trim_spec is not None:
                s0, s1 = trim_spec
                seq_start = s0 if s0 >= 0 else len(seq) + s0
                seq_end = s1 if s1 >= 0 else len(seq) + s1
                end_nid = seq[seq_end]
                if end_nid in ("_WELLS_JOIN", "_SE_JOIN", "_PINK_STEP_E") and seq_end >= 1:
                    p_corner = raw_pts[seq_end - 1]
                    p_end = raw_pts[seq_end]
                    stem_dir = (
                        (0.0, -1.0)
                        if end_nid == "_WELLS_JOIN"
                        else ((0.0, 1.0) if end_nid == "_SE_JOIN" else (-1.0, 0.0))
                    )
                    proj = (p_end[0] - p_corner[0]) * stem_dir[0] + (p_end[1] - p_corner[1]) * stem_dir[1]
                    min_ahead = max(6.0, lane_gap_px * 1.4)
                    if proj < min_ahead:
                        raw_pts[seq_end] = (
                            p_corner[0] + stem_dir[0] * min_ahead,
                            p_corner[1] + stem_dir[1] * min_ahead,
                        )

            rounded_pts, node_indices = round_polyline_corners(
                raw_pts,
                node_offsets,
                is_loop_flags,
                lane_gap_px=lane_gap_px,
                base_corner_r=base_corner_r,
            )

            draw_start_pt = node_indices[seq_start]
            draw_stop_pt = node_indices[seq_end] + 1
            segs_out.append(
                RoundedPolyline(
                    points=rounded_pts,
                    node_indices=node_indices,
                    draw_slice=(draw_start_pt, draw_stop_pt),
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


def _align_heading(segment_bearing: float, target_heading: float) -> float:
    """Flip ``segment_bearing`` by 180° if opposite to ``target_heading``."""
    diff = abs(((segment_bearing - target_heading + 180.0) % 360.0) - 180.0)
    return (segment_bearing + 180.0) % 360.0 if diff > 90.0 else segment_bearing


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
    best_dist_sq = float("inf")
    best_seg = 0
    best_edge = 0
    best_t = 0.0
    best_heading = heading_deg
    px, py = raw_lon * _CHICAGO_COS_LAT, raw_lat

    for s_idx, real_seq in enumerate(LINE_TRACKS.get(route_code, ())):
        for e_idx in range(len(real_seq) - 1):
            a_sta = STATION_BY_ID[real_seq[e_idx]]
            b_sta = STATION_BY_ID[real_seq[e_idx + 1]]
            t, dist_sq = _project_point_to_segment(
                px, py,
                a_sta.lon * _CHICAGO_COS_LAT, a_sta.lat,
                b_sta.lon * _CHICAGO_COS_LAT, b_sta.lat,
            )
            if dist_sq < best_dist_sq:
                best_dist_sq = dist_sq
                best_seg = s_idx
                best_edge = e_idx
                best_t = t
                seg_brng = bearing_degrees(a_sta.lat, a_sta.lon, b_sta.lat, b_sta.lon)
                best_heading = _align_heading(seg_brng, heading_deg)

    return best_seg, best_edge, best_t, best_heading


def project_train_to_screen_lane(
    raw_lat: float,
    raw_lon: float,
    route_code: str,
    heading_deg: float,
    route_screen_polylines: Dict[str, List[List[Tuple[float, float]]]],
    geo_to_screen,
    cached_match: Optional[Tuple[int, int, float, float]] = None,
) -> Tuple[float, float, float]:
    """Project a train onto its own normalized, offset screen-space track lane."""
    seqs = DISPLAY_TRACK_SEQUENCES.get(route_code, ())
    screen_polys = route_screen_polylines.get(route_code, ())
    if not seqs or not screen_polys:
        sx, sy = geo_to_screen(raw_lat, raw_lon)
        return sx, sy, heading_deg

    best_seg, best_edge, best_t, best_heading = (
        cached_match
        if cached_match is not None
        else match_train_to_real_segment(raw_lat, raw_lon, route_code, heading_deg)
    )

    real_seq = LINE_TRACKS[route_code][best_seg]
    a_id = real_seq[best_edge]
    b_id = real_seq[best_edge + 1]
    disp_seq = seqs[best_seg]
    disp_poly = screen_polys[best_seg]

    try:
        ia = disp_seq.index(a_id)
        ib = disp_seq.index(b_id, ia) if ia < len(disp_seq) - 1 else -1
    except ValueError:
        ia, ib = -1, -1

    if ia >= 0 and ib > ia:
        node_idxs = getattr(disp_poly, "node_indices", None)
        if node_idxs is not None and ib < len(node_idxs):
            sub_pts = disp_poly[node_idxs[ia] : node_idxs[ib] + 1]
        else:
            sub_pts = disp_poly[ia : ib + 1]
        sub_lens = [
            math.hypot(sub_pts[k + 1][0] - sub_pts[k][0], sub_pts[k + 1][1] - sub_pts[k][1])
            for k in range(len(sub_pts) - 1)
        ]
        target_d = best_t * sum(sub_lens)
        acc = 0.0
        for k, slen in enumerate(sub_lens):
            if acc + slen >= target_d or k == len(sub_lens) - 1:
                local_t = 0.0 if slen < 1e-6 else max(0.0, min(1.0, (target_d - acc) / slen))
                sx = sub_pts[k][0] + local_t * (sub_pts[k + 1][0] - sub_pts[k][0])
                sy = sub_pts[k][1] + local_t * (sub_pts[k + 1][1] - sub_pts[k][1])
                sdx = sub_pts[k + 1][0] - sub_pts[k][0]
                sdy = sub_pts[k + 1][1] - sub_pts[k][1]
                scr_brng = (math.degrees(math.atan2(sdx, -sdy)) + 360.0) % 360.0
                return sx, sy, _align_heading(scr_brng, best_heading)
            acc += slen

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
    radius_mi = 3958.7613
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
    polylines = LINE_POLYLINES.get(route_code)
    if not polylines:
        return lat, lon, heading_deg

    best_dist_sq = float("inf")
    best_lat = lat
    best_lon = lon
    best_heading = heading_deg
    px, py = lon * _CHICAGO_COS_LAT, lat

    for poly in polylines:
        for i in range(len(poly) - 1):
            a_lat, a_lon = poly[i]
            b_lat, b_lon = poly[i + 1]
            t, dist_sq = _project_point_to_segment(
                px, py,
                a_lon * _CHICAGO_COS_LAT, a_lat,
                b_lon * _CHICAGO_COS_LAT, b_lat,
            )
            if dist_sq < best_dist_sq:
                best_dist_sq = dist_sq
                best_lat = a_lat + t * (b_lat - a_lat)
                best_lon = a_lon + t * (b_lon - a_lon)
                seg_brng = bearing_degrees(a_lat, a_lon, b_lat, b_lon)
                best_heading = _align_heading(seg_brng, heading_deg)

    return best_lat, best_lon, best_heading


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
    """Validate internal consistency of stations, colors, and track polylines."""
    errors: List[str] = []
    for code, line in CTA_LINES.items():
        if not (len(line.color) == 7 and line.color.startswith("#")):
            errors.append(f"Line {code} has invalid color {line.color!r}")
        if code not in LINE_TRACKS or not LINE_TRACKS[code]:
            errors.append(f"Line {code} has no track segments")
        for seg_idx, seg in enumerate(LINE_TRACKS.get(code, ())):
            if len(seg) < 2:
                errors.append(f"Line {code} segment {seg_idx} has fewer than 2 stations")
            for sid in seg:
                if sid not in STATION_BY_ID:
                    errors.append(f"Line {code} references unknown station ID {sid}")
    for sta in STATIONS:
        if not (41.65 <= sta.lat <= 42.15 and -88.0 <= sta.lon <= -87.5):
            errors.append(f"Station {sta.name} ({sta.station_id}) out of Chicago bounds")
        for code in sta.lines:
            if code not in CTA_LINES:
                errors.append(f"Station {sta.name} references unknown line {code}")
    return errors
