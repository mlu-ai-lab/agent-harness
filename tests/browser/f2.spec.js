import { expect } from "@playwright/test";
import { live, signIn, test } from "./web-harness.js";

async function openHome(page, webHarness) {
  const result = await page.goto(webHarness.url);
  expect(result?.ok()).toBe(true);
}

async function runChat(page) {
  await page.getByRole("textbox", { name: "Message" }).fill("History check");
  const started = page.waitForResponse(response =>
    response.request().method() === "POST" && /\/threads\/[^/]+\/runs$/.test(response.url()));
  await page.getByRole("button", { name: "Send" }).click();
  expect((await started).ok()).toBe(true);
  await expect(page.getByRole("log", { name: "Chat" })).toContainText("History check complete");
}

if (!live) {
  test.describe("F2-S1 Tailscale sign-in", () => {
    test.use({
      signInProvider: "tailscale",
      extraHTTPHeaders: {
        "Tailscale-User-Login": "owner@tailnet.example",
        "Tailscale-Serve-Marker": "fixture-serve-marker",
      },
    });
    test("opens chat without a sign-in screen", async ({ page, webHarness }) => {
      await openHome(page, webHarness);
      await expect(page.getByRole("button", { name: "Sign in", exact: true })).toHaveCount(0);
      await runChat(page);
    });
  });

  test.describe("F2-S3 Google sign-in", () => {
    test.use({ signInProvider: "google" });
    test("the selected Google flow authenticates through the F1 issuer", async ({ page, webHarness }) => {
      await openHome(page, webHarness);
      await signIn(page, webHarness);
      await runChat(page);
    });
  });
}
