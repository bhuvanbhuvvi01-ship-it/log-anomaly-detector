'use client';

import clsx from 'clsx';
import { FileSearch, Search, Sparkles } from 'lucide-react';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { Sparkline } from '@/components/charts';
import { LevelBadge, Template } from '@/components/signal';
import { Badge, Button, Card, EmptyState, ErrorState, Input, PageHeader, Select, TableSkeleton, td, th } from '@/components/ui';
import type { Paged, SignatureListItem } from '@/lib/api';
import { compact, timeAgo } from '@/lib/format';
import { useApi } from '@/lib/hooks';

interface Facets {
  services: string[];
  levels: { level: string; count: number }[];
}

export default function SignaturesPage() {
  const [input, setInput] = useState('');
  const [q, setQ] = useState('');
  const [semantic, setSemantic] = useState(false);
  const [service, setService] = useState('');
  const [level, setLevel] = useState('');
  const [sort, setSort] = useState('volume');
  const [page, setPage] = useState(1);

  // Debounce typing into the query.
  useEffect(() => {
    const t = setTimeout(() => {
      setQ(input.trim());
      setPage(1);
    }, 300);
    return () => clearTimeout(t);
  }, [input]);

  const { data: facets } = useApi<Facets>('/signatures/facets');
  const useSemantic = semantic && q.length > 0;
  const qs = new URLSearchParams({
    page: String(page),
    pageSize: '25',
    sort,
    ...(q && { q }),
    ...(useSemantic && { semantic: 'true' }),
    ...(service && { service }),
    ...(level && { level }),
  });
  const { data, error, loading, reload } = useApi<Paged<SignatureListItem> & { vectorBackend?: string }>(`/signatures?${qs}`);

  return (
    <>
      <PageHeader title="Signatures" description="Every log template mined by Drain, per service and level. Search by text or by meaning." />
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <div className="relative min-w-[240px] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-muted" />
            <Input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder={semantic ? 'Describe it: "database connection timeout"' : 'Filter templates…'}
              className="pl-8"
              aria-label="Search signatures"
            />
          </div>
          <button
            onClick={() => setSemantic((s) => !s)}
            aria-pressed={semantic}
            className={clsx(
              'inline-flex h-9 items-center gap-1.5 rounded-lg border px-3 text-sm transition-colors',
              semantic ? 'border-accent bg-accent/10 text-accent' : 'border-border bg-surface text-muted hover:text-fg',
            )}
            title="Rank by embedding similarity instead of substring match"
          >
            <Sparkles className="size-3.5" /> Semantic
          </button>
          <Select value={service} onChange={(e) => (setService(e.target.value), setPage(1))} aria-label="Service">
            <option value="">All services</option>
            {facets?.services.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </Select>
          <Select value={level} onChange={(e) => (setLevel(e.target.value), setPage(1))} aria-label="Level">
            <option value="">All levels</option>
            {facets?.levels.map((l) => (
              <option key={l.level} value={l.level}>
                {l.level} ({l.count})
              </option>
            ))}
          </Select>
          {!useSemantic && (
            <Select value={sort} onChange={(e) => (setSort(e.target.value), setPage(1))} aria-label="Sort">
              <option value="volume">Most events (24 h)</option>
              <option value="total">Most events (all time)</option>
              <option value="recent">Recently seen</option>
              <option value="new">Newest</option>
            </Select>
          )}
        </div>
        {error && !data ? (
          <ErrorState message={error.message} onRetry={() => void reload()} />
        ) : loading || !data ? (
          <TableSkeleton rows={8} cols={5} />
        ) : data.data.length === 0 ? (
          <EmptyState
            icon={<FileSearch className="size-5" />}
            title={q || service || level ? 'No matching signatures' : 'No signatures yet'}
            description={q || service || level ? 'Try a broader search or clear the filters.' : 'Send logs to the ingestion API; templates appear here within seconds.'}
            action={
              !(q || service || level) ? (
                <Link href="/ingest">
                  <Button variant="primary">Send logs</Button>
                </Link>
              ) : undefined
            }
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[860px]">
              <thead className="border-b border-border">
                <tr>
                  <th className={th}>Template</th>
                  <th className={th}>Service</th>
                  <th className={clsx(th, 'text-right')}>{useSemantic ? 'Similarity' : '24 h'}</th>
                  <th className={th}>Trend (24 h)</th>
                  <th className={th}>Last seen</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {data.data.map((s) => (
                  <tr key={s.id} className="hover:bg-surface-2/60">
                    <td className={clsx(td, 'max-w-xl')}>
                      <Link href={`/signatures/${s.id}`} className="block hover:text-accent">
                        <Template template={s.template} clamp />
                      </Link>
                      <div className="mt-1 flex flex-wrap items-center gap-1.5">
                        <LevelBadge level={s.level} />
                        {s.kind === 'http' && <Badge>access log</Badge>}
                        {s.aliasCount > 0 && <Badge tone="accent">+{s.aliasCount} merged</Badge>}
                        {s.openAnomalies > 0 && <Badge tone="err">anomalous</Badge>}
                      </div>
                    </td>
                    <td className={clsx(td, 'whitespace-nowrap text-muted')}>{s.service}</td>
                    <td className={clsx(td, 'text-right tabular-nums')}>{useSemantic && s.similarity != null ? s.similarity.toFixed(2) : compact(s.windowCount)}</td>
                    <td className={clsx(td, 'w-32')}>
                      <Sparkline values={s.series} tone={s.level === 'ERROR' || s.level === 'FATAL' ? 'err' : s.level === 'WARN' ? 'warn' : 'accent'} />
                    </td>
                    <td className={clsx(td, 'whitespace-nowrap text-muted')}>{timeAgo(s.lastSeen)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && (data.totalPages > 1 || useSemantic) && (
          <div className="flex items-center justify-between border-t border-border px-5 py-3 text-sm text-muted">
            <span>{useSemantic ? `Ranked by cosine similarity (${data.vectorBackend})` : `Page ${data.page} of ${data.totalPages} · ${data.total} signatures`}</span>
            {!useSemantic && (
              <div className="flex gap-2">
                <Button size="sm" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                  Previous
                </Button>
                <Button size="sm" disabled={page >= data.totalPages} onClick={() => setPage((p) => p + 1)}>
                  Next
                </Button>
              </div>
            )}
          </div>
        )}
      </Card>
    </>
  );
}
