import { afterEach, describe, expect, it } from 'vitest';
import { useGeometryStore } from './useGeometryStore';

afterEach(() => {
  useGeometryStore.setState({ synced: false, geometry: { available: false } });
});

describe('useGeometryStore', () => {
  it('drops a geometry broadcast older than the one it has', () => {
    const store = useGeometryStore.getState();
    store.setGeometry({ available: true, revision: 2, net_m: 6 });
    store.setGeometry({ available: true, revision: 1, net_m: 5 });

    expect(useGeometryStore.getState().geometry).toMatchObject({ revision: 2, net_m: 6 });
  });

  it('accepts any revision after a reconnect', () => {
    const store = useGeometryStore.getState();
    store.setGeometry({ available: true, revision: 4, net_m: 6 });
    store.resetRevision();
    store.setGeometry({ available: true, revision: 0, net_m: 4.6 });

    expect(useGeometryStore.getState().geometry).toMatchObject({ revision: 0, net_m: 4.6 });
  });

  it('is out of sync from a reconnect until the server sends its geometry', () => {
    const store = useGeometryStore.getState();
    expect(store.synced).toBe(false);
    store.setGeometry({ available: true, revision: 4 });
    expect(useGeometryStore.getState().synced).toBe(true);
    store.resetRevision();
    expect(useGeometryStore.getState().synced).toBe(false);
    store.setGeometry({ available: true, revision: 0 });
    expect(useGeometryStore.getState().synced).toBe(true);
  });
});
