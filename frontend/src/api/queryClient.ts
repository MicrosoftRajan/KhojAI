import { QueryClient } from '@tanstack/react-query';

import { ApiError } from './http';

/** In memory only. Every key starts with the user id, then the workspace id where there is one. */
export function createQueryClient(retryDelay?: number): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        retryDelay, // default: grows from 1 s
        retry: (failures, error) =>
          failures < 2 && error instanceof ApiError && (error.status === 0 || error.status === 503),
      },
      mutations: { retry: false }, // the user decides
    },
  });
}
