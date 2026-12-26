import { expect, test } from '../e2e/fixtures';
import { file, pdf } from '../pdf';
import { register } from './register';

test('from upload to ready without a reload, then read, repeat and delete', async ({ page }) => {
  test.setTimeout(150_000);
  const { home } = await register(page, 'Policies');
  const policy = file('यात्रा भत्ता नियम.pdf', pdf(3));
  await page.getByLabel('PDF files').setInputFiles(policy);
  const row = page.getByRole('row').filter({ hasText: policy.name });
  await expect(row.getByText('Ready', { exact: true })).toBeVisible({ timeout: 90_000 });

  await row.getByRole('link', { name: policy.name }).click();
  await expect(page.getByText('Synthetic page 1')).toBeVisible();
  await page.getByRole('button', { name: 'Next page' }).click();
  await expect(page.getByRole('columnheader', { name: 'Grade' })).toBeVisible();
  await expect(page.getByText('Synthetic page 2')).toBeVisible();
  await page.goBack();
  await expect(page.getByText('Synthetic page 1')).toBeVisible();

  // The same bytes again lead to the document that exists.
  await page.goto(`${home}/documents`);
  await page.getByLabel('PDF files').setInputFiles({ ...policy, name: 'copy.pdf' });
  await page.getByRole('link', { name: 'Open the existing document' }).click();
  await expect(page.getByRole('heading', { name: policy.name })).toBeVisible();

  await page.getByRole('button', { name: 'Process again' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Process again' }).click();
  await expect(page.getByText(/^(Queued|Extracting|Indexing)/).first()).toBeVisible();
  await expect(page.getByText('Ready', { exact: true })).toBeVisible({ timeout: 90_000 });

  await page.getByRole('button', { name: 'Delete', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Delete' }).click();
  await expect(page.getByText('No documents yet')).toBeVisible();
});

test('what the server refuses is explained, and long Hindi names survive', async ({ page }) => {
  const { home } = await register(page, 'Refusals');
  await page.goto(`${home}/documents`);
  const longName = `${'नियमावली '.repeat(40)}.pdf`;
  await page
    .getByLabel('PDF files')
    .setInputFiles([
      file('broken.pdf', Buffer.from('%PDF-1.7\nnothing that a parser accepts')),
      file(longName),
    ]);
  const uploads = page.getByRole('region', { name: 'Uploads' });
  const broken = uploads.getByRole('listitem').filter({ hasText: 'broken.pdf' });
  await expect(broken.getByText(/PDF/).last()).toBeVisible();
  await expect(uploads.getByText('Uploaded, processing started')).toBeVisible();
  const link = page.getByRole('table').getByRole('link');
  await expect(link).toHaveCount(1);
  await expect(link).toHaveText(/^नियमावली .*\.{3}\.pdf$/);
});

test('almost 50 MB pass through the proxy', async ({ page }) => {
  test.setTimeout(90_000);
  const { home } = await register(page, 'Large');
  await page.goto(`${home}/documents`);
  // Bytes after the end are ignored by readers but count for every limit. Too large for
  // `setInputFiles`, so the page makes the file itself.
  const small = pdf().toString('latin1');
  await page.getByLabel('PDF files').evaluate((input: HTMLInputElement, start) => {
    const parts = [start, new Uint8Array(49 * 1024 * 1024).fill(10)];
    const transfer = new DataTransfer();
    transfer.items.add(new File(parts, 'large.pdf', { type: 'application/pdf' }));
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }, small);
  const uploads = page.getByRole('region', { name: 'Uploads' });
  await expect(uploads.getByText(/processing started|Not|PDF document/)).toBeVisible({
    timeout: 60_000,
  });
  await expect(uploads.getByText('Uploaded, processing started')).toBeVisible();
});
