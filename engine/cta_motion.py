"""Smooth ETA-guided train motion controller with strict station gates & anti-pass caps."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
from typing import Sequence

from backend.cta_api import TrainPosition, train_key
from backend.cta_time import ensure_chicago_tz, seconds_between
from config import cta_config as cfg, cta_internals_config as icfg
from engine.cta_geometry import bearing_degrees, haversine_miles, infer_track_direction_sign, match_train_to_real_segment
from engine.cta_network import LINE_TRACKS, STATION_BY_ID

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
_train_key = train_key


@dataclass(frozen=True)
class TrackSegmentGeometry:
    route_code: str
    seg_idx: int
    station_ids: tuple[str, ...]
    station_s: tuple[float, ...]
    edge_bearings: tuple[float, ...]
    total_miles: float

    def _locate_edge_t(self, s_miles: float) -> tuple[int, float]:
        n_edges = len(self.station_ids) - 1
        if n_edges <= 0:
            return 0, 0.0
        cl = max(0.0, min(self.total_miles, s_miles))
        ei = min(n_edges - 1, max(0, bisect_right(self.station_s, cl) - 1))
        span = self.station_s[ei + 1] - self.station_s[ei]
        return ei, 0.0 if span <= 1e-9 else max(0.0, min(1.0, (cl - self.station_s[ei]) / span))

    def edge_and_t(self, s_miles: float, dir_sign: int) -> tuple[int, float, float]:
        if len(self.station_ids) <= 1:
            return 0, 0.0, 0.0
        ei, t = self._locate_edge_t(s_miles)
        br = self.edge_bearings[ei]
        return ei, t, br if dir_sign >= 0 else (br + 180.0) % 360.0

    def station_position(self, s_miles: float) -> float:
        if len(self.station_ids) <= 1:
            return 0.0
        ei, t = self._locate_edge_t(s_miles)
        return ei + t

    def stations_apart(self, s_a: float, s_b: float) -> float:
        return abs(self.station_position(s_a) - self.station_position(s_b))


def _build_track_geometries() -> dict[tuple[str, int], TrackSegmentGeometry]:
    geoms = {}
    for code, segs in LINE_TRACKS.items():
        for si, seq in enumerate(segs):
            cum, brngs = [0.0], []
            for i in range(len(seq) - 1):
                a, b = STATION_BY_ID[seq[i]], STATION_BY_ID[seq[i + 1]]
                cum.append(cum[-1] + max(icfg.MIN_TRACK_EDGE_MILES, haversine_miles(a.lat, a.lon, b.lat, b.lon)))
                brngs.append(bearing_degrees(a.lat, a.lon, b.lat, b.lon))
            geoms[(code, si)] = TrackSegmentGeometry(code, si, seq, tuple(cum), tuple(brngs), cum[-1])
    return geoms


TRACK_GEOMETRIES = _build_track_geometries()


def estimate_eta_position(
    verified_s: float, gate_s: float, prediction_time: datetime | None,
    arrival_time: datetime | None, now: datetime, dir_sign: int,
) -> float:
    if (gate_s - verified_s) * dir_sign <= 0.0 or arrival_time is None:
        return gate_s if (gate_s - verified_s) * dir_sign <= 0.0 else verified_s
    if seconds_between(arrival_time, now) <= 0.0:
        return gate_s
    if prediction_time is not None:
        total = seconds_between(arrival_time, prediction_time)
        if total > 1.0:
            return verified_s + (gate_s - verified_s) * max(0.0, min(1.0, seconds_between(now, prediction_time) / total))
    return verified_s


def _infer_direction_sign(geom: TrackSegmentGeometry, edge_idx: int, aligned_heading: float, next_station_id: str,
                          tr_dr: str = "", observed_heading_deg: float | None = None) -> int:
    return infer_track_direction_sign(geom.route_code, geom.seg_idx, edge_idx, aligned_heading,
                                      tr_dr=tr_dr, next_station_id=next_station_id, observed_heading_deg=observed_heading_deg)


def _resolve_gate_station(geom: TrackSegmentGeometry, edge_idx: int, verified_s: float, dir_sign: int,
                          next_station_id: str, max_station_skip: int = 4) -> tuple[int, float, str]:
    """Rule 1: symmetric +/-0.02 mi station gate; never advance past an unverified station."""
    _ = (next_station_id, max_station_skip)
    last = len(geom.station_ids) - 1
    if dir_sign >= 0:
        if edge_idx > 0 and verified_s - geom.station_s[edge_idx] <= AT_STATION_MILES:
            idx = edge_idx
        else:
            idx = min(last, edge_idx + 1)
            if idx < last and verified_s - geom.station_s[idx] > AT_STATION_MILES:
                idx += 1
    else:
        end_i = min(last, edge_idx + 1)
        if end_i < last and geom.station_s[end_i] - verified_s <= AT_STATION_MILES:
            idx = end_i
        else:
            idx = max(0, edge_idx)
            if idx > 0 and geom.station_s[idx] - verified_s > AT_STATION_MILES:
                idx -= 1
    return idx, geom.station_s[idx], geom.station_ids[idx]


@dataclass
class SmoothTrainState:
    key: str
    route_code: str
    seg_idx: int
    dir_sign: int
    s_miles: float
    speed_mps: float
    verified_s_miles: float
    gate_idx: int
    gate_s_miles: float
    gate_station_id: str
    prediction_time: datetime | None
    arrival_time: datetime | None
    is_approaching: bool
    is_delayed: bool
    holding_at_station_id: str | None = None
    phase: str = "Cruising"
    target_speed_mph: float = NORMAL_CRUISE_MPH
    last_lat: float = 0.0
    last_lon: float = 0.0
    last_moved_at: datetime | None = None
    move_times: list[datetime] = field(default_factory=list)
    active_pushers: set[str] = field(default_factory=set)
    push_limit_s_miles: float | None = None


@dataclass(frozen=True)
class SmoothMotionResult:
    seg_idx: int
    edge_idx: int
    t: float
    heading_deg: float
    speed_mph: float
    phase: str
    holding_station_id: str | None
    holding_station_name: str | None
    offset_from_true_miles: float = 0.0

    @property
    def cached_match(self) -> tuple[int, int, float, float]:
        return (self.seg_idx, self.edge_idx, self.t, self.heading_deg)


def format_smooth_offset(offset_miles: float) -> str:
    return "+0.00 mi" if abs(offset_miles) < 0.0005 else f"{offset_miles:+.2f} mi"


class SmoothMotionController:
    """Persistent client-side ETA-guided kinematics (~60 fps Smooth / 1 Hz Realtime background)."""
    def __init__(self) -> None:
        self._states: dict[str, SmoothTrainState] = {}
        self._results: dict[str, SmoothMotionResult] = {}

    def reset(self) -> None:
        self._states.clear()
        self._results.clear()

    def get_state(self, key: str) -> SmoothTrainState | None:
        return self._states.get(key)

    def get_result(self, key: str) -> SmoothMotionResult | None:
        return self._results.get(key)

    def snapshot_results(self) -> dict[str, SmoothMotionResult]:
        return dict(self._results)

    @staticmethod
    def _warp_to_verified(st: SmoothTrainState, vs: float, g_idx: int, g_s: float, g_sid: str) -> None:
        st.s_miles = st.verified_s_miles = vs
        st.gate_idx, st.gate_s_miles, st.gate_station_id = g_idx, g_s, g_sid
        st.active_pushers.clear()
        st.push_limit_s_miles = None
        rem = (g_s - vs) * st.dir_sign
        if rem <= STATION_STOP_EPS_MILES:
            if rem >= -STATION_STOP_EPS_MILES:
                st.s_miles = g_s
            st.speed_mps, st.holding_at_station_id, st.phase, st.target_speed_mph = 0.0, g_sid, "Holding", 0.0
        else:
            st.holding_at_station_id = None
            if st.is_delayed or st.is_approaching:
                st.speed_mps, st.phase = 0.0, "Accelerating"
            else:
                cap = min(NORMAL_CRUISE_MPH * _MPH_TO_MPS, math.sqrt(2.0 * MAX_ACCEL_MPS2 * icfg.BRAKE_SAFETY_FACTOR * rem))
                st.speed_mps = cap * icfg.INIT_SPEED_FRACTION if st.speed_mps <= 0.0 else min(st.speed_mps, cap)
                st.phase = "Cruising" if st.speed_mps > 0.0 else "Accelerating"
            st.target_speed_mph = NORMAL_CRUISE_MPH

    def sync_trains(
        self, trains: Sequence[TrainPosition], now: datetime, initialize_at_eta: bool = False,
        movement_timestamps: dict[str, datetime] | None = None, movement_now: datetime | None = None,
        observed_headings: dict[str, float] | None = None,
    ) -> None:
        active = set()
        mnow = ensure_chicago_tz(movement_now if movement_now is not None else now)
        cutoff = mnow - timedelta(seconds=MOVE_WINDOW_SECONDS)
        for tr in trains:
            key = _train_key(tr)
            active.add(key)
            si, ei, et, hdg = match_train_to_real_segment(tr.lat, tr.lon, tr.route_code, tr.heading)
            geom = TRACK_GEOMETRIES.get((tr.route_code, si))
            if geom is None:
                continue
            vs = geom.station_s[ei] + et * (geom.station_s[ei + 1] - geom.station_s[ei])
            dsign = _infer_direction_sign(geom, ei, hdg, tr.next_station_id, tr.tr_dr,
                                          observed_headings.get(key) if observed_headings is not None else None)
            gi, gs, gsid = _resolve_gate_station(geom, ei, vs, dsign, tr.next_station_id)
            ex = self._states.get(key)
            keep = (ex is not None and ex.route_code == tr.route_code and ex.seg_idx == si
                    and ex.dir_sign == dsign and abs(vs - ex.s_miles) <= HARD_RESET_GAP_MILES)
            if not keep or ex is None:
                s0 = estimate_eta_position(vs, gs, tr.prediction_time, tr.arrival_time, now, dsign) if (initialize_at_eta and (gs - vs) * dsign > 0.0) else vs
                rem = (gs - s0) * dsign
                if rem <= STATION_STOP_EPS_MILES:
                    if rem >= -STATION_STOP_EPS_MILES:
                        s0 = gs
                    hsid, spd, ph = gsid, 0.0, "Holding"
                else:
                    hsid = None
                    spd = 0.0 if (tr.is_delayed or tr.is_approaching) else min(NORMAL_CRUISE_MPH * _MPH_TO_MPS, math.sqrt(2.0 * MAX_ACCEL_MPS2 * max(0.0, rem))) * icfg.INIT_SPEED_FRACTION
                    ph = "Cruising" if spd > 0.0 else "Accelerating"
                moved_at = ensure_chicago_tz(movement_timestamps.get(key, mnow) if movement_timestamps is not None else mnow)
                self._states[key] = SmoothTrainState(
                    key, tr.route_code, si, dsign, s0, spd, vs, gi, gs, gsid,
                    tr.prediction_time, tr.arrival_time, tr.is_approaching, tr.is_delayed, hsid, ph,
                    last_lat=tr.lat, last_lon=tr.lon, last_moved_at=moved_at,
                    move_times=[moved_at] if moved_at >= cutoff else [],
                )
            else:
                ex.prediction_time, ex.arrival_time = tr.prediction_time, tr.arrival_time
                ex.is_approaching, ex.is_delayed = tr.is_approaching, tr.is_delayed
                ex.move_times = [ts for ts in ex.move_times if ts >= cutoff]
                moved = abs(tr.lat - ex.last_lat) > MOVEMENT_EPS_DEG or abs(tr.lon - ex.last_lon) > MOVEMENT_EPS_DEG
                if moved:
                    ex.last_lat, ex.last_lon, ex.last_moved_at = tr.lat, tr.lon, mnow
                    ex.move_times.append(mnow)
                    ex.active_pushers.clear()
                    ex.push_limit_s_miles = None
                    if (vs - ex.verified_s_miles) * dsign > 0.0:
                        ex.verified_s_miles = vs
                if geom.stations_apart(vs, ex.s_miles) >= SMOOTH_WARP_STATIONS_GAP - 1e-6:
                    self._warp_to_verified(ex, vs, gi, gs, gsid)
                elif moved and (vs - ex.gate_s_miles) * dsign > AT_STATION_MILES and (gs - ex.gate_s_miles) * dsign > STATION_STOP_EPS_MILES:
                    ex.gate_idx, ex.gate_s_miles, ex.gate_station_id = gi, gs, gsid
                    if ex.holding_at_station_id is not None:
                        ex.holding_at_station_id, ex.phase = None, "Accelerating"
            self._store_result(self._states[key], geom)
        for stale in [k for k in self._states if k not in active]:
            self._states.pop(stale, None)
            self._results.pop(stale, None)

    def _compute_anti_pass_ceilings(self, now: datetime) -> dict[str, tuple[float, float | None]]:
        """Rule 2: faster-updating rear chaser allows lead +0.05 mi buffer (evaluated rear->front)."""
        by_track: dict[tuple[str, int, int], list[SmoothTrainState]] = {}
        for st in self._states.values():
            by_track.setdefault((st.route_code, st.seg_idx, st.dir_sign), []).append(st)
        cutoff = ensure_chicago_tz(now) - timedelta(seconds=MOVE_WINDOW_SECONDS)
        out: dict[str, tuple[float, float | None]] = {}
        for (rc, si, dsign), grp in by_track.items():
            if len(grp) < 2:
                s0 = grp[0]
                s0.active_pushers.clear()
                s0.push_limit_s_miles = None
                out[s0.key] = (s0.gate_s_miles, None)
                continue
            geom = TRACK_GEOMETRIES.get((rc, si))
            max_s = geom.total_miles if geom is not None else float("inf")
            ordered = sorted(grp, key=lambda s: (s.s_miles * dsign, s.key))
            gkeys = {s.key for s in ordered}
            mcnt = {s.key: sum(1 for ts in s.move_times if ts >= cutoff) for s in ordered}
            for lead in ordered:
                lead.active_pushers.intersection_update(gkeys)
                eff, pspd = lead.gate_s_miles, None
                for ch in ordered:
                    if (ch.key == lead.key or lead.last_moved_at is None or ch.last_moved_at is None
                            or ch.last_moved_at <= lead.last_moved_at or mcnt[ch.key] <= mcnt[lead.key]):
                        continue
                    ccap = ch.push_limit_s_miles if ch.push_limit_s_miles is not None else ch.gate_s_miles
                    if (ccap - lead.gate_s_miles) * dsign <= STATION_STOP_EPS_MILES:
                        continue
                    if ch.key not in lead.active_pushers and (ch.s_miles - lead.s_miles) * dsign > icfg.ANTI_PASS_BEHIND_EPS_MILES:
                        continue
                    push_s = max(0.0, min(max_s, ch.s_miles + LEAD_PASS_BUFFER_MILES * dsign))
                    if (push_s - lead.gate_s_miles) * dsign > STATION_STOP_EPS_MILES:
                        lead.active_pushers.add(ch.key)
                        if (push_s - eff) * dsign > 0.0:
                            eff, pspd = push_s, ch.speed_mps
                lead.push_limit_s_miles = eff if (eff - lead.gate_s_miles) * dsign > STATION_STOP_EPS_MILES else None
                out[lead.key] = (eff, pspd)
        return out

    def _target_cruise_mps(self, st: SmoothTrainState, now: datetime, eff_gate_s: float) -> tuple[float, str]:
        """Hard guardrails (>+0.25 mi -> 0 mph stop; <-0.25 mi -> 3x speed) + delta-to-zero trim."""
        rem = (eff_gate_s - st.s_miles) * st.dir_sign
        if rem <= STATION_STOP_EPS_MILES:
            return 0.0, "Holding"
        base = NORMAL_CRUISE_MPH * (icfg.DELAYED_CRUISE_FACTOR if st.is_delayed else 1.0)
        mfloor = MIN_CRUISE_MPH * (icfg.DELAYED_MIN_CRUISE_FACTOR if st.is_delayed else 1.0)
        delta = (st.s_miles - st.verified_s_miles) * st.dir_sign
        if delta > cfg.FAR_DELTA_THRESHOLD_MILES:
            return 0.0, "Stopped"
        if delta < -cfg.FAR_DELTA_THRESHOLD_MILES:
            return max(MAX_TOP_SPEED_MPH, base * cfg.FAR_BEHIND_SPEED_MULTIPLIER) * _MPH_TO_MPS, "Catching up"
        mph, reason, eta = base, "Cruising", None
        if st.arrival_time is not None:
            eta = seconds_between(st.arrival_time, now)
            if eta <= 0.0:
                if delta <= icfg.ETA_EXPIRED_DELTA_FAST_MAX_MILES:
                    mph = MAX_TOP_SPEED_MPH if not st.is_delayed else max(base, icfg.DELAYED_EXPIRED_ETA_MIN_MPH)
                    reason = "Catching up"
            else:
                needed = (rem / max(1.0, eta)) * 3600.0 * icfg.ETA_BUFFER_FACTOR
                if needed > base + icfg.ETA_SPEED_HYSTERESIS_MPH and delta <= icfg.ETA_CATCHUP_DELTA_MAX_MILES:
                    mph, reason = max(mph, min(MAX_TOP_SPEED_MPH, needed)), "Catching up"
                elif needed < base - icfg.ETA_SPEED_HYSTERESIS_MPH:
                    mph, reason = max(mfloor, min(mph, needed)), "Padding"
        if delta < -icfg.DELTA_DEADBAND_MILES:
            mph, reason = min(MAX_TOP_SPEED_MPH, max(mph, base + (-delta / icfg.CATCHUP_HORIZON_SEC) * 3600.0)), "Catching up"
        elif delta > icfg.DELTA_DEADBAND_MILES and (eta is None or eta > 0.0):
            pull = (delta / icfg.TRIM_HORIZON_SEC) * 3600.0
            if delta > icfg.TRIM_SOFT_LEAD_MILES:
                mph, reason = max(mfloor * icfg.TRIM_SOFT_FLOOR_NEAR_FACTOR, min(base - pull, mph - pull)), "Padding"
            elif eta is None or eta > icfg.TRIM_GENTLE_ETA_THRESHOLD_SEC:
                mph = max(mfloor, mph - pull)
                if mph < base - 1.5:
                    reason = "Padding"
        hard_floor = mfloor * icfg.TRIM_SOFT_FLOOR_NEAR_FACTOR if (delta > icfg.TRIM_SOFT_LEAD_MILES and (eta is None or eta > 0.0)) else mfloor
        return max(hard_floor, min(MAX_TOP_SPEED_MPH, mph)) * _MPH_TO_MPS, reason

    def advance_by(self, dt_seconds: float, now: datetime) -> dict[str, SmoothMotionResult]:
        total = max(0.0, min(icfg.MAX_ADVANCE_SECONDS, dt_seconds))
        if total <= 0.0 or not self._states:
            return self.snapshot_results()
        if total <= MAX_DT_SECONDS:
            return self.step_all(total, now)
        steps = max(1, int(math.ceil(total / MAX_DT_SECONDS)))
        sdt, start = total / steps, ensure_chicago_tz(now) - timedelta(seconds=total)
        res = self.snapshot_results()
        for i in range(1, steps + 1):
            res = self.step_all(sdt, start + timedelta(seconds=sdt * i))
        return res

    def step_all(self, dt_seconds: float, now: datetime) -> dict[str, SmoothMotionResult]:
        """Advance all trains linearly (<= 5.6 mph/s accel/brake) and return isolated snapshot."""
        dt = max(0.0, min(MAX_DT_SECONDS, dt_seconds))
        if dt <= 0.0:
            return self.snapshot_results()
        ceilings = self._compute_anti_pass_ceilings(now)
        max_push_mps = max(MAX_TOP_SPEED_MPH, NORMAL_CRUISE_MPH * cfg.FAR_BEHIND_SPEED_MULTIPLIER) * _MPH_TO_MPS
        for st in self._states.values():
            geom = TRACK_GEOMETRIES.get((st.route_code, st.seg_idx))
            if geom is None:
                continue
            if geom.stations_apart(st.s_miles, st.verified_s_miles) >= SMOOTH_WARP_STATIONS_GAP - 1e-6:
                ve, _, _ = geom.edge_and_t(st.verified_s_miles, st.dir_sign)
                self._warp_to_verified(st, st.verified_s_miles, *_resolve_gate_station(geom, ve, st.verified_s_miles, st.dir_sign, ""))
                self._store_result(st, geom)
                continue
            eff_gate, pspd = ceilings.get(st.key, (st.gate_s_miles, None))
            rem = (eff_gate - st.s_miles) * st.dir_sign
            if rem <= STATION_STOP_EPS_MILES and st.speed_mps <= MAX_ACCEL_MPS2 * dt:
                if rem >= -STATION_STOP_EPS_MILES:
                    st.s_miles = eff_gate
                st.speed_mps, st.holding_at_station_id, st.phase, st.target_speed_mph = 0.0, st.gate_station_id, "Holding", 0.0
                self._store_result(st, geom)
                continue
            st.holding_at_station_id = None
            cruise, reason = self._target_cruise_mps(st, now, eff_gate)
            if pspd is not None:
                cruise = min(max_push_mps, max(cruise, pspd))
            st.target_speed_mph = cruise / _MPH_TO_MPS
            v_brake = math.sqrt(2.0 * MAX_ACCEL_MPS2 * icfg.BRAKE_SAFETY_FACTOR * max(0.0, rem))
            v_des = min(cruise, v_brake)
            v0 = st.speed_mps
            v1 = min(v_des, v0 + MAX_ACCEL_MPS2 * dt) if v0 < v_des else (max(v_des, v0 - MAX_ACCEL_MPS2 * dt) if v0 > v_des else v0)
            ds = 0.5 * (v0 + v1) * dt
            if ds >= rem - STATION_STOP_EPS_MILES * 0.5:
                if rem >= -STATION_STOP_EPS_MILES:
                    st.s_miles = eff_gate
                st.speed_mps = max(0.0, v0 - MAX_ACCEL_MPS2 * dt)
                if st.speed_mps <= 0.05 * _MPH_TO_MPS:
                    st.speed_mps, st.holding_at_station_id, st.phase = 0.0, st.gate_station_id, "Holding"
                else:
                    st.phase = "Braking"
            else:
                st.s_miles += ds * st.dir_sign
                st.speed_mps = v1
                if v1 <= 0.0 and cruise <= 0.0:
                    st.speed_mps, st.phase = 0.0, reason
                elif v_brake < cruise - 0.15 * _MPH_TO_MPS and v1 <= v0 + 1e-9:
                    st.phase = "Braking"
                elif v1 > v0 + 0.05 * _MPH_TO_MPS:
                    st.phase = "Accelerating"
                elif v1 < v0 - 0.05 * _MPH_TO_MPS:
                    st.phase = "Braking"
                else:
                    st.phase = reason
            self._store_result(st, geom)
        return self.snapshot_results()

    def _store_result(self, st: SmoothTrainState, geom: TrackSegmentGeometry) -> None:
        ei, t, hdg = geom.edge_and_t(st.s_miles, st.dir_sign)
        hsid = st.holding_at_station_id
        self._results[st.key] = SmoothMotionResult(
            st.seg_idx, ei, t, hdg, st.speed_mps / _MPH_TO_MPS, st.phase,
            hsid, STATION_BY_ID[hsid].name if hsid in STATION_BY_ID else None,
            (st.s_miles - st.verified_s_miles) * st.dir_sign,
        )
