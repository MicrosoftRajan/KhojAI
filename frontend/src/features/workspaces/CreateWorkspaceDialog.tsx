import { useId, type FormEvent, type RefObject } from 'react';
import { useNavigate } from 'react-router';

import { errorText } from '../../api/errorText';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { TextField } from '../../components/Field';
import { useCreateWorkspace } from './api';

type Props = { onClose: () => void; returnFocus?: RefObject<HTMLElement | null> };

export function CreateWorkspaceDialog({ onClose, returnFocus }: Props) {
  const create = useCreateWorkspace();
  const navigate = useNavigate();
  const formId = useId();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get('name'));
    create.mutate(name, {
      onSuccess: (workspace) => {
        onClose();
        void navigate(`/w/${workspace.id}`);
      },
    });
  }

  return (
    <Dialog
      title="Create workspace"
      onClose={onClose}
      returnFocus={returnFocus}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" form={formId} variant="primary" busy={create.isPending}>
            Create
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit}>
        <TextField
          label="Name"
          name="name"
          required
          maxLength={100}
          data-autofocus
          hint="Documents and members belong to one workspace."
          error={create.error ? errorText(create.error) : undefined}
        />
      </form>
    </Dialog>
  );
}
