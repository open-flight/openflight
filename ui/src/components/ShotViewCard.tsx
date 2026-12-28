import { useMemo, type ReactNode } from 'react';
import type { DebugShotLog, ShotView, ShotViewClubAgreement, ShotViewPoint } from '../types/socket';
import { InfoButton } from './InfoButton';
import { SHOT_VIEW_TOPIC } from './debugInfoTopics';
import { IWR6843_SHORT_NAME } from './radarNames';
import { buildShotViewChart, CHART_HEIGHT, CHART_WIDTH, type ShotViewChart } from './shotViewChart';

// The dump viewer's colours, so a shot reads the same here and there.
const COLOR = {
  target: '#adb5bd',
  club: '#69db7c',
  ball: '#339af0',
  board: '#ff6b6b',
  fired: '#ff6b6b',
  freeze: '#ffd43b',
  tee: '#ffffff',
  band: 'rgba(255,105,180,0.16)',
  ring: '#0e1116',
};

type Marker = 'circle' | 'ring' | 'cross' | 'diamond';

function MarkerShape({
  marker,
  x,
  y,
  color,
  swatch = false,
}: {
  marker: Marker;
  x: number;
  y: number;
  color: string;
  /** Drawn in the legend's small swatch rather than on the map. */
  swatch?: boolean;
}) {
  // Open marks get a dark halo under them: grey on the map's yellow end is otherwise lost.
  if (marker === 'ring') {
    return (
      <>
        <circle cx={x} cy={y} r={3.2} fill="none" stroke={COLOR.ring} strokeWidth={3} strokeOpacity={0.55} />
        <circle cx={x} cy={y} r={3.2} fill="none" stroke={color} strokeWidth={1.3} />
      </>
    );
  }
  if (marker === 'cross') {
    const d = `M${x - 3} ${y - 3}L${x + 3} ${y + 3}M${x - 3} ${y + 3}L${x + 3} ${y - 3}`;
    return (
      <>
        <path d={d} stroke={COLOR.ring} strokeWidth={3} strokeOpacity={0.55} />
        <path d={d} stroke={color} strokeWidth={1.3} />
      </>
    );
  }
  if (marker === 'diamond') {
    // On the map it is wider than a track point, so it still shows when the replay's point lies on it.
    const half = swatch ? 5 : 7;
    return (
      <path
        d={`M${x} ${y - half}L${x + half} ${y}L${x} ${y + half}L${x - half} ${y}Z`}
        fill="none"
        stroke={color}
        strokeWidth={2}
      />
    );
  }
  // A dark ring keeps a filled point readable on the bright end of the map.
  return <circle cx={x} cy={y} r={3.4} fill={color} stroke={COLOR.ring} strokeWidth={1} />;
}

interface Series {
  key: string;
  label: string;
  color: string;
  marker: Marker;
  joined: boolean;
  points: ShotViewPoint[];
}

interface Rule {
  key: string;
  label: string;
  color: string;
  dash?: string;
  /** A horizontal rule at a time, or a vertical one at a range bin. */
  at: { timeMs: number } | { rangeBin: number };
}

function known(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function pointList(points: ShotViewPoint[] | undefined): ShotViewPoint[] {
  return Array.isArray(points) ? points.filter((point) => known(point?.t_ms) && known(point?.range_bin)) : [];
}

/** What the firmware replay found, then what the board itself recorded. */
function seriesOf(view: ShotView): Series[] {
  const replay = view.replay?.ok ? view.replay : null;
  const timestamps = view.timestamps_ms;
  const boardPoints = (view.board?.points ?? [])
    .filter((point) => known(timestamps[point.frame]) && known(point.range_bin))
    .map((point) => ({ t_ms: timestamps[point.frame], range_bin: point.range_bin }));
  const all: Series[] = [
    {
      key: 'targets',
      label: 'targets',
      color: COLOR.target,
      marker: 'ring',
      joined: false,
      points: pointList(replay?.targets),
    },
    {
      key: 'club',
      label: 'club track',
      color: COLOR.club,
      marker: 'circle',
      joined: true,
      points: pointList(replay?.club_points),
    },
    {
      key: 'ball',
      label: 'ball track',
      color: COLOR.ball,
      marker: 'circle',
      joined: true,
      points: pointList(replay?.ball_points),
    },
    {
      key: 'ball_dropped',
      label: 'ball dropped',
      color: COLOR.ball,
      marker: 'cross',
      joined: false,
      points: pointList(replay?.ball_dropped),
    },
    {
      key: 'board_points',
      label: 'board club points (fire record)',
      color: COLOR.board,
      marker: 'diamond',
      joined: false,
      points: boardPoints,
    },
  ];
  return all.filter((series) => series.points.length > 0);
}

function rulesOf(view: ShotView): Rule[] {
  const replay = view.replay?.ok ? view.replay : null;
  const timestamps = view.timestamps_ms;
  const frameTime = (frame: number | null | undefined) => (known(frame) ? timestamps[frame] : undefined);
  const rules: Rule[] = [];
  if (known(view.tee_bin)) {
    rules.push({ key: 'tee', label: 'tee', color: COLOR.tee, dash: '5 4', at: { rangeBin: view.tee_bin } });
  }
  if (known(replay?.aim_bin) && replay.aim_bin !== view.tee_bin) {
    rules.push({ key: 'aim', label: 'C aim', color: COLOR.ball, dash: '5 4', at: { rangeBin: replay.aim_bin } });
  }
  if (known(replay?.fired_ms)) {
    rules.push({ key: 'fired', label: 'C trigger fired', color: COLOR.fired, at: { timeMs: replay.fired_ms } });
  }
  if (known(replay?.impact_ms)) {
    rules.push({
      key: 'impact',
      label: 'C impact (fit)',
      color: COLOR.freeze,
      dash: '6 3',
      at: { timeMs: replay.impact_ms },
    });
  }
  const boardFired = frameTime(view.board?.fire_frame);
  if (known(boardFired)) {
    rules.push({
      key: 'board_fired',
      label: 'board fired',
      color: COLOR.fired,
      dash: '2 3',
      at: { timeMs: boardFired },
    });
  }
  const froze = frameTime(view.freeze_frame);
  if (known(froze)) {
    rules.push({ key: 'freeze', label: 'board froze its ring', color: COLOR.freeze, at: { timeMs: froze } });
  }
  return rules;
}

/**
 * A track as the runs it is drawn in. The club track is dropped and acquired
 * again within one capture, often on something else, and each point says
 * which acquisition it belongs to: a line from one to the next would draw a
 * path nothing took.
 */
function runsOf(points: ShotViewPoint[]): ShotViewPoint[][] {
  const runs: ShotViewPoint[][] = [];
  points.forEach((point, index) => {
    if (index === 0 || point.segment !== points[index - 1].segment) runs.push([]);
    runs[runs.length - 1].push(point);
  });
  return runs;
}

/** The replay checked against the board's own club points, for this shot. */
function agreementText({ board_points: total, matched, frame_shift: shift }: ShotViewClubAgreement): string {
  if (matched === 0) {
    return `Check: the replay’s club track goes through none of the board’s ${total} club points. On this shot the replay is not what the board did: go by the red diamonds.`;
  }
  const apart =
    shift === -1
      ? ' They agree one frame earlier than the board’s record places them, so the diamonds are drawn one frame later than the line.'
      : '';
  return matched === total
    ? `Check: the replay’s club track goes through all ${total} of the board’s own club points, so up to the fire the replay did what the board did.${apart}`
    : `Check: the replay’s club track goes through ${matched} of the board’s ${total} club points.${apart}`;
}

function describe(series: Series, point: ShotViewPoint, binWidthM: number): string {
  return `${series.label}: ${(point.range_bin * binWidthM).toFixed(2)} m at ${point.t_ms.toFixed(1)} ms`;
}

function Chart({
  view,
  chart,
  series,
  rules,
}: {
  view: ShotView;
  chart: ShotViewChart;
  series: Series[];
  rules: Rule[];
}) {
  const { plot, x, y } = chart;
  const band = view.replay?.ok ? view.replay.band : null;
  const summary = [
    `${view.n_frames} frames`,
    ...series.map((entry) => `${entry.label} ${entry.points.length} points`),
  ].join(', ');
  return (
    <svg
      className="shot-view__chart"
      viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
      role="img"
      aria-label={`Range over time map of the last shot: ${summary}`}
    >
      <rect x={plot.left} y={plot.top} width={plot.width} height={plot.height} fill={COLOR.ring} />
      <g shapeRendering="crispEdges" data-layer="map">
        {chart.heat.map((path) => (
          <path key={path.level} d={path.d} fill={path.color} />
        ))}
      </g>
      <g className="shot-view__axis">
        {chart.xTicks.map((tick) => (
          <g key={`x${tick.label}`}>
            <line x1={tick.position} x2={tick.position} y1={plot.top + plot.height} y2={plot.top + plot.height + 4} />
            <text x={tick.position} y={plot.top + plot.height + 15} textAnchor="middle" fontSize={11}>
              {tick.label}
            </text>
          </g>
        ))}
        {chart.yTicks.map((tick) => (
          <g key={`y${tick.label}`}>
            <line x1={plot.left - 4} x2={plot.left} y1={tick.position} y2={tick.position} />
            <text x={plot.left - 7} y={tick.position + 4} textAnchor="end" fontSize={11}>
              {tick.label}
            </text>
          </g>
        ))}
        <text x={plot.left + plot.width / 2} y={CHART_HEIGHT - 4} textAnchor="middle" fontSize={11}>
          range (m)
        </text>
        <text
          x={12}
          y={plot.top + plot.height / 2}
          textAnchor="middle"
          fontSize={11}
          transform={`rotate(-90 12 ${plot.top + plot.height / 2})`}
        >
          time (ms)
        </text>
      </g>
      {Array.isArray(band) && known(band[0]) && known(band[1]) ? (
        <rect
          data-rule="band"
          x={x(band[0])}
          y={plot.top}
          width={x(band[1]) - x(band[0])}
          height={plot.height}
          fill={COLOR.band}
        />
      ) : null}
      <g data-layer="rules" strokeWidth={1.5} fill="none">
        {rules.map((rule) =>
          'timeMs' in rule.at ? (
            <line
              key={rule.key}
              data-rule={rule.key}
              x1={plot.left}
              x2={plot.left + plot.width}
              y1={y(rule.at.timeMs)}
              y2={y(rule.at.timeMs)}
              stroke={rule.color}
              strokeDasharray={rule.dash}
            />
          ) : (
            <line
              key={rule.key}
              data-rule={rule.key}
              x1={x(rule.at.rangeBin)}
              x2={x(rule.at.rangeBin)}
              y1={plot.top}
              y2={plot.top + plot.height}
              stroke={rule.color}
              strokeDasharray={rule.dash}
            />
          )
        )}
      </g>
      {series.map((entry) => (
        <g key={entry.key} data-series={entry.key}>
          {entry.joined
            ? runsOf(entry.points)
                .filter((run) => run.length > 1)
                .map((run, index) => (
                  <polyline
                    key={`run${index}`}
                    points={run
                      .map((point) => `${x(point.range_bin).toFixed(1)},${y(point.t_ms).toFixed(1)}`)
                      .join(' ')}
                    fill="none"
                    stroke={entry.color}
                    strokeWidth={2}
                  />
                ))
            : null}
          {entry.points.map((point, index) => (
            <g key={index}>
              <title>{describe(entry, point, view.bin_width_m)}</title>
              <MarkerShape marker={entry.marker} x={x(point.range_bin)} y={y(point.t_ms)} color={entry.color} />
            </g>
          ))}
        </g>
      ))}
    </svg>
  );
}

function Swatch({ children }: { children: ReactNode }) {
  return (
    <svg className="shot-view__swatch" viewBox="0 0 22 12" aria-hidden="true">
      {children}
    </svg>
  );
}

function Legend({
  view,
  chart,
  series,
  rules,
}: {
  view: ShotView;
  chart: ShotViewChart;
  series: Series[];
  rules: Rule[];
}) {
  const band = view.replay?.ok ? view.replay.band : null;
  return (
    <ul className="shot-view__legend">
      <li>
        <span
          className="shot-view__scale"
          style={{ background: `linear-gradient(to right, ${chart.heat.map((path) => path.color).join(', ')})` }}
          aria-hidden="true"
        />
        moving energy {chart.dbRange[0].toFixed(0)} to {chart.dbRange[1].toFixed(0)} dB
      </li>
      {series.map((entry) => (
        <li key={entry.key} data-legend={entry.key}>
          <Swatch>
            {entry.joined ? <line x1={1} x2={21} y1={6} y2={6} stroke={entry.color} strokeWidth={2} /> : null}
            <MarkerShape marker={entry.marker} x={11} y={6} color={entry.color} swatch />
          </Swatch>
          {entry.label} <span className="shot-view__count">{entry.points.length}</span>
          {entry.joined && runsOf(entry.points).length > 1 ? (
            <span className="shot-view__count">in {runsOf(entry.points).length} runs</span>
          ) : null}
        </li>
      ))}
      {rules.map((rule) => (
        <li key={rule.key} data-legend={rule.key}>
          <Swatch>
            <line x1={1} x2={21} y1={6} y2={6} stroke={rule.color} strokeWidth={2} strokeDasharray={rule.dash} />
          </Swatch>
          {rule.label}
          {'timeMs' in rule.at ? <span className="shot-view__count">{rule.at.timeMs.toFixed(1)} ms</span> : null}
        </li>
      ))}
      {Array.isArray(band) ? (
        <li data-legend="band">
          <Swatch>
            <rect x={1} y={1} width={20} height={10} fill="rgba(255,105,180,0.5)" />
          </Swatch>
          C tee band
        </li>
      ) : null}
    </ul>
  );
}

/** Where each thing on the map comes from, in words: the board's record and the replay are not the same. */
function Sources({ view }: { view: ShotView }) {
  const { board, replay, club_agreement: agreement } = view;
  const status = replay?.ok && replay.status ? Object.entries(replay.status) : [];
  return (
    <>
      <p className="debug-panel__hint" data-source="board">
        {board
          ? `Board’s own record: fired on ${board.source ?? 'unknown'}${board.cause ? ` (${board.cause})` : ''}` +
            `${known(board.dest_bin) ? `, aimed at bin ${board.dest_bin}` : ''}, ${board.points.length} club points kept.`
          : 'The dump holds no fire record from the board, so everything drawn on the map is the replay.'}
      </p>
      <p className="debug-panel__hint" data-source="replay">
        {replay?.ok
          ? 'Targets, club track and ball track are the firmware’s C code replayed on this dump (“C”), as the dump viewer does. The replay starts cold, so it can differ from what the board did.'
          : `The firmware replay did not run here, so only the map and the board’s record are drawn: ${replay?.error ?? 'no reason given'}`}
      </p>
      {agreement && agreement.board_points > 0 ? (
        <p
          className="debug-panel__hint"
          data-source="agreement"
          data-agreement={
            agreement.matched === 0 ? 'none' : agreement.matched === agreement.board_points ? 'all' : 'part'
          }
        >
          {agreementText(agreement)}
        </p>
      ) : null}
      {replay?.ok && !known(replay.fired_ms) ? (
        <p className="debug-panel__hint" data-source="no-replay-fire">
          The replayed trigger did not fire on this dump, so no “C trigger fired” line is drawn.
        </p>
      ) : null}
      {status.length > 0 ? (
        <details className="shot-view__status">
          <summary>Firmware status lines</summary>
          <dl>
            {status.map(([name, line]) => (
              <div key={name}>
                <dt>{name.replace('_', ' ')}</dt>
                <dd>{line}</dd>
              </div>
            ))}
          </dl>
        </details>
      ) : null}
    </>
  );
}

function ShotViewBody({ view }: { view: ShotView }) {
  const chart = useMemo(() => buildShotViewChart(view), [view]);
  const series = useMemo(() => seriesOf(view), [view]);
  const rules = useMemo(() => rulesOf(view), [view]);
  if (!chart) return <p className="debug-panel__empty">The picture came without a map.</p>;
  return (
    <>
      <Chart view={view} chart={chart} series={series} rules={rules} />
      <Legend view={view} chart={chart} series={series} rules={rules} />
      <Sources view={view} />
    </>
  );
}

/**
 * The debug panel's picture of the last shot: the IWR6843's range x time map
 * as the dump viewer draws it, with what the firmware made of it. The server
 * builds it from the shot's saved dump after the shot is out
 * (iwr6843/shot_view.py) and sends it on `debug_shot_view`, so it exists only
 * when the ring was read back (--debug).
 */
export function ShotViewCard({ log }: { log: DebugShotLog | null }) {
  if (!log) return null;
  const status = log.shot_view;
  const view = status?.state === 'ready' ? status.view : undefined;
  return (
    <div className="debug-panel__section">
      <div className="debug-panel__section-header">
        <h4>Last shot on the {IWR6843_SHORT_NAME}</h4>
        <InfoButton topic={SHOT_VIEW_TOPIC} />
      </div>
      {view && status?.recording ? (
        <p className="debug-panel__hint" data-source="recording">
          Mock mode: this is the recording {status.recording}, not the simulated shot.
        </p>
      ) : null}
      {view ? (
        <ShotViewBody view={view} />
      ) : (
        <p className="debug-panel__empty" data-shot-view={status?.state ?? 'none'}>
          {status?.state === 'pending'
            ? 'Drawing the shot…'
            : status?.state === 'error'
              ? `The shot could not be drawn: ${status.error ?? 'no reason given'}`
              : `No radar picture for this shot. It is drawn from the ${IWR6843_SHORT_NAME}’s saved dump: start with --iwr6843 and --debug.`}
        </p>
      )}
    </div>
  );
}
