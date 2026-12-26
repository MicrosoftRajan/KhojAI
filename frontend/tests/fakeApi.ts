/** An in-memory stand-in for the backend's endpoints. TESTS ONLY. Processing moves on only when a
 * test says so (`advance`).
 * It follows docs/auth-contract.md, including that a reused refresh token ends the session. */
export type FakeRequest = {
  method: string;
  path: string; // after /api/v1, without the query
  query: URLSearchParams;
  headers: Record<string, string>; // lower-case names
  json: any; // eslint-disable-line @typescript-eslint/no-explicit-any
};
export type FakeReply = { status: number; json?: unknown; headers?: Record<string, string> };

type User = { id: string; email: string; password: string };
type Role = 'viewer' | 'editor' | 'owner';
type Workspace = { id: string; name: string; members: Map<string, Role> };

export type FakeDocument = {
  id: string;
  workspaceId: string;
  name: string;
  pages: number;
  status: 'uploaded' | 'queued' | 'processing' | 'completed' | 'failed';
  /** The latest job, with the fields of the API that matter for a test. */
  processing: Record<string, unknown> & { status: string };
  index: Record<string, unknown> & { status: string };
  /** Text by page number; other pages have one paragraph. */
  text: Record<number, { status?: string; warnings?: string[]; elements?: object[] }>;
};

const uuid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const base64url = (value: object) => Buffer.from(JSON.stringify(value)).toString('base64url');
const fail = (status: number, code: string, message = code): FakeReply => ({
  status,
  json: { error: { code, message, request_id: 'req-1' } },
});

export class FakeApi {
  users: User[] = [];
  workspaces: Workspace[] = [];
  documents: FakeDocument[] = []; // newest first
  /** The reply to every question; see tests/answers.ts. */
  answer: object = {};
  calls: FakeRequest[] = [];
  /** Whose refresh cookie the browser holds. The fake keeps the cookie itself. */
  cookie: { userId: string; live: boolean } | null = null;
  expiresIn = 600;
  /** Answers one request (`METHOD /path`) differently, as long as it is set. */
  overrides = new Map<string, FakeReply | 'offline'>();
  #n = 0;
  #tokens = new Map<string, string>();
  #refreshes = 0;
  delayMs = 0;

  addUser(email: string, password = 'correct horse battery'): User {
    const user = { id: uuid(++this.#n), email, password };
    this.users.push(user);
    return user;
  }

  addWorkspace(name: string, members: [User, Role][]): Workspace {
    const workspace = {
      id: uuid(++this.#n),
      name,
      members: new Map(members.map(([user, role]) => [user.id, role])),
    };
    this.workspaces.push(workspace);
    return workspace;
  }

  addDocument(workspace: Workspace, name: string, change: Partial<FakeDocument> = {}) {
    const document: FakeDocument = {
      id: uuid(++this.#n),
      workspaceId: workspace.id,
      name,
      pages: 2,
      status: 'completed',
      processing: { status: 'completed', pages_done: 2, finished_at: '2026-12-01T10:00:00Z' },
      index: { status: 'completed', chunk_count: 3 },
      text: {},
      ...change,
    };
    this.documents.unshift(document);
    return document;
  }

  /** queued → processing → extracted, indexing → ready */
  advance(document: FakeDocument) {
    if (document.status === 'queued') {
      document.status = 'processing';
      document.processing = { status: 'processing', pages_done: 1 };
    } else if (document.status === 'processing') {
      document.status = 'completed';
      const finished_at = new Date(++this.#n * 1000).toISOString();
      document.processing = { status: 'completed', pages_done: document.pages, finished_at };
      document.index = { status: 'processing' };
    } else {
      document.index = { status: 'completed', chunk_count: 3 };
    }
  }

  signIn(user: User) {
    this.cookie = { userId: user.id, live: true };
  }

  /** Makes every access token invalid, as expiry does. */
  expireTokens() {
    this.#tokens.clear();
  }

  count(method: string, path: string) {
    return this.calls.filter((c) => c.method === method && c.path === path).length;
  }

  async handle(request: FakeRequest): Promise<FakeReply | 'offline'> {
    this.calls.push(request);
    const override = this.overrides.get(`${request.method} ${request.path}`);
    if (override) return override;
    if (request.path.startsWith('/auth/')) return this.#auth(request);
    if (request.path === '/chat/ask') return this.#ask(request);
    if (request.path.startsWith('/documents')) return this.#documents(request);
    return this.#workspaces(request);
  }

  #issue(userId: string): FakeReply {
    const payload = base64url({ sub: userId, n: ++this.#n });
    const token = `${base64url({ alg: 'HS256' })}.${payload}.c2ln`;
    this.#tokens.set(token, userId);
    return {
      status: 200,
      json: { access_token: token, token_type: 'bearer', expires_in: this.expiresIn },
    };
  }

  async #auth({ path, json, headers }: FakeRequest): Promise<FakeReply> {
    if (path === '/auth/register') {
      if (this.users.some((u) => u.email === json.email)) {
        return fail(409, 'email_unavailable', 'This email address cannot be used to register.');
      }
      const user = this.addUser(json.email, json.password);
      this.addWorkspace(json.workspace_name ?? 'My workspace', [[user, 'owner']]);
      return { status: 201, json: {} };
    }
    if (path === '/auth/login') {
      const user = this.users.find((u) => u.email === json.email && u.password === json.password);
      if (!user) return fail(401, 'invalid_credentials', 'Invalid email or password.');
      this.signIn(user);
      return this.#issue(user.id);
    }
    if (headers['x-patramiq-csrf'] !== '1') return fail(403, 'csrf_failed');
    if (path === '/auth/logout') {
      this.cookie = null;
      return { status: 204 };
    }
    // Two at the same time present the same cookie: the server ends the session.
    this.#refreshes++;
    const alone = this.#refreshes === 1;
    await new Promise((done) => setTimeout(done, this.delayMs));
    if (!alone && this.cookie) this.cookie.live = false;
    this.#refreshes--;
    if (!this.cookie?.live) return fail(401, 'unauthenticated');
    return this.#issue(this.cookie.userId);
  }

  #ask({ headers, json }: FakeRequest): FakeReply {
    const userId = this.#tokens.get(headers.authorization?.replace('Bearer ', '') ?? '');
    if (!userId) return fail(401, 'unauthenticated');
    const workspace = this.workspaces.find((w) => w.id === json.workspace_id);
    if (!workspace?.members.has(userId)) return fail(404, 'not_found', 'Resource not found.');
    return { status: 200, json: this.answer };
  }

  #documents({ method, path, headers, query }: FakeRequest): FakeReply {
    const userId = this.#tokens.get(headers.authorization?.replace('Bearer ', '') ?? '');
    if (!userId) return fail(401, 'unauthenticated');
    const [, , id, action, sub] = path.split('/');
    const document = this.documents.find((d) => d.id === id);
    const workspaceId = query.get('workspace_id') ?? document?.workspaceId;
    const workspace = this.workspaces.find((w) => w.id === workspaceId);
    const role = workspace?.members.get(userId);
    if (!workspace || !role) return fail(404, 'not_found', 'Resource not found.');
    if (method !== 'GET' && role === 'viewer') {
      return fail(403, 'forbidden', 'You do not have permission to perform this action.');
    }
    const out = (d: FakeDocument) => ({
      id: d.id,
      workspace_id: d.workspaceId,
      display_name: d.name,
      size_bytes: 1_234_567,
      page_count: d.pages,
      status: d.status,
      created_at: '2026-12-01T10:00:00Z',
    });
    if (!id) {
      const all = this.documents.filter((d) => d.workspaceId === workspace.id);
      const from = Number(query.get('cursor') ?? 0);
      const to = from + Number(query.get('limit'));
      const next_cursor = to < all.length ? String(to) : null;
      return { status: 200, json: { items: all.slice(from, to).map(out), next_cursor } };
    }
    if (id === 'upload') {
      const name = decodeURIComponent(headers['x-patramiq-filename'] ?? 'document.pdf');
      const added = this.addDocument(workspace, name, {
        status: 'uploaded',
        processing: { status: 'not_started' },
        index: { status: 'not_started' },
      });
      return { status: 201, json: out(added) };
    }
    if (!document) return fail(404, 'not_found', 'Resource not found.');
    const processing = () => ({
      pages_total: document.pages,
      pages_done: 0,
      pages_unreadable: 0,
      pages_with_warnings: 0,
      error_code: null,
      finished_at: null,
      next_attempt_at: null,
      ...document.processing,
    });
    const index = () => ({
      chunk_count: null,
      error_code: null,
      next_attempt_at: null,
      ...document.index,
    });
    if (!action) {
      if (method === 'GET') return { status: 200, json: out(document) };
      this.documents = this.documents.filter((d) => d !== document);
      return { status: 204 };
    }
    if (action === 'process') {
      if (document.status === 'completed' && query.get('force') !== 'true') {
        return fail(409, 'already_processed');
      }
      document.status = 'queued';
      document.processing = { status: 'queued' };
      return { status: 202, json: processing() };
    }
    if (action === 'processing') {
      if (sub !== 'cancel') return { status: 200, json: processing() };
      document.status = 'uploaded';
      document.processing = { status: 'cancelled' };
      return { status: 202, json: processing() };
    }
    if (action === 'index') {
      if (method === 'POST') document.index = { status: 'queued' };
      return { status: method === 'POST' ? 202 : 200, json: index() };
    }
    if (document.status !== 'completed') return fail(409, 'not_processed');
    const page = (n: number) => {
      const elements = [this.element('paragraph', `Text of page ${n}`)];
      return { page_number: n, status: 'completed', warnings: [], elements, ...document.text[n] };
    };
    if (sub) return { status: 200, json: page(Number(sub)) };
    const after = Number(query.get('after'));
    const last = Math.min(document.pages, after + Number(query.get('limit')));
    const items = Array.from({ length: last - after }, (_, i) => page(after + i + 1));
    return { status: 200, json: { items, next_after: last < document.pages ? last : null } };
  }

  element(kind: string, text: string, data: unknown = null, heading_level: number | null = null) {
    return { id: uuid(++this.#n), kind, text, data, heading_level, bbox: null };
  }

  #workspaces({ method, path, json, headers, query }: FakeRequest): FakeReply {
    const userId = this.#tokens.get(headers.authorization?.replace('Bearer ', '') ?? '');
    if (!userId) return fail(401, 'unauthenticated');
    const [, , id, , memberId] = path.split('/');
    const out = (w: Workspace) => ({ id: w.id, name: w.name, role: w.members.get(userId) });

    if (!id) {
      if (method === 'POST') {
        const workspace = this.addWorkspace(json.name, []);
        workspace.members.set(userId, 'owner');
        return { status: 201, json: out(workspace) };
      }
      const mine = this.workspaces.filter((w) => w.members.has(userId));
      const from = Number(query.get('cursor') ?? 0);
      const to = from + Number(query.get('limit'));
      const next_cursor = to < mine.length ? String(to) : null;
      return { status: 200, json: { items: mine.slice(from, to).map(out), next_cursor } };
    }

    const workspace = this.workspaces.find((w) => w.id === id);
    const role = workspace?.members.get(userId);
    if (!workspace || !role) return fail(404, 'not_found', 'Resource not found.');
    const denied = fail(403, 'forbidden', 'You do not have permission to perform this action.');

    if (!path.includes('/members')) {
      if (method === 'GET') return { status: 200, json: out(workspace) };
      if (role !== 'owner') return denied;
      workspace.name = json.name;
      return { status: 200, json: out(workspace) };
    }
    const member = (uid: string) => ({
      user_id: uid,
      email: this.users.find((u) => u.id === uid)!.email,
      role: workspace.members.get(uid),
    });
    if (method === 'GET') return { status: 200, json: [...workspace.members.keys()].map(member) };
    if (role !== 'owner' && !(method === 'DELETE' && memberId === userId)) return denied;
    const owners = [...workspace.members.values()].filter((r) => r === 'owner').length;
    if (method === 'POST') {
      const user = this.users.find((u) => u.email === json.email);
      if (!user) {
        return fail(404, 'user_not_found', 'No account exists for that email address.');
      }
      workspace.members.set(user.id, json.role);
      return { status: 201, json: member(user.id) };
    }
    const lastOwner = workspace.members.get(memberId!) === 'owner' && owners === 1;
    if (lastOwner) return fail(409, 'last_owner', 'A workspace must keep at least one owner.');
    if (method === 'DELETE') {
      workspace.members.delete(memberId!);
      return { status: 204 };
    }
    workspace.members.set(memberId!, json.role);
    return { status: 200, json: member(memberId!) };
  }
}
