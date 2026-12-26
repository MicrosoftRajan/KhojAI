import { useMutation } from '@tanstack/react-query';
import type { FormEvent } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router';

import { duration, errorText } from '../api/errorText';
import { Button } from '../components/Button';
import { TextField } from '../components/Field';
import { Notice } from '../components/Notice';
import { AuthLayout } from './AuthLayout';
import { session } from './session';
import { useWait } from './useWait';

export function LoginPage() {
  const [params] = useSearchParams();
  const { search, state } = useLocation();
  const login = useMutation({
    mutationFn: ({ email, password }: { email: string; password: string }) =>
      session.login(email, password),
  });
  const wait = useWait(login.error);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    login.mutate({ email: String(form.get('email')), password: String(form.get('password')) });
  }

  return (
    <AuthLayout title="Sign in">
      {login.error ? (
        <Notice tone="danger" title={errorText(login.error)} />
      ) : state?.registered ? (
        <Notice title="Your account was created. Sign in to continue." />
      ) : (
        params.has('ended') && <Notice title="Your session has ended. Sign in again." />
      )}
      <form onSubmit={submit} className="space-y-4">
        <TextField
          label="Email"
          name="email"
          type="email"
          autoComplete="username"
          required
          maxLength={320}
        />
        <TextField
          label="Password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
          maxLength={128}
        />
        <Button
          type="submit"
          variant="primary"
          className="w-full"
          busy={login.isPending}
          disabled={wait > 0}
        >
          {wait > 0 ? `Wait ${duration(wait)}` : 'Sign in'}
        </Button>
      </form>
      <p className="text-text-2">
        New to PatramIQ?{' '}
        <Link to={`/register${search}`} className="font-medium text-accent-text underline">
          Create an account
        </Link>
      </p>
    </AuthLayout>
  );
}
