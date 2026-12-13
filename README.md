# AI Client Discovery Portal

A multi-client web application in which a client describes a software project to an AI interview agent, and a development organisation receives an approved, evidence-backed requirements document and a handover package. The client can answer by text; voice follows on the same engine.

**Status:** planning complete, no code yet (2026-12-13). M1 is the text-first release, in English and Swedish; see the milestone table in `PRD.md` §12. The repository is public: nothing confidential belongs in it.

## Start here

| If you want to | Read |
|---|---|
| Know what is being built and for whom | `PRD.md` |
| Understand how it fits together | `ARCHITECTURE.md` |
| Build the next thing | `BUILD-ORDER.md`, then `CLAUDE.md` for the protocol every session follows |
| Know why a choice was made, or what is still undecided | `DECISIONS.md` |
| Run the factory against this repository | `.factory/tasks.json` and `.factory/project.yaml` |
| Run it locally | Not yet possible: WO-02 and WO-03 create the backend and frontend, and this section is completed then |

## Repository

```
PRD.md  ARCHITECTURE.md  BUILD-ORDER.md  DECISIONS.md  CLAUDE.md   the plan
.factory/        the work orders as a machine contract and the project adapter
scripts/         check_queue_sync.py: keeps the build order and the contract equal
backend/         FastAPI service (from WO-02)
frontend/        Next.js application (from WO-03)
voice/           LiveKit voice agent (from M2)
docs/  legal/  ops/   created by the work orders that need them
```

## Two ways the work gets built

Work orders are built in parallel sessions, each in its own worktree, briefed and reviewed by an orchestrator session, and merged by the owner. They are written in the Software Factory's contract format so that whichever are still open can run through the factory later. `BUILD-ORDER.md` has the schedule and `CLAUDE.md` the protocol every session follows.

The repository also has a graphify knowledge graph, kept locally in the main checkout and queried by sessions before they search; see `CLAUDE.md`.

## Checks

```bash
python3 scripts/check_queue_sync.py
```
