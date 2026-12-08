import { describe, expect, it } from 'vitest';
import type { DetectorConfig } from '@/lib/api';
import { areaPath, linePath, niceMax } from '@/lib/chart';
import { diffConfig } from '@/lib/config';
import { compact, formatDuration, templateParts, timeAgo } from '@/lib/format';
import { parseInline, parseMarkdown } from '@/lib/markdown';

describe('format', () => {
  it('formats relative times and durations', () => {
    const now = Date.parse('2026-12-06T12:00:00Z');
    expect(timeAgo('2026-12-06T11:58:30Z', now)).toBe('1m ago');
    expect(timeAgo('2026-12-06T14:00:00Z', now)).toBe('in 2h');
    expect(timeAgo('2026-12-06T12:00:00Z', now)).toBe('just now');
    expect(timeAgo(null)).toBe('—');
    expect(formatDuration('2026-12-06T10:00:00Z', '2026-12-06T10:14:00Z')).toBe('14 min');
    expect(formatDuration('2026-12-06T10:00:00Z', '2026-12-06T12:05:00Z')).toBe('2 h 5 min');
    expect(compact(950)).toBe('950');
    expect(compact(181_831)).toBe('181.8K');
  });

  it('splits templates into literal and variable parts', () => {
    expect(templateParts('Order <NUM> took <*> ms')).toEqual([
      { text: 'Order ', variable: false },
      { text: '<NUM>', variable: true },
      { text: ' took ', variable: false },
      { text: '<*>', variable: true },
      { text: ' ms', variable: false },
    ]);
    expect(templateParts('<IP>')).toEqual([{ text: '<IP>', variable: true }]);
    expect(templateParts('a <b> c')).toEqual([{ text: 'a <b> c', variable: false }]);
  });
});

describe('markdown subset', () => {
  it('parses inline bold and code without HTML', () => {
    expect(parseInline('**Lead:** `HTTP_503` <script>')).toEqual([
      { type: 'bold', text: 'Lead:' },
      { type: 'text', text: ' ' },
      { type: 'code', text: 'HTTP_503' },
      { type: 'text', text: ' <script>' },
    ]);
  });

  it('parses the summary structure', () => {
    const md = [
      '**Database connection-pool exhaustion in orders-service.**',
      '',
      'Starting Dec 06 22:16 UTC',
      'and lasting 14 min.',
      '',
      '### Likely root cause',
      '1. **Pool exhaustion** (high confidence). Rationale.',
      '   - leading signature: `x`',
      '2. **Dependency unavailable** (low confidence).',
      '',
      '- step one',
      '- step two',
      '```',
      '2026-12-06 ERROR line',
      '```',
    ].join('\n');
    const blocks = parseMarkdown(md);
    expect(blocks.map((b) => b.type)).toEqual(['paragraph', 'paragraph', 'heading', 'list', 'list', 'code']);
    const ordered = blocks[3];
    expect(ordered?.type === 'list' && ordered.ordered && ordered.items.length).toBe(2);
    expect(ordered?.type === 'list' && ordered.items[0]?.children.length).toBe(1);
    expect(blocks[1]).toEqual({ type: 'paragraph', inline: [{ type: 'text', text: 'Starting Dec 06 22:16 UTC and lasting 14 min.' }] });
    expect(blocks[5]).toEqual({ type: 'code', text: '2026-12-06 ERROR line' });
  });
});

describe('chart helpers', () => {
  it('rounds axis maxima to nice values', () => {
    expect(niceMax(0)).toBe(1);
    expect(niceMax(7)).toBe(10);
    expect(niceMax(120)).toBe(200);
    expect(niceMax(230)).toBe(250);
    expect(niceMax(4100)).toBe(5000);
  });

  it('builds line and area paths', () => {
    expect(linePath([0, 10], 100, 50, 10)).toBe('M0.00,50.00L100.00,0.00');
    expect(areaPath([5], 100, 50, 10)).toBe('M0.00,25.00L0.00,50L0,50Z');
    expect(linePath([], 100, 50, 10)).toBe('');
  });
});

describe('detector config diff', () => {
  const current = { zThreshold: 6, minVolume: 20, seasonality: 'none', mergeEnabled: true } as unknown as DetectorConfig;
  it('sends only changed, typed fields', () => {
    expect(diffConfig(current, { zThreshold: '7.5', minVolume: '20', seasonality: 'daily', mergeEnabled: 'false' })).toEqual({
      zThreshold: 7.5,
      seasonality: 'daily',
      mergeEnabled: false,
    });
  });
  it('skips blank or invalid numbers instead of sending NaN', () => {
    expect(diffConfig(current, { zThreshold: '', minVolume: 'abc' })).toEqual({});
  });
});
