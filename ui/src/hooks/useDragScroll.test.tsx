import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { useRef } from 'react';
import { renderToString } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { useDragScroll } from './useDragScroll';

const SRC = join(__dirname, '..');

function Scroller() {
  const ref = useRef<HTMLDivElement>(null);
  const dragScroll = useDragScroll(ref, 'x');
  return (
    <div ref={ref} {...dragScroll}>
      <button type="button">chip</button>
    </div>
  );
}

function componentFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return componentFiles(path);
    return entry.name.endsWith('.tsx') && !entry.name.includes('.test.') ? [path] : [];
  });
}

describe('useDragScroll gesture ownership', () => {
  it('marks the scroller so it and its children own the touch gesture', () => {
    expect(renderToString(<Scroller />)).toContain('data-drag-scroll="x"');
    const css = readFileSync(join(SRC, 'index.css'), 'utf8');
    expect(css).toMatch(/\[data-drag-scroll\],\s*\[data-drag-scroll\] \*\s*\{\s*touch-action: none;/);
  });

  it('is spread whole onto the scroller in every component that uses it', () => {
    const offenders = componentFiles(SRC).flatMap((file) => {
      const source = readFileSync(file, 'utf8');
      return [...source.matchAll(/const (\w+) = useDragScroll\(/g)]
        .filter(([, name]) => !source.includes(`{...${name}}`))
        .map(([, name]) => `${file}: ${name}`);
    });
    expect(offenders).toEqual([]);
  });
});
