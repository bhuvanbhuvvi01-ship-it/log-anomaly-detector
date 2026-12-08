'use client';

import { ShieldCheck, Sparkles } from 'lucide-react';
import Link from 'next/link';
import { useState } from 'react';
import { SeverityBadge, StatusBadge } from '@/components/signal';
import { Button, Card, EmptyState, ErrorState, PageHeader, Select, TableSkeleton, td, th } from '@/components/ui';
import type { IncidentSummary, Paged } from '@/lib/api';
import { formatDateTime, formatDuration, timeAgo } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useLiveEvents } from '@/lib/live';

export default function IncidentsPage() {
  const [status, setStatus] = useState('');
  const [severity, setSeverity] = useState('');
  const [page, setPage] = useState(1);
  const qs = new URLSearchParams({ page: String(page), pageSize: '20', ...(status && { status }), ...(severity && { severity }) });
  const { data, error, loading, reload } = useApi<Paged<IncidentSummary>>(`/incidents?${qs}`);
  useLiveEvents('/api/live', ['incident.created', 'incident.updated'], () => void reload());

  return (
    <>
      <PageHeader
        title="Incidents"
        description="Co-occurring anomalies grouped together, each with a drafted root-cause summary."
        action={
          <div className="flex flex-wrap gap-2">
            <Select value={status} onChange={(e) => (setStatus(e.target.value), setPage(1))} aria-label="Status">
              <option value="">All statuses</option>
              <option value="OPEN">Open</option>
              <option value="ACKNOWLEDGED">Acknowledged</option>
              <option value="RESOLVED">Resolved</option>
            </Select>
            <Select value={severity} onChange={(e) => (setSeverity(e.target.value), setPage(1))} aria-label="Severity">
              <option value="">All severities</option>
              <option value="CRITICAL">Critical</option>
              <option value="HIGH">High</option>
              <option value="MEDIUM">Medium</option>
              <option value="LOW">Low</option>
            </Select>
          </div>
        }
      />
      <Card>
        {error && !data ? (
          <ErrorState message={error.message} onRetry={() => void reload()} />
        ) : loading || !data ? (
          <TableSkeleton rows={6} cols={5} />
        ) : data.data.length === 0 ? (
          <EmptyState
            icon={<ShieldCheck className="size-5" />}
            title={status || severity ? 'No incidents match these filters' : 'No incidents yet'}
            description="When a signature spikes or a never-seen-before error appears, the detector opens an incident here."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px]">
              <thead className="border-b border-border">
                <tr>
                  <th className={th}>Incident</th>
                  <th className={th}>Severity</th>
                  <th className={th}>Status</th>
                  <th className={th}>Started</th>
                  <th className={th}>Duration</th>
                  <th className={th}>Signals</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {data.data.map((inc) => (
                  <tr key={inc.id} className="hover:bg-surface-2/60">
                    <td className={td}>
                      <Link href={`/incidents/${inc.id}`} className="font-medium hover:text-accent">
                        {inc.title}
                      </Link>
                      <p className="mt-0.5 text-xs text-muted">{inc.services.join(' · ')}</p>
                    </td>
                    <td className={td}>
                      <SeverityBadge severity={inc.severity} />
                    </td>
                    <td className={td}>
                      <StatusBadge status={inc.status} />
                    </td>
                    <td className={td} title={formatDateTime(inc.startedAt)}>
                      {timeAgo(inc.startedAt)}
                    </td>
                    <td className={td}>{formatDuration(inc.startedAt, inc.lastActivityAt)}</td>
                    <td className={td}>
                      <span className="inline-flex items-center gap-1.5 text-xs text-muted">
                        {inc.anomalyCount} anomal{inc.anomalyCount === 1 ? 'y' : 'ies'}
                        {inc.hasNewSignature && (
                          <span className="inline-flex items-center gap-0.5 rounded bg-accent/10 px-1 py-0.5 text-accent">
                            <Sparkles className="size-3" /> new
                          </span>
                        )}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.totalPages > 1 && (
          <div className="flex items-center justify-between border-t border-border px-5 py-3 text-sm text-muted">
            <span>
              Page {data.page} of {data.totalPages} · {data.total} incidents
            </span>
            <div className="flex gap-2">
              <Button size="sm" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                Previous
              </Button>
              <Button size="sm" disabled={page >= data.totalPages} onClick={() => setPage((p) => p + 1)}>
                Next
              </Button>
            </div>
          </div>
        )}
      </Card>
    </>
  );
}
