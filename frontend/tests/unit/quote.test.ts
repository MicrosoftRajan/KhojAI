import { expect, test } from 'vitest';

import { highlightOf } from '../../src/features/source/highlight';
import { findQuote } from '../../src/features/source/quote';

const marked = (text: string, quote: string) =>
  findQuote(text, quote).map(([start, end]) => text.slice(start, end));

test.each([
  ['The limit is 12 days.', 'limit is 12', ['limit is 12']],
  ['The  limit\n is\u00a012 days.', 'limit is 12', ['limit\n is\u00a012']], // spaces as shown
  ['li\u200bmit is \u202e12 days', 'limit is 12', ['li\u200bmit is \u202e12']], // invisible characters
  ['cafe\u0301 opens at 9', 'café opens', ['cafe\u0301 opens']],
  ['आकस्मिक अवकाश की सीमा 15 दिन है।', 'अवकाश की सीमा 15', ['अवकाश की सीमा 15']],
  ['the leave limit, the leave limit', 'the leave limit', ['the leave limit', 'the leave limit']],
  // Never a part of a word or number, and never something similar.
  ['The limit is 125 days', 'limit is 12', []],
  ['Pay 1,00,000 now', 'Pay 1,00', []],
  ['up to 3.5 days', '5 days', []],
  ['अवकाशों की सीमा', 'अवकाश', []],
  ['The Limit is 12', 'limit is 12', []],
  ['The limit is 12', '', []],
])('%j has %j at %j', (text, quote, expected) => {
  expect(marked(text, quote)).toEqual(expected);
});

const table = (rows: string[][], columns = ['Grade', 'Days', 'Note']) => ({
  id: '00000000-0000-4000-9000-000000000001',
  kind: 'table',
  heading_level: null,
  text: '',
  data: { columns, rows },
});
const rows = [
  ['A', '12', ''],
  ['B', '15', 'with  pay'],
];

test.each([
  ['Grade: B; Days: 15', { kind: 'cells', row: 1, columns: [0, 1] }],
  ['Days: 15; Note: with pay', { kind: 'cells', row: 1, columns: [1, 2] }],
  ['Grade: A; Days: 15', { kind: 'element' }], // no such row
  ['Grade', { kind: 'element' }], // in more than one row
])('table cells of %j', (quote, expected) => {
  expect(highlightOf(table(rows), quote)).toEqual(expected);
});

test('a table without usable data falls back to its text, a chart to the whole element', () => {
  const broken = { ...table([]), data: { rows: 5 }, text: 'limit is 12 days' };
  expect(highlightOf(broken, 'limit is 12')).toEqual({ kind: 'words', ranges: [[0, 11]] });
  expect(highlightOf({ ...broken, kind: 'chart' }, 'limit is 12')).toEqual({ kind: 'element' });
});

test('a table of 5,000 rows is searched fast', () => {
  const many = Array.from({ length: 5000 }, (_, i) => [`G${i}`, String(i), 'x']);
  const start = performance.now();
  expect(highlightOf(table(many), 'Grade: G4321; Days: 4321')).toMatchObject({ row: 4321 });
  expect(performance.now() - start).toBeLessThan(1000);
});
