import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useUnitPreferenceStore } from '../stores/useUnitPreferenceStore';
import { socketService } from './socketService';

const handlers = vi.hoisted(() => new Map<string, (data: unknown) => void>());

vi.mock('socket.io-client', () => ({
  io: () => ({
    on: (event: string, handler: (data: unknown) => void) => handlers.set(event, handler),
    emit: vi.fn(),
    close: vi.fn(),
  }),
}));

describe('socketService session_state', () => {
  beforeEach(() => {
    vi.spyOn(console, 'log').mockImplementation(() => {});
    useUnitPreferenceStore.setState({ unitSystem: 'imperial' });
    socketService.connect();
  });

  it("applies the server's default units, and leaves them on a refresh without them", () => {
    const sessionState = { stats: {}, shots: [], club: 'driver' };

    handlers.get('session_state')?.({ ...sessionState, default_unit_system: 'mphMeters' });
    expect(useUnitPreferenceStore.getState().unitSystem).toBe('mphMeters');

    handlers.get('session_state')?.(sessionState);
    expect(useUnitPreferenceStore.getState().unitSystem).toBe('mphMeters');
  });
});
