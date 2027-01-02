import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const STORAGE_KEY = 'openflight.unit-system';

function installBrowser(initial: Record<string, string> = {}) {
  const store = { ...initial };
  const localStorage = {
    getItem: (key: string) => store[key] ?? null,
    setItem: (key: string, value: string) => {
      store[key] = value;
    },
  };
  vi.stubGlobal('localStorage', localStorage);
  vi.stubGlobal('window', { localStorage });
  return store;
}

async function loadStore() {
  const module = await import('./useUnitPreferenceStore');
  return module.useUnitPreferenceStore;
}

describe('useUnitPreferenceStore', () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('defaults to imperial when nothing is stored', async () => {
    installBrowser();
    const useUnitPreferenceStore = await loadStore();

    expect(useUnitPreferenceStore.getState().unitSystem).toBe('imperial');
  });

  it.each(['imperial', 'metric', 'mphMeters'] as const)('restores the stored %s preset', async (unitSystem) => {
    installBrowser({ [STORAGE_KEY]: unitSystem });
    const useUnitPreferenceStore = await loadStore();

    expect(useUnitPreferenceStore.getState().unitSystem).toBe(unitSystem);
  });

  it.each(['', 'Metric', 'kmh', 'toString'])('falls back to imperial for unknown stored value %j', async (value) => {
    installBrowser({ [STORAGE_KEY]: value });
    const useUnitPreferenceStore = await loadStore();

    expect(useUnitPreferenceStore.getState().unitSystem).toBe('imperial');
  });

  it('persists the mph / m preset', async () => {
    const store = installBrowser();
    const useUnitPreferenceStore = await loadStore();

    useUnitPreferenceStore.getState().setUnitSystem('mphMeters');

    expect(useUnitPreferenceStore.getState().unitSystem).toBe('mphMeters');
    expect(store[STORAGE_KEY]).toBe('mphMeters');
  });

  it('shows the server default without storing it when nobody has picked units', async () => {
    const store = installBrowser();
    const useUnitPreferenceStore = await loadStore();

    useUnitPreferenceStore.getState().applyDefaultUnitSystem('mphMeters');
    expect(useUnitPreferenceStore.getState().unitSystem).toBe('mphMeters');
    expect(store).not.toHaveProperty(STORAGE_KEY);

    // The server was restarted without the option.
    useUnitPreferenceStore.getState().applyDefaultUnitSystem('imperial');
    expect(useUnitPreferenceStore.getState().unitSystem).toBe('imperial');
  });

  it('keeps units stored on this screen over the server default', async () => {
    installBrowser({ [STORAGE_KEY]: 'metric' });
    const useUnitPreferenceStore = await loadStore();

    useUnitPreferenceStore.getState().applyDefaultUnitSystem('mphMeters');

    expect(useUnitPreferenceStore.getState().unitSystem).toBe('metric');
  });

  it('keeps units picked in the menu when the server connects again', async () => {
    installBrowser();
    const useUnitPreferenceStore = await loadStore();

    useUnitPreferenceStore.getState().setUnitSystem('imperial');
    useUnitPreferenceStore.getState().applyDefaultUnitSystem('mphMeters');

    expect(useUnitPreferenceStore.getState().unitSystem).toBe('imperial');
  });

  it.each([undefined, null, '', 'mph-m', 'toString', 3])('ignores an invalid server default %j', async (value) => {
    installBrowser();
    const useUnitPreferenceStore = await loadStore();

    useUnitPreferenceStore.getState().applyDefaultUnitSystem(value);

    expect(useUnitPreferenceStore.getState().unitSystem).toBe('imperial');
  });
});
