import { defineConfig } from "@playwright/test";

const browserEnv = { ...process.env };
delete browserEnv.OPENAI_API_KEY;

export default defineConfig({
  workers: 1,
  timeout: 90_000,
  reporter: [
    ["list"],
    ["json", { outputFile: "test-results/f1-results.json" }],
  ],
  use: { browserName: "chromium", trace: "retain-on-failure", launchOptions: { env: browserEnv } },
});
