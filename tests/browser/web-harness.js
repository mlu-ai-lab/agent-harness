import { test as base, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
import { createServer } from "node:net";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer as createHttpServer, request as httpRequest } from "node:http";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../../", import.meta.url));
export const live = process.env.F1_BROWSER_MODE === "live";
export const tenantOne = "acme";
export const tenantTwo = "other";
const serveMarker = "fixture-serve-marker";

async function freePort() {
  const socket = createServer().listen(0, "127.0.0.1");
  await once(socket, "listening");
  const { port } = socket.address();
  await new Promise((resolve, reject) => socket.close(error => error ? reject(error) : resolve()));
  return port;
}

function launch(command, args, cwd, env) {
  const process = spawn(command, args, { cwd, env, stdio: ["ignore", "pipe", "pipe"] });
  let logs = "";
  process.stdout.on("data", chunk => { logs += chunk; });
  process.stderr.on("data", chunk => { logs += chunk; });
  process.on("error", error => { logs += error.message; });
  return {
    async ready(url) {
      for (let i = 0; i < 300 && process.exitCode === null && !process.signalCode; i++) {
        try {
          const response = await fetch(url, { signal: AbortSignal.timeout(1000) });
          if (response.ok) return;
        } catch {
          // A process can take a moment to bind. An exhausted probe fails setup.
        }
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      throw new Error(`Could not start ${command}: ${logs}`);
    },
    async close() {
      if (process.exitCode !== null || process.signalCode || !process.pid) return;
      const closed = once(process, "close");
      process.kill();
      const fallback = setTimeout(() => process.kill("SIGKILL"), 5000);
      try { await closed; } finally { clearTimeout(fallback); }
    },
  };
}

async function serveIngress(webPort) {
  const ingress = createHttpServer((request, response) => {
    const upstream = httpRequest({
      host: "127.0.0.1",
      port: webPort,
      path: `/__serve/${serveMarker}${request.url}`,
      method: request.method,
      headers: request.headers,
    }, incoming => {
      response.writeHead(incoming.statusCode, incoming.headers);
      incoming.pipe(response);
    });
    upstream.on("error", () => response.destroy());
    response.on("close", () => upstream.destroy());
    request.pipe(upstream);
  }).listen(0, "127.0.0.1");
  await once(ingress, "listening");
  return ingress;
}

export const test = base.extend({
  signInProvider: ["", { option: true }],
  webHarness: async ({ signInProvider }, use, info) => {
    const folder = await mkdtemp(path.join(tmpdir(), "harness-f1-"));
    const harnessPort = await freePort();
    const webPort = await freePort();
    const harnessUrl = `http://127.0.0.1:${harnessPort}`;
    const tailscale = signInProvider === "tailscale";
    const ingress = tailscale ? await serveIngress(webPort) : undefined;
    const localWebUrl = `http://127.0.0.1:${webPort}`;
    const webUrl = ingress ? `http://127.0.0.1:${ingress.address().port}` : localWebUrl;
    const development = info.title.includes("development key");
    const devKey = `hk_${randomBytes(32).toString("base64url")}`;
    // Only the Python harness receives model credentials. The web process receives a
    // small environment and its own server-side local fixture configuration.
    const serverModule = tailscale ? "tests.f2_browser_server" : "tests.f1_server";
    const harness = launch("uv", ["run", "--no-sync", "python", "-m", serverModule,
      folder, String(harnessPort), live ? "live" : "scripted", webUrl], root, { ...process.env, F1_DEV_API_KEY: devKey });
    let web;
    try {
      await harness.ready(`${harnessUrl}/openapi.json`);
      const { issuer, audience } = JSON.parse(await readFile(path.join(folder, "oidc.json"), "utf8"));
      const discovery = await fetch(`${issuer}/.well-known/openid-configuration`);
      if (!discovery.ok || (await discovery.json()).issuer !== issuer) {
        throw new Error("Fake OIDC discovery failed");
      }
      web = launch(process.execPath, ["server.mjs"], path.join(root, "clients/web"), {
        PATH: process.env.PATH,
        PORT: String(webPort),
        NODE_ENV: development ? "development" : "production",
        HARNESS_URL: harnessUrl,
        WEB_ORIGIN: webUrl,
        ...(signInProvider ? { WEB_SIGN_IN: signInProvider } : {}),
        ...(tailscale ? { WEB_TAILSCALE_SERVE_MARKER: serveMarker } : {}),
        OIDC_ISSUER: issuer,
        OIDC_CLIENT_ID: audience,
        OIDC_CLIENT_SECRET: "local-oidc-client-secret",
        WEB_DEV_API_KEY: development || info.title.includes("refuses development") ? devKey : "",
      });
      await web.ready(`${localWebUrl}/healthz`);
      await use({ url: webUrl, harnessUrl, issuer, folder, devKey });
    } finally {
      if (ingress) {
        ingress.close();
        ingress.closeAllConnections();
      }
      if (web) await web.close();
      await harness.close();
      await rm(folder, { recursive: true, force: true });
    }
  },
});

/** Enable strict expected failure only for the explicit feature stub. */
export async function openApp(page, url, owner) {
  const response = await page.goto(url);
  if (owner && response?.status() === 501) {
    const body = await response.json();
    if (body.error === "F1WebNotImplemented") {
      test.fail(true, owner);
      throw new Error(body.error);
    }
  }
  return response;
}

/** Mark only an unmet feature expectation, after the fixture and action succeeded. */
export async function feature(owner, assertion) {
  try {
    await assertion();
  } catch (error) {
    if (owner && error.matcherResult) test.fail(true, owner);
    throw error;
  }
}

export async function signIn(page, harness, { tenant = tenantOne, expiry, owner } = {}) {
  await openApp(page, harness.url, owner);
  await page.getByRole("button", { name: /sign in/i }).click();
  await expect(page).toHaveURL(new RegExp(`^${harness.issuer}/authorize\\?`));
  await page.getByLabel("Tenant").selectOption(tenant);
  if (expiry) await page.getByLabel("Expired token").check();
  await page.getByRole("button", { name: "Continue" }).click();
}
