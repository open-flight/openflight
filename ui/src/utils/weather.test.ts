import { beforeEach, describe, expect, it } from 'vitest';

import { useDebugStore } from '../stores/useDebugStore';
import type { WeatherStatus } from '../types/socket';
import { formatWeather } from './weather';

const weather: WeatherStatus = {
  temperature_c: 9,
  relative_humidity_pct: 86,
  surface_pressure_hpa: 1000.8,
  air_density_kg_m3: 1.2307,
  elevation_m: 38,
  observed_at: '2026-12-28T11:00Z',
  source: 'open-meteo',
};

describe('formatWeather', () => {
  it('shows temperature, pressure, humidity and density with their units', () => {
    const line = formatWeather(weather);
    expect(line).toContain('9.0 °C');
    expect(line).toContain('1001 hPa');
    expect(line).toContain('86 % humidity');
    expect(line).toMatch(/1\.231 kg\/m³ at \d{2}:\d{2}$/);
  });
});

describe('useDebugStore weather', () => {
  beforeEach(() => {
    useDebugStore.setState({ weather: null });
  });

  it('has no weather until the server sends a reading', () => {
    expect(useDebugStore.getState().weather).toBeNull();
  });

  it('keeps the latest reading', () => {
    useDebugStore.getState().setWeather(weather);
    useDebugStore.getState().setWeather({ ...weather, temperature_c: 11.5 });
    expect(useDebugStore.getState().weather?.temperature_c).toBe(11.5);
  });
});
