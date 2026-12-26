# Frontend validation report (F7)

26 December 2026. All suites ran on a Mac with Docker Desktop, on code that was **not yet pushed, so CI has not run on it**. F7 is complete once CI is green.

**Result:** no way was found to read another customer's data, to do more than a role allows, or to run foreign code in the app. One frontend bug was found and fixed. One backend weakness is open and needs a decision.

**This says nothing about the quality of answers.** The language model was a fake one, the embedding model a tiny stand-in, and the text of documents is made up.

## Findings

| # | Finding | State |
|---|---|---|
| 1 | **Frontend.** A link to `/login?next=/.//evil.example` crashed the app after sign-in. It did not lead to the other site, because the browser refused. | Fixed in [`next.ts`](../frontend/src/auth/next.ts), with unit and browser tests |
| 2 | **Backend.** If the database accepts connections but no longer answers (tested by freezing its container), the API sets no limit of its own. The user waits 60 s, until nginx gives up, and then sees "Something went wrong on our side". `statement_timeout` does not help, because the database itself applies it. Many such requests could use up the API's connections; this was not measured. | **Open.** Proposal: a `command_timeout` for asyncpg in [`session.py`](../backend/app/db/session.py), a little above the 15 s of `statement_timeout` |

## What was run

| Suite | Result |
|---|---|
| Frontend: lint, types, unit tests, build and its contents (`npm run check`) | 148 passed |
| Browser tests, Chromium and WebKit (`npm run e2e`) | 97 passed, 3 skipped (Safari does not reach links with Tab by default) |
| The same tests in Firefox, in a Linux container | 50 passed |
| Browser tests against the real containers (`npm run e2e:real`) | 17 passed |
| Backend: unit and security tests | 581 passed, 1 skipped (macOS has no `RLIMIT_AS`) |
| Backend: integration tests | 447 passed, 1 skipped (a timing measurement that is off by default) |
| Backend: isolation of the document services | 78 passed |
| ruff, mypy, bandit | No findings |
| `npm audit`, `pip-audit` | No known vulnerabilities |
| Trivy, all six images, high and critical with a fix available | No findings, with the known false alarm in `trivy-secret.yaml` excluded |

## What was checked

| Area | Checks |
|---|---|
| **Customers and roles** ([`access.spec.ts`](../frontend/tests/e2e-real/access.spec.ts)) | Every endpoint of the API is in a table, and the test fails if one is missing. Strangers get exactly the reply for something that does not exist; 401 without a token; 403 beyond the role; foreign document ids in a question are refused |
| **People** ([`people.spec.ts`](../frontend/tests/e2e-real/people.spec.ts)) | A role or membership taken away counts at once, also in an open page. The next person at the same browser sees nothing of the one before |
| **Sessions** ([`session.spec.ts`](../frontend/tests/e2e-real/session.spec.ts)) | Reload, many tabs at once, sign-out |
| **Hostile content** ([`attacks.spec.ts`](../frontend/tests/e2e/attacks.spec.ts)) | Scripts, links and direction characters in every text field of the API stay plain text. Hostile addresses open nothing harmful |
| **Secrets** ([`secrets.spec.ts`](../frontend/tests/e2e-real/secrets.spec.ts)) | After ordinary use, no password, token, email, file name or question is in browser storage, addresses or container logs. The web image has no secrets or source files, runs as non-root and reaches neither the database nor the search index. None of the local secrets is in a file to be committed |
| **Web container** | Security headers, hidden health page, foreign `Host` and `Origin`, uploads up to 50 MB, faked client addresses |
| **Failures** ([`outages.spec.ts`](../frontend/tests/e2e-real/outages.spec.ts), [`ask.spec.ts`](../frontend/tests/e2e-real/ask.spec.ts)) | Search index, embedder, PDF check, worker, database and API each failed. The app said so, invented nothing, and worked again afterwards without a new sign-in |

## Not tested

- **The real language model**, the quality of answers, and text really read from PDFs.
- **CI**, and any hosting with HTTPS and a TLS proxy in front. The `Secure` cookie, HSTS and the client address have to be checked again there.
- **Checks by people:** VoiceOver, a real phone, a Hindi reader. See [Accessibility](frontend.md#accessibility).
- **Load:** many users at once, long lists, and how long the API holds out against finding 2.
- **The real containers in Safari or Firefox.** Those tests use Chromium only.
- **An independent security test.** The people who built this also wrote these tests.

## Missing before real users

- Password reset and email verification. Neither has an endpoint.
- HTTPS hosting, monitoring, and backups with a tried-out restore.
- A decision on whether real documents may go to Anthropic.
