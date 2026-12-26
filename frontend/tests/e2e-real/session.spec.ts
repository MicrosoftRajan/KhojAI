import { SECURITY_HEADERS } from '../../security-headers';
import { expect, test } from '../e2e/fixtures';
import { PASSWORD, register } from './register';

test('register, reload, sign out, sign in', async ({ page, context }) => {
  const { email, home } = await register(page, 'मानव संसाधन');
  await expect(page.getByText('Demo extraction: text is made up')).toBeVisible();

  const cookie = (await context.cookies()).find((c) => c.name === 'patramiq_refresh');
  expect(cookie).toMatchObject({ httpOnly: true, secure: true, sameSite: 'Strict' });
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);

  await page.reload();
  await expect(page.getByRole('button', { name: 'Workspace: मानव संसाधन' })).toBeVisible();
  await page.getByRole('button', { name: 'Account' }).click();
  await expect(page.getByText(email)).toBeVisible();
  await page.getByRole('menuitem', { name: 'Sign out' }).click();
  await expect(page).toHaveURL('/login');
  expect((await context.cookies()).filter((c) => c.name === 'patramiq_refresh')).toEqual([]);

  await page.goto(home);
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(PASSWORD);
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(home);
});

test('tabs that open together, and quick reloads, never end the session', async ({
  page,
  context,
}) => {
  const { home } = await register(page, 'Tabs');
  const tabs = await Promise.all([1, 2, 3, 4].map(() => context.newPage()));
  await Promise.all(tabs.map((tab) => tab.goto(home)));
  for (const tab of tabs) {
    await expect(tab.getByRole('button', { name: 'Workspace: Tabs' })).toBeVisible();
  }
  // Leaves the page exactly while its refresh is on the way.
  for (let i = 0; i < 4; i++) {
    const sent = page.waitForRequest('**/auth/refresh');
    await page.goto(home, { waitUntil: 'commit' });
    await sent;
  }
  await page.goto(home);
  await expect(page.getByRole('button', { name: 'Workspace: Tabs' })).toBeVisible();
});

test('two users: not found, then a viewer without controls, then removed', async ({
  page,
  browser,
}) => {
  const { home } = await register(page, 'Private');
  const guestContext = await browser.newContext();
  const guest = await guestContext.newPage();
  const { email } = await register(guest, 'Of the guest');

  await guest.goto(`${home}/settings`);
  await expect(guest.getByRole('heading', { name: 'Page not found' })).toBeVisible();

  await page.goto(`${home}/settings`);
  await page.getByLabel('Email').fill(email);
  await page.getByRole('button', { name: 'Add member' }).click();
  await expect(page.getByLabel(`Role of ${email}`)).toHaveValue('viewer');

  await guest.reload();
  await expect(guest.getByText('Your role is viewer.')).toBeVisible();
  await expect(guest.getByRole('button', { name: 'Add member' })).toHaveCount(0);

  await page.getByRole('button', { name: `Remove ${email}` }).click();
  await page.getByRole('button', { name: 'Remove', exact: true }).click();
  await expect(page.getByLabel(`Role of ${email}`)).toHaveCount(0);
  await guest.reload();
  await expect(guest.getByRole('heading', { name: 'Page not found' })).toBeVisible();
  await guestContext.close();
});

test('the web container: headers, unknown paths and hidden endpoints', async ({ request }) => {
  for (const path of ['/', '/w/anything', '/theme.js', '/assets/none.js']) {
    const reply = await request.get(path);
    expect(reply.status(), path).toBe(path.startsWith('/assets/') ? 404 : 200);
    for (const [name, value] of Object.entries(SECURITY_HEADERS)) {
      expect(reply.headers()[name.toLowerCase()], `${path} ${name}`).toBe(value);
    }
  }
  expect((await request.get('/')).headers()['cache-control']).toBe('no-cache');

  expect((await request.get('/api/v1/health')).status()).toBe(200);
  for (const path of ['health/ready', 'health//ready', 'health/%72eady', 'docs', 'openapi.json']) {
    expect((await request.get(`/api/v1/${path}`)).status(), path).toBe(404);
  }
  // The API's own headers arrive once and unchanged.
  const api = await request.get('/api/v1/workspaces');
  expect(api.status()).toBe(401);
  expect(api.headersArray().filter((h) => /security-policy/i.test(h.name))).toHaveLength(1);
  expect(api.headers()['cache-control']).toBe('no-store');

  const large = await request.post('/api/v1/auth/login', { data: 'x'.repeat(2 ** 20 + 1) });
  expect(large.status()).toBe(413);
});
