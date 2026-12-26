import { test as base, expect, type Page } from '@playwright/test';

/** Every test fails on a CSP violation, a script error or a request to another origin. */
export const test = base.extend<{ clean: void }>({
  clean: [
    async ({ context, baseURL }, use) => {
      const problems: string[] = [];
      context.on('weberror', (e) => problems.push(`error: ${e.error().message}`));
      context.on('console', (m) => {
        // The browser itself reports every 4xx reply, such as the 401 before sign-in.
        if (m.type() !== 'error' || m.text().startsWith('Failed to load resource')) return;
        // Firefox: the test opened another page while a font was loading (NS_BINDING_ABORTED).
        if (/^\[JavaScript Error: "downloadable font: .* status=2152398850 /.test(m.text())) return;
        // Safari's engine on Linux: a hint for phone keyboards in index.html that it does not know.
        if (m.text() === 'Viewport argument key "interactive-widget" not recognized and ignored.')
          return;
        problems.push(`console: ${m.text()}`);
      });
      context.on('request', (r) => {
        if (/^(https?|wss?):/.test(r.url()) && !r.url().startsWith(`${baseURL}/`)) {
          problems.push(`foreign request: ${r.url()}`);
        }
      });
      await use();
      expect(problems).toEqual([]);
    },
    { auto: true },
  ],
});

/** For looking at. Only in Chromium: in WebKit, Playwright itself breaks the style policy here. */
export async function shot(page: Page, name: string) {
  if (page.context().browser()?.browserType().name() !== 'chromium') return;
  await page.screenshot({ path: `test-results/shots/${name}.png`, animations: 'disabled' });
}

export { expect };
