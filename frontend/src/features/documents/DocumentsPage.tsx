import { FileText, SearchX } from 'lucide-react';
import { useState } from 'react';

import { errorText } from '../../api/errorText';
import { Button } from '../../components/Button';
import { EmptyState } from '../../components/EmptyState';
import { TextField } from '../../components/Field';
import { Notice } from '../../components/Notice';
import { Page } from '../../components/Page';
import { Skeleton } from '../../components/Skeleton';
import { count, plain } from '../../lib/format';
import { useCurrentWorkspace } from '../workspaces/context';
import { useDocuments } from './api';
import { DocumentTable } from './DocumentTable';
import { DropTarget, UploadButton, UploadList } from './UploadArea';

export function DocumentsPage() {
  const { id, role } = useCurrentWorkspace();
  return <Documents key={id} workspaceId={id} canEdit={role !== 'viewer'} />;
}

function Documents({ workspaceId, canEdit }: { workspaceId: string; canEdit: boolean }) {
  const { data, error, refetch, isFetching, hasNextPage, isFetchingNextPage, fetchNextPage } =
    useDocuments(workspaceId);
  const [filter, setFilter] = useState('');
  const shown = data?.filter((d) => plain(d.display_name).includes(plain(filter)));

  return (
    <Page title="Documents" actions={canEdit && <UploadButton workspaceId={workspaceId} />}>
      {canEdit && <DropTarget workspaceId={workspaceId} />}
      {canEdit && <UploadList workspaceId={workspaceId} />}
      {error && (
        <Notice
          tone="danger"
          title={errorText(error)}
          action={
            <Button busy={isFetching} onClick={() => void refetch()}>
              Try again
            </Button>
          }
        />
      )}
      {!data && !error && <Skeleton label="Loading documents" lines={6} />}
      {data?.length === 0 && (
        <EmptyState icon={FileText} title="No documents yet">
          {canEdit
            ? 'Upload PDF files, or drop them anywhere on this page. Up to 50 MB and 500 pages each.'
            : 'Editors and owners of this workspace can upload PDF files.'}
        </EmptyState>
      )}
      {shown && data && data.length > 0 && (
        <>
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div className="w-full max-w-xs">
              <TextField
                label={hasNextPage ? 'Filter loaded documents' : 'Filter documents'}
                type="search"
                value={filter}
                onChange={(event) => setFilter(event.target.value)}
              />
            </div>
            <p role="status" className="text-text-2">
              {filter.trim() ? `${shown.length} of ` : ''}
              {hasNextPage
                ? `${data.length} loaded, more available`
                : count(data.length, 'document')}
            </p>
          </div>
          {shown.length > 0 ? (
            <DocumentTable label="Documents" documents={shown} canEdit={canEdit} />
          ) : (
            <EmptyState icon={SearchX} title="Nothing found">
              {hasNextPage && 'Only loaded documents are searched. Load more to search further.'}
            </EmptyState>
          )}
          {hasNextPage && (
            <div className="text-center">
              <Button busy={isFetchingNextPage} onClick={() => void fetchNextPage()}>
                Load more
              </Button>
            </div>
          )}
        </>
      )}
    </Page>
  );
}
