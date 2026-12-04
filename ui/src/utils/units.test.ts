import { describe, expect, it } from 'vitest';
import {
  convertDistanceFromYards,
  convertSpeedFromMph,
  formatAltitude,
  formatCarryRange,
  formatDistance,
  formatPressure,
  formatSpeed,
  formatTemperature,
  getDistanceUnit,
  getSpeedUnit,
  getUnitsLabel,
  NO_VALUE,
  isMeasured,
  isUnitSystem,
  UNIT_SYSTEM_IDS,
} from './units';

describe('units helpers', () => {
  it('formats a missing or non-finite value as the no-value mark instead of throwing', () => {
    for (const missing of [null, undefined, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(formatSpeed(missing, 'imperial', 1)).toBe(NO_VALUE);
      expect(formatSpeed(missing, 'metric', 1)).toBe(NO_VALUE);
      expect(formatDistance(missing, 'imperial', 0)).toBe(NO_VALUE);
      expect(formatDistance(missing, 'metric', 0)).toBe(NO_VALUE);
    }
    expect(NO_VALUE).toBe('—');
  });

  it('preserves imperial speed values', () => {
    expect(convertSpeedFromMph(150, 'imperial')).toBe(150);
    expect(formatSpeed(150, 'imperial', 1)).toBe('150.0');
    expect(getSpeedUnit('imperial')).toBe('mph');
  });

  it('converts mph to km/h with stable rounding', () => {
    expect(convertSpeedFromMph(100, 'metric')).toBeCloseTo(160.934, 3);
    expect(formatSpeed(100, 'metric', 1)).toBe('160.9');
    expect(getSpeedUnit('metric')).toBe('km/h');
  });

  it('preserves imperial distance values', () => {
    expect(convertDistanceFromYards(250, 'imperial')).toBe(250);
    expect(formatDistance(250, 'imperial', 0)).toBe('250');
    expect(getDistanceUnit('imperial')).toBe('yds');
  });

  it('converts yards to meters with stable rounding', () => {
    expect(convertDistanceFromYards(100, 'metric')).toBeCloseTo(91.44, 2);
    expect(formatDistance(100, 'metric', 0)).toBe('91');
    expect(getDistanceUnit('metric')).toBe('m');
  });

  it('joins speed and distance units for chrome labels', () => {
    expect(getUnitsLabel('imperial')).toBe('mph / yds');
    expect(getUnitsLabel('metric')).toBe('km/h / m');
    expect(getUnitsLabel('mphMeters')).toBe('mph / m');
  });

  it('keeps mph but converts carry to meters for the mph / m preset', () => {
    expect(convertSpeedFromMph(150, 'mphMeters')).toBe(150);
    expect(formatSpeed(150, 'mphMeters', 1)).toBe('150.0');
    expect(getSpeedUnit('mphMeters')).toBe('mph');
    expect(convertDistanceFromYards(100, 'mphMeters')).toBeCloseTo(91.44, 2);
    expect(formatDistance(100, 'mphMeters', 0)).toBe('91');
    expect(getDistanceUnit('mphMeters')).toBe('m');
    expect(formatCarryRange([200, 220], 'mphMeters')).toBe('183-201 m');
  });

  it('lists the unit presets in menu order', () => {
    expect(UNIT_SYSTEM_IDS).toEqual(['imperial', 'metric', 'mphMeters']);
  });

  it('recognises only known unit presets', () => {
    for (const id of UNIT_SYSTEM_IDS) {
      expect(isUnitSystem(id)).toBe(true);
    }
    for (const value of [null, undefined, '', 'Metric', 'mph-meters', 'toString', '__proto__', 1]) {
      expect(isUnitSystem(value)).toBe(false);
    }
  });

  it('formats carry ranges in the selected unit system', () => {
    expect(formatCarryRange([200, 220], 'imperial')).toBe('200-220 yds');
    expect(formatCarryRange([200, 220], 'metric')).toBe('183-201 m');
  });
});

describe('isMeasured (the one missing-value rule)', () => {
  it('is true only for a finite number', () => {
    expect([0, -1.5, 120].map(isMeasured)).toEqual([true, true, true]);
    expect(
      [null, undefined, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, '12', true].map(isMeasured)
    ).toEqual([false, false, false, false, false, false, false]);
  });
});

describe('air formatters', () => {
  it('formats temperature in the user units', () => {
    expect(formatTemperature(15, 'imperial')).toBe('59.0 °F');
    expect(formatTemperature(15, 'metric')).toBe('15.0 °C');
    expect(formatTemperature(-10, 'imperial')).toBe('14.0 °F');
  });

  it('formats station pressure as inHg or hPa', () => {
    expect(formatPressure(1013.25, 'imperial')).toBe('29.92 inHg');
    expect(formatPressure(1013.25, 'metric')).toBe('1013 hPa');
  });

  it('formats density altitude as ft or m, signed below sea level', () => {
    expect(formatAltitude(2685, 'imperial')).toBe('2,685 ft');
    expect(formatAltitude(2685, 'metric')).toBe('818 m');
    expect(formatAltitude(-1400, 'imperial')).toBe('-1,400 ft');
  });
});
