import { z } from 'zod';

// Zod otherwise tries out `eval`. Our policy blocks it, and Firefox reports that as a violation.
z.config({ jitless: true });

const PREFIX = '/api/v1';

const ErrorBody = z.object({
  error: z.object({
    code: z.string(),
    message: z.string(),
    request_id: z.string().nullish(),
    document_id: z.string().optional(), // of the copy that already exists
    fields: z.array(z.object({ loc: z.array(z.string()), msg: z.string() })).optional(),
  }),
});

/** Any failed call. `status` is 0 if there was no answer at all. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId?: string;
  readonly retryAfterS?: number;
  readonly fields: string[]; // names of the refused fields
  readonly documentId?: string;

  constructor(
    status: number,
    code: string,
    message: string,
    more: {
      requestId?: string;
      retryAfterS?: number;
      fields?: string[];
      documentId?: string;
    } = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.requestId = more.requestId;
    this.retryAfterS = more.retryAfterS;
    this.fields = more.fields ?? [];
    this.documentId = more.documentId;
  }
}

export type SendOptions = {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  json?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  keepalive?: boolean;
};

/** One request, without a token and never repeated. A cancelled one rejects with an `AbortError`. */
export async function send(path: string, options: SendOptions = {}): Promise<Response> {
  const { json, headers, ...rest } = options;
  let response: Response;
  try {
    response = await fetch(new URL(PREFIX + path, window.location.origin), {
      ...rest,
      headers: { ...(json !== undefined && { 'Content-Type': 'application/json' }), ...headers },
      body: json === undefined ? undefined : JSON.stringify(json),
      credentials: 'same-origin',
      redirect: 'error', // the API never redirects a correct call
    });
  } catch (error) {
    if (options.signal?.aborted) throw error;
    throw new ApiError(0, 'unreachable', 'PatramIQ could not be reached.');
  }
  if (response.ok) return response;
  throw await toError(response);
}

export type SendFileOptions = {
  headers: Record<string, string>;
  signal: AbortSignal;
  onProgress: (sentBytes: number) => void;
};

/** One upload. Not `fetch`, which cannot report how much has been sent. Same rules as `send`. */
export async function sendFile(path: string, file: Blob, options: SendFileOptions) {
  const { headers, signal, onProgress } = options;
  signal.throwIfAborted();
  const response = await new Promise<Response>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    signal.addEventListener('abort', abort);
    xhr.open('POST', new URL(PREFIX + path, window.location.origin));
    for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = (event) => onProgress(event.loaded);
    xhr.onabort = () => reject(signal.reason);
    xhr.onerror = () => reject(new ApiError(0, 'unreachable', 'PatramIQ could not be reached.'));
    xhr.onload = () => {
      const kept = new Headers();
      for (const name of ['Retry-After', 'X-Request-ID']) {
        const value = xhr.getResponseHeader(name);
        if (value) kept.set(name, value);
      }
      resolve(new Response(xhr.responseText, { status: xhr.status, headers: kept }));
    };
    xhr.onloadend = () => signal.removeEventListener('abort', abort);
    xhr.send(file);
  });
  if (response.ok) return response;
  throw await toError(response);
}

async function toError(response: Response): Promise<ApiError> {
  const seconds = Number(response.headers.get('Retry-After'));
  const retryAfterS = Number.isFinite(seconds) && seconds > 0 ? Math.ceil(seconds) : undefined;
  const body = ErrorBody.safeParse(await response.json().catch(() => null));
  if (!body.success) {
    // For example an error page of the proxy. Its text is not shown.
    return new ApiError(response.status, 'unknown', 'The request failed.', { retryAfterS });
  }
  const { code, message, request_id, fields, document_id } = body.data.error;
  return new ApiError(response.status, code, message, {
    requestId: request_id ?? undefined,
    retryAfterS,
    fields: fields?.map((f) => f.loc.at(-1) ?? ''),
    documentId: document_id,
  });
}

/** The checked body. A reply with another shape is an error, never a guess. */
export async function parse<T>(response: Response, schema: z.ZodType<T>): Promise<T> {
  const result = schema.safeParse(await response.json().catch(() => undefined));
  if (result.success) return result.data;
  throw new ApiError(response.status, 'unexpected_reply', 'PatramIQ sent an unexpected reply.', {
    requestId: response.headers.get('X-Request-ID') ?? undefined,
  });
}
