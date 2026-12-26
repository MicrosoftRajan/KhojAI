import { execFileSync } from 'node:child_process';

import { expect, test } from '../e2e/fixtures';
import { file, pdf } from '../pdf';
import { register } from './register';

const compose = (...args: string[]) =>
  execFileSync('docker', ['compose', ...args], { encoding: 'utf8' }).trim();
const lastOutcome = () =>
  compose(
    ...['exec', '-T', '-u', 'postgres', 'postgres', 'psql', '-d', 'patramiq', '-Atc'],
    'SELECT outcome FROM ask_requests ORDER BY created_at DESC LIMIT 1',
  );

test('from an empty workspace to a cited page; cancel and outage', async ({ page }) => {
  test.setTimeout(180_000);
  const { home } = await register(page, 'Questions');
  const ask = async (text: string) => {
    await page.getByLabel('Question', { exact: true }).fill(text);
    await page.keyboard.press('Enter');
  };

  await page.goto(`${home}/ask`);
  await ask('synthetic page?');
  await expect(page.getByText('There are no searchable documents yet.')).toBeVisible();

  await page.goto(`${home}/documents`);
  const policy = file('अवकाश नियम.pdf', pdf(2));
  await page.getByLabel('PDF files').setInputFiles(policy);
  await expect(page.getByText('Ready', { exact: true })).toBeVisible({ timeout: 90_000 });

  // The fake model repeats one sentence. The quote, its place and the checks are real.
  await page.getByRole('link', { name: 'Overview' }).click();
  await page.getByLabel('Ask about your documents').fill('synthetic fixture page');
  await page.keyboard.press('Enter');
  await expect(page.getByText('AI answer')).toBeVisible();
  const quote = await page.getByRole('blockquote').first().innerText();
  expect(lastOutcome()).toBe('answered');
  await page.getByRole('button', { name: /^Source 1:/ }).click();
  const panel = page.getByRole('complementary', { name: policy.name });
  // Found by the backend's cleaned quote in the text as it was extracted.
  await expect(panel.getByText('The quote is marked in the text.')).toBeVisible();
  await expect(panel.locator('mark').first()).toHaveText(quote);
  await panel.getByRole('link', { name: 'Open the document' }).click();
  await expect(page.getByRole('main').getByText(quote).first()).toBeVisible();

  await page.goto(`${home}/ask`);
  await page.getByRole('button', { name: /^Search in/ }).click();
  await page.getByLabel(policy.name).check();
  await page.getByRole('button', { name: 'Use selected (1)' }).click();
  await ask('synthetic fixture page');
  await expect(page.getByText(`Searched only: ${policy.name}`)).toBeVisible();
  await expect(page.getByText('AI answer')).toBeVisible();

  compose('pause', 'embedder'); // questions now hang, and then fail
  try {
    await ask('synthetic fixture page');
    await page.waitForTimeout(1500);
    await page.getByRole('button', { name: 'Cancel' }).click();
    // Through nginx as well, the work ends at once instead of after the timeout of 10 s.
    await expect.poll(lastOutcome, { timeout: 5_000 }).toBe('cancelled');
    await page.keyboard.press('Enter');
    await expect(page.getByText('Could not answer right now')).toBeVisible({ timeout: 40_000 });
  } finally {
    compose('unpause', 'embedder');
  }
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect(page.getByText('AI answer')).toBeVisible();

  await page.getByRole('button', { name: /^Source 1:/ }).click();
  await expect(panel.locator('mark').first()).toBeVisible();
  await panel.getByRole('button', { name: 'Close' }).click();
  // Extracted again: the source is a part of a text that does not exist any more.
  const token = page.waitForRequest((r) => r.url().includes('/api/v1/documents/'));
  await page.getByRole('button', { name: /^Source 1:/ }).click();
  const { url, authorization } = await token.then((r) => ({
    url: r.url().match(/.*\/documents\/[^/]+/)![0],
    authorization: r.headers().authorization!,
  }));
  const send = (method: string, path = '') =>
    page.request.fetch(url + path, { method, headers: { authorization } });
  expect((await send('POST', '/process?force=true')).status()).toBe(202);
  await expect(async () => {
    expect((await (await send('GET')).json()).status).toBe('completed');
  }).toPass({ timeout: 60_000 });
  await panel.getByRole('button', { name: 'Close' }).click();
  await page.getByRole('button', { name: /^Source 1:/ }).click();
  await expect(panel.getByText(/was processed again after the answer/)).toBeVisible();
  await expect(panel.locator('mark')).toBeHidden();
  await panel.getByRole('button', { name: 'Close' }).click();

  expect((await send('DELETE')).status()).toBe(204);
  await page.getByRole('button', { name: /^Source 1:/ }).click();
  await expect(panel.getByText('This document is not available any more')).toBeVisible();
});
