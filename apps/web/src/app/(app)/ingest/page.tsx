'use client';

import { KeyRound, Plus, Send, Trash2 } from 'lucide-react';
import { useState, useSyncExternalStore, type FormEvent } from 'react';

const noopSubscribe = () => () => {};
import { toast } from 'sonner';
import { useAuth } from '@/components/auth';
import { Badge, Button, Card, CardHeader, Code, CopyButton, Dialog, EmptyState, Field, Input, PageHeader, Select, TableSkeleton, td, th } from '@/components/ui';
import { ApiError, api, type ApiKey, type LogFormat } from '@/lib/api';
import { timeAgo } from '@/lib/format';
import { EXAMPLES } from '@/lib/examples';
import { useApi } from '@/lib/hooks';

function SendLogs() {
  const [format, setFormat] = useState<LogFormat>('auto');
  const [service, setService] = useState('');
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const lines = text.split('\n').filter((l) => l.trim());
    if (!lines.length) {
      toast.error('Paste at least one log line');
      return;
    }
    setSending(true);
    try {
      const res = await api<{ accepted: number; entryId: string }>('/ingest', { method: 'POST', json: { lines, format, ...(service.trim() && { service: service.trim() }) } });
      toast.success(`Queued ${res.accepted} line${res.accepted === 1 ? '' : 's'} (stream entry ${res.entryId})`);
      setText('');
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Could not send logs');
    } finally {
      setSending(false);
    }
  };

  return (
    <Card>
      <CardHeader title="Paste logs" description="Lines go through the same pipeline as API ingestion: Redis stream → parser → Drain → detector." />
      <form onSubmit={submit} className="space-y-4 p-5">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Format">
            <Select value={format} onChange={(e) => setFormat(e.target.value as LogFormat)} className="w-full">
              <option value="auto">Auto-detect per line</option>
              <option value="json">JSON lines</option>
              <option value="nginx">nginx access log</option>
              <option value="apache">Apache access log</option>
              <option value="syslog">Syslog (RFC 3164 / 5424)</option>
              <option value="plain">Plain text</option>
            </Select>
          </Field>
          <Field label="Service" hint="Used when a line doesn't name its service">
            <Input value={service} onChange={(e) => setService(e.target.value)} placeholder="checkout-service" maxLength={100} />
          </Field>
        </div>
        <Field label="Log lines">
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={9}
            spellCheck={false}
            className="w-full rounded-lg border border-border bg-surface px-3 py-2 font-mono text-xs focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20"
            placeholder="One log line per line. Indented stack frames are folded into the previous line."
          />
        </Field>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted">
            Examples:
            {(Object.keys(EXAMPLES) as (keyof typeof EXAMPLES)[]).map((f) => (
              <button
                key={f}
                type="button"
                onClick={() => {
                  setFormat(f);
                  setService(EXAMPLES[f].service);
                  setText(EXAMPLES[f].lines);
                }}
                className="rounded-md border border-border px-2 py-1 font-medium hover:bg-surface-2 hover:text-fg"
              >
                {f}
              </button>
            ))}
          </div>
          <Button type="submit" variant="primary" loading={sending}>
            <Send className="size-3.5" /> Send
          </Button>
        </div>
      </form>
    </Card>
  );
}

function ApiKeys() {
  const { data, loading, reload } = useApi<{ data: ApiKey[] }>('/api-keys');
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [created, setCreated] = useState<string>();
  const [busy, setBusy] = useState(false);

  const create = async () => {
    setBusy(true);
    try {
      const res = await api<{ key: string }>('/api-keys', { method: 'POST', json: { name } });
      setCreated(res.key);
      setName('');
      await reload();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Could not create the key');
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (key: ApiKey) => {
    if (!window.confirm(`Revoke "${key.name}"? Shippers using it will get 401 immediately.`)) return;
    try {
      await api(`/api-keys/${key.id}`, { method: 'DELETE' });
      toast.success('Key revoked');
      await reload();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Could not revoke the key');
    }
  };

  return (
    <Card>
      <CardHeader
        title="Ingestion API keys"
        description="Only a SHA-256 hash is stored; the key is shown once."
        action={
          <Button size="sm" onClick={() => (setCreated(undefined), setOpen(true))}>
            <Plus className="size-3.5" /> New key
          </Button>
        }
      />
      {loading || !data ? (
        <TableSkeleton rows={2} cols={4} />
      ) : data.data.length === 0 ? (
        <EmptyState icon={<KeyRound className="size-5" />} title="No API keys" description="Create a key for each log shipper (Vector, Fluent Bit, a cron job…)." />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px]">
            <thead className="border-b border-border">
              <tr>
                <th className={th}>Name</th>
                <th className={th}>Key</th>
                <th className={th}>Last used</th>
                <th className={th} />
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {data.data.map((k) => (
                <tr key={k.id}>
                  <td className={td}>{k.name}</td>
                  <td className={td}>
                    <code className="font-mono text-xs">{k.prefix}…</code>
                  </td>
                  <td className={td}>{k.revokedAt ? <Badge tone="err">revoked</Badge> : <span className="text-muted">{timeAgo(k.lastUsedAt)}</span>}</td>
                  <td className={`${td} text-right`}>
                    {!k.revokedAt && (
                      <Button size="sm" variant="danger" onClick={() => void revoke(k)} aria-label={`Revoke ${k.name}`}>
                        <Trash2 className="size-3.5" />
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title={created ? 'Copy your new key' : 'New ingestion key'}
        footer={
          created ? (
            <Button variant="primary" onClick={() => setOpen(false)}>
              Done
            </Button>
          ) : (
            <>
              <Button onClick={() => setOpen(false)}>Cancel</Button>
              <Button variant="primary" loading={busy} disabled={!name.trim()} onClick={() => void create()}>
                Create
              </Button>
            </>
          )
        }
      >
        {created ? (
          <div className="space-y-2">
            <p className="text-sm text-muted">This is the only time the key is shown.</p>
            <div className="flex items-center gap-2 rounded-lg bg-surface-2 p-2">
              <code className="min-w-0 flex-1 break-all font-mono text-xs">{created}</code>
              <CopyButton value={created} label="Copy key" />
            </div>
          </div>
        ) : (
          <Field label="Name">
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="vector-prod" maxLength={100} autoFocus />
          </Field>
        )}
      </Dialog>
    </Card>
  );
}

export default function IngestPage() {
  const { can } = useAuth();
  // Server and first client render agree on the placeholder; the real origin follows after hydration.
  const origin = useSyncExternalStore(
    noopSubscribe,
    () => window.location.origin,
    () => 'https://your-host',
  );
  return (
    <>
      <PageHeader title="Send logs" description="Ship logs over HTTP with an API key, or paste a few lines to try the pipeline." />
      <div className="grid gap-6 xl:grid-cols-2 [&>*]:min-w-0">
        {can('ANALYST') ? (
          <SendLogs />
        ) : (
          <Card>
            <EmptyState icon={<Send className="size-5" />} title="Analyst role required" description="Ask an admin for the ANALYST role to paste logs here, or use an API key." />
          </Card>
        )}
        <Card>
          <CardHeader title="HTTP ingestion" description="POST batches of up to 5,000 lines; 202 means queued on the stream." />
          <div className="space-y-4 p-5 text-sm">
            <p className="text-muted">Raw lines (nginx, apache, syslog, plain or JSON lines):</p>
            <Code>{`curl -X POST "${origin}/api/ingest?format=nginx&service=edge-nginx" \\
  -H "X-API-Key: lad_…" -H "Content-Type: text/plain" \\
  --data-binary @/var/log/nginx/access.log`}</Code>
            <p className="text-muted">Structured events:</p>
            <Code>{`curl -X POST "${origin}/api/ingest" \\
  -H "Authorization: Bearer lad_…" -H "Content-Type: application/json" \\
  -d '{"service":"checkout","events":[{"level":"error","message":"Payment timeout"}]}'`}</Code>
            <p className="text-xs text-muted">
              Over the per-key rate limit you get <code>429</code>; when the pipeline is behind you get <code>503 BACKPRESSURE</code> with <code>Retry-After</code>.
            </p>
          </div>
        </Card>
      </div>
      {can('ADMIN') && (
        <div className="mt-6">
          <ApiKeys />
        </div>
      )}
    </>
  );
}
