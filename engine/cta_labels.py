"""Pure station-label layout engine for the Chicago CTA map.

Implements:
- Viewport-filtered track segment AABBs + Liang-Barsky intersection tests.
- Progressive zoom tiers for ``Auto`` mode (eliminating sudden label cliffs).
- Compact on-map station names (full names remain in hover/sidebar).
- Tight disjoint multi-line clustering (e.g., Jackson Blue/Red, Monroe Blue/Red).
- Alternating sides along corridors + native Tk 9.0 ``45°`` angled labels on
  East/West lines so neighboring stops sit cleanly above/below their dots.
- Tight maximum leader-line reach (``MAX_LEADER_REACH_PX = 42.0``) so crowded
  city-wide views never spawn far-flung leader-line clouds.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from config import cta_config as cfg
from config import cta_internals_config as icfg
from engine.cta_network import (
    ALL_ROUTE_CODES,
    DISPLAY_TRACK_SEQUENCES,
    LOOP_LABEL_SIDE,
    compact_station_name,
    readable_label_color,
)

# Re-exported high-level config constants for compatibility.
MAX_LEADER_REACH_PX = cfg.MAX_LEADER_REACH_PX
LEADER_MIN_DISP_PX = cfg.LEADER_MIN_DISP_PX
_INV_SQRT2 = math.sqrt(0.5)

_RADIAL_ANGLES: Tuple[Tuple[float, float], ...] = tuple(
    (math.cos(math.radians(deg)), math.sin(math.radians(deg)))
    for deg in (0, 180, -90, 90, -45, 45, -135, 135, -22, 22, -158, 158, -68, 68, -112, 112)
)

MeasureFontFn = Callable[[str, int, bool], Tuple[float, float]]
BBox = Tuple[float, float, float, float]


@dataclass(frozen=True)
class StationLabelInput:
    station_id: str
    name: str
    lines: Tuple[str, ...]
    is_terminal: bool
    is_transfer: bool
    cx: float
    cy: float
    bbox: BBox


@dataclass(frozen=True)
class PlacedLabelRow:
    text: str
    primary_line: str
    text_color: str
    bold: bool
    station_id: str = ""


@dataclass(frozen=True)
class PlacedLabelItem:
    rows: Tuple[PlacedLabelRow, ...]
    box: BBox
    anchor_x: float
    anchor_y: float
    tk_anchor: str
    angle: float
    font_size: int
    line_h: float
    swatch_w: float
    is_multi: bool
    station_cx: float
    station_cy: float
    displacement: float


@dataclass(frozen=True)
class LabelLayoutResult:
    items: List[PlacedLabelItem]
    total_candidates: int
    hidden_count: int


def box_overlap_area(a: BBox, b: BBox) -> float:
    """Return overlap area between two axis-aligned rectangles ``(x0, y0, x1, y1)``."""
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    return 0.0 if (ox <= 0.0 or oy <= 0.0) else ox * oy


def segment_intersects_rect(
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    rect: BBox,
    pad: float = 0.0,
) -> bool:
    """Liang-Barsky test: return True if line segment ``p1-p2`` hits ``rect`` (+pad)."""
    rx0, ry0, rx1, ry1 = rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad
    x0, y0 = p1
    dx = p2[0] - x0
    dy = p2[1] - y0

    if max(x0, p2[0]) < rx0 or min(x0, p2[0]) > rx1:
        return False
    if max(y0, p2[1]) < ry0 or min(y0, p2[1]) > ry1:
        return False

    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, x0 - rx0),
        (dx, rx1 - x0),
        (-dy, y0 - ry0),
        (dy, ry1 - y0),
    ):
        if abs(p) < 1e-9:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _compute_all_station_axes(
    route_polys: Dict[str, List[List[Tuple[float, float]]]],
) -> Dict[str, str]:
    """Compute ``'ew'`` / ``'ns'`` track axis for every station in a single O(nodes) pass."""
    totals: Dict[str, List[float]] = {}
    for code, seqs in DISPLAY_TRACK_SEQUENCES.items():
        polys = route_polys.get(code)
        if not polys:
            continue
        for s_idx, seq in enumerate(seqs):
            if s_idx >= len(polys):
                continue
            pts = getattr(polys[s_idx], "raw_points", polys[s_idx])
            n_pts = len(pts)
            n_seq = len(seq)
            for i, nid in enumerate(seq):
                if i >= n_pts or nid.startswith("_"):
                    continue
                acc = totals.get(nid)
                if acc is None:
                    acc = [0.0, 0.0]
                    totals[nid] = acc
                if i > 0:
                    acc[0] += abs(pts[i][0] - pts[i - 1][0])
                    acc[1] += abs(pts[i][1] - pts[i - 1][1])
                if i < n_seq - 1 and (i + 1) < n_pts:
                    acc[0] += abs(pts[i + 1][0] - pts[i][0])
                    acc[1] += abs(pts[i + 1][1] - pts[i][1])
    return {
        sid: ("ns" if (dx == 0.0 and dy == 0.0) else ("ew" if dx >= dy else "ns"))
        for sid, (dx, dy) in totals.items()
    }


def determine_station_axis(
    station_id: str,
    route_polys: Dict[str, List[List[Tuple[float, float]]]],
) -> str:
    """Return ``'ew'`` if tracks through ``station_id`` run east/west, else ``'ns'``."""
    if station_id.startswith("_"):
        return "ns"
    dx_total = 0.0
    dy_total = 0.0
    for code, seqs in DISPLAY_TRACK_SEQUENCES.items():
        polys = route_polys.get(code)
        if not polys:
            continue
        for s_idx, seq in enumerate(seqs):
            if s_idx >= len(polys) or station_id not in seq:
                continue
            pts = getattr(polys[s_idx], "raw_points", polys[s_idx])
            n_pts = len(pts)
            n_seq = len(seq)
            for i, nid in enumerate(seq):
                if i >= n_pts or nid != station_id:
                    continue
                if i > 0:
                    dx_total += abs(pts[i][0] - pts[i - 1][0])
                    dy_total += abs(pts[i][1] - pts[i - 1][1])
                if i < n_seq - 1 and (i + 1) < n_pts:
                    dx_total += abs(pts[i + 1][0] - pts[i][0])
                    dy_total += abs(pts[i + 1][1] - pts[i][1])
    if dx_total == 0.0 and dy_total == 0.0:
        return "ns"
    return "ew" if dx_total >= dy_total else "ns"


def select_labeled_stations(
    stations: Sequence[StationLabelInput],
    sta_mode: str,
    zoom: float,
) -> List[StationLabelInput]:
    """Filter visible stations using smooth progressive zoom tiers in ``Auto`` mode.

    - ``Off``: none
    - ``All``: all visible stations
    - ``Auto``:
        * ``zoom < 1.5``: terminals only
        * ``1.5 <= zoom < 2.6``: terminals + transfer hubs
        * ``2.6 <= zoom < 4.5``: add corridor stops spaced >= 45px apart
        * ``zoom >= 4.5``: all visible stops
    """
    if sta_mode == "Off":
        return []
    if sta_mode == "All" or zoom >= cfg.AUTO_LABEL_ZOOM_ALL:
        return list(stations)

    if zoom < cfg.AUTO_LABEL_ZOOM_TERMINALS_ONLY:
        return [s for s in stations if s.is_terminal]
    if zoom < cfg.AUTO_LABEL_ZOOM_TRANSFERS:
        return [s for s in stations if s.is_terminal or s.is_transfer]

    selected: List[StationLabelInput] = [
        s for s in stations if s.is_terminal or s.is_transfer
    ]
    min_spacing = icfg.AUTO_LABEL_CORRIDOR_MIN_SPACING_PX
    for s in stations:
        if s.is_terminal or s.is_transfer:
            continue
        if all(math.hypot(s.cx - o.cx, s.cy - o.cy) >= min_spacing for o in selected):
            selected.append(s)
    return selected


def cluster_close_disjoint_stations(
    entries: Sequence[StationLabelInput],
    threshold_px: float = icfg.CLUSTER_RADIUS_LOW_ZOOM_PX,
) -> List[List[StationLabelInput]]:
    """Group genuinely adjacent stops on different lines into vertical stacks.

    Stations on identical line sets never merge; Loop stations forced onto
    opposite sides (e.g., west vs east) never merge.
    """
    n = len(entries)
    visited = [False] * n
    clusters: List[List[StationLabelInput]] = []

    for i in range(n):
        if visited[i]:
            continue
        visited[i] = True
        group = [entries[i]]
        for j in range(i + 1, n):
            if visited[j]:
                continue
            ej = entries[j]
            lines_j = set(ej.lines)
            side_j = LOOP_LABEL_SIDE.get(ej.station_id)
            compatible = True
            close_enough = False
            for eg in group:
                side_g = LOOP_LABEL_SIDE.get(eg.station_id)
                if side_j and side_g and side_j != side_g:
                    compatible = False
                    break
                if lines_j == set(eg.lines):
                    compatible = False
                    break
                if math.hypot(ej.cx - eg.cx, ej.cy - eg.cy) <= threshold_px:
                    close_enough = True
            if compatible and close_enough:
                visited[j] = True
                group.append(ej)

        group.sort(key=lambda e: (ALL_ROUTE_CODES.index(e.lines[0]), e.name))
        clusters.append(group)

    return clusters


def rotated_45_label_bbox(
    ax: float,
    ay: float,
    text_w: float,
    text_h: float,
    tk_anchor: str,
    pad: float = 2.0,
) -> BBox:
    """Compute exact AABB matching Tk 9.0 ``create_text(..., angle=45)``."""
    wc = text_w * _INV_SQRT2
    hc = text_h * _INV_SQRT2
    if tk_anchor == "sw":
        return (ax - hc - pad, ay - wc - hc - pad, ax + wc + pad, ay + pad)
    # "ne" (hanging cleanly down-and-left below an East/West track)
    return (ax - wc - pad, ay - pad, ax + hc + pad, ay + wc + hc + pad)


def _point_to_box_distance(px: float, py: float, box: BBox) -> float:
    """Exact Euclidean distance from a point to the nearest point on an AABB."""
    bx0, by0, bx1, by1 = box
    cx = bx0 if px < bx0 else (bx1 if px > bx1 else px)
    cy = by0 if py < by0 else (by1 if py > by1 else py)
    return math.hypot(px - cx, py - cy)


_TrackEntry = Tuple[Tuple[float, float], Tuple[float, float], float, float, float, float]


def _build_collision_grids(
    route_polys: Dict[str, List[List[Tuple[float, float]]]],
    node_boxes: Sequence[BBox],
    track_clearance: float,
    viewport_w: int,
    viewport_h: int,
) -> Tuple[Dict[Tuple[int, int], List[_TrackEntry]], Dict[Tuple[int, int], List[BBox]]]:
    """Build viewport-clamped spatial grids for track segments and station nodes."""
    shift = icfg.SPATIAL_GRID_CELL_SHIFT
    margin = cfg.MAX_LEADER_REACH_PX + icfg.LABEL_VIEWPORT_MARGIN_PAD_PX
    max_gx = (viewport_w >> shift) + 1
    max_gy = (viewport_h >> shift) + 1

    track_grid: Dict[Tuple[int, int], List[_TrackEntry]] = {}
    for polys in route_polys.values():
        for poly in polys:
            for i in range(len(poly) - 1):
                p1, p2 = poly[i], poly[i + 1]
                minx, maxx = (p1[0], p2[0]) if p1[0] <= p2[0] else (p2[0], p1[0])
                miny, maxy = (p1[1], p2[1]) if p1[1] <= p2[1] else (p2[1], p1[1])
                if maxx < -margin or minx > viewport_w + margin or maxy < -margin or miny > viewport_h + margin:
                    continue
                sminx = minx - track_clearance
                sminy = miny - track_clearance
                smaxx = maxx + track_clearance
                smaxy = maxy + track_clearance
                entry: _TrackEntry = (p1, p2, sminx, sminy, smaxx, smaxy)
                gx0, gx1 = max(0, int(sminx) >> shift), min(max_gx, int(smaxx) >> shift)
                gy0, gy1 = max(0, int(sminy) >> shift), min(max_gy, int(smaxy) >> shift)
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        track_grid.setdefault((gx, gy), []).append(entry)

    node_grid: Dict[Tuple[int, int], List[BBox]] = {}
    for nb in node_boxes:
        nx0, ny0, nx1, ny1 = nb
        gx0, gx1 = max(0, int(nx0) >> shift), min(max_gx, int(nx1) >> shift)
        gy0, gy1 = max(0, int(ny0) >> shift), min(max_gy, int(ny1) >> shift)
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                node_grid.setdefault((gx, gy), []).append(nb)

    return track_grid, node_grid


def compute_station_label_layout(
    visible_stations: Sequence[StationLabelInput],
    route_polys: Dict[str, List[List[Tuple[float, float]]]],
    node_boxes: Sequence[BBox],
    sta_mode: str,
    zoom: float,
    line_width: int,
    viewport_w: int,
    viewport_h: int,
    measure_fn: MeasureFontFn,
) -> LabelLayoutResult:
    """Compute crisp, collision-free station labels without far-flung bunching."""
    chosen_stations = select_labeled_stations(visible_stations, sta_mode, zoom)
    if not chosen_stations:
        return LabelLayoutResult(items=[], total_candidates=0, hidden_count=0)

    # Spatial grid (clamped to viewport) + single-pass station axes.
    grid_shift = icfg.SPATIAL_GRID_CELL_SHIFT
    track_clearance = max(
        icfg.TRACK_CLEARANCE_MIN_PX,
        line_width * icfg.TRACK_CLEARANCE_LW_MULT + icfg.TRACK_CLEARANCE_OFFSET_PX,
    )
    track_grid, node_grid = _build_collision_grids(
        route_polys, node_boxes, track_clearance, viewport_w, viewport_h
    )
    station_axes = _compute_all_station_axes(route_polys)
    placed_grid: Dict[Tuple[int, int], List[BBox]] = {}

    # Tighter clustering radius so only truly adjacent different-line stops stack.
    cluster_radius = (
        icfg.CLUSTER_RADIUS_LOW_ZOOM_PX
        if zoom < icfg.CLUSTER_ZOOM_MID
        else (icfg.CLUSTER_RADIUS_MID_ZOOM_PX if zoom < icfg.CLUSTER_ZOOM_HIGH else icfg.CLUSTER_RADIUS_HIGH_ZOOM_PX)
    )
    clusters = cluster_close_disjoint_stations(chosen_stations, threshold_px=cluster_radius)

    # Sort spatially within priority tiers so alternating sides march neatly along tracks.
    clusters.sort(
        key=lambda grp: (
            0 if any(e.station_id in LOOP_LABEL_SIDE for e in grp) else (
                1 if any(e.is_terminal for e in grp) else (
                    2 if any(e.is_transfer for e in grp) else 3
                )
            ),
            round(grp[0].cx / 12.0),
            round(grp[0].cy / 12.0),
        )
    )

    placed_items: List[PlacedLabelItem] = []
    hidden_count = 0
    pad_gap = max(icfg.LABEL_PAD_GAP_MIN_PX, track_clearance + icfg.LABEL_PAD_GAP_OFFSET_PX)

    # Track per-corridor parity so consecutive E/W and N/S stations alternate cleanly.
    axis_counters: Dict[str, int] = {"ew": 0, "ns": 0}

    def _box_is_clean(box: BBox) -> bool:
        bx0, by0, bx1, by1 = box
        edge_pad = icfg.LABEL_VIEWPORT_EDGE_PAD_PX
        if bx0 < edge_pad or by0 < edge_pad or bx1 > viewport_w - edge_pad or by1 > viewport_h - edge_pad:
            return False
        gx0, gx1 = int(bx0) >> grid_shift, int(bx1) >> grid_shift
        gy0, gy1 = int(by0) >> grid_shift, int(by1) >> grid_shift
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                cell = (gx, gy)
                p_list = placed_grid.get(cell)
                if p_list:
                    for px0, py0, px1, py1 in p_list:
                        if bx0 < px1 and bx1 > px0 and by0 < py1 and by1 > py0:
                            return False
                n_list = node_grid.get(cell)
                if n_list:
                    for nx0, ny0, nx1, ny1 in n_list:
                        if bx0 < nx1 and bx1 > nx0 and by0 < ny1 and by1 > ny0:
                            return False
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                t_list = track_grid.get((gx, gy))
                if not t_list:
                    continue
                for p1, p2, sminx, sminy, smaxx, smaxy in t_list:
                    if bx1 < sminx or bx0 > smaxx or by1 < sminy or by0 > smaxy:
                        continue
                    if segment_intersects_rect(p1, p2, box, pad=track_clearance):
                        return False
        return True

    def _register_placed(box: BBox) -> None:
        bx0, by0, bx1, by1 = box
        for gx in range(int(bx0) >> grid_shift, (int(bx1) >> grid_shift) + 1):
            for gy in range(int(by0) >> grid_shift, (int(by1) >> grid_shift) + 1):
                placed_grid.setdefault((gx, gy), []).append(box)

    for group in clusters:
        is_multi = len(group) >= 2
        has_terminal = any(e.is_terminal for e in group)
        has_transfer = any(e.is_transfer for e in group)

        if sta_mode == "All" and zoom < icfg.LABEL_FONT_ALL_SMALL_ZOOM and not is_multi and not has_terminal:
            font_size = icfg.LABEL_FONT_SIZE_COMPACT
        else:
            font_size = icfg.LABEL_FONT_SIZE_MAJOR if (has_terminal or has_transfer) else icfg.LABEL_FONT_SIZE_REGULAR

        # Keep line qualifier only if two stops in the same stack share a stripped name.
        stripped_names = [compact_station_name(e.name, keep_qualifier=False) for e in group]
        need_qualifier = is_multi and (len(set(stripped_names)) < len(stripped_names))

        rows: List[PlacedLabelRow] = []
        max_text_w = 0.0
        max_text_h = 0.0
        for e in group:
            display_txt = compact_station_name(e.name, keep_qualifier=need_qualifier)
            bold = e.is_terminal or is_multi
            tw, th = measure_fn(display_txt, font_size, bold)
            max_text_w = max(max_text_w, tw)
            max_text_h = max(max_text_h, th)
            primary = e.lines[0]
            rows.append(
                PlacedLabelRow(
                    text=display_txt,
                    primary_line=primary,
                    text_color=readable_label_color(primary) if is_multi else cfg.COLOR_TEXT_LABEL,
                    bold=bold,
                    station_id=e.station_id,
                )
            )

        line_h = max_text_h + 1.5
        swatch_w = 10.0 if is_multi else 0.0
        box_w = max_text_w + swatch_w + 6.0
        box_h = line_h * len(group) + 4.0

        gx0 = min(e.bbox[0] for e in group)
        gy0 = min(e.bbox[1] for e in group)
        gx1 = max(e.bbox[2] for e in group)
        gy1 = max(e.bbox[3] for e in group)
        gcx = (gx0 + gx1) * 0.5
        gcy = (gy0 + gy1) * 0.5

        forced_side: Optional[str] = next(
            (LOOP_LABEL_SIDE[e.station_id] for e in group if e.station_id in LOOP_LABEL_SIDE),
            None,
        )

        # Candidate tuple: (box, anchor_x, anchor_y, tk_anchor, angle, disp)
        candidates: List[Tuple[BBox, float, float, str, float, float]] = []

        def _add_horiz(side: str, dist: float, shift: float = 0.0) -> None:
            if side == "left":
                bx1 = gx0 - dist
                bx0 = bx1 - box_w
                by0 = gcy - box_h * 0.5 + shift
                by1 = by0 + box_h
            elif side == "right":
                bx0 = gx1 + dist
                bx1 = bx0 + box_w
                by0 = gcy - box_h * 0.5 + shift
                by1 = by0 + box_h
            elif side == "above":
                bx0 = gcx - box_w * 0.5 + shift
                bx1 = bx0 + box_w
                by1 = gy0 - dist
                by0 = by1 - box_h
            else:  # below
                bx0 = gcx - box_w * 0.5 + shift
                bx1 = bx0 + box_w
                by0 = gy1 + dist
                by1 = by0 + box_h
            bb = (bx0, by0, bx1, by1)
            disp = _point_to_box_distance(gcx, gcy, bb)
            if disp <= MAX_LEADER_REACH_PX:
                candidates.append((bb, bx0 + 3.0, by0 + 2.0, "w", 0.0, disp))

        def _add_ew_45(above: bool, dist: float, shift: float = 0.0) -> None:
            if above:
                ax = gcx + shift
                ay = gy0 - dist
                bb = rotated_45_label_bbox(ax, ay, max_text_w, max_text_h, "sw", pad=2.0)
                disp = _point_to_box_distance(gcx, gcy, bb)
                if disp <= cfg.MAX_LEADER_REACH_PX:
                    candidates.append((bb, ax, ay, "sw", cfg.LABEL_ROTATION_ANGLE_DEG, disp))
            else:
                ax = gcx + shift
                ay = gy1 + dist
                bb = rotated_45_label_bbox(ax, ay, max_text_w, max_text_h, "ne", pad=2.0)
                disp = _point_to_box_distance(gcx, gcy, bb)
                if disp <= cfg.MAX_LEADER_REACH_PX:
                    candidates.append((bb, ax, ay, "ne", cfg.LABEL_ROTATION_ANGLE_DEG, disp))

        if forced_side is not None:
            # Strictly honor Loop outside edge (west=left, east=right, north=above, south=below)
            if forced_side in ("left", "right"):
                for dist in (pad_gap, pad_gap + 10.0, pad_gap + 22.0):
                    for shift in (0.0, 12.0, -12.0, 24.0, -24.0):
                        _add_horiz(forced_side, dist, shift)
            else:
                for dist in (pad_gap, pad_gap + 10.0, pad_gap + 22.0):
                    for shift in (0.0, 20.0, -20.0, 36.0, -36.0):
                        _add_horiz(forced_side, dist, shift)
        else:
            axis = station_axes.get(group[0].station_id, "ns")
            parity = axis_counters[axis]
            axis_counters[axis] += 1

            if axis == "ew":
                # East/West corridors: prefer alternating 45-degree angled labels above/below!
                prefer_above = (parity % 2 == 0)
                if not is_multi:
                    side_flags = (prefer_above, not prefer_above)
                    for dist in (pad_gap, pad_gap + 10.0, pad_gap + 22.0):
                        for is_above in side_flags:
                            for shift in (0.0, 8.0, -8.0):
                                _add_ew_45(is_above, dist, shift)
                # Horizontal fallback for multi-station stacks or terminals
                h_sides = ("above", "below", "right", "left") if prefer_above else ("below", "above", "left", "right")
                for dist in (pad_gap, pad_gap + 12.0, pad_gap + 24.0):
                    for s_name in h_sides:
                        for shift in (0.0, 16.0, -16.0):
                            _add_horiz(s_name, dist, shift)
            else:
                # North/South corridors: strictly alternate right / left
                sides = ("right", "left", "above", "below") if (parity % 2 == 0) else ("left", "right", "below", "above")
                for dist in (pad_gap, pad_gap + 10.0, pad_gap + 22.0):
                    for s_name in sides:
                        for shift in (0.0, 12.0, -12.0, 22.0, -22.0):
                            _add_horiz(s_name, dist, shift)

        chosen: Optional[Tuple[BBox, float, float, str, float, float]] = None
        for cand in candidates:
            if _box_is_clean(cand[0]):
                chosen = cand
                break

        # Tight radial fallback (capped at MAX_LEADER_REACH_PX = 42px — never spawns
        # distant floating clouds of leader lines!).
        if chosen is None:
            if forced_side == "left":
                ang_pref = [a for a in _RADIAL_ANGLES if a[0] < -0.1]
            elif forced_side == "right":
                ang_pref = [a for a in _RADIAL_ANGLES if a[0] > 0.1]
            elif forced_side == "above":
                ang_pref = [a for a in _RADIAL_ANGLES if a[1] < -0.1]
            elif forced_side == "below":
                ang_pref = [a for a in _RADIAL_ANGLES if a[1] > 0.1]
            else:
                ang_pref = list(_RADIAL_ANGLES)

            for rad_px in (20.0, 30.0, MAX_LEADER_REACH_PX - 2.0):
                for ux, uy in ang_pref:
                    ccx = gcx + ux * (rad_px + box_w * 0.35)
                    ccy = gcy + uy * (rad_px + box_h * 0.35)
                    bx0, by0 = ccx - box_w * 0.5, ccy - box_h * 0.5
                    bb = (bx0, by0, bx0 + box_w, by0 + box_h)
                    disp = _point_to_box_distance(gcx, gcy, bb)
                    if disp <= MAX_LEADER_REACH_PX and _box_is_clean(bb):
                        chosen = (bb, bx0 + 3.0, by0 + 2.0, "w", 0.0, disp)
                        break
                if chosen is not None:
                    break

        if chosen is None:
            hidden_count += len(group)
            continue

        bb, ax, ay, tk_anc, angle, disp = chosen
        _register_placed(bb)
        placed_items.append(
            PlacedLabelItem(
                rows=tuple(rows),
                box=bb,
                anchor_x=ax,
                anchor_y=ay,
                tk_anchor=tk_anc,
                angle=angle,
                font_size=font_size,
                line_h=line_h,
                swatch_w=swatch_w,
                is_multi=is_multi,
                station_cx=gcx,
                station_cy=gcy,
                displacement=disp,
            )
        )

    return LabelLayoutResult(
        items=placed_items,
        total_candidates=len(chosen_stations),
        hidden_count=hidden_count,
    )


_CALLOUT_DIRS: Tuple[Tuple[float, float], ...] = tuple(
    (math.cos(math.radians(a)), math.sin(math.radians(a)))
    for a in (0, 30, -30, 180, 150, -150, -90, 90, 60, -60, 120, -120, 15, -15, 165, -165)
)


def choose_callout_box(
    anchor_x: float,
    anchor_y: float,
    box_w: float,
    box_h: float,
    viewport_w: int,
    viewport_h: int,
    obstacle_boxes: Sequence[BBox],
    track_segments: Sequence[Tuple[Tuple[float, float], Tuple[float, float]]],
    track_pad: float = icfg.CALLOUT_DEFAULT_TRACK_PAD_PX,
    margin: float = icfg.CALLOUT_VIEWPORT_MARGIN_PX,
) -> Tuple[BBox, bool]:
    """Place a floating callout rectangle so it avoids covering other visuals.

    Searches outward in concentric rings around ``(anchor_x, anchor_y)`` while
    staying strictly inside the viewport. Returns ``(box, is_completely_clear)``.
    When no zero-overlap spot exists (e.g. extremely dense Loop zoom), returns
    the lowest-overlap placement available inside the viewport.
    """
    max_x0 = max(margin, viewport_w - margin - box_w)
    max_y0 = max(margin, viewport_h - margin - box_h)

    # Index obstacle_boxes and track segment AABBs into 64px spatial grids bounded by
    # the candidate search region [margin, max_x0 + box_w] x [margin, max_y0 + box_h].
    shift = icfg.SPATIAL_GRID_CELL_SHIFT
    reg_x0 = margin
    reg_y0 = margin
    reg_x1 = max_x0 + box_w
    reg_y1 = max_y0 + box_h
    min_gx = math.floor(reg_x0) >> shift
    max_gx = math.floor(reg_x1) >> shift
    min_gy = math.floor(reg_y0) >> shift
    max_gy = math.floor(reg_y1) >> shift

    obs_grid: Dict[Tuple[int, int], List[int]] = {}
    for idx, (ox0, oy0, ox1, oy1) in enumerate(obstacle_boxes):
        if ox1 <= reg_x0 or ox0 >= reg_x1 or oy1 <= reg_y0 or oy0 >= reg_y1:
            continue
        gx0 = max(min_gx, math.floor(ox0) >> shift)
        gx1 = min(max_gx, math.floor(ox1) >> shift)
        gy0 = max(min_gy, math.floor(oy0) >> shift)
        gy1 = min(max_gy, math.floor(oy1) >> shift)
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                obs_grid.setdefault((gx, gy), []).append(idx)

    seg_aabbs: List[Tuple[Tuple[float, float], Tuple[float, float], float, float, float, float]] = []
    seg_grid: Dict[Tuple[int, int], List[int]] = {}
    for p1, p2 in track_segments:
        minx, maxx = (p1[0], p2[0]) if p1[0] <= p2[0] else (p2[0], p1[0])
        miny, maxy = (p1[1], p2[1]) if p1[1] <= p2[1] else (p2[1], p1[1])
        sminx = minx - track_pad
        sminy = miny - track_pad
        smaxx = maxx + track_pad
        smaxy = maxy + track_pad
        if smaxx < reg_x0 or sminx > reg_x1 or smaxy < reg_y0 or sminy > reg_y1:
            continue
        s_idx = len(seg_aabbs)
        seg_aabbs.append((p1, p2, sminx, sminy, smaxx, smaxy))
        gx0 = max(min_gx, math.floor(sminx) >> shift)
        gx1 = min(max_gx, math.floor(smaxx) >> shift)
        gy0 = max(min_gy, math.floor(sminy) >> shift)
        gy1 = min(max_gy, math.floor(smaxy) >> shift)
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                seg_grid.setdefault((gx, gy), []).append(s_idx)

    obs_stamp = [0] * len(obstacle_boxes)
    seg_stamp = [0] * len(seg_aabbs)
    stamp = 0

    def _score_box(box: BBox) -> Tuple[float, bool]:
        nonlocal stamp
        stamp += 1
        cur_stamp = stamp
        bx0, by0, bx1, by1 = box
        gx0 = math.floor(bx0) >> shift
        gx1 = math.floor(bx1) >> shift
        gy0 = math.floor(by0) >> shift
        gy1 = math.floor(by1) >> shift

        overlap_area = 0.0
        track_hits = 0
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                cell = (gx, gy)
                o_list = obs_grid.get(cell)
                if o_list:
                    for idx in o_list:
                        if obs_stamp[idx] == cur_stamp:
                            continue
                        obs_stamp[idx] = cur_stamp
                        ob = obstacle_boxes[idx]
                        if bx0 < ob[2] and bx1 > ob[0] and by0 < ob[3] and by1 > ob[1]:
                            overlap_area += (min(bx1, ob[2]) - max(bx0, ob[0])) * (min(by1, ob[3]) - max(by0, ob[1]))
                s_list = seg_grid.get(cell)
                if s_list:
                    for idx in s_list:
                        if seg_stamp[idx] == cur_stamp:
                            continue
                        seg_stamp[idx] = cur_stamp
                        p1, p2, sminx, sminy, smaxx, smaxy = seg_aabbs[idx]
                        if bx1 < sminx or bx0 > smaxx or by1 < sminy or by0 > smaxy:
                            continue
                        if segment_intersects_rect(p1, p2, box, pad=track_pad):
                            track_hits += 1

        is_clear = (overlap_area == 0.0 and track_hits == 0)
        penalty = overlap_area + track_hits * icfg.CALLOUT_TRACK_HIT_PENALTY
        return penalty, is_clear

    init_x0 = max(margin, min(max_x0, anchor_x + 18.0))
    init_y0 = max(margin, min(max_y0, anchor_y - box_h * 0.5))
    best_box: BBox = (init_x0, init_y0, init_x0 + box_w, init_y0 + box_h)
    best_score = float("inf")
    seen_candidates: set[Tuple[int, int]] = set()

    for gap in icfg.CALLOUT_SEARCH_GAPS_PX:
        for ux, uy in _CALLOUT_DIRS:
            # Position box edge roughly `gap` away from anchor along (ux, uy).
            if ux > 0.25:
                bx0 = anchor_x + gap * ux
            elif ux < -0.25:
                bx0 = anchor_x + gap * ux - box_w
            else:
                bx0 = anchor_x - box_w * 0.5

            if uy > 0.25:
                by0 = anchor_y + gap * uy
            elif uy < -0.25:
                by0 = anchor_y + gap * uy - box_h
            else:
                by0 = anchor_y - box_h * 0.5

            bx0 = max(margin, min(max_x0, bx0))
            by0 = max(margin, min(max_y0, by0))
            ckey = (int(round(bx0 * 0.5)), int(round(by0 * 0.5)))
            if ckey in seen_candidates:
                continue
            seen_candidates.add(ckey)

            cand: BBox = (bx0, by0, bx0 + box_w, by0 + box_h)
            penalty, is_clear = _score_box(cand)
            if is_clear:
                return cand, True

            dist = math.hypot((bx0 + bx0 + box_w) * 0.5 - anchor_x, (by0 + by0 + box_h) * 0.5 - anchor_y)
            total = penalty + dist * icfg.CALLOUT_DIST_WEIGHT
            if total < best_score:
                best_score = total
                best_box = cand

    # Fallback: scan a coarse viewport grid sorted nearest-first to catch clear pockets
    # between radial rays (especially on narrower viewports or with larger station cards).
    step_x = max(16.0, min(28.0, (max_x0 - margin) / 14.0)) if max_x0 > margin else 24.0
    step_y = max(16.0, min(28.0, (max_y0 - margin) / 18.0)) if max_y0 > margin else 24.0
    xs: List[float] = []
    cx = margin
    while cx < max_x0 - 1.0:
        xs.append(cx)
        cx += step_x
    xs.append(max_x0)
    ys: List[float] = []
    cy = margin
    while cy < max_y0 - 1.0:
        ys.append(cy)
        cy += step_y
    ys.append(max_y0)

    grid_cands: List[Tuple[float, float, float]] = []
    half_w = box_w * 0.5
    half_h = box_h * 0.5
    for bx0 in xs:
        for by0 in ys:
            ckey = (int(round(bx0 * 0.5)), int(round(by0 * 0.5)))
            if ckey in seen_candidates:
                continue
            seen_candidates.add(ckey)
            d = math.hypot((bx0 + half_w) - anchor_x, (by0 + half_h) - anchor_y)
            grid_cands.append((d, bx0, by0))
    grid_cands.sort(key=lambda item: item[0])

    for dist, bx0, by0 in grid_cands:
        cand = (bx0, by0, bx0 + box_w, by0 + box_h)
        penalty, is_clear = _score_box(cand)
        if is_clear:
            return cand, True
        total = penalty + dist * icfg.CALLOUT_DIST_WEIGHT
        if total < best_score:
            best_score = total
            best_box = cand

    return best_box, False
