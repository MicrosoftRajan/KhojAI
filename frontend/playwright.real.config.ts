import { defineConfig } from '@playwright/test';

/** Against the real containers. Start it with scripts/run-e2e-real.sh. */
export default defineConfig({
  testDir: 'tests/e2e-real',
  workers: 1, // all tests share the rate limits of one address
  forbidOnly: !!process.env.CI,
  reporter: 'list',
  use: { baseURL: 'http://localhost:13200', browserName: 'chromium' },
});
