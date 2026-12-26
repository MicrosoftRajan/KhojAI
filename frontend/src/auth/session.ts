/** Who is signed in. Rules: docs/auth-contract.md, section 2.
 *
 * - The access token exists only in this object: never in storage, a URL, a log or another tab.
 * - The server ends the session if a refresh token is used twice. So there is one refresh at a time
 *   in this tab (one promise) and across tabs (a Web Lock).
 * - A page that is reloaded in the middle of a refresh loses the lock, but its request goes on. It
 *   leaves a time in storage, and the next page waits until the new cookie should have arrived.
 * - Leaving always loads a new page, which removes everything the last user could see from memory.
 */
import { useSyncExternalStore } from 'react';
import { z } from 'zod';

import {
  ApiError,
  parse,
  send,
  sendFile,
  type SendFileOptions,
  type SendOptions,
} from '../api/http';
import { readStored, writeStored } from '../lib/storage';

const Token = z.object({ access_token: z.string().min(1), expires_in: z.number().positive() });
const Claims = z.object({ sub: z.uuid() });

const CSRF = { 'X-PatramIQ-CSRF': '1' };
const LOCK = 'patramiq.session';
const PENDING = 'patramiq.refresh-sent'; // when, in ms; no other data
const PENDING_WAIT_MS = 2_000;
const SIGNED_OUT = 'signed-out'; // the only message between tabs: it carries no data
const REFRESH_TIMEOUT_MS = 20_000;

export type SessionState =
  | { status: 'starting' }
  | { status: 'signed-out' }
  | { status: 'unreachable' } // unknown whether signed in
  | { status: 'signed-in'; userId: string };

type Access = { token: string; userId: string; renewAt: number };

export class Session {
  #state: SessionState = { status: 'starting' };
  #access: Access | null = null;
  #refreshing: Promise<void> | null = null;
  readonly #listeners = new Set<() => void>();
  readonly #channel = new BroadcastChannel(LOCK);
  readonly #leave: (url: string) => void;

  constructor(leave: (url: string) => void) {
    this.#leave = leave;
    this.#channel.onmessage = (event) => {
      if (event.data === SIGNED_OUT && this.#access) this.#end('/login');
    };
  }

  // Arrow functions: React calls them without `this`.
  readonly getState = (): SessionState => this.#state;
  readonly subscribe = (listener: () => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  /** After a page load the token is gone; the cookie may still be there. */
  async start(): Promise<void> {
    this.#set({ status: 'starting' });
    try {
      await this.#refresh();
    } catch (error) {
      const signedOut = error instanceof ApiError && error.status === 401;
      this.#set({ status: signedOut ? 'signed-out' : 'unreachable' });
    }
  }

  async login(email: string, password: string): Promise<void> {
    await exclusively(async () => {
      const json = { email, password };
      await this.#accept(await send('/auth/login', { method: 'POST', json }));
    });
  }

  /** Rejects if the server was not reached: the cookie would still work, so the user is not
   * signed out and must be told. */
  async logout(): Promise<void> {
    await exclusively(() => send('/auth/logout', { method: 'POST', headers: CSRF }));
    this.#channel.postMessage(SIGNED_OUT);
    this.#end('/login');
  }

  /** A call as the signed-in user. After a 401 it is repeated once with a new token: the API checks
   * the token before it does anything, so this is safe for every method. */
  request(path: string, options: SendOptions = {}): Promise<Response> {
    return this.#authorized((auth) =>
      send(path, { ...options, headers: { ...options.headers, ...auth } }),
    );
  }

  /** The same for a file. */
  upload(path: string, file: Blob, options: SendFileOptions): Promise<Response> {
    return this.#authorized((auth) =>
      sendFile(path, file, { ...options, headers: { ...options.headers, ...auth } }),
    );
  }

  async #authorized(call: (auth: { Authorization: string }) => Promise<Response>) {
    const as = (token: string) => call({ Authorization: `Bearer ${token}` });
    const token = await this.#token();
    try {
      return await as(token);
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) throw error;
    }
    // Another call may have renewed the token in the meantime.
    if (this.#access?.token === token) await this.#refresh();
    try {
      return await as(this.#current().token);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) this.#expired();
      throw error;
    }
  }

  async get<T>(path: string, schema: z.ZodType<T>, signal?: AbortSignal): Promise<T> {
    return parse(await this.request(path, { signal }), schema);
  }

  /** Tests only. */
  reset(): void {
    this.#access = null;
    this.#refreshing = null;
    this.#set({ status: 'starting' });
  }

  #current(): Access {
    if (!this.#access) throw new ApiError(401, 'unauthenticated', 'You are signed out.');
    return this.#access;
  }

  async #token(): Promise<string> {
    if (Date.now() >= this.#current().renewAt) {
      try {
        await this.#refresh();
      } catch (error) {
        // The old token still works for a while, so only a refusal matters.
        if (error instanceof ApiError && error.status === 401) throw error;
      }
    }
    return this.#current().token;
  }

  #refresh(): Promise<void> {
    this.#refreshing ??= exclusively(() => this.#rotate()).finally(() => {
      this.#refreshing = null;
    });
    return this.#refreshing;
  }

  async #rotate(): Promise<void> {
    let response: Response;
    writeStored(PENDING, String(Date.now()));
    try {
      response = await send('/auth/refresh', {
        method: 'POST',
        headers: CSRF,
        // Finishes even if the page is closed, so that the browser gets the new cookie.
        keepalive: true,
        signal: AbortSignal.timeout(REFRESH_TIMEOUT_MS),
      });
    } catch (error) {
      // Without a reply the request may still be on its way: leaving a page also ends up here.
      if (error instanceof ApiError && error.status > 0) writeStored(PENDING, null);
      if (error instanceof ApiError && error.status === 401) this.#expired();
      throw error;
    }
    writeStored(PENDING, null);
    await this.#accept(response);
  }

  async #accept(response: Response): Promise<void> {
    const { access_token, expires_in } = await parse(response, Token);
    const userId = subject(access_token);
    if (this.#access && this.#access.userId !== userId) {
      // Somebody else signed in from another tab. Nothing on this page is theirs.
      this.#end('/');
      throw new ApiError(401, 'user_changed', 'Another user has signed in.');
    }
    this.#access = {
      token: access_token,
      userId,
      renewAt: Date.now() + expires_in * 1000 * 0.8,
    };
    if (this.#state.status !== 'signed-in') this.#set({ status: 'signed-in', userId });
  }

  #expired(): void {
    if (!this.#access) return;
    const here = window.location.pathname + window.location.search;
    this.#end(`/login?ended=1&next=${encodeURIComponent(here)}`);
  }

  #end(url: string): void {
    this.#access = null;
    this.#set({ status: 'starting' }); // shows nothing until the new page has loaded
    this.#leave(url);
  }

  #set(state: SessionState): void {
    this.#state = state;
    for (const listener of this.#listeners) listener();
  }
}

async function exclusively<T>(work: () => Promise<T>): Promise<T> {
  return navigator.locks.request(LOCK, async () => {
    // We hold the lock, so whoever left this behind is gone.
    const sent = Number(readStored(PENDING));
    if (sent) {
      const left = sent + PENDING_WAIT_MS - Date.now();
      // The upper bound matters if the clock was set back.
      await new Promise((done) => setTimeout(done, Math.min(left, PENDING_WAIT_MS)));
      writeStored(PENDING, null);
    }
    return work();
  });
}

/** For display and cache keys only. The signature is not checked, and need not be: the backend
 * decides what this user may do. */
function subject(token: string): string {
  try {
    const payload = token.split('.')[1]!.replace(/-/g, '+').replace(/_/g, '/');
    return Claims.parse(JSON.parse(atob(payload))).sub;
  } catch {
    throw new ApiError(200, 'unexpected_reply', 'PatramIQ sent an unexpected reply.');
  }
}

export const session = new Session((url) => window.location.replace(url));

export const useSession = () => useSyncExternalStore(session.subscribe, session.getState);
