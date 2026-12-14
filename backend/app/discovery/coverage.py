"""Coverage: how much of a framework a project has actually answered.

``compute_coverage(framework, requirements, open_questions)`` is pure
(``ARCHITECTURE.md`` §5): it reads nothing but its arguments, reaches
no database, no model and no global state, and returns a frozen
snapshot that names the framework version it was computed against. The
completion gate is a fact the package computes, not a feeling a model
reports: it lives in :mod:`app.discovery.planner`.

Slot states, exactly and in order of precedence:

* ``covered`` — at least one ``confirmed`` or ``derived`` requirement
  addresses the slot, and no open clarification question blocks it.
* ``partial`` — an open clarification question blocks the slot while
  it holds any content or mark (a requirement of any status, or an
  unresolved question), or no question blocks it and any
  ``proposed``/``assumed`` requirement addresses the slot: either the
  content is unverified, or the answer to the open question may still
  change what was recorded.
* ``unresolved`` — the slot is explicitly marked unresolved (an
  ``unresolved`` requirement, or an ``unresolved`` open question), no
  ``confirmed``/``derived`` requirement addresses it and no open
  clarification question blocks it. An accepted "we could not answer
  this" is a settled state, not a gap — but a blocking question
  re-opens it, because something is still being asked.
* ``unaddressed`` — nothing addresses the slot: no requirement, only
  rejected requirements, or at most questions that are not unresolved.
  A question proves the gap is known; it does not fill it.

A ``rejected`` requirement never contributes: rejection is the client
saying the statement was wrong, so the slot keeps whatever the other,
surviving requirements say about it.

The blocking rule is the same for every settled kind: an open
clarification question degrades a ``covered`` slot and an
``unresolved`` slot alike — to ``partial``, whenever the slot holds
any content or mark. A blocked slot is therefore never itself
``unresolved``, and that symmetry is what makes confirmation
monotonic: confirming a requirement can move a blocked slot to
``partial`` at worst, from a state that was ``partial`` or
``unaddressed`` already.

An area rolls up from its slots by its weakest slot, with the two
settled states ranked together — ``unaddressed < partial <
unresolved = covered``: any unaddressed slot leaves the area
unaddressed, else any partial slot leaves it partial, else the area is
unresolved when any settled slot is explicitly unresolved and covered
when all are covered.

Determinism and monotonicity are contract properties: the snapshot is
built in framework order whatever order the inputs arrive in, and
confirming a requirement never lowers a slot's rank — with the one
documented exception that an open clarification question holds a
confirmed slot at ``partial``, because the answer may still change
what was confirmed.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from app.discovery.statuses import RequirementStatus

if TYPE_CHECKING:
    from app.discovery.framework.v1 import Framework


class SlotState(StrEnum):
    """The four states a slot or area can hold."""

    UNADDRESSED = "unaddressed"
    PARTIAL = "partial"
    COVERED = "covered"
    UNRESOLVED = "unresolved"


class QuestionStatus(StrEnum):
    """The four statuses an open question carries."""

    OPEN = "open"
    ANSWERED = "answered"
    UNRESOLVED = "unresolved"
    DISMISSED = "dismissed"


class CoverageRequirement(BaseModel):
    """One requirement as coverage sees it.

    Attributes:
        area_id: The area the requirement's slot belongs to.
        slot_id: The slot the requirement addresses.
        status: One of the six requirement statuses.
    """

    model_config = ConfigDict(frozen=True)

    area_id: str = Field(min_length=1, max_length=64)
    slot_id: str = Field(min_length=1, max_length=64)
    status: RequirementStatus


class CoverageQuestion(BaseModel):
    """One open question as coverage sees it.

    Attributes:
        area_id: The area the question's slot belongs to.
        slot_id: The slot the question is about.
        status: One of the four question statuses.
    """

    model_config = ConfigDict(frozen=True)

    area_id: str = Field(min_length=1, max_length=64)
    slot_id: str = Field(min_length=1, max_length=64)
    status: QuestionStatus


class SlotCoverage(BaseModel):
    """One slot's state inside a snapshot.

    Attributes:
        slot_id: The slot's identifier.
        state: The slot's state.
    """

    model_config = ConfigDict(frozen=True)

    slot_id: str
    state: SlotState


class AreaCoverage(BaseModel):
    """One area's slots and their rolled-up state.

    Attributes:
        area_id: The area's identifier.
        state: The area's state, rolled up from its slots.
        slot_states: The area's slots, in framework order.
    """

    model_config = ConfigDict(frozen=True)

    area_id: str
    state: SlotState
    slot_states: tuple[SlotCoverage, ...]


class CoverageSnapshot(BaseModel):
    """The frozen result of one coverage computation.

    Attributes:
        framework_version: The version of the framework the snapshot
            was computed against.
        area_states: Every area, in framework order.
        missing_essential_slots: The essential slots that are neither
            covered nor explicitly unresolved, in framework order —
            what the interview still has to settle before it may end.
    """

    model_config = ConfigDict(frozen=True)

    framework_version: str
    area_states: tuple[AreaCoverage, ...]
    missing_essential_slots: tuple[str, ...]


def _slot_state(
    requirements: Sequence[CoverageRequirement],
    questions: Sequence[CoverageQuestion],
) -> SlotState:
    """Compute one slot's state from the records that name it.

    Args:
        requirements: The non-rejected requirements addressing the slot.
        questions: The questions about the slot.

    Returns:
        The slot's state, by the documented precedence.
    """
    confirmed = any(
        requirement.status in
        (RequirementStatus.CONFIRMED, RequirementStatus.DERIVED)
        for requirement in requirements
    )
    blocking = any(
        question.status is QuestionStatus.OPEN for question in questions
    )
    unresolved = any(
        requirement.status is RequirementStatus.UNRESOLVED
        for requirement in requirements
    ) or any(
        question.status is QuestionStatus.UNRESOLVED
        for question in questions
    )
    # the blocking rule is symmetric: an open clarification degrades a
    # covered slot and an unresolved slot alike — whenever the slot
    # holds any content or mark at all. A blocked slot is therefore
    # never itself unresolved, which is what keeps confirmation
    # monotonic: confirming can move it to partial at worst, and a
    # slot it moved from was partial or unaddressed already
    if blocking and (requirements or unresolved):
        return SlotState.PARTIAL
    if confirmed:
        return SlotState.COVERED
    if unresolved:
        return SlotState.UNRESOLVED
    if requirements:
        return SlotState.PARTIAL
    return SlotState.UNADDRESSED


def _area_state(slot_states: Sequence[SlotState]) -> SlotState:
    """Roll one area's state up from its slots, weakest first.

    Args:
        slot_states: The area's slot states.

    Returns:
        The area's state: any unaddressed slot leaves it unaddressed,
        else any partial slot leaves it partial, else any explicitly
        unresolved settled slot makes it unresolved, else covered.
    """
    if any(state is SlotState.UNADDRESSED for state in slot_states):
        return SlotState.UNADDRESSED
    if any(state is SlotState.PARTIAL for state in slot_states):
        return SlotState.PARTIAL
    if any(state is SlotState.UNRESOLVED for state in slot_states):
        return SlotState.UNRESOLVED
    return SlotState.COVERED


def compute_coverage(
    framework: Framework,
    requirements: Iterable[CoverageRequirement],
    open_questions: Iterable[CoverageQuestion],
) -> CoverageSnapshot:
    """Compute one project's coverage against one framework version.

    Args:
        framework: The released framework to compute against.
        requirements: The project's requirements, any order; rejected
            ones contribute nothing.
        open_questions: The project's open questions, any order.

    Returns:
        The frozen snapshot: per-area and per-slot states in framework
        order, and the missing essential slots in framework order.

    Raises:
        ValueError: When a requirement or question names a slot the
            framework does not hold, or claims an area the slot does
            not belong to — the extraction pipeline validates slot ids
            before storage, so reaching this with unknown ids is a
            storage bug, not an interview outcome.
    """
    requirements_by_slot: dict[str, list[CoverageRequirement]] = {}
    for requirement in requirements:
        requirements_by_slot.setdefault(requirement.slot_id, []).append(
            requirement)
    questions_by_slot: dict[str, list[CoverageQuestion]] = {}
    for question in open_questions:
        questions_by_slot.setdefault(question.slot_id, []).append(question)

    known: dict[str, str] = {}
    for area in framework.areas:
        for slot in area.slots:
            if slot.slot_id in known:
                raise ValueError(
                    f"the framework holds a duplicate slot id:"
                    f" {slot.slot_id!r}"
                )
            known[slot.slot_id] = area.area_id
    for slot_id, records in requirements_by_slot.items():
        if slot_id not in known:
            raise ValueError(f"no slot {slot_id!r} in framework"
                             f" {framework.version!r}")
        for record in records:
            if record.area_id != known[slot_id]:
                raise ValueError(
                    f"the requirement for slot {slot_id!r} claims area"
                    f" {record.area_id!r}, the slot belongs to"
                    f" {known[slot_id]!r}"
                )
    for slot_id, records in questions_by_slot.items():
        if slot_id not in known:
            raise ValueError(f"no slot {slot_id!r} in framework"
                             f" {framework.version!r}")
        for record in records:
            if record.area_id != known[slot_id]:
                raise ValueError(
                    f"the question for slot {slot_id!r} claims area"
                    f" {record.area_id!r}, the slot belongs to"
                    f" {known[slot_id]!r}"
                )

    area_coverages: list[AreaCoverage] = []
    missing_essential: list[str] = []
    for area in framework.areas:
        slot_coverages: list[SlotCoverage] = []
        for slot in area.slots:
            addressing = [
                requirement for requirement in requirements_by_slot.get(
                    slot.slot_id, [])
                if requirement.status is not RequirementStatus.REJECTED
            ]
            state = _slot_state(
                addressing, questions_by_slot.get(slot.slot_id, []))
            slot_coverages.append(
                SlotCoverage(slot_id=slot.slot_id, state=state))
            if slot.essential and state in (
                SlotState.UNADDRESSED, SlotState.PARTIAL
            ):
                missing_essential.append(slot.slot_id)
        area_coverages.append(
            AreaCoverage(
                area_id=area.area_id,
                state=_area_state([slot.state for slot in slot_coverages]),
                slot_states=tuple(slot_coverages),
            ))

    return CoverageSnapshot(
        framework_version=framework.version,
        area_states=tuple(area_coverages),
        missing_essential_slots=tuple(missing_essential),
    )
