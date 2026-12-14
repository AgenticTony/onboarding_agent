# CLAUDE.md — AI Client Discovery Portal

Context and binding standards for every session that builds in this repository, human or model. Keep it current. It is a protected path: only the owner changes it.

**What this is.** A multi-client web application in which a client describes a software project to an AI interview agent, by text (M1) or voice (M2), and the organisation receives an approved, evidence-backed PRD and a handover package. **Status:** in build since 2026-12-14. The state of every work order is kept in the queue table at the top of `BUILD-ORDER.md`; this document does not repeat it. The repository is public.

## Who does what

- **The owner** starts sessions, makes decisions and decides every merge. The owner either merges a pull request or tells the orchestrator session, by pull request number, to merge that one.
- **The orchestrator session** (`AI Client Discovery Portal stack`) prepares each worktree and brief, reviews each session's local commit against its order and this document before anything is pushed, and sends work back until it meets the bar. It merges only a pull request the owner has named by number, only when its checks are green and its branch is up to date. It never pushes to `main`.
- **A work session** builds one work order, or one slice of one, in its own worktree and hands back a pull request and a completion report. Work sessions run on the Sonnet model. A session never merges and never pushes to `main`.

## Read before you touch anything

| Document | Use it for |
|---|---|
| `BUILD-ORDER.md` | The work orders: what to build, in which order, the acceptance criteria each one is held to, and its **Read first** line |
| `ARCHITECTURE.md` | How the system fits together: tenancy, the requirements engine, documents, data flows, known limits |
| `PRD.md` | What is being built, for whom, what it must never do, and which milestone owns each requirement |
| `DECISIONS.md` | Why each choice was made and which decisions are still open |
| `.factory/tasks.json`, `.factory/project.yaml` | The same work orders as a machine contract, and the project adapter for the Software Factory |

A work order names the sections of `ARCHITECTURE.md` it depends on. Read those sections, not the whole file.

## Build protocol (binding)

1. **One session builds one work order, or one slice of one.** Not a sprint, not "while I'm here". Its prerequisites are merged or you stop. Read your brief first: `~/Developer/Onboarding_agent/docs/briefs/woNN-brief.md` in the main checkout, by that absolute path. It is not committed, so never copy it into the worktree.
2. **Stay in your own worktree.** Your brief names the directory and the branch. Never work in the main checkout `~/Developer/Onboarding_agent`, never open another session's worktree, never merge.
3. **Read the official documentation first.** Before any code, read everything on the order's **Read first** line, from the source: the vendor's own documentation through Context7 or a documentation fetch. Never from memory, and never from a blog. If the documentation contradicts `ARCHITECTURE.md` or the order, stop and tell the orchestrator instead of quietly following either.
4. **Contract tests first.** Create the tests at the exact paths the order's criteria name and run them. They must fail for the reason the criterion describes. A test that has never been seen red is not evidence.
5. **Stay inside the order.** Change only files in its **Scope** and add only packages under **Dependencies added**. Need more? Stop, and ask the orchestrator to widen the contract in `BUILD-ORDER.md` and `.factory/tasks.json` first.
6. **Run everything before you claim anything.** Lint, type-check, the suite on SQLite and on Postgres, the frontend tests. Run each criterion's check and keep the output.
7. **Rebase before you hand back.** `git fetch origin`, then rebase onto `origin/main` if it moved. Resolve conflicts, then look for the two a rebase can hide: more than one Alembic head (a migration this branch has already committed gets a merge revision; a migration that has never been committed is renumbered to sit on the merged head, and its scratch databases dropped; never re-parent a committed migration by hand) and a lock file that no longer matches its requirements file (only one session in a wave changes a manifest, so this means something is wrong: stop and ask). Re-run everything afterwards.
8. **Re-read your own diff as a hostile reviewer.** For each changed line, trace it to the behaviour a user or another component observes. Sweep every surface of a decision: code, tests, interface copy, documents.
9. **Squash to one commit and keep it local.** When everything is green, squash your work into one Conventional Commit with the order id in the subject and no trailer lines. Do not push yet.
10. **Report to the orchestrator.** Send the session `AI Client Discovery Portal stack` a message with the worktree, the branch, the exact commit, the red-first results, the green results, the **Documentation read** list, each attack from your brief with its result, every deviation from the order, and what was not verified. Expect findings. Fix them on the same branch, squash again, re-run everything and report again.
11. **Push and open the pull request only when told.** After the review passes, rebase onto `origin/main`, re-run everything, push, and open the pull request from `wo/NN-short-name` into `main`. Its title and body carry one line of evidence per criterion, a **Documentation read** section and a **Not verified** section. They name no AI tool: no "assisted by", no "generated with", no co-author line. The owner decides whether it merges.
12. **Clean up after the merge.** Remove your worktree and delete the branch.

**Stop and ask the orchestrator when:** the order is wrong or ambiguous; an open decision in `DECISIONS.md` blocks it; the documentation contradicts the plan; you need a protected path, a pytest configuration file, a dependency the order does not list, a real API key, or a file outside the scope; or a change touches authentication, payments or safety (any path under the `auth` or `safety` risk globs in `.factory/project.yaml`).

**Protected paths** (`.factory/**`, `.github/workflows/**`, this file, `backend/tests/test_llm_prompt_pins.py`, `backend/scripts/check_*.py`, `scripts/check_*.py`, the test-runner configuration files) change only in an interactive session with the owner's explicit go-ahead.

## When orders run at the same time

The orchestrator starts together only orders whose dependencies allow it and that do not both change dependency manifests. Everything else that two sessions might edit is shaped so that it merges cleanly, and a session that finds itself editing a shared file in a way that does not should stop and say so:

- **Policies:** one module per group of tables in `backend/app/core/rls/`, one registry line each.
- **Migrations:** one file per change; a second head after a rebase gets a merge revision.
- **Interface copy:** one dictionary file per screen or feature, composed by one index.
- **Settings, router registration, CI:** add your lines; expect a trivial conflict and resolve it by keeping both sides.
- **Knowledge graph:** read it, never rebuild it from a worktree.

## What "production grade" means here

The orchestrator reviews to this bar and sends work back that does not meet it:

- **Green is not correct.** Lint, types and passing tests prove the code runs. Prove each criterion by exercising it: the failing case before the fix, the passing case after.
- **Trace every change to its consumers.** A line nobody renders, reads or calls is unverified.
- **Sweep every surface of a decision.** A rule changed in code is also checked in interface copy, documents and tests.
- **Read what you generate.** A bulk edit you have not re-read line by line is not done.
- **Give anything you create a lifecycle.** A cache, a provider, a subscription, a job: what invalidates it, who cancels it, what happens on logout, on retry and on failure.
- **Display values are not access checks.** Permission checks fail closed; interface state returns unknown or offline rather than asserting something false.
- **Fix the class, not the instance.** When a defect is found, look for its siblings before reporting it fixed.
- **The report says what is true.** What was done, how it was verified, what was not verified, and what remains open. No "done", "all fixed" or "ready to merge" while anything is unverified.

## Engineering standards (binding)

- **Python.** Version 3.12. Type hints on every function. Google-style docstrings. `ruff` clean under `backend/ruff.toml`. All configuration through the one `Settings` class, with the prefix `PORTAL_`; nothing else reads `os.environ`, and variables owned by other tools keep their names. Dependency pins in the three requirements files, checked by `backend/scripts/check_dev_lock.py`.
- **Database.** Every tenant table inherits the tenant base and gets its policies in `backend/app/core/rls/` in the same change as its migration. Two session factories exist and no third: the request factory and the service factory. Never a Data API call from the browser.
- **API.** Every input is validated with pydantic: length caps, no unknown fields. Errors are JSON. Identity comes only from the principal dependencies. A foreign id answers 404, never 403.
- **Frontend.** TypeScript strict, type-checked with `npm run typecheck` (`next typegen`, then `tsc`). Every string through the i18n module, and the scan that enforces it reads the syntax tree of every file under `src/` outside the dictionaries. Markdown rendered as sanitised React. No token in the browser. Every state-changing call passes the origin and forgery checks.
- **Tests ship with the change.** Both legs. No network, no paid API, no real credentials; the opt-in live tests stay behind their environment flags. Fixtures are invented.
- **Model calls.** One purpose from the registry per call, structured output, validated on the server before anything is stored. A prompt change updates the manifest through its script and is judged by the evaluation, not by feel.
- **Git.** Never commit to `main`. One branch and one pull request per order: branch `wo/NN-short-name`, Conventional Commits (`feat`, `fix`, `chore`, `docs`, `test`, `refactor`) with the order id in the subject, for example `feat: backend walking skeleton (WO-02)`. **Never add a `Co-Authored-By` trailer or any AI attribution, to a commit or to a pull request.** The author and the committer of every commit must be the owner, never an AI tool's name or its noreply address: check `git var GIT_AUTHOR_IDENT` and `git var GIT_COMMITTER_IDENT` before the first commit, and if either is wrong, set `user.name` and `user.email` in the worktree before committing anything.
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

## The knowledge graph

This repository has a graphify knowledge graph. It lives only in the main checkout, at `~/Developer/Onboarding_agent/graphify-out/`, and is not committed. The orchestrator rebuilds it after each merge; a work session reads it and never rebuilds it.

- For a question about how something spans files, or before a first broad search, query the graph from the main checkout: `cd ~/Developer/Onboarding_agent && graphify query "<question>"`. For a precise structural lookup run the terse commands from the same directory: `graphify def NAME`, `graphify callers NAME`, `graphify callees NAME`, `graphify chain FROM TO`, `graphify importers FILE`, `graphify tests NAME`, `graphify outline FILE`, `graphify section "<heading>"`.
- The graph describes `main` at its last rebuild. It knows nothing of your branch: search your own changes with `rg`.
- Quote `source_location` when a graph answer is cited, and never invent an edge the graph does not show.

## Fact base

Supabase, LiveKit, Vercel, Render and the model providers change quickly. Check the current documentation before coding against any of them, and never state a library's or a service's behaviour from memory. Anything marked *verify* in `ARCHITECTURE.md` is resolved by the work order that reaches it, which then updates that document within its scope, or asks the orchestrator to.

## Commands

One command belongs to the repository as a whole:

```bash
python3 scripts/check_queue_sync.py     # BUILD-ORDER.md and .factory/tasks.json agree
```

Commands for the backend and both test legs are documented in `README.md`, and the frontend's in `frontend/README.md`. Those two files are where commands are kept and updated; this section does not repeat them.
