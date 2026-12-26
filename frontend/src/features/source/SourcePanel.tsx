import { AArrowDown, AArrowUp } from 'lucide-react';
import { useMemo, useState, type RefObject } from 'react';
import { Link } from 'react-router';

import { errorText } from '../../api/errorText';
import { Button, IconButton } from '../../components/Button';
import { ContextPanel } from '../../components/ContextPanel';
import { Evidence } from '../../components/Evidence';
import { Notice } from '../../components/Notice';
import { Skeleton } from '../../components/Skeleton';
import { pagesOf, type Citation } from '../ask/questions';
import { useDocument, usePageText, useProcessing, type Document } from '../documents/api';
import { PageView } from '../documents/PageView';
import { isGone } from '../workspaces/api';
import { highlightOf, type Highlight } from './highlight';

const SIZES = ['text-sm/5', 'text-base/6', 'text-lg/7'];

type Props = {
  citation: Citation;
  workspaceId: string;
  /** Index into the text sizes. Kept by the parent, so it stays for the next source. */
  size: number;
  onSize: (size: number) => void;
  onClose: () => void;
  returnFocus: RefObject<HTMLElement | null>;
};

/** The extracted page that an answer cites. Loaded with the user's own access. */
export function SourcePanel({ onClose, returnFocus, ...props }: Props) {
  return (
    <ContextPanel title={props.citation.document_name} onClose={onClose} returnFocus={returnFocus}>
      <div tabIndex={-1} className="space-y-4 outline-none">
        <Source {...props} />
      </div>
    </ContextPanel>
  );
}

type SourceProps = Omit<Props, 'onClose' | 'returnFocus'>;

function Source(props: SourceProps) {
  const { citation, workspaceId } = props;
  const found = useDocument(workspaceId, citation.document_id);
  return found.data && !isGone(found.error) ? (
    <CitedDocument {...props} document={found.data} />
  ) : (
    <Missing {...found} quote={citation.quote} />
  );
}

function CitedDocument({ document, ...props }: SourceProps & { document: Document }) {
  const processing = useProcessing(document, true);
  if (!processing.data) return <Missing {...processing} quote={props.citation.quote} />;
  const version = `${document.status} ${processing.data.finished_at}`; // as in DocumentPage
  return <CitedPages {...props} document={document} version={version} />;
}

type MissingProps = {
  error: unknown;
  refetch: () => unknown;
  isFetching: boolean;
  quote: string;
};

/** Still loading, failed, or gone. */
function Missing({ error, refetch, isFetching, quote }: MissingProps) {
  if (!error) return <Skeleton label="Loading source" lines={6} />;
  if (isGone(error)) {
    return (
      <>
        <Notice tone="warning" title="This document is not available any more">
          It was deleted, or you no longer have access to it.
        </Notice>
        <Quote>{quote}</Quote>
      </>
    );
  }
  return (
    <Notice
      tone="danger"
      title={errorText(error)}
      action={
        <Button busy={isFetching} onClick={() => void refetch()}>
          Try again
        </Button>
      }
    />
  );
}

const Quote = ({ children }: { children: string }) => (
  <div className="space-y-1.5">
    <p className="text-xs text-text-2">Quote in the answer</p>
    <Evidence>{children}</Evidence>
  </div>
);

const CHANGED =
  'This document was processed again after the answer. Its text may be different now.';
const NOTES: Record<Highlight['kind'], string> = {
  words: 'The quote is marked in the text.',
  cells: 'The quoted cells are marked in the table.',
  element: 'The marked part contains the quote. The exact words could not be marked.',
};

type PagesProps = SourceProps & { document: Document; version: string };

function CitedPages({ citation, workspaceId, size, onSize, document, version }: PagesProps) {
  const { element_id, page_start, page_end, quote } = citation;
  const total = document.page_count ?? 1;
  const [page, setPage] = useState(Math.min(page_start, total));
  const text = usePageText(document, version, page);
  const onCitedPage = page >= page_start && page <= page_end;
  const element = onCitedPage ? text.data?.elements.find((e) => e.id === element_id) : undefined;
  const highlight = useMemo(() => element && highlightOf(element, quote), [element, quote]);

  let note = '';
  if (page_start > total) note = CHANGED;
  else if (!onCitedPage) note = `The source is on ${pagesOf(citation)}.`;
  else if (highlight) note = NOTES[highlight.kind];
  // Every extraction gives its elements new ids.
  else if (text.data && element_id) note = CHANGED;
  else if (text.data) {
    note = `The source is on ${pagesOf(citation)}. Its exact place is not known, so nothing is marked.`;
  }
  const exact = highlight?.kind === 'words' || highlight?.kind === 'cells';

  return (
    <>
      {!onCitedPage && page_start <= total && (
        <Button
          onClick={(event) => {
            event.currentTarget.parentElement?.focus(); // the button disappears
            setPage(page_start);
          }}
        >
          Go to page {page_start}
        </Button>
      )}
      {text.data && onCitedPage && !exact && <Quote>{quote}</Quote>}
      <PageView
        page={page}
        total={total}
        onPage={setPage}
        text={text}
        cited={element && highlight && { elementId: element.id, highlight }}
        textClass={SIZES[size]}
        note={
          <p role="status" className="w-full py-1 pr-2">
            {note}
          </p>
        }
        tools={
          <div role="group" aria-label="Text size" className="flex">
            <IconButton
              label="Smaller text"
              disabled={size === 0}
              icon={<AArrowDown aria-hidden className="size-4" />}
              onClick={() => onSize(size - 1)}
            />
            <IconButton
              label="Larger text"
              disabled={size === SIZES.length - 1}
              icon={<AArrowUp aria-hidden className="size-4" />}
              onClick={() => onSize(size + 1)}
            />
          </div>
        }
      />
      <Link
        to={`/w/${workspaceId}/documents/${document.id}?page=${page}`}
        className="inline-block font-medium text-accent-text underline"
      >
        Open the document
      </Link>
    </>
  );
}
