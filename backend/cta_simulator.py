"""CTA Train Tracker ttpositions.aspx JSON simulator for Simulation Mode and tests."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import random

from backend.cta_time import chicago_now, ensure_chicago_tz, seconds_between
from config import cta_config as cfg, cta_internals_config as icfg
from engine.cta_data import (
    ALL_ROUTE_CODES, CTAStation, LINE_TRACKS, STATION_BY_ID,
    bearing_degrees, haversine_miles, is_one_way_loop_edge,
)

_DEFAULT_TRAINS_PER_LINE = cfg.SIM_DEFAULT_TRAINS_PER_LINE
_RUN_START_BY_LINE = cfg.SIM_RUN_START_BY_LINE
# CTA Appendix C trDr mapping for forward (+1) vs reverse (-1) travel along LINE_TRACKS.
_FORWARD_TRDR_BY_LINE: dict[str, tuple[str, str]] = {
    "red": ("5", "1"), "blue": ("5", "1"), "brn": ("5", "1"), "g": ("5", "1"),
    "org": ("1", "5"), "p": ("5", "1"), "pink": ("1", "5"), "y": ("5", "1"),
}

# Precomputed (a_sta, b_sta, edge_miles, fwd_bearing, rev_bearing) tuples per segment.
_SIM_EDGES: dict[tuple[str, int], tuple[tuple[CTAStation, CTAStation, float, float, float], ...]] = {
    (code, s_idx): tuple(
        (a, b, max(icfg.SIM_MIN_EDGE_MILES, haversine_miles(a.lat, a.lon, b.lat, b.lon)),
         bearing_degrees(a.lat, a.lon, b.lat, b.lon), bearing_degrees(b.lat, b.lon, a.lat, a.lon))
        for i in range(len(seq) - 1)
        for a, b in ((STATION_BY_ID[seq[i]], STATION_BY_ID[seq[i + 1]]),)
    )
    for code, segs in LINE_TRACKS.items()
    for s_idx, seq in enumerate(segs)
}


@dataclass
class _SimTrain:
    run_number: str
    route_code: str
    segment_index: int
    station_idx: int
    direction: int
    progress: float
    speed_mph: float
    is_delayed: bool
    last_prdt: datetime
    refresh_period_sec: float


class CTATrainSimulator:
    def __init__(
        self,
        seed: int = cfg.SIM_DEFAULT_SEED,
        trains_per_line: dict[str, int] | None = None,
        base_time: datetime | None = None,
    ) -> None:
        self._rng = random.Random(seed)
        self._now = ensure_chicago_tz(base_time) if base_time is not None else chicago_now()
        self._trains: list[_SimTrain] = []
        counts = trains_per_line or _DEFAULT_TRAINS_PER_LINE
        for code in ALL_ROUTE_CODES:
            n = counts.get(code, 2)
            segs = LINE_TRACKS[code]
            for i in range(n):
                seg_idx = 0 if len(segs) == 1 or i < n - 2 else 1
                seq = segs[seg_idx]
                max_edge = max(1, len(seq) - 1)
                idx = int((i * max_edge) / max(1, n)) % max_edge
                direction = 1 if i % 2 == 0 else -1
                if is_one_way_loop_edge(code, seq[idx], seq[idx + 1]):
                    direction = 1
                elif direction == -1 and idx == 0:
                    idx = max_edge - 1
                    if is_one_way_loop_edge(code, seq[idx], seq[idx + 1]):
                        direction = 1
                stale = self._rng.randint(icfg.SIM_INIT_STALE_MIN_SEC, icfg.SIM_INIT_STALE_MAX_SEC)
                self._trains.append(_SimTrain(
                    str(_RUN_START_BY_LINE[code] + i * 2), code, seg_idx, idx, direction,
                    self._rng.uniform(icfg.SIM_INIT_PROGRESS_MIN, icfg.SIM_INIT_PROGRESS_MAX),
                    self._rng.uniform(cfg.SIM_SPEED_MPH_MIN, cfg.SIM_SPEED_MPH_MAX),
                    i == 0 and code == "blue",
                    self._now - timedelta(seconds=stale),
                    self._rng.uniform(icfg.SIM_INIT_REFRESH_MIN_SEC, icfg.SIM_INIT_REFRESH_MAX_SEC),
                ))

    def advance(self, elapsed_seconds: float, now: datetime | None = None) -> None:
        self._now = ensure_chicago_tz(now) if now is not None else self._now + timedelta(seconds=elapsed_seconds)
        dt_hr = max(0.0, elapsed_seconds) / 3600.0
        for tr in self._trains:
            edges = _SIM_EDGES[(tr.route_code, tr.segment_index)]
            n_edges = len(edges)
            if not n_edges:
                continue
            rem_dist = tr.speed_mph * (cfg.SIM_DELAYED_SPEED_FACTOR if tr.is_delayed else 1.0) * dt_hr
            for _ in range(10):
                if rem_dist <= 0.0:
                    break
                seg_mi = edges[tr.station_idx][2]
                if tr.direction == 1:
                    to_end = seg_mi * (1.0 - tr.progress)
                    if rem_dist < to_end:
                        tr.progress += rem_dist / seg_mi
                        break
                    rem_dist -= to_end
                    if tr.station_idx + 1 >= n_edges:
                        # Exit one-way Loop routes onto the outbound two-way trunk at the hub.
                        seq = LINE_TRACKS[tr.route_code][tr.segment_index]
                        hub_idx = seq.index(seq[-1])
                        tr.station_idx = hub_idx - 1 if 0 < hub_idx < len(seq) - 1 else tr.station_idx
                        tr.direction, tr.progress = -1, 1.0
                    else:
                        tr.station_idx, tr.progress = tr.station_idx + 1, 0.0
                else:
                    to_start = seg_mi * tr.progress
                    if rem_dist < to_start:
                        tr.progress -= rem_dist / seg_mi
                        break
                    rem_dist -= to_start
                    if tr.station_idx <= 0:
                        tr.direction, tr.progress = 1, 0.0
                    else:
                        tr.station_idx, tr.progress = tr.station_idx - 1, 1.0
            if seconds_between(self._now, tr.last_prdt) >= tr.refresh_period_sec:
                tr.last_prdt = self._now
                tr.refresh_period_sec = self._rng.uniform(icfg.SIM_NEXT_REFRESH_MIN_SEC, icfg.SIM_NEXT_REFRESH_MAX_SEC)

    def build_ctatt_payload(self, now: datetime | None = None) -> dict[str, object]:
        cur = ensure_chicago_tz(now) if now is not None else self._now
        grouped: dict[str, list[dict[str, object]]] = {c: [] for c in ALL_ROUTE_CODES}
        for tr in self._trains:
            edges = _SIM_EDGES[(tr.route_code, tr.segment_index)]
            a, b, seg_mi, fwd_b, rev_b = edges[tr.station_idx]
            lat = a.lat + (b.lat - a.lat) * tr.progress
            lon = a.lon + (b.lon - a.lon) * tr.progress
            fwd_dr, rev_dr = _FORWARD_TRDR_BY_LINE.get(tr.route_code, ("5", "1"))
            if tr.direction == 1:
                next_s, dest_s, tr_dr, hdg, rem_mi = b, edges[-1][1], fwd_dr, fwd_b, seg_mi * (1.0 - tr.progress)
            else:
                next_s, dest_s, tr_dr, hdg, rem_mi = a, edges[0][0], rev_dr, rev_b, seg_mi * tr.progress
            eff_mph = max(icfg.SIM_MIN_ETA_SPEED_MPH, tr.speed_mph * (icfg.SIM_DELAYED_ETA_SPEED_FACTOR if tr.is_delayed else 1.0))
            eta_sec = max(icfg.SIM_MIN_ETA_SECONDS, int((rem_mi / eff_mph) * 3600.0))
            grouped[tr.route_code].append({
                "rn": tr.run_number, "destSt": dest_s.station_id, "destNm": dest_s.name, "trDr": tr_dr,
                "nextStaId": next_s.station_id, "nextStpId": f"3{next_s.station_id[-4:]}", "nextStaNm": next_s.name,
                "prdt": tr.last_prdt.strftime("%Y-%m-%dT%H:%M:%S"),
                "arrT": (cur + timedelta(seconds=eta_sec)).strftime("%Y-%m-%dT%H:%M:%S"),
                "isApp": "1" if eta_sec <= icfg.SIM_APPROACHING_ETA_SECONDS else "0",
                "isSch": "0", "isDly": "1" if tr.is_delayed else "0", "flags": None,
                "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "heading": f"{int(round(hdg)) % 360}",
            })
        return {"ctatt": {
            "tmst": cur.strftime("%Y-%m-%dT%H:%M:%S"), "errCd": "0", "errNm": None,
            "route": [{"@name": c, "train": grouped[c]} for c in ALL_ROUTE_CODES if grouped[c]],
        }}

    def build_ctatt_json(self, now: datetime | None = None) -> str:
        return json.dumps(self.build_ctatt_payload(now=now))
