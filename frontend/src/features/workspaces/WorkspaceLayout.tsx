import { useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import { useParams } from 'react-router';

import { errorText } from '../../api/errorText';
import { AppShell } from '../../app/AppShell';
import { NotFoundPage } from '../../app/NotFoundPage';
import { UserMenu } from '../../app/UserMenu';
import { Button } from '../../components/Button';
import { Notice } from '../../components/Notice';
import { Page } from '../../components/Page';
import { Skeleton } from '../../components/Skeleton';
import { forgetWorkspace, isGone, useMembers, useUserId, useWorkspace } from './api';
import { WorkspaceMenu } from './WorkspaceMenu';
import { Main } from '../../components/Main';

// The API does not say that its text is made up, so each deployment sets this.
const NOTICE =
  import.meta.env.VITE_NOTICE ||
  (import.meta.env.DEV
    ? 'Development: text of documents is made up, not read from your PDFs.'
    : '');

export function WorkspaceLayout() {
  const { workspaceId = '' } = useParams();
  const userId = useUserId();
  const client = useQueryClient();
  const { data: workspace, error, refetch, isFetching } = useWorkspace(workspaceId);
  const { data: members } = useMembers(workspaceId);
  const gone = isGone(error);

  useEffect(() => {
    // Later than this render, which still uses the query.
    if (gone) return () => forgetWorkspace(client, userId, workspaceId);
  }, [gone, client, userId, workspaceId]);

  // First, because older data may still be in the cache.
  if (gone) return <NotFoundPage />;
  if (!workspace) {
    return (
      <Main>
        <Page title="Workspace">
          {error ? (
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
            <Skeleton label="Loading workspace" />
          )}
        </Page>
      </Main>
    );
  }
  return (
    <AppShell
      base={`/w/${workspace.id}`}
      notice={NOTICE}
      workspaceMenu={<WorkspaceMenu current={workspace} />}
      userMenu={<UserMenu email={members?.find((m) => m.user_id === userId)?.email} />}
      context={workspace}
    />
  );
}
