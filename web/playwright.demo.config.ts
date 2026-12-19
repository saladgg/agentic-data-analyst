import { defineConfig, devices } from "@playwright/test";

import base from "./playwright.config";

/**
 * Records the README's demo (scripts/record-demo.sh): the same servers as the
 * browser tests, with recorded model answers, filmed at a readable pace.
 */
const size = { width: 1280, height: 800 };

export default defineConfig({
  ...base,
  testMatch: "demo.record.ts",
  outputDir: "demo-results",
  reporter: "list",
  timeout: 120_000,
  use: {
    ...base.use,
    viewport: size,
    video: { mode: "on", size },
    launchOptions: { slowMo: 120 },
  },
  projects: [{ name: "demo", use: { ...devices["Desktop Chrome"], viewport: size } }],
});
