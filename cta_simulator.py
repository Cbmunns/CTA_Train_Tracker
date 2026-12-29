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

from cta_data import (
    ALL_ROUTE_CODES,
    LINE_TRACKS,
    STATION_BY_ID,
    bearing_degrees,
    haversine_miles,
)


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


def _station_sequence_for_route(route_code: str, seg_idx: int) -> Tuple[str, ...]:
    return LINE_TRACKS[route_code][seg_idx]


class CTATrainSimulator:
    """Simulates active CTA 'L' trains moving smoothly across all 8 lines."""

    def __init__(
        self,
        seed: int = 42,
        trains_per_line: Optional[Dict[str, int]] = None,
        base_time: Optional[datetime] = None,
    ) -> None:
        self._rng = random.Random(seed)
        self._now = base_time or datetime.now()
        self._trains: List[_SimTrain] = []

        default_counts = {
            "red": 10,
            "blue": 10,
            "brn": 6,
            "g": 7,
            "org": 5,
            "p": 5,
            "pink": 5,
            "y": 2,
        }
        counts = trains_per_line or default_counts
        run_counters = {
            "red": 801,
            "blue": 101,
            "brn": 401,
            "g": 601,
            "org": 701,
            "p": 501,
            "pink": 301,
            "y": 901,
        }

        for code in ALL_ROUTE_CODES:
            n_trains = counts.get(code, 2)
            segments = LINE_TRACKS[code]
            for i in range(n_trains):
                seg_idx = 0 if len(segments) == 1 else (0 if i < n_trains - 2 else 1)
                seq = segments[seg_idx]
                max_edge = max(1, len(seq) - 1)
                station_idx = int((i * max_edge) / max(1, n_trains)) % max_edge
                direction = 1 if (i % 2 == 0) else -1
                if direction == -1 and station_idx == 0:
                    station_idx = max_edge - 1

                stale_offset = self._rng.randint(3, 35)
                rn = str(run_counters[code] + i * 2)
                self._trains.append(
                    _SimTrain(
                        run_number=rn,
                        route_code=code,
                        segment_index=seg_idx,
                        station_idx=station_idx,
                        direction=direction,
                        progress=self._rng.uniform(0.05, 0.9),
                        speed_mph=self._rng.uniform(22.0, 34.0),
                        is_delayed=(i == 0 and code == "blue"),
                        last_prdt=self._now - timedelta(seconds=stale_offset),
                        refresh_period_sec=self._rng.uniform(11.0, 26.0),
                    )
                )

    def advance(self, elapsed_seconds: float, now: Optional[datetime] = None) -> None:
        """Advance all simulated trains forward along their track geometry."""
        self._now = now or (self._now + timedelta(seconds=elapsed_seconds))
        dt_hours = max(0.0, elapsed_seconds) / 3600.0

        for tr in self._trains:
            seq = _station_sequence_for_route(tr.route_code, tr.segment_index)
            if len(seq) < 2:
                continue

            effective_speed = tr.speed_mph * (0.25 if tr.is_delayed else 1.0)
            miles_to_travel = effective_speed * dt_hours

            guard = 0
            while miles_to_travel > 0.0 and guard < 10:
                guard += 1
                a_id = seq[tr.station_idx]
                b_id = seq[tr.station_idx + 1]
                a_sta = STATION_BY_ID[a_id]
                b_sta = STATION_BY_ID[b_id]
                seg_miles = max(0.05, haversine_miles(a_sta.lat, a_sta.lon, b_sta.lat, b_sta.lon))

                if tr.direction == 1:
                    rem_miles = seg_miles * (1.0 - tr.progress)
                    if miles_to_travel >= rem_miles:
                        miles_to_travel -= rem_miles
                        if tr.station_idx + 1 >= len(seq) - 1:
                            # Turn around at terminus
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
            if (self._now - tr.last_prdt).total_seconds() >= tr.refresh_period_sec:
                tr.last_prdt = self._now
                tr.refresh_period_sec = self._rng.uniform(12.0, 28.0)

    def build_ctatt_payload(self, now: Optional[datetime] = None) -> Dict[str, object]:
        """Build a CTA Train Tracker ``ttpositions.aspx`` JSON dictionary."""
        current = now or self._now
        grouped: Dict[str, List[Dict[str, object]]] = {c: [] for c in ALL_ROUTE_CODES}

        for tr in self._trains:
            seq = _station_sequence_for_route(tr.route_code, tr.segment_index)
            a_sta = STATION_BY_ID[seq[tr.station_idx]]
            b_sta = STATION_BY_ID[seq[tr.station_idx + 1]]

            lat = a_sta.lat + (b_sta.lat - a_sta.lat) * tr.progress
            lon = a_sta.lon + (b_sta.lon - a_sta.lon) * tr.progress
            seg_miles = max(0.05, haversine_miles(a_sta.lat, a_sta.lon, b_sta.lat, b_sta.lon))

            if tr.direction == 1:
                next_sta = b_sta
                dest_sta = STATION_BY_ID[seq[-1]]
                tr_dr = "5"
                heading = bearing_degrees(a_sta.lat, a_sta.lon, b_sta.lat, b_sta.lon)
                rem_miles = seg_miles * (1.0 - tr.progress)
            else:
                next_sta = a_sta
                dest_sta = STATION_BY_ID[seq[0]]
                tr_dr = "1"
                heading = bearing_degrees(b_sta.lat, b_sta.lon, a_sta.lat, a_sta.lon)
                rem_miles = seg_miles * tr.progress

            eff_speed = max(5.0, tr.speed_mph * (0.45 if tr.is_delayed else 1.0))
            eta_seconds = max(10, int((rem_miles / eff_speed) * 3600.0))
            arr_t = current + timedelta(seconds=eta_seconds)
            is_app = "1" if eta_seconds <= 35 else "0"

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
