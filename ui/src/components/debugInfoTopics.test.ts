// The info dialogs quote the documentation. This holds them to it: every page,
// heading, sentence and figure they name must still be in docs/.
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  IWR6843_SETTINGS_TOPIC,
  OPS243_SETTINGS_TOPIC,
  SHOT_ROW_TOPICS,
  SHOT_VIEW_TOPIC,
  type InfoTopic,
} from './debugInfoTopics';

const REPO = join(__dirname, '..', '..', '..');

// The "Last shot" rows debug_diagnostics.py sends, in its order.
const SHOT_ROW_KEYS = [
  'trigger_timing',
  'fire_rule',
  'ball_seen',
  'launch_angle',
  'board_verdict',
  'ops_clipping',
  'smash',
];

const TOPICS: [string, InfoTopic][] = [
  ...Object.entries(SHOT_ROW_TOPICS),
  ['shot_view', SHOT_VIEW_TOPIC],
  ['ops243_settings', OPS243_SETTINGS_TOPIC],
  ['iwr6843_settings', IWR6843_SETTINGS_TOPIC],
];

/** Markdown as the dialog shows it: links as their text, no code or bold marks, one-space gaps. */
function plainText(markdown: string): string {
  return markdown
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/[`*]/g, '')
    .replace(/\s+/g, ' ');
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

describe('debug panel info topics', () => {
  it('explains every "Last shot" row the server sends', () => {
    expect(Object.keys(SHOT_ROW_TOPICS)).toEqual(SHOT_ROW_KEYS);
  });

  it('names the thresholds debug_diagnostics.py uses', () => {
    const python = readFileSync(join(REPO, 'src', 'openflight', 'debug_diagnostics.py'), 'utf8');
    expect(python).toContain('EARLY_TRIGGER_MS = 20.0');
    expect(python).toContain('CLIPPED_WARN_PCT = 5.0');
    expect(readFileSync(join(REPO, 'src', 'openflight', 'delivery.py'), 'utf8')).toContain('SMASH = (0.8, 1.6)');
    expect(readFileSync(join(REPO, 'src', 'openflight', 'launch_monitor.py'), 'utf8')).toContain(
      'MAX_SMASH_FACTOR = 1.5'
    );

    expect(SHOT_ROW_TOPICS.trigger_timing.reading.join(' ')).toContain('20 ms or more after the trigger');
    expect(SHOT_ROW_TOPICS.ops_clipping.reading.join(' ')).toContain('CHECK from 5 %');
    const smash = SHOT_ROW_TOPICS.smash.reading.join(' ');
    expect(smash).toContain('OK from 0.8 to 1.5');
    expect(smash).toContain('BAD outside 0.8 to 1.6');
  });

  describe.each(TOPICS)('%s', (_key, topic) => {
    it('says how to read it and shows at least one docs diagram', () => {
      expect(topic.title).not.toBe('');
      expect(topic.reading.length).toBeGreaterThan(0);
      expect(topic.docs.length).toBeGreaterThan(0);
      expect(topic.docs.flatMap((excerpt) => excerpt.figures).length).toBeGreaterThan(0);
    });

    it('quotes pages, headings and sentences that are in the docs', () => {
      for (const excerpt of topic.docs) {
        expect(excerpt.path.startsWith('docs/'), excerpt.path).toBe(true);
        const markdown = readFileSync(join(REPO, excerpt.path), 'utf8');
        expect(markdown, `${excerpt.path} title`).toMatch(new RegExp(`^# ${escapeRegExp(excerpt.page)}\\s*$`, 'm'));
        expect(markdown, `${excerpt.path} heading`).toMatch(
          new RegExp(`^#{2,4} ${escapeRegExp(excerpt.heading)}\\s*$`, 'm')
        );
        const text = plainText(markdown);
        for (const quote of excerpt.quotes) {
          expect(text, `${excerpt.path}: ${quote}`).toContain(quote);
        }
      }
    });

    it('shows figures that the quoted page embeds from docs/assets', () => {
      for (const excerpt of topic.docs) {
        const markdown = readFileSync(join(REPO, excerpt.path), 'utf8');
        for (const figure of excerpt.figures) {
          expect(existsSync(join(REPO, 'docs', 'assets', figure.file)), figure.file).toBe(true);
          expect(markdown, `${excerpt.path} embeds ${figure.file}`).toContain(
            `![${figure.alt}](../assets/${figure.file})`
          );
          expect(figure.src, figure.file).toContain(figure.file.replace(/\.(svg|png)$/, ''));
        }
      }
    });
  });
});
