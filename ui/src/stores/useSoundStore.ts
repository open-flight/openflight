import { create } from 'zustand';

export const SOUNDS_STORAGE_KEY = 'openflight.sounds';

/** On unless the user turned the sounds off on this device. */
function readStoredSoundsEnabled(): boolean {
  if (typeof window === 'undefined') {
    return true;
  }

  try {
    return window.localStorage.getItem(SOUNDS_STORAGE_KEY) !== 'off';
  } catch {
    return true;
  }
}

interface SoundState {
  /** The shot and ready tones play. Kept per device, like the theme. */
  soundsEnabled: boolean;
  /**
   * The browser holds audio back until the page is tapped or clicked. Set by
   * `utils/audioCue` from the audio context's state; false until it has looked.
   */
  audioLocked: boolean;
  setSoundsEnabled: (soundsEnabled: boolean) => void;
  setAudioLocked: (audioLocked: boolean) => void;
}

/** Whether to say that a tap is needed: only when there is a sound to miss. */
export const selectSoundHintVisible = (state: SoundState) => state.soundsEnabled && state.audioLocked;

export const useSoundStore = create<SoundState>((set) => ({
  soundsEnabled: readStoredSoundsEnabled(),
  audioLocked: false,
  setSoundsEnabled: (soundsEnabled) => {
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(SOUNDS_STORAGE_KEY, soundsEnabled ? 'on' : 'off');
      } catch {
        // Storage can be unavailable; the choice still holds for this session.
      }
    }
    set({ soundsEnabled });
  },
  setAudioLocked: (audioLocked) => set({ audioLocked }),
}));
