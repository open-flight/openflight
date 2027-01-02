import type { Iwr6843Settings } from '../types/shot';
import { SliderControl } from './SliderControl';
import { IWR6843_SHORT_NAME, OPS243_SHORT_NAME } from './radarNames';

interface OpsFreezeCardProps {
  iwr: Iwr6843Settings | null | undefined;
  /** When impact came on the last shot, in ms after the OPS243 triggered. */
  lastImpactMs: number | null;
  onChangeWait: (waitMs: number) => void;
}

/**
 * Ball flight the launch angle needs. On 21 good captures (2027-01-02) angles
 * started to drift below 32 ms; 35 leaves room for the estimated times here.
 */
const ENOUGH_BALL_FLIGHT_MS = 35;

function finite(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function lastShotText(impactMs: number | null, waitMs: number, startsMs: number, endsMs: number): string {
  if (impactMs === null) return 'Last shot: no impact time yet.';
  const impact = `Last shot: impact ${impactMs.toFixed(0)} ms after the trigger`;
  // Without any wait the recording still starts this late; only an earlier trigger helps then.
  if (impactMs < startsMs - waitMs) {
    return `${impact}, before this recording starts. Try a lower --trigger-speed.`;
  }
  if (impactMs < startsMs) return `${impact}, before this recording starts. Try a shorter wait.`;
  if (impactMs > endsMs) return `${impact}, after this recording ends.`;
  const flightMs = endsMs - impactMs;
  const advice = flightMs < ENOUGH_BALL_FLIGHT_MS ? ' That is short: try a longer wait.' : '';
  return `${impact}, which leaves ${flightMs.toFixed(0)} ms of ball flight.${advice}`;
}

/**
 * --iwr6843-ops-freeze message: how long the Pi waits after the OPS243's
 * trigger message before it freezes the IWR6843. Nothing in any other mode.
 */
export function OpsFreezeCard({ iwr, lastImpactMs, onChangeWait }: OpsFreezeCardProps) {
  const wait = iwr?.enabled ? iwr.ops_freeze_wait : null;
  if (!wait) return null;

  return (
    <div className="debug-panel__section">
      <h4>{IWR6843_SHORT_NAME} freeze wait</h4>
      <div className="debug-panel__controls">
        <SliderControl
          label={`Wait after the ${OPS243_SHORT_NAME} triggers`}
          value={wait.wait_ms}
          min={0}
          max={wait.max_ms}
          unit=" ms"
          onChange={onChangeWait}
        />
      </div>
      {finite(wait.starts_ms) && finite(wait.ends_ms) && (
        <>
          <p className="debug-panel__hint">
            Set to {wait.wait_ms} ms: the {IWR6843_SHORT_NAME} records from about {wait.starts_ms.toFixed(0)} to{' '}
            {wait.ends_ms.toFixed(0)} ms after the {OPS243_SHORT_NAME} triggers.
          </p>
          <p className="debug-panel__hint">{lastShotText(lastImpactMs, wait.wait_ms, wait.starts_ms, wait.ends_ms)}</p>
        </>
      )}
      <p className="debug-panel__hint">
        Longer records more ball flight, shorter more of the impact. It counts from the next shot and is lost at
        restart: keep it with <span style={{ whiteSpace: 'nowrap' }}>--iwr6843-ops-freeze-wait-ms</span>. The default is{' '}
        {wait.default_ms} ms.
      </p>
    </div>
  );
}
