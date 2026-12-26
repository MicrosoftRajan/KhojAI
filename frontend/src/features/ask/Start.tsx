import { CalendarDays, FileSearch, Hash, Sparkles, type LucideIcon } from 'lucide-react';
import { Link } from 'react-router';

import { useDocuments } from '../documents/api';

const STARTERS = [
  { icon: CalendarDays, title: 'Find a date or deadline', text: 'When does…', start: 'When does ' },
  { icon: Hash, title: 'Look up a number', text: 'How many…', start: 'How many ' },
];

/** Puts the beginning of a question before what is already typed, instead of another beginning. */
export function startWith(start: string, text: string) {
  const used = STARTERS.find((s) => text.startsWith(s.start));
  return start + (used ? text.slice(used.start.length) : text.trimStart());
}

type Props = {
  workspaceId: string;
  onStart: (start: string) => void;
  onChooseDocuments: () => void;
};

/** Before the first question. The cards only fill in the field: asking costs money. */
export function Start({ workspaceId, onStart, onChooseDocuments }: Props) {
  const { data } = useDocuments(workspaceId);
  return (
    <div className="flex flex-1 flex-col justify-between gap-8">
      <div className="flex flex-col items-center gap-3 text-center md:pt-6">
        <span className="mb-3 flex size-16 items-center justify-center rounded-xl bg-tile text-on-tile shadow-card md:size-20">
          <Sparkles aria-hidden className="size-8 md:size-10" />
        </span>
        <p className="text-xl font-semibold tracking-tight md:text-2xl">
          <span className="block text-text-2">Hi there</span>
          <span className="block">Ask about your documents</span>
        </p>
        <p className="max-w-md text-base text-text-2">
          In English, Hindi or Hinglish. Every answer shows the words it is based on.
        </p>
        {data?.length === 0 && (
          <p className="text-text-2">
            This workspace has no documents yet.{' '}
            <Link
              to={`/w/${workspaceId}/documents`}
              className="font-medium text-accent-text underline"
            >
              Go to documents
            </Link>
          </p>
        )}
      </div>
      {!!data?.length && (
        <div className="grid gap-3 sm:grid-cols-3 sm:gap-4">
          {STARTERS.map(({ start, ...card }) => (
            <Card key={start} {...card} onClick={() => onStart(start)} />
          ))}
          <Card
            icon={FileSearch}
            title="Choose documents"
            text="Search only in those"
            onClick={onChooseDocuments}
          />
        </div>
      )}
    </div>
  );
}

type CardProps = { icon: LucideIcon; title: string; text: string; onClick: () => void };

function Card({ icon: Icon, title, text, onClick }: CardProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="flex items-center gap-4 rounded-xl border border-border bg-surface p-3 text-left shadow-card transition-colors duration-150 hover:border-control sm:flex-col sm:items-start sm:p-5"
    >
      <span className="flex size-11 shrink-0 items-center justify-center rounded-lg bg-tile text-on-tile">
        <Icon aria-hidden className="size-5" />
      </span>
      <span className="min-w-0 space-y-1">
        <span className="block text-base font-medium">{title}</span>
        <span className="block text-xs text-text-2">{text}</span>
      </span>
    </button>
  );
}
