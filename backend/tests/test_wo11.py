"""Contract tests for WO-11: the discovery engine's static half.

``test_ac_1`` … ``test_ac_6`` mirror the acceptance criteria of
``BUILD-ORDER.md`` §WO-11 one for one, at the exact node ids the
contract names (Slice S1 built AC-1, AC-2, AC-3, AC-6; Slice S2 adds
AC-4 and AC-5). The Postgres-only live proof (``test_ac_6_postgres``)
skips itself on the SQLite leg — its base test passes on both — while
the Postgres leg runs every one of them and refuses any skip at all
(WO-04 AC-8's JUnit guard).

What each criterion proves here:

* AC-1 — the framework is the ten areas of ``PRD.md`` §3 with a pinned
  slot list, unique slot ids, a valid requirement kind on every
  essential slot, and a released object that cannot be mutated.
* AC-2 — ``compute_coverage`` is pure (an AST proof over the whole
  ``discovery`` package: no database, no ORM, no HTTP, no model client),
  deterministic under input permutation, monotonic under confirmation,
  and applies exactly the documented slot-state rules.
* AC-3 — the status transition table is closed: every cell of the
  ``(from, to, actor)`` matrix is parametrized against a locally pinned
  copy of ``ARCHITECTURE.md`` §5, a job can never create or set
  ``confirmed``, ``rejected`` is terminal for every actor, and an
  identified human is required wherever a person acts.
* AC-6 — four tenant tables with same-organisation composite keys, the
  CHECK enumerations, and the policy module registered in the one
  registry; live on Postgres: organisation members read and write their
  organisation, a project member reads their project and updates only
  the confirmation columns — enforced by a database trigger that also
  stamps the confirmer — and findings stay invisible to clients.
* AC-4 — ``plan_next`` prefers open contradictions, then uncovered
  essential slots, then the partial slots of partial areas; never
  re-targets a slot the preceding turn covered ("the last two turns"
  being the exchange being planned plus the turn before it); the reply
  mentions an open contradiction first, then an open clarification,
  each mention carrying its ``finding_id``; the plan is deterministic
  under any permutation of the inputs, with no clock and no chance
  anywhere in the module's syntax tree; and the inputs are validated at
  the boundary — a raw row or a string-attribute object is refused,
  never half-read.
* AC-5 — ``can_complete`` is the single completion gate: true only with
  every essential slot settled and no open contradiction, consistent
  with coverage's own missing list (the empty direction can fail),
  refusing every input shape it cannot validate, and the only
  definition of completion in ``backend/app/`` — claimed in interview
  or discovery context so a sibling order's job doneness cannot trip
  the proof — with no caller until WO-14 extends it to the interview
  API.

The application imports sit inside the test functions on purpose: each
criterion names its own missing thing, and the red run must show each
test failing for its own reason, not the suite dying at collection.
"""

from __future__ import annotations

import ast
import dataclasses
import random
import uuid
from collections.abc import Callable
from pathlib import Path

import conftest as the_bootstrap
import pytest
from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    UniqueConstraint,
    create_engine,
    event,
    select,
    text,
)
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
DISCOVERY_DIR = BACKEND / "app" / "discovery"

# The pinned shape of framework v1 (AC-1): the ten area ids of PRD §3,
# in order, each with its full slots — ``(slot_id, essential,
# requirement_kind)`` triples in release order. The essential flag and
# the kind are the completion contract, so the pin covers all three
# fields: flipping either without a new framework version fails here.
PINNED_AREAS: dict[str, tuple[tuple[str, bool, str | None], ...]] = {
    "business_overview": (
        ("business_activity", True, "business_context"),
        ("products_and_services", True, "business_context"),
        ("customers", True, "business_context"),
        ("business_goals", True, "business_objective"),
    ),
    "problem_and_objectives": (
        ("problem_statement", True, "business_objective"),
        ("cost_of_inaction", False, "business_objective"),
        ("expected_improvements", True, "business_objective"),
        ("success_metrics", True, "acceptance_criterion"),
    ),
    "users_and_permissions": (
        ("user_types", True, "user_role"),
        ("accounts_required", True, "security_requirement"),
        ("access_rights", True, "security_requirement"),
        ("administrative_functions", False, "user_role"),
    ),
    "functional_requirements": (
        ("core_functions", True, "functional_requirement"),
        ("key_features", True, "functional_requirement"),
        ("automation_processes", True, "functional_requirement"),
        ("error_handling", True, "functional_requirement"),
    ),
    "user_experience": (
        ("interaction_expectations", True, "user_journey"),
        ("reference_products", False, "constraint"),
        ("design_preferences", True, "constraint"),
        ("accessibility_requirements", True, "non_functional_requirement"),
        ("mobile_priority", False, "non_functional_requirement"),
    ),
    "existing_systems_and_integrations": (
        ("current_systems", True, "integration"),
        ("required_integrations", True, "integration"),
        ("existing_data_stores", False, "data_requirement"),
        ("data_migration", False, "data_requirement"),
    ),
    "data_requirements": (
        ("collected_information", True, "data_requirement"),
        ("stored_information", True, "data_requirement"),
        ("retention_period", True, "constraint"),
        ("data_access_rules", True, "security_requirement"),
        ("personal_or_sensitive_data", True, "data_requirement"),
    ),
    "security_and_compliance": (
        ("security_requirements", True, "security_requirement"),
        ("access_levels", True, "security_requirement"),
        ("payment_processing", True, "security_requirement"),
        ("personal_data_processing", True, "security_requirement"),
        ("regulatory_requirements", True, "constraint"),
        ("hosting_requirements", False, "constraint"),
    ),
    "budget_and_timescale": (
        ("budget", True, "budget_timeline"),
        ("target_launch_date", True, "budget_timeline"),
        ("fixed_deadlines", False, "budget_timeline"),
        ("external_dependencies", False, "constraint"),
        ("ongoing_maintenance", False, "non_functional_requirement"),
    ),
    "definition_of_success": (
        ("success_criteria", True, "acceptance_criterion"),
        ("acceptance_demonstrations", True, "acceptance_criterion"),
        ("performance_expectations", False, "non_functional_requirement"),
        ("reliability_expectations", False, "non_functional_requirement"),
    ),
}

# The closed requirement-kind registry of framework v1: the eleven
# extraction kinds of PRD §4.1 plus ``business_context`` for the
# descriptive statements PRD §3.1 asks for.
PINNED_KINDS = frozenset({
    "business_context", "business_objective", "functional_requirement",
    "non_functional_requirement", "user_role", "user_journey",
    "integration", "data_requirement", "security_requirement",
    "constraint", "budget_timeline", "acceptance_criterion",
})

# Modules and import roots the discovery engine may never reach (AC-2's
# purity proof, and attack 1 of the brief): no database, no ORM, no web
# framework, no HTTP client, no model provider, no application state.
FORBIDDEN_IMPORT_ROOTS = frozenset({
    "sqlalchemy", "alembic", "fastapi", "psycopg", "asyncpg",
    "httpx", "requests", "aiohttp", "urllib", "http", "socket",
    "openai", "anthropic", "litellm", "google",
})


def _prd_section_three_headings() -> list[tuple[str, str]]:
    """Return PRD §3's numbered headings, parsed from the document.

    Reads ``PRD.md`` and collects every ``## 3.N Title`` heading under
    section 3, so the framework's areas are compared with the PRD as
    written, not with a hand-copied list that could drift.

    Returns:
        One ``(area_id, title)`` pair per heading, in document order,
        with the area id the heading's lower-cased, underscored title.
    """
    import re

    prd = (ROOT / "PRD.md").read_text(encoding="utf-8")
    headings = re.findall(r"^## (3\.\d+) (.+)$", prd, re.MULTILINE)
    pairs = []
    for _number, title in headings:
        area_id = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")
        pairs.append((area_id, title))
    assert pairs, "PRD.md holds no '## 3.N' headings"
    return pairs


def test_ac_1() -> None:
    """AC-1: framework v1 is the PRD's ten areas, pinned and immutable.

    The area ids match the ``## 3.N`` headings parsed from ``PRD.md``,
    titles included; each area's slots equal the pinned release list —
    id, essential flag and requirement kind together; every slot id is
    unique; every essential slot names a valid non-empty kind; and the
    released objects are frozen — assigning to an area, a slot or the
    framework's fields raises.
    """
    from app.discovery.framework import v1

    assert v1.FRAMEWORK_VERSION == "v1"
    framework = v1.FRAMEWORK_V1
    assert framework.version == "v1"

    areas = framework.areas
    prd_headings = _prd_section_three_headings()
    assert [area.area_id for area in areas] == [
        area_id for area_id, _ in prd_headings], (
        "the framework's area ids must match PRD 3.1-3.10's headings,"
        " in order"
    )
    assert [area.title for area in areas] == [
        title for _, title in prd_headings], (
        "the framework's area titles must match the PRD headings"
    )

    # the slots equal the pinned triples, area by area, in release
    # order — id, essential flag and requirement kind together
    for area in areas:
        actual = [
            (slot.slot_id, slot.essential, slot.requirement_kind)
            for slot in area.slots
        ]
        assert actual == list(PINNED_AREAS[area.area_id]), (
            f"{area.area_id}: slots drifted from the pinned release"
            f" list: {actual}"
        )

    # every slot id unique across the whole framework
    every_slot = [
        slot.slot_id for area in areas for slot in area.slots
    ]
    assert len(every_slot) == len(set(every_slot)), "duplicate slot ids"

    # every essential slot names a valid, non-empty requirement kind;
    # an optional slot names either nothing or a valid kind
    assert v1.REQUIREMENT_KINDS == PINNED_KINDS, (
        "the requirement-kind registry drifted from the pinned set"
    )
    for area in areas:
        for slot in area.slots:
            if slot.essential:
                assert slot.requirement_kind, (
                    f"{area.area_id}.{slot.slot_id} is essential and"
                    " names no requirement kind"
                )
                assert slot.requirement_kind in v1.REQUIREMENT_KINDS, (
                    f"{area.area_id}.{slot.slot_id} names the unknown"
                    f" kind {slot.requirement_kind!r}"
                )
            else:
                assert slot.requirement_kind in v1.REQUIREMENT_KINDS | {None}

    # essential and optional both exist: the completion gate has teeth
    essentials = [s for a in areas for s in a.slots if s.essential]
    optionals = [s for a in areas for s in a.slots if not s.essential]
    assert essentials and optionals

    # the released object is immutable: dataclass fields refuse writes,
    # and so does the tuple that carries the areas
    area = areas[0]
    slot = area.slots[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        area.title = "tampered"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        slot.essential = False  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        framework.version = "v2"  # type: ignore[misc]
    with pytest.raises(TypeError):
        framework.areas[0] = area  # type: ignore[index]


# The four slot states of AC-2, as the coverage module names them.
STATE_NAMES = ("unaddressed", "partial", "covered", "unresolved")


def _import_is_forbidden(module: str) -> bool:
    """Return whether one imported module is forbidden for the engine.

    Args:
        module: The dotted module name as imported.

    Returns:
        True when the module's root is a forbidden root (database, web,
        HTTP, model provider), or when it is an ``app.`` import that
        leaves the ``app.discovery`` package.
    """
    parts = module.split(".")
    if parts[0] in FORBIDDEN_IMPORT_ROOTS:
        return True
    return parts[0] == "app" and parts[:2] != ["app", "discovery"]


def _purity_offenders(package_dir: Path) -> list[str]:
    """Return every forbidden import found under the discovery package.

    Walks the syntax tree of every Python file under *package_dir* and
    collects ``import`` / ``from`` statements the engine may not make.

    Args:
        package_dir: The directory holding the discovery package.

    Returns:
        The offending imports, as ``file:line: module`` strings.
    """
    offenders: list[str] = []
    for path in sorted(package_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _import_is_forbidden(alias.name):
                        offenders.append(
                            f"{path.name}:{node.lineno}: {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level:  # a relative import: resolve the package
                    module = f"app.discovery.{module}"
                if module and _import_is_forbidden(module):
                    offenders.append(
                        f"{path.name}:{node.lineno}: {module}")
    return offenders


def _requirement(
        slot_id: str, status: str,
        area_id: str = "functional_requirements") -> object:
    """Build one coverage input requirement for *slot_id*.

    Args:
        slot_id: The slot the requirement addresses.
        status: One of the six requirement statuses.
        area_id: The area the slot belongs to.

    Returns:
        A ``CoverageRequirement`` input record.
    """
    from app.discovery.coverage import CoverageRequirement

    return CoverageRequirement(
        area_id=area_id, slot_id=slot_id, status=status)


def _question(
        slot_id: str, status: str,
        area_id: str = "functional_requirements") -> object:
    """Build one coverage input question for *slot_id*.

    Args:
        slot_id: The slot the question is about.
        status: One of the four open-question statuses.
        area_id: The area the slot belongs to.

    Returns:
        A ``CoverageQuestion`` input record.
    """
    from app.discovery.coverage import CoverageQuestion

    return CoverageQuestion(
        area_id=area_id, slot_id=slot_id, status=status)


def _snapshot(framework: object, requirements: list[object],
              questions: list[object]) -> object:
    """Run ``compute_coverage`` over the given inputs.

    Args:
        framework: The released framework object.
        requirements: The requirement records.
        questions: The open-question records.

    Returns:
        The ``CoverageSnapshot``.
    """
    from app.discovery.coverage import compute_coverage

    return compute_coverage(framework, requirements, questions)


def _slot_state(snapshot: object, area_id: str, slot_id: str) -> str:
    """Return one slot's state from a snapshot.

    Args:
        snapshot: A ``CoverageSnapshot``.
        area_id: The area holding the slot.
        slot_id: The slot to read.

    Returns:
        The slot's state value as a plain string.
    """
    for area in snapshot.area_states:  # type: ignore[attr-defined]
        if area.area_id == area_id:
            for slot in area.slot_states:
                if slot.slot_id == slot_id:
                    return str(slot.state)
    raise AssertionError(f"no slot {area_id}.{slot_id} in the snapshot")


def _area_state(snapshot: object, area_id: str) -> str:
    """Return one area's rolled-up state from a snapshot.

    Args:
        snapshot: A ``CoverageSnapshot``.
        area_id: The area to read.

    Returns:
        The area's state value as a plain string.
    """
    for area in snapshot.area_states:  # type: ignore[attr-defined]
        if area.area_id == area_id:
            return str(area.state)
    raise AssertionError(f"no area {area_id} in the snapshot")


def test_ac_2() -> None:
    """AC-2: coverage is pure, documented, deterministic and monotonic.

    An AST proof over the whole ``discovery`` package first: the engine
    imports no database, ORM, migration, web, HTTP or model-provider
    module, and nothing from the application outside its own package.
    Then the slot-state rules, one scenario each; the area roll-up; the
    missing-essential list in framework order; determinism under input
    permutation; monotonicity under confirmation; and the frozen
    snapshot.
    """
    from app.discovery.framework import v1

    # purity: the engine reaches nothing but stdlib, pydantic and itself
    assert DISCOVERY_DIR.is_dir(), "the discovery package does not exist"
    offenders = _purity_offenders(DISCOVERY_DIR)
    assert not offenders, (
        f"the discovery engine imports forbidden modules: {offenders}"
    )

    slot = "core_functions"
    area = "functional_requirements"

    # --- the slot-state rules, one scenario each ---------------------
    scenarios: list[tuple[str, list[object], list[object], str]] = [
        # nothing addressing the slot
        ("nothing", [], [], "unaddressed"),
        # a rejected requirement contributes nothing
        ("rejected only", [_requirement(slot, "rejected")], [],
         "unaddressed"),
        # an unanswered question alone adds no content
        ("open question only", [], [_question(slot, "open")],
         "unaddressed"),
        # answered or dismissed questions neither block nor address
        ("answered question only", [], [_question(slot, "answered")],
         "unaddressed"),
        ("dismissed question only", [], [_question(slot, "dismissed")],
         "unaddressed"),
        # unconfirmed content
        ("proposed only", [_requirement(slot, "proposed")], [],
         "partial"),
        ("assumed only", [_requirement(slot, "assumed")], [], "partial"),
        ("proposed beside an open clarification",
         [_requirement(slot, "proposed")], [_question(slot, "open")],
         "partial"),
        # verified content, with and without a blocker
        ("confirmed only", [_requirement(slot, "confirmed")], [],
         "covered"),
        ("derived only", [_requirement(slot, "derived")], [], "covered"),
        ("confirmed beside an answered question",
         [_requirement(slot, "confirmed")], [_question(slot, "answered")],
         "covered"),
        ("confirmed beside an open clarification",
         [_requirement(slot, "confirmed")], [_question(slot, "open")],
         "partial"),
        ("rejected beside a confirmed",
         [_requirement(slot, "rejected"),
          _requirement(slot, "confirmed")], [], "covered"),
        # explicit unresolved marks
        ("unresolved requirement only", [_requirement(slot, "unresolved")],
         [], "unresolved"),
        ("unresolved question only", [], [_question(slot, "unresolved")],
         "unresolved"),
        ("unresolved beside confirmed",
         [_requirement(slot, "unresolved"),
          _requirement(slot, "confirmed")], [], "covered"),
        ("unresolved beside confirmed and an open clarification",
         [_requirement(slot, "unresolved"),
          _requirement(slot, "confirmed")], [_question(slot, "open")],
         "partial"),
        # the blocking rule is symmetric: an open clarification
        # degrades an unresolved mark exactly as it degrades a
        # confirmed one — otherwise confirming a requirement beside
        # both questions would LOWER the slot's rank
        ("unresolved requirement beside an open clarification",
         [_requirement(slot, "unresolved")], [_question(slot, "open")],
         "partial"),
        ("proposed beside unresolved and open questions",
         [_requirement(slot, "proposed")],
         [_question(slot, "unresolved"), _question(slot, "open")],
         "partial"),
        ("unresolved question beside an open question", [],
         [_question(slot, "unresolved"), _question(slot, "open")],
         "partial"),
    ]
    for name, requirements, questions, expected in scenarios:
        snapshot = _snapshot(
            v1.FRAMEWORK_V1, requirements, questions)
        assert _slot_state(snapshot, area, slot) == expected, (
            f"scenario {name!r}: expected {expected}, got"
            f" {_slot_state(snapshot, area, slot)}"
        )

    # --- the area roll-up: weakest slot wins, settled ranks tie ------
    # functional_requirements holds four slots; drive them deliberately
    rollups: list[tuple[dict[str, str], str]] = [
        ({"core_functions": "covered", "key_features": "covered",
          "automation_processes": "covered", "error_handling": "covered"},
         "covered"),
        ({"core_functions": "covered", "key_features": "unresolved",
          "automation_processes": "covered", "error_handling": "covered"},
         "unresolved"),
        ({"core_functions": "covered", "key_features": "partial",
          "automation_processes": "covered", "error_handling": "covered"},
         "partial"),
        ({"core_functions": "covered", "key_features": "unaddressed",
          "automation_processes": "covered", "error_handling": "covered"},
         "unaddressed"),
        ({"core_functions": "unaddressed", "key_features": "unaddressed",
          "automation_processes": "unaddressed",
          "error_handling": "unaddressed"}, "unaddressed"),
    ]
    for states, expected in rollups:
        requirements: list[object] = []
        questions: list[object] = []
        for slot_id, state in states.items():
            if state == "covered":
                requirements.append(_requirement(slot_id, "confirmed"))
            elif state == "partial":
                requirements.append(_requirement(slot_id, "proposed"))
            elif state == "unresolved":
                questions.append(_question(slot_id, "unresolved"))
        snapshot = _snapshot(v1.FRAMEWORK_V1, requirements, questions)
        assert _area_state(snapshot, area) == expected, (
            f"roll-up {states}: expected {expected}, got"
            f" {_area_state(snapshot, area)}"
        )

    # --- missing essential slots, in framework order -----------------
    snapshot = _snapshot(v1.FRAMEWORK_V1, [], [])
    missing = list(
        snapshot.missing_essential_slots  # type: ignore[attr-defined]
    )
    essential_ids = [
        s.slot_id for a in v1.FRAMEWORK_V1.areas for s in a.slots
        if s.essential
    ]
    assert missing == essential_ids, (
        "with no input every essential slot must be missing, in"
        " framework order"
    )
    # covering one essential slot removes exactly it; an explicitly
    # unresolved one is not missing either
    snapshot = _snapshot(
        v1.FRAMEWORK_V1,
        [_requirement("core_functions", "confirmed"),
         _requirement("key_features", "unresolved")],
        [],
    )
    assert list(
        snapshot.missing_essential_slots  # type: ignore[attr-defined]
    ) == [s for s in essential_ids
          if s not in ("core_functions", "key_features")]

    # --- determinism: input order never changes the snapshot ---------
    requirements = [
        _requirement("core_functions", "proposed"),
        _requirement("key_features", "confirmed"),
        _requirement("error_handling", "rejected"),
        _requirement("automation_processes", "assumed"),
    ]
    questions = [
        _question("core_functions", "open"),
        _question("error_handling", "unresolved"),
    ]
    baseline = _snapshot(v1.FRAMEWORK_V1, requirements, questions)
    generator = random.Random(20261214)
    for _ in range(20):
        shuffled_requirements = list(requirements)
        shuffled_questions = list(questions)
        generator.shuffle(shuffled_requirements)
        generator.shuffle(shuffled_questions)
        assert _snapshot(
            v1.FRAMEWORK_V1, shuffled_requirements, shuffled_questions
        ) == baseline, "compute_coverage depends on input order"

    # --- monotonicity: confirming never lowers the rank ---------------
    # rank: unaddressed < partial < unresolved = covered. Without an
    # open clarification on the slot, adding a confirmed requirement or
    # moving one to confirmed never lowers the slot's rank; with an open
    # clarification the confirmed slot is partial — the one documented
    # exception — and never below partial.
    rank = {"unaddressed": 0, "partial": 1, "unresolved": 2, "covered": 2}
    seeds: list[tuple[str, list[object], list[object]]] = [
        ("empty", [], []),
        ("rejected", [_requirement(slot, "rejected")], []),
        ("proposed", [_requirement(slot, "proposed")], []),
        ("assumed", [_requirement(slot, "assumed")], []),
        ("unresolved", [_requirement(slot, "unresolved")], []),
        ("open question", [], [_question(slot, "open")]),
        ("proposed and open",
         [_requirement(slot, "proposed")], [_question(slot, "open")]),
        ("unresolved requirement and open",
         [_requirement(slot, "unresolved")], [_question(slot, "open")]),
        ("unresolved question and open", [],
         [_question(slot, "unresolved"), _question(slot, "open")]),
    ]
    for name, seed_requirements, seed_questions in seeds:
        before = _slot_state(
            _snapshot(v1.FRAMEWORK_V1, seed_requirements, seed_questions),
            area, slot)
        # add a confirmed requirement
        after_add = _slot_state(
            _snapshot(
                v1.FRAMEWORK_V1,
                [*seed_requirements, _requirement(slot, "confirmed")],
                seed_questions),
            area, slot)
        assert rank[after_add] >= rank[before], (
            f"seed {name!r}: adding confirmed moved {before} to"
            f" {after_add}"
        )
        # move a proposed requirement to confirmed
        moved = [
            _requirement(slot, "confirmed") if str(
                getattr(r, "status", "")) == "proposed" else r
            for r in seed_requirements
        ]
        if moved != seed_requirements:
            after_move = _slot_state(
                _snapshot(v1.FRAMEWORK_V1, moved, seed_questions),
                area, slot)
            assert rank[after_move] >= rank[before], (
                f"seed {name!r}: moving proposed to confirmed moved"
                f" {before} to {after_move}"
            )
    # the carve-out itself, pinned: a confirmed requirement beside an
    # open clarification is partial, never below it — the one way a
    # confirmed slot does not reach covered
    assert _slot_state(
        _snapshot(v1.FRAMEWORK_V1, [_requirement(slot, "confirmed")],
                  [_question(slot, "open")]),
        area, slot) == "partial"

    # the snapshot names the framework version it was computed with
    assert str(
        baseline.framework_version  # type: ignore[attr-defined]
    ) == "v1"

    # the snapshot is frozen
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="frozen"):
        baseline.framework_version = "v9"  # type: ignore[misc]

    # inputs are validated: an unknown slot or area is refused loudly,
    # and so is an unknown status
    from app.discovery.coverage import compute_coverage

    with pytest.raises(ValueError, match="no slot"):
        compute_coverage(
            v1.FRAMEWORK_V1,
            [_requirement("no_such_slot", "proposed")], [])
    with pytest.raises(ValueError, match="area"):
        compute_coverage(
            v1.FRAMEWORK_V1,
            [_requirement("core_functions", "proposed",
                          area_id="wrong_area")], [])
    with pytest.raises(ValidationError):
        _requirement(slot, "finalised")  # type: ignore[arg-type]


# The six statuses and three actor kinds under test.
ALL_STATUSES = (
    "confirmed", "derived", "proposed", "assumed", "unresolved", "rejected",
)
ALL_ACTORS = ("job", "client", "org_member")

# The closed transition table of ARCHITECTURE.md §5, as this test
# pins it: (from, to) -> the actors allowed to make that move. A cell
# missing from the mapping allows nobody. ``None`` means creation.
PINNED_TRANSITIONS: dict[tuple[str | None, str], frozenset[str]] = {
    (None, "proposed"): frozenset({"job", "org_member"}),
    (None, "derived"): frozenset({"job"}),
    (None, "unresolved"): frozenset({"job"}),
    (None, "confirmed"): frozenset({"org_member"}),
    (None, "assumed"): frozenset(),
    (None, "rejected"): frozenset(),
    ("proposed", "derived"): frozenset({"job"}),
    ("proposed", "confirmed"): frozenset({"client", "org_member"}),
    ("proposed", "assumed"): frozenset({"job", "org_member"}),
    ("proposed", "rejected"): frozenset({"client", "org_member"}),
    ("derived", "confirmed"): frozenset({"client", "org_member"}),
    ("derived", "assumed"): frozenset({"job", "org_member"}),
    ("derived", "rejected"): frozenset({"client", "org_member"}),
    ("unresolved", "confirmed"): frozenset({"client", "org_member"}),
    ("unresolved", "assumed"): frozenset({"job", "org_member"}),
    ("unresolved", "rejected"): frozenset({"client", "org_member"}),
    ("assumed", "confirmed"): frozenset({"client", "org_member"}),
    ("assumed", "rejected"): frozenset({"client", "org_member"}),
    ("confirmed", "rejected"): frozenset({"client", "org_member"}),
}


def _cell_allowed(from_status: str | None, to_status: str,
                  actor: str) -> bool:
    """Return whether the pinned table allows one matrix cell.

    Args:
        from_status: The status moved from, or ``None`` for creation.
        to_status: The status moved to.
        actor: The actor kind asking to make the move.

    Returns:
        True when the pinned transition table admits the move.
    """
    return actor in PINNED_TRANSITIONS.get((from_status, to_status),
                                           frozenset())


def test_ac_3() -> None:
    """AC-3: the status transition table is closed, exhaustive, humane-only.

    Every ``(from_status, to_status, actor)`` cell of the matrix —
    creation included, ``rejected`` as a source included — is checked
    against a locally pinned copy of ``ARCHITECTURE.md`` §5. A job can
    never create or set a ``confirmed`` requirement from any starting
    status; ``rejected`` is terminal for every actor; a human actor is
    refused without an explicit ``actor_user_id``; a job is refused with
    one; and the error is the dedicated subclass of ``ValueError``.
    """
    from app.discovery import statuses

    assert issubclass(
        statuses.IllegalStatusTransitionError, ValueError)

    # every status and actor is a string enum member set
    assert [s.value for s in statuses.RequirementStatus] == list(
        ALL_STATUSES)
    assert sorted(a.value for a in statuses.ActorKind) == sorted(
        ALL_ACTORS)

    user = uuid.uuid4()

    # an allowed cell passes and a forbidden cell raises, with the
    # human actors identified and the job anonymous. ``None`` as a
    # target is part of the matrix: it names no status, so it must be
    # refused as an illegal transition, not crash or vanish under -O
    for from_status in (None, *ALL_STATUSES):
        for to_status in (None, *ALL_STATUSES):
            for actor in ALL_ACTORS:
                allowed = _cell_allowed(from_status, to_status, actor)
                actor_user_id = user if actor != "job" else None
                if allowed:
                    statuses.assert_transition(
                        from_status, to_status, actor, actor_user_id)
                else:
                    with pytest.raises(
                            statuses.IllegalStatusTransitionError):
                        statuses.assert_transition(
                            from_status, to_status, actor, actor_user_id)

    # the job path can never confirm: creation and every source status
    # are refused (Invariant 2 of CLAUDE.md)
    with pytest.raises(statuses.IllegalStatusTransitionError):
        statuses.assert_transition(None, "confirmed", "job")
    for from_status in ALL_STATUSES:
        with pytest.raises(statuses.IllegalStatusTransitionError):
            statuses.assert_transition(from_status, "confirmed", "job")

    # rejected is terminal for every actor
    for actor in ALL_ACTORS:
        for to_status in ALL_STATUSES:
            with pytest.raises(statuses.IllegalStatusTransitionError):
                statuses.assert_transition(
                    "rejected", to_status, actor,
                    user if actor != "job" else None)

    # a human actor is identified or refused; a job is anonymous or
    # refused — even for a move the table allows
    for actor in ("client", "org_member"):
        with pytest.raises(statuses.IllegalStatusTransitionError):
            statuses.assert_transition(
                "proposed", "confirmed", actor, None)
        with pytest.raises(statuses.IllegalStatusTransitionError):
            statuses.assert_transition(None, "proposed", actor, None)
        with pytest.raises(statuses.IllegalStatusTransitionError):
            statuses.assert_transition(
                "proposed", "confirmed", actor, "not-a-uuid")
    with pytest.raises(statuses.IllegalStatusTransitionError):
        statuses.assert_transition(
            "proposed", "derived", "job", user)

    # the table itself is published and immutable, and it allows no
    # move the pinned table forbids
    published = statuses.ALLOWED_TRANSITIONS
    for (from_status, to_status), actors in published.items():
        for actor in actors:
            assert _cell_allowed(
                from_status.value if from_status is not None else None,
                to_status.value, actor.value), (
                f"the module allows a move the pinned table forbids:"
                f" {from_status} -> {to_status} by {actor}"
            )
    # and complete: every pinned cell is admitted by the module
    for (from_status, to_status), actors in PINNED_TRANSITIONS.items():
        for actor in actors:
            statuses.assert_transition(from_status, to_status, actor, user
                                       if actor != "job" else None)
    with pytest.raises(TypeError):
        published[(None, "proposed")] = frozenset()  # type: ignore[index]


# --- WO-11 Slice S2: the turn planner and the completion gate ------------


def _snapshot_states(
        states: dict[str, str], default: str = "covered") -> object:
    """Build a snapshot whose slots hold exactly the given states.

    Args:
        states: The slot ids whose state differs from *default*, mapped
            to ``covered``, ``partial``, ``unresolved`` or
            ``unaddressed``. Every key must name a slot of framework
            v1: a mistyped id would silently mean ``covered`` and make
            "X is not on the agenda" assertions pass for the wrong
            reason, so the helper refuses it.
        default: The state every unlisted slot holds; ``covered``
            builds a nearly settled project, ``unaddressed`` an
            untouched one.

    Returns:
        The ``CoverageSnapshot``: a covered slot from a confirmed
        requirement, a partial one from a proposed requirement, an
        unresolved one from an unresolved question, an unaddressed one
        from nothing at all.
    """
    from app.discovery.framework import v1

    known_slot_ids = {
        slot.slot_id
        for area in v1.FRAMEWORK_V1.areas
        for slot in area.slots
    }
    unknown = set(states) - known_slot_ids
    assert not unknown, (
        f"slot ids no framework v1 slot carries: {sorted(unknown)}"
    )
    requirements: list[object] = []
    questions: list[object] = []
    for area in v1.FRAMEWORK_V1.areas:
        for slot in area.slots:
            state = states.get(slot.slot_id, default)
            if state == "covered":
                requirements.append(
                    _requirement(slot.slot_id, "confirmed", area.area_id))
            elif state == "partial":
                requirements.append(
                    _requirement(slot.slot_id, "proposed", area.area_id))
            elif state == "unresolved":
                questions.append(
                    _question(slot.slot_id, "unresolved", area.area_id))
            elif state != "unaddressed":
                raise AssertionError(f"unknown state {state!r} in helper")
    return _snapshot(v1.FRAMEWORK_V1, requirements, questions)


def _finding(finding_type: str, status: str = "open",
             slot_id: str | None = None,
             finding_id: str | None = None) -> object:
    """Build one planner finding input record.

    Args:
        finding_type: One of the seven finding types of PRD §4.3.
        status: ``open``, ``resolved`` or ``dismissed``.
        slot_id: The slot the finding is about, or ``None`` for a
            project-level finding.
        finding_id: The finding's identifier, when the caller has one;
            what lets the phrasing layer tell two findings of one type
            on one slot apart.

    Returns:
        A ``PlannerFinding`` input record.
    """
    from app.discovery.planner import PlannerFinding

    return PlannerFinding(
        finding_type=finding_type, status=status, slot_id=slot_id,
        finding_id=finding_id)


def _planner_forbidden_uses(path: Path) -> list[str]:
    """Return every clock read or chance draw in the planner's AST.

    Walks the module's syntax tree — a word in a comment proves nothing
    either way — binding-aware, so an import alias cannot smuggle a
    banned name in (``import random as rnd``, ``from datetime import
    datetime as dt``, ``from uuid import uuid4 as mint``). Flagged:
    every import of the clock and chance modules (``datetime``,
    ``time``, ``random``, ``secrets``) and of the chance functions
    they export, any call through one of those bindings, ``os.urandom``
    and the id-minting calls ``uuid.uuid4`` / ``uuid.uuid1`` however
    bound. The ``uuid`` import itself is not banned — the module
    parses existing ids, it must never mint one.

    Args:
        path: The planner module to read.

    Returns:
        The offending uses, as ``file:line: what`` strings.
    """
    banned_roots = {"datetime", "time", "random", "secrets"}
    minted_calls = {"uuid4", "uuid1"}
    tree = ast.parse(path.read_text(encoding="utf-8"))
    # names the module binds to banned modules or minting functions
    banned_locals: set[str] = set()
    uuid_locals: set[str] = set()
    uses: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                local = alias.asname or root
                if root in banned_roots:
                    banned_locals.add(local)
                    uses.append(
                        f"{path.name}:{node.lineno}: import {alias.name}")
                elif root == "uuid":
                    uuid_locals.add(local)
        elif isinstance(node, ast.ImportFrom):
            module_root = (node.module or "").split(".")[0]
            for alias in node.names:
                local = alias.asname or alias.name
                if module_root in banned_roots or (
                        module_root == "uuid"
                        and alias.name in minted_calls):
                    banned_locals.add(local)
                    uses.append(
                        f"{path.name}:{node.lineno}: from {node.module}"
                        f" import {alias.name}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                if func.id in banned_locals or func.id in banned_roots \
                        or func.id in minted_calls:
                    uses.append(
                        f"{path.name}:{node.lineno}: call {func.id}(...)")
            elif isinstance(func, ast.Attribute) \
                    and isinstance(func.value, ast.Name):
                root = func.value.id
                if root in banned_locals or root in banned_roots or (
                        root in uuid_locals | {"uuid"}
                        and func.attr in minted_calls) or (
                        root == "os" and func.attr == "urandom"):
                    uses.append(
                        f"{path.name}:{node.lineno}: call"
                        f" {root}.{func.attr}(...)")
    return uses


def _plan(coverage: object, recent_slots: tuple[str, ...] = (),
          findings: tuple[object, ...] = ()) -> object:
    """Run ``plan_next`` over the given inputs.

    Args:
        coverage: The ``CoverageSnapshot`` to plan from.
        recent_slots: The slots the preceding turn targeted.
        findings: The finding records.

    Returns:
        The ``TurnPlan``.
    """
    from app.discovery.planner import plan_next

    return plan_next(coverage, recent_slots, findings)


def test_ac_4() -> None:
    """AC-4: the planner prefers, protects, mentions and stays put.

    The preference order one layer at a time (open contradictions, then
    uncovered essential slots, then the partial slots of partial
    areas); the two-turn rule at its boundary — a covered slot the
    preceding turn targeted is never re-targeted, anything earlier is
    eligible again, and a partial slot is never protected; the mention
    order — an open contradiction first, then an open clarification,
    and never a resolved or dismissed finding; determinism under
    permutation of every input; degenerate inputs as ordinary cases;
    and the module text itself free of any clock or chance source.
    """
    from pydantic import ValidationError

    # --- the module: no clock read, no chance source ---------------------
    # The import scan of test_ac_2 cannot see a forbidden *use* of the
    # standard library, so this walks the planner's own syntax tree:
    # no import of a clock or chance module, no call on one, and no
    # os.urandom — a word in a comment proves nothing either way.
    uses = _planner_forbidden_uses(DISCOVERY_DIR / "planner.py")
    assert not uses, (
        f"planner.py reads the wall clock or draws from chance: {uses}"
    )

    # --- the preference order, one layer at a time ----------------------
    # a contradiction outranks an uncovered essential slot, both as a
    # mention and as the turn's first slot
    snapshot = _snapshot_states({"core_functions": "unaddressed"})
    plan = _plan(snapshot, (), (_finding("contradiction",
                                         slot_id="key_features"),))
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["key_features", "core_functions"], (
        "an open contradiction must be addressed before an uncovered"
        " essential slot"
    )
    assert [f.finding_type for f in  # type: ignore[attr-defined,union-attr]
            plan.must_mention] == ["contradiction"]
    # with no contradiction, an uncovered essential slot comes before a
    # partial area's partial slot
    snapshot = _snapshot_states({"core_functions": "unaddressed",
                                 "cost_of_inaction": "partial"})
    plan = _plan(snapshot)
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["core_functions", "cost_of_inaction"], (
        "an uncovered essential slot must be addressed before the"
        " partial slot of a partial area"
    )
    # with nothing essential missing, a partial area is addressed
    snapshot = _snapshot_states({"cost_of_inaction": "partial"})
    plan = _plan(snapshot)
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["cost_of_inaction"]
    # two open contradictions on different slots: the one earlier in
    # framework order comes first, in the agenda and in the mentions
    snapshot = _snapshot_states({})
    plan = _plan(snapshot, (), (
        _finding("contradiction", slot_id="core_functions"),
        _finding("contradiction", slot_id="problem_statement"),
    ))
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["problem_statement", "core_functions"]
    assert [f.slot_id for f in  # type: ignore[attr-defined,union-attr]
            plan.must_mention] == ["problem_statement", "core_functions"]

    # --- the two-turn rule at its boundary --------------------------------
    # "the last two turns" are the exchange being planned and the turn
    # before it; recent_slots carries exactly that preceding turn's
    # targets, so a covered slot it names is protected and a slot not
    # carried — targeted two turns ago, three, any distance — is not
    snapshot = _snapshot_states({})
    contradiction = (_finding("contradiction", slot_id="key_features"),)
    plan = _plan(snapshot, (), contradiction)
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["key_features"], (
        "a slot not in the previous turn's targets is eligible"
    )
    assert list(plan.do_not_ask_again) == []  # type: ignore[attr-defined]
    plan = _plan(snapshot, ("key_features",), contradiction)
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == [], "a covered slot targeted one turn ago must not be re-targeted"
    assert list(
        plan.do_not_ask_again  # type: ignore[attr-defined]
    ) == ["key_features"], "the protected slot must be published"
    assert [f.slot_id for f in  # type: ignore[attr-defined,union-attr]
            plan.must_mention] == ["key_features"], (
        "protection suppresses re-targeting, never the mention"
    )
    # duplicating the recent slot changes nothing
    plan = _plan(snapshot, ("key_features", "key_features"), contradiction)
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == []
    # another covered slot in recent_slots protects only itself
    plan = _plan(snapshot, ("error_handling",), contradiction)
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["key_features"]
    assert list(
        plan.do_not_ask_again  # type: ignore[attr-defined]
    ) == ["error_handling"]
    # a caller passing two turns of covered targets — the reading the
    # architecture's wording could suggest — protects them all: the
    # rule is membership in recent_slots, and over-passing fails safe
    # (asks less, never wrongly ends the interview, never re-pesters);
    # the contract says pass exactly the previous turn's targets
    plan = _plan(
        snapshot, ("key_features", "error_handling"), contradiction)
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == []
    assert list(
        plan.do_not_ask_again  # type: ignore[attr-defined]
    ) == ["key_features", "error_handling"]
    # a partial slot targeted by the preceding turn is NOT protected:
    # it is unsettled, and the interview's job is to return to it
    snapshot = _snapshot_states({"cost_of_inaction": "partial"})
    plan = _plan(snapshot, ("cost_of_inaction",))
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["cost_of_inaction"], (
        "a partial slot must stay eligible even when just targeted"
    )
    assert list(plan.do_not_ask_again) == []  # type: ignore[attr-defined]

    # --- the mention order and membership ---------------------------------
    snapshot = _snapshot_states({})
    plan = _plan(snapshot, (), (
        _finding("contradiction", slot_id="key_features"),
        _finding("ambiguity", slot_id="core_functions"),
        _finding("ambiguity"),
        _finding("security_privacy_risk", slot_id="error_handling"),
        _finding("contradiction", status="resolved",
                 slot_id="automation_processes"),
        _finding("ambiguity", status="dismissed", slot_id="budget"),
    ))
    assert [
        (f.finding_type, f.slot_id)  # type: ignore[union-attr]
        for f in plan.must_mention  # type: ignore[attr-defined]
    ] == [
        ("contradiction", "key_features"),
        ("ambiguity", "core_functions"),
        ("ambiguity", None),
        ("security_privacy_risk", "error_handling"),
    ], "open contradictions first, then clarifications, then the rest;" \
       " a finding with no slot comes last in its group; resolved and" \
       " dismissed findings are never mentioned"
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["key_features"], "only a contradiction's slot joins the agenda"
    # a duplicate identical record mentions twice but targets once
    plan = _plan(snapshot, (), (
        _finding("contradiction", slot_id="key_features"),
        _finding("contradiction", slot_id="key_features"),
    ))
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["key_features"]
    assert len(
        plan.must_mention  # type: ignore[attr-defined]
    ) == 2
    # two findings of one type on one slot are told apart by their
    # finding_id — the phrasing layer names the one to raise — and the
    # id gives the mention order its final tie-break
    plan = _plan(snapshot, (), (
        _finding("ambiguity", slot_id="budget", finding_id="f-second"),
        _finding("ambiguity", slot_id="budget", finding_id="a-first"),
    ))
    assert [f.finding_id for f in  # type: ignore[union-attr]
            plan.must_mention] == ["a-first", "f-second"], (
        "mentions of equal rank, slot and type must order by finding_id"
    )
    # a finding id arrives as a UUID or as its string — the findings
    # table's id is a UUID — and both give the same canonical record,
    # so a caller passing row.id straight through is not refused for
    # the type alone and never needs to bypass validation
    finding_uuid = uuid.uuid4()
    from_uuid = _finding("contradiction", slot_id="key_features",
                         finding_id=finding_uuid)
    from_text = _finding("contradiction", slot_id="key_features",
                         finding_id=str(finding_uuid))
    assert from_uuid == from_text
    plan = _plan(snapshot, (), (from_uuid,))
    assert [f.finding_id for f in  # type: ignore[union-attr]
            plan.must_mention] == [str(finding_uuid)], (
        "the mention must carry the canonical string form"
    )
    # a project-level finding has no slot to target: it is raised
    # through the mention alone, and the coming reply must lead with
    # it (the gate keeps refusing while it stays open — AC-5)
    plan = _plan(snapshot, (), (_finding("contradiction"),))
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == []
    assert [(f.finding_type, f.slot_id)  # type: ignore[union-attr]
            for f in plan.must_mention] == [("contradiction", None)]

    # --- degenerate inputs are ordinary cases -----------------------------
    from app.discovery.framework import v1

    essential_ids = [
        slot.slot_id for area in v1.FRAMEWORK_V1.areas
        for slot in area.slots if slot.essential
    ]
    # untouched project: the whole essential agenda, in framework order
    plan = _plan(_snapshot_states({}, default="unaddressed"))
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == essential_ids
    assert list(plan.must_mention) == []  # type: ignore[attr-defined]
    assert list(plan.do_not_ask_again) == []  # type: ignore[attr-defined]
    # nothing left to ask: an empty agenda — whether the interview may
    # end is the gate's judgement (AC-5), never the plan's
    plan = _plan(_snapshot_states({}))
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == []
    assert list(plan.must_mention) == []  # type: ignore[attr-defined]
    assert str(
        plan.framework_version  # type: ignore[attr-defined]
    ) == "v1"

    # --- the plan is frozen, and names its framework version -------------
    plan = _plan(_snapshot_states({"cost_of_inaction": "partial"}))
    with pytest.raises(ValidationError, match="frozen"):
        plan.slots_to_address = ("budget",)  # type: ignore[misc]

    # --- inputs are validated ---------------------------------------------
    with pytest.raises(ValidationError):
        _finding("nonsense")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _finding("contradiction", status="closed")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _finding("contradiction", slot_id="")
    # the snapshot helper itself refuses a mistyped slot id, which
    # would otherwise silently mean covered
    with pytest.raises(AssertionError, match="no framework v1 slot"):
        _snapshot_states({"no_such_slot": "partial"})
    snapshot = _snapshot_states({})
    with pytest.raises(ValueError, match="no slot"):
        _plan(snapshot, (), (_finding("contradiction",
                                      slot_id="no_such_slot"),))
    with pytest.raises(ValueError, match="no slot"):
        _plan(snapshot, ("no_such_slot",))

    # --- the boundary: inputs are validated, never half-read ---------------
    # A raw row or a string-attribute object carries plain strings,
    # and a plain string slips past an identity test — the
    # contradiction would vanish and the gate fail open (round-1
    # finding 1, reproduced live). Anything the adapter cannot
    # validate stops the call; proper data passes.
    import types

    from app.models.findings import Finding

    row_like = types.SimpleNamespace(
        finding_type="contradiction", status="open",
        slot_id="key_features")
    with pytest.raises(ValidationError):
        _plan(snapshot, (), (row_like,))
    row = Finding(
        organisation_id=uuid.uuid4(), project_id=uuid.uuid4(),
        finding_type="contradiction", severity="high",
        summary="two confirmed statements disagree",
        status="open", slot_id="key_features")
    with pytest.raises(ValidationError):
        _plan(snapshot, (), (row,))
    # a mapping of valid values is validated and honoured: the
    # contradiction is addressed and mentioned
    plan = _plan(snapshot, (), ({
        "finding_type": "contradiction", "status": "open",
        "slot_id": "key_features", "finding_id": "from-a-dict"},))
    assert list(
        plan.slots_to_address  # type: ignore[attr-defined]
    ) == ["key_features"]
    assert [f.finding_id for f in  # type: ignore[union-attr]
            plan.must_mention] == ["from-a-dict"]
    # a finding that validates but names no snapshot slot still raises
    with pytest.raises(ValueError, match="no slot"):
        _plan(snapshot, (), ({
            "finding_type": "contradiction", "status": "open",
            "slot_id": "no_such_slot"},))
    # recent_slots is validated the same way: every entry a string
    with pytest.raises(ValidationError):
        _plan(snapshot, (object(),), ())

    # --- determinism under permutation of every input --------------------
    snapshot = _snapshot_states({
        "core_functions": "unaddressed",
        "cost_of_inaction": "partial",
        "budget": "unresolved",
        "success_criteria": "partial",
    })
    findings = (
        _finding("contradiction", slot_id="problem_statement"),
        _finding("contradiction", slot_id="core_functions"),
        _finding("ambiguity", slot_id="key_features"),
        _finding("missing_essential", slot_id="budget"),
        _finding("security_privacy_risk", slot_id="error_handling"),
        _finding("unclear_boundary", status="resolved",
                 slot_id="target_launch_date"),
        _finding("unrealistic_expectation"),
        _finding("unclear_acceptance", status="dismissed",
                 slot_id="success_metrics"),
    )
    recent = ("key_features", "error_handling")
    baseline = _plan(snapshot, recent, findings)
    cases = (
        (snapshot, recent, findings),
        (_snapshot_states({}), (), (
            _finding("contradiction", slot_id="core_functions"),
            _finding("contradiction", slot_id="problem_statement"),
        )),
    )
    generator = random.Random(20261215)
    comparisons = 0
    for case_snapshot, case_recent, case_findings in cases:
        expected = _plan(case_snapshot, case_recent, case_findings)
        for _ in range(15):
            shuffled_findings = list(case_findings)
            shuffled_recent = list(case_recent)
            generator.shuffle(shuffled_findings)
            generator.shuffle(shuffled_recent)
            assert _plan(
                case_snapshot, tuple(shuffled_recent),
                tuple(shuffled_findings)) == expected, (
                "plan_next depends on the order of its inputs"
            )
            comparisons += 1
    assert comparisons >= 20, "the permutation attack must run wide"
    # the second case, stated the other way around, gives the same plan
    assert _plan(_snapshot_states({}), (), (
        _finding("contradiction", slot_id="problem_statement"),
        _finding("contradiction", slot_id="core_functions"),
    )) == _plan(*cases[1])
    # one-shot iterables are consumed once and correctly
    assert _plan(
        snapshot, iter(recent),
        (finding for finding in findings)) == baseline


# Names a function may not carry when it is not the one completion
# gate, split by how strongly they claim. Domain shapes name the
# interview or discovery (or the gate itself) and count as a claim
# anywhere. Generic shapes — the predicates and mark-verbs an endpoint
# takes — count only inside an interview or discovery context: a
# module path that names one, or a docstring that names the interview,
# discovery or completion. That is what keeps a sibling order's
# ``is_done`` on a job from tripping the scan while a hidden second
# gate still cannot hide: a job's doneness says nothing about the
# interview's.
DOMAIN_NAME_PARTS = (
    "interview_complete", "interview_finished", "interview_done",
    "interview_over", "complete_interview", "end_interview",
    "finish_interview", "discovery_complete", "discovery_finished",
    "discovery_done", "discovery_over", "complete_discovery",
    "end_discovery", "finish_discovery", "completion_gate",
    "complete_gate", "finish_gate",
)
GENERIC_NAME_PARTS = (
    "is_complete", "is_finished", "is_done", "is_over", "can_complete",
    "can_finish", "may_complete", "may_finish", "should_complete",
    "should_finish", "ready_to_complete", "ready_to_finish",
    "mark_complete", "mark_finished", "mark_done",
)
COMPLETION_DOCSTRING_PHRASES = (
    "completion gate", "the interview may end", "interview is complete",
    "interview is finished", "interview is over", "interview may complete",
    "decides completion", "decide completion",
)


def _gate_scan(app_dir: Path) -> tuple[list[str], list[str]]:
    """Scan an application tree for gate definitions and completion claims.

    Args:
        app_dir: The ``app`` directory whose Python files to walk.

    Returns:
        ``(gate_definitions, claimers)`` — the module paths that define
        a function named ``can_complete``, and every other function
        that claims completion: a domain-shaped name anywhere, a
        generic completion name inside an interview or discovery
        context (module path, name, or a docstring naming the
        interview, discovery or completion), or a docstring that states
        one of the claim phrases outright.
    """
    gate_definitions: list[str] = []
    claimers: list[str] = []
    for path in sorted(app_dir.rglob("*.py")):
        relative = str(path.relative_to(app_dir))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        in_domain_path = "interview" in relative or "discovery" in relative
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            where = f"{relative}:{node.lineno}: {node.name}"
            if node.name == "can_complete":
                gate_definitions.append(relative)
                continue
            docstring = (ast.get_docstring(node) or "").lower()
            lowered_name = node.name.lower()
            if any(part in lowered_name for part in DOMAIN_NAME_PARTS):
                claimers.append(where)
                continue
            if any(part in lowered_name for part in GENERIC_NAME_PARTS):
                in_context = (
                    in_domain_path
                    or "interview" in lowered_name
                    or "discovery" in lowered_name
                    or any(word in docstring
                           for word in ("interview", "discovery",
                                        "completion"))
                )
                if in_context:
                    claimers.append(where)
                    continue
            if any(phrase in docstring
                   for phrase in COMPLETION_DOCSTRING_PHRASES):
                claimers.append(
                    f"{relative}:{node.lineno}: docstring of {node.name}")
    return gate_definitions, claimers


def test_ac_5(tmp_path: Path) -> None:
    """AC-5: one completion gate, and nothing else decides completion.

    The truth table of the gate — every essential slot settled and no
    open contradiction — including the decisions the order leaves open:
    an open ``missing_essential`` finding does not block (coverage, not
    finding hygiene, is the authority on what is missing), and no
    finding type but a contradiction blocks at all. The consistency
    property with coverage's own missing list, over seeded snapshots,
    with the direction that can fail pinned concretely. The gate's own
    boundary: a raw row or a string-attribute object is refused, never
    half-read, so no input shape can hide an open contradiction. And a
    source-level proof over ``backend/app/``: exactly one definition
    named ``can_complete``, nothing else claiming completion by name or
    docstring — in interview or discovery context, so a sibling
    order's job doneness cannot trip it — and no caller anywhere yet.
    """
    from app.discovery.framework import v1
    from app.discovery.planner import can_complete

    # --- the truth table ---------------------------------------------------
    # every essential slot explicitly unresolved, optionals unaddressed:
    # completable — an optional slot never blocks
    requirements: list[object] = []
    questions: list[object] = []
    for area in v1.FRAMEWORK_V1.areas:
        for slot in area.slots:
            if slot.essential:
                questions.append(
                    _question(slot.slot_id, "unresolved", area.area_id))
    unresolved_snapshot = _snapshot(
        v1.FRAMEWORK_V1, requirements, questions)
    assert can_complete(unresolved_snapshot, ())
    settled = _snapshot_states({})

    # one essential partial, or unaddressed: not completable
    assert not can_complete(
        _snapshot_states({"success_criteria": "partial"}), ())
    assert not can_complete(
        _snapshot_states({"success_criteria": "unaddressed"}), ())
    # every essential covered, one open contradiction: not completable;
    # resolved or dismissed: completable again
    assert not can_complete(
        settled, (_finding("contradiction", slot_id="budget"),))
    assert can_complete(
        settled, (_finding("contradiction", status="resolved",
                           slot_id="budget"),))
    assert can_complete(
        settled, (_finding("contradiction", status="dismissed",
                           slot_id="budget"),))
    # an open missing_essential finding over a settled snapshot does
    # not block: coverage says nothing is missing, so the record is
    # stale bookkeeping, not a fact about the project
    assert can_complete(
        settled, (_finding("missing_essential", slot_id="budget"),))
    # the other judgement types never block either
    assert can_complete(
        settled, (
            _finding("ambiguity", slot_id="budget"),
            _finding("security_privacy_risk", slot_id="budget"),
            _finding("unclear_boundary"),
        ))
    # an untouched project is far from completable
    assert not can_complete(_snapshot_states({}, default="unaddressed"), ())

    # --- the gate is consistent with coverage's own missing list ----------
    # can_complete true always implies an empty missing list; the
    # converse fails — an empty missing list with an open contradiction
    # is not completable — which the can_complete docstring states as
    # the one direction that can fail
    every_slot_id = [
        slot.slot_id for area in v1.FRAMEWORK_V1.areas
        for slot in area.slots
    ]
    essential_ids = [
        slot.slot_id for area in v1.FRAMEWORK_V1.areas
        for slot in area.slots if slot.essential
    ]
    generator = random.Random(20261216)
    completable = 0
    blocked = 0
    for _ in range(30):
        # most essentials settle; a few are perturbed so both gate
        # outcomes occur, and a few settle as explicitly unresolved
        states: dict[str, str] = {
            slot_id: generator.choice(("partial", "unaddressed",
                                       "unresolved"))
            for slot_id in generator.sample(
                essential_ids, generator.randint(0, 4))
        }
        for slot_id in generator.sample(essential_ids,
                                        generator.randint(0, 3)):
            states.setdefault(slot_id, "unresolved")
        seeded_snapshot = _snapshot_states(states)
        seeded_findings = tuple(
            _finding(
                generator.choice(sorted(FINDING_TYPES)),
                generator.choice(("open", "resolved", "dismissed")),
                generator.choice(every_slot_id),
            )
            for _ in range(generator.randint(0, 5))
        )
        # the gate is exactly the documented condition...
        expected = (
            not seeded_snapshot.missing_essential_slots  # type: ignore[attr-defined]
            and not any(
                str(finding.status) == "open"  # type: ignore[union-attr]
                and str(finding.finding_type) == "contradiction"  # type: ignore[union-attr]
                for finding in seeded_findings
            )
        )
        assert can_complete(seeded_snapshot, seeded_findings) == expected
        # ...and a true gate always means coverage itself is settled
        if can_complete(seeded_snapshot, seeded_findings):
            completable += 1
            assert seeded_snapshot.missing_essential_slots == (), (  # type: ignore[attr-defined]
                "a true gate with essential slots still missing"
            )
        else:
            blocked += 1
    assert completable >= 3, "the seeded property never saw a completable case"
    assert blocked >= 3, "the seeded property never saw a blocked case"
    assert settled.missing_essential_slots == ()  # type: ignore[attr-defined]
    assert not can_complete(
        settled, (_finding("contradiction"),)), (
        "an empty missing list alone must not complete the interview"
    )

    # --- findings are validated here too -----------------------------------
    with pytest.raises(ValueError, match="no slot"):
        can_complete(settled, (_finding("contradiction",
                                        slot_id="no_such_slot"),))

    # --- the gate's own boundary: refused, never half-read -----------------
    # The round-1 review reproduced the failure live: a row's plain
    # string status slipped past the identity test and the gate said
    # True over an open contradiction. No input shape may do that.
    import types

    from pydantic import ValidationError

    from app.models.findings import Finding

    row_like = types.SimpleNamespace(
        finding_type="contradiction", status="open", slot_id="budget")
    with pytest.raises(ValidationError):
        can_complete(settled, (row_like,))
    row = Finding(
        organisation_id=uuid.uuid4(), project_id=uuid.uuid4(),
        finding_type="contradiction", severity="high",
        summary="two confirmed statements disagree",
        status="open", slot_id="budget")
    with pytest.raises(ValidationError):
        can_complete(settled, (row,))
    # a mapping of valid values is validated and the gate sees the
    # contradiction: the boundary accepts proper data, and proper data
    # can no more hide an open contradiction than a record can
    assert not can_complete(settled, ({
        "finding_type": "contradiction", "status": "open",
        "slot_id": "budget"},))

    # --- the single gate: one definition, no rival, no caller yet ---------
    # WO-14 (the interview API) MUST extend this section when it lands:
    # the end-point that ends an interview has to call
    # ``app.discovery.planner.can_complete``, and the no-caller
    # assertion below must become "every completion-named function
    # calls the gate". Until then: exactly one definition, nothing
    # else claiming completion, and no caller at all.
    for path in sorted((BACKEND / "app").rglob("*.py")):
        relative = str(path.relative_to(BACKEND))
        if relative != "app/discovery/planner.py":
            text = path.read_text(encoding="utf-8")
            assert "can_complete" not in text, (
                f"{relative} names can_complete: the completion gate has"
                " exactly one home, app/discovery/planner.py"
            )
    gate_definitions, claimers = _gate_scan(BACKEND / "app")
    assert gate_definitions == ["discovery/planner.py"], (
        f"can_complete must be defined exactly once, in the planner:"
        f" {gate_definitions}"
    )
    assert not claimers, (
        "functions besides the gate claim completion by name or"
        f" docstring: {claimers}"
    )

    # --- the scan is context-scoped, and a second gate cannot hide -------
    # on a planted tree: a job's is_done is none of the gate's
    # business, while verb-first and generic names in interview or
    # discovery context are claims wherever they sit
    jobs_dir = tmp_path / "app" / "jobs"
    jobs_dir.mkdir(parents=True)
    (jobs_dir / "models.py").write_text(
        "class Job:\n"
        "    def is_done(self) -> bool:\n"
        '        "Return whether this job has finished its retries."\n'
        "        return True\n",
        encoding="utf-8",
    )
    interview_dir = tmp_path / "app" / "interview"
    interview_dir.mkdir(parents=True)
    (interview_dir / "endpoints.py").write_text(
        "def end_interview(session_id: str) -> None:\n"
        '    "Close the session."\n',
        encoding="utf-8",
    )
    api_dir = tmp_path / "app" / "api"
    api_dir.mkdir(parents=True)
    (api_dir / "finish.py").write_text(
        "def mark_complete(project_id: str) -> None:\n"
        '    "End the interview for good."\n',
        encoding="utf-8",
    )
    (api_dir / "job_views.py").write_text(
        "def is_done(job_id: str) -> bool:\n"
        '    "Return whether the job has finished its retries."\n'
        "    return True\n",
        encoding="utf-8",
    )
    planted_definitions, planted_claimers = _gate_scan(tmp_path / "app")
    assert planted_definitions == [], (
        f"a planted tree must define no gate: {planted_definitions}"
    )
    assert planted_claimers == [
        "api/finish.py:1: mark_complete",
        "interview/endpoints.py:1: end_interview",
    ], (
        "the scan must claim the interview-context names and pass the"
        f" job-context ones: {planted_claimers}"
    )


# The four tenant tables this order creates.
DISCOVERY_TABLES = {
    "requirements", "requirement_evidence", "open_questions", "findings",
}

# The seven finding types of PRD §4.3 (ARCHITECTURE.md §5): the six
# judgement types the model may add, plus the missing-essential type
# the coverage engine owns.
FINDING_TYPES = frozenset({
    "missing_essential", "contradiction", "ambiguity",
    "unrealistic_expectation", "unclear_acceptance",
    "security_privacy_risk", "unclear_boundary",
})


def test_ac_6(tmp_path: Path) -> None:
    """AC-6's dialect-independent half.

    Four tenant tables in the one metadata, composite same-organisation
    foreign keys onto ``projects`` (and, for evidence, onto
    ``requirements``), the closed CHECK enumerations, defaults, and the
    policy module registered in the one registry. On SQLite, with
    foreign keys enforced, a cross-organisation reference is refused by
    the composite keys on every table.
    """
    from app.core import rls
    from app.core.rls import discovery_policies
    from app.models import (
        Base,
        Finding,
        OpenQuestion,
        Requirement,
        RequirementEvidence,
        TenantBase,
        TimestampMixin,
    )

    tables = set(Base.metadata.tables)
    assert tables >= DISCOVERY_TABLES, (
        f"missing discovery tables: {sorted(DISCOVERY_TABLES - tables)}"
    )
    for model in (Requirement, RequirementEvidence, OpenQuestion, Finding):
        assert issubclass(model, TenantBase), (
            f"{model.__name__} does not inherit TenantBase"
        )
    for model in (Requirement, OpenQuestion, Finding):
        assert issubclass(model, TimestampMixin), (
            f"{model.__name__} misses the timestamp mixin"
        )

    # the policy module: registered, owning exactly its four tables
    assert discovery_policies in rls.RLS_MODULES, (
        "the discovery policy module is not registered in RLS_MODULES"
    )
    assert set(discovery_policies.TABLES) == DISCOVERY_TABLES
    assert rls.declared_tables() == tables, (
        "every table in the metadata must be declared by a registered"
        f" policy module; undeclared: {sorted(tables - rls.declared_tables())},"
        f" stale: {sorted(rls.declared_tables() - tables)}"
    )
    for table in sorted(DISCOVERY_TABLES):
        assert rls.fail_closed_statements(table) == (
            f'REVOKE ALL ON TABLE public."{table}"'
            " FROM anon, authenticated, PUBLIC",
            f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY',
            f'ALTER TABLE public."{table}" FORCE ROW LEVEL SECURITY',
        ), f"the fail-closed statements for {table} are wrong"

    # the shapes: composite keys, enumerations, unique constraint
    requirements_table = Base.metadata.tables["requirements"]
    assert any(
        constraint.columns.keys() == ["organisation_id", "id"]
        for constraint in requirements_table.constraints
        if isinstance(constraint, UniqueConstraint)
    ), "requirements lacks the (organisation_id, id) unique children name"
    for name in ("requirements", "requirement_evidence", "open_questions",
                 "findings"):
        table = Base.metadata.tables[name]
        assert any(
            [column.name for column in constraint.columns]
            == ["organisation_id", "project_id"]
            and [fk.column.name for fk in constraint.elements]
            == ["organisation_id", "id"]
            for constraint in table.foreign_key_constraints
            if isinstance(constraint, ForeignKeyConstraint)
        ), f"{name} lacks the composite same-organisation key onto projects"
    evidence_table = Base.metadata.tables["requirement_evidence"]
    evidence_requirement_fk = [
        constraint
        for constraint in evidence_table.foreign_key_constraints
        if isinstance(constraint, ForeignKeyConstraint)
        and [column.name for column in constraint.columns]
        == ["organisation_id", "requirement_id"]
    ]
    assert evidence_requirement_fk, (
        "requirement_evidence lacks the composite key onto requirements"
    )
    # every constraint name fits PostgreSQL's 63-byte identifier limit:
    # the server truncates anything longer into a name that matches
    # neither the metadata nor a later DROP CONSTRAINT. WO-13 S2's link
    # table is checked with the same rule: its unique constraint's
    # convention rendering is 65 characters.
    for name in DISCOVERY_TABLES | {"finding_requirements"}:
        for constraint in Base.metadata.tables[name].constraints:
            assert len(constraint.name or "") <= 63, (
                f"{constraint.name!r} on {name} exceeds PostgreSQL's"
                " 63-byte identifier limit"
            )
    assert evidence_requirement_fk[0].name == (
        "fk_requirement_evidence_requirement_id_requirements"), (
        "the evidence-to-requirements key must carry its explicit short"
        " name: the naming convention's rendering is 67 characters"
    )
    from sqlalchemy import UniqueConstraint as _UniqueConstraint

    link_table = Base.metadata.tables["finding_requirements"]
    link_unique = [
        constraint
        for constraint in link_table.constraints
        if isinstance(constraint, _UniqueConstraint)
    ]
    assert link_unique, "finding_requirements lacks its unique constraint"
    assert link_unique[0].name == (
        "uq_finding_requirements_finding_id_requirement_id"), (
        "the link table's unique constraint must carry its explicit"
        " short name: the naming convention's rendering is 65"
        " characters, which PostgreSQL truncates into a name matching"
        " neither the model nor a later DROP CONSTRAINT"
    )

    checks = {
        (name, check.name): str(check.sqltext)
        for name in DISCOVERY_TABLES
        for check in Base.metadata.tables[name].constraints
        if isinstance(check, CheckConstraint)
    }

    # the closed enumerations, as CHECK constraints
    assert "priority IN ('must', 'should', 'could', 'wont')" in checks[
        ("requirements", "ck_requirements_priority_values")]
    assert "status IN ('confirmed', 'derived', 'proposed', 'assumed'," \
        " 'unresolved', 'rejected')" in checks[
        ("requirements", "ck_requirements_status_values")]
    assert "source IN ('extracted', 'manual', 'inferred')" in checks[
        ("requirements", "ck_requirements_source_values")]
    assert "source_type IN ('message', 'document', 'manual')" in checks[
        ("requirement_evidence",
         "ck_requirement_evidence_source_type_values")]
    assert "status IN ('open', 'answered', 'unresolved', 'dismissed')" \
        in checks[("open_questions", "ck_open_questions_status_values")]
    assert all(
        f"'{finding_type}'" in checks[
            ("findings", "ck_findings_finding_type_values")]
        for finding_type in FINDING_TYPES)
    assert "severity IN ('low', 'medium', 'high', 'critical')" in checks[
        ("findings", "ck_findings_severity_values")]
    assert "status IN ('open', 'resolved', 'dismissed')" in checks[
        ("findings", "ck_findings_status_values")]

    # the migration: one file, chained onto 0002, single head
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    versions = BACKEND / "alembic" / "versions"
    migration = versions / "0003_discovery_tables.py"
    assert migration.is_file(), "migration 0003 is missing"
    source = migration.read_text(encoding="utf-8")
    assert 'down_revision = "0002"' in source
    config = Config(str(BACKEND / "alembic.ini"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    assert len(heads) == 1, f"the migration chain must have one head: {heads}"

    # behaviour on SQLite: defaults, enumerations, composite keys
    engine = create_engine(f"sqlite:///{tmp_path / 'wo11_models.db'}")

    @event.listens_for(engine, "connect")
    def _enforce_foreign_keys(
            dbapi_connection: DBAPIConnection,
            _record: object) -> None:
        """Turn SQLite's foreign-key enforcement on for every connection."""
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    client_a, client_b = uuid.uuid4(), uuid.uuid4()
    project_a1, project_b1 = uuid.uuid4(), uuid.uuid4()
    requirement_a, requirement_b = uuid.uuid4(), uuid.uuid4()
    try:
        with Session(engine) as session:
            session.execute(text(
                "INSERT INTO organisations"
                " (id, name, slug, created_at, updated_at)"
                " VALUES (:a, 'Alpha', 'alpha', :now, :now),"
                " (:b, 'Beta', 'beta', :now, :now)"),
                {"a": org_a.hex, "b": org_b.hex,
                 "now": "2026-12-14 12:00:00+00"})
            session.execute(text(
                "INSERT INTO clients"
                " (id, organisation_id, name, created_at, updated_at)"
                " VALUES (:ca, :oa, 'Client A', :now, :now),"
                " (:cb, :ob, 'Client B', :now, :now)"),
                {"ca": client_a.hex, "oa": org_a.hex, "cb": client_b.hex,
                 "ob": org_b.hex, "now": "2026-12-14 12:00:00+00"})
            session.execute(text(
                "INSERT INTO projects"
                " (id, organisation_id, client_id, title, status,"
                "  created_at, updated_at)"
                " VALUES (:pa, :oa, :ca, 'Alpha one', 'draft',"
                "  :now, :now), (:pb, :ob, :cb, 'Beta one', 'draft',"
                "  :now, :now)"),
                {"pa": project_a1.hex, "oa": org_a.hex, "ca": client_a.hex,
                 "pb": project_b1.hex, "ob": org_b.hex, "cb": client_b.hex,
                 "now": "2026-12-14 12:00:00+00"})
            session.execute(text(
                "INSERT INTO requirements"
                " (id, organisation_id, project_id, framework_version,"
                "  area_id, slot_id, kind, statement, priority, status,"
                "  source, created_at, updated_at)"
                " VALUES (:ra, :oa, :pa, 'v1', 'functional_requirements',"
                "  'core_functions', 'functional_requirement',"
                "  'Alpha statement', 'must', 'proposed', 'extracted',"
                "  :now, :now), (:rb, :ob, :pb, 'v1',"
                "  'functional_requirements', 'core_functions',"
                "  'functional_requirement', 'Beta statement', 'must',"
                "  'proposed', 'extracted', :now, :now)"),
                {"ra": requirement_a.hex, "oa": org_a.hex,
                 "pa": project_a1.hex,
                 "rb": requirement_b.hex, "ob": org_b.hex,
                 "pb": project_b1.hex,
                 "now": "2026-12-14 12:00:00+00"})
            session.commit()

        # defaults: open_questions and findings start open (an ORM-level
        # default, exactly like the foundation models')
        with Session(engine) as session:
            session.add(OpenQuestion(
                id=uuid.uuid4(), organisation_id=org_a,
                project_id=project_a1,
                area_id="functional_requirements",
                slot_id="core_functions", question="Which functions?"))
            session.add(Finding(
                id=uuid.uuid4(), organisation_id=org_a,
                project_id=project_a1, finding_type="contradiction",
                severity="medium", summary="Two statements disagree"))
            session.commit()
            assert session.execute(text(
                "SELECT status FROM open_questions")).scalar_one() == "open"
            assert session.execute(text(
                "SELECT status FROM findings")).scalar_one() == "open"

        # the closed enumerations refuse everything else
        def _insert(statement: str, params: dict[str, object]) -> None:
            with Session(engine) as session:
                session.execute(text(statement), params)
                session.commit()

        base_requirement = (
            "INSERT INTO requirements"
            " (id, organisation_id, project_id, framework_version,"
            "  area_id, slot_id, kind, statement, priority, status,"
            "  source, created_at, updated_at)"
            " VALUES (:i, :oa, :pa, 'v1', 'functional_requirements',"
            "  'core_functions', 'functional_requirement', 's',"
            "  :priority, :status, :source,"
            "  '2026-12-14 12:00:00+00', '2026-12-14 12:00:00+00')"
        )
        for priority, status, source in (
            ("urgent", "must", "extracted"),
            ("must", "finalised", "extracted"),
            ("must", "proposed", "guessed"),
        ):
            with pytest.raises(IntegrityError):
                _insert(base_requirement, {
                    "i": uuid.uuid4().hex, "oa": org_a.hex,
                    "pa": project_a1.hex,
                    "priority": priority, "status": status,
                    "source": source})
        with pytest.raises(IntegrityError):
            _insert(
                "INSERT INTO requirement_evidence"
                " (id, organisation_id, project_id, requirement_id,"
                "  source_type, quote, created_at)"
                " VALUES (:i, :oa, :pa, :ra, :source_type, 'quote',"
                "  '2026-12-14 12:00:00+00')",
                {"i": uuid.uuid4().hex, "oa": org_a.hex,
                 "pa": project_a1.hex,
                 "ra": requirement_a.hex, "source_type": "rumour"})
        with pytest.raises(IntegrityError):
            _insert(
                "INSERT INTO open_questions"
                " (id, organisation_id, project_id, area_id, slot_id,"
                "  question, status, created_at, updated_at)"
                " VALUES (:i, :oa, :pa, 'functional_requirements',"
                "  'core_functions', 'q', 'pending',"
                "  '2026-12-14 12:00:00+00', '2026-12-14 12:00:00+00')",
                {"i": uuid.uuid4().hex, "oa": org_a.hex,
                 "pa": project_a1.hex})
        for column, value in (("finding_type", "hunch"),
                              ("severity", "extreme"),
                              ("status", "closed")):
            with pytest.raises(IntegrityError):
                _insert(
                    "INSERT INTO findings"
                    " (id, organisation_id, project_id, finding_type,"
                    "  severity, summary, status, created_at, updated_at)"
                    " VALUES (:i, :oa, :pa, :finding_type, :severity,"
                    "  's', :status,"
                    "  '2026-12-14 12:00:00+00',"
                    "  '2026-12-14 12:00:00+00')",
                    {"i": uuid.uuid4().hex, "oa": org_a.hex,
                     "pa": project_a1.hex,
                     "finding_type": "contradiction", "severity": "medium",
                     "status": "open", column: value})

        # composite keys refuse cross-organisation references on every
        # table; evidence cannot cite another organisation's requirement
        cross_org_cases = (
            ("INSERT INTO requirements"
             " (id, organisation_id, project_id, framework_version,"
             "  area_id, slot_id, kind, statement, priority, status,"
             "  source, created_at, updated_at)"
             " VALUES (:i, :oa, :pb, 'v1', 'functional_requirements',"
             "  'core_functions', 'functional_requirement', 's', 'must',"
             "  'proposed', 'extracted', '2026-12-14 12:00:00+00',"
             "  '2026-12-14 12:00:00+00')",
             {"i": uuid.uuid4().hex, "oa": org_a.hex,
              "pb": project_b1.hex}),
            ("INSERT INTO requirement_evidence"
             " (id, organisation_id, project_id, requirement_id,"
             "  source_type, quote, created_at)"
             " VALUES (:i, :oa, :pa, :rb, 'message', 'quote',"
             "  '2026-12-14 12:00:00+00')",
             {"i": uuid.uuid4().hex, "oa": org_a.hex,
              "pa": project_a1.hex,
              "rb": requirement_b.hex}),
            ("INSERT INTO requirement_evidence"
             " (id, organisation_id, project_id, requirement_id,"
             "  source_type, quote, created_at)"
             " VALUES (:i, :oa, :pb, :ra, 'message', 'quote',"
             "  '2026-12-14 12:00:00+00')",
             {"i": uuid.uuid4().hex, "oa": org_a.hex,
              "pb": project_b1.hex,
              "ra": requirement_a.hex}),
            ("INSERT INTO open_questions"
             " (id, organisation_id, project_id, area_id, slot_id,"
             "  question, created_at, updated_at)"
             " VALUES (:i, :oa, :pb, 'functional_requirements',"
             "  'core_functions', 'q', '2026-12-14 12:00:00+00',"
             "  '2026-12-14 12:00:00+00')",
             {"i": uuid.uuid4().hex, "oa": org_a.hex,
              "pb": project_b1.hex}),
            ("INSERT INTO findings"
             " (id, organisation_id, project_id, finding_type, severity,"
             "  summary, created_at, updated_at)"
             " VALUES (:i, :oa, :pb, 'contradiction', 'medium', 's',"
             "  '2026-12-14 12:00:00+00', '2026-12-14 12:00:00+00')",
             {"i": uuid.uuid4().hex, "oa": org_a.hex,
              "pb": project_b1.hex}),
        )
        for statement, params in cross_org_cases:
            with pytest.raises(IntegrityError):
                _insert(statement, params)
    finally:
        engine.dispose()


@dataclasses.dataclass(frozen=True)
class _DiscoveryWorld:
    """Every id the discovery live test seeds."""

    org_a: uuid.UUID
    org_b: uuid.UUID
    owner_a: uuid.UUID
    analyst_a: uuid.UUID
    viewer_a: uuid.UUID
    client_a: uuid.UUID
    client_b: uuid.UUID
    project_a1: uuid.UUID
    project_a2: uuid.UUID
    project_b1: uuid.UUID
    client_user_a1: uuid.UUID
    client_user_a1b: uuid.UUID
    suspended_client_a1: uuid.UUID
    client_user_b1: uuid.UUID
    requirement_a1_proposed: uuid.UUID
    requirement_a1_derived: uuid.UUID
    requirement_a1_unresolved: uuid.UUID
    requirement_a1_rejected: uuid.UUID
    requirement_a2: uuid.UUID
    requirement_b1: uuid.UUID
    evidence_a1: uuid.UUID
    evidence_b1: uuid.UUID
    question_a1: uuid.UUID
    question_a1b: uuid.UUID
    question_a1c: uuid.UUID
    question_a1d: uuid.UUID
    question_b1: uuid.UUID
    finding_a1: uuid.UUID
    finding_b1: uuid.UUID


def _seed_discovery_world() -> _DiscoveryWorld:
    """Seed two organisations and their discovery rows, service path.

    Returns:
        The seeded world's ids.
    """
    from app.core import database
    from app.models import (
        Client,
        Finding,
        FindingRequirement,
        OpenQuestion,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
        Requirement,
        RequirementEvidence,
    )

    world = _DiscoveryWorld(
        org_a=uuid.uuid4(), org_b=uuid.uuid4(),
        owner_a=uuid.uuid4(), analyst_a=uuid.uuid4(),
        viewer_a=uuid.uuid4(),
        client_a=uuid.uuid4(), client_b=uuid.uuid4(),
        project_a1=uuid.uuid4(), project_a2=uuid.uuid4(),
        project_b1=uuid.uuid4(),
        client_user_a1=uuid.uuid4(),
        client_user_a1b=uuid.uuid4(),
        suspended_client_a1=uuid.uuid4(),
        client_user_b1=uuid.uuid4(),
        requirement_a1_proposed=uuid.uuid4(),
        requirement_a1_derived=uuid.uuid4(),
        requirement_a1_unresolved=uuid.uuid4(),
        requirement_a1_rejected=uuid.uuid4(),
        requirement_a2=uuid.uuid4(), requirement_b1=uuid.uuid4(),
        evidence_a1=uuid.uuid4(), evidence_b1=uuid.uuid4(),
        question_a1=uuid.uuid4(), question_a1b=uuid.uuid4(),
        question_a1c=uuid.uuid4(), question_a1d=uuid.uuid4(),
        question_b1=uuid.uuid4(),
        finding_a1=uuid.uuid4(), finding_b1=uuid.uuid4(),
    )
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=world.org_a, name="Alpha",
            slug=f"alpha-{uuid.uuid4().hex}"))
        session.add(Organisation(
            id=world.org_b, name="Beta", slug=f"beta-{uuid.uuid4().hex}"))
        session.flush()
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.owner_a, role="owner"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.analyst_a, role="analyst"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            user_id=world.viewer_a, role="viewer"))
        session.add(Client(
            id=world.client_a, organisation_id=world.org_a, name="CA"))
        session.add(Client(
            id=world.client_b, organisation_id=world.org_b, name="CB"))
        session.flush()
        session.add(Project(
            id=world.project_a1, organisation_id=world.org_a,
            client_id=world.client_a, title="Alpha one"))
        session.add(Project(
            id=world.project_a2, organisation_id=world.org_a,
            client_id=world.client_a, title="Alpha two"))
        session.add(Project(
            id=world.project_b1, organisation_id=world.org_b,
            client_id=world.client_b, title="Beta one"))
        session.flush()
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, user_id=world.client_user_a1))
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, user_id=world.client_user_a1b))
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1,
            user_id=world.suspended_client_a1, status="suspended"))
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=world.org_b,
            project_id=world.project_b1, user_id=world.client_user_b1))
        session.flush()

        def requirement(
                requirement_id: uuid.UUID, project_id: uuid.UUID,
                organisation_id: uuid.UUID, status: str) -> Requirement:
            """Build one requirement row for the seeded world."""
            return Requirement(
                id=requirement_id, organisation_id=organisation_id,
                project_id=project_id, framework_version="v1",
                area_id="functional_requirements",
                slot_id="core_functions",
                kind="functional_requirement",
                statement=f"statement {requirement_id}",
                priority="must", status=status, source="extracted")

        session.add(requirement(
            world.requirement_a1_proposed, world.project_a1, world.org_a,
            "proposed"))
        session.add(requirement(
            world.requirement_a1_derived, world.project_a1, world.org_a,
            "derived"))
        session.add(requirement(
            world.requirement_a1_unresolved, world.project_a1,
            world.org_a, "unresolved"))
        session.add(requirement(
            world.requirement_a1_rejected, world.project_a1, world.org_a,
            "rejected"))
        session.add(requirement(
            world.requirement_a2, world.project_a2, world.org_a,
            "proposed"))
        session.add(requirement(
            world.requirement_b1, world.project_b1, world.org_b,
            "proposed"))
        session.flush()
        session.add(RequirementEvidence(
            id=world.evidence_a1, organisation_id=world.org_a,
            project_id=world.project_a1,
            requirement_id=world.requirement_a1_proposed,
            source_type="manual", quote="verbatim quote"))
        session.add(RequirementEvidence(
            id=world.evidence_b1, organisation_id=world.org_b,
            project_id=world.project_b1,
            requirement_id=world.requirement_b1,
            source_type="manual", quote="verbatim quote"))
        session.add(OpenQuestion(
            id=world.question_a1, organisation_id=world.org_a,
            project_id=world.project_a1,
            area_id="functional_requirements",
            slot_id="core_functions", question="Which functions?"))
        session.add(OpenQuestion(
            id=world.question_a1b, organisation_id=world.org_a,
            project_id=world.project_a1,
            area_id="functional_requirements",
            slot_id="key_features", question="Which features matter?"))
        session.add(OpenQuestion(
            id=world.question_a1c, organisation_id=world.org_a,
            project_id=world.project_a1,
            area_id="functional_requirements",
            slot_id="error_handling", question="What may fail?"))
        session.add(OpenQuestion(
            id=world.question_a1d, organisation_id=world.org_a,
            project_id=world.project_a1,
            area_id="functional_requirements",
            slot_id="automation_processes",
            question="What must be automated?", status="unresolved"))
        session.add(OpenQuestion(
            id=world.question_b1, organisation_id=world.org_b,
            project_id=world.project_b1,
            area_id="functional_requirements",
            slot_id="core_functions", question="Which functions?"))
        session.add(Finding(
            id=world.finding_a1, organisation_id=world.org_a,
            project_id=world.project_a1, finding_type="contradiction",
            severity="medium", summary="Two statements disagree"))
        session.add(Finding(
            id=world.finding_b1, organisation_id=world.org_b,
            project_id=world.project_b1, finding_type="ambiguity",
            severity="low", summary="Vague statement"))
        # WO-13 S2's link rows: A's contradiction names two of A's own
        # requirements, B's ambiguity names B's one
        session.add(FindingRequirement(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, finding_id=world.finding_a1,
            requirement_id=world.requirement_a1_proposed))
        session.add(FindingRequirement(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, finding_id=world.finding_a1,
            requirement_id=world.requirement_a1_derived))
        session.add(FindingRequirement(
            id=uuid.uuid4(), organisation_id=world.org_b,
            project_id=world.project_b1, finding_id=world.finding_b1,
            requirement_id=world.requirement_b1))
        session.commit()
    return world


def _purge_discovery_world(world: _DiscoveryWorld) -> None:
    """Delete everything the discovery world seeded, and prove it gone.

    Args:
        world: The ids returned by ``_seed_discovery_world``.
    """
    from app.core import database
    from app.models import Base

    with database.SessionLocal() as session:
        pair = {"a": world.org_a, "b": world.org_b}
        for table in ("finding_requirements", "requirement_evidence",
                      "requirements", "open_questions", "findings",
                      "project_members", "projects", "clients",
                      "org_members"):
            session.execute(text(
                f"DELETE FROM public.{table}"
                " WHERE organisation_id IN (:a, :b)"), pair)
        session.execute(text(
            "DELETE FROM public.organisations WHERE id IN (:a, :b)"), pair)
        session.commit()
        # the shared leg database ends empty of tenant rows, all tables
        for table in sorted(set(Base.metadata.tables)):
            remaining = session.execute(text(
                f'SELECT count(*) FROM public."{table}"')).scalar_one()
            assert remaining == 0, (
                f"{table} still holds {remaining} row(s) after cleanup"
            )


def _is_privilege_violation(error: DBAPIError) -> bool:
    """Return whether *error* is a refused statement, not a wrong one.

    Args:
        error: The database error a refused statement raised.

    Returns:
        True for SQLSTATE 42501 — a privilege refusal, a row-level
        security violation, or a trigger's guarded refusal — and for the
        messages those produce on this stack.
    """
    original = str(error.orig).lower()
    return (
        getattr(error.orig, "sqlstate", None) == "42501"
        or "row-level security" in original
        or "permission denied" in original
    )


def _refused(subject: uuid.UUID | None,
             action: Callable[[Session], object]) -> None:
    """Run one write *action* as *subject* and require it be refused.

    Args:
        subject: The principal to act as.
        action: A callable taking the session and issuing the write;
            whatever it stages is flushed, so an ``add`` alone is still
            an executed statement.
    """
    from app.core import database

    session = database.bind_request_subject(
        database.RequestSessionLocal(), subject)
    try:
        action(session)
        session.flush()
    except DBAPIError as error:
        assert _is_privilege_violation(error), (
            f"the write failed for the wrong reason: {error.orig}"
        )
    else:
        raise AssertionError(
            "the write was accepted for a principal it must be refused"
        )
    finally:
        session.rollback()
        session.close()


def _touches_no_rows(
        subject: uuid.UUID | None, statement: str,
        params: dict[str, object]) -> None:
    """Run one write as *subject* and require it change nothing.

    Args:
        subject: The principal to act as.
        statement: The UPDATE or DELETE to run.
        params: Bound parameters for the statement.
    """
    from app.core import database

    session = database.bind_request_subject(
        database.RequestSessionLocal(), subject)
    try:
        result = session.execute(text(statement), params)
        assert result.rowcount == 0, (
            f"the write touched {result.rowcount} row(s) it must not see"
        )
    finally:
        session.rollback()
        session.close()


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the live policy and trigger proof needs the Postgres leg",
)
def test_ac_6_postgres() -> None:
    """AC-6 live on Postgres: reads, writes and the confirmation trigger.

    An organisation writer reads and writes all four discovery tables of
    their organisation and sees nothing of the other one; a viewer reads
    and writes nothing; an active project member reads exactly their
    project's requirements, evidence and open questions, never findings
    and never WO-13 S2's finding links,
    and updates only the confirmation columns — the ``BEFORE UPDATE``
    trigger refuses every other column, every other target status, the
    terminal ``rejected`` row, and a forged confirmer, while stamping
    the acting client's identity and the moment on the rows it accepts.
    Suspended, anonymous and unknown principals see nothing at all, and
    the composite foreign keys refuse cross-organisation references
    even from the service path.
    """
    from alembic import command
    from app.core import database
    from app.core.rls import apply_rls, discovery_policies, member_policies
    from app.models import (
        Finding,
        FindingRequirement,
        OpenQuestion,
        Requirement,
    )

    url = the_bootstrap.TEST_DATABASE_URL
    database.configure_database(url)
    # a known start, run after run: a warm database migrated by an
    # older revision of this order's migration is re-migrated by the
    # current one, so the catalog below always reflects today's source
    command.downgrade(_alembic_config_for(url), "base")
    command.upgrade(_alembic_config_for(url), "head")
    # re-sync the policy source, exactly as the WO-04 trap tests do
    engine = database.get_engine()
    with engine.begin() as connection:
        member_policies.remove(connection)
        apply_rls(connection)

    world = _seed_discovery_world()
    try:
        # --- an organisation writer: their organisation, all four -----
        for subject in (world.owner_a, world.analyst_a):
            with database.open_request_session(subject) as session:
                assert {row.id for row in session.scalars(
                    select(Requirement)).all()} == {
                    world.requirement_a1_proposed,
                    world.requirement_a1_derived,
                    world.requirement_a1_unresolved,
                    world.requirement_a1_rejected,
                    world.requirement_a2,
                }
                assert session.execute(text(
                    "SELECT count(*) FROM requirement_evidence"
                )).scalar_one() == 1
                assert session.execute(text(
                    "SELECT count(*) FROM open_questions")).scalar_one() == 4
                assert session.execute(text(
                    "SELECT count(*) FROM findings")).scalar_one() == 1
                # WO-13 S2's link rows: the organisation's two, and
                # nothing of the other organisation's one
                assert {row.requirement_id for row in session.scalars(
                    select(FindingRequirement)).all()} == {
                    world.requirement_a1_proposed,
                    world.requirement_a1_derived,
                }

        # a writer writes inside the organisation and is refused outside
        session = database.bind_request_subject(
            database.RequestSessionLocal(), world.analyst_a)
        try:
            session.add(Requirement(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1, framework_version="v1",
                area_id="functional_requirements",
                slot_id="key_features", kind="functional_requirement",
                statement="written by analyst", priority="should",
                status="proposed", source="manual"))
            session.flush()
            session.rollback()
            # ... and the trigger leaves an organisation writer's
            # non-confirmation update alone
            session.execute(text(
                "UPDATE requirements SET statement = 'rewritten by analyst'"
                " WHERE id = :i"),
                {"i": world.requirement_a1_proposed})
            session.flush()
            session.rollback()
            # the link table takes an organisation writer's insert too
            session.add(FindingRequirement(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1,
                finding_id=world.finding_a1,
                requirement_id=world.requirement_a1_unresolved))
            session.flush()
            session.rollback()
        finally:
            session.close()
        _refused(world.analyst_a, lambda session: session.add(Requirement(
            id=uuid.uuid4(), organisation_id=world.org_b,
            project_id=world.project_b1, framework_version="v1",
            area_id="functional_requirements",
            slot_id="core_functions", kind="functional_requirement",
            statement="stowaway", priority="must", status="proposed",
            source="manual")))
        _refused(world.analyst_a, lambda session: session.add(
            FindingRequirement(
                id=uuid.uuid4(), organisation_id=world.org_b,
                project_id=world.project_b1,
                finding_id=world.finding_b1,
                requirement_id=world.requirement_b1)))

        # --- the service path: unrestricted and unstamped --------------
        # Jobs (WO-13) write through SessionLocal as the login role,
        # never as authenticated: the guards must not fire there, and
        # no confirmer may be stamped on what a job writes. Rolled
        # back, so the client-path proofs below start pristine.
        service_path = database.SessionLocal()
        try:
            result = service_path.execute(text(
                "UPDATE requirements SET status = 'assumed',"
                " statement = 'rewritten by the service path'"
                " WHERE id = :i"),
                {"i": world.requirement_a1_unresolved})
            assert result.rowcount == 1, (
                "the service path could not update a guarded row"
            )
            row = service_path.execute(text(
                "SELECT statement, status, confirmed_by_user_id,"
                " confirmed_at FROM requirements WHERE id = :i"),
                {"i": world.requirement_a1_unresolved}).one()
            assert row.statement == "rewritten by the service path"
            assert row.status == "assumed"
            assert row.confirmed_by_user_id is None, (
                "the service path must not be stamped as a confirmer"
            )
            assert row.confirmed_at is None
            result = service_path.execute(text(
                "UPDATE open_questions"
                " SET question = 'rephrased by the service path'"
                " WHERE id = :i"), {"i": world.question_a1b})
            assert result.rowcount == 1
            row = service_path.execute(text(
                "SELECT question, confirmed_by_user_id FROM open_questions"
                " WHERE id = :i"), {"i": world.question_a1b}).one()
            assert row.question == "rephrased by the service path"
            assert row.confirmed_by_user_id is None
        finally:
            service_path.rollback()
            service_path.close()

        # --- a viewer: reads everything, writes nothing ---------------
        with database.open_request_session(world.viewer_a) as session:
            assert session.execute(text(
                "SELECT count(*) FROM requirements")).scalar_one() == 5
            assert session.execute(text(
                "SELECT count(*) FROM findings")).scalar_one() == 1
        _refused(world.viewer_a, lambda session: session.add(Requirement(
            id=uuid.uuid4(), organisation_id=world.org_a,
            project_id=world.project_a1, framework_version="v1",
            area_id="functional_requirements",
            slot_id="core_functions", kind="functional_requirement",
            statement="written by viewer", priority="must",
            status="proposed", source="manual")))
        _touches_no_rows(
            world.viewer_a,
            "UPDATE requirements SET statement = 'v'"
            " WHERE organisation_id = :o", {"o": world.org_a})
        # a viewer is a member but not a writer: the link table's
        # insert policy admits the working roles only
        _refused(world.viewer_a, lambda session: session.add(
            FindingRequirement(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1,
                finding_id=world.finding_a1,
                requirement_id=world.requirement_a2)))

        # --- an active project member: their project, and the trigger --
        with database.open_request_session(world.client_user_a1) as session:
            assert {row.id for row in session.scalars(
                select(Requirement)).all()} == {
                world.requirement_a1_proposed,
                world.requirement_a1_derived,
                world.requirement_a1_unresolved,
                world.requirement_a1_rejected,
            }
            assert {row.id for row in session.scalars(
                select(OpenQuestion)).all()} == {
                world.question_a1, world.question_a1b,
                world.question_a1c, world.question_a1d,
            }
            assert session.execute(text(
                "SELECT count(*) FROM requirement_evidence"
            )).scalar_one() == 1
            # never the sibling project, never the other organisation
            assert session.get(Requirement, world.requirement_a2) is None
            assert session.get(Requirement, world.requirement_b1) is None
            # findings: zero rows for a client, by design — and the
            # links are part of a finding, so zero of those too
            assert session.scalars(select(Finding)).all() == []
            assert session.scalars(
                select(FindingRequirement)).all() == []

        # the client confirms: allowed, and stamped by the trigger
        with database.open_request_session(world.client_user_a1) as session:
            session.execute(text(
                "UPDATE requirements SET status = 'confirmed'"
                " WHERE id = :i"),
                {"i": world.requirement_a1_proposed})
        with database.open_request_session(world.owner_a) as session:
            row = session.execute(text(
                "SELECT status, confirmed_by_user_id, confirmed_at,"
                " updated_at, statement FROM requirements"
                " WHERE id = :i"),
                {"i": world.requirement_a1_proposed}).one()
            assert row.status == "confirmed"
            assert row.confirmed_by_user_id == world.client_user_a1
            assert row.confirmed_at is not None
            assert row.statement == (
                f"statement {world.requirement_a1_proposed}")

        # the same confirm control settles a derived and an unresolved
        # requirement, each stamped the same way
        for requirement_id in (world.requirement_a1_derived,
                               world.requirement_a1_unresolved):
            with database.open_request_session(
                    world.client_user_a1) as session:
                session.execute(text(
                    "UPDATE requirements SET status = 'confirmed'"
                    " WHERE id = :i"), {"i": requirement_id})
            with database.open_request_session(world.owner_a) as session:
                row = session.execute(text(
                    "SELECT status, confirmed_by_user_id, confirmed_at"
                    " FROM requirements WHERE id = :i"),
                    {"i": requirement_id}).one()
                assert row.status == "confirmed"
                assert row.confirmed_by_user_id == world.client_user_a1
                assert row.confirmed_at is not None

        # every other shape of client write is refused with 42501
        other_user = uuid.uuid4()
        for statement, params in (
            # column tampering
            ("UPDATE requirements SET statement = 'tampered'"
             " WHERE id = :i", {"i": world.requirement_a1_derived}),
            ("UPDATE requirements SET priority = 'wont'"
             " WHERE id = :i", {"i": world.requirement_a1_derived}),
            ("UPDATE requirements SET area_id = 'budget_and_timescale'"
             " WHERE id = :i", {"i": world.requirement_a1_derived}),
            # confirmation and tampering in one statement
            ("UPDATE requirements SET status = 'confirmed',"
             " statement = 'sneaky' WHERE id = :i",
             {"i": world.requirement_a1_derived}),
            # confirmer spoofing: a legal transition whose confirmer is
            # changed to someone other than the actor
            ("UPDATE requirements SET status = 'rejected',"
             " confirmed_by_user_id = :u WHERE id = :i",
             {"i": world.requirement_a1_derived, "u": other_user}),
            # a target status no client may set
            ("UPDATE requirements SET status = 'derived'"
             " WHERE id = :i", {"i": world.requirement_a1_derived}),
            ("UPDATE requirements SET status = 'proposed'"
             " WHERE id = :i", {"i": world.requirement_a1_derived}),
            # the terminal row
            ("UPDATE requirements SET status = 'confirmed'"
             " WHERE id = :i", {"i": world.requirement_a1_rejected}),
            # open_questions: the question text is not a client column
            ("UPDATE open_questions SET question = 'tampered'"
             " WHERE id = :i", {"i": world.question_a1}),
            ("UPDATE open_questions SET slot_id = 'key_features'"
             " WHERE id = :i", {"i": world.question_a1}),
            # confirmer spoofing on a question
            ("UPDATE open_questions SET status = 'answered',"
             " confirmed_by_user_id = :u WHERE id = :i",
             {"i": world.question_a1, "u": other_user}),
        ):
            _refused(world.client_user_a1,
                     lambda session, s=statement, p=params:
                     session.execute(text(s), p))
        # the refusals left the rows untouched
        with database.open_request_session(world.owner_a) as session:
            statement_text = session.execute(text(
                "SELECT statement FROM requirements WHERE id = :i"),
                {"i": world.requirement_a1_derived}).scalar_one()
            assert statement_text == (
                f"statement {world.requirement_a1_derived}")
            assert session.execute(text(
                "SELECT status FROM requirements WHERE id = :i"),
                {"i": world.requirement_a1_rejected}).scalar_one() \
                == "rejected"

        # a restated status is no transition at all: re-confirming an
        # already confirmed row is refused, exactly as the closed table
        # in statuses.py refuses confirmed -> confirmed
        _refused(world.client_user_a1, lambda session: session.execute(
            text("UPDATE requirements SET status = 'confirmed'"
                 " WHERE id = :i"),
            {"i": world.requirement_a1_proposed}))

        # a second project member takes their turn: the previous
        # confirmer's id, carried over by an UPDATE that does not name
        # the column, must not lock the second member out — the row
        # stamps whoever acted last
        with database.open_request_session(world.client_user_a1b) as session:
            session.execute(text(
                "UPDATE requirements SET status = 'rejected'"
                " WHERE id = :i"),
                {"i": world.requirement_a1_proposed})
        with database.open_request_session(world.owner_a) as session:
            row = session.execute(text(
                "SELECT status, confirmed_by_user_id, confirmed_at"
                " FROM requirements WHERE id = :i"),
                {"i": world.requirement_a1_proposed}).one()
            assert row.status == "rejected"
            assert row.confirmed_by_user_id == world.client_user_a1b
            assert row.confirmed_at is not None

        # a client answering a question: allowed, and stamped
        with database.open_request_session(world.client_user_a1) as session:
            session.execute(text(
                "UPDATE open_questions SET status = 'answered',"
                " client_response = 'Invoicing and exports'"
                " WHERE id = :i"), {"i": world.question_a1})
        with database.open_request_session(world.owner_a) as session:
            row = session.execute(text(
                "SELECT status, client_response, confirmed_by_user_id,"
                " confirmed_at FROM open_questions WHERE id = :i"),
                {"i": world.question_a1}).one()
            assert row.status == "answered"
            assert row.client_response == "Invoicing and exports"
            assert row.confirmed_by_user_id == world.client_user_a1
            assert row.confirmed_at is not None

        # the client's closed set on a question: answer or dismiss an
        # open question, edit an answer — nothing else. ``unresolved``
        # is the organisation's judgement, never a client's target, and
        # answered and dismissed are terminal for a client
        for statement, params in (
            # unresolved as a target, from open
            ("UPDATE open_questions SET status = 'unresolved'"
             " WHERE id = :i", {"i": world.question_a1b}),
            # moves out of answered
            ("UPDATE open_questions SET status = 'open'"
             " WHERE id = :i", {"i": world.question_a1}),
            ("UPDATE open_questions SET status = 'dismissed'"
             " WHERE id = :i", {"i": world.question_a1}),
            # anything out of an organisation-marked unresolved question
            ("UPDATE open_questions SET status = 'answered'"
             " WHERE id = :i", {"i": world.question_a1d}),
            ("UPDATE open_questions SET client_response = 'late answer'"
             " WHERE id = :i", {"i": world.question_a1d}),
        ):
            _refused(world.client_user_a1,
                     lambda session, s=statement, p=params:
                     session.execute(text(s), p))

        # the allowed moves, each stamped: a response on an open
        # question, an edit of an answer, a dismissal — and a second
        # project member answering what the first only started, the
        # carried-over confirmer notwithstanding
        with database.open_request_session(world.client_user_a1) as session:
            session.execute(text(
                "UPDATE open_questions SET client_response ="
                " 'Invoicing, we think' WHERE id = :i"),
                {"i": world.question_a1b})
        with database.open_request_session(world.owner_a) as session:
            row = session.execute(text(
                "SELECT status, confirmed_by_user_id FROM open_questions"
                " WHERE id = :i"), {"i": world.question_a1b}).one()
            assert row.status == "open"  # a response alone leaves it open
            assert row.confirmed_by_user_id == world.client_user_a1
        with database.open_request_session(world.client_user_a1b) as session:
            session.execute(text(
                "UPDATE open_questions SET status = 'answered'"
                " WHERE id = :i"), {"i": world.question_a1b})
        with database.open_request_session(world.owner_a) as session:
            row = session.execute(text(
                "SELECT status, client_response, confirmed_by_user_id"
                " FROM open_questions WHERE id = :i"),
                {"i": world.question_a1b}).one()
            assert row.status == "answered"
            assert row.client_response == "Invoicing, we think"
            assert row.confirmed_by_user_id == world.client_user_a1b
        with database.open_request_session(world.client_user_a1) as session:
            session.execute(text(
                "UPDATE open_questions SET client_response ="
                " 'Invoicing and exports, confirmed' WHERE id = :i"),
                {"i": world.question_a1})
        with database.open_request_session(world.client_user_a1b) as session:
            session.execute(text(
                "UPDATE open_questions SET status = 'dismissed'"
                " WHERE id = :i"), {"i": world.question_a1c})
        with database.open_request_session(world.owner_a) as session:
            for question_id, status, confirmer in (
                (world.question_a1, "answered", world.client_user_a1),
                (world.question_a1b, "answered", world.client_user_a1b),
                (world.question_a1c, "dismissed", world.client_user_a1b),
                (world.question_a1d, "unresolved", None),
            ):
                row = session.execute(text(
                    "SELECT status, confirmed_by_user_id FROM"
                    " open_questions WHERE id = :i"),
                    {"i": question_id}).one()
                assert row.status == status
                assert row.confirmed_by_user_id == confirmer

        # no client insert, delete or evidence update, anywhere
        _refused(world.client_user_a1, lambda session: session.add(
            Requirement(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1, framework_version="v1",
                area_id="functional_requirements",
                slot_id="core_functions", kind="functional_requirement",
                statement="client forged", priority="must",
                status="confirmed", source="manual")))
        _refused(world.client_user_a1, lambda session: session.add(
            OpenQuestion(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1,
                area_id="functional_requirements",
                slot_id="core_functions", question="client forged")))
        _refused(world.client_user_a1, lambda session: session.add(
            Finding(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1, finding_type="ambiguity",
                severity="low", summary="client forged")))
        _refused(world.client_user_a1, lambda session: session.add(
            FindingRequirement(
                id=uuid.uuid4(), organisation_id=world.org_a,
                project_id=world.project_a1,
                finding_id=world.finding_a1,
                requirement_id=world.requirement_a1_derived)))
        _refused(world.client_user_a1, lambda session: session.execute(
            text("INSERT INTO requirement_evidence"
                 " (id, organisation_id, project_id, requirement_id,"
                 "  source_type, quote, created_at)"
                 " VALUES (:i, :o, :p, :r, 'manual', 'forged', now())"),
            {"i": uuid.uuid4(), "o": world.org_a, "p": world.project_a1,
             "r": world.requirement_a1_derived}))
        for statement, params in (
            ("DELETE FROM requirements WHERE project_id = :p",
             {"p": world.project_a1}),
            ("DELETE FROM open_questions WHERE project_id = :p",
             {"p": world.project_a1}),
            ("DELETE FROM findings WHERE project_id = :p",
             {"p": world.project_a1}),
            ("DELETE FROM requirement_evidence WHERE project_id = :p",
             {"p": world.project_a1}),
            ("UPDATE requirement_evidence SET quote = 'forged'"
             " WHERE project_id = :p", {"p": world.project_a1}),
            ("DELETE FROM finding_requirements WHERE project_id = :p",
             {"p": world.project_a1}),
            ("UPDATE finding_requirements SET requirement_id = :r"
             " WHERE project_id = :p",
             {"p": world.project_a1, "r": world.requirement_a2}),
        ):
            _touches_no_rows(world.client_user_a1, statement, params)
        # and no truncate: the privilege is not granted at all
        _refused(world.client_user_a1, lambda session: session.execute(
            text("TRUNCATE public.requirements")))
        _refused(world.client_user_a1, lambda session: session.execute(
            text("TRUNCATE public.finding_requirements")))

        # --- suspended, anonymous, unknown: zero rows everywhere ------
        for no_one in (world.suspended_client_a1, None, uuid.uuid4()):
            with database.open_request_session(no_one) as session:
                for table in ("requirements", "requirement_evidence",
                              "open_questions", "findings",
                              "finding_requirements"):
                    assert session.execute(text(
                        f"SELECT count(*) FROM {table}")).scalar_one() == 0, (
                        f"{table} leaked rows to {no_one!r}"
                    )

        # --- the link table's published grants, exactly ---------------
        # authenticated holds the four DML statements and nothing else;
        # anon holds nothing at all (WO-13 S2's finding_link module)
        with database.SessionLocal() as session:
            for role in ("anon", "authenticated"):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE",
                                  "TRUNCATE", "REFERENCES", "TRIGGER",
                                  "MAINTAIN"):
                    holds = session.execute(text(
                        "SELECT has_table_privilege("
                        ":role, :table, :privilege)"),
                        {"role": role,
                         "table": "public.finding_requirements",
                         "privilege": privilege}).scalar_one()
                    expected = (
                        role == "authenticated"
                        and privilege in
                        ("SELECT", "INSERT", "UPDATE", "DELETE"))
                    assert holds is expected, (
                        f"{role} holds {privilege} on"
                        " finding_requirements"
                        f" (expected {expected})")

        # --- the composite keys hold on the service path too ----------
        service = database.SessionLocal()
        try:
            from sqlalchemy.exc import IntegrityError as IE

            nested_ok = True
            try:
                service.execute(text(
                    "INSERT INTO requirements"
                    " (id, organisation_id, project_id,"
                    "  framework_version, area_id, slot_id, kind,"
                    "  statement, priority, status, source,"
                    "  created_at, updated_at)"
                    " VALUES (:i, :oa, :pb, 'v1',"
                    "  'functional_requirements', 'core_functions',"
                    "  'functional_requirement', 'stowaway', 'must',"
                    "  'proposed', 'extracted', now(), now())"),
                    {"i": uuid.uuid4(), "oa": world.org_a,
                     "pb": world.project_b1})
                service.rollback()
                nested_ok = False
            except IE:
                service.rollback()
            assert nested_ok, (
                "a requirement pointing at another organisation's project"
                " was accepted"
            )
            try:
                service.execute(text(
                    "INSERT INTO requirement_evidence"
                    " (id, organisation_id, project_id, requirement_id,"
                    "  source_type, quote, created_at)"
                    " VALUES (:i, :oa, :pa, :rb, 'manual', 'stowaway',"
                    "  now())"),
                    {"i": uuid.uuid4(), "oa": world.org_a,
                     "pa": world.project_a1, "rb": world.requirement_b1})
                service.rollback()
                nested_ok = False
            except IE:
                service.rollback()
            assert nested_ok, (
                "evidence citing another organisation's requirement was"
                " accepted"
            )
            try:
                service.execute(text(
                    "INSERT INTO finding_requirements"
                    " (id, organisation_id, project_id, finding_id,"
                    "  requirement_id, created_at, updated_at)"
                    " VALUES (:i, :oa, :pa, :fa, :rb, now(), now())"),
                    {"i": uuid.uuid4(), "oa": world.org_a,
                     "pa": world.project_a1, "fa": world.finding_a1,
                     "rb": world.requirement_b1})
                service.rollback()
                nested_ok = False
            except IE:
                service.rollback()
            assert nested_ok, (
                "a finding link naming another organisation's"
                " requirement was accepted"
            )
        finally:
            service.rollback()
            service.close()

        # the module's published grants and policies match the catalog,
        # and every foreign-key name in the catalog equals the
        # metadata's name, character for character: the server silently
        # truncates names over its 63-byte identifier limit into ones
        # neither the metadata nor a later DROP CONSTRAINT can address
        from app.models import Base as ModelsBase

        for table in sorted(DISCOVERY_TABLES | {"finding_requirements"}):
            metadata_names = {
                constraint.name
                for constraint in
                ModelsBase.metadata.tables[table].foreign_key_constraints
            }
            catalog_names = {
                row[0] for row in _pg_rows(
                    url,
                    "SELECT conname FROM pg_constraint"
                    " WHERE conrelid = CAST(:table AS regclass)"
                    " AND contype = 'f'",
                    table=f"public.{table}")
            }
            assert catalog_names == metadata_names, (
                f"{table}: catalog foreign-key names"
                f" {sorted(catalog_names)} differ from the metadata's"
                f" {sorted(metadata_names)}"
            )
        rows = _pg_rows(
            url, "SELECT tablename, policyname, cmd, roles"
                 " FROM pg_policies WHERE schemaname = 'public'"
                 " AND tablename = ANY(:tables)",
            tables=sorted(DISCOVERY_TABLES))
        applied: dict[str, dict[str, tuple[str, frozenset[str]]]] = {}
        for tablename, policyname, cmd, roles in rows:
            applied.setdefault(tablename, {})[policyname] = (
                cmd, frozenset(roles))
        for table, specs in discovery_policies.POLICIES.items():
            expected = {
                spec.name: (spec.command, frozenset({"authenticated"}))
                for spec in specs
            }
            assert applied.get(table, {}) == expected, (
                f"{table}: applied policies differ from the declaration"
            )
        for table in sorted(DISCOVERY_TABLES):
            for role in ("anon", "authenticated"):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE",
                                  "TRUNCATE", "REFERENCES", "TRIGGER",
                                  "MAINTAIN"):
                    holds = _pg_scalar(
                        url,
                        "SELECT has_table_privilege(:role, :table,"
                        " :privilege)", role=role, table=f"public.{table}",
                        privilege=privilege)
                    allowed = set(
                        discovery_policies.DML_GRANTS[table].split(", "))
                    if role == "anon":
                        assert holds is False, (
                            f"anon holds {privilege} on {table}")
                    else:
                        assert holds is (privilege in allowed), (
                            f"authenticated on {table}: {privilege} holds"
                            f" {holds}, documented {sorted(allowed)}"
                        )
    finally:
        _purge_discovery_world(world)


def _alembic_config_for(url: str) -> object:
    """Return an Alembic configuration pinned to one database URL.

    Args:
        url: The URL the migrations run against.

    Returns:
        The configuration, with the URL carried through the
        configuration's ``attributes``.
    """
    from alembic.config import Config

    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["sqlalchemy_url"] = url
    return config


def _pg_scalar(url: str, statement: str,
               **params: object) -> object:
    """Run one statement on *url* and return the single scalar.

    Args:
        url: The database to query.
        statement: The SQL to run.
        params: Bound parameters for the statement.

    Returns:
        The first column of the first row; ``None`` for no rows.
    """
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return connection.execute(text(statement), params).scalar()
    finally:
        engine.dispose()


def _pg_rows(url: str, statement: str,
             **params: object) -> list[tuple]:
    """Run one statement on *url* and return every row.

    Args:
        url: The database to query.
        statement: The SQL to run.
        params: Bound parameters for the statement.

    Returns:
        All rows, as tuples.
    """
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return list(connection.execute(text(statement), params))
    finally:
        engine.dispose()
