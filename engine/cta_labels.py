"""Station-label layout engine and spatial-grid obstacle-free callout solver."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable, Sequence

from config import cta_config as cfg, cta_internals_config as icfg
from engine.cta_network import ALL_ROUTE_CODES, DISPLAY_TRACK_SEQUENCES, LOOP_LABEL_SIDE, compact_station_name, readable_label_color

MAX_LEADER_REACH_PX = cfg.MAX_LEADER_REACH_PX
LEADER_MIN_DISP_PX = cfg.LEADER_MIN_DISP_PX
_INV_SQRT2 = math.sqrt(0.5)
_RADIAL_DIRS = tuple((math.cos(math.radians(d)), math.sin(math.radians(d)))
                     for d in (0, 180, -90, 90, -45, 45, -135, 135, -22, 22, -158, 158, -68, 68, -112, 112))
_CALLOUT_DIRS = tuple((math.cos(math.radians(a)), math.sin(math.radians(a)))
                      for a in (0, 30, -30, 180, 150, -150, -90, 90, 60, -60, 120, -120, 15, -15, 165, -165))
MeasureFontFn = Callable[[str, int, bool], tuple[float, float]]
BBox = tuple[float, float, float, float]


@dataclass(frozen=True)
class StationLabelInput:
    station_id: str
    name: str
    lines: tuple[str, ...]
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
    rows: tuple[PlacedLabelRow, ...]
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
    items: list[PlacedLabelItem]
    total_candidates: int
    hidden_count: int


def box_overlap_area(a: BBox, b: BBox) -> float:
    ox, oy = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return 0.0 if ox <= 0.0 or oy <= 0.0 else ox * oy


def segment_intersects_rect(p1: tuple[float, float], p2: tuple[float, float], rect: BBox, pad: float = 0.0) -> bool:
    rx0, ry0, rx1, ry1 = rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad
    x0, y0 = p1
    dx, dy = p2[0] - x0, p2[1] - y0
    if max(x0, p2[0]) < rx0 or min(x0, p2[0]) > rx1 or max(y0, p2[1]) < ry0 or min(y0, p2[1]) > ry1:
        return False
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - rx0), (dx, rx1 - x0), (-dy, y0 - ry0), (dy, ry1 - y0)):
        if abs(p) < 1e-9:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                t0 = max(t0, r)
            else:
                if r < t0:
                    return False
                t1 = min(t1, r)
    return t0 <= t1


def _compute_all_station_axes(route_polys) -> dict[str, str]:
    totals: dict[str, list[float]] = {}
    for code, seqs in DISPLAY_TRACK_SEQUENCES.items():
        polys = route_polys.get(code)
        if not polys:
            continue
        for si, seq in enumerate(seqs[:len(polys)]):
            pts = getattr(polys[si], "raw_points", polys[si])
            np, ns = len(pts), len(seq)
            for i, nid in enumerate(seq):
                if i >= np or nid.startswith("_"):
                    continue
                acc = totals.setdefault(nid, [0.0, 0.0])
                if i > 0:
                    acc[0] += abs(pts[i][0] - pts[i - 1][0])
                    acc[1] += abs(pts[i][1] - pts[i - 1][1])
                if i < ns - 1 and i + 1 < np:
                    acc[0] += abs(pts[i + 1][0] - pts[i][0])
                    acc[1] += abs(pts[i + 1][1] - pts[i][1])
    return {sid: ("ns" if (dx == 0.0 and dy == 0.0) else ("ew" if dx >= dy else "ns")) for sid, (dx, dy) in totals.items()}


def determine_station_axis(station_id: str, route_polys) -> str:
    if station_id.startswith("_"):
        return "ns"
    dx = dy = 0.0
    for code, seqs in DISPLAY_TRACK_SEQUENCES.items():
        polys = route_polys.get(code)
        if not polys:
            continue
        for si, seq in enumerate(seqs[:len(polys)]):
            if station_id not in seq:
                continue
            pts = getattr(polys[si], "raw_points", polys[si])
            np, ns = len(pts), len(seq)
            for i, nid in enumerate(seq):
                if i >= np or nid != station_id:
                    continue
                if i > 0:
                    dx += abs(pts[i][0] - pts[i - 1][0])
                    dy += abs(pts[i][1] - pts[i - 1][1])
                if i < ns - 1 and i + 1 < np:
                    dx += abs(pts[i + 1][0] - pts[i][0])
                    dy += abs(pts[i + 1][1] - pts[i][1])
    return "ns" if dx == 0.0 and dy == 0.0 else ("ew" if dx >= dy else "ns")


def select_labeled_stations(stations: Sequence[StationLabelInput], sta_mode: str, zoom: float) -> list[StationLabelInput]:
    if sta_mode == "Off":
        return []
    if sta_mode == "All" or zoom >= cfg.AUTO_LABEL_ZOOM_ALL:
        return list(stations)
    if zoom < cfg.AUTO_LABEL_ZOOM_TERMINALS_ONLY:
        return [s for s in stations if s.is_terminal]
    if zoom < cfg.AUTO_LABEL_ZOOM_TRANSFERS:
        return [s for s in stations if s.is_terminal or s.is_transfer]
    sel = [s for s in stations if s.is_terminal or s.is_transfer]
    ms = icfg.AUTO_LABEL_CORRIDOR_MIN_SPACING_PX
    for s in stations:
        if not (s.is_terminal or s.is_transfer) and all(math.hypot(s.cx - o.cx, s.cy - o.cy) >= ms for o in sel):
            sel.append(s)
    return sel


def cluster_close_disjoint_stations(entries: Sequence[StationLabelInput], threshold_px: float = icfg.CLUSTER_RADIUS_LOW_ZOOM_PX) -> list[list[StationLabelInput]]:
    n, visited, clusters = len(entries), [False] * len(entries), []
    for i in range(n):
        if visited[i]:
            continue
        visited[i] = True
        grp = [entries[i]]
        for j in range(i + 1, n):
            if visited[j]:
                continue
            ej = entries[j]
            lj, sj = set(ej.lines), LOOP_LABEL_SIDE.get(ej.station_id)
            ok = close = False
            ok = True
            for eg in grp:
                sg = LOOP_LABEL_SIDE.get(eg.station_id)
                if (sj and sg and sj != sg) or lj == set(eg.lines):
                    ok = False
                    break
                if math.hypot(ej.cx - eg.cx, ej.cy - eg.cy) <= threshold_px:
                    close = True
            if ok and close:
                visited[j] = True
                grp.append(ej)
        grp.sort(key=lambda e: (ALL_ROUTE_CODES.index(e.lines[0]), e.name))
        clusters.append(grp)
    return clusters


def rotated_45_label_bbox(ax: float, ay: float, tw: float, th: float, tk_anchor: str, pad: float = 2.0) -> BBox:
    wc, hc = tw * _INV_SQRT2, th * _INV_SQRT2
    return (ax - hc - pad, ay - wc - hc - pad, ax + wc + pad, ay + pad) if tk_anchor == "sw" else (ax - wc - pad, ay - pad, ax + hc + pad, ay + wc + hc + pad)


def _pt_box_dist(px: float, py: float, b: BBox) -> float:
    return math.hypot(px - max(b[0], min(b[2], px)), py - max(b[1], min(b[3], py)))


def _build_collision_grids(route_polys, node_boxes: Sequence[BBox], clearance: float, vw: int, vh: int):
    """Index viewport-visible track segments and station nodes into 64px spatial grids."""
    sh = icfg.SPATIAL_GRID_CELL_SHIFT
    margin = cfg.MAX_LEADER_REACH_PX + icfg.LABEL_VIEWPORT_MARGIN_PAD_PX
    mx, my = (vw >> sh) + 1, (vh >> sh) + 1
    tg, ng = {}, {}
    for polys in route_polys.values():
        for poly in polys:
            for i in range(len(poly) - 1):
                p1, p2 = poly[i], poly[i + 1]
                x0, x1 = (p1[0], p2[0]) if p1[0] <= p2[0] else (p2[0], p1[0])
                y0, y1 = (p1[1], p2[1]) if p1[1] <= p2[1] else (p2[1], p1[1])
                if x1 < -margin or x0 > vw + margin or y1 < -margin or y0 > vh + margin:
                    continue
                ent = (p1, p2, x0 - clearance, y0 - clearance, x1 + clearance, y1 + clearance)
                gx0, gx1 = max(0, int(ent[2]) >> sh), min(mx, int(ent[4]) >> sh)
                gy0, gy1 = max(0, int(ent[3]) >> sh), min(my, int(ent[5]) >> sh)
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        tg.setdefault((gx, gy), []).append(ent)
    for nb in node_boxes:
        gx0, gx1 = max(0, int(nb[0]) >> sh), min(mx, int(nb[2]) >> sh)
        gy0, gy1 = max(0, int(nb[1]) >> sh), min(my, int(nb[3]) >> sh)
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                ng.setdefault((gx, gy), []).append(nb)
    return tg, ng


def compute_station_label_layout(
    visible_stations: Sequence[StationLabelInput], route_polys, node_boxes: Sequence[BBox],
    sta_mode: str, zoom: float, line_width: int, viewport_w: int, viewport_h: int, measure_fn: MeasureFontFn,
) -> LabelLayoutResult:
    chosen = select_labeled_stations(visible_stations, sta_mode, zoom)
    if not chosen:
        return LabelLayoutResult([], 0, 0)
    sh = icfg.SPATIAL_GRID_CELL_SHIFT
    clr = max(icfg.TRACK_CLEARANCE_MIN_PX, line_width * icfg.TRACK_CLEARANCE_LW_MULT + icfg.TRACK_CLEARANCE_OFFSET_PX)
    tgrid, ngrid = _build_collision_grids(route_polys, node_boxes, clr, viewport_w, viewport_h)
    axes = _compute_all_station_axes(route_polys)
    pgrid: dict[tuple[int, int], list[BBox]] = {}
    crad = icfg.CLUSTER_RADIUS_LOW_ZOOM_PX if zoom < icfg.CLUSTER_ZOOM_MID else (icfg.CLUSTER_RADIUS_MID_ZOOM_PX if zoom < icfg.CLUSTER_ZOOM_HIGH else icfg.CLUSTER_RADIUS_HIGH_ZOOM_PX)
    clusters = cluster_close_disjoint_stations(chosen, threshold_px=crad)
    clusters.sort(key=lambda g: (
        0 if any(e.station_id in LOOP_LABEL_SIDE for e in g) else (1 if any(e.is_terminal for e in g) else (2 if any(e.is_transfer for e in g) else 3)),
        round(g[0].cx / 12.0), round(g[0].cy / 12.0),
    ))
    placed, hidden, axis_cnt = [], 0, {"ew": 0, "ns": 0}
    pad_gap = max(icfg.LABEL_PAD_GAP_MIN_PX, clr + icfg.LABEL_PAD_GAP_OFFSET_PX)
    ep = icfg.LABEL_VIEWPORT_EDGE_PAD_PX

    def _clean(b: BBox) -> bool:
        # Use explicit for-loops here instead of any() generators to avoid inner-loop frame overhead.
        x0, y0, x1, y1 = b
        if x0 < ep or y0 < ep or x1 > viewport_w - ep or y1 > viewport_h - ep:
            return False
        gx0, gx1, gy0, gy1 = int(x0) >> sh, int(x1) >> sh, int(y0) >> sh, int(y1) >> sh
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                cell = (gx, gy)
                p_list = pgrid.get(cell)
                if p_list:
                    for px0, py0, px1, py1 in p_list:
                        if x0 < px1 and x1 > px0 and y0 < py1 and y1 > py0:
                            return False
                n_list = ngrid.get(cell)
                if n_list:
                    for nx0, ny0, nx1, ny1 in n_list:
                        if x0 < nx1 and x1 > nx0 and y0 < ny1 and y1 > ny0:
                            return False
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                t_list = tgrid.get((gx, gy))
                if not t_list:
                    continue
                for p1, p2, s0, t0, s1, t1 in t_list:
                    if x1 < s0 or x0 > s1 or y1 < t0 or y0 > t1:
                        continue
                    if segment_intersects_rect(p1, p2, b, pad=clr):
                        return False
        return True

    for grp in clusters:
        is_multi = len(grp) >= 2
        has_term, has_xfer = any(e.is_terminal for e in grp), any(e.is_transfer for e in grp)
        fsize = (icfg.LABEL_FONT_SIZE_COMPACT if (sta_mode == "All" and zoom < icfg.LABEL_FONT_ALL_SMALL_ZOOM and not is_multi and not has_term)
                 else (icfg.LABEL_FONT_SIZE_MAJOR if (has_term or has_xfer) else icfg.LABEL_FONT_SIZE_REGULAR))
        need_q = is_multi and len({compact_station_name(e.name, False) for e in grp}) < len(grp)
        rows, mtw, mth = [], 0.0, 0.0
        for e in grp:
            txt = compact_station_name(e.name, need_q)
            bold = e.is_terminal or is_multi
            tw, th = measure_fn(txt, fsize, bold)
            mtw, mth = max(mtw, tw), max(mth, th)
            p_line = e.lines[0]
            rows.append(PlacedLabelRow(txt, p_line, readable_label_color(p_line) if is_multi else cfg.COLOR_TEXT_LABEL, bold, e.station_id))
        lh, sw = mth + 1.5, 10.0 if is_multi else 0.0
        bw, bh = mtw + sw + 6.0, lh * len(grp) + 4.0
        gx0, gy0 = min(e.bbox[0] for e in grp), min(e.bbox[1] for e in grp)
        gx1, gy1 = max(e.bbox[2] for e in grp), max(e.bbox[3] for e in grp)
        gcx, gcy = (gx0 + gx1) * 0.5, (gy0 + gy1) * 0.5
        forced = next((LOOP_LABEL_SIDE[e.station_id] for e in grp if e.station_id in LOOP_LABEL_SIDE), None)
        cands = []

        def _add_h(side: str, dist: float, shift: float = 0.0) -> None:
            if side == "left":
                bb = (gx0 - dist - bw, gcy - bh * 0.5 + shift, gx0 - dist, gcy + bh * 0.5 + shift)
            elif side == "right":
                bb = (gx1 + dist, gcy - bh * 0.5 + shift, gx1 + dist + bw, gcy + bh * 0.5 + shift)
            elif side == "above":
                bb = (gcx - bw * 0.5 + shift, gy0 - dist - bh, gcx + bw * 0.5 + shift, gy0 - dist)
            else:
                bb = (gcx - bw * 0.5 + shift, gy1 + dist, gcx + bw * 0.5 + shift, gy1 + dist + bh)
            d = _pt_box_dist(gcx, gcy, bb)
            if d <= MAX_LEADER_REACH_PX:
                cands.append((bb, bb[0] + 3.0, bb[1] + 2.0, "w", 0.0, d))

        def _add_45(above: bool, dist: float, shift: float = 0.0) -> None:
            ax, ay, anc = gcx + shift, (gy0 - dist if above else gy1 + dist), ("sw" if above else "ne")
            bb = rotated_45_label_bbox(ax, ay, mtw, mth, anc, 2.0)
            d = _pt_box_dist(gcx, gcy, bb)
            if d <= cfg.MAX_LEADER_REACH_PX:
                cands.append((bb, ax, ay, anc, cfg.LABEL_ROTATION_ANGLE_DEG, d))

        if forced is not None:
            shifts = (0.0, 12.0, -12.0, 24.0, -24.0) if forced in ("left", "right") else (0.0, 20.0, -20.0, 36.0, -36.0)
            for dist in (pad_gap, pad_gap + 10.0, pad_gap + 22.0):
                for s in shifts:
                    _add_h(forced, dist, s)
        else:
            axis = axes.get(grp[0].station_id, "ns")
            par = axis_cnt[axis]
            axis_cnt[axis] += 1
            if axis == "ew":
                pref = par % 2 == 0
                if not is_multi:
                    for dist in (pad_gap, pad_gap + 10.0, pad_gap + 22.0):
                        for ab in (pref, not pref):
                            for s in (0.0, 8.0, -8.0):
                                _add_45(ab, dist, s)
                hs = ("above", "below", "right", "left") if pref else ("below", "above", "left", "right")
                for dist in (pad_gap, pad_gap + 12.0, pad_gap + 24.0):
                    for sn in hs:
                        for s in (0.0, 16.0, -16.0):
                            _add_h(sn, dist, s)
            else:
                hs = ("right", "left", "above", "below") if par % 2 == 0 else ("left", "right", "below", "above")
                for dist in (pad_gap, pad_gap + 10.0, pad_gap + 22.0):
                    for sn in hs:
                        for s in (0.0, 12.0, -12.0, 22.0, -22.0):
                            _add_h(sn, dist, s)

        pick = None
        for cand in cands:
            if _clean(cand[0]):
                pick = cand
                break
        if pick is None:
            pred = {"left": lambda a: a[0] < -0.1, "right": lambda a: a[0] > 0.1,
                    "above": lambda a: a[1] < -0.1, "below": lambda a: a[1] > 0.1}.get(forced)
            ang_p = [a for a in _RADIAL_DIRS if pred(a)] if pred else _RADIAL_DIRS
            for rad in (20.0, 30.0, MAX_LEADER_REACH_PX - 2.0):
                for ux, uy in ang_p:
                    bx0, by0 = gcx + ux * (rad + bw * 0.35) - bw * 0.5, gcy + uy * (rad + bh * 0.35) - bh * 0.5
                    bb = (bx0, by0, bx0 + bw, by0 + bh)
                    d = _pt_box_dist(gcx, gcy, bb)
                    if d <= MAX_LEADER_REACH_PX and _clean(bb):
                        pick = (bb, bx0 + 3.0, by0 + 2.0, "w", 0.0, d)
                        break
                if pick is not None:
                    break
        if pick is None:
            hidden += len(grp)
            continue
        bb, ax, ay, anc, ang, disp = pick
        for gx in range(int(bb[0]) >> sh, (int(bb[2]) >> sh) + 1):
            for gy in range(int(bb[1]) >> sh, (int(bb[3]) >> sh) + 1):
                pgrid.setdefault((gx, gy), []).append(bb)
        placed.append(PlacedLabelItem(tuple(rows), bb, ax, ay, anc, ang, fsize, lh, sw, is_multi, gcx, gcy, disp))
    return LabelLayoutResult(placed, len(chosen), hidden)


def choose_callout_box(
    anchor_x: float, anchor_y: float, box_w: float, box_h: float, viewport_w: int, viewport_h: int,
    obstacle_boxes: Sequence[BBox], track_segments: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    track_pad: float = icfg.CALLOUT_DEFAULT_TRACK_PAD_PX, margin: float = icfg.CALLOUT_VIEWPORT_MARGIN_PX,
) -> tuple[BBox, bool]:
    max_x0, max_y0 = max(margin, viewport_w - margin - box_w), max(margin, viewport_h - margin - box_h)
    sh = icfg.SPATIAL_GRID_CELL_SHIFT
    rx0, ry0, rx1, ry1 = margin, margin, max_x0 + box_w, max_y0 + box_h
    mgx0, mgx1, mgy0, mgy1 = math.floor(rx0) >> sh, math.floor(rx1) >> sh, math.floor(ry0) >> sh, math.floor(ry1) >> sh
    ogrid, sgrid, saabbs = {}, {}, []
    for i, (ox0, oy0, ox1, oy1) in enumerate(obstacle_boxes):
        if ox1 <= rx0 or ox0 >= rx1 or oy1 <= ry0 or oy0 >= ry1:
            continue
        for gx in range(max(mgx0, math.floor(ox0) >> sh), min(mgx1, math.floor(ox1) >> sh) + 1):
            for gy in range(max(mgy0, math.floor(oy0) >> sh), min(mgy1, math.floor(oy1) >> sh) + 1):
                ogrid.setdefault((gx, gy), []).append(i)
    for p1, p2 in track_segments:
        x0, x1 = (p1[0], p2[0]) if p1[0] <= p2[0] else (p2[0], p1[0])
        y0, y1 = (p1[1], p2[1]) if p1[1] <= p2[1] else (p2[1], p1[1])
        s0, t0, s1, t1 = x0 - track_pad, y0 - track_pad, x1 + track_pad, y1 + track_pad
        if s1 < rx0 or s0 > rx1 or t1 < ry0 or t0 > ry1:
            continue
        si = len(saabbs)
        saabbs.append((p1, p2, s0, t0, s1, t1))
        for gx in range(max(mgx0, math.floor(s0) >> sh), min(mgx1, math.floor(s1) >> sh) + 1):
            for gy in range(max(mgy0, math.floor(t0) >> sh), min(mgy1, math.floor(t1) >> sh) + 1):
                sgrid.setdefault((gx, gy), []).append(si)

    ost, sst, stamp = [0] * len(obstacle_boxes), [0] * len(saabbs), 0

    def _score(b: BBox) -> tuple[float, bool]:
        # Stamp-deduplicated grid lookup scores overlap area + track hits without allocating sets.
        nonlocal stamp
        stamp += 1
        cur_stamp = stamp
        bx0, by0, bx1, by1 = b
        ov, th = 0.0, 0
        for gx in range(math.floor(bx0) >> sh, (math.floor(bx1) >> sh) + 1):
            for gy in range(math.floor(by0) >> sh, (math.floor(by1) >> sh) + 1):
                cell = (gx, gy)
                o_list = ogrid.get(cell)
                if o_list:
                    for idx in o_list:
                        if ost[idx] == cur_stamp:
                            continue
                        ost[idx] = cur_stamp
                        ob = obstacle_boxes[idx]
                        if bx0 < ob[2] and bx1 > ob[0] and by0 < ob[3] and by1 > ob[1]:
                            ov += (min(bx1, ob[2]) - max(bx0, ob[0])) * (min(by1, ob[3]) - max(by0, ob[1]))
                s_list = sgrid.get(cell)
                if s_list:
                    for idx in s_list:
                        if sst[idx] == cur_stamp:
                            continue
                        sst[idx] = cur_stamp
                        p1, p2, s0, t0, s1, t1 = saabbs[idx]
                        if bx1 < s0 or bx0 > s1 or by1 < t0 or by0 > t1:
                            continue
                        if segment_intersects_rect(p1, p2, b, track_pad):
                            th += 1
        return ov + th * icfg.CALLOUT_TRACK_HIT_PENALTY, (ov == 0.0 and th == 0)

    ix0, iy0 = max(margin, min(max_x0, anchor_x + 18.0)), max(margin, min(max_y0, anchor_y - box_h * 0.5))
    best_box, best_score, seen = (ix0, iy0, ix0 + box_w, iy0 + box_h), float("inf"), set()
    hw, hh = box_w * 0.5, box_h * 0.5
    for gap in icfg.CALLOUT_SEARCH_GAPS_PX:
        for ux, uy in _CALLOUT_DIRS:
            bx0 = anchor_x + gap * ux if ux > 0.25 else (anchor_x + gap * ux - box_w if ux < -0.25 else anchor_x - hw)
            by0 = anchor_y + gap * uy if uy > 0.25 else (anchor_y + gap * uy - box_h if uy < -0.25 else anchor_y - hh)
            bx0, by0 = max(margin, min(max_x0, bx0)), max(margin, min(max_y0, by0))
            ck = (int(round(bx0 * 0.5)), int(round(by0 * 0.5)))
            if ck in seen:
                continue
            seen.add(ck)
            cand = (bx0, by0, bx0 + box_w, by0 + box_h)
            pen, clear = _score(cand)
            if clear:
                return cand, True
            tot = pen + math.hypot(bx0 + hw - anchor_x, by0 + hh - anchor_y) * icfg.CALLOUT_DIST_WEIGHT
            if tot < best_score:
                best_score, best_box = tot, cand

    sx = max(16.0, min(28.0, (max_x0 - margin) / 14.0)) if max_x0 > margin else 24.0
    sy = max(16.0, min(28.0, (max_y0 - margin) / 18.0)) if max_y0 > margin else 24.0
    xs, ys = [], []
    v = margin
    while v < max_x0 - 1.0:
        xs.append(v); v += sx
    xs.append(max_x0)
    v = margin
    while v < max_y0 - 1.0:
        ys.append(v); v += sy
    ys.append(max_y0)
    gcands = []
    for bx0 in xs:
        for by0 in ys:
            ck = (int(round(bx0 * 0.5)), int(round(by0 * 0.5)))
            if ck not in seen:
                seen.add(ck)
                gcands.append((math.hypot(bx0 + hw - anchor_x, by0 + hh - anchor_y), bx0, by0))
    gcands.sort()
    for d, bx0, by0 in gcands:
        cand = (bx0, by0, bx0 + box_w, by0 + box_h)
        pen, clear = _score(cand)
        if clear:
            return cand, True
        tot = pen + d * icfg.CALLOUT_DIST_WEIGHT
        if tot < best_score:
            best_score, best_box = tot, cand
    return best_box, False
