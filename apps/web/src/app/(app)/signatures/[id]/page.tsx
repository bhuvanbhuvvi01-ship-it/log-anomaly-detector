'use client';

import { ArrowLeft, GitMerge } from 'lucide-react';
import Link from 'next/link';
import { use, useState } from 'react';
import { IncidentChart } from '@/components/charts';
import { LevelBadge, Template } from '@/components/signal';
import { Badge, Card, CardHeader, CopyButton, EmptyState, ErrorState, Select, Skeleton } from '@/components/ui';
import type { SignatureDetail } from '@/lib/api';
import { compact, formatDateTime, timeAgo } from '@/lib/format';
import { useApi } from '@/lib/hooks';

const FACET_LABELS: Record<string, string> = { status: 'HTTP status', endpoint: 'Endpoints', host: 'Hosts', version: 'Versions' };

export default function SignaturePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [hours, setHours] = useState(24);
  const { data, error, loading, reload } = useApi<SignatureDetail>(`/signatures/${id}?hours=${hours}`);

  if (error && !data) {
    return (
      <Card>
        <ErrorState message={error.status === 404 ? 'This signature does not exist.' : error.message} onRetry={() => void reload()} />
      </Card>
    );
  }
  if (loading || !data) {
    return (
      <div className="space-y-6" aria-busy="true">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-16 w-full" />
        <Skeleton className="h-72 rounded-xl" />
      </div>
    );
  }
  const s = data.signature;
  const facets = Object.entries(data.facets);

  return (
    <div className="space-y-6">
      <div>
        <Link href="/signatures" className="inline-flex items-center gap-1 text-sm text-muted hover:text-fg">
          <ArrowLeft className="size-3.5" /> Signatures
        </Link>
        <div className="mt-3 flex items-start gap-2">
          <div className="min-w-0 flex-1 rounded-xl border border-border bg-surface px-4 py-3">
            <Template template={s.template} className="text-sm" />
          </div>
          <CopyButton value={s.template} label="Copy template" />
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-muted">
          <LevelBadge level={s.level} />
          <span>{s.service}</span>
          <span>{s.kind === 'http' ? 'access log' : 'application log'}</span>
          <span>first seen {formatDateTime(s.firstSeen)}</span>
          <span>last seen {timeAgo(s.lastSeen)}</span>
          <span>{compact(s.totalCount)} events total</span>
        </div>
        {s.mergedIntoId && (
          <p className="mt-3 flex items-center gap-2 rounded-lg bg-accent/10 px-3 py-2 text-sm text-accent">
            <GitMerge className="size-4" /> Merged into{' '}
            <Link href={`/signatures/${s.mergedIntoId}`} className="font-medium underline">
              its near-duplicate
            </Link>{' '}
            (cosine {s.mergedSimilarity?.toFixed(2)}); its history moved there.
          </p>
        )}
      </div>

      <Card>
        <CardHeader
          title="Occurrences"
          description={`${compact(data.windowCount)} events in the last ${hours} h · ${data.stepSeconds / 60}-minute buckets`}
          action={
            <Select value={hours} onChange={(e) => setHours(Number(e.target.value))} aria-label="Time range">
              <option value={6}>6 h</option>
              <option value={24}>24 h</option>
              <option value={72}>3 days</option>
              <option value={168}>7 days</option>
            </Select>
          }
        />
        <div className="p-4">
          <IncidentChart
            buckets={data.series.map((p) => p.t)}
            series={[{ label: s.template, sublabel: s.service, counts: data.series.map((p) => p.count) }]}
            start={data.anomalies[0]?.startBucket ?? ''}
            end={data.anomalies[0]?.endBucket ?? ''}
            bucketSeconds={data.stepSeconds}
            height={220}
          />
        </div>
      </Card>

      <div className="grid gap-6 lg:grid-cols-2 [&>*]:min-w-0">
        <Card>
          <CardHeader title="Attributes" description={`Facet values in the last ${hours} h`} />
          {facets.length === 0 ? (
            <p className="px-5 py-4 text-sm text-muted">No structured attributes (status, endpoint, host, version) on these lines.</p>
          ) : (
            <div className="grid gap-5 p-5 sm:grid-cols-2">
              {facets.map(([facet, values]) => {
                const max = Math.max(...values.map((v) => v.count));
                return (
                  <div key={facet}>
                    <p className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">{FACET_LABELS[facet] ?? facet}</p>
                    <ul className="space-y-1.5">
                      {values.map((v) => (
                        <li key={v.value} className="text-xs">
                          <div className="flex justify-between gap-2">
                            <span className="truncate font-mono">{v.value}</span>
                            <span className="tabular-nums text-muted">{compact(v.count)}</span>
                          </div>
                          <div className="mt-1 h-1 rounded-full bg-surface-2">
                            <div className="h-full rounded-full bg-accent/70" style={{ width: `${(v.count / max) * 100}%` }} />
                          </div>
                        </li>
                      ))}
                    </ul>
                  </div>
                );
              })}
            </div>
          )}
        </Card>
        <Card>
          <CardHeader title="Similar signatures" description={`Nearest neighbours by embedding (${data.vectorBackend})`} />
          {data.similar.length === 0 ? (
            <EmptyState icon={<GitMerge className="size-5" />} title="No neighbours" description="This is the only signature so far." />
          ) : (
            <ul className="divide-y divide-border">
              {data.similar.map((n) => (
                <li key={n.id}>
                  <Link href={`/signatures/${n.id}`} className="flex items-start justify-between gap-3 px-5 py-3 hover:bg-surface-2/60">
                    <div className="min-w-0">
                      <Template template={n.template} clamp />
                      <p className="mt-1 flex items-center gap-2 text-xs text-muted">
                        <LevelBadge level={n.level} /> {n.service}
                      </p>
                    </div>
                    <span className="shrink-0 text-xs tabular-nums text-muted">{n.similarity.toFixed(2)}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
          {data.aliases.length > 0 && (
            <div className="border-t border-border px-5 py-3">
              <p className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">Merged aliases</p>
              <ul className="space-y-2">
                {data.aliases.map((a) => (
                  <li key={a.id} className="flex items-start justify-between gap-3">
                    <Template template={a.template} clamp className="text-muted" />
                    <Badge tone="accent">{a.mergedSimilarity?.toFixed(2)}</Badge>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Card>
      </div>

      {data.anomalies.length > 0 && (
        <Card>
          <CardHeader title="Anomaly history" />
          <ul className="divide-y divide-border">
            {data.anomalies.map((a) => (
              <li key={a.id}>
                <Link href={`/incidents/${a.incidentId}`} className="flex flex-wrap items-center justify-between gap-2 px-5 py-3 text-sm hover:bg-surface-2/60">
                  <span className="flex items-center gap-2">
                    <Badge tone={a.kind === 'SPIKE' ? 'warn' : 'accent'}>{a.kind === 'SPIKE' ? 'spike' : 'new signature'}</Badge>
                    {formatDateTime(a.startBucket)}
                  </span>
                  <span className="text-muted">
                    peak {a.peakCount}
                    {a.kind === 'SPIKE' && ` vs ${a.expected} expected · z ${a.score.toFixed(1)}`}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card>
        <CardHeader title="Recent sample lines" />
        {data.samples.length === 0 ? (
          <p className="px-5 py-4 text-sm text-muted">No samples retained.</p>
        ) : (
          <pre className="overflow-x-auto p-5 font-mono text-xs leading-relaxed">{data.samples.map((x) => x.line).join('\n')}</pre>
        )}
      </Card>
    </div>
  );
}
