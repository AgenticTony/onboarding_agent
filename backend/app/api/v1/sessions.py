"""The interview session routes: start, read, and one streamed turn (WO-14 S1).

Three routes, all under a project's path:

* ``POST /api/v1/projects/{id}/sessions`` starts the project's session
  or resumes the one that exists — one active session per project is
  the database's partial unique index, and a race that meets it
  re-reads and returns the winner (AC-1). For project members: an
  organisation member manages sessions through the organisation's own
  routes, not this one.
* ``GET /api/v1/projects/{id}/session`` returns the active session
  with its status, framework version, a coverage summary and a
  paginated transcript, so a reload or another device resumes exactly
  where the client left off (AC-1). Project members and organisation
  members both read; which rows exist for the caller is row-level
  security's to decide, and a project the caller may not see is the
  same 404 as a project with no session.
* ``POST /api/v1/projects/{id}/session/turns`` is the turn: validate,
  rate-limit, store the client's message, plan with the coverage
  engine, then stream the reply as server-sent events as the provider
  yields it — ``token``, ``message.end``, ``error``, with heartbeat
  comments — committing the assistant message and its extraction job
  in one transaction when the stream completed (AC-2, AC-6, AC-7).

**The session's lifecycle across the stream.** The request session —
``RequestDB``, declared with ``scope="function"`` — commits and closes
when the route function returns, before the first byte of the stream
leaves: the client's message is committed explicitly before the
planning reads, so it is durable before the provider is ever called.
The session row itself is created on the service path, because the
policy matrix grants a project member no insert on
``discovery_sessions``; the client's message is written through the
request session, whose own policies enforce exactly who may insert
what. Everything during the stream runs in the turn's own runner
thread, on the service path, in short transactions that close before
and after the provider streams (AC-2).

**One place before a turn stores anything.**
:func:`ensure_turn_preconditions` is where S2 adds the consent check:
a first turn without a recorded consent will be refused there with
403 ``consent_required``, before a word is written.

**A client who leaves does not stop the turn.** The runner thread is
detached from the response: it finishes the provider call and commits
the complete assistant message and its job as one write regardless,
bounded by the turn's deadline — the response just stops being read
(AC-7). A failed model call and a failed write each store nothing, and
the one SSE ``error`` event carries a code that says which happened and
the retryable flag.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse

from app.auth.dependencies import CurrentPrincipal, RequestDB
from app.auth.principals import ProjectPrincipal
from app.core.config import get_settings
from app.core.ratelimit import (
    RateLimiterUnavailable,
    enforce_turn_rate_limits,
)
from app.discovery.coverage import (
    CoverageQuestion,
    CoverageRequirement,
    QuestionStatus,
    compute_coverage,
)
from app.discovery.framework import v1 as framework_v1
from app.discovery.statuses import RequirementStatus
from app.interview import turns as turn_engine
from app.interview.turns import (
    TurnPersistenceError,
    TurnReply,
    TurnUnexpectedError,
)
from app.llm.client import (
    LLMBudgetExhaustedError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMGateTimeoutError,
    LLMIncompleteTurnError,
    LLMProviderError,
    LLMRefusalError,
    LLMSpendLimitError,
    LLMTruncationError,
    LLMTurnTimeoutError,
)
from app.models import OpenQuestion, Project, Requirement
from app.models.interview import DiscoverySession, Message

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1")

#: The transcript page's bounds: a page is at most this many messages.
_MAX_TRANSCRIPT_PAGE = 200

#: How long the reader's net sits beyond the turn's own deadline: the
#: runner reports on every exit, so its verdict always arrives first
#: — this slack only absorbs the thread's start latency and the
#: terminal event's crossing, and keeps the whole exchange inside the
#: bridge's 300-second ceiling with the setting bounded at 290.
_READER_SLACK_SECONDS = 2.0

#: The SSE event names the server owns, and nothing else.
_TOKEN_EVENT = "token"
_END_EVENT = "message.end"
_ERROR_EVENT = "error"

#: The typed failures a client may honestly try again: connection
#: failures, the turn deadline and a gate that could not offer a seat
#: are transient. A refusal, a truncation, an incomplete reply, an
#: exhausted budget and a spend cap are not, and a provider error of
#: unknown cause is treated as not retryable — the conservative side
#: of an honest guess.
_RETRYABLE: tuple[type[LLMError], ...] = (
    LLMConnectionError, LLMTurnTimeoutError, LLMGateTimeoutError)

#: The SSE error codes the stream can name, by typed failure class. The
#: order matters where one class inherits another: the spend cap is a
#: provider error, so its row is read first. A class no row names — the
#: base ``LLMError``, which the budget check raises when it cannot read
#: the ledger — takes ``_UNMAPPED_ERROR_CODE``. Together with
#: ``turn_persistence_failed``, ``turn_failed`` and the reader's own
#: ``turn_timeout``, this is the whole set an interview client can
#: read; the interview screen (WO-15) builds on it.
_ERROR_CODES: tuple[tuple[type[LLMError], str], ...] = (
    (LLMRefusalError, "model_refused"),
    (LLMTruncationError, "model_truncated"),
    (LLMTurnTimeoutError, "turn_timeout"),
    (LLMGateTimeoutError, "gate_timeout"),
    (LLMBudgetExhaustedError, "budget_exhausted"),
    (LLMSpendLimitError, "spend_limit"),
    (LLMConfigurationError, "model_not_configured"),
    (LLMConnectionError, "provider_unreachable"),
    (LLMIncompleteTurnError, "incomplete_reply"),
    (LLMProviderError, "provider_error"),
)

#: The code for a typed failure no row names. It says the call failed
#: and no more — never ``provider_error``, which would blame a provider
#: that nothing says was called.
_UNMAPPED_ERROR_CODE = "model_call_failed"


class MessageResponse(BaseModel):
    """One transcript message."""

    id: uuid.UUID
    turn: int
    role: str
    text: str
    created_at: str


class SessionDetailResponse(BaseModel):
    """The active session with its coverage and its transcript page."""

    id: uuid.UUID
    status: str
    framework_version: str
    created_at: str
    coverage: dict[str, object]
    messages: list[MessageResponse]
    total_messages: int


class TurnRequest(BaseModel):
    """The body of one turn: the client's words, nothing else.

    The length cap is enforced against the settings' value in the
    route, not here: the cap is deployment configuration and the
    refusal carries the request's own shape (413, not a 422 naming a
    field limit the client cannot see).
    """

    model_config = ConfigDict(strict=True, extra="forbid")

    text: str = Field(min_length=1)


def _not_found() -> HTTPException:
    """Return the one indistinguishable project-not-mine refusal."""
    return HTTPException(
        status_code=404,
        detail={"code": "not_found", "message": "No such project."})


def _for_project_member(
        principal: object, project_id: uuid.UUID) -> ProjectPrincipal:
    """Admit exactly this project's members, or refuse 403/404.

    Args:
        principal: The resolved principal.
        project_id: The route's project.

    Returns:
        The project-member principal.

    Raises:
        HTTPException: 403 for a caller who is not a project member —
            an organisation member reads and never posts as the
            client; 404 for a project outside the caller's
            membership, foreign and missing alike.
    """
    if not isinstance(principal, ProjectPrincipal):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "forbidden",
                "message": "This route is for project members.",
            })
    if project_id not in principal.project_ids:
        raise _not_found()
    return principal


def ensure_turn_preconditions(
        principal: ProjectPrincipal, project_id: uuid.UUID) -> None:
    """The one gate before a turn stores anything.

    S2 adds the consent check here: a first turn without a recorded
    consent for the current privacy-notice version will be refused
    with 403 ``consent_required`` before a word is written. Today the
    gate holds the membership rule alone, which the route dependencies
    have already proven by the time this runs.

    Args:
        principal: The posting project member.
        project_id: The project whose session is posted to.
    """
    _ = (principal, project_id)  # S2's precondition arrives here


@router.post(
    "/projects/{project_id}/sessions", response_model=None, status_code=201)
def start_session(
        project_id: uuid.UUID, principal: CurrentPrincipal,
        session: RequestDB) -> object:
    """Start the project's session, or resume the one that exists.

    A paused session is resumed — its status moves back to ``active``
    through the request session, the one move the policies grant a
    project member — so a project never grows a second session
    because its first was paused. A completed session is not resumed:
    the POST starts a fresh one, which the one-active-session index
    allows.

    Args:
        project_id: The project whose session is started.
        principal: The verified principal — a project member.
        session: The request session bound to that principal.

    Returns:
        201 with the new session, or 200 with the existing one — the
        same row either way, because one open session per project is
        the database's own rule and this route's.

    Raises:
        HTTPException: 403 for an organisation member; 404 for a
            project the caller is not a member of or that does not
            exist.
    """
    member = _for_project_member(principal, project_id)
    existing = _open_session(session, project_id)
    if existing is not None:
        _resume_if_paused(session, existing)
        return _session_response(existing)
    created = _create_session(member.organisation_id, project_id)
    if created is None:
        # the create was refused: either a racing twin committed first
        # — the partial unique index — and both callers get the one
        # row, or the project itself does not exist for this caller
        winner = _open_session(session, project_id)
        if winner is None:
            raise _not_found()
        _resume_if_paused(session, winner)
        return _session_response(winner)
    return JSONResponse(status_code=201, content=_session_body(created))


def _resume_if_paused(session: Session, target: DiscoverySession) -> None:
    """Move a paused session back to active, through the caller's own pen.

    The one status change the policy matrix grants a project member,
    done here so a resumed session is active before it is handed back.
    On PostgreSQL the column-freezing trigger admits exactly this
    move; on SQLite there is no trigger and the update is plain.

    Args:
        session: The request session, already holding the row.
        target: The open session to resume.
    """
    if target.status == "paused":
        target.status = "active"
        session.flush()


def _create_session(
        organisation_id: uuid.UUID,
        project_id: uuid.UUID) -> DiscoverySession | None:
    """Create the project's session on the service path, once.

    The policy matrix grants a project member no insert on
    ``discovery_sessions``, so the row is created here — the service
    path, scoped by the organisation and project it is handed — and
    the partial unique index makes a racing second create return
    ``None`` instead of a second row. Any other refused insert (a
    project that does not exist for this organisation, say) returns
    ``None`` too; the caller re-reads and answers for the row it
    finds, which is none.

    Args:
        organisation_id: The organisation that owns the project.
        project_id: The project whose session is started.

    Returns:
        The created session, or ``None`` when the insert was refused.
    """
    from app.core.database import SessionLocal

    created = DiscoverySession(
        id=uuid.uuid4(), organisation_id=organisation_id,
        project_id=project_id, status="active",
        framework_version=framework_v1.FRAMEWORK_VERSION)
    try:
        with SessionLocal() as service:
            service.add(created)
            service.commit()
            service.refresh(created)
            service.expunge(created)
        return created
    except IntegrityError:
        logger.info(
            "session create refused: project_id=%s", project_id)
        return None


@router.get("/projects/{project_id}/session", response_model=None)
def read_session(
        project_id: uuid.UUID, principal: CurrentPrincipal,
        session: RequestDB,
        limit: int = Query(default=50, ge=1, le=_MAX_TRANSCRIPT_PAGE),
        offset: int = Query(default=0, ge=0)) -> object:
    """Return the project's open session and a transcript page.

    Project members and organisation members both read. The route
    holds the membership rule itself — a project member sees their
    own projects, an organisation member their organisation's — so
    both legs answer alike, and on PostgreSQL row-level security
    repeats the same rule behind it.

    Args:
        project_id: The project whose session is read.
        principal: The verified principal.
        session: The request session bound to that principal.
        limit: The page size, 1 to 200.
        offset: The page's offset into the transcript.

    Returns:
        The session with its status, framework version, a coverage
        summary and the transcript page, oldest first.

    Raises:
        HTTPException: 404 when the caller may not see the project or
            the project has no open session.
    """
    _check_session_read_access(principal, project_id, session)
    target = _open_session(session, project_id)
    if target is None:
        raise _not_found()

    total = session.execute(
        select(func.count()).select_from(Message).where(
            Message.session_id == target.id,
            Message.project_id == project_id)
    ).scalar_one()
    rows = session.execute(
        select(Message).where(
            Message.session_id == target.id,
            Message.project_id == project_id,
        ).order_by(
            Message.turn, Message.created_at, Message.id
        ).offset(offset).limit(limit)
    ).scalars().all()

    requirement_rows = session.execute(
        select(Requirement.area_id, Requirement.slot_id,
               Requirement.status).where(
            Requirement.project_id == project_id)
    ).all()
    question_rows = session.execute(
        select(OpenQuestion.area_id, OpenQuestion.slot_id,
               OpenQuestion.status).where(
            OpenQuestion.project_id == project_id)
    ).all()
    coverage = compute_coverage(
        framework_v1.FRAMEWORK_V1,
        (CoverageRequirement(
            area_id=row[0], slot_id=row[1],
            status=RequirementStatus(row[2]))
         for row in requirement_rows),
        (CoverageQuestion(
            area_id=row[0], slot_id=row[1],
            status=QuestionStatus(row[2]))
         for row in question_rows),
    )
    return SessionDetailResponse(
        id=target.id, status=target.status,
        framework_version=target.framework_version,
        created_at=target.created_at.isoformat(),
        coverage={
            "framework_version": coverage.framework_version,
            "missing_essential_slots": list(
                coverage.missing_essential_slots),
            "areas": [
                {"area_id": area.area_id, "state": str(area.state)}
                for area in coverage.area_states
            ],
        },
        messages=[
            MessageResponse(
                id=row.id, turn=row.turn, role=row.role, text=row.text,
                created_at=row.created_at.isoformat())
            for row in rows
        ],
        total_messages=total,
    )


@router.post("/projects/{project_id}/session/turns", response_model=None)
def post_turn(
        project_id: uuid.UUID, payload: TurnRequest,
        principal: CurrentPrincipal, session: RequestDB,
        request: Request) -> object:
    """Post one turn: store the client's words, then stream the reply.

    The fixed sequence: the limits and the preconditions, the client's
    message stored and committed, the plan computed with the coverage
    engine, the project moved to ``in_progress`` on its first stored
    turn — and then the streamed reply, whose runner thread owns
    everything from the provider call onward. The request session's
    last transaction closed before the planning read, so no
    transaction is open while the provider streams.

    Args:
        project_id: The project whose session is posted to.
        payload: The client's words.
        principal: The verified principal — a project member.
        session: The request session bound to that principal.
        request: The inbound request, for the disconnect checks.

    Returns:
        A ``text/event-stream`` response: ``token`` events as the
        provider yields them, heartbeat comments while it is slow, one
        ``message.end`` when the turn completed, one ``error`` with a
        retryable flag when it did not.

    Raises:
        HTTPException: 403 for an organisation member; 404 for a
            project outside the caller's membership or a project with
            no active session; 413 for a message over the length cap;
            409 when the session is at its message count or the turn
            was already posted; 429 with ``Retry-After`` when the
            user's turn budget is spent; 503 when the limiter cannot
            run.
    """
    member = _for_project_member(principal, project_id)
    settings = get_settings()

    # --- the limits, before anything is stored ----------------------
    if len(payload.text) > settings.interview_message_max_length:
        raise HTTPException(
            status_code=413,
            detail={
                "code": "payload_too_large",
                "message": "The message is longer than the cap allows.",
            })
    try:
        decision = enforce_turn_rate_limits(
            user_id=member.user_id, settings=settings)
    except RateLimiterUnavailable as error:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "service_unavailable",
                "message": "The turn limiter is temporarily unavailable.",
            }) from error
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "too_many_requests",
                "message": "Too many turns; wait and try again.",
            },
            headers={"Retry-After": str(decision.retry_after)})

    # --- the session, and the turn's number under the row lock ------
    open_row = _open_session(session, project_id)
    if open_row is None:
        raise _not_found()
    _resume_if_paused(session, open_row)
    locked = session.execute(
        select(DiscoverySession).where(
            DiscoverySession.id == open_row.id
        ).with_for_update()
    ).scalar_one()
    existing_count = session.execute(
        select(func.count()).select_from(Message).where(
            Message.session_id == locked.id)
    ).scalar_one()
    if existing_count + 2 > settings.interview_max_messages_per_session:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "message_limit_reached",
                "message": "This session holds all the messages it may.",
            })
    previous_max = session.execute(
        select(func.max(Message.turn)).where(
            Message.session_id == locked.id)
    ).scalar_one()
    turn = (previous_max or 0) + 1

    # --- S2's precondition place: nothing is stored before this ------
    ensure_turn_preconditions(member, project_id)

    client_message = Message(
        id=uuid.uuid4(), organisation_id=member.organisation_id,
        project_id=project_id, session_id=locked.id, turn=turn,
        role="client", sender_user_id=member.user_id, text=payload.text)
    session.add(client_message)
    try:
        session.flush()
    except IntegrityError as error:
        # a racing twin stored this turn's client message first: one
        # transcript, one turn number — the twin wins, this caller
        # hears the conflict
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "turn_conflict",
                "message": "This turn was already posted.",
            }) from error
    # durable before the stream starts and before the planning read:
    # the client's words survive anything the turn does next
    session.commit()

    turn_engine.mark_project_in_progress(
        member.organisation_id, project_id)

    # --- the server's half: plan with the coverage engine ------------
    plan = turn_engine.plan_reply(
        member.organisation_id, project_id, locked.id,
        previous_turn=turn - 1)

    return StreamingResponse(
        _event_stream(
            request=request,
            organisation_id=member.organisation_id,
            project_id=project_id,
            session_id=locked.id,
            turn=turn,
            plan=plan,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def _event_stream(
        *, request: Request, organisation_id: uuid.UUID,
        project_id: uuid.UUID, session_id: uuid.UUID, turn: int,
        plan: turn_engine.ReplyPlan,
) -> AsyncIterator[str]:
    """Yield one turn's server-sent events as the turn runs.

    The runner thread owns the provider call, the persistence and the
    job; this generator owns what the client sees. Runner events cross
    to the loop through ``call_soon_threadsafe`` — an asyncio queue is
    not thread-safe — and the wait between them is bounded by the
    heartbeat interval and the time left to the deadline alike, so a
    provider that yields nothing still looks alive and a runner that
    cannot report is answered at the deadline, not a heartbeat later.

    One clock ends the turn: the runner delivers exactly one terminal
    event on every exit, so its verdict is the only one that matters
    while it is inside its deadline — this reader's net sits a fixed
    slack beyond the deadline and only fires for a runner that never
    reported at all, which the runner's own structure rules out. The
    slack keeps the whole exchange inside the bridge's ceiling: the
    setting is bounded at 290 s and the slack is two.

    Args:
        request: The inbound request, for the disconnect checks.
        organisation_id: The organisation whose project is answered.
        project_id: The project whose session is answered.
        session_id: The session the turn belongs to.
        turn: The turn's number.
        plan: The rendered plan the model phrases.

    Yields:
        SSE frames: heartbeat comments, ``token``, ``message.end`` and
        ``error`` events — the server's three names and nothing else.
    """
    settings = get_settings()
    loop = asyncio.get_running_loop()
    started = loop.time()
    hard_deadline = (
        started + settings.interview_turn_timeout_seconds
        + _READER_SLACK_SECONDS)
    events: asyncio.Queue[turn_engine.TurnEvent] = asyncio.Queue()

    def sink(item: turn_engine.TurnEvent) -> None:
        """Carry one runner event to the loop, thread-safely.

        A closed loop means the reader is gone — the response ended,
        the test client's portal shut, the process is stopping. The
        turn finishes regardless: the runner's persistence and job
        offer never depended on the sink, only the streaming did.
        """
        try:
            loop.call_soon_threadsafe(events.put_nowait, item)
        except RuntimeError:
            logger.info(
                "the turn's reader is gone; the turn finishes without"
                " it")

    threading.Thread(
        target=turn_engine.run_turn_reply,
        kwargs={
            "organisation_id": organisation_id,
            "project_id": project_id,
            "session_id": session_id,
            "turn": turn,
            "prompt": plan.rendered_prompt,
            "prompt_version": plan.prompt_version,
            "targeted_slots": plan.targeted_slots,
            "deadline_seconds": settings.interview_turn_timeout_seconds,
            "sink": sink,
        },
        name=f"turn-{session_id}-{turn}", daemon=True,
    ).start()

    heartbeat = settings.interview_heartbeat_seconds
    while True:
        # every wait is bounded by both the heartbeat and the time
        # left, so the deadline itself is never rounded up to a
        # heartbeat
        remaining = hard_deadline - loop.time()
        if remaining <= 0:
            yield _error_frame(LLMTurnTimeoutError(
                "the streamed reply outlived the turn's deadline"))
            return
        try:
            item = await asyncio.wait_for(
                events.get(), timeout=min(heartbeat, remaining))
        except TimeoutError:
            if await request.is_disconnected():
                # the client is gone; the runner finishes without us
                return
            yield ": keep-alive\n\n"
            continue
        kind, value = item
        if kind == "token":
            assert isinstance(value, str)
            yield _token_frame(value)
            continue
        # the verdict arrives after the runner stored and offered, so
        # the state these events name is the committed one
        if kind == "result":
            assert isinstance(value, TurnReply)
            yield _end_frame(value, turn)
            return
        assert isinstance(
            value, (LLMError, TurnPersistenceError, TurnUnexpectedError))
        yield _error_frame(value)
        return


def _token_frame(piece: str) -> str:
    """Return one token event's frame.

    The text travels JSON-encoded inside the data field, so a token
    carrying a line break, the text ``event: error``, ``data:`` or a
    comment marker stays one data line: it cannot forge an event or a
    heartbeat.
    """
    return (f"event: {_TOKEN_EVENT}\n"
            f"data: {json.dumps({'text': piece})}\n\n")


def _end_frame(reply: TurnReply, turn: int) -> str:
    """Return the message.end event's frame."""
    payload = {
        "message_id": str(reply.message_id),
        "turn": turn,
        "stop_reason": reply.result.stop_reason,
    }
    return f"event: {_END_EVENT}\ndata: {json.dumps(payload)}\n\n"


def _error_frame(
        error: LLMError | TurnPersistenceError | TurnUnexpectedError,
) -> str:
    """Return one error event's frame, with the code and the retryable flag.

    A failure that is not the model's — the reply completed but its
    one write failed, or the turn failed in a way no typed outcome
    names — is its own code and never retryable: waiting cannot repair
    it, and re-posting is a new turn either way. A typed failure of the
    model call takes its row's code, and a class no row names takes
    ``model_call_failed``; the flag is true only for the failures that
    pass with time — a connection that could not be made, the turn's
    deadline, a gate that offered no seat. A misdeployment is its own
    code, ``model_not_configured``, and never retryable: no provider
    was called.
    """
    if isinstance(error, TurnPersistenceError):
        code = "turn_persistence_failed"
        retryable = False
    elif isinstance(error, TurnUnexpectedError):
        code = "turn_failed"
        retryable = False
    else:
        code = _UNMAPPED_ERROR_CODE
        for klass, name in _ERROR_CODES:
            if isinstance(error, klass):
                code = name
                break
        retryable = isinstance(error, _RETRYABLE)
    return (f"event: {_ERROR_EVENT}\n"
            f"data: {json.dumps({'code': code, 'retryable': retryable})}\n\n")


def _open_session(
        session: Session, project_id: uuid.UUID) -> DiscoverySession | None:
    """Return the project's open session, as the caller may see it.

    Open means not completed: an ``active`` session, or a ``paused``
    one — which the caller resumes rather than replaces, so a pause
    never orphans a transcript. A completed session is history; a
    fresh POST starts a new one. Under row-level security a project
    member sees their project's row, an organisation member their
    organisation's, and anyone else nothing — which is this function
    returning ``None``.
    """
    return session.scalars(
        select(DiscoverySession).where(
            DiscoverySession.project_id == project_id,
            DiscoverySession.status != "completed",
        ).order_by(DiscoverySession.created_at.desc())
    ).first()


def _check_session_read_access(
        principal: CurrentPrincipal, project_id: uuid.UUID,
        session: Session) -> None:
    """Hold the read rule on both legs, route-level.

    On SQLite there is no row-level security, so the route itself
    applies what the policies apply on PostgreSQL: a project member
    reads their own projects, an organisation member their
    organisation's — read through the project row, because the route
    holds only the project's id — and anything else is the one
    indistinguishable 404.

    Args:
        principal: The verified principal.
        project_id: The project whose session is read.
        session: The request session bound to that principal.

    Raises:
        HTTPException: 404 for a project the caller may not read.
    """
    from app.auth.principals import OrgPrincipal

    if isinstance(principal, OrgPrincipal):
        owner = session.scalars(
            select(Project.organisation_id).where(
                Project.id == project_id)
        ).first()
        if owner != principal.organisation_id:
            raise _not_found()
        return
    _for_project_member(principal, project_id)


def _session_body(session: DiscoverySession) -> dict[str, object]:
    """Render one session row as the response body."""
    return {
        "id": str(session.id),
        "status": session.status,
        "framework_version": session.framework_version,
        "created_at": session.created_at.isoformat(),
    }


def _session_response(session: DiscoverySession) -> JSONResponse:
    """Return one session row as a 200 response."""
    return JSONResponse(status_code=200, content=_session_body(session))
