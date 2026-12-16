import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": `${import.meta.dirname}/src`,
      // Only Next's bundler knows the real one, which fails client bundles.
      "server-only": `${import.meta.dirname}/tests/empty.ts`,
    },
  },
  test: {
    include: ["tests/**/*.test.{ts,tsx}"],
    environment: "jsdom",
    setupFiles: ["tests/setup.ts"],
    restoreMocks: true,
    unstubGlobals: true,
    coverage: {
      include: ["src/**/*.{ts,tsx}"],
      exclude: [
        "src/lib/schema.d.ts",
        // Next's entry files are covered by the browser tests (e2e/).
        "src/app/**/{page,layout,not-found,error}.tsx",
        "src/instrumentation*.ts",
      ],
      thresholds: { lines: 95, statements: 95, functions: 95, branches: 90 },
    },
  },
});
