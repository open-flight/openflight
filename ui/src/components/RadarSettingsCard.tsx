import type { Iwr6843Settings, Ops243Settings, RadarSettings } from '../types/shot';
import { InfoButton } from './InfoButton';
import { IWR6843_SETTINGS_TOPIC, OPS243_SETTINGS_TOPIC } from './debugInfoTopics';
import { IWR6843_NAME, OPS243_NAME, TRIGGER_SOURCE_LABELS } from './radarNames';

const DASH = '—';

function known(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function Setting({ label, value }: { label: string; value: string | null }) {
  return (
    <div className="radar-settings__item">
      <dt className="radar-settings__label">{label}</dt>
      <dd className="radar-settings__value">{value ?? DASH}</dd>
    </div>
  );
}

function opsLink(ops: Ops243Settings | null | undefined): string | null {
  if (!ops) return null;
  if (!ops.connected) return 'Disconnected';
  return ops.port ? `Connected (${ops.port})` : 'Connected';
}

function opsBufferSplit(ops: Ops243Settings | null | undefined): string | null {
  if (!known(ops?.pre_trigger_segments)) return null;
  const split = `S#${ops.pre_trigger_segments}`;
  return known(ops.pre_trigger_ms) ? `${split}: ${ops.pre_trigger_ms.toFixed(1)} ms before the trigger` : split;
}

function iwrState(iwr: Iwr6843Settings | null | undefined): string | null {
  if (!iwr) return null;
  if (iwr.enabled) return 'Enabled';
  return iwr.error ? `Not running: ${iwr.error}` : 'Not enabled';
}

function iwrRadioCountry(iwr: Iwr6843Settings | null | undefined): string | null {
  const radio = iwr?.radio;
  if (!radio) return null;
  if (!radio.country) return 'Not set';
  const from = radio.source === 'wifi' ? "the Pi's Wi-Fi country" : 'the start command';
  return `${radio.name ?? radio.country} (${radio.country}), from ${from}`;
}

function iwrRadioSettings(iwr: Iwr6843Settings | null | undefined): string | null {
  const radio = iwr?.radio;
  if (!radio) return null;
  if (!radio.transmit || !radio.profile) return 'Radar off';
  const backoff = known(radio.tx_backoff_db) ? `, TX back-off ${radio.tx_backoff_db} dB` : '';
  const checked = radio.board_checked === false ? ', not checked by the board' : '';
  return `${radio.profile}${backoff}${checked}; not measured`;
}

function iwrSelfTrigger(iwr: Iwr6843Settings | null | undefined): string | null {
  if (!iwr?.enabled || typeof iwr.self_trigger !== 'boolean') return null;
  return iwr.self_trigger ? 'On' : 'Off';
}

function iwrBallSnr(iwr: Iwr6843Settings | null | undefined): string | null {
  if (!iwr?.enabled) return null;
  return known(iwr.ball_snr) ? `${iwr.ball_snr} × noise floor` : 'Firmware default';
}

/**
 * Read-only: the sensitivity settings in force on each radar, named by radar.
 * The values come from the server's `trigger_status` (debug_diagnostics.py);
 * one the kiosk does not know is a dash. The OPS243-A's controls are on the
 * Tuning tab; the IWR6843 has none here, its settings come from the start command.
 */
export function RadarSettingsCard({ radars }: { radars: RadarSettings | null | undefined }) {
  const ops = radars?.ops243;
  const iwr = radars?.iwr6843;

  return (
    <div className="debug-panel__section">
      <h4>Radar settings in force</h4>
      <div className="radar-settings">
        <section className="radar-settings__radar" aria-label={OPS243_NAME}>
          <div className="radar-settings__header">
            <h5 className="radar-settings__name">{OPS243_NAME}</h5>
            <InfoButton topic={OPS243_SETTINGS_TOPIC} />
          </div>
          <dl className="radar-settings__list">
            <Setting label="Link" value={opsLink(ops)} />
            <Setting
              label="Buffer fired by"
              value={ops?.trigger_source ? (TRIGGER_SOURCE_LABELS[ops.trigger_source] ?? ops.trigger_source) : null}
            />
            <Setting
              label="TX power"
              value={known(ops?.transmit_power) ? `Level ${ops.transmit_power} (0 strongest, 7 weakest)` : null}
            />
            <Setting label="Min magnitude" value={known(ops?.min_magnitude) ? String(ops.min_magnitude) : null} />
            <Setting label="Buffer split" value={opsBufferSplit(ops)} />
            <Setting label="Sample rate" value={known(ops?.sample_rate_ksps) ? `${ops.sample_rate_ksps} kS/s` : null} />
          </dl>
        </section>
        <section className="radar-settings__radar" aria-label={IWR6843_NAME}>
          <div className="radar-settings__header">
            <h5 className="radar-settings__name">{IWR6843_NAME}</h5>
            <InfoButton topic={IWR6843_SETTINGS_TOPIC} />
          </div>
          <dl className="radar-settings__list">
            <Setting label="State" value={iwrState(iwr)} />
            <Setting label="Firmware" value={iwr?.firmware || null} />
            <Setting label="Radio country" value={iwrRadioCountry(iwr)} />
            <Setting label="Radio settings" value={iwrRadioSettings(iwr)} />
            <Setting label="Self-trigger" value={iwrSelfTrigger(iwr)} />
            <Setting
              label="Trigger SNR"
              value={known(iwr?.self_trigger_snr) ? `${iwr.self_trigger_snr} × noise floor` : null}
            />
            <Setting
              label="Watches"
              value={known(iwr?.self_trigger_bin) ? `Range bin ${iwr.self_trigger_bin}` : null}
            />
            <Setting label="Tee distance" value={known(iwr?.tee_m) ? `${iwr.tee_m.toFixed(2)} m` : null} />
            <Setting label="Ball SNR" value={iwrBallSnr(iwr)} />
          </dl>
        </section>
      </div>
      <p className="debug-panel__hint">
        More sensitive: a lower OPS243-A TX power level number, a lower IWR6843 trigger SNR. The OPS243-A is tuned on
        the Tuning tab; the IWR6843 is set by the start command and has no controls here.
      </p>
    </div>
  );
}
