"""Discovery framework v1: the ten areas of ``PRD.md`` §3 as code.

A framework version is a frozen object: ten areas in PRD order, each
with named slots marked essential or optional, and every essential slot
naming the requirement kind a requirement for it carries. The interview
may end only when every essential slot is covered or explicitly
unresolved, so the essential marks are the completion contract, and the
slot ids are the closed vocabulary the extraction pipeline validates
model output against (``ARCHITECTURE.md`` §5).

Immutability is the point of the release: the tuples and frozen
dataclasses refuse mutation, a change to any of it is a new version
(``v2``), and coverage snapshots carry ``framework_version`` so a
snapshot computed against one release can never be read as another.

The requirement-kind registry is the eleven extraction kinds of
``PRD.md`` §4.1 plus ``business_context`` for the descriptive
statements §3.1 asks for; each slot names exactly one kind, so a
requirement's ``kind`` column is decided by the slot it fills, never
by the model.
"""

from __future__ import annotations

from dataclasses import dataclass

FRAMEWORK_VERSION = "v1"

#: The closed registry of requirement kinds a slot may produce: the
#: eleven extraction kinds of PRD §4.1, plus ``business_context`` for
#: the descriptive statements PRD §3. asks of a business.
REQUIREMENT_KINDS = frozenset({
    "business_context",
    "business_objective",
    "functional_requirement",
    "non_functional_requirement",
    "user_role",
    "user_journey",
    "integration",
    "data_requirement",
    "security_requirement",
    "constraint",
    "budget_timeline",
    "acceptance_criterion",
})


@dataclass(frozen=True)
class Slot:
    """One named discovery slot inside an area.

    Attributes:
        slot_id: The slot's identifier, unique across the framework.
        essential: Whether completion requires this slot to be covered
            or explicitly unresolved.
        requirement_kind: The kind of requirement this slot produces;
            always set for an essential slot, optional otherwise.
    """

    slot_id: str
    essential: bool
    requirement_kind: str | None


@dataclass(frozen=True)
class Area:
    """One discovery area: a titled group of slots.

    Attributes:
        area_id: The area's identifier, one per PRD §3 section.
        title: The area's human title, as PRD §3 names it.
        slots: The area's slots, in release order.
    """

    area_id: str
    title: str
    slots: tuple[Slot, ...]


@dataclass(frozen=True)
class Framework:
    """One released framework version.

    Attributes:
        version: The version string every coverage snapshot carries.
        areas: The ten areas, in PRD §3 order.
    """

    version: str
    areas: tuple[Area, ...]


def _area(
    area_id: str, title: str, slots: tuple[tuple[str, bool, str | None], ...]
) -> Area:
    """Build one area from compact slot triples.

    Args:
        area_id: The area's identifier.
        title: The area's human title.
        slots: One ``(slot_id, essential, requirement_kind)`` triple per
            slot, in release order.

    Returns:
        The frozen area.
    """
    return Area(
        area_id=area_id,
        title=title,
        slots=tuple(
            Slot(slot_id=slot_id, essential=essential,
                 requirement_kind=requirement_kind)
            for slot_id, essential, requirement_kind in slots
        ),
    )


#: Framework v1, the first release: ten areas, PRD §3.1 through §3.10,
#: each slot traced to that section's questions.
FRAMEWORK_V1 = Framework(
    version=FRAMEWORK_VERSION,
    areas=(
        _area("business_overview", "Business overview", (
            ("business_activity", True, "business_context"),
            ("products_and_services", True, "business_context"),
            ("customers", True, "business_context"),
            ("business_goals", True, "business_objective"),
        )),
        _area("problem_and_objectives", "Problem and objectives", (
            ("problem_statement", True, "business_objective"),
            ("cost_of_inaction", False, "business_objective"),
            ("expected_improvements", True, "business_objective"),
            ("success_metrics", True, "acceptance_criterion"),
        )),
        _area("users_and_permissions", "Users and permissions", (
            ("user_types", True, "user_role"),
            ("accounts_required", True, "security_requirement"),
            ("access_rights", True, "security_requirement"),
            ("administrative_functions", False, "user_role"),
        )),
        _area("functional_requirements", "Functional requirements", (
            ("core_functions", True, "functional_requirement"),
            ("key_features", True, "functional_requirement"),
            ("automation_processes", True, "functional_requirement"),
            ("error_handling", True, "functional_requirement"),
        )),
        _area("user_experience", "User experience", (
            ("interaction_expectations", True, "user_journey"),
            ("reference_products", False, "constraint"),
            ("design_preferences", True, "constraint"),
            ("accessibility_requirements", True,
             "non_functional_requirement"),
            ("mobile_priority", False, "non_functional_requirement"),
        )),
        _area(
            "existing_systems_and_integrations",
            "Existing systems and integrations", (
                ("current_systems", True, "integration"),
                ("required_integrations", True, "integration"),
                ("existing_data_stores", False, "data_requirement"),
                ("data_migration", False, "data_requirement"),
            )),
        _area("data_requirements", "Data requirements", (
            ("collected_information", True, "data_requirement"),
            ("stored_information", True, "data_requirement"),
            ("retention_period", True, "constraint"),
            ("data_access_rules", True, "security_requirement"),
            ("personal_or_sensitive_data", True, "data_requirement"),
        )),
        _area("security_and_compliance", "Security and compliance", (
            ("security_requirements", True, "security_requirement"),
            ("access_levels", True, "security_requirement"),
            ("payment_processing", True, "security_requirement"),
            ("personal_data_processing", True, "security_requirement"),
            ("regulatory_requirements", True, "constraint"),
            ("hosting_requirements", False, "constraint"),
        )),
        _area("budget_and_timescale", "Budget and timescale", (
            ("budget", True, "budget_timeline"),
            ("target_launch_date", True, "budget_timeline"),
            ("fixed_deadlines", False, "budget_timeline"),
            ("external_dependencies", False, "constraint"),
            ("ongoing_maintenance", False, "non_functional_requirement"),
        )),
        _area("definition_of_success", "Definition of success", (
            ("success_criteria", True, "acceptance_criterion"),
            ("acceptance_demonstrations", True, "acceptance_criterion"),
            ("performance_expectations", False,
             "non_functional_requirement"),
            ("reliability_expectations", False,
             "non_functional_requirement"),
        )),
    ),
)
