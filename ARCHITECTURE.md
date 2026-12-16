# Architecture — AI Client Discovery Portal

**Status:** the living design for M1, in build since 2026-12-14. WO-33 marks each part built or planned as M1 closes; until then, which parts exist is in the queue table of `BUILD-ORDER.md`. This document owns the technical shape, the stack, the data model, the security boundaries, the data flows and the known limits. It does not own when things are built (`BUILD-ORDER.md`) or why (`DECISIONS.md`).

Facts about third-party services were checked against their documentation on 2026-12-13 and are marked **checked**. Anything marked *verify* is a build-time check named in a work order.

---

## 1. The shape in one page

One requirements engine, several ways of feeding it, one controlled exit.

```
 browser ── first-party cookie ──▶ Next.js on Vercel (functions in fra1)
                                   admin workspace · client portal · API bridge /api/[...path]
                                          │ Supabase Auth                 │ same-origin calls, forwarded
                                          │ (PKCE, email code or link)    │ with the server-held token
                                          ▼                               ▼
                                   Supabase Auth (EU region)     FastAPI on Render (Frankfurt)
                                                                 ├─ auth/        token → principal
                                                                 ├─ discovery/   THE ENGINE (no model, no database of its own)
                                                                 ├─ interview/   turns and the stream
                                                                 ├─ llm/         one adapter ──────────▶ Anthropic API
                                                                 ├─ documents/   quarantine → scan → extract
                                                                 ├─ prd/ · review/ · approvals/ · handover/
                                                                 ├─ jobs/        Postgres-backed queue ◀── worker (same image)
                                                                 └─ audit/ · retention/ · observability/
                                          │ request path: role `authenticated` + subject claim
                                          │ service path (jobs, boot): table owner
                                          ▼
                                   Supabase Postgres: row-level security on every tenant table
 Supabase Storage (private bucket) ◀── uploads land in quarantine, promoted after a clean scan
 LiveKit Cloud (M2)             ◀── voice agent: speech → the same turn API → speech
```

Five principles carry the design:

1. **The engine owns the requirements; channels only collect.** Text, voice and documents all end in the same message and requirement records. Replacing a channel changes nothing the engine does.
2. **The model proposes; code decides.** A model never writes a status, never confirms a requirement and never calls a tool with a side effect. Everything it returns is checked against the source before it is stored.
3. **Isolation is a property of the database.** A request cannot read another organisation's or another client's rows even if a query forgets its `WHERE`.
4. **The record is the truth; documents are views.** A PRD is rendered from requirement records and hashed. An approval binds to that hash.
5. **The portal proposes work and authorises nothing.** It can export a handover; only the factory's own gates can start development.

---

## 2. Stack, and why

| Layer | Choice | Why | Alternative rejected |
|---|---|---|---|
| API | Python 3.12, FastAPI, SQLAlchemy 2 (synchronous), Alembic, psycopg 3 | The owner's proven stack (JobFinderOS) and the factory's default template; synchronous code keeps the row-level-security session model simple | Async SQLAlchemy: no gain at this scale, harder transaction discipline |
| Database, auth, files | Supabase: Postgres, Auth, Storage | One EU-pinned provider for the three things every screen needs; Auth gives email one-time codes without a mail stack of our own | Separate Postgres + an auth library + an object store: three more processors to govern |
| Frontend | Next.js (App Router), React, TypeScript strict, Tailwind, a few primitives, typed i18n | Server-gated shells and one origin for the browser | A separate SPA: no server-held session |
| Model | Claude API through one adapter (`anthropic` SDK) | Structured output and tool-free single calls suit extraction; the adapter keeps it replaceable | An agent framework: nothing here needs an open-ended loop |
| Voice (M2) | LiveKit Agents (Python) on LiveKit Cloud | Browser real-time media, control over the conversation, provider choice | Managed voice-agent products: less control over state |
| Queue | A table in Postgres with leases | Enough for this volume; no broker to run | Redis: another service for no measured need |
| Documents | pypdf and pdfplumber, python-docx, openpyxl, defusedxml, Pillow | Permissive licences | PyMuPDF: AGPL (incompatible with a commercial product) |
| Generated documents | Markdown and JSON, rendered by Jinja2 templates | Deterministic, diffable, hashable | ReportLab or a PDF library: layout cost for a v1 nobody prints |
| Scanning | Structural rules and YARA always; ClamAV when configured | Runs anywhere without another service | A scanning API: client documents would leave the product |
| Observability | Sentry for errors, traces and logs; JSON logs to stdout | One tool the owner already runs | A separate OpenTelemetry backend |
| Hosting | Vercel (application, `fra1`), Render (API, Frankfurt), Supabase (EU region) | Cheapest set that keeps compute and data in the EU | Azure: deferred by the owner for cost |
| Tests | pytest on SQLite and Postgres; Node's built-in test runner with `tsx` as its loader; Playwright | Three legs that each prove a different thing (§13) | A single leg: either slow or blind |

---

## 3. Repository layout

```
backend/
  app/
    main.py            application factory, middleware, router registration
    core/              config.py · database.py · rls/ (the policy package) · security.py
                       ratelimit.py · logging.py · boot.py
    api/               deps.py (principal dependencies) · v1/ (routers)
    models/            ORM models, one module per bounded context
    auth/              token verification and principals
    organisations/ clients/ projects/ invitations/
    discovery/         framework/ · coverage.py · statuses.py · planner.py · validation/
                       extraction/ · findings/ · complexity.py · document_grounding.py
                       · languages.py
    interview/         sessions and turns (server-sent events)
    llm/               providers/ · prompts/ · registry · ledger · budget
    documents/         uploads · storage client · scanning/ · extraction/
    prd/ review/ approvals/ handover/ retention/ audit/ observability/ voice/ architecture/
    jobs/              queue, drainer, worker entry point, handlers/
    integrations/      Supabase Admin, Storage, clamd, LiveKit, factory
  alembic/  tests/  scripts/  ruff.toml  requirements*.txt|lock  Dockerfile
frontend/
  src/app/             admin/ · p/ (client portal) · invite/ · auth/ · login/ · api/ (the bridge)
  src/components/      ui · shell · admin · client · interview · uploads · review · voice · privacy
  src/lib/             supabase · auth · api · sse · markdown · livekit
  src/i18n/  tests/ (Node)  e2e/ (Playwright)
voice/                 spike/ (M2 entry) · agent/
ops/  docs/  legal/  scripts/
graphify-out/         knowledge graph of the repository; local only, never committed (ADR-025)
.factory/              tasks.json · project.yaml · baselines.json
```

Routers live at `backend/app/api/v1/`; a migration is a file under `backend/alembic/versions/`; the policies for every tenant table live in `backend/app/core/rls/` and nowhere else.

### Configuration

Every setting the application owns is a field of one `Settings` class (pydantic-settings) with the prefix `PORTAL_`: `PORTAL_ENV`, `PORTAL_DEBUG`, `PORTAL_LLM_PROVIDER`, `PORTAL_TEST_DATABASE_URL` and so on. A key that matches no setting is refused when it comes from the environment file. pydantic-settings ignores a misspelled variable in the process environment (**checked** against its documentation on 2026-12-13), so boot adds its own guard: any `PORTAL_*` variable that matches no setting stops the application and names the variable and the nearest setting. Variables owned by other tools keep their names (`ANTHROPIC_API_KEY`, `SENTRY_DSN`, `RENDER_GIT_BRANCH`, `NEXT_TELEMETRY_DISABLED`) and are never defined under the prefix. The frontend's one server-side setting follows the same rule (`PORTAL_API_BASE_URL`). See ADR-026.

The default environment is `production`; `dev` and `test` are opt-in through `PORTAL_ENV`. A deployment that forgets the variable therefore fails closed: no API reference, and every setting required in production is enforced (ADR-030).

---

## 4. Identity, tenancy and access control

### Principals

Supabase Auth owns identities. The API verifies the access token (signature against the project JWKS, issuer, audience) and then resolves the caller from membership rows. Identity never comes from a header, a cookie, a request body or an editable token claim.

| Principal | Comes from | Sees |
|---|---|---|
| Organisation member (`owner`, `admin`, `analyst`, `viewer`) | `org_members` row, active | Everything in their organisation, in every client's project |
| Project member (a client) | `project_members` row, active | Exactly the project the membership names |
| Service (jobs, boot, scripts) | No user: the table owner | Everything, scoped explicitly by the job |

A valid token with no membership is `403 not_a_member`. A suspended membership counts as none.

### How isolation is enforced

Every tenant table carries a non-null `organisation_id`. Row-level security is enabled and forced on each one, and the policies are applied from one package by the migrations and by the test bootstrap.

- **Request path.** Each request transaction sets role `authenticated` and the subject claim of the verified principal. Policies read the subject and the membership tables; with no subject they match nothing. The request session is a dependency with `yield` that commits, so it is declared with `scope="function"` — the commit finishes before the reply that reports the write leaves the server.
- **Service path.** Jobs and boot run as the table owner, where row-level security is not enforced, and scope every statement by organisation and project themselves. That is a discipline, not a guarantee: the isolation tests cover jobs explicitly.
- **No Data API.** The browser never queries PostgREST. `anon` is granted nothing and the `public` schema is not exposed through the Data API (*owner step*, WO-30).
- **Helper functions** used by policies live in a private schema that no API exposes.

### Invitation tokens

An invitation carries a 32-byte secret from `secrets.token_urlsafe(32)`: 43 URL-safe characters, placed in the link as `{base}/invite/{token}`. The database stores only its SHA-256 hexdigest, taken over those 43 characters as ASCII, which is the form a client presents back, and never over the raw bytes. On the server the raw token exists only in the creating request and in the one response that returns the URL: no list, log, audit row or error carries it, and the server cannot recover it afterwards. Acceptance (WO-07) hashes the presented text the same way to find the row; the token itself is never a lookup key.

One address holds one pending invitation per project. The pair key is the case-folded address (`email_key`), the display column keeps the address as entered, and a partial unique index on `(project_id, email_key)` holds the rule when two creations race. An address whose case-folded form would exceed 255 characters is refused with 422 before anything is written.

### Policy matrix (design intent; WO-04 and each owning order make it exact)

| Table | Organisation member | Project member (client) |
|---|---|---|
| `organisations`, `org_members`, `clients`, `invitations`, `project_members` | read and write by role | no access |
| `projects` | read and write | read, own project |
| `discovery_sessions` | read and write | read and pause, own project |
| `messages` | read | read; insert own messages |
| `requirements`, `requirement_evidence`, `open_questions` | read and write | read; update only the confirmation columns |
| `findings`, `finding_requirements` | read and write | no access: clients meet findings as interview questions |
| `documents` | read and write | read; insert own uploads |
| `document_extractions`, `ai_calls`, `jobs` | read (`jobs`: none) | none |
| `document_versions` | read and write | read a version that is in client review |
| `approvals`, `change_requests` | read and write | insert own decisions and requests |
| `consents`, `privacy_requests` | read | read own; insert own |
| `factory_handovers` | read and write | none |
| `audit_events` | insert and read | none |

`audit_events` is append-only for every role: a trigger refuses `UPDATE` and `DELETE`.

---

## 5. The requirements engine

The engine is ordinary code. It holds no model and no database connection, so completion is a fact that can be tested rather than a feeling a model reports.

### Framework (`discovery/framework/v1.py`)

The ten discovery areas of PRD §3, each with named slots marked essential or optional, and a `framework_version`. A released version is immutable; a change is a new version, and every coverage snapshot names the version it was computed with.

Version 1 (`discovery/framework/v1.py`, WO-11 S1) holds ten areas and 45 slots. Each slot traces to one question in PRD §3, each essential slot names the requirement kind it produces, and the kinds are the eleven extraction kinds of PRD §4.1 plus `business_context` for the descriptive questions of §3.1. The PRD question about what would be useful but not essential is not a slot: it is the requirement's priority. The authority for the slot list is the framework module itself, whose `(slot, essential, kind)` triples are pinned by `test_wo11.py::test_ac_1`; change a slot there and in the pin together, never in this document alone.

### Coverage and completion

`compute_coverage(framework, requirements, open_questions)` is pure: per area and per slot it returns `unaddressed`, `partial`, `covered` or `unresolved`, plus the missing essential slots. The interview may end when every essential slot is covered or explicitly unresolved and no contradiction is open.

A slot is `covered` when a `confirmed` or `derived` requirement addresses it and no open clarification blocks it, and `partial` when an open clarification blocks it or only a `proposed` or `assumed` requirement addresses it. It is `unresolved` only when something explicitly marks it so and nothing blocks it: an open clarification re-opens it, which is what keeps coverage monotonic, since confirming a requirement can then lower nothing. A `rejected` requirement never counts. An area takes its weakest slot.

### Requirement statuses

The six statuses of PRD §4.2 with a closed transition table:

| From | To | Who |
|---|---|---|
| (new) | `proposed`, `derived` or `unresolved` | a job, after validation |
| (new) | `proposed`, or `confirmed` when the user states the client agreed | an organisation member, by hand |
| `proposed` | `derived` | a job, when a verified quote later supports it |
| `proposed`, `derived`, `unresolved` | `confirmed` | a client (confirm control) or an organisation member |
| `proposed`, `derived`, `unresolved` | `assumed` | a job or an organisation member, when marking an inference |
| `assumed` | `confirmed` or `rejected` | a client, or an organisation member |
| any open status | `rejected` | a client correction or an organisation member; never a job |
| `rejected` | — | terminal |

No code path lets a job or a model create or set a requirement to `confirmed`. An illegal transition raises and writes nothing.

The table is enforced in two places. The transition table in `discovery/statuses.py` stops a job, and the database stops a client: a `BEFORE UPDATE` trigger on `requirements` and `open_questions` holds a project member to the confirmation columns, refuses any status a client may not set, and stamps who confirmed and when itself, so a client can neither edit a requirement's text nor name another person as its confirmer. An organisation writer on the request path and the service path are not restricted. This also means a client cannot mark a question `unresolved`: that is the organisation's judgement, and it feeds the completion gate.

### Extraction: what the model returns and what survives

After each turn a job reads the new messages and asks the model for candidates, updates, contradictions and clarifications as structured output. Then every item is checked on the server:

- an evidence quote must be a verbatim substring of the cited message, whitespace-normalised;
- a slot id must exist in the session's framework version;
- an updated id must belong to the project.

An item that fails is dropped and counted, never stored. Status is then assigned by rules: a verified quote makes `derived`; an inference makes `proposed` at most; a clarification the client could not answer makes `unresolved`.

### Planning a turn

`plan_next(coverage, recent_slots, findings)` decides what the next question is about: open contradictions first, then uncovered essential slots, then partial areas, never a slot covered in the last two turns. The model phrases the question in the project's language and nothing more.

The plan is pure and deterministic. It names the slots to address, the open findings the reply must raise (a contradiction first, then a clarification), and the slots it must not ask again. A slot is protected when the coverage snapshot says it is `covered` and it appears in `recent_slots`. **`recent_slots` carries exactly the slot ids the preceding turn targeted**, so "the last two turns" means the exchange being planned together with the turn before it; a slot targeted two or more turns ago is eligible again. A `partial` slot is never protected, because it is not settled. The rule is membership: passing more than the previous turn's targets protects every covered slot named, which fails safe. The interview API (WO-14) passes the previous plan's slots and nothing else.

`can_complete(coverage, findings)` is the single completion gate: true only when every essential slot is `covered` or `unresolved` and no `contradiction` finding is open. No other finding type blocks, an open `missing_essential` finding included, because coverage is the authority on what is missing. Both functions refuse anything that is not a validated finding record, so a database row passed straight in stops the call instead of being ignored.

### Languages

The interface and the interview ship in English and Swedish (ADR-015). A project has one interview language; Swedish replies keep English technical terms as the client said them (WO-20).

### Untrusted content

Everything a client says or uploads is data. The model receives it wrapped in explicit untrusted-data delimiters with the instruction that it may quote it and never follow it. The model has no tools in M1, so there is nothing for an instruction in a document to trigger.

### Findings and complexity

Finding types are the seven of PRD §4.3, and their ids follow its bullets in order: `missing_essential`, `contradiction`, `ambiguity`, `unrealistic_expectation`, `unclear_acceptance`, `security_privacy_risk`, `unclear_boundary`. Missing essential slots come from the coverage engine; the six judgement types may be added by the model only with a verbatim quote and existing requirement ids. A project member has no access to the `findings` table at all. The requirements a finding is about are linked to it through `finding_requirements`, one row per requirement (WO-13 S2: a reported contradiction opens one finding linked to each distinct requirement it names); the links are part of the finding, so a project member has no access to them either. Each open finding becomes a follow-up question. The complexity level (1 to 4) is a label with reasons and cited requirement ids, stored as preliminary and never shown as a time or cost estimate.

---

## 6. Documents

A document is client-provided information and nothing more.

```
upload (streamed, limits enforced while streaming)
  → type from content, file name sanitised, images decoded under a pixel cap
  → Storage: quarantine/<organisation>/<project>/<document>/   status: quarantined
  → scan job: structural rules · YARA · ClamAV when configured
       infected → rejected (never downloadable)     unknown or error → stays in quarantine
       clean   → Storage: clean/…                   status: clean
  → extraction job: text with anchors; images and scanned pages described by the vision model
  → grounding job: candidate requirements as `proposed`, with verbatim quotes and offsets
```

Rules: quarantined, rejected and failed documents are neither downloadable nor offered to the model. Downloads are five-minute signed URLs served as attachments with `nosniff`. Originals are never modified. DOCX and XLSX are opened as size-capped archives and refused if any XML part carries a DOCTYPE or ENTITY declaration. Scan policy `strict` requires a reachable ClamAV and fails closed; `standard` runs the engines that are available.

---

## 7. Documents for people: PRD, review, approval, handover

**The record is the truth.** A PRD is built by a pure function from requirement records, findings and the complexity assessment, and rendered to Markdown by templates. Only two narrative sections are model-written, and every paragraph there must cite the requirement ids it rests on; uncited numbers are removed.

**Versions and hashes.** Every generation stores an immutable `document_versions` row: version number, snapshot, Markdown, content hash (SHA-256 of the canonical JSON), framework version and prompt versions. Regenerating after a change creates a new version.

**The workflow.**

```
draft ── internal approval ──▶ client review ── client approval ──▶ approved
  ▲                                 │ amendment request
  └──── request for information ────┘        (back to the organisation)
```

- The organisation edits requirement records, not the document. Every edit marks the draft stale and requires regeneration.
- A client reads the version under review, confirms or rejects assumptions, requests amendments and approves. A client never edits text: a direct write to a statement is refused by the database.
- Each approval records version id, content hash, approver, time and the open items accepted as exceptions. The project is `approved` only when both approvals exist for the current hash.
- Any later change creates a new draft; earlier approvals stay recorded and stop counting.

**Handover package (schema version 1).** Project and organisation identifiers; the approved PRD in Markdown and structured form; requirements with status, priority and evidence references; acceptance criteria; constraints; risk register; accepted exceptions; supporting-material references (id, name, SHA-256); approval records. Requirement records map one to one onto the factory's task-record fields, so `candidate_work_orders` can be generated in M3 without a redesign. Submission and status synchronisation wait for the factory's intake contract (WO-44).

---

## 8. Background work

One Postgres-backed queue with leases: a job is claimed atomically, an expired lease is recoverable, failures retry with back-off up to a limit and then park as dead for the admin. Handlers are idempotent by job key. One drainer implementation runs as an in-process thread in the API, inline in tests, or as `python -m app.worker`. No model call happens while a database transaction is open.

Job kinds: `extract.turn`, `scan.document`, `extract.document`, `ground.document`, `gap.analyse`, `generate.prd`, `retention.sweep`.

---

## 9. Frontend

The browser talks to one origin. A catch-all route handler forwards same-origin `/api/*` calls to the FastAPI service with the session the server holds, against a path and method allowlist; response bodies stream through unchanged, so the interview's server-sent events pass the same way. The API therefore needs no cross-origin configuration and page scripts can never read a token.

- **Session.** PKCE flow: the whole Supabase session in an http-only, `SameSite=Lax`, `Secure` cookie, refreshed in the proxy; no Supabase client runs in the browser, so page scripts can read no token. Shells gate on the server.
- **Region.** Vercel runs functions in `iad1` (Washington, D.C., USA) by default **checked**; `frontend/vercel.json` pins them to `fra1` and a test fails if that changes. The file sits in `frontend/` because that is the Vercel project's Root Directory (ADR-028). Hobby-plan functions may run at most 300 seconds **checked**.
- **Type-check.** `npm run typecheck` runs `next typegen` and then `tsc`. Next's route types and `next-env.d.ts` exist only after typegen or a build (**checked** against its documentation on 2026-12-14), so a bare `tsc` before any build checks less than it appears to.
- **Stream.** A turn is a `POST` that returns `text/event-stream`; the parser is pure and tested on split and coalesced chunks.
- **Copy.** Every string goes through one typed i18n module; a test fails on hard-coded English.
- **Markdown.** Rendered as sanitised React; raw HTML is shown as text.

If Vercel's limits ever matter, the `apiFetch()` helper is the single place to switch to direct calls with a bearer token. That is a contingency, not a plan.

---

## 10. Data model

| Group | Tables |
|---|---|
| Organisations and access | `organisations`, `org_members`, `clients`, `projects`, `project_members`, `invitations` |
| Discovery | `discovery_sessions`, `messages`, `requirements`, `requirement_evidence`, `findings`, `finding_requirements`, `open_questions`, `consents` |
| Documents | `documents`, `document_extractions`, `document_versions` (PRD; architecture in M3) |
| Review | `approvals`, `change_requests` |
| Handover | `factory_handovers` |
| Operations | `jobs`, `ai_calls`, `audit_events`, `privacy_requests`, limiter buckets |
| Not tenant data | `alembic_version` |

Project status: `draft → invited → in_progress → discovery_complete → in_review → approved → handed_over`, with `archived` from any state and a way back from review to `in_progress`. A project moves from `draft` to `invited` when an invitation is created for it; a project in any other status keeps its status when a further invitation is created, and an archived project receives none. User identifiers are plain columns, not foreign keys into Supabase's `auth` schema, so the test database can be an ordinary Postgres.

---

## 11. Model configuration

- **Provider.** One `LLMClient` protocol: `anthropic` and `fake`. Production refuses `fake`.
- **Model.** `claude-opus-5-5` for every purpose unless the owner overrides one in settings. A cheaper model is the owner's decision, taken on numbers from the evaluation (WO-32).
- **Purposes.** A closed registry (interview reply, extraction, gap analysis, follow-up generation, complexity assessment, PRD narrative, document grounding, image description); each pins model, effort, output schema and token budget.
- **Prompts.** Template files with a content hash. A manifest is updated through a script and a protected test pins it, so a silent prompt edit fails CI.
- **Ledger.** Every call writes purpose, provider, model, prompt version, tokens, latency and outcome. No prompt or response content is stored.
- **Guards.** A monthly token and cost budget per organisation stops calls before they are sent; a concurrency gate with reserved slots for interactive purposes.
- **Residency.** The Claude API takes an `inference_geo` request parameter. Its only values are `"global"` and `"us"`, and the only workspace geo is `"us"` (**checked** against the data-residency page on 2026-12-14; US-only inference costs 1.1× the standard rate). There is no EU option, so model inference is a transfer outside the EU. It is disclosed as such, and every `ai_calls` row records where inference ran, which the response reports in `usage.inference_geo`. Retention terms: [Anthropic's API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention), not summarised here.

---

## 12. Hosting, regions and data flows

### Regions

| Service | Where it runs | Checked |
|---|---|---|
| Vercel | Functions in `fra1` (Frankfurt) once pinned; the default is `iad1` in the USA. Static assets are served from a global network of edge locations. | 2026-12-13 |
| Render | API in the Frankfurt region. Free instances have 0.1 CPU and 512 MB, spin down after 15 minutes without traffic and take about one minute to return. | 2026-12-13 |
| Supabase | Chosen at project creation and **cannot be changed**: `eu-central-1` (Frankfurt) or `eu-north-1` (Stockholm) are specific EU regions. The general "Europe" grouping also includes London and Zurich. Postgres, Auth and Storage sit in that region. | 2026-12-13 |
| LiveKit Cloud (M2) | Project data region chosen at creation and immutable: "European Union (Frankfurt)". Agents deploy to `eu-central`. Inference region restriction applies only to agents deployed on LiveKit Cloud. Media can transit outside the EU without being stored unless strict region pinning is on (not available on every plan). | 2026-12-13 |

Decided (ADR-016): Frankfurt (`eu-central-1`), beside the Render service and the LiveKit data region. WO-30 creates the project there, and the region cannot be changed afterwards.

### Sub-processor register

Maintained here; completed and dated by the owner before the pilot (WO-34). "Terms" means the data-processing agreement accepted for the project.

| Processor | Processes | Location | Terms |
|---|---|---|---|
| Vercel | Application code, the session cookie, every request between browser and API | Functions `fra1`; edge network global | to accept |
| Render | API process, its logs | Frankfurt | to accept |
| Supabase | Database, identities, uploaded files | Project region | to accept |
| Anthropic | Interview turns, requirement text, document text, rendered pages of scanned documents | *verify* | to review |
| Resend (SMTP for Supabase Auth) | Sign-in emails: the invited email address and a code or link | *verify* | to accept |
| Sentry | Errors, traces, logs, with scrubbing applied | *verify* (choose an EU region if offered) | to accept |
| LiveKit Cloud (M2) | Voice media, transcripts, agent logs | Project data region EU; media transit see above | to accept |
| Speech providers (M2) | Audio and transcripts | decided in WO-35 | decided in WO-35 |
| GitHub | Source code, CI logs | global | existing account |

What each party never receives: the model never receives credentials, tokens or invitation links; Sentry never receives message text or document content (enforced by tests); no processor outside this table receives client data, and no document is ever uploaded to a third-party scanning or virus service.

### Free-tier consequences

- Supabase's built-in email service delivers only to team members and sends two emails an hour **checked**. Real invitations need custom SMTP (default limit 30 new users an hour, adjustable) before any client test.
- A spun-down Render instance answers the first request after idle with about a minute of loading. Acceptable for development; WO-34 decides whether the pilot needs a paid instance.
- No commercial-use restriction was found on Vercel's Hobby and fair-use pages on 2026-12-13; the terms of service were not reviewed. WO-34 confirms before paying clients use the product.

---

## 13. Testing strategy

Three legs, each proving something the others cannot.

| Leg | Runs | Proves | Does not prove |
|---|---|---|---|
| Unit and API on SQLite | Locally and in CI, always, offline | Application logic, state machines, validation, API behaviour, extraction rules against recorded responses | Isolation: SQLite has no row-level security |
| Integration on Postgres | In CI on a service container (required); locally through Docker or the Supabase CLI when `PORTAL_TEST_DATABASE_URL` is set | Row-level security against two organisations and a client principal, migrations, queue claims, append-only audit | Anything visual |
| End-to-end on a test deployment | In CI on merge and on demand (Playwright) | The journeys a user actually makes, on desktop and mobile, with a scripted model | Real email delivery, real model behaviour |

Rules that keep the legs honest:

- The Postgres leg fails if any test is skipped. The row-level-security trap tests are Postgres-only by design and are revert-checked: removing the claim propagation makes them fail.
- `conftest.py` is the only place the test database is chosen and refuses any database whose name does not end in `_test` or `_ci`.
- Contract tests live in `backend/tests/test_woNN.py` and are written red first.
- No test reaches a paid API. Live smoke and evaluation runs are opt-in behind environment flags.
- Frontend tests run on Node's built-in runner with `tsx` as the loader. Node's own type stripping does not load `.tsx` files and ignores `tsconfig` path aliases (**checked** against its documentation on 2026-12-13), so without the loader no test could import a component (ADR-027).
- Fixtures are invented. Nothing from a real client enters the repository.

---

## 14. Security controls and the threats they answer

| Threat | Controls | Proved by |
|---|---|---|
| A client reads another client's data | Row-level security on every tenant table; principals from membership rows; non-enumerable 404s | Postgres-leg trap tests, WO-31 J6 |
| A leaked invitation link is used by someone else | Invitation bound to an email; sign-in by a code sent to that address; hashed single-use token; expiry; revocation; `no-referrer`; rate limit | WO-06, WO-07 |
| A live invitation token reveals the address it was sent to | The address is answered by one anonymous route, only for a `valid` or `used` invitation, behind the preview's rate limits, and never through the browser bridge; the page shows it masked | WO-10 |
| Instructions hidden in a message or document | No tools for the model; structured output validated on the server; verbatim-quote evidence rule; untrusted-data wrapping; document proposals never auto-confirmed | WO-13, WO-18 |
| A malicious file | Quarantine until scanned; type from content; size, member and pixel caps; DTD refusal; downloads as attachments with `nosniff` | WO-16, WO-17 |
| Token theft through script injection | Http-only cookie; server-held access token; content security policy; Markdown without raw HTML | WO-08, WO-23, WO-27 |
| Cross-site request forgery on the bridge | Origin check and a double-submit token on every state-changing route | WO-27 |
| Secrets or personal data in logs and error reports | One redaction filter; Sentry scrubbing; canary tests | WO-05, WO-27 |
| Overspend or runaway model use | Monthly budget per organisation; concurrency gate; spend limit on the provider | WO-12 |
| Data kept past its purpose | Per-kind retention policy, dry-run sweep, deletion and export paths | WO-28 |
| A compromised dependency | Lock files, audit jobs with an expiring allowlist | WO-27 |

`docs/SECURITY.md` (WO-27) holds the full threat model and the OWASP ASVS level 1 mapping. An independent review and a penetration test gate the release (WO-34).

---

## 15. Voice (M2)

Voice is a second door into the same interview. A thin LiveKit Agent turns speech into text, calls the same turn API the text screen calls, and speaks the reply. It owns no state, holds no database credential and can reach no endpoint outside one session's turn API. A narrow, short-lived room token requires recorded consent. No room is recorded unless a setting says so, and changing it is audited. The speech providers are chosen by the spike (WO-35) on measured latency, quality in Swedish and English, cost and retention.

---

## 16. Factory integration (M3)

The handover package is designed to be consumed by the Software Factory: requirement records already carry the factory's task-record fields. Submission, status synchronisation and duplicate prevention are an adapter written against an intake contract that does not exist yet (WO-44). The portal never calls a factory approval or execution endpoint, and a source-level test says so.

---

## 17. Known limits

Stated here so nobody learns them the hard way.

1. **Green on SQLite is not isolation.** Isolation is proved only on the Postgres leg. A change that passes locally and skips CI's second leg proves nothing about tenants.
2. **Frontend criteria are command checks.** They block a merge in CI but are not proven red-first.
3. **Standard scan mode is not an antivirus engine.** Until a `clamd` is configured, structural rules and a small YARA set are the whole scan.
4. **Model inference is probably not in the EU.** See §11; treat it as a transfer until verified.
5. **Voice is not designed beyond its boundary.** The spike decides the pipeline; WO-36 to WO-39 are re-specified after it.
6. **Factory integration is blocked on the intake contract**, which is the factory's to define.
7. **Free tiers shape the first release**: cold starts on Render, a two-per-hour mail limit until custom SMTP exists, a 300-second ceiling on Vercel functions.
8. **Swedish arrives with WO-20.** Until it merges, the interface and the interview are English only, on a code base that is language-neutral from the start.
9. **No notifications in M1.** The dashboard shows state; nobody is emailed that a review is waiting.
10. **End-to-end tests use a generated sign-in link**, so real email delivery is verified by hand (WO-10's owner step).
11. **An upload is capped at 4 MB.** The bridge is a Vercel Function, which accepts request bodies up to 4.5 MB on the project's current plan; a larger upload is refused by the platform before the application sees it (ADR-033).
