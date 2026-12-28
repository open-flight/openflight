import type { DebugShotLog, ShotDiagnosticRow, ShotDiagnosticState } from '../types/socket';
import { InfoButton } from './InfoButton';
import { SHOT_ROW_TOPICS } from './debugInfoTopics';

const DASH = '—';

/** Each state is a mark and a word as well as a colour. */
const STATE_MARKS: Record<ShotDiagnosticState, { icon: string; word: string }> = {
  ok: { icon: '✓', word: 'OK' },
  warn: { icon: '!', word: 'CHECK' },
  bad: { icon: '✕', word: 'BAD' },
  unknown: { icon: '–', word: 'N/A' },
};

function rowState(row: ShotDiagnosticRow): ShotDiagnosticState {
  return row.state in STATE_MARKS ? row.state : 'unknown';
}

function isRow(value: unknown): value is ShotDiagnosticRow {
  return typeof value === 'object' && value !== null && typeof (value as ShotDiagnosticRow).key === 'string';
}

function formatTime(timestamp: string | undefined): string | null {
  if (!timestamp) return null;
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function shotCaption(log: DebugShotLog): string {
  const ballSpeed = log.radar?.ball_speed_mph;
  return [
    formatTime(log.timestamp),
    log.club || null,
    typeof ballSpeed === 'number' ? `ball ${ballSpeed.toFixed(1)} mph` : null,
  ]
    .filter(Boolean)
    .join(' · ');
}

function DiagnosticRow({ row }: { row: ShotDiagnosticRow }) {
  const state = rowState(row);
  const mark = STATE_MARKS[state];
  // A row this UI has no explanation for (a newer server) gets no button.
  const topic = Object.hasOwn(SHOT_ROW_TOPICS, row.key) ? SHOT_ROW_TOPICS[row.key] : null;
  return (
    <li className={`shot-diagnostics__row shot-diagnostics__row--${state}`} data-row={row.key} data-state={state}>
      <span className="shot-diagnostics__label">{row.label || row.key}</span>
      <span className="shot-diagnostics__state">
        <span aria-hidden="true">{mark.icon}</span> {mark.word}
      </span>
      <span className="shot-diagnostics__summary">{row.summary || DASH}</span>
      {row.detail ? <span className="shot-diagnostics__detail">{row.detail}</span> : null}
      {topic ? (
        <span className="shot-diagnostics__info">
          <InfoButton topic={topic} />
        </span>
      ) : null}
    </li>
  );
}

/**
 * The debug panel's "Last shot" block: what the pipeline worked out about the
 * latest shot (trigger timing, the IWR6843's fire rule and ball verdict, the
 * launch angle's source, clipping, smash). The server builds the rows
 * (debug_diagnostics.py) and sends them on `debug_shot`, so they exist only
 * while debug recording is on. Anything missing is a dash.
 */
export function ShotDiagnosticsCard({ log, recording }: { log: DebugShotLog | null; recording: boolean }) {
  const sentRows: unknown = log?.diagnostics?.rows;
  const rows = Array.isArray(sentRows) ? sentRows.filter(isRow) : [];

  return (
    <div className="debug-panel__section">
      <h4>Last shot</h4>
      {!log ? (
        <p className="debug-panel__empty">
          {recording ? 'Waiting for a shot…' : 'Start recording to see each shot’s diagnostics.'}
        </p>
      ) : (
        <>
          <p className="shot-diagnostics__caption">{shotCaption(log) || DASH}</p>
          {rows.length === 0 ? (
            <p className="debug-panel__empty">No diagnostics came with this shot.</p>
          ) : (
            <ul className="shot-diagnostics">
              {rows.map((row) => (
                <DiagnosticRow key={row.key} row={row} />
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
