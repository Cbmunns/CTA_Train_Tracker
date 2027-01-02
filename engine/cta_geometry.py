"""Geographic, corridor-lane, and train-projection math for the CTA network."""
from __future__ import annotations

from bisect import bisect_left
import math
from typing import Sequence

from config import cta_config as cfg, cta_internals_config as icfg
from engine.cta_network import (
    CTA_LINES, CTAStation, DISPLAY_COORDS, DISPLAY_TRACK_SEQUENCES, GLOBAL_LANE_ORDER,
    LAKE_WEST_NODE_IDS, LINE_TRACKS, LOOP_CENTER_LAT, LOOP_CENTER_LON, LOOP_NODE_IDS,
    LOOP_ONE_WAY_ARROWS, LOOP_ORDER_INNER_TO_OUTER, NORTH_MAIN_NODE_IDS, ROOS_TRUNK_NODE_IDS,
    SE_STEM_NODE_IDS, STATIONS, STATIONS_BY_ROUTE, STATION_BY_ID, VIRTUAL_NODES,
    WELLS_STEM_NODE_IDS, Y_MERGE_DRAW_SLICE,
)

_CHICAGO_COS_LAT = icfg.CHICAGO_COS_LAT
AT_STATION_MILES = cfg.AT_STATION_MILES
MOVEMENT_EPS_DEG = cfg.MOVEMENT_EPS_DEG
_ONE_WAY_LOOP_ROUTES = frozenset({"brn", "org", "p", "pink"})
_TRDR_SIGN: dict[str, dict[str, int]] = {
    "red": {"1": -1, "5": 1}, "blue": {"1": -1, "5": 1}, "brn": {"1": -1, "5": 1},
    "g": {"1": -1, "5": 1}, "org": {"1": 1, "5": -1}, "p": {"1": -1, "5": 1},
    "pink": {"1": 1, "5": -1}, "y": {"1": -1, "5": 1},
}
_Y_STEM_DIRS = {"_WELLS_JOIN": (0.0, -1.0), "_SE_JOIN": (0.0, 1.0), "_PINK_STEP_E": (-1.0, 0.0)}


# ---------------------------------------------------------------------------
# Spatial & Corridor Geometry Helpers
# ---------------------------------------------------------------------------
def get_display_latlon(node_id: str) -> tuple[float, float]:
    """Return normalized schematic (lat, lon) for drawing tracks and nodes."""
    if node_id in DISPLAY_COORDS:
        return DISPLAY_COORDS[node_id]
    if node_id in VIRTUAL_NODES:
        return VIRTUAL_NODES[node_id]
    s = STATION_BY_ID[node_id]
    return s.lat, s.lon


def _canon(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _is_loop_edge(a: str, b: str) -> bool:
    return a in LOOP_NODE_IDS and b in LOOP_NODE_IDS


def _edge_offset(ek: tuple[str, str], code: str, edge_lines: dict[tuple[str, str], list[str]], gap: float) -> float:
    lines = edge_lines.get(ek, [code])
    return 0.0 if len(lines) <= 1 else (lines.index(code) - (len(lines) - 1) / 2.0) * gap


class RoundedPolyline(list):
    """Screen-space polyline carrying node indices, draw slice, raw points, and arc cache."""

    def __init__(
        self,
        points: list[tuple[float, float]],
        node_indices: list[int],
        draw_slice: tuple[int, int],
        raw_points: list[tuple[float, float]],
    ) -> None:
        super().__init__(points)
        self.node_indices = node_indices
        self.draw_slice = draw_slice
        self.raw_points = raw_points
        self._edge_arc_cache: dict[tuple[int, int], tuple[tuple[float, ...], float, tuple[float, ...]]] = {}

    def drawable_points(self) -> list[tuple[float, float]]:
        return list(self[self.draw_slice[0]:self.draw_slice[1]])


def _span_arc_table(poly: Sequence[tuple[float, float]], p0_i: int, p1_i: int):
    cum: list[float] = []
    brngs: list[float] = []
    acc = 0.0
    for k in range(p0_i, p1_i - 1):
        dx, dy = poly[k + 1][0] - poly[k][0], poly[k + 1][1] - poly[k][1]
        acc += math.hypot(dx, dy)
        cum.append(acc)
        brngs.append((math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0)
    return tuple(cum), acc, tuple(brngs)


def _canon_normal(a: str, b: str, ax: float, ay: float, bx: float, by: float, lcx: float, lcy: float) -> tuple[float, float]:
    """Return deterministic unit normal for a canonical track edge."""
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return (0.0, 0.0)
    n1, n2 = (-dy / length, dx / length), (dy / length, -dx / length)
    if _is_loop_edge(a, b):
        # Orient Loop normals outward from the Loop rectangle center.
        ox, oy = (ax + bx) * 0.5 - lcx, (ay + by) * 0.5 - lcy
        return n1 if n1[0] * ox + n1[1] * oy >= 0.0 else n2
    # Force east normal on SE Wabash -> Roosevelt connector so Orange stays west of Green.
    if (a == "_SE_BEND" and b == "_ROOS_N") or (a == "_ROOS_N" and b == "_SE_BEND"):
        return n1 if n1[0] >= 0.0 else n2
    return (n1 if n1[0] >= 0.0 else n2) if abs(dy) >= abs(dx) else (n1 if n1[1] <= 0.0 else n2)


def _intersect_lines(p1, d1, p2, d2, max_miter: float = icfg.DEFAULT_MAX_MITER_PX, fallback=None):
    l1, l2 = math.hypot(*d1), math.hypot(*d2)
    cross = d1[0] * d2[1] - d1[1] * d2[0]
    mid = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
    if l1 < 1e-6 or l2 < 1e-6 or abs(cross) / (l1 * l2) < icfg.MITER_MIN_SIN_ANGLE:
        return mid
    t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / cross
    ix, iy = p1[0] + t * d1[0], p1[1] + t * d1[1]
    ref = fallback or p1
    return mid if math.hypot(ix - ref[0], iy - ref[1]) > max_miter else (ix, iy)


def round_polyline_corners(
    pts: list[tuple[float, float]],
    offsets: list[float],
    is_loop_flags: list[bool],
    lane_gap_px: float,
    base_corner_r: float,
    arc_steps: int = icfg.CORNER_ARC_STEPS,
) -> tuple[list[tuple[float, float]], list[int]]:
    n = len(pts)
    if n < 2:
        return list(pts), list(range(n))
    out, node_idx = [pts[0]], [0]
    for i in range(1, n - 1):
        pp, pc, pn = pts[i - 1], pts[i], pts[i + 1]
        v1x, v1y, v2x, v2y = pp[0] - pc[0], pp[1] - pc[1], pn[0] - pc[0], pn[1] - pc[1]
        l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if l1 < 1.5 or l2 < 1.5:
            out.append(pc)
            node_idx.append(len(out) - 1)
            continue
        u1x, u1y, u2x, u2y = v1x / l1, v1y / l1, v2x / l2, v2y / l2
        angle = math.acos(max(-1.0, min(1.0, u1x * u2x + u1y * u2y)))
        if angle > math.pi - 0.06 or angle < 0.25:
            out.append(pc)
            node_idx.append(len(out) - 1)
            continue
        is_lp, off = is_loop_flags[i], offsets[i]
        if is_lp:
            cr = max(lane_gap_px * icfg.LOOP_CORNER_MIN_GAP_MULT, min(base_corner_r, icfg.LOOP_CORNER_RADIUS_CAP_PX))
            rt = max(icfg.MIN_CORNER_RADIUS_PX, cr + off)
        else:
            cr = min(base_corner_r * icfg.OUTER_CORNER_RADIUS_SCALE, icfg.OUTER_CORNER_RADIUS_CAP_PX)
            rt = max(icfg.MIN_CORNER_RADIUS_PX, cr + off * icfg.OUTER_CORNER_OFFSET_SCALE)
        tan_h = math.tan((math.pi - angle) * 0.5)
        trim = min(rt * tan_h, min(l1, l2) * (icfg.LOOP_CORNER_MAX_TRIM_FRAC if is_lp else icfg.OUTER_CORNER_MAX_TRIM_FRAC))
        bis_x, bis_y = u1x + u2x, u1y + u2y
        bis_l, sin_h = math.hypot(bis_x, bis_y), math.sin(angle * 0.5)
        if trim < icfg.MIN_CORNER_TRIM_PX or tan_h < 1e-6 or bis_l < 1e-6 or sin_h < 1e-6:
            out.append(pc)
            node_idx.append(len(out) - 1)
            continue
        r_eff = trim / tan_h
        ax, ay, bx, by = pc[0] + u1x * trim, pc[1] + u1y * trim, pc[0] + u2x * trim, pc[1] + u2y * trim
        dc = r_eff / sin_h
        cx, cy = pc[0] + bis_x / bis_l * dc, pc[1] + bis_y / bis_l * dc
        a0, a1 = math.atan2(ay - cy, ax - cx), math.atan2(by - cy, bx - cx)
        da = ((a1 - a0 + math.pi) % (2.0 * math.pi)) - math.pi
        s_idx = len(out)
        out.extend((cx + r_eff * math.cos(a0 + da * s / arc_steps), cy + r_eff * math.sin(a0 + da * s / arc_steps)) for s in range(arc_steps + 1))
        node_idx.append(s_idx + arc_steps // 2)
    out.append(pts[-1])
    node_idx.append(len(out) - 1)
    return out, node_idx


def _seg_offset(code, a, b, ek, vis, edge_lines, west, east, g_off, pk_off, gap) -> float:
    """Resolve signed perpendicular offset for one segment edge along its canonical normal."""
    if code == "blue" and (a == "40380" or b == "40380") and (a in ("_BLUE_CL_W", "_BLUE_CL_E") or b in ("_BLUE_CL_W", "_BLUE_CL_E")):
        return pk_off - gap  # Blue runs directly beneath innermost Pink along Clark/Lake.
    if code in ("brn", "p") and a in WELLS_STEM_NODE_IDS and b in WELLS_STEM_NODE_IDS:
        return -(west.index(code) - (len(west) - 1) / 2.0) * gap if code in west else 0.0
    if code in ("org", "g") and a in SE_STEM_NODE_IDS and b in SE_STEM_NODE_IDS:
        return (east.index(code) - (len(east) - 1) / 2.0) * gap if code in east else 0.0
    if a in ROOS_TRUNK_NODE_IDS and b in ROOS_TRUNK_NODE_IDS:
        # Fixed Roosevelt columns: Red=0, Orange=+1g, Green=+2g.
        return (gap if "red" in vis else 0.0) if code == "org" else (((gap if "red" in vis else 0.0) + (gap if "org" in vis else 0.0)) if code == "g" else 0.0)
    if a in NORTH_MAIN_NODE_IDS and b in NORTH_MAIN_NODE_IDS:
        # Fixed North Main spine: Brown=-1g, Purple=0, Red=+1g.
        return -gap if code == "brn" else (gap if code == "red" else 0.0)
    if code in ("g", "pink") and a in LAKE_WEST_NODE_IDS and b in LAKE_WEST_NODE_IDS:
        return g_off if code == "g" else g_off - gap
    if code == "g" and ((a == "_PINK_STEP_W" and b == "_PINK_STEP_E") or (a == "_PINK_STEP_E" and b == "_LOOP_NW")):
        return g_off
    if code == "pink" and ((a == "_PINK_STEP_E" and b == "_LOOP_NW") or (a == "_LOOP_NW" and b == "_PINK_STEP_E")):
        return pk_off
    return _edge_offset(ek, code, edge_lines, gap)


def compute_corridor_lanes(
    visible_routes: tuple[str, ...],
    geo_to_screen,
    lane_gap_px: float = icfg.DEFAULT_LANE_GAP_PX,
    corner_radius_px: float | None = None,
):
    lcx, lcy = geo_to_screen(LOOP_CENTER_LAT, LOOP_CENTER_LON)
    vis = set(visible_routes)
    base_r = corner_radius_px if corner_radius_px is not None else max(
        icfg.CORNER_RADIUS_MIN_PX, min(icfg.CORNER_RADIUS_MAX_PX, lane_gap_px * icfg.CORNER_RADIUS_DEFAULT_GAP_MULT)
    )
    edge_sets: dict[tuple[str, str], set[str]] = {}
    for code in visible_routes:
        for seq in DISPLAY_TRACK_SEQUENCES.get(code, ()):
            for i in range(len(seq) - 1):
                edge_sets.setdefault(_canon(seq[i], seq[i + 1]), set()).add(code)
    edge_lines = {
        ek: sorted(codes, key=lambda c: (LOOP_ORDER_INNER_TO_OUTER if _is_loop_edge(*ek) else GLOBAL_LANE_ORDER).index(c))
        for ek, codes in edge_sets.items()
    }
    north = edge_lines.get(_canon("40380", "40260"), [])
    west = edge_lines.get(_canon("_LOOP_NW", "40730"), [])
    east = edge_lines.get(_canon("40680", "_LOOP_SE"), [])
    g_off = (north.index("g") - (len(north) - 1) / 2.0) * lane_gap_px if "g" in north else 0.0
    pk_off = (north.index("pink") - (len(north) - 1) / 2.0) * lane_gap_px if "pink" in north else -lane_gap_px

    polys_out: dict[str, list[RoundedPolyline]] = {}
    sta_pos: dict[str, dict[str, tuple[float, float]]] = {}
    for code in visible_routes:
        segs_out: list[RoundedPolyline] = []
        for seg_idx, seq in enumerate(DISPLAY_TRACK_SEQUENCES.get(code, ())):
            base_pts = [geo_to_screen(*get_display_latlon(nid)) for nid in seq]
            seg_lines, seg_offs = [], []
            for i in range(len(seq) - 1):
                a, b = seq[i], seq[i + 1]
                (ax, ay), (bx, by) = base_pts[i], base_pts[i + 1]
                ek = _canon(a, b)
                nx, ny = _canon_normal(ek[0], ek[1], ax, ay, bx, by, lcx, lcy)
                if code == "pink" and ((a == "_PINK_STEP_W" and b == "_PINK_STEP_E") or (a == "_PINK_STEP_E" and b == "_PINK_STEP_W")):
                    oa, ob = (g_off - lane_gap_px, pk_off) if a == "_PINK_STEP_W" else (pk_off, g_off - lane_gap_px)
                    seg_lines.append(((ax + nx * oa, ay + ny * oa), (bx + nx * ob, by + ny * ob), (bx - ax, by - ay)))
                    seg_offs.append(pk_off)
                else:
                    off = _seg_offset(code, a, b, ek, vis, edge_lines, west, east, g_off, pk_off, lane_gap_px)
                    seg_lines.append(((ax + nx * off, ay + ny * off), (bx + nx * off, by + ny * off), (bx - ax, by - ay)))
                    seg_offs.append(off)
            raw_pts, node_offs, lp_flags = [], [], []
            for i, nid in enumerate(seq):
                if i == 0:
                    pt = seg_lines[0][0]
                elif i == len(seq) - 1:
                    pt = seg_lines[-1][1]
                elif code == "pink" and nid == "_PINK_STEP_W":
                    pt = seg_lines[i][0] if seq[i + 1] == "_PINK_STEP_E" else seg_lines[i - 1][1]
                elif code == "pink" and nid == "_PINK_STEP_E" and "_PINK_STEP_W" in (seq[i - 1], seq[i + 1]):
                    pt = seg_lines[i - 1][1] if seq[i - 1] == "_PINK_STEP_W" else seg_lines[i][0]
                elif code == "blue" and nid == "_BLUE_CL_W":
                    ix, _ = _intersect_lines(seg_lines[i - 1][1], seg_lines[i - 1][2], seg_lines[i][0], seg_lines[i][2],
                                             max(icfg.BLUE_CL_MITER_MIN_PX, lane_gap_px * icfg.BLUE_CL_MITER_GAP_MULT), base_pts[i])
                    pt = (min(ix, seg_lines[i][1][0] - 2.0), seg_lines[i][0][1])
                else:
                    pt = _intersect_lines(seg_lines[i - 1][1], seg_lines[i - 1][2], seg_lines[i][0], seg_lines[i][2],
                                          max(icfg.NODE_MITER_MIN_PX, lane_gap_px * icfg.NODE_MITER_GAP_MULT), base_pts[i])
                raw_pts.append(pt)
                node_offs.append(seg_offs[0] if i == 0 else (seg_offs[-1] if i == len(seq) - 1 else (seg_offs[i - 1] + seg_offs[i]) * 0.5))
                lp_flags.append(nid in LOOP_NODE_IDS)
                if nid in STATION_BY_ID and code in STATION_BY_ID[nid].lines:
                    sta_pos.setdefault(nid, {}).setdefault(code, pt)
            trim = Y_MERGE_DRAW_SLICE.get((code, seg_idx))
            if trim is None:
                s0, s1 = 0, len(seq) - 1
            else:
                s0 = trim[0] if trim[0] >= 0 else len(seq) + trim[0]
                s1 = trim[1] if trim[1] >= 0 else len(seq) + trim[1]
                sdir = _Y_STEM_DIRS.get(seq[s1])
                if sdir is not None and s1 >= 1:
                    pc, pe = raw_pts[s1 - 1], raw_pts[s1]
                    min_a = max(icfg.Y_MERGE_MIN_AHEAD_PX, lane_gap_px * icfg.Y_MERGE_MIN_AHEAD_GAP_MULT)
                    if (pe[0] - pc[0]) * sdir[0] + (pe[1] - pc[1]) * sdir[1] < min_a:
                        raw_pts[s1] = (pc[0] + sdir[0] * min_a, pc[1] + sdir[1] * min_a)
            rpts, nidx = round_polyline_corners(raw_pts, node_offs, lp_flags, lane_gap_px, base_r)
            segs_out.append(RoundedPolyline(rpts, nidx, (nidx[s0], nidx[s1] + 1), raw_pts))
        polys_out[code] = segs_out
    return polys_out, sta_pos, {k: tuple(v) for k, v in edge_lines.items()}


def _proj_seg(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> tuple[float, float]:
    dx, dy = bx - ax, by - ay
    lsq = dx * dx + dy * dy
    t = 0.0 if lsq <= 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / lsq))
    return t, (px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2


def _align(brng: float, target: float) -> float:
    return (brng + 180.0) % 360.0 if abs(((brng - target + 180.0) % 360.0) - 180.0) > 90.0 else brng


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2.0) ** 2
    return 2.0 * icfg.EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def bearing_degrees(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    return (math.degrees(math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))) + 360.0) % 360.0


def _build_real_track_edges():
    out = {}
    for code, segs in LINE_TRACKS.items():
        items = []
        for s_idx, seq in enumerate(segs):
            for e_idx in range(len(seq) - 1):
                a, b = STATION_BY_ID[seq[e_idx]], STATION_BY_ID[seq[e_idx + 1]]
                ax, dx, dy = a.lon * _CHICAGO_COS_LAT, (b.lon - a.lon) * _CHICAGO_COS_LAT, b.lat - a.lat
                items.append((s_idx, e_idx, a.lat, a.lon, b.lat, b.lon, ax, dx, dy, dx * dx + dy * dy, bearing_degrees(a.lat, a.lon, b.lat, b.lon)))
        out[code] = tuple(items)
    return out


def _build_real_to_display_slice() -> dict[tuple[str, int, int], tuple[int, int]]:
    mp: dict[tuple[str, int, int], tuple[int, int]] = {}
    for code, real_segs in LINE_TRACKS.items():
        disp_segs = DISPLAY_TRACK_SEQUENCES.get(code, ())
        for s_idx, rseq in enumerate(real_segs[:len(disp_segs)]):
            dseq, cur = disp_segs[s_idx], 0
            for e_idx in range(len(rseq) - 1):
                try:
                    ia = dseq.index(rseq[e_idx], cur)
                    ib = dseq.index(rseq[e_idx + 1], ia + 1)
                except ValueError:
                    continue
                mp[(code, s_idx, e_idx)] = (ia, ib)
                cur = ib
    return mp


_REAL_TRACK_EDGES = _build_real_track_edges()
_REAL_TO_DISPLAY_SLICE = _build_real_to_display_slice()
_REAL_EDGE_BEARINGS = {(c, s, e): br for c, items in _REAL_TRACK_EDGES.items() for s, e, *_, br in items}
_REAL_EDGE_MILES = {(c, s, e): haversine_miles(al, ao, bl, bo) for c, items in _REAL_TRACK_EDGES.items() for s, e, al, ao, bl, bo, *_ in items}


def _find_closest_real_edge(lat: float, lon: float, route_code: str, heading_deg: float):
    edges = _REAL_TRACK_EDGES.get(route_code)
    if not edges:
        return None
    px, py = lon * _CHICAGO_COS_LAT, lat
    best_d2, best = float("inf"), None
    for s_idx, e_idx, al, ao, bl, bo, ax, dx, dy, lsq, brng in edges:
        t = 0.0 if lsq <= 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - al) * dy) / lsq))
        d2 = (px - ax - t * dx) ** 2 + (py - al - t * dy) ** 2
        if d2 < best_d2:
            best_d2, best = d2, (s_idx, e_idx, t, al, ao, bl, bo, brng)
    assert best is not None
    return (*best[:7], _align(best[7], heading_deg))


def match_train_to_real_segment(raw_lat: float, raw_lon: float, route_code: str, heading_deg: float) -> tuple[int, int, float, float]:
    hit = _find_closest_real_edge(raw_lat, raw_lon, route_code, heading_deg)
    return (0, 0, 0.0, heading_deg) if hit is None else (hit[0], hit[1], hit[2], hit[7])


def snap_to_line_track(lat: float, lon: float, route_code: str, heading_deg: float = 0.0) -> tuple[float, float, float]:
    hit = _find_closest_real_edge(lat, lon, route_code, heading_deg)
    if hit is None:
        return lat, lon, heading_deg
    _, _, t, al, ao, bl, bo, br = hit
    return al + t * (bl - al), ao + t * (bo - ao), br


# ---------------------------------------------------------------------------
# Train Matching, Lane Projection & Direction Rules
# ---------------------------------------------------------------------------
def project_train_to_screen_lane(
    raw_lat: float, raw_lon: float, route_code: str, heading_deg: float,
    route_screen_polylines, geo_to_screen,
    cached_match: tuple[int, int, float, float] | None = None,
    dir_sign: int | None = None,
) -> tuple[float, float, float]:
    """Project a train onto its rendered parallel lane using cached arc-length tables."""
    polys = route_screen_polylines.get(route_code, ())
    if not polys:
        return (*geo_to_screen(raw_lat, raw_lon), heading_deg)
    b_seg, b_edge, b_t, b_hdg = cached_match if cached_match is not None else match_train_to_real_segment(raw_lat, raw_lon, route_code, heading_deg)
    poly = polys[b_seg]
    span = _REAL_TO_DISPLAY_SLICE.get((route_code, b_seg, b_edge))
    if span is not None:
        # Derive travel sign from dir_sign (or real edge bearing) so schematic bends never flip arrows 180°.
        if dir_sign is not None:
            e_dir = 1 if dir_sign >= 0 else -1
        else:
            rfwd = get_real_edge_bearing(route_code, b_seg, b_edge)
            e_dir = -1 if rfwd is not None and abs(((rfwd - b_hdg + 180.0) % 360.0) - 180.0) > 90.0 else 1
        ia, ib = span
        nidx = getattr(poly, "node_indices", None)
        if nidx is not None and ib < len(nidx):
            p0_i, p1_i = nidx[ia], nidx[ib] + 1
        else:
            p0_i, p1_i = ia, ib + 1
        n_sub = p1_i - p0_i - 1
        if n_sub > 0:
            cache = getattr(poly, "_edge_arc_cache", None)
            if cache is not None:
                key = (p0_i, p1_i)
                data = cache.get(key)
                if data is None:
                    data = _span_arc_table(poly, p0_i, p1_i)
                    cache[key] = data
            else:
                data = _span_arc_table(poly, p0_i, p1_i)
            cum, total, brngs = data
            td = b_t * total
            k = bisect_left(cum, td)
            if k >= n_sub:
                k = n_sub - 1
            prev = 0.0 if k == 0 else cum[k - 1]
            slen = cum[k] - prev
            lt = 0.0 if slen < 1e-6 else max(0.0, min(1.0, (td - prev) / slen))
            p0, p1 = poly[p0_i + k], poly[p0_i + k + 1]
            px = p0[0] + lt * (p1[0] - p0[0])
            py = p0[1] + lt * (p1[1] - p0[1])
            br = brngs[k]
            return px, py, (br if e_dir >= 0 else (br + 180.0) % 360.0)
    rx, ry = geo_to_screen(raw_lat, raw_lon)
    bx, by, bd2, bbr = rx, ry, float("inf"), b_hdg
    for pl in polys:
        for i in range(len(pl) - 1):
            t, d2 = _proj_seg(rx, ry, pl[i][0], pl[i][1], pl[i + 1][0], pl[i + 1][1])
            if d2 < bd2:
                bd2, bx, by = d2, pl[i][0] + t * (pl[i + 1][0] - pl[i][0]), pl[i][1] + t * (pl[i + 1][1] - pl[i][1])
                bbr = _align((math.degrees(math.atan2(pl[i + 1][0] - pl[i][0], -(pl[i + 1][1] - pl[i][1]))) + 360.0) % 360.0, b_hdg)
    return bx, by, bbr


def compass_label(heading: float) -> str:
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int(((heading % 360.0) + 22.5) // 45.0) % 8]


def nearest_station(lat: float, lon: float, route_code: str | None = None) -> tuple[CTAStation, float]:
    cands = (STATIONS_BY_ROUTE.get(route_code) if route_code else None) or STATIONS
    return min(((s, haversine_miles(lat, lon, s.lat, s.lon)) for s in cands), key=lambda x: x[1])


def format_direction_label(route_code: str, tr_dr: str, dest_name: str, heading_deg: float = 0.0) -> str:
    line = CTA_LINES.get(route_code)
    if tr_dr == "1" and line:
        card = line.dir1_label
    elif tr_dr == "5" and line:
        card = line.dir5_label
    else:
        card = compass_label(heading_deg or 0.0)
    clean = (dest_name or "").strip()
    return f"{card} → {clean}" if clean else card


def get_real_edge_bearing(route_code: str, seg_idx: int, edge_idx: int) -> float | None:
    return _REAL_EDGE_BEARINGS.get((route_code, seg_idx, edge_idx))


def get_real_edge_miles(route_code: str, seg_idx: int, edge_idx: int) -> float | None:
    return _REAL_EDGE_MILES.get((route_code, seg_idx, edge_idx))


def is_one_way_loop_edge(route_code: str, a_id: str, b_id: str) -> bool:
    _ = b_id
    return route_code in _ONE_WAY_LOOP_ROUTES and a_id in LOOP_NODE_IDS


def infer_track_direction_sign(
    route_code: str, seg_idx: int, edge_idx: int, heading_deg: float,
    tr_dr: str = "", next_station_id: str = "", observed_heading_deg: float | None = None,
) -> int:
    """Return authoritative direction (+1/-1): Loop > observed GPS > trDr > nextStaId > heading."""
    segs = LINE_TRACKS.get(route_code)
    seq = segs[seg_idx] if segs and 0 <= seg_idx < len(segs) else None
    # 1. One-way Loop interior/exit edges (Brown CCW; Purple/Orange/Pink CW) are always +1.
    if seq and 0 <= edge_idx < len(seq) - 1 and is_one_way_loop_edge(route_code, seq[edge_idx], seq[edge_idx + 1]):
        return 1
    fwd = get_real_edge_bearing(route_code, seg_idx, edge_idx)
    # 2. Observed GPS displacement (>= 0.03 mi) overrides stale/mislabeled API trDr.
    if observed_heading_deg is not None and fwd is not None:
        od = abs(((fwd - observed_heading_deg + 180.0) % 360.0) - 180.0)
        if od <= 60.0:
            return 1
        if od >= 120.0:
            return -1
    next_sign = None
    if next_station_id and seq:
        ms = [i for i, sid in enumerate(seq) if sid == next_station_id]
        if ms:
            af, ab = all(i > edge_idx for i in ms), all(i <= edge_idx for i in ms)
            next_sign = 1 if (af and not ab) else (-1 if (ab and not af) else None)
    hdg_sign = None
    if fwd is not None and abs(heading_deg) > 1e-6:
        hd = abs(((fwd - heading_deg + 180.0) % 360.0) - 180.0)
        hdg_sign = 1 if hd <= 55.0 else (-1 if hd >= 125.0 else None)
    # 3. CTA Appendix C trDr unless both next_station_id and heading agree against it.
    dr = _TRDR_SIGN.get(route_code, {}).get((tr_dr or "").strip())
    if dr is not None:
        if next_sign is not None and hdg_sign is not None and next_sign == hdg_sign and next_sign != dr:
            return next_sign
        return dr
    # 4. Unambiguous next_station_id, then 5. compass heading alignment.
    if next_sign is not None:
        return next_sign
    return 1 if fwd is None or abs(((fwd - heading_deg + 180.0) % 360.0) - 180.0) <= 90.0 else -1


def get_real_edge_display_points(route_code: str, seg_idx: int, edge_idx: int, route_screen_polylines) -> list[tuple[float, float]]:
    polys = route_screen_polylines.get(route_code, ())
    span = _REAL_TO_DISPLAY_SLICE.get((route_code, seg_idx, edge_idx))
    if not (0 <= seg_idx < len(polys)) or span is None:
        return []
    poly, (ia, ib) = polys[seg_idx], span
    nidx = getattr(poly, "node_indices", None)
    p0, p1 = (nidx[ia], nidx[ib] + 1) if nidx is not None and ib < len(nidx) else (ia, ib + 1)
    return list(poly[p0:p1])


def validate_map_data() -> list[str]:
    errors: list[str] = []
    valid = set(STATION_BY_ID) | set(VIRTUAL_NODES)
    for code, line in CTA_LINES.items():
        if not (len(line.color) == 7 and line.color.startswith("#")):
            errors.append(f"Line {code} invalid color {line.color!r}")
        rsegs, dsegs = LINE_TRACKS.get(code, ()), DISPLAY_TRACK_SEQUENCES.get(code, ())
        if not rsegs:
            errors.append(f"Line {code} has no track segments")
        if len(dsegs) != len(rsegs):
            errors.append(f"Line {code} segment count mismatch: {len(rsegs)} vs {len(dsegs)}")
        for si, seg in enumerate(rsegs):
            if len(seg) < 2:
                errors.append(f"Line {code} seg {si} < 2 stations")
            errors.extend(f"Line {code} unknown station {sid}" for sid in seg if sid not in STATION_BY_ID)
            if si < len(dsegs):
                errors.extend(f"Line {code} seg {si} edge {seg[ei]}->{seg[ei+1]} unmapped"
                              for ei in range(len(seg) - 1) if (code, si, ei) not in _REAL_TO_DISPLAY_SLICE)
        for si, dseq in enumerate(dsegs):
            errors.extend(f"DISPLAY[{code}][{si}] unknown node {n!r}" for n in dseq if n not in valid)
    for (code, si), (s0, s1) in Y_MERGE_DRAW_SLICE.items():
        dsegs = DISPLAY_TRACK_SEQUENCES.get(code, ())
        if not (0 <= si < len(dsegs)):
            errors.append(f"Y_MERGE invalid ({code}, {si})")
            continue
        n = len(dsegs[si])
        i0, i1 = (s0 if s0 >= 0 else n + s0), (s1 if s1 >= 0 else n + s1)
        if not (0 <= i0 < i1 < n):
            errors.append(f"Y_MERGE[({code}, {si})] out of bounds ({i0}, {i1})")
    for code, pairs in LOOP_ONE_WAY_ARROWS.items():
        if code not in DISPLAY_TRACK_SEQUENCES:
            errors.append(f"LOOP_ONE_WAY_ARROWS unknown {code!r}")
            continue
        dseq = DISPLAY_TRACK_SEQUENCES[code][0]
        errors.extend(f"LOOP_ONE_WAY_ARROWS[{code}] missing {a}->{b}"
                      for a, b in pairs if not any(dseq[i] == a and dseq[i + 1] == b for i in range(len(dseq) - 1)))
    for s in STATIONS:
        if not (icfg.VALIDATION_LAT_MIN <= s.lat <= icfg.VALIDATION_LAT_MAX and icfg.VALIDATION_LON_MIN <= s.lon <= icfg.VALIDATION_LON_MAX):
            errors.append(f"Station {s.name} ({s.station_id}) out of Chicago bounds")
        errors.extend(f"Station {s.name} unknown line {c}" for c in s.lines if c not in CTA_LINES)
    return errors
