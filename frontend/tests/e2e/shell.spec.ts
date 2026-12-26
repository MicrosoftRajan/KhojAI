import AxeBuilder from '@axe-core/playwright';

import { SECURITY_HEADERS } from '../../security-headers';
import { expect, test } from './fixtures';

const SIZES = {
  phone: { width: 320, height: 640 },
  tablet: { width: 768, height: 1024 },
  desktop: { width: 1440, height: 900 },
};
const WCAG = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];

for (const [size, viewport] of Object.entries(SIZES)) {
  for (const colorScheme of ['light', 'dark'] as const) {
    test(`pages are accessible and fit: ${size}, ${colorScheme}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      for (const path of ['/nowhere', '/review', '/review/documents', '/review/ask']) {
        await page.goto(path);
        await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
        if (path === '/review/ask') {
          await page.getByRole('button', { name: 'Open source panel' }).click();
          await expect(page.getByRole('heading', { name: 'Sample policy.pdf' })).toBeVisible();
        }
        const { violations } = await new AxeBuilder({ page }).withTags(WCAG).analyze();
        expect(violations.map((v) => `${path} ${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
        // Everything that scrolls sideways or sticks out of the window.
        const wide = await page.evaluate(() =>
          [document.documentElement, ...document.querySelectorAll('main')]
            .filter((e) => e.scrollWidth > e.clientWidth)
            .map((e) => e.tagName),
        );
        expect(wide, path).toEqual([]);
      }
    });
  }
}

test('the security headers are sent', async ({ request }) => {
  const headers = (await request.get('/')).headers();
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) {
    expect(headers[name.toLowerCase()]).toBe(value);
  }
});

test('the policy really blocks inline scripts', async ({ browser, baseURL }) => {
  const page = await browser.newPage();
  await page.goto(`${baseURL}/nowhere`);
  const ran = await page.evaluate(() => {
    const script = document.createElement('script');
    script.textContent = 'window.injected = true';
    document.body.append(script);
    return 'injected' in window;
  });
  expect(ran).toBe(false);
  await page.close();
});

test('keyboard: skip link, navigation and focus on the new page', async ({ page, browserName }) => {
  await page.goto('/review');
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  // Safari reaches links with Option+Tab, unless its settings say otherwise.
  await page.keyboard.press(browserName === 'webkit' ? 'Alt+Tab' : 'Tab');
  await expect(page.getByRole('link', { name: 'Skip to content' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('main')).toBeFocused();

  await page.getByRole('link', { name: 'Ask' }).focus();
  await page.keyboard.press('Enter');
  await expect(page).toHaveTitle('Answer layout · PatramIQ');
  await expect(page.getByRole('main')).toBeFocused();
  await expect(page.getByRole('link', { name: 'Ask' })).toHaveAttribute('aria-current', 'page');
});

test('the sidebar remembers that it is collapsed and keeps its names', async ({ page }) => {
  await page.goto('/review');
  await page.getByRole('button', { name: 'Collapse sidebar' }).click();
  await page.reload();
  await expect(page.getByRole('button', { name: 'Expand sidebar' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Documents' })).toBeVisible();
});

test('phone: the drawer closes after a choice and gives focus back on Escape', async ({ page }) => {
  await page.setViewportSize(SIZES.phone);
  await page.goto('/review');
  const open = page.getByRole('button', { name: 'Open navigation' });
  await open.click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toBeHidden();
  await expect(open).toBeFocused();

  await open.click();
  await page.getByRole('link', { name: 'Documents' }).click();
  await expect(page.getByRole('dialog')).toBeHidden();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Empty page');
});

test('a dialog keeps focus inside, closes on Escape and gives focus back', async ({ page }) => {
  await page.goto('/review');
  const opener = page.getByRole('button', { name: 'Delete document' });
  await opener.click();
  const dialog = page.getByRole('dialog', { name: 'Delete document?' });
  await expect(dialog).toBeVisible();
  for (let i = 0; i < 6; i++) {
    await page.keyboard.press('Tab');
    // The browser may focus its own controls between rounds, never the page behind.
    const outside = await page.evaluate(() => {
      const active = document.activeElement;
      return !!active && active !== document.body && !active.closest('dialog');
    });
    expect(outside).toBe(false);
  }
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(opener).toBeFocused();
});

test('the menu works by keyboard, and the theme survives a reload', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'light' });
  await page.goto('/review');
  await page.getByRole('button', { name: 'Account' }).focus();
  await page.keyboard.press('Enter');
  await page.getByRole('menuitemradio', { name: 'Dark' }).press('Enter');
  const background = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await expect.poll(background).toBe('rgb(14, 14, 17)');
  await page.reload();
  await expect.poll(background).toBe('rgb(14, 14, 17)');
});

test('Hindi uses the Devanagari font that we ship', async ({ page }) => {
  await page.goto('/review/ask');
  await expect(page.getByText('एक कैलेंडर वर्ष')).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  const loaded = await page.evaluate(() =>
    [...document.fonts].filter((f) => f.status === 'loaded').map((f) => f.family),
  );
  expect(loaded.join()).toContain('Noto Sans Devanagari');
});
