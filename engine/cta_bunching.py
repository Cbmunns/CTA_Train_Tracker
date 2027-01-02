"""Pure, Tk-independent movement tracking, real-GPS bunching detection, and train classification.

All logic here operates strictly on normalized ``TrainPosition`` records and
real-world CTA track topology so it can be unit-tested in milliseconds without
creating a Tkinter window.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from config import cta_config as cfg
from config import cta_internals_config as icfg
from backend.cta_api import TrainPosition, format_age_timer, train_key
from engine.cta_data import (
    CTA_LINES,
    LINE_TRACKS,
    STATION_BY_ID,
    bearing_degrees,
    get_real_edge_miles,
    haversine_miles,
    infer_track_direction_sign,
    is_one_way_loop_edge,
)
from backend.cta_logging import get_logger
from backend.cta_time import ensure_chicago_tz, seconds_between

_log = get_logger("bunching")

SegMatch = Tuple[int, int, float, float]
DirectedEdge = Tuple[str, str, str]
DrawRef = Tuple[str, int, int]


# ---------------------------------------------------------------------------
# Pure Train Classification, Due Check & Sidebar Sorting
# ---------------------------------------------------------------------------
def is_train_due(tr: TrainPosition, now: datetime) -> bool:
    """Return True if train is approaching or projected arrival is <= DUE_THRESHOLD_SECONDS."""
    if tr.is_approaching:
        return True
    return tr.arrival_time is not None and seconds_between(tr.arrival_time, now) <= cfg.DUE_THRESHOLD_SECONDS


def age_color(age_sec: int) -> str:
    """Return Fresh (G), Aging (Y), or Stale (R) color for a last-moved age."""
    if age_sec >= cfg.AGE_STALE_SECONDS:
        return cfg.COLOR_STALE
    if age_sec >= cfg.AGE_AGING_SECONDS:
        return cfg.COLOR_AGING
    return cfg.COLOR_FRESH


def classify_train_tag(tr: TrainPosition, now: datetime, age_sec: int) -> str:
    """Return display tag priority: delayed > stale > aging > fresh."""
    _ = now
    if tr.is_delayed:
        return "delayed"
    if age_sec >= cfg.AGE_STALE_SECONDS:
        return "stale"
    if age_sec >= cfg.AGE_AGING_SECONDS:
        return "aging"
    return "fresh"


def train_sort_key(
    tr: TrainPosition,
    col: str,
    now: datetime,
    last_moved_ts: Optional[datetime],
) -> Tuple[object, ...]:
    """Return deterministic sort tuple for Active Trains table column ``col``."""
    if col == "run":
        try:
            return (0, int(tr.run_number), tr.route_code)
        except ValueError:
            return (1, tr.run_number.lower(), tr.route_code)
    if col == "line":
        return (tr.line_name.lower(), tr.run_number.zfill(4))
    if col == "dir":
        return (tr.direction_label.lower(), tr.line_name.lower(), tr.run_number.zfill(4))
    if col == "nearest":
        return (tr.nearest_station_name.lower(), tr.nearest_station_miles, tr.run_number.zfill(4))
    if col == "next_sta":
        return (tr.next_station_name.lower(), tr.line_name.lower(), tr.run_number.zfill(4))
    if col in {"eta", "next_arr"}:
        if tr.arrival_time is not None:
            eta = seconds_between(tr.arrival_time, now)
        elif tr.is_approaching:
            eta = 0.0
        else:
            eta = float("inf")
        return (eta, tr.next_station_name.lower(), tr.run_number.zfill(4))
    if col == "due":
        due_flag = is_train_due(tr, now)
        eta = seconds_between(tr.arrival_time, now) if tr.arrival_time is not None else float("inf")
        return (0 if due_flag else 1, eta, tr.line_name.lower(), tr.run_number.zfill(4))
    if col == "age":
        _txt, age_sec = format_age_timer(last_moved_ts, now)
        return (age_sec if age_sec >= 0 else 10**9, tr.line_name.lower(), tr.run_number.zfill(4))
    return (tr.route_code, tr.run_number.zfill(4))


# ---------------------------------------------------------------------------
# Client-Side Lat/Lon Movement Tracker
# ---------------------------------------------------------------------------
class MovementTracker:
    """Tracks last-moved timestamps and observed GPS motion bearings per train."""

    _MIN_BEARING_DISPLACEMENT_MILES: float = 0.03

    def __init__(self) -> None:
        self.records: Dict[str, Tuple[float, float, datetime]] = {}
        self._bearing_anchors: Dict[str, Tuple[float, float]] = {}
        self._observed_headings: Dict[str, float] = {}

    def clear(self) -> None:
        self.records.clear()
        self._bearing_anchors.clear()
        self._observed_headings.clear()

    def update(self, trains: Sequence[TrainPosition], obs_ts: datetime) -> None:
        """Update movement timestamps and observed motion bearings from fresh polls."""
        obs_aware = ensure_chicago_tz(obs_ts)
        updated: Dict[str, Tuple[float, float, datetime]] = {}
        updated_anchors: Dict[str, Tuple[float, float]] = {}
        updated_headings: Dict[str, float] = {}
        eps = cfg.MOVEMENT_EPS_DEG
        min_disp = self._MIN_BEARING_DISPLACEMENT_MILES
        for tr in trains:
            key = train_key(tr)
            prev = self.records.get(key)
            if prev is None:
                updated[key] = (tr.lat, tr.lon, obs_aware)
                updated_anchors[key] = (tr.lat, tr.lon)
            else:
                plat, plon, _moved_ts = prev
                if abs(tr.lat - plat) > eps or abs(tr.lon - plon) > eps:
                    updated[key] = (tr.lat, tr.lon, obs_aware)
                else:
                    updated[key] = prev

                anc = self._bearing_anchors.get(key, (plat, plon))
                dist_mi = haversine_miles(anc[0], anc[1], tr.lat, tr.lon)
                if dist_mi >= min_disp:
                    updated_headings[key] = bearing_degrees(anc[0], anc[1], tr.lat, tr.lon)
                    updated_anchors[key] = (tr.lat, tr.lon)
                else:
                    updated_anchors[key] = anc
                    if key in self._observed_headings:
                        updated_headings[key] = self._observed_headings[key]
        self.records = updated
        self._bearing_anchors = updated_anchors
        self._observed_headings = updated_headings

    def last_moved_ts(self, key: str) -> Optional[datetime]:
        entry = self.records.get(key)
        return entry[2] if entry is not None else None

    def observed_heading(self, key: str) -> Optional[float]:
        """Return observed GPS movement bearing (deg) once displacement >= 0.03 mi."""
        return self._observed_headings.get(key)

    def observed_headings(self) -> Dict[str, float]:
        return dict(self._observed_headings)

    def movement_timestamps(self) -> Dict[str, datetime]:
        return {k: v[2] for k, v in self.records.items()}

    def format_last_moved(self, key: str, now: datetime) -> str:
        moved_ts = self.last_moved_ts(key)
        if moved_ts is None:
            return "N/A"
        age_txt, _ = format_age_timer(moved_ts, now)
        return f"{moved_ts.strftime('%H:%M:%S')} ({age_txt})"


# ---------------------------------------------------------------------------
# Real-GPS Bunching Detection & Event Hysteresis Tracker
# ---------------------------------------------------------------------------
def find_bunched_edge_details(
    matches: List[Tuple[str, str, int, int, float, float]],
    directions: Optional[Dict[str, Tuple[str, str]]] = None,
    observed_headings: Optional[Dict[str, float]] = None,
) -> Dict[DirectedEdge, Tuple[DrawRef, Set[str]]]:
    """Return active bunched directed edges mapped to ``(draw_ref, train_keys)``.

    Each input tuple is ``(train_key, route_code, seg_idx, edge_idx, t, aligned_heading)``.
    Optional ``directions`` maps ``train_key -> (tr_dr, next_station_id)`` so
    authoritative CTA operational direction (``trDr``) is used instead of raw
    compass heading alone (preventing opposite-direction trains from falsely
    bunching on curves, stations, or zero-heading reports).

    Bunching occurs ONLY when 2+ trains on the same line heading the **same
    direction** are both at or between the same station nodes. A train is
    considered **at** a station when within ``±AT_STATION_MILES`` (0.02 mi) of
    that station node, counting toward both compatible edges meeting that node.
    When all trains on a departing edge ``(u, v)`` are still confined to the
    shared start node ``u`` and are already bunched on the incoming edge
    ``(prev, u)``, ``(u, v)`` is suppressed to prevent double-counting.
    """
    edge_trains: Dict[DirectedEdge, Set[str]] = {}
    edge_past_start: Dict[DirectedEdge, bool] = {}
    draw_refs: Dict[DirectedEdge, DrawRef] = {}
    incoming_edge: Dict[DirectedEdge, DirectedEdge] = {}
    at_sta = cfg.AT_STATION_MILES

    for t_key, code, seg_idx, edge_idx, t, aligned_hdg in matches:
        segs = LINE_TRACKS.get(code)
        if not segs or seg_idx < 0 or seg_idx >= len(segs):
            continue
        seq = segs[seg_idx]
        n_edges = len(seq) - 1
        if edge_idx < 0 or edge_idx >= n_edges:
            continue

        tr_dr, next_sid = directions.get(t_key, ("", "")) if directions is not None else ("", "")
        obs_hdg = observed_headings.get(t_key) if observed_headings is not None else None
        dir_sign = infer_track_direction_sign(
            code, seg_idx, edge_idx, aligned_hdg,
            tr_dr=tr_dr, next_station_id=next_sid,
            observed_heading_deg=obs_hdg,
        )

        edge_miles = get_real_edge_miles(code, seg_idx, edge_idx)
        dist_start = (t * edge_miles) if edge_miles is not None else float("inf")
        dist_end = ((1.0 - t) * edge_miles) if edge_miles is not None else float("inf")

        edges_here: List[Tuple[int, bool]] = [
            (edge_idx, (dist_start > at_sta) if dir_sign >= 0 else (dist_end > at_sta))
        ]
        if edge_miles is not None:
            if dist_start <= at_sta and edge_idx > 0:
                adj_a, adj_b = seq[edge_idx - 1], seq[edge_idx]
                if dir_sign >= 0 or not is_one_way_loop_edge(code, adj_a, adj_b):
                    edges_here.append((edge_idx - 1, dir_sign >= 0))
            if dist_end <= at_sta and edge_idx + 1 < n_edges:
                adj_a, adj_b = seq[edge_idx + 1], seq[edge_idx + 2]
                if dir_sign >= 0 or not is_one_way_loop_edge(code, adj_a, adj_b):
                    edges_here.append((edge_idx + 1, dir_sign < 0))

        for e_idx, past_start in edges_here:
            a_id, b_id = seq[e_idx], seq[e_idx + 1]
            e_dir = 1 if is_one_way_loop_edge(code, a_id, b_id) else dir_sign
            if e_dir >= 0:
                dir_edge = (code, a_id, b_id)
                if e_idx > 0:
                    incoming_edge.setdefault(dir_edge, (code, seq[e_idx - 1], a_id))
            else:
                dir_edge = (code, b_id, a_id)
                if e_idx + 1 < n_edges and not is_one_way_loop_edge(code, seq[e_idx + 1], seq[e_idx + 2]):
                    incoming_edge.setdefault(dir_edge, (code, seq[e_idx + 2], b_id))
            edge_trains.setdefault(dir_edge, set()).add(t_key)
            if past_start:
                edge_past_start[dir_edge] = True
            draw_refs.setdefault(dir_edge, (code, seg_idx, e_idx))

    candidates = {
        dir_edge: t_keys
        for dir_edge, t_keys in edge_trains.items()
        if len(t_keys) >= 2
    }
    result: Dict[DirectedEdge, Tuple[DrawRef, Set[str]]] = {}
    for dir_edge, t_keys in candidates.items():
        if not edge_past_start.get(dir_edge, False):
            prev_edge = incoming_edge.get(dir_edge)
            if prev_edge is not None and t_keys.issubset(candidates.get(prev_edge, set())):
                continue
        result[dir_edge] = (draw_refs[dir_edge], t_keys)
    return result


def find_bunched_edges(
    matches: List[Tuple[str, int, int, float, float]],
) -> List[DrawRef]:
    """Return ``(route_code, seg_idx, edge_idx)`` edges experiencing bunching.

    Thin wrapper over ``find_bunched_edge_details`` for anonymous 5-tuple inputs
    ``(route_code, seg_idx, edge_idx, t, aligned_heading)``.
    """
    tagged = [
        (f"_anon:{idx}", code, seg_idx, edge_idx, t, hdg)
        for idx, (code, seg_idx, edge_idx, t, hdg) in enumerate(matches)
    ]
    return [draw_ref for draw_ref, _tkeys in find_bunched_edge_details(tagged).values()]


def order_edge_trains_fwd_to_rear(
    dir_edge: DirectedEdge,
    t_keys: Set[str],
    trains_by_key: Dict[str, TrainPosition],
) -> List[str]:
    """Order participating trains strictly from forward (lead) to rear along ``dir_edge``."""
    _code, from_id, to_id = dir_edge
    if from_id not in STATION_BY_ID or to_id not in STATION_BY_ID:
        return sorted(t_keys)
    a = STATION_BY_ID[from_id]
    b = STATION_BY_ID[to_id]
    cos_lat = icfg.CHICAGO_COS_LAT
    dx = (b.lon - a.lon) * cos_lat
    dy = b.lat - a.lat

    def _proj(tk_id: str) -> float:
        tr = trains_by_key.get(tk_id)
        if tr is None:
            return 0.0
        return ((tr.lon - a.lon) * cos_lat) * dx + (tr.lat - a.lat) * dy

    return sorted(t_keys, key=lambda k: (-_proj(k), k))


def format_edge_label(dir_edge: DirectedEdge) -> str:
    code, a_id, b_id = dir_edge
    line_short = CTA_LINES[code].short_name if code in CTA_LINES else code
    a_nm = STATION_BY_ID[a_id].name if a_id in STATION_BY_ID else a_id
    b_nm = STATION_BY_ID[b_id].name if b_id in STATION_BY_ID else b_id
    return f"{line_short}: {a_nm} → {b_nm}"


def format_train_label(t_key: str) -> str:
    code, run_no = t_key.split(":", 1) if ":" in t_key else ("?", t_key)
    line_short = CTA_LINES[code].short_name if code in CTA_LINES else code
    return f"{line_short} #{run_no}"


def format_train_pair_label(pair: Tuple[str, str]) -> str:
    fwd_key, rear_key = pair
    return f"{format_train_label(fwd_key)} (Fwd) ↔ {format_train_label(rear_key)} (Rear)"


class BunchingTracker:
    """Maintains active real-GPS bunching flags and novel event / pair counters."""

    def __init__(self) -> None:
        self.active_edges: Dict[DirectedEdge, DrawRef] = {}
        self.edge_counts: Dict[DirectedEdge, int] = {}
        self.train_pair_counts: Dict[Tuple[str, str], int] = {}
        self.pair_last_edge: Dict[Tuple[str, str], DirectedEdge] = {}

    def reset_counts(self) -> None:
        """Clear cumulative counters while preserving currently active edge flags."""
        self.edge_counts.clear()
        self.train_pair_counts.clear()
        self.pair_last_edge.clear()

    def reset_all(self) -> None:
        """Clear active flags and all counters (used on mode switch)."""
        self.active_edges.clear()
        self.reset_counts()

    def update(
        self,
        trains: Sequence[TrainPosition],
        seg_match_fn: Callable[[TrainPosition], SegMatch],
        observed_headings: Optional[Dict[str, float]] = None,
    ) -> List[DirectedEdge]:
        """Evaluate bunching strictly from real last-location GPS coordinates.

        Returns the list of newly triggered directed edges on this poll.
        """
        real_matches: List[Tuple[str, str, int, int, float, float]] = []
        trains_by_key: Dict[str, TrainPosition] = {}
        train_dirs: Dict[str, Tuple[str, str]] = {}
        for tr in trains:
            t_key = train_key(tr)
            trains_by_key[t_key] = tr
            train_dirs[t_key] = (tr.tr_dr, tr.next_station_id)
            seg_idx, edge_idx, t, _aligned_hdg = seg_match_fn(tr)
            real_matches.append((t_key, tr.route_code, seg_idx, edge_idx, t, tr.heading))

        details = find_bunched_edge_details(
            real_matches, directions=train_dirs, observed_headings=observed_headings
        )
        new_active: Dict[DirectedEdge, DrawRef] = {}
        newly_triggered: List[DirectedEdge] = []
        for dir_edge, (draw_ref, t_keys) in details.items():
            new_active[dir_edge] = draw_ref
            if dir_edge not in self.active_edges:
                newly_triggered.append(dir_edge)
                self.edge_counts[dir_edge] = self.edge_counts.get(dir_edge, 0) + 1
                ordered = order_edge_trains_fwd_to_rear(dir_edge, t_keys, trains_by_key)
                for i in range(len(ordered) - 1):
                    pair = (ordered[i], ordered[i + 1])
                    self.train_pair_counts[pair] = self.train_pair_counts.get(pair, 0) + 1
                    self.pair_last_edge[pair] = dir_edge
                _log.info(
                    "Novel bunching event on %s (trains: %s)",
                    format_edge_label(dir_edge),
                    ", ".join(format_train_label(k) for k in ordered),
                )

        self.active_edges = new_active
        return newly_triggered


# ---------------------------------------------------------------------------
# Pure Station Click Next-Arrivals Predictor (Up to 3 Trains x 2 Directions)
# ---------------------------------------------------------------------------
_STATION_EST_DWELL_SECONDS: float = 25.0
_STATION_EST_CRUISE_FACTOR: float = 0.78


@dataclass(frozen=True)
class StationArrivalEntry:
    """One approaching live train projected to arrive at a clicked station."""

    train: TrainPosition
    direction_bucket: str  # "1" or "5" (CTA Appendix C operational direction)
    eta_seconds: float
    is_exact_eta: bool
    stops_away: int
    distance_miles: float


def _infer_direction_bucket(route_code: str, tr_dr: str, dir_sign: int) -> str:
    if tr_dr in {"1", "5"}:
        return tr_dr
    if route_code in {"org", "pink"}:
        return "1" if dir_sign >= 0 else "5"
    return "5" if dir_sign >= 0 else "1"


def _distance_along_segment_to_station(
    route_code: str,
    seg_idx: int,
    edge_idx: int,
    t: float,
    dir_sign: int,
    target_station_id: str,
    dest_station_id: str = "",
    dest_name: str = "",
) -> Optional[Tuple[float, int]]:
    """Return ``(distance_miles, stops_away)`` from a matched train to ``target_station_id`` ahead."""
    segs = LINE_TRACKS.get(route_code)
    if not segs or seg_idx < 0 or seg_idx >= len(segs):
        return None
    seq = segs[seg_idx]
    n_edges = len(seq) - 1
    if edge_idx < 0 or edge_idx >= n_edges:
        return None

    edge_mi = get_real_edge_miles(route_code, seg_idx, edge_idx) or 0.0
    at_sta = cfg.AT_STATION_MILES

    if dir_sign >= 0:
        if seq[edge_idx] == target_station_id and (t * edge_mi) <= at_sta:
            return (0.0, 0)
        acc = (1.0 - t) * edge_mi
        stops = 1
        for idx in range(edge_idx + 1, len(seq)):
            if seq[idx] == target_station_id:
                return (acc, stops)
            if idx < n_edges:
                acc += get_real_edge_miles(route_code, seg_idx, idx) or 0.0
                stops += 1
        # Green Line southbound branch from seg 0 into Cottage Grove branch (seg 1 at Garfield 40510)
        if (
            route_code == "g"
            and seg_idx == 0
            and len(segs) > 1
            and target_station_id in segs[1]
            and target_station_id != "40510"
            and (dest_station_id == "40720" or "cottage" in dest_name.lower())
        ):
            to_garfield = _distance_along_segment_to_station(
                route_code, 0, edge_idx, t, +1, "40510"
            )
            if to_garfield is not None:
                from_garfield = _distance_along_segment_to_station(
                    route_code, 1, 0, 0.0, +1, target_station_id
                )
                if from_garfield is not None:
                    return (to_garfield[0] + from_garfield[0], to_garfield[1] + from_garfield[1])
        return None

    # dir_sign < 0: moving toward lower station indices
    if seq[edge_idx + 1] == target_station_id and ((1.0 - t) * edge_mi) <= at_sta:
        return (0.0, 0)
    acc = t * edge_mi
    stops = 1
    for idx in range(edge_idx, -1, -1):
        if seq[idx] == target_station_id:
            return (acc, stops)
        if idx > 0:
            acc += get_real_edge_miles(route_code, seg_idx, idx - 1) or 0.0
            stops += 1
    # Green Line northbound merge from Cottage Grove branch (seg 1) onto seg 0 at Garfield (40510)
    if route_code == "g" and seg_idx == 1 and target_station_id in segs[0]:
        to_garfield = _distance_along_segment_to_station(route_code, 1, edge_idx, t, -1, "40510")
        garfield_idx = segs[0].index("40510")
        if to_garfield is not None and garfield_idx > 0:
            from_garfield = _distance_along_segment_to_station(
                route_code, 0, garfield_idx - 1, 1.0, -1, target_station_id
            )
            if from_garfield is not None:
                return (to_garfield[0] + from_garfield[0], to_garfield[1] + from_garfield[1])
    return None


def compute_station_next_trains(
    station_id: str,
    trains: Sequence[TrainPosition],
    seg_match_fn: Callable[[TrainPosition], SegMatch],
    now: datetime,
    visible_route_set: Optional[Set[str]] = None,
    per_direction: int = 3,
    observed_headings: Optional[Dict[str, float]] = None,
) -> Dict[str, List[StationArrivalEntry]]:
    """Return the next ``per_direction`` (default 3) approaching trains per direction (6 total).

    Uses real-time train positions and official CTA ``arrT`` for immediate next-stop
    predictions, estimating travel + stop dwell time for trains further upstream.
    Zero additional API calls are made.
    """
    buckets: Dict[str, List[StationArrivalEntry]] = {"1": [], "5": []}
    sta = STATION_BY_ID.get(station_id)
    if sta is None:
        return buckets
    sta_routes = set(sta.lines)

    for tr in trains:
        if visible_route_set is not None and tr.route_code not in visible_route_set:
            continue
        if tr.route_code not in sta_routes:
            continue
        segs = LINE_TRACKS.get(tr.route_code)
        if not segs or not any(station_id in s for s in segs):
            continue

        seg_idx, edge_idx, t, _aligned_hdg = seg_match_fn(tr)
        obs_hdg = observed_headings.get(train_key(tr)) if observed_headings is not None else None
        dir_sign = infer_track_direction_sign(
            tr.route_code,
            seg_idx,
            edge_idx,
            tr.heading,
            tr_dr=tr.tr_dr,
            next_station_id=tr.next_station_id,
            observed_heading_deg=obs_hdg,
        )
        dist_info = _distance_along_segment_to_station(
            tr.route_code,
            seg_idx,
            edge_idx,
            t,
            dir_sign,
            station_id,
            dest_station_id=tr.dest_station_id,
            dest_name=tr.dest_name,
        )
        if dist_info is None:
            continue
        dist_miles, stops_away = dist_info
        dir_bucket = _infer_direction_bucket(tr.route_code, tr.tr_dr, dir_sign)

        if tr.next_station_id == station_id:
            is_exact = True
            eta_sec = (
                max(0.0, seconds_between(tr.arrival_time, now))
                if tr.arrival_time is not None
                else 0.0
            )
        else:
            is_exact = False
            est_mph = cfg.NORMAL_CRUISE_MPH * (
                icfg.DELAYED_CRUISE_FACTOR if tr.is_delayed else _STATION_EST_CRUISE_FACTOR
            )
            dwell = max(0, stops_away - 1) * _STATION_EST_DWELL_SECONDS
            if tr.arrival_time is not None and tr.next_station_id:
                next_info = _distance_along_segment_to_station(
                    tr.route_code,
                    seg_idx,
                    edge_idx,
                    t,
                    dir_sign,
                    tr.next_station_id,
                    dest_station_id=tr.dest_station_id,
                    dest_name=tr.dest_name,
                )
                if next_info is not None and next_info[0] <= dist_miles + 0.02:
                    base_eta = max(0.0, seconds_between(tr.arrival_time, now))
                    rem_miles = max(0.0, dist_miles - next_info[0])
                    eta_sec = base_eta + (rem_miles / est_mph) * 3600.0 + dwell
                else:
                    eta_sec = (dist_miles / est_mph) * 3600.0 + dwell
            else:
                eta_sec = (dist_miles / est_mph) * 3600.0 + dwell

        buckets[dir_bucket].append(
            StationArrivalEntry(
                train=tr,
                direction_bucket=dir_bucket,
                eta_seconds=eta_sec,
                is_exact_eta=is_exact,
                stops_away=stops_away,
                distance_miles=dist_miles,
            )
        )

    for bucket_key in ("1", "5"):
        buckets[bucket_key].sort(
            key=lambda e: (e.eta_seconds, e.distance_miles, e.train.run_number.zfill(4))
        )
        buckets[bucket_key] = buckets[bucket_key][:per_direction]
    return buckets


def _format_compact_eta(entry: StationArrivalEntry) -> str:
    sec = max(0, int(round(entry.eta_seconds)))
    tr = entry.train
    if entry.is_exact_eta:
        if tr.is_approaching or sec <= cfg.DUE_THRESHOLD_SECONDS:
            base = "Due" if sec <= 0 else f"Due ({sec}s)"
        elif sec < 60:
            base = f"{sec}s"
        else:
            mins, rem = divmod(sec, 60)
            base = f"{mins}m {rem:02d}s"
    else:
        if sec < 60:
            base = f"~{sec}s"
        else:
            mins = max(1, int(round(sec / 60.0)))
            base = f"~{mins}m"
    return f"{base}, Dly" if tr.is_delayed else base


def format_station_arrivals_card(
    station_id: str,
    arrivals: Dict[str, List[StationArrivalEntry]],
    visible_route_set: Optional[Set[str]] = None,
) -> str:
    """Format compact multi-line station popup text (next 3 trains per direction, 6 total)."""
    sta = STATION_BY_ID.get(station_id)
    if sta is None:
        return ""
    routes = [
        r for r in sta.lines
        if visible_route_set is None or r in visible_route_set
    ] or list(sta.lines)
    route_names = " · ".join(CTA_LINES[r].short_name for r in routes if r in CTA_LINES)
    lines_out: List[str] = [f"{sta.name}  ({route_names})"]

    for bucket_key in ("1", "5"):
        entries = arrivals.get(bucket_key, [])
        cardinals: List[str] = []
        for r in routes:
            if r in CTA_LINES:
                lbl = CTA_LINES[r].dir1_label if bucket_key == "1" else CTA_LINES[r].dir5_label
                if lbl not in cardinals:
                    cardinals.append(lbl)
        cardinal_txt = "/".join(cardinals) if cardinals else f"Dir {bucket_key}"
        dests: List[str] = []
        for e in entries:
            if e.train.dest_name and e.train.dest_name not in dests:
                dests.append(e.train.dest_name)
        dest_hint = f" (→ {' / '.join(dests[:2])})" if dests else ""
        lines_out.append(f"▸ {cardinal_txt}{dest_hint}:")
        if not entries:
            lines_out.append("  No approaching trains")
        else:
            for e in entries:
                tr = e.train
                short = CTA_LINES[tr.route_code].short_name if tr.route_code in CTA_LINES else tr.route_code
                lines_out.append(
                    f"  {short} #{tr.run_number} → {tr.dest_name}  ·  {_format_compact_eta(e)}"
                )
    return "\n".join(lines_out)
