import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

import { SECURITY_HEADERS } from './security-headers.ts';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // `localhost:3200` is the origin the API allows. Same origin through the proxy, so no CORS.
  server: { port: 3200, strictPort: true, proxy: { '/api': 'http://127.0.0.1:8000' } },
  preview: { port: 3100, strictPort: true, headers: SECURITY_HEADERS },
  build: {
    target: ['chrome123', 'firefox120', 'safari17.5'], // CSS light-dark()
    assetsInlineLimit: 0, // data: URLs would need a wider CSP
  },
  test: {
    environment: 'jsdom',
    include: ['tests/unit/**/*.test.{ts,tsx}'],
    setupFiles: ['tests/setup.ts'],
  },
});
