# PatramIQ authentication contract

This contract is for frontend and client developers. All paths are under `/api/v1`.

## 1. Tokens at a glance

| | Access token | Refresh token |
|---|---|---|
| Form | JWT (HS256, `kid` header). Claims: `sub`, `sid`, `iss`, `aud`, `iat`, `nbf`, `exp`, `jti`, `typ`. No roles or PII | 256-bit opaque random value. The server stores only its SHA-256 |
| Lifetime | 10 minutes (`expires_in`) | `MIN(now + 7 days, session.absolute_expires_at)`. The session's absolute lifetime is 30 days from login and never slides |
| Transport (browser) | `Authorization: Bearer <token>` | Only in the `patramiq_refresh` cookie: `HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth`, with `Max-Age` equal to the token's remaining lifetime |
| Revocation | Checked on **every** request (session not revoked or expired, user active), so logout and reuse detection take effect immediately | Single use. Each refresh rotates it, and reusing a rotated token revokes the whole session |

## 2. Browser contract (supported)

**Storage**
- Keep the access token **in memory only**: a JS variable or closure.
- Never put it in `localStorage`, `sessionStorage`, IndexedDB, cookies you set yourself, URLs or logs.
- After a page reload the access token is gone. Call refresh to get a new one.
- JavaScript never sees the refresh token: the cookie is HttpOnly.

**Calls that use the cookie: `POST /auth/refresh` and `POST /auth/logout`**
- Send them with `fetch(..., { method: "POST", credentials: "include", headers: { "X-PatramIQ-CSRF": "1" } })`.
- The browser sets `Origin` itself, and it must exactly match an entry in `PATRAMIQ_CORS_ALLOWED_ORIGINS` (scheme, host and port).
- A missing or foreign `Origin`, or a missing header, gets **403 `csrf_failed`**.
- `SameSite=Strict` stops the cookie from being sent on cross-site requests. The custom header forces a CORS preflight.

**Refreshing**
- **Single-flight:** keep one in-flight refresh promise and have every caller await it. Two concurrent refreshes with the same cookie count as token reuse, which **revokes the session** (401) on purpose.
- Refresh proactively at about 80% of `expires_in`, or reactively. On a 401 from an API call, refresh once and retry the call once. If the refresh returns 401, send the user to login.
- Tabs share the cookie. Coordinate refreshes across tabs (for example with `BroadcastChannel` or the Web Locks API) so that two tabs don't refresh at once.

**Logout**
- Call `POST /auth/logout`, then drop the in-memory access token.
- The server revokes the session and clears the cookie.
- Logout is idempotent: it always returns 204.

**Status codes**

| Code | Meaning | Client action |
|---|---|---|
| 401 `unauthenticated` / `invalid_credentials` | No token, bad token, expired, revoked, or wrong credentials (all deliberately identical) | Refresh once, then go to login |
| 403 `csrf_failed` | Origin or CSRF header problem | Fix the client. Don't retry |
| 403 `forbidden` / `self_role_change` | Member with too low a role, or changing your own role | Show an access error |
| 404 `not_found` / `user_not_found` | Not found, **or** not a member (no existence oracle) | Treat as not found |
| 409 | Conflict (`email_unavailable`, `already_member`, `last_owner`) | Show the message |
| 422 (`validation_error`, `invalid_email`, `password_policy`, `invalid_cursor`) | Validation error. Unknown fields are rejected | Fix the request |
| 429 `rate_limited` | Throttled. A `Retry-After` header gives the seconds to wait | Wait that long. Don't retry in a tight loop, because every attempt counts |

**Throttles**
- Throttles are stored in Postgres, so the limits are shared by every API instance.
- Each request reserves its attempt atomically before any work starts.

| Endpoint | Limit |
|---|---|
| Login, per email (known or not) | Exponential backoff after 5 attempts in 15 minutes, capped at 15 minutes. A successful login resets it |
| Login, per IP | 30 attempts per 15 minutes |
| Register, per IP | 5 per hour |
| Refresh, per IP | 30 per minute |
| Member add, per owner | 30 per hour |

**Origin and deployment**
- The SPA must be served from an allowlisted origin over HTTPS.
- `localhost` is allowed in dev, because browsers treat it as a secure context.
- Clients outside a browser (scripts, Postman) must send the same `Origin` and CSRF headers to use the cookie endpoints.

## 3. Native mobile clients (NOT supported in Phase 2)

Phase 2 has only the browser cookie flow. A native app should not embed a WebView to borrow it, and should not scrape the cookie. If native clients are added later, the design is:

1. **A separate, config-gated endpoint pair**, for example `POST /auth/native/login` and `POST /auth/native/refresh`, disabled by default. The refresh token is returned and accepted **in the JSON body**, never as a cookie.
2. **Browsers cannot call it.** These endpoints reject any request that carries an `Origin` header or a `Cookie`. So an XSS on the web app cannot get a body-delivered refresh token, and the browser endpoints never return one.
3. **Secure storage on the device:**
   - iOS: Keychain with `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`, excluded from backups.
   - Android: a store backed by the Android Keystore (hardware-backed where available).
   - Never in plain preferences, files, WebView storage, logs or crash reports.
   - The access token is kept in memory.
4. **The same server rules as browsers:**
   - rotation on every refresh;
   - reuse detection that revokes the session;
   - the same absolute session cap: `MIN(now + refresh_ttl, absolute_expires_at)`;
   - the same Postgres throttles.

   Sessions record a `client_type` (browser or native), so they can be audited and revoked separately.
5. **Hardening options when the feature is built:**
   - sender-constrained tokens (DPoP, RFC 9449) to bind refresh tokens to a device key;
   - system-browser login with PKCE (RFC 8252) if SSO or OIDC is introduced;
   - certificate pinning only with a rotation plan;
   - app-attestation signals as a throttle input, never as authentication.

Native support would need its own threat-model update, security tests and explicit approval before it is enabled.

## 4. Documents API (Phase 3)

All document routes require `Authorization: Bearer`. Authorization comes from your workspace membership, which is checked on every request:
- **non-members get 404**, and a document in another workspace looks exactly like one that doesn't exist;
- **viewers get 403** on writes.

| Method & path | Role | Request | Success | Notable errors |
|---|---|---|---|---|
| `POST /documents/upload?workspace_id=<uuid>` | editor, owner | Raw body. `Content-Type: application/pdf`; optional `X-PatramIQ-Filename: <percent-encoded UTF-8>` | **201** `DocumentOut` | 404/403 (membership), 415 (not `application/pdf`), 413 (>50 MB), 408 (slow body), 422 `invalid_file_signature` / `pdf_malformed` / `pdf_encrypted` / `pdf_page_limit` / `pdf_rejected`, 409 `duplicate_document` (+ `document_id` of the existing copy), 429 (30 uploads/hour/user), 503 `storage_unavailable` / `validation_unavailable` (safe to retry) |
| `GET /documents?workspace_id=<uuid>&limit≤50&cursor=` | any member | – | **200** `{items: [DocumentOut], next_cursor}`, newest first | 404, 422 (bad limit/cursor) |
| `GET /documents/{id}` | any member | – | **200** `DocumentOut` | 404 |
| `DELETE /documents/{id}` | editor, owner | – | **204** (removed from the API immediately) | 404, 403 |

`DocumentOut` has these fields:
- `id`, `workspace_id`, `uploaded_by`;
- `display_name` (normalised, display only);
- `mime_type`, always `application/pdf` and determined by the server;
- `size_bytes`, `sha256` (hex);
- `page_count` (structural count);
- `status` (`uploaded` in Phase 3);
- `created_at`, `updated_at`.

No storage paths or keys are ever returned, and **there is no download endpoint**.

### Processing

The same rules apply: 404 for non-members, 403 for viewers who write.

| Method & path | Role | Success | Notable errors |
|---|---|---|---|
| `POST /documents/{id}/process?force=false` | editor, owner | **202** `ProcessingOut`; the active job if there is one | 409 `already_processed` (use `force=true`), 429 (20 requests/hour/user; 1,000 pages/day/workspace) |
| `GET /documents/{id}/processing` | any member | **200** `ProcessingOut` | – |
| `POST /documents/{id}/processing/cancel` | editor, owner | **202** `ProcessingOut` | 409 `nothing_to_cancel` |
| `GET /documents/{id}/pages?after=0&limit≤50` | any member | **200** `{items, next_after}` | 409 `not_processed` |
| `GET /documents/{id}/pages/{number}` | any member | **200** page with `elements` in reading order | 409 `not_processed`, 404 |

- `ProcessingOut.status`: `not_started`, `queued`, `processing`, `completed`, `failed`, `cancelled`. `next_attempt_at` is set while a failed attempt waits to be repeated.
- Pages come from the last **completed** extraction, also while a newer one runs or after it failed.
- A page may carry `warnings`: `substituted_fonts`, `unreadable_images`, `tables_as_text`. Show them: its text may be incomplete.
- `text` and `data` are untrusted document content. **Render them as text, never as HTML.**

### Search index

Indexing starts by itself when an extraction completes. The same rules apply: 404 for non-members, 403 for viewers who write.

| Method & path | Role | Success | Notable errors |
|---|---|---|---|
| `GET /documents/{id}/index` | any member | **200** `IndexOut` | – |
| `POST /documents/{id}/index` | editor, owner | **202** `IndexOut`; the active job if there is one | 409 `not_processed`, 429 (20 requests/hour/user), 503 `indexing_unavailable` |

- `IndexOut.status` has the same values as `ProcessingOut.status`. `completed` means the document can be found.
- `skipped_count` above 0: some malformed tables or charts are not in the index.
- There is no search endpoint yet, and no endpoint returns chunks or vectors.

Browser example:

```js
await fetch(`/api/v1/documents/upload?workspace_id=${ws}`, {
  method: "POST",
  headers: {
    Authorization: `Bearer ${accessToken}`,
    "Content-Type": "application/pdf",
    "X-PatramIQ-Filename": encodeURIComponent(file.name),
  },
  body: file, // streamed by the browser; no multipart
});
```

The document lifecycle and storage security are covered in `docs/document-lifecycle.md` and `docs/storage-security.md`.

## 5. Questions API (Phase 6)

`POST /chat/ask`, any member of the workspace. JSON body, at most 16 KB:

| Field | |
|---|---|
| `workspace_id` | Required |
| `question` | Required, 1 to 1,000 characters |
| `document_ids` | Optional, 1 to 20 ids. Default: all documents of the workspace |
| `language` | Language of the answer: `auto` (default, as the question), `en`, `hi`, `hinglish` |

**200:** `answer`, `segments` (`text` and the ids of its `citations`), `language`, `abstained`, `reason`, `conflict` (the documents disagree; each side is a segment), `incomplete` (parts were removed because they could not be verified), `documents_not_searched` (at most 100), and `citations`: `id`, `document_id`, `document_name`, `page_start`, `page_end`, `chunk_id`, `element_id`, `section`, `quote`, `page_warnings` (the text of that page may be wrong).

| Error | Client action |
|---|---|
| 404 | Workspace or document does not exist, or the user has no access to it |
| 422 | Fix the request. Codes include `question_too_long` |
| 429 | Wait for `Retry-After`: too many questions, or the workspace has used its daily tokens |
| 503 `answer_unavailable`, `search_unavailable` | Offer to try again |

- **Never retry automatically.** Every call can cost money.
- Allow at least 80 s. Closing the connection stops the work.
- **Show every field as text, never as HTML or Markdown.** All of it can come from an uploaded file.
- An abstention is not an error. Show `answer` as it is.
