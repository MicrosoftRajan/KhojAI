/** Files on their way to the server. Lives outside React, so uploads go on while the user visits
 * other pages of the app. Leaving the app ends them; the browser asks first. */
import { useSyncExternalStore } from 'react';

import { errorText } from '../../api/errorText';
import { ApiError, parse } from '../../api/http';
import { session } from '../../auth/session';
import { shortName } from '../../lib/filename';
import { Document } from './api';

const MAX_BYTES = 50 * 1024 * 1024; // the API's limit, checked here only to save time
const AT_ONCE = 2;

export type Upload = {
  id: number;
  workspaceId: string;
  name: string;
  size: number;
  /** `checking`: everything is sent, and the server examines the file. */
  state: 'waiting' | 'sending' | 'checking' | 'done' | 'failed';
  sent: number;
  /** Why it failed, or why processing did not start. */
  problem?: string;
  canRetry?: boolean;
  /** The new document, or the one that has the same content. */
  documentId?: string;
};

type Job = { file: File; stop: AbortController; changed: () => void };

export const isActive = (u: Upload) => ['waiting', 'sending', 'checking'].includes(u.state);

export class Uploads {
  #items: readonly Upload[] = [];
  readonly #jobs = new Map<number, Job>();
  readonly #listeners = new Set<() => void>();
  #nextId = 0;
  #running = 0;

  readonly get = () => this.#items;
  readonly subscribe = (listener: () => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  /** `changed` is called whenever the list of documents may have changed. */
  add(workspaceId: string, files: Iterable<File>, changed: () => void) {
    const added = [...files].map((file): Upload => {
      const id = this.#nextId++;
      this.#jobs.set(id, { file, stop: new AbortController(), changed });
      return {
        id,
        workspaceId,
        name: shortName(file.name),
        size: file.size,
        state: 'waiting',
        sent: 0,
      };
    });
    this.#set([...this.#items, ...added]);
    this.#next();
  }

  retry(id: number) {
    const job = this.#jobs.get(id);
    if (!job) return;
    job.stop = new AbortController();
    this.#update(id, { state: 'waiting', sent: 0, problem: undefined, documentId: undefined });
    this.#next();
  }

  /** Stops it if it is still running. */
  remove(id: number) {
    this.#jobs.get(id)?.stop.abort();
    this.#jobs.delete(id);
    this.#set(this.#items.filter((u) => u.id !== id));
  }

  clearFinished(workspaceId: string) {
    for (const u of this.#items) {
      if (u.workspaceId === workspaceId && !isActive(u)) this.remove(u.id);
    }
  }

  #next() {
    while (this.#running < AT_ONCE) {
      const upload = this.#items.find((u) => u.state === 'waiting');
      if (!upload) return;
      this.#running++;
      this.#update(upload.id, { state: 'sending' });
      void this.#run(upload, this.#jobs.get(upload.id)!).finally(() => {
        this.#running--;
        this.#next();
      });
    }
  }

  async #run({ id, workspaceId, name, size }: Upload, { file, stop, changed }: Job) {
    const signal = stop.signal;
    try {
      const refusal = await precheck(file);
      if (refusal) return this.#update(id, { state: 'failed', problem: refusal, canRetry: false });
      const reply = await session.upload(`/documents/upload?workspace_id=${workspaceId}`, file, {
        headers: {
          'Content-Type': 'application/pdf',
          'X-PatramIQ-Filename': encodeURIComponent(name),
        },
        signal,
        onProgress: (sent) =>
          this.#update(id, sent < size ? { sent } : { sent: size, state: 'checking' }),
      });
      const document = await parse(reply, Document);
      let problem: string | undefined;
      try {
        // Not stopped by `signal`: the document exists now.
        await session.request(`/documents/${document.id}/process`, { method: 'POST' });
      } catch (error) {
        problem = `Processing did not start. ${errorText(error)}`;
      }
      this.#update(id, { state: 'done', documentId: document.id, problem });
    } catch (error) {
      if (!signal.aborted) {
        const known = error instanceof ApiError ? error : undefined;
        this.#update(id, {
          state: 'failed',
          problem: errorText(error),
          documentId: known?.documentId,
          // Another try can help unless the server has refused this very file or this user.
          canRetry: !known || [0, 408, 429].includes(known.status) || known.status >= 500,
        });
      }
    } finally {
      changed(); // also after a failure or a stop: the server may have finished
    }
  }

  #update(id: number, change: Partial<Upload>) {
    this.#set(this.#items.map((u) => (u.id === id ? { ...u, ...change } : u)));
  }

  #set(items: readonly Upload[]) {
    this.#items = items;
    if (items.some(isActive)) window.addEventListener('beforeunload', askFirst);
    else window.removeEventListener('beforeunload', askFirst);
    for (const listener of this.#listeners) listener();
  }
}

const askFirst = (event: BeforeUnloadEvent) => event.preventDefault();

/** What can be seen without the server. Its own checks decide. */
async function precheck(file: File): Promise<string | undefined> {
  if (file.size > MAX_BYTES) return 'The file is larger than 50 MB.';
  try {
    const start = await file.slice(0, 5).text();
    return start === '%PDF-' ? undefined : 'The file is not a PDF document.';
  } catch {
    return 'The file could not be read.'; // a folder, or removed meanwhile
  }
}

export const uploads = new Uploads();
export const useUploads = () => useSyncExternalStore(uploads.subscribe, uploads.get);
