import { renderToString } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { RadioCountry } from '../types/shot';
import { RadioBanner } from './RadioBanner';

function text(html: string): string {
  return html.replace(/<!-- -->/g, '');
}

function radio(overrides: Partial<RadioCountry> = {}): RadioCountry {
  return {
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
    ...overrides,
  };
}

describe('RadioBanner', () => {
  it('renders nothing without a radio country or for a country that fits', () => {
    expect(renderToString(<RadioBanner radio={null} />)).toBe('');
    expect(renderToString(<RadioBanner radio={undefined} />)).toBe('');
    expect(renderToString(<RadioBanner radio={radio()} />)).toBe('');
  });

  it('says how to set a country when there is none', () => {
    const html = text(
      renderToString(
        <RadioBanner
          radio={radio({ country: null, name: null, source: 'none', notice: 'no_country', transmit: false })}
        />
      )
    );
    expect(html).toContain('setup-banner--error');
    expect(html).toContain('TI radar off: no country set');
    expect(html).toContain('Wi-Fi country');
  });

  it('names a blocked country and says speed still works', () => {
    const html = text(
      renderToString(
        <RadioBanner
          radio={radio({ country: 'JP', name: 'Japan', notice: 'blocked', transmit: false, profile: null })}
        />
      )
    );
    expect(html).toContain('setup-banner--error');
    expect(html).toContain('TI radar off: no setting fits Japan');
    expect(html).toContain('Ball speed still works');
  });

  it('falls back to the code for a country that is not in the rules file', () => {
    const html = text(
      renderToString(
        <RadioBanner radio={radio({ country: 'ZZ', name: null, notice: 'unknown_country', transmit: false })} />
      )
    );
    expect(html).toContain('no radio rule read for ZZ');
  });

  it('warns for an unverified and for a pending country', () => {
    const unverified = text(
      renderToString(<RadioBanner radio={radio({ country: 'HR', name: 'Croatia', notice: 'unverified' })} />)
    );
    expect(unverified).toContain('setup-banner--warn');
    expect(unverified).toContain('TI radar set up for Croatia');
    expect(unverified).toContain('not measured');

    const pending = text(
      renderToString(
        <RadioBanner radio={radio({ country: 'US', name: 'United States', notice: 'pending', status: 'pending' })} />
      )
    );
    expect(pending).toContain('setup-banner--warn');
    expect(pending).toContain('do not fit United States yet');
  });

  it('never claims more than configured', () => {
    for (const notice of ['no_country', 'unknown_country', 'blocked', 'unverified', 'pending']) {
      const html = renderToString(<RadioBanner radio={radio({ notice })} />).toLowerCase();
      expect(html).not.toContain('compliant');
      expect(html).not.toContain('certified');
    }
  });

  it('ignores a notice it does not know', () => {
    expect(renderToString(<RadioBanner radio={radio({ notice: 'something-new' })} />)).toBe('');
  });
});
