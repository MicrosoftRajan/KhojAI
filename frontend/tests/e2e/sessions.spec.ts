import AxeBuilder from '@axe-core/playwright';

import type { FakeApi } from '../fakeApi';
import { expect, test } from './fakeFixtures';

function signedIn(api: FakeApi, name = 'HR policies') {
  const user = api.addUser('me@example.com');
  const workspace = api.addWorkspace(name, [
    [user, 'owner'],
    [api.addUser('a.very.long.address.of.a.colleague@department.example.com'), 'viewer'],
  ]);
  api.signIn(user);
  return { user, workspace, home: `/w/${workspace.id}` };
}

test('sign in, reload, sign out in one tab: both tabs end', async ({ page, context, api }) => {
  const { home } = signedIn(api);
  api.cookie = null;
  await page.goto(home);
  await page.getByLabel('Email').fill('me@example.com');
  await page.getByLabel('Password').fill('correct horse battery');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible();

  await page.getByRole('link', { name: 'Settings' }).click();
  const second = await context.newPage();
  await second.goto(home);
  await expect(second.getByRole('heading', { name: 'Overview' })).toBeVisible();
  await page.getByRole('button', { name: 'Account' }).click();
  await page.getByRole('menuitem', { name: 'Sign out' }).click();
  await expect(page).toHaveURL('/login');
  await expect(second).toHaveURL('/login');
  await page.goBack();
  await expect(page).toHaveURL(/\/login\?next=/);
  await expect(page.getByLabel('Password')).toBeVisible();
});

test('six tabs that open together keep the session', async ({ context, api }) => {
  const { home } = signedIn(api);
  api.delayMs = 50; // the fake ends the session if two refreshes overlap
  const pages = await Promise.all(Array.from({ length: 6 }, () => context.newPage()));
  await Promise.all(pages.map((p) => p.goto(home)));
  for (const p of pages) {
    await expect(p.getByRole('heading', { name: 'Overview' })).toBeVisible();
  }
  expect(api.cookie?.live).toBe(true);
});

test('another user in a second tab: the first shows nothing of the old one', async ({
  page,
  api,
}) => {
  const { home } = signedIn(api, 'Of the first user');
  await page.goto(home);
  await expect(page.getByRole('button', { name: 'Workspace: Of the first user' })).toBeVisible();
  const other = api.addUser('other@example.com');
  api.addWorkspace('Of the second user', [[other, 'owner']]);
  api.signIn(other);
  api.expireTokens();
  await page.getByRole('link', { name: 'Settings' }).click();
  await page.getByLabel('Workspace name').fill('x');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: 'Workspace: Of the second user' })).toBeVisible();
  await expect(page.getByText('Of the first user')).toHaveCount(0);
  expect(api.workspaces[0]!.name).toBe('Of the first user');
});

test('switch and create workspaces by keyboard; focus returns to the menu', async ({
  page,
  api,
}) => {
  const { user, home } = signedIn(api);
  api.addWorkspace('यात्रा नियम', [[user, 'viewer']]);
  await page.goto(home);
  const menu = page.getByRole('button', { name: /^Workspace: / });
  await menu.click();
  await page.getByRole('menuitemradio', { name: 'यात्रा नियम' }).press('Enter');
  await expect(menu).toHaveAccessibleName('Workspace: यात्रा नियम');

  await menu.click();
  await page.getByRole('menuitem', { name: 'Create workspace' }).press('Enter');
  await expect(page.getByLabel('Name', { exact: true })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menu).toBeFocused();
});

test('more workspaces than one reply holds', async ({ page, api }) => {
  const { user, home } = signedIn(api);
  for (let i = 0; i < 60; i++) api.addWorkspace(`Workspace ${i}`, [[user, 'owner']]);
  await page.goto(home);
  await page.getByRole('button', { name: /^Workspace: / }).click();
  await expect(page.getByRole('menuitemradio', { name: 'Workspace 58' })).toHaveCount(0);
  await page.getByRole('menuitem', { name: 'Load more' }).click();
  await expect(page.getByRole('menuitemradio', { name: 'Workspace 58' })).toBeVisible();
});

test('names with markup and text direction characters stay text', async ({ page, api }) => {
  const name = '<img src=x onerror=alert(1)>\u202egpj.exe';
  const { home } = signedIn(api, name);
  await page.goto(`${home}/settings`);
  await expect(page.getByRole('button', { name: /^Workspace: <img/ })).toBeVisible();
  await expect(page.locator('img[src="x"]')).toHaveCount(0);
});

for (const width of [320, 768, 1440]) {
  test(`pages are accessible and fit: ${width}`, async ({ page, api }) => {
    const { home } = signedIn(api, 'A workspace with quite a long name that must be cut off');
    const cookie = api.cookie;
    await page.setViewportSize({ width, height: 800 });
    for (const colorScheme of ['light', 'dark'] as const) {
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      for (const path of ['/login', '/register', home, `${home}/settings`]) {
        api.cookie = path.startsWith('/w/') ? cookie : null;
        await page.goto(path);
        await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
        if (path.endsWith('settings')) await expect(page.getByText('(you)')).toBeVisible();
        const { violations } = await new AxeBuilder({ page })
          .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
          .analyze();
        expect(violations.map((v) => `${path} ${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
        const wide = await page.evaluate(() =>
          [document.documentElement, ...document.querySelectorAll('main')]
            .filter((e) => e.scrollWidth > e.clientWidth)
            .map((e) => e.tagName),
        );
        expect(wide, path).toEqual([]);
      }
    }
  });
}
