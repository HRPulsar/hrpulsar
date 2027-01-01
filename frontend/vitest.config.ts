import path from "node:path";
import { defineConfig } from "vitest/config";

export default defineConfig({
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  test: {
    include: ["src/**/*.test.{ts,tsx}"],
    exclude: ["e2e/**"],
    // The default 5 s is too tight for the jsdom tests when the machine is busy:
    // they fail with "Test timed out in 5000ms" and pass when run alone. 15 s is
    // what the heavy tests already set for themselves; a larger value given to a
    // single test still wins. The timeout bounds the wait, it changes no assertion.
    testTimeout: 15_000,
  },
});
