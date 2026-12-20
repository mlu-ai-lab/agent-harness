import { timingSafeEqual } from "node:crypto";

const prefix = "/__serve/";
export const serveMarkerHeader = "tailscale-serve-marker";
export const serveLoginHeader = "tailscale-user-login";

export function tailscaleIngress(handle) {
  const marker = process.env.WEB_TAILSCALE_SERVE_MARKER;
  if (!marker || !/^[A-Za-z0-9_-]+$/.test(marker)) {
    throw new Error("WEB_TAILSCALE_SERVE_MARKER must be a nonempty URL-safe token");
  }
  const harness = new URL(process.env.HARNESS_URL);
  if (!["127.0.0.1", "[::1]"].includes(harness.hostname)) {
    throw new Error("Tailscale sign-in requires a loopback HARNESS_URL");
  }
  const token = Buffer.from(marker);

  return (request, response) => {
    // Serve strips forged identity headers and prepends the private target path.
    // Only this listener can turn that path into the harness credential.
    delete request.headers[serveMarkerHeader];
    if (request.url === "/healthz") return handle(request, response);

    const match = /^\/__serve\/([A-Za-z0-9_-]+)(?=[/?]|$)/.exec(request.url);
    const candidate = match && Buffer.from(match[1]);
    if (request.socket.remoteAddress !== "127.0.0.1" ||
        !candidate || candidate.length !== token.length || !timingSafeEqual(candidate, token)) {
      response.writeHead(401, { "Cache-Control": "no-store" });
      response.end("Private ingress required");
      return;
    }

    const path = request.url.slice(prefix.length + marker.length);
    request.url = path.startsWith("/") ? path : "/" + path;
    request.headers[serveMarkerHeader] = marker;
    return handle(request, response);
  };
}
