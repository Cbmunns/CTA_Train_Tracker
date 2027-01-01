"""Shared deterministic test helpers (FakeClock, RecordingTransport, Train factories)."""

from __future__ import annotations

from datetime import datetime
import threading
from typing import List, Optional

from backend.cta_api import TrainPosition
from engine.cta_data import STATION_BY_ID
from backend.cta_simulator import CTATrainSimulator
from backend.cta_time import ensure_chicago_tz


class FakeClock:
    """Thread-safe simulated monotonic + wall clock."""

    def __init__(self, start_mono: float = 1_000.0, start_wall: float = 1_767_000_000.0) -> None:
        self._lock = threading.Lock()
        self._mono = float(start_mono)
        self._wall = float(start_wall)

    def monotonic(self) -> float:
        with self._lock:
            return self._mono

    def wall_time(self) -> float:
        with self._lock:
            return self._wall

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._mono += seconds
            self._wall += seconds

    def sleep(self, seconds: float) -> None:
        self.advance(max(0.0, seconds))

    def jump_wall_time(self, delta_seconds: float) -> None:
        with self._lock:
            self._wall += delta_seconds


class RecordingTransport:
    """Simulated HTTP transport capturing the exact timestamp of every transaction."""

    def __init__(self, clock: FakeClock, simulator: Optional[CTATrainSimulator] = None) -> None:
        self._clock = clock
        self._simulator = simulator or CTATrainSimulator(seed=7)
        self._lock = threading.Lock()
        self.tx_timestamps: List[float] = []
        self.urls: List[str] = []
        self.fail_next_error: Optional[Exception] = None

    def __call__(self, url: str, _timeout: float) -> str:
        with self._lock:
            self.tx_timestamps.append(self._clock.monotonic())
            self.urls.append(url)
            if self.fail_next_error is not None:
                err = self.fail_next_error
                self.fail_next_error = None
                raise err
        self._simulator.advance(10.0)
        return self._simulator.build_ctatt_json()


def max_transactions_in_any_60s_window(timestamps: List[float], window: float = 60.0) -> int:
    """Return the peak number of transactions occurring within any ``window`` seconds."""
    if not timestamps:
        return 0
    ordered = sorted(timestamps)
    left = 0
    peak = 0
    for right, _ts in enumerate(ordered):
        while ordered[right] - ordered[left] >= window:
            left += 1
        peak = max(peak, right - left + 1)
    return peak


def make_red_train(
    lat: float,
    lon: float,
    next_sid: str,
    prdt: datetime,
    arr_t: datetime,
    heading: float = 180.0,
    is_app: bool = False,
    is_dly: bool = False,
    run_number: str = "801",
    tr_dr: str = "5",
) -> TrainPosition:
    """Construct a deterministic Red Line ``TrainPosition`` fixture."""
    prdt_tz = ensure_chicago_tz(prdt)
    arr_tz = ensure_chicago_tz(arr_t)
    return TrainPosition(
        run_number=run_number,
        route_code="red",
        line_name="Red Line",
        line_color="#C60C30",
        text_color="#FFFFFF",
        dest_station_id="40450" if tr_dr == "5" else "40900",
        dest_name="95th/Dan Ryan" if tr_dr == "5" else "Howard",
        tr_dr=tr_dr,
        direction_label="S → 95th/Dan Ryan" if tr_dr == "5" else "N → Howard",
        next_station_id=next_sid,
        next_stop_id="30001",
        next_station_name=STATION_BY_ID[next_sid].name,
        nearest_station_id=next_sid,
        nearest_station_name=STATION_BY_ID[next_sid].name,
        nearest_station_miles=0.2,
        prediction_time=prdt_tz,
        arrival_time=arr_tz,
        response_timestamp=prdt_tz,
        is_approaching=is_app,
        is_delayed=is_dly,
        flags=None,
        lat=lat,
        lon=lon,
        snapped_lat=lat,
        snapped_lon=lon,
        heading=heading,
        track_heading=heading,
        is_scheduled=False,
    )
