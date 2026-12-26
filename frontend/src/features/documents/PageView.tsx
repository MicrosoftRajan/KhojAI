import type { UseQueryResult } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import type { ReactNode } from 'react';

import { errorText } from '../../api/errorText';
import { ApiError } from '../../api/http';
import { Button, IconButton } from '../../components/Button';
import { Notice } from '../../components/Notice';
import { Skeleton } from '../../components/Skeleton';
import type { Highlight } from '../source/highlight';
import type { PageText } from './api';
import { ElementView } from './ElementView';
import { warningText } from './warnings';

type Props = {
  page: number;
  total: number;
  onPage: (page: number) => void;
  text: UseQueryResult<PageText>;
  /** The part of the page that an answer cites. */
  cited?: { elementId: string; highlight: Highlight };
  tools?: ReactNode;
  /** Stays in view together with the page number. */
  note?: ReactNode;
  textClass?: string;
};

/** The extracted text of one page. */
export function PageView({ page, total, onPage, text, cited, tools, note, textClass }: Props) {
  const { data, error, refetch, isFetching } = text;
  if (error instanceof ApiError && error.code === 'not_processed') {
    return <p className="text-text-2">There is no extracted text yet.</p>;
  }
  return (
    <div className="rounded-lg border border-border bg-surface">
      {/* That this is not the original must stay visible while the text scrolls. */}
      <header
        className={`sticky z-10 flex flex-wrap items-center justify-between gap-x-2 rounded-t-lg border-b border-border bg-surface py-1.5 pr-2 pl-4 ${note === undefined ? 'top-0' : '-top-4'}`}
      >
        <p className="text-xs font-medium text-text-2">Extracted text, not the original page</p>
        <div className="ml-auto flex flex-wrap items-center justify-end">
          {tools}
          <nav aria-label="Pages" className="flex items-center gap-1">
            <IconButton
              label="Previous page"
              disabled={page <= 1}
              icon={<ChevronLeft aria-hidden className="size-4" />}
              onClick={() => onPage(page - 1)}
            />
            <span role="status" className="tabular-nums">
              Page {page} of {total}
            </span>
            <IconButton
              label="Next page"
              disabled={page >= total}
              icon={<ChevronRight aria-hidden className="size-4" />}
              onClick={() => onPage(page + 1)}
            />
          </nav>
        </div>
        {note}
      </header>
      <div className={`space-y-4 p-4 ${textClass ?? ''}`}>
        {data?.warnings.map((warning) => (
          <Notice key={warning} tone="warning" title={warningText(warning)} />
        ))}
        {data?.status === 'unreadable' && (
          <Notice tone="warning" title="This page could not be read" />
        )}
        {data?.elements.map((element) => (
          <ElementView
            key={element.id}
            element={element}
            highlight={element.id === cited?.elementId ? cited.highlight : undefined}
          />
        ))}
        {data?.status === 'completed' && data.elements.length === 0 && (
          <p className="text-text-2">There is no text on this page.</p>
        )}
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
        {!data && !error && <Skeleton label={`Loading page ${page}`} lines={6} />}
      </div>
    </div>
  );
}
