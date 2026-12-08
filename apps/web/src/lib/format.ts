export function timeAgo(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return '—';
  const diff = now - new Date(iso).getTime();
  const abs = Math.abs(diff);
  const units: [number, string][] = [
    [86_400_000, 'd'],
    [3_600_000, 'h'],
    [60_000, 'm'],
    [1000, 's'],
  ];
  for (const [ms, label] of units) {
    if (abs >= ms) {
      const n = Math.floor(abs / ms);
      return diff < 0 ? `in ${n}${label}` : `${n}${label} ago`;
    }
  }
  return 'just now';
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(iso));
}

export function formatTime(iso: string): string {
  return new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' }).format(new Date(iso));
}

export function formatNumber(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—';
  return new Intl.NumberFormat().format(n);
}

/** 1234 -> "1.2k", 2_500_000 -> "2.5M". */
export function compact(n: number): string {
  if (Math.abs(n) < 1000) return String(Math.round(n));
  return new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(n);
}

export function formatDuration(fromIso: string, toIso: string): string {
  const minutes = Math.max(0, Math.round((new Date(toIso).getTime() - new Date(fromIso).getTime()) / 60_000));
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

/** Template tokens split into literal text and variable placeholders (<NUM>, <*>, …) for highlighting. */
export function templateParts(template: string): { text: string; variable: boolean }[] {
  const parts: { text: string; variable: boolean }[] = [];
  const re = /<(?:\*|[A-Z]+)>/g;
  let last = 0;
  for (const m of template.matchAll(re)) {
    const i = m.index ?? 0;
    if (i > last) parts.push({ text: template.slice(last, i), variable: false });
    parts.push({ text: m[0], variable: true });
    last = i + m[0].length;
  }
  if (last < template.length) parts.push({ text: template.slice(last), variable: false });
  return parts;
}
