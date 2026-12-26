/** The page to return to after signing in: only a path of this app, never another site. */
export function safeNext(value: string | null): string {
  if (!value?.startsWith('/')) return '/';
  try {
    const url = new URL(value, window.location.origin);
    const path = url.pathname + url.search;
    // `/.//evil.example` is on this site, but its cleaned path `//evil.example` names another one.
    return url.origin === window.location.origin && !path.startsWith('//') ? path : '/';
  } catch {
    return '/';
  }
}
