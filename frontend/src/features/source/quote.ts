/** Finds a quote word for word, by the rules of the backend that checked it
 * (backend/app/services/rag/verify.py and chunking/normalise.py). If these ever differ, the quote is
 * not found and less is marked: never a wrong place. */

const INVISIBLE =
  /(?![\u200c\u200d\u0600-\u0605\u06dd\u070f\u08e2\n\t\r\v\f\x85])[\p{Cf}\p{Cc}\p{Cs}]/gu;
const SPACE = /[\s\x85]+/g;
const WORD_END = /[\p{L}\p{M}\p{N}\u200c\u200d]$/u;
const WORD_START = /^[\p{L}\p{M}\p{N}\u200c\u200d]/u;

const visible = (text: string) => text.replace(INVISIBLE, '').normalize('NFC').replace(SPACE, ' ');
export const clean = (text: string) => visible(text).trim();

/** True if a boundary at `at` would split a word, or a number such as `1,00,000`. */
function cuts(text: string, at: number): boolean {
  if (at <= 0 || at >= text.length) return false;
  const before = text.slice(Math.max(0, at - 2), at);
  const after = text.slice(at, at + 2);
  if (WORD_END.test(before) && WORD_START.test(after)) return true;
  return /\p{Nd}$/u.test(before)
    ? /^[,./-]\p{Nd}/u.test(after)
    : /\p{Nd}[,./-]$/u.test(before) && /^\p{Nd}/u.test(after);
}

/** Where `part` stands in `text` as whole words. Both are clean already. */
export function occurrences(text: string, part: string): number[] {
  const found: number[] = [];
  let at = part ? text.indexOf(part) : -1;
  while (at >= 0) {
    const fits = !cuts(text, at) && !cuts(text, at + part.length);
    if (fits) found.push(at);
    at = text.indexOf(part, at + (fits ? part.length : 1));
  }
  return found;
}

export type Range = [start: number, end: number];

/** The places of `quote` in the text as it is shown, with its own spaces and line breaks. */
export function findQuote(text: string, quote: string): Range[] {
  const wanted = clean(quote);
  if (!clean(text).includes(wanted)) return []; // cheap, and true for most texts
  // Clean the text letter by letter, and remember where each piece came from.
  let cleaned = '';
  const places: Range[] = [];
  for (const { segment, index } of new Intl.Segmenter().segment(text)) {
    let piece = visible(segment);
    if (piece === ' ' && (!cleaned || cleaned.endsWith(' '))) piece = '';
    cleaned += piece;
    for (let i = 0; i < piece.length; i++) places.push([index, index + segment.length]);
  }
  return occurrences(cleaned, wanted).map((at) => [
    places[at]![0],
    places[at + wanted.length - 1]![1],
  ]);
}
