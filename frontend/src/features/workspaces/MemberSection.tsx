import { UserMinus } from 'lucide-react';
import { useRef, useState, type FormEvent } from 'react';

import { errorText } from '../../api/errorText';
import { Badge } from '../../components/Badge';
import { Button, IconButton } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Select, SelectField, TextField } from '../../components/Field';
import { Notice } from '../../components/Notice';
import { Skeleton } from '../../components/Skeleton';
import { useToast } from '../../components/toast';
import {
  ROLES,
  useChangeMembers,
  useMembers,
  useUserId,
  type Member,
  type Role,
  type Workspace,
} from './api';

const ROLE_TEXT: Record<Role, string> = {
  viewer: 'Viewer: reads documents and asks questions',
  editor: 'Editor: also uploads and deletes documents',
  owner: 'Owner: also manages members',
};

export function MemberSection({ workspace }: { workspace: Workspace }) {
  const { data: members, error, refetch, isFetching } = useMembers(workspace.id);
  const isOwner = workspace.role === 'owner';
  return (
    <section className="space-y-4 border-t border-border pt-6">
      <h2 className="text-base font-semibold">Members</h2>
      {isOwner && <AddMemberForm workspaceId={workspace.id} />}
      {error ? (
        <Notice
          tone="danger"
          title={errorText(error)}
          action={
            <Button busy={isFetching} onClick={() => void refetch()}>
              Try again
            </Button>
          }
        />
      ) : members ? (
        <ul className="divide-y divide-border rounded-lg border border-border bg-surface">
          {members.map((member) => (
            <MemberRow
              key={member.user_id}
              member={member}
              workspaceId={workspace.id}
              canManage={isOwner}
            />
          ))}
        </ul>
      ) : (
        <Skeleton label="Loading members" />
      )}
    </section>
  );
}

function AddMemberForm({ workspaceId }: { workspaceId: string }) {
  const change = useChangeMembers(workspaceId);
  const toast = useToast();
  const form = useRef<HTMLFormElement>(null);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const email = String(data.get('email'));
    const role = ROLES.find((r) => r === data.get('role')) ?? 'viewer';
    change.mutate(
      { kind: 'add', email, role },
      {
        onSuccess: () => {
          form.current?.reset();
          toast('Member added');
        },
      },
    );
  }

  return (
    <form ref={form} onSubmit={submit} className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <TextField
          label="Email"
          name="email"
          type="email"
          autoComplete="off"
          required
          maxLength={320}
          hint="The person needs a PatramIQ account already."
          error={change.error ? errorText(change.error) : undefined}
        />
        <SelectField label="Role" name="role" defaultValue="viewer">
          {ROLES.map((role) => (
            <option key={role} value={role}>
              {ROLE_TEXT[role]}
            </option>
          ))}
        </SelectField>
      </div>
      <Button type="submit" busy={change.isPending}>
        Add member
      </Button>
    </form>
  );
}

type RowProps = { member: Member; workspaceId: string; canManage: boolean };

function MemberRow({ member, workspaceId, canManage }: RowProps) {
  const isSelf = member.user_id === useUserId();
  const change = useChangeMembers(workspaceId);
  const toast = useToast();
  const [removing, setRemoving] = useState(false);
  const onError = (error: Error) => toast(errorText(error), 'danger');
  const editable = canManage && !isSelf; // nobody changes their own role

  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
      <span className="min-w-0 flex-1 basis-48 wrap-anywhere">
        {member.email}
        {isSelf && <span className="text-text-2"> (you)</span>}
      </span>
      {editable ? (
        <div className="flex items-center gap-2">
          <Select
            aria-label={`Role of ${member.email}`}
            value={member.role}
            disabled={change.isPending}
            onChange={(event) => {
              const role = ROLES.find((r) => r === event.target.value);
              if (!role) return;
              change.mutate(
                { kind: 'role', userId: member.user_id, role },
                { onError, onSuccess: () => toast('Role changed') },
              );
            }}
          >
            {ROLES.map((role) => (
              <option key={role} value={role}>
                {role[0]!.toUpperCase() + role.slice(1)}
              </option>
            ))}
          </Select>
          <IconButton
            label={`Remove ${member.email}`}
            icon={<UserMinus aria-hidden className="size-4" />}
            onClick={() => setRemoving(true)}
          />
        </div>
      ) : (
        <Badge>{member.role[0]!.toUpperCase() + member.role.slice(1)}</Badge>
      )}
      {removing && (
        <Dialog
          title="Remove member?"
          onClose={() => setRemoving(false)}
          footer={
            <>
              <Button onClick={() => setRemoving(false)}>Cancel</Button>
              <Button
                variant="danger"
                busy={change.isPending}
                onClick={() =>
                  change.mutate(
                    { kind: 'remove', userId: member.user_id },
                    {
                      onError,
                      onSuccess: () => toast('Member removed'),
                      onSettled: () => setRemoving(false),
                    },
                  )
                }
              >
                Remove
              </Button>
            </>
          }
        >
          <p className="wrap-anywhere">{member.email} loses access at once.</p>
        </Dialog>
      )}
    </li>
  );
}
