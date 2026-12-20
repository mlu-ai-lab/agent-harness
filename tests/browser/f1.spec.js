import { expect } from "@playwright/test";
import { readFile, rename, writeFile } from "node:fs/promises";
import path from "node:path";
import { feature, live, openApp, signIn, tenantTwo, test } from "./web-harness.js";

function acceptance(title, owner, exercise) {
  test(title, async ({ page, browser, webHarness }) => {
    await exercise({ page, browser, webHarness }, owner);
    // Reaching this point with the marker still present is a strict XPASS.
    if (owner) test.fail(true, owner);
  });
}

const proxy = "/api/harness";
const listing = thread => `${proxy}/threads/${thread}/runs`;
const runPath = (thread, run) => `${listing(thread)}/${run}`;
const chat = page => page.getByRole("log", { name: "Chat" });
const approval = page => page.getByRole("group", { name: /publish report/i });
const state = page => page.getByRole("status", { name: "Run status" });

async function signedIn(page, harness, owner, tenant) {
  await signIn(page, harness, { owner, tenant });
  await feature(owner, () => expect(page.getByRole("textbox", { name: "Message" })).toBeVisible());
}

async function send(page, task) {
  const admission = page.waitForResponse(response =>
    response.request().method() === "POST" && /\/threads\/[^/]+\/runs$/.test(response.url()));
  await page.getByRole("textbox", { name: "Message" }).fill(task);
  await page.getByRole("button", { name: "Send" }).click();
  const response = await admission;
  expect(response.ok()).toBeTruthy();
  return {
    thread: new URL(response.url()).pathname.split("/").at(-2),
    run: (await response.json()).run_id,
  };
}

async function openGate(harness) {
  await writeFile(path.join(harness.folder, "open"), "");
}

async function expire(harness) {
  const clock = path.join(harness.folder, "clock");
  await writeFile(clock + ".next", String(Number(await readFile(clock, "utf8")) + 10));
  await rename(clock + ".next", clock);
}

async function clickResume(page, card, action, thread, run) {
  const resume = page.waitForResponse(response =>
    response.request().method() === "POST"
    && new URL(response.url()).pathname === runPath(thread, run) + "/resume");
  await card.getByRole("button", { name: action, exact: true }).click();
  return await resume;
}

function providerTokens(value, issuer) {
  const tokens = JSON.stringify(value).match(/eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g) ?? [];
  return tokens.filter(token => {
    try {
      return JSON.parse(Buffer.from(token.split(".")[1], "base64url")).iss === issuer;
    } catch {
      return false;
    }
  });
}

async function expectPrivate(response, harness) {
  const headers = await (response.allHeaders?.() ?? response.headers());
  const wire = { headers, body: await response.text() };
  const serialized = JSON.stringify(wire);
  expect(serialized).not.toContain(harness.devKey);
  expect(serialized).not.toContain("local-oidc-client-secret");
  expect(providerTokens(wire, harness.issuer)).toEqual([]);
}

if (!live) {
  acceptance("U87 configured OIDC forwards the signed-in caller", null, async ({ page, webHarness }, owner) => {
    await signedIn(page, webHarness, owner);
    const { thread, run } = await send(page, "History check");
    await expect(state(page)).toHaveText("done");
    const upstream = await page.request.get(webHarness.harnessUrl + listing(thread).slice(proxy.length));
    expect(upstream.status()).toBe(401);
    const listed = await page.request.get(webHarness.url + listing(thread));
    expect(listed.ok()).toBeTruthy();
    await expectPrivate(listed, webHarness);
    expect(providerTokens(await page.context().storageState(), webHarness.issuer)).toEqual([]);
    expect(await listed.json()).toEqual(expect.arrayContaining([expect.objectContaining({ run_id: run, status: "done" })]));
  });

  for (const session of ["missing", "invalid", "expired"]) {
    acceptance(`U87 refuses a ${session} session`, null, async ({ page, webHarness }, owner) => {
      await openApp(page, webHarness.url, owner);
      if (session === "invalid") {
        await signedIn(page, webHarness, owner);
        const cookies = await page.context().cookies(webHarness.url);
        expect(cookies.length).toBeGreaterThan(0);
        await page.context().addCookies(cookies.map(cookie => ({ ...cookie, value: "invalid-session" })));
      }
      if (session === "expired") await signIn(page, webHarness, { expiry: true, owner });
      const denied = await page.request.post(webHarness.url + proxy + "/threads");
      await feature(owner, async () => expect([401, 403]).toContain(denied.status()));
    });
  }

  acceptance("U88 development key stays on the server", null, async ({ page, webHarness }, owner) => {
    await openApp(page, webHarness.url, owner);
    await feature(owner, () => expect(page.getByRole("textbox", { name: "Message" })).toBeVisible());
    const { thread } = await send(page, "History check");
    const result = await page.request.get(webHarness.url + listing(thread), {
      headers: { "X-Tenant-ID": tenantTwo, Authorization: "Bearer caller-supplied" },
    });
    expect(result.ok()).toBeTruthy();
    await expectPrivate(result, webHarness);
    expect(await page.content()).not.toContain(webHarness.devKey);
    expect(JSON.stringify(await page.context().cookies())).not.toContain(webHarness.devKey);
  });

  acceptance("U88 production refuses development configuration", null, async ({ page, webHarness }, owner) => {
    await openApp(page, webHarness.url, owner);
    const denied = await page.request.post(webHarness.url + proxy + "/threads");
    await feature(owner, async () => expect([401, 403]).toContain(denied.status()));
    await expectPrivate(denied, webHarness);
  });

  acceptance("U89 incremental chat resumes at the last SSE cursor", null, async ({ page, webHarness }, owner) => {
    await signedIn(page, webHarness, owner);
    const { thread, run } = await send(page, "Stream a report");
    await feature(owner, () => expect(chat(page)).toContainText("Preparing the report."));
    await expect(chat(page)).not.toContainText("Ready for approval.");
    const context = page.context();
    await context.setOffline(true);
    await openGate(webHarness);
    const resumedStream = page.waitForRequest(request =>
      new URL(request.url()).pathname === runPath(thread, run) + "/stream"
      && Boolean(request.headers()["last-event-id"]));
    await context.setOffline(false);
    const cursor = (await resumedStream).headers()["last-event-id"];
    expect(cursor).toMatch(/^[1-9][0-9]*$/);
    await expect(chat(page)).toContainText("Ready for approval.");
    await expect(state(page)).toHaveText("paused");
    // W2 can exercise the existing resume wire before the W3 renderer is built.
    const stream = await page.request.get(webHarness.url + runPath(thread, run) + "/stream");
    const data = (await stream.text()).split(/\r?\n/)
      .filter(line => line.startsWith("data: ")).map(line => JSON.parse(line.slice(6)));
    const [interrupt] = data.at(-1).outcome.interrupts;
    const resumed = await page.request.post(webHarness.url + runPath(thread, run) + "/resume", {
      data: { answers: { [interrupt.id]: { approved: true, args_hash: interrupt.metadata.args_hash, approver: "alice" } } },
    });
    expect(resumed.ok()).toBeTruthy();
    await expect(chat(page)).toContainText("Stream complete");
    const text = await chat(page).innerText();
    expect(text.match(/Preparing the report\./g)).toHaveLength(1);
    expect(text.match(/Ready for approval\./g)).toHaveLength(1);
    await expect(state(page)).toHaveText("done");
  });

  for (const decision of ["Approve", "Deny"]) {
    acceptance(`U90 answer a question, then ${decision.toLowerCase()} exactly one card`, null, async ({ page, webHarness }, owner) => {
      await signedIn(page, webHarness, owner);
      const { thread, run } = await send(page, "Review the report");
      const question = page.getByRole("group", { name: "What is the report name?" });
      await feature(owner, () => expect(question).toHaveCount(1));
      await question.getByRole("textbox").fill("Traffic report");
      const answered = await clickResume(page, question, "Answer", thread, run);
      expect(answered.ok()).toBeTruthy();
      await expect(approval(page)).toHaveCount(1);
      await page.request.post(webHarness.url + runPath(thread, run) + "/resume", {
        data: answered.request().postDataJSON(),
      });
      await expect(state(page)).toHaveText("paused");
      // Reopening the stream can replay both cards. The active approval stays unique.
      await page.reload();
      await expect(approval(page)).toHaveCount(1);
      const invalid = await page.request.post(webHarness.url + runPath(thread, run) + "/resume", {
        data: { action: { name: "approve", surfaceId: "stale-surface", sourceComponentId: "missing" } },
      });
      expect(invalid.ok()).toBeFalsy();
      await expect(state(page)).toHaveText("paused");
      expect((await clickResume(page, approval(page), decision, thread, run)).ok()).toBeTruthy();
      await expect(state(page)).toHaveText("done");
      const executions = (await readFile(path.join(webHarness.folder, "browser-executions.log"), "utf8")).split("\n");
      expect(executions.filter(line => line === "publish")).toHaveLength(decision === "Approve" ? 1 : 0);
    });
  }

  acceptance("U91 snapshot act and query are confined to registered components", null, async ({ page, webHarness }, owner) => {
    await signedIn(page, webHarness, owner);
    await send(page, "Drive the report component");
    const view = page.getByRole("combobox", { name: "Report view" });
    await feature(owner, () => expect(view).toHaveValue("Summary"));
    await expect(page.getByRole("textbox", { name: "Report title" })).toHaveValue("Quarterly report");
    await expect(page.getByRole("checkbox", { name: "Show totals" })).toBeChecked();
    await expect(page.getByRole("textbox", { name: "Message" })).toBeEmpty();
    await expect(chat(page)).toContainText("UI tools checked");
    await expect(state(page)).toHaveText("done");
  });

  acceptance("U92 an uncertain act is never executed in a second session", null, async ({ page, browser, webHarness }, owner) => {
    const another = await browser.newContext();
    try {
      const second = await another.newPage();
      await signedIn(page, webHarness, owner);
      await signedIn(second, webHarness, owner);
      const { thread, run } = await send(page, "Exercise the disconnected act");
      await driveUncertainAct(page, second, webHarness, owner, thread, run);
      await expect(state(second)).toHaveText("done");
    } finally {
      await another.close();
    }
  });

  acceptance("U93 selected-thread history survives reload and isolates tenants", null, async ({ page, browser, webHarness }, owner) => {
    await signedIn(page, webHarness, owner);
    const { thread, run } = await send(page, "History check");
    await expect(state(page)).toHaveText("done");
    await openHistory(page, webHarness, owner, thread, run);
    await page.reload();
    await expect(page.getByRole("row", { name: new RegExp(run) })).toContainText("done");
    const foreign = await browser.newContext();
    try {
      const foreignPage = await foreign.newPage();
      await signedIn(foreignPage, webHarness, owner, tenantTwo);
      const response = await foreignPage.request.get(webHarness.url + listing(thread));
      expect(response.status()).toBe(404);
      expect(await response.text()).not.toContain(run);
    } finally {
      await foreign.close();
    }
  });

  acceptance("U94 production CSP permits sign-in and chat", null, async ({ page, webHarness }, owner) => {
    const document = await openApp(page, webHarness.url, owner);
    const csp = (await document.allHeaders())["content-security-policy"];
    await feature(owner, async () => expect(csp).toBeTruthy());
    const policy = new Map(csp.split(";").map(directive => {
      const [name, ...values] = directive.trim().split(/\s+/);
      return [name, values];
    }));
    expect(policy.get("object-src")).toEqual(["'none'"]);
    expect(policy.get("frame-ancestors")).toEqual(["'none'"]);
    expect(policy.get("base-uri")).toEqual(expect.arrayContaining([expect.stringMatching(/^'(none|self)'$/)]));
    for (const directive of ["default-src", "script-src", "connect-src"]) {
      const sources = policy.get(directive) ?? policy.get("default-src") ?? [];
      expect(sources.length).toBeGreaterThan(0);
      for (const source of ["*", "'unsafe-inline'", "'unsafe-eval'"]) expect(sources).not.toContain(source);
    }
    await page.addInitScript(() => {
      window.cspViolations = [];
      document.addEventListener("securitypolicyviolation", event =>
        window.cspViolations.push(event.effectiveDirective));
    });
    await signedIn(page, webHarness, owner);
    await send(page, "History check");
    await expect(state(page)).toHaveText("done");
    expect(await page.evaluate(() => window.cspViolations)).toEqual([]);
  });

  acceptance("U95 pages proxy routes and mutations fail closed", null, async ({ page, browser, webHarness }, owner) => {
    await signedIn(page, webHarness, owner);
    const { thread, run } = await send(page, "History check");
    const guest = await browser.newContext();
    try {
      const guestPage = await guest.newPage();
      const protectedPage = await guestPage.goto(webHarness.url + `/threads/${thread}`);
      await feature(owner, async () =>
        expect(protectedPage.status() >= 400 || !guestPage.url().includes(thread)).toBeTruthy());
      expect((await guest.request.get(webHarness.url + listing(thread))).status()).toBe(401);
      await guest.addCookies([{ name: "session", value: "invalid", url: webHarness.url }]);
      expect((await guest.request.post(webHarness.url + runPath(thread, run) + "/cancel")).status()).toBe(401);
      await signedIn(guestPage, webHarness, owner, tenantTwo);
      expect((await guest.request.get(webHarness.url + listing(thread))).status()).toBe(404);
      expect((await guest.request.post(webHarness.url + runPath(thread, run) + "/cancel")).status()).toBe(404);
    } finally {
      await guest.close();
    }
    const rejected = await page.request.post(webHarness.url + proxy + "/threads", {
      headers: { Origin: "https://example.invalid" },
    });
    expect(rejected.status()).toBe(403);
    await expectPrivate(rejected, webHarness);
    await expect(state(page)).toHaveText("done");
  });
}

async function driveUncertainAct(page, second, harness, owner, thread, run) {
  const view = page.getByRole("combobox", { name: "Report view" });
  await feature(owner, () => expect(view).toHaveValue("Summary"));
  const laterReply = Promise.withResolvers();
  await page.route("**/resume", async route => {
    const messages = route.request().postDataJSON()?.messages ?? [];
    const details = messages.some(message => {
      if (message.role !== "tool") return false;
      const result = JSON.parse(message.content);
      return result.target === "report-view" && result.value === "Details";
    });
    if (details) {
      await route.abort();
      laterReply.resolve();
    } else await route.continue();
  });
  await writeFile(path.join(harness.folder, "later-act"), "");
  await expect(view).toHaveValue("Details");
  await laterReply.promise;
  // Join while the first browser's act is still unresolved. Joining earlier
  // lets the second browser reserve it and changes the failure being tested.
  const stream = second.waitForResponse(response =>
    new URL(response.url()).pathname === runPath(thread, run) + "/stream");
  await second.goto(harness.url + `/threads/${thread}?run=${run}`);
  await stream;
  await expect(second.getByRole("combobox", { name: "Report view" })).not.toHaveValue("Details");
  await page.close();
  await expire(harness);
  await expect(state(second)).toHaveText("done");
  await expect(second.getByRole("combobox", { name: "Report view" })).not.toHaveValue("Details");
}

async function openHistory(page, harness, owner, thread, run) {
  await page.goto(harness.url + `/threads/${thread}/history`);
  const row = page.getByRole("row", { name: new RegExp(run) });
  await feature(owner, () => expect(row).toContainText("done"));
  await row.getByRole("link", { name: "Open run" }).click();
  await expect(state(page)).toHaveText("done");
}

acceptance(live ? "L7 real-model browser journey" : "J7 / CI3 scripted browser journey", null, async ({ page, browser, webHarness }, owner) => {
  await signedIn(page, webHarness, owner);
  const { thread, run } = await send(page, "Run the report journey");
  await feature(owner, () => expect(chat(page)).toContainText(/preparing|report/i));
  await openGate(webHarness);
  await feature(owner, () => expect(approval(page)).toHaveCount(1));
  expect((await clickResume(page, approval(page), "Approve", thread, run)).ok()).toBeTruthy();
  const secondContext = await browser.newContext();
  try {
    const second = await secondContext.newPage();
    await signedIn(second, webHarness, owner);
    await driveUncertainAct(page, second, webHarness, owner, thread, run);
    await openHistory(second, webHarness, owner, thread, run);
    await expect(chat(second)).toContainText(/report journey complete/i);
  } finally {
    await secondContext.close();
  }
});
