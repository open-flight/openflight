import { describe, expect, it } from 'vitest';
import { renderToString } from 'react-dom/server';
import { SoundHint } from './SoundHint';

describe('SoundHint', () => {
  it('renders nothing while audio can play', () => {
    expect(renderToString(<SoundHint visible={false} />)).toBe('');
  });

  it('asks for a tap while the browser holds audio back', () => {
    const html = renderToString(<SoundHint visible />);

    expect(html).toContain('<button type="button" class="sound-hint"');
    expect(html).toContain('Tap or click anywhere to turn on sound');
  });
});
