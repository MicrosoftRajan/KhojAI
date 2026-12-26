import type { ReactNode } from 'react';

import { langOf } from '../lib/language';

type Props = { title: string; actions?: ReactNode; children: ReactNode };

/** One page: its heading, the title of the browser tab, and its content. */
export function Page({ title, actions, children }: Props) {
  return (
    <div className="mx-auto w-full max-w-5xl space-y-6 p-4 md:p-8">
      <title>{`${title} · PatramIQ`}</title>
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 lang={langOf(title)} className="min-w-0 text-xl font-semibold wrap-anywhere">
          {title}
        </h1>
        {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
      </header>
      {children}
    </div>
  );
}
