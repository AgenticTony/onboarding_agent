# AI Client Discovery Portal

A multi-client web application in which a client describes a software project to an AI interview agent, and a development organisation receives an approved, evidence-backed requirements document and a handover package. The client can answer by text; voice follows on the same engine.

**Status:** in build since 2026-12-14, and not open to clients yet. Which work orders are merged is in the queue table of `BUILD-ORDER.md`. M1 is the text-first release, in English and Swedish; see the milestone table in `PRD.md` §12. The repository is public: nothing confidential belongs in it.

## Start here

| If you want to | Read |
|---|---|
| Know what is being built and for whom | `PRD.md` |
| Understand how it fits together | `ARCHITECTURE.md` |
| Build the next thing | `BUILD-ORDER.md`, then `CLAUDE.md` for the protocol every session follows |
| Know why a choice was made, or what is still undecided | `DECISIONS.md` |
| Run the factory against this repository | `.factory/tasks.json` and `.factory/project.yaml` |
| Run the backend locally | The next section |
| Run the frontend locally | `frontend/README.md` |

## Backend

Python 3.12, FastAPI, one application factory, JSON errors, request ids. Everything runs offline; no credentials, no keys.

```bash
# from a clean clone, at the repository root
python3.12 -m venv backend/.venv
backend/.venv/bin/pip install -r backend/requirements.dev.lock

# lint
backend/.venv/bin/ruff check backend/app backend/tests backend/scripts

# test, both legs: sqlite always, offline; Postgres when
# PORTAL_TEST_DATABASE_URL names a database ending in _test or _ci
cd backend && PORTAL_TEST_DATABASE_URL="" PYTHONPATH=. \
  .venv/bin/python -m pytest tests/ -q && cd ..
cd backend && PORTAL_TEST_DATABASE_URL=postgresql://postgres@localhost:15433/postgres_ci \
  PYTHONPATH=. .venv/bin/python -m pytest tests/ -q \
  --junitxml=/tmp/pytest-postgres.xml && cd ..

# run: copy backend/.env.example to backend/.env first — with nothing set,
# the service boots in production mode (fail closed) and serves no API
# reference. Then open http://localhost:8000/health
cd backend && .venv/bin/uvicorn app.main:app --reload
```

Configuration is one `Settings` class with the `PORTAL_` prefix: unknown keys are refused, and a misspelled `PORTAL_*` variable stops boot, naming the variable and the nearest setting. `PORTAL_ENV` defaults to `production` and fails closed — `dev` is opted in through `backend/.env` (copy it from `backend/.env.example`) and `test` belongs to the suite alone. Variables owned by other tools (`ANTHROPIC_API_KEY`, `SENTRY_DSN`, `RENDER_GIT_BRANCH`, `NEXT_TELEMETRY_DISABLED`) keep their names.

`PORTAL_SUPABASE_URL` is the Supabase project URL (`https://<project>.supabase.co`). The authenticated routes under `/api/v1` verify access tokens against that project's JWKS, so without it they answer 503. None of the settings below is required at boot yet; WO-30 adds them to the production checklist, and each fails closed where it is used.

| Setting | What it is for |
|---|---|
| `PORTAL_SUPABASE_SERVICE_KEY` | The server-side service key (`service_role` or `sb_secret_`), read by the bootstrap command and by invitation acceptance (which checks that the accepting account's address is confirmed). Must be set in production: an acceptance whose address is not in the cache asks Supabase through this key, and unset, every such acceptance answers 503. Never the publishable key. |
| `PORTAL_INVITATION_URL_BASE` | The public base of invitation links: a bare origin such as `https://app.example.com`, with no path, query or fragment. It is not validated. Unset or blank, creating an invitation answers 503 and writes nothing. |
| `PORTAL_INVITATION_DEFAULT_EXPIRY_DAYS` | The expiry, in whole days, of an invitation created without one. Default 14; must be 1 to 90. |
| `PORTAL_RATE_LIMIT_ADDRESS_MAX`, `PORTAL_RATE_LIMIT_ADDRESS_WINDOW_SECONDS` | The invitation preview and acceptance routes' per-source-address budget: at most `MAX` attempts in any `WINDOW_SECONDS` seconds, one such budget per route (`preview` and `accept` keep their own, and the address route spends the preview's). Defaults 30 and 600. |
| `PORTAL_RATE_LIMIT_TOKEN_MAX`, `PORTAL_RATE_LIMIT_TOKEN_WINDOW_SECONDS` | The same routes' per-token budget, one per route as the address budget is. Defaults 10 and 600. Attempts are counted, not successes: an unknown token consumes its allowance exactly like a known one. |
| `PORTAL_EMAIL_CONFIRMATION_CACHE_TTL_SECONDS` | How long a confirmed email address is remembered per user before the acceptance route asks Supabase again. Default 300; a value above 300 refuses to load, because a user who confirms their address must be accepted on their next attempt. |
| `PORTAL_TRUSTED_PROXY_CIDRS` | Comma-separated networks whose socket peer is trusted to have forwarded the request; a bare address is one exact proxy. A network matching every address (`0.0.0.0/0`, `::/0`) refuses to load — it would empty the per-address budget. Unset by default; unset is honest only without a proxy, because behind any proxy the socket peer is the proxy and every client shares its one budget. Production sets this, or the bridge's pair below. |
| `PORTAL_BRIDGE_SECRET` | The shared secret the frontend bridge sends in `X-Portal-Bridge-Secret`; presenting it correctly also makes the client-address header trusted. Unset by default; production sets it together with `PORTAL_CLIENT_ADDRESS_HEADER=X-Portal-Client-Address` so each browser keeps its own budget. |
| `PORTAL_CLIENT_ADDRESS_HEADER` | The header a trusted proxy or the bridge carries the client's address in (the bridge sends `X-Portal-Client-Address`). Read only when the proxy or bridge proof held; an unparseable value falls back to the peer. Unset by default. |
| `PORTAL_LLM_PROVIDER` | `anthropic` or `fake`. The default is `fake`, which the application refuses in production. |
| `PORTAL_ANTHROPIC_API_KEY` | The model provider's key. The SDK's own `ANTHROPIC_API_KEY` is never read. |
| `PORTAL_ANTHROPIC_BASE_URL` | A bare HTTPS origin, scheme and host only. The SDK reads its own `ANTHROPIC_BASE_URL` when none is passed, so the application always passes this one. |
| `PORTAL_ANTHROPIC_MAX_RETRIES`, `PORTAL_ANTHROPIC_TIMEOUT_SECONDS` | The SDK client's retry budget (0-10) and overall timeout (up to 600 s), which owns every HTTP retry. Defaults 2 and 120. |
| `PORTAL_DEBUG` | Debug mode, off by default. No code reads it yet; WO-27 makes a production boot refuse to start with it set. |
| `PORTAL_RUN_LLM_SMOKE` | `1` opts the live smoke test in. It is skipped by default and never runs in CI. |
| `PORTAL_LLM_MALFORMED_RETRY_LIMIT`, `PORTAL_LLM_MALFORMED_RETRY_BACKOFF_SECONDS` | The bounded retry for the one failure the SDK cannot retry — a malformed structured response, which arrives as HTTP 200: retried at most the limit times (0-5, default 1), waiting the back-off between attempts (0-30 s, default 0.5 s). |
| `PORTAL_LLM_DEFAULT_MONTHLY_TOKEN_BUDGET`, `PORTAL_LLM_DEFAULT_MONTHLY_COST_BUDGET` | The monthly budgets that bound an organisation whose own budget columns are NULL (defaults 2,000,000 tokens and $25.00). The default is not frozen into the database: a new value applies to every such organisation as soon as the process has loaded it — no migration, no change to any row. An organisation with explicit budgets is bounded by them instead. |
| `PORTAL_LLM_GATE_MAX_IN_FLIGHT`, `PORTAL_LLM_GATE_RESERVED_INTERACTIVE`, `PORTAL_LLM_GATE_WAIT_SECONDS` | The process-wide model-call gate: at most this many calls at once (1-64, default 4), this many seats reserved for the interactive purposes (default 1, below the cap), and this long a wait for a seat before the typed timeout (0-300 s, default 30). |
| `PORTAL_JOBS_DRAINER` | How the background job queue is drained: `off` (default — no drainer thread; tests and CI drive `drain_once` directly) or `thread` (one drainer thread inside the API process, started at startup and stopped at shutdown). The third way, `python -m app.worker`, runs the same drainer loop in the foreground as its own process and reads no setting. |
| `PORTAL_INTERVIEW_MESSAGE_MAX_LENGTH` | The interview message length cap, counted in code points — one emoji is one, a combining mark is one of its own. Default 8000; at most 20000, the extraction seam's own per-message maximum, so a message the API accepted always passes the seam. |
| `PORTAL_INTERVIEW_MAX_MESSAGES_PER_SESSION` | At most this many messages per session; the turn that would push the session past it is refused with 409. Default 200. The check reserves room for the reply, because one turn stores two messages. |
| `PORTAL_INTERVIEW_TURN_RATE_LIMIT`, `PORTAL_INTERVIEW_TURN_RATE_WINDOW_SECONDS` | The per-user turn budget: at most N turns in any window of W seconds (defaults 30 and 60), through the same sliding-window limiter as the invitation budgets; the refusal carries the exact whole-second `Retry-After`. |
| `PORTAL_INTERVIEW_TURN_TIMEOUT_SECONDS` | The turn's wall-clock deadline, default 240 s. The bridge's streamed-response ceiling is 300 s; the SDK's own worst case (120 s provider timeout, two retries) is 360 s, which is why the application owns the tighter deadline. Bounded at 290 so any configured value stays inside the ceiling. |
| `PORTAL_INTERVIEW_TRANSCRIPT_WINDOW_MESSAGES` | How much of the transcript the reply prompt carries — the most recent N messages (default 20), so a long interview cannot grow the prompt without limit. The extraction reads each turn's own messages directly and is not bounded by this. |
| `PORTAL_INTERVIEW_HEARTBEAT_SECONDS` | While the provider yields nothing, the turn's stream sends a heartbeat comment this many seconds apart (default 5), so no proxy or client times a slow reply out. |
| `PORTAL_STORAGE_BUCKET` | The one private Supabase Storage bucket every document lives in (default `documents`); the quarantine and clean prefixes inside it carry the lifecycle. The storage seam fails closed — 503, nothing written — while `PORTAL_SUPABASE_URL` and `PORTAL_SUPABASE_SERVICE_KEY` are unset, which is every test and CI boot. |
| `PORTAL_UPLOAD_MAX_BYTES` | The upload size limit, enforced while the request streams (default 4,194,304 = 4 MiB, per ADR-033). At most 4,400,000: the bridge platform answers 413 for request bodies over 4.5 MB before the application sees them, so the limit plus the multipart envelope around the file (a few hundred bytes) must stay under that, and the bound leaves 100 KiB of headroom for it. |
| `PORTAL_UPLOAD_PIXEL_CAP` | The most pixels an uploaded image's dimensions may multiply to (default 40,000,000): the decompression-bomb guard, judged on the header's claim before any pixel is decoded. Width alone and height alone are never capped — a long thin scan is a document. |
| `PORTAL_UPLOAD_MAX_IN_FLIGHT` | How many uploads may be open at once (default 8): each holds an in-flight slot for its request's lifetime (and a relayed upload additionally holds one dedicated-executor thread while its storage PUT is open), so clients holding uploads open cannot stall the API's request pool. An upload past the bound answers 429 with a `Retry-After` hint. |
| `PORTAL_UPLOAD_MAX_IN_FLIGHT_PER_USER` | One user's share of the in-flight bound (default 4, half the default bound): past their share the user's own uploads answer 429 while other users' still go through. Sized to leave room for others while a client screen uploads a handful of files at once. |
| `PORTAL_UPLOAD_BODY_TIMEOUT_SECONDS` | How long an upload may run from the moment it takes its slot (default 60 s): clients that send no body, parked and trickling clients alike are answered with 408 inside the budget, their partial object removed and slot returned. Sixty seconds carries a full 4 MiB upload over a slow mobile link; a slowloris hold is cut at one minute per slot. |

The three trust settings above decide the source address the invitation routes' rate limiter keys on, and nothing else in the application reads a forwarded header. **`FORWARDED_ALLOW_IPS` (and uvicorn's `--forwarded-allow-ips`) must stay unset**: uvicorn rewrites the socket peer with the `X-Forwarded-For` value of every peer it trusts — loopback peers even when the variable is unset, whatever it lists when it is set — so with it set (or from a loopback deployment) a forwarded address would arrive as the "socket peer" and be believed without the application's rule having said so. Unset, on a non-loopback deployment, the peer the application sees is the connection's peer, and the trust settings above are the single source of truth for whose forwarding is believed. Behind any proxy — the frontend bridge, Render's edge, anything — that peer is the proxy itself: with all three unset, every client shares the proxy's one per-address budget and one busy visitor locks out every invitee for the window, which is why a production boot with all three unset logs one warning naming them and the consequence, and why production sets the bridge's pair (`PORTAL_BRIDGE_SECRET` with `PORTAL_CLIENT_ADDRESS_HEADER=X-Portal-Client-Address`) or the proxy networks.

The first organisation and its owner are created from a terminal, never over HTTP, because nothing exists yet that could authorise the call:

```bash
cd backend && python -m app.cli bootstrap-owner --email <owner> --org "<organisation name>"
```

It needs `PORTAL_SUPABASE_URL` and `PORTAL_SUPABASE_SERVICE_KEY`, and it refuses before any write when the key is unset. It is idempotent: running it twice changes nothing.

An invited person accepts over HTTP, not the terminal: the invitation link opens the public preview (`POST /api/v1/invitations/preview` — the project, the organisation, a masked mailbox, a status), and acceptance (`POST /api/v1/invitations/accept`) requires a verified session whose Supabase-confirmed address is the invitation's mailbox. Between the two, the frontend's server signs the person in with a code sent to the invited address, which it reads from `POST /api/v1/invitations/address`: that route answers the address for a `valid` or `used` invitation and the preview's 404 for anything else, it is called server to server only, and the browser bridge refuses it, so the page never learns more than the masked mailbox. All three routes are rate limited per source address and per token, with the window in the database; the address route spends the preview's budgets. A project member records consent to the current privacy notice through `POST /api/v1/consents`; the notice's text is `legal/privacy-notice-v1.md`, a draft the owner reviews before any client is invited.

The database is `PORTAL_DATABASE_URL`: SQLite for local development (`sqlite:///./dev.db` in the example environment), Postgres in production, where it is required — a production boot without it fails, naming the setting. Migrations are Alembic; the policy package (fail-closed revoke, then the member policies) is applied by the migrations through the one `apply_rls` entry point — which the Postgres trap tests also re-apply to keep a warm test database honest:

```bash
cd backend && PORTAL_ENV=dev PORTAL_DATABASE_URL=sqlite:///./dev.db \
  .venv/bin/alembic upgrade head    # or: downgrade base, check for drift
```

Row-level security is proved only on the Postgres leg: the trap tests run as the `authenticated` role with a subject claim against two organisations, and that leg refuses any skipped test (CI parses the JUnit report `--junitxml` writes). For a local Postgres leg, run a disposable `postgres:17` and point `PORTAL_TEST_DATABASE_URL` at it — the database name must end in `_test` or `_ci`, or the bootstrap refuses it:

```bash
docker run --rm -d --name portal-postgres -p 15433:5432 \
  -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=postgres_ci postgres:17
```

Background jobs live in the `jobs` table and are drained by one loop with three ways to run (WO-13): no drainer by default (`PORTAL_JOBS_DRAINER` unset or `off` — tests and CI drive `drain_once` directly), an in-process thread in the API (`PORTAL_JOBS_DRAINER=thread`, started and stopped by the application's lifespan), or a foreground worker as its own process:

```bash
cd backend && .venv/bin/python -m app.worker   # drains until SIGINT/SIGTERM
```

The production image carries the application and the production lock only:

```bash
docker build -t oap-backend backend/
# the image boots in production, and production requires a database URL;
# /health answers 200 with no database running — engines connect lazily
docker run --rm -d -p 8000:8000 \
  -e PORTAL_DATABASE_URL=postgresql://postgres@localhost:5432/portal_check \
  oap-backend
curl http://localhost:8000/health
```

## Repository

```
PRD.md  ARCHITECTURE.md  BUILD-ORDER.md  DECISIONS.md  CLAUDE.md   the plan
.factory/        the work orders as a machine contract and the project adapter
scripts/         check_queue_sync.py: keeps the build order and the contract equal
backend/         FastAPI service: app factory, settings, JSON logging, error shape, database core and row-level security
frontend/        Next.js application: App Router, design tokens, primitives, i18n, Vercel config; http-only session cookie, server-side API bridge, gated admin and client shells
voice/           LiveKit voice agent (from M2)
docs/  legal/  ops/   created by the work orders that need them
```

## Two ways the work gets built

Work orders are built in parallel sessions, each in its own worktree, briefed and reviewed by an orchestrator session, and merged by the owner. They are written in the Software Factory's contract format so that whichever are still open can run through the factory later. `BUILD-ORDER.md` has the schedule and `CLAUDE.md` the protocol every session follows.

The repository also has a graphify knowledge graph, kept locally in the main checkout and queried by sessions before they search; see `CLAUDE.md`.

## Checks

```bash
python3 backend/scripts/check_dev_lock.py   # requirements.txt and the two locks agree
python3 scripts/check_queue_sync.py        # BUILD-ORDER.md and .factory/tasks.json agree
```

Locks are generated, never edited by hand: each is `pip freeze` of a clean Python 3.12 virtual environment, and `backend/scripts/check_dev_lock.py` documents exactly how to regenerate them.