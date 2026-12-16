"""The turn-extraction handler: one turn, one call, one transaction per phase.

(WO-13 S2, AC-3 to AC-7.) After each interview turn this handler asks the model what the turn
shows — candidates, updates, contradictions, clarifications — and then
decides everything on the server, through the pure rules of
:mod:`app.discovery.extraction`. Its own work is sessions, the model
call and writes, in this order:

1. **Read and commit.** One service-path session reads the project's
   existing requirements and closes; the turn itself is read through
   the typed seam (:func:`load_turn_input`), whose loader WO-14
   implements in ``backend/app/interview/turns.py`` and which the
   handler imports at run time — no start-up step in any process that
   drains.
2. **Call.** One :func:`~app.llm.calls.make_call` for the
   ``extraction`` purpose, outside any open transaction (AC-7): the
   prompt wraps what the client said in explicit untrusted-data
   delimiters, and the purpose's pinned schema makes the answer
   structured output, validated by the provider before it returns. A
   typed failure propagates: the queue retries with back-off and
   parks the job dead with the error's class alone. Nothing is
   mapped, nothing swallowed.
3. **Plan.** The pure rules validate every item against the source
   and assign every status; nothing the model returns reaches a table
   unvalidated.
4. **Write.** One service-path transaction writes everything of the
   turn, every statement scoped by the organisation and project on
   the job (AC-6), every write idempotent by its stable identity
   (AC-5): a requirement exists for this turn and slot or it does
   not, a finding exists under its key or it does not, a question
   exists for this turn and slot or it does not, and an evidence row
   exists for its requirement, message and quote or it does not. A
   re-run writes nothing new.

Logs carry counts and classes only: no message, quote, statement or
question ever reaches a log line (invariant 8).
"""

from __future__ import annotations

import importlib
import logging
import uuid
from pathlib import Path

import pydantic
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.discovery.extraction.prompt import (
    ExistingRequirement,
    render_extraction_prompt,
)
from app.discovery.extraction.rules import PlannedEvidence, plan_extraction
from app.discovery.extraction.schema import ExtractionOutput
from app.discovery.extraction.turn import TurnInput
from app.discovery.framework import v1 as framework_v1
from app.discovery.statuses import (
    ActorKind,
    RequirementStatus,
    assert_transition,
)
from app.jobs import registry
from app.jobs.queue import ClaimedJob
from app.llm.calls import make_call
from app.llm.purposes import Purpose
from app.models import (
    Finding,
    FindingRequirement,
    OpenQuestion,
    Requirement,
    RequirementEvidence,
)

logger = logging.getLogger(__name__)

#: The registered kind this module owns (ARCHITECTURE.md §8).
EXTRACT_TURN_KIND = "extract.turn"

#: The attempt budget: one try plus four retries. The failures this
#: kind expects — a provider timeout, a connection blip, a malformed
#: answer after the call layer's own retries — are transient; a
#: permanent one is parked dead for the admin well inside the lease's
#: horizon.
EXTRACT_TURN_MAX_ATTEMPTS = 5

#: The version of the prompt template this handler renders, as the
#: committed manifest keys it: the template file's stem.
EXTRACTION_PROMPT_VERSION = "extraction_v1"

#: The module path WO-14's turn loader lives at. Imported at run
#: time, when a job runs, so every process that drains holds the seam
#: with no start-up step: the API thread, the foreground worker and a
#: test's ``drain_once`` alike.
TURN_LOADER_MODULE = "app.interview.turns"

#: The framework releases this build can validate slots against.
_KNOWN_FRAMEWORKS = {framework_v1.FRAMEWORK_VERSION: framework_v1.FRAMEWORK_V1}


class TurnJobPayload(pydantic.BaseModel):
    """The job payload contract: what WO-14 offers with the job.

    Attributes:
        session_id: The discovery session the turn belongs to, as its
            canonical id string.
        turn: The turn's number, 1 or greater.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    session_id: str = pydantic.Field(min_length=1, max_length=64)
    turn: int = pydantic.Field(ge=1, le=1_000_000)


def load_turn_input(
        organisation_id: uuid.UUID,
        project_id: uuid.UUID,
        payload: dict[str, object] | None,
) -> TurnInput:
    """Load one turn through the seam, scoped by organisation and project.

    The loader is WO-14's: ``load_turn`` in ``app.interview.turns``,
    taking the organisation, the project and the job's payload and
    returning a :class:`~app.discovery.extraction.turn.TurnInput`
    already scoped by that organisation and project. Until WO-14
    lands, the module does not exist and this raises
    ``ModuleNotFoundError``, which the queue retries and then parks
    dead: correct behaviour for a job no loader can serve.

    Args:
        organisation_id: The job's organisation.
        project_id: The job's project.
        payload: The job's payload, carrying the session and turn.

    Returns:
        The typed turn.

    Raises:
        ModuleNotFoundError: When no loader module exists yet.
        TypeError: When the loader module holds no ``load_turn``
            callable — a wiring mistake, not a runtime condition.
    """
    module = importlib.import_module(TURN_LOADER_MODULE)
    loader = getattr(module, "load_turn", None)
    if not callable(loader):
        raise TypeError(
            f"{TURN_LOADER_MODULE} exposes no load_turn callable: the"
            " seam's contract is one loader function by that name"
        )
    turn = loader(organisation_id, project_id, payload)
    if not isinstance(turn, TurnInput):
        raise TypeError(
            "the turn loader returned "
            f"{type(turn).__name__}: the seam's contract is a"
            " TurnInput"
        )
    return turn


def handle_extract_turn(job: ClaimedJob) -> None:
    """Run one claimed ``extract.turn`` job.

    Args:
        job: The claimed job, with no transaction open: the job's
            organisation, project, kind, key and payload.
    """
    organisation_id = job.organisation_id
    project_id = job.project_id
    job_key = job.job_key
    payload = TurnJobPayload.model_validate(job.payload)

    # --- read and commit: the project's records, then the turn ------
    with SessionLocal() as session:
        listed = session.execute(
            select(Requirement.id, Requirement.slot_id,
                   Requirement.statement, Requirement.status).where(
                Requirement.organisation_id == organisation_id,
                Requirement.project_id == project_id)
        ).all()
        session.rollback()
    existing_requirements = {
        str(row[0]): row[3] for row in listed
    }
    existing_records = tuple(
        ExistingRequirement(
            requirement_id=str(row[0]), slot_id=row[1], statement=row[2])
        for row in listed
    )
    turn = load_turn_input(organisation_id, project_id,
                           {"session_id": payload.session_id,
                            "turn": payload.turn})
    framework = _framework_for(turn.framework_version)

    prompt = render_extraction_prompt(
        _template_text(), turn, framework, existing_records)

    # --- call: outside any open transaction (AC-7) ------------------
    result = make_call(
        organisation_id, Purpose.EXTRACTION, prompt,
        prompt_version=EXTRACTION_PROMPT_VERSION, project_id=project_id)
    output = result.parsed
    if not isinstance(output, ExtractionOutput):
        raise TypeError(
            "the extraction purpose returned "
            f"{type(output).__name__}: the pin's schema and the"
            " handler's expectation disagree")

    # --- plan: pure rules, against the sources ----------------------
    plan = plan_extraction(
        organisation_id=organisation_id, project_id=project_id,
        turn=turn, turn_number=payload.turn, framework=framework,
        existing_requirements=existing_requirements, output=output)

    # --- write: one transaction, everything of the turn --------------
    stored_requirements = applied_updates = 0
    stored_findings = stored_questions = 0
    with SessionLocal() as session:
        for requirement in plan.requirements:
            exists = session.scalars(
                select(Requirement.id).where(
                    Requirement.organisation_id == organisation_id,
                    Requirement.project_id == project_id,
                    Requirement.id == requirement.requirement_id)
            ).first()
            if exists is not None:
                continue
            session.add(Requirement(
                id=requirement.requirement_id,
                organisation_id=organisation_id,
                project_id=project_id,
                framework_version=turn.framework_version,
                area_id=requirement.area_id,
                slot_id=requirement.slot_id, kind=requirement.kind,
                statement=requirement.statement,
                priority=requirement.priority,
                status=requirement.status.value,
                source=requirement.source))
            # the parent precedes its evidence by construction, not by
            # the unit-of-work sort of two class names
            session.flush()
            for evidence in requirement.evidence:
                _add_evidence(session, organisation_id, project_id,
                              evidence)
            stored_requirements += 1

        for update in plan.updates:
            row = session.scalars(
                select(Requirement).where(
                    Requirement.organisation_id == organisation_id,
                    Requirement.project_id == project_id,
                    Requirement.id == update.requirement_id)
            ).first()
            if row is None:
                continue
            before = session.scalars(
                select(RequirementEvidence.id).where(
                    RequirementEvidence.organisation_id == organisation_id,
                    RequirementEvidence.project_id == project_id,
                    RequirementEvidence.id == update.evidence.evidence_id)
            ).first()
            if before is None:
                _add_evidence(session, organisation_id, project_id,
                              update.evidence)
            if update.lift_to_derived and row.status == (
                    RequirementStatus.PROPOSED.value):
                assert_transition(
                    RequirementStatus(row.status),
                    RequirementStatus.DERIVED, ActorKind.JOB)
                row.status = RequirementStatus.DERIVED.value
            applied_updates += 1

        for finding in plan.findings:
            existing = session.scalars(
                select(Finding.id).where(
                    Finding.organisation_id == organisation_id,
                    Finding.project_id == project_id,
                    Finding.finding_key == finding.finding_key)
            ).first()
            if existing is not None:
                finding_id = existing
            else:
                finding_id = uuid.uuid4()
                session.add(Finding(
                    id=finding_id,
                    organisation_id=organisation_id,
                    project_id=project_id,
                    finding_type=finding.finding_type,
                    severity=finding.severity,
                    summary=finding.summary, status="open",
                    finding_key=finding.finding_key))
                stored_findings += 1
            for requirement_id in finding.requirement_ids:
                linked = session.scalars(
                    select(FindingRequirement.id).where(
                        FindingRequirement.organisation_id
                        == organisation_id,
                        FindingRequirement.project_id == project_id,
                        FindingRequirement.finding_id == finding_id,
                        FindingRequirement.requirement_id == requirement_id)
                ).first()
                if linked is not None:
                    continue
                session.add(FindingRequirement(
                    id=uuid.uuid4(),
                    organisation_id=organisation_id,
                    project_id=project_id, finding_id=finding_id,
                    requirement_id=requirement_id))

        for question in plan.questions:
            exists = session.scalars(
                select(OpenQuestion.id).where(
                    OpenQuestion.organisation_id == organisation_id,
                    OpenQuestion.project_id == project_id,
                    OpenQuestion.id == question.question_id)
            ).first()
            if exists is not None:
                continue
            session.add(OpenQuestion(
                id=question.question_id,
                organisation_id=organisation_id,
                project_id=project_id, area_id=question.area_id,
                slot_id=question.slot_id, question=question.question,
                status=question.status))
            stored_questions += 1

        session.commit()

    logger.info(
        "extract.turn handled: job_key=%s stored_requirements=%d"
        " applied_updates=%d stored_findings=%d stored_questions=%d",
        job_key, stored_requirements, applied_updates, stored_findings,
        stored_questions)
    if plan.dropped:
        logger.info(
            "extract.turn dropped: job_key=%s %s", job_key,
            " ".join(f"{reason}={count}"
                     for reason, count in sorted(plan.dropped.items())))


def _add_evidence(
        session: Session, organisation_id: uuid.UUID,
        project_id: uuid.UUID, evidence: PlannedEvidence) -> None:
    """Add one planned evidence row through the session.

    The cited message's id is stored as the row's ``source_id`` when
    it names a UUID — the shape WO-14's messages will have — and left
    empty otherwise: a test double's opaque id names no stored row.
    """
    try:
        source_id = uuid.UUID(evidence.message_id)
    except ValueError:
        source_id = None
    session.add(RequirementEvidence(
        id=evidence.evidence_id, organisation_id=organisation_id,
        project_id=project_id, requirement_id=evidence.requirement_id,
        source_type="message", source_id=source_id,
        quote=evidence.quote))


def _framework_for(version: str) -> framework_v1.Framework:
    """Resolve one framework release this build holds.

    Args:
        version: The framework version the turn names.

    Returns:
        The released framework.

    Raises:
        ValueError: When this build holds no such release — the
            session was pinned to a version this code cannot validate
            slots against, which is a visible data problem, not a
            silent drop.
    """
    try:
        return _KNOWN_FRAMEWORKS[version]
    except KeyError:
        raise ValueError(
            f"unknown framework version {version!r}: this build holds"
            f" {sorted(_KNOWN_FRAMEWORKS)}"
        ) from None


def _template_text() -> str:
    """Read the committed extraction template's text.

    Returns:
        The template's text, verbatim.

    Raises:
        FileNotFoundError: When the pinned template is missing — the
            manifest names it, so its absence is a packaging error.
    """
    from app.llm import calls as calls_module

    directory = Path(calls_module.__file__).parent / "prompts"
    return (directory / f"{EXTRACTION_PROMPT_VERSION}.md").read_text(
        encoding="utf-8")


# The kind is registered at import: a process that drains — the API's
# drainer thread, the foreground worker, a test's drain_once — holds
# it before any job is claimed, and `offer` refuses typos at the call
# site instead of queueing a job no handler can run.
registry.register(
    EXTRACT_TURN_KIND, handle_extract_turn,
    max_attempts=EXTRACT_TURN_MAX_ATTEMPTS)
