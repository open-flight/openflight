import { useState } from 'react';
import { useI18n } from '../i18n/useI18n';
import type { MessageKey } from '../i18n';
import type { RadioCountry } from '../types/shot';
import './SetupBanner.css';

interface RadioBannerProps {
  radio: RadioCountry | null | undefined;
}

const NOTICES: Record<string, { headline: MessageKey; detail: MessageKey; severity: 'warn' | 'error' }> = {
  no_country: { headline: 'radio.noCountry', detail: 'radio.noCountryDetail', severity: 'error' },
  unknown_country: { headline: 'radio.unknown', detail: 'radio.offDetail', severity: 'error' },
  blocked: { headline: 'radio.blocked', detail: 'radio.offDetail', severity: 'error' },
  unverified: { headline: 'radio.unverified', detail: 'radio.unverifiedDetail', severity: 'warn' },
  pending: { headline: 'radio.pending', detail: 'radio.pendingDetail', severity: 'warn' },
};

/**
 * One line about the TI radar's radio country: why the radar is off, or what
 * is not settled about the country it runs in. The country is the Raspberry
 * Pi's Wi-Fi country (or the start command's); the kiosk cannot change it.
 * Nothing renders for a country whose rule was read and fits, nor on a rig
 * without the TI radar.
 */
export function RadioBanner({ radio }: RadioBannerProps) {
  const { t } = useI18n();
  const [hidden, setHidden] = useState<string | null>(null);
  const notice = radio?.notice ? NOTICES[radio.notice] : undefined;
  if (!radio || !notice) {
    return null;
  }
  // Hidden until the country or the notice changes.
  const key = `${radio.country ?? ''}:${radio.notice}`;
  if (hidden === key) {
    return null;
  }
  const country = radio.name ?? radio.country ?? '';
  return (
    <div className={`setup-banner setup-banner--${notice.severity}`} role="status" aria-label={t('radio.title')}>
      <span className="setup-banner__dot" />
      <strong className="setup-banner__headline">{t(notice.headline, { country })}</strong>
      <span className="setup-banner__detail">{t(notice.detail)}</span>
      <button type="button" className="setup-banner__dismiss" onClick={() => setHidden(key)}>
        {t('live.dismiss')}
      </button>
    </div>
  );
}
