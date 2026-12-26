/** One part after another fails. The app has to say so, never guess, and recover without a new
 * sign-in. (The embedder is in ask.spec.ts.) */
import { expect, test } from '../e2e/fixtures';
import { file, pdf } from '../pdf';
import { register } from './register';
import { compose } from './stack';

async function without(service: string, how: 'stop' | 'pause', work: () => Promise<void>) {
  compose(how, service);
  try {
    await work();
  } finally {
    if (how === 'pause') compose('unpause', service);
    else compose('up', '-d', '--no-deps', '--wait', service);
  }
}

test('search, checks, workers, database and API fail and come back', async ({ page }) => {
  test.setTimeout(420_000);
  const { home } = await register(page, 'Outages');
  const documents = page.getByRole('link', { name: 'Documents' });
  const upload = (name: string) => page.getByLabel('PDF files').setInputFiles(file(name, pdf(1)));
  const row = (name: string) => page.getByRole('row').filter({ hasText: name });
  await documents.click();
  await upload('First.pdf');
  await expect(row('First.pdf').getByText('Ready', { exact: true })).toBeVisible({
    timeout: 90_000,
  });

  await test.step('search index', async () => {
    await page.getByRole('link', { name: 'Ask' }).click();
    await without('qdrant', 'stop', async () => {
      await page.getByLabel('Question').fill('synthetic fixture page');
      await page.keyboard.press('Enter');
      await expect(page.getByText('Could not answer right now')).toBeVisible({ timeout: 60_000 });
      await expect(page.getByText(/do not contain/)).toHaveCount(0);
      await documents.click();
      await expect(page.getByRole('link', { name: 'First.pdf' })).toBeVisible();
    });
    await page.getByRole('link', { name: 'Ask' }).click();
    await expect(async () => {
      const again = page.getByRole('button', { name: 'Try again' });
      if (await again.isVisible()) await again.click();
      await expect(page.getByText('AI answer')).toBeVisible({ timeout: 3_000 });
    }).toPass({ timeout: 40_000 }); // the index needs some seconds to start
    await documents.click();
  });

  await test.step('check of PDF files', async () => {
    await without('pdf-probe', 'stop', async () => {
      await upload('Unchecked.pdf');
      const item = page.getByRole('listitem').filter({ hasText: 'Unchecked.pdf' });
      await expect(item.getByRole('button', { name: /^Try again/ })).toBeVisible({
        timeout: 40_000,
      });
      await expect(row('Unchecked.pdf')).toHaveCount(0); // never accepted without the check
    });
    await page.getByRole('button', { name: /^Try again/ }).click();
    await expect(row('Unchecked.pdf').getByText('Ready', { exact: true })).toBeVisible({
      timeout: 90_000,
    });
  });

  await test.step('worker', async () => {
    await without('ingestion-worker', 'stop', async () => {
      await upload('Waiting.pdf');
      await expect(row('Waiting.pdf').getByText('Queued')).toBeVisible();
      await page.waitForTimeout(5_000);
      await expect(row('Waiting.pdf').getByText('Queued')).toBeVisible();
    });
    await expect(row('Waiting.pdf').getByText('Ready', { exact: true })).toBeVisible({
      timeout: 90_000,
    });
  });

  await test.step('database', async () => {
    await without('postgres', 'pause', async () => {
      await page.getByRole('link', { name: 'Settings' }).click();
      await page.getByLabel('Workspace name').fill('Renamed');
      await page.getByRole('button', { name: 'Save name' }).click();
      const form = page.locator('form').filter({ has: page.getByLabel('Workspace name') });
      await expect(form.getByText(/went wrong on our side|could not be reached/)).toBeVisible({
        timeout: 75_000, // a frozen database: the API waits, and nginx ends it after 60 s
      });
      await expect(page.getByText('Workspace renamed')).toHaveCount(0);
    });
    await page.getByRole('button', { name: 'Save name' }).click();
    await expect(page.getByText('Workspace renamed')).toBeVisible();
  });

  await test.step('API', async () => {
    await without('api', 'stop', async () => {
      await page.goto(home);
      await expect(page.getByText('You have not been signed out.')).toBeVisible({
        timeout: 40_000,
      });
      await page.getByRole('button', { name: 'Try again' }).click();
      await expect(page.getByText('You have not been signed out.')).toBeVisible({
        timeout: 40_000,
      });
    });
    await expect(async () => {
      const again = page.getByRole('button', { name: 'Try again' });
      if (await again.isVisible()) await again.click();
      await expect(page.getByRole('button', { name: 'Workspace: Renamed' })).toBeVisible({
        timeout: 3_000,
      });
    }).toPass({ timeout: 40_000 });
    await expect(page.getByText('First.pdf')).toBeVisible();
  });
});
