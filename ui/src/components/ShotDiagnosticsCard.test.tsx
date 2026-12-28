import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { DebugShotLog, ShotDiagnosticRow } from '../types/socket';
import { ShotDiagnosticsCard } from './ShotDiagnosticsCard';

const rows: ShotDiagnosticRow[] = [
  {
    key: 'trigger_timing',
    label: 'Trigger timing',
    state: 'bad',
    summary: 'early',
    detail: 'OPS impact 41 ms after the trigger',
  },
  { key: 'fire_rule', label: 'IWR6843 fire rule', state: 'warn', summary: 'leave', detail: 'cause none' },
  { key: 'ball_seen', label: 'IWR6843 ball', state: 'bad', summary: 'no ball seen', detail: 'score 1.4 dB, line none' },
  { key: 'launch_angle', label: 'Launch angle', state: 'warn', summary: 'estimated', detail: 'board verdict invalid' },
  { key: 'board_verdict', label: 'IWR6843 board verdict', state: 'bad', summary: 'invalid', detail: null },
  { key: 'ops_clipping', label: 'OPS243-A clipping', state: 'ok', summary: '1.1%', detail: null },
  { key: 'smash', label: 'Smash', state: 'unknown', summary: null, detail: 'no club speed' },
];

function shotLog(overrides: Partial<DebugShotLog> = {}): DebugShotLog {
  return {
    type: 'shot',
    timestamp: '2026-12-25T11:02:03',
    radar: { ball_speed_mph: 96, club_speed_mph: null, smash_factor: null, peak_magnitude: 0 },
    camera: null,
    club: '7-iron',
    diagnostics: { rows },
    ...overrides,
  };
}

function rowHtml(html: string, key: string): string {
  const start = html.indexOf(`data-row="${key}"`);
  expect(start).toBeGreaterThan(-1);
  return html.slice(start, html.indexOf('</li>', start));
}

describe('ShotDiagnosticsCard', () => {
  it('shows every row with its label, verdict and detail', () => {
    const html = renderToStaticMarkup(<ShotDiagnosticsCard log={shotLog()} recording />);

    expect(html).toContain('<h4>Last shot</h4>');
    expect(html).toContain('11:02:03 · 7-iron · ball 96.0 mph');
    expect((html.match(/data-row="/g) ?? []).length).toBe(7);
    const timing = rowHtml(html, 'trigger_timing');
    expect(timing).toContain('Trigger timing');
    expect(timing).toContain('early');
    expect(timing).toContain('OPS impact 41 ms after the trigger');
    expect(rowHtml(html, 'fire_rule')).toContain('leave');
    expect(rowHtml(html, 'ball_seen')).toContain('no ball seen');
    expect(rowHtml(html, 'launch_angle')).toContain('board verdict invalid');
    expect(rowHtml(html, 'ops_clipping')).toContain('1.1%');
  });

  it('says each state in words and a mark, not only in colour', () => {
    const html = renderToStaticMarkup(<ShotDiagnosticsCard log={shotLog()} recording />);

    const bad = rowHtml(html, 'trigger_timing');
    expect(bad).toContain('data-state="bad"');
    expect(bad).toContain('<span aria-hidden="true">✕</span> BAD');
    const warn = rowHtml(html, 'fire_rule');
    expect(warn).toContain('data-state="warn"');
    expect(warn).toContain('<span aria-hidden="true">!</span> CHECK');
    const ok = rowHtml(html, 'ops_clipping');
    expect(ok).toContain('data-state="ok"');
    expect(ok).toContain('<span aria-hidden="true">✓</span> OK');
    expect(rowHtml(html, 'smash')).toContain('<span aria-hidden="true">–</span> N/A');
  });

  it('renders a missing value as a dash', () => {
    const html = renderToStaticMarkup(<ShotDiagnosticsCard log={shotLog()} recording />);

    const smash = rowHtml(html, 'smash');
    expect(smash).toContain('<span class="shot-diagnostics__summary">—</span>');
    expect(smash).toContain('no club speed');
    expect(rowHtml(html, 'board_verdict')).not.toContain('shot-diagnostics__detail');
  });

  it('waits for a shot, and says when recording is off', () => {
    expect(renderToStaticMarkup(<ShotDiagnosticsCard log={null} recording />)).toContain('Waiting for a shot…');
    expect(renderToStaticMarkup(<ShotDiagnosticsCard log={null} recording={false} />)).toContain(
      'Start recording to see each shot'
    );
  });

  it('does not crash on a shot without diagnostics or with malformed ones', () => {
    for (const diagnostics of [
      undefined,
      null,
      { rows: [] },
      { rows: 'broken' },
      { rows: [null, 3, { label: 'no key' }] },
      {},
    ]) {
      const html = renderToStaticMarkup(
        <ShotDiagnosticsCard log={shotLog({ diagnostics: diagnostics as DebugShotLog['diagnostics'] })} recording />
      );

      expect(html).toContain('No diagnostics came with this shot.');
      expect(html).toContain('7-iron');
    }
  });

  it('treats an unknown state as not known and a bare row as dashes', () => {
    const odd = [{ key: 'new_row', label: '', state: 'purple', summary: undefined, detail: undefined }];
    const html = renderToStaticMarkup(
      <ShotDiagnosticsCard log={shotLog({ diagnostics: { rows: odd as unknown as ShotDiagnosticRow[] } })} recording />
    );

    const row = rowHtml(html, 'new_row');
    expect(row).toContain('data-state="unknown"');
    expect(row).toContain('>new_row<');
    expect(row).toContain('<span class="shot-diagnostics__summary">—</span>');
  });

  it('puts an info button on every row it can explain, and none on a row it cannot', () => {
    const extra = [...rows, { key: 'new_row', label: 'New row', state: 'ok', summary: 'fine', detail: null }];
    const html = renderToStaticMarkup(
      <ShotDiagnosticsCard log={shotLog({ diagnostics: { rows: extra as ShotDiagnosticRow[] } })} recording />
    );

    for (const row of rows) {
      expect(rowHtml(html, row.key)).toContain(`aria-label="How it works: ${row.label}"`);
    }
    expect(rowHtml(html, 'new_row')).not.toContain('info-button');
    // Nothing is loaded until a button is pressed.
    expect(html).not.toContain('<dialog');
    expect(html).not.toContain('<img');
  });

  it('tolerates a shot log with no radar block or timestamp', () => {
    const bare = { type: 'shot', club: '', diagnostics: { rows } } as unknown as DebugShotLog;
    const html = renderToStaticMarkup(<ShotDiagnosticsCard log={bare} recording />);

    expect(html).toContain('<p class="shot-diagnostics__caption">—</p>');
    expect((html.match(/data-row="/g) ?? []).length).toBe(7);
  });
});
