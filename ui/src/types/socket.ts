export interface DebugReading {
  speed: number;
  direction: 'inbound' | 'outbound' | 'unknown';
  magnitude: number | null;
  timestamp: string;
}

export type SimState = 'connected' | 'connecting' | 'reconnecting' | 'disabled' | 'stopped' | 'error';

export interface SimStatus {
  target: string;
  state: SimState;
  host?: string;
  port?: number;
  message?: string;
  attempt?: number;
  next_retry_in_s?: number;
}

export interface SimShotInfo {
  target: string;
  shot_number: number;
  fields: string[];
  values: Record<string, number | null>;
  provenance: Record<string, 'measured' | 'estimated'>;
}

export interface SwingSpeedEvent {
  peak_speed_mph: number;
  timestamp: string;
  duration_ms: number;
  reading_count: number;
  trigger_speed_mph: number;
  peak_magnitude: number | null;
  profile_id?: string;
  profile_name?: string;
  unit: string;
  mode: 'swing-speed';
}

export interface RadarConfig {
  min_speed: number;
  max_speed: number;
  min_magnitude: number;
  transmit_power: number;
}

export type ShotDiagnosticState = 'ok' | 'warn' | 'bad' | 'unknown';

/** One row of the debug panel's "Last shot" block (debug_diagnostics.py). */
export interface ShotDiagnosticRow {
  key: string;
  label: string;
  state: ShotDiagnosticState;
  /** The row's verdict in a word or two; null when nothing is known. */
  summary: string | null;
  detail: string | null;
}

export interface ShotDiagnostics {
  rows: ShotDiagnosticRow[];
  /** The raw numbers behind the rows, for the debug log. */
  values?: Record<string, number | string | boolean | null>;
}

export interface DebugShotLog {
  type: 'shot';
  timestamp: string;
  radar: {
    ball_speed_mph: number;
    club_speed_mph: number | null;
    smash_factor: number | null;
    peak_magnitude: number;
  };
  camera: {
    launch_angle_vertical: number;
    launch_angle_horizontal: number;
    launch_angle_confidence: number;
    positions_tracked: number;
    launch_detected: boolean;
  } | null;
  club: string;
  /** Absent from a server older than the "Last shot" block. */
  diagnostics?: ShotDiagnostics | null;
  /**
   * The radar's picture of the shot. `debug_shot` says only whether one is
   * coming (pending) or not (none); `debug_shot_view` then fills it in.
   */
  shot_view?: ShotViewStatus | null;
}

/** A point on the range x time map: when, and at which (fractional) range bin. */
export interface ShotViewPoint {
  t_ms: number;
  range_bin: number;
  /** Club points only: the dump frame, and which acquisition of the track the point belongs to. */
  frame?: number;
  segment?: number;
}

/** The replay's club track checked against the board's own club points. */
export interface ShotViewClubAgreement {
  board_points: number;
  /** How many of them the replay's club track also took. */
  matched: number;
  /** -1 when they agree one frame earlier than the board's record places them. */
  frame_shift: number;
}

/** What the board itself recorded about its fire (the dump's fire record). */
export interface ShotViewBoard {
  source: string | null;
  cause: string | null;
  dest_bin: number | null;
  tee_bin: number | null;
  band: [number, number] | null;
  /** The dump frame the board fired on. */
  fire_frame: number | null;
  impact_ms: number | null;
  /** The club points the board tracked before the fire, by dump frame. */
  points: { frame: number; range_bin: number }[];
}

/** The firmware's C code run again over the dump, as the dump viewer does. */
export interface ShotViewReplay {
  ok: boolean;
  /** Why it could not run (no C compiler, no firmware folder). */
  error?: string;
  targets?: ShotViewPoint[];
  club_points?: ShotViewPoint[];
  ball_points?: ShotViewPoint[];
  ball_dropped?: ShotViewPoint[];
  fired_ms?: number | null;
  impact_ms?: number | null;
  band?: [number, number] | null;
  aim_bin?: number | null;
  /** The firmware's own one-line verdicts at the end of the replay. */
  status?: Record<string, string>;
}

/** One capture as the debug panel draws it (iwr6843/shot_view.py). */
export interface ShotView {
  n_frames: number;
  /** Each frame's time, one per map row. */
  timestamps_ms: number[];
  /** The global range bin of every row's first column. */
  bin0: number;
  bin_width_m: number;
  /** Moving energy in dB, [frame][bin]; null where nothing was stored. */
  mti_db: (number | null)[][];
  db_range: [number, number] | null;
  /** The frame the board froze its ring on. */
  freeze_frame: number | null;
  tee_bin: number | null;
  board: ShotViewBoard | null;
  replay: ShotViewReplay;
  /** Null without a fire record or a replay to compare. */
  club_agreement?: ShotViewClubAgreement | null;
}

export interface ShotViewStatus {
  state: 'pending' | 'none' | 'ready' | 'error';
  view?: ShotView;
  error?: string;
  /** Mock mode only: the recorded dump drawn in place of the simulated shot. */
  recording?: string;
}

/** `debug_shot_view`: the picture for the `debug_shot` with this timestamp. */
export interface DebugShotViewMessage extends ShotViewStatus {
  timestamp: string;
}
