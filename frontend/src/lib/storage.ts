/** Interface preferences, and the time of a refresh that is on its way (auth/session.ts). Never tokens, questions, answers or anything from a document. */
type Key = 'patramiq.theme' | 'patramiq.sidebar' | 'patramiq.refresh-sent';

export function readStored(key: Key): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null; // storage is blocked
  }
}

export function writeStored(key: Key, value: string | null): void {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // The value then lasts until the page is reloaded.
  }
}
