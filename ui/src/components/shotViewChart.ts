/**
 * The geometry of the debug panel's range x time map: the dump viewer's main
 * view (range across, time up, moving energy in the Inferno scale), worked out
 * here so the component only draws.
 */
import type { ShotView } from '../types/socket';

// Wide and flat, so the map fills the panel's width and still shows whole in its scroll area.
export const CHART_WIDTH = 720;
export const CHART_HEIGHT = 250;
const MARGIN = { left: 46, right: 10, top: 8, bottom: 36 };

/** How many colour steps the map is drawn in: one SVG path per step. */
export const HEAT_LEVELS = 24;

// The Inferno colour scale (matplotlib / Plotly), dark to light.
const INFERNO = [
  '#000004',
  '#1b0c41',
  '#4a0c6b',
  '#781c6d',
  '#a52c60',
  '#cf4446',
  '#ed6925',
  '#fb9b06',
  '#f7d13d',
  '#fcffa4',
];

function channel(hex: string, index: number): number {
  return parseInt(hex.slice(1 + index * 2, 3 + index * 2), 16);
}

/** The Inferno colour at `fraction` (0 dark .. 1 light). */
export function infernoColor(fraction: number): string {
  const position = Math.min(1, Math.max(0, fraction)) * (INFERNO.length - 1);
  const low = Math.floor(position);
  const high = Math.min(INFERNO.length - 1, low + 1);
  const mix = position - low;
  const rgb = [0, 1, 2].map((index) =>
    Math.round(channel(INFERNO[low], index) + (channel(INFERNO[high], index) - channel(INFERNO[low], index)) * mix)
  );
  return `rgb(${rgb.join(',')})`;
}

export interface HeatPath {
  level: number;
  color: string;
  /** One closed rectangle per cell of this level. */
  d: string;
}

export interface Tick {
  position: number;
  label: string;
}

export interface ShotViewChart {
  plot: { left: number; top: number; width: number; height: number };
  /** Range bin (fractional, global) to x. */
  x: (rangeBin: number) => number;
  /** Time in ms to y; time runs up. */
  y: (timeMs: number) => number;
  heat: HeatPath[];
  xTicks: Tick[];
  yTicks: Tick[];
  dbRange: [number, number];
}

function round(value: number): number {
  return Math.round(value * 100) / 100;
}

/** Each row's time span: halfway to its neighbours, the end rows mirrored. */
function rowEdges(timestamps: number[]): number[] {
  if (timestamps.length === 1) return [timestamps[0] - 1, timestamps[0] + 1];
  const edges = [timestamps[0] - (timestamps[1] - timestamps[0]) / 2];
  for (let row = 1; row < timestamps.length; row += 1) {
    edges.push((timestamps[row - 1] + timestamps[row]) / 2);
  }
  const last = timestamps.length - 1;
  edges.push(timestamps[last] + (timestamps[last] - timestamps[last - 1]) / 2);
  return edges;
}

function ticks(from: number, to: number, steps: number[], scale: (value: number) => number, digits: number): Tick[] {
  const step = steps.find((candidate) => (to - from) / candidate <= 7) ?? steps[steps.length - 1];
  const out: Tick[] = [];
  for (let value = Math.ceil(from / step) * step; value <= to + 1e-9; value += step) {
    out.push({ position: round(scale(value)), label: value.toFixed(digits) });
  }
  return out;
}

/** The map's scales, colour paths and ticks; null when the view has no map to draw. */
export function buildShotViewChart(view: ShotView): ShotViewChart | null {
  const rows = Array.isArray(view.mti_db) ? view.mti_db : [];
  const timestamps = Array.isArray(view.timestamps_ms) ? view.timestamps_ms : [];
  const columns = rows.length > 0 && Array.isArray(rows[0]) ? rows[0].length : 0;
  if (rows.length === 0 || columns === 0 || timestamps.length !== rows.length || !(view.bin_width_m > 0)) {
    return null;
  }

  const plot = {
    left: MARGIN.left,
    top: MARGIN.top,
    width: CHART_WIDTH - MARGIN.left - MARGIN.right,
    height: CHART_HEIGHT - MARGIN.top - MARGIN.bottom,
  };
  // A cell is centred on its bin, as the dump viewer's heatmap is.
  const firstBin = view.bin0 - 0.5;
  const x = (rangeBin: number) => plot.left + ((rangeBin - firstBin) / columns) * plot.width;
  const edges = rowEdges(timestamps);
  const [timeFrom, timeTo] = [edges[0], edges[edges.length - 1]];
  const y = (timeMs: number) => plot.top + (1 - (timeMs - timeFrom) / (timeTo - timeFrom)) * plot.height;

  const values = rows.flat().filter((value): value is number => typeof value === 'number');
  const dbRange: [number, number] = view.db_range ?? [Math.min(...values), Math.max(...values)];
  const span = dbRange[1] - dbRange[0] || 1;
  // Cells overlap their neighbours by a hair, or rounding leaves seams between rows.
  const OVERLAP = 0.3;
  const cellWidth = round(plot.width / columns + OVERLAP);
  const segments: string[][] = Array.from({ length: HEAT_LEVELS }, () => []);
  rows.forEach((row, rowIndex) => {
    const top = round(y(edges[rowIndex + 1]));
    const height = round(y(edges[rowIndex]) - y(edges[rowIndex + 1]) + (rowIndex > 0 ? OVERLAP : 0));
    row.forEach((value, column) => {
      if (typeof value !== 'number') return;
      const level = Math.min(HEAT_LEVELS - 1, Math.max(0, Math.floor(((value - dbRange[0]) / span) * HEAT_LEVELS)));
      segments[level].push(`M${round(x(view.bin0 + column - 0.5))} ${top}h${cellWidth}v${height}h${-cellWidth}z`);
    });
  });
  const heat = segments
    .map((cells, level) => ({ level, color: infernoColor(level / (HEAT_LEVELS - 1)), d: cells.join('') }))
    .filter((path) => path.d !== '');

  const metres = (value: number) => x(value / view.bin_width_m);
  return {
    plot,
    x,
    y,
    heat,
    xTicks: ticks(firstBin * view.bin_width_m, (firstBin + columns) * view.bin_width_m, [0.5, 1, 2], metres, 1),
    yTicks: ticks(timeFrom, timeTo, [5, 10, 20, 25, 50, 100], y, 0),
    dbRange,
  };
}
