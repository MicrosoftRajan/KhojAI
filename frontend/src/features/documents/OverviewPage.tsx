import { FileText } from 'lucide-react';
import { Link } from 'react-router';

import { errorText } from '../../api/errorText';
import { Button } from '../../components/Button';
import { EmptyState } from '../../components/EmptyState';
import { Notice } from '../../components/Notice';
import { Page } from '../../components/Page';
import { Skeleton } from '../../components/Skeleton';
import { count } from '../../lib/format';
import { QuickAsk } from '../ask/QuickAsk';
import { useCurrentWorkspace } from '../workspaces/context';
import { isBusy, useDocuments } from './api';
import { DocumentTable } from './DocumentTable';
import { DropTarget, UploadButton, UploadList } from './UploadArea';

const NEWEST = 5;

export function OverviewPage() {
  const { id, role } = useCurrentWorkspace();
  const canEdit = role !== 'viewer';
  const { data, error, refetch, isFetching, hasNextPage } = useDocuments(id);
  const newest = data?.slice(0, NEWEST) ?? [];
  const running = data?.slice(NEWEST).filter((d) => isBusy(d.status)) ?? [];

  return (
    <Page title="Overview" actions={canEdit && <UploadButton workspaceId={id} />}>
      {canEdit && <DropTarget workspaceId={id} />}
      {canEdit && <UploadList workspaceId={id} />}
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
      {!data && !error && <Skeleton label="Loading documents" lines={5} />}
      {data?.length === 0 && (
        <EmptyState icon={FileText} title="No documents yet">
          {canEdit
            ? 'Upload a PDF file to begin, or drop it anywhere on this page.'
            : 'Editors and owners of this workspace can upload PDF files.'}
        </EmptyState>
      )}
      {newest.length > 0 && <QuickAsk workspaceId={id} />}
      {newest.length > 0 && (
        <section className="space-y-3">
          <header className="flex flex-wrap items-baseline justify-between gap-3">
            <h2 className="text-base font-semibold">Newest documents</h2>
            <Link
              to={`/w/${id}/documents`}
              className="font-medium text-accent-text hover:underline"
            >
              {/* The API gives no total. */}
              {hasNextPage ? 'See all documents' : `See all: ${count(data!.length, 'document')}`}
            </Link>
          </header>
          <DocumentTable label="Newest documents" documents={newest} canEdit={canEdit} />
        </section>
      )}
      {running.length > 0 && (
        <section className="space-y-3">
          <h2 className="text-base font-semibold">Also in progress</h2>
          <DocumentTable label="Also in progress" documents={running} canEdit={canEdit} />
        </section>
      )}
    </Page>
  );
}
