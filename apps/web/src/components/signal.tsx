'use client';

import clsx from 'clsx';
import type { IncidentStatus, Level, Severity } from '@/lib/api';
import { templateParts } from '@/lib/format';
import { parseMarkdown, type Inline } from '@/lib/markdown';
import { Badge } from './ui';

const LEVEL_TONE: Record<Level, 'neutral' | 'accent' | 'warn' | 'err'> = {
  DEBUG: 'neutral',
  INFO: 'accent',
  WARN: 'warn',
  ERROR: 'err',
  FATAL: 'err',
};

export function LevelBadge({ level }: { level: Level }) {
  return <Badge tone={LEVEL_TONE[level]}>{level}</Badge>;
}

const SEVERITY_CLASS: Record<Severity, string> = {
  LOW: 'bg-surface-2 text-muted',
  MEDIUM: 'bg-warn/10 text-warn',
  HIGH: 'bg-err/10 text-err',
  CRITICAL: 'bg-crit text-white',
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  return (
    <span className={clsx('inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs font-semibold', SEVERITY_CLASS[severity])}>
      {severity.toLowerCase()}
    </span>
  );
}

const STATUS_CLASS: Record<IncidentStatus, string> = {
  OPEN: 'text-err',
  ACKNOWLEDGED: 'text-warn',
  RESOLVED: 'text-ok',
};

export function StatusBadge({ status }: { status: IncidentStatus }) {
  return (
    <span className={clsx('inline-flex items-center gap-1.5 text-xs font-medium', STATUS_CLASS[status])}>
      <span className={clsx('size-1.5 rounded-full bg-current', status === 'OPEN' && 'animate-pulse')} aria-hidden />
      {status.toLowerCase()}
    </span>
  );
}

/** A log template with its variable placeholders (<NUM>, <*>, …) visually de-emphasised. */
export function Template({ template, className, clamp }: { template: string; className?: string; clamp?: boolean }) {
  return (
    <code className={clsx('font-mono text-[13px] leading-snug break-words', clamp && 'line-clamp-2', className)} title={template}>
      {templateParts(template).map((p, i) =>
        p.variable ? (
          <span key={i} className="rounded bg-accent/10 px-0.5 text-accent">
            {p.text}
          </span>
        ) : (
          <span key={i}>{p.text}</span>
        ),
      )}
    </code>
  );
}

function renderInline(inline: Inline[]) {
  return inline.map((part, i) =>
    part.type === 'bold' ? (
      <strong key={i} className="font-semibold">
        {part.text}
      </strong>
    ) : part.type === 'code' ? (
      <code key={i} className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[12.5px]">
        {part.text}
      </code>
    ) : (
      <span key={i}>{part.text}</span>
    ),
  );
}

/** Renders the drafted summary (a small Markdown subset) without injecting HTML. */
export function Markdown({ source }: { source: string }) {
  return (
    <div className="space-y-3 text-sm leading-relaxed">
      {parseMarkdown(source).map((block, i) => {
        if (block.type === 'heading') {
          return (
            <h3 key={i} className="pt-2 text-xs font-semibold uppercase tracking-wide text-muted">
              {renderInline(block.inline)}
            </h3>
          );
        }
        if (block.type === 'code') {
          return (
            <pre key={i} className="overflow-x-auto rounded-lg bg-surface-2 p-3 font-mono text-xs leading-relaxed">
              {block.text}
            </pre>
          );
        }
        if (block.type === 'list') {
          const List = block.ordered ? 'ol' : 'ul';
          return (
            <List key={i} className={clsx('space-y-1.5 pl-5', block.ordered ? 'list-decimal' : 'list-disc')}>
              {block.items.map((item, j) => (
                <li key={j}>
                  {renderInline(item.inline)}
                  {item.children.length > 0 && (
                    <ul className="mt-1 list-[circle] space-y-1 pl-5 text-muted">
                      {item.children.map((c, k) => (
                        <li key={k}>{renderInline(c)}</li>
                      ))}
                    </ul>
                  )}
                </li>
              ))}
            </List>
          );
        }
        return <p key={i}>{renderInline(block.inline)}</p>;
      })}
    </div>
  );
}

const TONE_TEXT = { err: 'text-err', warn: 'text-warn', ok: 'text-ok' } as const;

export function Stat({ label, value, hint, tone }: { label: string; value: string; hint?: string; tone?: 'err' | 'warn' | 'ok' }) {
  return (
    <div className="rounded-xl border border-border bg-surface px-4 py-3.5">
      <p className="text-xs font-medium text-muted">{label}</p>
      <p className={clsx('mt-1 text-2xl font-semibold tabular-nums tracking-tight', tone && TONE_TEXT[tone])}>{value}</p>
      {hint && <p className="mt-0.5 text-xs text-muted">{hint}</p>}
    </div>
  );
}
