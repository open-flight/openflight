import { afterEach, describe, expect, it, vi } from 'vitest';
import { socketService } from './socketService';
import { useGeometryStore } from '../stores/useGeometryStore';

const answer = { ok: true, geometry: { available: true, revision: 3 } };

/** Stands in for a connected socket whose server acknowledges every request. */
function connectFakeSocket() {
  const emit = vi.fn((_event: string, _data: unknown, ack: (error: null, result: unknown) => void) =>
    ack(null, answer)
  );
  Object.assign(socketService, { socket: { connected: true, timeout: () => ({ emit }) } });
  return emit;
}

afterEach(() => {
  Object.assign(socketService, { socket: null });
  useGeometryStore.setState({ synced: false, geometry: { available: false } });
});

describe('setIwr6843Geometry', () => {
  it('sends nothing after a reconnect until the server geometry arrives', async () => {
    const emit = connectFakeSocket();
    const store = useGeometryStore.getState();
    store.setGeometry({ available: true, revision: 2 });
    store.resetRevision();

    expect(await socketService.setIwr6843Geometry({ net_m: 6 })).toEqual({ ok: false, error: 'stale' });
    expect(emit).not.toHaveBeenCalled();

    store.setGeometry({ available: true, revision: 2 });

    expect(await socketService.setIwr6843Geometry({ net_m: 6, base_revision: 2 })).toEqual(answer);
    expect(emit).toHaveBeenCalledTimes(1);
  });
});
