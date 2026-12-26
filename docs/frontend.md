# Frontend

React single-page app in [`frontend/`](../frontend/). Architecture approved on 25 December 2026.

**Status:** milestones F0 to F7 are built. Open: the first CI run, the checks by people (see [Accessibility](#accessibility)) and one backend finding (see the [validation report](frontend-validation.md)). People can sign in, manage workspaces and members, work with documents, ask questions, and check each source beside the answer. Tested with a **fake language model** only.

| Milestone | Content | State |
|---|---|---|
| F0 | Reliable tests on `main`, corrected docs | Built |
| F1 | Setup, design tokens, layout, shared components | Built, look awaits approval |
| F2 | Sign-in, workspaces, web container and proxy | Built |
| F3 | Overview and documents | Built |
| F4 | Assistant | Built, not tried with the real model |
| F5 | Source panel: extracted text of the cited page | Built |
| F6 | Responsive and accessibility pass | Built and tested by machine; checks by people open |
| F7 | Tests against the real backend, security validation | Done locally, CI has not run yet: [report](frontend-validation.md) |

## Commands

| In `frontend/` | |
|---|---|
| `npm run dev` | `http://localhost:3200`, with `/api` passed on to port 8000. Use `localhost`: the API allows only this origin |
| `npm run check` | Lint, types, unit tests, production build, check of its contents |
| `npm run e2e` | Browser tests on port 3100 with the built app, in Chromium and WebKit (the engine of Safari). CI adds Firefox, which Playwright cannot start on every Mac. Once before: `npx playwright install chromium webkit` |
| `npm run e2e:real` | Browser tests against the real containers, with all workers and a tiny stand-in for the embedding model, in their own Compose project `patramiq_e2e` (ports 13200 and 18100). Needs `uv`. Once before: `bash backend/scripts/dev_bootstrap.sh` |

`npm run dev` and the `web` container both use port 3200, so run only one of them: `docker compose -f infrastructure/docker-compose.yml stop web`.

**Design review:** `http://localhost:3200/review`. These pages contain samples, so they exist only in development and in the test build. `scripts/check-build.mjs` fails if they get into production.

## Decisions

- **Vite, not Next.js.** The access token exists only in browser memory and the refresh cookie is limited to `/api/v1/auth`. A Next.js server could neither load a user's data nor guard a page.
- **One origin.** The API sends `Cross-Origin-Resource-Policy: same-origin`, and CORS does not allow the upload header. A proxy therefore serves the app and `/api` together.
- **Dialogs are the browser's own `<dialog>`, selects are native.** Radix's versions add a `<style>` element, which the CSP blocks. Only the dropdown menu uses Radix, with `modal={false}`.
- **No Markdown, form, animation or state library.**

## Rules

1. **Text from documents, file names and answers is untrusted.** Render it as a React text node. Lint refuses `dangerouslySetInnerHTML`, `innerHTML` and similar.
2. **No inline scripts or `<style>` elements.** The policy is in [`security-headers.ts`](../frontend/security-headers.ts), and every browser test fails on a violation. React's `style` attribute works, but prefer classes.
3. **`localStorage` holds the theme, the sidebar state and the time of a running refresh only.** Never tokens, questions or answers.
4. **Yellow filling (`evidence`) is for text that is word for word in a document.** Nothing else may look like it, warnings included.
5. **Say "Quote found in source", never "Verified answer".** The backend proves that the words are there, not that they support the claim.
6. **No mock data in `src/`.** Test data belongs in `tests/`; lint refuses the import.
7. **Hiding a button is not security.** The backend decides.
8. Mark Hindi with `lang="hi"` and Hinglish with `lang="hi-Latn"`.

## Sessions

Code: [`src/auth/session.ts`](../frontend/src/auth/session.ts). API side: [auth-contract.md](auth-contract.md).

- The access token is in memory only. A reload gets a new one with the HttpOnly refresh cookie.
- **Using a refresh token twice ends the session.** So every refresh runs under one Web Lock (`patramiq.session`) that all tabs share. Never call `/auth/refresh` anywhere else.
- There is no timer. The token is renewed before a request once 80% of its life is over, or after a 401. The request is then repeated once.
- If the new token belongs to another user (somebody signed in in a second tab), the page reloads and nothing of the old user stays.
- Signing out tells the other tabs through a `BroadcastChannel`. It carries a signal, never a token.
- **Reload in the middle of a refresh:** the lock is gone with the page, but the request goes on. The page therefore stores the time of the request (`patramiq.refresh-sent`, no other data), and the next page waits up to 2 s for the new cookie. Without this, a quick double reload ended the session.
- **Known limit:** if that reply takes longer than 2 s or is lost, the session ends and the user has to sign in again.
- **Safari** may refuse the `Secure` cookie on `http://localhost`. Use Chrome or Firefox for development.

## Documents

Code: [`src/features/documents/`](../frontend/src/features/documents/).

- **Uploads** run two at a time, outside React ([`uploads.ts`](../frontend/src/features/documents/uploads.ts)), so they continue while the user visits other pages. Leaving the app asks first. Processing is started after each upload; if that is refused, the document stays "Uploaded" with a button.
- **Nothing is repeated by itself** except reading. A failed upload has a "Try again" button only where another try can help.
- **Names** are cut to 255 bytes between whole characters, because the API would cut the `.pdf` off.
- **One status label** is made from two backend states ([`status.ts`](../frontend/src/features/documents/status.ts)). An unknown state is shown as it is, never as "Ready".
- **"Not searchable"** means that the text was extracted but no indexing was ever queued. This happens when the server has no active embedding space; see [indexing.md](indexing.md#setting-it-up).
- **Polling:** every 3 s while something changes, slowing to 15 s while nothing does. None for finished documents or hidden tabs. The index state costs one request per finished document in the list.
- **Extracted text** is shown page by page as text nodes. The page number is in the address (`?page=3`). Table data in an unknown shape is not shown; its text is.

## Questions

Code: [`src/features/ask/`](../frontend/src/features/ask/). API side: [rag.md](rag.md).

- **A question is never repeated without a click**, because each one can cost money. Cancel closes the connection, and the server then stops its work. The real browser tests check this through nginx.
- **The last question of each workspace is kept in memory** ([`questions.ts`](../frontend/src/features/ask/questions.ts)) until a reload or sign-out. It never gets into the address, `localStorage` or a log.
- **"Not in your documents" and "could not answer" never look alike.** The first is a normal reply with the backend's own sentence. The second is an alert with "Try again" ([`failure.ts`](../frontend/src/features/ask/failure.ts)).
- **Enter sends, Shift+Enter starts a new line.** Enter does nothing while a Hindi keyboard composes a word.
- The length is counted in whole characters, as the API does, and a long question is refused, never cut.

**Without an Anthropic key** every question ends with "Could not answer right now". To try the page for free, use the fake model, which repeats one sentence of the documents. The notice above every page then says so:

```bash
docker compose -f infrastructure/docker-compose.yml -f infrastructure/docker-compose.demo.yml \
  --profile processing --profile indexing up -d --build --wait
```

## Source panel

Code: [`src/features/source/`](../frontend/src/features/source/). A click on a citation opens the cited page beside the answer, or as a full-screen sheet below 1,024 px.

**What is marked.** Only inside the element that the API names (`element_id`), and the first of these that applies:

1. The quote, word for word. In a table: the quoted cells, if exactly one row has them.
2. The whole element, with a note that the exact words could not be marked.
3. Nothing, with the page numbers. This is also the case if the API names no single element, for example for a quote that runs over a page break.

- **[`quote.ts`](../frontend/src/features/source/quote.ts) repeats rules of the backend** (`clean_line` in `chunking/normalise.py`, `contains` in `rag/verify.py`), because quotes are cleaned but the page is not. The row format is that of `chunking/tables.py`. Change them together. If they differ, less is marked, not the wrong place.
- **A new extraction gives every element a new id.** If the cited one is gone, the panel says that the document was processed again and marks nothing.
- **Only the number of the source is in the address** (`?source=1`), so "back" closes the panel. A new question removes it.
- The document is asked for again on every opening, so text of a deleted document does not come from the cache.
- Focus moves into the panel and returns to the citation afterwards.
- Large tables show 100 rows at a time, starting near the marked one.

## Accessibility

Goal: WCAG 2.2 AA. This is our own check, not a certificate.

**Rules**

- **Use `Button` and `IconButton`.** They are inactive through `aria-disabled`, so a button that turns inactive when pressed keeps the focus. Never use the `disabled` attribute on a button.
- **If a pressed button disappears, move the focus** to the part around it.
- **Every page has one [`Main`](../frontend/src/components/Main.tsx).** It takes the focus after a navigation.
- **Safari does not focus clicked buttons.** [`focus.ts`](../frontend/src/lib/focus.ts) does it, so that dialogs can give the focus back.
- **Use `Select`,** not a bare `<select>`: Safari makes that too low for a finger.
- Fields have 16 px letters on touch screens, because iPhones zoom into smaller ones.
- Use `langOf` for names and texts of unknown language.

**Checked by machine** in every run: axe on every page, both themes, 320 to 1,440 px ([`tests/e2e`](../frontend/tests/e2e/)). In [`a11y.spec.ts`](../frontend/tests/e2e/a11y.spec.ts): the main path without a mouse, focus never lost or covered, 400% zoom, wider text spacing, 44 px touch targets, announcements, and `lang`.

**Looked at once** (26 December 2026, screenshots): phone in both directions, high contrast, Hindi text in Chromium and WebKit.

**Checks by people**

| Check | Result |
|---|---|
| VoiceOver with Safari or Chrome | Open |
| Real Android phone | Open |
| Real iPhone (needs HTTPS and its address in the API's allowlist) | Open |
| Hindi read by a Hindi reader | Open |

**VoiceOver script.** Start with Cmd+F5, move with Ctrl+Option+arrows, press with Ctrl+Option+Space. Safari may refuse the sign-in cookie on `http://localhost`; then use Chrome.

1. Sign in with a wrong password. The error is read at once.
2. Sign in. The new page is read, and Ctrl+Option+U lists sensible headings and landmarks.
3. Upload a PDF. You hear that the upload has finished, and later "<name>: Ready".
4. Ask a question. You hear "Looking for an answer", then "The answer is ready".
5. Open "Source 1". You land in the panel, and hear where the quote is. Close it: you are back on "Source 1".
6. Open a Hindi document. Its text is read with a Hindi voice, if one is installed.
7. Open "Delete" for a document, then press Escape. You are back on the button.

**Android script.** Connect the phone by USB with USB debugging on. On the Mac, open `chrome://inspect` in Chrome, choose "Port forwarding", and forward 3200 to `localhost:3200`. Then open `http://localhost:3200` in Chrome on the phone.

1. Sign in. The page does not zoom in on a field.
2. Ask with the keyboard open. The question stays visible while you type, and the keyboard closes after "Ask".
3. Type a Hindi question with a Hindi keyboard. Nothing is sent before you press "Ask" or Enter.
4. Open a source, scroll, close it with the back gesture. The answer is still there.
5. Upload a PDF from the phone. Turn the phone sideways on each page.

**For the Hindi reader:** open a Hindi document and answer. Are all letters and vowel signs whole, also at line ends and in bold text? Are lines far enough apart? Does the marked quote start and end between words?

## Web container

[`frontend/Dockerfile`](../frontend/Dockerfile) and [`nginx/nginx.conf`](../frontend/nginx/nginx.conf): static files, security headers and the proxy to the API. Non-root, read-only, no capabilities.

- **Rate limits count per client address**, so the API must learn the real one. nginx replaces `X-Forwarded-For`, and the API believes it only from the container's fixed address (`PATRAMIQ_WEB_NET`, default `10.213.0`, plus `.2`). Change the variable if that network is taken.
- **With a TLS proxy in front**, nginx would see that proxy as the client. Set `set_real_ip_from` to its address and send HSTS from there. Otherwise all users share one limit.
- **On Docker Desktop** every browser on the machine has the same address. That is expected.
- `/api/v1/health/ready` is not reachable through it.
- The headers exist twice, in `security-headers.ts` and `nginx/security-headers.conf`. A unit test compares them.

## Different from the approved plan

- **No `/account` page.** Email, theme and sign-out are in the user menu; nothing else can be changed yet.
- **`/` opens the first workspace**, not the last used one: nothing about workspaces is stored in the browser.
- **Port 3200** instead of 3000.

## Design tokens

All colours, sizes and the font are in [`src/styles/index.css`](../frontend/src/styles/index.css). Tailwind's own colours are switched off, so an unlisted colour does not work. Each token has a light and a dark value through `light-dark()`, which needs Chrome 123, Firefox 120 or Safari 17.5. `contrast.test.ts` checks the pairs in use against WCAG AA.
