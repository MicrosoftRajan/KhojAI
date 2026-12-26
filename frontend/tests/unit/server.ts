import { http, HttpResponse } from 'msw';
import { setupServer } from 'msw/node';
import { afterAll, afterEach, beforeAll } from 'vitest';

import { FakeApi } from '../fakeApi';

/** Real `fetch` calls of the code under test, answered by a `FakeApi`. */
export function setupFakeApi(): { readonly api: FakeApi } {
  const holder = { api: new FakeApi() };
  const server = setupServer(
    http.all('*/api/v1/*', async ({ request }) => {
      const url = new URL(request.url);
      const isJson = request.headers.get('content-type') === 'application/json';
      const reply = await holder.api.handle({
        method: request.method,
        path: url.pathname.replace('/api/v1', ''),
        query: url.searchParams,
        headers: Object.fromEntries(request.headers),
        json: isJson ? await request.json() : undefined,
      });
      if (reply === 'offline') return HttpResponse.error();
      return reply.json === undefined
        ? new HttpResponse(null, { status: reply.status, headers: reply.headers })
        : HttpResponse.json(reply.json, { status: reply.status, headers: reply.headers });
    }),
  );
  beforeAll(() => server.listen({ onUnhandledFrame: 'error' }));
  afterEach(() => {
    holder.api = new FakeApi();
  });
  afterAll(() => server.close());
  return holder;
}
