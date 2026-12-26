import { useState } from 'react';

import { errorText } from '../../api/errorText';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { TextField } from '../../components/Field';
import { Notice } from '../../components/Notice';
import { Skeleton } from '../../components/Skeleton';
import { plain } from '../../lib/format';
import { useDocuments } from '../documents/api';
import type { Question } from './questions';

const MOST = 20; // of the API

type Props = {
  workspaceId: string;
  chosen: Question['documents'];
  onChoose: (documents: Question['documents']) => void;
  onClose: () => void;
};

export function ScopeDialog({ workspaceId, chosen, onChoose, onClose }: Props) {
  const { data, error, hasNextPage, isFetchingNextPage, fetchNextPage } = useDocuments(workspaceId);
  const [picked, setPicked] = useState(chosen ?? []);
  const [filter, setFilter] = useState('');
  const shown = data?.filter((d) => plain(d.display_name).includes(plain(filter)));

  function use(documents: Question['documents']) {
    onChoose(documents);
    onClose();
  }

  return (
    <Dialog
      title="Where to search"
      onClose={onClose}
      footer={
        <>
          <Button onClick={() => use(null)}>Search all documents</Button>
          <Button variant="primary" disabled={!picked.length} onClick={() => use(picked)}>
            Use selected ({picked.length})
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <TextField
          label={hasNextPage ? 'Filter loaded documents' : 'Filter documents'}
          type="search"
          value={filter}
          data-autofocus
          onChange={(event) => setFilter(event.target.value)}
        />
        <p role="status" className="text-xs text-text-2">
          {picked.length >= MOST ? `${MOST} is the most you can choose.` : `Up to ${MOST}.`}
        </p>
        {error && <Notice tone="danger" title={errorText(error)} />}
        {!data && !error && <Skeleton label="Loading documents" />}
        {shown && (
          <fieldset>
            <legend className="sr-only">Documents</legend>
            {shown.length === 0 && <p className="text-text-2">Nothing found.</p>}
            {shown.map(({ id, display_name: name, status }) => {
              const checked = picked.some((d) => d.id === id);
              const usable = status === 'completed';
              return (
                <label key={id} className="control-size flex items-center gap-3 py-1">
                  <input
                    type="checkbox"
                    className="size-4 shrink-0 accent-accent"
                    checked={checked}
                    disabled={!checked && (!usable || picked.length >= MOST)}
                    onChange={() =>
                      setPicked(
                        checked ? picked.filter((d) => d.id !== id) : [...picked, { id, name }],
                      )
                    }
                  />
                  <span className="min-w-0 wrap-anywhere">
                    {name}
                    {!usable && <span className="text-text-2"> (not ready)</span>}
                  </span>
                </label>
              );
            })}
          </fieldset>
        )}
        {hasNextPage && (
          <Button busy={isFetchingNextPage} onClick={() => void fetchNextPage()}>
            Load more
          </Button>
        )}
      </div>
    </Dialog>
  );
}
