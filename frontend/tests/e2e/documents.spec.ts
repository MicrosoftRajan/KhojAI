import AxeBuilder from '@axe-core/playwright';

import type { FakeApi } from '../fakeApi';
import { file } from '../pdf';
import { expect, test } from './fakeFixtures';
import { shot } from './fixtures';

function library(api: FakeApi) {
  const user = api.addUser('me@example.com');
  const workspace = api.addWorkspace('HR policies', [[user, 'editor']]);
  api.signIn(user);
  api.addDocument(workspace, 'Old scan.pdf', {
    status: 'failed',
    processing: { status: 'failed', error_code: 'render_failed' },
  });
  api.addDocument(workspace, 'Empty.pdf', { index: { status: 'completed', chunk_count: 0 } });
  api.addDocument(workspace, 'Unindexed.pdf', { index: { status: 'not_started' } });
  api.addDocument(workspace, `${'A_very_long_name_without_any_space_'.repeat(5)}.pdf`, {
    status: 'uploaded',
    processing: { status: 'not_started' },
  });
  api.addDocument(workspace, 'यात्रा भत्ता नियम.pdf', {
    status: 'processing',
    pages: 40,
    processing: { status: 'processing', pages_done: 12 },
  });
  const ready = api.addDocument(workspace, 'Leave policy 2024.pdf', {
    processing: { status: 'completed', pages_done: 2, pages_with_warnings: 1, finished_at: 'a' },
    text: {
      1: {
        warnings: ['substituted_fonts'],
        elements: [
          api.element('heading', 'Casual leave', null, 1),
          api.element('paragraph', 'आकस्मिक अवकाश 12 दिन का है। <b onclick="alert(1)">x</b>'),
          api.element('list_item', '• Apply three days before'),
          api.element('table', '', {
            caption: 'Entitlement by grade',
            columns: Array.from({ length: 14 }, (_, i) => `Column number ${i}`),
            rows: [Array.from({ length: 14 }, (_, i) => `Value ${i}`)],
            header_rows: 1,
          }),
          api.element('chart', 'Leave by year', {
            caption: 'Leave',
            series: [{ name: 'Days', points: [['2024', null]] }],
          }),
        ],
      },
    },
  });
  return { workspace, ready, home: `/w/${workspace.id}` };
}

test('upload with the button, follow it, and drop another file', async ({ page, api }) => {
  const { home } = library(api);
  await page.goto(`${home}/documents`);
  await page.getByLabel('PDF files').setInputFiles(file('New policy.pdf'));
  const row = page.getByRole('row').filter({ hasText: 'New policy.pdf' });
  await expect(row.getByText('Queued')).toBeVisible();
  const document = api.documents[0]!;
  for (const text of ['Extracting, 1 of 2 pages', 'Indexing', 'Ready']) {
    api.advance(document);
    await expect(row.getByText(text, { exact: true })).toBeVisible({ timeout: 8_000 });
  }

  const transfer = await page.evaluateHandle(() => {
    const data = new DataTransfer();
    data.items.add(new File(['%PDF-1.7 x'], 'Dropped.pdf', { type: 'application/pdf' }));
    return data;
  });
  await page.dispatchEvent('main', 'dragover', { dataTransfer: transfer });
  await expect(page.getByText('Drop PDF files to upload them')).toBeVisible();
  await page.dispatchEvent('main', 'drop', { dataTransfer: transfer });
  await expect(page.getByText('Drop PDF files to upload them')).toHaveCount(0);
  await expect(page.getByRole('table').getByRole('link', { name: 'Dropped.pdf' })).toBeVisible();
});

test('leaving the app during an upload asks first; other pages do not stop it', async ({
  page,
  api,
}) => {
  const { home } = library(api);
  await page.goto(`${home}/documents`);
  let release = () => {};
  const held = new Promise<void>((done) => (release = done));
  await page.route('**/documents/upload?*', async (route) => {
    await held;
    await route.fallback();
  });
  await page.getByLabel('PDF files').setInputFiles(file('Slow.pdf'));
  await page.getByRole('link', { name: 'Settings' }).click();
  const asked = page.waitForEvent('dialog');
  void page.reload().catch(() => {}); // never settles if the user stays
  const dialog = await asked;
  expect(dialog.type()).toBe('beforeunload');
  await dialog.dismiss();
  release();
  await page.getByRole('link', { name: 'Documents' }).click();
  await expect(page.getByText('Uploaded, processing started')).toBeVisible();
});

test('delete by keyboard: asks, names the document, and keeps the focus useful', async ({
  page,
  api,
}) => {
  const { home } = library(api);
  await page.goto(`${home}/documents`);
  const button = page.getByRole('button', { name: 'Delete Empty.pdf' });
  await button.press('Enter');
  await expect(page.getByRole('dialog')).toContainText('“Empty.pdf”');
  await page.keyboard.press('Escape');
  await expect(button).toBeFocused();
  await button.press('Enter');
  await page.getByRole('dialog').getByRole('button', { name: 'Delete' }).press('Enter');
  await expect(button).toHaveCount(0);
  await expect(page.locator('#main')).toBeFocused();
});

for (const width of [320, 768, 1440]) {
  test(`document pages are accessible and fit: ${width}`, async ({ page, api }) => {
    const { home, ready } = library(api);
    await page.setViewportSize({ width, height: 900 });
    for (const colorScheme of ['light', 'dark'] as const) {
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      for (const [name, path] of [
        ['overview', home],
        ['documents', `${home}/documents`],
        ['details', `${home}/documents/${ready.id}`],
      ] as const) {
        await page.goto(path);
        await expect(page.getByText('Ready').first()).toBeVisible();
        if (name === 'details') await expect(page.getByText('Casual leave')).toBeVisible();
        if (name === 'documents') {
          await page
            .getByLabel('PDF files')
            .setInputFiles([file('not a pdf.pdf', Buffer.from('<html>')), file('Fine.pdf')]);
          await expect(page.getByText('Uploaded, processing started')).toBeVisible();
        }
        await shot(page, `${name}-${width}-${colorScheme}`);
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
