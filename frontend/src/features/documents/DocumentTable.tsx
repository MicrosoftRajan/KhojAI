import { Trash2 } from 'lucide-react';
import { useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router';

import { IconButton } from '../../components/Button';
import { focusMain } from '../../lib/focus';
import { count, fileSize, when } from '../../lib/format';
import { langOf } from '../../lib/language';
import { TABLET, useMediaQuery } from '../../lib/useMediaQuery';
import type { Document } from './api';
import { DeleteDocumentDialog } from './DeleteDocumentDialog';
import { NextStepButton, StatusBadge, useStatus } from './DocumentStatus';

type Props = { label: string; documents: Document[]; canEdit: boolean };

const CELL = 'px-3 py-2 align-middle first:pl-4 last:pr-4';

/** Narrow screens show everything below the name. */
export function DocumentTable({ label, documents, canEdit }: Props) {
  const wide = useMediaQuery(TABLET);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface">
      <table className="w-full text-left">
        <caption className="sr-only">{label}</caption>
        <thead className="border-b border-border text-xs text-text-2">
          <tr>
            <th className={`${CELL} font-medium`}>Name</th>
            {wide && (
              <>
                <th className={`${CELL} font-medium`}>Status</th>
                <th className={`${CELL} text-right font-medium`}>Pages</th>
                <th className={`${CELL} text-right font-medium`}>Size</th>
                <th className={`${CELL} font-medium`}>Added</th>
              </>
            )}
            {canEdit && (
              <th className={CELL}>
                <span className="sr-only">Delete</span>
              </th>
            )}
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {documents.map((document) => (
            <Row key={document.id} document={document} canEdit={canEdit} wide={wide} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

type RowProps = { document: Document; canEdit: boolean; wide: boolean };

function Row({ document, canEdit, wide }: RowProps) {
  const status = useStatus(document);
  // Says it once when the work on a document ends. Every step in between would be too much.
  const [worked, setWorked] = useState(false);
  if (status.spin && !worked) setWorked(true);
  const ended = worked && ['success', 'warning', 'danger'].includes(status.tone ?? '');
  const [deleting, setDeleting] = useState(false);
  const row = useRef<HTMLTableRowElement>(null);
  // A deleted document takes its pressed button away. A layout effect, because it is cleaned up
  // while the row is still there.
  useLayoutEffect(() => {
    const element = row.current;
    return () => {
      if (element?.contains(window.document.activeElement)) focusMain();
    };
  }, []);
  const { display_name: name, page_count: pages, size_bytes, created_at } = document;
  const added = <time dateTime={created_at}>{when(created_at)}</time>;
  const state = (
    <span className="flex flex-wrap items-center gap-2">
      <StatusBadge status={status} />
      {canEdit && status.next && <NextStepButton document={document} next={status.next} />}
    </span>
  );
  return (
    <tr ref={row}>
      <td className={CELL}>
        <span role="status" className="sr-only">
          {ended && `${name}: ${status.label}`}
        </span>
        <Link
          to={`/w/${document.workspace_id}/documents/${document.id}`}
          lang={langOf(name)}
          className="touch-target font-medium wrap-anywhere hover:text-accent-text hover:underline"
        >
          {name}
        </Link>
        {!wide && (
          <>
            <p className="text-xs text-text-2">
              {pages !== null && `${count(pages, 'page')} · `}
              {fileSize(size_bytes)} · {added}
            </p>
            <div className="pt-1.5">{state}</div>
          </>
        )}
      </td>
      {wide && (
        <>
          <td className={CELL}>{state}</td>
          <td className={`${CELL} text-right tabular-nums`}>{pages ?? '–'}</td>
          <td className={`${CELL} text-right whitespace-nowrap tabular-nums`}>
            {fileSize(size_bytes)}
          </td>
          <td className={`${CELL} whitespace-nowrap`}>{added}</td>
        </>
      )}
      {canEdit && (
        <td className={`${CELL} w-px`}>
          <IconButton
            label={`Delete ${name}`}
            icon={<Trash2 aria-hidden className="size-4" />}
            onClick={() => setDeleting(true)}
          />
          {deleting && (
            <DeleteDocumentDialog document={document} onClose={() => setDeleting(false)} />
          )}
        </td>
      )}
    </tr>
  );
}
