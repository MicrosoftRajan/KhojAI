import type { ReactNode } from 'react';

import { Button } from './Button';
import { Dialog } from './Dialog';

type Props = {
  title: string;
  confirm: string;
  busy: boolean;
  onConfirm: () => void;
  onClose: () => void;
  children: ReactNode;
};

/** Asks before something that cannot simply be taken back. */
export function ConfirmDialog({ title, confirm, busy, onConfirm, onClose, children }: Props) {
  return (
    <Dialog
      title={title}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" busy={busy} onClick={onConfirm}>
            {confirm}
          </Button>
        </>
      }
    >
      <div className="space-y-2 wrap-anywhere">{children}</div>
    </Dialog>
  );
}
