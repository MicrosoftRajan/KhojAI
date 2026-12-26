import { Link } from 'react-router';

import { Badge } from '../../components/Badge';
import { Evidence } from '../../components/Evidence';
import { Notice } from '../../components/Notice';
import { count } from '../../lib/format';
import { langOf } from '../../lib/language';
import { useDocuments } from '../documents/api';
import { warningText } from '../documents/warnings';
import { langTag, pagesOf, type Answer, type Citation } from './questions';

type Props = {
  answer: Answer;
  workspaceId: string;
  /** The citation whose source is open. */
  openSource?: number;
  onOpenSource: (id: number, opener: HTMLElement) => void;
};

/** Any reply of the API. All of its text can come from an uploaded file: plain text only. */
export function AnswerView(props: Props) {
  const { answer, workspaceId } = props;
  return (
    <div className="space-y-6">
      {answer.abstained ? (
        <NoAnswer answer={answer} workspaceId={workspaceId} />
      ) : (
        <Answered {...props} />
      )}
      <NotSearched ids={answer.documents_not_searched} workspaceId={workspaceId} />
    </div>
  );
}

const HINTS: Record<string, string> = {
  not_indexed: 'A document can be used once its status is “Ready”.',
  no_results: 'Try other words, for example those that the document itself uses.',
  low_relevance: 'Try other words, for example those that the document itself uses.',
  insufficient_evidence: 'Similar passages were found, but none answers the question.',
  unverified: 'An answer was written, but it did not pass the checks against your documents.',
};

/** A normal result, not an error, and it must not look like one. */
function NoAnswer({ answer, workspaceId }: Pick<Props, 'answer' | 'workspaceId'>) {
  const hint = answer.reason ? HINTS[answer.reason] : undefined;
  return (
    <Notice title={<span lang={langTag(answer.language)}>{answer.answer}</span>}>
      {hint}{' '}
      {answer.reason === 'not_indexed' && (
        <Link to={`/w/${workspaceId}/documents`} className="font-medium text-accent-text underline">
          Go to documents
        </Link>
      )}
    </Notice>
  );
}

function Answered({ answer, openSource, onOpenSource }: Props) {
  const { segments, citations, conflict, incomplete } = answer;
  return (
    <>
      <section className="space-y-3 rounded-xl border border-border bg-surface p-4 shadow-card md:p-6">
        <Badge tone="active">AI answer</Badge>
        {conflict && (
          <Notice tone="warning" title="Your documents disagree">
            Compare the sources of the statements below.
          </Notice>
        )}
        {segments.map((segment, i) => (
          <p
            key={i}
            className={
              conflict
                ? 'prose-answer rounded-lg border border-border bg-surface p-4'
                : 'prose-answer'
            }
          >
            <span lang={langTag(answer.language)}>{segment.text}</span>
            {segment.citations.map((id) => {
              const citation = citations.find((c) => c.id === id);
              if (!citation) return null;
              return (
                <button
                  key={id}
                  type="button"
                  aria-label={`Source ${id}: ${citation.document_name}, ${pagesOf(citation)}`}
                  className="touch-target ml-1 inline-flex min-h-6 min-w-6 items-center justify-center rounded-sm bg-accent-subtle px-1 align-baseline text-xs font-medium text-accent-text hover:underline"
                  onClick={(event) => onOpenSource(id, event.currentTarget)}
                >
                  {id}
                </button>
              );
            })}
          </p>
        ))}
        {incomplete && (
          <Notice title="Parts of the answer were removed">
            They could not be checked against your documents, so this answer may be incomplete.
          </Notice>
        )}
      </section>
      <section className="space-y-3">
        <h2 className="text-base font-semibold">Sources</h2>
        <ol className="space-y-3">
          {citations.map((citation) => (
            <SourceCard
              key={citation.id}
              citation={citation}
              isOpen={citation.id === openSource}
              onOpen={(opener) => onOpenSource(citation.id, opener)}
            />
          ))}
        </ol>
      </section>
      <p className="text-xs text-text-2">
        AI can misread a source. Compare important statements with the quote. Answers are not saved.
      </p>
    </>
  );
}

type CardProps = { citation: Citation; isOpen: boolean; onOpen: (opener: HTMLElement) => void };

function SourceCard({ citation, isOpen, onOpen }: CardProps) {
  const { document_name, section, quote, page_warnings } = citation;
  return (
    <li
      aria-current={isOpen || undefined}
      className="space-y-2 rounded-xl border border-border bg-surface p-4 shadow-card aria-[current]:border-accent-text"
    >
      <p className="wrap-anywhere">
        <span className="text-text-2">[{citation.id}]</span>{' '}
        <button
          type="button"
          className="touch-target text-left font-medium text-accent-text hover:underline"
          onClick={(event) => onOpen(event.currentTarget)}
        >
          <span lang={langOf(document_name)}>{document_name}</span>, {pagesOf(citation)}
        </button>
      </p>
      {section.length > 0 && (
        <p className="text-xs wrap-anywhere text-text-2">{section.join(' › ')}</p>
      )}
      <Evidence>{quote}</Evidence>
      {/* Not "verified": the words are there, but nobody has checked what they prove. */}
      <p className="text-xs text-text-2">Quote found in source</p>
      {page_warnings.length > 0 && (
        <Notice tone="warning" title="The text of this page may be wrong">
          {page_warnings.map(warningText).join(' ')}
        </Notice>
      )}
    </li>
  );
}

const NAMED = 5;
const LISTED = 100; // the most the API names

function NotSearched({ ids, workspaceId }: { ids: string[]; workspaceId: string }) {
  const { data = [] } = useDocuments(workspaceId);
  if (!ids.length) return null;
  const names = data.filter((d) => ids.includes(d.id)).map((d) => d.display_name);
  const named = names.slice(0, NAMED);
  const others = ids.length - named.length;
  const total = `${ids.length >= LISTED ? 'At least ' : ''}${count(ids.length, 'document')}`;
  return (
    <Notice title={`${total} ${ids.length === 1 ? 'was' : 'were'} not searched`}>
      <p>Not ready yet, or without searchable text.</p>
      {named.length > 0 && (
        <p className="wrap-anywhere">
          {named.join(', ')}
          {others > 0 && ` and ${others} more`}
        </p>
      )}
    </Notice>
  );
}
