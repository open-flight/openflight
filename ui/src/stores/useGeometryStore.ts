import { create } from 'zustand';

/** Per-setup IWR6843 geometry, in metres, as the server is using it now. */
export interface Iwr6843Geometry {
  available: boolean;
  /** Increases with each applied update; an older broadcast is dropped. */
  revision?: number;
  /** True once the bay measures were confirmed since OpenFlight started. */
  confirmed?: boolean;
  /** True once the session has a shot; clearing the session unlocks it. */
  locked?: boolean;
  tee_m?: number;
  net_m?: number;
  ball_height_m?: number;
  /** Antenna center above the mat. */
  radar_height_m?: number;
  /** Mat surface above the surface the unit stands on. */
  mat_offset_m?: number;
  /**
   * Horizontal distance from the bottom edge of the radar front, where the
   * distances are taped, to the antenna center. The server works it out from
   * its launch options and the tilt it uses now.
   */
  front_to_antenna_m?: number;
  /** Camera lens above the mat, when high-speed capture is running. */
  camera_height_m?: number;
}

export type Iwr6843GeometryUpdate = Partial<
  Pick<Iwr6843Geometry, 'tee_m' | 'net_m' | 'ball_height_m' | 'mat_offset_m'>
>;

/** An update with the revision it was built on, so the server can refuse a stale one. */
export type Iwr6843GeometryRequest = Iwr6843GeometryUpdate & { base_revision?: number };

/** The server's answer to this client's own Apply. */
export type Iwr6843GeometryResult = { ok: true; geometry: Iwr6843Geometry } | { ok: false; error: string };

interface GeometryState {
  /** False from a (re)connect until the server sends its geometry. */
  synced: boolean;
  /** The latest geometry any client applied; a snapshot, not a save result. */
  geometry: Iwr6843Geometry;
  /** Keeps the newer of the stored and the incoming geometry. */
  setGeometry: (geometry: Iwr6843Geometry) => void;
  /** Accept the next geometry whatever its revision (after a reconnect). */
  resetRevision: () => void;
}

export const useGeometryStore = create<GeometryState>((set) => ({
  synced: false,
  geometry: { available: false },
  setGeometry: (geometry) =>
    set((state) => {
      const current = state.geometry.revision;
      if (current != null && geometry.revision != null && geometry.revision < current) return state;
      return { synced: true, geometry };
    }),
  resetRevision: () => set((state) => ({ synced: false, geometry: { ...state.geometry, revision: undefined } })),
}));
