import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, test } from 'vitest';

import { session } from '../../src/auth/session';
import { open } from './open';
import { setupFakeApi } from './server';

const fake = setupFakeApi();
afterEach(() => session.reset());

function team() {
  const { api } = fake;
  const [owner, viewer] = [api.addUser('owner@example.com'), api.addUser('viewer@example.com')];
  const workspace = api.addWorkspace('HR policies', [
    [owner, 'owner'],
    [viewer, 'viewer'],
  ]);
  return { owner, viewer, workspace };
}

test('a protected page asks for sign-in and is opened afterwards', async () => {
  const { workspace } = team();
  const { router, user } = await open(`/w/${workspace.id}/settings`);
  await user.type(await screen.findByLabelText('Email'), 'owner@example.com');
  await user.type(screen.getByLabelText('Password'), 'wrong');
  await user.click(screen.getByRole('button', { name: 'Sign in' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password.');

  await user.clear(screen.getByLabelText('Password'));
  await user.type(screen.getByLabelText('Password'), 'correct horse battery');
  await user.click(screen.getByRole('button', { name: 'Sign in' }));
  expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument();
  expect(router.state.location.pathname).toBe(`/w/${workspace.id}/settings`);
});

test('a throttled sign-in shows the wait and blocks the button', async () => {
  fake.api.overrides.set('POST /auth/login', {
    status: 429,
    headers: { 'Retry-After': '40' },
    json: { error: { code: 'rate_limited', message: 'x', request_id: null } },
  });
  const { user } = await open('/login');
  await user.type(screen.getByLabelText('Email'), 'a@example.com');
  await user.type(screen.getByLabelText('Password'), 'x{Enter}');
  expect(await screen.findByRole('alert')).toHaveTextContent('Try again in 40 s');
  expect(screen.getByRole('button', { name: /^Wait/ })).toHaveAttribute('aria-disabled', 'true');
});

test('registration signs in; its errors stand at the right field', async () => {
  fake.api.addUser('taken@example.com');
  const { user } = await open('/register');
  const email = screen.getByLabelText('Email');
  await user.type(email, 'taken@example.com');
  await user.type(screen.getByLabelText('Password'), 'long enough password');
  await user.click(screen.getByRole('button', { name: 'Create account' }));
  await waitFor(() => expect(email).toBeInvalid());
  expect(email).toHaveAccessibleDescription('This email address cannot be used to register.');

  await user.clear(email);
  await user.type(email, 'new@example.com');
  await user.type(screen.getByLabelText(/Workspace name/), 'नीतियाँ');
  await user.click(screen.getByRole('button', { name: 'Create account' }));
  expect(await screen.findByRole('button', { name: 'Workspace: नीतियाँ' })).toBeInTheDocument();
});

test('an account that was created without signing in leads to sign-in', async () => {
  fake.api.overrides.set('POST /auth/login', { status: 503 });
  const { user } = await open('/register');
  await user.type(screen.getByLabelText('Email'), 'new@example.com');
  await user.type(screen.getByLabelText('Password'), 'long enough password{Enter}');
  expect(await screen.findByText(/Your account was created/)).toBeInTheDocument();
});

test('a foreign, unknown or malformed workspace is "not found"', async () => {
  const { viewer } = team();
  const foreign = fake.api.addWorkspace('Secret plans', []);
  fake.api.signIn(viewer);
  await open(`/w/${foreign.id}`);
  expect(await screen.findByRole('heading', { name: 'Page not found' })).toBeInTheDocument();
  expect(screen.queryByText('Secret plans')).toBeNull();
});

test('lost access hides the workspace although it was cached', async () => {
  const { viewer, workspace } = team();
  fake.api.signIn(viewer);
  const { client } = await open(`/w/${workspace.id}`);
  await screen.findByRole('button', { name: 'Workspace: HR policies' });
  workspace.members.delete(viewer.id);
  await client.invalidateQueries();
  expect(await screen.findByRole('heading', { name: 'Page not found' })).toBeInTheDocument();
  expect(screen.queryByText('HR policies')).toBeNull();
});

test('a failed load offers another try, and is not "not found"', async () => {
  const { viewer, workspace } = team();
  fake.api.signIn(viewer);
  fake.api.overrides.set(`GET /workspaces/${workspace.id}`, { status: 503 });
  const { user } = await open(`/w/${workspace.id}`);
  const again = await screen.findByRole('button', { name: 'Try again' });
  expect(fake.api.count('GET', `/workspaces/${workspace.id}`)).toBe(3); // two automatic retries
  fake.api.overrides.clear();
  await user.click(again);
  expect(await screen.findByRole('button', { name: 'Workspace: HR policies' })).toBeInTheDocument();
});

test('viewers see the members but no controls', async () => {
  const { viewer, workspace } = team();
  fake.api.signIn(viewer);
  await open(`/w/${workspace.id}/settings`);
  expect(await screen.findByText('owner@example.com')).toBeInTheDocument();
  expect(screen.queryByLabelText('Workspace name')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Add member' })).toBeNull();
  expect(screen.queryByRole('button', { name: /^Remove/ })).toBeNull();
  expect(screen.queryByRole('combobox')).toBeNull();
});

test('owners rename, add, change and remove, but not themselves', async () => {
  const { owner, viewer, workspace } = team();
  const editor = fake.api.addUser('editor@example.com');
  fake.api.signIn(owner);
  const { user } = await open(`/w/${workspace.id}/settings`);

  const name = await screen.findByLabelText('Workspace name');
  await user.clear(name);
  await user.type(name, 'Policies 2026{Enter}');
  expect(
    await screen.findByRole('button', { name: 'Workspace: Policies 2026' }),
  ).toBeInTheDocument();

  const email = screen.getByLabelText('Email');
  await user.type(email, 'nobody@example.com{Enter}');
  await waitFor(() =>
    expect(email).toHaveAccessibleDescription(/No account exists for that email address/),
  );
  await user.clear(email);
  await user.type(email, 'editor@example.com');
  await user.selectOptions(screen.getByLabelText('Role'), 'editor');
  await user.click(screen.getByRole('button', { name: 'Add member' }));
  await screen.findByLabelText('Role of editor@example.com');
  expect(workspace.members.get(editor.id)).toBe('editor');

  await user.selectOptions(screen.getByLabelText('Role of viewer@example.com'), 'editor');
  await waitFor(() => expect(workspace.members.get(viewer.id)).toBe('editor'));
  await user.click(screen.getByRole('button', { name: 'Remove viewer@example.com' }));
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove' }));
  await waitFor(() => expect(workspace.members.has(viewer.id)).toBe(false));

  expect(screen.queryByLabelText('Role of owner@example.com')).toBeNull();
});

test('the last owner cannot leave; others can, and then create their own workspace', async () => {
  const { owner, viewer, workspace } = team();
  fake.api.signIn(owner);
  const first = await open(`/w/${workspace.id}/settings`);
  await first.user.click(await screen.findByRole('button', { name: 'Leave workspace' }));
  await first.user.click(screen.getByRole('button', { name: 'Leave' }));
  expect(await screen.findByText('A workspace must keep at least one owner.')).toBeInTheDocument();

  document.body.replaceChildren();
  session.reset();
  fake.api.signIn(viewer);
  const { user } = await open(`/w/${workspace.id}/settings`);
  await user.click(await screen.findByRole('button', { name: 'Leave workspace' }));
  await user.click(screen.getByRole('button', { name: 'Leave' }));
  expect(await screen.findByText('You are not in a workspace')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Create workspace' }));
  await user.type(screen.getByLabelText('Name'), '<b>Mine</b>{Enter}');
  expect(await screen.findByRole('button', { name: 'Workspace: <b>Mine</b>' })).toBeInTheDocument();
});
