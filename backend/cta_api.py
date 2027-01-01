"""CTA Train Tracker API client, credential loader, and response parser.

Uses the official CTA Train Tracker API v1.0 ``ttpositions.aspx`` endpoint:
    https://lapi.transitchicago.com/api/1.0/ttpositions.aspx
    ?key=<KEY>&rt=red,blue,brn,g,org,p,pink,y&outputType=JSON

All 8 rail lines are requested in a SINGLE transaction per poll.
At the default 10-second polling interval, this uses only:
  - 6 transactions / minute   (limit enforced: 30 / minute)
  - 8,640 transactions / day  (CTA base quota: 50,000 / day)

Credentials are NEVER hardcoded here. They are loaded dynamically from a
separate ``credentials.py`` file that the user creates later (see
``credentials.example.py``).

IMPORTANT: Whenever this module is updated, update ``test_cta_app.py`` in the
same change and keep ``API_SPEC_VERSION`` synchronized.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import http.client
import importlib.util
import json
import math
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from config import cta_config as cfg
from engine.cta_data import (
    ALL_ROUTE_CODES,
    CTA_LINES,
    STATION_BY_ID,
    format_direction_label,
    nearest_station,
    snap_to_line_track,
)
from backend.cta_logging import get_logger, redact_secrets
from backend.cta_rate_limiter import (
    MAX_TX_PER_DAY,
    MAX_TX_PER_MINUTE,
    RateLimitExceededError,
    RateLimiter,
)
from backend.cta_time import CHICAGO_TZ, seconds_between

_log = get_logger("api")

API_SPEC_VERSION = "1.1.0"

CTA_POSITIONS_URL = "https://lapi.transitchicago.com/api/1.0/ttpositions.aspx"
DEFAULT_CREDENTIALS_PATH = Path(__file__).resolve().parent.parent / "credentials.py"
DEFAULT_POLL_INTERVAL_SECONDS = 10.0
MIN_SAFE_POLL_INTERVAL_SECONDS = 2.0  # Guarantees <= 30 tx/min even before burst cap
DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0

PLACEHOLDER_KEYS = frozenset(
    {
        "",
        "YOUR_CTA_API_KEY_HERE",
        "YOUR_API_KEY",
        "REPLACE_ME",
        "INSERT_KEY_HERE",
    }
)

_TRUTHY_FLAGS = frozenset({"1", "true", "yes"})
_CTA_TIMESTAMP_FORMATS: Tuple[str, ...] = (
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y%m%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
)


class CredentialsError(RuntimeError):
    """Raised when the external credentials file is missing or lacks a valid key."""


class CTAAPIError(RuntimeError):
    """Raised when the CTA API returns an error payload or invalid response."""

    def __init__(self, message: str, error_code: Optional[str] = None) -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True)
class TrainPosition:
    """Normalized active train record ready for display on the Chicago map."""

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
    prediction_time: Optional[datetime]
    arrival_time: Optional[datetime]
    response_timestamp: Optional[datetime]
    is_approaching: bool
    is_delayed: bool
    flags: Optional[str]
    lat: float
    lon: float
    snapped_lat: float
    snapped_lon: float
    heading: float
    track_heading: float
    is_scheduled: bool = False


@dataclass(frozen=True)
class FetchResult:
    """Container returned by ``CTATrainClient.fetch_train_positions``."""

    response_timestamp: Optional[datetime]
    trains: List[TrainPosition]
    raw_url_redacted: str
    transaction_count: int = 1
    skipped_scheduled_count: int = 0


TransportFn = Callable[[str, float], str]


def train_key(tr: TrainPosition) -> str:
    """Return canonical stable key ``<route_code>:<run_number>`` for a train."""
    return f"{tr.route_code}:{tr.run_number}"


def parse_cta_timestamp(value: Optional[str]) -> Optional[datetime]:
    """Parse timestamps formatted by CTA Train Tracker API in America/Chicago tz."""
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    for fmt in _CTA_TIMESTAMP_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=CHICAGO_TZ)
        except ValueError:
            continue
    return None


def format_arrival_countdown(
    arrival_time: Optional[datetime],
    now: datetime,
    is_approaching: bool = False,
    is_delayed: bool = False,
) -> str:
    """Format projected next-station arrival time and countdown."""
    if is_delayed and arrival_time is None:
        return "Delayed"
    if arrival_time is None:
        return "Due" if is_approaching else "Unknown"

    delta_sec = int(round(seconds_between(arrival_time, now)))
    clock_str = arrival_time.strftime("%H:%M:%S")

    if is_approaching or delta_sec <= cfg.DUE_THRESHOLD_SECONDS:
        suffix = "Due" if delta_sec <= 0 else f"Due ({delta_sec}s)"
    elif delta_sec < 60:
        suffix = f"in {delta_sec}s"
    else:
        mins, secs = divmod(delta_sec, 60)
        suffix = f"in {mins}m {secs:02d}s"

    if is_delayed:
        return f"{clock_str} ({suffix}, Delayed)"
    return f"{clock_str} ({suffix})"


def format_age_timer(
    prediction_time: Optional[datetime],
    now: datetime,
) -> Tuple[str, int]:
    """Return ``(mm:ss_or_sec_label, age_seconds)`` elapsed since a timestamp."""
    if prediction_time is None:
        return "N/A", -1
    age_seconds = max(0, int(seconds_between(now, prediction_time)))
    if age_seconds < 60:
        return f"{age_seconds}s ago", age_seconds
    if age_seconds < 3600:
        mins, secs = divmod(age_seconds, 60)
        return f"{mins}:{secs:02d} ago", age_seconds
    hours, rem = divmod(age_seconds, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hours}:{mins:02d}:{secs:02d} ago", age_seconds


def load_api_key(credentials_path: Path = DEFAULT_CREDENTIALS_PATH) -> str:
    """Load ``CTA_API_KEY`` from the separate user-supplied credentials module.

    Raises ``CredentialsError`` if the file does not exist or contains an empty
    or placeholder value.
    """
    path = Path(credentials_path)
    if not path.exists():
        raise CredentialsError(
            f"Credentials file not found at '{path}'. "
            f"Copy 'credentials.example.py' to 'credentials.py' and set CTA_API_KEY."
        )

    spec = importlib.util.spec_from_file_location("cta_user_credentials", path)
    if spec is None or spec.loader is None:
        raise CredentialsError(f"Could not load credentials module from '{path}'.")

    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise CredentialsError(f"Failed to execute credentials file '{path}': {exc}") from exc

    key = getattr(module, "CTA_API_KEY", None)
    if not isinstance(key, str):
        raise CredentialsError(
            f"'{path}' must define a string variable named CTA_API_KEY."
        )
    cleaned = key.strip()
    if cleaned in PLACEHOLDER_KEYS:
        raise CredentialsError(
            f"CTA_API_KEY in '{path}' is empty or still set to a placeholder."
        )
    return cleaned


def default_http_transport(url: str, timeout: float) -> str:
    """Perform a single HTTPS GET request using Python standard library."""
    req = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "CTATrainMapViewer/1.0",
        },
        method="GET",
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        reason = redact_secrets(str(exc.reason))
        code = exc.code
        exc.close()
        raise CTAAPIError(f"HTTP error {code} from CTA API: {reason}") from None
    except URLError as exc:
        raise CTAAPIError(
            f"Network error contacting CTA API: {redact_secrets(str(exc.reason))}"
        ) from None
    except (TimeoutError, http.client.HTTPException, OSError) as exc:
        raise CTAAPIError(
            f"Network error contacting CTA API: {redact_secrets(str(exc))}"
        ) from None


def _normalize_route_code(raw_name: str) -> str:
    code = (raw_name or "").strip().lower()
    return "pink" if code == "pnk" else code


def _validate_routes(routes: Iterable[str]) -> Tuple[str, ...]:
    """Normalize, deduplicate, and validate CTA route codes."""
    validated: List[str] = []
    seen = set()
    for rt in routes:
        norm = _normalize_route_code(rt)
        if norm not in CTA_LINES:
            raise ValueError(f"Unsupported CTA route code: {rt!r}")
        if norm not in seen:
            seen.add(norm)
            validated.append(norm)
    if not validated:
        raise ValueError("At least one CTA route code must be specified.")
    return tuple(validated)


def _parse_finite_float(value: Any) -> Optional[float]:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _safe_float(value: Any, default: float = 0.0) -> float:
    parsed = _parse_finite_float(value)
    return parsed if parsed is not None else default


def _is_truthy_flag(value: Any) -> bool:
    return str(value or "0").strip().lower() in _TRUTHY_FLAGS


def _is_scheduled_train(item: Dict[str, Any]) -> bool:
    """Return True if a CTA train entry is labeled scheduled rather than live."""
    for key in ("isSch", "issch", "isScheduled", "is_scheduled"):
        if key in item and _is_truthy_flag(item.get(key)):
            return True
    flags_val = item.get("flags")
    if isinstance(flags_val, str) and "sched" in flags_val.lower():
        return True
    return False


def parse_positions_response(
    payload_text: str,
    snap_tracks: bool = True,
) -> FetchResult:
    """Parse a CTA ``ttpositions.aspx?outputType=JSON`` response into TrainPositions."""
    try:
        data = json.loads(payload_text)
    except ValueError as exc:
        raise CTAAPIError(f"Invalid JSON returned by CTA API: {exc}") from exc

    if not isinstance(data, dict) or "ctatt" not in data:
        raise CTAAPIError("Unexpected CTA API response format (missing 'ctatt' root).")

    root = data["ctatt"]
    if not isinstance(root, dict):
        raise CTAAPIError("Unexpected CTA API response format ('ctatt' is not an object).")

    err_cd = str(root.get("errCd", "0") or "0").strip()
    if err_cd != "0":
        err_nm = root.get("errNm") or "Unknown CTA API error"
        raise CTAAPIError(f"CTA API error {err_cd}: {err_nm}", error_code=err_cd)

    tmst = parse_cta_timestamp(root.get("tmst"))
    routes = root.get("route", [])
    if isinstance(routes, dict):
        routes = [routes]
    if not isinstance(routes, list):
        routes = []

    trains: List[TrainPosition] = []
    seen_train_idx: Dict[str, int] = {}
    skipped_scheduled = 0
    for route_entry in routes:
        if not isinstance(route_entry, dict):
            continue
        route_code = _normalize_route_code(
            str(route_entry.get("@name") or route_entry.get("name") or "")
        )
        line_info = CTA_LINES.get(route_code)
        if line_info is None:
            continue

        raw_trains = route_entry.get("train", [])
        if isinstance(raw_trains, dict):
            raw_trains = [raw_trains]
        if not isinstance(raw_trains, list):
            continue

        for item in raw_trains:
            if not isinstance(item, dict):
                continue

            # Strictly exclude scheduled (non-live) trains.
            if _is_scheduled_train(item):
                skipped_scheduled += 1
                continue

            lat = _parse_finite_float(item.get("lat"))
            lon = _parse_finite_float(item.get("lon"))
            if (
                lat is None
                or lon is None
                or lat == 0.0
                or lon == 0.0
                or abs(lat) > 90.0
                or abs(lon) > 180.0
            ):
                continue

            rn = str(item.get("rn") or "").strip() or "?"
            dest_st = str(item.get("destSt") or "").strip()
            dest_nm = str(item.get("destNm") or "Unknown").strip()
            tr_dr = str(item.get("trDr") or "").strip()
            next_sta_id = str(item.get("nextStaId") or "").strip()
            next_stp_id = str(item.get("nextStpId") or "").strip()
            next_sta_nm = str(item.get("nextStaNm") or "").strip()
            if not next_sta_nm and next_sta_id in STATION_BY_ID:
                next_sta_nm = STATION_BY_ID[next_sta_id].name
            if not next_sta_nm:
                next_sta_nm = "Unknown"

            prdt = parse_cta_timestamp(item.get("prdt")) or tmst
            arr_t = parse_cta_timestamp(item.get("arrT"))
            is_app = _is_truthy_flag(item.get("isApp"))
            is_dly = _is_truthy_flag(item.get("isDly"))
            flags = item.get("flags")
            heading = _safe_float(item.get("heading"), default=0.0)

            nearest_sta, nearest_mi = nearest_station(lat, lon, route_code=route_code)
            if snap_tracks:
                snapped_lat, snapped_lon, track_heading = snap_to_line_track(
                    lat, lon, route_code, heading
                )
            else:
                snapped_lat, snapped_lon, track_heading = lat, lon, heading

            dir_label = format_direction_label(route_code, tr_dr, dest_nm, heading)

            record = TrainPosition(
                run_number=rn,
                route_code=route_code,
                line_name=line_info.name,
                line_color=line_info.color,
                text_color=line_info.text_color,
                dest_station_id=dest_st,
                dest_name=dest_nm,
                tr_dr=tr_dr,
                direction_label=dir_label,
                next_station_id=next_sta_id,
                next_stop_id=next_stp_id,
                next_station_name=next_sta_nm,
                nearest_station_id=nearest_sta.station_id,
                nearest_station_name=nearest_sta.name,
                nearest_station_miles=nearest_mi,
                prediction_time=prdt,
                arrival_time=arr_t,
                response_timestamp=tmst,
                is_approaching=is_app,
                is_delayed=is_dly,
                flags=str(flags) if flags is not None else None,
                lat=lat,
                lon=lon,
                snapped_lat=snapped_lat,
                snapped_lon=snapped_lon,
                heading=heading,
                track_heading=track_heading,
            )
            t_key = train_key(record)
            prev_idx = seen_train_idx.get(t_key)
            if prev_idx is None:
                seen_train_idx[t_key] = len(trains)
                trains.append(record)
            else:
                prev_prdt = trains[prev_idx].prediction_time
                if prev_prdt is None or (
                    record.prediction_time is not None and record.prediction_time >= prev_prdt
                ):
                    trains[prev_idx] = record
                _log.debug("Deduplicated duplicate CTA feed entry for %s", t_key)

    return FetchResult(
        response_timestamp=tmst,
        trains=trains,
        raw_url_redacted="",
        transaction_count=1,
        skipped_scheduled_count=skipped_scheduled,
    )


class CTATrainClient:
    """Rate-limited client for CTA Train Tracker ``ttpositions.aspx``."""

    def __init__(
        self,
        rate_limiter: Optional[RateLimiter] = None,
        credentials_path: Path = DEFAULT_CREDENTIALS_PATH,
        api_key: Optional[str] = None,
        transport: TransportFn = default_http_transport,
        timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
        routes: Iterable[str] = ALL_ROUTE_CODES,
    ) -> None:
        self.rate_limiter = rate_limiter or RateLimiter(
            max_per_minute=MAX_TX_PER_MINUTE,
            max_per_day=MAX_TX_PER_DAY,
        )
        self.credentials_path = Path(credentials_path)
        self._explicit_api_key = api_key
        self._transport = transport
        self.timeout_seconds = float(timeout_seconds)
        self.routes: Tuple[str, ...] = _validate_routes(routes)

    def _resolve_api_key(self) -> str:
        if self._explicit_api_key is not None:
            cleaned = self._explicit_api_key.strip()
            if cleaned in PLACEHOLDER_KEYS:
                raise CredentialsError("Explicit CTA API key is empty or a placeholder.")
            return cleaned
        return load_api_key(self.credentials_path)

    def build_request_url(self, api_key: str, routes: Optional[Iterable[str]] = None) -> str:
        rt_list = list(routes) if routes is not None else list(self.routes)
        params = urlencode(
            {
                "key": api_key,
                "rt": ",".join(rt_list),
                "outputType": "JSON",
            },
            safe=",",
        )
        return f"{CTA_POSITIONS_URL}?{params}"

    def redact_url(self, routes: Optional[Iterable[str]] = None) -> str:
        return self.build_request_url(api_key="***REDACTED***", routes=routes)

    def fetch_train_positions(
        self,
        routes: Optional[Iterable[str]] = None,
        wait_for_slot: bool = False,
        max_wait_seconds: Optional[float] = None,
    ) -> FetchResult:
        """Fetch active train positions in a SINGLE rate-limited transaction.

        Credentials are validated BEFORE acquiring a rate-limit slot so missing
        credentials never waste a transaction quota slot.

        The rate-limit slot IS acquired BEFORE invoking ``self._transport`` so
        even failed HTTP calls count toward the 30 tx/min and 50,000 tx/day caps.
        No automatic hidden retries are performed.
        """
        api_key = self._resolve_api_key()
        target_routes = _validate_routes(routes) if routes is not None else self.routes

        if wait_for_slot:
            self.rate_limiter.wait_and_acquire(max_wait_seconds=max_wait_seconds)
        else:
            self.rate_limiter.acquire()

        url = self.build_request_url(api_key=api_key, routes=target_routes)
        redacted = self.redact_url(target_routes)
        _log.debug("Fetching CTA train positions: %s", redacted)
        raw_payload = self._transport(url, self.timeout_seconds)
        parsed = parse_positions_response(raw_payload, snap_tracks=True)
        _log.debug(
            "Fetched %d live trains (skipped %d scheduled)",
            len(parsed.trains),
            parsed.skipped_scheduled_count,
        )
        return FetchResult(
            response_timestamp=parsed.response_timestamp,
            trains=parsed.trains,
            raw_url_redacted=redacted,
            transaction_count=1,
            skipped_scheduled_count=parsed.skipped_scheduled_count,
        )


__all__ = [
    "API_SPEC_VERSION",
    "CTAAPIError",
    "CTA_POSITIONS_URL",
    "CTATrainClient",
    "CredentialsError",
    "DEFAULT_CREDENTIALS_PATH",
    "DEFAULT_HTTP_TIMEOUT_SECONDS",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "FetchResult",
    "MIN_SAFE_POLL_INTERVAL_SECONDS",
    "RateLimitExceededError",
    "TrainPosition",
    "default_http_transport",
    "format_age_timer",
    "format_arrival_countdown",
    "load_api_key",
    "parse_cta_timestamp",
    "parse_positions_response",
    "train_key",
]
