'use client';

import { useRouter } from 'next/navigation';
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { api, UNAUTHORIZED_EVENT, type Role, type User } from '@/lib/api';

interface AuthState {
  user: User | null;
  loading: boolean;
  refresh: () => Promise<void>;
  logout: () => Promise<void>;
  can: (role: Role) => boolean;
}

const RANK: Record<Role, number> = { VIEWER: 1, ANALYST: 2, ADMIN: 3 };

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const router = useRouter();

  const toLogin = useCallback(() => {
    router.replace(`/login?next=${encodeURIComponent(window.location.pathname)}`);
  }, [router]);

  const refresh = useCallback(async () => {
    try {
      const res = await api<{ user: User }>('/auth/me');
      setUser(res.user);
    } catch {
      setUser(null);
      toLogin();
    } finally {
      setLoading(false);
    }
  }, [toLogin]);

  // Resolve the session once on mount.
  useEffect(() => {
    let active = true;
    api<{ user: User }>('/auth/me')
      .then((res) => active && setUser(res.user))
      .catch(() => active && toLogin())
      .finally(() => active && setLoading(false));
    return () => {
      active = false;
    };
  }, [toLogin]);

  // Any API call that hits a 401 (e.g. expired session) bounces to login.
  useEffect(() => {
    const onUnauthorized = () => {
      setUser(null);
      toLogin();
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [toLogin]);

  const logout = useCallback(async () => {
    await api('/auth/logout', { method: 'POST' }).catch(() => undefined);
    setUser(null);
    router.replace('/login');
  }, [router]);

  const can = useCallback((role: Role) => !!user && RANK[user.role] >= RANK[role], [user]);

  return <AuthContext.Provider value={{ user, loading, refresh, logout, can }}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>');
  return ctx;
}
