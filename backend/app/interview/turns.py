"""The interview turn engine: load, plan, stream, persist (WO-14 S1).

This module owns everything between the route and the model door:

* :func:`load_turn` — the loader the extraction handler's seam imports
  at run time (``app.jobs.handlers.extract_turn`` names this module's
  path). It reads exactly one turn's messages, of the organisation and
  project it is handed, oldest first, and hands back the frozen
  :class:`~app.discovery.extraction.turn.TurnInput` whose caps are the
  seam's own (AC-9).
* :func:`plan_reply` — the server's half of a turn: the coverage
  snapshot, the open findings, the previous turn's targeted slots and
  the planner's frozen agenda, rendered into the committed reply
  prompt with a bounded window of the transcript. The planner decides
  what to ask; the model only phrases it (``ARCHITECTURE.md`` §5).
* :func:`run_turn_reply` — the streamed half: one call through the
  streamed door, the reply's pieces handed to a sink as the provider
  yields them, and — when the stream completed — the assistant message
  and its extraction job committed in one transaction, with exactly one
  terminal event on every exit. Both rows exist or neither does, and no
  worker can claim the job before the message is visible: there is no
  gap between the two writes for a worker or a death to fall into. A
  failed model call, typed or not, and a failed write are each logged
  once — the error's class and the ids alone — and are their own typed,
  non-retryable outcomes.
* :func:`mark_project_in_progress` — the one legal status move a first
  stored client message makes (``invited`` to ``in_progress``, through
  the closed table), on the service path because a project member
  cannot write a ``projects`` row.

Every database read and write here runs on the service path —
``SessionLocal``, the deployment's bypassing login role — scoped by
the organisation and project it is handed, in short transactions that
close before and after the provider streams: no transaction is open
while the model runs (``ARCHITECTURE.md`` §8, AC-2).
"""

from __future__ import annotations

import json
import logging
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Update, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.discovery.coverage import (
    CoverageQuestion,
    CoverageRequirement,
    QuestionStatus,
    compute_coverage,
)
from app.discovery.extraction.turn import TurnInput, TurnMessage
from app.discovery.framework import v1 as framework_v1
from app.discovery.planner import PlannerFinding, TurnPlan, plan_next
from app.discovery.statuses import RequirementStatus
from app.interview.prompt import (
    INTERVIEW_LANGUAGE,
    render_interview_reply_prompt,
)
from app.jobs import queue
from app.jobs.handlers.extract_turn import (
    EXTRACT_TURN_KIND,
    TurnJobPayload,
)
from app.llm.client import LLMError, LLMResult
from app.llm.purposes import Purpose
from app.llm.streaming import stream_call
from app.models import Finding, OpenQuestion, Project, Requirement
from app.models.interview import DiscoverySession, Message
from app.projects.statuses import transition_allowed

logger = logging.getLogger(__name__)

#: The version of the reply template this module renders, as the
#: committed manifest keys it: the template file's stem.
INTERVIEW_REPLY_PROMPT_VERSION = "interview_reply_v1"

#: The framework releases this build can compute coverage against.
_KNOWN_FRAMEWORKS = {
    framework_v1.FRAMEWORK_VERSION: framework_v1.FRAMEWORK_V1,
}

#: The ``app`` package's own directory — a frame of this application's
#: code is exactly one whose file lies under it. The place is prefixed
#: with ``app/`` so it reads ``app/llm/streaming.py``: the application's
#: code, never a test, a library or a deployment directory.
_APP_ROOT = Path(__file__).resolve().parents[1]


def _raised_in(error: BaseException) -> str:
    """Return where *error* was raised, in this application's code.

    The innermost frame of the traceback whose file lies in this
    application's package — not the frame the exception was raised in,
    when libraries sit under it: an SDK's frames name the SDK, and what
    an operator needs is the last line of this application's code that
    ran before them. The path is relative to the package, so no
    deployment directory is named; nothing of the frame's locals, its
    arguments or the exception's message is read.

    Args:
        error: The exception that escaped the model call.

    Returns:
        ``"<file>:<line> in <function>"``, or ``"unknown"`` when no
        frame of this application is on the traceback.
    """
    for frame in reversed(traceback.extract_tb(error.__traceback__)):
        file = Path(frame.filename).resolve()
        if file.is_relative_to(_APP_ROOT):
            return (f"app/{file.relative_to(_APP_ROOT)}:{frame.lineno}"
                    f" in {frame.name}")
    return "unknown"


#: What a turn's runner reports to its sink: a token piece, the final
#: result, or the typed failure the door raised.
TurnEvent = tuple[str, object]


@dataclass(frozen=True)
class TurnReply:
    """One completed turn's stored reply.

    Attributes:
        result: The door's validated result; its text is the reply.
        message_id: The stored assistant message's id.
    """

    result: LLMResult
    message_id: uuid.UUID


@dataclass(frozen=True)
class ReplyPlan:
    """One turn's server half, rendered and ready to phrase.

    Attributes:
        rendered_prompt: The committed template with every section
            substituted; what the model call carries.
        prompt_version: The template's version, for the ledger row.
        targeted_slots: The slots the planner targeted this turn —
            what the assistant message records and the next turn's
            ``recent_slots`` reads.
        plan: The planner's frozen agenda, for the record.
    """

    rendered_prompt: str
    prompt_version: str
    targeted_slots: tuple[str, ...]
    plan: TurnPlan


def load_turn(
        organisation_id: uuid.UUID,
        project_id: uuid.UUID,
        payload: dict[str, object] | None,
) -> TurnInput:
    """Load one turn through the seam, scoped by organisation and project.

    Reads exactly the messages of the one turn the payload names, of
    that organisation's project and that session, oldest first, and
    returns the frozen :class:`TurnInput` — whose own caps refuse a
    corrupted transcript typed, so an oversized turn is a typed error
    the job parks dead, never a truncated prompt (AC-9).

    Args:
        organisation_id: The organisation whose project is asked for.
        project_id: The project whose session is asked for.
        payload: The job's payload — the session id and the turn
            number, validated here as the handler validates them.

    Returns:
        The typed turn, oldest message first.

    Raises:
        pydantic.ValidationError: The payload is not the contract, or
            the turn holds no messages — the seam never hands the
            handler a half-built input.
        ValueError: The session the payload names does not exist for
            this organisation and project.
    """
    typed = TurnJobPayload.model_validate(payload)
    session_id = uuid.UUID(typed.session_id)
    with SessionLocal() as session:
        framework_version = session.scalars(
            select(DiscoverySession.framework_version).where(
                DiscoverySession.organisation_id == organisation_id,
                DiscoverySession.project_id == project_id,
                DiscoverySession.id == session_id,
            )
        ).first()
        if framework_version is None:
            raise ValueError(
                "no discovery session for the organisation and"
                " project this job was offered under"
            )
        rows = session.execute(
            select(Message.id, Message.role, Message.text).where(
                Message.organisation_id == organisation_id,
                Message.project_id == project_id,
                Message.session_id == session_id,
                Message.turn == typed.turn,
            ).order_by(Message.turn, Message.created_at, Message.id)
        ).all()
    # an empty turn fails TurnInput's own minimum: the seam refuses it
    # typed, and the queue parks the job dead with the class alone
    return TurnInput(
        session_id=typed.session_id,
        framework_version=framework_version,
        messages=tuple(
            TurnMessage(id=str(row[0]), role=row[1], text=row[2])
            for row in rows),
    )


def plan_reply(
        organisation_id: uuid.UUID,
        project_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        previous_turn: int,
) -> ReplyPlan:
    """Plan one turn's reply: the server's half, rendered.

    One service-path transaction reads everything the planner needs —
    the project's requirements and open questions for the coverage
    snapshot, its open findings, and the slots the previous turn's
    assistant message targeted — and closes before the model is ever
    called. The transcript window is bounded by the setting, so a long
    interview cannot grow the prompt without limit.

    Args:
        organisation_id: The organisation whose project is planned for.
        project_id: The project whose session is planned for.
        session_id: The session the turn belongs to.
        previous_turn: The turn whose targeted slots the two-turn rule
            reads; 0 on the first turn.

    Returns:
        The rendered plan: the prompt, its version, the targeted slots
        and the frozen agenda.
    """
    settings = get_settings()
    with SessionLocal() as session:
        session_row = session.scalars(
            select(DiscoverySession).where(
                DiscoverySession.organisation_id == organisation_id,
                DiscoverySession.project_id == project_id,
                DiscoverySession.id == session_id,
            )
        ).one()
        framework = _KNOWN_FRAMEWORKS[session_row.framework_version]
        requirement_rows = session.execute(
            select(Requirement.area_id, Requirement.slot_id,
                   Requirement.status).where(
                Requirement.organisation_id == organisation_id,
                Requirement.project_id == project_id)
        ).all()
        question_rows = session.execute(
            select(OpenQuestion.area_id, OpenQuestion.slot_id,
                   OpenQuestion.status).where(
                OpenQuestion.organisation_id == organisation_id,
                OpenQuestion.project_id == project_id)
        ).all()
        finding_rows = session.execute(
            select(Finding.id, Finding.finding_type, Finding.status,
                   Finding.slot_id).where(
                Finding.organisation_id == organisation_id,
                Finding.project_id == project_id,
                Finding.status == "open",
            )
        ).all()
        recent_slots: tuple[str, ...] = ()
        if previous_turn >= 1:
            targeted = session.scalars(
                select(Message.targeted_slots).where(
                    Message.organisation_id == organisation_id,
                    Message.project_id == project_id,
                    Message.session_id == session_id,
                    Message.turn == previous_turn,
                    Message.role == "assistant",
                )
            ).first()
            if targeted:
                loaded = json.loads(targeted)
                recent_slots = tuple(str(slot) for slot in loaded)
        window = settings.interview_transcript_window_messages
        transcript_rows = session.execute(
            select(Message.role, Message.text).where(
                Message.organisation_id == organisation_id,
                Message.project_id == project_id,
                Message.session_id == session_id,
            ).order_by(
                Message.turn.desc(), Message.created_at.desc(),
                Message.id.desc(),
            ).limit(window)
        ).all()
        session.rollback()

    coverage = compute_coverage(
        framework,
        (CoverageRequirement(
            area_id=row[0], slot_id=row[1],
            status=RequirementStatus(row[2]))
         for row in requirement_rows),
        (CoverageQuestion(
            area_id=row[0], slot_id=row[1],
            status=QuestionStatus(row[2]))
         for row in question_rows),
    )
    findings = tuple(
        PlannerFinding(
            finding_id=str(row[0]), finding_type=row[1],
            status=row[2], slot_id=row[3])
        for row in finding_rows
    )
    plan = plan_next(coverage, recent_slots, findings)
    prompt = render_interview_reply_prompt(
        _template_text(),
        language=INTERVIEW_LANGUAGE,
        plan=plan,
        coverage=coverage,
        transcript=tuple((row[0], row[1]) for row in reversed(
            list(transcript_rows))),
    )
    return ReplyPlan(
        rendered_prompt=prompt,
        prompt_version=INTERVIEW_REPLY_PROMPT_VERSION,
        targeted_slots=plan.slots_to_address,
        plan=plan,
    )


class TurnPersistenceError(RuntimeError):
    """A completed reply could not be persisted (WO-14 round 1).

    The model finished and the one write after it failed: the assistant
    message's insert, the extraction job's, or the commit that would
    have made both durable. They are one transaction, so nothing of the
    reply is stored — no assistant message and no job. Not the model's
    failure, never retryable by waiting, and always paired with a log
    line that carries the error's class and the ids only, never content.
    """


class TurnUnexpectedError(RuntimeError):
    """The turn failed in a way no typed outcome names (WO-14 round 2).

    The door call raised something that is not one of the model's
    typed failures — an unmapped provider-SDK exception, a programming
    error. Nothing was stored, so a retry costs nothing but hope, but
    the failure is still not the model's and is never reported as
    retryable: the client sees its own non-retryable code and the log
    line carries the error's class, the ids and the place in this
    application's code where it was raised — never its message.
    """


def run_turn_reply(
        *,
        organisation_id: uuid.UUID,
        project_id: uuid.UUID,
        session_id: uuid.UUID,
        turn: int,
        prompt: str,
        prompt_version: str,
        targeted_slots: tuple[str, ...],
        deadline_seconds: float,
        sink: Callable[[TurnEvent], None],
) -> None:
    """Run one turn's streamed reply and persist what it produced.

    The provider streams through the door; every text piece crosses
    the sink as it arrives. **Every exit delivers exactly one terminal
    event** — the model's typed failure, an unexpected failure, a
    persistence failure, or the result — so a reader never waits on a
    runner that has already died. When the door raised a typed failure
    — a refusal of the door before the provider was called, or the
    provider's own failure — nothing is stored and the sink hears the
    error: no partial assistant message exists. When it raised anything
    else — an unmapped provider exception, a programming error — the
    sink hears the non-retryable :class:`TurnUnexpectedError` and
    nothing is stored either.

    Each failed model call is logged once, with the error's class, the
    session id and the turn and nothing else: the exception's message
    can carry what a client wrote or what the provider said, and a
    traceback would carry the message. A typed failure is a WARNING. An
    untyped failure is an ERROR that also names where it was raised —
    the file and function of the innermost frame of this application's
    code — because a failure no typed outcome names is repaired by
    mapping it, and the place is where the mapping is missing.

    When the stream completed, the assistant message and its
    extraction job are committed in **one transaction**
    (:func:`_commit_reply_and_job`): both rows exist or neither does,
    and a worker can never claim the job before the message is visible.
    The client's message was committed by the route before the provider
    was called. A failed write — either row's insert, the flush or the
    commit — stores nothing of the reply and is the non-retryable
    :class:`TurnPersistenceError`, logged with the error's class and
    the ids alone: a driver error's text carries the statement and its
    parameters, the reply's text among them. The gate's seat is free by
    then — the door released it before it returned. Either way the
    runner finishes on its own; a client who stopped reading changes
    nothing here.

    Args:
        organisation_id: The organisation whose project is answered.
        project_id: The project whose session is answered.
        session_id: The session the turn belongs to.
        turn: The turn's number.
        prompt: The rendered reply prompt.
        prompt_version: The prompt's version, for the ledger row.
        targeted_slots: The slots the planner targeted this turn,
            recorded on the assistant message.
        deadline_seconds: The wall-clock budget for the stream.
        sink: Called with ``("token", piece)``, then exactly one of
            ``("result", TurnReply)``, ``("error", LLMError)``,
            ``("error", TurnUnexpectedError)`` or
            ``("error", TurnPersistenceError)``.
    """
    try:
        result = stream_call(
            organisation_id, Purpose.INTERVIEW_REPLY, prompt,
            prompt_version=prompt_version,
            on_text=lambda piece: sink(("token", piece)),
            deadline_seconds=deadline_seconds,
            project_id=project_id,
        )
    except LLMError as error:
        # a refusal of the door or a failure of the provider, typed: one
        # line with the class and the ids. Never the message and never a
        # traceback — either can carry what a client wrote or what the
        # provider said
        logger.warning(
            "the turn's model call failed: session_id=%s turn=%d"
            " error=%s",
            session_id, turn, type(error).__name__)
        sink(("error", error))
        return
    except Exception as error:
        # not one of the typed failures: where it was raised in this
        # application's code is what tells an operator what is missing
        logger.error(
            "the turn's model call failed untyped: session_id=%s"
            " turn=%d error=%s at=%s",
            session_id, turn, type(error).__name__, _raised_in(error))
        sink(("error", TurnUnexpectedError(
            "the turn failed in a way no typed outcome names")))
        return

    # the door has returned and released its seat: nothing below holds
    # one, and no model call happens while the write's transaction is open
    try:
        message_id = _commit_reply_and_job(
            organisation_id=organisation_id, project_id=project_id,
            session_id=session_id, turn=turn, result=result,
            targeted_slots=targeted_slots)
    except Exception as error:
        # a driver error's text carries the statement and its
        # parameters — the reply's text among them — so the class alone
        # is logged
        logger.error(
            "turn reply could not be stored: session_id=%s turn=%d"
            " error=%s",
            session_id, turn, type(error).__name__)
        sink(("error", TurnPersistenceError(
            "the reply completed but could not be stored")))
        return
    sink(("result", TurnReply(result=result, message_id=message_id)))


def mark_project_in_progress(
        organisation_id: uuid.UUID, project_id: uuid.UUID) -> None:
    """Move a project to ``in_progress`` when the closed table allows it.

    Called when a turn's client message is the first thing stored for
    a project's session — the moment the discovery actually began. The
    move goes through :func:`app.projects.statuses.transition_allowed`
    and simply does not happen when the project's status admits no
    such edge (``draft``, or already past it): idempotent by the table
    it reads. The service path, because a project member cannot write
    a ``projects`` row and this is not their write to make.

    Args:
        organisation_id: The organisation that owns the project.
        project_id: The project whose status may move.
    """
    with SessionLocal() as session:
        current = session.scalars(select(Project.status).where(
            Project.organisation_id == organisation_id,
            Project.id == project_id,
        )).first()
        if current is None or not transition_allowed(
                current, "in_progress"):
            return
        session.execute(
            _project_status_update(organisation_id, project_id))
        session.commit()
        logger.info(
            "project moved to in_progress by its first stored turn:"
            " project_id=%s", project_id)


def _project_status_update(
        organisation_id: uuid.UUID, project_id: uuid.UUID) -> Update:
    """Return the one-row status update statement."""
    from sqlalchemy import update

    return update(Project).where(
        Project.organisation_id == organisation_id,
        Project.id == project_id,
    ).values(status="in_progress")


def _commit_reply_and_job(
        *, organisation_id: uuid.UUID, project_id: uuid.UUID,
        session_id: uuid.UUID, turn: int, result: LLMResult,
        targeted_slots: tuple[str, ...]) -> uuid.UUID:
    """Commit the assistant message and its extraction job as one write.

    One service-path session, one transaction, framed the way the
    SQLAlchemy Session documentation frames a commit: the reply's row is
    written and flushed, the job's row is offered into the same
    transaction, and the block commits — or, when anything inside it
    fails, rolls the whole transaction back before the failure
    propagates. So both rows exist or neither does, and no worker can
    claim the job before the message is visible to every reader; there
    is no second write for a death to fall between. The reply's row goes
    first on purpose: when the job's insert is refused, the refusal is
    then seen to undo a row the database had already taken.

    No model call happens while the transaction is open. The door has
    returned, and its seat is free, before this is called; the
    transaction is the last thing the turn does.

    Args:
        organisation_id: The organisation whose project is answered.
        project_id: The project whose session is answered.
        session_id: The session the turn belongs to.
        turn: The turn's number.
        result: The door's validated result; its text is the reply.
        targeted_slots: The planner's slots for this turn, recorded as
            the next turn's ``recent_slots`` input.

    Returns:
        The stored message's id.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: The write failed — a refused
            insert, the flush or the commit — and nothing is stored. The
            error's message carries the statement and its parameters,
            the reply's text among them: log its class, never its text.
    """
    message_id = uuid.uuid4()
    with SessionLocal() as session, session.begin():
        _store_assistant_reply(
            session, message_id=message_id,
            organisation_id=organisation_id, project_id=project_id,
            session_id=session_id, turn=turn, result=result,
            targeted_slots=targeted_slots)
        _offer_extraction_job(
            session, organisation_id=organisation_id,
            project_id=project_id, session_id=session_id, turn=turn)
    return message_id


def _store_assistant_reply(
        session: Session, *, message_id: uuid.UUID,
        organisation_id: uuid.UUID, project_id: uuid.UUID,
        session_id: uuid.UUID, turn: int, result: LLMResult,
        targeted_slots: tuple[str, ...]) -> None:
    """Write the assistant message of one completed turn into *session*.

    The row is flushed — its insert is sent — before this returns, so a
    refusal of the reply's own row surfaces here, inside the caller's
    transaction, and not at the caller's commit. Nothing is committed
    here: the caller's transaction decides.

    Args:
        session: The caller's session, its transaction open.
        message_id: The id the stored message takes.
        organisation_id: The organisation whose project is answered.
        project_id: The project whose session is answered.
        session_id: The session the turn belongs to.
        turn: The turn's number.
        result: The door's validated result; its text is the reply.
        targeted_slots: The planner's slots for this turn, recorded as
            the next turn's ``recent_slots`` input.
    """
    assert result.text is not None  # the door's structural guard held
    session.add(Message(
        id=message_id, organisation_id=organisation_id,
        project_id=project_id, session_id=session_id, turn=turn,
        role="assistant", sender_user_id=None, text=result.text,
        targeted_slots=json.dumps(list(targeted_slots))))
    session.flush()


def _offer_extraction_job(
        session: Session, *, organisation_id: uuid.UUID,
        project_id: uuid.UUID, session_id: uuid.UUID, turn: int) -> None:
    """Offer the turn's extraction job into *session*'s transaction.

    The offer joins the caller's transaction: it writes the job's row
    there, flushed, and commits nothing. A refused insert raises from
    here and is the caller's to handle — the caller's rollback takes the
    reply's row with it.

    Args:
        session: The caller's session, its transaction open.
        organisation_id: The organisation that owns the turn.
        project_id: The project the turn belongs to.
        session_id: The session the turn belongs to.
        turn: The turn's number, 1 or greater.
    """
    queue.offer(
        kind=EXTRACT_TURN_KIND,
        job_key=f"turn:{session_id}:{turn}",
        organisation_id=organisation_id,
        project_id=project_id,
        payload={"session_id": str(session_id), "turn": turn},
        session=session,
    )


def _template_text() -> str:
    """Read the committed reply template's text.

    Returns:
        The template's text, verbatim.

    Raises:
        FileNotFoundError: When the pinned template is missing — the
            manifest names it, so its absence is a packaging error.
    """
    directory = Path(__file__).resolve().parents[1] / "llm" / "prompts"
    return (directory / f"{INTERVIEW_REPLY_PROMPT_VERSION}.md").read_text(
        encoding="utf-8")
