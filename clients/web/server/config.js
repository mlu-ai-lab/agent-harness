import "server-only";

export function loopback(url) {
  return ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
}

export function webOrigin() {
  const url = new URL(process.env.WEB_ORIGIN);
  const secure = url.protocol === "https:";
  const local = url.protocol === "http:" && loopback(url);
  if (url.href !== url.origin + "/" || !(secure || local)) {
    throw new Error("WEB_ORIGIN must be an HTTPS origin or a loopback origin");
  }
  return url;
}

export function developmentKey() {
  const key = process.env.WEB_DEV_API_KEY;
  if (process.env.NODE_ENV === "development" && key && loopback(webOrigin())) return key;
}

export function sameOriginMutation(request) {
  const origin = request.headers.get("origin");
  const site = request.headers.get("sec-fetch-site");
  return (!site || site === "same-origin" || site === "none") &&
    (!origin || origin === webOrigin().origin);
}
