/** Rate limits count per client, also behind the proxy, and a client cannot choose its address.
 * Runs last, because it uses up the refreshes of this minute. */
import { execFileSync } from 'node:child_process';

import { expect, test } from '@playwright/test';

/** One refresh without a cookie, sent from inside a container. Returns the status. */
function refreshFrom(service: string, url: string, headers: Record<string, string> = {}): number {
  const code = `
import json, sys, urllib.request, urllib.error
url, headers = sys.argv[1], json.loads(sys.argv[2])
try: print(urllib.request.urlopen(urllib.request.Request(url, b"", headers), timeout=5).status)
except urllib.error.HTTPError as e: print(e.code)`;
  const all = { Origin: 'http://localhost:13200', 'X-PatramIQ-CSRF': '1', Host: 'localhost' };
  const args = ['compose', 'exec', '-T', service, 'python', '-c', code, url];
  return Number(
    execFileSync('docker', [...args, JSON.stringify({ ...all, ...headers })], { encoding: 'utf8' }),
  );
}

test('a spoofed address does not help, and does not hurt others', async ({ request }) => {
  const url = '/api/v1/auth/refresh';
  const attempt = async (n: number) =>
    (
      await request.post(url, {
        headers: {
          Origin: 'http://localhost:13200',
          'X-PatramIQ-CSRF': '1',
          'X-Forwarded-For': `203.0.113.${n}`,
          'X-Real-IP': `203.0.113.${n}`,
          Forwarded: `for=203.0.113.${n}`,
        },
      })
    ).status();
  const seen: number[] = [];
  for (let n = 1; n <= 70 && seen.at(-1) !== 429; n++) seen.push(await attempt(n));
  expect(seen.at(-1)).toBe(429); // 60 a minute, although every request named another address

  // Another client of the same proxy is not affected ...
  expect(refreshFrom('api', `http://web:8080${url}`)).toBe(401);
  // ... and the API ignores the header from anybody but the web container.
  const direct = [];
  for (let n = 1; n <= 62; n++) {
    direct.push(
      refreshFrom('api', `http://127.0.0.1:8000${url}`, { 'X-Forwarded-For': `198.51.100.${n}` }),
    );
    if (direct.at(-1) === 429) break;
  }
  expect(direct.at(-1)).toBe(429);
});
