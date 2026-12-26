import { Table } from '../documents/elementData';
import type { Element } from '../documents/api';
import { clean, findQuote, occurrences, type Range } from './quote';

/** What to mark in the cited element: the exact words, the quoted cells of one row, or all of it. */
export type Highlight =
  | { kind: 'words'; ranges: Range[] }
  | { kind: 'cells'; row: number; columns: number[] }
  | { kind: 'element' };

export function highlightOf(element: Element, quote: string): Highlight {
  const table = element.kind === 'table' ? Table.safeParse(element.data) : undefined;
  if (table?.success) return cellsOf(table.data, quote) ?? { kind: 'element' };
  if (element.kind !== 'chart') {
    const ranges = findQuote(element.text, quote);
    if (ranges.length) return { kind: 'words', ranges };
  }
  return { kind: 'element' };
}

/** The search text has a row as `Column: value; Column: value`, without empty cells
 * (backend/app/services/chunking/tables.py). Only if exactly one row has the quote. */
function cellsOf({ columns, rows }: Table, quote: string): Highlight | undefined {
  const wanted = clean(quote);
  const labels = columns.map(clean);
  let found: Highlight | undefined;
  for (const [row, values] of rows.entries()) {
    let line = '';
    const cells: { column: number; start: number; end: number }[] = [];
    for (const [column, raw] of values.entries()) {
      const value = clean(raw);
      if (!value) continue;
      if (line) line += '; ';
      const start = line.length;
      line += labels[column] ? `${labels[column]}: ${value}` : value;
      cells.push({ column, start, end: line.length });
    }
    const places = occurrences(line, wanted);
    if (!places.length) continue;
    if (found || places.length > 1) return undefined;
    const from = places[0]!;
    const to = from + wanted.length;
    const quoted = cells.filter((c) => c.start < to && from < c.end).map((c) => c.column);
    found = { kind: 'cells', row, columns: quoted };
  }
  return found;
}
