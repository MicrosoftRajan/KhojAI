import { randomUUID } from 'node:crypto';

import { expect, type Page } from '@playwright/test';

export const PASSWORD = 'a long enough passphrase 7';

export async function register(page: Page, workspace: string) {
  const email = `e2e-${randomUUID()}@example.com`;
  await page.goto('/register');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByLabel(/Workspace name/).fill(workspace);
  await page.getByRole('button', { name: 'Create account' }).click();
  await expect(page.getByRole('button', { name: `Workspace: ${workspace}` })).toBeVisible();
  return { email, home: new URL(page.url()).pathname };
}
