import { useSoundStore } from '../stores/useSoundStore';

let audioContext: AudioContext | null = null;

declare global {
  interface Window {
    webkitAudioContext?: typeof AudioContext;
  }
}

/**
 * A cue that could not start within this long is dropped. A browser that holds
 * audio back keeps `resume()` pending until the page is tapped, and a "ready"
 * tone heard then would be about a capture that ended long before.
 */
const STALE_CUE_MS = 1000;

const READY_CUE_HZ = 587.33;
const READY_PIP_S = 0.14;
const READY_PIP_GAP_S = 0.1;

function getAudioContext(): AudioContext | null {
  if (typeof window === 'undefined') return null;

  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextClass) return null;

  if (!audioContext) {
    const context = new AudioContextClass();
    const reportLocked = () => useSoundStore.getState().setAudioLocked(context.state !== 'running');
    context.onstatechange = reportLocked;
    reportLocked();
    audioContext = context;
  }
  return audioContext;
}

/**
 * Create the audio context so its state is known before the first cue: a
 * browser that wants a tap first leaves it suspended, and the UI says so
 * (`SoundHint`).
 */
export function prepareAudioCue() {
  getAudioContext();
}

export function unlockAudioCue() {
  const context = getAudioContext();
  if (context && context.state !== 'running') {
    void context.resume();
  }
}

/** Run `play` on a running context, when the sounds are on. */
function withRunningContext(play: (context: AudioContext) => void) {
  if (!useSoundStore.getState().soundsEnabled) return;

  const context = getAudioContext();
  if (!context) return;

  if (context.state === 'running') {
    play(context);
    return;
  }

  const requestedAt = Date.now();
  void context.resume().then(() => {
    if (context.state === 'running' && Date.now() - requestedAt < STALE_CUE_MS) {
      play(context);
    }
  });
}

function playPip(context: AudioContext, startAt: number, frequencyHz: number, lengthS: number) {
  const oscillator = context.createOscillator();
  const gain = context.createGain();

  oscillator.type = 'sine';
  oscillator.frequency.setValueAtTime(frequencyHz, startAt);

  gain.gain.setValueAtTime(0.0001, startAt);
  gain.gain.exponentialRampToValueAtTime(0.85, startAt + 0.015);
  gain.gain.exponentialRampToValueAtTime(0.0001, startAt + lengthS);

  oscillator.connect(gain);
  gain.connect(context.destination);
  oscillator.start(startAt);
  oscillator.stop(startAt + lengthS + 0.02);
}

/** A shot arrived: one short chirp that steps up (880 to 1175 Hz). */
export function playSwingCapturedCue() {
  withRunningContext((context) => {
    const oscillator = context.createOscillator();
    const gain = context.createGain();
    const now = context.currentTime;

    oscillator.type = 'sine';
    oscillator.frequency.setValueAtTime(880, now);
    oscillator.frequency.setValueAtTime(1175, now + 0.07);

    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.85, now + 0.015);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.18);

    oscillator.connect(gain);
    gain.connect(context.destination);
    oscillator.start(now);
    oscillator.stop(now + 0.2);
  });
}

/**
 * The radar is armed again (#474): two even pips, lower than the shot chirp
 * and twice as long, so the two are told apart without looking.
 */
export function playReadyCue() {
  withRunningContext((context) => {
    const now = context.currentTime;
    playPip(context, now, READY_CUE_HZ, READY_PIP_S);
    playPip(context, now + READY_PIP_S + READY_PIP_GAP_S, READY_CUE_HZ, READY_PIP_S);
  });
}
