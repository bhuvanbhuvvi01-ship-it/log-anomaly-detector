'use client';

import clsx from 'clsx';
import { AlertTriangle, FileText, LayoutDashboard, LogOut, Menu, Radar, Send, Settings, X } from 'lucide-react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useState, type ReactNode } from 'react';
import { useAuth } from './auth';
import { ThemeToggle } from './theme-toggle';
import { Badge, Skeleton } from './ui';

const NAV = [
  { href: '/', label: 'Overview', icon: LayoutDashboard },
  { href: '/incidents', label: 'Incidents', icon: AlertTriangle },
  { href: '/signatures', label: 'Signatures', icon: FileText },
  { href: '/ingest', label: 'Send logs', icon: Send },
  { href: '/settings', label: 'Settings', icon: Settings },
];

export function AppShell({ children }: { children: ReactNode }) {
  const { user, loading, logout } = useAuth();
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const isActive = (href: string) => (href === '/' ? pathname === '/' : pathname.startsWith(href));

  const sidebar = (
    <nav className="flex h-full flex-col gap-1 p-3" aria-label="Main">
      <Link href="/" className="mb-4 flex items-center gap-2 px-2 py-1.5">
        <span className="rounded-lg bg-accent p-1.5 text-accent-fg">
          <Radar className="size-4" />
        </span>
        <span className="font-semibold tracking-tight">Signal</span>
        <span className="text-xs text-muted">log anomalies</span>
      </Link>
      {NAV.map(({ href, label, icon: Icon }) => (
        <Link
          key={href}
          href={href}
          onClick={() => setOpen(false)}
          aria-current={isActive(href) ? 'page' : undefined}
          className={clsx(
            'flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm transition-colors',
            isActive(href) ? 'bg-surface-2 font-medium text-fg' : 'text-muted hover:bg-surface-2 hover:text-fg',
          )}
        >
          <Icon className="size-4" />
          {label}
        </Link>
      ))}
      <div className="mt-auto space-y-3 border-t border-border pt-3">
        <ThemeToggle />
        {loading || !user ? (
          <Skeleton className="h-10 w-full" />
        ) : (
          <div className="flex items-center gap-2 px-1">
            <div className="flex size-8 shrink-0 items-center justify-center rounded-full bg-accent/15 text-xs font-semibold text-accent">
              {user.name.slice(0, 1).toUpperCase()}
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">{user.name}</p>
              <Badge tone="neutral">{user.role.toLowerCase()}</Badge>
            </div>
            <button
              onClick={() => void logout()}
              className="rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-fg"
              aria-label="Sign out"
              title="Sign out"
            >
              <LogOut className="size-4" />
            </button>
          </div>
        )}
      </div>
    </nav>
  );

  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[232px_1fr]">
      <div className="hidden border-r border-border bg-surface lg:block">
        <aside className="sticky top-0 h-screen">{sidebar}</aside>
      </div>
      <header className="sticky top-0 z-30 flex items-center justify-between border-b border-border bg-surface/90 px-4 py-3 backdrop-blur lg:hidden">
        <Link href="/" className="flex items-center gap-2 font-semibold">
          <Radar className="size-4 text-accent" /> Signal
        </Link>
        <button onClick={() => setOpen(true)} aria-label="Open menu" className="rounded-md p-1.5 hover:bg-surface-2">
          <Menu className="size-5" />
        </button>
      </header>
      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <button className="absolute inset-0 bg-black/40" aria-label="Close menu" onClick={() => setOpen(false)} />
          <aside className="absolute inset-y-0 left-0 w-64 border-r border-border bg-surface">
            <button onClick={() => setOpen(false)} className="absolute right-2 top-2 rounded-md p-1.5" aria-label="Close menu">
              <X className="size-4" />
            </button>
            {sidebar}
          </aside>
        </div>
      )}
      <main className="mx-auto w-full min-w-0 max-w-7xl px-4 py-6 sm:px-6 lg:px-8 lg:py-8">{children}</main>
    </div>
  );
}
