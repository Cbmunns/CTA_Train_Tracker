"""Smooth ETA-guided train motion controller with strict station-gate holding.

Physically interpolates active CTA 'L' trains smoothly along ``LINE_TRACKS``
between real-time API polls without jumping or accelerating instantaneously:

- Uses ETA (``arrT`` vs ``prdt``) to estimate inter-station position and pace
  cruising speed between stops.
- Never passes an unverified station: if a train reaches its next station (or
  ETA expires) before a live report confirms it has passed, it decelerates
  linearly to a complete stop at that station and holds until verified.
- Always accelerates and decelerates at a smooth linear rate
  (``MAX_ACCEL_MPH_PER_SEC``), using top speed (up to ``MAX_TOP_SPEED_MPH``) to
  close gaps or gentle cruising (down to ``MIN_CRUISE_MPH``) to pad timing.
- Leaves the CTA API rate limiter completely untouched — polling cadence stays
  strictly capped at <= 30 tx/min.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
from typing import Dict, List, Optional, Sequence, Set, Tuple

from config import cta_config as cfg
from config import cta_internals_config as icfg
from backend.cta_api import TrainPosition, train_key
from engine.cta_geometry import (
    bearing_degrees,
    haversine_miles,
    infer_track_direction_sign,
    match_train_to_real_segment,
)
from engine.cta_network import LINE_TRACKS, STATION_BY_ID
from backend.cta_time import ensure_chicago_tz, seconds_between

# ---------------------------------------------------------------------------
# Derived Unit-Conversion & Compatibility Aliases (sourced from cfg / icfg)
# ---------------------------------------------------------------------------
_MPH_TO_MPS = 1.0 / 3600.0
MAX_ACCEL_MPH_PER_SEC = cfg.MAX_ACCEL_MPH_PER_SEC
MAX_ACCEL_MPS2 = cfg.MAX_ACCEL_MPH_PER_SEC * _MPH_TO_MPS
NORMAL_CRUISE_MPH = cfg.NORMAL_CRUISE_MPH
MAX_TOP_SPEED_MPH = cfg.MAX_TOP_SPEED_MPH
MIN_CRUISE_MPH = cfg.MIN_CRUISE_MPH
FAR_DELTA_THRESHOLD_MILES = cfg.FAR_DELTA_THRESHOLD_MILES
FAR_BEHIND_SPEED_MULTIPLIER = cfg.FAR_BEHIND_SPEED_MULTIPLIER
SMOOTH_WARP_STATIONS_GAP = cfg.SMOOTH_WARP_STATIONS_GAP
LEAD_PASS_BUFFER_MILES = cfg.LEAD_PASS_BUFFER_MILES
MOVE_WINDOW_SECONDS = cfg.MOVE_WINDOW_SECONDS
HARD_RESET_GAP_MILES = cfg.HARD_RESET_GAP_MILES
STATION_STOP_EPS_MILES = icfg.STATION_STOP_EPS_MILES
MAX_DT_SECONDS = icfg.MAX_DT_SECONDS
AT_STATION_MILES = cfg.AT_STATION_MILES
MOVEMENT_EPS_DEG = cfg.MOVEMENT_EPS_DEG

_BRAKE_SAFETY_FACTOR = icfg.BRAKE_SAFETY_FACTOR
_ETA_BUFFER_FACTOR = icfg.ETA_BUFFER_FACTOR
_DELTA_DEADBAND_MILES = icfg.DELTA_DEADBAND_MILES
_CATCHUP_HORIZON_SEC = icfg.CATCHUP_HORIZON_SEC
_TRIM_HORIZON_SEC = icfg.TRIM_HORIZON_SEC


# ---------------------------------------------------------------------------
# Precomputed Arc-Length Track Geometry
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TrackSegmentGeometry:
    """Cumulative real-world distance table for one ``LINE_TRACKS`` segment."""

    route_code: str
    seg_idx: int
    station_ids: Tuple[str, ...]
    station_s: Tuple[float, ...]      # Cumulative miles at each station index
    edge_bearings: Tuple[float, ...]  # Forward bearing (deg) of each edge
    total_miles: float

    def edge_and_t(self, s_miles: float, dir_sign: int) -> Tuple[int, float, float]:
        """Convert arc-length ``s_miles`` to ``(edge_idx, t, heading_deg)``."""
        n_edges = len(self.station_ids) - 1
        if n_edges <= 0:
            return 0, 0.0, 0.0
        clamped = max(0.0, min(self.total_miles, s_miles))

        # Locate edge containing clamped arc length via binary search.
        edge_idx = min(n_edges - 1, max(0, bisect_right(self.station_s, clamped) - 1))

        s0 = self.station_s[edge_idx]
        s1 = self.station_s[edge_idx + 1]
        span = s1 - s0
        t = 0.0 if span <= 1e-9 else max(0.0, min(1.0, (clamped - s0) / span))
        brng = self.edge_bearings[edge_idx]
        heading = brng if dir_sign >= 0 else (brng + 180.0) % 360.0
        return edge_idx, t, heading

    def station_position(self, s_miles: float) -> float:
        """Return continuous station-index coordinate (``edge_idx + t``) along this segment."""
        n_edges = len(self.station_ids) - 1
        if n_edges <= 0:
            return 0.0
        clamped = max(0.0, min(self.total_miles, s_miles))
        edge_idx = min(n_edges - 1, max(0, bisect_right(self.station_s, clamped) - 1))
        s0 = self.station_s[edge_idx]
        s1 = self.station_s[edge_idx + 1]
        span = s1 - s0
        t = 0.0 if span <= 1e-9 else max(0.0, min(1.0, (clamped - s0) / span))
        return edge_idx + t

    def stations_apart(self, s_a: float, s_b: float) -> float:
        """Return station-span distance between two arc-length positions on this segment."""
        return abs(self.station_position(s_a) - self.station_position(s_b))

    def find_forward_station_index(
        self,
        station_id: str,
        ref_edge_idx: int,
        dir_sign: int,
    ) -> Optional[int]:
        """Return the closest index of ``station_id`` at or ahead of ``ref_edge_idx``.

        Handles Loop routes (Brown/Orange/Purple/Pink) where a hub station ID
        appears twice in ``station_ids``.
        """
        if not station_id:
            return None
        matches = [idx for idx, sid in enumerate(self.station_ids) if sid == station_id]
        if not matches:
            return None

        if dir_sign >= 0:
            ahead = [idx for idx in matches if idx >= ref_edge_idx]
            if ahead:
                # Prefer the first strictly ahead of ref_edge_idx when on the edge.
                strict = [idx for idx in ahead if idx > ref_edge_idx]
                return strict[0] if strict else ahead[0]
            return None

        # dir_sign < 0: moving toward lower indices from edge (ref_edge_idx -> ref_edge_idx+1)
        ahead = [idx for idx in matches if idx <= ref_edge_idx + 1]
        if ahead:
            strict = [idx for idx in ahead if idx <= ref_edge_idx]
            return strict[-1] if strict else ahead[-1]
        return None


def _build_track_geometries() -> Dict[Tuple[str, int], TrackSegmentGeometry]:
    geoms: Dict[Tuple[str, int], TrackSegmentGeometry] = {}
    for code, segments in LINE_TRACKS.items():
        for seg_idx, seq in enumerate(segments):
            cum = [0.0]
            bearings: List[float] = []
            for i in range(len(seq) - 1):
                a = STATION_BY_ID[seq[i]]
                b = STATION_BY_ID[seq[i + 1]]
                dist = max(icfg.MIN_TRACK_EDGE_MILES, haversine_miles(a.lat, a.lon, b.lat, b.lon))
                cum.append(cum[-1] + dist)
                bearings.append(bearing_degrees(a.lat, a.lon, b.lat, b.lon))
            geoms[(code, seg_idx)] = TrackSegmentGeometry(
                route_code=code,
                seg_idx=seg_idx,
                station_ids=seq,
                station_s=tuple(cum),
                edge_bearings=tuple(bearings),
                total_miles=cum[-1],
            )
    return geoms


TRACK_GEOMETRIES: Dict[Tuple[str, int], TrackSegmentGeometry] = _build_track_geometries()


# ---------------------------------------------------------------------------
# Pure ETA & Direction Helpers
# ---------------------------------------------------------------------------
def estimate_eta_position(
    verified_s: float,
    gate_s: float,
    prediction_time: Optional[datetime],
    arrival_time: Optional[datetime],
    now: datetime,
    dir_sign: int,
) -> float:
    """Estimate a train's position between ``verified_s`` and ``gate_s`` from ETA.

    Clamped strictly between ``verified_s`` and ``gate_s`` so ETA alone never
    pushes a train past its unverified next station.
    """
    span = (gate_s - verified_s) * dir_sign
    if span <= 0.0:
        return gate_s

    if arrival_time is None:
        return verified_s

    remaining_sec = seconds_between(arrival_time, now)
    if remaining_sec <= 0.0:
        return gate_s

    if prediction_time is not None:
        total_sec = seconds_between(arrival_time, prediction_time)
        if total_sec > 1.0:
            elapsed_sec = seconds_between(now, prediction_time)
            frac = max(0.0, min(1.0, elapsed_sec / total_sec))
            return verified_s + (gate_s - verified_s) * frac

    return verified_s


def _infer_direction_sign(
    geom: TrackSegmentGeometry,
    edge_idx: int,
    aligned_heading: float,
    next_station_id: str,
    tr_dr: str = "",
    observed_heading_deg: Optional[float] = None,
) -> int:
    """Infer travel direction (+1 or -1) along ``geom`` using shared CTA rules."""
    return infer_track_direction_sign(
        route_code=geom.route_code,
        seg_idx=geom.seg_idx,
        edge_idx=edge_idx,
        heading_deg=aligned_heading,
        tr_dr=tr_dr,
        next_station_id=next_station_id,
        observed_heading_deg=observed_heading_deg,
    )


def _resolve_gate_station(
    geom: TrackSegmentGeometry,
    edge_idx: int,
    verified_s: float,
    dir_sign: int,
    next_station_id: str,
    max_station_skip: int = 4,
) -> Tuple[int, float, str]:
    """Return the immediate next station gate ahead of ``verified_s``.

    Rule 1: Trains may NEVER pass a station until their last-moved location is
    strictly past that station's ``±AT_STATION_MILES`` (0.02 mi) zone.
    Consistent regardless of which adjacent edge ``match_train_to_real_segment``
    selected near a station boundary. ``next_station_id`` and ``max_station_skip``
    are accepted for compatibility.
    """
    _ = (next_station_id, max_station_skip)
    last_idx = len(geom.station_ids) - 1
    if dir_sign >= 0:
        # If still within ±0.02 mi of an intermediate start node, train is AT that station.
        if edge_idx > 0 and (verified_s - geom.station_s[edge_idx]) <= AT_STATION_MILES:
            idx = edge_idx
        else:
            idx = min(last_idx, edge_idx + 1)
            if idx < last_idx and (verified_s - geom.station_s[idx]) > AT_STATION_MILES:
                idx += 1
    else:
        end_idx = min(last_idx, edge_idx + 1)
        if end_idx < last_idx and (geom.station_s[end_idx] - verified_s) <= AT_STATION_MILES:
            idx = end_idx
        else:
            idx = max(0, edge_idx)
            if idx > 0 and (geom.station_s[idx] - verified_s) > AT_STATION_MILES:
                idx -= 1
    return idx, geom.station_s[idx], geom.station_ids[idx]


# ---------------------------------------------------------------------------
# State & Controller
# ---------------------------------------------------------------------------
@dataclass
class SmoothTrainState:
    """Persistent physical motion state for one active train."""

    key: str
    route_code: str
    seg_idx: int
    dir_sign: int
    s_miles: float                      # Current smoothed position along segment
    speed_mps: float                    # Current linear speed (>= 0, miles/sec)
    verified_s_miles: float             # Latest real-time GPS position along segment
    gate_idx: int                       # Station index train may NOT pass unverified
    gate_s_miles: float                 # Arc length of gate station
    gate_station_id: str                # Station ID of gate station
    prediction_time: Optional[datetime]
    arrival_time: Optional[datetime]
    is_approaching: bool
    is_delayed: bool
    holding_at_station_id: Optional[str] = None
    phase: str = "Cruising"             # Accelerating | Cruising | Braking | Catching up | Holding | Padding
    target_speed_mph: float = NORMAL_CRUISE_MPH
    last_lat: float = 0.0
    last_lon: float = 0.0
    last_moved_at: Optional[datetime] = None
    move_times: List[datetime] = field(default_factory=list)
    active_pushers: Set[str] = field(default_factory=set)
    push_limit_s_miles: Optional[float] = None


@dataclass(frozen=True)
class SmoothMotionResult:
    """Frame snapshot passed straight to ``project_train_to_screen_lane``."""

    seg_idx: int
    edge_idx: int
    t: float
    heading_deg: float
    speed_mph: float
    phase: str
    holding_station_id: Optional[str]
    holding_station_name: Optional[str]
    offset_from_true_miles: float = 0.0

    @property
    def cached_match(self) -> Tuple[int, int, float, float]:
        return (self.seg_idx, self.edge_idx, self.t, self.heading_deg)


def format_smooth_offset(offset_miles: float) -> str:
    """Format signed distance between smooth position and last true GPS report.

    Positive (``+``) means ahead of last true position along travel direction;
    negative (``-``) means behind last true position (catching up).
    """
    if abs(offset_miles) < 0.0005:
        return "+0.00 mi"
    return f"{offset_miles:+.2f} mi"


_train_key = train_key


class SmoothMotionController:
    """Manages smooth ETA-guided kinematics for all active CTA trains."""

    def __init__(self) -> None:
        self._states: Dict[str, SmoothTrainState] = {}
        self._results: Dict[str, SmoothMotionResult] = {}

    def reset(self) -> None:
        self._states.clear()
        self._results.clear()

    def get_state(self, key: str) -> Optional[SmoothTrainState]:
        return self._states.get(key)

    def get_result(self, key: str) -> Optional[SmoothMotionResult]:
        return self._results.get(key)

    def snapshot_results(self) -> Dict[str, SmoothMotionResult]:
        """Return a shallow snapshot copy of the current frame results."""
        return dict(self._results)

    @staticmethod
    def _warp_state_to_verified(
        state: SmoothTrainState,
        verified_s: float,
        gate_idx: int,
        gate_s: float,
        gate_sid: str,
    ) -> None:
        """Warp a train directly to its last true location and resync its station gate."""
        state.s_miles = verified_s
        state.verified_s_miles = verified_s
        state.gate_idx = gate_idx
        state.gate_s_miles = gate_s
        state.gate_station_id = gate_sid
        state.active_pushers.clear()
        state.push_limit_s_miles = None

        rem_to_gate = (gate_s - verified_s) * state.dir_sign
        if rem_to_gate <= STATION_STOP_EPS_MILES:
            if rem_to_gate >= -STATION_STOP_EPS_MILES:
                state.s_miles = gate_s
            state.speed_mps = 0.0
            state.holding_at_station_id = gate_sid
            state.phase = "Holding"
            state.target_speed_mph = 0.0
        else:
            state.holding_at_station_id = None
            if state.is_delayed or state.is_approaching:
                state.speed_mps = 0.0
                state.phase = "Accelerating"
            else:
                v_brake_cap = math.sqrt(2.0 * (MAX_ACCEL_MPS2 * _BRAKE_SAFETY_FACTOR) * rem_to_gate)
                max_warp_mps = min(NORMAL_CRUISE_MPH * _MPH_TO_MPS, v_brake_cap)
                if state.speed_mps <= 0.0:
                    state.speed_mps = max_warp_mps * icfg.INIT_SPEED_FRACTION
                else:
                    state.speed_mps = min(state.speed_mps, max_warp_mps)
                state.phase = "Cruising" if state.speed_mps > 0.0 else "Accelerating"
            state.target_speed_mph = NORMAL_CRUISE_MPH

    def sync_trains(
        self,
        trains: Sequence[TrainPosition],
        now: datetime,
        initialize_at_eta: bool = False,
        movement_timestamps: Optional[Dict[str, datetime]] = None,
        movement_now: Optional[datetime] = None,
        observed_headings: Optional[Dict[str, float]] = None,
    ) -> None:
        """Ingest a fresh real-time poll (or initialize Smooth Mode).

        Updates each train's verified position, ETA, and station gate WITHOUT
        causing sudden position jumps or velocity discontinuities.
        """
        active_keys = set()
        move_now = ensure_chicago_tz(movement_now if movement_now is not None else now)
        move_cutoff = move_now - timedelta(seconds=MOVE_WINDOW_SECONDS)

        for tr in trains:
            key = _train_key(tr)
            active_keys.add(key)

            seg_idx, edge_idx, edge_t, aligned_hdg = match_train_to_real_segment(
                tr.lat, tr.lon, tr.route_code, tr.heading
            )
            geom = TRACK_GEOMETRIES.get((tr.route_code, seg_idx))
            if geom is None:
                continue

            s0 = geom.station_s[edge_idx]
            s1 = geom.station_s[edge_idx + 1]
            verified_s = s0 + edge_t * (s1 - s0)
            obs_hdg = observed_headings.get(key) if observed_headings is not None else None
            dir_sign = _infer_direction_sign(
                geom, edge_idx, aligned_hdg, tr.next_station_id,
                tr_dr=tr.tr_dr, observed_heading_deg=obs_hdg,
            )
            gate_idx, gate_s, gate_sid = _resolve_gate_station(
                geom, edge_idx, verified_s, dir_sign, tr.next_station_id
            )

            existing = self._states.get(key)
            same_track = (
                existing is not None
                and existing.route_code == tr.route_code
                and existing.seg_idx == seg_idx
                and existing.dir_sign == dir_sign
            )
            can_keep = (
                same_track
                and existing is not None
                and abs(verified_s - existing.s_miles) <= HARD_RESET_GAP_MILES
            )

            if not can_keep or existing is None:
                start_s = verified_s
                if initialize_at_eta and (gate_s - verified_s) * dir_sign > 0.0:
                    start_s = estimate_eta_position(
                        verified_s=verified_s,
                        gate_s=gate_s,
                        prediction_time=tr.prediction_time,
                        arrival_time=tr.arrival_time,
                        now=now,
                        dir_sign=dir_sign,
                    )
                rem_to_gate = (gate_s - start_s) * dir_sign
                holding_sid = gate_sid if rem_to_gate <= STATION_STOP_EPS_MILES else None
                if holding_sid is not None:
                    # Clamp to gate_s when approaching, but never snap backward if
                    # verified_s is already within +0.02 mi past the gate station.
                    if rem_to_gate >= -STATION_STOP_EPS_MILES:
                        start_s = gate_s
                    init_speed_mps = 0.0
                    init_phase = "Holding"
                else:
                    # Start smoothly moving (or stationary if delayed/approaching)
                    init_speed_mps = (
                        0.0
                        if (tr.is_delayed or tr.is_approaching)
                        else min(NORMAL_CRUISE_MPH * _MPH_TO_MPS, math.sqrt(2.0 * MAX_ACCEL_MPS2 * max(0.0, rem_to_gate))) * icfg.INIT_SPEED_FRACTION
                    )
                    init_phase = "Cruising" if init_speed_mps > 0.0 else "Accelerating"

                raw_init_moved = (
                    movement_timestamps.get(key, move_now)
                    if movement_timestamps is not None
                    else move_now
                )
                init_moved_at = ensure_chicago_tz(raw_init_moved)
                init_moves = [init_moved_at] if init_moved_at >= move_cutoff else []
                state = SmoothTrainState(
                    key=key,
                    route_code=tr.route_code,
                    seg_idx=seg_idx,
                    dir_sign=dir_sign,
                    s_miles=start_s,
                    speed_mps=init_speed_mps,
                    verified_s_miles=verified_s,
                    gate_idx=gate_idx,
                    gate_s_miles=gate_s,
                    gate_station_id=gate_sid,
                    prediction_time=tr.prediction_time,
                    arrival_time=tr.arrival_time,
                    is_approaching=tr.is_approaching,
                    is_delayed=tr.is_delayed,
                    holding_at_station_id=holding_sid,
                    phase=init_phase,
                    last_lat=tr.lat,
                    last_lon=tr.lon,
                    last_moved_at=init_moved_at,
                    move_times=init_moves,
                )
                self._states[key] = state
            else:
                # Preserve smoothed position & velocity (zero jumps!) and advance gate
                # only when the train's last-moved location actually confirms progress.
                existing.prediction_time = tr.prediction_time
                existing.arrival_time = tr.arrival_time
                existing.is_approaching = tr.is_approaching
                existing.is_delayed = tr.is_delayed

                # Prune rolling movement history relative to current observation time.
                existing.move_times = [ts for ts in existing.move_times if ts >= move_cutoff]
                moved = (
                    abs(tr.lat - existing.last_lat) > MOVEMENT_EPS_DEG
                    or abs(tr.lon - existing.last_lon) > MOVEMENT_EPS_DEG
                )
                if moved:
                    existing.last_lat = tr.lat
                    existing.last_lon = tr.lon
                    existing.last_moved_at = move_now
                    existing.move_times.append(move_now)
                    existing.active_pushers.clear()
                    existing.push_limit_s_miles = None

                    # Keep verified_s monotonic along travel direction (never jerk backward).
                    if (verified_s - existing.verified_s_miles) * dir_sign > 0.0:
                        existing.verified_s_miles = verified_s

                # Catch: if Smooth position is >= 2 stations away from last true location,
                # warp the train straight to verified_s and resync its gate.
                if geom.stations_apart(verified_s, existing.s_miles) >= SMOOTH_WARP_STATIONS_GAP - 1e-6:
                    self._warp_state_to_verified(existing, verified_s, gate_idx, gate_s, gate_sid)
                elif moved:
                    # Advance gate ONLY when last-moved location is strictly past the
                    # gate station's +/- AT_STATION_MILES (0.02 mi) zone.
                    verified_strictly_past = (verified_s - existing.gate_s_miles) * dir_sign > AT_STATION_MILES
                    gate_advanced = (gate_s - existing.gate_s_miles) * dir_sign > STATION_STOP_EPS_MILES
                    if verified_strictly_past and gate_advanced:
                        existing.gate_idx = gate_idx
                        existing.gate_s_miles = gate_s
                        existing.gate_station_id = gate_sid
                        if existing.holding_at_station_id is not None:
                            existing.holding_at_station_id = None
                            existing.phase = "Accelerating"

            self._store_result(self._states[key], geom)

        # Drop trains no longer reported by the feed.
        for stale_key in [k for k in self._states if k not in active_keys]:
            self._states.pop(stale_key, None)
            self._results.pop(stale_key, None)

    @staticmethod
    def _recent_move_count(state: SmoothTrainState, cutoff: datetime) -> int:
        return sum(1 for ts in state.move_times if ts >= cutoff)

    def _compute_anti_pass_ceilings(
        self,
        now: datetime,
    ) -> Dict[str, Tuple[float, Optional[float]]]:
        """Compute ``(effective_gate_s, chaser_speed_mps)`` for each train.

        Rule 2: If a chasing train behind a held train is updating more often
        AND can actually pass the lead train's current station (its own gate is
        strictly ahead of ``lead.gate_s_miles``), the lead train may move past
        its current station gate by at most ``LEAD_PASS_BUFFER_MILES`` (0.05 mi)
        ahead of the chasing train until the lead train's own location updates.
        """
        by_track: Dict[Tuple[str, int, int], List[SmoothTrainState]] = {}
        for st in self._states.values():
            by_track.setdefault((st.route_code, st.seg_idx, st.dir_sign), []).append(st)

        cutoff = ensure_chicago_tz(now) - timedelta(seconds=MOVE_WINDOW_SECONDS)
        ceilings: Dict[str, Tuple[float, Optional[float]]] = {}
        for (route_code, seg_idx, dir_sign), group in by_track.items():
            if len(group) < 2:
                st0 = group[0]
                st0.active_pushers.clear()
                st0.push_limit_s_miles = None
                ceilings[st0.key] = (st0.gate_s_miles, None)
                continue

            geom = TRACK_GEOMETRIES.get((route_code, seg_idx))
            max_s = geom.total_miles if geom is not None else float("inf")
            # Process rear-to-front along dir_sign so chained pushing (C -> B -> A)
            # resolves deterministically in one pass independent of dict order.
            ordered_group = sorted(group, key=lambda st: (st.s_miles * dir_sign, st.key))
            group_keys = {st.key for st in ordered_group}
            move_counts = {st.key: self._recent_move_count(st, cutoff) for st in ordered_group}

            for lead in ordered_group:
                # Prune any pushers that left the track/feed.
                lead.active_pushers.intersection_update(group_keys)
                eff_gate = lead.gate_s_miles
                pusher_speed: Optional[float] = None
                lead_moves = move_counts[lead.key]
                lead_moved_at = lead.last_moved_at

                for chaser in ordered_group:
                    if chaser.key == lead.key:
                        continue
                    if (
                        lead_moved_at is None
                        or chaser.last_moved_at is None
                        or chaser.last_moved_at <= lead_moved_at
                        or move_counts[chaser.key] <= lead_moves
                    ):
                        continue
                    # Chaser must actually be cleared to pass lead's held station.
                    chaser_cap = (
                        chaser.push_limit_s_miles
                        if chaser.push_limit_s_miles is not None
                        else chaser.gate_s_miles
                    )
                    if (chaser_cap - lead.gate_s_miles) * dir_sign <= STATION_STOP_EPS_MILES:
                        continue
                    # Only trigger for a train closing from behind (or already pushing lead).
                    closing_from_behind = (
                        chaser.key in lead.active_pushers
                        or (chaser.s_miles - lead.s_miles) * dir_sign <= icfg.ANTI_PASS_BEHIND_EPS_MILES
                    )
                    if not closing_from_behind:
                        continue
                    push_s = max(0.0, min(max_s, chaser.s_miles + LEAD_PASS_BUFFER_MILES * dir_sign))
                    if (push_s - lead.gate_s_miles) * dir_sign > STATION_STOP_EPS_MILES:
                        lead.active_pushers.add(chaser.key)
                        if (push_s - eff_gate) * dir_sign > 0.0:
                            eff_gate = push_s
                            pusher_speed = chaser.speed_mps

                lead.push_limit_s_miles = (
                    eff_gate
                    if (eff_gate - lead.gate_s_miles) * dir_sign > STATION_STOP_EPS_MILES
                    else None
                )
                ceilings[lead.key] = (eff_gate, pusher_speed)
        return ceilings

    def _compute_target_cruise_mps(
        self,
        state: SmoothTrainState,
        now: datetime,
        effective_gate_s: Optional[float] = None,
    ) -> Tuple[float, str]:
        """Choose desired cruise speed (mph->mps) to actively drive delta -> 0.

        Hard +/- FAR_DELTA_THRESHOLD_MILES (0.25 mi) guardrails vs current true
        last location:
        - More than +0.25 mi AHEAD of true GPS: come to a complete stop (0.0 mph).
        - More than -0.25 mi BEHIND true GPS: accelerate to 3x cruise speed.

        Within +/- 0.25 mi, uses proportional speed trimming in both directions:
        - Behind true GPS (delta < 0): ramp up toward MAX_TOP_SPEED_MPH to catch up.
        - Ahead of true GPS (delta > 0): smoothly trim speed down to let true GPS
          catch back up toward 0.00 mi delta.
        """
        gate_s = state.gate_s_miles if effective_gate_s is None else effective_gate_s
        remaining = (gate_s - state.s_miles) * state.dir_sign
        if remaining <= STATION_STOP_EPS_MILES:
            return 0.0, "Holding"

        base_mph = NORMAL_CRUISE_MPH * (icfg.DELAYED_CRUISE_FACTOR if state.is_delayed else 1.0)
        min_floor = MIN_CRUISE_MPH * (icfg.DELAYED_MIN_CRUISE_FACTOR if state.is_delayed else 1.0)

        # Signed delta from last true live GPS position along travel direction.
        #   delta < 0 => smooth is BEHIND true (must speed up to close gap)
        #   delta > 0 => smooth is AHEAD of true (must slow down / stop toward 0 delta)
        delta_miles = (state.s_miles - state.verified_s_miles) * state.dir_sign

        # 0. Hard +/- 0.25 mi delta overrides (complete stop ahead; 3x cruise speed behind).
        if delta_miles > cfg.FAR_DELTA_THRESHOLD_MILES:
            return 0.0, "Stopped"
        if delta_miles < -cfg.FAR_DELTA_THRESHOLD_MILES:
            sprint_mph = max(MAX_TOP_SPEED_MPH, base_mph * cfg.FAR_BEHIND_SPEED_MULTIPLIER)
            return sprint_mph * _MPH_TO_MPS, "Catching up"

        desired_mph = base_mph
        reason = "Cruising"

        # 1. ETA pacing baseline (gives nominal speed between stations).
        eta_sec: Optional[float] = None
        if state.arrival_time is not None:
            eta_sec = seconds_between(state.arrival_time, now)
            if eta_sec <= 0.0:
                if delta_miles <= icfg.ETA_EXPIRED_DELTA_FAST_MAX_MILES:
                    # Behind/near true & ETA expired: move briskly up to top speed to hold at gate.
                    desired_mph = MAX_TOP_SPEED_MPH if not state.is_delayed else max(base_mph, icfg.DELAYED_EXPIRED_ETA_MIN_MPH)
                    reason = "Catching up"
                else:
                    # ETA expired while ahead of stale true GPS: cruise gently to the gate
                    # station, brake linearly, and HOLD there until live verification arrives.
                    desired_mph = base_mph
                    reason = "Cruising"
            else:
                effective_time = max(1.0, eta_sec)
                eta_needed_mph = (remaining / effective_time) * 3600.0 * _ETA_BUFFER_FACTOR
                if eta_needed_mph > base_mph + icfg.ETA_SPEED_HYSTERESIS_MPH and delta_miles <= icfg.ETA_CATCHUP_DELTA_MAX_MILES:
                    desired_mph = max(desired_mph, min(MAX_TOP_SPEED_MPH, eta_needed_mph))
                    reason = "Catching up"
                elif eta_needed_mph < base_mph - icfg.ETA_SPEED_HYSTERESIS_MPH:
                    desired_mph = max(min_floor, min(desired_mph, eta_needed_mph))
                    reason = "Padding"

        # 2. Active delta-to-zero proportional speed trim within +/- 0.25 mi.
        if delta_miles < -_DELTA_DEADBAND_MILES:
            # Behind true GPS: close the gap quickly using up to MAX_TOP_SPEED_MPH.
            lag = -delta_miles
            catchup_mph = base_mph + (lag / _CATCHUP_HORIZON_SEC) * 3600.0
            desired_mph = min(MAX_TOP_SPEED_MPH, max(desired_mph, catchup_mph))
            reason = "Catching up"
        elif delta_miles > _DELTA_DEADBAND_MILES and (eta_sec is None or eta_sec > 0.0):
            # Ahead of true GPS while ETA is still active: smoothly pull cruise speed
            # down toward 0 delta before hitting the +0.25 mi complete-stop threshold.
            lead = delta_miles
            pull_mph = (lead / _TRIM_HORIZON_SEC) * 3600.0
            trim_target = desired_mph - pull_mph
            if lead > icfg.TRIM_SOFT_LEAD_MILES:
                soft_floor = min_floor * icfg.TRIM_SOFT_FLOOR_NEAR_FACTOR
                desired_mph = max(soft_floor, min(base_mph - pull_mph, trim_target))
                reason = "Padding"
            elif eta_sec is None or eta_sec > icfg.TRIM_GENTLE_ETA_THRESHOLD_SEC:
                desired_mph = max(min_floor, trim_target)
                if desired_mph < base_mph - 1.5:
                    reason = "Padding"

        hard_floor = (
            min_floor * icfg.TRIM_SOFT_FLOOR_NEAR_FACTOR
            if (delta_miles > icfg.TRIM_SOFT_LEAD_MILES and (eta_sec is None or eta_sec > 0.0))
            else min_floor
        )
        desired_mph = max(hard_floor, min(MAX_TOP_SPEED_MPH, desired_mph))
        return desired_mph * _MPH_TO_MPS, reason

    def advance_by(self, dt_seconds: float, now: datetime) -> Dict[str, SmoothMotionResult]:
        """Advance tracked trains by ``dt_seconds`` in sub-steps ``<= MAX_DT_SECONDS``.

        Keeps Smooth Mode state accurate during both 60 fps Smooth ticks and
        1 Hz Realtime background ticks so Smooth Mode persists across toggles.
        """
        total_dt = max(0.0, min(icfg.MAX_ADVANCE_SECONDS, dt_seconds))
        if total_dt <= 0.0 or not self._states:
            return self.snapshot_results()
        if total_dt <= MAX_DT_SECONDS:
            return self.step_all(total_dt, now)

        n_steps = max(1, int(math.ceil(total_dt / MAX_DT_SECONDS)))
        step_dt = total_dt / n_steps
        now_tz = ensure_chicago_tz(now)
        start_ts = now_tz - timedelta(seconds=total_dt)
        results = self.snapshot_results()
        for i in range(1, n_steps + 1):
            step_now = start_ts + timedelta(seconds=step_dt * i)
            results = self.step_all(step_dt, step_now)
        return results

    def step_all(self, dt_seconds: float, now: datetime) -> Dict[str, SmoothMotionResult]:
        """Advance every tracked train by ``dt_seconds`` with linear kinematics."""
        dt = max(0.0, min(MAX_DT_SECONDS, dt_seconds))
        if dt <= 0.0:
            return self.snapshot_results()

        ceilings = self._compute_anti_pass_ceilings(now)

        for state in self._states.values():
            geom = TRACK_GEOMETRIES.get((state.route_code, state.seg_idx))
            if geom is None:
                continue

            # Catch: if Smooth position is >= 2 stations away from last true location, warp back.
            if geom.stations_apart(state.s_miles, state.verified_s_miles) >= SMOOTH_WARP_STATIONS_GAP - 1e-6:
                v_edge, _vt, _vh = geom.edge_and_t(state.verified_s_miles, state.dir_sign)
                g_idx, g_s, g_sid = _resolve_gate_station(
                    geom, v_edge, state.verified_s_miles, state.dir_sign, ""
                )
                self._warp_state_to_verified(state, state.verified_s_miles, g_idx, g_s, g_sid)
                self._store_result(state, geom)
                continue

            eff_gate_s, pusher_speed_mps = ceilings.get(state.key, (state.gate_s_miles, None))
            remaining = (eff_gate_s - state.s_miles) * state.dir_sign

            # Gate hold: NEVER pass an unverified station (or +0.05 mi anti-pass cap)!
            if remaining <= STATION_STOP_EPS_MILES and state.speed_mps <= MAX_ACCEL_MPS2 * dt:
                # Never snap backward if already pushed beyond gate_s_miles.
                if remaining >= -STATION_STOP_EPS_MILES:
                    state.s_miles = eff_gate_s
                state.speed_mps = 0.0
                state.holding_at_station_id = state.gate_station_id
                state.phase = "Holding"
                state.target_speed_mph = 0.0
                self._store_result(state, geom)
                continue

            state.holding_at_station_id = None
            cruise_mps, cruise_reason = self._compute_target_cruise_mps(state, now, effective_gate_s=eff_gate_s)
            if pusher_speed_mps is not None:
                max_push_mps = max(
                    MAX_TOP_SPEED_MPH,
                    NORMAL_CRUISE_MPH * cfg.FAR_BEHIND_SPEED_MULTIPLIER,
                ) * _MPH_TO_MPS
                cruise_mps = min(max_push_mps, max(cruise_mps, pusher_speed_mps))
            state.target_speed_mph = cruise_mps / _MPH_TO_MPS

            # Kinematic linear braking envelope (_BRAKE_SAFETY_FACTOR guarantees smooth
            # deceleration all the way down to 0 mph right at eff_gate_s without snapping).
            brake_dist = max(0.0, remaining)
            v_brake_cap = math.sqrt(2.0 * (MAX_ACCEL_MPS2 * _BRAKE_SAFETY_FACTOR) * brake_dist)
            v_desired = min(cruise_mps, v_brake_cap)

            # Smooth linear acceleration / deceleration (no sudden speed jumps).
            v0 = state.speed_mps
            if v0 < v_desired:
                v1 = min(v_desired, v0 + MAX_ACCEL_MPS2 * dt)
            elif v0 > v_desired:
                v1 = max(v_desired, v0 - MAX_ACCEL_MPS2 * dt)
            else:
                v1 = v0

            # Trapezoidal integration matches constant linear accel exactly.
            ds = 0.5 * (v0 + v1) * dt
            if ds >= remaining - STATION_STOP_EPS_MILES * 0.5:
                if remaining >= -STATION_STOP_EPS_MILES:
                    state.s_miles = eff_gate_s
                # Clamp velocity step linearly rather than dropping instantaneously.
                state.speed_mps = max(0.0, v0 - MAX_ACCEL_MPS2 * dt)
                if state.speed_mps <= 0.05 * _MPH_TO_MPS:
                    state.speed_mps = 0.0
                    state.holding_at_station_id = state.gate_station_id
                    state.phase = "Holding"
                else:
                    state.phase = "Braking"
            else:
                state.s_miles += ds * state.dir_sign
                state.speed_mps = v1
                if v1 <= 0.0 and cruise_mps <= 0.0:
                    state.speed_mps = 0.0
                    state.phase = cruise_reason
                elif v_brake_cap < cruise_mps - 0.15 * _MPH_TO_MPS and v1 <= v0 + 1e-9:
                    state.phase = "Braking"
                elif v1 > v0 + 0.05 * _MPH_TO_MPS:
                    state.phase = "Accelerating"
                elif v1 < v0 - 0.05 * _MPH_TO_MPS:
                    state.phase = "Braking"
                else:
                    state.phase = cruise_reason

            self._store_result(state, geom)

        return self.snapshot_results()

    def _store_result(self, state: SmoothTrainState, geom: TrackSegmentGeometry) -> None:
        edge_idx, t, heading = geom.edge_and_t(state.s_miles, state.dir_sign)
        hold_sid = state.holding_at_station_id
        hold_name = STATION_BY_ID[hold_sid].name if (hold_sid and hold_sid in STATION_BY_ID) else None
        offset_miles = (state.s_miles - state.verified_s_miles) * state.dir_sign
        self._results[state.key] = SmoothMotionResult(
            seg_idx=state.seg_idx,
            edge_idx=edge_idx,
            t=t,
            heading_deg=heading,
            speed_mph=state.speed_mps / _MPH_TO_MPS,
            phase=state.phase,
            holding_station_id=hold_sid,
            holding_station_name=hold_name,
            offset_from_true_miles=offset_miles,
        )
