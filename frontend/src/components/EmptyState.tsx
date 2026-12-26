import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

type Props = { icon: LucideIcon; title: string; children?: ReactNode; action?: ReactNode };

export function EmptyState({ icon: Icon, title, children, action }: Props) {
  return (
    <div className="flex flex-col items-center gap-2 rounded-lg border border-dashed border-border px-4 py-12 text-center">
      <Icon aria-hidden className="size-6 text-text-2" />
      <p className="text-base font-semibold">{title}</p>
      {children && <div className="max-w-prose text-text-2">{children}</div>}
      {action && <div className="pt-2">{action}</div>}
    </div>
  );
}
