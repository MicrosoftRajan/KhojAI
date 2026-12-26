import { readFileSync } from 'node:fs';

import { expect, test } from 'vitest';

import { SECURITY_HEADERS } from '../../security-headers';

test('nginx sends the same security headers as the browser tests use', () => {
  const conf = readFileSync('nginx/security-headers.conf', 'utf8');
  const sent = [...conf.matchAll(/^add_header (\S+) "(.*)" always;$/gm)].map(([, k, v]) => [k, v]);
  expect(Object.fromEntries(sent)).toEqual(SECURITY_HEADERS);
});
