import { LayoutGrid } from 'lucide-react';
import { useState } from 'react';
import { Navigate } from 'react-router';

import { errorText } from '../../api/errorText';
import { UserMenu } from '../../app/UserMenu';
import { Button } from '../../components/Button';
import { EmptyState } from '../../components/EmptyState';
import { Notice } from '../../components/Notice';
import { Page } from '../../components/Page';
import { Skeleton } from '../../components/Skeleton';
import { useWorkspaces } from './api';
import { CreateWorkspaceDialog } from './CreateWorkspaceDialog';
import { Main } from '../../components/Main';

/** Goes to the first workspace. Users who left all of theirs can create one. */
export function HomePage() {
  const { data, error, refetch, isFetching } = useWorkspaces();
  const [creating, setCreating] = useState(false);
  if (data?.[0]) return <Navigate to={`/w/${data[0].id}`} replace />;
  return (
    <Main>
      <Page title="Workspaces" actions={<UserMenu />}>
        {data ? (
          <EmptyState
            icon={LayoutGrid}
            title="You are not in a workspace"
            action={
              <Button variant="primary" onClick={() => setCreating(true)}>
                Create workspace
              </Button>
            }
          >
            Create one, or ask an owner to add you with your email address.
          </EmptyState>
        ) : error ? (
          <Notice
            tone="danger"
            title={errorText(error)}
            action={
              <Button busy={isFetching} onClick={() => void refetch()}>
                Try again
              </Button>
            }
          />
        ) : (
          <Skeleton label="Loading workspaces" />
        )}
        {creating && <CreateWorkspaceDialog onClose={() => setCreating(false)} />}
      </Page>
    </Main>
  );
}
