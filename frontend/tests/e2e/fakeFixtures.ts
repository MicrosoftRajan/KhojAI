import type { BrowserContext } from '@playwright/test';

import { FakeApi } from '../fakeApi';
import { expect, test as base } from './fixtures';

/** The fake API answers all pages of one browser, so tabs share the session as in reality. */
export const test = base.extend<{ api: FakeApi }>({
  api: async ({ context }, use) => {
    const api = new FakeApi();
    await connect(context, api);
    await use(api);
  },
});

async function connect(context: BrowserContext, api: FakeApi) {
  await context.route('**/api/v1/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const reply = await api.handle({
      method: request.method(),
      path: url.pathname.replace('/api/v1', ''),
      query: url.searchParams,
      headers: request.headers(),
      json:
        request.headers()['content-type'] === 'application/json'
          ? request.postDataJSON()
          : undefined,
    });
    if (reply === 'offline') return route.abort();
    await route.fulfill({
      status: reply.status,
      headers: reply.headers,
      contentType: 'application/json',
      body: reply.json === undefined ? '' : JSON.stringify(reply.json),
    });
  });
}

export { expect };
