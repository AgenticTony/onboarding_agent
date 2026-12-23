# Build Order — AI Client Discovery Portal

The build plan for the AI Client Discovery Portal, written in the form the Software Factory consumes and in a form a person or an interactive session can build from: one work order per task, with checkable acceptance criteria, a declared file scope, risk flags and owner steps. The machine-readable copy is [`.factory/tasks.json`](.factory/tasks.json) and the project adapter is [`.factory/project.yaml`](.factory/project.yaml).

**Stack:** Python 3.12 backend (FastAPI, SQLAlchemy, Alembic, pytest, ruff) in `backend/`; Next.js, React and TypeScript frontend (Node's built-in test runner, with `tsx` as its loader) in `frontend/`; PostgreSQL, Auth and Storage on Supabase; the model behind one adapter in `backend/app/llm/`; Render for the API, Vercel for the application, LiveKit Cloud for voice.

**Status:** in build since 2026-12-14. Each order's state is in the queue table below and is updated with every merge; this line does not repeat it.

## How this build order is executed

Owner decision of 2026-12-13: this project is not going through the Software Factory now, because the factory's implementor is being refactored (F-55) and that will take a while. The orders are written so that either path works.

- **Interactive sessions in parallel (the default).** An orchestrator session gives each work order, or each slice of one, to its own session in its own worktree. The session reads the order's **Read first** line and that official documentation before any code, writes the contract tests first, and proves every criterion before opening a pull request. It hands the pull request back to the orchestrator, who reviews it against the order and sends it back until it meets the bar; the owner merges. `CLAUDE.md` holds the protocol and the next section the schedule.
- **Through the factory.** When F-55 lands, the orders still open can run through it: the queue is in the factory's contract format, every build order declares its file scope and the dependencies it adds, and every acceptance criterion names a test, a command or an owner step. WO-47 is the owner's readiness list.

**Bootstrap rule.** WO-02 to WO-08 are built interactively whichever path is chosen. They create the files the factory's gates protect (the test bootstrap, CI, the lock files, the project adapter), and a factory session cannot create those.

**Contract hygiene.** An order is edited in two places in the same commit: its section here and its record in `.factory/tasks.json`. `scripts/check_queue_sync.py` fails when they disagree, and WO-02 wires it into CI. The **Read first** line lives only here: it is guidance for a session, not part of the machine contract.

## Document ownership

Every document below owns exactly one question. If a fact belongs in two places it lives in one and is referenced from the other.

| Document | Owns | Does not own |
|---|---|---|
| `PRD.md` | what is built, for whom, what it must never do, and in which milestone | how |
| `ARCHITECTURE.md` | the technical shape, stack, data model, security boundaries, data flows and known limits | when |
| `BUILD-ORDER.md` (this file) | sequenced execution and acceptance criteria | rationale: link to the document that owns it |
| `.factory/tasks.json`, `.factory/project.yaml` | the machine contract: scope, dependencies, budgets, risk flags and the adapter commands | prose |
| `DECISIONS.md` | why each choice was made, what was rejected and what is still open | implementation detail |
| `CLAUDE.md` | session context and engineering standards | product or architecture decisions |
| `README.md` | how to run it | everything else |

## Milestones

| Milestone | Name | Work orders | What it delivers |
|---|---|---|---|
| M0 | Foundations | WO-02 to WO-08 | Nothing a user would call a feature. Two deployable skeletons, tenant isolation enforced in the database, sign-in, the internal API, the invitation and the browser shell. |
| M1 | Text-first discovery to approved handover | WO-09 to WO-34, WO-48, WO-49 | The whole journey by text: invitation, interview, documents, requirements with evidence, generated PRD, two-party approval and an exported handover package. Released when WO-34's steps are ticked. |
| M2 | Voice | WO-35 to WO-40 | The same interview by voice through LiveKit, with switching between voice and text. Released when WO-40's steps are ticked. |
| M3 | Architecture recommendation and factory integration | WO-41 to WO-46 | An architecture document chosen from an approved catalogue, and submission of the approved package to the Software Factory. Released when WO-46's steps are ticked. |

M1 is the release this build order exists for: 32 build and documentation orders (7 of them foundations) and one release gate. They split into 48 build sessions. At two to four hours a session, before rework, the owner steps and the release gate, that is roughly 115 to 185 hours; WO-34's pilot and security review then take weeks of calendar time rather than hours of work. Re-forecast on measured hours per session after the first five sessions. The voice and architecture milestones are re-planned at their entry orders (WO-35, WO-41).

## Queue

Status is kept by hand in this table. A build order is `not started`, `in progress`, `in review`, `merged` or `released`; an owner order is `pending` until its steps are ticked, then `done` with the date. A work order that is not buildable says so here with the reason.

| # | Work order | Phase | Kind | Milestone | Depends on | Risk | Size | Status |
|---|---|---|---|---|---|---|---|---|
| **WO-00** | [Owner prerequisites](#wo-00--owner-prerequisites) | 0 | owner_only | — | — | — | S | done 2026-12-13 |
| **WO-01** | [Decision: interface and interview languages for M1](#wo-01--decision-interface-and-interview-languages-for-m1) | 0 | owner_only | M1 | — | — | S | done 2026-12-13 |
| **WO-02** | [Backend walking skeleton](#wo-02--backend-walking-skeleton) | 1 | build | M1 | WO-00 | privacy, new_dependency, deploy | M | merged 2026-12-14 (PR #4) |
| **WO-03** | [Frontend walking skeleton](#wo-03--frontend-walking-skeleton) | 1 | build | M1 | WO-00 | new_dependency, deploy | M | merged 2026-12-14 (PR #3; owner step done) |
| **WO-04** | [Database core, tenancy and row-level security](#wo-04--database-core-tenancy-and-row-level-security) | 1 | build | M1 | WO-02 | rls, migration, new_dependency, deploy | M | merged 2026-12-14 (PR #6, PR #7); log fix 2026-12-23 (PR #42) |
| **WO-05** | [Authentication and principals](#wo-05--authentication-and-principals) | 1 | build | M1 | WO-04 | auth, new_dependency | M | merged 2026-12-14 (PR #10) |
| **WO-06** | [Admin API for organisations, clients, projects and invitations](#wo-06--admin-api-for-organisations-clients-projects-and-invitations) | 1 | build | M1 | WO-05 | auth, external_service, privacy, rls, migration, new_dependency | M | merged 2026-12-14 (PR #13, PR #17) |
| **WO-07** | [Invitation acceptance and consent](#wo-07--invitation-acceptance-and-consent) | 1 | build | M1 | WO-06 | auth, privacy, rls, migration, external_service | M | merged 2026-12-15 (PR #24) |
| **WO-08** | [Frontend authentication, API bridge and app shells](#wo-08--frontend-authentication-api-bridge-and-app-shells) | 1 | build | M1 | WO-03, WO-05, WO-06 | auth, new_dependency | M | merged 2026-12-15 (PR #23) |
| **WO-09** | [Admin screens for projects and invitations](#wo-09--admin-screens-for-projects-and-invitations) | 2 | build | M1 | WO-08 | new_dependency | M | merged 2026-12-15 (PR #29) |
| **WO-10** | [Client screens for invitation acceptance and onboarding](#wo-10--client-screens-for-invitation-acceptance-and-onboarding) | 2 | build | M1 | WO-07, WO-08, WO-09 | auth, privacy | M | merged 2026-12-23 (PR #45); owner steps open |
| **WO-11** | [Discovery framework, coverage and planner](#wo-11--discovery-framework-coverage-and-planner) | 2 | build | M1 | WO-04 | rls, migration, safety | M | merged 2026-12-14 (PR #9, PR #12) |
| **WO-12** | [Model provider layer and usage ledger](#wo-12--model-provider-layer-and-usage-ledger) | 2 | build | M1 | WO-04 | external_service, privacy, rls, migration, new_dependency | M | merged (S1 2026-12-14, PR #14; S2 2026-12-15, PR #21) |
| **WO-13** | [Job queue and extraction pipeline](#wo-13--job-queue-and-extraction-pipeline) | 2 | build | M1 | WO-11, WO-12 | safety, rls, migration, external_service, privacy | M | merged (S1 2026-12-15, PR #28; S2 2026-12-16, PR #33) |
| **WO-14** | [Interview API](#wo-14--interview-api) | 2 | build | M1 | WO-07, WO-13 | privacy, rls, migration, external_service, safety | M | in progress (S1 merged 2026-12-17, PR #38; its follow-up 2026-12-23, PR #41) |
| **WO-15** | [Client interview screen](#wo-15--client-interview-screen) | 2 | build | M1 | WO-10, WO-14 | — | M | not started |
| **WO-16** | [Document uploads and quarantine storage](#wo-16--document-uploads-and-quarantine-storage) | 2 | build | M1 | WO-08, WO-13 | privacy, external_service, rls, migration, new_dependency | M | in progress (S1 merged 2026-12-23, PR #44) |
| **WO-17** | [Malware scanning](#wo-17--malware-scanning) | 2 | build | M1 | WO-13, WO-16 | external_service, privacy, new_dependency, deploy | M | not started |
| **WO-18** | [Document extraction and grounding](#wo-18--document-extraction-and-grounding) | 2 | build | M1 | WO-13, WO-17 | privacy, external_service, rls, migration, new_dependency | M | not started |
| **WO-19** | [Findings, follow-up questions and complexity assessment](#wo-19--findings-follow-up-questions-and-complexity-assessment) | 2 | build | M1 | WO-13, WO-18 | safety, external_service, privacy, rls, migration | M | not started |
| **WO-20** | [Swedish language pack](#wo-20--swedish-language-pack) | 2 | build | M1 | WO-01, WO-10, WO-15 | privacy, external_service, auth, migration | M | not started |
| **WO-21** | [PRD generation](#wo-21--prd-generation) | 3 | build | M1 | WO-19 | safety, external_service, privacy, rls, migration, new_dependency | M | not started |
| **WO-22** | [Review and approval workflow](#wo-22--review-and-approval-workflow) | 3 | build | M1 | WO-11, WO-21 | safety, rls, migration | M | not started |
| **WO-23** | [Admin review workspace](#wo-23--admin-review-workspace) | 3 | build | M1 | WO-09, WO-22 | new_dependency | M | not started |
| **WO-24** | [Client review screen](#wo-24--client-review-screen) | 3 | build | M1 | WO-10, WO-15, WO-22 | — | M | not started |
| **WO-25** | [Handover export package](#wo-25--handover-export-package) | 3 | build | M1 | WO-22, WO-23 | privacy, rls, migration, new_dependency | M | not started |
| **WO-26** | [Audit log](#wo-26--audit-log) | 4 | build | M1 | WO-06 | auth, privacy, safety, rls, migration | M | in progress (S1 merged 2026-12-23, PR #43) |
| **WO-27** | [Security hardening](#wo-27--security-hardening) | 4 | build | M1 | WO-16, WO-26 | auth, privacy, deploy | M | not started |
| **WO-28** | [Retention, deletion and consent](#wo-28--retention-deletion-and-consent) | 4 | build | M1 | WO-14, WO-16, WO-26 | privacy, rls, migration | M | not started |
| **WO-29** | [Observability and operations](#wo-29--observability-and-operations) | 4 | build | M1 | WO-13 | privacy, external_service, new_dependency | M | not started |
| **WO-30** | [Deployment](#wo-30--deployment) | 4 | build | M1 | WO-27, WO-29 | deploy | M | not started |
| **WO-31** | [End-to-end tests](#wo-31--end-to-end-tests) | 4 | build | M1 | WO-24, WO-25, WO-30 | new_dependency, deploy | M | not started |
| **WO-32** | [Model evaluation harness and success metrics](#wo-32--model-evaluation-harness-and-success-metrics) | 4 | build | M1 | WO-01, WO-21 | — | M | not started |
| **WO-33** | [M1 documentation truth pass](#wo-33--m1-documentation-truth-pass) | 4 | docs | M1 | WO-25, WO-28, WO-30, WO-32 | — | S | not started |
| **WO-34** | [M1 release gate](#wo-34--m1-release-gate) | 4 | owner_only | M1 | WO-31, WO-33, WO-48 | — | S | pending |
| **WO-35** | [Voice spike and provider decision](#wo-35--voice-spike-and-provider-decision) | 5 | build | M2 | WO-15, WO-20, WO-32 | external_service, privacy, new_dependency | M | not started |
| **WO-36** | [Voice session API and consent](#wo-36--voice-session-api-and-consent) | 5 | build | M2 | WO-14, WO-28, WO-35 | auth, privacy, external_service, rls, migration, new_dependency | M | not started |
| **WO-37** | [Voice agent](#wo-37--voice-agent) | 5 | build | M2 | WO-35, WO-36 | external_service, new_dependency | M | not started |
| **WO-38** | [Voice screen](#wo-38--voice-screen) | 5 | build | M2 | WO-15, WO-36 | external_service, new_dependency | M | not started |
| **WO-39** | [Voice verification, retention and release](#wo-39--voice-verification-retention-and-release) | 5 | build | M2 | WO-20, WO-37, WO-38 | external_service, privacy | M | not started |
| **WO-40** | [M2 close-out](#wo-40--m2-close-out) | 5 | owner_only | M2 | WO-39 | — | S | pending |
| **WO-41** | [Decision: the architecture catalogue](#wo-41--decision-the-architecture-catalogue) | 6 | owner_only | M3 | WO-34 | — | S | pending |
| **WO-42** | [Architecture recommendation generation](#wo-42--architecture-recommendation-generation) | 6 | build | M3 | WO-41 | safety, external_service, privacy | M | not started |
| **WO-43** | [Architecture review and approval](#wo-43--architecture-review-and-approval) | 6 | build | M3 | WO-22, WO-23, WO-24, WO-25, WO-42 | safety, privacy | M | not started |
| **WO-44** | [Decision: the factory intake contract](#wo-44--decision-the-factory-intake-contract) | 6 | owner_only | M3 | WO-34 | — | S | pending |
| **WO-45** | [Factory handover integration](#wo-45--factory-handover-integration) | 6 | build | M3 | WO-43, WO-44 | cross_repo, external_service, privacy, migration | M | not started |
| **WO-46** | [M3 close-out](#wo-46--m3-close-out) | 6 | owner_only | M3 | WO-45 | — | S | pending |
| **WO-47** | [Factory readiness for the remaining work orders](#wo-47--factory-readiness-for-the-remaining-work-orders) | 6 | owner_only | — | — | — | S | pending |
| **WO-48** | [Model restriction before the first model call](#wo-48--model-restriction-before-the-first-model-call) | 2 | build | M1 | WO-06, WO-12, WO-14, WO-15 | privacy, safety, external_service, rls, migration | M | not started |
| **WO-49** | [Claude on Amazon Bedrock in the EU as a second provider](#wo-49--claude-on-amazon-bedrock-in-the-eu-as-a-second-provider) | 4 | build | M1 | WO-12, WO-48 | external_service, privacy, new_dependency | M | not started |

The dependency chain decides the order, and sessions run it in parallel where the next section allows. WO-02 and WO-03 start together; everything else follows its dependencies. WO-47 runs only on the factory path.

Foundations come first (WO-02 to WO-08) because every later screen and endpoint needs the shells, the two session factories and the API bridge, and because tenant isolation is decided there. The engine is built before the screens that use it (WO-11, WO-12, WO-13 before WO-14 and WO-15): the rules that keep the model from inventing requirements are plain code, tested without a model. Documents follow a working interview (WO-16 to WO-18): uploads are the largest surface a client can attack, and they are worth hardening once something exists that is worth attacking. The trust work (WO-26 to WO-30) audits features that must already exist and lands before any real client touches the product. Nothing reaches production before WO-30; preview deployments exist from WO-03.

## Running orders in parallel

Orders run at the same time when neither depends on the other. Each session works in its own worktree and branch, so two sessions never touch the same files. What can still collide is the merge into `main`: two orders that change the same dependency manifests never share a wave, and every session rebases onto `main` and re-runs everything before it hands back. The protocol, including what to do when a rebase brings a second migration head, is in `CLAUDE.md`.

M1 is 48 build sessions. Run one after another they take 48 session-lengths; with two sessions at a time about 25; with three about 24. A third session therefore buys almost nothing: the rest is a chain, and the way to go faster is to split a long order, not to add sessions. The table is one valid schedule for three sessions, recomputed by the orchestrator as orders merge. Each row lists the orders that start at that point; the number in brackets is the order's build sessions.

| Start | Orders beginning then |
|---|---|
| 1 | WO-02 [1], WO-03 [1] |
| 2 | WO-04 [2] |
| 3 | WO-05 [1], WO-11 [2] |
| 4 | WO-06 [2] |
| 5 | WO-08 [1], WO-12 [2], WO-07 [1] |
| 6 | WO-09 [1] |
| 7 | WO-10 [1], WO-13 [2], WO-26 S1 [1] |
| 8 | WO-14 [2], WO-16 [2] |
| 9 | WO-15 [1], WO-17 [1], WO-27 [3] |
| 10 | WO-28 [1], WO-18 [3] |
| 11 | WO-20 [1] |
| 12 | WO-19 [1], WO-29 [1] |
| 13 | WO-21 [1], WO-30 [1] |
| 14 | WO-22 [3], WO-32 [1] |
| 15 | WO-23 [1], WO-24 [1] |
| 16 | WO-25 [1] |
| 17 | WO-26 S2 [1], WO-31 [3], WO-33 [1] |


---

## Phase 0 — Prerequisites and decisions

Nothing here is built by a session. WO-00 is the only order the first build waits for; WO-01 was decided on 2026-12-13 and is kept for the record.

### WO-00 — Owner prerequisites

**Kind:** owner_only · **Milestone:** — · **Depends on:** — · **Risk:** — · **Size:** S

Done on 2026-12-13. The repository `AgenticTony/onboarding_agent` exists, is public, and its `main` branch is protected. The required CI checks are added by WO-02's owner step once the workflow exists.

**Read first (official documentation):** GitHub Docs (docs.github.com): about protected branches; managing a branch protection rule

Owner steps (not buildable by a session):

1. Turn on branch protection for `main` on `AgenticTony/onboarding_agent`: pull requests required and no force-push. The required CI checks are added by WO-02's owner step once the workflow exists. The repository is public, so protection is available and `branch_protection: unavailable` must not be declared in `.factory/project.yaml`.

### WO-01 — Decision: interface and interview languages for M1

**Kind:** owner_only · **Milestone:** M1 · **Depends on:** — · **Risk:** — · **Size:** S

Decided on 2026-12-13: English and Swedish, for the interface and the interview (ADR-015). Both steps below are done and the order is kept for the record. On the factory path, tick it with `factory tick WO-01 1 2 --evidence "owner decision 2026-12-13"` so that WO-20, WO-32 and WO-39 unblock.

**Read first (official documentation):** nothing beyond this repository's own documents

Owner steps (not buildable by a session):

1. Decide whether M1 ships English only or English and Swedish, for the interface and for the interview. Record it as an ADR in `DECISIONS.md`. Recommendation: English and Swedish.
2. Apply the decision to the queue table in `BUILD-ORDER.md`: with both languages no work order changes; with English only mark WO-20 as not buildable with the revisit trigger (first request from a Swedish-speaking client) and keep Swedish personas out of the WO-32 baseline.


---

## Phase 1 — Foundations

What every screen and endpoint stands on: two walking skeletons, the database with tenant isolation enforced in Postgres, authentication, the internal API and the invitation, and the browser shell that talks to one origin. Built interactively, in this order.

### WO-02 — Backend walking skeleton

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-00 · **Risk:** `privacy`, `new_dependency`, `deploy` · **Size:** M

A deployable backend with one route, before any business logic: app factory, typed settings, JSON errors, request ids, test bootstrap, lock files, Dockerfile and the CI workflow with every job the milestone will use. This order and WO-03 to WO-08 create the protected infrastructure later sessions rely on (conftest, CI, locks), so they are built interactively, never by a factory session.

- **One owner for every setting.** `PORTAL_*` names belong to the application. Variables owned by other tools keep their names (`ANTHROPIC_API_KEY`, `SENTRY_DSN`, `RENDER_GIT_BRANCH`, `NEXT_TELEMETRY_DISABLED`): the application never renames them and never defines them under the prefix.

**Read first (official documentation):** FastAPI (fastapi.tiangolo.com): application factory, `APIRouter`, lifespan, exception handlers · Starlette (starlette.dev): middleware and `BaseHTTPMiddleware` · pydantic-settings (docs.pydantic.dev): settings sources, extra keys, the page on unknown environment variables · pytest (docs.pytest.org): conftest fixtures, collection hooks · ruff (docs.astral.sh): configuration · pip (pip.pypa.io): requirements files and locks · Docker (docs.docker.com): Python image guide, non-root `USER` · GitHub Actions (docs.github.com): service containers, Docker build jobs

**Acceptance criteria** (contract tests in `backend/tests/test_wo02.py` (`test_ac_1` …)):

- AC-1 The application is created by a factory function with no database and no network dependency: `GET /health` answers 200 with `{"status":"ok"}`; an unknown route and a route that raises both answer JSON without a stack trace, and every response carries `X-Request-Id`.
- AC-2 Configuration is read through one typed `Settings` class (pydantic-settings) with the prefix `PORTAL_`, and the default environment is `production`: `dev` and `test` are opt-in, so a deployment that forgets the variable fails closed (ADR-030). A key that matches no setting is refused when it comes from the environment file or from the constructor, naming the key; and, because pydantic-settings ignores a misspelled variable in the process environment, boot refuses any `PORTAL_*` variable that matches no setting, naming the variable and the nearest setting. Required values are validated at import when `PORTAL_ENV=production`. A source-level test proves no module outside `app/core/config.py` reads `os.environ` directly.
- AC-3 Dependencies are pinned in three files: `requirements.txt` (direct, ranged), `requirements.lock` (production pins) and `requirements.dev.lock` (production pins plus pytest and ruff). `backend/scripts/check_dev_lock.py` fails when the dev lock is not a version-identical superset of the production lock or when pytest or ruff appears in the production lock.
- AC-4 The deployment contract is pinned by a source-level test: the Dockerfile uses `python:3.12-slim`, installs only the production lock and ends with a non-root `USER`; the CI workflow has a backend job that runs ruff and the whole suite on both SQLite and a Postgres service, and a docker job that builds the image and requests `/health`. The frontend job is not in this file: WO-03 ships its own workflow, so the two orders never edit the same file.
- AC-5 The suite is green offline on a clean setup: `backend/tests/conftest.py` forces `PORTAL_ENV=test` and is imported before any application module (a test asserts the setting at collection time); the CI workflow runs the lock-split check and `scripts/check_queue_sync.py` as required steps, and `.factory/baselines.json` carries a `min_tests` floor no higher than the suite's collected count.
- AC-6 Logging is configured once at boot as JSON to stdout with a request id on every line; in tests logging goes to a capture handler.

**Scope:** `backend/app/main.py`, `backend/app/core/config.py`, `backend/app/core/logging.py`, `backend/app/api/*.py`, `backend/tests/**`, `backend/scripts/**`, `backend/ruff.toml`, `backend/requirements*`, `backend/Dockerfile`, `backend/.dockerignore`, `.github/workflows/ci.yml`, `.gitignore`, `.dockerignore`, `README.md`, `.factory/baselines.json`, `backend/app/__init__.py`, `backend/app/api/__init__.py`, `backend/app/core/__init__.py`, `backend/.env.example`

**Dependencies added:** `pypi:fastapi`, `pypi:uvicorn`, `pypi:pydantic`, `pypi:pydantic-settings`, `pypi:httpx2`, `pypi:pytest`, `pypi:ruff`

**Out of scope:**

- No database, authentication or business route.
- No pytest configuration file (it would be a protected file; defaults plus conftest are the convention).
- No dashboard, tracing or metrics library.

Owner steps (not buildable by a session):

1. After the first push, confirm the GitHub Actions backend and docker jobs are green on `main` and that branch protection requires them.

**Execution record — 2026-12-14.** Merged via PR #4 (`e419e22`, 17 tests, `backend (sqlite)`, `backend (postgres)` and `docker` green on `main`; all three plus `frontend` and `GitGuardian Security Checks` required on `main` with `strict: true` — owner step complete). Deviations: `httpx2` replaces `httpx` (ADR-029), `PORTAL_ENV` defaults to `production` (ADR-030), and the CI Postgres 17 service container authenticates via `POSTGRES_HOST_AUTH_METHOD: trust` with no hardcoded password in `.github/workflows/ci.yml`. Carried forward: scalar echo under non-secret field names in 422s; lock checker does not check ranges or hashes; behind Render `FORWARDED_ALLOW_IPS` must stay unset and the image should start uvicorn with `--no-proxy-headers`, so the application's own trust rule decides which forwarded address to believe (corrected 2026-12-15 by WO-07; for WO-30); Dockerfile pins `python:3.12-slim` by tag only, as the default of its `BASE_IMAGE` build argument (since 2026-12-16 CI names that base and its Postgres service on `mirror.gcr.io`, a mirror of Docker Hub, because the registry refused the login GitHub's hosted runners carry and stopped every job before its first step; the mirror promises no availability, and which registry the deployment pulls from is WO-30's decision).

### WO-03 — Frontend walking skeleton

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-00 · **Risk:** `new_dependency`, `deploy` · **Size:** M

The Next.js shell every later screen is built on: TypeScript strict, Tailwind with design tokens, a few primitives, typed i18n from the first string, the Node test runner and the Vercel configuration with its function region pinned to Europe. Vercel runs functions in the USA by default, so the region is asserted by a test, not left to memory.

**Read first (official documentation):** Next.js (nextjs.org): App Router layouts and pages, `next/font/local`, environment variables, `next.config.ts` · React (react.dev): client components · TypeScript (typescriptlang.org): `tsconfig` strictness options · Tailwind CSS (tailwindcss.com): v4 PostCSS setup · shadcn/ui (ui.shadcn.com) · ESLint (eslint.org) and `eslint-config-next` · Node.js (nodejs.org): `node:test`, TypeScript support and its limits, npm `ci` and the lock file · `tsx` (github.com) as the loader for tests · Vercel (vercel.com): function regions, headers in `vercel.json`, plan limits

**Acceptance criteria** (command checks run from the repository root):

- AC-1 A Next.js App Router application with TypeScript strict mode and Tailwind CSS renders a placeholder home page; `npm run build` succeeds with no network access beyond the npm registry (fonts are self-hosted or system stacks, never `next/font/google`). *(check: `cd frontend && PORTAL_API_BASE_URL=http://api.test NEXT_TELEMETRY_DISABLED=1 npm run build`)*
- AC-2 Type-check and lint pass under the repository's config; the design tokens exist as CSS variables in `globals.css` and the `cn()` helper plus Button, Input, Label, Card and Alert primitives render with them (tests assert class composition, and that no primitive, component or page names a raw colour). *(check: `cd frontend && npm run typecheck && npm run lint && node --import tsx --test tests/wo03_shell.test.ts`)*
- AC-3 `frontend/vercel.json`, in the Vercel project's root directory, pins every function to one European region (`fra1`) and sets the baseline security headers; a test reads the file and fails if the region is absent or different, or if any baseline header is missing. *(check: `cd frontend && node --import tsx --test tests/wo03_vercel.test.ts`)*
- AC-4 All user-facing copy goes through one typed i18n module: dictionaries split one file per screen or feature and composed by one index, with a `useT()` hook and interpolation helpers, so that two work orders never edit the same dictionary file. A test parses the syntax tree of every file under `src/` outside the dictionaries and fails on hard-coded copy in JSX text, in attributes and in string literals (an opt-out comment must state a reason). *(check: `cd frontend && node --import tsx --test tests/wo03_i18n.test.ts`)*
- AC-5 The frontend test runner is Node's built-in `node:test` with `tsx` as its loader, so tests can import components and path aliases; it runs as `npm test`, which runs both `.test.ts` and `.test.tsx` files and fails when it finds none. The type-check is `npm run typecheck`: `next typegen`, then `tsc`. CI has a frontend workflow in its own file, `.github/workflows/frontend.yml`, that runs lint, type-check, the unit tests and `npm run build`; package dependencies are pinned in `package-lock.json` and installed with `npm ci`. *(check: `cd frontend && npm test && test -f .github/workflows/frontend.yml`)*

**Scope:** `frontend/src/app/layout.tsx`, `frontend/src/app/page.tsx`, `frontend/src/app/globals.css`, `frontend/src/components/ui/**`, `frontend/src/i18n/**`, `frontend/src/lib/utils/**`, `frontend/src/public/**`, `frontend/tests/**`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/next.config.ts`, `frontend/tsconfig.json`, `frontend/eslint.config.mjs`, `frontend/postcss.config.mjs`, `frontend/.env.example`, `frontend/.gitignore`, `frontend/README.md`, `.github/workflows/frontend.yml`, `frontend/vercel.json`

**Dependencies added:** `npm:next`, `npm:react`, `npm:react-dom`, `npm:typescript`, `npm:@types/node`, `npm:@types/react`, `npm:@types/react-dom`, `npm:tailwindcss`, `npm:@tailwindcss/postcss`, `npm:eslint`, `npm:eslint-config-next`, `npm:class-variance-authority`, `npm:clsx`, `npm:tailwind-merge`, `npm:lucide-react`, `npm:radix-ui`, `npm:tsx`

**Out of scope:**

- No routing beyond the root layout, no authentication, no data fetching.
- No UI kit beyond the primitives named in AC-2.
- No analytics, monitoring or A/B tooling.

Owner steps (not buildable by a session):

1. Create the Vercel project from the GitHub repository with `frontend` as its Root Directory (the project root, where `vercel.json` is read), confirm the function region reads Frankfurt in the project settings as well as in `frontend/vercel.json`, add `PORTAL_API_BASE_URL` to the project's environment variables, and check that the first preview deployment builds.

**Execution record — 2026-12-14.** Merged via PR #3 (`7edbce5`, 28 unit tests, `frontend` CI green on `main`; required check active). Deviations: `vercel.json` placed at `frontend/vercel.json` (ADR-028) and `tsx` added as test loader (ADR-027). Owner step done 2026-12-14: the Vercel project `onboarding-agent` exists with `frontend` as its Root Directory, its functions in Frankfurt, Node 24 to match CI, and `PORTAL_API_BASE_URL` set to a placeholder; its first deployment builds. Deployment Protection is on, from the team default. Carried to WO-30: replace the placeholder with the Render address, switch Deployment Protection off before clients use the site, and add the settings WO-08 names. Carried forward: opt-out comment must precede copy on the line; `.jsx` proof test uses `src/components/` as scratch; locale tags and `<option value>` are flagged without opt-out; lone lowercase strings in plain code pass; token contrast (`--success`, `--warning`, `--line`) for design pass; ESLint 10 peer warnings from `eslint-config-next`.

### WO-04 — Database core, tenancy and row-level security

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-02 · **Risk:** `rls`, `migration`, `new_dependency`, `deploy` · **Size:** M

Tenant isolation is the property the product must never lose, so it is enforced in the database from the first table. The design is the one JobFinderOS proved on the same stack: request-path transactions run as the `authenticated` role with the verified subject claim set, jobs and boot run as the table owner, and every policy lives in one place. SQLite has no row-level security; that leg proves the application logic and the Postgres leg proves isolation, and CI refuses a skipped test on that leg.

- **Tenant tables.** Organisations, organisation members, clients, projects, project members and audit events. Every later table inherits the same base.
- **Two session factories, no third.** `RequestSessionLocal` for the request path, `SessionLocal` for jobs, boot and scripts.
- **No Data API.** The frontend never queries PostgREST; `anon` is granted nothing and the public schema is not exposed through the Data API.

**Read first (official documentation):** SQLAlchemy 2.0 (docs.sqlalchemy.org): declarative base, `sessionmaker`, events · Alembic (alembic.sqlalchemy.org): revisions, upgrade and downgrade, single head · PostgreSQL (postgresql.org): row-level security, `CREATE POLICY`, `FORCE ROW LEVEL SECURITY`, roles and grants, `SET LOCAL` · psycopg 3 (psycopg.org) · Supabase (supabase.com): row-level security guide, exposing tables through the Data API, the local CLI

**Acceptance criteria** (contract tests in `backend/tests/test_wo04.py` (`test_ac_1` …)):

- AC-1 The tenancy model is explicit: one base model with a non-null `organisation_id` and an index that every tenant-owned table inherits (`organisations` is the tenant root keyed by `id`); a test walks the ORM metadata and fails for any table outside the published `organisation_id` allowlist (`alembic_version`, `organisations`) that lacks the column, and asserts every tenant table outside `alembic_version` (including `organisations`) is enabled and forced under row-level security in the policy source.
- AC-2 A request session is opened only with a verified principal and sets, inside the same transaction, role `authenticated` and the principal's subject; without a principal it sets no subject, so policies match nothing. A source-level test proves the request factory is the only place the subject claim is written.
- AC-3 Policies live in one package (`backend/app/core/rls/`) as idempotent SQL applied by the migrations and by the test bootstrap through one `apply_rls(connection)`; on SQLite it is a documented no-op. The package holds one module per group of tables and one registry line per module, so two work orders never edit the same policy file. A test asserts the package defines, for every tenant table, the documented organisation-member policy and (where `ARCHITECTURE.md` §4 grants project-member access) the project-member policy — leaving tables with no client access deny-all for project members — and grants nothing to `anon`.
- AC-4 Postgres-only trap test: with two organisations seeded through the service session, an unscoped `SELECT` on every tenant table through a request session returns only the principal's organisation's rows, and zero rows without a principal. Revert-checked: removing the claim propagation makes the test fail.
- AC-5 Postgres-only: a project member sees rows of their own project only, never another project of the same organisation, and can never read organisations, clients, organisation members, project members or audit events (invitations are added and tested in WO-06); an organisation member sees every row of their organisation and no row of another.
- AC-6 Migrations run from an empty database to head and back to base on Postgres and SQLite, and the chain has exactly one head. Every migration that creates a tenant table applies the policy package, so a test that steps through each migration on Postgres finds row-level security enabled on every tenant table at every step.
- AC-7 The test bootstrap never touches a live database: `conftest.py` is the only writer of the database setting; on Postgres it accepts only a database whose name ends in `_test` or `_ci`, and a guard aborts the session otherwise (proved by pointing it at a name without the suffix).
- AC-8 CI's Postgres leg runs the whole suite against a Postgres service with the roles and schemas the application expects, created by the test bootstrap, and fails when any test is skipped on that leg (a source-level test pins the guard step).

**Scope:** `backend/app/core/database.py`, `backend/app/core/rls/**`, `backend/app/models/**`, `backend/app/core/config.py`, `backend/alembic/**`, `backend/alembic.ini`, `backend/tests/**`, `backend/requirements*`, `.github/workflows/ci.yml`, `backend/.env.example`, `README.md`

**Dependencies added:** `pypi:sqlalchemy`, `pypi:alembic`, `pypi:psycopg`, `pypi:psycopg-binary`

**Slices** (one session builds one):

- S1 — ORM base, the six tenant tables, Alembic baseline, test database guard (AC-1, AC-6, AC-7)
- S2 — The two session factories and the policy package with its trap tests (AC-2, AC-3, AC-4, AC-5, AC-8)

**Execution record — 2026-12-14.** Merged as two pull requests: S1 in PR #6 (`cb4ee23`) and S2 in PR #7 (`fce273c`). Built in three review rounds per slice; 32 tests on the Postgres leg, 0 skipped, with the CI guard refusing a skip. Deviations from the order: `organisations` is the tenant root and carries no `organisation_id`; children reference parents through composite same-organisation foreign keys, because foreign-key checks bypass row-level security; `alembic_version` is revoked and forced under row-level security; every migration applies the whole live policy package, so revision `0001` converges on the full package on a fresh database and `0002` exists for a pre-existing one. Carried forward: the service login needs `BYPASSRLS` and membership in `authenticated` (provisioned for a non-superuser role, verified on a non-superuser shape); `GRANT USAGE ON SCHEMA public TO authenticated` runs unguarded and must be guarded if a migration role without that grant is ever used; the models define no ORM relationships, so multi-table seeds flush one dependency level at a time; the engine lock and connection pool are not proven under concurrent load; hosted Supabase was simulated, not contacted.

**Execution record — 2026-12-23, log fix.** Merged as PR #42 (`fbb077d`; 176 passed and 31 were skipped on SQLite, 207 passed and none was skipped on Postgres, the image built and booted). A failed statement wrote its row's values into the log, a client's words among them, against invariant 8. Every engine, the migrations' included, is now built by `create_engine_hiding_parameters` in `backend/app/core/database.py`, which hides the statement's parameters and removes row values from the driver's own message; a test refuses an engine built any other way. The cost is that a Postgres error loses its DETAIL, HINT and CONTEXT lines in the log; constraint, table and column names stay.

**Out of scope:**

- No authentication and no principal resolution (WO-05).
- No business tables beyond the six named.
- No repository or service layer.

### WO-05 — Authentication and principals

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-04 · **Risk:** `auth`, `new_dependency` · **Size:** M

Supabase Auth owns identities; the API verifies its access tokens and resolves the caller to a membership row. Identity is taken from the verified token and from the database, never from a header, a cookie or an editable claim, and the resolved principal is what row-level security reads.

**Read first (official documentation):** Supabase (supabase.com): Auth JSON web tokens, the JWKS endpoint, signing algorithms · PyJWT (pyjwt.readthedocs.io): JWKS client, audience and issuer validation, allowed algorithms · FastAPI (fastapi.tiangolo.com): dependencies, security utilities · OWASP (owasp.org): JSON web token weaknesses

**Acceptance criteria** (contract tests in `backend/tests/test_wo05.py` (`test_ac_1` …)):

- AC-1 Access tokens are verified, never merely decoded: signature against the project's JWKS (fetched over HTTPS from `PORTAL_SUPABASE_URL`, cached, key id pinned), an issuer belonging to the configured Supabase project and the audience Supabase signs for its access tokens (confirmed against a real token at build time). Tests mint tokens with a test key pair and a stubbed JWKS fetch, and prove that an expired token, a wrong issuer, a wrong audience, a wrong key, `alg=none` and an algorithm-confusion token are each rejected with 401.
- AC-2 A verified token resolves to a principal from membership rows, never from token claims: an organisation principal for an active organisation member, a project principal for an active project member. A valid token with no active membership is 403 `not_a_member`; a suspended member counts as no membership.
- AC-3 The dependencies `require_org_member(*roles)`, `require_org_admin` and `require_project_member(project_id)` fail closed: no or invalid token gives 401 with `WWW-Authenticate: Bearer`; an insufficient role gives 403; a project outside the caller's membership gives 404 so that ids are not enumerable. One test per branch.
- AC-4 No route takes identity from a header, a cookie or a body: a source-level test fails if any route reads a user identifier from anywhere but the principal dependency, and a request carrying forged `X-User-Id` or `X-Organisation-Id` headers is ignored.
- AC-5 Postgres-only: the resolved principal drives row-level security. An organisation A member lists only organisation A's projects and receives 404 for organisation B's project id on every route.
- AC-6 Authentication failures are logged without personal data: a canary test sends a failing request carrying a unique email and token and asserts that neither appears in the captured logs.

**Scope:** `backend/app/auth/**`, `backend/app/core/security.py`, `backend/app/api/**`, `backend/app/main.py`, `backend/app/core/config.py`, `backend/tests/**`, `backend/requirements*`

**Dependencies added:** `pypi:pyjwt`, `pypi:cryptography`

**Out of scope:**

- No invitation flow and no client-facing route (WO-07).
- No password policy, multi-factor or session management: Supabase Auth owns them.
- No front-end sign-in (WO-08).

### WO-06 — Admin API for organisations, clients, projects and invitations

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-05 · **Risk:** `auth`, `external_service`, `privacy`, `rls`, `migration`, `new_dependency` · **Size:** M

The internal surface the dashboard is built on: who belongs to the organisation, which clients and projects exist, and the invitation that lets one client into one project. An invitation is a 32-byte random secret stored only as a hash; the URL is shown once and can never be recovered or listed.

**Read first (official documentation):** FastAPI (fastapi.tiangolo.com): request bodies, response models, status codes · pydantic (docs.pydantic.dev): strict mode, extra fields, `EmailStr` · Supabase (supabase.com): the Admin API for users · Python (docs.python.org): `secrets`, `hashlib` · RFC 9110 (rfc-editor.org): status codes

**Acceptance criteria** (contract tests in `backend/tests/test_wo06.py` (`test_ac_1` …)):

- AC-1 `python -m app.cli bootstrap-owner --email <owner> --org <name>` creates the organisation and its owner membership for a Supabase user (looked up or created through the Admin API, which is stubbed in tests) and is idempotent; without the service key it refuses before any write.
- AC-2 Internal endpoints `GET/POST /api/v1/admin/clients`, `GET/POST /api/v1/admin/projects` and `GET/PATCH /api/v1/admin/projects/{id}` are reachable by organisation members only, viewers get 403 on writes, every write is validated with pydantic (email format, length caps, no unknown fields) and is recorded as one audit event naming actor, organisation, object and action.
- AC-3 Project status is a closed state machine (`draft`, `invited`, `in_progress`, `discovery_complete`, `in_review`, `approved`, `handed_over`, and `archived` from any state). An illegal transition is 409 and writes nothing; the table is one function with a test per legal and per illegal edge.
- AC-4 `POST /api/v1/admin/projects/{id}/invitations` creates an invitation bound to one email and role with a configurable expiry (default 14 days, maximum 90), stores only the SHA-256 of a 32-byte random token and returns the invitation URL exactly once. The raw token appears nowhere in the database, the logs or the audit rows (tests search all three).
- AC-5 Creating an invitation for a project and email pair revokes that pair's earlier pending invitations. A `draft` project moves to `invited`; a project in any other status keeps it and the invitation is still created; an `archived` project answers 409 and nothing is written. `POST .../invitations/{id}/revoke` sets `revoked_at` and is idempotent, and answers 409 for an invitation that has been accepted; `GET .../invitations` never returns token material.
- AC-6 Postgres-only: invitations, organisation members and audit events are unreadable through a project member's request session even with a direct unscoped query, and another organisation's member gets zero rows.

**Scope:** `backend/app/organisations/**`, `backend/app/clients/**`, `backend/app/projects/**`, `backend/app/invitations/**`, `backend/app/audit/**`, `backend/app/cli/**`, `backend/app/cli.py`, `backend/app/integrations/__init__.py`, `backend/app/integrations/supabase_admin.py`, `backend/app/api/**`, `backend/app/main.py`, `backend/app/core/config.py`, `backend/app/models/invitations.py`, `backend/app/models/__init__.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*`

**Dependencies added:** `pypi:email-validator`

**Slices** (one session builds one):

- S1 — Bootstrap command, organisations, clients and projects with the audit seam (AC-1, AC-2, AC-3)
- S2 — Invitations: creation, revocation and the unreadable-by-client proof (AC-4, AC-5, AC-6)

**Out of scope:**

- No invitation acceptance (WO-07).
- No email delivery: the dashboard copies the link and the owner sends it.
- No organisation settings, roles beyond owner, admin, analyst and viewer, or billing.

### WO-07 — Invitation acceptance and consent

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-06 · **Risk:** `auth`, `privacy`, `rls`, `migration`, `external_service` · **Size:** M

The moment a stranger becomes a client. The link proves nothing on its own: the client must sign in with the email the invitation names, the API confirms that mailbox with Supabase, and only then is a membership written. Every refusal looks the same from the outside.

**Read first (official documentation):** Supabase (supabase.com): sign in with email OTP and magic link, the PKCE flow, email templates, auth rate limits, the Admin API for users · RFC 9110 and RFC 6585 (rfc-editor.org): 403, 429, `Retry-After`

**Acceptance criteria** (contract tests in `backend/tests/test_wo07.py` (`test_ac_1` …)):

- AC-1 `POST /api/v1/invitations/preview` takes the token in the request body, never in a URL, and returns the project title, the organisation name, a masked email and a status of `valid`, `expired`, `revoked` or `used`; it returns no other field.
- AC-2 `POST /api/v1/invitations/accept` requires a verified session whose confirmed email equals the invitation email (case-insensitive, trimmed), confirms that email through the Supabase Admin API (cached per user for at most five minutes), creates the project membership, marks the invitation accepted, records an audit event and returns the project id.
- AC-3 Every refusal is the same generic 403 and writes nothing: wrong email, unconfirmed email, unknown token, expired, revoked, or already accepted by a different user. A repeat call by the accepting user returns 200 with the same membership.
- AC-4 A membership opens exactly one project: the new member's principal is a project member, the project's client routes accept it, other projects of the same organisation answer 404 and every admin route answers 403.
- AC-5 Preview and acceptance are rate limited per source address and per token by a sliding-window limiter stored in the database; the limit answers 429 with `Retry-After`, and the limiter behaves identically on SQLite and Postgres.
- AC-6 `POST /api/v1/consents` lets a project member record consent to a privacy notice version: one row per user, project and version. The notice version is a constant in code and its text lives under `legal/`.

**Scope:** `backend/app/api/**`, `backend/app/auth/dependencies.py`, `backend/app/invitations/**`, `backend/app/projects/**`, `backend/app/integrations/supabase_admin.py`, `backend/app/models/consents.py`, `backend/app/models/ratelimit.py`, `backend/app/models/__init__.py`, `backend/app/core/ratelimit.py`, `backend/app/core/rls/**`, `backend/app/core/config.py`, `backend/app/main.py`, `backend/alembic/**`, `legal/**`, `backend/tests/**`, `backend/.env.example`, `README.md`

**Out of scope:**

- No front-end page (WO-10).
- No re-sending, reminders or expiry notifications.
- No transfer of an invitation to another email: revoke and create a new one.

Owner steps (not buildable by a session):

1. Review the privacy notice text under `legal/` before any client sees the invitation page.

### WO-08 — Frontend authentication, API bridge and app shells

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-03, WO-05, WO-06 · **Risk:** `auth`, `new_dependency` · **Size:** M

The browser talks to one origin only. A route handler forwards same-origin `/api` calls to the FastAPI service with the session the server holds, so no token is ever readable by page scripts and the API needs no cross-origin configuration. The stream for the interview passes through the same bridge unchanged.

- **Session.** `@supabase/ssr`, PKCE flow: the whole Supabase session in an http-only, `SameSite=Lax`, `Secure` cookie, refreshed in the proxy; no Supabase client runs in the browser.
- **Bridge.** One catch-all route under `/api/[...path]` with a path and method allowlist, the backend address from a server-only setting, response bodies streamed through.
- **Shells.** An admin layout and a client layout, both gated on the server.

**Read first (official documentation):** `@supabase/ssr` and `supabase-js` (supabase.com): the Next.js guide, cookies, PKCE, code exchange · Next.js (nextjs.org): route handlers, streaming responses, cookies, redirects · React Hook Form (react-hook-form.com) · Zod (zod.dev) · jsdom (github.com) · OWASP (owasp.org): cross-site request forgery prevention · Vercel (vercel.com): function duration limits and regions

**Acceptance criteria** (command checks run from the repository root):

- AC-1 Session handling uses the PKCE flow and keeps the whole Supabase session in an http-only, `SameSite=Lax`, `Secure` cookie, set through the library's own cookie options; the session is refreshed in `frontend/src/proxy.ts` and no Supabase client runs in the browser. No Supabase token is ever written to `localStorage`, a URL or a cookie that page scripts can read (a test walks the auth module and asserts it, and reads every cookie the application sets). *(check: `cd frontend && node --import tsx --test tests/wo08_session.test.ts`)*
- AC-2 `/auth/callback` exchanges the `code` for a session and redirects only to a relative `next` path on the same origin; an absolute, protocol-relative or off-site `next` falls back to `/`. *(check: `cd frontend && node --import tsx --test tests/wo08_callback.test.ts`)*
- AC-3 The bridge forwards to the backend named by `PORTAL_API_BASE_URL` (server-only), attaches the server-side access token, streams the response body through unchanged (server-sent events included) and refuses any path or method outside its allowlist with 404. Tests cover `..`, encoded slashes, an absolute URL and a foreign host: the bridge is never an open proxy. *(check: `cd frontend && node --import tsx --test tests/wo08_bridge.test.ts`)*
- AC-4 The admin shell and the client shell gate on the server: no session redirects to `/login` or to the invitation sign-in, a session without membership gets a clear no-access page, and each shell has loading and error states. *(check: `cd frontend && node --import tsx --test tests/wo08_shells.test.ts`)*
- AC-5 Internal users sign in with a magic link; sign-out clears the session on the server and the cookie. Every call goes through one `apiFetch()` helper that adds the request id, maps backend errors to typed errors (401, 403, 409, 422, 429) and shows a message from the i18n dictionary. *(check: `cd frontend && node --import tsx --test tests/wo08_apifetch.test.ts`)*
- AC-6 Every state-changing bridge route requires the `Origin` header to equal the deployment origin; a missing or different origin on a POST is refused with 403. *(check: `cd frontend && node --import tsx --test tests/wo08_origin.test.ts`)*

**Scope:** `frontend/src/lib/supabase/**`, `frontend/src/lib/auth/**`, `frontend/src/lib/api/**`, `frontend/src/lib/utils/**`, `frontend/src/proxy.ts`, `frontend/src/app/auth/**`, `frontend/src/app/login/**`, `frontend/src/app/api/**`, `frontend/src/app/admin/**`, `frontend/src/app/p/**`, `frontend/src/components/shell/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/next.config.ts`, `frontend/.env.example`, `README.md`, `frontend/README.md`

**Dependencies added:** `npm:@supabase/ssr`, `npm:@supabase/supabase-js`, `npm:react-hook-form`, `npm:zod`, `npm:@hookform/resolvers`, `npm:jsdom`

**Out of scope:**

- No business screens beyond the two empty shells.
- No direct browser-to-API calls and no CORS configuration.
- No client sign-in page: it arrives with WO-10 on the invitation route.
- No cross-site request forgery token yet (WO-27 adds it to the origin check).


---

## Phase 2 — Client onboarding

The client's journey: the invitation, the landing page, the discovery engine and its model adapter, the interview by text, documents, and everything that turns answers into findings and a complexity level.

### WO-09 — Admin screens for projects and invitations

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-08 · **Risk:** `new_dependency` · **Size:** M

The first screens an internal user sees: the project list, creating a client and a project, and issuing the one link a client needs. The link is the only secret in the product that is shown to a person, so it is shown once and cleared when the dialog closes.

**Read first (official documentation):** React (react.dev): controlled forms, lists and keys · shadcn/ui (ui.shadcn.com): Dialog, Table, Select · Radix UI (radix-ui.com): Dialog focus management · axe-core (github.com): rule descriptions · WAI-ARIA Authoring Practices (w3.org): modal dialog, labels · React Hook Form (react-hook-form.com) · Zod (zod.dev)

**Acceptance criteria** (command checks run from the repository root):

- AC-1 The projects list shows every project of the organisation with status, client and last activity, and has designed empty, loading and error states; it is usable at 360 px and on desktop (component tests assert the rendered structure and the status-to-label mapping for every status). *(check: `cd frontend && node --import tsx --test tests/wo09_projects.test.ts`)*
- AC-2 Creating a client and a project uses validated forms whose schemas are shared with the tests; server errors render inline, a duplicate client name is surfaced, and the new project appears at the top of the list. *(check: `cd frontend && node --import tsx --test tests/wo09_create.test.ts`)*
- AC-3 The invitation dialog takes an email, a role and an expiry, calls the API once and shows the invitation link exactly once in a copyable field with a warning that it will not be shown again; closing the dialog clears the link from component state. *(check: `cd frontend && node --import tsx --test tests/wo09_invite.test.ts`)*
- AC-4 The invitations table lists each invitation with status (`pending`, `accepted`, `revoked`, `expired`) and lets an owner or admin revoke with a confirmation step; revoke is disabled for invitations that are already terminal. *(check: `cd frontend && node --import tsx --test tests/wo09_revoke.test.ts`)*
- AC-5 Accessibility: every form control has a programmatically associated label, errors are announced through `aria-live`, focus moves into a dialog on open and back to its trigger on close, and each screen's rendered markup passes axe-core with no serious or critical violation. *(check: `cd frontend && node --import tsx --test tests/wo09_a11y.test.ts`)*

**Scope:** `frontend/src/app/admin/**`, `frontend/src/components/admin/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/src/lib/api/bridge-allowlist.ts`

**Dependencies added:** `npm:axe-core`

**Out of scope:**

- No project detail screen beyond the link to it (WO-23 builds the workspace).
- No bulk import of clients or projects.
- No email sending from the dialog.

Owner steps (not buildable by a session):

1. On the preview deployment, create a client, a project and an invitation as your own user and confirm the link opens the client page (the page itself is WO-10; a clear not-found is acceptable until then).

### WO-10 — Client screens for invitation acceptance and onboarding

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-07, WO-08, WO-09 · **Risk:** `auth`, `privacy` · **Size:** M

The client's first five minutes. The invitation page says who is asking and what will happen, gets consent, and signs the client in with a code sent to the invited address; the landing page then explains the interview before anything is recorded or sent. The client never types an address (ADR-032), so the order also delivers the one backend route that the sign-in needs (AC-7).

**Read first (official documentation):** Supabase (supabase.com): sign in with email OTP and magic link (`signInWithOtp` and `shouldCreateUser`), `verifyOtp`, the PKCE flow and the callback route, email templates, auth rate limits · Next.js (nextjs.org): route handlers, route metadata, redirects · HTML (developer.mozilla.org): `referrerpolicy`, `autocomplete` values · WAI-ARIA Authoring Practices (w3.org)

**Acceptance criteria** (command checks run from the repository root):

- AC-1 `/invite/[token]` shows the project title, the organisation name and the masked email from the preview endpoint with the privacy notice and a required consent checkbox; an expired or revoked invitation shows a specific message with a contact hint and no sign-in control; a used invitation says it has already been accepted and still offers sign-in, because that is how the person who accepted it comes back. *(check: `cd frontend && node --import tsx --test tests/wo10_invite.test.ts`)*
- AC-2 Sign-in is an emailed one-time code, and the client never types or edits an address: the page sends the invitation token to a route handler, which takes the invited address from the address endpoint (AC-7) and calls `signInWithOtp` on the server for that address alone, creating the client's sign-in identity at the first request; the six-digit code is verified on the server with `verifyOtp`; the emailed magic link is accepted through the `/auth/callback` route and brings the client back to the invitation; the provider's 60-second resend limit is honoured and a rate-limit error shows the waiting time. The page never receives the address: the address endpoint is not in the browser bridge's allowlist. *(check: `cd frontend && node --import tsx --test tests/wo10_signin.test.ts`)*
- AC-3 After sign-in the page calls the accept endpoint once, records consent through the consent endpoint and lands on `/p/{projectId}`; a refusal shows the generic refusal text and never reveals which condition failed. *(check: `cd frontend && node --import tsx --test tests/wo10_accept.test.ts`)*
- AC-4 The onboarding landing shows a welcome message, a plain-language explanation of the discovery process, an estimated duration derived from the number of uncovered essential areas, the progress summary, the privacy and recording statement and a visible text option; nothing is recorded or streamed before the client acts. *(check: `cd frontend && node --import tsx --test tests/wo10_landing.test.ts`)*
- AC-5 The invitation route sets `Referrer-Policy: no-referrer` and the token is replaced in the address bar by the project URL after acceptance (tests assert the route metadata and the redirect target). *(check: `cd frontend && node --import tsx --test tests/wo10_referrer.test.ts`)*
- AC-6 Both pages pass axe-core and work at 360 px; the code input is one field with `autocomplete="one-time-code"`, a numeric input mode and a clear label. *(check: `cd frontend && node --import tsx --test tests/wo10_a11y.test.ts`)*
- AC-7 `POST /api/v1/invitations/address` takes the token in the request body, never in a URL, and answers the invited address for a `valid` or `used` invitation; an expired, revoked or unknown invitation is the same generic 404 as the preview, and the route sits behind the preview's rate limits. *(check: `cd backend && .venv/bin/python -m pytest -q tests/test_wo10.py`)*

**Scope:** `frontend/src/app/invite/**`, `frontend/src/app/p/**`, `frontend/src/lib/auth/**`, `frontend/src/lib/api/**`, `frontend/src/components/client/**`, `frontend/src/components/privacy/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `frontend/src/app/auth/**`, `frontend/src/app/api/auth/**`, `backend/app/api/v1/invitations.py`, `backend/tests/test_wo10.py`, `backend/tests/test_wo05.py`, `README.md`

**Execution record — 2026-12-23.** Merged as PR #45 (`2353608`; 238 passed and 72 were skipped on SQLite, 310 passed and none was skipped on Postgres, 224 frontend tests passed, the image built and booted). The built app was also driven in a browser at 360 px, against a stand-in backend and sign-in provider. The scope was widened by `backend/tests/test_wo05.py`: that file pins the routes that work without a sign-in, and the address route (AC-7) is the second. Not verified: no real email was sent and no real sign-in was made, and the accessibility tests do not check colour contrast. Both owner steps below are open, and the email template of step 2 comes first: without it the email may carry only the link.

**Out of scope:**

- The interview screen itself (WO-15).
- No password sign-in for clients, and no self-service registration: a client's sign-in identity is created only by the first code request for their invitation.
- No reminder emails for pending invitations.

Owner steps (not buildable by a session):

1. Receive a real invitation mail on a phone and on a laptop, open the link in the same browser and in another one, and record in the execution record which path worked and how long delivery took.
2. In the provider project, before the first real invitation: a sign-in email template that shows the six-digit code, and a first code request that creates the sign-in identity of an address the provider has never seen; record what was set.

### WO-11 — Discovery framework, coverage and planner

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-04 · **Risk:** `rls`, `migration`, `safety` · **Size:** M

The part of the engine that holds no model and no database: what must be discovered, how complete a project is, what to ask next, and when the interview may end. It is ordinary code so that completion is a fact that can be tested, not a feeling a model reports.

- **Framework as code.** `backend/app/discovery/framework/v1.py`: ten areas, named slots, each essential or optional. A released version is immutable; a change is a new version, and every coverage snapshot names the version it was computed with.
- **Statuses.** The six of PRD §4.2 with a closed transition table.

**Read first (official documentation):** pydantic (docs.pydantic.dev): models and validation · Python (docs.python.org): `enum`, `dataclasses` · pytest (docs.pytest.org): parametrize · PostgreSQL (postgresql.org): policies with joins to membership tables

**Acceptance criteria** (contract tests in `backend/tests/test_wo11.py` (`test_ac_1` …)):

- AC-1 `backend/app/discovery/framework/v1.py` defines the ten areas of PRD §3 with named slots marked essential or optional and a `framework_version`; a test asserts the area ids match the PRD's ten sections, that the slot id list equals a pinned list, and that every essential slot names the requirement kind it produces.
- AC-2 `compute_coverage(framework, requirements, open_questions)` is a pure function returning per-area and per-slot states (`unaddressed`, `partial`, `covered`, `unresolved`) and the missing essential slots; it is deterministic, monotonic (a confirmed requirement never lowers coverage) and reaches no database or model.
- AC-3 Requirement status is a closed transition table for `confirmed`, `derived`, `proposed`, `assumed`, `unresolved` and `rejected`: a model or a job may create a requirement only as `proposed`, `derived` or `unresolved`; only an identified human may move one to `confirmed`; `rejected` is terminal; an illegal transition raises and writes nothing.
- AC-4 `plan_next(coverage, recent_slots, findings)` returns a `TurnPlan` naming the slots to address, the items the reply must mention (an open contradiction or clarification first) and the slots it must not ask again; it prefers open contradictions, then uncovered essential slots, then partial areas, never re-targets a slot covered in the last two turns, and is deterministic.
- AC-5 `can_complete(coverage, findings)` is true only when every essential slot is `covered` or `unresolved` and no contradiction finding is open; it is the single completion gate and a source-level test proves the interview API calls no other.
- AC-6 Requirements, evidence links, findings and open questions are tenant tables with policies in the policy package: a project member reads those of their project and updates only the confirmation columns; an organisation member has full access inside their organisation (Postgres-only).

**Scope:** `backend/app/discovery/framework/**`, `backend/app/discovery/coverage.py`, `backend/app/discovery/statuses.py`, `backend/app/discovery/planner.py`, `backend/app/discovery/__init__.py`, `backend/app/models/requirements.py`, `backend/app/models/findings.py`, `backend/app/models/__init__.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`

**Slices** (one session builds one):

- S1 — Framework v1, status transitions and coverage with their tables (AC-1, AC-2, AC-3, AC-6)
- S2 — Planner and the completion gate (AC-4, AC-5)

**Out of scope:**

- No model call, prompt or extraction (WO-12, WO-13).
- No interview API (WO-14).
- No editing of the framework after release: a change is a new version.

### WO-12 — Model provider layer and usage ledger

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-04 · **Risk:** `external_service`, `privacy`, `rls`, `migration`, `new_dependency` · **Size:** M

One door to the language model. Every call names why it is being made, which model and prompt version answered, what it cost, and what came back, and nothing about a client is kept beyond identifiers. Claude is the default provider through a thin adapter so the provider can be changed without touching the engine.

- **Default model.** `claude-opus-5-5` for every purpose unless the owner overrides one through settings. A cheaper model is the owner's decision, made on numbers from WO-32.
- **Hermetic tests.** Recorded SDK-shaped responses with the transport stubbed; the live smoke test is opt-in and never runs in CI.

**Read first (official documentation):** Anthropic (platform.claude.com): the Messages API, structured outputs, effort, fallbacks, streaming, errors and rate limits, `inference_geo`, API and data retention · the Anthropic Python SDK (github.com and platform.claude.com)

**Acceptance criteria** (contract tests in `backend/tests/test_wo12.py` (`test_ac_1` …); manual checks are owner steps below):

- AC-1 One `LLMClient` protocol with two implementations behind a registry chosen by `PORTAL_LLM_PROVIDER`: `anthropic` through the official SDK and `fake` with scripted responses (the default in tests); production boot refuses `fake`.
- AC-2 Every call names a purpose from a closed registry (interview reply, extraction, gap analysis, follow-up generation, complexity assessment, PRD narrative, document grounding, image description); each purpose pins its model, effort, output schema and token budget in one table.
- AC-3 Structured output is validated before use: a response that does not parse against the purpose's schema is a typed error that callers handle; it is never partially applied, silently repaired or logged with its content. Timeouts, 429 and 5xx get bounded retries with back-off that honours `Retry-After`, and a refusal stop reason is its own outcome.
- AC-4 Prompt templates are files with a content hash; every `ai_calls` row stores provider, model, purpose, prompt version, token counts, latency and outcome but no prompt or response content. `backend/scripts/update_prompt_manifest.py` is the one script that writes the manifest, and `backend/tests/test_llm_prompt_pins.py` compares the templates with it and fails on a silent prompt edit.
- AC-5 Spend guards: each organisation has a monthly token and cost budget; when the ledger's month total reaches it, calls fail with a typed `budget_exhausted` error before any request is sent, and a process-wide gate caps calls in flight with reserved slots for interactive purposes.
- AC-6 Tests run hermetically against recorded responses: plain success, structured-output success, refusal, malformed output, timeout, 429 then success and budget exhausted, one test each. The live smoke test behind `PORTAL_RUN_LLM_SMOKE=1` is skipped by default.
- AC-7 *(manual check)* Set a monthly spend limit on the Anthropic workspace and keep the key only in the local environment file and the deployment's secret store.

**Scope:** `backend/app/llm/**`, `backend/app/models/ai_calls.py`, `backend/app/models/__init__.py`, `backend/app/models/tenants.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*`, `backend/app/core/config.py`, `backend/scripts/update_prompt_manifest.py`, `README.md`, `backend/.env.example`

**Dependencies added:** `pypi:anthropic`

**Slices** (one session builds one):

- S1 — Protocol, registry, the two clients and the hermetic test rig (AC-1, AC-2, AC-6)
- S2 — Validation, retries, prompt manifest and the ledger with its guards (AC-3, AC-4, AC-5)

**Out of scope:**

- No prompt other than the ones this order's tests need: interview, extraction and document prompts belong to their own orders.
- No tool use, function calling or agent loop: every call is a single request.
- No vector store, embeddings or retrieval.

Owner steps (not buildable by a session):

1. *(a manual check above)* Set a monthly spend limit on the Anthropic workspace and keep the key only in the local environment file and the deployment's secret store.

### WO-13 — Job queue and extraction pipeline

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-11, WO-12 · **Risk:** `safety`, `rls`, `migration`, `external_service`, `privacy` · **Size:** M

How what the client says becomes requirement records without anything being invented. After each turn a background job reads the new messages, asks the model for candidates, and then checks every item against the source: a quote that is not in the message does not exist. The model proposes; the rules decide the status.

**Read first (official documentation):** PostgreSQL (postgresql.org): `FOR UPDATE SKIP LOCKED`, advisory locks · SQLAlchemy (docs.sqlalchemy.org): `with_for_update`, session boundaries · SQLite (sqlite.org): locking and unsupported statements · Anthropic (platform.claude.com): structured outputs

**Acceptance criteria** (contract tests in `backend/tests/test_wo13.py` (`test_ac_1` …)):

- AC-1 A Postgres-backed job queue with leases: a job is claimed atomically (`FOR UPDATE SKIP LOCKED` on Postgres, an equivalent single-writer claim on SQLite), an expired lease is recoverable, a failure is retried with back-off up to `max_attempts` and then parked as `dead`; handlers are idempotent by job key.
- AC-2 One drainer runs as an in-process thread in the API (`PORTAL_JOBS_DRAINER=thread`), inline for tests or as `python -m app.worker`; tests drive `drain_once(kind)` and never depend on thread timing.
- AC-3 The turn-extraction handler asks the model for candidates, updates, contradictions and clarifications as structured output and validates every item on the server: an evidence quote must be a verbatim substring of the cited message (whitespace normalised), a slot id must exist in the session's framework version, an updated id must belong to the project. An item that fails is dropped and counted, never stored.
- AC-4 Status is assigned by rules, never by the model: a candidate with a verified quote becomes `derived`; one the model flags as inferred, or whose quote could not be verified, becomes `proposed` at most; a clarification the client could not answer becomes `unresolved`. No code path lets a job create or set a requirement to `confirmed`.
- AC-5 Re-running extraction over the same messages is idempotent: no duplicate requirements and no duplicate findings (each finding has a stable key). A reported contradiction opens one finding linked to both requirement ids; a clarification opens an open question that the planner consumes.
- AC-6 Jobs use the service session and scope every read and write by the organisation and project on the job: a Postgres-only test runs a job for organisation A while organisation B holds matching data and asserts nothing of B is read or written.
- AC-7 No model call happens while a database transaction is open: a source-level test proves the handler's boundaries (read and commit, call, new transaction, write).

**Scope:** `backend/app/jobs/**`, `backend/app/models/jobs.py`, `backend/app/models/__init__.py`, `backend/app/models/findings.py`, `backend/app/discovery/extraction/**`, `backend/app/discovery/validation/**`, `backend/app/llm/prompts/**`, `backend/app/llm/purposes.py`, `backend/app/llm/providers/anthropic_client.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/app/core/config.py`, `backend/app/main.py`, `backend/app/worker.py`, `README.md`, `backend/.env.example`

**Slices** (one session builds one):

- S1 — Queue table, leases, retries and the drainer (AC-1, AC-2)
- S2 — Extraction handler, validation and status rules (AC-3, AC-4, AC-5, AC-6, AC-7)

**Execution record — 2026-12-16.** Merged as two pull requests: S1 in PR #28 (`12f1550`, 2026-12-15) and S2 in PR #33 (`4e3b68e`, 2026-12-16; 143 tests passed and 25 were skipped on SQLite, 168 passed and none was skipped on Postgres, the image built and booted). The scope was widened by PR #34 (`6f23b7d`) to include `backend/app/llm/providers/anthropic_client.py`, which the structured extraction call needed. S2 went through five review rounds in all. Deviations from the order: a candidate whose quote does not verify is dropped and counted, not stored as `proposed`; a clarification the client could not answer is an open question with status `unresolved`, set from the model's `could_not_answer` flag; a contradiction that names fewer than two distinct requirements is dropped, never fatal to the answer; a finding is linked to its requirements through the table `finding_requirements`, which has its own policies; the schema sent to the provider is the SDK's `transform_schema` rendering, because the provider refuses constraint keywords, so a cap is a description on the wire while the pinned model still refuses an answer beyond one; the identities of a requirement, a clarification and an evidence row are derived from the session and the turn, so a re-run writes nothing new. Carried forward: to WO-14, as its AC-8 and AC-9 — a `rejected` requirement is listed in the prompt and accepted as an update target and as a party to a contradiction, the existing-requirements read has no `ORDER BY`, a cited message id is matched exactly, and the seam caps neither the number nor the length of a turn's messages — and the two docstrings that describe an evidence id's derivation leave out the session and the turn; to WO-29 (AC-5) — a job parked dead is revived only there, because offering its key again returns the same dead job; to WO-27 — a stored statement is rendered outside the untrusted-data markers, and a client can type the end marker; to WO-32 — one over-cap item refuses the whole answer, a one-letter quote verifies, and the prompt's requirements section grows with the project; for the next order touching the tests — the AC-7 source scan recognises only a bare `make_call` inside a `with` block, and the catalog comparison covers foreign-key names only. Not verified: no live model call has ever been made, so the provider's refusal of the raw schema is what its documentation says and not something observed; the turn loader is a double, so no real turn has ever been extracted.

**Out of scope:**

- Gap analysis, follow-up generation and complexity (WO-19).
- No Redis, no external broker and no scheduled jobs beyond retries.
- No streaming or interactive use of the queue.

### WO-14 — Interview API

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-07, WO-13 · **Risk:** `privacy`, `rls`, `migration`, `external_service`, `safety` · **Size:** M

The conversation endpoint the client screens and, later, the voice agent share. A turn is a fixed sequence: store the client's words, let the planner choose the topic, stream the reply, store it, queue the extraction. All state is in the database, so leaving and coming back costs nothing. The order also closes what the review of WO-13 left open in the extraction it queues (AC-8, AC-9).

**Read first (official documentation):** HTML (developer.mozilla.org): server-sent events and their format, streaming fetch with `ReadableStream` · Starlette (starlette.dev): `StreamingResponse` · FastAPI (fastapi.tiangolo.com): streaming responses, dependencies · Anthropic (platform.claude.com): streaming · the Anthropic Python SDK (github.com and platform.claude.com): streaming messages

**Acceptance criteria** (contract tests in `backend/tests/test_wo14.py` (`test_ac_1` …)):

- AC-1 A project has at most one active session: `POST /api/v1/projects/{id}/sessions` resumes it or starts one, and `GET` returns status, framework version, coverage summary and a paginated transcript, so a reload or another device resumes exactly where the client left off.
- AC-2 A turn validates and stores the client's message, plans with the coverage engine, streams the reply as server-sent events as the provider yields it (`token`, `message.end`, `error`, with heartbeats; never one burst after the whole reply), stores the assistant message and queues the extraction job. The planner decides what to ask; the model only phrases it in the project's language. The streamed call takes the one door every model call takes — seat, budget and ledger row — with no transaction open while the provider streams.
- AC-3 A first message requires a recorded consent for the current privacy notice version; without it the endpoint answers 403 `consent_required`. Consent is recorded once per user, project and notice version.
- AC-4 Completion is gated by `can_complete`: `POST .../complete` answers 409 while essential slots are open or a contradiction is unresolved, unless the client ends the interview explicitly, in which case every open essential slot is recorded as `unresolved` and listed in the summary.
- AC-5 `POST .../corrections` lets a client reject a `derived` or `proposed` requirement with a reason (status `rejected`, one audit event) and makes the planner re-target that slot; a client can never edit a statement directly.
- AC-6 Limits are enforced: message length cap, at most N messages per session and a per-user rate limit on turns (429 with `Retry-After`). Only a project member may post, and only in their own session; organisation members read and never post as the client.
- AC-7 If the client disconnects mid-stream the turn still completes and is persisted within the turn timeout; a provider failure mid-turn leaves no partial assistant message and emits an SSE `error` event with a retryable flag.
- AC-8 Once a client can correct the record, extraction stays correct: a `rejected` requirement is not listed in the extraction prompt, an update or a contradiction that names one is dropped and counted under its own category, and no evidence row and no finding link is written for it; the project's existing requirements reach the prompt in one fixed order on both databases, so the same records render the same prompt on every run; a cited message id returned in upper case, in braces or padded with spaces still names its message, as a requirement id already does.
- AC-9 The turn loader (`load_turn` in `backend/app/interview/turns.py`) reads only the turn's own messages, of that organisation's project and that session, oldest first; a Postgres-only test runs a job for organisation A while organisation B holds a matching session and asserts nothing of B is read or written. The seam caps what can reach a prompt: `TurnInput` refuses more than a fixed number of messages and a message longer than a fixed maximum, both declared beside the model and the maximum never below the message cap of AC-6, so an oversized turn is a typed error the job parks dead, never a truncated prompt.
- AC-10 *(manual check)* Before any turn with real client data, one live call of each purpose a turn uses — the interview reply and the extraction — has been made from the running product and succeeded: the reply streamed and the extraction job completed. A refused request, a job parked dead or a malformed answer stops the interview from being used until it is understood.

**Scope:** `backend/app/interview/**`, `backend/app/api/v1/interview*.py`, `backend/app/api/v1/session*.py`, `backend/app/models/interview.py`, `backend/app/llm/**`, `backend/app/jobs/handlers/extract_turn.py`, `backend/app/jobs/queue.py`, `backend/app/discovery/extraction/**`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/app/main.py`, `backend/tests/**`, `backend/app/models/__init__.py`, `backend/app/models/tenants.py`, `backend/app/core/config.py`, `backend/app/core/ratelimit.py`, `README.md`, `backend/.env.example`

**Slices** (one session builds one):

- S1 — Sessions, the streamed turn and its limits (AC-1, AC-2, AC-6, AC-7, AC-9)
- S2 — Consent, completion, corrections and the extraction they make reachable (AC-3, AC-4, AC-5, AC-8)

**Execution record — 2026-12-17, S1.** Merged as PR #38 (`2a216d9`, 2026-12-17; 171 passed and 31 were skipped on SQLite, 202 passed and none was skipped on Postgres, the image built and booted). S1 went through three review rounds. Its review left three items for a follow-up under this order, to be built before S2 is briefed: the assistant message and its extraction job are committed in one transaction, so the job is never claimable before the message is and neither exists without the other — the scope gains `backend/app/jobs/queue.py` for it; every refusal of the door before the provider is called (a configuration error, an exhausted budget, a gate that offered no seat) is logged with the error's class and the ids alone, and a configuration error is its own code, never `provider_error`; and the provider client's `stream()` failure mapping is proven through the real client over the stubbed transport, which no test on `main` covers. Two further facts of S1 are recorded for the orders that follow: a turn that fails leaves the client's words in the transcript without an extraction job until the client posts again, and a second turn posted while the first reply still streams is accepted and planned without it. Whether either changes is the owner's decision; both belong to S2's brief.

**Execution record — 2026-12-23, S1's follow-up.** Merged as PR #41 (`65d65e7`; 197 passed and 31 were skipped on SQLite, 228 passed and none was skipped on Postgres, the image built and booted). It built the three items above. The reply and its extraction job are one transaction, for which `queue.offer` takes an optional session; every refusal before the provider is called is logged once, with its class and ids alone, and a configuration error is `model_not_configured`; the streamed failure mapping is tested through the real client, and was right. Because the two rows are now one write, a reply that cannot be stored also leaves the client's words without an extraction job: the first of the two facts above covers this case too. Carried forward: the log tests of this follow-up count every WARNING in the capture, so under `python -X dev`, which CI does not use, asyncio's notice of a step slower than 0.1 s fails one of them now and then; they should count the turn runner's own logger only.

**Out of scope:**

- The interview screen (WO-15) and voice (M2).
- No new extraction logic: the queued job is WO-13's, and this order changes it only as AC-8 and AC-9 say.
- No revive path for a job parked dead: the admin endpoint of WO-29 (AC-5) is the only one.
- No recording of audio and no telephony.

Owner steps (not buildable by a session):

1. *(a manual check above)* From the running product, with a key held only in the local environment file, send one message in a real session and let its extraction job run: the reply must stream and the job must complete. Do it once S2 is merged and again before the first turn with real client data.

### WO-15 — Client interview screen

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-10, WO-14 · **Risk:** — · **Size:** M

Where the client spends their time: a calm conversation with an honest progress picture. The stream parser and the state machine are pure code with tests; the screen is built on them.

**Read first (official documentation):** HTML (developer.mozilla.org): `ReadableStream`, `TextDecoder`, `aria-live`, `prefers-reduced-motion` · React (react.dev): effects, reducers · WCAG 2.2 (w3.org) · axe-core (github.com)

**Acceptance criteria** (command checks run from the repository root):

- AC-1 The interview page renders the transcript with distinct client and assistant messages, a composer, a send control and a stop control; while streaming, tokens appear as they arrive, the assistant region is a polite live region and reduced motion is honoured. *(check: `cd frontend && node --import tsx --test tests/wo15_interview.test.ts`)*
- AC-2 The progress panel shows the ten discovery areas with their state and an overall percentage derived from the coverage summary by a pure function tested for every state combination; it never shows more than 100 or an unknown area. *(check: `cd frontend && node --import tsx --test tests/wo15_progress.test.ts`)*
- AC-3 The server-sent-events client is a pure parser tested on split and coalesced chunks, multi-line data, comments and heartbeats; on a network error it reconnects with back-off, restores the transcript from the session endpoint and never duplicates a message. *(check: `cd frontend && node --import tsx --test tests/wo15_sse.test.ts`)*
- AC-4 Pause, leave and resume: leaving mid-interview loses nothing, pause shows a confirmation and a clear way back, and completion shows the summary and the unresolved list for confirmation before the interview ends. *(check: `cd frontend && node --import tsx --test tests/wo15_resume.test.ts`)*
- AC-5 Review and correct: each extracted requirement is listed with its evidence quote and a control that sends a correction with a reason; a rejected item leaves the summary. *(check: `cd frontend && node --import tsx --test tests/wo15_correct.test.ts`)*
- AC-6 Mobile and accessibility: the composer stays reachable on a 360 px viewport, the page passes axe-core with no serious or critical violation, every control is reachable by keyboard, and text is the default experience. *(check: `cd frontend && node --import tsx --test tests/wo15_a11y.test.ts`)*

**Scope:** `frontend/src/app/p/**`, `frontend/src/components/interview/**`, `frontend/src/lib/sse/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `frontend/src/lib/api/bridge-allowlist.ts`

**Out of scope:**

- No voice controls (M2).
- No rich text, attachments in the composer or message editing.
- No document review screen (WO-24).

### WO-16 — Document uploads and quarantine storage

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-08, WO-13 · **Risk:** `privacy`, `external_service`, `rls`, `migration`, `new_dependency` · **Size:** M

Clients upload briefs, spreadsheets and screenshots. Nothing an upload claims about itself is believed: the type comes from the content, the size is enforced while streaming, and every file lands in quarantine where nobody can open it until a scan promotes it.

**Read first (official documentation):** FastAPI (fastapi.tiangolo.com): `UploadFile` and forms · python-multipart (github.com) · Supabase (supabase.com): Storage buckets, signed URLs, the Storage API · Pillow (pillow.readthedocs.io): image verification, `MAX_IMAGE_PIXELS` · OWASP (owasp.org): file upload cheat sheet · HTML (developer.mozilla.org): `Content-Disposition`, `X-Content-Type-Options`

**Acceptance criteria** (contract tests in `backend/tests/test_wo16.py` (`test_ac_1` …); command checks run from the repository root):

- AC-1 Uploads stream from the request to Supabase Storage without being buffered in memory or on disk, and the size limit (default 4 MB, ADR-033) is enforced while streaming: an oversized body is refused early with 413 and leaves no object.
- AC-2 Type is decided by content, not by the file name. Allowed: PDF, DOCX, XLSX, TXT, CSV, JPG, PNG. The declared type must match the sniffed signature; a double extension, a path fragment or a control character in the file name is refused; the stored object name is generated and the original name is kept only as escaped metadata.
- AC-3 Images must decode and stay under the pixel cap (decompression-bomb guard); a corrupt or truncated image is refused.
- AC-4 Every upload lands under `quarantine/` for its organisation and project with document status `quarantined`; only a completed scan job promotes it to `clean/` with status `clean`. Quarantined, rejected and failed documents can be neither downloaded nor offered to the model.
- AC-5 Downloads are short-lived signed URLs created on the server (five minutes) and served as attachments with `nosniff`; a project member can download only their own project's clean documents, an organisation member any of their organisation's.
- AC-6 The storage client sits behind one interface with bounded timeouts and a stubbed transport in tests; an outage during upload or promotion leaves the document in a consistent status with a retryable job, never half-written.
- AC-7 The client can upload several files and sees a status per file (uploading, scanning, ready, rejected with a reason); an interrupted upload offers a retry that never creates a second clean document. *(check: `cd frontend && node --import tsx --test tests/wo16_uploads.test.ts`)*

**Scope:** `backend/app/documents/**`, `backend/app/api/v1/document*.py`, `backend/app/integrations/storage.py`, `backend/app/models/documents.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*`, `frontend/src/app/p/**`, `frontend/src/components/uploads/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `backend/app/main.py`, `backend/app/models/__init__.py`, `backend/app/core/config.py`, `backend/app/jobs/**`, `README.md`, `backend/.env.example`, `frontend/src/lib/api/bridge-allowlist.ts`

**Dependencies added:** `pypi:python-multipart`, `pypi:pillow`, `pypi:filetype`

**Slices** (one session builds one):

- S1 — Upload API, validation, quarantine storage and downloads (AC-1, AC-2, AC-3, AC-4, AC-5, AC-6)
- S2 — Client upload screen (AC-7)

**Execution record — 2026-12-23, S1.** Merged as PR #44 (`16f17a1`; 237 passed and 72 were skipped on SQLite, 309 passed and none was skipped on Postgres, the image built and booted). Its migration is `0011`, after WO-26's `0010`. No scanner exists before WO-17, so until then no document becomes `clean` and none can be downloaded. Not verified: every storage call ran against a stub. Before real use, one file must be uploaded, promoted and downloaded on a real Supabase project whose bucket is private; the last two steps wait for WO-17. S2, the upload screen, is open.

**Out of scope:**

- Malware scanning engines (WO-17) and text extraction (WO-18).
- No direct browser-to-storage uploads and no resumable uploads.
- No deletion by clients (retention is WO-28).

### WO-17 — Malware scanning

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-13, WO-16 · **Risk:** `external_service`, `privacy`, `new_dependency`, `deploy` · **Size:** M

The scanner is a port with two engines that run anywhere and one that needs a service of its own: structural rules and a small YARA set run everywhere, and ClamAV is added when a `clamd` is configured. In strict mode a missing engine blocks the file instead of passing it.

**Read first (official documentation):** YARA (yara.readthedocs.io) and its Python bindings · ClamAV (docs.clamav.net): the clamd `INSTREAM` protocol, signature databases · EICAR (eicar.org): the anti-malware test file · OWASP (owasp.org): file upload

**Acceptance criteria** (contract tests in `backend/tests/test_wo17.py` (`test_ac_1` …)):

- AC-1 A `Scanner` port returns one result type (`clean`, `infected`, `unknown`, `error`) recording the engines run and their signature versions. Two engines ship: structural rules (executable, script, macro-enabled, shortcut and container signatures; PDF JavaScript, launch and embedded-executable actions; DOCX and XLSX macro parts and OLE objects) and YARA rules compiled from versioned rule files.
- AC-2 Every rule has a positive and a negative fixture built in the test, never real malware: a macro-bearing DOCX, a PDF with a JavaScript action, an executable renamed to `.pdf` and the EICAR test string are each `infected`; a clean file of every allowed type is `clean`.
- AC-3 A ClamAV engine speaks to `clamd` over its INSTREAM protocol when `PORTAL_CLAMD_HOST` is set. Its integration test runs against a real `clamd` in CI (service container) and is skipped elsewhere; CI fails if that test is skipped on the job that provides `clamd`.
- AC-4 Scan policy is a setting: `standard` runs the engines that are available; `strict` requires a reachable ClamAV and fails closed. With no engine reachable the document stays `quarantined` and the job is retried; a scan error never promotes.
- AC-5 An `infected` verdict marks the document `rejected`, records the engine and rule name, blocks every download and extraction path and raises an audit event; the object is removed by the retention sweep after the quarantine period.
- AC-6 A password-protected archive or encrypted PDF is `unknown`: it stays in quarantine and the client is asked for an unprotected copy.

**Scope:** `backend/app/documents/scanning/**`, `backend/tests/**`, `backend/requirements*`, `.github/workflows/ci.yml`, `backend/app/core/config.py`, `backend/app/jobs/**`, `README.md`, `backend/.env.example`

**Dependencies added:** `pypi:yara-python`

**Out of scope:**

- No sandboxing or detonation of files.
- No upload to any third-party scanning service: client documents never leave the product's own providers.
- No custom rule authoring UI.

Owner steps (not buildable by a session):

1. Decide when a paid instance or a private ClamAV service is worth it and record it in `DECISIONS.md`; until then production runs `standard` mode.

### WO-18 — Document extraction and grounding

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-13, WO-17 · **Risk:** `privacy`, `external_service`, `rls`, `migration`, `new_dependency` · **Size:** M

A document is client-provided information and nothing more. Its text is read inside strict limits, stored with anchors, wrapped as untrusted data whenever a model sees it, and can only produce proposals that a person confirms.

**Read first (official documentation):** pypdf (pypdf.readthedocs.io) · pdfplumber (github.com) · python-docx (python-docx.readthedocs.io) · openpyxl (openpyxl.readthedocs.io) · defusedxml (github.com) · pypdfium2 (github.com) · Python (docs.python.org): `zipfile` limits · OWASP (owasp.org): XML entity expansion · Anthropic (platform.claude.com): image input

**Acceptance criteria** (contract tests in `backend/tests/test_wo18.py` (`test_ac_1` …)):

- AC-1 Text extraction supports PDF (text layer), DOCX (paragraphs and tables), XLSX (cell values, formulas unevaluated), TXT and CSV (encoding detected; malformed rows are reported, never raised). Each extractor has a page, row or character cap and records whether its output was truncated.
- AC-2 Untrusted parsing: DOCX and XLSX are opened as size-capped archives (member count and inflated size) and refused if any XML part carries a DOCTYPE or ENTITY declaration; a zip-bomb fixture and a DTD fixture are refused without being parsed, and no extractor opens a network connection.
- AC-3 Images and scanned pages: an image, or a PDF page with no text layer, is described by the vision model under a page cap per document, and the description is stored as extraction text tagged as machine-generated; a scanned PDF longer than the cap is partly described and flagged.
- AC-4 Extracted text is data: it is stored per document with anchors (page, sheet, paragraph), budgeted by size when included in a prompt, wrapped in explicit untrusted-data delimiters and introduced as content the model may quote but never follow; a snapshot test pins the wrapper.
- AC-5 The document-grounding handler produces candidate requirements from extracted text with verbatim quotes and character offsets validated against the stored text; they are stored as `proposed` with the document as source and never become `confirmed` until a person confirms them.
- AC-6 The interview can use documents: the planner receives open document-derived proposals and the open questions about them, and a slot counts as covered only after the client confirms or rejects a proposal.
- AC-7 A contradiction between a document and an interview answer opens one finding that quotes both sources.

**Scope:** `backend/app/documents/extraction/**`, `backend/app/discovery/document_grounding.py`, `backend/app/jobs/**`, `backend/app/llm/prompts/**`, `backend/app/models/document_extractions.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*`, `backend/app/models/__init__.py`

**Dependencies added:** `pypi:pypdf`, `pypi:pdfplumber`, `pypi:python-docx`, `pypi:openpyxl`, `pypi:defusedxml`, `pypi:pypdfium2`

**Slices** (one session builds one):

- S1 — Text extractors, caps and untrusted parsing (AC-1, AC-2)
- S2 — Images and scanned pages through the vision model (AC-3)
- S3 — Grounding handler, untrusted-data wrapper and interview integration (AC-4, AC-5, AC-6, AC-7)

**Out of scope:**

- No OCR engine of our own: pages without text go to the vision model.
- No table-structure or layout model beyond what the format libraries give.
- No summarisation of documents as a deliverable.

### WO-19 — Findings, follow-up questions and complexity assessment

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-13, WO-18 · **Risk:** `safety`, `external_service`, `privacy`, `rls`, `migration` · **Size:** M

Coverage finds what is missing; findings say what is wrong: contradictions, vague answers, unrealistic expectations, unclear acceptance criteria, privacy risks and blurry scope. Each open finding becomes a question the interview asks before moving on. The complexity level is a label with reasons, never a promise.

**Read first (official documentation):** Anthropic (platform.claude.com): structured outputs

**Acceptance criteria** (contract tests in `backend/tests/test_wo19.py` (`test_ac_1` …)):

- AC-1 Finding types are the seven of PRD §4.3 (`missing_essential`, `contradiction`, `ambiguity`, `unrealistic_expectation`, `unclear_acceptance`, `security_privacy_risk`, `unclear_boundary`), each with status `open`, `resolved`, `accepted_risk` or `dismissed`, a severity and a stable key; re-running detection never duplicates an open finding.
- AC-2 A gap analysis runs after every extraction: missing essential slots come from the coverage engine and are deterministic; the model may add the six judgement types only with a verbatim quote and existing requirement ids, and items without them are dropped.
- AC-3 Open findings produce targeted follow-up questions, one per finding, that the planner serves before asking anything new; a contradiction is always asked before an ambiguity.
- AC-4 Complexity assessment returns a level from 1 to 4 with an explanation and a risk list that cite existing requirement ids; the level is clamped to the enum, its deterministic inputs (integrations, payments, personal data, user roles, AI features) are stored beside it, and it is labelled preliminary wherever stored: never a time or cost estimate.
- AC-5 A finding's status changes only by an organisation member, with a note, and every change is audited; `accepted_risk` findings are listed as accepted risks in generated documents.

**Scope:** `backend/app/discovery/findings/**`, `backend/app/discovery/followups.py`, `backend/app/discovery/complexity.py`, `backend/app/jobs/**`, `backend/app/models/findings.py`, `backend/app/models/complexity.py`, `backend/app/llm/prompts/**`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/app/models/__init__.py`

**Out of scope:**

- No automatic resolution or dismissal of findings.
- No scoring of clients, leads or opportunities.
- No cost or duration estimation from the complexity level.

### WO-20 — Swedish language pack

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-01, WO-10, WO-15 · **Risk:** `privacy`, `external_service`, `auth`, `migration` · **Size:** M

WO-01 chose two languages on 2026-12-13, so this order is in M1. Interface copy is translated whole, and the interview learns Swedish as an interview language, including the Swedish sentences with English technical terms that clients actually write.

**Read first (official documentation):** Next.js (nextjs.org): internationalization · JavaScript (developer.mozilla.org): `Intl.DateTimeFormat`, `Intl.NumberFormat`

**Acceptance criteria** (contract tests in `backend/tests/test_wo20.py` (`test_ac_1` …); command checks run from the repository root):

- AC-1 A complete Swedish dictionary with the same typed shape as English; the i18n completeness test fails on any missing or empty Swedish key, dropped interpolation argument or hard-coded English on the client and admin screens. *(check: `cd frontend && node --import tsx --test tests/wo20_sv.test.ts`)*
- AC-2 Interview languages are a setting: Swedish enables a project set to Swedish to be interviewed in Swedish with English technical terms kept as the client said them, and a project language outside the setting is refused at creation.
- AC-3 Prompt templates carry the language guidance, the prompt manifest is updated through the pin script and the pin test passes.
- AC-4 Dates, numbers and currencies render with Swedish formats in the interface (pure formatter tests). *(check: `cd frontend && node --import tsx --test tests/wo20_formats.test.ts`)*

**Scope:** `frontend/src/app/**`, `frontend/src/components/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `backend/app/llm/prompts/**`, `backend/app/discovery/languages.py`, `backend/app/core/config.py`, `backend/tests/**`, `backend/app/models/tenants.py`, `backend/alembic/**`, `backend/app/api/v1/admin_projects.py`, `README.md`, `backend/.env.example`

**Out of scope:**

- No other language and no machine translation of interface copy.
- No translation of stored answers or generated documents.
- Voice in Swedish (M2 evaluates it in WO-35).

Owner steps (not buildable by a session):

1. Have a native Swedish speaker review the interface copy and one Swedish interview transcript, and record the outcome in the execution record.


---

## Phase 3 — Review, approval and handover

From requirements to an approved, exportable package: the generated PRD, the two-party review, the workspaces each side uses, and the handover itself.

### WO-21 — PRD generation

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-19 · **Risk:** `safety`, `external_service`, `privacy`, `rls`, `migration`, `new_dependency` · **Size:** M

The requirements record is the source of truth and the document is a view of it: sixteen sections rendered deterministically from requirement records, findings and the complexity assessment. The model writes two narrative paragraphs and nothing else, and every paragraph has to cite the requirements it rests on.

**Read first (official documentation):** Jinja2 (jinja.palletsprojects.com): templates, whitespace control, autoescaping · Markdown (commonmark.org and the GFM specification) · Anthropic (platform.claude.com): structured outputs, citations

**Acceptance criteria** (contract tests in `backend/tests/test_wo21.py` (`test_ac_1` …)):

- AC-1 The PRD is a typed document with the sixteen sections of PRD §5, built by a pure function from the project's requirements, findings and complexity assessment. Every requirement appears once under its id (`REQ-n`) with its status label; rejected requirements never appear; `confirmed`, `derived`, `proposed`, `assumed` and `unresolved` are distinguishable in the rendered output.
- AC-2 Markdown rendering is deterministic: the same snapshot renders byte-identically on every run, and the content hash is the SHA-256 of the canonical JSON of the snapshot.
- AC-3 Only `Project overview` and `Problem statement` are model-written, and only from the requirement statements given to the model: every paragraph ends with the ids it relies on; a paragraph without a citation is regenerated once and then replaced by a plain list; a numeric claim (amount, percentage, date) that appears in no cited requirement is removed and reported.
- AC-4 `Assumptions and risks`, `Outstanding questions` and `Scope and exclusions` are rendered purely from statuses and findings, never by the model.
- AC-5 Each generation stores an immutable `document_versions` row (version number per project, snapshot, markdown, content hash, framework version and prompt versions); regenerating after a change creates a new version and leaves earlier rows byte-identical.
- AC-6 The complexity section states the level, the explanation and the risks and carries the fixed sentence that it is preliminary and not a commitment of time or cost.

**Scope:** `backend/app/prd/**`, `backend/app/models/document_versions.py`, `backend/app/jobs/**`, `backend/app/api/v1/prd*.py`, `backend/app/llm/prompts/**`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*`, `backend/app/main.py`, `backend/app/models/__init__.py`

**Dependencies added:** `pypi:jinja2`

**Out of scope:**

- The architecture document (M3).
- No free-text editing of the document (WO-22 edits the record).
- No PDF or DOCX file: Markdown and JSON are the canonical outputs.

### WO-22 — Review and approval workflow

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-11, WO-21 · **Risk:** `safety`, `rls`, `migration` · **Size:** M

Two people say yes to the same bytes: the organisation reviews and edits the record, then the client reviews it and approves. An approval binds to a document version and its content hash, so any later edit has to be approved again. A client never edits text; they confirm, reject or ask.

**Read first (official documentation):** SQLAlchemy (docs.sqlalchemy.org): unit of work, row locking · PostgreSQL (postgresql.org): column-level grants, policies on `UPDATE` · RFC 9110 (rfc-editor.org): 409 and 403

**Acceptance criteria** (contract tests in `backend/tests/test_wo22.py` (`test_ac_1` …)):

- AC-1 Internal review endpoints let an organisation member edit a requirement's statement, priority and area, add a manual requirement (`source=manual`) and move a requirement between statuses only along the transition table, each with an audit event naming the editor; every edit marks the current draft stale and requires regeneration before review.
- AC-2 A finding can be resolved, accepted as a risk or dismissed with a note by an organisation member only; a client can neither read internal notes nor change a finding.
- AC-3 Requesting information moves the project back to `in_progress`, records the open findings and follow-up questions the interview must ask, and shows the client that more is needed on their project page.
- AC-4 Internal approval binds to one document version and its content hash; client review opens only after internal approval of that version.
- AC-5 In client review the client sees the version read-only, can confirm or reject assumptions (`assumed` to `confirmed` or `rejected` by the client, audited), and can request amendments with a comment; an amendment request closes the review round and returns the project to the organisation.
- AC-6 Client approval records the version id, content hash, approver id and email snapshot, the timestamp and the list of open items accepted as exceptions; the project becomes `approved` only when both approvals exist for the current content hash.
- AC-7 Any change to the requirement set after approval creates a new draft version; the earlier approvals stay recorded but no longer count, and export is refused until the new version is approved.
- AC-8 Postgres-only: a project member cannot update requirement text through a request session even with a direct write; only the confirmation columns and their own amendment requests are writable.

**Scope:** `backend/app/review/**`, `backend/app/approvals/**`, `backend/app/api/v1/review*.py`, `backend/app/api/v1/approval*.py`, `backend/app/models/change_requests.py`, `backend/app/models/approvals.py`, `backend/app/models/document_versions.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/app/main.py`, `backend/app/models/__init__.py`

**Slices** (one session builds one):

- S1 — Internal review, editing and request for information (AC-1, AC-2, AC-3)
- S2 — Client review, assumptions and amendments (AC-5, AC-8)
- S3 — Approvals bound to a version and its hash (AC-4, AC-6, AC-7)

**Out of scope:**

- The review screens (WO-23, WO-24).
- No electronic signature, contract or legal document.
- No email notifications: the dashboard shows state.

### WO-23 — Admin review workspace

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-09, WO-22 · **Risk:** `new_dependency` · **Size:** M

Where the organisation works a project: requirements with their evidence, findings, documents, the conversation, the generated PRD and the approvals, each with only the actions the workflow allows at that moment.

**Read first (official documentation):** react-markdown (github.com): sanitisation and why raw HTML is not rendered · remark-gfm (github.com) · shadcn/ui (ui.shadcn.com): Tabs, Table · React (react.dev): controlled components · axe-core (github.com)

**Acceptance criteria** (command checks run from the repository root):

- AC-1 The project workspace has tabs for Requirements, Findings, Documents, Conversation, PRD and Approvals, each with loading, empty and error states. *(check: `cd frontend && node --import tsx --test tests/wo23_workspace.test.ts`)*
- AC-2 The requirements editor edits statement, area, priority and status, offering only the legal next statuses; each requirement shows its status label, source and evidence quote with a link to the message or document; a failed save restores the previous value and explains why. *(check: `cd frontend && node --import tsx --test tests/wo23_requirements.test.ts`)*
- AC-3 Findings can be filtered by type and status and resolved, accepted or dismissed with a note; dismissing requires a note. *(check: `cd frontend && node --import tsx --test tests/wo23_findings.test.ts`)*
- AC-4 The PRD tab renders Markdown as sanitised React (a test renders `<script>` and an `onerror` attribute and asserts neither becomes markup), offers generate and regenerate, lists versions with hash and time, and shows the changed requirements between two versions. *(check: `cd frontend && node --import tsx --test tests/wo23_prd.test.ts`)*
- AC-5 The approvals tab offers internal approve or reject with a note and request for information with a message, and shows a status timeline (draft, internal review, client review, approved); the buttons follow the transitions the backend allows and are disabled otherwise. *(check: `cd frontend && node --import tsx --test tests/wo23_approvals.test.ts`)*
- AC-6 The documents tab lists every document with scan verdict, extraction state and a download action enabled only for clean documents; the conversation tab shows the transcript with speakers and timestamps and marks voice turns. *(check: `cd frontend && node --import tsx --test tests/wo23_documents.test.ts`)*

**Scope:** `frontend/src/app/admin/**`, `frontend/src/components/admin/**`, `frontend/src/lib/markdown/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/src/lib/api/bridge-allowlist.ts`

**Dependencies added:** `npm:react-markdown`, `npm:remark-gfm`

**Out of scope:**

- No export controls (WO-25 adds them to this workspace).
- No in-place editing of the generated document.
- No architecture tab (M3).

### WO-24 — Client review screen

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-10, WO-15, WO-22 · **Risk:** — · **Size:** M

The client's last look before development is authorised. The document is read-only; what the client can do is understand it, settle the assumptions, ask for changes and approve knowing exactly which open items travel with the approval.

**Read first (official documentation):** react-markdown (github.com) · React (react.dev): controlled components · WAI-ARIA Authoring Practices (w3.org): dialog, headings · axe-core (github.com)

**Acceptance criteria** (command checks run from the repository root):

- AC-1 The review page renders the PRD read-only with a visible status label on every requirement and a plain-language legend for confirmed, assumed and unresolved. *(check: `cd frontend && node --import tsx --test tests/wo24_review.test.ts`)*
- AC-2 Each assumption has confirm and reject controls with feedback; the outcome is recorded on the server and reflected on the page. *(check: `cd frontend && node --import tsx --test tests/wo24_assumptions.test.ts`)*
- AC-3 Request amendment lets the client pick a requirement and describe the change; the page then says the request is with the organisation and locks further edits for that version. *(check: `cd frontend && node --import tsx --test tests/wo24_amend.test.ts`)*
- AC-4 Approval is an explicit two-step action: a dialog lists the open items that will be recorded as exceptions, the client confirms, and the success state shows the version, the time and what happens next. *(check: `cd frontend && node --import tsx --test tests/wo24_approve.test.ts`)*
- AC-5 After approval the client can still request a change, which opens a new request without altering the approved version. *(check: `cd frontend && node --import tsx --test tests/wo24_after.test.ts`)*
- AC-6 The page passes axe-core, works at 360 px and on desktop, and the long document is navigable by its headings. *(check: `cd frontend && node --import tsx --test tests/wo24_a11y.test.ts`)*

**Scope:** `frontend/src/app/p/**`, `frontend/src/components/review/**`, `frontend/src/lib/markdown/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `frontend/src/lib/api/bridge-allowlist.ts`

**Out of scope:**

- No editing of requirement text by the client.
- No download of the PRD as PDF (print styling only).
- No countersignature by several client users: any project member may approve.

### WO-25 — Handover export package

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-22, WO-23 · **Risk:** `privacy`, `rls`, `migration`, `new_dependency` · **Size:** M

The deliverable: everything an approved project needs to start development, in one validated package. In this milestone the package is exported, not submitted: its shape is the one the Software Factory consumes, so submission in M3 is an adapter and not a redesign.

**Read first (official documentation):** JSON Schema 2020-12 (json-schema.org) · jsonschema for Python (python-jsonschema.readthedocs.io) · Python (docs.python.org): `zipfile`, `hashlib` · the Software Factory's `TASK-CONTRACT.md` for the task-record fields

**Acceptance criteria** (contract tests in `backend/tests/test_wo25.py` (`test_ac_1` …); command checks run from the repository root):

- AC-1 `docs/schemas/handover-package.schema.json` (draft 2020-12, `schema_version` 1) defines the package: project and organisation identifiers, the approved PRD in markdown and structured form, requirements with status, priority and evidence references, acceptance criteria, constraints, risk register, accepted exceptions, supporting-material references (id, name, sha256) and approval records (who, when, content hash).
- AC-2 `build_handover(project, version)` is pure and validates against the schema on every build; a malformed package fails the build rather than exporting.
- AC-3 Export is refused unless the current version carries both approvals for its content hash. Each export stores a `factory_handovers` row with an idempotency key derived from organisation, project and content hash: exporting the same approved version twice gives the same key and two audit events.
- AC-4 Requirement records map one-to-one onto the Software Factory task-record fields (`id`, `title`, `source`, `kind`, `priority`, `acceptance`, `risk`, `depends_on`); `candidate_work_orders` is an empty list with `status: not_generated` in this milestone.
- AC-5 The ZIP export contains `manifest.json`, `prd.md`, `requirements.json`, evidence excerpts byte-equal to the stored quotes and a documents index; original files are included only on request, and by default the package carries no client contact details beyond an opaque identifier.
- AC-6 `GET /api/v1/admin/projects/{id}/handover` (JSON) and `.../handover.zip` are restricted to organisation members and audited.
- AC-7 The project workspace has a Handover tab that offers the JSON and ZIP downloads, disables both with the reason while no approved version exists, and downloads through the API bridge. *(check: `cd frontend && node --import tsx --test tests/wo25_export.test.ts`)*

**Scope:** `docs/schemas/handover-package.schema.json`, `backend/app/handover/**`, `backend/app/models/handovers.py`, `backend/app/api/v1/handover*.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*`, `frontend/src/app/admin/**`, `frontend/src/components/admin/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `backend/app/main.py`, `backend/app/models/__init__.py`, `frontend/src/lib/api/bridge-allowlist.ts`

**Dependencies added:** `pypi:jsonschema`

**Out of scope:**

- No submission to any factory and no status synchronisation (M3).
- No generation of work orders from requirements (M3).
- No signed or encrypted package.

Owner steps (not buildable by a session):

1. Export one real approved project by hand from start to finish and check that every field a developer would need is present; record gaps in the execution record.


---

## Phase 4 — Trust and release

The work that makes the features safe to show a client: the audit log, hardening, retention and consent, observability, deployment, end-to-end proof, measurable success metrics, and the gate that releases M1.

### WO-26 — Audit log

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-06 · **Risk:** `auth`, `privacy`, `safety`, `rls`, `migration` · **Size:** M

Who did what to which project, kept where nobody can change it. Events have been written since WO-06; this order makes the table append-only at the database, pins the list of actions that must leave an event, and gives the organisation a way to read it. The order has two slices. S1 can be built as soon as WO-06 is merged, and an order that depends on WO-26 needs S1 only. S2 proves the whole list through the API, so it waits for the orders that bring the listed actions: WO-14, WO-16, WO-17, WO-19, WO-21, WO-22, WO-25 and WO-28.

**Read first (official documentation):** PostgreSQL (postgresql.org): triggers, privileges · OWASP (owasp.org): logging cheat sheet

**Acceptance criteria** (contract tests in `backend/tests/test_wo26.py` (`test_ac_1` …)):

- AC-1 `audit_events` is append-only at the database: a trigger refuses `UPDATE` and `DELETE` for every role including the table owner, and the request role holds only `INSERT` and `SELECT` (a Postgres-only test per role and statement).
- AC-2 One `record()` seam writes events with actor id and type, organisation, project, action, object type and id, request id and a detail map; a source-level test fails on any insert into the table outside the seam.
- AC-3 Event coverage is a pinned list: authentication failure, invitation created, revoked and accepted, membership changed, project status changed, requirement status changed, finding changed, document uploaded, promoted, rejected and downloaded, document generated, approval given, rejected and amendment requested, export, retention run and privacy request. A parametrised test drives each action through the API and asserts exactly one event with the expected fields.
- AC-4 Audit details hold identifiers and verdicts, never message text, requirement statements, document contents, tokens or email addresses (a test runs the actions with canary content and asserts none of it appears).
- AC-5 `GET /api/v1/admin/audit` filters by project, actor, action and date range, pages the result and exports JSON and CSV; a project member gets 403.

**Scope:** `backend/app/audit/**`, `backend/app/auth/**`, `backend/app/organisations/**`, `backend/app/clients/**`, `backend/app/projects/**`, `backend/app/invitations/**`, `backend/app/interview/**`, `backend/app/documents/**`, `backend/app/discovery/**`, `backend/app/prd/**`, `backend/app/review/**`, `backend/app/approvals/**`, `backend/app/handover/**`, `backend/app/retention/**`, `backend/app/jobs/**`, `backend/app/api/v1/admin_audit*.py`, `backend/app/api/v1/invitations.py`, `backend/app/api/v1/admin_invitations.py`, `backend/app/api/v1/admin_projects.py`, `backend/app/api/v1/admin_clients.py`, `backend/app/cli.py`, `backend/app/models/tenants.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/app/main.py`, `backend/app/core/config.py`, `README.md`, `backend/.env.example`

**Slices** (one session builds one):

- S1 — An append-only table, the one record seam over every writer of today, detail hygiene and the organisation's read and export (AC-1, AC-2, AC-4, AC-5)
- S2 — Every action of the pinned list leaves its event, proved through the API (AC-3)

**Execution record — 2026-12-23, S1.** Merged as PR #43 (`5d503b4`; 207 passed and 69 were skipped on SQLite, 276 passed and none was skipped on Postgres, the image built and booted). `record()` in `backend/app/audit/recorder.py` replaced `record_event()` in every writer; migration `0010` adds the append-only guard and the columns `actor_type` and `request_id`, which stay `NULL` on older rows. A test that must delete audit rows uses `backend/tests/audit_scratch.py`. For the orders that follow: S2 needs a decision on where an authentication failure is kept, because it has no organisation and every audit row needs one; WO-28 cannot delete audit rows past the guard and has to call `remove_audit_guard()` and re-apply the policies in one transaction; and the table's owner can still drop the trigger with a schema change. Not verified: the exported CSV was not opened in Excel.

**Out of scope:**

- No hash chain, signature or external log shipping.
- No audit screen in the dashboard in this milestone beyond the export (it arrives with WO-23's workspace if asked for).
- No retention period of its own: audit events follow the policy of WO-28.

### WO-27 — Security hardening

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-16, WO-26 · **Risk:** `auth`, `privacy`, `deploy` · **Size:** M

The controls the PRD asks for that no single feature owns: headers, request forgery, rate limits everywhere they matter, clean logs and error reports, production guards, supply chain checks, and a written threat model that names what is not covered.

**Read first (official documentation):** HTML (developer.mozilla.org): content security policy, `Referrer-Policy`, `Permissions-Policy`, strict transport security · OWASP (owasp.org): application security verification standard, secure headers, cross-site request forgery · pip-audit and npm audit (github.com and docs.npmjs.com)

**Acceptance criteria** (contract tests in `backend/tests/test_wo27.py` (`test_ac_1` …); command checks run from the repository root):

- AC-1 Every API response carries the baseline headers (a content security policy for the documented consumers, strict transport security, `X-Content-Type-Options: nosniff`, referrer policy and permissions policy), including error responses and unhandled exceptions; a sweep test requests every registered route with every method.
- AC-2 Cross-site request forgery: every state-changing browser route under `/api/*` requires the `Origin` header to equal the deployment origin and a double-submit cookie token equal to the request header; a missing or mismatched value is 403 and changes nothing. *(check: `cd frontend && node --import tsx --test tests/wo27_csrf.test.ts`)*
- AC-3 Rate limits live in the database and apply per source address to sign-in, invitation preview and acceptance, and per user to interview turns, uploads and generation; a limit answers 429 with `Retry-After`, is configurable per environment and behaves identically on SQLite and Postgres.
- AC-4 Secrets and personal data never reach logs or error reports: a redaction filter covers email addresses, tokens, bearer headers and the invitation token; the Sentry integration ships with a scrubbing configuration; a canary test finds neither in captured logs or Sentry events.
- AC-5 Production guards at boot: `PORTAL_ENV=production` refuses to start with `PORTAL_DEBUG`, with the fake model provider, with a permissive cross-origin or forgery setting, or with a required secret missing; the container image runs as a non-root user.
- AC-6 CI runs `pip-audit` against the production lock and `npm audit` against the frontend lock and fails on a high or critical finding that is not listed with an expiry in the allowlist file; the lock-split check runs on every change.
- AC-7 `docs/SECURITY.md` records the threat model (assets, trust boundaries, the top risks and the control for each), an OWASP ASVS level 1 mapping with the test that proves each control, and the list of what is not covered.

**Scope:** `backend/app/core/security.py`, `backend/app/core/ratelimit.py`, `backend/app/core/logging.py`, `backend/app/core/config.py`, `backend/app/main.py`, `backend/app/api/**`, `backend/app/auth/**`, `backend/Dockerfile`, `backend/tests/**`, `frontend/src/proxy.ts`, `frontend/src/app/api/**`, `frontend/next.config.ts`, `frontend/vercel.json`, `frontend/tests/**`, `.github/workflows/ci.yml`, `docs/SECURITY.md`, `README.md`, `backend/.env.example`, `frontend/.env.example`, `frontend/README.md`

**Slices** (one session builds one):

- S1 — Headers, request forgery and rate limits (AC-1, AC-2, AC-3)
- S2 — Log and report hygiene, production guards and supply chain (AC-4, AC-5, AC-6)
- S3 — Threat model and ASVS mapping (AC-7)

**Out of scope:**

- No web application firewall, bot management or DDoS service beyond the platforms' defaults.
- No bug bounty or external penetration test (WO-34 schedules one).
- No secrets manager integration: platform secret stores are used.

### WO-28 — Retention, deletion and consent

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-14, WO-16, WO-26 · **Risk:** `privacy`, `rls`, `migration` · **Size:** M

Client conversations and documents are kept because the work needs them, for as long as the organisation says, and no longer. Transcripts, extracted text, originals, recordings and audit events each have their own period; audio recording does not exist in this milestone and nothing turns it on by accident.

**Read first (official documentation):** GDPR (eur-lex.europa.eu): storage limitation, right to erasure, data portability · Supabase (supabase.com): the Storage API · SQLAlchemy (docs.sqlalchemy.org): bulk deletes

**Acceptance criteria** (contract tests in `backend/tests/test_wo28.py` (`test_ac_1` …)):

- AC-1 Retention is a per-organisation policy with separate periods for transcripts, extracted text, document originals, recordings and audit events (defaults documented); a daily sweep job deletes or anonymises only what is past its period, oldest first, in bounded batches.
- AC-2 The sweep runs in dry-run mode by default and reports what it would delete; an applied run writes one audit event per batch with counts by kind and no content.
- AC-3 Recordings are off by default: no code path enables audio recording without an explicit setting, the setting change is audited, and transcripts and recordings have independent periods.
- AC-4 An organisation owner can delete a project's conversation and documents with a two-step confirmation: storage objects are deleted, rows are removed, approval records and content hashes remain, and the action is audited.
- AC-5 A project member can export their own data (messages, consents, corrections) as JSON and request erasure; a request creates a privacy request visible to the organisation and deletes nothing by itself.
- AC-6 Consent is versioned: the privacy notice carries a version, consent is recorded per user, project and version, and a new version requires renewed consent before the next message.

**Scope:** `backend/app/retention/**`, `backend/app/jobs/**`, `backend/app/api/v1/privacy*.py`, `backend/app/api/v1/me*.py`, `backend/app/models/consents.py`, `backend/app/models/privacy_requests.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `legal/**`, `frontend/src/app/p/**`, `frontend/src/components/privacy/**`, `frontend/src/i18n/**`, `backend/tests/**`, `frontend/tests/**`, `backend/app/main.py`, `backend/app/models/__init__.py`, `backend/app/core/config.py`, `README.md`, `backend/.env.example`, `frontend/src/lib/api/bridge-allowlist.ts`

**Out of scope:**

- No self-service deletion of a whole organisation.
- No legal advice in the notice: the owner reviews it.
- No voice recording settings beyond the off default (M2 adds them).

### WO-29 — Observability and operations

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-13 · **Risk:** `privacy`, `external_service`, `new_dependency` · **Size:** M

Enough to run it alone: structured logs with request ids, Sentry for errors and traces on both tiers, health and readiness that tell the truth, a standalone worker command, a cost view for the owner, and a runbook for the days that go wrong.

**Read first (official documentation):** Sentry (docs.sentry.io): the Python, FastAPI and Next.js SDKs, scrubbing personal data, tracing · Python (docs.python.org): `logging` · FastAPI (fastapi.tiangolo.com): lifespan

**Acceptance criteria** (contract tests in `backend/tests/test_wo29.py` (`test_ac_1` …); command checks run from the repository root):

- AC-1 Logs are structured JSON with request id, route, status, duration and organisation and project identifiers; one redaction filter applies to every handler and both come from settings.
- AC-2 Sentry initialises for errors, tracing and logs only when `SENTRY_DSN` is set, with the scrubbing configuration; without the DSN nothing is sent and the application behaves identically (tests for both).
- AC-3 `/health` is a liveness check with no dependencies, `/ready` checks the database and reports each dependency, and `/version` reports the git commit; none exposes a configuration value.
- AC-4 `python -m app.worker` drains the queue as a standalone process and can run beside the API without double processing (a two-process test proves the lease); the ledger exposes model calls and cost estimates per project, purpose and day, and the queue its oldest waiting job and dead letters.
- AC-5 Dead-lettered jobs can be inspected and re-queued through an admin endpoint with an audit event.
- AC-6 `docs/RUNBOOK.md` covers queue backlog, provider outage or quota, budget exhausted, failed deployment, database restore from backup and revoking a client's access, and every command it names exists.
- AC-7 The admin usage page shows model calls and cost estimates per project, purpose and day, and the queue's oldest waiting job and dead letters. *(check: `cd frontend && node --import tsx --test tests/wo29_usage.test.ts`)*

**Scope:** `backend/app/observability/**`, `backend/app/core/logging.py`, `backend/app/main.py`, `backend/app/jobs/**`, `backend/app/api/v1/health*.py`, `backend/app/api/v1/version*.py`, `backend/app/api/v1/admin_usage*.py`, `backend/app/api/v1/admin_job*.py`, `backend/app/models/ai_calls.py`, `backend/requirements*`, `backend/tests/**`, `frontend/instrumentation*.ts`, `frontend/sentry.*.config.ts`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/src/app/admin/**`, `frontend/src/components/admin/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `docs/RUNBOOK.md`, `backend/app/core/config.py`, `backend/app/worker.py`, `README.md`, `backend/.env.example`, `frontend/.env.example`, `frontend/README.md`, `frontend/src/lib/api/bridge-allowlist.ts`

**Dependencies added:** `pypi:sentry-sdk`, `npm:@sentry/nextjs`

**Out of scope:**

- No metrics backend, dashboards beyond the usage page, or alerting rules (Sentry alerts are the owner's configuration).
- No OpenTelemetry exporter.

### WO-30 — Deployment

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-27, WO-29 · **Risk:** `deploy` · **Size:** M

Render runs the API in Frankfurt, Vercel serves the application with its functions in Frankfurt, Supabase holds the data in the region chosen at project creation. Migrations run at boot, but only from the default branch, so a preview build can never move a production schema ahead of `main`.

Behind Render's proxy the application, not the server, decides which forwarded address to believe (WO-07's `resolve_client_address`). `FORWARDED_ALLOW_IPS` stays unset, the image starts uvicorn with `--no-proxy-headers`, and production sets `PORTAL_BRIDGE_SECRET` together with `PORTAL_CLIENT_ADDRESS_HEADER=X-Portal-Client-Address`, the pair the frontend bridge (WO-08) sends.

**Read first (official documentation):** Render (render.com): Docker services, the blueprint specification, environment variables, regions · Vercel (vercel.com): project settings, environment variables, regions · Docker (docs.docker.com) · Alembic (alembic.sqlalchemy.org): upgrading in production · PostgreSQL (postgresql.org): `pg_dump` · Supabase (supabase.com): Storage provisioning, Data API settings, custom SMTP

**Acceptance criteria** (contract tests in `backend/tests/test_wo30.py` (`test_ac_1` …)):

- AC-1 Migrations run at boot only from the default branch: on Render (`RENDER_GIT_BRANCH` present) a build that is not `main` with pending migrations refuses to boot; a missing branch variable fails closed; a `PORTAL_DEBUG` environment migrates freely (one test per case).
- AC-2 `render.yaml` declares the API as a Docker service in Frankfurt with its health check path, and `frontend/vercel.json` pins the functions to Frankfurt with the security headers; a CI blueprint test fails if the region, the health check or a header changes.
- AC-3 `ops/verify_deployment.sh` checks a base URL for health, readiness, the baseline security headers on the API and the application, the invitation page's referrer policy and that an admin page redirects to sign-in; it exits non-zero naming the first failed check.
- AC-4 `ops/provision_storage.py` creates the private documents bucket and fails if it exists with public access; `ops/backup.sh` writes a Postgres dump and prints its path; `docs/DEPLOYMENT.md` lists every environment variable by name with its purpose and where its value lives.
- AC-5 The image installs only from the production lock, runs as a non-root user and starts one process (migrations, then the API with its drainer thread); CI builds it and runs the deployment script against the container.

**Scope:** `backend/Dockerfile`, `backend/app/core/boot.py`, `backend/app/core/config.py`, `render.yaml`, `frontend/vercel.json`, `ops/**`, `.github/workflows/ci.yml`, `docs/DEPLOYMENT.md`, `backend/scripts/**`, `backend/tests/**`, `backend/app/main.py`, `README.md`

**Out of scope:**

- No preview backend per pull request and no infrastructure-as-code tool.
- No multi-region deployment and no CDN configuration.
- No automatic rollback.

Owner steps (not buildable by a session):

1. Create the Supabase project in Frankfurt (`eu-central-1`, the region decided in ADR-016; it cannot be changed later), disable the Data API for the public schema, and configure custom SMTP.
2. Create the Render service in Frankfurt and the Vercel project from the repository, set the environment variables from `docs/DEPLOYMENT.md`, and run `ops/verify_deployment.sh` against production.
3. If the factory is in use for this repository: switch `deploy` and `live_checks` in `.factory/project.yaml` to the live shape and approve the profile again.

### WO-31 — End-to-end tests

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-24, WO-25, WO-30 · **Risk:** `new_dependency`, `deploy` · **Size:** M

Whole journeys in a real browser against a real deployment with a scripted model: from invitation to exported handover, the isolation attempts a curious client would make, and the interruptions a real one meets. These prove the pieces together; the unit and integration legs prove each piece.

**Read first (official documentation):** Playwright (playwright.dev): the test runner, fixtures, projects and devices, authentication · axe-core for Playwright (github.com) · GitHub Actions (docs.github.com): triggers and secrets · WCAG 2.2 (w3.org)

**Acceptance criteria** (command checks run from the repository root; manual checks are owner steps below):

- AC-1 A Playwright suite runs against a dedicated test deployment with the fake model provider. J1: an internal user signs in, creates a client, a project and an invitation. J2: the client opens the invitation, signs in with a generated one-time link, consents, interviews, uploads and completes. J3: the internal user reviews, generates the PRD and approves. J4: the client reviews and approves. J5: the internal user exports the handover. Each journey is one spec asserting on outcomes visible in the interface and in the API. *(check: `cd frontend && npx playwright test e2e/wo31_journeys.spec.ts --list`)*
- AC-2 J6, isolation: a second client cannot open the first client's project, document or review pages by changing ids, and an anonymous visitor cannot open any project page. *(check: `cd frontend && npx playwright test e2e/wo31_isolation.spec.ts --list`)*
- AC-3 Recovery journeys: a reload mid-interview restores transcript and progress; an upload aborted mid-request leaves no clean document and a retry succeeds; a simulated API outage shows a recoverable error and recovers without losing typed text. *(check: `cd frontend && npx playwright test e2e/wo31_recovery.spec.ts --list`)*
- AC-4 The client journeys run on a desktop Chromium viewport and an emulated mobile viewport; key pages pass axe-core with no serious or critical violation; the invitation and interview journeys complete by keyboard alone. *(check: `cd frontend && npx playwright test e2e/wo31_mobile_a11y.spec.ts --list`)*
- AC-5 *(manual check)* CI has an `e2e` job that runs on merge to `main` and on demand with the test deployment's secrets and fails if any journey is skipped; a run against the test deployment is green with no journey skipped; `docs/TESTING.md` explains the three legs (unit on SQLite, integration on Postgres, end-to-end) and what each proves.

**Scope:** `frontend/e2e/**`, `frontend/playwright.config.ts`, `frontend/package.json`, `frontend/package-lock.json`, `.github/workflows/ci.yml`, `frontend/tests/**`, `docs/TESTING.md`

**Dependencies added:** `npm:@playwright/test`

**Slices** (one session builds one):

- S1 — Harness and the five-journey happy path (AC-1)
- S2 — Isolation and recovery journeys (AC-2, AC-3)
- S3 — Mobile and accessibility journeys (AC-4)

**Out of scope:**

- No load, stress or soak testing.
- No visual regression testing.
- No tests against the production deployment.

Owner steps (not buildable by a session):

1. *(a manual check above)* CI has an `e2e` job that runs on merge to `main` and on demand with the test deployment's secrets and fails if any journey is skipped; a run against the test deployment is green with no journey skipped; `docs/TESTING.md` explains the three legs (unit on SQLite, integration on Postgres, end-to-end) and what each proves.

### WO-32 — Model evaluation harness and success metrics

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-01, WO-21 · **Risk:** — · **Size:** M

The PRD sets targets; this order makes them measurable. Scripted clients with known facts, planted contradictions and vague answers are interviewed by the real pipeline, and each metric in `docs/METRICS.md` is a function whose value is known on a labelled example. A prompt or model change is judged against the baseline, not by feel.

**Read first (official documentation):** pytest (docs.pytest.org): marks and fixtures

**Acceptance criteria** (contract tests in `backend/tests/test_wo32.py` (`test_ac_1` …); manual checks are owner steps below):

- AC-1 `docs/METRICS.md` gives every success metric of PRD §14 an operational definition (inputs, formula, target, where it is measured): discovery completion, requirements coverage, duplicate questioning, invented-requirement rate, contradiction recall, traceability, session recovery, data isolation, handover validity, plus interview length, cost per interview, and voice latency reserved for M2.
- AC-2 The harness replays scripted interviews (personas with known facts, seeded contradictions and deliberately vague answers, in English and in Swedish with English technical terms) through the real interview pipeline with a provider chosen by flag: with the fake provider it is deterministic and runs in CI; with the live provider it runs only behind `PORTAL_RUN_LLM_EVAL=1` under a hard cost cap.
- AC-3 Each metric is a pure function with a hand-labelled fixture on which the expected value is known; one test per metric asserts the computed value.
- AC-4 A run writes a JSON result and a Markdown report (per persona and overall) that contain no real client data; reports are comparable across runs so a prompt or model change can be judged against a recorded baseline.
- AC-5 *(manual check)* Run the live evaluation once before the M1 pilot and record the baseline in the execution record and in `docs/METRICS.md`.

**Scope:** `backend/tools/eval/**`, `backend/tests/**`, `docs/METRICS.md`, `docs/evals/README.md`

**Out of scope:**

- No continuous evaluation in production and no feedback loop from real clients.
- No model fine-tuning.
- No synthetic-client generation inside the product.

Owner steps (not buildable by a session):

1. *(a manual check above)* Run the live evaluation once before the M1 pilot and record the baseline in the execution record and in `docs/METRICS.md`.

### WO-33 — M1 documentation truth pass

**Kind:** docs · **Milestone:** M1 · **Depends on:** WO-25, WO-28, WO-30, WO-32 · **Risk:** — · **Size:** S

Thirty-three work orders changed the system; this one makes the documents tell the truth about it. A second person follows the README from a clean clone before it is called done.

**Read first (official documentation):** nothing beyond this repository's own documents

**Acceptance criteria** (command checks run from the repository root; manual checks are owner steps below):

- AC-1 `scripts/check_docs.py` passes: every repository path, command and work order named in README, ARCHITECTURE, CLAUDE.md and the runbook exists. *(check: `python3 scripts/check_docs.py`)*
- AC-2 *(manual check)* `ARCHITECTURE.md` describes the system as built for M1: every component is marked built or planned, the data-flow register lists every sub-processor with its role, region and the status of its data-processing terms, and no sentence contradicts a shipped work order.
- AC-3 *(manual check)* `README.md` lets a new developer run both test legs (SQLite, and Postgres through Docker or the Supabase CLI), the frontend, the worker and the evaluation harness from a clean clone; a fresh session follows it end to end and the result is recorded in the execution record.
- AC-4 *(manual check)* `PRD.md`'s milestone table matches what shipped: each M1 item names its work order and deferred or changed items say so; `DECISIONS.md` has every ADR final or marked pending with the work order that blocks it.
- AC-5 *(manual check)* The queue table in `BUILD-ORDER.md` shows every M1 work order with its final status and link.

**Scope:** `README.md`, `ARCHITECTURE.md`, `DECISIONS.md`, `PRD.md`, `BUILD-ORDER.md`, `docs/METRICS.md`, `docs/SECURITY.md`, `docs/RUNBOOK.md`, `docs/DEPLOYMENT.md`, `docs/TESTING.md`, `docs/ARCHITECTURE-CATALOGUE.md`, `docs/decisions/**`, `docs/evals/**`, `docs/schemas/**`, `scripts/check_docs.py`

**Out of scope:**

- No new features and no refactoring: a defect found here becomes a work order.
- No rewrite of the PRD beyond the truth pass.

Owner steps (not buildable by a session):

1. *(a manual check above)* `ARCHITECTURE.md` describes the system as built for M1: every component is marked built or planned, the data-flow register lists every sub-processor with its role, region and the status of its data-processing terms, and no sentence contradicts a shipped work order.
2. *(a manual check above)* `README.md` lets a new developer run both test legs (SQLite, and Postgres through Docker or the Supabase CLI), the frontend, the worker and the evaluation harness from a clean clone; a fresh session follows it end to end and the result is recorded in the execution record.
3. *(a manual check above)* `PRD.md`'s milestone table matches what shipped: each M1 item names its work order and deferred or changed items say so; `DECISIONS.md` has every ADR final or marked pending with the work order that blocks it.
4. *(a manual check above)* The queue table in `BUILD-ORDER.md` shows every M1 work order with its final status and link.

### WO-34 — M1 release gate

**Kind:** owner_only · **Milestone:** M1 · **Depends on:** WO-31, WO-33, WO-48 · **Risk:** — · **Size:** S

Nothing here is buildable by a session. M1 is released when every step below is ticked, not when the build orders are merged.

**Read first (official documentation):** OWASP (owasp.org): application security verification standard · GitHub Docs (docs.github.com): repository visibility and plans

Owner steps (not buildable by a session):

1. Independent security review of the deployed M1 by someone other than the session that built it: findings triaged, and each fixed or accepted in writing.
2. Penetration test of the three highest-risk surfaces: invitation acceptance and session handling, isolation between clients, and the upload and download path.
3. Privacy and processor checks: the privacy notice is published, the sub-processor register is complete, Supabase custom SMTP is configured with its rate limits, and the Vercel plan's terms are confirmed to cover business use.
4. Operational checks: a backup was taken and a restore rehearsed; Sentry receives errors from both tiers; the Render instance does not spin down during a pilot (upgrade if a cold start of about one minute is unacceptable).
5. Pilot with two or three friendly clients through the whole journey; collect the WO-32 metrics and compare them with the PRD §14 targets.
6. Record go or no-go for M1 in the execution record with the metrics and every open exception.


---

## Phase 5 — Voice

M2. LiveKit voice on the same engine, entered through a measured spike that chooses the speech providers. Re-read each contract before approving it.

### WO-35 — Voice spike and provider decision

**Kind:** build · **Milestone:** M2 · **Depends on:** WO-15, WO-20, WO-32 · **Risk:** `external_service`, `privacy`, `new_dependency` · **Size:** M

A throwaway agent that talks, and a measurement that decides what it is made of. The same six conversations run through each candidate for speech-to-text and text-to-speech, in English and in Swedish with English technical terms, and the numbers choose. This is a milestone entry point: re-read the contract before approving it.

**Read first (official documentation):** LiveKit (docs.livekit.io): Agents for Python, EU data residency, agent deployment regions, inference region restriction, turn detection · the plugin and provider documentation for every candidate

**Acceptance criteria** (command checks run from the repository root; manual checks are owner steps below):

- AC-1 A minimal LiveKit Agent in Python holds a bilingual conversation in the project's EU data region, and the region settings it ran with are recorded (LiveKit project data region, agent region, inference restriction). *(check: `cd voice/spike && .venv/bin/python -m pytest -q`)*
- AC-2 The benchmark runs the same six scripted conversations (three English, three Swedish with English technical terms) through each candidate and records, for each, time to first audio and end-of-speech to first audio (p50, p95), interruption handling, a quality score under a fixed rubric, cost per minute and the provider's data-retention setting. *(check: `cd voice/spike && .venv/bin/python -m bench --dry-run`)*
- AC-3 *(manual check)* `docs/decisions/voice-providers.md` holds the results table and the decision (speech-to-text, text-to-speech, model, pipeline or realtime) with its reasons; `DECISIONS.md` records the ADR and the data-flow register in `ARCHITECTURE.md` gains a row for every provider kept.
- AC-4 *(manual check)* Work orders WO-36 to WO-39 are re-specified against the decision (dependencies declared, acceptance criteria final) and the queue still validates.

**Scope:** `voice/**`, `docs/decisions/**`, `docs/evals/**`, `docs/METRICS.md`, `ARCHITECTURE.md`, `DECISIONS.md`, `BUILD-ORDER.md`

**Dependencies added:** `pypi:livekit-agents`, `pypi:livekit-api`, `pypi:livekit-plugins-anthropic`, `pypi:livekit-plugins-deepgram`, `pypi:livekit-plugins-elevenlabs`

**Out of scope:**

- No product code and no change to the interview engine.
- No telephony and no outbound calls.
- No recording of real people: the benchmark uses scripted audio.

Owner steps (not buildable by a session):

1. Create the LiveKit Cloud project with data region European Union (Frankfurt): it cannot be changed later. Accept its data-processing addendum and note the plan, since strict EU media routing is not available on every plan.
2. *(a manual check above)* `docs/decisions/voice-providers.md` holds the results table and the decision (speech-to-text, text-to-speech, model, pipeline or realtime) with its reasons; `DECISIONS.md` records the ADR and the data-flow register in `ARCHITECTURE.md` gains a row for every provider kept.
3. *(a manual check above)* Work orders WO-36 to WO-39 are re-specified against the decision (dependencies declared, acceptance criteria final) and the queue still validates.

### WO-36 — Voice session API and consent

**Kind:** build · **Milestone:** M2 · **Depends on:** WO-14, WO-28, WO-35 · **Risk:** `auth`, `privacy`, `external_service`, `rls`, `migration`, `new_dependency` · **Size:** M

Voice is a second door into the same interview. The API issues a narrow, short-lived room token for one session, requires consent first, and stores what was said through the same message path as text, so requirements behave identically whatever channel they arrived on.

**Read first (official documentation):** LiveKit (docs.livekit.io): access tokens, rooms and permissions, the server API

**Acceptance criteria** (contract tests in `backend/tests/test_wo36.py` (`test_ac_1` …)):

- AC-1 `POST /api/v1/sessions/{id}/voice-token` returns a LiveKit join token for a room bound to the session, an identity bound to the user, grants limited to publishing the microphone and subscribing, and a lifetime of at most ten minutes; the token is never logged.
- AC-2 A voice token requires a recorded voice consent for the current notice version; without it the endpoint answers 403 `consent_required`.
- AC-3 Voice turns are stored through the same message path as text with `channel=voice`; a parity test replays one recorded transcript through both paths and compares the resulting requirement sets.
- AC-4 The agent authenticates to the interview API with a short-lived service token scoped to one session; it holds no database credential and can reach no endpoint outside that session's turn API.
- AC-5 Recording is off: no room is recorded or egressed unless `PORTAL_VOICE_RECORDING_ENABLED` is set, changing it writes an audit event, and each voice minute's usage and cost are recorded in the model-call ledger.

**Scope:** `backend/app/voice/**`, `backend/app/api/**`, `backend/app/models/consents.py`, `backend/app/integrations/livekit.py`, `backend/app/core/rls/**`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*`

**Dependencies added:** `pypi:livekit-api`

**Out of scope:**

- The agent process (WO-37) and the screen (WO-38).
- No telephony, call recording or voicemail.
- No speaker identification.

### WO-37 — Voice agent

**Kind:** build · **Milestone:** M2 · **Depends on:** WO-35, WO-36 · **Risk:** `external_service`, `new_dependency` · **Size:** M

A thin pipeline: speech in, one call to the interview API, speech out. It owns nothing. The providers and their plugins are the ones WO-35 chose; the dependency list here is the leading candidate set and is finalised with that decision.

**Read first (official documentation):** LiveKit (docs.livekit.io): Agents for Python, job and worker lifecycle, turn detection

**Acceptance criteria** (command checks run from the repository root):

- AC-1 The agent is speech-to-text, the interview turn API and text-to-speech with the turn detection tuned in the spike; it owns no state, and an architecture test asserts the agent package imports no database or repository module. *(check: `cd voice/agent && .venv/bin/python -m pytest -q`)*
- AC-2 Barge-in: client speech during a reply cancels playback and starts a new turn within the latency budget recorded in the spike, and the cancelled reply is never stored as a completed assistant message. *(check: `cd voice/agent && .venv/bin/python -m pytest -q -k barge_in`)*
- AC-3 If the agent process dies mid-turn the session stays resumable from text and a new voice token continues the same session; a reconnection replays no stored turn. *(check: `cd voice/agent && .venv/bin/python -m pytest -q -k resume`)*
- AC-4 The agent speaks the project's language and keeps the engine's plan: a test replays one plan through the agent and asserts the turn API received exactly the planned slots. *(check: `cd voice/agent && .venv/bin/python -m pytest -q -k plan`)*

**Scope:** `voice/agent/**`

**Dependencies added:** `pypi:livekit-agents`, `pypi:livekit-plugins-deepgram`, `pypi:livekit-plugins-elevenlabs`, `pypi:livekit-plugins-turn-detector`

**Out of scope:**

- No requirement logic, prompts or storage in the agent.
- No real-time speech-to-speech model unless WO-35 chose it.
- No avatar or video.

### WO-38 — Voice screen

**Kind:** build · **Milestone:** M2 · **Depends on:** WO-15, WO-36 · **Risk:** `external_service`, `new_dependency` · **Size:** M

The voice controls the PRD lists, on the interview screen the client already knows. Text stays one tap away at every moment.

**Read first (official documentation):** LiveKit (docs.livekit.io): the React components and JavaScript client

**Acceptance criteria** (command checks run from the repository root; manual checks are owner steps below):

- AC-1 Voice controls: start, end, mute, unmute, interrupt, and a clear listening, thinking or speaking indicator; a denied microphone permission explains how to fix it and leaves the text interview usable. *(check: `cd frontend && node --import tsx --test tests/wo38_voice.test.ts`)*
- AC-2 Before the first voice turn the client sees the recording and retention statement and gives voice consent; text remains available at every point. *(check: `cd frontend && node --import tsx --test tests/wo38_consent.test.ts`)*
- AC-3 Switching between voice and text inside one session keeps the transcript and the coverage; a dropped connection reconnects and restores the transcript. *(check: `cd frontend && node --import tsx --test tests/wo38_switch.test.ts`)*
- AC-4 *(manual check)* Verified on desktop Chrome, desktop Safari, iOS Safari and Android Chrome: permission flow, mute, interruption and reconnect.
- AC-5 The spoken conversation is captioned live and the controls pass axe-core. *(check: `cd frontend && node --import tsx --test tests/wo38_a11y.test.ts`)*

**Scope:** `frontend/src/app/p/**`, `frontend/src/components/voice/**`, `frontend/src/lib/livekit/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `frontend/package.json`, `frontend/package-lock.json`

**Dependencies added:** `npm:livekit-client`, `npm:@livekit/components-react`

**Out of scope:**

- No visualiser, avatar or waveform animation beyond the state indicator.
- No call history or playback.

Owner steps (not buildable by a session):

1. *(a manual check above)* Verified on desktop Chrome, desktop Safari, iOS Safari and Android Chrome: permission flow, mute, interruption and reconnect.

### WO-39 — Voice verification, retention and release

**Kind:** build · **Milestone:** M2 · **Depends on:** WO-20, WO-37, WO-38 · **Risk:** `external_service`, `privacy` · **Size:** M

Voice fails in ways text does not: noise, accents, pauses, dropped connections and two languages in one sentence. This order measures those against budgets, fixes what the numbers condemn, and proves that nothing is kept that should not be.

**Read first (official documentation):** LiveKit (docs.livekit.io): observability, session data and its retention

**Acceptance criteria** (contract tests in `backend/tests/test_wo39.py` (`test_ac_1` …); command checks run from the repository root; manual checks are owner steps below):

- AC-1 Realistic-condition evaluation covers background noise, two accents, mid-sentence pauses, a mid-call network drop and Swedish-English code-switching, with results per condition against the latency and quality budgets in `docs/METRICS.md`. *(check: `cd voice/agent && .venv/bin/python -m pytest -q -k realistic`)*
- AC-2 Retention for voice: transcripts follow the transcript policy, no audio object is written by the default configuration, and where a provider's logs retain audio or text the register says so and the notice states it.
- AC-3 Cost per voice session is measured and recorded, and the model-call ledger distinguishes voice minutes and speech providers.
- AC-4 *(manual check)* A security review of the new endpoints and tokens is recorded in `docs/SECURITY.md`.

**Scope:** `voice/agent/tests/**`, `voice/agent/README.md`, `frontend/e2e/**`, `backend/app/retention/**`, `docs/evals/**`, `docs/METRICS.md`, `docs/SECURITY.md`, `ARCHITECTURE.md`, `backend/tests/**`

**Out of scope:**

- No noise-cancellation training or custom speech models.
- No telephony channels.

Owner steps (not buildable by a session):

1. *(a manual check above)* A security review of the new endpoints and tokens is recorded in `docs/SECURITY.md`.

### WO-40 — M2 close-out

**Kind:** owner_only · **Milestone:** M2 · **Depends on:** WO-39 · **Risk:** — · **Size:** S

Nothing here is buildable by a session.

**Read first (official documentation):** nothing beyond this repository's own documents

Owner steps (not buildable by a session):

1. Documentation truth pass for M2: ARCHITECTURE, README and the data-flow register describe voice as shipped.
2. Privacy review of voice: consent wording, the retention settings of every provider, and the register are consistent with what the system does.
3. Pilot voice with two or three friendly clients and record the WO-39 measurements against `docs/METRICS.md`.
4. Record go or no-go for M2 in the execution record.


---

## Phase 6 — Architecture recommendation and factory integration

M3. A catalogue-bound architecture document with the same two approvals, and the integration that hands an approved package to the Software Factory once its intake contract exists.

### WO-41 — Decision: the architecture catalogue

**Kind:** owner_only · **Milestone:** M3 · **Depends on:** WO-34 · **Risk:** — · **Size:** S

An unconstrained model asked for an architecture writes plausible, generic advice. The recommendation is only useful if it chooses among stacks the organisation can actually build and support, so the catalogue is the owner's to write.

**Read first (official documentation):** nothing beyond this repository's own documents

Owner steps (not buildable by a session):

1. Define the catalogue of stack patterns this product may recommend, each with when to use it, its drivers, hosting and data-location notes and a typical operating-cost band; record it in `docs/ARCHITECTURE-CATALOGUE.md` and as an ADR in `DECISIONS.md`.
2. Decide whether a recommendation may step outside the catalogue. Recommended: never; such a project is routed to a human architect and the document says so.

### WO-42 — Architecture recommendation generation

**Kind:** build · **Milestone:** M3 · **Depends on:** WO-41 · **Risk:** `safety`, `external_service`, `privacy` · **Size:** M

A recommendation with reasons, chosen from the catalogue by rules a reader can check, and written up in the sixteen sections the PRD asks for. Where judgement is needed the document says so instead of pretending. It is a milestone entry point: re-read the contract before approving it.

**Read first (official documentation):** Anthropic (platform.claude.com): structured outputs, citations

**Acceptance criteria** (contract tests in `backend/tests/test_wo42.py` (`test_ac_1` …)):

- AC-1 The recommendation selects from the approved catalogue by deterministic matching on requirement attributes (application type, scale, integrations, payments, personal data, hosting constraints) and explains the match with requirement ids.
- AC-2 The architecture document has the sixteen sections of PRD §6.1; every section that depends on human judgement (security boundaries, compliance, data flows, operating cost) carries a visible technical-review-required marker, and nothing in it can authorise development.
- AC-3 Model-written text may cite only requirements and catalogue entries that exist; an uncited cost figure is removed and reported, as the PRD lint does.
- AC-4 A project whose attributes match no catalogue entry gets a document that says a human architect is required and recommends nothing.
- AC-5 Each generation is an immutable version with a content hash, as the PRD is; the alternatives section names at least the two nearest catalogue entries with reasons for and against.

**Scope:** `backend/app/architecture/**`, `backend/app/jobs/**`, `backend/app/api/v1/architecture*.py`, `backend/app/llm/prompts/**`, `backend/app/models/document_versions.py`, `backend/tests/**`, `docs/ARCHITECTURE-CATALOGUE.md`, `backend/app/main.py`, `backend/app/models/__init__.py`

**Out of scope:**

- No recommendation outside the catalogue.
- No pricing of the client's project.
- No automatic approval of the architecture.

### WO-43 — Architecture review and approval

**Kind:** build · **Milestone:** M3 · **Depends on:** WO-22, WO-23, WO-24, WO-25, WO-42 · **Risk:** `safety`, `privacy` · **Size:** M

The architecture goes through the same two approvals as the PRD, against the same snapshot, and the handover then carries both documents.

**Read first (official documentation):** JSON Schema 2020-12 (json-schema.org)

**Acceptance criteria** (contract tests in `backend/tests/test_wo43.py` (`test_ac_1` …); command checks run from the repository root):

- AC-1 Internal review of the architecture: choose or switch the catalogue entry, edit the notes, regenerate, approve or reject with a note; every change is audited and versioned. *(check: `cd frontend && node --import tsx --test tests/wo43_arch_review.test.ts`)*
- AC-2 The client sees a plain-language summary of the proposed architecture and approves it together with the PRD; the handover requires both documents approved for the same requirement snapshot.
- AC-3 The handover package schema moves to `schema_version` 2 and carries the architecture document; version 1 packages remain valid and both are covered by tests.

**Scope:** `frontend/src/app/admin/**`, `frontend/src/app/p/**`, `frontend/src/components/**`, `frontend/src/lib/markdown/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `backend/app/approvals/**`, `backend/app/handover/**`, `backend/app/api/v1/architecture*.py`, `backend/app/api/v1/handover*.py`, `docs/schemas/handover-package.schema.json`, `backend/tests/**`, `backend/app/main.py`, `frontend/src/lib/api/bridge-allowlist.ts`

**Out of scope:**

- No technical review by the portal itself: a named human signs off.

### WO-44 — Decision: the factory intake contract

**Kind:** owner_only · **Milestone:** M3 · **Depends on:** WO-34 · **Risk:** — · **Size:** S

The portal cannot integrate with an intake that does not exist yet. This is a decision with the factory side, and WO-45 waits for it.

**Read first (official documentation):** nothing beyond this repository's own documents

Owner steps (not buildable by a session):

1. Agree with the factory side how an approved package enters the factory (an intake API or a repository drop that `factory import` consumes), how it authenticates, how duplicates are prevented, how status comes back, and which factory work order builds it. Record it in `docs/FACTORY-INTEGRATION.md` and as an ADR.
2. Finalise WO-45's acceptance criteria and dependencies against that contract.

### WO-45 — Factory handover integration

**Kind:** build · **Milestone:** M3 · **Depends on:** WO-43, WO-44 · **Risk:** `cross_repo`, `external_service`, `privacy`, `migration` · **Size:** M

Sending an approved package into the factory and hearing back what happened to it. The portal proposes; it never approves, starts or counts anything as built. The contract is the one WO-44 recorded.

**Read first (official documentation):** the Software Factory's `TASK-CONTRACT.md` and the agreed intake contract

**Acceptance criteria** (contract tests in `backend/tests/test_wo45.py` (`test_ac_1` …)):

- AC-1 Submission sends the approved package through the agreed intake contract and records the outcome on the handover row (`submitted`, `accepted`, `rejected`, `failed`) with the remote reference.
- AC-2 Before sending, the adapter validates fields, schema version and both approvals; an invalid package is refused locally and the refusal is recorded.
- AC-3 Candidate work orders are generated from approved requirements with acceptance criteria and keep `requirement_id` on every one; the mapping is tested against recorded factory responses.
- AC-4 Duplicates are impossible: the idempotency key is sent, resubmitting the same approved version returns the existing result, and a unique constraint backs the row.
- AC-5 Status synchronisation is pulled on demand and on a schedule; a failed poll is retried and never replaces a local status with a guess.
- AC-6 The portal proposes work orders and never approves or starts them: a source-level test asserts the integration module calls no factory approval or execution endpoint.

**Scope:** `backend/app/handover/**`, `backend/app/integrations/**`, `backend/app/api/v1/*handover*.py`, `backend/app/models/handovers.py`, `backend/tests/**`, `docs/FACTORY-INTEGRATION.md`, `backend/app/main.py`, `backend/app/jobs/**`, `backend/app/core/config.py`, `backend/alembic/**`, `README.md`, `backend/.env.example`

**Out of scope:**

- No bypass of any factory gate and no direct write to a factory repository.
- No generation of code or project scaffolds by the portal.

### WO-46 — M3 close-out

**Kind:** owner_only · **Milestone:** M3 · **Depends on:** WO-45 · **Risk:** — · **Size:** S

Nothing here is buildable by a session.

**Read first (official documentation):** nothing beyond this repository's own documents

Owner steps (not buildable by a session):

1. Documentation truth pass for M3.
2. Security review of the factory integration recorded in `docs/SECURITY.md`.
3. Take one real client project from invitation to a handover the factory accepted.
4. Record go or no-go for offering the product commercially.

### WO-47 — Factory readiness for the remaining work orders

**Kind:** owner_only · **Milestone:** — · **Depends on:** — · **Risk:** — · **Size:** S

Run only if the work orders still open will go through the Software Factory after F-55 lands. Nothing depends on this order: leaving it unticked blocks nothing on the interactive path. The factory builds from WO-09 onward; WO-02 to WO-08 create the protected infrastructure its gates rely on and are always built interactively.

**Read first (official documentation):** the Software Factory's `TASK-CONTRACT.md`, `README.md` and `VALIDATOR-SPEC.md`

Owner steps (not buildable by a session):

1. Confirm in writing that the factory's default implementer may process this repository's source (the `self` default runs the Z.ai stack), or declare another provider in `.factory/project.yaml`.
2. Readiness run: on a clean clone every command in `.factory/project.yaml` passes unattended (setup, lint, typecheck, test and the extra checks).
3. `factory doctor` reports no violation for this project and `factory approve --profile` is recorded.
4. Approve the next two or three contracts only, run `factory loop` once while watching, and merge or reject the pull requests yourself.


### WO-48 — Model restriction before the first model call

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-06, WO-12, WO-14, WO-15 · **Risk:** `privacy`, `safety`, `external_service`, `rls`, `migration` · **Size:** M

No model hears a client's words until the client's model restriction is on record and the configured provider can honour it. The portal is the first system to see client material, before the Software Factory asks anything, so this rule cannot wait for the handover. A client may forbid models hosted in China, or require that their material is processed only inside the EU or inside a contained environment. The Claude API's own inference geography offers only `us` and `global` (Anthropic's data-residency documentation), so a client who requires EU-only or contained processing cannot be served by the default provider at all, and must be refused before the interview starts, not discovered after.

- **The restriction values match the factory's.** `none`, `no_china`, `contained`, and `eu_only` (recorded as contained with region EU), the same set the Software Factory's onboarding asks (F-69 AC-2), so the handover can carry the answer unchanged.
- **One door.** The check sits in the model call wrapper every purpose already goes through (`backend/app/llm/calls.py` and `backend/app/llm/streaming.py`), next to the spend guard, so no purpose and no later order can bypass it.
- **It follows the interview it guards.** The refusal is an answer of WO-14's session route and is shown on WO-15's interview screen, so both are merged first. No real client reaches either before WO-34, which depends on this order.

**Read first (official documentation):** Anthropic (platform.claude.com): data residency (`inference_geo`, the workspace's allowed and default inference geographies, and what the response's `usage.inference_geo` reports)

**Acceptance criteria** (contract tests in `backend/tests/test_wo48.py` (`test_ac_1` …); command checks run from the repository root; manual checks are owner steps below):

- AC-1 A project records its client's model restriction (`none`, `no_china`, `contained` or `eu_only`), unset by default, set and changed only by an organisation owner through the admin API; every change stores who made it, when, and the previous value, and a client can read their project's restriction but never set it.
- AC-2 Every model call for a project is refused before any request is sent, with the typed error `LLMRestrictionUnmetError` and an `ai_calls` row with outcome `restriction_unmet` and no content, when the project's restriction is unset or the configured provider and inference geography cannot honour it. A call with no project is refused the same way unless its purpose is on a closed list of project-free purposes, which is empty in this order.
- AC-3 Which provider and inference geography honours which restriction is one table in `backend/app/llm/`: the `anthropic` provider with `inference_geo` `us` or `global` honours `none` and `no_china`, and nothing honours `contained` or `eu_only` until an in-region provider is added to it. The request pins `inference_geo` from settings, and a response whose `usage.inference_geo` is outside that table's allowed set for the project is discarded (nothing parsed, stored or streamed) and the call fails with the same typed error.
- AC-4 The interview cannot start without an honoured restriction: starting or resuming a session (`POST /api/v1/projects/{id}/sessions`) answers 409 `model_restriction_unmet`, and the admin project endpoint carries the reason. A queued job for such a project (extraction, document grounding) fails with the same reason and is not retried.
- AC-5 *(manual check)* The Anthropic workspace's allowed inference geographies are set to exactly the geographies the table in AC-3 lists, so a request outside them is refused by the provider as well as by the portal.
- AC-6 The screens say why nothing starts: when the session route answers 409 `model_restriction_unmet`, the interview screen shows the client a plain message that the organisation will be in touch, and the admin project view names the reason. *(check: `cd frontend && node --import tsx --test tests/wo48_restriction.test.ts`)*

**Scope:** `backend/app/llm/**`, `backend/app/projects/**`, `backend/app/api/v1/admin_projects.py`, `backend/app/api/v1/projects.py`, `backend/app/api/v1/sessions.py`, `backend/app/interview/**`, `backend/app/jobs/**`, `backend/app/models/tenants.py`, `backend/app/models/ai_calls.py`, `backend/app/models/__init__.py`, `backend/app/core/rls/**`, `backend/app/core/config.py`, `backend/alembic/**`, `backend/tests/**`, `frontend/src/app/admin/**`, `frontend/src/app/p/**`, `frontend/src/components/admin/**`, `frontend/src/components/interview/**`, `frontend/src/i18n/**`, `frontend/tests/**`, `backend/.env.example`, `README.md`

**Out of scope:**

- No in-region provider: adding one (for example a model hosted in an EU region) is its own order, decided by the owner, and only then does `contained` or `eu_only` become servable.
- The handover package carrying the restriction to the factory belongs to WO-25.
- No legal assessment of any provider's terms: the owner makes that.

Owner steps (not buildable by a session):

1. *(a manual check above)* Set the Anthropic workspace's allowed inference geographies to exactly the geographies the table in AC-3 lists, and record the setting.

### WO-49 — Claude on Amazon Bedrock in the EU as a second provider

**Kind:** build · **Milestone:** M1 · **Depends on:** WO-12, WO-48 · **Risk:** `external_service`, `privacy`, `new_dependency` · **Size:** M

The provider that lets the portal serve a client whose model restriction is `eu_only`. WO-48 refuses such a client because the Claude API's own inference geography offers only `us` and `global`. Claude on Amazon Bedrock, called through an EU geographic inference profile (`eu.` model ids) or a single-Region profile in an EU Region, keeps processing inside EU Regions (AWS's geographic cross-Region inference documentation). It is the same model family the portal already runs, so prompts and evaluations carry over. Build it when the first EU-only client is close; M1's release does not wait for it.

- **The endpoint is `bedrock-runtime`.** It is called through the SDK's `AnthropicBedrock` client. AWS recommends it for new applications, it is where the `eu.` inference profiles are offered, and AWS's model card for Claude Opus 5.5 lists response streaming, explicit prompt caching and structured outputs as supported on it. Bedrock's other endpoint, `bedrock-mantle` (`AnthropicBedrockMantle`), offers Claude Opus 5.5 in no EU Region. Both were read on 2026-12-23. The session that builds this order reads them again, records the choice as an ADR in `DECISIONS.md`, and stops and asks if the documentation has changed.
- **The region is pinned, not reported.** Neither Bedrock page says a response reports where inference ran, so EU processing rests on the pinned Region and model ids, checked at boot, and on AWS's documented routing, not on a per-response check like WO-48's `usage.inference_geo`.
- **An `eu-` Region name does not mean the EU.** `eu-west-2` is London and `eu-central-2` is Zurich. AWS's model card for Claude Opus 5.5 lists where an `eu.` profile may process a request, by the Region it is sent from: from London or Zurich that includes London or Zurich itself, and from the six Regions in AC-2 only those six. The list in AC-2 names the EU Regions one by one for that reason; a prefix check is not enough.
- **Regional endpoints cost more.** Anthropic's Bedrock page states a 10 percent premium for regional over global endpoints, and the spend guard counts it.
- **This provider covers EU processing, not EU ownership.** AWS is a US company. A client who requires no US provider at all is not served by this order: they stay refused under `contained` until a separate decision adds such a provider.

**Read first (official documentation):** Anthropic (platform.claude.com): Claude on Amazon Bedrock (`bedrock-runtime`), and Claude in Amazon Bedrock (`bedrock-mantle`) for the comparison · AWS (docs.aws.amazon.com): Amazon Bedrock inference endpoints, the model card of each Claude model used, geographic cross-Region inference, inference profiles, model access, and the Regions where each Claude model is offered

**Acceptance criteria** (contract tests in `backend/tests/test_wo49.py` (`test_ac_1` …); manual checks are owner steps below):

- AC-1 A `bedrock` provider implements the existing `LLMClient` protocol through the official Anthropic Python SDK's `AnthropicBedrock` client on the `bedrock-runtime` endpoint, for every purpose in the registry; boot refuses when a purpose needs a feature that endpoint does not support, naming the purpose and the feature.
- AC-2 The AWS Region and every purpose's model id come from settings, and boot refuses unless the Region is one of `eu-central-1`, `eu-north-1`, `eu-south-1`, `eu-south-2`, `eu-west-1` and `eu-west-3` and every model id is an `eu.` geographic inference profile or a single-Region profile in that Region; a `global.` or `us.` id, `eu-west-2` (London), `eu-central-2` (Zurich), or any other Region, is refused, one test each. AWS credentials keep their own variable names, are read only by the provider, and never reach a log line, an error message or an `ai_calls` row.
- AC-3 WO-48's restriction table gains the row: `bedrock` with an EU Region and EU model ids honours `none`, `no_china` and `eu_only`; `contained` stays unhonoured. Each `ai_calls` row for the provider records the provider, the Region and the model id, and the pricing table carries the provider's regional prices, premium included, so WO-12's spend guards hold.
- AC-4 The provider is chosen per project: a call for a project whose restriction only the EU provider honours goes to it, every other project keeps the default provider, and with no EU provider configured WO-48's refusal stands unchanged. A test drives one project of each kind in the same process.
- AC-5 The tests are hermetic: recorded Bedrock-shaped responses with the transport stubbed, one test each for success, structured output, refusal, malformed output, throttling then success, and an access-denied error; a live smoke test behind `PORTAL_RUN_BEDROCK_SMOKE=1` is skipped by default and never runs in CI.
- AC-6 *(manual check)* In the chosen EU Region the owner enables access to the chosen Claude models, confirms that the `eu.` (or single-Region) model ids exist for each one, runs the live smoke test once per purpose and records the Region, the model ids and the cost, and adds AWS to the sub-processor register with the terms that cover client data.

**Scope:** `backend/app/llm/**`, `backend/app/core/config.py`, `backend/app/models/ai_calls.py`, `backend/app/models/__init__.py`, `backend/alembic/**`, `backend/tests/**`, `backend/requirements*`, `backend/.env.example`, `legal/**`, `README.md`, `DECISIONS.md`

**Dependencies added:** `pypi:boto3`

**Out of scope:**

- No Vertex AI, Mistral or self-hosted model: each would be its own order, decided by the owner.
- No provider that serves `contained`; that needs a decision on what a client means by it.
- The Software Factory's own EU path is its work order F-120, not this one.

Owner steps (not buildable by a session):

1. *(a manual check above)* In the chosen EU Region, enable access to the chosen Claude models, confirm the `eu.` or single-Region model ids exist for each, run the live smoke test once per purpose and record the Region, model ids and cost, and add AWS to the sub-processor register with the terms that cover client data.

---

## Appendix A — Building one work order interactively

1. Read the order, the `ARCHITECTURE.md` sections it refers to and `CLAUDE.md`. Stop now if a prerequisite is not merged.
2. Write the contract tests first, at the exact paths the criteria name, and run them: they must fail for the reason the criterion describes. A test that has never been seen red is not evidence.
3. Implement until they pass. Touch only files in the order's **Scope** and add only the packages under **Dependencies added**. Need more? Stop and widen the contract in both files first.
4. Run everything: lint, type-check, the suite on SQLite and on Postgres, the frontend tests. Confirm each criterion by running its check and keep the output.
5. Re-read your own diff as a hostile reviewer, then open the pull request with one line of evidence per criterion and a **Not verified** section.
6. After merge, update the status in the queue table and append an **Execution record — date** to the order with what was built, what deviated and what was not verified.

## Appendix B — Acceptance check types

| Check | How it is written | How it is proved |
|---|---|---|
| `test` | `backend/tests/test_woNN.py::test_ac_K` | pytest, in the order's own contract test file; red before the change, green after |
| `command` | a shell command from the repository root (frontend tests on Node, scripts) | exit status 0 |
| `manual` | a sentence | an owner step, ticked with what was checked |

Frontend criteria are command checks because the factory can only prove pytest tests red-first; the same test files run in CI through the frontend job, so a red frontend test still blocks a merge.

## Appendix C — Risk flags and protected paths

The profile (`.factory/project.yaml`) is the source of both; this table explains what each flag means in this repository. Any risk flag forces a human merge.

| Flag | What it protects here |
|---|---|
| `auth` | Token verification, principals, invitations, voice tokens, the browser's session and API bridge |
| `rls` | The two session factories and the policy package: what makes tenant isolation real |
| `migration` | Alembic migrations |
| `privacy` | Transcripts, documents, prompts, the audit log, retention, the handover export, legal texts |
| `safety` | The rules that keep the model from inventing requirements: statuses, coverage, evidence validation, findings, document lint, approvals |
| `external_service` | Model providers, storage, scanning engines, LiveKit, Sentry, the factory |
| `new_dependency` | The order adds packages to a manifest |
| `deploy` | Render and Vercel configuration, the Dockerfile, CI workflows, operations scripts |
| `cross_repo` | The order integrates with another repository |

Protected paths, which only an interactive session with the owner's explicit go-ahead may change: `.factory/**`, `.github/workflows/**`, `CLAUDE.md`, `backend/tests/test_llm_prompt_pins.py`, `backend/scripts/check_*.py`, `scripts/check_*.py`, and the test-runner configuration files the factory protects by default (`conftest.py`, `pytest.ini` and the like).

## Appendix D — Dependency plan

The packages each order may add, by manifest. Names are the normalised registry names the factory checks against PyPI and npm.

| # | Adds |
|---|---|
| WO-02 | `pypi:fastapi`, `pypi:uvicorn`, `pypi:pydantic`, `pypi:pydantic-settings`, `pypi:httpx2`, `pypi:pytest`, `pypi:ruff` |
| WO-03 | `npm:next`, `npm:react`, `npm:react-dom`, `npm:typescript`, `npm:@types/node`, `npm:@types/react`, `npm:@types/react-dom`, `npm:tailwindcss`, `npm:@tailwindcss/postcss`, `npm:eslint`, `npm:eslint-config-next`, `npm:class-variance-authority`, `npm:clsx`, `npm:tailwind-merge`, `npm:lucide-react`, `npm:radix-ui`, `npm:tsx` |
| WO-04 | `pypi:sqlalchemy`, `pypi:alembic`, `pypi:psycopg`, `pypi:psycopg-binary` |
| WO-05 | `pypi:pyjwt`, `pypi:cryptography` |
| WO-06 | `pypi:email-validator` |
| WO-08 | `npm:@supabase/ssr`, `npm:@supabase/supabase-js`, `npm:react-hook-form`, `npm:zod`, `npm:@hookform/resolvers`, `npm:jsdom` |
| WO-09 | `npm:axe-core` |
| WO-12 | `pypi:anthropic` |
| WO-16 | `pypi:python-multipart`, `pypi:pillow`, `pypi:filetype` |
| WO-17 | `pypi:yara-python` |
| WO-18 | `pypi:pypdf`, `pypi:pdfplumber`, `pypi:python-docx`, `pypi:openpyxl`, `pypi:defusedxml`, `pypi:pypdfium2` |
| WO-21 | `pypi:jinja2` |
| WO-23 | `npm:react-markdown`, `npm:remark-gfm` |
| WO-25 | `pypi:jsonschema` |
| WO-29 | `pypi:sentry-sdk`, `npm:@sentry/nextjs` |
| WO-31 | `npm:@playwright/test` |
| WO-35 | `pypi:livekit-agents`, `pypi:livekit-api`, `pypi:livekit-plugins-anthropic`, `pypi:livekit-plugins-deepgram`, `pypi:livekit-plugins-elevenlabs` |
| WO-36 | `pypi:livekit-api` |
| WO-37 | `pypi:livekit-agents`, `pypi:livekit-plugins-deepgram`, `pypi:livekit-plugins-elevenlabs`, `pypi:livekit-plugins-turn-detector` |
| WO-38 | `npm:livekit-client`, `npm:@livekit/components-react` |

Not used, on purpose: PyMuPDF (AGPL, incompatible with a commercial product), ReportLab, LangGraph or any agent framework, Redis, a vector database, a separate OpenTelemetry backend, and any SDK that uploads client documents to a third party. See `DECISIONS.md`.

## Appendix E — Milestone exclusions

Carried from PRD §12 and binding until the milestone that lifts them: M1 has no voice, no architecture document and no factory submission; no milestone before M3 writes to a factory repository; billing, public self-service registration, white-labelling, native applications, analytics beyond the usage page, contract generation, pricing guarantees, automatic deployment of client projects and automatic approval of an architecture are outside all three.
