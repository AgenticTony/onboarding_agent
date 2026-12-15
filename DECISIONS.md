# Decisions — AI Client Discovery Portal

One record per decision that shaped the product: what was decided, why, and what it costs. Open decisions name the work order that closes them. A decision is changed by adding a new record that supersedes the old one, never by rewriting history.

**Legend:** decided · open · superseded

| # | Decision | Status |
|---|---|---|
| [ADR-001](#adr-001--text-first-voice-second-architecture-and-factory-third) | Milestone order | decided |
| [ADR-002](#adr-002--built-interactively-now-with-a-factory-ready-contract) | Build path | decided |
| [ADR-003](#adr-003--vercel-render-supabase-and-livekit-azure-deferred) | Hosting | decided |
| [ADR-004](#adr-004--an-invitation-is-bound-to-an-email) | Client identity | decided |
| [ADR-005](#adr-005--the-requirement-record-is-the-truth) | PRD source of truth | decided |
| [ADR-006](#adr-006--claude-behind-one-adapter) | Runtime model | decided |
| [ADR-007](#adr-007--the-implementers-model-is-a-separate-decision) | Who writes the code | decided |
| [ADR-008](#adr-008--no-copyleft-dependency-in-a-commercial-product) | Licences | decided |
| [ADR-009](#adr-009--markdown-and-json-are-the-documents) | Document formats | decided |
| [ADR-010](#adr-010--the-browser-talks-to-one-origin) | Frontend and API | decided |
| [ADR-011](#adr-011--isolation-is-enforced-in-the-database) | Tenancy | decided |
| [ADR-012](#adr-012--two-test-legs) | Testing | decided |
| [ADR-013](#adr-013--the-model-proposes-and-code-decides) | Model boundaries | decided |
| [ADR-014](#adr-014--a-scanner-port-with-two-always-on-engines) | Malware scanning | decided |
| [ADR-015](#adr-015--interface-and-interview-languages) | Languages | decided 2026-12-13 |
| [ADR-016](#adr-016--supabase-region) | Data region | decided 2026-12-13 |
| [ADR-017](#adr-017--architecture-recommendations-stay-inside-a-catalogue) | Architecture catalogue | **open** (WO-41) |
| [ADR-018](#adr-018--the-factory-intake-contract) | Factory integration | **open** (WO-44) |
| [ADR-019](#adr-019--sentry-only) | Observability | decided |
| [ADR-020](#adr-020--a-postgres-table-as-the-queue) | Background work | decided |
| [ADR-021](#adr-021--voice-is-a-thin-agent-on-the-same-engine) | Voice | decided in principle; providers open (WO-35) |
| [ADR-022](#adr-022--a-clamav-service-in-production) | Scan tier in production | **open** (WO-17) |
| [ADR-023](#adr-023--parallel-sessions-in-separate-worktrees) | How orders are built | decided 2026-12-13 |
| [ADR-024](#adr-024--official-documentation-before-code) | Documentation first | decided 2026-12-13 |
| [ADR-025](#adr-025--the-knowledge-graph-is-local-and-maintained-by-the-orchestrator) | Knowledge graph | decided 2026-12-13 |
| [ADR-026](#adr-026--application-settings-are-prefixed-and-boot-refuses-an-unknown-one) | Configuration | decided 2026-12-13 |
| [ADR-027](#adr-027--frontend-tests-run-on-nodes-test-runner-through-tsx) | Frontend test runner | decided 2026-12-13 |
| [ADR-028](#adr-028--vercel-configuration-lives-in-frontend) | Where `vercel.json` lives | decided 2026-12-14 |
| [ADR-029](#adr-029--httpx2-is-the-http-client) | HTTP client | decided 2026-12-14 |
| [ADR-030](#adr-030--production-is-the-default-environment) | Default environment | decided 2026-12-14 |
| [ADR-031](#adr-031--the-whole-session-lives-in-an-http-only-cookie) | Where the session is stored | decided 2026-12-14 · amends ADR-010 |
| [ADR-032](#adr-032--the-invitation-page-is-given-its-address-by-token) | How the client's code is requested | decided 2026-12-15 · adds to ADR-004 |
| [ADR-033](#adr-033--an-upload-is-capped-at-4-mb-in-this-milestone) | How large an upload may be | decided 2026-12-15 · adds to ADR-010 |

---

### ADR-001 — Text first, voice second, architecture and factory third

**Status:** decided 2026-12-13 · **Supersedes:** PRD v1.0 §12, which put everything in one release.

**Decision.** M1 delivers the whole journey by text: invitation, interview, documents, requirements with evidence, a generated PRD, two-party approval and an exported handover package. M2 adds voice on the same engine. M3 adds the architecture recommendation and submission to the factory.

**Because.** The original "MVP" was several months of work before a client touched anything, and its riskiest parts (voice latency, an unconstrained architecture recommender, a factory integration with no intake to call) were not what proves the product. The requirements engine is the product; voice is a channel onto it.

**Consequences.** The engine is built channel-neutral from WO-11. The PRD's acceptance criteria are tagged by milestone. The factory's own intake does not exist yet, so M3's integration waits on ADR-018.

### ADR-002 — Built interactively now, with a factory-ready contract

**Status:** decided 2026-12-13.

**Decision.** The work orders are built in interactive sessions with the owner until the Software Factory finishes its implementor refactor (F-55). They are written in the factory's contract format so that whichever orders remain can run through the factory afterwards.

**Because.** Waiting for the factory costs months; building without a contract would mean rewriting the plan when the factory became available.

**Consequences.** `.factory/tasks.json` and `.factory/project.yaml` are kept valid against the factory's loaders, and `scripts/check_queue_sync.py` keeps them equal to `BUILD-ORDER.md`. WO-02 to WO-08 are always built interactively: they create the files the factory's gates protect.

### ADR-003 — Vercel, Render, Supabase and LiveKit; Azure deferred

**Status:** decided 2026-12-13 · **Supersedes:** the Azure Container Apps suggestion of the first stack review.

**Decision.** Next.js on Vercel with its functions pinned to `fra1`; the FastAPI service on Render in Frankfurt; Postgres, Auth and Storage on Supabase in an EU region (ADR-016); LiveKit Cloud for voice from M2.

**Because.** The owner judged Azure too expensive before the product has revenue. These four keep compute and data in the EU on free or cheap tiers and reuse accounts and tooling the owner already runs.

**Consequences.** Vercel's function region must be set explicitly or it defaults to the United States (asserted by a test). Render's free instances spin down (about a minute to return). Free-tier mail limits apply until custom SMTP is configured (ARCHITECTURE §12). Moving to Azure later is a deployment change, not an architecture change.

### ADR-004 — An invitation is bound to an email

**Status:** decided 2026-12-13.

**Decision.** An invitation names one email address. The client proves control of that mailbox by signing in with a code sent to it before any project content is shown. A bare link opens nothing.

**Because.** A plain link is a bearer credential: anyone it is forwarded to could answer the interview and approve the scope in the client's name. The PRD requires recorded approver identity.

**Consequences.** Supabase Auth is in the invitation path, so custom SMTP is needed before real clients. The sign-in adds one step for the client.

### ADR-005 — The requirement record is the truth

**Status:** decided 2026-12-13.

**Decision.** Requirements, their evidence and the findings are the source of truth. The PRD is rendered from them. Edits are made to the record and the document is regenerated; nobody edits the document's text.

**Because.** Free-text edits to a generated document make the approved document and the requirement records diverge silently, and whatever consumes the handover inherits the divergence.

**Consequences.** Every regeneration is a new immutable version with a content hash, and approvals bind to it.

### ADR-006 — Claude behind one adapter

**Status:** decided 2026-12-13.

**Decision.** The runtime model is Claude through the official SDK, behind one `LLMClient` adapter. The default model is `claude-opus-5-5` for every purpose; the owner may override one purpose in settings.

**Because.** Structured output and single, tool-free calls are what extraction needs here, and the adapter keeps the provider replaceable.

**Consequences.** A cheaper model is the owner's decision, taken on numbers from the evaluation (WO-32), never a default. Inference location is treated as outside the EU until verified (ARCHITECTURE §11).

### ADR-007 — The implementer's model is a separate decision

**Status:** decided 2026-12-13.

**Decision.** Which model writes this repository's code (the owner's session tool now; the factory's default stack if WO-47 runs) is unrelated to which model the product calls at runtime, and is recorded separately.

**Because.** The two are easy to confuse. One sees source code; the other sees client data.

**Build model (decided 2026-12-13).** Work sessions build on the Sonnet model (`claude --model sonnet`), and the orchestrator session reviews their work. If WO-47 runs, the factory's own stack decides instead.

**Consequences.** No credential of the runtime provider is ever present in a build or test environment. Tests use recorded responses; live calls are opt-in.

### ADR-008 — No copyleft dependency in a commercial product

**Status:** decided 2026-12-13 · **Supersedes:** PyMuPDF in the first stack review.

**Decision.** PyMuPDF is not used (GNU AGPL or a paid licence). PDF text comes from pypdf and pdfplumber; Word and Excel from python-docx and openpyxl. psycopg (LGPL-3.0) is used unmodified as a dynamic dependency.

**Because.** The PRD's tenth objective is a product that can be sold; an AGPL obligation over the whole application contradicts it.

**Consequences.** Licence expressions of every direct dependency were read from the registries on 2026-12-13. New dependencies repeat that check (WO-27 adds the audit jobs).

### ADR-009 — Markdown and JSON are the documents

**Status:** decided 2026-12-13.

**Decision.** Generated documents are Markdown and structured JSON. No PDF or DOCX generator is built in M1; the browser's print gives a PDF when someone needs one.

**Because.** Markdown is deterministic, diffable and hashable, and a layout library is a maintenance cost for a v1 that is read on screen.

**Consequences.** A server-side PDF or DOCX export becomes a work order when a client asks for it.

### ADR-010 — The browser talks to one origin

**Status:** decided 2026-12-13 · **Amended by:** ADR-031 (where the session is stored).

**Decision.** All calls from the browser go to the Next.js origin. A route handler forwards them to the API with the session the server holds, against a path and method allowlist. The refresh token is an http-only cookie; the access token stays in server memory.

**Because.** No token is readable by page scripts, the API needs no cross-origin configuration, and there is one place to add headers and request-forgery checks.

**Consequences.** Vercel functions carry every API call (the Hobby ceiling is 300 seconds per function). If that ever binds, `apiFetch()` is the single place to switch to direct calls. No commercial-use restriction was found on Vercel's Hobby and fair-use pages on 2026-12-13; the terms of service were not reviewed, and the owner confirms them before paying clients use the product (WO-34).

### ADR-011 — Isolation is enforced in the database

**Status:** decided 2026-12-13.

**Decision.** Every tenant table has row-level security. Request transactions run as `authenticated` with the verified subject; jobs and boot run as the table owner and scope themselves explicitly. The Data API is not exposed and `anon` is granted nothing.

**Because.** "A client must never see another client's data" is the one promise the product cannot break, and it should not depend on every query remembering its `WHERE`.

**Consequences.** The design is the one JobFinderOS runs in production on the same stack. Isolation is proved only on the Postgres test leg (ADR-012), so that leg is required in CI.

### ADR-012 — Two test legs

**Status:** decided 2026-12-13.

**Decision.** The suite runs on SQLite everywhere and offline, and again on Postgres in CI where a service container provides the database. The Postgres leg fails if any test is skipped.

**Because.** SQLite is fast and needs nothing installed, which keeps the inner loop and the factory's gates quick; it has no row-level security, so it cannot prove the property that matters most.

**Consequences.** Row-level-security tests are Postgres-only by design and say so. Migrations and queries are written for both dialects, which forbids database-specific shortcuts in the application's own tables.

### ADR-013 — The model proposes, and code decides

**Status:** decided 2026-12-13.

**Decision.** The model has no tools. Everything it returns is structured output, validated on the server against the source it claims to quote, and stored only under a status assigned by rules. Only a person confirms a requirement.

**Because.** The PRD forbids invented requirements and silent assumptions. A rule that lives in code can be tested; a rule that lives in a prompt cannot.

**Consequences.** Coverage, planning and completion are plain code (WO-11). Prompt changes are pinned by hash and judged by the evaluation, not by feel.

### ADR-014 — A scanner port with two always-on engines

**Status:** decided 2026-12-13.

**Decision.** Uploads are scanned by structural rules and a small YARA rule set everywhere, and by ClamAV as well when a `clamd` is configured. Strict mode fails closed without ClamAV.

**Because.** ClamAV is a service to run, update and pay compute for; a third-party scanning service would mean uploading client documents to it; structural rules and YARA cost nothing extra to run.

**Consequences.** Standard mode is not an antivirus engine and the documentation says so. Whether production runs a ClamAV service is ADR-022.

### ADR-015 — Interface and interview languages

**Status:** decided 2026-12-13 · **Closes:** WO-01.

**Decision.** M1 ships in English and Swedish, for the interface and for the interview. Swedish is added by one work order (WO-20) on a code base that is language-neutral from the start.

**Because.** The owner's market is Sweden, his other product is already bilingual, and retrofitting a second language costs far more than building with one typed dictionary from the first string.

**Consequences.** The evaluation baseline (WO-32) includes Swedish personas with English technical terms. No other language is in scope.

### ADR-016 — Supabase region

**Status:** decided 2026-12-13.

**Decision.** The Supabase project is created in Frankfurt (`eu-central-1`), a specific EU region. The owner step of WO-30 creates it, and the region cannot be changed afterwards.

**Because.** Frankfurt is where the Render service runs and where the LiveKit project's data region sits, so database, API and voice stay in one place. The general "Europe" grouping was not used because it also includes London and Zurich.

### ADR-017 — Architecture recommendations stay inside a catalogue

**Status:** open · closed by WO-41.

**Question.** Which stack patterns may the product recommend, and may it ever step outside them?

**Recommendation.** An owner-written catalogue of stacks the organisation can build and support; never outside it. A project that fits nothing is routed to a human architect.

**Because.** An unconstrained model writes plausible, generic advice the organisation cannot stand behind.

### ADR-018 — The factory intake contract

**Status:** open · closed by WO-44.

**Question.** How does an approved package enter the Software Factory: an intake API or a repository drop that `factory import` consumes? How does it authenticate, how are duplicates prevented, how does status return, and which factory work order builds it?

**Constraint.** The portal proposes work orders and never approves or starts them.

### ADR-019 — Sentry only

**Status:** decided 2026-12-13 · **Supersedes:** "Sentry and OpenTelemetry" in the first stack review.

**Decision.** Sentry for errors, tracing and logs on both tiers; structured JSON logs on stdout; no metrics backend or separate tracing exporter.

**Because.** One tool is enough for a product run by one person, and it is the tool the owner already operates.

### ADR-020 — A Postgres table as the queue

**Status:** decided 2026-12-13.

**Decision.** Background jobs live in a Postgres table with leases, drained in-process or by a worker command. No Redis.

**Because.** The volume is a handful of jobs per interview, and a broker is one more service to run, secure and pay for.

### ADR-021 — Voice is a thin agent on the same engine

**Status:** decided in principle 2026-12-13; speech providers open until WO-35.

**Decision.** Voice runs on LiveKit. The agent only converts between speech and the interview turn API; it owns no state. Recording is off by default and its retention is a policy of its own.

**Because.** Requirements must behave identically whatever channel they arrived on, and replacing a speech provider must not touch the engine.

### ADR-022 — A ClamAV service in production

**Status:** open · closed by the owner step of WO-17.

**Question.** When is a paid instance or a private ClamAV service worth running so production can use strict mode?

**Default until decided.** Production runs standard mode: structural rules and YARA.

### ADR-023 — Parallel sessions in separate worktrees

**Status:** decided 2026-12-13 · **Supersedes:** the "one session at a time" rule carried over from JobFinderOS.

**Decision.** Work orders run in parallel where their dependencies allow. Each session works in its own git worktree and branch and never merges. An orchestrator session assigns, briefs and reviews; the owner merges. Two orders that both change dependency manifests never share a wave.

**Because.** The old rule existed because two sessions shared one checkout. Separate worktrees remove the shared files. What remains is merge conflicts, which the shapes in `CLAUDE.md` keep trivial. Measured on the M1 queue, its 46 build sessions take about 25 session-lengths with two sessions at a time and about 24 with three: the rest is a dependency chain.

**Consequences.** Every session rebases and re-runs everything before it hands back. A third session adds almost nothing until a long order on the chain is split. The factory path is unchanged: it runs one writer at a time.

### ADR-024 — Official documentation before code

**Status:** decided 2026-12-13.

**Decision.** Every work order carries a **Read first** line naming the official documentation for each library, service and tool it touches. A session reads it from the source before writing code, lists what it read in the pull request, and stops when it contradicts the plan.

**Because.** These providers change quickly. In this project's own planning, three behaviours that would have been stated wrongly from memory were caught by the documentation: Vercel's default function region, Supabase's built-in mail limit and its immutable project region. A line in the order makes the requirement checkable.

**Consequences.** `BUILD-ORDER.md` is the line's only home; the machine contract has no field for it. The factory's `docs_allowlist` covers the same domains.

### ADR-025 — The knowledge graph is local and maintained by the orchestrator

**Status:** decided 2026-12-13.

**Decision.** A graphify graph of the repository lives in the main checkout only, is not committed, and is rebuilt by the orchestrator after each merge. Work sessions query it read-only from the main checkout.

**Because.** The graph file is rewritten whole on every build. Committed, it would conflict in every parallel pull request; rebuilt in each worktree, it would re-read every document in every session.

**Consequences.** The graph describes `main` at its last rebuild and knows nothing of a branch. A session's own changes are found with ordinary search.

### ADR-026 — Application settings are prefixed, and boot refuses an unknown one

**Status:** decided 2026-12-13.

**Decision.** Every setting the application owns is a field of one `Settings` class with the prefix `PORTAL_`, and boot refuses any `PORTAL_*` variable that matches no setting, naming the variable and the nearest setting. Variables owned by other tools keep their names.

**Because.** The plan first asked only that "unknown environment keys are refused". pydantic-settings does not do that for the process environment: its documentation says a variable that matches no field is ignored even with `extra="forbid"`, so a misspelled name silently leaves a default in use. A prefix is the only way to tell a misspelled setting from the system's own variables.

**Consequences.** A typo in a deployment variable stops the application at boot instead of changing its behaviour quietly. Every setting named in a work order carries the prefix.

### ADR-027 — Frontend tests run on Node's test runner through tsx

**Status:** decided 2026-12-13.

**Decision.** Frontend unit tests use Node's built-in `node:test` runner with `tsx` as the loader, run as `npm test`.

**Because.** Node's own type stripping does not load `.tsx` files and ignores `tsconfig` path aliases, so with the runner alone no test could import a component, and half of the interface orders ask for rendered markup. `tsx` is one development dependency that removes both limits. A full test framework would add four or five dependencies for the same result.

**Consequences.** Tests may import components and aliases. Anything that needs a document object model waits for WO-08, which adds `jsdom`. The type-check runs `next typegen` before `tsc`, because without it Next's types do not exist and less is checked.

### ADR-028 — Vercel configuration lives in `frontend/`

**Status:** decided 2026-12-14 · **Corrects:** the scope of WO-03, WO-27 and WO-30.

**Decision.** `vercel.json` lives in `frontend/`, and the Vercel project's Root Directory is `frontend`.

**Because.** Vercel reads the file from the project's Root Directory, and for this repository that must be `frontend/`, where the Next.js application is. At the repository root the file would pin nothing while the test guarding it stayed green. The WO-03 session found this; it was confirmed against Vercel's documentation on 2026-12-14.

**Consequences.** The region pin and the baseline headers apply only if the project is created with that Root Directory. The WO-03 owner step says so.

### ADR-029 — httpx2 is the HTTP client

**Status:** decided 2026-12-14 · **Corrects:** the dependency list of WO-02.

**Decision.** The backend's HTTP client is `httpx2` (BSD-3-Clause), not `httpx`.

**Because.** FastAPI 0.168 depends on Starlette 1.10, whose test client is written against `httpx2` and deprecates `httpx`. The WO-02 session hit the deprecation and read it in the installed source. Choosing `httpx2` now avoids a migration when the fallback is removed.

**Consequences.** Every later order that makes an HTTP call uses `httpx2`.

### ADR-030 — Production is the default environment

**Status:** decided 2026-12-14.

**Decision.** `PORTAL_ENV` defaults to `production`. `dev` and `test` are opt-in.

**Because.** With `dev` as the default, a deployment that forgets the variable boots in development mode: the API reference is served, and later, when settings are required in production, none of them is enforced. The WO-02 session raised this as its call; the side that fails loudly is the one that treats an unset environment as production.

**Consequences.** A developer sets `PORTAL_ENV=dev` in `backend/.env` to run locally; the README says so. The production image serves no API reference unless told to.

### ADR-031 — The whole session lives in an http-only cookie

**Status:** decided 2026-12-14 · **Amends:** ADR-010.

**Decision.** The Supabase session is kept whole, access token and refresh token, in one http-only, `SameSite=Lax`, `Secure` cookie, set through the library's own cookie options and refreshed in the Next.js proxy. No Supabase client runs in the browser. The split ADR-010 describes, refresh token in the cookie and access token in server memory, is not built.

**Because.** Supabase's documentation has no guide for that split. It describes http-only cookies as "limited support", to be had by replacing the client's storage on the server, and its documented Next.js setup keeps the whole session in cookies and refreshes it in the proxy. The split would depend on the library's internal session format, and on Vercel every cold server instance would have to refresh before it could act. Page scripts still cannot read any token. The owner chose this on 2026-12-14, before WO-08 started.

**Consequences.** WO-08 AC-1 and ARCHITECTURE.md §9 say so. `SameSite=Lax` is required, not optional: the sign-in link arrives as a navigation from an email, and the PKCE verifier cookie must travel with it. ADR-010's other decisions, one origin and the bridge, stand.

### ADR-032 — The invitation page is given its address by token

**Status:** decided 2026-12-15 · **Adds to:** ADR-004.

**Decision.** The client never types or edits an email address. The invitation page sends only its token to a route handler of this application; the handler asks the portal for the invited address (`POST /api/v1/invitations/address`, which answers a `valid` or `used` invitation and nothing else) and calls the provider itself for that address alone. The first request creates the client's sign-in identity. The code step stays, so ADR-004 is unchanged.

**Because.** WO-10 as first written asked the page to request a code "for the invitation email", but nothing gave it that address: the preview answers a masked one and, by WO-07's contract, no other field, and the link carries only the token. Typing the address would be a step the client can get wrong, and an editable address would let a request name any mailbox. A link that signs in by itself stays rejected (ADR-004). The owner chose the prefill on 2026-12-15, before WO-10 started; the route that keeps the address out of the browser, and the sign-in control on a used invitation, came with it.

**Consequences.** WO-10 AC-2 and AC-7. The address never reaches the browser: the route is not in the bridge's allowlist. Whoever holds a live invitation token and calls the portal's API directly can learn the invited address; it stays masked on screen and the route is rate limited like the preview. A used invitation keeps its sign-in control, because the invitation link is also how a client comes back; the accept route already answers for the accepting user alone. The provider project must send the six-digit code and must let the first request create the identity (WO-10's owner step).

### ADR-033 — An upload is capped at 4 MB in this milestone

**Status:** decided 2026-12-15 · **Adds to:** ADR-010.

**Decision.** WO-16's default upload limit is 4 MB. Every upload continues to pass through the application's own bridge, as ADR-010 requires.

**Because.** The bridge is a Vercel Function, and Vercel Functions accept request bodies up to 4.5 MB by default; over that the platform answers 413 before the application sees the request. The limit was first written as 20 MB. Raising the platform's limit to 20 MiB is a public beta that needs Fluid compute, a Performance memory tier and the Pro or Enterprise plan, and the project is on the Hobby plan. Uploading straight from the browser to storage would avoid the limit, but WO-16 rules it out and it is a design change. Four megabytes leaves room under the platform's cap for the multipart envelope around the file.

**Consequences.** WO-16 AC-1 names 4 MB. A brief, a spreadsheet or a screenshot fits; a large document does not, and the application's own 413 is what tells the person so. When a paid plan or a browser-to-storage design is chosen, the default is one setting and the criterion's number changes with it.
