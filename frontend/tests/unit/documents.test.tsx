import { act, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';

import { session } from '../../src/auth/session';
import { uploads } from '../../src/features/documents/uploads';
import type { FakeReply } from '../fakeApi';
import { open } from './open';
import { setupFakeApi } from './server';

const fake = setupFakeApi();
afterEach(() => {
  for (const { id } of uploads.get()) uploads.remove(id);
  session.reset();
  vi.useRealTimers();
});

const error = (status: number, code: string, message: string, more = {}): FakeReply => ({
  status,
  json: { error: { code, message, request_id: 'req-1', ...more } },
});
const pdf = (name: string, content = '%PDF-1.7 x') =>
  new File([content], name, { type: 'application/pdf' });

function workspace(role: 'viewer' | 'editor' | 'owner' = 'editor') {
  const { api } = fake;
  const user = api.addUser('me@example.com');
  const created = api.addWorkspace('HR', [[user, role]]);
  api.signIn(user);
  return { created, documents: `/w/${created.id}/documents` };
}
const uploadList = () => screen.findByRole('region', { name: 'Uploads' });
const choose = () => screen.findByLabelText('PDF files');

test('an upload is processed by itself and can be opened', async () => {
  const { documents } = workspace();
  const { user } = await open(documents);
  await user.upload(await choose(), [pdf('यात्रा नियम.pdf'), pdf('Leave.pdf')]);
  await waitFor(async () =>
    expect(within(await uploadList()).getAllByText(/processing started/)).toHaveLength(2),
  );
  expect(fake.api.documents.map((d) => [d.name, d.status]).sort()).toEqual([
    ['Leave.pdf', 'queued'],
    ['यात्रा नियम.pdf', 'queued'],
  ]);
  expect(await screen.findByRole('link', { name: 'यात्रा नियम.pdf' })).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Clear finished' }));
  expect(screen.queryByRole('region', { name: 'Uploads' })).toBeNull();
});

test('the document stays, with a button, if processing cannot start', async () => {
  const { documents } = workspace();
  // The id of the next document is not known yet, so every start is refused.
  const handle = fake.api.handle.bind(fake.api);
  fake.api.handle = async (request) =>
    request.path.endsWith('/process')
      ? { ...error(429, 'rate_limited', 'x'), headers: { 'Retry-After': '1800' } }
      : handle(request);
  const { user } = await open(documents);
  await user.upload(await choose(), pdf('Leave.pdf'));
  expect(await screen.findByText(/Processing did not start.*Try again in 30 min/)).toBeVisible();
  expect(
    (await screen.findAllByRole('button', { name: 'Start processing: Leave.pdf' })).length,
  ).toBeGreaterThan(0);
});

test('files that cannot work are refused before they are sent', async () => {
  const { documents } = workspace();
  const { user } = await open(documents);
  const big = pdf('big.pdf');
  Object.defineProperty(big, 'size', { value: 50 * 1024 * 1024 + 1 });
  await user.upload(await choose(), [big, pdf('page.pdf', '<html>')]);
  expect(await screen.findByText('The file is larger than 50 MB.')).toBeVisible();
  expect(await screen.findByText('The file is not a PDF document.')).toBeVisible();
  expect(screen.queryByRole('button', { name: /^Try again/ })).toBeNull();
  expect(fake.api.count('POST', '/documents/upload')).toBe(0);
});

test.each([
  [error(422, 'pdf_encrypted', 'The PDF is password-protected.'), /password-protected/, false],
  [error(503, 'validation_unavailable', 'x'), /on our side/, true],
  [error(429, 'rate_limited', 'x'), /Too many attempts/, true],
  ['offline' as const, /could not be reached/, true],
])('a failed upload says why: %#', async (reply, text, canRetry) => {
  const { documents } = workspace();
  fake.api.overrides.set('POST /documents/upload', reply);
  const { user } = await open(documents);
  await user.upload(await choose(), pdf('Leave.pdf'));
  expect(await screen.findByText(text)).toBeVisible();
  const again = screen.queryByRole('button', { name: 'Try again: Leave.pdf' });
  expect(!!again).toBe(canRetry);
  // Never repeated by itself.
  expect(fake.api.count('POST', '/documents/upload')).toBe(1);
  if (!again) return;
  fake.api.overrides.clear();
  await user.click(again);
  expect(await screen.findByText(/processing started/)).toBeVisible();
});

test('a duplicate leads to the existing document', async () => {
  const { documents, created } = workspace();
  const existing = fake.api.addDocument(created, 'Old name.pdf');
  fake.api.overrides.set(
    'POST /documents/upload',
    error(409, 'duplicate_document', 'Identical content exists.', { document_id: existing.id }),
  );
  const { user } = await open(documents);
  await user.upload(await choose(), pdf('New name.pdf'));
  await user.click(await screen.findByRole('link', { name: 'Open the existing document' }));
  expect(await screen.findByRole('heading', { name: 'Old name.pdf' })).toBeVisible();
});

test('two uploads run at a time, and one can be stopped', async () => {
  const { documents } = workspace();
  const release: (() => void)[] = [];
  const handle = fake.api.handle.bind(fake.api);
  fake.api.handle = async (request) => {
    if (request.path === '/documents/upload') await new Promise<void>((r) => release.push(r));
    return handle(request);
  };
  const { user } = await open(documents);
  await user.upload(await choose(), [pdf('1.pdf'), pdf('2.pdf'), pdf('3.pdf')]);
  await waitFor(() => expect(release).toHaveLength(2));
  await user.click(screen.getByRole('button', { name: 'Cancel upload of 1.pdf' }));
  await waitFor(() => expect(release).toHaveLength(3));
  expect(uploads.get().map((u) => u.name)).toEqual(['2.pdf', '3.pdf']);
  release.forEach((go) => go());
  await waitFor(() => expect(screen.getAllByText(/processing started/)).toHaveLength(2));
});

test('viewers see documents but no way to change them', async () => {
  const { documents, created } = workspace('viewer');
  const failed = fake.api.addDocument(created, 'Broken.pdf', {
    status: 'failed',
    processing: { status: 'failed', error_code: 'render_failed' },
  });
  const { router } = await open(documents);
  expect(await screen.findByRole('link', { name: 'Broken.pdf' })).toBeVisible();
  expect(screen.queryByRole('button', { name: /Upload|Delete|Process/ })).toBeNull();
  expect(screen.queryByLabelText('PDF files')).toBeNull();
  await act(() => router.navigate(`${documents}/${failed.id}`));
  expect(await screen.findByText(/Reason: render_failed/)).toBeVisible();
  expect(screen.queryByRole('button', { name: /Delete|Process/ })).toBeNull();
});

test('the list follows a document until it is ready, then stops asking', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const { documents, created } = workspace();
  const doc = fake.api.addDocument(created, 'Leave.pdf', {
    status: 'queued',
    processing: { status: 'queued' },
  });
  await open(documents);
  const list = () => fake.api.count('GET', '/documents');
  const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
  const shows = async (text: string) =>
    waitFor(() => expect(screen.getAllByText(text).length).toBeGreaterThan(0));

  await shows('Queued');
  fake.api.advance(doc);
  await pass(3_100);
  await shows('Extracting, 1 of 2 pages');
  fake.api.advance(doc);
  await pass(3_100);
  await shows('Indexing');
  fake.api.advance(doc);
  await pass(3_100);
  await shows('Ready');

  const [lists, indexes] = [list(), fake.api.count('GET', `/documents/${doc.id}/index`)];
  await pass(120_000);
  expect(list()).toBe(lists);
  expect(fake.api.count('GET', `/documents/${doc.id}/index`)).toBe(indexes);
});

test('asking slows down while nothing changes', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const { documents, created } = workspace();
  fake.api.addDocument(created, 'Leave.pdf', {
    status: 'queued',
    processing: { status: 'queued' },
  });
  await open(documents);
  await screen.findAllByText('Queued');
  await act(() => vi.advanceTimersByTimeAsync(600_000));
  const calls = fake.api.count('GET', '/documents');
  expect(calls).toBeGreaterThan(30);
  expect(calls).toBeLessThan(70); // 200 at a constant 3 s
});

test('a finished document that nobody indexes is not shown as ready or busy', async () => {
  const { documents, created } = workspace();
  const doc = fake.api.addDocument(created, 'Leave.pdf', { index: { status: 'not_started' } });
  fake.api.overrides.set(
    `POST /documents/${doc.id}/index`,
    error(503, 'indexing_unavailable', 'Search indexing is not set up.'),
  );
  const { user } = await open(`${documents}/${doc.id}`);
  expect(await screen.findByText('Not searchable')).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Index now: Leave.pdf' }));
  expect(await screen.findByText('Search is not set up on this server yet.')).toBeVisible();
});

test('details: read pages with warnings, process again, cancel, delete', async () => {
  const { api } = fake;
  const { documents, created } = workspace();
  const doc = api.addDocument(created, 'Leave.pdf', {
    pages: 60,
    processing: { status: 'completed', pages_done: 60, pages_with_warnings: 1, finished_at: 'a' },
    text: {
      58: {
        warnings: ['substituted_fonts'],
        elements: [
          api.element('heading', 'Casual leave', null, 2),
          api.element('table', '', {
            caption: 'Entitlement',
            columns: ['Grade', 'Days'],
            rows: Array.from({ length: 150 }, (_, i) => [`G${i}`, '12']),
            header_rows: 1,
          }),
          api.element('paragraph', '<img src=x onerror=alert(1)>'),
          api.element('table', 'Data of an unknown shape', { cells: 1 }),
        ],
      },
    },
  });
  const { user, router } = await open(`${documents}/${doc.id}`);
  expect(await screen.findByText('Text of page 1')).toBeVisible();
  await user.click(await screen.findByRole('button', { name: 'Page 58' }));
  expect(await screen.findByRole('heading', { name: 'Casual leave', level: 4 })).toBeVisible();
  expect(router.state.location.search).toBe('?page=58');
  expect(screen.getByText(/letters may be wrong/)).toBeVisible();
  expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeVisible();
  expect(screen.getByText('Data of an unknown shape')).toBeVisible();
  expect(screen.getAllByRole('row')).toHaveLength(101);
  await user.click(screen.getByRole('button', { name: 'Show more, 50 rows left' }));
  expect(screen.getAllByRole('row')).toHaveLength(151);

  await user.click(screen.getByRole('button', { name: 'Process again' }));
  await user.click(
    within(screen.getByRole('dialog')).getByRole('button', { name: 'Process again' }),
  );
  expect(await screen.findByText('Queued')).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Cancel processing' }));
  expect(await screen.findByText('Uploaded')).toBeVisible();

  await user.click(screen.getByRole('button', { name: 'Delete' }));
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }));
  expect(await screen.findByText('No documents yet')).toBeVisible();
  expect(router.state.location.pathname).toBe(documents);
  expect(api.documents).toEqual([]);
});

test('an older text is marked as such after a failed new attempt', async () => {
  const { documents, created } = workspace();
  const doc = fake.api.addDocument(created, 'Leave.pdf', { processing: { status: 'cancelled' } });
  await open(`${documents}/${doc.id}`);
  expect(await screen.findByText('The latest processing was cancelled')).toBeVisible();
  expect(await screen.findByText('Text of page 1')).toBeVisible();
});

test('unknown documents and those of another workspace are not found', async () => {
  const { documents } = workspace();
  const other = fake.api.addWorkspace('Other', [[fake.api.users[0]!, 'owner']]);
  const doc = fake.api.addDocument(other, 'Elsewhere.pdf');
  const { router } = await open(`${documents}/${doc.id}`);
  expect(await screen.findByRole('heading', { name: 'Document not found' })).toBeVisible();
  await act(() => router.navigate(`${documents}/nonsense`));
  expect(await screen.findByRole('heading', { name: 'Document not found' })).toBeVisible();
});

test('filter and load more', async () => {
  const { documents, created } = workspace();
  for (let i = 0; i < 25; i++) fake.api.addDocument(created, `Policy ${i}.pdf`);
  const { user } = await open(documents);
  await user.type(await screen.findByLabelText('Filter loaded documents'), 'policy 0');
  expect(await screen.findByText('Nothing found')).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Load more' }));
  expect(await screen.findByRole('link', { name: 'Policy 0.pdf' })).toBeVisible();
  expect(screen.getByText('1 of 25 documents')).toBeVisible();
});

test('the overview shows the newest five and what is still in progress', async () => {
  const { documents, created } = workspace();
  fake.api.addDocument(created, 'Old but running.pdf', {
    status: 'processing',
    processing: { status: 'processing' },
  });
  for (let i = 0; i < 6; i++) fake.api.addDocument(created, `Doc ${i}.pdf`);
  await open(documents.replace('/documents', ''));
  const newest = await screen.findByRole('table', { name: 'Newest documents' });
  expect(within(newest).getAllByRole('link')).toHaveLength(5);
  const running = screen.getByRole('table', { name: 'Also in progress' });
  expect(within(running).getByRole('link', { name: 'Old but running.pdf' })).toBeVisible();
  expect(screen.getByRole('link', { name: 'See all: 7 documents' })).toBeVisible();
});

test('the focus is not lost when the row that has it disappears', async () => {
  const { documents, created } = workspace();
  fake.api.addDocument(created, 'Leave.pdf', {});
  fake.api.addDocument(created, 'Travel.pdf', {});
  const { client } = await open(documents);
  const remove = async (name: string) => {
    fake.api.documents.splice(
      fake.api.documents.findIndex((d) => d.name === name),
      1,
    );
    await act(() => client.invalidateQueries());
    await waitFor(() => expect(screen.queryByRole('link', { name })).toBeNull());
  };
  const button = await screen.findByRole('button', { name: 'Delete Leave.pdf' });
  act(() => button.focus());
  await remove('Travel.pdf');
  expect(button).toHaveFocus(); // another row is no reason to move it
  await remove('Leave.pdf');
  expect(screen.getByRole('main')).toHaveFocus();
});
