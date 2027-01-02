"""Rate-limited CTA Train Tracker API client, credential loader, and response parser."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import http.client
import importlib.util
import json
import math
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from backend.cta_logging import get_logger, redact_secrets
from backend.cta_rate_limiter import MAX_TX_PER_DAY, MAX_TX_PER_MINUTE, RateLimitExceededError, RateLimiter
from backend.cta_time import CHICAGO_TZ, seconds_between
from config import cta_config as cfg
from engine.cta_data import (
    ALL_ROUTE_CODES, CTA_LINES, STATION_BY_ID, format_direction_label, nearest_station, snap_to_line_track,
)

_log = get_logger("api")

# Parity-locked API spec version (must match tests/test_config_and_rules.py).
API_SPEC_VERSION = "1.1.0"
CTA_POSITIONS_URL = "https://lapi.transitchicago.com/api/1.0/ttpositions.aspx"
DEFAULT_CREDENTIALS_PATH = Path(__file__).resolve().parent.parent / "credentials.py"
DEFAULT_POLL_INTERVAL_SECONDS = 10.0
MIN_SAFE_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0
PLACEHOLDER_KEYS = frozenset({"", "YOUR_CTA_API_KEY_HERE", "YOUR_API_KEY", "REPLACE_ME", "INSERT_KEY_HERE"})
_TRUTHY = frozenset({"1", "true", "yes"})
_TS_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y%m%d %H:%M:%S", "%Y-%m-%d %H:%M:%S")


class CredentialsError(RuntimeError):
    pass


class CTAAPIError(RuntimeError):
    def __init__(self, message: str, error_code: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True)
class TrainPosition:
    run_number: str
    route_code: str
    line_name: str
    line_color: str
    text_color: str
    dest_station_id: str
    dest_name: str
    tr_dr: str
    direction_label: str
    next_station_id: str
    next_stop_id: str
    next_station_name: str
    nearest_station_id: str
    nearest_station_name: str
    nearest_station_miles: float
    prediction_time: datetime | None
    arrival_time: datetime | None
    response_timestamp: datetime | None
    is_approaching: bool
    is_delayed: bool
    flags: str | None
    lat: float
    lon: float
    snapped_lat: float
    snapped_lon: float
    heading: float
    track_heading: float
    is_scheduled: bool = False


@dataclass(frozen=True)
class FetchResult:
    response_timestamp: datetime | None
    trains: list[TrainPosition]
    raw_url_redacted: str
    transaction_count: int = 1
    skipped_scheduled_count: int = 0


TransportFn = Callable[[str, float], str]


def train_key(tr: TrainPosition) -> str:
    return f"{tr.route_code}:{tr.run_number}"


def parse_cta_timestamp(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    for fmt in _TS_FORMATS if cleaned else ():
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=CHICAGO_TZ)
        except ValueError:
            pass
    return None


def format_arrival_countdown(
    arrival_time: datetime | None, now: datetime, is_approaching: bool = False, is_delayed: bool = False
) -> str:
    if arrival_time is None:
        return "Delayed" if is_delayed else ("Due" if is_approaching else "Unknown")
    delta = int(round(seconds_between(arrival_time, now)))
    if is_approaching or delta <= cfg.DUE_THRESHOLD_SECONDS:
        suffix = "Due" if delta <= 0 else f"Due ({delta}s)"
    elif delta < 60:
        suffix = f"in {delta}s"
    else:
        mins, secs = divmod(delta, 60)
        suffix = f"in {mins}m {secs:02d}s"
    return f"{arrival_time:%H:%M:%S} ({suffix}{', Delayed' if is_delayed else ''})"


def format_age_timer(prediction_time: datetime | None, now: datetime) -> tuple[str, int]:
    if prediction_time is None:
        return "N/A", -1
    age = max(0, int(seconds_between(now, prediction_time)))
    if age < 60:
        return f"{age}s ago", age
    if age < 3600:
        m, s = divmod(age, 60)
        return f"{m}:{s:02d} ago", age
    h, rem = divmod(age, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d} ago", age


def load_api_key(credentials_path: Path = DEFAULT_CREDENTIALS_PATH) -> str:
    path = Path(credentials_path)
    if not path.exists():
        raise CredentialsError(f"Credentials file not found at '{path}'. Copy 'credentials.example.py' to 'credentials.py' and set CTA_API_KEY.")
    spec = importlib.util.spec_from_file_location("cta_user_credentials", path)
    if spec is None or spec.loader is None:
        raise CredentialsError(f"Could not load credentials module from '{path}'.")
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        raise CredentialsError(f"Failed to execute credentials file '{path}': {exc}") from exc
    key = getattr(mod, "CTA_API_KEY", None)
    if not isinstance(key, str):
        raise CredentialsError(f"'{path}' must define a string variable named CTA_API_KEY.")
    cleaned = key.strip()
    if cleaned in PLACEHOLDER_KEYS:
        raise CredentialsError(f"CTA_API_KEY in '{path}' is empty or still set to a placeholder.")
    return cleaned


def default_http_transport(url: str, timeout: float) -> str:
    """Perform one HTTPS GET and wrap errors into redacted CTAAPIError (no key leaks)."""
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "CTATrainMapViewer/1.0"}, method="GET")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        code, reason = exc.code, redact_secrets(str(exc.reason))
        exc.close()
        raise CTAAPIError(f"HTTP error {code} from CTA API: {reason}") from None
    except URLError as exc:
        raise CTAAPIError(f"Network error contacting CTA API: {redact_secrets(str(exc.reason))}") from None
    except (TimeoutError, http.client.HTTPException, OSError) as exc:
        raise CTAAPIError(f"Network error contacting CTA API: {redact_secrets(str(exc))}") from None


def _norm_route(raw: str) -> str:
    c = (raw or "").strip().lower()
    return "pink" if c == "pnk" else c


def _validate_routes(routes: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for rt in routes:
        norm = _norm_route(rt)
        if norm not in CTA_LINES:
            raise ValueError(f"Unsupported CTA route code: {rt!r}")
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    if not out:
        raise ValueError("At least one CTA route code must be specified.")
    return tuple(out)


def _finite_float(val: Any) -> float | None:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _is_truthy(val: Any) -> bool:
    return str(val or "0").strip().lower() in _TRUTHY


def _is_scheduled(item: dict[str, Any]) -> bool:
    if any(k in item and _is_truthy(item.get(k)) for k in ("isSch", "issch", "isScheduled", "is_scheduled")):
        return True
    flags = item.get("flags")
    return isinstance(flags, str) and "sched" in flags.lower()


def parse_positions_response(payload_text: str, snap_tracks: bool = True) -> FetchResult:
    """Parse ttpositions JSON: drop scheduled/invalid coords and dedupe train_key by fresher prdt."""
    try:
        data = json.loads(payload_text)
    except ValueError as exc:
        raise CTAAPIError(f"Invalid JSON returned by CTA API: {exc}") from exc
    root = data.get("ctatt") if isinstance(data, dict) else None
    if not isinstance(root, dict):
        raise CTAAPIError("Unexpected CTA API response format (missing 'ctatt' object).")
    err_cd = str(root.get("errCd", "0") or "0").strip()
    if err_cd != "0":
        raise CTAAPIError(f"CTA API error {err_cd}: {root.get('errNm') or 'Unknown CTA API error'}", error_code=err_cd)

    tmst = parse_cta_timestamp(root.get("tmst"))
    routes = root.get("route", [])
    routes = [routes] if isinstance(routes, dict) else (routes if isinstance(routes, list) else [])

    trains: list[TrainPosition] = []
    seen_idx: dict[str, int] = {}
    skipped = 0
    for r_entry in routes:
        if not isinstance(r_entry, dict):
            continue
        code = _norm_route(str(r_entry.get("@name") or r_entry.get("name") or ""))
        line = CTA_LINES.get(code)
        if line is None:
            continue
        raw_trains = r_entry.get("train", [])
        raw_trains = [raw_trains] if isinstance(raw_trains, dict) else (raw_trains if isinstance(raw_trains, list) else [])
        for item in raw_trains:
            if not isinstance(item, dict):
                continue
            if _is_scheduled(item):
                skipped += 1
                continue
            lat, lon = _finite_float(item.get("lat")), _finite_float(item.get("lon"))
            if lat is None or lon is None or lat == 0.0 or lon == 0.0 or abs(lat) > 90.0 or abs(lon) > 180.0:
                continue
            next_id = str(item.get("nextStaId") or "").strip()
            next_nm = str(item.get("nextStaNm") or "").strip() or (STATION_BY_ID[next_id].name if next_id in STATION_BY_ID else "Unknown")
            dest_nm = str(item.get("destNm") or "Unknown").strip()
            tr_dr = str(item.get("trDr") or "").strip()
            hdg = _finite_float(item.get("heading")) or 0.0
            near_sta, near_mi = nearest_station(lat, lon, route_code=code)
            slat, slon, thdg = snap_to_line_track(lat, lon, code, hdg) if snap_tracks else (lat, lon, hdg)
            flags = item.get("flags")
            rec = TrainPosition(
                str(item.get("rn") or "").strip() or "?", code, line.name, line.color, line.text_color,
                str(item.get("destSt") or "").strip(), dest_nm, tr_dr, format_direction_label(code, tr_dr, dest_nm, hdg),
                next_id, str(item.get("nextStpId") or "").strip(), next_nm,
                near_sta.station_id, near_sta.name, near_mi,
                parse_cta_timestamp(item.get("prdt")) or tmst, parse_cta_timestamp(item.get("arrT")), tmst,
                _is_truthy(item.get("isApp")), _is_truthy(item.get("isDly")),
                str(flags) if flags is not None else None, lat, lon, slat, slon, hdg, thdg,
            )
            k = train_key(rec)
            prev_i = seen_idx.get(k)
            if prev_i is None:
                seen_idx[k] = len(trains)
                trains.append(rec)
            else:
                prev_prdt = trains[prev_i].prediction_time
                if prev_prdt is None or (rec.prediction_time is not None and rec.prediction_time >= prev_prdt):
                    trains[prev_i] = rec
    return FetchResult(tmst, trains, "", 1, skipped)


class CTATrainClient:
    def __init__(
        self,
        rate_limiter: RateLimiter | None = None,
        credentials_path: Path = DEFAULT_CREDENTIALS_PATH,
        api_key: str | None = None,
        transport: TransportFn = default_http_transport,
        timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
        routes: Iterable[str] = ALL_ROUTE_CODES,
    ) -> None:
        self.rate_limiter = rate_limiter or RateLimiter(max_per_minute=MAX_TX_PER_MINUTE, max_per_day=MAX_TX_PER_DAY)
        self.credentials_path = Path(credentials_path)
        self._explicit_api_key = api_key
        self._transport = transport
        self.timeout_seconds = float(timeout_seconds)
        self.routes = _validate_routes(routes)

    def _resolve_api_key(self) -> str:
        if self._explicit_api_key is not None:
            cleaned = self._explicit_api_key.strip()
            if cleaned in PLACEHOLDER_KEYS:
                raise CredentialsError("Explicit CTA API key is empty or a placeholder.")
            return cleaned
        return load_api_key(self.credentials_path)

    def build_request_url(self, api_key: str, routes: Iterable[str] | None = None) -> str:
        rt = list(routes) if routes is not None else list(self.routes)
        return f"{CTA_POSITIONS_URL}?{urlencode({'key': api_key, 'rt': ','.join(rt), 'outputType': 'JSON'}, safe=',')}"

    def redact_url(self, routes: Iterable[str] | None = None) -> str:
        return self.build_request_url("***REDACTED***", routes)

    def fetch_train_positions(
        self, routes: Iterable[str] | None = None, wait_for_slot: bool = False, max_wait_seconds: float | None = None
    ) -> FetchResult:
        """Validate credentials & routes BEFORE quota; acquire slot BEFORE transport (no silent retries)."""
        api_key = self._resolve_api_key()
        target = _validate_routes(routes) if routes is not None else self.routes
        if wait_for_slot:
            self.rate_limiter.wait_and_acquire(max_wait_seconds=max_wait_seconds)
        else:
            self.rate_limiter.acquire()
        url, redacted = self.build_request_url(api_key, target), self.redact_url(target)
        _log.debug("Fetching CTA train positions: %s", redacted)
        parsed = parse_positions_response(self._transport(url, self.timeout_seconds), snap_tracks=True)
        return FetchResult(parsed.response_timestamp, parsed.trains, redacted, 1, parsed.skipped_scheduled_count)


__all__ = [
    "API_SPEC_VERSION", "CTAAPIError", "CTA_POSITIONS_URL", "CTATrainClient", "CredentialsError",
    "DEFAULT_CREDENTIALS_PATH", "DEFAULT_HTTP_TIMEOUT_SECONDS", "DEFAULT_POLL_INTERVAL_SECONDS",
    "FetchResult", "MIN_SAFE_POLL_INTERVAL_SECONDS", "RateLimitExceededError", "TrainPosition",
    "default_http_transport", "format_age_timer", "format_arrival_countdown", "load_api_key",
    "parse_cta_timestamp", "parse_positions_response", "train_key",
]
