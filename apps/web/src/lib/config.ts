import type { DetectorConfig } from './api';

/**
 * Turns form drafts (strings) into a typed partial update containing only fields that actually
 * changed, so a PATCH never resets fields the user didn't touch.
 */
export function diffConfig(current: DetectorConfig, draft: Partial<Record<keyof DetectorConfig, string>>): Partial<DetectorConfig> {
  const out: Record<string, unknown> = {};
  for (const [key, raw] of Object.entries(draft) as [keyof DetectorConfig, string][]) {
    const before = current[key];
    let value: unknown;
    if (typeof before === 'boolean') value = raw === 'true';
    else if (typeof before === 'number') {
      if (raw.trim() === '' || !Number.isFinite(Number(raw))) continue;
      value = Number(raw);
    } else value = raw;
    if (value !== before) out[key] = value;
  }
  return out as Partial<DetectorConfig>;
}
