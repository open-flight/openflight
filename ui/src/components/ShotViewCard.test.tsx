import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { DebugShotLog, ShotView, ShotViewStatus } from '../types/socket';
import { ShotViewCard } from './ShotViewCard';
import { buildShotViewChart, CHART_HEIGHT, CHART_WIDTH, HEAT_LEVELS, infernoColor } from './shotViewChart';

// Four frames 2 ms apart over bins 40..44; the club comes in, the ball goes out.
const view: ShotView = {
  n_frames: 4,
  timestamps_ms: [0, 2, 4, 6],
  bin0: 40,
  bin_width_m: 0.046875,
  mti_db: [
    [60, 80, 62, null, null],
    [60, 62, 90, 61, null],
    [null, 60, 70, 85, 61],
    [null, null, 60, 62, 88],
  ],
  db_range: [60, 90],
  freeze_frame: 2,
  tee_bin: 42,
  board: {
    source: 'range',
    cause: 'crossing',
    dest_bin: 42,
    tee_bin: 42,
    band: [41, 43],
    fire_frame: 1,
    impact_ms: 2.4,
    points: [
      { frame: 0, range_bin: 41.1 },
      { frame: 1, range_bin: 41.9 },
    ],
  },
  replay: {
    ok: true,
    targets: [
      { t_ms: 0, range_bin: 41 },
      { t_ms: 2, range_bin: 42 },
      { t_ms: 4, range_bin: 43 },
    ],
    club_points: [
      { t_ms: 0, range_bin: 41 },
      { t_ms: 2, range_bin: 42 },
    ],
    ball_points: [
      { t_ms: 4, range_bin: 43 },
      { t_ms: 6, range_bin: 44 },
    ],
    ball_dropped: [{ t_ms: 4, range_bin: 40.5 }],
    fired_ms: 2,
    impact_ms: 2.6,
    band: [41, 43],
    aim_bin: 42,
    status: { club_track: 'clubtrack active=0 why=dropped count=2', ball_track: 'balltrack confirmed=1 count=2' },
  },
};

function shotLog(shotView?: ShotViewStatus | null): DebugShotLog {
  return {
    type: 'shot',
    timestamp: '2026-12-25T11:02:03',
    radar: { ball_speed_mph: 96, club_speed_mph: 80, smash_factor: 1.2, peak_magnitude: 0 },
    camera: null,
    club: '7-iron',
    shot_view: shotView,
  };
}

function render(shotView?: ShotViewStatus | null): string {
  return renderToStaticMarkup(<ShotViewCard log={shotLog(shotView)} />);
}

function count(html: string, pattern: RegExp): number {
  return (html.match(pattern) ?? []).length;
}

function layer(html: string, attribute: string): string {
  const start = html.indexOf(attribute);
  expect(start, attribute).toBeGreaterThan(-1);
  return html.slice(start, html.indexOf('</g></g>', start));
}

describe('buildShotViewChart', () => {
  it('puts range across and time up, a cell centred on its bin', () => {
    const chart = buildShotViewChart(view)!;

    const { plot } = chart;
    expect(chart.x(39.5)).toBeCloseTo(plot.left);
    expect(chart.x(44.5)).toBeCloseTo(plot.left + plot.width);
    expect(chart.x(42)).toBeCloseTo(plot.left + plot.width / 2);
    // Rows are 2 ms apart, so the map spans -1 ms to 7 ms, the later frames higher up.
    expect(chart.y(-1)).toBeCloseTo(plot.top + plot.height);
    expect(chart.y(7)).toBeCloseTo(plot.top);
    expect(chart.y(6)).toBeLessThan(chart.y(0));
    expect(plot.left + plot.width).toBeLessThan(CHART_WIDTH);
    expect(plot.top + plot.height).toBeLessThan(CHART_HEIGHT);
  });

  it('draws every stored cell once, the strongest in the lightest colour, and skips gaps', () => {
    const chart = buildShotViewChart(view)!;

    const cells = chart.heat.reduce((total, path) => total + count(path.d, /M/g), 0);
    expect(cells).toBe(view.mti_db.flat().filter((value) => value !== null).length);
    expect(chart.heat[0]).toMatchObject({ level: 0, color: infernoColor(0) });
    const top = chart.heat[chart.heat.length - 1];
    expect(top).toMatchObject({ level: HEAT_LEVELS - 1, color: infernoColor(1) });
    expect(count(top.d, /M/g)).toBe(1); // the one 90 dB cell
    expect(chart.dbRange).toEqual([60, 90]);
  });

  it('labels the axes in metres and milliseconds', () => {
    const chart = buildShotViewChart(view)!;

    expect(chart.xTicks.map((tick) => tick.label)).toEqual(['2.0']);
    expect(chart.yTicks.map((tick) => tick.label)).toEqual(['0', '5']);
    expect(chart.xTicks[0].position).toBeCloseTo(chart.x(2 / view.bin_width_m), 1);
  });

  it('has nothing to draw for a view without a usable map', () => {
    expect(buildShotViewChart({ ...view, mti_db: [] })).toBeNull();
    expect(buildShotViewChart({ ...view, timestamps_ms: [0, 2] })).toBeNull();
    expect(buildShotViewChart({ ...view, bin_width_m: 0 })).toBeNull();
    expect(buildShotViewChart({ ...view, mti_db: undefined as unknown as ShotView['mti_db'] })).toBeNull();
  });

  it('runs Inferno from near black to pale yellow', () => {
    expect(infernoColor(0)).toBe('rgb(0,0,4)');
    expect(infernoColor(1)).toBe('rgb(252,255,164)');
    expect(infernoColor(-3)).toBe(infernoColor(0));
    expect(infernoColor(9)).toBe(infernoColor(1));
  });
});

describe('ShotViewCard', () => {
  it('shows nothing before the first shot', () => {
    expect(renderToStaticMarkup(<ShotViewCard log={null} />)).toBe('');
  });

  it('says why there is no picture, that one is coming, or that it failed', () => {
    for (const none of [undefined, null, { state: 'none' } as const]) {
      const html = render(none);
      expect(html).toContain('<h4>Last shot on the IWR6843</h4>');
      expect(html).toContain('data-shot-view="none"');
      expect(html).toContain('start with --iwr6843 and --debug');
      expect(html).not.toContain('<svg class="shot-view__chart"');
    }
    expect(render({ state: 'pending' })).toContain('Drawing the shot…');
    expect(render({ state: 'error', error: 'ValueError: not a dump' })).toContain(
      'The shot could not be drawn: ValueError: not a dump'
    );
    // Ready without a view (a newer server): no crash, no picture.
    expect(render({ state: 'ready' })).toContain('data-shot-view="ready"');
  });

  it('draws the map with the firmware’s targets, club and ball over it', () => {
    const html = render({ state: 'ready', view });

    expect(html).toContain(`viewBox="0 0 ${CHART_WIDTH} ${CHART_HEIGHT}"`);
    expect(html).toContain(
      'aria-label="Range over time map of the last shot: 4 frames, targets 3 points, club track 2 points, ' +
        'ball track 2 points, ball dropped 1 points, board club points (fire record) 2 points"'
    );
    // Each open ring is drawn over a dark halo of the same shape.
    expect(count(layer(html, 'data-series="targets"'), /stroke="#adb5bd"/g)).toBe(3);
    expect(count(layer(html, 'data-series="targets"'), /<circle/g)).toBe(6);
    const club = layer(html, 'data-series="club"');
    expect(club).toContain('<polyline');
    expect(club).toContain('stroke="#69db7c"');
    expect(count(club, /<circle/g)).toBe(2);
    expect(layer(html, 'data-series="ball"')).toContain('stroke="#339af0"');
    expect(layer(html, 'data-series="ball_dropped"')).not.toContain('<polyline');
    expect(html).toContain('<title>club track: 1.97 m at 2.0 ms</title>');
    expect(html).toContain('range (m)');
    expect(html).toContain('time (ms)');
  });

  it('keeps the board’s own club points apart from the replay’s, by shape and by name', () => {
    const html = render({ state: 'ready', view });

    const board = layer(html, 'data-series="board_points"');
    expect(count(board, /<path/g)).toBe(2);
    expect(board).toContain('stroke="#ff6b6b"');
    expect(board).not.toContain('<circle');
    expect(html).toContain('<title>board club points (fire record): 1.93 m at 0.0 ms</title>');
    expect(html).toContain('Board’s own record: fired on range (crossing), aimed at bin 42, 2 club points kept.');
    expect(html).toContain('The replay starts cold, so it can differ from what the board did.');
  });

  it('marks the tee, the band, both fires, the freeze and the impact, each named in the legend', () => {
    const html = render({ state: 'ready', view });

    for (const rule of ['tee', 'fired', 'impact', 'board_fired', 'freeze']) {
      expect(html).toContain(`data-rule="${rule}"`);
      expect(html).toContain(`data-legend="${rule}"`);
    }
    expect(html).toContain('data-rule="band"');
    expect(html).toContain('C tee band');
    // The replay aims at the tee here: no second line on top of it.
    expect(html).not.toContain('data-rule="aim"');
    expect(html).toContain('C trigger fired<span class="shot-view__count">2.0 ms</span>');
    expect(html).toContain('board froze its ring<span class="shot-view__count">4.0 ms</span>');
    expect(html).toContain('moving energy 60 to 90 dB');
    expect(html).toContain('ball track <span class="shot-view__count">2</span>');
    expect(html).toContain('<summary>Firmware status lines</summary>');
    expect(html).toContain('clubtrack active=0 why=dropped count=2');
  });

  it('says so when the replayed trigger did not fire, instead of leaving the line out silently', () => {
    const fired = render({ state: 'ready', view });
    const silent = render({ state: 'ready', view: { ...view, replay: { ...view.replay, fired_ms: null } } });

    expect(fired).not.toContain('data-source="no-replay-fire"');
    expect(silent).not.toContain('data-rule="fired"');
    expect(silent).toContain('The replayed trigger did not fire on this dump');
  });

  it('labels a mock picture as a recording, not the simulated shot', () => {
    const html = render({ state: 'ready', view, recording: 'iwr6843_20260809_113546_514_003.l3dump' });

    expect(html).toContain(
      'Mock mode: this is the recording iwr6843_20260809_113546_514_003.l3dump, not the simulated shot.'
    );
    expect(render({ state: 'ready', view })).not.toContain('data-source="recording"');
  });

  it('draws each acquisition of the club track as its own line, never one line from track to track', () => {
    // The club comes in (acquisition 1), then the track is acquired again far out, twice.
    const club_points = [
      { t_ms: 0, range_bin: 40.5, frame: 0, segment: 1 },
      { t_ms: 2, range_bin: 41.5, frame: 1, segment: 1 },
      { t_ms: 4, range_bin: 42.5, frame: 2, segment: 1 },
      { t_ms: 6, range_bin: 44, frame: 3, segment: 2 },
      { t_ms: 6, range_bin: 43, frame: 3, segment: 3 },
    ];
    const html = render({ state: 'ready', view: { ...view, replay: { ...view.replay, club_points } } });

    const club = layer(html, 'data-series="club"');
    // One line, through the three points of the first run; the lone points get a mark and no line.
    expect(count(club, /<polyline/g)).toBe(1);
    expect(count(club.match(/points="([^"]*)"/)![1], / /g)).toBe(2);
    expect(count(club, /<circle/g)).toBe(5);
    expect(html).toContain(
      'club track <span class="shot-view__count">5</span><span class="shot-view__count">in 3 runs</span>'
    );
    // The ball track has no acquisitions to tell apart: one line, no run count.
    expect(count(layer(html, 'data-series="ball"'), /<polyline/g)).toBe(1);
    expect(html).toContain('ball track <span class="shot-view__count">2</span></li>');
  });

  it('says for this shot how far the replay’s club track is what the board did', () => {
    const check = (club_agreement: ShotView['club_agreement']) =>
      render({ state: 'ready', view: { ...view, club_agreement } });

    const all = check({ board_points: 6, matched: 6, frame_shift: 0 });
    expect(all).toContain('data-agreement="all"');
    expect(all).toContain('goes through all 6 of the board’s own club points');
    expect(all).not.toContain('one frame earlier');

    const shifted = check({ board_points: 7, matched: 6, frame_shift: -1 });
    expect(shifted).toContain('data-agreement="part"');
    expect(shifted).toContain('goes through 6 of the board’s 7 club points.');
    expect(shifted).toContain('the diamonds are drawn one frame later than the line');

    const none = check({ board_points: 3, matched: 0, frame_shift: 0 });
    expect(none).toContain('data-agreement="none"');
    expect(none).toContain('goes through none of the board’s 3 club points');
    expect(none).toContain('go by the red diamonds');

    // Nothing to compare: no line at all.
    for (const nothing of [null, undefined, { board_points: 0, matched: 0, frame_shift: 0 }]) {
      expect(check(nothing)).not.toContain('data-source="agreement"');
    }
  });

  it('draws a separate aim line when the replay aims off the tee', () => {
    const html = render({ state: 'ready', view: { ...view, replay: { ...view.replay, aim_bin: 44 } } });

    expect(html).toContain('data-rule="aim"');
    expect(html).toContain('data-legend="aim"');
  });

  it('still draws the map and the board’s record when the replay could not run', () => {
    const html = render({
      state: 'ready',
      view: { ...view, replay: { ok: false, error: 'RuntimeError: no C compiler found' } },
    });

    expect(html).toContain('data-layer="map"');
    expect(html).toContain('data-series="board_points"');
    expect(html).not.toContain('data-series="club"');
    expect(html).not.toContain('data-rule="fired"');
    expect(html).toContain('data-rule="board_fired"');
    expect(html).toContain('The firmware replay did not run here');
    expect(html).toContain('RuntimeError: no C compiler found');
    expect(html).not.toContain('Firmware status lines');
  });

  it('says so when the dump has no fire record', () => {
    const html = render({ state: 'ready', view: { ...view, board: null } });

    expect(html).toContain('The dump holds no fire record from the board');
    expect(html).not.toContain('data-series="board_points"');
    expect(html).not.toContain('data-rule="board_fired"');
    expect(html).toContain('data-series="club"');
  });

  it('does not crash on a view with missing or malformed parts', () => {
    const broken = {
      ...view,
      freeze_frame: 99,
      tee_bin: null,
      board: { ...view.board!, fire_frame: null, points: [{ frame: 50, range_bin: 41 }] },
      replay: { ok: true, club_points: 'x', ball_points: [{ t_ms: null, range_bin: 43 }] },
    } as unknown as ShotView;
    const html = render({ state: 'ready', view: broken });

    expect(html).toContain('data-layer="map"');
    expect(html).not.toContain('data-series=');
    expect(html).not.toContain('data-rule="tee"');
    expect(render({ state: 'ready', view: { ...view, mti_db: [] } })).toContain('The picture came without a map.');
  });
});
