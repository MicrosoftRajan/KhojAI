import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { useLocation, useNavigate, useSearchParams } from 'react-router';

import { duration } from '../../api/errorText';
import { ApiError } from '../../api/http';
import { useWait } from '../../auth/useWait';
import { Button } from '../../components/Button';
import { Notice } from '../../components/Notice';
import { Skeleton } from '../../components/Skeleton';
import { langOf } from '../../lib/language';
import { TOUCH } from '../../lib/useMediaQuery';
import { SourcePanel } from '../source/SourcePanel';
import { useUserId } from '../workspaces/api';
import { useCurrentWorkspace } from '../workspaces/context';
import { AnswerView } from './AnswerView';
import { Composer } from './Composer';
import { failureOf } from './failure';
import {
  lengthOf,
  MAX_LENGTH,
  questions,
  useAsked,
  type Asked,
  type Language,
  type Question,
} from './questions';
import { ScopeDialog } from './ScopeDialog';
import { Start, startWith } from './Start';

export function AskPage() {
  const { id } = useCurrentWorkspace();
  return <Ask key={id} workspaceId={id} />;
}

function Ask({ workspaceId }: { workspaceId: string }) {
  const asked = useAsked(workspaceId);
  const [text, setText] = useState('');
  const [language, setLanguage] = useState<Language>(asked?.question.language ?? 'auto');
  const [documents, setDocuments] = useState(asked?.question.documents ?? null);
  const [choosing, setChoosing] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const result = useRef<HTMLDivElement>(null);
  const asking = asked?.state === 'asking';
  // Only the number of the source is in the address, so that "back" closes the panel.
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const opener = useRef<HTMLElement>(null);
  const [size, setSize] = useState(0);
  const source =
    asked?.state === 'answered'
      ? asked.answer.citations.find((c) => String(c.id) === params.get('source'))
      : undefined;
  const length = lengthOf(text);
  const canAsk = !asking && length > 0 && length <= MAX_LENGTH;

  function ask(question: Question) {
    result.current?.scrollTo(0, 0);
    result.current?.parentElement?.scrollTo(0, 0); // on very low screens, this one scrolls
    if (params.has('source')) setParams({}, { replace: true }); // it belongs to the old answer
    void questions.ask(workspaceId, question);
  }

  function retry(question: Question) {
    ask(question);
    result.current?.focus(); // the button disappears
  }

  function openSource(id: number, button: HTMLElement) {
    opener.current = button;
    // One step back closes the panel, however many sources were opened.
    setParams({ source: String(id) }, { replace: !!source, state: { opened: true } });
  }

  function closeSource() {
    if (location.state?.opened) void navigate(-1);
    else setParams({}, { replace: true });
  }

  function submit() {
    if (!canAsk) return;
    ask({ text, language, documents });
    setText('');
    // Closes the keyboard of a phone, which covers the answer.
    if (window.matchMedia(TOUCH).matches) input.current?.blur();
  }

  function startQuestion(start: string) {
    flushSync(() => setText(startWith(start, text)));
    const end = input.current?.value.length ?? 0;
    input.current?.focus();
    input.current?.setSelectionRange(end, end);
  }

  function cancel() {
    if (asked && !text) setText(asked.question.text);
    questions.cancel(workspaceId);
    input.current?.focus();
  }

  return (
    // The question field stays in view, except on very low screens.
    <div className="flex h-full">
      <div className="flex min-w-0 flex-1 flex-col [@media(max-height:36rem)]:overflow-y-auto">
        <div
          ref={result}
          role="region"
          aria-label="Answer"
          tabIndex={0}
          className="min-h-0 flex-1 overflow-y-auto [@media(max-height:36rem)]:flex-none"
        >
          <div className="relative mx-auto flex min-h-full w-full max-w-3xl flex-col px-4 py-6 md:px-8">
            <title>Ask · PatramIQ</title>
            <h1 className="sr-only">Ask</h1>
            <p role="status" className="sr-only">
              {announcement(asked)}
            </p>
            {asked ? (
              <Result
                asked={asked}
                workspaceId={workspaceId}
                onCancel={cancel}
                onRetry={retry}
                openSource={source?.id}
                onOpenSource={openSource}
              />
            ) : (
              <Start
                workspaceId={workspaceId}
                onStart={startQuestion}
                onChooseDocuments={() => setChoosing(true)}
              />
            )}
          </div>
        </div>
        <Composer
          input={input}
          text={text}
          onText={setText}
          language={language}
          onLanguage={setLanguage}
          documents={documents}
          onChooseDocuments={() => setChoosing(true)}
          canAsk={canAsk}
          onSubmit={submit}
        />
      </div>
      {source && (
        <SourcePanel
          key={location.key} // every click on a citation starts at its page, with the focus there
          citation={source}
          workspaceId={workspaceId}
          size={size}
          onSize={setSize}
          onClose={closeSource}
          returnFocus={opener}
        />
      )}
      {choosing && (
        <ScopeDialog
          workspaceId={workspaceId}
          chosen={documents}
          onChoose={setDocuments}
          onClose={() => setChoosing(false)}
        />
      )}
    </div>
  );
}

function announcement(asked: Asked | undefined): string {
  if (asked?.state === 'asking') return 'Looking for an answer';
  if (asked?.state !== 'answered') return ''; // a failure is an alert already
  return asked.answer.abstained ? 'No answer in your documents' : 'The answer is ready';
}

type ResultProps = {
  asked: Asked;
  workspaceId: string;
  onCancel: () => void;
  onRetry: (question: Question) => void;
  openSource?: number;
  onOpenSource: (id: number, opener: HTMLElement) => void;
};

function Result({ asked, workspaceId, onCancel, onRetry, openSource, onOpenSource }: ResultProps) {
  const { question } = asked;
  return (
    <article className="space-y-6">
      <header className="ml-auto w-fit max-w-[85%] space-y-1 rounded-xl border border-border bg-surface px-4 py-3 shadow-card">
        <h2
          lang={langOf(question.text)}
          className="text-base font-semibold wrap-anywhere whitespace-pre-wrap"
        >
          {question.text.trim()}
        </h2>
        {question.documents && (
          <p className="text-xs wrap-anywhere text-text-2">
            Searched only: {question.documents.map((d) => d.name).join(', ')}
          </p>
        )}
      </header>
      {asked.state === 'asking' && <Waiting since={asked.startedAt} onCancel={onCancel} />}
      {asked.state === 'failed' && (
        <Failed
          error={asked.error}
          chosenDocuments={!!question.documents}
          workspaceId={workspaceId}
          onRetry={() => onRetry(question)}
        />
      )}
      {asked.state === 'answered' && (
        <AnswerView
          answer={asked.answer}
          workspaceId={workspaceId}
          openSource={openSource}
          onOpenSource={onOpenSource}
        />
      )}
    </article>
  );
}

/** No invented steps: the API does not report any. */
function Waiting({ since, onCancel }: { since: number; onCancel: () => void }) {
  const [now, setNow] = useState(since);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.round((now - since) / 1000));
  return (
    <div className="max-w-prose space-y-4">
      <Skeleton label="Looking for an answer" lines={4} />
      <div className="flex items-center gap-3">
        <Button onClick={onCancel}>Cancel</Button>
        <span className="text-text-2 tabular-nums">{seconds} s</span>
      </div>
    </div>
  );
}

type FailedProps = {
  error: unknown;
  chosenDocuments: boolean;
  workspaceId: string;
  onRetry: () => void;
};

function Failed({ error, chosenDocuments, workspaceId, onRetry }: FailedProps) {
  const { title, text, canRetry } = failureOf(error, chosenDocuments);
  const wait = useWait(error);
  const client = useQueryClient();
  const userId = useUserId();
  const lost = error instanceof ApiError && error.status === 404;
  useEffect(() => {
    // Shows what is still there: the documents, or that the workspace is gone.
    if (lost) void client.invalidateQueries({ queryKey: [userId, workspaceId] });
  }, [lost, client, userId, workspaceId]);
  return (
    <Notice
      tone="danger"
      title={title}
      action={
        canRetry && (
          <Button disabled={wait > 0} onClick={onRetry}>
            {wait > 0 ? `Wait ${duration(wait)}` : 'Try again'}
          </Button>
        )
      }
    >
      {text}
    </Notice>
  );
}
