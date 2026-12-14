"""The turn planner and the completion gate (WO-11 S2).

``plan_next`` decides what the next interview turn is about and
``can_complete`` decides whether the interview may end
(``ARCHITECTURE.md`` §5, "Planning a turn"). Both are pure: they read
nothing but their arguments, reach no database, no model and no clock,
and return frozen values — so "the interview is finished" stays a fact
two functions compute, never a feeling a model reports. The portal
proposes and never authorises, and the model never confirms: it only
phrases what the plan says, and it never decides that the interview is
over.

The turn plan
-------------

``plan_next(coverage, recent_slots, findings)`` builds the agenda for
the coming turn from a ``CoverageSnapshot``, the slots the preceding
turn targeted, and the project's findings as plain value records —
never the ORM model, so the engine stays pure.

* ``slots_to_address`` — what the turn works on, in the order of
  preference exactly as the order fixes it: the slots of open
  contradiction findings first, then the uncovered essential slots
  (the snapshot's ``missing_essential_slots``), then the partial slots
  of partial areas. The plan carries the whole agenda and sets no cap:
  how much of it one reply may ask is the phrasing layer's decision
  (WO-14), never the planner's.
* ``must_mention`` — the open findings the reply has to raise, most
  urgent first: an open contradiction, then an open clarification (an
  ambiguity), then every other open finding, since each open finding
  becomes a follow-up question. A ``resolved`` or ``dismissed``
  finding is never mentioned. Within one group the framework's slot
  order decides, and a finding that names no slot comes after every
  slotted finding of its group. Each mention carries its
  ``finding_id`` when the caller gave one — what tells two findings of
  one type on one slot apart — and equal rank, slot and type order by
  that id, an id-less record first.
* ``do_not_ask_again`` — the slots the two-turn rule protects this
  turn, published so the phrasing layer can honour them in passing
  too.

A finding that names no slot has no slot to target: it is raised
through ``must_mention`` alone, and the coming reply must lead with
it. An open project-level contradiction therefore leaves the agenda
empty while the gate refuses to end the interview — the reply asks
the client to resolve it, and the gate opens once the finding is
resolved or dismissed.

Inputs are validated at the boundary, never half-read. Both functions
run their findings through pydantic first: a mapping of valid values
or a ``PlannerFinding`` record passes, and anything else — a database
row, an object with string attributes — is refused with a validation
error before any decision is made. A row's plain strings must never
slip past an enum test: that is how a gate fails open. A caller that
reads the ``findings`` table maps the rows to records or plain
mappings first (``PlannerFinding.model_validate`` on a dict, or
construct the record field by field), and a record that cannot be
validated stops the call. ``recent_slots`` is held to the same
standard: every entry a string, or the call stops.

The two-turn rule
-----------------

The order says the planner never re-targets a slot covered in the last
two turns. ``recent_slots`` is shaped to make that exact: it carries
the slot ids the immediately preceding turn targeted — a turn being
one planner application, a question asked and answered — and "the last
two turns" counts the exchange being planned together with the turn
that preceded it. Of those two, only the preceding turn is complete,
so its targets are exactly what ``recent_slots`` holds. A slot is
*recently covered* when the snapshot says ``covered`` and the slot
appears in ``recent_slots``; anything targeted earlier — two turns
ago, three, any distance — is eligible again. The order inside
``recent_slots`` carries no meaning: the same slots in any order give
the same plan. The rule is membership: every covered slot
``recent_slots`` names is protected, whoever added it, so a caller
that passes more than the previous turn's targets — two turns of
history, as the architecture's wording could be read — protects them
all. That fails safe: the interview asks less, never wrongly ends,
never re-pesters. Pass exactly the previous turn's targets.

A ``partial`` slot is never protected, not even when the preceding
turn targeted it. The rule exists so the interview does not pester a
client about what is already settled; a partial slot is by definition
not settled — an open clarification blocks it, or only unverified
content addresses it — so the interview's job is to return to it.
Protecting it could leave a project with nothing left to address while
completion stays impossible.

The completion gate
-------------------

``can_complete(coverage, findings)`` is the single completion gate:
true only when the snapshot's ``missing_essential_slots`` is empty —
every essential slot ``covered`` or explicitly ``unresolved``,
coverage's own definition of settled — and no ``contradiction``
finding is open. The implication runs one way: a true gate always
means the missing list is empty, but an empty missing list does not
by itself make the gate true, because an open contradiction alone
holds the interview open. No other finding type blocks. An open
``missing_essential`` finding does not: coverage, not finding hygiene,
is the authority on what is missing, and a record of a gap that has
since closed is bookkeeping to dismiss, not a fact about the project.
The five judgement types surface as follow-up questions without
holding the interview hostage.

Degenerate inputs are ordinary cases. With nothing left to ask —
every slot settled, no open finding — the plan is an empty agenda, and
whether that means the interview may end is the gate's judgement,
never the plan's. An untouched project plans the whole essential
agenda in framework order.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from enum import StrEnum
from types import MappingProxyType

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
)

from app.discovery.coverage import CoverageSnapshot, SlotState


class FindingType(StrEnum):
    """The seven finding types of ``PRD.md`` §4.3 (``ARCHITECTURE.md`` §5)."""

    MISSING_ESSENTIAL = "missing_essential"
    CONTRADICTION = "contradiction"
    AMBIGUITY = "ambiguity"
    UNREALISTIC_EXPECTATION = "unrealistic_expectation"
    UNCLEAR_ACCEPTANCE = "unclear_acceptance"
    SECURITY_PRIVACY_RISK = "security_privacy_risk"
    UNCLEAR_BOUNDARY = "unclear_boundary"


class FindingStatus(StrEnum):
    """The three statuses a finding carries."""

    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


#: Where each finding type sits in the reply's mention order: a
#: contradiction outranks everything, an ambiguity — the clarification —
#: comes next, and the remaining open findings follow. Within one rank
#: the framework's slot order decides.
_MENTION_RANK: Mapping[FindingType, int] = MappingProxyType({
    FindingType.CONTRADICTION: 0,
    FindingType.AMBIGUITY: 1,
    FindingType.MISSING_ESSENTIAL: 2,
    FindingType.UNREALISTIC_EXPECTATION: 2,
    FindingType.UNCLEAR_ACCEPTANCE: 2,
    FindingType.SECURITY_PRIVACY_RISK: 2,
    FindingType.UNCLEAR_BOUNDARY: 2,
})


class PlannerFinding(BaseModel):
    """One finding as the planner sees it: a value, never a table row.

    Attributes:
        finding_type: One of the seven types of ``PRD.md`` §4.3.
        status: ``open``, ``resolved`` or ``dismissed``.
        slot_id: The slot the finding is about, when it is about one.
        finding_id: The finding's identifier, when the caller has one;
            what lets the phrasing layer tell two findings of one type
            on one slot apart. A ``uuid.UUID`` or its string form —
            the findings table's id is a UUID — normalised to the
            canonical string, so a caller passing ``row.id`` straight
            through is refused for no reason and never needs to bypass
            validation.
    """

    model_config = ConfigDict(frozen=True)

    finding_type: FindingType
    status: FindingStatus
    slot_id: str | None = Field(default=None, min_length=1, max_length=64)
    finding_id: str | None = Field(default=None, min_length=1,
                                   max_length=64)

    @field_validator("finding_id", mode="before")
    @classmethod
    def _finding_id_as_text(cls, value: object) -> object:
        """Normalise a finding id given as a UUID to its string form.

        Args:
            value: The candidate finding id.

        Returns:
            The canonical string when *value* is a ``uuid.UUID``;
            anything else passes to the string validation unchanged,
            so a value that is neither a UUID nor a string is still
            refused — the module parses existing ids, it never mints
            one.
        """
        if isinstance(value, uuid.UUID):
            return str(value)
        return value


#: The boundary both functions validate their findings through: a
#: mapping of valid values or a ``PlannerFinding`` record passes, and
#: anything else — a database row, an object with string attributes —
#: stops the call. A raw row's plain strings must never reach an enum
#: test; that is how a gate fails open.
_FINDINGS_ADAPTER = TypeAdapter(tuple[PlannerFinding, ...])

#: The same standard for the recent slots: every entry a string, or
#: the call stops.
_RECENT_SLOTS_ADAPTER = TypeAdapter(tuple[str, ...])


class TurnPlan(BaseModel):
    """The frozen agenda for one interview turn.

    Attributes:
        framework_version: The framework version of the snapshot the
            plan was computed from.
        slots_to_address: The slots this turn works on, in the order of
            preference: open contradictions, then uncovered essential
            slots, then the partial slots of partial areas.
        must_mention: The open findings the reply has to raise, most
            urgent first; a ``resolved`` or ``dismissed`` finding never
            appears.
        do_not_ask_again: The slots the two-turn rule protects this
            turn: covered, and targeted by the preceding turn.
    """

    model_config = ConfigDict(frozen=True)

    framework_version: str
    slots_to_address: tuple[str, ...]
    must_mention: tuple[PlannerFinding, ...]
    do_not_ask_again: tuple[str, ...]


def _is_open(finding: PlannerFinding) -> bool:
    """Return whether *finding* is open — the one definition the module uses.

    Args:
        finding: The finding to ask about.

    Returns:
        True when the finding's status is ``open``; the one place the
        module decides it, so no caller re-derives it.
    """
    return finding.status is FindingStatus.OPEN


def _slot_states(
        coverage: CoverageSnapshot,
) -> tuple[dict[str, SlotState], dict[str, int]]:
    """Index a snapshot: every slot's state and framework position.

    Args:
        coverage: The snapshot to index.

    Returns:
        ``(states, positions)`` — each slot's state keyed by slot id,
        and each slot's position in framework order (area order, then
        slot order inside the area), the order the snapshot already
        preserves.
    """
    states: dict[str, SlotState] = {}
    positions: dict[str, int] = {}
    for area in coverage.area_states:
        for slot in area.slot_states:
            states[slot.slot_id] = slot.state
            positions[slot.slot_id] = len(positions)
    return states, positions


def _require_known_slots(
        slot_ids: Iterable[str | None],
        states: Mapping[str, SlotState],
        framework_version: str,
) -> None:
    """Refuse slot ids the snapshot does not hold.

    Args:
        slot_ids: The ids to check; ``None`` — a finding about no
            particular slot — passes.
        states: Every slot the snapshot knows.
        framework_version: Named in the error message.

    Raises:
        ValueError: When a slot id names no slot of the snapshot — the
            extraction pipeline validates slot ids before storage, so
            reaching this is a storage bug, not an interview outcome.
    """
    for slot_id in slot_ids:
        if slot_id is not None and slot_id not in states:
            raise ValueError(
                f"no slot {slot_id!r} in the coverage snapshot for"
                f" framework {framework_version!r}"
            )


def _recently_covered(
        states: Mapping[str, SlotState], recent_slots: Iterable[str],
) -> frozenset[str]:
    """Return the slots the two-turn rule protects.

    Args:
        states: Every slot's state, keyed by slot id.
        recent_slots: The slots the preceding turn targeted.

    Returns:
        The slots that are ``covered`` and were targeted by the
        preceding turn — the completed half of "the last two turns".
    """
    return frozenset(
        slot_id for slot_id in recent_slots
        if states.get(slot_id) is SlotState.COVERED
    )


def plan_next(
        coverage: CoverageSnapshot,
        recent_slots: Iterable[str],
        findings: Iterable[PlannerFinding],
) -> TurnPlan:
    """Plan the next interview turn.

    Args:
        coverage: The project's coverage snapshot.
        recent_slots: The slot ids the immediately preceding turn
            targeted; the order carries no meaning.
        findings: The project's findings, any order — records or
            mappings of valid values.

    Returns:
        The frozen turn plan: the slots to address in the order of
        preference — open contradictions, then uncovered essential
        slots, then the partial slots of partial areas — the open
        findings the reply must mention (an open contradiction first,
        then an open clarification), and the slots the two-turn rule
        protects.

    Raises:
        ValidationError: When a finding is neither a ``PlannerFinding``
            nor a mapping of valid values, or a recent slot is not a
            string — the boundary refuses what it cannot validate
            rather than half-read it.
        ValueError: When a finding or a recent slot names a slot the
            snapshot does not hold.
    """
    records = _FINDINGS_ADAPTER.validate_python(findings)
    recent = _RECENT_SLOTS_ADAPTER.validate_python(recent_slots)
    states, positions = _slot_states(coverage)
    _require_known_slots(
        (finding.slot_id for finding in records), states,
        coverage.framework_version)
    _require_known_slots(recent, states, coverage.framework_version)
    protected = _recently_covered(states, recent)

    agenda: list[str] = []

    def _add(slot_id: str) -> None:
        """Add one slot to the agenda unless protected or already present."""
        if slot_id not in protected and slot_id not in agenda:
            agenda.append(slot_id)

    # preference 1: the slots of open contradictions, framework order
    for slot_id in sorted(
            (finding.slot_id for finding in records
             if _is_open(finding)
             and finding.finding_type is FindingType.CONTRADICTION
             and finding.slot_id is not None),
            key=positions.__getitem__):
        _add(slot_id)
    # preference 2: the uncovered essential slots, already in
    # framework order inside the snapshot
    for slot_id in coverage.missing_essential_slots:
        _add(slot_id)
    # preference 3: the partial slots of partial areas, framework order
    for area in coverage.area_states:
        if area.state is SlotState.PARTIAL:
            for slot in area.slot_states:
                if slot.state is SlotState.PARTIAL:
                    _add(slot.slot_id)

    # the mention order: rank first, then the framework's slot order,
    # with a finding about no slot after every slotted finding of its
    # rank, and the finding id as the final tie-break — a total order,
    # so the input order cannot leak in
    unslotted = len(positions)
    must_mention = tuple(sorted(
        (finding for finding in records if _is_open(finding)),
        key=lambda finding: (
            _MENTION_RANK[finding.finding_type],
            positions.get(finding.slot_id or "", unslotted),
            finding.finding_type.value,
            finding.slot_id or "",
            finding.finding_id or "",
        ),
    ))

    return TurnPlan(
        framework_version=coverage.framework_version,
        slots_to_address=tuple(agenda),
        must_mention=must_mention,
        do_not_ask_again=tuple(
            sorted(protected, key=positions.__getitem__)),
    )


def can_complete(
        coverage: CoverageSnapshot,
        findings: Iterable[PlannerFinding],
) -> bool:
    """Decide whether the interview may end: the single completion gate.

    True only when every essential slot is ``covered`` or explicitly
    ``unresolved`` — the snapshot's ``missing_essential_slots`` is
    empty — and no ``contradiction`` finding is open. The implication
    runs one way: a true gate always means the missing list is empty,
    but an empty missing list does not by itself make the gate true;
    an open contradiction alone holds the interview open, and that is
    the direction that can fail. No other finding type blocks, an open
    ``missing_essential`` finding included: coverage, not finding
    hygiene, is the authority on what is missing.

    Args:
        coverage: The project's coverage snapshot.
        findings: The project's findings, any order — records or
            mappings of valid values.

    Returns:
        Whether the interview may end.

    Raises:
        ValidationError: When a finding is neither a ``PlannerFinding``
            nor a mapping of valid values — the boundary refuses what
            it cannot validate rather than half-read it, so no input
            shape can hide an open contradiction.
        ValueError: When a finding names a slot the snapshot does not
            hold.
    """
    records = _FINDINGS_ADAPTER.validate_python(findings)
    states, _positions = _slot_states(coverage)
    _require_known_slots(
        (finding.slot_id for finding in records), states,
        coverage.framework_version)
    if coverage.missing_essential_slots:
        return False
    return not any(
        _is_open(finding)
        and finding.finding_type is FindingType.CONTRADICTION
        for finding in records
    )
