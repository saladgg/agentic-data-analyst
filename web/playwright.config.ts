import { defineConfig, devices } from "@playwright/test";

const PORT = 3210;

export default defineConfig({
  testDir: "e2e",
  // The replayed model answers one run at a time.
  workers: 1,
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      // Needs EVAL_DATABASE_URL; scripts/web-e2e.sh sets it.
      command: "uv run python web/e2e/api_server.py",
      cwd: "..",
      url: "http://127.0.0.1:8787/api/health/live",
      stdout: "pipe",
      timeout: 60_000,
    },
    {
      command: `sh e2e/serve.sh ${PORT}`,
      url: `http://127.0.0.1:${PORT}/healthz`,
      env: {
        ENV: "development",
        API_BASE_URL: "http://127.0.0.1:8787",
        API_KEY: "web-e2e-key",
      },
    },
  ],
});
