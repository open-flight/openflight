// Kiosk type rule, enforced: type scales with the screen via rem, never px.
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(__dirname, '..', 'src');

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sourceFiles(path);
    if (/\.test\.tsx?$/.test(entry.name)) return [];
    return /\.(css|tsx?)$/.test(entry.name) ? [path] : [];
  });
}

const PX_FONT_SIZE = /font-?size\s*:\s*['"`]?\s*-?\d*\.?\d+px/i;

describe('kiosk type conventions', () => {
  it('uses rem/em, never px, for font-size in UI source', () => {
    const offenders = sourceFiles(SRC).flatMap((file) =>
      readFileSync(file, 'utf8')
        .split('\n')
        .flatMap((line, i) => (PX_FONT_SIZE.test(line) ? [`${relative(SRC, file)}:${i + 1}: ${line.trim()}`] : []))
    );
    expect(offenders).toEqual([]);
  });

  it('keeps the html font-size a fluid clamp, not a fixed percentage', () => {
    const css = readFileSync(join(SRC, 'index.css'), 'utf8');
    const html = css.match(/(^|\n)html\s*\{([^}]*)\}/);
    expect(html, 'index.css must style html').not.toBeNull();
    expect(html![2]).toMatch(/font-size\s*:\s*clamp\(/);
  });
});
