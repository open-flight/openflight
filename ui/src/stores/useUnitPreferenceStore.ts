import { create } from 'zustand';
import { isUnitSystem, type UnitSystem } from '../utils/units';

const STORAGE_KEY = 'openflight.unit-system';
const FALLBACK_UNIT_SYSTEM: UnitSystem = 'imperial';

/** The units picked in this browser's menu, or null when nobody has. */
function readStoredUnitSystem(): UnitSystem | null {
  if (typeof window === 'undefined') {
    return null;
  }

  const storedValue = window.localStorage.getItem(STORAGE_KEY);
  return isUnitSystem(storedValue) ? storedValue : null;
}

interface UnitPreferenceState {
  unitSystem: UnitSystem;
  setUnitSystem: (unitSystem: UnitSystem) => void;
  /**
   * Use the server's default (`--units`) on a screen where nobody has picked
   * units. It is not stored, so a later start with other units still applies.
   */
  applyDefaultUnitSystem: (unitSystem: unknown) => void;
}

export const useUnitPreferenceStore = create<UnitPreferenceState>((set) => ({
  unitSystem: readStoredUnitSystem() ?? FALLBACK_UNIT_SYSTEM,
  setUnitSystem: (unitSystem) => {
    if (typeof window !== 'undefined') {
      window.localStorage.setItem(STORAGE_KEY, unitSystem);
    }

    set({ unitSystem });
  },
  applyDefaultUnitSystem: (unitSystem) => {
    if (isUnitSystem(unitSystem) && readStoredUnitSystem() === null) {
      set({ unitSystem });
    }
  },
}));
