/** The running containers of this Compose project, and accounts made directly through the API. */
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';

import { expect, request, type APIRequestContext, type APIResponse } from '@playwright/test';

import { pdf } from '../pdf';
import { PASSWORD } from './register';

export const ORIGIN = 'http://localhost:13200';

export const compose = (...args: string[]) =>
  execFileSync('docker', ['compose', ...args], {
    encoding: 'utf8',
    maxBuffer: 256 * 1024 * 1024,
    stdio: ['ignore', 'pipe', 'pipe'],
  });

export class Account {
  private constructor(
    readonly email: string,
    readonly id: string,
    readonly workspaceId: string,
    readonly token: string,
    readonly http: APIRequestContext,
  ) {}

  static async create(workspaceName = 'Workspace'): Promise<Account> {
    const http = await request.newContext({ baseURL: ORIGIN });
    const email = `e2e-${randomUUID()}@example.com`;
    const data = { email, password: PASSWORD };
    const made = await http.post('/api/v1/auth/register', {
      data: { ...data, workspace_name: workspaceName },
    });
    expect(made.status()).toBe(201);
    const { user, workspace } = await made.json();
    const login = await http.post('/api/v1/auth/login', { data });
    expect(login.status()).toBe(200);
    return new Account(email, user.id, workspace.id, (await login.json()).access_token, http);
  }

  call(method: string, path: string, data?: unknown): Promise<APIResponse> {
    return this.http.fetch(`/api/v1${path}`, {
      method,
      data,
      headers: { authorization: `Bearer ${this.token}` },
      maxRedirects: 0,
    });
  }

  async addMember(other: Account, role: string) {
    const path = `/workspaces/${this.workspaceId}/members`;
    expect((await this.call('POST', path, { email: other.email, role })).status()).toBe(201);
  }

  setRole = (other: Account, role: string) =>
    this.call('PATCH', `/workspaces/${this.workspaceId}/members/${other.id}`, { role });

  removeMember = (other: Account) =>
    this.call('DELETE', `/workspaces/${this.workspaceId}/members/${other.id}`);

  /** Uploads a document and waits until questions can use it. */
  async addDocument(name: string): Promise<string> {
    const upload = await this.http.post(
      `/api/v1/documents/upload?workspace_id=${this.workspaceId}`,
      {
        data: pdf(2),
        headers: {
          authorization: `Bearer ${this.token}`,
          'content-type': 'application/pdf',
          'x-patramiq-filename': encodeURIComponent(name),
        },
      },
    );
    expect(upload.status()).toBe(201);
    const { id } = await upload.json();
    expect((await this.call('POST', `/documents/${id}/process`)).status()).toBe(202);
    await expect(async () => {
      const index = await this.call('GET', `/documents/${id}/index`);
      expect(await index.json()).toMatchObject({ status: 'completed' });
    }).toPass({ timeout: 90_000 });
    return id;
  }
}
