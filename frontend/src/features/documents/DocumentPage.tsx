import { ArrowLeft, FileX } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';

import { errorText } from '../../api/errorText';
import { Button } from '../../components/Button';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { EmptyState } from '../../components/EmptyState';
import { Notice } from '../../components/Notice';
import { Page } from '../../components/Page';
import { Skeleton } from '../../components/Skeleton';
import { useToast } from '../../components/toast';
import { count, fileSize, when } from '../../lib/format';
import { isGone } from '../workspaces/api';
import { useCurrentWorkspace } from '../workspaces/context';
import {
  isBusy,
  useDocument,
  useDocumentAction,
  useIndex,
  useProcessing,
  type Document,
} from './api';
import { DeleteDocumentDialog } from './DeleteDocumentDialog';
import { NextStepButton, StatusBadge } from './DocumentStatus';
import { PageReader } from './PageReader';
import { statusOf } from './status';

export function DocumentPage() {
  const workspace = useCurrentWorkspace();
  const { documentId = '' } = useParams();
  const { data, error, refetch, isFetching } = useDocument(workspace.id, documentId);
  // First, because older data may still be in the cache.
  if (isGone(error)) {
    return (
      <Page title="Document not found">
        <EmptyState icon={FileX} title="This document does not exist any more">
          It was deleted, or it is not in this workspace. <BackLink workspaceId={workspace.id} />
        </EmptyState>
      </Page>
    );
  }
  if (data) return <Details key={data.id} document={data} canEdit={workspace.role !== 'viewer'} />;
  return (
    <Page title="Document">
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
        <Skeleton label="Loading document" />
      )}
    </Page>
  );
}

const BackLink = ({ workspaceId }: { workspaceId: string }) => (
  <Link
    to={`/w/${workspaceId}/documents`}
    className="inline-flex items-center gap-1 font-medium text-accent-text hover:underline"
  >
    <ArrowLeft aria-hidden className="size-4" />
    All documents
  </Link>
);

function Details({ document, canEdit }: { document: Document; canEdit: boolean }) {
  const { data: processing } = useProcessing(document, true);
  const { data: index } = useIndex(document);
  const action = useDocumentAction(document);
  const navigate = useNavigate();
  const toast = useToast();
  const [asking, setAsking] = useState<'delete' | 'process' | null>(null);
  const status = statusOf(document, processing, index);
  const extracted = document.status === 'completed';
  const latestFailed = processing?.status === 'failed' || processing?.status === 'cancelled';
  const code = document.status === 'failed' ? processing?.error_code : index?.error_code;

  const run = (kind: 'process' | 'cancel') =>
    action.mutate(kind, {
      onError: (error) => toast(errorText(error), 'danger'),
      onSettled: () => setAsking(null),
    });

  return (
    <Page
      title={document.display_name}
      actions={
        canEdit && (
          <>
            {status.next && <NextStepButton document={document} next={status.next} />}
            {isBusy(document.status) && (
              <Button busy={action.isPending} onClick={() => run('cancel')}>
                Cancel processing
              </Button>
            )}
            {extracted && <Button onClick={() => setAsking('process')}>Process again</Button>}
            <Button variant="danger" onClick={() => setAsking('delete')}>
              Delete
            </Button>
          </>
        )
      }
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-text-2">
        <BackLink workspaceId={document.workspace_id} />
        <span role="status">
          <StatusBadge status={status} />
        </span>
        {document.page_count !== null && <span>{count(document.page_count, 'page')}</span>}
        <span>{fileSize(document.size_bytes)}</span>
        <span>
          Added <time dateTime={document.created_at}>{when(document.created_at)}</time>
        </span>
      </div>
      {status.tone === 'danger' && (
        <Notice
          tone="danger"
          title={
            document.status === 'failed'
              ? 'The text could not be extracted'
              : 'The text could not be made searchable'
          }
        >
          {canEdit
            ? `Choose “${status.next?.label}” to try once more.`
            : 'An editor can try again.'}
          {code && ` Reason: ${code}.`}
        </Notice>
      )}
      {extracted && index?.status === 'not_started' && (
        <Notice tone="warning" title="Questions cannot use this document yet">
          Its text is extracted, but it was not added to the search index.
        </Notice>
      )}
      {extracted && latestFailed && (
        <Notice
          tone="warning"
          title={`The latest processing ${processing.status === 'failed' ? 'failed' : 'was cancelled'}`}
        >
          The text below is from the one before.
        </Notice>
      )}
      <section className="space-y-3">
        <h2 className="text-base font-semibold">Text</h2>
        {document.status === 'uploaded' ? (
          <p className="text-text-2">The text appears here after processing.</p>
        ) : (
          processing && (
            <PageReader
              document={document}
              version={`${document.status} ${processing.finished_at}`}
              hasProblems={
                extracted && processing.pages_unreadable + processing.pages_with_warnings > 0
              }
            />
          )
        )}
      </section>
      {asking === 'process' && (
        <ConfirmDialog
          title="Process again?"
          confirm="Process again"
          busy={action.isPending}
          onClose={() => setAsking(null)}
          onConfirm={() => run('process')}
        >
          <p>Questions cannot use this document until it is ready again.</p>
        </ConfirmDialog>
      )}
      {asking === 'delete' && (
        <DeleteDocumentDialog
          document={document}
          onClose={() => setAsking(null)}
          onDeleted={() =>
            void navigate(`/w/${document.workspace_id}/documents`, { replace: true })
          }
        />
      )}
    </Page>
  );
}
