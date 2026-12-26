import { useQueryClient } from '@tanstack/react-query';
import {
  CircleAlert,
  CircleCheck,
  FileText,
  RotateCw,
  Upload as UploadIcon,
  X,
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';

import { Button, IconButton } from '../../components/Button';
import { Progress } from '../../components/Progress';
import { focusMain } from '../../lib/focus';
import { fileSize } from '../../lib/format';
import { langOf } from '../../lib/language';
import { useUserId } from '../workspaces/api';
import { refreshDocuments } from './api';
import { isActive, uploads, useUploads, type Upload } from './uploads';

/** Uploads into one workspace; each file is processed right afterwards. */
export function useAddFiles(workspaceId: string) {
  const client = useQueryClient();
  const userId = useUserId();
  return useCallback(
    (files: Iterable<File>) =>
      uploads.add(workspaceId, files, () => void refreshDocuments(client, userId, workspaceId)),
    [client, userId, workspaceId],
  );
}

export function UploadButton({ workspaceId }: { workspaceId: string }) {
  const input = useRef<HTMLInputElement>(null);
  const add = useAddFiles(workspaceId);
  return (
    <>
      <Button variant="primary" onClick={() => input.current?.click()}>
        <UploadIcon aria-hidden className="size-4" />
        Upload PDF
      </Button>
      <input
        ref={input}
        type="file"
        accept="application/pdf,.pdf"
        multiple
        hidden
        aria-label="PDF files"
        onChange={(event) => {
          add(event.target.files ?? []);
          event.target.value = ''; // the same file can be chosen again
        }}
      />
    </>
  );
}

/** The whole window takes dropped files while this is shown. */
export function DropTarget({ workspaceId }: { workspaceId: string }) {
  const add = useAddFiles(workspaceId);
  const [over, setOver] = useState(false);

  useEffect(() => {
    const hasFiles = (event: DragEvent) => event.dataTransfer?.types.includes('Files');
    const onOver = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault(); // otherwise the browser would open the file
      setOver(true);
    };
    const onLeave = (event: DragEvent) => {
      if (!event.relatedTarget) setOver(false); // out of the window
    };
    const onDrop = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      setOver(false);
      add(event.dataTransfer?.files ?? []);
    };
    window.addEventListener('dragover', onOver);
    window.addEventListener('dragleave', onLeave);
    window.addEventListener('drop', onDrop);
    return () => {
      window.removeEventListener('dragover', onOver);
      window.removeEventListener('dragleave', onLeave);
      window.removeEventListener('drop', onDrop);
    };
  }, [add]);

  if (!over) return null;
  return (
    <div className="pointer-events-none fixed inset-4 z-20 flex items-center justify-center rounded-lg border-2 border-dashed border-accent-text bg-accent-subtle text-base font-semibold text-accent-text">
      Drop PDF files to upload them
    </div>
  );
}

/** Every file of this workspace that was added since the page was loaded. */
export function UploadList({ workspaceId }: { workspaceId: string }) {
  const items = useUploads().filter((u) => u.workspaceId === workspaceId);
  const active = items.filter(isActive).length;
  const failed = items.filter((u) => u.state === 'failed').length;
  const summary = active
    ? `Uploading: ${items.length - active} of ${items.length} finished`
    : `Uploads finished${failed ? `, ${failed} failed` : ''}`;
  const section = useRef<HTMLElement>(null);
  /** The pressed button disappears, and with the last file the whole list. */
  const keepFocus = (removed: number) =>
    removed < items.length ? section.current?.focus() : focusMain();
  return (
    <>
      {/* Always there, because a live region has to exist before its text changes. */}
      <p role="status" className="sr-only">
        {items.length > 0 && summary}
      </p>
      {items.length > 0 && (
        <section
          ref={section}
          tabIndex={-1}
          aria-label="Uploads"
          className="rounded-lg border border-border bg-surface"
        >
          <header className="flex items-center justify-between gap-2 border-b border-border py-1 pr-2 pl-4">
            <h2 className="font-semibold">Uploads</h2>
            <Button
              variant="ghost"
              disabled={active === items.length}
              onClick={() => {
                keepFocus(items.length - active);
                uploads.clearFinished(workspaceId);
              }}
            >
              Clear finished
            </Button>
          </header>
          <ul className="max-h-80 divide-y divide-border overflow-y-auto">
            {items.map((upload) => (
              <UploadRow
                key={upload.id}
                upload={upload}
                onRemove={() => {
                  keepFocus(1);
                  uploads.remove(upload.id);
                }}
              />
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

const STATE: Record<Upload['state'], string> = {
  waiting: 'Waiting',
  sending: 'Uploading',
  checking: 'Checking the file',
  done: 'Uploaded, processing started',
  failed: 'Not uploaded',
};

function UploadRow({ upload, onRemove }: { upload: Upload; onRemove: () => void }) {
  const { id, name, size, state, sent, problem, canRetry, documentId, workspaceId } = upload;
  const active = isActive(upload);
  const text =
    state === 'done' && problem
      ? `Uploaded. ${problem}`
      : state === 'failed'
        ? problem
        : state === 'sending'
          ? `${fileSize(sent)} of ${fileSize(size)}`
          : STATE[state];
  return (
    <li className="flex items-center gap-3 py-1.5 pr-2 pl-4">
      {state === 'failed' ? (
        <CircleAlert aria-hidden className="size-4 shrink-0 text-danger" />
      ) : state === 'done' ? (
        <CircleCheck aria-hidden className="size-4 shrink-0 text-success" />
      ) : (
        <FileText aria-hidden className="size-4 shrink-0 text-text-2" />
      )}
      <div className="min-w-0 flex-1 space-y-1">
        <p lang={langOf(name)} className="truncate font-medium" title={name}>
          {name}
        </p>
        {state === 'sending' && (
          <Progress label={`Upload of ${name}`} value={sent} max={Math.max(size, 1)} />
        )}
        <p className={state === 'failed' ? 'text-xs text-danger' : 'text-xs text-text-2'}>
          {text}{' '}
          {documentId && (
            <Link
              to={`/w/${workspaceId}/documents/${documentId}`}
              className="font-medium text-accent-text underline"
            >
              {state === 'failed' ? 'Open the existing document' : 'Open'}
            </Link>
          )}
        </p>
      </div>
      {state === 'failed' && canRetry && (
        <IconButton
          label={`Try again: ${name}`}
          icon={<RotateCw aria-hidden className="size-4" />}
          onClick={() => uploads.retry(id)}
        />
      )}
      <IconButton
        label={active ? `Cancel upload of ${name}` : `Dismiss ${name}`}
        icon={<X aria-hidden className="size-4" />}
        onClick={onRemove}
      />
    </li>
  );
}
