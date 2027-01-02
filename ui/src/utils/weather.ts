import type { WeatherStatus } from '../types/socket';

/** One line of outdoor conditions for the Debug panel, e.g. "9.0 °C · 1001 hPa · …". */
export function formatWeather(weather: WeatherStatus): string {
  const observed = new Date(weather.observed_at).toLocaleTimeString('en-US', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
  });
  return [
    `${weather.temperature_c.toFixed(1)} °C`,
    `${weather.surface_pressure_hpa.toFixed(0)} hPa`,
    `${weather.relative_humidity_pct.toFixed(0)} % humidity`,
    `${weather.air_density_kg_m3.toFixed(3)} kg/m³ at ${observed}`,
  ].join(' · ');
}
