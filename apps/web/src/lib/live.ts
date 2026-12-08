'use client';

import { useEffect, useRef, useState } from 'react';

export type LiveStatus = 'connecting' | 'live' | 'reconnecting';

/**
 * Subscribes to the dashboard's Server-Sent Events stream. EventSource reconnects on its own (the
 * server sends `retry:`); `onEvent` always sees the latest closure, so callers don't resubscribe.
 */
export function useLiveEvents(path: string | null, events: string[], onEvent: (event: string, data: unknown) => void): LiveStatus {
  const [status, setStatus] = useState<LiveStatus>('connecting');
  const handler = useRef(onEvent);
  useEffect(() => {
    handler.current = onEvent;
  });
  const key = events.join(',');

  useEffect(() => {
    if (!path || typeof EventSource === 'undefined') return;
    const source = new EventSource(path);
    const listeners: [string, (e: MessageEvent) => void][] = key.split(',').map((name) => [
      name,
      (e: MessageEvent) => {
        try {
          handler.current(name, JSON.parse(String(e.data)));
        } catch {
          /* ignore malformed frames */
        }
      },
    ]);
    source.addEventListener('hello', () => setStatus('live'));
    source.onerror = () => setStatus('reconnecting');
    for (const [name, fn] of listeners) source.addEventListener(name, fn);
    return () => source.close();
  }, [path, key]);

  return status;
}
