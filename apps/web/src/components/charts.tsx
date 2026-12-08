'use client';

import clsx from 'clsx';
import { useId, useMemo, useState } from 'react';
import { areaPath, linePath, niceMax, SERIES_COLORS } from '@/lib/chart';
import { compact, formatDateTime, formatTime } from '@/lib/format';

/** Tiny inline trend line for tables. */
export function Sparkline({ values, className, tone = 'accent' }: { values: number[]; className?: string; tone?: 'accent' | 'err' | 'warn' }) {
  const id = useId();
  const max = Math.max(1, ...values);
  const color = tone === 'err' ? 'var(--err)' : tone === 'warn' ? 'var(--warn)' : 'var(--accent)';
  if (values.length < 2) return <div className={clsx('h-7', className)} aria-hidden />;
  return (
    <svg viewBox="0 0 100 28" preserveAspectRatio="none" className={clsx('h-7 w-full', className)} aria-hidden>
      <defs>
        <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.28" />
          <stop offset="100%" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={areaPath(values, 100, 28, max * 1.1, 1)} fill={`url(#${id})`} />
      <path d={linePath(values, 100, 28, max * 1.1, 1)} fill="none" stroke={color} strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

interface Band {
  id: string;
  start: string;
  end: string;
  severity: string;
}

/** Event volume over time (all events as an area, errors as a line) with incident windows shaded. */
export function VolumeChart({
  points,
  bands = [],
  height = 220,
  onBandClick,
}: {
  points: { t: string; total: number; errors: number; warnings: number }[];
  bands?: Band[];
  height?: number;
  onBandClick?: (id: string) => void;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const gradient = useId();
  const W = 900;
  const H = height;
  const pad = { l: 40, r: 8, t: 10, b: 22 };
  const iw = W - pad.l - pad.r;
  const ih = H - pad.t - pad.b;
  const max = niceMax(Math.max(1, ...points.map((p) => p.total)));
  const x = (i: number) => pad.l + (i / Math.max(1, points.length - 1)) * iw;
  const y = (v: number) => pad.t + (1 - v / max) * ih;
  const t0 = points.length ? new Date(points[0]!.t).getTime() : 0;
  const t1 = points.length ? new Date(points.at(-1)!.t).getTime() : 1;
  const xt = (iso: string) => pad.l + ((new Date(iso).getTime() - t0) / Math.max(1, t1 - t0)) * iw;
  const total = useMemo(() => points.map((p) => p.total), [points]);
  const errors = useMemo(() => points.map((p) => p.errors), [points]);
  const hp = hover != null ? points[hover] : undefined;

  if (!points.length) return <div className="flex items-center justify-center text-sm text-muted" style={{ height }}>No events yet.</div>;
  return (
    <div className="relative">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        style={{ height }}
        preserveAspectRatio="none"
        role="img"
        aria-label="Event volume over time"
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          const rel = ((e.clientX - rect.left) / rect.width) * W;
          const i = Math.round(((rel - pad.l) / iw) * (points.length - 1));
          setHover(Math.max(0, Math.min(points.length - 1, i)));
        }}
      >
        <defs>
          <linearGradient id={gradient} x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor="var(--accent)" stopOpacity="0.22" />
            <stop offset="100%" stopColor="var(--accent)" stopOpacity="0.02" />
          </linearGradient>
        </defs>
        {bands.map((b) => {
          const bx = Math.max(pad.l, xt(b.start));
          const bw = Math.max(3, Math.min(W - pad.r, xt(b.end)) - bx);
          return (
            <rect
              key={b.id}
              x={bx}
              y={pad.t}
              width={bw}
              height={ih}
              fill={b.severity === 'LOW' ? 'var(--warn)' : 'var(--err)'}
              opacity="0.12"
              className={onBandClick ? 'cursor-pointer' : undefined}
              onClick={() => onBandClick?.(b.id)}
            />
          );
        })}
        {[0, max / 2, max].map((t) => (
          <g key={t}>
            <line x1={pad.l} x2={W - pad.r} y1={y(t)} y2={y(t)} stroke="var(--border)" strokeDasharray={t === 0 ? undefined : '3 4'} vectorEffect="non-scaling-stroke" />
            <text x={pad.l - 6} y={y(t) + 4} textAnchor="end" fontSize="11" fill="var(--muted)">
              {compact(t)}
            </text>
          </g>
        ))}
        <g transform={`translate(${pad.l},${pad.t})`}>
          <path d={areaPath(total, iw, ih, max)} fill={`url(#${gradient})`} />
          <path d={linePath(total, iw, ih, max)} fill="none" stroke="var(--accent)" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
          <path d={linePath(errors, iw, ih, max)} fill="none" stroke="var(--err)" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
        </g>
        {[0, Math.floor((points.length - 1) / 2), points.length - 1].map((i) => (
          <text key={i} x={x(i)} y={H - 4} fontSize="11" fill="var(--muted)" textAnchor={i === 0 ? 'start' : i === points.length - 1 ? 'end' : 'middle'}>
            {points[i] ? formatTime(points[i]!.t) : ''}
          </text>
        ))}
        {hover != null && <line x1={x(hover)} x2={x(hover)} y1={pad.t} y2={H - pad.b} stroke="var(--muted)" strokeOpacity="0.5" vectorEffect="non-scaling-stroke" />}
      </svg>
      {hp && hover != null && (
        <div
          className="pointer-events-none absolute top-2 z-10 rounded-lg border border-border bg-surface px-3 py-2 text-xs shadow-lg"
          style={{ left: `${(x(hover) / W) * 100}%`, transform: hover > points.length / 2 ? 'translateX(calc(-100% - 8px))' : 'translateX(8px)' }}
        >
          <p className="font-medium">{formatDateTime(hp.t)}</p>
          <p className="text-muted">
            <span className="font-medium text-fg">{compact(hp.total)}</span> events · <span className="font-medium text-err">{compact(hp.errors)}</span> errors ·{' '}
            <span className="font-medium text-warn">{compact(hp.warnings)}</span> warnings
          </p>
        </div>
      )}
      <div className="mt-2 flex flex-wrap gap-4 text-xs text-muted">
        <span className="flex items-center gap-1.5">
          <span className="h-0.5 w-4 rounded bg-accent" /> All events
        </span>
        <span className="flex items-center gap-1.5">
          <span className="h-0.5 w-4 rounded bg-err" /> Errors
        </span>
        {bands.length > 0 && (
          <span className="flex items-center gap-1.5">
            <span className="size-2.5 rounded-sm bg-err/25" /> Incidents
          </span>
        )}
      </div>
    </div>
  );
}

export interface IncidentChartSeries {
  label: string;
  sublabel?: string;
  counts: number[];
  expected?: number | null;
  dashed?: boolean;
}

/** Per-signature counts around an incident: anomaly window shaded, expected baseline dashed, deploys marked. */
export function IncidentChart({
  buckets,
  series,
  start,
  end,
  bucketSeconds,
  markers = [],
  height = 260,
}: {
  buckets: string[];
  series: IncidentChartSeries[];
  start: string;
  end: string;
  bucketSeconds: number;
  markers?: { at: string; label: string }[];
  height?: number;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const [hidden, setHidden] = useState<Set<number>>(new Set());
  const W = 900;
  const H = height;
  const pad = { l: 40, r: 10, t: 14, b: 22 };
  const iw = W - pad.l - pad.r;
  const ih = H - pad.t - pad.b;
  const visible = series.map((s, i) => ({ s, i })).filter(({ i }) => !hidden.has(i));
  const max = niceMax(Math.max(1, ...visible.flatMap(({ s }) => [...s.counts, s.expected ?? 0])));
  const n = buckets.length;
  const x = (i: number) => pad.l + (i / Math.max(1, n - 1)) * iw;
  const y = (v: number) => pad.t + (1 - v / max) * ih;
  const t0 = n ? new Date(buckets[0]!).getTime() : 0;
  const xt = (iso: string) => pad.l + ((new Date(iso).getTime() - t0) / Math.max(1, (n - 1) * bucketSeconds * 1000)) * iw;
  const sx = Math.max(pad.l, xt(start));
  const ex = Math.min(W - pad.r, xt(end) + iw / Math.max(1, n - 1));

  if (!n || !series.length) return <div className="flex items-center justify-center text-sm text-muted" style={{ height }}>No series to show.</div>;
  return (
    <div className="relative">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        style={{ height }}
        preserveAspectRatio="none"
        role="img"
        aria-label="Signature counts around the incident"
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          const rel = ((e.clientX - rect.left) / rect.width) * W;
          setHover(Math.max(0, Math.min(n - 1, Math.round(((rel - pad.l) / iw) * (n - 1)))));
        }}
      >
        {start && end && <rect x={sx} y={pad.t} width={Math.max(2, ex - sx)} height={ih} fill="var(--err)" opacity="0.08" />}
        {[0, max / 2, max].map((t) => (
          <g key={t}>
            <line x1={pad.l} x2={W - pad.r} y1={y(t)} y2={y(t)} stroke="var(--border)" strokeDasharray={t === 0 ? undefined : '3 4'} vectorEffect="non-scaling-stroke" />
            <text x={pad.l - 6} y={y(t) + 4} textAnchor="end" fontSize="11" fill="var(--muted)">
              {compact(t)}
            </text>
          </g>
        ))}
        {markers.map((m) => (
          <g key={m.at + m.label}>
            <line x1={xt(m.at)} x2={xt(m.at)} y1={pad.t} y2={H - pad.b} stroke="var(--warn)" strokeDasharray="4 3" vectorEffect="non-scaling-stroke" />
            <text x={xt(m.at) + 4} y={pad.t + 9} fontSize="10.5" fill="var(--warn)">
              {m.label}
            </text>
          </g>
        ))}
        <g transform={`translate(${pad.l},${pad.t})`}>
          {visible.map(({ s, i }) => {
            const color = SERIES_COLORS[i % SERIES_COLORS.length];
            return (
              <g key={i}>
                {s.expected != null && s.expected > 0 && (
                  <line x1={0} x2={iw} y1={ih - (s.expected / max) * ih} y2={ih - (s.expected / max) * ih} stroke={color} strokeDasharray="2 4" opacity="0.7" vectorEffect="non-scaling-stroke" />
                )}
                <path
                  d={linePath(s.counts, iw, ih, max)}
                  fill="none"
                  stroke={color}
                  strokeWidth={i === 0 ? 2.25 : 1.5}
                  strokeDasharray={s.dashed ? '5 4' : undefined}
                  vectorEffect="non-scaling-stroke"
                />
              </g>
            );
          })}
        </g>
        {[0, Math.floor((n - 1) / 2), n - 1].map((i) => (
          <text key={i} x={x(i)} y={H - 4} fontSize="11" fill="var(--muted)" textAnchor={i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle'}>
            {buckets[i] ? formatTime(buckets[i]!) : ''}
          </text>
        ))}
        {hover != null && <line x1={x(hover)} x2={x(hover)} y1={pad.t} y2={H - pad.b} stroke="var(--muted)" strokeOpacity="0.5" vectorEffect="non-scaling-stroke" />}
      </svg>
      {hover != null && buckets[hover] && (
        <div
          className="pointer-events-none absolute top-2 z-10 max-w-xs rounded-lg border border-border bg-surface px-3 py-2 text-xs shadow-lg"
          style={{ left: `${(x(hover) / W) * 100}%`, transform: hover > n / 2 ? 'translateX(calc(-100% - 8px))' : 'translateX(8px)' }}
        >
          <p className="mb-1 font-medium">{formatDateTime(buckets[hover])}</p>
          {visible.map(({ s, i }) => (
            <p key={i} className="flex items-center gap-1.5 text-muted">
              <span className="size-2 shrink-0 rounded-full" style={{ background: SERIES_COLORS[i % SERIES_COLORS.length] }} />
              <span className="truncate">{s.label}</span>
              <span className="ml-auto pl-2 font-medium tabular-nums text-fg">{s.counts[hover] ?? 0}</span>
            </p>
          ))}
        </div>
      )}
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1.5 text-xs">
        {series.map((s, i) => (
          <button
            key={i}
            onClick={() =>
              setHidden((prev) => {
                const next = new Set(prev);
                if (next.has(i)) next.delete(i);
                else next.add(i);
                return next;
              })
            }
            className={clsx('flex max-w-full items-center gap-1.5 text-left', hidden.has(i) ? 'text-muted/50 line-through' : 'text-muted hover:text-fg')}
            aria-pressed={!hidden.has(i)}
          >
            <span className="h-0.5 w-4 shrink-0 rounded" style={{ background: SERIES_COLORS[i % SERIES_COLORS.length] }} />
            <span className="truncate font-mono">{s.label.length > 64 ? `${s.label.slice(0, 63)}…` : s.label}</span>
            {s.sublabel && <span className="shrink-0 text-muted/80">{s.sublabel}</span>}
          </button>
        ))}
        {start && end && (
          <span className="flex items-center gap-1.5 text-muted">
            <span className="size-2.5 rounded-sm bg-err/20" /> Anomaly window
          </span>
        )}
      </div>
    </div>
  );
}

/** Per-second ingest (bars) vs processed (line) throughput for the last minute. */
export function LiveRate({ series, height = 72 }: { series: { t: number; in: number; out: number }[]; height?: number }) {
  const W = 300;
  const max = niceMax(Math.max(1, ...series.map((p) => Math.max(p.in, p.out))));
  const bw = series.length ? W / series.length : 0;
  return (
    <svg viewBox={`0 0 ${W} ${height}`} preserveAspectRatio="none" className="w-full" style={{ height }} role="img" aria-label="Ingestion rate, last 60 seconds">
      {series.map((p, i) => (
        <rect key={p.t} x={i * bw + 0.5} y={height - (p.in / max) * height} width={Math.max(0.5, bw - 1)} height={(p.in / max) * height} fill="var(--accent)" opacity="0.6" />
      ))}
      <path d={linePath(series.map((p) => p.out), W, height, max)} fill="none" stroke="var(--ok)" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
