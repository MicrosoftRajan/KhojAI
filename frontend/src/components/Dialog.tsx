import clsx from 'clsx';
import { X } from 'lucide-react';
import { useEffect, useId, useRef, type ReactNode, type RefObject } from 'react';

import { langOf } from '../lib/language';
import { IconButton } from './Button';

const PLACES = {
  center: 'm-auto w-[calc(100%-2rem)] max-w-md rounded-lg border border-border',
  drawer: 'm-0 h-dvh max-h-none w-72 max-w-[85vw] border-r border-border',
  sheet: 'm-0 h-dvh max-h-none w-full max-w-none',
};

type Props = {
  title: string;
  onClose: () => void;
  place?: keyof typeof PLACES;
  children: ReactNode;
  footer?: ReactNode;
  /** Gets the focus afterwards. Needed if the opener disappears, as an item of a menu does. */
  returnFocus?: RefObject<HTMLElement | null>;
};

/** The browser's modal dialog: it keeps focus inside, closes on Escape and gives focus back.
 * Render it only while it is open. */
export function Dialog({ title, onClose, place = 'center', children, footer, returnFocus }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    const dialog = ref.current;
    const opener = returnFocus?.current ?? document.activeElement;
    dialog?.showModal();
    // Not `autoFocus`: React applies that before the dialog is open.
    dialog?.querySelector<HTMLElement>('[data-autofocus]')?.focus();
    return () => {
      dialog?.close();
      // An unmounted dialog cannot give focus back by itself.
      const isThere = opener instanceof HTMLElement && opener.isConnected;
      const next = isThere ? opener : document.getElementById('main');
      next?.focus();
      // Safari blocks the page behind the dialog for a moment longer.
      if (document.activeElement === document.body) requestAnimationFrame(() => next?.focus());
    };
  }, [returnFocus]);

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault(); // the parent decides, by no longer rendering it
        onClose();
      }}
      onClick={(event) => {
        if (event.target === ref.current) onClose(); // the backdrop
      }}
      className={clsx(
        'animate-appear bg-surface p-0 text-text shadow-float backdrop:bg-backdrop',
        PLACES[place],
      )}
    >
      <div className={clsx('flex flex-col', place === 'center' ? 'max-h-[85dvh]' : 'h-full')}>
        <header className="flex items-center justify-between gap-2 border-b border-border py-2 pr-2 pl-4">
          <h2
            id={titleId}
            lang={langOf(title)}
            className="min-w-0 truncate text-base font-semibold"
          >
            {title}
          </h2>
          <IconButton label="Close" icon={<X aria-hidden className="size-4" />} onClick={onClose} />
        </header>
        <div
          className={clsx(
            'min-h-0 flex-1 overflow-y-auto p-4',
            place === 'sheet' && 'scroll-pt-36',
          )}
        >
          {children}
        </div>
        {footer && (
          <footer className="flex flex-wrap justify-end gap-2 border-t border-border p-4">
            {footer}
          </footer>
        )}
      </div>
    </dialog>
  );
}
