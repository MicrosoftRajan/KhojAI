import { useEffect, useRef, type ReactNode } from 'react';
import { useLocation } from 'react-router';

let shown: string | undefined; // the path of the latest page
let navigated = false;

/** The content of a page. After a navigation it takes the focus, so that screen readers and the
 * keyboard continue at the new page. Not after a page load: the browser handles that. */
export function Main({ className, children }: { className?: string; children: ReactNode }) {
  const ref = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  useEffect(() => {
    const isLoad = shown === undefined;
    const isNew = !isLoad && shown !== pathname;
    shown = pathname;
    navigated ||= isNew;
    // Also if this replaces a placeholder that had the focus.
    const isLost = navigated && document.activeElement === document.body;
    if (!isNew && !isLost) return;
    ref.current?.focus();
    ref.current?.scrollTo(0, 0);
  }, [pathname]);
  return (
    <main id="main" ref={ref} tabIndex={-1} className={className}>
      {children}
    </main>
  );
}
