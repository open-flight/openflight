import { create } from 'zustand';
import { isUnitSystem, type UnitSystem } from '../utils/units';

const STORAGE_KEY = 'openflight.unit-system';

function readStoredUnitSystem(): UnitSystem {
  if (typeof window === 'undefined') {
    return 'imperial';
  }

  try {
    const storedValue = window.localStorage.getItem(STORAGE_KEY);
    return isUnitSystem(storedValue) ? storedValue : 'imperial';
  } catch {
    // Storage can be unavailable (private mode, quota); the default still applies.
    return 'imperial';
  }
}

interface UnitPreferenceState {
  unitSystem: UnitSystem;
  setUnitSystem: (unitSystem: UnitSystem) => void;
}

export const useUnitPreferenceStore = create<UnitPreferenceState>((set) => ({
  unitSystem: readStoredUnitSystem(),
  setUnitSystem: (unitSystem) => {
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(STORAGE_KEY, unitSystem);
      } catch {
        // Storage can be unavailable; the preference still applies this session.
      }
    }

    set({ unitSystem });
  },
}));
