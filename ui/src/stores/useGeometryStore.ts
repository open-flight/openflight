import { create } from 'zustand';

/** Per-setup IWR6843 geometry, in metres, as the server is using it now. */
export interface Iwr6843Geometry {
  available: boolean;
  tee_m?: number;
  net_m?: number;
  ball_height_m?: number;
  /** Antenna center above the mat. */
  radar_height_m?: number;
  /** Mat surface above the surface the unit stands on. */
  mat_offset_m?: number;
  /** Camera lens above the mat, when high-speed capture is running. */
  camera_height_m?: number;
}

export type Iwr6843GeometryUpdate = Pick<Iwr6843Geometry, 'tee_m' | 'net_m' | 'ball_height_m' | 'mat_offset_m'>;

interface GeometryState {
  geometry: Iwr6843Geometry;
  error: string | null;
  saving: boolean;
  setGeometry: (geometry: Iwr6843Geometry) => void;
  setError: (error: string | null) => void;
  setSaving: (saving: boolean) => void;
}

export const useGeometryStore = create<GeometryState>((set) => ({
  geometry: { available: false },
  error: null,
  saving: false,
  setGeometry: (geometry) => set({ geometry, error: null, saving: false }),
  setError: (error) => set({ error, saving: false }),
  setSaving: (saving) => set(saving ? { saving, error: null } : { saving }),
}));
