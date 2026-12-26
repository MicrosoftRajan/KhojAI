import { expect, test } from 'vitest';

import type { Document, Index, Processing } from '../../src/features/documents/api';
import { statusOf } from '../../src/features/documents/status';
import { shortName } from '../../src/lib/filename';
import { fileSize, when } from '../../src/lib/format';

const at = '2026-12-01T10:00:00Z';
const label = (status: string, processing?: object, index?: object) => {
  const result = statusOf(
    { status } as Document,
    processing as Processing | undefined,
    index as Index | undefined,
  );
  return [result.label, result.next?.label];
};

test('every state of the backend has its label and its next step', () => {
  expect(label('uploaded')).toEqual(['Uploaded', 'Start processing']);
  expect(label('queued')).toEqual(['Queued', undefined]);
  expect(label('queued', { next_attempt_at: at })[0]).toMatch(/^Retrying at \d\d:\d\d$/);
  expect(label('processing')).toEqual(['Extracting', undefined]);
  expect(label('processing', { pages_done: 12, pages_total: 40 })[0]).toBe(
    'Extracting, 12 of 40 pages',
  );
  expect(label('failed')).toEqual(['Failed', 'Process again']);

  const index = (status: string, more: object = {}) => label('completed', {}, { status, ...more });
  expect(label('completed')).toEqual(['Extracted', undefined]);
  expect(index('not_started')).toEqual(['Not searchable', 'Index now']);
  expect(index('queued')).toEqual(['Indexing', undefined]);
  expect(index('queued', { next_attempt_at: at })[0]).toMatch(/^Indexing, retrying at/);
  expect(index('processing')).toEqual(['Indexing', undefined]);
  expect(index('completed', { chunk_count: 3 })).toEqual(['Ready', undefined]);
  expect(index('completed', { chunk_count: 0 })).toEqual(['No searchable text', undefined]);
  expect(index('failed')).toEqual(['Indexing failed', 'Index again']);
  expect(index('cancelled')).toEqual(['Indexing failed', 'Index again']);
  // A state of a newer backend is shown as it is, never as "Ready".
  expect(label('archived')).toEqual(['archived', undefined]);
});

test('long names fit the header and the database, and keep whole letters and the ending', () => {
  expect(shortName('Leave policy.pdf')).toBe('Leave policy.pdf');
  const long = shortName('नि'.repeat(200) + '.PDF');
  expect(new TextEncoder().encode(long).length).toBeLessThanOrEqual(255);
  expect(encodeURIComponent(long).length).toBeLessThanOrEqual(1024);
  expect(long).toMatch(/^(नि)+\.{3}\.PDF$/);
  // Half an emoji would make `encodeURIComponent` throw.
  expect(() => encodeURIComponent(shortName('a\ud83d.pdf'))).not.toThrow();
});

test('sizes and dates', () => {
  expect([900, 12_345, 1_234_567].map(fileSize)).toEqual(['900 B', '12 kB', '1.2 MB']);
  const now = new Date(2026, 11, 26, 18, 0);
  expect(when(new Date(2026, 11, 26, 9, 5).toISOString(), now)).toBe('09:05');
  expect(when(new Date(2026, 11, 3, 9, 5).toISOString(), now)).toBe('3 Dec 2026');
});
