/** Several people, and rights that change while somebody is signed in. */
import type { Page } from '@playwright/test';

import { expect, test } from '../e2e/fixtures';
import { PASSWORD } from './register';
import { Account } from './stack';

async function signIn(page: Page, account: Account, path: string) {
  await page.goto(path);
  await page.getByLabel('Email').fill(account.email);
  await page.getByLabel('Password').fill(PASSWORD);
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: 'Account' })).toBeVisible();
}

test('rights that are taken away work at once, also in an open page', async ({ page }) => {
  test.setTimeout(150_000);
  const owner = await Account.create('Shared');
  const colleague = await Account.create('Own');
  await owner.addMember(colleague, 'editor');
  await owner.addDocument('Plans.pdf');
  const home = `/w/${owner.workspaceId}`;
  await signIn(page, colleague, `${home}/documents`);
  await page.getByRole('button', { name: 'Delete Plans.pdf' }).click();

  expect((await owner.setRole(colleague, 'viewer')).status()).toBe(200);
  await page.getByRole('dialog').getByRole('button', { name: 'Delete' }).click();
  await expect(page.getByText('You do not have permission to perform this action.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Delete Plans.pdf' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Upload PDF' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Plans.pdf' })).toBeVisible();

  await page.getByRole('link', { name: 'Ask' }).click();
  await page.getByLabel('Question').fill('synthetic fixture page');
  await page.keyboard.press('Enter');
  await expect(page.getByText('AI answer')).toBeVisible();
  expect((await owner.removeMember(colleague)).status()).toBe(204);
  await page.getByRole('button', { name: /^Source 1:/ }).click();
  // Neither the source nor the answer stays.
  await expect(page.getByText('not available any more')).toBeVisible();
  await page.getByLabel('Question').fill('synthetic fixture page');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible();
  await expect(page.getByText(/synthetic|Plans\.pdf/i)).toHaveCount(0);
});

test('the next person at the same browser sees nothing of the one before', async ({ page }) => {
  test.setTimeout(150_000);
  const first = await Account.create('Shared');
  const second = await Account.create('Own');
  await first.addMember(second, 'viewer'); // so both may open the same pages
  await first.addDocument('Plans.pdf');
  const ask = `/w/${first.workspaceId}/ask`;
  await signIn(page, first, ask);
  await page.getByLabel('Question').fill('synthetic fixture page of the first person');
  await page.keyboard.press('Enter');
  await expect(page.getByText('AI answer')).toBeVisible();
  await page.getByRole('link', { name: 'Documents' }).click();
  await page.getByRole('button', { name: 'Account' }).click();
  await page.getByRole('menuitem', { name: 'Sign out' }).click();
  await expect(page).toHaveURL('/login');
  await page.goBack();
  await expect(page.getByLabel('Password')).toBeVisible();
  await expect(page.getByText('first person')).toHaveCount(0);

  await signIn(page, second, `/login?next=${ask}`);
  await expect(page.getByText('Ask about your documents')).toBeVisible();
  await expect(page.getByText('first person')).toHaveCount(0);
  await page.getByRole('button', { name: 'Account' }).click();
  await expect(page.getByText(second.email)).toBeVisible();
  await expect(page.getByText(first.email)).toHaveCount(0);
});
