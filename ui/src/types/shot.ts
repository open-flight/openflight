export type SpinQuality = 'high' | 'medium' | 'low' | 'experimental' | 'withheld';

export interface CameraReplay {
  id: string;
  frame_count: number;
  trigger_frame: number;
  playback_fps: number;
  duration_seconds: number;
  display_mirror_horizontal: boolean;
}

export interface Shot {
  mode?: 'rolling-buffer' | 'mock' | 'swing-speed';
  shot_number?: number | null;
  ball_speed_mph: number;
  club_speed_mph: number | null;
  smash_factor: number | null;
  /** The board saw no ball leave the tee and the OPS ball did not fit its club
   * (--iwr6843-no-ball-practice, #425). Not sent to simulators. */
  practice_swing?: boolean;
  estimated_carry_yards: number;
  carry_range: [number, number];
  club: string;
  profile_id?: string;
  profile_name?: string;
  timestamp: string;
  impact_timestamp?: number | null;
  peak_magnitude: number | null;
  // Launch angle data (from K-LD7 radar (deprecated), camera, or estimation)
  launch_angle_vertical: number | null;
  launch_angle_horizontal: number | null;
  launch_angle_confidence: number | null;
  launch_angle_vertical_confidence?: number | null;
  launch_angle_horizontal_confidence?: number | null;
  launch_angle_vertical_source?: string | null;
  launch_angle_horizontal_source?: string | null;
  angle_source: 'radar' | 'camera' | 'estimated' | null;
  club_angle_deg: number | null;
  club_path_deg: number | null;
  experimental_attack_angle_deg?: number | null;
  experimental_attack_angle_status?: string | null;
  experimental_club_path_deg?: number | null;
  experimental_club_path_status?: string | null;
  experimental_fused_attack_angle_deg?: number | null;
  experimental_fused_club_path_deg?: number | null;
  experimental_fused_status?: string | null;
  experimental_fused_attack_angle_confidence?: 'high' | 'medium' | 'low' | 'withheld' | null;
  experimental_fused_club_path_confidence?: 'high' | 'medium' | 'low' | 'withheld' | null;
  experimental_camera_trace_deg?: number | null;
  experimental_aoa_offset_source?: string | null;
  iwr6843_horizontal_deg?: number | null;
  iwr6843_horizontal_confidence?: number | null;
  experimental_camera_horizontal_deg?: number | null;
  experimental_camera_horizontal_confidence?: number | null;
  experimental_camera_horizontal_status?: string | null;
  experimental_camera_iwr_delta_deg?: number | null;
  spin_axis_deg: number | null;
  // Rolling buffer mode spin data
  spin_rpm: number | null;
  spin_confidence: number | null;
  spin_quality: SpinQuality | null;
  spin_source: 'measured' | 'calculated' | null;
  spin_method?: string | null;
  spin_multipath_fade_hz?: number | null;
  carry_spin_adjusted: number | null;
  swing_speed_duration_ms?: number;
  swing_speed_reading_count?: number;
  swing_speed_trigger_mph?: number;
  training_implement?: string;
  training_implement_label?: string;
  camera_replay?: CameraReplay | null;
  // The IWR6843 firmware's own result packet for this shot, when the
  // self-trigger fired and the onboard shot machine reached RESULT.
  iwr6843_onboard?: IWROnboardResult | null;
}

export type IWROnboardVerdict = 'invalid' | 'partial' | 'valid';
export type IWROnboardLabel = 'MEASURED' | 'ESTIMATED' | '-';

export interface IWROnboardMetric {
  value: number | null; // m/s for speeds, degrees for angles, m for range, rpm for spin
  confidence: number;
  label: IWROnboardLabel;
  measured: boolean;
  radial_only: boolean;
  implausible: boolean;
  fallback: boolean;
  usable: boolean;
}

export type IWROnboardMetricName =
  | 'ball_speed'
  | 'vertical_launch'
  | 'horizontal_launch'
  | 'club_speed'
  | 'club_path'
  | 'angle_of_attack'
  | 'spin_rate'
  | 'spin_axis'
  | 'impact_range';

export interface IWROnboardResult {
  version: number;
  shot_id: number;
  verdict: IWROnboardVerdict;
  impact_source: string;
  impact_timestamp_us: number;
  club_points: number;
  ball_points: number;
  smash: number | null;
  quality: string[];
  metrics: Partial<Record<IWROnboardMetricName, IWROnboardMetric>>;
}

/** The firmware ball-placement detector, polled by the server (`iwr_setup`). */
export type IWRSetupState = 'off' | 'building' | 'waiting' | 'candidate' | 'locked' | 'error';
export type IWRSetupLabel = 'too-close' | 'close' | 'ideal' | 'far' | 'too-far';

export interface IWRSetupStatus {
  enabled: boolean;
  state: IWRSetupState;
  follow: boolean;
  bin: number | null;
  /** The radar's range to the ball. */
  range_m: number | null;
  /** The same ball as a tape from the enclosure front, what the placement
   * bands are in; absent from older servers. */
  tape_m?: number | null;
  confidence: number;
  ratio: number;
  reason: string | null;
  label: IWRSetupLabel | null;
  ok: boolean | null;
  move_cm: number | null;
  message: string | null;
  error: string | null;
  timestamp: number;
  /** Where the self-trigger expects the ball (#386); null without the self-trigger. */
  tape_bin?: number | null;
  /** Locked ball minus tape bin; null without a lock. */
  aim_offset_bins?: number | null;
  /** Set when the locked ball is more than a bin off the tape bin. */
  aim_warning?: string | null;
}

export interface SessionStats {
  shot_count: number;
  avg_ball_speed: number;
  max_ball_speed: number;
  min_ball_speed: number;
  std_dev?: number;
  avg_club_speed: number | null;
  avg_smash_factor: number | null;
  avg_carry_est: number;
  // Rolling buffer mode spin stats
  avg_spin_rpm?: number | null;
  spin_detection_rate?: number;
  mode?: 'rolling-buffer';
}

export interface SessionState {
  stats: SessionStats;
  shots: Shot[];
  club?: string;
}

export interface TriggerDiagnostic {
  timestamp: string;
  trigger_type: string;
  accepted: boolean;
  reason: string;
  response_bytes: number;
  total_readings: number;
  outbound_readings: number;
  inbound_readings: number;
  peak_outbound_mph: number;
  peak_inbound_mph: number;
  all_outbound_speeds: number[];
  all_inbound_speeds: number[];
  peak_outbound_magnitude: number;
  peak_inbound_magnitude: number;
  latency_ms: number | null;
  // Present when accepted (shot created):
  ball_speed_mph?: number | null;
  club_speed_mph?: number | null;
  spin_rpm?: number | null;
  carry_yards?: number | null;
  iwr6843?: IWR6843Diagnostic;
}

// no_onboard: the capture arrived (and, with --debug, its readback is saved) but the
// firmware had no onboard result for this shot. Not an error, so no alert.
export type IWR6843DiagnosticState = 'accepted' | 'rejected' | 'no_onboard' | 'error';

export interface IWR6843Diagnostic {
  state: IWR6843DiagnosticState;
  reason: string;
  angle_deg?: number;
}

export interface TriggerDiagnosticUpdate {
  timestamp: string;
  iwr6843: IWR6843Diagnostic;
}

/** OPS243-A (speed radar) settings in force. Null: the kiosk does not know it. */
export interface Ops243Settings {
  connected: boolean;
  port: string | null;
  /** Power level last sent, 0 (strongest) to 7 (weakest). */
  transmit_power: number | null;
  /** Minimum-magnitude filter last sent this run. */
  min_magnitude: number | null;
  /** Rolling buffer split: S#n segments kept from before the trigger. */
  pre_trigger_segments: number | null;
  pre_trigger_ms: number | null;
  sample_rate_ksps: number | null;
  /** What fires the buffer: "sound" or "iwr6843". */
  trigger_source: string | null;
}

/**
 * Which country's radio rules the IWR6843 is set up for (radio_regions.py).
 * The country is the start command's or the Raspberry Pi's Wi-Fi country.
 */
export interface RadioCountry {
  /** ISO 3166-1 alpha-2; null when no country is set. */
  country: string | null;
  name: string | null;
  /** "flag", "wifi" or "none". */
  source: string;
  /** "ok", "unverified", "pending" or "blocked". */
  status: string;
  group: string | null;
  /** Settings profile sent to the board; null when the radar stays off. */
  profile: string | null;
  transmit: boolean;
  /** What to tell the player; null when there is nothing to say. */
  notice: string | null;
  reason: string;
  rules_version: string;
  docs_url?: string | null;
  tx_backoff_db?: number | null;
  /** Whether the board checked the profile; false on firmware before 1.2.0. */
  board_checked?: boolean | null;
}

/** IWR6843 (TI angle radar) settings in force. Set by the start command. */
export interface Iwr6843Settings {
  enabled: boolean;
  firmware: string | null;
  self_trigger: boolean | null;
  /** Range bin the self-trigger watches. */
  self_trigger_bin: number | null;
  /** Self-trigger threshold, times the board's noise floor. */
  self_trigger_snr: number | null;
  /** Tee distance from the enclosure front, as configured. */
  tee_m: number | null;
  /** Ball tracker threshold; null with the IWR enabled means the firmware default. */
  ball_snr: number | null;
  error: string | null;
  /** Absent from a server older than the radio country. */
  radio?: RadioCountry | null;
}

export interface RadarSettings {
  ops243?: Ops243Settings | null;
  iwr6843?: Iwr6843Settings | null;
}

export interface TriggerStatus {
  mode: 'rolling-buffer' | 'mock' | 'swing-speed';
  trigger_type: string | null;
  /** The OPS243-A's link. */
  radar_connected: boolean;
  radar_port: string | null;
  triggers_total: number;
  triggers_accepted: number;
  triggers_rejected: number;
  /** Per-radar settings; absent from a server older than the block. */
  radars?: RadarSettings | null;
}

export interface SwingSpeedStats {
  count: number;
  last_speed_mph: number;
  best_speed_mph: number;
  avg_speed_mph: number;
}

export interface SwingSpeedStatsFilter {
  profileId?: string | null;
  trainingImplement?: string | null;
  club?: string | null;
}

export function isSwingSpeedShot(shot: Shot | null): boolean {
  return shot?.mode === 'swing-speed' || shot?.club === 'Swing Speed';
}

export function getSwingSpeedMph(shot: Shot): number {
  return shot.club_speed_mph ?? shot.ball_speed_mph;
}

export function filterShotsByProfile(shots: Shot[], profileId: string): Shot[] {
  if (!profileId) return [];
  return shots.filter((shot) => shot.profile_id === profileId);
}

export function excludeShotsByProfile(shots: Shot[], profileId: string): Shot[] {
  if (!profileId) return shots;
  return shots.filter((shot) => shot.profile_id !== profileId);
}

function normalizeToken(value: string | null | undefined): string {
  return (value?.trim() || '').toLowerCase();
}

export function filterSwingSpeedShots(shots: Shot[], filter: SwingSpeedStatsFilter = {}): Shot[] {
  const scoped = filter.profileId ? filterShotsByProfile(shots, filter.profileId) : shots;
  const trainingImplement = normalizeToken(filter.trainingImplement);
  const club = normalizeToken(filter.club);

  return scoped.filter((shot) => {
    if (!isSwingSpeedShot(shot)) {
      return false;
    }

    if (trainingImplement) {
      const shotImplement = normalizeToken(shot.training_implement);
      const shotImplementLabel = normalizeToken(shot.training_implement_label);
      const shotClub = normalizeToken(shot.club);

      return (
        shotImplement === trainingImplement ||
        shotImplementLabel === trainingImplement ||
        shotClub === trainingImplement
      );
    }

    if (club && normalizeToken(shot.club) !== club) {
      return false;
    }

    return true;
  });
}

export function computeSwingSpeedStats(shots: Shot[], filter: SwingSpeedStatsFilter = {}): SwingSpeedStats {
  const swingSpeeds = filterSwingSpeedShots(shots, filter).map(getSwingSpeedMph);

  if (swingSpeeds.length === 0) {
    return {
      count: 0,
      last_speed_mph: 0,
      best_speed_mph: 0,
      avg_speed_mph: 0,
    };
  }

  const total = swingSpeeds.reduce((sum, speed) => sum + speed, 0);

  return {
    count: swingSpeeds.length,
    last_speed_mph: swingSpeeds[swingSpeeds.length - 1],
    best_speed_mph: Math.max(...swingSpeeds),
    avg_speed_mph: total / swingSpeeds.length,
  };
}

/**
 * Compute session stats from an array of shots.
 */
export function computeStats(shots: Shot[]): SessionStats {
  if (shots.length === 0) {
    return {
      shot_count: 0,
      avg_ball_speed: 0,
      max_ball_speed: 0,
      min_ball_speed: 0,
      avg_club_speed: null,
      avg_smash_factor: null,
      avg_carry_est: 0,
    };
  }

  const ballSpeeds = shots.map((s) => s.ball_speed_mph);
  const clubSpeeds = shots.map((s) => s.club_speed_mph).filter((v): v is number => v !== null);
  const smashFactors = shots.map((s) => s.smash_factor).filter((v): v is number => v !== null);
  const carries = shots.map((s) => s.estimated_carry_yards);

  const mean = (arr: number[]) => arr.reduce((a, b) => a + b, 0) / arr.length;
  const stdDev = (arr: number[]) => {
    if (arr.length < 2) return 0;
    const m = mean(arr);
    return Math.sqrt(arr.reduce((sum, x) => sum + (x - m) ** 2, 0) / (arr.length - 1));
  };

  return {
    shot_count: shots.length,
    avg_ball_speed: mean(ballSpeeds),
    max_ball_speed: Math.max(...ballSpeeds),
    min_ball_speed: Math.min(...ballSpeeds),
    std_dev: stdDev(ballSpeeds),
    avg_club_speed: clubSpeeds.length > 0 ? mean(clubSpeeds) : null,
    avg_smash_factor: smashFactors.length > 0 ? mean(smashFactors) : null,
    avg_carry_est: mean(carries),
  };
}

/**
 * Get unique clubs from shots array.
 */
export function getUniqueClubs(shots: Shot[]): string[] {
  const clubs = new Set(shots.map((s) => s.club));
  return Array.from(clubs);
}
