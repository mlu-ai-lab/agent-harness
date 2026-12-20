import "server-only";
import { randomBytes } from "node:crypto";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { developmentKey, webOrigin } from "./config.js";

// App Router compiles page and route entries separately. A single Node process
// shares the store across entries. Only a random handle is sent to the browser.
const storeKey = Symbol.for("agent-harness.web.sessions");
const store = globalThis[storeKey] ??= new Map();
const sessionName = "harness_session";
const flowName = "harness_oidc_flow";

function issue(kind, value, expiresAt) {
  const now = Date.now();
  for (const [id, entry] of store) {
    if (entry.expiresAt <= now) store.delete(id);
  }
  const id = randomBytes(32).toString("base64url");
  store.set(id, { kind, value, expiresAt });
  return id;
}

function read(cookies, kind, consume = false) {
  const id = cookies.get(kind)?.value;
  const entry = store.get(id);
  if (entry?.kind !== kind) return;
  if (consume || Date.now() >= entry.expiresAt) store.delete(id);
  if (Date.now() < entry.expiresAt) return entry.value;
}

function cookie(response, name, value, maxAge) {
  response.cookies.set(name, value, {
    path: "/",
    httpOnly: true,
    secure: webOrigin().protocol === "https:",
    sameSite: "lax",
    maxAge,
  });
}

export function rememberFlow(response, flow) {
  const seconds = 300;
  cookie(response, flowName, issue(flowName, flow, Date.now() + seconds * 1000), seconds);
}

export function takeFlow(cookies) {
  return read(cookies, flowName, true);
}

export function clearFlow(response) {
  cookie(response, flowName, "", 0);
}

export function startSession(response, cookies, { token, expiresAt }) {
  read(cookies, sessionName, true);
  const seconds = Math.floor((expiresAt - Date.now()) / 1000);
  if (seconds <= 0) throw new Error("OIDC token has expired");
  cookie(response, sessionName, issue(sessionName, token, expiresAt), seconds);
}

export function endSession(response, cookies) {
  read(cookies, sessionName, true);
  cookie(response, sessionName, "", 0);
}

export function harnessIdentity(cookies) {
  const token = read(cookies, sessionName);
  if (token) return { Authorization: `Bearer ${token}` };
  const key = developmentKey();
  if (key) return { "X-API-Key": key };
}

export async function requireWebSession() {
  if (!harnessIdentity(await cookies())) redirect("/");
}
