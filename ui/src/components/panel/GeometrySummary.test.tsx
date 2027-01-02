import { renderToString } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { GeometrySummary } from './GeometrySummary';

const noop = () => {};

describe('GeometrySummary', () => {
  it('renders nothing without a TI radar', () => {
    expect(renderToString(<GeometrySummary geometry={{ available: false }} onEdit={noop} />)).toBe('');
  });

  it('shows the taped measures in use and offers to edit them', () => {
    const html = renderToString(
      <GeometrySummary
        geometry={{
          available: true,
          tee_m: 1.556,
          net_m: 6.535,
          ball_height_m: 0.041,
          radar_height_m: 0.037,
          mat_offset_m: 0.02,
          camera_height_m: 0.073,
          front_to_antenna_m: 0.035,
        }}
        onEdit={noop}
      />
    );

    expect(html).toContain('menu-sheet__section-title">Radar setup');
    expect(html).toMatch(/Radar front → ball<\/span><span class="menu-sheet__status-value">150 cm/);
    expect(html).toMatch(/Mat above the unit<\/span><span class="menu-sheet__status-value">20 mm/);
    expect(html).toMatch(/Tee height<\/span><span class="menu-sheet__status-value">20 mm/);
    expect(html).toMatch(/Radar front → net<\/span><span class="menu-sheet__status-value">6\.5 m/);
    expect(html).toContain('>Edit setup</button>');
  });

  it('explains how to change the measures once the session is locked', () => {
    const html = renderToString(
      <GeometrySummary geometry={{ available: true, tee_m: 1.556, net_m: 6.535, locked: true }} onEdit={noop} />
    );

    expect(html).toContain('To change the measures, use Clear session on the Stats tab.');
    expect(html).not.toContain('Edit setup');
  });
});
