import clsx from 'clsx';
import {
  FileText,
  LayoutDashboard,
  Menu as MenuIcon,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  Sparkles,
} from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { NavLink, Outlet, useLocation } from 'react-router';

import { IconButton } from '../components/Button';
import { Dialog } from '../components/Dialog';
import { readStored, writeStored } from '../lib/storage';
import { DESKTOP, TABLET, useMediaQuery } from '../lib/useMediaQuery';
import { Main } from '../components/Main';

const LINKS = [
  { path: '', label: 'Overview', icon: LayoutDashboard },
  { path: '/documents', label: 'Documents', icon: FileText },
  { path: '/ask', label: 'Ask', icon: Sparkles },
  { path: '/settings', label: 'Settings', icon: Settings },
];

type Props = {
  /** Where the workspace lives, for example `/w/<id>`. */
  base: string;
  /** Shown above everything, for example that the text of documents is made up. */
  notice?: string;
  workspaceMenu: ReactNode;
  userMenu: ReactNode;
  /** For the pages, through `useOutletContext`. */
  context?: unknown;
};

export function AppShell({ base, notice, workspaceMenu, userMenu, context }: Props) {
  const isTablet = useMediaQuery(TABLET);
  const isDesktop = useMediaQuery(DESKTOP);
  const [choice, setChoice] = useState(() => readStored('patramiq.sidebar'));
  const collapsed = choice ? choice === 'collapsed' : !isDesktop;
  const isAsk = useLocation().pathname === `${base}/ask`; // it has its own background
  const [drawerOpen, setDrawerOpen] = useState(false);

  function toggleSidebar() {
    const next = collapsed ? 'expanded' : 'collapsed';
    setChoice(next);
    writeStored('patramiq.sidebar', next);
  }

  return (
    <div className="flex h-dvh flex-col">
      <a
        href="#main"
        className="sr-only z-40 rounded-md bg-accent px-3 py-2 text-on-accent focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
      >
        Skip to content
      </a>
      {notice && (
        <p className="border-b border-warning bg-warning-bg px-4 py-1.5 text-center text-xs font-medium text-warning">
          {notice}
        </p>
      )}
      <div className="flex min-h-0 flex-1">
        {isTablet && (
          <div
            className={clsx(
              'flex shrink-0 flex-col border-r border-border bg-surface transition-[width] duration-150',
              collapsed ? 'w-14' : 'w-58',
            )}
          >
            <Brand collapsed={collapsed} />
            <Navigation base={base} collapsed={collapsed} />
            <div className="border-t border-border p-2">
              <IconButton
                label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
                aria-expanded={!collapsed}
                icon={
                  collapsed ? (
                    <PanelLeftOpen aria-hidden className="size-4" />
                  ) : (
                    <PanelLeftClose aria-hidden className="size-4" />
                  )
                }
                onClick={toggleSidebar}
              />
            </div>
          </div>
        )}
        <div className={clsx('flex min-w-0 flex-1 flex-col', isAsk && 'bg-ask')}>
          <header
            className={clsx(
              'flex h-14 shrink-0 items-center gap-2 px-2 md:px-4',
              !isAsk && 'border-b border-border bg-surface',
            )}
          >
            {!isTablet && (
              <IconButton
                label="Open navigation"
                icon={<MenuIcon aria-hidden className="size-5" />}
                onClick={() => setDrawerOpen(true)}
              />
            )}
            <div className="min-w-0 flex-1">{workspaceMenu}</div>
            {userMenu}
          </header>
          {/* A page that needs a side panel renders it next to its own content. */}
          <Main className="min-h-0 flex-1 overflow-y-auto">
            <Outlet context={context} />
          </Main>
        </div>
      </div>
      {drawerOpen && !isTablet && (
        <Dialog title="PatramIQ" place="drawer" onClose={() => setDrawerOpen(false)}>
          <Navigation base={base} collapsed={false} onNavigate={() => setDrawerOpen(false)} />
        </Dialog>
      )}
    </div>
  );
}

function Brand({ collapsed }: { collapsed: boolean }) {
  return (
    <div className="flex h-14 shrink-0 items-center gap-2 border-b border-border px-4 text-base font-semibold">
      <img src="/favicon.svg" alt="" className="size-6" />
      <span className={collapsed ? 'sr-only' : undefined}>PatramIQ</span>
    </div>
  );
}

type NavigationProps = { base: string; collapsed: boolean; onNavigate?: () => void };

function Navigation({ base, collapsed, onNavigate }: NavigationProps) {
  return (
    <nav aria-label="Main" className="flex-1 overflow-y-auto p-2">
      <ul className="space-y-1">
        {LINKS.map(({ path, label, icon: Icon }) => (
          <li key={label}>
            <NavLink
              to={base + path}
              end={path === ''}
              onClick={onNavigate}
              title={collapsed ? label : undefined}
              className={({ isActive }) =>
                clsx(
                  'control-size flex items-center gap-3 rounded-md px-3 font-medium transition-colors duration-150',
                  isActive
                    ? 'bg-accent-subtle text-accent-text forced-colors:underline'
                    : 'text-text-2 hover:bg-muted hover:text-text',
                )
              }
            >
              <Icon aria-hidden className="size-4 shrink-0" />
              <span className={collapsed ? 'sr-only' : undefined}>{label}</span>
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}
