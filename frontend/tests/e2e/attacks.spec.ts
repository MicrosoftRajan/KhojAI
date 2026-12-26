/** Hostile text in every field that the API returns, under the real security headers. */
import { answered, citation } from '../answers';
import { expect, test } from './fakeFixtures';

const TEXTS = [
  '<img src=x onerror="window.hacked=1">',
  '<script>window.hacked=1</script>',
  '<svg/onload=window.hacked=1>',
  '"><iframe srcdoc="<script>parent.hacked=1</script>">',
  '[click](javascript:window.hacked=1) javascript:window.hacked=1',
  '{{constructor.constructor("window.hacked=1")()}} ${window.hacked=1}',
  '\u202egnp.exe\u202c \u2066x\u2069 \u200b\u0000',
  '</title><base href="https://evil.example/"><link rel=stylesheet href=//evil.example>',
];

test('it stays text everywhere', async ({ page, api }) => {
  const all = TEXTS.join(' ');
  const user = api.addUser('me@example.com');
  const colleague = api.addUser(`${TEXTS[0]}@example.com`);
  const workspace = api.addWorkspace(all, [[user, 'owner'], [colleague, 'viewer']]); // prettier-ignore
  api.signIn(user);
  const kinds = ['heading', 'paragraph', 'list_item', 'caption', 'figure', 'other', all];
  const cited = api.element('paragraph', all);
  const elements = [
    cited,
    ...kinds.map((kind) => api.element(kind, all, null, 99)),
    api.element('table', all, { caption: all, columns: [all, '__proto__'], rows: [[all, 'x']] }),
    api.element('table', all, { columns: all, rows: { constructor: all } }), // another shape
    api.element('chart', all, { caption: all, series: [{ name: all, points: [[all, all]] }] }),
  ];
  const policy = api.addDocument(workspace, `${all}.pdf`, {
    status: 'completed',
    text: { 1: { warnings: [all, 'constructor'], elements } },
  });
  api.addDocument(workspace, TEXTS[1]!, {
    status: 'failed',
    processing: { status: 'failed', error_code: all },
  });
  const source = { document_id: policy.id, document_name: all, element_id: cited.id };
  api.answer = answered({
    answer: all,
    language: '"><script>',
    conflict: true,
    segments: [{ text: all, citations: [1, 99, -1] }],
    citations: [citation(1, { ...source, page_start: 1, page_end: 1, quote: all, section: [all], page_warnings: [all] })], // prettier-ignore
    documents_not_searched: [policy.id],
  });

  const home = `/w/${workspace.id}`;
  const check = async (where: string) => {
    const bad = await page.evaluate(() => ({
      hacked: 'hacked' in window,
      base: document.querySelectorAll('base').length,
      elements: document.querySelectorAll('#root :is(script, iframe, object, embed, style, img:not([src="/favicon.svg"]))').length, // prettier-ignore
      handlers: [...document.querySelectorAll('*')].filter((e) => [...e.attributes].some((a) => a.name.startsWith('on'))).length, // prettier-ignore
      links: [...document.querySelectorAll('a')].map((a) => a.href).filter((href) => !href.startsWith(`${location.origin}/`)), // prettier-ignore
    }));
    expect(bad, where).toEqual({ hacked: false, base: 0, elements: 0, handlers: 0, links: [] });
  };
  for (const path of ['', '/documents', `/documents/${policy.id}`, '/settings']) {
    await page.goto(home + path);
    await expect(page.getByText('<svg/onload').first()).toBeVisible();
    await page.waitForLoadState('networkidle');
    await check(path);
  }
  await page.goto(`${home}/ask`);
  await page.getByLabel('Question').fill(all);
  await page.keyboard.press('Enter');
  await expect(page.getByText('Your documents disagree')).toBeVisible();
  await check('answer');
  await page.getByRole('button', { name: /^Source 1:/ }).click();
  await expect(page.locator('mark')).toBeVisible();
  await check('source');
});

test('addresses made by others open nothing harmful', async ({ page, api }) => {
  const user = api.addUser('me@example.com');
  const workspace = api.addWorkspace('HR', [[user, 'owner']]);
  const policy = api.addDocument(workspace, 'A.pdf');
  for (const next of [
    '/.//evil.example',
    'https://evil.example',
    'javascript:alert(1)',
    '/a/..//evil.example',
  ]) {
    api.cookie = null;
    await page.goto(`/login?next=${encodeURIComponent(next)}`);
    await page.getByLabel('Email').fill('me@example.com');
    await page.getByLabel('Password').fill('correct horse battery');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('heading', { name: 'Overview' }), next).toBeVisible();
    await expect(page).toHaveURL(`/w/${workspace.id}`);
  }
  const home = `/w/${workspace.id}`;
  for (const page_ of ['0', '-1', '1e9', 'NaN', '<script>', '2.5']) {
    await page.goto(`${home}/documents/${policy.id}?page=${encodeURIComponent(page_)}`);
    await expect(page.getByText('Page 1 of 2')).toBeVisible();
  }
  await page.goto(`${home}/ask?source=1&source=<script>`);
  await expect(page.getByText('Ask about your documents')).toBeVisible();
  await page.goto(`/w/${encodeURIComponent('../../auth/logout')}/documents`);
  await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible();
  expect(api.count('POST', '/auth/logout')).toBe(0);
});
