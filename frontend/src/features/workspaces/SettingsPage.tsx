import { useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router';

import { errorText } from '../../api/errorText';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { TextField } from '../../components/Field';
import { Page } from '../../components/Page';
import { useToast } from '../../components/toast';
import { useLeaveWorkspace, useRenameWorkspace, type Workspace } from './api';
import { useCurrentWorkspace } from './context';
import { MemberSection } from './MemberSection';

/** What the role does not allow is not offered. The backend checks it in any case. */
export function SettingsPage() {
  const workspace = useCurrentWorkspace();
  return (
    <Page title="Settings">
      {workspace.role === 'owner' ? (
        <RenameForm key={workspace.id} workspace={workspace} />
      ) : (
        <p className="text-text-2">
          Your role is {workspace.role}. Only owners can change this workspace.
        </p>
      )}
      <MemberSection key={`members-${workspace.id}`} workspace={workspace} />
      <LeaveSection workspace={workspace} />
    </Page>
  );
}

function RenameForm({ workspace }: { workspace: Workspace }) {
  const rename = useRenameWorkspace(workspace.id);
  const toast = useToast();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get('name'));
    rename.mutate(name, { onSuccess: () => toast('Workspace renamed') });
  }

  return (
    <form onSubmit={submit} className="max-w-md space-y-3">
      <TextField
        label="Workspace name"
        name="name"
        defaultValue={workspace.name}
        required
        maxLength={100}
        error={rename.error ? errorText(rename.error) : undefined}
      />
      <Button type="submit" busy={rename.isPending}>
        Save name
      </Button>
    </form>
  );
}

function LeaveSection({ workspace }: { workspace: Workspace }) {
  const [confirming, setConfirming] = useState(false);
  const leave = useLeaveWorkspace(workspace.id);
  const navigate = useNavigate();
  const toast = useToast();

  function confirm() {
    leave.mutate(undefined, {
      onSuccess: () => void navigate('/', { replace: true }),
      onError: (error) => {
        setConfirming(false);
        toast(errorText(error), 'danger');
      },
    });
  }

  return (
    <section className="space-y-3 border-t border-border pt-6">
      <h2 className="text-base font-semibold">Leave workspace</h2>
      <p className="text-text-2">
        You lose access to its documents. A workspace must keep at least one owner.
      </p>
      <Button variant="danger" onClick={() => setConfirming(true)}>
        Leave workspace
      </Button>
      {confirming && (
        <Dialog
          title="Leave workspace?"
          onClose={() => setConfirming(false)}
          footer={
            <>
              <Button onClick={() => setConfirming(false)}>Cancel</Button>
              <Button variant="danger" busy={leave.isPending} onClick={confirm}>
                Leave
              </Button>
            </>
          }
        >
          <p className="wrap-anywhere">
            You will lose access to “{workspace.name}” until an owner adds you again.
          </p>
        </Dialog>
      )}
    </section>
  );
}
