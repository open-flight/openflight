"""Tests for the optional Open-Meteo weather lookup and humid-air density."""

import json
import threading
import urllib.error

import pytest

from openflight import weather as weather_module
from openflight.ballistics import (
    AIR_DENSITY_STD,
    MAX_ALTITUDE_M,
    LaunchConditions,
    air_density_at_altitude,
    air_density_from_weather,
    simulate,
)
from openflight.session_logger import SessionLogger
from openflight.weather import (
    WeatherConditions,
    WeatherError,
    WeatherService,
    fetch_conditions,
    parse_conditions,
    validate_location,
)

# Open-Meteo's answer for its documented Berlin example, 2026-12-28.
BERLIN_RESPONSE = json.dumps(
    {
        "latitude": 52.512604,
        "longitude": 13.419517,
        "elevation": 38.0,
        "current_units": {"temperature_2m": "°C", "surface_pressure": "hPa"},
        "current": {
            "time": "2026-12-28T11:00",
            "interval": 900,
            "temperature_2m": 9.0,
            "relative_humidity_2m": 86,
            "surface_pressure": 1000.8,
        },
    }
).encode()


def _conditions(temperature_c: float = 9.0) -> WeatherConditions:
    return WeatherConditions(
        temperature_c=temperature_c,
        relative_humidity_pct=86.0,
        surface_pressure_hpa=1000.8,
        air_density_kg_m3=1.2307,
        elevation_m=38.0,
        observed_at="2026-12-28T11:00Z",
    )


class TestAirDensityFromWeather:
    def test_dry_standard_atmosphere_matches_the_sea_level_constant(self):
        assert air_density_from_weather(15.0, 1013.25, 0.0) == pytest.approx(
            AIR_DENSITY_STD, rel=1e-4
        )

    def test_humid_air_is_lighter_than_dry_air(self):
        dry = air_density_from_weather(30.0, 1013.25, 0.0)
        humid = air_density_from_weather(30.0, 1013.25, 100.0)
        # Saturated air at 30 °C holds about 4 % water vapour by pressure.
        assert humid == pytest.approx(dry * 0.984, rel=2e-3)

    def test_warm_air_and_low_pressure_both_reduce_density(self):
        reference = air_density_from_weather(15.0, 1013.25, 50.0)
        assert air_density_from_weather(35.0, 1013.25, 50.0) < reference
        assert air_density_from_weather(15.0, 850.0, 50.0) < reference

    def test_humidity_outside_0_to_100_is_clamped(self):
        assert air_density_from_weather(20.0, 1000.0, 250.0) == air_density_from_weather(
            20.0, 1000.0, 100.0
        )

    @pytest.mark.parametrize(
        ("temperature_c", "pressure_hpa"),
        [(-243.04, 1000.0), (80.0, 1000.0), (15.0, 0.0), (15.0, 5000.0), (float("nan"), 1000.0)],
    )
    def test_readings_that_cannot_occur_at_the_surface_are_rejected(
        self, temperature_c, pressure_hpa
    ):
        with pytest.raises(ValueError):
            air_density_from_weather(temperature_c, pressure_hpa, 50.0)

    def test_cold_dense_air_shortens_carry(self):
        launch = LaunchConditions(150.0, 12.0, 0.0, 2700.0, 0.0, "measured")
        cold = simulate(launch, air_density=air_density_from_weather(-5.0, 1030.0, 80.0))
        warm = simulate(launch, air_density=air_density_from_weather(30.0, 1000.0, 50.0))
        assert cold.carry_yards < warm.carry_yards


class TestAltitudeUpperBound:
    @pytest.mark.parametrize("altitude_m", [44_331, 50_000, 10**9, float("inf")])
    def test_altitude_above_the_model_range_stays_a_real_density(self, altitude_m):
        """Above 44.3 km the unclamped formula returned a complex number."""
        density = air_density_at_altitude(altitude_m)
        assert isinstance(density, float)
        assert density == air_density_at_altitude(MAX_ALTITUDE_M)

    def test_simulation_survives_an_out_of_range_altitude(self):
        launch = LaunchConditions(150.0, 12.0, 0.0, 2700.0, 0.0, "measured")
        assert simulate(launch, altitude_m=10**9).carry_yards > 0


class TestLocation:
    def test_location_is_rounded_to_about_a_kilometre(self):
        assert validate_location(59.329323, 18.068581) == (59.33, 18.07)

    @pytest.mark.parametrize(
        ("latitude", "longitude"),
        [(91.0, 0.0), (-91.0, 0.0), (0.0, 181.0), (float("nan"), 0.0), (0.0, float("inf"))],
    )
    def test_location_off_the_globe_is_rejected(self, latitude, longitude):
        with pytest.raises(ValueError):
            validate_location(latitude, longitude)


class TestParseConditions:
    def test_reads_temperature_pressure_humidity_and_elevation(self):
        conditions = parse_conditions(BERLIN_RESPONSE)
        assert conditions.temperature_c == 9.0
        assert conditions.relative_humidity_pct == 86.0
        assert conditions.surface_pressure_hpa == 1000.8
        assert conditions.elevation_m == 38.0
        assert conditions.observed_at == "2026-12-28T11:00Z"
        assert conditions.source == "open-meteo"
        assert conditions.air_density_kg_m3 == pytest.approx(
            air_density_from_weather(9.0, 1000.8, 86.0), abs=1e-4
        )

    def test_logged_reading_carries_no_coordinates(self):
        assert set(parse_conditions(BERLIN_RESPONSE).to_dict()) == {
            "temperature_c",
            "relative_humidity_pct",
            "surface_pressure_hpa",
            "air_density_kg_m3",
            "elevation_m",
            "observed_at",
            "source",
        }

    @pytest.mark.parametrize(
        "body",
        [
            b"<html>gateway timeout</html>",
            b"[]",
            b'{"error": true, "reason": "Latitude must be in range of -90 to 90"}',
            b'{"current": {"time": "2026-12-28T11:00", "temperature_2m": 9.0}}',
            b'{"current": {"time": "t", "temperature_2m": null, '
            b'"relative_humidity_2m": 50, "surface_pressure": 1000}}',
            b'{"current": {"time": "t", "temperature_2m": 9.0, '
            b'"relative_humidity_2m": 50, "surface_pressure": 0}}',
        ],
    )
    def test_unusable_responses_raise_weather_error(self, body):
        with pytest.raises(WeatherError):
            parse_conditions(body)


class TestFetchConditions:
    def test_request_sends_only_the_rounded_location(self):
        requested = []

        def http_get(url, timeout):
            requested.append((url, timeout))
            return BERLIN_RESPONSE

        fetch_conditions(59.329323, 18.068581, http_get=http_get)

        url, timeout = requested[0]
        assert url.startswith("https://api.open-meteo.com/v1/forecast?")
        assert "latitude=59.33&" in url
        assert "longitude=18.07&" in url
        assert "59.329" not in url and "18.068" not in url
        assert "surface_pressure" in url
        assert timeout == weather_module.REQUEST_TIMEOUT_S

    def test_http_and_network_failures_become_weather_errors(self, monkeypatch):
        def refuse(url, timeout):
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)

        monkeypatch.setattr(weather_module.urllib.request, "urlopen", refuse)
        with pytest.raises(WeatherError, match="429"):
            fetch_conditions(52.52, 13.41)

        def offline(url, timeout):
            raise urllib.error.URLError("no route to host")

        monkeypatch.setattr(weather_module.urllib.request, "urlopen", offline)
        with pytest.raises(WeatherError, match="unreachable"):
            fetch_conditions(52.52, 13.41)


class TestWeatherService:
    def test_refresh_keeps_the_reading_and_reports_it(self):
        updates = []
        service = WeatherService(
            52.52, 13.41, on_update=updates.append, fetch=lambda *_: _conditions()
        )

        assert service.current() is None
        assert service.refresh() is True
        assert service.current() == _conditions()
        assert updates == [_conditions()]

    def test_failed_refresh_keeps_the_previous_reading(self):
        answers = [_conditions(), WeatherError("offline")]

        def fetch(*_):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        service = WeatherService(52.52, 13.41, fetch=fetch)
        service.refresh()

        assert service.refresh() is False
        assert service.current() == _conditions()

    def test_reading_older_than_the_limit_is_not_used(self):
        now = [1000.0]
        service = WeatherService(52.52, 13.41, fetch=lambda *_: _conditions(), clock=lambda: now[0])
        service.refresh()

        now[0] += weather_module.MAX_AGE_S
        assert service.current() is not None
        now[0] += 1.0
        assert service.current() is None

    def test_failing_callback_does_not_lose_the_reading(self):
        def explode(_conditions):
            raise RuntimeError("socket closed")

        service = WeatherService(52.52, 13.41, on_update=explode, fetch=lambda *_: _conditions())

        assert service.refresh() is True
        assert service.current() == _conditions()

    def test_background_thread_fetches_without_blocking_start(self):
        fetched = threading.Event()
        release = threading.Event()

        def slow_fetch(*_):
            fetched.set()
            release.wait(timeout=5.0)
            return _conditions()

        service = WeatherService(52.52, 13.41, fetch=slow_fetch)
        service.start()
        try:
            assert fetched.wait(timeout=5.0)
            assert service.current() is None
        finally:
            release.set()
            service.stop()
        assert service.current() == _conditions()


class TestSessionLog:
    @staticmethod
    def _entries(logger):
        lines = logger.session_path.read_text().strip().split("\n")
        return [json.loads(line) for line in lines]

    def test_weather_entry_records_the_outdoor_temperature(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_weather(_conditions().to_dict())

        entry = self._entries(logger)[-1]
        assert entry["type"] == "weather"
        assert entry["temperature_c"] == 9.0
        assert entry["air_density_kg_m3"] == 1.2307
        assert "latitude" not in entry and "longitude" not in entry

    def test_weather_is_not_logged_when_logging_is_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_weather(_conditions().to_dict())
        assert logger.session_path is None
