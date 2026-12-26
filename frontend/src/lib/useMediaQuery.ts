import { useSyncExternalStore } from 'react';

export const TABLET = '(min-width: 768px)';
export const DESKTOP = '(min-width: 1024px)';
export const TOUCH = '(pointer: coarse)';

export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (notify) => {
      const list = window.matchMedia(query);
      list.addEventListener('change', notify);
      return () => list.removeEventListener('change', notify);
    },
    () => window.matchMedia(query).matches,
  );
}
