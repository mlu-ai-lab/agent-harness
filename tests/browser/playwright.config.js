import { defineConfig } from "@playwright/test";

const browserEnv = { ...process.env };
delete browserEnv.OPENAI_API_KEY;
const live = process.env.F1_BROWSER_MODE === "live";

export default defineConfig({
  workers: 1,
  // Multiple real model calls can occur between two browser assertions.
  timeout: live ? 180_000 : 90_000,
  expect: { timeout: live ? 30_000 : 5_000 },
  reporter: [
    ["list"],
    ["json", { outputFile: "test-results/f1-results.json" }],
  ],
  use: { browserName: "chromium", trace: "retain-on-failure", launchOptions: { env: browserEnv } },
});
