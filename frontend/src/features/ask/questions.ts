/** The latest question of each workspace. In memory only, never in the address or in storage: it is
 * gone after a reload or sign-out. Outside React, so it survives visits to other pages.
 *
 * Every question can cost money, so nothing here is ever repeated without a click. */
import { useSyncExternalStore } from 'react';
import { z } from 'zod';

import { parse } from '../../api/http';
import { session } from '../../auth/session';

export const MAX_LENGTH = 1000;
const TIMEOUT_MS = 85_000; // the API gives up after 75 s, nginx after 90 s

export const LANGUAGES = ['auto', 'en', 'hi', 'hinglish'] as const;
export type Language = (typeof LANGUAGES)[number];

const Citation = z.object({
  id: z.number(),
  document_id: z.uuid(),
  document_name: z.string(),
  page_start: z.number(),
  page_end: z.number(),
  element_id: z.uuid().nullable(), // null: not exactly one element
  section: z.array(z.string()),
  quote: z.string(),
  page_warnings: z.array(z.string()),
});
const Answer = z.object({
  answer: z.string(),
  segments: z.array(z.object({ text: z.string(), citations: z.array(z.number()) })),
  language: z.string(),
  abstained: z.boolean(),
  reason: z.string().nullable(),
  conflict: z.boolean(),
  incomplete: z.boolean(),
  citations: z.array(Citation),
  documents_not_searched: z.array(z.uuid()),
});
export type Answer = z.infer<typeof Answer>;
export type Citation = z.infer<typeof Citation>;

export const pagesOf = ({ page_start, page_end }: Citation) =>
  page_start === page_end ? `page ${page_start}` : `pages ${page_start} to ${page_end}`;

/** `documents`: the chosen ones, or null for all of the workspace. */
export type Question = {
  text: string;
  language: Language;
  documents: { id: string; name: string }[] | null;
};

export type Asked = { question: Question; startedAt: number } & (
  { state: 'asking' } | { state: 'answered'; answer: Answer } | { state: 'failed'; error: unknown }
);

/** The API counts characters, JavaScript counts an emoji as two. */
export const lengthOf = (text: string) => [...text.trim()].length;

/** Language of an answer for screen readers and fonts. */
export const langTag = (language: string) => (language === 'hinglish' ? 'hi-Latn' : language);

export class Questions {
  readonly #asked = new Map<string, Asked>();
  readonly #stops = new Map<string, AbortController>();
  readonly #listeners = new Set<() => void>();

  readonly get = (workspaceId: string) => this.#asked.get(workspaceId);
  readonly subscribe = (listener: () => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  /** Replaces the question before it, and stops that one if it is still running. */
  async ask(workspaceId: string, question: Question): Promise<void> {
    this.#stops.get(workspaceId)?.abort();
    const stop = new AbortController();
    this.#stops.set(workspaceId, stop);
    const asked = { question, startedAt: Date.now() };
    this.#set(workspaceId, { ...asked, state: 'asking' });
    let result: Asked;
    try {
      const reply = await session.request('/chat/ask', {
        method: 'POST',
        json: {
          workspace_id: workspaceId,
          question: question.text.trim(),
          language: question.language,
          ...(question.documents && { document_ids: question.documents.map((d) => d.id) }),
        },
        signal: AbortSignal.any([stop.signal, AbortSignal.timeout(TIMEOUT_MS)]),
      });
      result = { ...asked, state: 'answered', answer: await parse(reply, Answer) };
    } catch (error) {
      result = { ...asked, state: 'failed', error };
    }
    if (!stop.signal.aborted) this.#set(workspaceId, result);
  }

  /** Closes the connection, which also stops the paid work on the server. */
  cancel(workspaceId: string) {
    this.#stops.get(workspaceId)?.abort();
    this.#set(workspaceId, undefined);
  }

  /** Tests only. */
  reset() {
    for (const id of [...this.#asked.keys()]) this.cancel(id);
  }

  #set(workspaceId: string, asked: Asked | undefined) {
    if (asked) this.#asked.set(workspaceId, asked);
    else this.#asked.delete(workspaceId);
    for (const listener of this.#listeners) listener();
  }
}

export const questions = new Questions();
export const useAsked = (workspaceId: string) =>
  useSyncExternalStore(questions.subscribe, () => questions.get(workspaceId));
