import { useState } from 'react';

import { readStored, writeStored } from './storage';

export type Theme = 'system' | 'light' | 'dark';

function stored(): Theme {
  const value = readStored('patramiq.theme');
  return value === 'light' || value === 'dark' ? value : 'system';
}

/** `public/theme.js` applies the same choice before the first paint. */
export function useTheme(): [Theme, (theme: Theme) => void] {
  const [theme, setTheme] = useState(stored);
  function change(next: Theme) {
    setTheme(next);
    writeStored('patramiq.theme', next === 'system' ? null : next);
    if (next === 'system') delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = next;
  }
  return [theme, change];
}
