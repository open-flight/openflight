import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

class FakeAudioNode {
  connect() {
    return this;
  }
}

class FakeOscillator extends FakeAudioNode {
  type = 'sine';
  frequencies: number[] = [];
  startedAt: number | null = null;
  frequency = {
    setValueAtTime: (value: number) => {
      this.frequencies.push(value);
    },
  };

  start(when: number) {
    this.startedAt = when;
  }

  stop() {}
}

class FakeGain extends FakeAudioNode {
  gain = {
    setValueAtTime() {},
    exponentialRampToValueAtTime() {},
  };
}

class FakeAudioContext {
  currentTime = 0;
  destination = {};
  oscillators: FakeOscillator[] = [];
  onstatechange: (() => void) | null = null;
  resumeCalls = 0;
  /** What `resume()` does: a browser holding audio back leaves it pending. */
  resumeUnlocks = true;
  state: string;

  constructor(state = 'running') {
    this.state = state;
  }

  setState(state: string) {
    this.state = state;
    this.onstatechange?.();
  }

  resume() {
    this.resumeCalls += 1;
    if (!this.resumeUnlocks) {
      return new Promise<void>(() => {});
    }
    this.setState('running');
    return Promise.resolve();
  }

  createOscillator() {
    const oscillator = new FakeOscillator();
    this.oscillators.push(oscillator);
    return oscillator;
  }

  createGain() {
    return new FakeGain();
  }
}

async function load(context: FakeAudioContext) {
  vi.stubGlobal('window', {
    AudioContext: function AudioContext() {
      return context;
    },
  } as unknown as Window & typeof globalThis);
  const audioCue = await import('./audioCue');
  const { useSoundStore } = await import('../stores/useSoundStore');
  return { ...audioCue, useSoundStore };
}

describe('audioCue', () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('plays the shot cue as one chirp that steps up', async () => {
    const context = new FakeAudioContext();
    const { playSwingCapturedCue } = await load(context);

    playSwingCapturedCue();

    expect(context.oscillators).toHaveLength(1);
    expect(context.oscillators[0].frequencies).toEqual([880, 1175]);
    expect(context.oscillators[0].startedAt).toBe(0);
  });

  it('plays the ready cue as two even pips, lower than the shot cue', async () => {
    const context = new FakeAudioContext();
    const { playReadyCue } = await load(context);

    playReadyCue();

    expect(context.oscillators).toHaveLength(2);
    const [first, second] = context.oscillators;
    expect(first.frequencies).toEqual(second.frequencies);
    expect(first.frequencies[0]).toBeLessThan(880);
    expect(first.startedAt).toBe(0);
    // The second pip starts after the first has ended: two sounds, not one.
    expect(second.startedAt).toBeGreaterThan(0.14);
  });

  it('plays neither cue when the sounds are turned off', async () => {
    const context = new FakeAudioContext();
    const { playReadyCue, playSwingCapturedCue, useSoundStore } = await load(context);
    useSoundStore.getState().setSoundsEnabled(false);

    playSwingCapturedCue();
    playReadyCue();

    expect(context.oscillators).toHaveLength(0);

    useSoundStore.getState().setSoundsEnabled(true);
    playReadyCue();
    expect(context.oscillators).toHaveLength(2);
  });

  it('reports audio as locked until the browser lets it run', async () => {
    const context = new FakeAudioContext('suspended');
    const { prepareAudioCue, unlockAudioCue, useSoundStore } = await load(context);
    expect(useSoundStore.getState().audioLocked).toBe(false);

    prepareAudioCue();
    expect(useSoundStore.getState().audioLocked).toBe(true);

    unlockAudioCue();
    expect(context.resumeCalls).toBe(1);
    expect(useSoundStore.getState().audioLocked).toBe(false);

    // Running: nothing left to unlock.
    unlockAudioCue();
    expect(context.resumeCalls).toBe(1);

    // The browser can suspend it again (a sleeping tab); the hint returns.
    context.setState('suspended');
    expect(useSoundStore.getState().audioLocked).toBe(true);
  });

  it('reports audio as unlocked where no tap is needed (the Electron kiosk)', async () => {
    const context = new FakeAudioContext('running');
    const { prepareAudioCue, useSoundStore } = await load(context);

    prepareAudioCue();

    expect(useSoundStore.getState().audioLocked).toBe(false);
  });

  it('plays a cue once a suspended context resumes straight away', async () => {
    const context = new FakeAudioContext('suspended');
    const { playReadyCue } = await load(context);

    playReadyCue();
    expect(context.oscillators).toHaveLength(0);
    await Promise.resolve();

    expect(context.resumeCalls).toBe(1);
    expect(context.oscillators).toHaveLength(2);
  });

  it('drops a cue that could only start long after it was due', async () => {
    vi.useFakeTimers();
    const context = new FakeAudioContext('suspended');
    const resumed: Array<() => void> = [];
    context.resume = () => {
      context.resumeCalls += 1;
      return new Promise<void>((resolve) => {
        resumed.push(resolve);
      });
    };
    const { playReadyCue } = await load(context);

    playReadyCue();
    // The page is tapped ten seconds later: the capture that ended is old news.
    vi.advanceTimersByTime(10_000);
    context.setState('running');
    resumed.forEach((resolve) => resolve());
    await Promise.resolve();

    expect(context.oscillators).toHaveLength(0);
  });
});
