'use client';

import clsx from 'clsx';
import { Activity, AlertTriangle, ArrowRight, Radio } from 'lucide-react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useState } from 'react';
import { toast } from 'sonner';
import { LiveRate, Sparkline, VolumeChart } from '@/components/charts';
import { LevelBadge, SeverityBadge, Stat, StatusBadge, Template } from '@/components/signal';
import { Card, CardHeader, EmptyState, ErrorState, PageHeader, Select, Skeleton, TableSkeleton } from '@/components/ui';
import type { Overview } from '@/lib/api';
import { compact, formatDuration, formatNumber, timeAgo } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useLiveEvents, type LiveStatus } from '@/lib/live';

type RatePoint = { t: number; in: number; out: number };

function LiveDot({ status }: { status: LiveStatus }) {
  return (
    <span className={clsx('inline-flex items-center gap-1.5 text-xs font-medium', status === 'live' ? 'text-ok' : 'text-muted')}>
      <span className={clsx('size-1.5 rounded-full bg-current', status === 'live' && 'animate-pulse')} />
      {status === 'live' ? 'Live' : status === 'connecting' ? 'Connecting…' : 'Reconnecting…'}
    </span>
  );
}

export default function OverviewPage() {
  const router = useRouter();
  const [hours, setHours] = useState(24);
  const { data, error, loading, reload } = useApi<Overview>(`/overview?hours=${hours}`, { pollMs: 30_000 });
  const [rate, setRate] = useState<RatePoint[]>([]);
  const [totals, setTotals] = useState<{ in?: number; out?: number }>({});

  const live = useLiveEvents('/api/live', ['rate', 'incident.created', 'incident.updated', 'signatures.merged'], (event, payload) => {
    if (event === 'rate') {
      const p = payload as { series: RatePoint[]; totals: { in?: number; out?: number } };
      setRate(p.series);
      setTotals(p.totals);
    } else {
      if (event === 'incident.created') toast.warning('New incident detected', { action: { label: 'View', onClick: () => router.push(`/incidents/${(payload as { id: string }).id}`) } });
      void reload();
    }
  });

  const last10 = rate.slice(-10);
  const inPerSec = last10.length ? last10.reduce((s, p) => s + p.in, 0) / last10.length : 0;
  const outPerSec = last10.length ? last10.reduce((s, p) => s + p.out, 0) / last10.length : 0;
  const pipe = data?.pipeline;

  return (
    <>
      <PageHeader
        title="Overview"
        description="Log volume, live ingestion and the anomalies the detector found."
        action={
          <div className="flex items-center gap-3">
            <LiveDot status={live} />
            <Select value={hours} onChange={(e) => setHours(Number(e.target.value))} aria-label="Time range">
              <option value={6}>Last 6 hours</option>
              <option value={24}>Last 24 hours</option>
              <option value={72}>Last 3 days</option>
              <option value={168}>Last 7 days</option>
            </Select>
          </div>
        }
      />
      {error && !data ? (
        <Card>
          <ErrorState message={error.message} onRetry={() => void reload()} />
        </Card>
      ) : (
        <div className="space-y-6">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
            {loading || !data ? (
              Array.from({ length: 5 }, (_, i) => <Skeleton key={i} className="h-[86px] rounded-xl" />)
            ) : (
              <>
                <Stat label="Events" value={compact(data.totals.events)} hint={`last ${hours} h`} />
                <Stat label="Errors" value={compact(data.totals.errorEvents)} hint={`${((data.totals.errorEvents / Math.max(1, data.totals.events)) * 100).toFixed(1)} % of events`} tone="err" />
                <Stat label="Open incidents" value={String(data.totals.openIncidents)} hint={`${data.totals.incidents} in range`} tone={data.totals.openIncidents ? 'err' : 'ok'} />
                <Stat label="Signatures" value={formatNumber(data.totals.signatures)} hint={`${data.totals.newSignatures} new in range`} />
                <Stat label="Merged duplicates" value={String(data.totals.mergedSignatures)} hint="folded by embedding similarity" />
              </>
            )}
          </div>

          <div className="grid gap-6 xl:grid-cols-[1fr_320px] [&>*]:min-w-0">
            <Card>
              <CardHeader title="Event volume" description="All events vs errors; shaded windows are incidents (click to open)." />
              <div className="p-4">
                {loading || !data ? (
                  <Skeleton className="h-[240px]" />
                ) : (
                  <VolumeChart
                    points={data.volume}
                    bands={data.incidents.map((i) => ({ id: i.id, start: i.startedAt, end: i.lastActivityAt, severity: i.severity }))}
                    onBandClick={(id) => router.push(`/incidents/${id}`)}
                  />
                )}
              </div>
            </Card>
            <Card>
              <CardHeader title="Live stream" description="Lines per second, last 60 s" action={<Radio className="size-4 text-muted" />} />
              <div className="space-y-4 p-4">
                <LiveRate series={rate} />
                <div className="grid grid-cols-2 gap-3 text-sm">
                  <div>
                    <p className="text-xs text-muted">Ingested</p>
                    <p className="font-semibold tabular-nums">{inPerSec.toFixed(1)}/s</p>
                  </div>
                  <div>
                    <p className="text-xs text-muted">Processed</p>
                    <p className="font-semibold tabular-nums text-ok">{outPerSec.toFixed(1)}/s</p>
                  </div>
                  <div>
                    <p className="text-xs text-muted">Total ingested</p>
                    <p className="tabular-nums">{compact(totals.in ?? pipe?.totals.in ?? 0)}</p>
                  </div>
                  <div>
                    <p className="text-xs text-muted">Backlog</p>
                    <p className="tabular-nums">{pipe ? (pipe.stream.lag ?? 0) + (pipe.stream.pending ?? 0) : '—'}</p>
                  </div>
                </div>
                {pipe && (
                  <dl className="space-y-1.5 border-t border-border pt-3 text-xs">
                    {[
                      ['Consumers', String(pipe.stream.consumers ?? 0)],
                      ['Dead letters', String(pipe.stream.deadLetters ?? 0)],
                      ['Vector search', pipe.vectorBackend],
                      ['Summaries', pipe.summarizer.mode === 'llm' ? `LLM (${pipe.summarizer.model})` : 'local (deterministic)'],
                      ['Last bucket evaluated', timeAgo(pipe.detector.lastBucket)],
                    ].map(([k, v]) => (
                      <div key={k} className="flex justify-between gap-2">
                        <dt className="text-muted">{k}</dt>
                        <dd className="font-medium">{v}</dd>
                      </div>
                    ))}
                  </dl>
                )}
              </div>
            </Card>
          </div>

          <div className="grid items-start gap-6 xl:grid-cols-2 [&>*]:min-w-0">
            <Card>
              <CardHeader
                title="Anomaly timeline"
                description="Incidents in this range, newest first"
                action={
                  <Link href="/incidents" className="flex items-center gap-1 text-xs font-medium text-accent hover:underline">
                    All incidents <ArrowRight className="size-3" />
                  </Link>
                }
              />
              {loading || !data ? (
                <TableSkeleton rows={4} cols={3} />
              ) : data.incidents.length === 0 ? (
                <EmptyState icon={<Activity className="size-5" />} title="All quiet" description="No anomalies in this range. Spikes and never-seen-before errors will show up here." />
              ) : (
                <ol className="relative divide-y divide-border">
                  {data.incidents.slice(0, 8).map((inc) => (
                    <li key={inc.id}>
                      <Link href={`/incidents/${inc.id}`} className="flex gap-3 px-5 py-3.5 hover:bg-surface-2/60">
                        <AlertTriangle className={clsx('mt-0.5 size-4 shrink-0', inc.status === 'RESOLVED' ? 'text-muted' : 'text-err')} />
                        <div className="min-w-0 flex-1">
                          <p className="truncate text-sm font-medium">{inc.title}</p>
                          <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
                            <SeverityBadge severity={inc.severity} />
                            <StatusBadge status={inc.status} />
                            <span>{timeAgo(inc.startedAt)}</span>
                            <span>· {formatDuration(inc.startedAt, inc.lastActivityAt)}</span>
                            <span>· {inc.services.join(', ')}</span>
                          </p>
                        </div>
                      </Link>
                    </li>
                  ))}
                </ol>
              )}
            </Card>
            <Card>
              <CardHeader
                title="Top warning & error signatures"
                description={`By volume, last ${hours} h`}
                action={
                  <Link href="/signatures" className="flex items-center gap-1 text-xs font-medium text-accent hover:underline">
                    Explorer <ArrowRight className="size-3" />
                  </Link>
                }
              />
              {loading || !data ? (
                <TableSkeleton rows={6} cols={3} />
              ) : data.topSignatures.length === 0 ? (
                <EmptyState icon={<Activity className="size-5" />} title="No warnings or errors" description="Send some logs: warning and error signatures will be ranked here." />
              ) : (
                <ul className="divide-y divide-border">
                  {data.topSignatures.map((s) => (
                    <li key={s.id}>
                      <Link href={`/signatures/${s.id}`} className="grid grid-cols-[1fr_96px] items-center gap-4 px-5 py-3 hover:bg-surface-2/60">
                        <div className="min-w-0">
                          <Template template={s.template} clamp />
                          <p className="mt-1 flex items-center gap-2 text-xs text-muted">
                            <LevelBadge level={s.level} /> {s.service} · {compact(s.windowCount)} events
                          </p>
                        </div>
                        <Sparkline values={s.series} tone={s.level === 'WARN' ? 'warn' : 'err'} />
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
        </div>
      )}
    </>
  );
}
