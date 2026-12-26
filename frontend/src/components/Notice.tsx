import clsx from 'clsx';
import { CircleAlert, Info, TriangleAlert } from 'lucide-react';
import type { ReactNode } from 'react';

const TONES = {
  info: { box: 'border-border bg-surface', icon: Info, colour: 'text-text-2' },
  // Not filled: it would look like cited text.
  warning: { box: 'border-warning bg-surface', icon: TriangleAlert, colour: 'text-warning' },
  danger: { box: 'border-danger bg-danger-bg', icon: CircleAlert, colour: 'text-danger' },
};

type Props = {
  tone?: keyof typeof TONES;
  title: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
};

/** A message inside the page. `danger` is announced at once. */
export function Notice({ tone = 'info', title, children, action }: Props) {
  const { box, icon: Icon, colour } = TONES[tone];
  return (
    <div
      role={tone === 'danger' ? 'alert' : undefined}
      className={clsx('flex gap-3 rounded-lg border p-4', box)}
    >
      <Icon aria-hidden className={clsx('mt-0.5 size-4 shrink-0', colour)} />
      <div className="min-w-0 flex-1 space-y-1">
        <p className="font-medium">{title}</p>
        {children && <div className="text-text-2">{children}</div>}
        {action && <div className="pt-2">{action}</div>}
      </div>
    </div>
  );
}
