'use client';

import { Lock, RotateCcw, Save, Users } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import { useAuth } from '@/components/auth';
import { Badge, Button, Card, CardHeader, ErrorState, PageHeader, Select, Skeleton, TableSkeleton, td, th } from '@/components/ui';
import { ApiError, api, type DetectorConfig, type Role, type User } from '@/lib/api';
import { diffConfig } from '@/lib/config';
import { formatDateTime } from '@/lib/format';
import { useApi } from '@/lib/hooks';

type Key = keyof DetectorConfig;
interface FieldSpec {
  key: Key;
  label: string;
  hint: string;
  step?: number;
  options?: string[];
}

const GROUPS: { title: string; description: string; fields: FieldSpec[] }[] = [
  {
    title: 'Spike rule',
    description: 'A bucket is a spike only if every guard passes.',
    fields: [
      { key: 'zThreshold', label: 'Robust z threshold', hint: '(x − median) / max(1.4826·MAD, √(median+1))', step: 0.5 },
      { key: 'ewmaThreshold', label: 'EWMA z threshold', hint: 'Blocks slow ramps; skipped while an episode continues', step: 0.5 },
      { key: 'ewmaAlpha', label: 'EWMA α', hint: 'Weight of the newest bucket (0–1]', step: 0.05 },
      { key: 'minVolume', label: 'Minimum volume', hint: 'Events per bucket before anything counts', step: 1 },
      { key: 'minRatio', label: 'Minimum ratio', hint: 'Observed ÷ expected', step: 0.5 },
      { key: 'baselineBuckets', label: 'Baseline window', hint: 'Buckets of sliding history', step: 1 },
      { key: 'minBaselineBuckets', label: 'Minimum history', hint: 'Buckets before a signature is judged', step: 1 },
    ],
  },
  {
    title: 'Seasonality',
    description: 'Compare against the same time of day on previous days instead of the last hour.',
    fields: [
      { key: 'seasonality', label: 'Mode', hint: 'none = sliding window', options: ['none', 'daily'] },
      { key: 'seasonalPeriods', label: 'Days compared', hint: 'Previous days at the same time', step: 1 },
      { key: 'seasonalHalfWindow', label: 'Window ± buckets', hint: 'Around the same time of day', step: 1 },
    ],
  },
  {
    title: 'New signatures',
    description: 'Messages that have never been seen before.',
    fields: [
      { key: 'newSignatureEnabled', label: 'Enabled', hint: '', options: ['true', 'false'] },
      { key: 'newSignatureMinLevel', label: 'Minimum level', hint: '', options: ['DEBUG', 'INFO', 'WARN', 'ERROR', 'FATAL'] },
      { key: 'newSignatureMinCount', label: 'Minimum occurrences', hint: 'Within the qualification window', step: 1 },
      { key: 'newSignatureWindowBuckets', label: 'Qualification window', hint: 'Buckets after first sight', step: 1 },
      { key: 'newSignatureTrackBuckets', label: 'Tracking window', hint: 'Keeps its incident active while it recurs', step: 1 },
      { key: 'warmupBuckets', label: 'Warm-up', hint: 'History needed before anything is "new"', step: 1 },
    ],
  },
  {
    title: 'Merging & grouping',
    description: 'Near-duplicate signatures and incident boundaries.',
    fields: [
      { key: 'mergeEnabled', label: 'Embedding merge', hint: '', options: ['true', 'false'] },
      { key: 'mergeThreshold', label: 'Merge cosine', hint: 'Similarity to fold near-duplicates', step: 0.01 },
      { key: 'episodeGapBuckets', label: 'Episode gap', hint: 'Quiet buckets that still continue a spike', step: 1 },
      { key: 'incidentGapMinutes', label: 'Incident gap (min)', hint: 'Anomalies this close share an incident', step: 1 },
      { key: 'incidentQuietMinutes', label: 'Auto-resolve after (min)', hint: 'Without new anomalies', step: 1 },
    ],
  },
];

function DetectorSettings() {
  const { can } = useAuth();
  const admin = can('ADMIN');
  const { data, error, loading, reload } = useApi<{ config: DetectorConfig; defaults: DetectorConfig }>('/detector/config');
  const [draft, setDraft] = useState<Partial<Record<Key, string>>>({});
  const [saving, setSaving] = useState(false);

  if (error && !data) return <ErrorState message={error.message} onRetry={() => void reload()} />;
  if (loading || !data) return <Skeleton className="h-96 rounded-xl" />;

  const value = (k: Key) => draft[k] ?? String(data.config[k]);
  const changes = diffConfig(data.config, draft);
  const save = async () => {
    setSaving(true);
    try {
      await api('/detector/config', { method: 'PATCH', json: changes });
      toast.success('Detector settings saved; they apply on the next cycle');
      setDraft({});
      await reload();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Could not save');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card>
      <CardHeader
        title="Detector"
        description={admin ? 'Only changed fields are sent; everything else keeps its value.' : 'Read-only: admins can tune the detector.'}
        action={
          admin ? (
            <div className="flex gap-2">
              <Button size="sm" variant="ghost" disabled={!Object.keys(changes).length} onClick={() => setDraft({})}>
                <RotateCcw className="size-3.5" /> Discard
              </Button>
              <Button size="sm" variant="primary" loading={saving} disabled={!Object.keys(changes).length} onClick={() => void save()}>
                <Save className="size-3.5" /> Save{Object.keys(changes).length ? ` (${Object.keys(changes).length})` : ''}
              </Button>
            </div>
          ) : (
            <Lock className="size-4 text-muted" />
          )
        }
      />
      <div className="divide-y divide-border">
        {GROUPS.map((g) => (
          <section key={g.title} className="grid gap-4 px-5 py-5 lg:grid-cols-[220px_1fr]">
            <div>
              <h3 className="text-sm font-semibold">{g.title}</h3>
              <p className="mt-1 text-xs text-muted">{g.description}</p>
            </div>
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {g.fields.map((f) => {
                const changed = String(data.config[f.key]) !== String(data.defaults[f.key]);
                return (
                  <label key={f.key} className="block space-y-1">
                    <span className="flex items-center gap-1.5 text-xs font-medium">
                      {f.label}
                      {changed && <Badge tone="accent">custom</Badge>}
                    </span>
                    {f.options ? (
                      <Select value={value(f.key)} disabled={!admin} onChange={(e) => setDraft((d) => ({ ...d, [f.key]: e.target.value }))} className="w-full">
                        {f.options.map((o) => (
                          <option key={o} value={o}>
                            {o}
                          </option>
                        ))}
                      </Select>
                    ) : (
                      <input
                        type="number"
                        step={f.step}
                        value={value(f.key)}
                        disabled={!admin}
                        onChange={(e) => setDraft((d) => ({ ...d, [f.key]: e.target.value }))}
                        className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm tabular-nums focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20 disabled:opacity-70"
                      />
                    )}
                    {f.hint && <span className="block text-[11px] text-muted">{f.hint}</span>}
                  </label>
                );
              })}
            </div>
          </section>
        ))}
      </div>
    </Card>
  );
}

function Team() {
  const { user } = useAuth();
  const { data, loading, reload } = useApi<{ data: User[] }>('/users');
  const change = async (u: User, role: Role) => {
    try {
      await api(`/users/${u.id}/role`, { method: 'PATCH', json: { role } });
      toast.success(`${u.name} is now ${role.toLowerCase()}`);
      await reload();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Could not change the role');
    }
  };
  return (
    <Card>
      <CardHeader title="Team" description="The first account is the admin; later sign-ups start as viewers." action={<Users className="size-4 text-muted" />} />
      {loading || !data ? (
        <TableSkeleton rows={3} cols={3} />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[520px]">
            <thead className="border-b border-border">
              <tr>
                <th className={th}>Member</th>
                <th className={th}>Joined</th>
                <th className={th}>Role</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {data.data.map((u) => (
                <tr key={u.id}>
                  <td className={td}>
                    <p className="font-medium">{u.name}</p>
                    <p className="text-xs text-muted">{u.email}</p>
                  </td>
                  <td className={`${td} text-muted`}>{formatDateTime(u.createdAt)}</td>
                  <td className={td}>
                    <Select value={u.role} onChange={(e) => void change(u, e.target.value as Role)} aria-label={`Role of ${u.name}`} disabled={u.id === user?.id}>
                      <option value="VIEWER">Viewer: read only</option>
                      <option value="ANALYST">Analyst: triage incidents, send logs</option>
                      <option value="ADMIN">Admin: settings, keys, team</option>
                    </Select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

export default function SettingsPage() {
  const { can } = useAuth();
  return (
    <>
      <PageHeader title="Settings" description="Detector tuning and team access." />
      <div className="space-y-6">
        <DetectorSettings />
        {can('ADMIN') && <Team />}
      </div>
    </>
  );
}
