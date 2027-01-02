"""Tk-free movement tracking, real-GPS bunching detection, sorting, and station ETA predictor."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Sequence

from backend.cta_api import TrainPosition, format_age_timer, train_key
from backend.cta_logging import get_logger
from backend.cta_time import ensure_chicago_tz, seconds_between
from config import cta_config as cfg, cta_internals_config as icfg
from engine.cta_data import (
    CTA_LINES, LINE_TRACKS, STATION_BY_ID, bearing_degrees, get_real_edge_miles,
    haversine_miles, infer_track_direction_sign, is_one_way_loop_edge,
)

_log = get_logger("bunching")
SegMatch = tuple[int, int, float, float]
DirectedEdge = tuple[str, str, str]
DrawRef = tuple[str, int, int]
_EST_DWELL_SEC, _EST_CRUISE_FACTOR = 25.0, 0.78


# ---------------------------------------------------------------------------
# Train Classification, Due Check & Sidebar Sorting
# ---------------------------------------------------------------------------
def is_train_due(tr: TrainPosition, now: datetime) -> bool:
    return tr.is_approaching or (tr.arrival_time is not None and seconds_between(tr.arrival_time, now) <= cfg.DUE_THRESHOLD_SECONDS)


def age_color(age_sec: int) -> str:
    return cfg.COLOR_STALE if age_sec >= cfg.AGE_STALE_SECONDS else (cfg.COLOR_AGING if age_sec >= cfg.AGE_AGING_SECONDS else cfg.COLOR_FRESH)


def classify_train_tag(tr: TrainPosition, now: datetime, age_sec: int) -> str:
    _ = now
    if tr.is_delayed:
        return "delayed"
    return "stale" if age_sec >= cfg.AGE_STALE_SECONDS else ("aging" if age_sec >= cfg.AGE_AGING_SECONDS else "fresh")


def train_sort_key(tr: TrainPosition, col: str, now: datetime, last_moved_ts: datetime | None) -> tuple[object, ...]:
    rn_pad = tr.run_number.zfill(4)
    if col == "run":
        try:
            return (0, int(tr.run_number), tr.route_code)
        except ValueError:
            return (1, tr.run_number.lower(), tr.route_code)
    if col == "line":
        return (tr.line_name.lower(), rn_pad)
    if col == "dir":
        return (tr.direction_label.lower(), tr.line_name.lower(), rn_pad)
    if col == "nearest":
        return (tr.nearest_station_name.lower(), tr.nearest_station_miles, rn_pad)
    if col == "next_sta":
        return (tr.next_station_name.lower(), tr.line_name.lower(), rn_pad)
    if col in {"eta", "next_arr"}:
        eta = seconds_between(tr.arrival_time, now) if tr.arrival_time is not None else (0.0 if tr.is_approaching else float("inf"))
        return (eta, tr.next_station_name.lower(), rn_pad)
    if col == "due":
        eta = seconds_between(tr.arrival_time, now) if tr.arrival_time is not None else float("inf")
        return (0 if is_train_due(tr, now) else 1, eta, tr.line_name.lower(), rn_pad)
    if col == "age":
        _, age = format_age_timer(last_moved_ts, now)
        return (age if age >= 0 else 10**9, tr.line_name.lower(), rn_pad)
    return (tr.route_code, rn_pad)


class MovementTracker:
    """Tracks client-side last-moved timestamps and observed GPS motion bearings."""
    _MIN_BEARING_DISP_MI = 0.03

    def __init__(self) -> None:
        self.records: dict[str, tuple[float, float, datetime]] = {}
        self._anchors: dict[str, tuple[float, float]] = {}
        self._headings: dict[str, float] = {}

    def clear(self) -> None:
        self.records.clear()
        self._anchors.clear()
        self._headings.clear()

    def update(self, trains: Sequence[TrainPosition], obs_ts: datetime) -> None:
        obs = ensure_chicago_tz(obs_ts)
        recs, ancs, hdgs = {}, {}, {}
        eps = cfg.MOVEMENT_EPS_DEG
        for tr in trains:
            k = train_key(tr)
            prev = self.records.get(k)
            if prev is None:
                recs[k], ancs[k] = (tr.lat, tr.lon, obs), (tr.lat, tr.lon)
                continue
            plat, plon, _ = prev
            recs[k] = (tr.lat, tr.lon, obs) if (abs(tr.lat - plat) > eps or abs(tr.lon - plon) > eps) else prev
            anc = self._anchors.get(k, (plat, plon))
            if haversine_miles(anc[0], anc[1], tr.lat, tr.lon) >= self._MIN_BEARING_DISP_MI:
                hdgs[k], ancs[k] = bearing_degrees(anc[0], anc[1], tr.lat, tr.lon), (tr.lat, tr.lon)
            else:
                ancs[k] = anc
                if k in self._headings:
                    hdgs[k] = self._headings[k]
        self.records, self._anchors, self._headings = recs, ancs, hdgs

    def last_moved_ts(self, key: str) -> datetime | None:
        e = self.records.get(key)
        return e[2] if e is not None else None

    def observed_heading(self, key: str) -> float | None:
        return self._headings.get(key)

    def observed_headings(self) -> dict[str, float]:
        return dict(self._headings)

    def movement_timestamps(self) -> dict[str, datetime]:
        return {k: v[2] for k, v in self.records.items()}

    def format_last_moved(self, key: str, now: datetime) -> str:
        ts = self.last_moved_ts(key)
        return "N/A" if ts is None else f"{ts:%H:%M:%S} ({format_age_timer(ts, now)[0]})"


def find_bunched_edge_details(
    matches: list[tuple[str, str, int, int, float, float]],
    directions: dict[str, tuple[str, str]] | None = None,
) -> dict[DirectedEdge, tuple[DrawRef, set[str]]]:
    """Find directed edges with 2+ same-line, same-direction trains (+/-0.02 mi node tolerance)."""
    edge_trains: dict[DirectedEdge, set[str]] = {}
    past_start: dict[DirectedEdge, bool] = {}
    draw_refs: dict[DirectedEdge, DrawRef] = {}
    incoming: dict[DirectedEdge, DirectedEdge] = {}
    at_sta = cfg.AT_STATION_MILES

    for tk, code, seg_idx, edge_idx, t, hdg in matches:
        segs = LINE_TRACKS.get(code)
        if not segs or not (0 <= seg_idx < len(segs)):
            continue
        seq = segs[seg_idx]
        n_edges = len(seq) - 1
        if not (0 <= edge_idx < n_edges):
            continue
        tr_dr, next_sid = directions.get(tk, ("", "")) if directions is not None else ("", "")
        dsign = infer_track_direction_sign(code, seg_idx, edge_idx, hdg, tr_dr=tr_dr, next_station_id=next_sid)
        e_mi = get_real_edge_miles(code, seg_idx, edge_idx)
        d0 = t * e_mi if e_mi is not None else float("inf")
        d1 = (1.0 - t) * e_mi if e_mi is not None else float("inf")
        here = [(edge_idx, d0 > at_sta if dsign >= 0 else d1 > at_sta)]
        if e_mi is not None:
            if d0 <= at_sta and edge_idx > 0 and (dsign >= 0 or not is_one_way_loop_edge(code, seq[edge_idx - 1], seq[edge_idx])):
                here.append((edge_idx - 1, dsign >= 0))
            if d1 <= at_sta and edge_idx + 1 < n_edges and (dsign >= 0 or not is_one_way_loop_edge(code, seq[edge_idx + 1], seq[edge_idx + 2])):
                here.append((edge_idx + 1, dsign < 0))
        for ei, ps in here:
            a, b = seq[ei], seq[ei + 1]
            if (1 if is_one_way_loop_edge(code, a, b) else dsign) >= 0:
                de = (code, a, b)
                if ei > 0:
                    incoming.setdefault(de, (code, seq[ei - 1], a))
            else:
                de = (code, b, a)
                if ei + 1 < n_edges and not is_one_way_loop_edge(code, seq[ei + 1], seq[ei + 2]):
                    incoming.setdefault(de, (code, seq[ei + 2], b))
            edge_trains.setdefault(de, set()).add(tk)
            if ps:
                past_start[de] = True
            draw_refs.setdefault(de, (code, seg_idx, ei))

    # Suppress departing edge (u, v) when all trains remain at u and are already bunched on incoming (prev, u).
    cands = {de: tks for de, tks in edge_trains.items() if len(tks) >= 2}
    return {
        de: (draw_refs[de], tks) for de, tks in cands.items()
        if past_start.get(de, False) or de not in incoming or not tks.issubset(cands.get(incoming[de], set()))
    }


def find_bunched_edges(matches: list[tuple[str, int, int, float, float]]) -> list[DrawRef]:
    tagged = [(f"_anon:{i}", c, s, e, t, h) for i, (c, s, e, t, h) in enumerate(matches)]
    return [ref for ref, _ in find_bunched_edge_details(tagged).values()]


def order_edge_trains_fwd_to_rear(dir_edge: DirectedEdge, t_keys: set[str], trains_by_key: dict[str, TrainPosition]) -> list[str]:
    _, fid, tid = dir_edge
    if fid not in STATION_BY_ID or tid not in STATION_BY_ID:
        return sorted(t_keys)
    a, b, cl = STATION_BY_ID[fid], STATION_BY_ID[tid], icfg.CHICAGO_COS_LAT
    dx, dy = (b.lon - a.lon) * cl, b.lat - a.lat
    def _proj(k: str) -> float:
        tr = trains_by_key.get(k)
        return 0.0 if tr is None else (tr.lon - a.lon) * cl * dx + (tr.lat - a.lat) * dy
    return sorted(t_keys, key=lambda k: (-_proj(k), k))


def format_edge_label(dir_edge: DirectedEdge) -> str:
    c, a, b = dir_edge
    return f"{CTA_LINES[c].short_name if c in CTA_LINES else c}: {STATION_BY_ID[a].name if a in STATION_BY_ID else a} → {STATION_BY_ID[b].name if b in STATION_BY_ID else b}"


def format_train_label(t_key: str) -> str:
    c, rn = t_key.split(":", 1) if ":" in t_key else ("?", t_key)
    return f"{CTA_LINES[c].short_name if c in CTA_LINES else c} #{rn}"


def format_train_pair_label(pair: tuple[str, str]) -> str:
    return f"{format_train_label(pair[0])} (Fwd) ↔ {format_train_label(pair[1])} (Rear)"


class BunchingTracker:
    """Tracks active real-GPS bunching flags and edge-triggered event/pair counters."""
    def __init__(self) -> None:
        self.active_edges: dict[DirectedEdge, DrawRef] = {}
        self.edge_counts: dict[DirectedEdge, int] = {}
        self.train_pair_counts: dict[tuple[str, str], int] = {}
        self.pair_last_edge: dict[tuple[str, str], DirectedEdge] = {}

    def reset_counts(self) -> None:
        self.edge_counts.clear()
        self.train_pair_counts.clear()
        self.pair_last_edge.clear()

    def reset_all(self) -> None:
        self.active_edges.clear()
        self.reset_counts()

    def update(self, trains: Sequence[TrainPosition], seg_match_fn: Callable[[TrainPosition], SegMatch]) -> list[DirectedEdge]:
        by_key = {train_key(tr): tr for tr in trains}
        dirs = {k: (tr.tr_dr, tr.next_station_id) for k, tr in by_key.items()}
        matches = [(k, tr.route_code, *seg_match_fn(tr)) for k, tr in by_key.items()]
        details = find_bunched_edge_details(matches, directions=dirs)
        new_active, triggered = {}, []
        for de, (ref, tks) in details.items():
            new_active[de] = ref
            if de not in self.active_edges:
                triggered.append(de)
                self.edge_counts[de] = self.edge_counts.get(de, 0) + 1
                ordered = order_edge_trains_fwd_to_rear(de, tks, by_key)
                for i in range(len(ordered) - 1):
                    pair = (ordered[i], ordered[i + 1])
                    self.train_pair_counts[pair] = self.train_pair_counts.get(pair, 0) + 1
                    self.pair_last_edge[pair] = de
                _log.info("Novel bunching on %s (%s)", format_edge_label(de), ", ".join(format_train_label(k) for k in ordered))
        self.active_edges = new_active
        return triggered


@dataclass(frozen=True)
class StationArrivalEntry:
    train: TrainPosition
    direction_bucket: str
    eta_seconds: float
    is_exact_eta: bool
    stops_away: int
    distance_miles: float


def _dir_bucket(route_code: str, tr_dr: str, dir_sign: int) -> str:
    if tr_dr in {"1", "5"}:
        return tr_dr
    return ("1" if dir_sign >= 0 else "5") if route_code in {"org", "pink"} else ("5" if dir_sign >= 0 else "1")


def _dist_to_station(
    code: str, seg_idx: int, edge_idx: int, t: float, dir_sign: int,
    target_id: str, dest_id: str = "", dest_name: str = "",
) -> tuple[float, int] | None:
    segs = LINE_TRACKS.get(code)
    if not segs or not (0 <= seg_idx < len(segs)):
        return None
    seq = segs[seg_idx]
    n_edges = len(seq) - 1
    if not (0 <= edge_idx < n_edges):
        return None
    e_mi, at_sta = get_real_edge_miles(code, seg_idx, edge_idx) or 0.0, cfg.AT_STATION_MILES
    if dir_sign >= 0:
        if seq[edge_idx] == target_id and t * e_mi <= at_sta:
            return (0.0, 0)
        acc, stops = (1.0 - t) * e_mi, 1
        for i in range(edge_idx + 1, len(seq)):
            if seq[i] == target_id:
                return (acc, stops)
            if i < n_edges:
                acc += get_real_edge_miles(code, seg_idx, i) or 0.0
                stops += 1
        if code == "g" and seg_idx == 0 and len(segs) > 1 and target_id in segs[1] and target_id != "40510" and (dest_id == "40720" or "cottage" in dest_name.lower()):
            a = _dist_to_station(code, 0, edge_idx, t, 1, "40510")
            b = _dist_to_station(code, 1, 0, 0.0, 1, target_id) if a is not None else None
            return (a[0] + b[0], a[1] + b[1]) if a and b else None
        return None
    if seq[edge_idx + 1] == target_id and (1.0 - t) * e_mi <= at_sta:
        return (0.0, 0)
    acc, stops = t * e_mi, 1
    for i in range(edge_idx, -1, -1):
        if seq[i] == target_id:
            return (acc, stops)
        if i > 0:
            acc += get_real_edge_miles(code, seg_idx, i - 1) or 0.0
            stops += 1
    if code == "g" and seg_idx == 1 and target_id in segs[0]:
        a = _dist_to_station(code, 1, edge_idx, t, -1, "40510")
        gi = segs[0].index("40510")
        b = _dist_to_station(code, 0, gi - 1, 1.0, -1, target_id) if a is not None and gi > 0 else None
        return (a[0] + b[0], a[1] + b[1]) if a and b else None
    return None


def compute_station_next_trains(
    station_id: str, trains: Sequence[TrainPosition], seg_match_fn: Callable[[TrainPosition], SegMatch],
    now: datetime, visible_route_set: set[str] | None = None, per_direction: int = 3,
) -> dict[str, list[StationArrivalEntry]]:
    """Predict next 3 approaching trains per direction (6 total) with O(1) route pre-filtering."""
    buckets: dict[str, list[StationArrivalEntry]] = {"1": [], "5": []}
    sta = STATION_BY_ID.get(station_id)
    if sta is None:
        return buckets
    sta_routes = set(sta.lines)
    for tr in trains:
        if (visible_route_set is not None and tr.route_code not in visible_route_set) or tr.route_code not in sta_routes:
            continue
        segs = LINE_TRACKS.get(tr.route_code)
        if not segs or not any(station_id in s for s in segs):
            continue
        si, ei, t, hdg = seg_match_fn(tr)
        dsign = infer_track_direction_sign(tr.route_code, si, ei, hdg, tr_dr=tr.tr_dr, next_station_id=tr.next_station_id)
        dinfo = _dist_to_station(tr.route_code, si, ei, t, dsign, station_id, tr.dest_station_id, tr.dest_name)
        if dinfo is None:
            continue
        d_mi, stops = dinfo
        bkey = _dir_bucket(tr.route_code, tr.tr_dr, dsign)
        if tr.next_station_id == station_id:
            is_exact, eta = True, max(0.0, seconds_between(tr.arrival_time, now)) if tr.arrival_time is not None else 0.0
        else:
            is_exact = False
            mph = cfg.NORMAL_CRUISE_MPH * (icfg.DELAYED_CRUISE_FACTOR if tr.is_delayed else _EST_CRUISE_FACTOR)
            dwell = max(0, stops - 1) * _EST_DWELL_SEC
            ninfo = _dist_to_station(tr.route_code, si, ei, t, dsign, tr.next_station_id, tr.dest_station_id, tr.dest_name) if (tr.arrival_time and tr.next_station_id) else None
            if ninfo is not None and ninfo[0] <= d_mi + 0.02 and tr.arrival_time is not None:
                eta = max(0.0, seconds_between(tr.arrival_time, now)) + (max(0.0, d_mi - ninfo[0]) / mph) * 3600.0 + dwell
            else:
                eta = (d_mi / mph) * 3600.0 + dwell
        buckets[bkey].append(StationArrivalEntry(tr, bkey, eta, is_exact, stops, d_mi))
    for k in ("1", "5"):
        buckets[k].sort(key=lambda e: (e.eta_seconds, e.distance_miles, e.train.run_number.zfill(4)))
        buckets[k] = buckets[k][:per_direction]
    return buckets


def _compact_eta(e: StationArrivalEntry) -> str:
    sec, tr = max(0, int(round(e.eta_seconds))), e.train
    if e.is_exact_eta:
        if tr.is_approaching or sec <= cfg.DUE_THRESHOLD_SECONDS:
            b = "Due" if sec <= 0 else f"Due ({sec}s)"
        elif sec < 60:
            b = f"{sec}s"
        else:
            b = f"{sec // 60}m {sec % 60:02d}s"
    else:
        b = f"~{sec}s" if sec < 60 else f"~{max(1, int(round(sec / 60.0)))}m"
    return f"{b}, Dly" if tr.is_delayed else b


def format_station_arrivals_card(station_id: str, arrivals: dict[str, list[StationArrivalEntry]], visible_route_set: set[str] | None = None) -> str:
    sta = STATION_BY_ID.get(station_id)
    if sta is None:
        return ""
    routes = [r for r in sta.lines if visible_route_set is None or r in visible_route_set] or list(sta.lines)
    out = [f"{sta.name}  ({' · '.join(CTA_LINES[r].short_name for r in routes if r in CTA_LINES)})"]
    for bk in ("1", "5"):
        entries = arrivals.get(bk, [])
        cards = list(dict.fromkeys(CTA_LINES[r].dir1_label if bk == "1" else CTA_LINES[r].dir5_label for r in routes if r in CTA_LINES))
        dests = list(dict.fromkeys(e.train.dest_name for e in entries if e.train.dest_name))
        hint = f" (→ {' / '.join(dests[:2])})" if dests else ""
        out.append(f"▸ {'/'.join(cards) if cards else f'Dir {bk}'}{hint}:")
        if not entries:
            out.append("  No approaching trains")
        else:
            out.extend(f"  {CTA_LINES[e.train.route_code].short_name if e.train.route_code in CTA_LINES else e.train.route_code} #{e.train.run_number} → {e.train.dest_name}  ·  {_compact_eta(e)}" for e in entries)
    return "\n".join(out)
