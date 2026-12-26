// Runs before the first paint. The key and values are those of src/lib/theme.ts.
try {
  const theme = localStorage.getItem('patramiq.theme');
  if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme;
} catch {
  // Storage is blocked: follow the system.
}
