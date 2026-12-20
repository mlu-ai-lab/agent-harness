import "server-only";
import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";
import { signInProvider } from "./sign-in-provider.mjs";
import { sessionIdentity } from "./session.js";
import { serveLoginHeader, serveMarkerHeader } from "./tailscale-ingress.mjs";

export function harnessIdentity(requestHeaders, requestCookies) {
  if (signInProvider() === "google") return sessionIdentity(requestCookies);

  const login = requestHeaders.get(serveLoginHeader);
  const marker = requestHeaders.get(serveMarkerHeader);
  if (login && marker && marker === process.env.WEB_TAILSCALE_SERVE_MARKER) {
    return { [serveLoginHeader]: login, [serveMarkerHeader]: marker };
  }
}

export async function signedIn() {
  const identity = harnessIdentity(await headers(), await cookies());
  if (!identity) return false;
  if (signInProvider() === "google") return true;

  try {
    const url = new URL(process.env.HARNESS_URL);
    url.pathname = url.pathname.replace(/\/$/, "") + "/auth/session";
    const result = await fetch(url, { headers: identity, cache: "no-store", redirect: "error" });
    return result.status === 204;
  } catch {
    return false;
  }
}

export async function requireWebSession() {
  if (!(await signedIn())) redirect("/");
}
