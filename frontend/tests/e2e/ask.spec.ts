import AxeBuilder from '@axe-core/playwright';
import type { Page } from '@playwright/test';

import { abstained, answered, citation, conflict } from '../answers';
import type { FakeApi } from '../fakeApi';
import { expect, test } from './fakeFixtures';
import { shot } from './fixtures';

function ready(api: FakeApi) {
  const user = api.addUser('me@example.com');
  const workspace = api.addWorkspace('HR policies', [[user, 'viewer']]);
  api.signIn(user);
  const rules = (from: number) =>
    Array.from({ length: 30 }, (_, i) => api.element('paragraph', `Rule ${from + i}: be on time.`));
  const words = api.element('paragraph', 'Casual leave limit is 12 days per calendar year.');
  const rows = Array.from({ length: 5000 }, (_, i) => [`Grade ${i}`, `${i} days`, 'x'.repeat(60)]);
  const table = api.element('table', '', { columns: ['Grade', 'Leave', 'Note'], rows });
  const policy = api.addDocument(workspace, 'Leave policy 2024.pdf', {
    pages: 18,
    text: {
      4: {
        elements: [api.element('heading', '3. Casual leave'), ...rules(1), words, ...rules(31)],
      },
      5: { elements: [table] },
    },
  });
  api.addDocument(workspace, 'यात्रा और अवकाश नियम.pdf');
  const cite = (id: number, change: object) => citation(id, { document_id: policy.id, ...change });
  const onPage5 = { page_start: 5, page_end: 5, element_id: table.id };
  const citations = [
    cite(1, { element_id: words.id }),
    cite(2, { ...onPage5, quote: 'Grade: Grade 4321; Leave: 4321 days' }),
    cite(3, { ...onPage5, quote: 'Words that are split over cells' }),
    cite(4, { page_end: 5, element_id: null }),
  ];
  const segments = citations.map(({ id }) => ({ text: `Statement ${id}.`, citations: [id] }));
  api.answer = answered({ citations, segments });
  const home = `/w/${workspace.id}`;
  return { home, ask: `${home}/ask` };
}

async function askSomething(page: Page) {
  await page.getByLabel('Question').fill('What is the casual leave limit?');
  await page.keyboard.press('Enter');
}

const violationsOf = async (page: Page) => {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  return violations.map((v) => `${v.id}: ${v.nodes[0]?.html}`);
};

test('ask by keyboard, open the document, and keep the page after "back"', async ({
  page,
  api,
}) => {
  const { ask } = ready(api);
  await page.goto(ask);
  await page.getByLabel('Question').fill('Casual leave kitni milti hai?');
  await page.keyboard.press('Enter');
  await expect(page.getByText('Statement 1.')).toBeVisible();
  await page.getByRole('button', { name: /^Source 1/ }).press('Enter');
  const panel = page.getByRole('complementary', { name: 'Leave policy 2024.pdf' });
  await expect(panel).toBeFocused();
  await expect(panel.locator('mark')).toBeInViewport();
  await panel.getByRole('link', { name: 'Open the document' }).click();
  await expect(page).toHaveURL(/\/documents\/.*page=4$/);
  await expect(
    page.getByRole('heading', { level: 1, name: 'Leave policy 2024.pdf' }),
  ).toBeVisible();
  await page.goBack(); // to the answer with its source
  await expect(panel.locator('mark')).toBeInViewport();
  await page.goBack();
  await expect(panel).toBeHidden();
  await expect(page.getByText('Statement 1.')).toBeVisible();
  await page.reload();
  await expect(page.getByText('Ask about your documents')).toBeVisible(); // not saved
});

test('cancel closes the connection', async ({ page, api }) => {
  const { ask } = ready(api);
  await page.route('**/chat/ask', () => {}); // never answered
  await page.goto(ask);
  await page.getByLabel('Question').fill('limit?');
  await page.getByRole('button', { name: 'Ask', exact: true }).click();
  await expect(page.getByText('2 s')).toBeVisible();
  const closed = page.waitForEvent('requestfailed', (r) => r.url().endsWith('/chat/ask'));
  await page.getByRole('button', { name: 'Cancel' }).click();
  await closed;
  await expect(page.getByLabel('Question')).toHaveValue('limit?');
});

for (const [width, height] of [
  [320, 500],
  [320, 800],
  [768, 900],
  [1440, 900],
] as const) {
  test(`the ask page is accessible and fits: ${width} x ${height}`, async ({ page, api }) => {
    const { ask, home } = ready(api);
    const hindi = {
      answer: 'पर्याप्त जानकारी नहीं है।',
      language: 'hi',
    };
    await page.setViewportSize({ width, height });
    for (const colorScheme of ['light', 'dark'] as const) {
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      for (const state of ['overview', 'start', 'answer', 'nothing', 'down', 'scope']) {
        api.overrides.clear();
        api.answer = state === 'nothing' ? abstained('not_indexed', hindi) : conflict();
        if (state === 'down') api.overrides.set('POST /chat/ask', { status: 503 });
        await page.goto(state === 'overview' ? home : ask);
        await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
        if (['answer', 'nothing', 'down'].includes(state)) {
          await askSomething(page);
          const text = {
            answer: 'Your documents disagree',
            nothing: hindi.answer,
            down: 'Could not answer right now',
          }[state]!;
          await expect(page.getByText(text)).toBeVisible();
        }
        if (state === 'scope') {
          await page.getByRole('button', { name: /^Search in/ }).click();
          await page.getByLabel('Leave policy 2024.pdf').check();
        }
        await shot(page, `ask-${state}-${width}x${height}-${colorScheme}`);
        expect(await violationsOf(page), state).toEqual([]);
        const wide = await page.evaluate(() =>
          [...document.querySelectorAll('html, main, [role=region]')]
            .filter((e) => e.scrollWidth > e.clientWidth)
            .map((e) => e.tagName),
        );
        expect(wide, state).toEqual([]);
      }
    }
  });
}

for (const [width, height] of [
  [320, 500],
  [320, 800],
  [768, 900],
  [1024, 768],
  [1440, 900],
  [1440, 500],
] as const) {
  test(`the source panel is accessible and fits: ${width} x ${height}`, async ({ page, api }) => {
    const { ask } = ready(api);
    await page.setViewportSize({ width, height });
    for (const colorScheme of ['light', 'dark'] as const) {
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      await page.goto(ask);
      await askSomething(page);
      for (const [id, name] of ['words', 'cells', 'element', 'nothing'].entries()) {
        const opener = page.getByRole('button', { name: `Source ${id + 1}:` });
        await opener.click();
        const panel = page.getByRole(width < 1024 ? 'dialog' : 'complementary');
        await expect(panel.getByText(/(is|are|be) marked|marked part/)).toBeInViewport();
        await expect(panel.getByText('Extracted text, not the original page')).toBeInViewport();
        const mark = panel.locator('mark, [data-marked]').first();
        if (name === 'nothing') await expect(mark).toBeHidden();
        else await expect(mark).toBeInViewport();
        await shot(page, `source-${name}-${width}x${height}-${colorScheme}`);
        expect(await violationsOf(page), name).toEqual([]);
        const wide = await page.evaluate(() =>
          [...document.querySelectorAll('html, main, aside, dialog, dialog > div > div')]
            .filter((e) => e.scrollWidth > e.clientWidth)
            .map((e) => e.tagName),
        );
        expect(wide, name).toEqual([]);
        await panel.getByRole('button', { name: 'Close' }).click();
        await expect(panel).toBeHidden();
        await expect(opener).toBeFocused();
      }
      // Seen before, so its text is there at once.
      await page.getByRole('button', { name: 'Source 1:' }).click();
      await expect(page.locator('mark')).toBeInViewport();
    }
  });
}
