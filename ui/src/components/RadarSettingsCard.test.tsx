import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { RadarSettings } from '../types/shot';
import { RadarSettingsCard } from './RadarSettingsCard';

const selfTriggered: RadarSettings = {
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
};

/** The markup of one radar's column, found by its accessible name. */
function radarHtml(html: string, name: string): string {
  const start = html.indexOf(`aria-label="${name}"`);
  expect(start).toBeGreaterThan(-1);
  return html.slice(start, html.indexOf('</section>', start));
}

function setting(html: string, label: string): string {
  const match = html.match(new RegExp(`<dt[^>]*>${label}</dt><dd[^>]*>(.*?)</dd>`));
  expect(match, `setting "${label}"`).not.toBeNull();
  return match![1];
}

describe('RadarSettingsCard', () => {
  it('names each radar and lists its settings under it', () => {
    const html = renderToStaticMarkup(<RadarSettingsCard radars={selfTriggered} />);

    expect(html).toContain('<h4>Radar settings in force</h4>');
    const ops = radarHtml(html, 'OPS243-A (speed radar)');
    expect(ops).toContain('<h5 class="radar-settings__name">OPS243-A (speed radar)</h5>');
    expect(setting(ops, 'Link')).toBe('Connected (/dev/ttyAMA0)');
    expect(setting(ops, 'Buffer fired by')).toBe('IWR6843 self-trigger');
    expect(setting(ops, 'TX power')).toBe('Level 3 (0 strongest, 7 weakest)');
    expect(setting(ops, 'Min magnitude')).toBe('—');
    expect(setting(ops, 'Buffer split')).toBe('S#16: 68.3 ms before the trigger');
    expect(setting(ops, 'Sample rate')).toBe('30 kS/s');

    const iwr = radarHtml(html, 'IWR6843 (TI angle radar)');
    expect(iwr).toContain('<h5 class="radar-settings__name">IWR6843 (TI angle radar)</h5>');
    expect(setting(iwr, 'State')).toBe('Enabled');
    expect(setting(iwr, 'Firmware')).toBe('1.0.6');
    expect(setting(iwr, 'Self-trigger')).toBe('On');
    expect(setting(iwr, 'Trigger SNR')).toBe('2 × noise floor');
    expect(setting(iwr, 'Watches')).toBe('Range bin 41');
    expect(setting(iwr, 'Tee distance')).toBe('2.00 m');
    expect(setting(iwr, 'Ball SNR')).toBe('Firmware default');
  });

  it('keeps the OPS settings out of the IWR column and the other way round', () => {
    const html = renderToStaticMarkup(<RadarSettingsCard radars={selfTriggered} />);

    expect(radarHtml(html, 'OPS243-A (speed radar)')).not.toContain('Trigger SNR');
    expect(radarHtml(html, 'IWR6843 (TI angle radar)')).not.toContain('TX power');
  });

  it('shows a dash for everything the server did not send', () => {
    for (const radars of [undefined, null, {}, { ops243: null, iwr6843: null }]) {
      const html = renderToStaticMarkup(<RadarSettingsCard radars={radars} />);

      const ops = radarHtml(html, 'OPS243-A (speed radar)');
      for (const label of ['Link', 'Buffer fired by', 'TX power', 'Min magnitude', 'Buffer split', 'Sample rate']) {
        expect(setting(ops, label)).toBe('—');
      }
      const iwr = radarHtml(html, 'IWR6843 (TI angle radar)');
      for (const label of ['State', 'Firmware', 'Self-trigger', 'Trigger SNR', 'Watches', 'Tee distance', 'Ball SNR']) {
        expect(setting(iwr, label)).toBe('—');
      }
    }
  });

  it('says when the IWR6843 is not enabled or failed to start', () => {
    const off: RadarSettings = {
      iwr6843: { ...selfTriggered.iwr6843!, enabled: false, firmware: null, self_trigger: null, ball_snr: null },
    };
    const failed: RadarSettings = { iwr6843: { ...off.iwr6843!, error: 'no CLI port' } };

    const offHtml = radarHtml(renderToStaticMarkup(<RadarSettingsCard radars={off} />), 'IWR6843 (TI angle radar)');
    expect(setting(offHtml, 'State')).toBe('Not enabled');
    expect(setting(offHtml, 'Self-trigger')).toBe('—');
    expect(setting(offHtml, 'Ball SNR')).toBe('—');
    const failedHtml = radarHtml(
      renderToStaticMarkup(<RadarSettingsCard radars={failed} />),
      'IWR6843 (TI angle radar)'
    );
    expect(setting(failedHtml, 'State')).toBe('Not running: no CLI port');
  });

  it('shows the sound trigger, a disconnected OPS and a self-trigger that is off', () => {
    const radars: RadarSettings = {
      ops243: { ...selfTriggered.ops243!, connected: false, trigger_source: 'sound', min_magnitude: 150 },
      iwr6843: { ...selfTriggered.iwr6843!, self_trigger: false, self_trigger_bin: null, self_trigger_snr: null },
    };
    const html = renderToStaticMarkup(<RadarSettingsCard radars={radars} />);

    const ops = radarHtml(html, 'OPS243-A (speed radar)');
    expect(setting(ops, 'Link')).toBe('Disconnected');
    expect(setting(ops, 'Buffer fired by')).toBe('Sound trigger');
    expect(setting(ops, 'Min magnitude')).toBe('150');
    const iwr = radarHtml(html, 'IWR6843 (TI angle radar)');
    expect(setting(iwr, 'Self-trigger')).toBe('Off');
    expect(setting(iwr, 'Trigger SNR')).toBe('—');
    expect(setting(iwr, 'Watches')).toBe('—');
  });

  it('shows the radio country and settings, and a dash from an older server', () => {
    const radio = {
      country: 'SE',
      name: 'Sweden',
      source: 'wifi',
      status: 'ok',
      group: 'srd_20dbm_10dbm',
      profile: 'wide',
      transmit: true,
      notice: null,
      reason: 'configured for the limits of Sweden; not measured',
      rules_version: '2027-01-02',
      tx_backoff_db: 3,
      board_checked: false,
    };
    const withRadio = { ...selfTriggered, iwr6843: { ...selfTriggered.iwr6843!, radio } };
    const iwr = radarHtml(renderToStaticMarkup(<RadarSettingsCard radars={withRadio} />), 'IWR6843 (TI angle radar)');

    expect(setting(iwr, 'Radio country')).toBe('Sweden (SE), from the Pi&#x27;s Wi-Fi country');
    expect(setting(iwr, 'Radio settings')).toBe('wide, TX back-off 3 dB, not checked by the board; not measured');

    const off = {
      ...selfTriggered,
      iwr6843: {
        ...selfTriggered.iwr6843!,
        enabled: false,
        radio: { ...radio, country: null, name: null, source: 'none', transmit: false, profile: null },
      },
    };
    const offHtml = radarHtml(renderToStaticMarkup(<RadarSettingsCard radars={off} />), 'IWR6843 (TI angle radar)');
    expect(setting(offHtml, 'Radio country')).toBe('Not set');
    expect(setting(offHtml, 'Radio settings')).toBe('Radar off');

    const older = radarHtml(
      renderToStaticMarkup(<RadarSettingsCard radars={selfTriggered} />),
      'IWR6843 (TI angle radar)'
    );
    expect(setting(older, 'Radio country')).toBe('—');
  });

  it('explains which way each sensitivity setting goes', () => {
    const html = renderToStaticMarkup(<RadarSettingsCard radars={selfTriggered} />);

    expect(html).toContain('a lower OPS243-A TX power level number, a lower IWR6843 trigger SNR');
  });

  it('has an info button beside each radar, also when the server sent no settings', () => {
    for (const radars of [selfTriggered, null]) {
      const html = renderToStaticMarkup(<RadarSettingsCard radars={radars} />);

      expect(radarHtml(html, 'OPS243-A (speed radar)')).toContain(
        'aria-label="How it works: OPS243-A (speed radar) settings"'
      );
      expect(radarHtml(html, 'IWR6843 (TI angle radar)')).toContain(
        'aria-label="How it works: IWR6843 (TI angle radar) settings"'
      );
    }
  });
});
