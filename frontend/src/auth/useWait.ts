import { useEffect, useState } from 'react';

import { ApiError } from '../api/http';

/** Seconds until a throttled action may be tried again; 0 if it may be tried now. */
export function useWait(error: unknown): number {
  const wait = error instanceof ApiError ? (error.retryAfterS ?? 0) : 0;
  const [state, setState] = useState({ error, left: wait });
  if (state.error !== error) setState({ error, left: wait });

  useEffect(() => {
    if (!wait) return;
    const until = Date.now() + wait * 1000;
    const timer = setInterval(() => {
      const left = Math.max(0, Math.ceil((until - Date.now()) / 1000));
      setState({ error, left });
      if (!left) clearInterval(timer);
    }, 1000);
    return () => clearInterval(timer);
  }, [error, wait]);
  return state.left;
}
