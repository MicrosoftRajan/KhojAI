import { useEffect, useRef, type ReactNode } from 'react';

/** Scrolls to the element once it is shown. */
export function useReveal<T extends HTMLElement>(block: ScrollLogicalPosition, active = true) {
  const ref = useRef<T>(null);
  useEffect(() => {
    // After the effects of the parents: a dialog around it opens in one of them.
    if (active) queueMicrotask(() => ref.current?.scrollIntoView({ block }));
  }, [block, active]);
  return ref;
}

type Props = { children: ReactNode; reveal?: boolean };

/** Quoted words inside a longer text. As `Evidence`: only for what is really there. */
export function Mark({ children, reveal = false }: Props) {
  const ref = useReveal<HTMLElement>('center', reveal);
  return (
    <mark
      ref={ref}
      className="bg-evidence box-decoration-clone text-text underline decoration-evidence-edge decoration-2 underline-offset-4"
    >
      {children}
    </mark>
  );
}
