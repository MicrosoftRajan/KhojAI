/** After ordinary use: what is left in the browser, in the logs and in the web image. */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { expect, test } from '../e2e/fixtures';
import { file, pdf } from '../pdf';
import { PASSWORD, register } from './register';
import { compose, ORIGIN } from './stack';

const SECRETS = join(import.meta.dirname, '../../../infrastructure/secrets');

test('nothing private is left behind', async ({ page, context }) => {
  test.setTimeout(150_000);
  const tokens = new Set<string>();
  const addresses = new Set<string>();
  page.on('request', (request) => {
    addresses.add(request.url());
    const token = request.headers().authorization?.replace('Bearer ', '');
    if (token) tokens.add(token);
  });
  page.on('framenavigated', (frame) => addresses.add(frame.url()));

  const { email, home } = await register(page, 'Workspace-Zanzibar');
  await page.getByLabel('PDF files').setInputFiles(file('Filename-Zanzibar.pdf', pdf(2)));
  await expect(page.getByText('Ready', { exact: true }).last()).toBeVisible({ timeout: 90_000 });
  await page.goto(`${home}/ask`);
  await page.getByLabel('Question').fill('synthetic fixture page Question-Zanzibar');
  await page.keyboard.press('Enter');
  await expect(page.getByText(/AI answer|do not contain/)).toBeVisible();

  const refresh = (await context.cookies()).find((c) => c.name === 'patramiq_refresh')!.value;
  expect(tokens.size).toBeGreaterThan(0);
  const credentials = [PASSWORD, refresh, ...tokens];
  const content = ['Workspace-Zanzibar', 'Filename-Zanzibar', 'Question-Zanzibar', email];

  const kept = await page.evaluate(async () => ({
    local: { ...localStorage },
    session: { ...sessionStorage },
    cookie: document.cookie,
    databases: await indexedDB.databases(),
    caches: await caches.keys(),
    workers: (await navigator.serviceWorker.getRegistrations()).length,
    history: JSON.stringify(history.state),
  }));
  expect(kept).toMatchObject({ cookie: '', databases: [], caches: [], workers: 0, session: {} });
  const inBrowser = JSON.stringify(kept) + [...addresses].join('\n');
  const logs = compose('logs', '--no-color');
  expect(logs).toContain('/api/v1/chat/ask');
  // They reach up to this test. After a crash, Docker may return only the lines before it.
  expect(logs).toContain(home.split('/').at(-1)!);
  for (const value of [...credentials, ...content]) {
    expect(inBrowser.includes(value), `in the browser: ${value.slice(0, 20)}`).toBe(false);
    expect(logs.includes(value), `in a log: ${value.slice(0, 20)}`).toBe(false);
    expect(logs.includes(encodeURIComponent(value))).toBe(false);
  }
});

test('the web container has no secrets, no tools of ours, and no way to the data', () => {
  const inWeb = (script: string) => compose('exec', '-T', 'web', 'sh', '-c', script);
  // Everything we put into the image, its settings, and what it was started with.
  const all = inWeb('cat $(find /srv/app /etc/nginx -type f); env; cat /proc/1/environ');
  expect(all).toContain('<div id="root">');
  const values = readdirSync(SECRETS)
    .map((name) => readFileSync(join(SECRETS, name), 'utf8').trim())
    .filter((value) => value.length >= 8);
  expect(values.length).toBeGreaterThan(5);
  for (const value of values) expect(all.includes(value)).toBe(false);
  expect(all).not.toMatch(/PATRAMIQ_\w+=/);

  expect(inWeb('id -u').trim()).toBe('101');
  expect(inWeb('find /srv/app -name "*.map" -o -name "*.ts*" -o -name ".*"').trim()).toBe('');
  expect(inWeb('touch /srv/app/x /etc/nginx/x 2>/dev/null || echo refused').trim()).toBe('refused');
  for (const host of ['postgres:5432', 'qdrant:6333']) {
    const [name, port] = host.split(':');
    expect(inWeb(`nc -w 2 ${name} ${port} </dev/null >/dev/null 2>&1 || echo no`).trim()).toBe(
      'no',
    );
  }
});

test('odd requests do not reach what is hidden', async ({ request }) => {
  const paths = [
    ...['/api/v1/health/ready/', '/api/v1/./health/ready', '/api/v1/x/../health/ready'],
    ...['/api//v1/health/ready', '/api/v1/health/ready?x=1', '/api/v1/health/ready%2f'],
    ...['//api/v1/health/ready', '/api/v1/health/ready;x', '/API/v1/health/ready'],
  ];
  for (const path of paths) {
    const reply = await request.get(ORIGIN + path, { maxRedirects: 0 });
    expect(await reply.text(), path).not.toMatch(/postgres|qdrant|"status"/);
  }
  for (const path of ['/.env', '/nginx.conf', '/assets/../../etc/passwd', '/%2e%2e/etc/passwd']) {
    expect(await (await request.get(ORIGIN + path)).text(), path).not.toMatch(/root:|worker_/);
  }
  const foreign = await request.get('/api/v1/health', { headers: { Host: 'evil.example' } });
  expect(foreign.status()).toBe(400);
  const foreignCalls: Record<string, string>[] = [
    {},
    { Origin: 'https://evil.example', 'X-PatramIQ-CSRF': '1' },
  ];
  for (const headers of foreignCalls) {
    const reply = await request.post('/api/v1/auth/refresh', { headers });
    expect(reply.status()).toBe(403);
    expect(reply.headers()['access-control-allow-origin']).toBeUndefined();
  }
});
