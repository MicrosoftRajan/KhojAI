import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';

import { session } from '../../src/auth/session';
import { lengthOf, questions } from '../../src/features/ask/questions';
import type { FakeReply } from '../fakeApi';
import { abstained, answered, citation, conflict } from '../answers';
import { open } from './open';
import { setupFakeApi } from './server';

const fake = setupFakeApi();
afterEach(() => {
  questions.reset();
  session.reset();
  vi.useRealTimers();
});

function workspace() {
  const { api } = fake;
  const me = api.addUser('me@example.com');
  const created = api.addWorkspace('HR', [[me, 'viewer']]); // every member may ask
  api.signIn(me);
  api.answer = answered();
  return { created, ask: `/w/${created.id}/ask` };
}
const field = () => screen.findByLabelText('Question');
const asks = () => fake.api.calls.filter((c) => c.path === '/chat/ask');
const error = (status: number, code: string, headers = {}): FakeReply => ({
  status,
  headers,
  json: { error: { code, message: 'message of the server', request_id: 'req-1' } },
});

test('an answer with its source; nothing claims that it is verified', async () => {
  const { ask, created } = workspace();
  const { user, router } = await open(ask);
  await user.type(await field(), '  What is the limit?{Enter}');
  expect(await screen.findByText('AI answer')).toBeVisible();
  expect(asks()[0]!.json).toEqual({
    workspace_id: created.id,
    question: 'What is the limit?',
    language: 'auto',
  });
  expect(screen.getByRole('heading', { name: 'What is the limit?' })).toBeVisible();
  expect(screen.getByText('Quote found in source')).toBeVisible();
  expect(document.body.textContent).not.toMatch(/verified/i);
  expect(screen.getByRole('button', { name: 'Leave policy 2024.pdf, page 4' })).toBeVisible();
  // Private: neither in the address nor in storage.
  expect(router.state.location.search + router.state.location.hash).toBe('');
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain('limit');

  // It is still there after a visit to another page.
  await act(() => router.navigate(ask.replace('/ask', '/settings')));
  await act(() => router.navigate(ask));
  expect(await screen.findByText('AI answer')).toBeVisible();
  expect(asks()).toHaveLength(1);
});

test('conflict, removed parts, page range, warnings and skipped documents', async () => {
  const { ask, created } = workspace();
  const skipped = fake.api.addDocument(created, 'New.pdf', { status: 'processing' });
  const unknown = '00000000-0000-4000-9000-000000009999';
  fake.api.answer = { ...conflict(), documents_not_searched: [skipped.id, unknown] };
  const { user } = await open(ask);
  await user.type(await field(), 'limit?{Enter}');
  expect(await screen.findByText('Your documents disagree')).toBeVisible();
  expect(screen.getByText('Parts of the answer were removed')).toBeVisible();
  expect(screen.getByRole('button', { name: /^यात्रा.*pages 2 to 3$/ })).toBeVisible();
  expect(screen.getByText('The text of this page may be wrong')).toBeVisible();
  expect(screen.getByText('2 documents were not searched')).toBeVisible();
  expect(await screen.findByText('New.pdf and 1 more')).toBeVisible();
});

test.each([
  ['not_indexed', /once its status is “Ready”/],
  ['no_results', /Try other words/],
  ['low_relevance', /Try other words/],
  ['insufficient_evidence', /none answers the question/],
  ['unverified', /did not pass the checks/],
  ['unsupported_language', /./],
  ['a_reason_of_a_newer_backend', /./],
])('no answer because of %s is a normal result', async (reason, hint) => {
  const { ask } = workspace();
  fake.api.answer = abstained(reason, { answer: 'पर्याप्त जानकारी नहीं है।', language: 'hi' });
  const { user } = await open(ask);
  await user.type(await field(), 'limit?{Enter}');
  expect(await screen.findByText('पर्याप्त जानकारी नहीं है।')).toHaveAttribute('lang', 'hi');
  expect(screen.getByRole('article')).toHaveTextContent(hint);
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByText('AI answer')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
});

test.each([
  [error(503, 'answer_unavailable'), 'Could not answer right now', true],
  [error(503, 'search_unavailable'), 'Could not answer right now', true],
  [{ status: 504 } as FakeReply, 'Could not answer right now', true], // from the proxy
  ['offline' as const, 'PatramIQ could not be reached. Check your connection.', true],
  [error(422, 'question_too_long'), 'The question is too long', false],
  [error(422, 'question_empty'), 'The question has no words', false],
  [{ status: 200, json: { answer: 'x' } }, 'Could not answer right now', true],
])('a failure is an alert, and is never repeated by itself: %#', async (reply, title, canRetry) => {
  const { ask } = workspace();
  fake.api.overrides.set('POST /chat/ask', reply);
  const { user } = await open(ask);
  await user.type(await field(), 'limit?{Enter}');
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent(title);
  expect(alert).not.toHaveTextContent('message of the server');
  expect(asks()).toHaveLength(1);
  const again = within(alert).queryByRole('button', { name: 'Try again' });
  expect(!!again).toBe(canRetry);
  if (!again) return;
  fake.api.overrides.clear();
  await user.click(again);
  expect(await screen.findByText('AI answer')).toBeVisible();
  expect(asks()).toHaveLength(2);
});

test('a limit names both causes and blocks the button until it may work', async () => {
  const { ask } = workspace();
  fake.api.overrides.set('POST /chat/ask', error(429, 'rate_limited', { 'Retry-After': '1800' }));
  const { user } = await open(ask);
  await user.type(await field(), 'limit?{Enter}');
  expect(await screen.findByRole('alert')).toHaveTextContent(/You have asked.*or this workspace/);
  expect(screen.getByRole('button', { name: 'Wait 30 min' })).toHaveAttribute(
    'aria-disabled',
    'true',
  );
});

test('a reply that never comes ends after 85 s', async () => {
  const { ask } = workspace();
  // The browser's own timer cannot be faked, so this checks the limit and then lets it expire.
  const expired = new AbortController();
  const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(expired.signal);
  fake.api.handle = ((handle) => async (request) => {
    if (request.path === '/chat/ask') await new Promise(() => {});
    return handle.call(fake.api, request);
  })(fake.api.handle);
  const { user } = await open(ask);
  await user.type(await field(), 'limit?{Enter}');
  await screen.findByRole('button', { name: 'Cancel' });
  expect(timeout).toHaveBeenLastCalledWith(85_000);
  act(() => expired.abort(new DOMException('', 'TimeoutError')));
  expect(await screen.findByRole('alert')).toHaveTextContent('This took too long');
  timeout.mockRestore();
});

test('cancel gives the question back, and a late reply changes nothing', async () => {
  const { ask } = workspace();
  let release = () => {};
  const held = new Promise<void>((done) => (release = done));
  fake.api.handle = ((handle) => async (request) => {
    if (request.path === '/chat/ask') await held;
    return handle.call(fake.api, request);
  })(fake.api.handle);
  const { user } = await open(ask);
  await user.type(await field(), 'limit?{Enter}');
  expect(await screen.findByRole('button', { name: 'Ask' })).toHaveAttribute(
    'aria-disabled',
    'true',
  );
  await user.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(await field()).toHaveValue('limit?');
  expect(await field()).toHaveFocus();
  release();
  await new Promise((done) => setTimeout(done, 20));
  expect(screen.queryByText('AI answer')).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('Enter while composing Hindi and Shift+Enter do not send', async () => {
  const { ask } = workspace();
  const { user } = await open(ask);
  await user.type(await field(), 'छुट्टी');
  fireEvent.keyDown(await field(), { key: 'Enter', isComposing: true });
  await user.type(await field(), '{Shift>}{Enter}{/Shift}');
  expect(asks()).toHaveLength(0);
  expect(await field()).toHaveValue('छुट्टी\n');
});

test('the length is counted as the API does, and never cut', async () => {
  expect(lengthOf(' 👍👍 ')).toBe(2);
  const { ask } = workspace();
  const { user } = await open(ask);
  fireEvent.change(await field(), { target: { value: '👍'.repeat(1000) } });
  expect(screen.getByText('1000 of 1000 characters')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Ask' })).not.toHaveAttribute('aria-disabled');
  await user.type(await field(), 'x{Enter}');
  expect(await field()).toBeInvalid();
  expect(screen.getByRole('button', { name: 'Ask' })).toHaveAttribute('aria-disabled', 'true');
  expect(asks()).toHaveLength(0);
});

test('chosen documents and language are sent; a deleted one is explained', async () => {
  const { ask, created } = workspace();
  for (let i = 0; i < 20; i++) fake.api.addDocument(created, `Doc ${i}.pdf`);
  fake.api.addDocument(created, 'Busy.pdf', { status: 'processing' });
  const { user } = await open(ask);
  await user.selectOptions(await screen.findByLabelText('Answer in'), 'hi');
  await user.click(screen.getByRole('button', { name: 'Search in All documents' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(await dialog.findByLabelText('Busy.pdf (not ready)')).toBeDisabled();
  await user.click(dialog.getByRole('button', { name: 'Load more' }));
  await dialog.findByLabelText('Doc 0.pdf');
  const boxes = dialog.getAllByRole('checkbox').filter((b) => !b.hasAttribute('disabled'));
  for (const box of boxes) await user.click(box);
  expect(dialog.getByText('20 is the most you can choose.')).toBeVisible();
  for (const box of boxes.slice(2)) await user.click(box);
  await user.click(dialog.getByRole('button', { name: 'Use selected (2)' }));

  fake.api.overrides.set('POST /chat/ask', error(404, 'not_found'));
  await user.type(await field(), 'limit?{Enter}');
  expect(await screen.findByRole('alert')).toHaveTextContent('A chosen document does not exist');
  expect(asks()[0]!.json).toMatchObject({
    language: 'hi',
    document_ids: [expect.any(String), expect.any(String)],
  });
  expect(screen.getByText('Searched only: Doc 19.pdf, Doc 18.pdf')).toBeVisible();
});

test('a card only fills in the field, and keeps what is typed', async () => {
  const { ask, created } = workspace();
  fake.api.addDocument(created, 'Leave.pdf');
  const { user } = await open(ask);
  await user.type(await field(), 'the policy start?');
  await user.click(await screen.findByRole('button', { name: /^Find a date/ }));
  expect(await field()).toHaveValue('When does the policy start?');
  expect(await field()).toHaveFocus();
  await user.click(screen.getByRole('button', { name: /^Look up a number/ }));
  expect(await field()).toHaveValue('How many the policy start?');
  expect(asks()).toHaveLength(0);
  await user.click(screen.getByRole('button', { name: /^Choose documents/ }));
  expect(screen.getByRole('dialog', { name: 'Where to search' })).toBeVisible();
});

test('text from documents is never markup or a link', async () => {
  const { ask } = workspace();
  const bad = '<img src=x onerror=alert(1)> [x](javascript:alert(1)) https://evil.example \u202e';
  fake.api.answer = answered({
    segments: [{ text: bad, citations: [1, 7] }], // 7 does not exist
    citations: [citation(1, { document_name: bad, quote: bad, section: [bad] })],
  });
  const { user } = await open(ask);
  await user.type(await field(), 'limit?{Enter}');
  await screen.findByText('AI answer');
  const article = screen.getByRole('article');
  expect(article.querySelector('img')).toBeNull();
  expect(within(article).queryByRole('link')).toBeNull();
});

test('a question from the overview is asked on the Ask page', async () => {
  const { ask, created } = workspace();
  fake.api.addDocument(created, 'Leave.pdf');
  const { user, router } = await open(ask.replace('/ask', ''));
  await user.type(await screen.findByLabelText('Ask about your documents'), 'limit?{Enter}');
  expect(await screen.findByText('AI answer')).toBeVisible();
  expect(router.state.location.pathname).toBe(ask);
  await waitFor(() => expect(asks()).toHaveLength(1));
});
