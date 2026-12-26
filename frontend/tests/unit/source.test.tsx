import { act, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, test } from 'vitest';

import { session } from '../../src/auth/session';
import { questions } from '../../src/features/ask/questions';
import { answered, citation } from '../answers';
import type { FakeDocument } from '../fakeApi';
import { open } from './open';
import { setupFakeApi } from './server';

const fake = setupFakeApi();
afterEach(() => {
  questions.reset();
  session.reset();
});

const QUOTE = 'Casual leave limit is 12 days';
type Texts = FakeDocument['text'];

/** Asks, with one source per change. The cited paragraph is on page 4 of 6. */
async function ask(changes: object[] = [{}], text?: Texts) {
  const { api } = fake;
  const me = api.addUser('me@example.com');
  const workspace = api.addWorkspace('HR', [[me, 'viewer']]);
  api.signIn(me);
  const cited = api.element('paragraph', `Rule: ${QUOTE} per year.`);
  const document = api.addDocument(workspace, 'Leave policy 2024.pdf', {
    pages: 6,
    text: text ?? { 4: { elements: [api.element('heading', '3. Casual leave'), cited] } },
  });
  const citations = changes.map((change, i) =>
    citation(i + 1, { document_id: document.id, element_id: cited.id, ...change }),
  );
  const segments = citations.map(({ id }) => ({ text: `Claim ${id}.`, citations: [id] }));
  api.answer = answered({ citations, segments });
  const app = await open(`/w/${workspace.id}/ask`);
  await app.user.type(await screen.findByLabelText('Question'), 'limit?{Enter}');
  await screen.findByText('AI answer');
  return { ...app, document, cited, workspace };
}
const number = (id = 1) => screen.getByRole('button', { name: new RegExp(`^Source ${id}:`) });
const panel = () => screen.getByRole('complementary');
const marks = () => [...panel().querySelectorAll('mark')].map((m) => m.textContent);

test('a citation opens its page, marks exactly the quote, and gives the focus back', async () => {
  const { user, router } = await ask();
  await user.click(number());
  expect(panel()).toHaveFocus();
  expect(panel()).toHaveAccessibleName('Leave policy 2024.pdf');
  expect(await screen.findByText('Page 4 of 6')).toBeVisible();
  expect(await screen.findByText('The quote is marked in the text.')).toBeVisible();
  expect(marks()).toEqual([QUOTE]);
  expect(within(panel()).getByText('Extracted text, not the original page')).toBeVisible();
  expect(router.state.location.search).toBe('?source=1'); // no text of the answer
  expect(within(panel()).getByRole('link', { name: 'Open the document' })).toHaveAttribute(
    'href',
    expect.stringMatching(/\/documents\/.+\?page=4$/),
  );

  await user.click(within(panel()).getByRole('button', { name: 'Close' }));
  await waitFor(() => expect(screen.queryByRole('complementary')).toBeNull());
  expect(number()).toHaveFocus();
  expect(router.state.location.search).toBe('');
});

test('"back" closes the panel at once, also after several sources', async () => {
  const { user, router } = await ask([{}, { page_start: 2, page_end: 2, element_id: null }]);
  await user.click(number(1));
  await user.click(number(2));
  expect(await screen.findByText('Page 2 of 6')).toBeVisible();
  expect(panel()).toHaveFocus();
  await act(() => router.navigate(-1));
  expect(screen.queryByRole('complementary')).toBeNull();
  expect(number(2)).toHaveFocus();
  expect(screen.getByText('AI answer')).toBeVisible();
});

test('other pages say where the source is; the text size stays for the next source', async () => {
  const { user } = await ask([{}, {}]);
  await user.click(number(1));
  await screen.findByText('The quote is marked in the text.');
  const inPanel = within(panel());
  await user.click(inPanel.getByRole('button', { name: 'Next page' }));
  expect(await screen.findByText('The source is on page 4.')).toBeVisible();
  expect(marks()).toEqual([]);
  await user.click(inPanel.getByRole('button', { name: 'Go to page 4' }));
  await waitFor(() => expect(marks()).toEqual([QUOTE]));

  await user.click(inPanel.getByRole('button', { name: 'Larger text' }));
  await user.click(inPanel.getByRole('button', { name: 'Larger text' }));
  expect(inPanel.getByRole('button', { name: 'Larger text' })).toHaveAttribute(
    'aria-disabled',
    'true',
  );
  await user.click(number(2));
  expect(within(panel()).getByRole('button', { name: 'Larger text' })).toHaveAttribute(
    'aria-disabled',
    'true',
  );
});

test('the whole element is marked if the words are not found in it', async () => {
  const { user } = await ask([{ quote: 'Other words than in the text' }]);
  await user.click(number());
  expect(await screen.findByText(/^The marked part contains the quote/)).toBeVisible();
  expect(panel().querySelector('[data-marked]')).toHaveTextContent(`Rule: ${QUOTE} per year.`);
  expect(within(panel()).getByText('Other words than in the text')).toBeVisible();
});

test.each([
  ['no single element', { element_id: null, page_end: 5 }, /on pages 4 to 5\. Its exact place/],
  ['an old element', { element_id: citation(9).element_id }, /was processed again/],
  ['a page that is gone', { page_start: 9, page_end: 9 }, /was processed again/],
])('nothing is marked for %s, although the words are there', async (_, change, note) => {
  const { user } = await ask([change]);
  await user.click(number());
  expect(await screen.findByText(note)).toBeVisible();
  expect(marks()).toEqual([]);
  expect(panel().querySelector('[data-marked]')).toBeNull();
});

test('a row far down in a large table is shown and marked', async () => {
  const rows = Array.from({ length: 5000 }, (_, i) => [`G${i}`, String(i)]);
  const table = fake.api.element('table', '', { columns: ['Grade', 'Days'], rows });
  const quote = 'Grade: G4321; Days: 4321';
  const { user } = await ask([{ element_id: table.id, quote }], { 4: { elements: [table] } });
  await user.click(number());
  expect(await screen.findByText('The quoted cells are marked in the table.')).toBeVisible();
  expect(marks()).toEqual(['G4321', '4321']);
  expect(within(panel()).getAllByRole('row')).toHaveLength(101);
  await user.click(within(panel()).getByRole('button', { name: /^Show earlier, 4,?271 rows/ }));
  expect(within(panel()).getAllByRole('row')).toHaveLength(201);
  expect(within(panel()).getByRole('button', { name: /^Show more, 629 rows/ })).toBeVisible();
});

test('a deleted document, and an outage with another try', async () => {
  const { user, document } = await ask();
  const path = `GET /documents/${document.id}/pages/4`;
  fake.api.overrides.set(path, { status: 500 });
  await user.click(number());
  const alert = await screen.findByRole('alert');
  fake.api.overrides.clear();
  await user.click(within(alert).getByRole('button', { name: 'Try again' }));
  await waitFor(() => expect(marks()).toEqual([QUOTE]));
  await user.click(within(panel()).getByRole('button', { name: 'Close' }));

  fake.api.documents = [];
  await user.click(number());
  expect(await screen.findByText('This document is not available any more')).toBeVisible();
  expect(screen.queryByText(/per year/)).toBeNull(); // not from the cache
  expect(within(panel()).getByText(QUOTE)).toBeVisible();
});

test('a new question closes the panel and keeps the focus in the field', async () => {
  const { user, router } = await ask();
  await user.click(number());
  await user.type(screen.getByLabelText('Question'), 'and sick leave?{Enter}');
  expect(await screen.findByRole('heading', { name: 'and sick leave?' })).toBeVisible();
  await screen.findByText('AI answer');
  expect(screen.queryByRole('complementary')).toBeNull();
  expect(router.state.location.search).toBe('');
  expect(screen.getByLabelText('Question')).toHaveFocus();
});
