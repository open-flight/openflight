import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createSpotlightController,
  isFreshShot,
  isSpotlightClosed,
  isSpotlightShowing,
  rememberSpotlightClosed,
  resetSpotlightMemory,
  shouldOpenSpotlight,
} from './useShotSpotlight';

describe('spotlight memory', () => {
  beforeEach(() => {
    resetSpotlightMemory();
  });

  it('remembers the shot whose spotlight was closed', () => {
    expect(isSpotlightClosed('2026-12-25T10:00:00')).toBe(false);
    rememberSpotlightClosed('2026-12-25T10:00:00');
    expect(isSpotlightClosed('2026-12-25T10:00:00')).toBe(true);
  });

  it('lets a newer shot open its own spotlight', () => {
    rememberSpotlightClosed('2026-12-25T10:00:00');
    expect(isSpotlightClosed('2026-12-25T10:00:07')).toBe(false);
  });

  it('never treats "no shot" as closed, and ignores it when remembering', () => {
    rememberSpotlightClosed('2026-12-25T10:00:00');
    rememberSpotlightClosed(null);
    expect(isSpotlightClosed(null)).toBe(false);
    expect(isSpotlightClosed('2026-12-25T10:00:00')).toBe(true);
  });

  it('keeps a closed shot from opening again while it still counts as new', () => {
    const shotKey = '2026-12-25T10:00:00';
    const opensOnReturn = () => shouldOpenSpotlight('sticky', isFreshShot(true, shotKey));

    expect(opensOnReturn()).toBe(true);
    rememberSpotlightClosed(shotKey);
    expect(opensOnReturn()).toBe(false);
    expect(isFreshShot(false, '2026-12-25T10:00:07')).toBe(false);
  });
});

describe('isSpotlightShowing', () => {
  it('shows an open spotlight for the shot it opened for', () => {
    expect(isSpotlightShowing(true, '2026-12-25T10:00:07', '2026-12-25T10:00:07')).toBe(true);
    expect(isSpotlightShowing(false, '2026-12-25T10:00:07', '2026-12-25T10:00:07')).toBe(false);
  });

  it('hides it when that shot is deleted and another one, or none, is on screen', () => {
    expect(isSpotlightShowing(true, '2026-12-25T10:00:07', '2026-12-25T10:00:00')).toBe(false);
    expect(isSpotlightShowing(true, '2026-12-25T10:00:07', null)).toBe(false);
  });
});

describe('shouldOpenSpotlight', () => {
  it('never opens for tiles', () => {
    expect(shouldOpenSpotlight('tiles', true)).toBe(false);
    expect(shouldOpenSpotlight('tiles', false)).toBe(false);
  });

  it('opens timed and sticky only for a new shot', () => {
    expect(shouldOpenSpotlight('timed', true)).toBe(true);
    expect(shouldOpenSpotlight('sticky', true)).toBe(true);
    expect(shouldOpenSpotlight('timed', false)).toBe(false);
    expect(shouldOpenSpotlight('sticky', false)).toBe(false);
  });
});

describe('createSpotlightController', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('timed controller fires hide after durationMs', () => {
    vi.useFakeTimers();
    const hide = vi.fn();
    const { openInitially, start } = createSpotlightController('timed', 5000, true, hide);
    expect(openInitially).toBe(true);
    const stop = start();
    vi.advanceTimersByTime(4999);
    expect(hide).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(hide).toHaveBeenCalledTimes(1);
    stop();
  });

  it('sticky controller never starts a timer', () => {
    vi.useFakeTimers();
    const hide = vi.fn();
    const { start } = createSpotlightController('sticky', 5000, true, hide);
    start();
    vi.advanceTimersByTime(60_000);
    expect(hide).not.toHaveBeenCalled();
  });

  it('keeps mode and duration frozen on the instance', () => {
    vi.useFakeTimers();
    const hide = vi.fn();
    const { openInitially, start } = createSpotlightController('timed', 10000, true, hide);
    expect(openInitially).toBe(true);
    start();
    // A later store change to 5s / sticky is never passed into this instance.
    createSpotlightController('sticky', 5000, true, hide);
    vi.advanceTimersByTime(5000);
    expect(hide).not.toHaveBeenCalled();
    vi.advanceTimersByTime(5000);
    expect(hide).toHaveBeenCalledTimes(1);
  });
});
