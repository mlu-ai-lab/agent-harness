import { test as base, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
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

function launch(command, args, cwd, env, ipc = false) {
  const stdio = ["ignore", "pipe", "pipe"];
  if (ipc) stdio.push("ipc");
  const process = spawn(command, args, { cwd, env, stdio });
  let logs = "";
  process.stdout.on("data", chunk => { logs += chunk; });
  process.stderr.on("data", chunk => { logs += chunk; });
  process.on("error", error => { logs += error.message; });
  return {
    configure(settings) {
      return new Promise((resolve, reject) => {
        process.send(settings, error => error ? reject(error) : resolve());
      });
    },
    async ready(probe) {
      for (let i = 0; i < 300 && process.exitCode === null && !process.signalCode; i++) {
        try {
          const result = await probe();
          if (result) return result;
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

function healthy(url) {
  return async () => (await fetch(url, { signal: AbortSignal.timeout(1000) })).ok;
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
  return {
    url: `http://127.0.0.1:${ingress.address().port}`,
    close() {
      ingress.close();
      ingress.closeAllConnections();
    },
  };
}

export const test = base.extend({
  signInProvider: ["", { option: true }],
  webHarness: async ({ signInProvider }, use, info) => {
    const folder = await mkdtemp(path.join(tmpdir(), "harness-f1-"));
    const tailscale = signInProvider === "tailscale";
    const development = info.title.includes("development key");
    const devKey = `hk_${randomBytes(32).toString("base64url")}`;
    // Only the Python harness receives model credentials. The web process receives a
    // small environment and its own server-side local fixture configuration.
    const serverModule = tailscale ? "tests.f2_browser_server" : "tests.f1_server";
    const portFile = path.join(folder, "web-port");
    const web = launch(process.execPath, [fileURLToPath(new URL("./web-server.mjs", import.meta.url)),
      portFile], path.join(root, "clients/web"), {
      PATH: process.env.PATH,
      NODE_ENV: development ? "development" : "production",
    }, true);
    let harness;
    let ingress;
    try {
      const webPort = await web.ready(async () => Number(await readFile(portFile, "utf8")));
      const localWebUrl = `http://127.0.0.1:${webPort}`;
      ingress = tailscale ? await serveIngress(webPort) : undefined;
      const webUrl = ingress?.url ?? localWebUrl;
      harness = launch("uv", ["run", "--no-sync", "python", "-m", serverModule,
        folder, live ? "live" : "scripted", webUrl], root, { ...process.env, F1_DEV_API_KEY: devKey });
      const { issuer, audience, harnessUrl } = await harness.ready(async () =>
        JSON.parse(await readFile(path.join(folder, "oidc.json"), "utf8")));
      await harness.ready(healthy(`${harnessUrl}/openapi.json`));
      const discovery = await fetch(`${issuer}/.well-known/openid-configuration`);
      if (!discovery.ok || (await discovery.json()).issuer !== issuer) {
        throw new Error("Fake OIDC discovery failed");
      }
      await web.configure({
        HARNESS_URL: harnessUrl,
        WEB_ORIGIN: webUrl,
        ...(signInProvider ? { WEB_SIGN_IN: signInProvider } : {}),
        ...(tailscale ? { WEB_TAILSCALE_SERVE_MARKER: serveMarker } : {}),
        OIDC_ISSUER: issuer,
        OIDC_CLIENT_ID: audience,
        OIDC_CLIENT_SECRET: "local-oidc-client-secret",
        WEB_DEV_API_KEY: development || info.title.includes("refuses development") ? devKey : "",
      });
      await web.ready(healthy(`${localWebUrl}/healthz`));
      await use({ url: webUrl, harnessUrl, issuer, folder, devKey });
    } finally {
      ingress?.close();
      await web.close();
      await harness?.close();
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
