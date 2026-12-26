export function fileSize(bytes: number): string {
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} kB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

const TIME = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit' });
const DATE = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });

export const clock = (iso: string) => TIME.format(new Date(iso));

/** "14:05" for today, otherwise "3 Dec 2026". In the time zone of the reader. */
export function when(iso: string, now = new Date()): string {
  const date = new Date(iso);
  return date.toDateString() === now.toDateString() ? TIME.format(date) : DATE.format(date);
}

export const count = (n: number, one: string) => `${n} ${one}${n === 1 ? '' : 's'}`;

/** For comparing names while filtering. */
export const plain = (text: string) => text.normalize('NFKC').toLowerCase().trim();
