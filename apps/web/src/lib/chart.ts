/** Rounds a maximum up to a "nice" axis value: 1, 2, 2.5 or 5 × 10^n. */
export function niceMax(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 1;
  const exp = Math.floor(Math.log10(value));
  const base = 10 ** exp;
  for (const m of [1, 2, 2.5, 5, 10]) {
    if (value <= m * base) return m * base;
  }
  return 10 * base;
}

/** SVG path for a polyline over equally spaced points. */
export function linePath(values: number[], width: number, height: number, max: number, padTop = 0): string {
  if (values.length === 0) return '';
  const step = values.length > 1 ? width / (values.length - 1) : 0;
  const scale = max > 0 ? (height - padTop) / max : 0;
  return values
    .map((v, i) => `${i === 0 ? 'M' : 'L'}${(i * step).toFixed(2)},${(height - v * scale).toFixed(2)}`)
    .join('');
}

export function areaPath(values: number[], width: number, height: number, max: number, padTop = 0): string {
  const line = linePath(values, width, height, max, padTop);
  if (!line) return '';
  const lastX = values.length > 1 ? width : 0;
  return `${line}L${lastX.toFixed(2)},${height}L0,${height}Z`;
}

/** Categorical series colours (CSS variables defined for both themes). */
export const SERIES_COLORS = ['var(--chart-1)', 'var(--chart-2)', 'var(--chart-3)', 'var(--chart-4)', 'var(--chart-5)'];
