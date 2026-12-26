import clsx from 'clsx';
import { ArrowUpRight, Languages, Paperclip } from 'lucide-react';
import { useId, type FormEvent, type KeyboardEvent, type RefObject } from 'react';

import { count } from '../../lib/format';
import { LANGUAGES, lengthOf, MAX_LENGTH, type Language, type Question } from './questions';

const LANGUAGE_TEXT: Record<Language, string> = {
  auto: 'Same as the question',
  en: 'English',
  hi: 'हिन्दी',
  hinglish: 'Hinglish',
};
const COUNT_FROM = 800;

type Props = {
  input: RefObject<HTMLTextAreaElement | null>;
  text: string;
  onText: (text: string) => void;
  language: Language;
  onLanguage: (language: Language) => void;
  documents: Question['documents'];
  onChooseDocuments: () => void;
  canAsk: boolean;
  onSubmit: () => void;
};

/** The question field. The two round buttons show only an icon, so the line below says in words
 * what is chosen. */
export function Composer(props: Props) {
  const { input, text, onText, language, onLanguage, documents, onChooseDocuments } = props;
  const { canAsk, onSubmit } = props;
  const id = useId();
  const length = lengthOf(text);
  const tooLong = length > MAX_LENGTH;
  const scope = documents ? count(documents.length, 'document') : 'All documents';

  function submit(event: FormEvent) {
    event.preventDefault();
    onSubmit();
  }

  function onKeyDown(event: KeyboardEvent) {
    // While a Hindi keyboard composes a word, Enter only accepts that word.
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    onSubmit();
  }

  return (
    <form onSubmit={submit} className="shrink-0">
      <div className="mx-auto w-full max-w-3xl space-y-2 px-4 pt-2 pb-4 md:px-8">
        <div className="flex items-end gap-2 sm:gap-3">
          <span
            title={`Answer in: ${LANGUAGE_TEXT[language]}`}
            className="relative flex size-13 shrink-0 items-center justify-center rounded-full border border-transparent bg-tile text-on-tile shadow-card outline-offset-2 outline-accent-text has-focus-visible:outline-2"
          >
            <Languages aria-hidden className="size-5" />
            {/* The browser's own select, unseen on top of the icon: the native picker on phones. */}
            <select
              aria-label="Answer in"
              value={language}
              onChange={(event) =>
                onLanguage(LANGUAGES.find((l) => l === event.target.value) ?? 'auto')
              }
              className="control-text absolute inset-0 size-full cursor-pointer appearance-none bg-surface text-text opacity-0"
            >
              {LANGUAGES.map((l) => (
                <option key={l} value={l} lang={l === 'hi' ? 'hi' : undefined}>
                  {LANGUAGE_TEXT[l]}
                </option>
              ))}
            </select>
          </span>
          <div
            className={clsx(
              'relative flex min-w-0 flex-1 items-end gap-1 rounded-2xl border bg-surface p-[3px] shadow-card outline-accent-text has-[textarea:focus-visible]:outline-2',
              tooLong ? 'border-danger' : 'border-border',
            )}
          >
            <button
              type="button"
              title={`Search in: ${scope}`}
              aria-label={`Search in ${scope}`}
              onClick={onChooseDocuments}
              className="flex size-11 shrink-0 items-center justify-center rounded-full bg-muted text-text-2 transition-colors duration-150 hover:text-text"
            >
              <Paperclip aria-hidden className="size-4" />
            </button>
            <label htmlFor={id} className="sr-only">
              Question
            </label>
            <textarea
              ref={input}
              id={id}
              rows={1}
              value={text}
              placeholder="Ask anything…"
              aria-invalid={tooLong || undefined}
              aria-describedby={clsx(`${id}-scope`, tooLong && `${id}-error`)}
              onChange={(event) => onText(event.target.value)}
              onKeyDown={onKeyDown}
              className="control-text max-h-40 min-h-11 min-w-0 flex-1 resize-none bg-transparent px-2 py-3 text-text outline-none field-sizing-content placeholder:text-text-2"
            />
            <button
              type="submit"
              aria-disabled={!canAsk || undefined}
              onClick={(event) => {
                if (!canAsk) event.preventDefault(); // stays focusable, as every other button
              }}
              className="flex h-11 shrink-0 items-center gap-1.5 rounded-full border border-transparent bg-send px-4 font-medium text-on-send transition-colors duration-150 not-aria-disabled:hover:bg-send-hover aria-disabled:opacity-60 sm:px-5"
            >
              Ask
              <ArrowUpRight aria-hidden className="size-4" />
            </button>
          </div>
        </div>
        {tooLong && (
          <p
            id={`${id}-error`}
            role="alert"
            className="text-center text-xs font-medium text-danger"
          >
            The question is too long. Please shorten it.
          </p>
        )}
        <p
          id={`${id}-scope`}
          className="flex flex-wrap justify-center gap-x-4 gap-y-1 text-xs text-text-2"
        >
          <span>Searching: {scope}</span>
          <span>
            Answer:{' '}
            <span lang={language === 'hi' ? 'hi' : undefined}>{LANGUAGE_TEXT[language]}</span>
          </span>
          {length >= COUNT_FROM && (
            <span>
              {length} of {MAX_LENGTH} characters
            </span>
          )}
        </p>
      </div>
    </form>
  );
}
