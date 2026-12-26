import { readFileSync } from 'node:fs';

import { expect, test } from 'vitest';

const css = readFileSync('src/styles/index.css', 'utf8');
const tokens = Object.fromEntries(
  [...css.matchAll(/--color-([\w-]+): (?:light-dark\((#\w{6}), (#\w{6})\)|(#\w{6}));/g)].map(
    ([, name, light, dark, both]) => [name, [light ?? both, dark ?? both]],
  ),
) as Record<string, [string, string]>;

function luminance(hex: string) {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string) {
  const [low, high] = [luminance(a), luminance(b)].sort((x, y) => x - y) as [number, number];
  return (high + 0.05) / (low + 0.05);
}

// [foreground, background, minimum]: 4.5 for text, 3 for borders and focus rings (WCAG AA).
const PAIRS: [string, string, number][] = [
  ...['bg', 'surface', 'muted', 'evidence', 'accent-subtle', 'warning-bg', 'danger-bg'].map(
    (bg): [string, string, number] => ['text', bg, 4.5],
  ),
  ...['bg', 'surface', 'muted', 'evidence', 'warning-bg', 'danger-bg'].map(
    (bg): [string, string, number] => ['text-2', bg, 4.5],
  ),
  ...['ask-1', 'ask-2', 'ask-3', 'ask-4'].flatMap((bg) =>
    ['text', 'text-2', 'accent-text', 'danger'].map((fg): [string, string, number] => [
      fg,
      bg,
      4.5,
    ]),
  ),
  ['on-tile', 'tile', 4.5],
  ['on-send', 'send', 4.5],
  ['on-send', 'send-hover', 4.5],
  ['on-accent', 'accent', 4.5],
  ['on-accent', 'accent-hover', 4.5],
  ['accent-text', 'bg', 4.5],
  ['accent-text', 'surface', 4.5],
  ['accent-text', 'accent-subtle', 4.5],
  ['success', 'success-bg', 4.5],
  ['warning', 'warning-bg', 4.5],
  ['danger', 'danger-bg', 4.5],
  ['danger', 'surface', 4.5],
  ['control', 'bg', 3],
  ['control', 'surface', 3],
  ['evidence-edge', 'surface', 3],
];

test.each(PAIRS)('%s on %s reaches %d in both themes', (fg, bg, minimum) => {
  for (const theme of [0, 1] as const) {
    expect(contrast(tokens[fg]![theme], tokens[bg]![theme])).toBeGreaterThanOrEqual(minimum);
  }
});
