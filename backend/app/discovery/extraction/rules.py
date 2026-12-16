"""The rules: validate every item, assign every status, plan every write.

One pure function, :func:`plan_extraction`, turns a validated model
answer into a plan of writes and a count of drops. The model proposes;
these rules decide (ADR-013). Every check runs against the source the
item itself cites:

* a quote must locate inside the message it cites, whitespace
  normalised, and what is planned is the message's own span
  (:func:`app.discovery.validation.quotes.locate_quote`) — and the
  cited message must be one the client sent: the assistant's own
  wording is a question the interview asked, never a fact in the
  client's mouth, so a quote found only in an assistant message is
  dropped under its own category;
* a slot id must exist in the turn's framework version, and the
  requirement's kind is the slot's, never the model's;
* a requirement id must be one of the project's own, given here as a
  mapping of ids to statuses — parsed first, so an id returned in
  upper case or wrapped in braces still names the project's
  requirement — and a contradiction must name at least two *distinct*
  ones: one requirement cannot contradict itself;
* a priority must be a MoSCoW class, case-insensitively, with the
  usual apostrophe of the fourth class normalised away.

An item that fails any check is dropped and counted, never stored
(invariant 3 of ``CLAUDE.md``). Status is then assigned by rule and
blessed by the engine's transition table as a job actor: a verified
quote makes ``derived``; an inference — flagged as one, or citing
nothing that verifies — is ``proposed`` at most. Nothing here can
produce the one status only a person writes: the table itself refuses
it for a job actor (invariant 2).

Stable identities, so a re-run writes nothing new (AC-5):

* a requirement's id is derived from the organisation, project,
  session, turn number and slot: the same turn re-extracted derives
  the same id and the write is skipped, while a different turn or slot
  derives a different one;
* an evidence row's id is derived from its requirement, its message
  and the digest of its quote;
* a clarification's question id is derived like a requirement's, per
  slot;
* a finding's identity is its stable key
  (:func:`stable_finding_key`), unique inside the project — for a
  contradiction, built from the finding type and the sorted
  requirement ids it names, never from its wording.

Within one answer, a second item of one kind for a slot that kind has
already planned, an update for a requirement already planned and a
finding under a key already planned are dropped and counted too: the
first wins, deterministically. The two item kinds track their slots
separately, so a candidate and a clarification for one slot are both
planned — a turn that fills a slot and questions it at once is the
ordinary shape, not a duplicate.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from app.discovery.extraction.schema import (
    ExtractedQuote,
    ExtractionOutput,
)
from app.discovery.extraction.turn import TurnInput
from app.discovery.framework.v1 import Framework, Slot
from app.discovery.statuses import (
    ActorKind,
    RequirementStatus,
    assert_transition,
    transition_allowed,
)
from app.discovery.validation.quotes import locate_quote

#: The MoSCoW classes a priority may name, compared case-insensitively.
_PRIORITIES = frozenset({"must", "should", "could", "wont"})


def _normalise_priority(value: str) -> str:
    """Normalise one model-spelled priority for the closed-set check.

    Case is folded and the apostrophe is dropped — the usual spelling
    of the fourth class carries one (``Won't``, also typographic), and
    a verified quote must not lose its item to punctuation.

    Args:
        value: The priority exactly as the model returned it.

    Returns:
        The normalised form, to compare against the closed set and to
        store.
    """
    return (value.strip().casefold()
            .replace("'", "").replace("\u2019", ""))

#: The namespace the stable identities derive from. Fixed and opaque:
#: it exists so an identity is reproducible in every process, not to
#: be guessed or parsed.
_IDENTITY_NAMESPACE = uuid.NAMESPACE_URL

#: The fixed severity a contradiction carries. The model does not
#: judge severity: a contradiction between recorded requirements is
#: high by rule, and any other judgement belongs to the order that
#: owns it.
_CONTRADICTION_SEVERITY = "high"


def stable_finding_key(finding_type: str, *parts: str) -> str:
    """Derive one finding's stable key: the type and sorted parts, hashed.

    The parts must be application ids or closed-set values, never
    message text: the key is stored, compared and unique inside a
    project, so it may carry anything except what a client said. A
    contradiction between the same two requirements derives the same
    key however the summary is reworded, which is what makes a re-run
    write nothing new.

    Args:
        finding_type: The finding's type, one of the closed set.
        *parts: The identity's stable parts; sorted before hashing, so
            the order two requirements are named in does not matter.

    Returns:
        The key: ``<type>:<24 hex characters>``, at most 100
        characters, deterministic for the same inputs.
    """
    basis = "\x1f".join(sorted(parts))
    digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]
    return f"{finding_type}:{digest}"


@dataclass(frozen=True)
class PlannedEvidence:
    """One evidence row to write, with its stable id.

    Attributes:
        evidence_id: The row's deterministic id.
        requirement_id: The requirement the quote supports.
        message_id: The cited message's id, as the turn holds it.
        quote: The message's own text for the matched span.
    """

    evidence_id: uuid.UUID
    requirement_id: uuid.UUID
    message_id: str
    quote: str


@dataclass(frozen=True)
class PlannedRequirement:
    """One requirement to create, with its stable id and status.

    Attributes:
        requirement_id: The deterministic id, derived from the turn
            and slot.
        area_id: The slot's area, from the framework.
        slot_id: The slot the requirement fills.
        kind: The slot's requirement kind, never the model's choice.
        statement: The requirement's statement.
        priority: The validated MoSCoW class, lower case.
        status: The status the rules assigned.
        source: ``extracted`` or ``inferred``.
        evidence: The evidence to write beside it, when a quote
            verified.
    """

    requirement_id: uuid.UUID
    area_id: str
    slot_id: str
    kind: str
    statement: str
    priority: str
    status: RequirementStatus
    source: str
    evidence: tuple[PlannedEvidence, ...]


@dataclass(frozen=True)
class PlannedUpdate:
    """One existing requirement gaining evidence, maybe rising.

    Attributes:
        requirement_id: The existing requirement.
        evidence: The evidence to write beside it.
        lift_to_derived: Whether the rules propose lifting the
            requirement from ``proposed`` to ``derived``; the write
            re-checks the transition against the row's live status.
    """

    requirement_id: uuid.UUID
    evidence: PlannedEvidence
    lift_to_derived: bool


@dataclass(frozen=True)
class PlannedFinding:
    """One finding to open, keyed and linked.

    Attributes:
        finding_key: The stable key, unique inside the project.
        finding_type: The finding's type.
        severity: The rule-assigned severity.
        summary: The finding's summary.
        requirement_ids: The requirements it links to.
    """

    finding_key: str
    finding_type: str
    severity: str
    summary: str
    requirement_ids: tuple[uuid.UUID, ...]


@dataclass(frozen=True)
class PlannedQuestion:
    """One open question to create, with its stable id.

    Attributes:
        question_id: The deterministic id, derived from the turn and
            slot.
        area_id: The slot's area.
        slot_id: The slot the question is about.
        question: The question to put to the client.
        status: ``open``, or ``unresolved`` when the client could not
            answer.
    """

    question_id: uuid.UUID
    area_id: str
    slot_id: str
    question: str
    status: str


@dataclass(frozen=True)
class ExtractionPlan:
    """Everything one validated answer writes, and every drop.

    Attributes:
        requirements: Requirements to create.
        updates: Existing requirements gaining evidence.
        findings: Findings to open.
        questions: Open questions to create.
        dropped: Drop counts by reason: categories only, never text.
    """

    requirements: tuple[PlannedRequirement, ...]
    updates: tuple[PlannedUpdate, ...]
    findings: tuple[PlannedFinding, ...]
    questions: tuple[PlannedQuestion, ...]
    dropped: Mapping[str, int] = field(default_factory=dict)


def plan_extraction(
        *,
        organisation_id: uuid.UUID,
        project_id: uuid.UUID,
        turn: TurnInput,
        turn_number: int,
        framework: Framework,
        existing_requirements: Mapping[str, str],
        output: ExtractionOutput,
) -> ExtractionPlan:
    """Validate one answer against its sources and plan the writes.

    Args:
        organisation_id: The job's organisation, for identity
            derivation.
        project_id: The job's project, for identity derivation.
        turn: The turn being extracted; the only source quotes are
            checked against.
        turn_number: The turn's number, part of every derived
            identity.
        framework: The framework release the turn names.
        existing_requirements: The project's own requirements, id
            string to status; an id not held here is not the
            project's and does not exist.
        output: The validated structured answer.

    Returns:
        The plan: what to write, and what was dropped and why.
    """
    messages = {message.id: message for message in turn.messages}
    slots: dict[str, tuple[str, Slot]] = {
        slot.slot_id: (area.area_id, slot)
        for area in framework.areas
        for slot in area.slots
    }
    dropped: dict[str, int] = {}
    requirements: list[PlannedRequirement] = []
    updates: list[PlannedUpdate] = []
    findings: list[PlannedFinding] = []
    questions: list[PlannedQuestion] = []
    # the two item kinds track their slots separately: a candidate
    # and a clarification for one slot are both planned — the ordinary
    # shape of a turn fills a slot and questions it at once — while a
    # second item of the SAME kind for an already-planned slot is
    # dropped
    planned_candidate_slots: set[str] = set()
    planned_question_slots: set[str] = set()
    planned_updates: set[uuid.UUID] = set()
    planned_keys: set[str] = set()

    def drop(reason: str) -> None:
        """Count one dropped item under its category."""
        dropped[reason] = dropped.get(reason, 0) + 1

    def identity(kind: str, *parts: object) -> uuid.UUID:
        """Derive one stable id from the job's own coordinates."""
        basis = ":".join([
            kind,
            str(organisation_id), str(project_id),
            turn.session_id, str(turn_number),
            *(str(part) for part in parts),
        ])
        return uuid.uuid5(_IDENTITY_NAMESPACE, basis)

    def locate(message_id: str, quote: str) -> tuple[str, tuple[str, str]]:
        """Locate one quote in the message it cites, if the client sent it.

        A quote is evidence only when the cited message was sent by the
        client: the assistant's messages are the interview's own
        questions, and the model's earlier wording must never become a
        fact in the client's mouth. The two refusals are distinct so a
        dropped item's category says which one happened.

        Returns:
            ``("ok", (message id, the message's own span))`` when the
            quote is the client's; ``("not_client", (None, None))``
            when the cited message exists but the client did not send
            it; ``("not_found", (None, None))`` when the message is not
            in the turn or the quote does not locate in it.
        """
        message = messages.get(message_id)
        if message is None:
            return "not_found", (None, None)
        if message.role != "client":
            return "not_client", (None, None)
        span = locate_quote(quote, message.text)
        if span is None:
            return "not_found", (None, None)
        return "ok", (message.id, span)

    def planned_evidence(
            requirement_id: uuid.UUID, quote: ExtractedQuote,
            located: tuple[str, str]) -> PlannedEvidence:
        """Build one planned evidence row from a located quote."""
        message_id, span = located
        return PlannedEvidence(
            evidence_id=identity(
                "evidence", requirement_id, message_id,
                hashlib.sha256(span.encode("utf-8")).hexdigest()[:16]),
            requirement_id=requirement_id, message_id=message_id,
            quote=span)

    # --- candidates: new requirements, status by rule ---------------
    for candidate in output.candidates:
        area_and_slot = slots.get(candidate.slot_id)
        if area_and_slot is None:
            drop("unknown_slot")
            continue
        if candidate.slot_id in planned_candidate_slots:
            drop("duplicate_slot")
            continue
        priority = _normalise_priority(candidate.priority)
        if priority not in _PRIORITIES:
            drop("bad_priority")
            continue
        area_id, slot = area_and_slot
        if slot.requirement_kind is None:
            # the slot names no kind, so no requirement can fill it
            drop("unknown_slot")
            continue
        requirement_id = identity("requirement", candidate.slot_id)
        evidence: tuple[PlannedEvidence, ...] = ()
        verified = False
        if candidate.evidence is not None:
            verdict, located = locate(
                candidate.evidence.message_id, candidate.evidence.quote)
            if verdict == "not_client":
                drop("quote_not_from_client")
                continue
            if verdict != "ok":
                drop("quote_not_found")
                continue
            evidence = (
                planned_evidence(requirement_id, candidate.evidence,
                                 located),)
            verified = True
        if candidate.inferred or not verified:
            status = RequirementStatus.PROPOSED
        else:
            status = RequirementStatus.DERIVED
        assert_transition(None, status, ActorKind.JOB)
        requirements.append(PlannedRequirement(
            requirement_id=requirement_id, area_id=area_id,
            slot_id=candidate.slot_id, kind=slot.requirement_kind,
            statement=candidate.statement, priority=priority,
            status=status,
            source="inferred" if candidate.inferred else "extracted",
            evidence=evidence))
        planned_candidate_slots.add(candidate.slot_id)

    # --- updates: evidence for the project's own requirements --------
    for update in output.updates:
        requirement_id = _canonical_requirement_id(
            update.requirement_id, existing_requirements)
        if requirement_id is None:
            drop("unknown_requirement")
            continue
        if requirement_id in planned_updates:
            drop("duplicate_update")
            continue
        verdict, located = locate(
            update.evidence.message_id, update.evidence.quote)
        if verdict == "not_client":
            drop("quote_not_from_client")
            continue
        if verdict != "ok":
            drop("quote_not_found")
            continue
        status = existing_requirements.get(str(requirement_id))
        updates.append(PlannedUpdate(
            requirement_id=requirement_id,
            evidence=planned_evidence(
                requirement_id, update.evidence, located),
            lift_to_derived=(
                status == RequirementStatus.PROPOSED.value
                and transition_allowed(
                    RequirementStatus.PROPOSED, RequirementStatus.DERIVED,
                    ActorKind.JOB))))
        planned_updates.add(requirement_id)

    # --- contradictions: one finding, keyed and linked ---------------
    for contradiction in output.contradictions:
        named = [
            _canonical_requirement_id(requirement_id,
                                      existing_requirements)
            for requirement_id in contradiction.requirement_ids]
        if any(requirement_id is None for requirement_id in named):
            drop("unknown_requirement")
            continue
        # the named ids are de-duplicated once, in a stable order, and
        # everything downstream — the distinctness check, the key, the
        # links — derives from that tuple: a re-run naming the same
        # pair in another order with a repeat is the same contradiction
        distinct = tuple(dict.fromkeys(named))
        # one requirement cannot contradict itself: a "contradiction"
        # naming fewer than two distinct requirements pads or invents,
        # and the comparison of a new statement against one recorded id
        # is the gap analysis's, not a finding's
        if len(distinct) < 2:
            drop("non_distinct_requirements")
            continue
        verdict, located = locate(
            contradiction.evidence.message_id,
            contradiction.evidence.quote)
        if verdict == "not_client":
            drop("quote_not_from_client")
            continue
        if verdict != "ok":
            drop("quote_not_found")
            continue
        key = stable_finding_key(
            "contradiction", *(str(requirement_id)
                               for requirement_id in distinct))
        if key in planned_keys:
            drop("duplicate_finding")
            continue
        findings.append(PlannedFinding(
            finding_key=key, finding_type="contradiction",
            severity=_CONTRADICTION_SEVERITY,
            summary=contradiction.summary,
            requirement_ids=distinct))
        planned_keys.add(key)

    # --- clarifications: open questions the planner consumes ---------
    for clarification in output.clarifications:
        area_and_slot = slots.get(clarification.slot_id)
        if area_and_slot is None:
            drop("unknown_slot")
            continue
        if clarification.slot_id in planned_question_slots:
            drop("duplicate_slot")
            continue
        if clarification.evidence is not None:
            verdict, _located = locate(
                clarification.evidence.message_id,
                clarification.evidence.quote)
            if verdict == "not_client":
                drop("quote_not_from_client")
                continue
            if verdict != "ok":
                drop("quote_not_found")
                continue
        area_id, _slot = area_and_slot
        questions.append(PlannedQuestion(
            question_id=identity("question", clarification.slot_id),
            area_id=area_id, slot_id=clarification.slot_id,
            question=clarification.question,
            status=(
                "unresolved" if clarification.could_not_answer
                else "open")))
        planned_question_slots.add(clarification.slot_id)

    return ExtractionPlan(
        requirements=tuple(requirements), updates=tuple(updates),
        findings=tuple(findings), questions=tuple(questions),
        dropped=MappingProxyType(dropped))


def _canonical_requirement_id(
        value: str,
        existing_requirements: Mapping[str, str]) -> uuid.UUID | None:
    """Parse one requirement id the model returned, canonically.

    A model copying the prompt's list may return an id in upper case
    or wrapped in braces; the id still names the project's own
    requirement, so it is parsed first and the canonical string is
    what gets looked up.

    Args:
        value: The id string as the model returned it.
        existing_requirements: The project's own requirements, id
            string to status.

    Returns:
        The requirement's UUID when *value* names one of the project's
        own requirements in any ordinary spelling; ``None`` otherwise —
        which the caller counts as a requirement the project does not
        hold.
    """
    text = value.strip()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1]
    try:
        parsed = uuid.UUID(text)
    except ValueError:
        return None
    return parsed if str(parsed) in existing_requirements else None
