import { beforeEach, expect, test, vi } from 'vitest';
import { z } from 'zod';

import { safeNext } from '../../src/auth/next';
import { Session } from '../../src/auth/session';
import { setupFakeApi } from './server';

const fake = setupFakeApi();
const leave = vi.fn();
const Any = z.unknown();

beforeEach(() => leave.mockReset());

async function signedIn() {
  const user = fake.api.addUser('a@example.com');
  fake.api.signIn(user);
  const session = new Session(leave);
  await session.start();
  expect(session.getState()).toEqual({ status: 'signed-in', userId: user.id });
  return { session, user };
}

test('starting without a session, and without a connection, are different', async () => {
  const session = new Session(leave);
  await session.start();
  expect(session.getState().status).toBe('signed-out');
  fake.api.overrides.set('POST /auth/refresh', 'offline');
  await session.start();
  expect(session.getState().status).toBe('unreachable');
  // The request may still be on its way, so the next one has to wait.
  expect(localStorage.getItem('patramiq.refresh-sent')).not.toBeNull();
  expect(leave).not.toHaveBeenCalled();
});

test('many calls with an expired token cause one refresh, and each is repeated once', async () => {
  const { session } = await signedIn();
  fake.api.delayMs = 20;
  fake.api.expireTokens();
  await Promise.all([1, 2, 3, 4, 5].map(() => session.get('/workspaces', Any)));
  expect(fake.api.count('POST', '/auth/refresh')).toBe(2); // start + one
  expect(fake.api.count('GET', '/workspaces')).toBe(10);
  expect(fake.api.cookie?.live).toBe(true);
});

test('two tabs never refresh at the same time', async () => {
  const user = fake.api.addUser('a@example.com');
  fake.api.signIn(user);
  fake.api.delayMs = 20;
  const tabs = [new Session(leave), new Session(leave)];
  await Promise.all(tabs.map((tab) => tab.start()));
  expect(tabs.map((tab) => tab.getState().status)).toEqual(['signed-in', 'signed-in']);
});

test('a page waits for the refresh of a page that was closed, and cleans up', async () => {
  const user = fake.api.addUser('a@example.com');
  fake.api.signIn(user);
  localStorage.setItem('patramiq.refresh-sent', String(Date.now() - 1_800));
  const started = Date.now();
  await new Session(leave).start();
  expect(Date.now() - started).toBeGreaterThanOrEqual(190);
  expect(localStorage).toHaveLength(0);

  // Old or broken values cost no time.
  for (const value of ['1', 'x']) {
    localStorage.setItem('patramiq.refresh-sent', value);
    const again = Date.now();
    await new Session(leave).start();
    expect(Date.now() - again).toBeLessThan(1_000);
  }
});

test('the token is renewed before it expires, but an outage does not matter yet', async () => {
  fake.api.expiresIn = 0.001;
  const { session } = await signedIn();
  await new Promise((done) => setTimeout(done, 5));
  await session.get('/workspaces', Any);
  expect(fake.api.count('POST', '/auth/refresh')).toBe(2);
  fake.api.overrides.set('POST /auth/refresh', { status: 503 });
  await session.get('/workspaces', Any);
  expect(leave).not.toHaveBeenCalled();
});

test('a refused refresh leads to sign-in and back to this page', async () => {
  const { session } = await signedIn();
  window.history.replaceState(null, '', '/w/1/ask?source=1');
  fake.api.expireTokens();
  fake.api.cookie = null;
  await expect(session.get('/workspaces', Any)).rejects.toMatchObject({ status: 401 });
  expect(leave).toHaveBeenCalledExactlyOnceWith('/login?ended=1&next=%2Fw%2F1%2Fask%3Fsource%3D1');
  expect(session.getState().status).toBe('starting'); // shows nothing in the meantime
});

test('a 401 with a fresh token ends the session instead of looping', async () => {
  const { session } = await signedIn();
  fake.api.overrides.set('GET /workspaces', { status: 401 });
  await expect(session.get('/workspaces', Any)).rejects.toMatchObject({ status: 401 });
  expect(fake.api.count('GET', '/workspaces')).toBe(2);
  expect(leave).toHaveBeenCalledOnce();
});

test('another user in the same browser never gets into this page', async () => {
  const { session } = await signedIn();
  fake.api.signIn(fake.api.addUser('b@example.com'));
  fake.api.expireTokens();
  await expect(session.get('/workspaces', Any)).rejects.toMatchObject({ code: 'user_changed' });
  expect(leave).toHaveBeenCalledExactlyOnceWith('/');
  expect(fake.api.count('GET', '/workspaces')).toBe(1); // not repeated as the other user
});

test('signing out reaches the other tabs', async () => {
  const { session } = await signedIn();
  const otherLeave = vi.fn();
  const other = new Session(otherLeave);
  await other.start();
  await session.logout();
  expect(fake.api.cookie).toBeNull();
  expect(leave).toHaveBeenCalledExactlyOnceWith('/login');
  await vi.waitFor(() => expect(otherLeave).toHaveBeenCalledExactlyOnceWith('/login'));
});

test('a failed sign-out is reported, because the cookie still works', async () => {
  const { session } = await signedIn();
  fake.api.overrides.set('POST /auth/logout', 'offline');
  await expect(session.logout()).rejects.toMatchObject({ status: 0 });
  expect(session.getState().status).toBe('signed-in');
  expect(leave).not.toHaveBeenCalled();
});

test('replies of another shape and error pages of a proxy are errors', async () => {
  const { session } = await signedIn();
  await expect(session.get('/workspaces', z.object({ other: z.string() }))).rejects.toMatchObject({
    code: 'unexpected_reply',
  });
  fake.api.overrides.set('GET /workspaces', { status: 502, json: '<html>nginx</html>' });
  await expect(session.get('/workspaces', Any)).rejects.toMatchObject({
    status: 502,
    code: 'unknown',
  });
});

test('nothing about the session is stored', async () => {
  const { session } = await signedIn();
  await session.get('/workspaces', Any);
  expect([localStorage.length, sessionStorage.length, document.cookie]).toEqual([0, 0, '']);
});

test.each([
  ['/w/1?source=1', '/w/1?source=1'],
  [null, '/'],
  ['https://evil.example', '/'],
  ['//evil.example', '/'],
  ['/\\evil.example', '/'],
  ['/\t/evil.example', '/'],
  ['/.//evil.example', '/'],
  ['/a/..//evil.example', '/'],
  ['javascript:alert(1)', '/'],
])('after sign-in, %j leads to %s', (value, expected) => {
  expect(safeNext(value)).toBe(expected);
});
