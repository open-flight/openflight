import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { InfoButton, InfoTopicBody } from './InfoButton';
import { OPS243_SETTINGS_TOPIC, SHOT_ROW_TOPICS } from './debugInfoTopics';

describe('InfoButton', () => {
  it('is a labelled button and renders no dialog until it is pressed', () => {
    const html = renderToStaticMarkup(<InfoButton topic={SHOT_ROW_TOPICS.fire_rule} />);

    expect(html).toContain('<button type="button" class="info-button"');
    expect(html).toContain('aria-label="How it works: IWR6843 fire rule"');
    expect(html).toContain('aria-haspopup="dialog"');
    expect(html).not.toContain('<dialog');
    expect(html).not.toContain('<img');
  });
});

describe('InfoTopicBody', () => {
  it('shows how to read the row, then the docs figures, quotes and where they are from', () => {
    const topic = SHOT_ROW_TOPICS.fire_rule;
    const html = renderToStaticMarkup(<InfoTopicBody topic={topic} />);

    expect(html.indexOf('In this panel')).toBeLessThan(html.indexOf('How it works, from the documentation'));
    for (const line of topic.reading) {
      expect(html).toContain(`<li>${line}</li>`);
    }
    expect(html).toContain('data-figure="self-trigger-rules.svg"');
    expect(html).toContain('alt="The three fire rules"');
    expect(html).toContain('data-figure="self-trigger-range-layout.svg"');
    expect(html).toContain('Crossing: the club-in line');
    expect(html).toContain('How the IWR6843 Works → How the self-trigger works');
    expect(html).toContain('(docs/how-it-works/iwr6843.md)');
  });

  it('offers each figure as a button that enlarges it', () => {
    const html = renderToStaticMarkup(<InfoTopicBody topic={OPS243_SETTINGS_TOPIC} />);

    expect((html.match(/class="info-dialog__figure-button"/g) ?? []).length).toBe(2);
    expect(html).toContain('aria-pressed="false"');
    expect(html).toContain('aria-label="Enlarge the diagram: Capture modes on a common time axis"');
  });

  it('names a section for every excerpt, also one that only lends a figure', () => {
    const html = renderToStaticMarkup(<InfoTopicBody topic={SHOT_ROW_TOPICS.smash} />);

    expect(html).toContain('Overview → What it measures');
    expect(html).toContain('How the IWR6843 Works → Why launch angles are often missing');
    expect(html).toContain('data-figure="shot-metric-sources.svg"');
  });
});
