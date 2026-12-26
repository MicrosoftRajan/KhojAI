const MAX_BYTES = 255; // of the name; the API cuts longer ones, and with them the ending
const bytes = (text: string) => new TextEncoder().encode(text).length;

/** The name as the API will store it, shortened between whole characters and before the ending. */
export function shortName(name: string): string {
  const clean = name.toWellFormed().normalize('NFKC');
  if (bytes(clean) <= MAX_BYTES) return clean;
  const ending = /\.pdf$/i.exec(clean)?.[0] ?? '';
  let left = MAX_BYTES - bytes(ending) - bytes('...');
  let start = '';
  // A Hindi letter with its vowel sign is one segment.
  for (const { segment } of new Intl.Segmenter().segment(clean)) {
    left -= bytes(segment);
    if (left < 0) break;
    start += segment;
  }
  return `${start}...${ending}`;
}
