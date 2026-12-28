"""Optional outdoor weather from Open-Meteo, for air density and session logs.

Off unless the server is started with a location. The location is rounded to
``COORDINATE_DECIMALS`` before it leaves the device and is never written to
the session log. Weather data by Open-Meteo.com (CC BY 4.0).
"""

import http.client
import json
import logging
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Callable, Optional

from .ballistics import air_density_from_weather

logger = logging.getLogger(__name__)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
SOURCE = "open-meteo"
# Two decimals is about 1 km, finer than the weather model's grid.
COORDINATE_DECIMALS = 2
# Open-Meteo updates current conditions every 15 minutes.
REFRESH_INTERVAL_S = 900.0
# After a failed request, try again sooner than a full interval.
RETRY_INTERVAL_S = 120.0
# Conditions older than this no longer drive carry; shots fall back to altitude.
MAX_AGE_S = 3600.0
REQUEST_TIMEOUT_S = 10.0
_CURRENT_FIELDS = ("temperature_2m", "relative_humidity_2m", "surface_pressure")


class WeatherError(Exception):
    """The weather request failed or returned unusable data."""


@dataclass(frozen=True)
class WeatherConditions:
    """One reading of outdoor conditions at the configured location."""

    temperature_c: float
    relative_humidity_pct: float
    surface_pressure_hpa: float
    air_density_kg_m3: float
    elevation_m: Optional[float]
    observed_at: str
    source: str = SOURCE

    def to_dict(self) -> dict:
        """Return the reading as logged and sent to the UI (no coordinates)."""
        return asdict(self)


def validate_location(latitude: float, longitude: float) -> tuple[float, float]:
    """Return the rounded location, or raise ValueError when it is not on Earth."""
    if not (math.isfinite(latitude) and -90.0 <= latitude <= 90.0):
        raise ValueError(f"latitude must be between -90 and 90 (got {latitude})")
    if not (math.isfinite(longitude) and -180.0 <= longitude <= 180.0):
        raise ValueError(f"longitude must be between -180 and 180 (got {longitude})")
    return round(latitude, COORDINATE_DECIMALS), round(longitude, COORDINATE_DECIMALS)


def _http_get(url: str, timeout: float) -> bytes:
    """Fetch a URL, raising WeatherError for any transport or HTTP failure."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise WeatherError(f"Open-Meteo answered HTTP {exc.code}") from exc
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        raise WeatherError(f"Open-Meteo unreachable: {exc}") from exc


def parse_conditions(body: bytes) -> WeatherConditions:
    """Turn an Open-Meteo forecast response into validated conditions."""
    try:
        payload = json.loads(body)
        current = payload["current"]
        temperature_c, humidity_pct, pressure_hpa = (
            float(current[field]) for field in _CURRENT_FIELDS
        )
        observed_at = str(current["time"])
        elevation = payload.get("elevation")
        elevation_m = float(elevation) if elevation is not None else None
        if not math.isfinite(humidity_pct):
            raise ValueError("humidity is not a finite number")
        density = air_density_from_weather(temperature_c, pressure_hpa, humidity_pct)
    except (KeyError, TypeError, ValueError) as exc:
        raise WeatherError(f"unusable Open-Meteo response: {exc}") from exc
    return WeatherConditions(
        temperature_c=temperature_c,
        relative_humidity_pct=humidity_pct,
        surface_pressure_hpa=pressure_hpa,
        air_density_kg_m3=round(density, 4),
        elevation_m=elevation_m,
        # The request asks for GMT, and Open-Meteo omits the zone designator.
        observed_at=observed_at if observed_at.endswith("Z") else f"{observed_at}Z",
    )


def fetch_conditions(
    latitude: float,
    longitude: float,
    http_get: Callable[[str, float], bytes] = _http_get,
    timeout: float = REQUEST_TIMEOUT_S,
) -> WeatherConditions:
    """Request current conditions for a location. Raises WeatherError."""
    latitude, longitude = validate_location(latitude, longitude)
    query = urllib.parse.urlencode(
        {
            "latitude": latitude,
            "longitude": longitude,
            "current": ",".join(_CURRENT_FIELDS),
            "timezone": "GMT",
        }
    )
    return parse_conditions(http_get(f"{OPEN_METEO_URL}?{query}", timeout))


class WeatherService:
    """Refresh outdoor conditions in the background; never blocks a shot."""

    def __init__(
        self,
        latitude: float,
        longitude: float,
        on_update: Optional[Callable[[WeatherConditions], None]] = None,
        fetch: Callable[[float, float], WeatherConditions] = fetch_conditions,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.latitude, self.longitude = validate_location(latitude, longitude)
        self._on_update = on_update
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._conditions: Optional[WeatherConditions] = None
        self._fetched_at: Optional[float] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def current(self) -> Optional[WeatherConditions]:
        """Return the latest conditions, or None when missing or too old."""
        with self._lock:
            if self._conditions is None or self._fetched_at is None:
                return None
            if self._clock() - self._fetched_at > MAX_AGE_S:
                return None
            return self._conditions

    def refresh(self) -> bool:
        """Fetch once. Returns False, keeping the previous reading, on failure."""
        try:
            conditions = self._fetch(self.latitude, self.longitude)
        except WeatherError as exc:
            logger.warning("[WEATHER] %s", exc)
            return False
        with self._lock:
            self._conditions = conditions
            self._fetched_at = self._clock()
        logger.info(
            "[WEATHER] %.1f °C, %.0f hPa, %.0f %% RH -> %.4f kg/m³",
            conditions.temperature_c,
            conditions.surface_pressure_hpa,
            conditions.relative_humidity_pct,
            conditions.air_density_kg_m3,
        )
        if self._on_update is not None:
            try:
                self._on_update(conditions)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning("[WEATHER] Update callback failed", exc_info=True)
        return True

    def start(self) -> None:
        """Start the refresh thread; the first request runs on that thread."""
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="weather", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop refreshing. The last reading stays available until it ages out."""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=REQUEST_TIMEOUT_S + 1.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            interval = REFRESH_INTERVAL_S if self.refresh() else RETRY_INTERVAL_S
            self._stop.wait(interval)
