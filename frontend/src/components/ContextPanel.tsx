import { X } from 'lucide-react';
import { useEffect, useId, useRef, type ReactNode, type RefObject } from 'react';

import { langOf } from '../lib/language';
import { DESKTOP, useMediaQuery } from '../lib/useMediaQuery';
import { IconButton } from './Button';
import { Dialog } from './Dialog';

type Props = {
  title: string;
  onClose: () => void;
  children: ReactNode;
  /** Gets the focus afterwards: what opened the panel. */
  returnFocus?: RefObject<HTMLElement | null>;
};

/** Beside the content on a desktop, a full-screen sheet on anything smaller. Takes the focus. */
export function ContextPanel(props: Props) {
  return useMediaQuery(DESKTOP) ? <SidePanel {...props} /> : <Dialog place="sheet" {...props} />;
}

function SidePanel({ title, onClose, children, returnFocus }: Props) {
  const titleId = useId();
  const ref = useRef<HTMLElement>(null);
  useEffect(() => {
    const opener = returnFocus?.current ?? document.activeElement;
    ref.current?.focus({ preventScroll: true });
    return () => {
      // Only if the focus was in the panel and is lost now. The user may be typing elsewhere.
      if (document.activeElement !== document.body) return;
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
      else document.getElementById('main')?.focus();
    };
  }, [returnFocus]);
  return (
    <aside
      ref={ref}
      tabIndex={-1}
      aria-labelledby={titleId}
      className="animate-appear flex w-96 shrink-0 flex-col border-l border-border bg-surface -outline-offset-2 xl:w-[30rem]"
    >
      <header className="flex h-14 shrink-0 items-center justify-between gap-2 border-b border-border pr-2 pl-4">
        <h2 id={titleId} lang={langOf(title)} className="min-w-0 truncate text-base font-semibold">
          {title}
        </h2>
        <IconButton label="Close" icon={<X aria-hidden className="size-4" />} onClick={onClose} />
      </header>
      <div className="min-h-0 flex-1 scroll-pt-36 overflow-y-auto p-4">{children}</div>
    </aside>
  );
}
