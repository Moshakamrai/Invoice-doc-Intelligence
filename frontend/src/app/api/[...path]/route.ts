/**
 * Proxies every /api/* request to the backend, injecting the API key
 * server-side so it never reaches the browser. Streams the response body
 * unbuffered (SPEC §12: required for SSE progress streaming later).
 */

const BACKEND_URL = process.env.BACKEND_INTERNAL_URL ?? "http://backend:8000";
const API_KEY = (process.env.API_KEYS ?? "dev-local-key").split(",")[0]?.trim() ?? "";

const HOP_BY_HOP_HEADERS = new Set([
  "connection",
  "keep-alive",
  "transfer-encoding",
  "content-encoding",
  "content-length",
  "host",
]);

async function proxy(request: Request, path: string[]): Promise<Response> {
  const incomingUrl = new URL(request.url);
  // Next.js's catch-all segment strips the /api prefix the route itself
  // lives under, but the backend's routes are mounted at /api/* -- re-add
  // it so e.g. /api/documents/{id} proxies to /api/documents/{id}, not
  // /documents/{id} (which 404s).
  const targetUrl = new URL(`/api/${path.join("/")}`, BACKEND_URL);
  targetUrl.search = incomingUrl.search;

  const headers = new Headers();
  request.headers.forEach((value, key) => {
    if (!HOP_BY_HOP_HEADERS.has(key.toLowerCase())) {
      headers.set(key, value);
    }
  });
  headers.set("X-API-Key", API_KEY);

  const upstream = await fetch(targetUrl, {
    method: request.method,
    headers,
    body: ["GET", "HEAD"].includes(request.method) ? undefined : request.body,
    // @ts-expect-error -- Node fetch requires duplex for streaming request bodies.
    duplex: "half",
    redirect: "manual",
    cache: "no-store",
  });

  const responseHeaders = new Headers(upstream.headers);
  responseHeaders.set("Cache-Control", "no-cache");
  responseHeaders.set("X-Accel-Buffering", "no");

  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: responseHeaders,
  });
}

type RouteContext = { params: Promise<{ path: string[] }> };

export async function GET(request: Request, context: RouteContext) {
  const { path } = await context.params;
  return proxy(request, path);
}

export async function POST(request: Request, context: RouteContext) {
  const { path } = await context.params;
  return proxy(request, path);
}

export async function PATCH(request: Request, context: RouteContext) {
  const { path } = await context.params;
  return proxy(request, path);
}

export async function DELETE(request: Request, context: RouteContext) {
  const { path } = await context.params;
  return proxy(request, path);
}
