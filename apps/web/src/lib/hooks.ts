'use client';

import { useCallback, useEffect, useState } from 'react';
import { ApiError, api } from './api';

export interface Query<T> {
  data: T | undefined;
  error: ApiError | undefined;
  /** True until the first response for the current path arrives. */
  loading: boolean;
  reload: () => Promise<void>;
}

interface Result<T> {
  path: string;
  data?: T;
  error?: ApiError;
}

async function fetchResult<T>(path: string): Promise<Result<T>> {
  try {
    return { path, data: await api<T>(path) };
  } catch (e) {
    return { path, error: e instanceof ApiError ? e : new ApiError(0, 'NETWORK', 'Network error') };
  }
}

/**
 * Minimal data-fetching hook: loads `path`, exposes reload, optionally polls while the tab
 * is visible. Previous data stays on screen while a new path loads. Pass `null` to skip.
 */
export function useApi<T>(path: string | null, opts: { pollMs?: number } = {}): Query<T> {
  const [result, setResult] = useState<Result<T>>();

  useEffect(() => {
    if (!path) return;
    let active = true;
    const load = () =>
      fetchResult<T>(path).then((r) => {
        if (active) setResult((prev) => (r.error && prev?.path === path && prev.data ? { ...prev, error: r.error } : r));
      });
    void load();
    const timer = opts.pollMs
      ? setInterval(() => {
          if (document.visibilityState === 'visible') void load();
        }, opts.pollMs)
      : undefined;
    return () => {
      active = false;
      if (timer) clearInterval(timer);
    };
  }, [path, opts.pollMs]);

  const reload = useCallback(async () => {
    if (!path) return;
    const r = await fetchResult<T>(path);
    setResult(r);
  }, [path]);

  return {
    data: result?.data,
    error: result?.path === path ? result.error : undefined,
    loading: path !== null && result?.path !== path,
    reload,
  };
}
