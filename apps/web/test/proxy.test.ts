import { NextRequest } from 'next/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { GET, POST } from '@/app/api/[...path]/route';

const ctx = (path: string[]) => ({ params: Promise.resolve({ path }) });

describe('same-origin API proxy', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it('forwards ingestion bodies, the API key header and query string; drops unknown headers', async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ accepted: 2 }, { status: 202 }));
    vi.stubGlobal('fetch', fetchMock);
    vi.stubEnv('API_INTERNAL_URL', 'http://api.internal:4600/');
    const body = 'line one\nline two ☕';
    const req = new NextRequest('http://localhost:3600/api/ingest?format=plain&service=x', {
      method: 'POST',
      body,
      headers: { 'x-api-key': 'lad_secret', 'content-type': 'text/plain', 'x-evil': '1' },
    });
    const res = await POST(req, ctx(['ingest']));
    expect(res.status).toBe(202);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe('http://api.internal:4600/api/ingest?format=plain&service=x');
    expect(new TextDecoder().decode(init.body as ArrayBuffer)).toBe(body);
    const headers = init.headers as Headers;
    expect(headers.get('x-api-key')).toBe('lad_secret');
    expect(headers.get('x-evil')).toBeNull();
  });

  it('streams Server-Sent Events through unbuffered', async () => {
    const stream = new ReadableStream({
      start(c) {
        c.enqueue(new TextEncoder().encode('event: rate\ndata: {"series":[]}\n\n'));
        c.close();
      },
    });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(stream, { headers: { 'content-type': 'text/event-stream' } })));
    const res = await GET(new NextRequest('http://localhost:3600/api/live', { headers: { cookie: 'lad_session=x' } }), ctx(['live']));
    expect(res.headers.get('content-type')).toBe('text/event-stream');
    expect(res.headers.get('x-accel-buffering')).toBe('no');
    expect(await res.text()).toContain('event: rate');
  });

  it('passes Set-Cookie and Retry-After back', async () => {
    const upstream = new Response('{"error":{"code":"RATE_LIMITED"}}', { status: 429, headers: { 'retry-after': '12', 'set-cookie': 'lad_session=abc; HttpOnly; Path=/' } });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(upstream));
    const res = await POST(new NextRequest('http://localhost:3600/api/auth/login', { method: 'POST', body: '{}' }), ctx(['auth', 'login']));
    expect(res.status).toBe(429);
    expect(res.headers.get('retry-after')).toBe('12');
    expect(res.headers.get('set-cookie')).toContain('HttpOnly');
  });

  it('reports an unreachable API as a structured 502', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('fetch failed')));
    const res = await GET(new NextRequest('http://localhost:3600/api/overview'), ctx(['overview']));
    expect(res.status).toBe(502);
    expect((await res.json()).error.code).toBe('API_UNAVAILABLE');
  });
});
