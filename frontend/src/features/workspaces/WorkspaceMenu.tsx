import { ChevronsUpDown, Plus } from 'lucide-react';
import { useRef, useState } from 'react';
import { useNavigate } from 'react-router';

import { errorText } from '../../api/errorText';
import { Button } from '../../components/Button';
import { Menu, MenuChoices, MenuItem, MenuLabel, MenuSeparator } from '../../components/Menu';
import { useWorkspaces, type Workspace } from './api';
import { CreateWorkspaceDialog } from './CreateWorkspaceDialog';

export function WorkspaceMenu({ current }: { current: Workspace }) {
  const navigate = useNavigate();
  const { data = [], error, hasNextPage, isFetchingNextPage, fetchNextPage } = useWorkspaces();
  const [creating, setCreating] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  // The current one may be on a page that is not loaded yet.
  const all = data.some((w) => w.id === current.id) ? data : [current, ...data];

  return (
    <>
      <Menu
        trigger={
          <Button
            ref={trigger}
            variant="ghost"
            className="max-w-full"
            aria-label={`Workspace: ${current.name}`}
          >
            <span className="truncate">{current.name}</span>
            <ChevronsUpDown aria-hidden className="size-4 shrink-0 text-text-2" />
          </Button>
        }
      >
        <MenuLabel>Workspaces</MenuLabel>
        <MenuChoices
          label="Workspaces"
          value={current.id}
          choices={all.map((w) => ({ value: w.id, label: w.name }))}
          onChange={(id) => void navigate(`/w/${id}`)}
        />
        {error && <MenuLabel>{errorText(error)}</MenuLabel>}
        {hasNextPage && (
          <MenuItem
            disabled={isFetchingNextPage}
            onSelect={(event) => {
              event.preventDefault(); // stay open
              void fetchNextPage();
            }}
          >
            Load more
          </MenuItem>
        )}
        <MenuSeparator />
        <MenuItem onSelect={() => setCreating(true)}>
          <Plus aria-hidden className="size-4" />
          Create workspace
        </MenuItem>
      </Menu>
      {creating && (
        <CreateWorkspaceDialog onClose={() => setCreating(false)} returnFocus={trigger} />
      )}
    </>
  );
}
