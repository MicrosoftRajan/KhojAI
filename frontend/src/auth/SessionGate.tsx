import { LoaderCircle } from 'lucide-react';
import { Navigate, Outlet, useLocation, useSearchParams } from 'react-router';

import { Button } from '../components/Button';
import { Notice } from '../components/Notice';
import { Page } from '../components/Page';
import { safeNext } from './next';
import { session, useSession } from './session';
import { Main } from '../components/Main';

function Waiting() {
  return (
    <Main className="grid h-dvh place-items-center">
      <div role="status">
        <span className="sr-only">Loading</span>
        <LoaderCircle aria-hidden className="size-6 animate-spin text-text-2" />
      </div>
    </Main>
  );
}

function Unreachable() {
  return (
    <Main>
      <Page title="PatramIQ cannot be reached">
        <Notice
          tone="danger"
          title="No connection to the server"
          action={<Button onClick={() => void session.start()}>Try again</Button>}
        >
          Check your connection. You have not been signed out.
        </Notice>
      </Page>
    </Main>
  );
}

/** Pages for signed-in users. This decides what is shown; access is decided by the backend. */
export function SignedIn() {
  const { status } = useSession();
  const { pathname, search } = useLocation();
  if (status === 'signed-in') return <Outlet />;
  if (status === 'starting') return <Waiting />;
  if (status === 'unreachable') return <Unreachable />;
  const next = pathname === '/' ? '' : `?next=${encodeURIComponent(pathname + search)}`;
  return <Navigate to={`/login${next}`} replace />;
}

/** Sign-in and registration. Goes on by itself as soon as the user is signed in. */
export function SignedOut() {
  const { status } = useSession();
  const [params] = useSearchParams();
  if (status === 'signed-in') return <Navigate to={safeNext(params.get('next'))} replace />;
  if (status === 'starting') return <Waiting />;
  if (status === 'unreachable') return <Unreachable />;
  return <Outlet />;
}
