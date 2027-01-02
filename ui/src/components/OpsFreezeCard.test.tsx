import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { Iwr6843Settings } from '../types/shot';
import { OpsFreezeCard } from './OpsFreezeCard';

const iwr: Iwr6843Settings = {
  enabled: true,
  firmware: '1.1.0',
  self_trigger: false,
  self_trigger_bin: null,
  self_trigger_snr: null,
  tee_m: 1.79,
  ball_snr: null,
  ops_freeze: 'message',
  ops_freeze_wait: { wait_ms: 8, default_ms: 8, max_ms: 20, starts_ms: 21, ends_ms: 69 },
  error: null,
};

function card(settings: Iwr6843Settings | null, lastImpactMs: number | null = null): string {
  return renderToStaticMarkup(<OpsFreezeCard iwr={settings} lastImpactMs={lastImpactMs} onChangeWait={() => {}} />);
}

describe('OpsFreezeCard', () => {
  it('has a slider from 0 to the longest wait at the wait in force', () => {
    const html = card(iwr);

    const slider = html.match(/<input[^>]*>/)![0];
    for (const attribute of ['type="range"', 'min="0"', 'max="20"', 'value="8"']) expect(slider).toContain(attribute);
    expect(html).toContain('records from about 21 to 69 ms after the OPS243-A triggers');
    expect(html).toContain('no impact time yet');
    expect(html).toContain('--iwr6843-ops-freeze-wait-ms');
  });

  it.each([
    [27, 'impact 27 ms after the trigger, which leaves 42 ms of ball flight.</p>'],
    [37, 'impact 37 ms after the trigger, which leaves 32 ms of ball flight. That is short: try a longer wait.'],
    [15, 'impact 15 ms after the trigger, before this recording starts. Try a shorter wait.'],
    [6, 'impact 6 ms after the trigger, before this recording starts. Try a lower --trigger-speed.'],
    [80, 'impact 80 ms after the trigger, after this recording ends'],
  ])('says where the last shot at %i ms falls in the recording', (impactMs, text) => {
    expect(card(iwr, impactMs)).toContain(text);
  });

  it('shows nothing when the OPS243 does not freeze the IWR on its message', () => {
    expect(card(null)).toBe('');
    expect(card({ ...iwr, enabled: false })).toBe('');
    expect(card({ ...iwr, ops_freeze: 'data', ops_freeze_wait: null })).toBe('');
    expect(card({ ...iwr, ops_freeze: undefined, ops_freeze_wait: undefined })).toBe('');
  });
});
