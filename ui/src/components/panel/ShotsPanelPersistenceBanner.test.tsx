import { describe, expect, it, vi } from 'vitest';
import { renderToString } from 'react-dom/server';
import type { Shot } from '../../types/shot';
import { ShotsPanel } from './ShotsPanel';

// The panel renders under renderToString, where zustand v5 reads the store's
// initial state (not setState updates). Mock the store module so the banner
// branch can be exercised for both persistence states.
const { mockStore } = vi.hoisted(() => ({
  mockStore: { persistenceError: null as string | null },
}));

vi.mock('../../stores/useValidationStore', () => ({
  getEmptyValidationEntry: () => ({ comparatorDevice: '', comparatorSpeed: '', notes: '' }),
  useValidationStore: () => ({
    entries: {
      '2026-08-19T10:00:00Z': { comparatorDevice: '', comparatorSpeed: '92', notes: '' },
    },
    persistenceError: mockStore.persistenceError,
    updateEntry: () => {},
    removeEntry: () => {},
    clearEntries: () => {},
    retryPersistence: () => {},
  }),
}));

function makeShot(): Shot {
  return {
    ball_speed_mph: 92,
    club_speed_mph: 68,
    smash_factor: 1.35,
    estimated_carry_yards: 210,
    carry_range: [205, 215],
    club: 'driver',
    profile_id: 'james',
    profile_name: 'James',
    timestamp: '2026-08-19T10:00:00Z',
    peak_magnitude: 100,
    launch_angle_vertical: 13.4,
    launch_angle_horizontal: null,
    launch_angle_confidence: 0.8,
    angle_source: 'radar',
    club_angle_deg: null,
    club_path_deg: null,
    spin_axis_deg: null,
    spin_rpm: 2650,
    spin_confidence: 0.9,
    spin_quality: 'high',
    spin_source: 'measured',
    spin_method: null,
    carry_spin_adjusted: null,
  };
}

const render = (shots: Shot[] = [makeShot()]) =>
  renderToString(
    <ShotsPanel
      shots={shots}
      profileId="james"
      profileName="James"
      onDeleteShot={() => {}}
      onReplayShot={() => {}}
    />
  ).replace(/<!-- -->/g, '');

describe('ShotsPanel persistence banner', () => {
  it('warns and offers a retry when a save failed', () => {
    mockStore.persistenceError = 'quota exceeded';
    const html = render();

    expect(html).toContain('role="alert"');
    expect(html).toContain('quota exceeded');
    expect(html).toContain('shots-panel__persistence-retry');
    expect(html).toContain('Retry save');
  });

  it('keeps the warning and retry visible in the empty state', () => {
    // The last shot was deleted but its validation entry could not be
    // removed: the empty state must still show the failure and the retry.
    mockStore.persistenceError = 'quota exceeded';
    const html = render([]);

    expect(html).toContain('panel__body--empty');
    expect(html).toContain('role="alert"');
    expect(html).toContain('quota exceeded');
    expect(html).toContain('shots-panel__persistence-retry');
    expect(html).toContain('Retry save');
  });

  it('stays quiet when persistence is healthy', () => {
    mockStore.persistenceError = null;

    expect(render()).not.toContain('shots-panel__persistence');
  });
});
