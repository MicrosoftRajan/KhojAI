import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query';
import { z } from 'zod';

import { ApiError, parse } from '../../api/http';
import { session, useSession } from '../../auth/session';

export const ROLES = ['viewer', 'editor', 'owner'] as const;
const Role = z.enum(ROLES);
export type Role = z.infer<typeof Role>;

const Workspace = z.object({ id: z.uuid(), name: z.string(), role: Role });
const WorkspacePage = z.object({ items: z.array(Workspace), next_cursor: z.string().nullable() });
const Member = z.object({ user_id: z.uuid(), email: z.string(), role: Role });
export type Workspace = z.infer<typeof Workspace>;
export type Member = z.infer<typeof Member>;

const PAGE = 50; // the most the API allows

/** The signed-in user. Only for pages behind the session gate. */
export function useUserId(): string {
  const state = useSession();
  return state.status === 'signed-in' ? state.userId : '';
}

const listKey = (userId: string) => [userId, 'workspaces'];
const workspaceKey = (userId: string, id: string) => [userId, id, 'workspace'];
const membersKey = (userId: string, id: string) => [userId, id, 'members'];

const at = (id: string) => `/workspaces/${encodeURIComponent(id)}`;

export function useWorkspaces() {
  const userId = useUserId();
  return useInfiniteQuery({
    queryKey: listKey(userId),
    enabled: !!userId,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const cursor = pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : '';
      return session.get(`/workspaces?limit=${PAGE}${cursor}`, WorkspacePage, signal);
    },
    getNextPageParam: (page) => page.next_cursor,
    select: (data) => data.pages.flatMap((page) => page.items),
  });
}

export function useWorkspace(id: string) {
  const userId = useUserId();
  return useQuery({
    queryKey: workspaceKey(userId, id),
    enabled: !!userId,
    queryFn: ({ signal }) => session.get(at(id), Workspace, signal),
  });
}

export function useMembers(id: string) {
  const userId = useUserId();
  return useQuery({
    queryKey: membersKey(userId, id),
    enabled: !!userId,
    queryFn: ({ signal }) => session.get(`${at(id)}/members`, z.array(Member), signal),
  });
}

/** Not found, or no access any more: the API answers both the same way. An id that is no UUID is
 * refused with 422. */
export const isGone = (error: unknown) =>
  error instanceof ApiError && (error.status === 404 || error.status === 422);

/** Removes everything known about a workspace, for example after access was lost. */
export function forgetWorkspace(client: QueryClient, userId: string, id: string) {
  client.removeQueries({ queryKey: [userId, id] });
  void client.invalidateQueries({ queryKey: listKey(userId) });
}

export function useCreateWorkspace() {
  const client = useQueryClient();
  const userId = useUserId();
  return useMutation({
    mutationFn: async (name: string) =>
      parse(await session.request('/workspaces', { method: 'POST', json: { name } }), Workspace),
    onSuccess: (created) => {
      client.setQueryData(workspaceKey(userId, created.id), created);
      return client.invalidateQueries({ queryKey: listKey(userId) });
    },
  });
}

export function useRenameWorkspace(id: string) {
  const client = useQueryClient();
  const userId = useUserId();
  return useMutation({
    mutationFn: async (name: string) =>
      parse(await session.request(at(id), { method: 'PATCH', json: { name } }), Workspace),
    onSuccess: (renamed) => {
      client.setQueryData(workspaceKey(userId, id), renamed);
      return client.invalidateQueries({ queryKey: listKey(userId) });
    },
  });
}

export type MemberChange =
  | { kind: 'add'; email: string; role: Role }
  | { kind: 'role'; userId: string; role: Role }
  | { kind: 'remove'; userId: string };

export function useChangeMembers(id: string) {
  const client = useQueryClient();
  const userId = useUserId();
  return useMutation({
    mutationFn: async (change: MemberChange) => {
      const members = `${at(id)}/members`;
      if (change.kind === 'add') {
        const json = { email: change.email, role: change.role };
        await session.request(members, { method: 'POST', json });
      } else if (change.kind === 'role') {
        const json = { role: change.role };
        await session.request(`${members}/${change.userId}`, { method: 'PATCH', json });
      } else {
        await session.request(`${members}/${change.userId}`, { method: 'DELETE' });
      }
    },
    // Also after a failure: somebody else may have changed the list.
    onSettled: () => client.invalidateQueries({ queryKey: [userId, id] }),
  });
}

export function useLeaveWorkspace(id: string) {
  const client = useQueryClient();
  const userId = useUserId();
  return useMutation({
    mutationFn: () => session.request(`${at(id)}/members/${userId}`, { method: 'DELETE' }),
    onSuccess: () => forgetWorkspace(client, userId, id),
  });
}
