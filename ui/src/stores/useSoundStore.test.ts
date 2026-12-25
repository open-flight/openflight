import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SOUNDS_STORAGE_KEY } from './useSoundStore';

function installBrowser(initial: Record<string, string> = {}, options: { failWrites?: boolean } = {}) {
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
  vi.stubGlobal('window', { localStorage });
  return store;
}

describe('useSoundStore', () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('has the sounds on by default and remembers turning them off', async () => {
    const store = installBrowser();
    const { useSoundStore } = await import('./useSoundStore');

    expect(useSoundStore.getState().soundsEnabled).toBe(true);

    useSoundStore.getState().setSoundsEnabled(false);

    expect(useSoundStore.getState().soundsEnabled).toBe(false);
    expect(store[SOUNDS_STORAGE_KEY]).toBe('off');
  });

  it('starts with the sounds off when they were turned off before', async () => {
    installBrowser({ [SOUNDS_STORAGE_KEY]: 'off' });
    const { useSoundStore } = await import('./useSoundStore');

    expect(useSoundStore.getState().soundsEnabled).toBe(false);

    useSoundStore.getState().setSoundsEnabled(true);
    expect(useSoundStore.getState().soundsEnabled).toBe(true);
  });

  it('keeps the choice for the session when storage rejects the write', async () => {
    installBrowser({}, { failWrites: true });
    const { useSoundStore } = await import('./useSoundStore');

    expect(() => useSoundStore.getState().setSoundsEnabled(false)).not.toThrow();
    expect(useSoundStore.getState().soundsEnabled).toBe(false);
  });

  it('shows the tap hint only for locked audio with the sounds on', async () => {
    installBrowser();
    const { selectSoundHintVisible, useSoundStore } = await import('./useSoundStore');
    const visible = () => selectSoundHintVisible(useSoundStore.getState());

    // Nothing has looked at the audio state yet.
    expect(visible()).toBe(false);

    useSoundStore.getState().setAudioLocked(true);
    expect(visible()).toBe(true);

    useSoundStore.getState().setSoundsEnabled(false);
    expect(visible()).toBe(false);

    useSoundStore.getState().setSoundsEnabled(true);
    useSoundStore.getState().setAudioLocked(false);
    expect(visible()).toBe(false);
  });
});
