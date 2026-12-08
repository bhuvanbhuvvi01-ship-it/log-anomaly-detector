import type { NextRequest } from 'next/server';

/**
 * Same-origin proxy to the FastAPI backend. Keeping the API behind the web origin lets the session live in
 * an httpOnly, SameSite=Lax cookie with no CORS or token-in-JS exposure. Bodies are forwarded as raw bytes
 * and responses are streamed, so Server-Sent Events pass straight through.
 * API_INTERNAL_URL is read at request time, so one image works in any environment.
 */
const FORWARD_REQUEST_HEADERS = [
  'content-type',
  'cookie',
  'authorization',
  'accept',
  'user-agent',
  'last-event-id',
  'x-api-key',
];
const FORWARD_RESPONSE_HEADERS = ['content-type', 'retry-after', 'cache-control'];

async function proxy(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }): Promise<Response> {
  const { path } = await ctx.params;
  const base = (process.env.API_INTERNAL_URL ?? 'http://localhost:4600').replace(/\/$/, '');
  const target = `${base}/api/${path.map(encodeURIComponent).join('/')}${req.nextUrl.search}`;

  const headers = new Headers();
  for (const h of FORWARD_REQUEST_HEADERS) {
    const v = req.headers.get(h);
    if (v) headers.set(h, v);
  }
  const fwd = req.headers.get('x-forwarded-for');
  if (fwd) headers.set('x-forwarded-for', fwd);

  const hasBody = !['GET', 'HEAD'].includes(req.method);
  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: req.method,
      headers,
      body: hasBody ? await req.arrayBuffer() : undefined,
      redirect: 'manual',
      cache: 'no-store',
      signal: req.signal,
    });
  } catch {
    return Response.json({ error: { code: 'API_UNAVAILABLE', message: 'The API is unreachable. Is it running?' } }, { status: 502 });
  }

  const out = new Headers();
  for (const h of FORWARD_RESPONSE_HEADERS) {
    const v = upstream.headers.get(h);
    if (v) out.set(h, v);
  }
  for (const c of upstream.headers.getSetCookie()) out.append('set-cookie', c);
  if (out.get('content-type')?.startsWith('text/event-stream')) out.set('x-accel-buffering', 'no');
  return new Response(upstream.status === 204 ? null : upstream.body, { status: upstream.status, headers: out });
}

export const GET = proxy;
export const POST = proxy;
export const PATCH = proxy;
export const PUT = proxy;
export const DELETE = proxy;
