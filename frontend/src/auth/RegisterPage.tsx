import { useMutation } from '@tanstack/react-query';
import type { FormEvent } from 'react';
import { Link, useLocation, useNavigate } from 'react-router';

import { duration, errorText } from '../api/errorText';
import { ApiError, send } from '../api/http';
import { Button } from '../components/Button';
import { TextField } from '../components/Field';
import { Notice } from '../components/Notice';
import { AuthLayout } from './AuthLayout';
import { session } from './session';
import { useWait } from './useWait';

const FIELD_OF_CODE: Record<string, string> = {
  invalid_email: 'email',
  email_unavailable: 'email',
  password_policy: 'password',
};

type Values = { email: string; password: string; workspaceName: string };

export function RegisterPage() {
  const { search } = useLocation();
  const navigate = useNavigate();
  const register = useMutation({
    mutationFn: async ({ email, password, workspaceName }: Values) => {
      await send('/auth/register', {
        method: 'POST',
        json: { email, password, workspace_name: workspaceName.trim() || null },
      });
      try {
        await session.login(email, password); // registering does not sign in
      } catch {
        // The account exists, so do not show the form again.
        void navigate(`/login${search}`, { state: { registered: true } });
      }
    },
  });
  const { error } = register;
  const wait = useWait(error);

  const field =
    error instanceof ApiError ? (FIELD_OF_CODE[error.code] ?? error.fields[0]) : undefined;
  const errorOf = (name: string) => (field === name ? errorText(error) : undefined);
  const known = ['email', 'password', 'workspace_name'].includes(field ?? '');

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    register.mutate({
      email: String(form.get('email')),
      password: String(form.get('password')),
      workspaceName: String(form.get('workspace_name')),
    });
  }

  return (
    <AuthLayout title="Create an account">
      {error && !known && <Notice tone="danger" title={errorText(error)} />}
      <form onSubmit={submit} className="space-y-4">
        <TextField
          label="Email"
          name="email"
          type="email"
          autoComplete="username"
          required
          maxLength={320}
          error={errorOf('email')}
        />
        <TextField
          label="Password"
          name="password"
          type="password"
          autoComplete="new-password"
          required
          minLength={12}
          maxLength={128}
          hint="At least 12 characters, without your email name. It cannot be reset yet, so keep it safe."
          error={errorOf('password')}
        />
        <TextField
          label="Workspace name (optional)"
          name="workspace_name"
          placeholder="My workspace"
          maxLength={100}
          error={errorOf('workspace_name')}
        />
        <Button
          type="submit"
          variant="primary"
          className="w-full"
          busy={register.isPending}
          disabled={wait > 0}
        >
          {wait > 0 ? `Wait ${duration(wait)}` : 'Create account'}
        </Button>
      </form>
      <p className="text-text-2">
        Already registered?{' '}
        <Link to={`/login${search}`} className="font-medium text-accent-text underline">
          Sign in
        </Link>
      </p>
    </AuthLayout>
  );
}
