import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query';
import { z } from 'zod';

import { ApiError } from '../../api/http';
import { session } from '../../auth/session';
import { useUserId } from '../workspaces/api';

export const Document = z.object({
  id: z.uuid(),
  workspace_id: z.uuid(),
  display_name: z.string(),
  size_bytes: z.number(),
  page_count: z.number().nullable(),
  status: z.string(),
  created_at: z.string(),
});
const DocumentPage = z.object({ items: z.array(Document), next_cursor: z.string().nullable() });
const Processing = z.object({
  status: z.string(),
  pages_total: z.number().nullable(),
  pages_done: z.number(),
  pages_unreadable: z.number(),
  pages_with_warnings: z.number(),
  error_code: z.string().nullable(),
  finished_at: z.string().nullable(),
  next_attempt_at: z.string().nullable(),
});
const Index = z.object({
  status: z.string(),
  chunk_count: z.number().nullable(),
  error_code: z.string().nullable(),
  next_attempt_at: z.string().nullable(),
});
const PageInfo = z.object({
  page_number: z.number(),
  status: z.string(),
  warnings: z.array(z.string()),
});
const PageInfos = z.object({ items: z.array(PageInfo), next_after: z.number().nullable() });
const Element = z.object({
  id: z.uuid(),
  kind: z.string(),
  heading_level: z.number().nullable(),
  text: z.string(),
  data: z.unknown(),
});
const PageText = PageInfo.extend({ elements: z.array(Element) });

export type Document = z.infer<typeof Document>;
export type Processing = z.infer<typeof Processing>;
export type Index = z.infer<typeof Index>;
export type PageInfo = z.infer<typeof PageInfo>;
export type PageText = z.infer<typeof PageText>;
export type Element = z.infer<typeof Element>;

const PAGE = 20;
const at = (id: string) => `/documents/${encodeURIComponent(id)}`;
const documentsKey = (userId: string, workspaceId: string) => [userId, workspaceId, 'documents'];

export const isBusy = (status: string | undefined) =>
  status === 'queued' || status === 'processing';

export const refreshDocuments = (client: QueryClient, userId: string, workspaceId: string) =>
  client.invalidateQueries({ queryKey: documentsKey(userId, workspaceId) });

const polled = new WeakMap<object, { seen: string; since: number }>();

/** The API sends no events. Asks every 3 s while something changes, up to every 15 s while nothing
 * does. Not at all when nothing is in progress or the tab is hidden. */
function pollWhile<T>(busy: (data: T) => boolean) {
  return (query: { state: { data: T | undefined } }): number | false => {
    const { data } = query.state;
    if (data === undefined || !busy(data)) return false;
    const seen = JSON.stringify(data);
    let state = polled.get(query);
    if (state?.seen !== seen) {
      state = { seen, since: Date.now() };
      polled.set(query, state);
    }
    return Math.min(15_000, Math.max(3_000, (Date.now() - state.since) / 10));
  };
}

export function useDocuments(workspaceId: string) {
  const userId = useUserId();
  return useInfiniteQuery({
    queryKey: [...documentsKey(userId, workspaceId), 'list'],
    enabled: !!userId,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const query = new URLSearchParams({ workspace_id: workspaceId, limit: String(PAGE) });
      if (pageParam) query.set('cursor', pageParam);
      return session.get(`/documents?${query}`, DocumentPage, signal);
    },
    getNextPageParam: (page) => page.next_cursor,
    // A document that is added meanwhile moves the others, so one may come twice.
    select: (data) => [
      ...new Map(data.pages.flatMap((p) => p.items).map((d) => [d.id, d])).values(),
    ],
    refetchInterval: pollWhile((data: { pages: z.infer<typeof DocumentPage>[] }) =>
      data.pages.some((page) => page.items.some((d) => isBusy(d.status))),
    ),
  });
}

export function useDocument(workspaceId: string, id: string) {
  const userId = useUserId();
  return useQuery({
    queryKey: [...documentsKey(userId, workspaceId), id],
    enabled: !!userId,
    queryFn: async ({ signal }) => {
      const document = await session.get(at(id), Document, signal);
      // The user may be a member there too, but with another role than the page would show.
      if (document.workspace_id !== workspaceId) throw new ApiError(404, 'not_found', 'Not found.');
      return document;
    },
    refetchInterval: pollWhile((d: Document) => isBusy(d.status)),
  });
}

export function useProcessing(document: Document, enabled: boolean) {
  const userId = useUserId();
  return useQuery({
    // With the status: a change of the document makes the older answer worthless.
    queryKey: [
      ...documentsKey(userId, document.workspace_id),
      document.id,
      'processing',
      document.status,
    ],
    gcTime: 0,
    enabled: enabled && !!userId,
    queryFn: ({ signal }) => session.get(`${at(document.id)}/processing`, Processing, signal),
    refetchInterval: pollWhile((p: Processing) => isBusy(p.status)),
  });
}

/** Only for extracted documents. A new extraction removes the old index, so nothing is kept. */
export function useIndex(document: Document) {
  const userId = useUserId();
  return useQuery({
    queryKey: [
      ...documentsKey(userId, document.workspace_id),
      document.id,
      'index',
      document.status,
    ],
    gcTime: 0,
    enabled: !!userId && document.status === 'completed',
    queryFn: ({ signal }) => session.get(`${at(document.id)}/index`, Index, signal),
    refetchInterval: pollWhile((i: Index) => isBusy(i.status)),
  });
}

/** One page of the last finished extraction. `version` changes with every extraction. */
export function usePageText(document: Document, version: string, page: number) {
  const userId = useUserId();
  return useQuery({
    queryKey: [...documentsKey(userId, document.workspace_id), document.id, 'page', version, page],
    enabled: !!userId,
    staleTime: Infinity,
    queryFn: ({ signal }) => session.get(`${at(document.id)}/pages/${page}`, PageText, signal),
  });
}

/** Every page with a problem. Loads the whole list, so ask only if there are any. */
export function useProblemPages(document: Document, version: string, enabled: boolean) {
  const userId = useUserId();
  return useQuery({
    queryKey: [...documentsKey(userId, document.workspace_id), document.id, 'problems', version],
    enabled: enabled && !!userId,
    staleTime: Infinity,
    queryFn: async ({ signal }) => {
      const found: PageInfo[] = [];
      let after: number | null = 0;
      while (after !== null) {
        const path: string = `${at(document.id)}/pages?limit=50&after=${after}`;
        const part: z.infer<typeof PageInfos> = await session.get(path, PageInfos, signal);
        found.push(...part.items.filter((p) => p.status !== 'completed' || p.warnings.length > 0));
        after = part.next_after;
      }
      return found;
    },
  });
}

export type DocumentAction = 'process' | 'index' | 'cancel' | 'delete';

export function useDocumentAction(document: Document) {
  const client = useQueryClient();
  const userId = useUserId();
  const { id, workspace_id, status } = document;
  return useMutation({
    mutationFn: async (action: DocumentAction) => {
      if (action === 'process') {
        // The API wants to hear that an existing extraction is to be replaced.
        const force = status === 'completed' ? '?force=true' : '';
        await session.request(`${at(id)}/process${force}`, { method: 'POST' });
      } else if (action === 'index') {
        await session.request(`${at(id)}/index`, { method: 'POST' });
      } else if (action === 'cancel') {
        await session.request(`${at(id)}/processing/cancel`, { method: 'POST' });
      } else {
        await session.request(at(id), { method: 'DELETE' });
      }
    },
    onSuccess: (_, action) => {
      const key = documentsKey(userId, workspace_id);
      // After a deletion, asking for the document itself would only give "not found".
      return client.invalidateQueries({ queryKey: action === 'delete' ? [...key, 'list'] : key });
    },
    onError: (error) => {
      // The role, or the document, has changed meanwhile.
      const refused = error instanceof ApiError && [403, 404, 409].includes(error.status);
      if (refused) void client.invalidateQueries({ queryKey: [userId, workspace_id] });
    },
  });
}
