import type { ReactNode } from 'react';
import { Main } from '../components/Main';

export function AuthLayout({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Main className="grid min-h-dvh place-items-center p-4">
      <title>{`${title} · PatramIQ`}</title>
      <div className="w-full max-w-sm space-y-6">
        <div className="flex items-center gap-2">
          <img src="/favicon.svg" alt="" className="size-8" />
          <div>
            <p className="text-base font-semibold">PatramIQ</p>
            <p className="text-xs text-text-2">Understand. Retrieve. Answer.</p>
          </div>
        </div>
        <div className="space-y-4 rounded-lg border border-border bg-surface p-6">
          <h1 className="text-xl font-semibold">{title}</h1>
          {children}
        </div>
      </div>
    </Main>
  );
}
