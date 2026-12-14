# AI Client Discovery Portal

A multi-client web application in which a client describes a software project to an AI interview agent, and a development organisation receives an approved, evidence-backed requirements document and a handover package. The client can answer by text; voice follows on the same engine.

**Status:** planning complete, backend and frontend skeletons in place (2026-12-14). M1 is the text-first release, in English and Swedish; see the milestone table in `PRD.md` §12. The repository is public: nothing confidential belongs in it.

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

# test (offline, no database needed yet)
cd backend && PYTHONPATH=. .venv/bin/python -m pytest tests/ -q && cd ..

# run: copy backend/.env.example to backend/.env first — with nothing set,
# the service boots in production mode (fail closed) and serves no API
# reference. Then open http://localhost:8000/health
cd backend && .venv/bin/uvicorn app.main:app --reload
```

Configuration is one `Settings` class with the `PORTAL_` prefix: unknown keys are refused, and a misspelled `PORTAL_*` variable stops boot, naming the variable and the nearest setting. `PORTAL_ENV` defaults to `production` and fails closed — `dev` is opted in through `backend/.env` (copy it from `backend/.env.example`) and `test` belongs to the suite alone. Variables owned by other tools (`ANTHROPIC_API_KEY`, `SENTRY_DSN`, `RENDER_GIT_BRANCH`, `NEXT_TELEMETRY_DISABLED`) keep their names.

The production image carries the application and the production lock only:

```bash
docker build -t oap-backend backend/
docker run --rm -d -p 8000:8000 oap-backend
curl http://localhost:8000/health
```

## Repository

```
PRD.md  ARCHITECTURE.md  BUILD-ORDER.md  DECISIONS.md  CLAUDE.md   the plan
.factory/        the work orders as a machine contract and the project adapter
scripts/         check_queue_sync.py: keeps the build order and the contract equal
backend/         FastAPI service: app factory, settings, JSON logging, error shape
frontend/        Next.js application: App Router, design tokens, primitives, i18n, Vercel config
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