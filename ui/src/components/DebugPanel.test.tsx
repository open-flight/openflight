import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { TriggerDiagnostic, TriggerStatus } from '../types/shot';
import type { DebugShotLog, RadarConfig } from '../types/socket';
import { DebugPanel } from './DebugPanel';

const radarConfig: RadarConfig = { min_speed: 10, max_speed: 220, min_magnitude: 0, transmit_power: 3 };

const rollingBuffer: TriggerStatus = {
  mode: 'rolling-buffer',
  trigger_type: 'sound',
  radar_connected: true,
  radar_port: '/dev/ttyAMA0',
  triggers_total: 4,
  triggers_accepted: 3,
  triggers_rejected: 1,
  radars: {
    ops243: {
      connected: true,
      port: '/dev/ttyAMA0',
      transmit_power: 3,
      min_magnitude: null,
      pre_trigger_segments: 16,
      pre_trigger_ms: 68.3,
      sample_rate_ksps: 30,
      trigger_source: 'iwr6843',
    },
    iwr6843: {
      enabled: true,
      firmware: '1.0.6',
      self_trigger: true,
      self_trigger_bin: 41,
      self_trigger_snr: 2,
      tee_m: 2,
      ball_snr: null,
      error: null,
    },
  },
};

const shotLog: DebugShotLog = {
  type: 'shot',
  timestamp: '2026-12-25T11:02:03',
  radar: { ball_speed_mph: 96, club_speed_mph: 91.5, smash_factor: 1.05, peak_magnitude: 0 },
  camera: null,
  club: '7-iron',
  diagnostics: {
    rows: [
      {
        key: 'trigger_timing',
        label: 'Trigger timing',
        state: 'bad',
        summary: 'early',
        detail: 'OPS impact 41 ms after the trigger',
      },
    ],
  },
};

const trigger: TriggerDiagnostic = {
  timestamp: '2026-12-25T11:02:03',
  trigger_type: 'sound',
  accepted: true,
  reason: 'accepted',
  response_bytes: 2048,
  total_readings: 12,
  outbound_readings: 8,
  inbound_readings: 4,
  peak_outbound_mph: 96,
  peak_inbound_mph: 0,
  all_outbound_speeds: [],
  all_inbound_speeds: [],
  peak_outbound_magnitude: 0,
  peak_inbound_magnitude: 0,
  latency_ms: 12,
  ball_speed_mph: 96,
  iwr6843: { state: 'rejected', reason: 'onboard verdict invalid' },
};

function render(overrides: Partial<Parameters<typeof DebugPanel>[0]> = {}): string {
  return renderToStaticMarkup(
    <DebugPanel
      enabled
      readings={[]}
      shotLogs={[]}
      radarConfig={radarConfig}
      onChangeFreezeWait={() => {}}
      mockMode={false}
      onToggle={() => {}}
      onUpdateConfig={() => {}}
      onReinitializeRadar={async () => ({ ok: true, message: '' })}
      triggerDiagnostics={[]}
      triggerStatus={rollingBuffer}
      {...overrides}
    />
  );
}

describe('DebugPanel status tab', () => {
  it('shows the latest shot’s diagnostics', () => {
    const older: DebugShotLog = { ...shotLog, club: 'driver', diagnostics: { rows: [] } };
    const html = render({ shotLogs: [older, shotLog] });

    expect(html).toContain('<h4>Last shot</h4>');
    expect(html).toContain('7-iron');
    expect(html).not.toContain('driver');
    expect(html).toContain('data-row="trigger_timing"');
    expect(html).toContain('OPS impact 41 ms after the trigger');
  });

  it('waits for a shot while recording and says so when recording is off', () => {
    expect(render()).toContain('Waiting for a shot…');
    expect(render({ enabled: false })).toContain('Start recording to see each shot');
  });

  it('names the radar each status belongs to', () => {
    const html = render({ triggerDiagnostics: [trigger] });

    expect(html).toContain('<h4>System Status</h4>');
    expect(html).toContain('<span class="system-status__label">OPS243-A radar</span>');
    expect(html).toContain('<span class="system-status__label">OPS243-A triggers</span>');
    expect(html).not.toContain('<span class="system-status__label">Radar</span>');
    expect(html).toContain('<h4>OPS243-A recovery</h4>');
    expect(html).toContain('>Reinitialise OPS243-A<');
    expect(html).toContain('<h4>Last trigger (OPS243-A)</h4>');
    expect(html).toContain('<strong>IWR6843: rejected</strong>');
    expect(html).not.toContain('TI radar:');
  });

  it('says the IWR6843 fires the buffer when the trigger type is still "sound"', () => {
    expect(render()).toContain('<span class="system-status__value">IWR6843 self-trigger</span>');

    const soundOnly: TriggerStatus = { ...rollingBuffer, radars: undefined };
    expect(render({ triggerStatus: soundOnly })).toContain('<span class="system-status__value">sound</span>');
  });

  it('lists the settings in force per radar', () => {
    const html = render();

    expect(html).toContain('<h4>Radar settings in force</h4>');
    expect(html).toContain('<h5 class="radar-settings__name">OPS243-A (speed radar)</h5>');
    expect(html).toContain('<h5 class="radar-settings__name">IWR6843 (TI angle radar)</h5>');
    expect(html).toContain('Level 3 (0 strongest, 7 weakest)');
    expect(html).toContain('2 × noise floor');
  });

  it('renders with a status from a server that sends no radar settings', () => {
    const html = render({ triggerStatus: { ...rollingBuffer, radars: undefined } });

    expect(html).toContain('<h4>Radar settings in force</h4>');
    expect(html).toContain('<dd class="radar-settings__value">—</dd>');
  });

  it('leaves the last shot block out of swing-speed mode', () => {
    const html = render({ triggerStatus: { ...rollingBuffer, mode: 'swing-speed', trigger_type: null } });

    expect(html).not.toContain('<h4>Last shot</h4>');
    expect(html).toContain('<h4>Radar settings in force</h4>');
  });
});

describe('DebugPanel history tab', () => {
  it('says whose triggers they are and names the IWR6843 on each row', () => {
    const html = render({ initialTab: 'history', triggerDiagnostics: [trigger] });

    expect(html).toContain('<h4>Trigger history (OPS243-A)</h4>');
    expect(html).toContain('IWR6843 REJECTED');
  });
});

describe('DebugPanel tuning tab', () => {
  it('names the OPS243-A in the heading and on every slider', () => {
    const html = render({ initialTab: 'tuning' });

    expect(html).toContain('<h4>OPS243-A (speed radar) tuning</h4>');
    for (const label of ['OPS243-A min speed', 'OPS243-A min magnitude', 'OPS243-A TX power']) {
      expect(html).toContain(`<span class="slider-control__label">${label}</span>`);
    }
    for (const old of ['Radar Tuning', '>Min Speed<', '>Min Magnitude<', '>TX Power<']) {
      expect(html).not.toContain(old);
    }
  });

  it('names the OPS243-A on the swing-speed sliders too', () => {
    const html = render({
      initialTab: 'tuning',
      triggerStatus: { ...rollingBuffer, mode: 'swing-speed', trigger_type: null },
    });

    for (const label of ['OPS243-A lower speed', 'OPS243-A upper speed', 'OPS243-A TX power']) {
      expect(html).toContain(`<span class="slider-control__label">${label}</span>`);
    }
    expect(html).not.toContain('raw I/Q buffer');
  });

  it('starts the TX power slider from the level in force', () => {
    const html = render({ initialTab: 'tuning' });

    expect(html).toMatch(/OPS243-A TX power<\/span><span class="slider-control__value">3</);
  });

  it('says what the sliders do not change in rolling-buffer mode, and that the IWR6843 has none', () => {
    const html = render({ initialTab: 'tuning' });

    expect(html).toContain('0 = strongest (most sensitive), 7 = weakest');
    expect(html).toContain('raw I/Q buffer');
    expect(html).toContain('the buffer is not re-armed afterwards');
    expect(html).toContain('The IWR6843 has no controls here');
  });

  it('keeps the mock warning and drops the armed-buffer note in mock mode', () => {
    const html = render({
      initialTab: 'tuning',
      mockMode: true,
      triggerStatus: { ...rollingBuffer, mode: 'mock', trigger_type: null },
    });

    expect(html).toContain('OPS243-A tuning disabled in mock mode');
    expect(html).not.toContain('the buffer is not re-armed afterwards');
  });
});
