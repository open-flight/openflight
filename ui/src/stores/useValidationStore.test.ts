import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const STORAGE_KEY = 'openflight-validation-entries';
const TIMESTAMP = '2026-08-19T10:00:00Z';

function installBrowser(
  initial: Record<string, string> = {},
  options: { failWrites?: boolean } = {}
) {
  const store = { ...initial };
  const localStorage = {
    getItem: (key: string) => store[key] ?? null,
    setItem: (key: string, value: string) => {
      if (options.failWrites) {
        throw new Error('quota exceeded');
      }
      store[key] = value;
    },
  };
  vi.stubGlobal('localStorage', localStorage);
  vi.stubGlobal('window', { localStorage });
  return store;
}

async function loadStore() {
  const module = await import('./useValidationStore');
  return module.useValidationStore;
}

describe('useValidationStore persistence', () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('saves updates and keeps the error state clear', async () => {
    const browser = installBrowser();
    const useValidationStore = await loadStore();

    useValidationStore.getState().updateEntry(TIMESTAMP, { comparatorSpeed: '92' });

    const state = useValidationStore.getState();
    expect(state.persistenceError).toBeNull();
    expect(state.entries[TIMESTAMP].comparatorSpeed).toBe('92');
    expect(JSON.parse(browser[STORAGE_KEY])[TIMESTAMP].comparatorSpeed).toBe('92');
  });

  it('keeps in-memory updates but surfaces a failed write', async () => {
    installBrowser({}, { failWrites: true });
    const useValidationStore = await loadStore();

    useValidationStore.getState().updateEntry(TIMESTAMP, { notes: 'felt soft' });

    const state = useValidationStore.getState();
    // The editor still shows the change (this session), and the failure is
    // exposed so the UI can warn that it was NOT saved.
    expect(state.entries[TIMESTAMP].notes).toBe('felt soft');
    expect(state.persistenceError).toContain('quota exceeded');
  });

  it('surfaces a failed removal too', async () => {
    installBrowser(
      {
        [STORAGE_KEY]: JSON.stringify({
          [TIMESTAMP]: { comparatorDevice: '', comparatorSpeed: '92', notes: '' },
        }),
      },
      { failWrites: true }
    );
    const useValidationStore = await loadStore();

    useValidationStore.getState().removeEntry(TIMESTAMP);

    const state = useValidationStore.getState();
    expect(state.entries[TIMESTAMP]).toBeUndefined();
    expect(state.persistenceError).toContain('quota exceeded');
  });

  it('surfaces a failed clear', async () => {
    installBrowser({ [STORAGE_KEY]: '{}' }, { failWrites: true });
    const useValidationStore = await loadStore();

    useValidationStore.getState().clearEntries();

    const state = useValidationStore.getState();
    expect(state.entries).toEqual({});
    expect(state.persistenceError).toContain('quota exceeded');
  });

  it('clears the error when a retry succeeds after storage frees up', async () => {
    let fail = true;
    const browser: Record<string, string> = {};
    const localStorage = {
      getItem: (key: string) => browser[key] ?? null,
      setItem: (key: string, value: string) => {
        if (fail) {
          throw new Error('quota exceeded');
        }
        browser[key] = value;
      },
    };
    vi.stubGlobal('localStorage', localStorage);
    vi.stubGlobal('window', { localStorage });
    const useValidationStore = await loadStore();

    useValidationStore.getState().updateEntry(TIMESTAMP, { comparatorSpeed: '92' });
    expect(useValidationStore.getState().persistenceError).toContain('quota exceeded');

    fail = false;
    useValidationStore.getState().retryPersistence();

    const state = useValidationStore.getState();
    expect(state.persistenceError).toBeNull();
    expect(JSON.parse(browser[STORAGE_KEY])[TIMESTAMP].comparatorSpeed).toBe('92');
  });

  it('starts with no persistence error', async () => {
    installBrowser();
    const useValidationStore = await loadStore();

    expect(useValidationStore.getState().persistenceError).toBeNull();
  });
});
