import type { MessageKey } from '../../i18n/en';
import type { Iwr6843Geometry, Iwr6843GeometryUpdate } from '../../stores/useGeometryStore';

/** Golf ball radius (42.67 mm diameter), rounded as in the setup docs. */
export const BALL_RADIUS_M = 0.021;
/** Mat to the bottom of the ball on a typical driver tee: 1.5 in. */
export const DRIVER_TEE_HEIGHT_M = 0.038;
/**
 * From this net distance on the dialog says "No net". The radar samples out to
 * 6 m (4 Msps on a 100 MHz/us chirp) and the net only clips the ball track
 * 0.25 m short of it, so a net this far and no net give the same result.
 */
export const NO_NET_M = 7;
/** The antenna and camera must stay at least this far above the mat (server rule). */
export const MIN_HEIGHT_ABOVE_MAT_M = 0.005;
/** Float error the server accepts at that minimum (_IWR6843_HEIGHT_TOLERANCE_M). */
const HEIGHT_TOLERANCE_M = 1e-9;

/** What the user tapes at the bay, in metres. */
export interface SetupMeasures {
  /** Bottom edge of the radar front to the near side of the ball, along the floor. */
  ballGap: number;
  /** Mat surface above the surface the unit stands on (negative when lower). */
  matOffset: number;
  /** How far the tee lifts the ball off the mat (0 for a ball on the mat). */
  teeHeight: number;
  /** Bottom edge of the radar front to the net. */
  netGap: number;
}

export interface FieldSpec {
  field: keyof SetupMeasures;
  label: MessageKey;
  hint: MessageKey;
  min: number;
  max: number;
  /** Small and large step, in metres, with the label each button shows. */
  steps: readonly [number, number];
  stepLabels: readonly [string, string];
  format: (metres: number) => string;
  /** Offers one tap to a common value; the label may take `{value}`. */
  shortcut?: { label: MessageKey; value: number };
  /** Shown instead of a number once the measure is at its maximum. */
  atMax?: MessageKey;
}

const cm = (m: number) => `${Math.round(m * 100)} cm`;
const mm = (m: number) => `${Math.round(m * 1000)} mm`;

export const GEOMETRY_FIELDS: readonly FieldSpec[] = [
  {
    field: 'ballGap',
    label: 'geometry.ball',
    hint: 'geometry.ballHint',
    min: 0.1,
    max: 4.5,
    steps: [0.01, 0.1],
    stepLabels: ['1 cm', '10 cm'],
    format: cm,
  },
  {
    field: 'matOffset',
    label: 'geometry.mat',
    hint: 'geometry.matHint',
    min: -0.2,
    max: 0.2,
    steps: [0.001, 0.01],
    stepLabels: ['1 mm', '10 mm'],
    format: mm,
  },
  {
    field: 'teeHeight',
    label: 'geometry.teeHeight',
    hint: 'geometry.teeHeightHint',
    min: 0,
    max: 0.1,
    steps: [0.001, 0.01],
    stepLabels: ['1 mm', '10 mm'],
    format: mm,
    shortcut: { label: 'geometry.driverTee', value: DRIVER_TEE_HEIGHT_M },
  },
  {
    field: 'netGap',
    label: 'geometry.net',
    hint: 'geometry.netHint',
    min: 1,
    max: NO_NET_M,
    steps: [0.1, 1],
    stepLabels: ['10 cm', '1 m'],
    format: (m) => `${m.toFixed(1)} m`,
    shortcut: { label: 'geometry.noNet', value: NO_NET_M },
    atMax: 'geometry.noNet',
  },
];

/** A measure as the kiosk shows it; `t` translates the wording at the maximum. */
export function formatMeasure(spec: FieldSpec, metres: number, t: (key: MessageKey) => string): string {
  return spec.atMax && metres >= spec.max ? t(spec.atMax) : spec.format(metres);
}

/** The number a measure carries in the dialog's rows and in the help diagram. */
export function geometryMarker(field: keyof SetupMeasures): number {
  return GEOMETRY_FIELDS.findIndex((spec) => spec.field === field) + 1;
}

/** An edited measure, with the value the dialog showed when the edit began. */
export interface MeasureEdit {
  value: number;
  from: number;
}

export type MeasureEdits = Partial<Record<keyof SetupMeasures, MeasureEdit>>;

/** The edits with one measure changed; it keeps the value it started from. */
export function editMeasure(
  edits: MeasureEdits,
  field: keyof SetupMeasures,
  value: number,
  current: SetupMeasures
): MeasureEdits {
  return { ...edits, [field]: { value, from: edits[field]?.from ?? current[field] } };
}

/** The current measures with the edited ones on top. */
export function editedMeasures(edits: MeasureEdits, current: SetupMeasures): SetupMeasures {
  const measures = { ...current };
  for (const { field } of GEOMETRY_FIELDS) measures[field] = edits[field]?.value ?? current[field];
  return measures;
}

/**
 * The edits without those whose measure another screen changed meanwhile to a
 * different value. Returns the same object when there is no such conflict.
 */
export function withoutConflicts(edits: MeasureEdits, current: SetupMeasures): MeasureEdits {
  const kept: MeasureEdits = {};
  let conflict = false;
  for (const { field } of GEOMETRY_FIELDS) {
    const edit = edits[field];
    if (!edit) continue;
    if (current[field] !== edit.from && current[field] !== edit.value) conflict = true;
    else kept[field] = edit;
  }
  return conflict ? kept : edits;
}

export function stepGeometry(value: number, step: number, spec: Pick<FieldSpec, 'min' | 'max'>): number {
  const next = Math.round((value + step) * 1000) / 1000;
  return Math.min(spec.max, Math.max(spec.min, next));
}

const round = (m: number, places: number) => Math.round(m * 10 ** places) / 10 ** places;

/** Heights above the unit's own surface, which do not change with the mat. */
function unitHeights(geometry: Iwr6843Geometry) {
  const offset = geometry.mat_offset_m ?? 0;
  return {
    radar: (geometry.radar_height_m ?? 0) + offset,
    camera: geometry.camera_height_m == null ? null : geometry.camera_height_m + offset,
  };
}

/** From the edge the distances are taped from to the antenna, as the server has it. */
function frontToAntenna(geometry: Iwr6843Geometry): number {
  return geometry.front_to_antenna_m ?? 0;
}

/** The taped measures that give the server's current geometry. */
export function measuresFromGeometry(geometry: Iwr6843Geometry): SetupMeasures {
  const ballHeight = geometry.ball_height_m ?? BALL_RADIUS_M;
  const vertical = ballHeight - (geometry.radar_height_m ?? 0);
  const tee = geometry.tee_m ?? 1.5;
  const horizontal = Math.sqrt(Math.max(tee * tee - vertical * vertical, 0));
  return {
    ballGap: round(Math.max(horizontal - frontToAntenna(geometry) - BALL_RADIUS_M, 0.1), 2),
    matOffset: round(geometry.mat_offset_m ?? 0, 3),
    teeHeight: round(Math.max(ballHeight - BALL_RADIUS_M, 0), 3),
    // A start-up net past the maximum reads as no net, and steps down from there.
    netGap: round(Math.min(Math.max((geometry.net_m ?? 4.6) - frontToAntenna(geometry), 1), NO_NET_M), 1),
  };
}

/** The geometry the server wants for a set of taped measures. */
export function geometryFromMeasures(
  measures: SetupMeasures,
  geometry: Iwr6843Geometry
): Required<Iwr6843GeometryUpdate> {
  const radarAboveMat = unitHeights(geometry).radar - measures.matOffset;
  const ballHeight = BALL_RADIUS_M + measures.teeHeight;
  const horizontal = frontToAntenna(geometry) + measures.ballGap + BALL_RADIUS_M;
  return {
    tee_m: round(Math.hypot(horizontal, ballHeight - radarAboveMat), 3),
    net_m: round(frontToAntenna(geometry) + measures.netGap, 3),
    ball_height_m: round(ballHeight, 3),
    mat_offset_m: round(measures.matOffset, 3),
  };
}

/** The server's accepted range for each value (IWR6843_GEOMETRY_LIMITS_M in server.py). */
export const SERVER_LIMITS_M: Record<keyof Required<Iwr6843GeometryUpdate>, readonly [number, number]> = {
  tee_m: [0.5, 5],
  net_m: [1, 50],
  ball_height_m: [0, 0.3],
  mat_offset_m: [-0.2, 0.2],
};

export type MeasuresProblem = 'netTooClose' | 'radarBelowMat' | 'outOfRange' | null;

export function measuresProblem(measures: SetupMeasures, geometry: Iwr6843Geometry): MeasuresProblem {
  // The shown gaps are rounded, so they only judge an edited distance; an
  // untouched one is checked on its exact values below.
  const current = measuresFromGeometry(geometry);
  const gapsEdited = measures.netGap !== current.netGap || measures.ballGap !== current.ballGap;
  if (gapsEdited && measures.netGap <= measures.ballGap + 2 * BALL_RADIUS_M) return 'netTooClose';
  const heights = unitHeights(geometry);
  const lowest = heights.camera == null ? heights.radar : Math.min(heights.radar, heights.camera);
  if (lowest - measures.matOffset < MIN_HEIGHT_ABOVE_MAT_M - HEIGHT_TOLERANCE_M) return 'radarBelowMat';
  // Check what the server would end up with: the exact current values, with
  // only the changed ones replaced, so an untouched field never blocks Apply.
  const update = geometryUpdate(measures, geometry);
  const effective = { ...exactGeometry(geometry), ...update };
  // Live limits apply to the values sent; an untouched start-up value stays.
  const outside = (Object.keys(update) as (keyof typeof SERVER_LIMITS_M)[]).some((key) => {
    const [low, high] = SERVER_LIMITS_M[key];
    const value = update[key];
    return value != null && (value < low || value > high);
  });
  if (outside) return 'outOfRange';
  if (effective.net_m <= effective.tee_m) return 'netTooClose';
  return null;
}

/** The server's current values, unrounded. */
function exactGeometry(geometry: Iwr6843Geometry): Required<Iwr6843GeometryUpdate> {
  const fallback = geometryFromMeasures(measuresFromGeometry(geometry), geometry);
  return {
    tee_m: geometry.tee_m ?? fallback.tee_m,
    net_m: geometry.net_m ?? fallback.net_m,
    ball_height_m: geometry.ball_height_m ?? fallback.ball_height_m,
    mat_offset_m: geometry.mat_offset_m ?? fallback.mat_offset_m,
  };
}

/** The values to send for these measures: only those that differ from the server's. */
export function geometryUpdate(measures: SetupMeasures, geometry: Iwr6843Geometry): Iwr6843GeometryUpdate {
  return changedGeometry(
    geometryFromMeasures(measures, geometry),
    geometryFromMeasures(measuresFromGeometry(geometry), geometry)
  );
}

/**
 * Only the values the user changed, so a stale dialog does not overwrite what
 * another screen applied meanwhile.
 */
export function changedGeometry(
  next: Required<Iwr6843GeometryUpdate>,
  baseline: Required<Iwr6843GeometryUpdate>
): Iwr6843GeometryUpdate {
  const update: Iwr6843GeometryUpdate = {};
  for (const key of Object.keys(next) as (keyof typeof next)[]) {
    if (Math.abs(next[key] - baseline[key]) > 0.0005) update[key] = next[key];
  }
  return update;
}
