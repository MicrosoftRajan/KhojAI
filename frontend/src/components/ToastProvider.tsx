import { CircleAlert, CircleCheck, X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';

import { IconButton } from './Button';
import { ToastContext, type ShowToast, type ToastTone } from './toast';

type Toast = { id: number; message: string; tone: ToastTone };

const VISIBLE_MS = 6000;

/** Short confirmations. Errors stay until they are closed; anything the user must act on belongs
 * into the page as a `Notice`. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(0);
  const show = useCallback<ShowToast>((message, tone = 'success') => {
    const id = nextId.current++;
    setToasts((all) => [...all.slice(-2), { id, message, tone }]);
  }, []);
  const close = useCallback((id: number) => {
    setToasts((all) => all.filter((t) => t.id !== id));
  }, []);

  return (
    <ToastContext value={show}>
      {children}
      <div
        role="status"
        className="pointer-events-none fixed inset-x-4 bottom-4 z-30 flex flex-col items-end gap-2"
      >
        {toasts.map((toast) => (
          <ToastCard key={toast.id} toast={toast} onClose={close} />
        ))}
      </div>
    </ToastContext>
  );
}

function ToastCard({ toast, onClose }: { toast: Toast; onClose: (id: number) => void }) {
  const { id, message, tone } = toast;
  const [held, setHeld] = useState(false);

  useEffect(() => {
    if (tone === 'danger' || held) return;
    const timer = setTimeout(() => onClose(id), VISIBLE_MS);
    return () => clearTimeout(timer);
  }, [id, tone, held, onClose]);

  const Icon = tone === 'danger' ? CircleAlert : CircleCheck;
  return (
    <div
      onMouseEnter={() => setHeld(true)}
      onMouseLeave={() => setHeld(false)}
      onFocus={() => setHeld(true)}
      onBlur={() => setHeld(false)}
      className="animate-appear pointer-events-auto flex w-full max-w-sm items-center gap-2 rounded-lg border border-border bg-surface py-1 pr-1 pl-3 shadow-float"
    >
      <Icon
        aria-hidden
        className={tone === 'danger' ? 'size-4 text-danger' : 'size-4 text-success'}
      />
      <p className="min-w-0 flex-1 wrap-anywhere">{message}</p>
      <IconButton
        label="Dismiss"
        icon={<X aria-hidden className="size-4" />}
        onClick={() => onClose(id)}
      />
    </div>
  );
}
