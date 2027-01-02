"""Realistic CTA Train Tracker API payload simulator.

Produces JSON payloads matching the official CTA ``ttpositions.aspx`` schema
so both GUI Demo/Simulation Mode and ``test_cta_app.py`` exercise the EXACT
same parser, geometry helpers, direction formatters, and UI rendering code
used in production.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import random
from typing import Dict, List, Optional, Tuple

from config import cta_config as cfg
from config import cta_internals_config as icfg
from engine.cta_data import (
    ALL_ROUTE_CODES,
    CTAStation,
    LINE_TRACKS,
    STATION_BY_ID,
    bearing_degrees,
    haversine_miles,
    is_one_way_loop_edge,
)
from backend.cta_time import chicago_now, ensure_chicago_tz, seconds_between

_DEFAULT_TRAINS_PER_LINE = cfg.SIM_DEFAULT_TRAINS_PER_LINE
_RUN_START_BY_LINE = cfg.SIM_RUN_START_BY_LINE

# Official CTA Appendix C trDr when moving forward (+1) vs reverse (-1) along LINE_TRACKS.
_FORWARD_TRDR_BY_LINE: Dict[str, Tuple[str, str]] = {
    "red": ("5", "1"),
    "blue": ("5", "1"),
    "brn": ("5", "1"),
    "g": ("5", "1"),
    "org": ("1", "5"),
    "p": ("5", "1"),
    "pink": ("1", "5"),
    "y": ("5", "1"),
}

# Precomputed (a_sta, b_sta, seg_miles, fwd_bearing, rev_bearing) per LINE_TRACKS segment.
_SIM_EDGES: Dict[Tuple[str, int], Tuple[Tuple[CTAStation, CTAStation, float, float, float], ...]] = {
    (code, seg_idx): tuple(
        (
            STATION_BY_ID[seq[i]],
            STATION_BY_ID[seq[i + 1]],
            max(
                icfg.SIM_MIN_EDGE_MILES,
                haversine_miles(
                    STATION_BY_ID[seq[i]].lat,
                    STATION_BY_ID[seq[i]].lon,
                    STATION_BY_ID[seq[i + 1]].lat,
                    STATION_BY_ID[seq[i + 1]].lon,
                ),
            ),
            bearing_degrees(
                STATION_BY_ID[seq[i]].lat,
                STATION_BY_ID[seq[i]].lon,
                STATION_BY_ID[seq[i + 1]].lat,
                STATION_BY_ID[seq[i + 1]].lon,
            ),
            bearing_degrees(
                STATION_BY_ID[seq[i + 1]].lat,
                STATION_BY_ID[seq[i + 1]].lon,
                STATION_BY_ID[seq[i]].lat,
                STATION_BY_ID[seq[i]].lon,
            ),
        )
        for i in range(len(seq) - 1)
    )
    for code, segments in LINE_TRACKS.items()
    for seg_idx, seq in enumerate(segments)
}


@dataclass
class _SimTrain:
    run_number: str
    route_code: str
    segment_index: int
    station_idx: int  # Current segment start index
    direction: int  # +1 forward, -1 backward along station list
    progress: float  # 0.0 .. 1.0 along current segment
    speed_mph: float
    is_delayed: bool
    last_prdt: datetime
    refresh_period_sec: float


class CTATrainSimulator:
    """Simulates active CTA 'L' trains moving smoothly across all 8 lines."""

    def __init__(
        self,
        seed: int = cfg.SIM_DEFAULT_SEED,
        trains_per_line: Optional[Dict[str, int]] = None,
        base_time: Optional[datetime] = None,
    ) -> None:
        self._rng = random.Random(seed)
        self._now = ensure_chicago_tz(base_time) if base_time is not None else chicago_now()
        self._trains: List[_SimTrain] = []

        counts = trains_per_line or _DEFAULT_TRAINS_PER_LINE

        for code in ALL_ROUTE_CODES:
            n_trains = counts.get(code, 2)
            segments = LINE_TRACKS[code]
            for i in range(n_trains):
                seg_idx = 0 if len(segments) == 1 else (0 if i < n_trains - 2 else 1)
                seq = segments[seg_idx]
                max_edge = max(1, len(seq) - 1)
                station_idx = int((i * max_edge) / max(1, n_trains)) % max_edge
                direction = 1 if (i % 2 == 0) else -1
                if is_one_way_loop_edge(code, seq[station_idx], seq[station_idx + 1]):
                    direction = 1
                elif direction == -1 and station_idx == 0:
                    station_idx = max_edge - 1
                    if is_one_way_loop_edge(code, seq[station_idx], seq[station_idx + 1]):
                        direction = 1

                stale_offset = self._rng.randint(icfg.SIM_INIT_STALE_MIN_SEC, icfg.SIM_INIT_STALE_MAX_SEC)
                rn = str(_RUN_START_BY_LINE[code] + i * 2)
                self._trains.append(
                    _SimTrain(
                        run_number=rn,
                        route_code=code,
                        segment_index=seg_idx,
                        station_idx=station_idx,
                        direction=direction,
                        progress=self._rng.uniform(icfg.SIM_INIT_PROGRESS_MIN, icfg.SIM_INIT_PROGRESS_MAX),
                        speed_mph=self._rng.uniform(cfg.SIM_SPEED_MPH_MIN, cfg.SIM_SPEED_MPH_MAX),
                        is_delayed=(i == 0 and code == "blue"),
                        last_prdt=self._now - timedelta(seconds=stale_offset),
                        refresh_period_sec=self._rng.uniform(
                            icfg.SIM_INIT_REFRESH_MIN_SEC, icfg.SIM_INIT_REFRESH_MAX_SEC
                        ),
                    )
                )

    def advance(self, elapsed_seconds: float, now: Optional[datetime] = None) -> None:
        """Advance all simulated trains forward along their track geometry."""
        self._now = ensure_chicago_tz(now) if now is not None else (self._now + timedelta(seconds=elapsed_seconds))
        dt_hours = max(0.0, elapsed_seconds) / 3600.0

        for tr in self._trains:
            edges = _SIM_EDGES[(tr.route_code, tr.segment_index)]
            n_edges = len(edges)
            if n_edges == 0:
                continue

            effective_speed = tr.speed_mph * (cfg.SIM_DELAYED_SPEED_FACTOR if tr.is_delayed else 1.0)
            miles_to_travel = effective_speed * dt_hours

            guard = 0
            while miles_to_travel > 0.0 and guard < 10:
                guard += 1
                seg_miles = edges[tr.station_idx][2]

                if tr.direction == 1:
                    rem_miles = seg_miles * (1.0 - tr.progress)
                    if miles_to_travel >= rem_miles:
                        miles_to_travel -= rem_miles
                        if tr.station_idx + 1 >= n_edges:
                            # On one-way Loop routes, exit the Loop cleanly onto the outbound
                            # two-way trunk at the hub rather than reversing into the Loop.
                            seq = LINE_TRACKS[tr.route_code][tr.segment_index]
                            hub_id = seq[-1]
                            hub_idx = seq.index(hub_id)
                            if hub_idx < len(seq) - 1 and hub_idx > 0:
                                tr.station_idx = hub_idx - 1
                                tr.direction = -1
                                tr.progress = 1.0
                            else:
                                # Turn around at outer terminus
                                tr.direction = -1
                                tr.progress = 1.0
                        else:
                            tr.station_idx += 1
                            tr.progress = 0.0
                    else:
                        tr.progress += miles_to_travel / seg_miles
                        miles_to_travel = 0.0
                else:
                    rem_miles = seg_miles * tr.progress
                    if miles_to_travel >= rem_miles:
                        miles_to_travel -= rem_miles
                        if tr.station_idx <= 0:
                            # Turn around at terminus
                            tr.direction = 1
                            tr.progress = 0.0
                        else:
                            tr.station_idx -= 1
                            tr.progress = 1.0
                    else:
                        tr.progress -= miles_to_travel / seg_miles
                        miles_to_travel = 0.0

            # Staggered prediction timestamp refresh mimics real CTA feed cadence.
            if seconds_between(self._now, tr.last_prdt) >= tr.refresh_period_sec:
                tr.last_prdt = self._now
                tr.refresh_period_sec = self._rng.uniform(
                    icfg.SIM_NEXT_REFRESH_MIN_SEC, icfg.SIM_NEXT_REFRESH_MAX_SEC
                )

    def build_ctatt_payload(self, now: Optional[datetime] = None) -> Dict[str, object]:
        """Build a CTA Train Tracker ``ttpositions.aspx`` JSON dictionary."""
        current = ensure_chicago_tz(now) if now is not None else self._now
        grouped: Dict[str, List[Dict[str, object]]] = {c: [] for c in ALL_ROUTE_CODES}

        for tr in self._trains:
            edges = _SIM_EDGES[(tr.route_code, tr.segment_index)]
            a_sta, b_sta, seg_miles, fwd_bearing, rev_bearing = edges[tr.station_idx]

            lat = a_sta.lat + (b_sta.lat - a_sta.lat) * tr.progress
            lon = a_sta.lon + (b_sta.lon - a_sta.lon) * tr.progress

            fwd_dr, rev_dr = _FORWARD_TRDR_BY_LINE.get(tr.route_code, ("5", "1"))
            if tr.direction == 1:
                next_sta = b_sta
                dest_sta = edges[-1][1]
                tr_dr = fwd_dr
                heading = fwd_bearing
                rem_miles = seg_miles * (1.0 - tr.progress)
            else:
                next_sta = a_sta
                dest_sta = edges[0][0]
                tr_dr = rev_dr
                heading = rev_bearing
                rem_miles = seg_miles * tr.progress

            eff_speed = max(
                icfg.SIM_MIN_ETA_SPEED_MPH,
                tr.speed_mph * (icfg.SIM_DELAYED_ETA_SPEED_FACTOR if tr.is_delayed else 1.0),
            )
            eta_seconds = max(icfg.SIM_MIN_ETA_SECONDS, int((rem_miles / eff_speed) * 3600.0))
            arr_t = current + timedelta(seconds=eta_seconds)
            is_app = "1" if eta_seconds <= icfg.SIM_APPROACHING_ETA_SECONDS else "0"

            grouped[tr.route_code].append(
                {
                    "rn": tr.run_number,
                    "destSt": dest_sta.station_id,
                    "destNm": dest_sta.name,
                    "trDr": tr_dr,
                    "nextStaId": next_sta.station_id,
                    "nextStpId": f"3{next_sta.station_id[-4:]}",
                    "nextStaNm": next_sta.name,
                    "prdt": tr.last_prdt.strftime("%Y-%m-%dT%H:%M:%S"),
                    "arrT": arr_t.strftime("%Y-%m-%dT%H:%M:%S"),
                    "isApp": is_app,
                    "isSch": "0",
                    "isDly": "1" if tr.is_delayed else "0",
                    "flags": None,
                    "lat": f"{lat:.6f}",
                    "lon": f"{lon:.6f}",
                    "heading": f"{int(round(heading)) % 360}",
                }
            )

        routes = [
            {"@name": code, "train": grouped[code]}
            for code in ALL_ROUTE_CODES
            if grouped[code]
        ]
        return {
            "ctatt": {
                "tmst": current.strftime("%Y-%m-%dT%H:%M:%S"),
                "errCd": "0",
                "errNm": None,
                "route": routes,
            }
        }

    def build_ctatt_json(self, now: Optional[datetime] = None) -> str:
        """Return serialized CTA ``ttpositions.aspx`` JSON payload."""
        return json.dumps(self.build_ctatt_payload(now=now))
