# CLAUDE.md — AI Client Discovery Portal

Context and binding standards for every session that builds in this repository, human or model. Keep it current. It is a protected path: only the owner changes it.

**What this is.** A multi-client web application in which a client describes a software project to an AI interview agent, by text (M1) or voice (M2), and the organisation receives an approved, evidence-backed PRD and a handover package. **Status (2026-12-13):** planning complete, no code yet. The first work order to build is WO-02. The repository is public.

## Read before you touch anything

| Document | Use it for |
|---|---|
| `BUILD-ORDER.md` | The work orders: what to build, in which order, with the acceptance criteria each one is held to |
| `ARCHITECTURE.md` | How the system fits together: tenancy, the requirements engine, documents, data flows, known limits |
| `PRD.md` | What is being built, for whom, what it must never do, and which milestone owns each requirement |
| `DECISIONS.md` | Why each choice was made and which decisions are still open |
| `.factory/tasks.json`, `.factory/project.yaml` | The same work orders as a machine contract, and the project adapter for the Software Factory |

A work order names the sections of `ARCHITECTURE.md` it depends on. Read those sections, not the whole file.

## Build protocol (binding)

1. **One session builds one work order, or one slice of one.** Not a sprint, not "while I'm here". Its prerequisites are merged or you stop.
2. **Contract tests first.** Create the tests at the exact paths the order's criteria name and run them. They must fail for the reason the criterion describes. A test that has never been seen red is not evidence.
3. **Stay inside the order.** Change only files in its **Scope** and add only packages under **Dependencies added**. Need more? Stop, and widen the contract in `BUILD-ORDER.md` and `.factory/tasks.json` in the same change first.
4. **Run everything before you claim anything.** Lint, type-check, the suite on SQLite and on Postgres, the frontend tests. Run each criterion's check and keep the output.
5. **Re-read your own diff as a hostile reviewer.** For each changed line, trace it to the behaviour a user or another component observes. Sweep every surface of a decision: code, tests, interface copy, documents.
6. **The pull request states what is true.** One line of evidence per criterion. A **Not verified** section listing what you did not run. No "done", "all fixed" or "ready to merge" while anything there is open.
7. **After merge,** update the queue table in `BUILD-ORDER.md` and append an **Execution record — date** to the order: what was built, what deviated, what was not verified.
8. **One session at a time on this repository.** Two sessions at once sweep up or revert each other's files.

**Stop and ask when:** the order is wrong or ambiguous; an open decision in `DECISIONS.md` blocks it; you need a protected path, a pytest configuration file, a new dependency, or a real API key; or a change touches authentication, payments or safety (any path under the `auth` or `safety` risk globs in `.factory/project.yaml`).

**Protected paths** (`.factory/**`, `.github/workflows/**`, this file, `backend/tests/test_llm_prompt_pins.py`, `backend/scripts/check_*.py`, `scripts/check_*.py`, the test-runner configuration files) change only in an interactive session with the owner's explicit go-ahead.

## Engineering standards (binding)

- **Python.** Version 3.12. Type hints on every function. Google-style docstrings. `ruff` clean under `backend/ruff.toml`. All configuration through the one `Settings` class; nothing else reads `os.environ`. Dependency pins in the three requirements files, checked by `backend/scripts/check_dev_lock.py`.
- **Database.** Every tenant table inherits the tenant base and gets its policies in `backend/app/core/rls/` in the same change as its migration. Two session factories exist and no third: the request factory and the service factory. Never a Data API call from the browser.
- **API.** Every input is validated with pydantic: length caps, no unknown fields. Errors are JSON. Identity comes only from the principal dependencies. A foreign id answers 404, never 403.
- **Frontend.** TypeScript strict. Every string through the i18n module. Markdown rendered as sanitised React. No token in the browser. Every state-changing call passes the origin and forgery checks.
- **Tests ship with the change.** Both legs. No network, no paid API, no real credentials; the opt-in live tests stay behind their environment flags. Fixtures are invented.
- **Model calls.** One purpose from the registry per call, structured output, validated on the server before anything is stored. A prompt change updates the manifest through its script and is judged by the evaluation, not by feel.
- **Commits.** Conventional Commits (`feat`, `fix`, `chore`, `docs`, `test`, `refactor`). Branch `wo/NN-short-name`. Never add a `Co-Authored-By` trailer or any other attribution to a commit.
- **Dependencies.** Read the licence before adding a package. Nothing copyleft in a commercial product (ADR-008). Nothing that sends client data to a third party.

## Invariants (never break these)

1. **A client sees only their own project.** An organisation sees only its own organisation. This is enforced by row-level security, not by remembering a `WHERE`.
2. **The model never confirms.** No code path lets a job or a model create or set a requirement to `confirmed`. Only a person does.
3. **Evidence is verbatim.** A requirement's evidence quote must be a substring of the source it cites. If it cannot be verified, it is not stored as derived.
4. **The record is the truth.** Documents are rendered from requirement records and hashed. An approval binds to a hash. Nobody edits a generated document's text.
5. **The model has no tools.** Everything a client says or uploads is data to be quoted, never an instruction to be followed.
6. **Quarantine is unreachable.** A document that has not passed a scan cannot be downloaded, rendered or offered to the model.
7. **The portal authorises nothing.** It can propose and export. It cannot approve, start or count development work.
8. **No secrets and no personal data** in logs, error reports, tests, fixtures, comments or commits. The repository is public: everything committed is published.
9. **Green on SQLite is not isolation.** The Postgres leg is the proof, and it may not skip a test.
10. **Recording is off.** No audio is recorded or retained unless a setting says so, and changing that setting is audited.

## Fact base

Supabase, LiveKit, Vercel, Render and the model providers change quickly. Check the current documentation before coding against any of them (the domains are in `docs_allowlist` in the profile), and never state a library's or a service's behaviour from memory. Anything marked *verify* in `ARCHITECTURE.md` is resolved by the work order that reaches it, which then updates that document.

## Commands

What exists today:

```bash
python3 scripts/check_queue_sync.py     # BUILD-ORDER.md and .factory/tasks.json agree
```

Commands for the backend, the frontend and the test legs are documented in `README.md` as WO-02 and WO-03 create them.
