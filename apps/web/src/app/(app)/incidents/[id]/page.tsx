'use client';

import clsx from 'clsx';
import { ArrowLeft, Bot, CheckCircle2, Eye, RefreshCw, RotateCcw, Sparkles } from 'lucide-react';
import Link from 'next/link';
import { use, useState } from 'react';
import { toast } from 'sonner';
import { useAuth } from '@/components/auth';
import { IncidentChart } from '@/components/charts';
import { LevelBadge, Markdown, SeverityBadge, StatusBadge, Template } from '@/components/signal';
import { Badge, Button, Card, CardHeader, ErrorState, Skeleton, td, th } from '@/components/ui';
import { ApiError, api, type IncidentDetail, type IncidentStatus } from '@/lib/api';
import { formatDateTime, formatDuration, formatTime, timeAgo } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useLiveEvents } from '@/lib/live';

const CONFIDENCE_WIDTH = (c: number) => `${Math.round(c * 100)}%`;

export default function IncidentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { can } = useAuth();
  const { data, error, loading, reload } = useApi<IncidentDetail>(`/incidents/${id}`);
  const [busy, setBusy] = useState<string>();
  useLiveEvents('/api/live', ['incident.updated'], (_, payload) => {
    if ((payload as { id: string }).id === id) void reload();
  });

  const setStatus = async (status: IncidentStatus) => {
    setBusy(status);
    try {
      await api(`/incidents/${id}`, { method: 'PATCH', json: { status } });
      toast.success(`Incident ${status.toLowerCase()}`);
      await reload();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Could not update the incident');
    } finally {
      setBusy(undefined);
    }
  };

  const regenerate = async () => {
    setBusy('summary');
    try {
      await api(`/incidents/${id}/summary`, { method: 'POST' });
      toast.success('Summary redrafted');
      await reload();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Could not redraft the summary');
    } finally {
      setBusy(undefined);
    }
  };

  if (error && !data) {
    return (
      <Card>
        <ErrorState message={error.status === 404 ? 'This incident does not exist (it may have been merged away).' : error.message} onRetry={() => void reload()} />
      </Card>
    );
  }
  if (loading || !data) {
    return (
      <div className="space-y-6" aria-busy="true">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-9 w-2/3" />
        <div className="grid gap-6 xl:grid-cols-[1.4fr_1fr] [&>*]:min-w-0">
          <Skeleton className="h-96 rounded-xl" />
          <Skeleton className="h-96 rounded-xl" />
        </div>
      </div>
    );
  }

  const inc = data.incident;
  const hypotheses = data.summaryData?.hypotheses ?? [];
  const chartSeries = data.chart.series.map((s) => ({
    label: s.template,
    sublabel: `${s.service}${s.role === 'correlated' ? ` · correlated r=${s.correlation?.toFixed(2)}` : ''}`,
    counts: s.counts,
    expected: s.expected,
    dashed: s.role === 'correlated',
  }));

  return (
    <div className="space-y-6">
      <div>
        <Link href="/incidents" className="inline-flex items-center gap-1 text-sm text-muted hover:text-fg">
          <ArrowLeft className="size-3.5" /> Incidents
        </Link>
        <div className="mt-3 flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <SeverityBadge severity={inc.severity} />
              <StatusBadge status={inc.status} />
              {inc.hasNewSignature && (
                <Badge tone="accent">
                  <Sparkles className="size-3" /> new signature
                </Badge>
              )}
            </div>
            <h1 className="mt-2 text-xl font-semibold tracking-tight">{inc.title}</h1>
            <p className="mt-1 text-sm text-muted">
              Started {formatDateTime(inc.startedAt)} ({timeAgo(inc.startedAt)}) · lasted {formatDuration(inc.startedAt, inc.lastActivityAt)} · {inc.services.join(', ')}
            </p>
          </div>
          {can('ANALYST') && (
            <div className="flex flex-wrap gap-2">
              {inc.status === 'OPEN' && (
                <Button size="sm" loading={busy === 'ACKNOWLEDGED'} onClick={() => void setStatus('ACKNOWLEDGED')}>
                  <Eye className="size-3.5" /> Acknowledge
                </Button>
              )}
              {inc.status !== 'RESOLVED' ? (
                <Button size="sm" variant="primary" loading={busy === 'RESOLVED'} onClick={() => void setStatus('RESOLVED')}>
                  <CheckCircle2 className="size-3.5" /> Resolve
                </Button>
              ) : (
                <Button size="sm" loading={busy === 'OPEN'} onClick={() => void setStatus('OPEN')}>
                  <RotateCcw className="size-3.5" /> Reopen
                </Button>
              )}
            </div>
          )}
        </div>
      </div>

      <div className="grid gap-6 xl:grid-cols-[1.35fr_1fr] [&>*]:min-w-0">
        <Card>
          <CardHeader
            title={
              <span className="flex items-center gap-2">
                <Bot className="size-4 text-accent" /> Drafted root-cause summary
              </span>
            }
            description={
              data.summaryGeneratedAt
                ? `${data.summaryModel ? `LLM · ${data.summaryModel}` : 'Local deterministic summarizer'} · drafted ${timeAgo(data.summaryGeneratedAt)}`
                : 'Not drafted yet'
            }
            action={
              can('ANALYST') ? (
                <Button size="sm" variant="ghost" loading={busy === 'summary'} onClick={() => void regenerate()} aria-label="Redraft summary">
                  <RefreshCw className="size-3.5" /> Redraft
                </Button>
              ) : undefined
            }
          />
          <div className="px-5 py-4">
            {data.summaryError && <p className="mb-3 rounded-lg bg-warn/10 px-3 py-2 text-xs text-warn">{data.summaryError}</p>}
            {data.summary ? <Markdown source={data.summary} /> : <p className="text-sm text-muted">The summary is drafted on the next detector cycle.</p>}
          </div>
        </Card>

        <div className="space-y-6">
          <Card>
            <CardHeader title="Hypotheses" description="Ranked by the evidence in the logs" />
            <ul className="divide-y divide-border">
              {hypotheses.length === 0 && <li className="px-5 py-4 text-sm text-muted">No hypotheses yet.</li>}
              {hypotheses.map((h) => (
                <li key={h.key} className="px-5 py-3.5">
                  <div className="flex items-center justify-between gap-3">
                    <p className="text-sm font-medium">{h.title}</p>
                    <span className={clsx('text-xs font-medium', h.label === 'high' ? 'text-err' : h.label === 'medium' ? 'text-warn' : 'text-muted')}>{h.label}</span>
                  </div>
                  <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-2" role="meter" aria-valuenow={h.confidence} aria-valuemin={0} aria-valuemax={1} aria-label={`${h.title} confidence`}>
                    <div className="h-full rounded-full bg-accent" style={{ width: CONFIDENCE_WIDTH(h.confidence) }} />
                  </div>
                </li>
              ))}
            </ul>
          </Card>
          {data.chart.deploys.length > 0 && (
            <Card>
              <CardHeader title="Deployments nearby" />
              <ul className="divide-y divide-border text-sm">
                {data.chart.deploys.map((d) => (
                  <li key={d.at + d.service} className="flex justify-between gap-3 px-5 py-3">
                    <span>
                      {d.service} <span className="font-mono text-xs text-muted">{d.version}</span>
                    </span>
                    <span className="text-muted">{formatTime(d.at)}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </div>
      </div>

      <Card>
        <CardHeader title="Signals around the incident" description="Events per bucket for each anomalous signature (solid) and correlated ones (dashed); dotted lines are the expected level. Click a legend entry to toggle it." />
        <div className="p-4">
          <IncidentChart
            buckets={data.chart.buckets}
            series={chartSeries}
            start={data.chart.start}
            end={data.chart.end}
            bucketSeconds={data.chart.bucketSeconds}
            markers={data.chart.deploys.map((d) => ({ at: d.at, label: `deploy ${d.version ?? ''}`.trim() }))}
          />
        </div>
      </Card>

      <Card>
        <CardHeader title="Anomalies" description="Per signature: spike episodes and never-seen-before signatures" />
        <div className="overflow-x-auto">
          <table className="w-full min-w-[820px]">
            <thead className="border-b border-border">
              <tr>
                <th className={th}>Signature</th>
                <th className={th}>Kind</th>
                <th className={th}>Peak</th>
                <th className={th}>Expected</th>
                <th className={th}>Robust z</th>
                <th className={th}>First seen</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {data.anomalies.map((a) => (
                <tr key={a.id}>
                  <td className={clsx(td, 'max-w-md')}>
                    <Link href={`/signatures/${a.signatureId}`} className="hover:text-accent">
                      <Template template={a.template} clamp />
                    </Link>
                    <p className="mt-1 flex items-center gap-2 text-xs text-muted">
                      <LevelBadge level={a.level} /> {a.service}
                    </p>
                  </td>
                  <td className={td}>
                    <Badge tone={a.kind === 'SPIKE' ? 'warn' : 'accent'}>{a.kind === 'SPIKE' ? 'spike' : 'new signature'}</Badge>
                  </td>
                  <td className={clsx(td, 'tabular-nums')}>{a.peakCount}</td>
                  <td className={clsx(td, 'tabular-nums text-muted')}>{a.kind === 'SPIKE' ? a.expected : '—'}</td>
                  <td className={clsx(td, 'tabular-nums')}>{a.kind === 'SPIKE' ? a.score.toFixed(1) : '—'}</td>
                  <td className={clsx(td, 'text-muted')}>{formatDateTime(a.firstSeen)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      {data.samples.length > 0 && (
        <Card>
          <CardHeader title="Sample lines" description="Raw lines captured during the incident" />
          <div className="space-y-4 p-5">
            {data.samples.map((s) => (
              <div key={s.signatureId}>
                <p className="mb-1.5 text-xs text-muted">
                  {s.service} · <Template template={s.template} className="text-xs" />
                </p>
                <pre className="overflow-x-auto rounded-lg bg-surface-2 p-3 font-mono text-xs leading-relaxed">{s.lines.join('\n')}</pre>
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
}
