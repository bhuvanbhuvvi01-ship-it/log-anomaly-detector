'use client';

import { Radar } from 'lucide-react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { useState, type FormEvent } from 'react';
import { toast } from 'sonner';
import { ApiError, api } from '@/lib/api';
import { ThemeToggle } from './theme-toggle';
import { Button, Field, Input } from './ui';

export function AuthForm({ mode }: { mode: 'login' | 'register' }) {
  const router = useRouter();
  const params = useSearchParams();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string>();

  const onSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setError(undefined);
    setSubmitting(true);
    const form = new FormData(e.currentTarget);
    try {
      await api(`/auth/${mode}`, {
        method: 'POST',
        json: Object.fromEntries(form.entries()),
      });
      toast.success(mode === 'login' ? 'Welcome back' : 'Account created');
      const next = params.get('next');
      router.replace(next && next.startsWith('/') && !next.startsWith('//') ? next : '/');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Something went wrong');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col items-center justify-center px-4">
      <div className="absolute right-4 top-4 w-28">
        <ThemeToggle />
      </div>
      <div className="w-full max-w-sm">
        <div className="mb-8 flex flex-col items-center text-center">
          <span className="mb-4 rounded-xl bg-accent p-2.5 text-accent-fg">
            <Radar className="size-6" />
          </span>
          <h1 className="text-xl font-semibold tracking-tight">
            {mode === 'login' ? 'Sign in to Signal' : 'Create your Signal account'}
          </h1>
          <p className="mt-1 text-sm text-muted">Find the log lines that matter, with a drafted root cause.</p>
        </div>
        <form onSubmit={onSubmit} className="space-y-4 rounded-xl border border-border bg-surface p-6">
          {mode === 'register' && (
            <Field label="Name">
              <Input name="name" required autoComplete="name" placeholder="Ada Lovelace" />
            </Field>
          )}
          <Field label="Email">
            <Input name="email" type="email" required autoComplete="email" placeholder="you@company.com" />
          </Field>
          <Field label="Password" hint={mode === 'register' ? 'At least 8 characters, with a letter and a number.' : undefined}>
            <Input
              name="password"
              type="password"
              required
              minLength={mode === 'register' ? 8 : 1}
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
            />
          </Field>
          {error && (
            <p role="alert" className="rounded-lg bg-err/10 px-3 py-2 text-sm text-err">
              {error}
            </p>
          )}
          <Button type="submit" variant="primary" className="w-full" loading={submitting}>
            {mode === 'login' ? 'Sign in' : 'Create account'}
          </Button>
        </form>
        <p className="mt-4 text-center text-sm text-muted">
          {mode === 'login' ? (
            <>
              New here?{' '}
              <Link href="/register" className="font-medium text-accent hover:underline">
                Create an account
              </Link>
            </>
          ) : (
            <>
              Already have an account?{' '}
              <Link href="/login" className="font-medium text-accent hover:underline">
                Sign in
              </Link>
            </>
          )}
        </p>
      </div>
    </div>
  );
}
