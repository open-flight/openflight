import { create } from 'zustand';

export interface ValidationEntry {
  comparatorDevice: string;
  comparatorSpeed: string;
  notes: string;
}

interface ValidationState {
  entries: Record<string, ValidationEntry>;
  /** Non-null when the last localStorage write or removal failed. */
  persistenceError: string | null;
  updateEntry: (timestamp: string, patch: Partial<ValidationEntry>) => void;
  removeEntry: (timestamp: string) => void;
  clearEntries: () => void;
  /** Re-attempts the pending save after the user freed up storage. */
  retryPersistence: () => void;
}

const STORAGE_KEY = 'openflight-validation-entries';

const emptyEntry: ValidationEntry = {
  comparatorDevice: '',
  comparatorSpeed: '',
  notes: '',
};

function loadEntries(): Record<string, ValidationEntry> {
  if (typeof window === 'undefined') return {};

  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function saveEntries(entries: Record<string, ValidationEntry>): string | null {
  if (typeof window === 'undefined') return null;

  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(entries));
    return null;
  } catch (error) {
    // Storage can be unavailable (private mode, quota). Entries still apply
    // for this session, but the failure must reach the UI: otherwise the
    // editor shows changes that were never saved, and a reload silently
    // loses them.
    return error instanceof Error ? error.message : String(error);
  }
}

export function getEmptyValidationEntry(): ValidationEntry {
  return { ...emptyEntry };
}

export const useValidationStore = create<ValidationState>((set, get) => ({
  entries: loadEntries(),
  persistenceError: null,
  updateEntry: (timestamp, patch) =>
    set((state) => {
      const updated = {
        ...state.entries,
        [timestamp]: {
          ...(state.entries[timestamp] ?? emptyEntry),
          ...patch,
        },
      };
      return { entries: updated, persistenceError: saveEntries(updated) };
    }),
  removeEntry: (timestamp) =>
    set((state) => {
      const updated = { ...state.entries };
      delete updated[timestamp];
      return { entries: updated, persistenceError: saveEntries(updated) };
    }),
  clearEntries: () => {
    set({ entries: {}, persistenceError: saveEntries({}) });
  },
  retryPersistence: () => {
    set({ persistenceError: saveEntries(get().entries) });
  },
}));
