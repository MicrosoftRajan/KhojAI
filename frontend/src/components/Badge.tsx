import clsx from 'clsx';
import type { LucideIcon } from 'lucide-react';

const TONES = {
  neutral: 'bg-muted text-text-2',
  active: 'bg-accent-subtle text-accent-text',
  success: 'bg-success-bg text-success',
  warning: 'bg-warning-bg text-warning',
  danger: 'bg-danger-bg text-danger',
};

type Props = { tone?: keyof typeof TONES; icon?: LucideIcon; spin?: boolean; children: string };

/** Always has words: colour and icon only support them. */
export function Badge({ tone = 'neutral', icon: Icon, spin, children }: Props) {
  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1.5 rounded-full px-2 whitespace-nowrap py-0.5 text-xs font-medium',
        TONES[tone],
      )}
    >
      {Icon && <Icon aria-hidden className={clsx('size-3.5 shrink-0', spin && 'animate-spin')} />}
      {children}
    </span>
  );
}
