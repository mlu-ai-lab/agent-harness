import "server-only";
import { sameOriginMutation } from "./config.js";
import { harnessIdentity } from "./sign-in.js";

const id = "[A-Za-z0-9_-]+";
const runs = `/threads/${id}/runs`;
const routes = {
  GET: new RegExp(`^(?:${runs}|${runs}/${id}/stream)$`),
  POST: new RegExp(`^(?:/threads|${runs}|${runs}/${id}/(?:resume|cancel)|/notifications/devices)$`),
};
const requestHeaders = ["Accept", "Content-Type", "Idempotency-Key", "Last-Event-ID", "X-Client-Session", "X-Client-Session-Id", "X-Client-Tools"];

function failure(error, status) {
  return Response.json({ error }, { status, headers: { "Cache-Control": "no-store" } });
}

export async function forward(request, path) {
  if (request.method !== "GET" && !sameOriginMutation(request)) {
    return failure("Forbidden", 403);
  }
  const identity = harnessIdentity(request.headers, request.cookies);
  if (!identity) return failure("Sign in required", 401);

  const endpoint = "/" + path.map(encodeURIComponent).join("/");
  if (!routes[request.method]?.test(endpoint)) return failure("Route not found", 404);

  const headers = new Headers(identity);
  for (const key of requestHeaders) {
    const value = request.headers.get(key);
    if (value !== null) headers.set(key, value);
  }

  let upstream;
  try {
    const url = new URL(process.env.HARNESS_URL);
    url.pathname = url.pathname.replace(/\/$/, "") + endpoint;
    url.search = request.nextUrl.search;
    upstream = await fetch(url, {
      method: request.method,
      headers,
      body: request.body,
      duplex: "half",
      cache: "no-store",
      redirect: "error",
      signal: request.signal,
    });
  } catch {
    return failure("Harness unavailable", 502);
  }
  const responseHeaders = new Headers({ "Cache-Control": "no-store" });
  const contentType = upstream.headers.get("content-type");
  if (contentType) responseHeaders.set("Content-Type", contentType);
  if (contentType?.startsWith("text/event-stream")) {
    responseHeaders.set("X-Accel-Buffering", "no");
  }
  return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
}
