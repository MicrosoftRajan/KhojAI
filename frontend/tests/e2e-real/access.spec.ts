/** Who may do what, through the proxy, without the app: hidden buttons protect nothing. */
import { randomUUID } from 'node:crypto';

import { expect, test, type APIResponse } from '@playwright/test';

import { Account, compose } from './stack';

type Role = 'viewer' | 'editor' | 'owner';
type Rule = { method: string; path: string; needs: Role; body?: unknown };
const RANK: Role[] = ['viewer', 'editor', 'owner'];

// `:w`, `:d` and `:u` stand for the workspace, the document and its owner.
const RULES: Rule[] = [
  { method: 'GET', path: '/workspaces/:w', needs: 'viewer' },
  { method: 'PATCH', path: '/workspaces/:w', needs: 'owner', body: { name: 'Taken over' } },
  { method: 'GET', path: '/workspaces/:w/members', needs: 'viewer' },
  {
    method: 'POST',
    path: '/workspaces/:w/members',
    needs: 'owner',
    body: { email: 'x@example.com', role: 'owner' },
  },
  { method: 'PATCH', path: '/workspaces/:w/members/:u', needs: 'owner', body: { role: 'owner' } },
  { method: 'DELETE', path: '/workspaces/:w/members/:u', needs: 'owner' },
  { method: 'GET', path: '/documents?workspace_id=:w', needs: 'viewer' },
  { method: 'POST', path: '/documents/upload?workspace_id=:w', needs: 'editor', body: '%PDF-1.7' },
  { method: 'GET', path: '/documents/:d', needs: 'viewer' },
  { method: 'DELETE', path: '/documents/:d', needs: 'editor' },
  { method: 'POST', path: '/documents/:d/process?force=true', needs: 'editor' },
  { method: 'GET', path: '/documents/:d/processing', needs: 'viewer' },
  { method: 'POST', path: '/documents/:d/processing/cancel', needs: 'editor' },
  { method: 'GET', path: '/documents/:d/pages', needs: 'viewer' },
  { method: 'GET', path: '/documents/:d/pages/1', needs: 'viewer' },
  { method: 'GET', path: '/documents/:d/index', needs: 'viewer' },
  { method: 'POST', path: '/documents/:d/index', needs: 'editor' },
  {
    method: 'POST',
    path: '/chat/ask',
    needs: 'viewer',
    body: { workspace_id: ':w', question: 'synthetic fixture page' },
  },
];
/** No workspace is involved: sign-in, health, and the list of one's own workspaces. */
const OTHERS = [
  ...['POST /auth/register', 'POST /auth/login', 'POST /auth/refresh', 'POST /auth/logout'],
  ...['GET /health', 'GET /health/ready', 'GET /workspaces', 'POST /workspaces'],
];

const fill = (rule: Rule, w: string, d: string, u: string) => {
  const put = (text: string) => text.replace(':w', w).replace(':d', d).replace(':u', u);
  const body = rule.body && JSON.parse(put(JSON.stringify(rule.body)));
  return [rule.method, put(rule.path), body] as const;
};
const errorOf = async (reply: APIResponse) => {
  const { code, message } = (await reply.json()).error;
  return { status: reply.status(), code, message };
};

test('the table above has every endpoint of the API', () => {
  const code = `
from app.main import get_app
for path, item in get_app().openapi()["paths"].items():
    for method in item: print("ROUTE", method.upper(), path)`;
  const routes = compose('exec', '-T', 'api', 'python', '-c', code)
    .split('\n')
    .filter((line) => line.startsWith('ROUTE'))
    .map((line) => line.slice(6).replace('/api/v1', '').replace(/\{\w+\}/g, ':x')); // prettier-ignore
  const known = RULES.map(
    ({ method, path }) =>
      `${method} ${path.split('?')[0]!.replace(/:\w/g, ':x').replace('pages/1', 'pages/:x')}`,
  );
  expect(routes.sort()).toEqual([...known, ...OTHERS].sort());
});

test('strangers find nothing, and nobody can do more than the role allows', async () => {
  test.setTimeout(150_000);
  const [owner, viewer, editor, stranger] = await Promise.all(
    ['Secret plans', 'V', 'E', 'S'].map((name) => Account.create(name)),
  ) as [Account, Account, Account, Account]; // prettier-ignore
  await owner.addMember(viewer, 'viewer');
  await owner.addMember(editor, 'editor');
  const document = await owner.addDocument('Plans.pdf');
  const w = owner.workspaceId;

  for (const rule of RULES) {
    const name = `${rule.method} ${rule.path}`;
    const real = fill(rule, w, document, owner.id);
    // Exactly the same answer as for something that does not exist.
    const missing = fill(rule, randomUUID(), randomUUID(), randomUUID());
    const refusal = await errorOf(await stranger.call(...real));
    expect(refusal.status, name).toBe(404);
    expect(refusal, name).toEqual(await errorOf(await stranger.call(...missing)));

    const [method, path, data] = real;
    const anonymous = await stranger.http.fetch(`/api/v1${path}`, { method, data });
    expect(anonymous.status(), `${name} without a token`).toBe(401);

    for (const [role, account] of [
      ['viewer', viewer],
      ['editor', editor],
    ] as const) {
      // prettier-ignore
      const allowed = RANK.indexOf(role) >= RANK.indexOf(rule.needs);
      if (allowed && rule.method !== 'GET' && rule.path !== '/chat/ask') continue; // see below
      const status = (await account.call(...real)).status();
      expect(status, `${name} as ${role}`).toBe(allowed ? 200 : 403);
    }
  }

  // Documents of another workspace cannot be smuggled into a question about one's own.
  const own = { workspace_id: stranger.workspaceId, question: 'synthetic fixture page' };
  const smuggled = await stranger.call('POST', '/chat/ask', { ...own, document_ids: [document] });
  expect(smuggled.status()).toBe(404);

  // Nothing has changed.
  expect(await (await owner.call('GET', `/workspaces/${w}`)).json()).toMatchObject({
    name: 'Secret plans',
  });
  const members = await (await owner.call('GET', `/workspaces/${w}/members`)).json();
  expect(members.map((m: { role: string }) => m.role).sort()).toEqual([
    'editor',
    'owner',
    'viewer',
  ]);
  expect((await owner.call('GET', `/documents/${document}`)).status()).toBe(200);

  // The other direction: what an editor is allowed to do does work.
  expect((await editor.call('POST', `/documents/${document}/index`)).status()).toBe(202);
  expect((await editor.call('DELETE', `/documents/${document}`)).status()).toBe(204);
});
