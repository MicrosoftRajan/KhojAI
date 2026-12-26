/** What axe cannot see: where the focus is, what is covered, zoom, touch and announcements. */
import type { Page } from '@playwright/test';

import { answered, citation } from '../answers';
import type { FakeApi } from '../fakeApi';
import { file } from '../pdf';
import { expect, test } from './fakeFixtures';
import { shot } from './fixtures';

function setup(api: FakeApi) {
  const user = api.addUser('me@example.com');
  const workspace = api.addWorkspace('HR policies', [
    [user, 'owner'],
    [api.addUser('colleague@example.com'), 'viewer'],
  ]);
  const cited = api.element('paragraph', 'Casual leave limit is 12 days per calendar year.');
  const table = api.element('table', '', {
    columns: ['Grade', 'Days'],
    rows: Array.from({ length: 300 }, (_, i) => [`Grade ${i}`, `${i} days`]),
  });
  const rules = Array.from({ length: 20 }, (_, i) => api.element('paragraph', `Rule ${i}`));
  const policy = api.addDocument(workspace, 'Leave policy 2024.pdf', {
    pages: 6,
    text: { 4: { elements: [...rules, cited, table] } },
  });
  api.addDocument(workspace, 'यात्रा और अवकाश नियम.pdf');
  api.answer = answered({
    citations: [citation(1, { document_id: policy.id, element_id: cited.id })],
  });
  const home = `/w/${workspace.id}`;
  return { user, home, policy };
}

const active = (page: Page) =>
  page.evaluate(() => {
    const e = document.activeElement!;
    if (e.id === 'main') return 'main';
    const label = e instanceof HTMLInputElement ? e.labels?.[0] : undefined;
    return e.getAttribute('aria-label') ?? (label ?? e).textContent!.trim();
  });

/** Presses Tab until the control has the focus, as somebody without a mouse has to. */
async function tabTo(page: Page, name: string | RegExp, key = 'Tab', most = 40) {
  const seen: string[] = [];
  for (let i = 0; i < most; i++) {
    await page.keyboard.press(key);
    const now = await active(page);
    if (typeof name === 'string' ? now === name : name.test(now)) return;
    seen.push(now.slice(0, 40));
  }
  throw new Error(`${name} was not reached: ${seen.join(' | ')}`);
}

/** Is the focused control visible, and not below something that stays in place? (WCAG 2.4.11) */
const isCovered = (page: Page) =>
  page.evaluate(() => {
    const e = document.activeElement!;
    const { left, top, width, height } = e.getBoundingClientRect();
    if (!width || e.matches('main, aside, dialog, [role=region]')) return false;
    const points = [0.1, 0.5, 0.9].map((part) =>
      document.elementFromPoint(left + Math.min(width / 2, 20), top + height * part),
    );
    return points.every((p) => !p || (!e.contains(p) && !p.contains(e)));
  });

test('from sign-in to the source and back without a mouse', async ({ page, api, browserName }) => {
  test.skip(browserName === 'webkit', 'Safari skips links and buttons with Tab by default');
  const { home } = setup(api);
  await page.goto(home);
  await expect(page).toHaveURL(/\/login/);
  await page.getByLabel('Email').focus();
  await page.keyboard.type('me@example.com');
  await page.keyboard.press('Tab');
  await page.keyboard.type('correct horse battery');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible();
  await expect(page.getByRole('main')).toBeFocused();

  await tabTo(page, 'Ask about your documents');
  await page.keyboard.type('What is the limit?');
  await page.keyboard.press('Enter');
  await expect(page.getByText('AI answer')).toBeVisible();
  await expect(page.getByRole('main')).toBeFocused();
  await tabTo(page, /^Source 1:/);
  await page.keyboard.press('Enter');
  await expect(page.locator('mark')).toBeInViewport();
  await tabTo(page, 'Next page');
  await page.keyboard.press('Enter');
  await expect(page.getByText('Page 5 of 6')).toBeVisible();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Enter'); // there is no page 7
  await expect(page.getByText('Page 6 of 6')).toBeVisible();
  expect(await active(page)).toBe('Next page'); // inactive now, but not lost
  await tabTo(page, 'Go to page 4', 'Shift+Tab');
  await page.keyboard.press('Enter');
  await expect(page.locator('mark')).toBeInViewport();
  await tabTo(page, 'Close', 'Shift+Tab');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: /^Source 1:/ })).toBeFocused();
});

for (const [width, height] of [
  [1440, 900],
  [320, 640],
] as const) {
  test(`the focus is never covered: ${width}`, async ({ page, api, browserName }) => {
    test.skip(browserName === 'webkit', 'Safari skips links and buttons with Tab by default');
    const { user, home, policy } = setup(api);
    api.signIn(user);
    await page.setViewportSize({ width, height });
    const covered: string[] = [];
    const walk = async (name: string) => {
      for (const key of ['Tab', 'Shift+Tab']) {
        for (let i = 0; i < 30; i++) {
          await page.keyboard.press(key);
          if (await isCovered(page)) covered.push(`${name}, ${key}: ${await active(page)}`);
        }
      }
    };
    for (const path of ['', '/documents', `/documents/${policy.id}?page=4`, '/settings']) {
      await page.goto(home + path);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      await page.waitForLoadState('networkidle');
      await walk(path);
    }
    await page.goto(`${home}/ask`);
    await page.getByLabel('Question').fill('limit?');
    await page.keyboard.press('Enter');
    await expect(page.getByText('AI answer')).toBeVisible();
    await walk('answer');
    await page.getByRole('button', { name: /^Source 1:/ }).click();
    await expect(page.locator('mark')).toBeInViewport();
    await walk('source');
    expect(covered).toEqual([]);
  });
}

test('the focus is kept when the pressed button disappears', async ({ page, api }) => {
  const { user, home } = setup(api);
  api.signIn(user);
  await page.goto(`${home}/documents`);
  await page
    .getByLabel('PDF files')
    .setInputFiles([file('One.pdf'), file('Two.pdf'), file('bad.pdf', Buffer.from('x'))]);
  await expect(page.getByText('Uploaded, processing started')).toHaveCount(2);
  await page.getByRole('button', { name: 'Dismiss One.pdf' }).press('Enter');
  await expect(page.getByRole('region', { name: 'Uploads' })).toBeFocused();
  await page.getByRole('button', { name: 'Clear finished' }).press('Enter');
  await expect(page.getByRole('main')).toBeFocused();

  api.overrides.set('POST /chat/ask', { status: 503 });
  await page.goto(`${home}/ask`);
  await page.getByLabel('Question').fill('limit?');
  await page.getByRole('button', { name: 'Ask', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Ask', exact: true })).toBeFocused();
  api.overrides.clear();
  await page.getByRole('button', { name: 'Try again' }).press('Enter');
  await expect(page.getByText('AI answer')).toBeVisible();
  await expect(page.getByRole('region', { name: 'Answer' })).toBeFocused();
});

/** Controls that stick out of the window, and text that is cut off without a way to read it. */
const problemsOf = (page: Page) =>
  page.evaluate(() => {
    const wide = [...document.querySelectorAll('html, main, aside, dialog')]
      .filter((e) => e.scrollWidth > e.clientWidth + 1)
      .map((e) => `${e.tagName} scrolls sideways`);
    const out = [...document.querySelectorAll('button, a, input, select, textarea')]
      .filter((e) => {
        const { left, right, width } = e.getBoundingClientRect();
        const inTable = e.closest('.overflow-x-auto');
        return width > 1 && !inTable && (left < -1 || right > window.innerWidth + 1);
      })
      .map((e) => `outside: ${e.outerHTML.slice(0, 120)}`);
    const cut = [...document.querySelectorAll('button, a, p, h1, h2, label, span')]
      .filter((e) => {
        const { overflowY, textOverflow } = getComputedStyle(e);
        const hides = overflowY === 'hidden' && textOverflow !== 'ellipsis';
        return hides && !e.matches('.sr-only') && e.scrollHeight > e.clientHeight + 1;
      })
      .map((e) => `cut off: ${e.outerHTML.slice(0, 120)}`);
    return [...wide, ...out, ...cut];
  });

test('400% zoom and wider text spacing: nothing is cut off or out of reach', async ({
  page,
  api,
}) => {
  const { user, home, policy } = setup(api);
  for (const spacing of [false, true]) {
    // 1280 x 1024 at 400%
    await page.setViewportSize({ width: 320, height: spacing ? 640 : 256 });
    api.cookie = null;
    for (const path of [
      '/login',
      '/register',
      home,
      `${home}/documents`,
      `${home}/documents/${policy.id}?page=4`,
      `${home}/settings`,
      `${home}/ask`,
    ]) {
      if (path === home) api.signIn(user);
      await page.goto(path);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      if (spacing) {
        await page.evaluate(() => {
          const sheet = new CSSStyleSheet(); // the policy blocks <style>
          sheet.replaceSync(
            `* { line-height: 1.5 !important; letter-spacing: 0.12em !important; word-spacing: 0.16em !important; }
             p { margin-bottom: 2em !important; }`, // WCAG 1.4.12
          );
          document.adoptedStyleSheets.push(sheet);
        });
      }
      if (path.endsWith('/ask')) {
        await page.getByLabel('Question').fill('limit?');
        await page.keyboard.press('Enter');
        await expect(page.getByText('AI answer')).toBeVisible();
      }
      await page.waitForLoadState('networkidle');
      expect(await problemsOf(page), path).toEqual([]);
      const name = path.split('?')[0]!.split('/').at(-1);
      await shot(page, `zoom-${name}-${spacing}`);
    }
    await page.getByRole('button', { name: /^Source 1:/ }).click();
    await expect(page.locator('mark')).toBeInViewport();
    expect(await problemsOf(page), 'source').toEqual([]);
    await shot(page, `zoom-source-${spacing}`);
  }
});

test.describe('on a phone', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 750 } });

  test('controls are large enough, and asking closes the keyboard', async ({ page, api }) => {
    const { user, home, policy } = setup(api);
    api.signIn(user);
    test.skip(
      !(await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches)),
      'this browser cannot imitate a finger',
    );
    for (const path of ['', '/documents', `/documents/${policy.id}?page=4`, '/settings', '/ask']) {
      await page.goto(home + path);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      await page.waitForLoadState('networkidle');
      const small = await page.evaluate(() =>
        [...document.querySelectorAll('button, input:not([hidden]), select, textarea')]
          .filter((e) => {
            const { width, height } = e.getBoundingClientRect();
            const zooms = !e.matches('button') && parseFloat(getComputedStyle(e).fontSize) < 16;
            const extra = parseFloat(getComputedStyle(e, '::after').top) || 0;
            return zooms || (width > 1 && height - 2 * extra < 44);
          })
          .map((e) => e.outerHTML.slice(0, 160)),
      );
      expect(small, path).toEqual([]);
    }
    await page.getByLabel('Question').fill('limit?');
    // With the keyboard open, a phone leaves about this much.
    await page.setViewportSize({ width: 390, height: 400 });
    await page.getByLabel('Question').scrollIntoViewIfNeeded();
    await expect(page.getByLabel('Question')).toBeInViewport({ ratio: 0.9 });
    await page.getByRole('button', { name: 'Ask', exact: true }).tap();
    await expect(page.getByText('AI answer')).toBeVisible();
    await expect(page.getByLabel('Question')).not.toBeFocused();
    await page.getByRole('button', { name: /^Source 1:/ }).tap();
    await expect(page.getByRole('dialog').locator('mark')).toBeInViewport();
  });
});

test('Hindi is marked as Hindi; the end of processing is announced once', async ({ page, api }) => {
  const { user, home } = setup(api);
  api.signIn(user);
  const [latest] = api.documents;
  latest!.status = 'processing';
  latest!.processing = { status: 'processing', pages_done: 1 };
  await page.goto(`${home}/documents`);
  await expect(page.getByRole('link', { name: /अवकाश/ })).toHaveAttribute('lang', 'hi');
  await expect(page.getByRole('link', { name: /^Leave/ })).not.toHaveAttribute('lang');
  const announced = page.getByRole('table').getByRole('status');
  await expect(page.getByText(/^Extracting/)).toBeVisible();
  await expect(announced.filter({ hasText: /./ })).toHaveCount(0);
  api.advance(latest!);
  api.advance(latest!);
  await expect(announced.filter({ hasText: /./ })).toHaveText(`${latest!.name}: Ready`, {
    timeout: 10_000,
  });
});
