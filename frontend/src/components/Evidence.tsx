import { langOf } from '../lib/language';

/** Text that is in a document, word for word. Nothing else may look like this. */
export function Evidence({ children }: { children: string }) {
  return (
    <blockquote
      lang={langOf(children)}
      className="border-l-2 border-evidence-edge bg-evidence px-3 py-2 wrap-anywhere"
    >
      {children}
    </blockquote>
  );
}
