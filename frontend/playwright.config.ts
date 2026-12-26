import { defineConfig } from '@playwright/test';

/** Runs against the built app with its real security headers, never the development server. */
export default defineConfig({
  testDir: 'tests/e2e',
  fullyParallel: true,
  timeout: 90_000, // the axe checks of a whole page set are slow in Firefox
  forbidOnly: !!process.env.CI,
  reporter: 'list',
  use: { baseURL: 'http://localhost:3100' },
  projects: [
    { name: 'chromium', use: { browserName: 'chromium' } },
    { name: 'webkit', use: { browserName: 'webkit' } }, // the engine of Safari
    // Playwright's Firefox does not start on every Mac.
    ...(process.env.CI ? [{ name: 'firefox', use: { browserName: 'firefox' as const } }] : []),
  ],
  webServer: {
    command: 'npm run preview:review',
    url: 'http://localhost:3100',
    reuseExistingServer: false,
  },
});
