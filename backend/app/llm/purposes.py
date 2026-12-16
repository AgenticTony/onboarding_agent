"""The closed registry of purposes and their pinned settings.

Every model call names a purpose from :class:`Purpose`, and one table —
:class:`PURPOSE_PINS` — pins each purpose's model, effort level, output
schema and token budget in one place. A purpose without a pin, or a pin
without a purpose, fails the contract test, so the table can never be
half-written. Nothing outside this module may choose a model, an effort
level or a budget: a cheaper model anywhere is the owner's decision,
taken on numbers from the evaluation (WO-32), never a default
(ADR-006).

Model: ``claude-opus-5-5`` for every purpose — the whole model string,
no date suffix (ARCHITECTURE.md §11).

Effort: pinned explicitly per purpose. On this model adaptive thinking
is always on, thinking cannot be disabled, and the model's own default
is ``medium`` — not the ``high`` most models default to — so a level is
never left to the default. ``high`` marks the quality-critical purposes
(extraction fidelity, judgements, the deliverable document); ``medium``
marks the interactive and the descriptive ones. Nothing sits at
``xhigh`` or ``max`` until WO-32's numbers justify the spend: more
expensive effort is, like a cheaper model, the owner's decision.

Token budgets: ``max_tokens`` is a hard ceiling on total output —
thinking tokens included — so a budget too low truncates the output
mid-thought and looks like a schema failure (a ``max_tokens`` stop on a
structured purpose). The budgets below leave room for high-effort
thinking above each purpose's expected reply size, and are provisional
until WO-32 measures real ones.

Schemas: a pin's schema is a name and a pydantic model, or both
``None`` for a plain-text purpose. The complexity assessment schema is
pinned here from ARCHITECTURE.md §5, and WO-13 S2 pins the extraction
schema — :class:`~app.discovery.extraction.schema.ExtractionOutput` —
beside its prompt template (``extraction_v1.md``). Later orders pin
their purposes' schemas in this table when they write their prompts:
gap analysis and document grounding belong to the orders that reach
them; the plain-text purposes (interview reply, follow-up generation,
PRD narrative, image description) carry no schema by design.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

import pydantic

from app.discovery.extraction.schema import ExtractionOutput

#: The default model for every purpose (ADR-006, ARCHITECTURE.md §11).
#: The whole model string, no date suffix.
DEFAULT_MODEL = "claude-opus-5-5"

#: The documented effort levels, from the effort page read 2026-12-14.
EffortLevel = Literal["low", "medium", "high", "xhigh", "max"]


class UnknownPurposeError(ValueError):
    """A purpose the closed registry does not hold was named."""

    def __init__(self, purpose: object) -> None:
        """Refuse the purpose, naming it as given.

        Args:
            purpose: The value that matched no purpose; a configuration
                value, never personal data, so naming it is safe.
        """
        super().__init__(f"unknown llm purpose: {purpose!r}")


class Purpose(StrEnum):
    """Why a model call is being made; the closed set the order names."""

    INTERVIEW_REPLY = "interview_reply"
    EXTRACTION = "extraction"
    GAP_ANALYSIS = "gap_analysis"
    FOLLOWUP_GENERATION = "followup_generation"
    COMPLEXITY_ASSESSMENT = "complexity_assessment"
    PRD_NARRATIVE = "prd_narrative"
    DOCUMENT_GROUNDING = "document_grounding"
    IMAGE_DESCRIPTION = "image_description"


class ComplexityAssessment(pydantic.BaseModel):
    """The structured output of the complexity assessment purpose.

    The shape ARCHITECTURE.md §5 fixes: a level from 1 to 4, reasons,
    and the requirement ids the assessment cites. Stored as preliminary;
    never a time or cost estimate.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    level: int = pydantic.Field(ge=1, le=4)
    reasons: list[str]
    requirement_ids: list[str]


@dataclass(frozen=True)
class PurposePin:
    """One purpose's pinned model, effort, output schema and budget.

    Attributes:
        purpose: The purpose this pin belongs to.
        model: The model string, whole, with no date suffix.
        effort: The explicit effort level inside ``output_config``.
        max_tokens: The hard ceiling on output tokens, thinking
            included.
        schema_name: The stable name of the pinned output schema, or
            ``None`` for a plain-text purpose.
        schema_model: The pydantic model that validates the purpose's
            structured output, or ``None`` for a plain-text purpose.
            Exactly one of a later order's prompt versions and this
            schema may change together.
    """

    purpose: Purpose
    model: str
    effort: EffortLevel
    max_tokens: int
    schema_name: str | None
    schema_model: type[pydantic.BaseModel] | None


#: The one table: every purpose's pin, immutable, keyed by exactly the
#: purpose set. ``test_ac_2`` pins both directions: a ninth purpose
#: without a pin fails, and so does a pin whose purpose went away.
_PURPOSE_PINS: dict[Purpose, PurposePin] = {
    Purpose.INTERVIEW_REPLY: PurposePin(
        purpose=Purpose.INTERVIEW_REPLY,
        model=DEFAULT_MODEL,
        # medium: an interactive turn answers while the client waits;
        # conversational phrasing, and this model's own default level.
        effort="medium",
        # a reply is a few paragraphs; room for medium-effort thinking.
        max_tokens=2048,
        schema_name=None,
        schema_model=None,
    ),
    Purpose.EXTRACTION: PurposePin(
        purpose=Purpose.EXTRACTION,
        model=DEFAULT_MODEL,
        # high: verbatim evidence is the product — a wrong or missing
        # quote silently drops requirements, so precision over cost.
        effort="high",
        # a turn's candidates with quotes; the largest structured reply.
        max_tokens=8192,
        schema_name="extraction_v1",
        schema_model=ExtractionOutput,
    ),
    Purpose.GAP_ANALYSIS: PurposePin(
        purpose=Purpose.GAP_ANALYSIS,
        model=DEFAULT_MODEL,
        # high: a judgement across framework areas and contradictions.
        effort="high",
        # per-area findings over a bounded list.
        max_tokens=4096,
        schema_name=None,
        schema_model=None,
    ),
    Purpose.FOLLOWUP_GENERATION: PurposePin(
        purpose=Purpose.FOLLOWUP_GENERATION,
        model=DEFAULT_MODEL,
        # medium: phrasing one question the planner already chose.
        effort="medium",
        # a short question; room for thinking above it.
        max_tokens=2048,
        schema_name=None,
        schema_model=None,
    ),
    Purpose.COMPLEXITY_ASSESSMENT: PurposePin(
        purpose=Purpose.COMPLEXITY_ASSESSMENT,
        model=DEFAULT_MODEL,
        # high: a whole-project judgement with reasons and cited ids.
        effort="high",
        # a small structured output; room for thinking above it.
        max_tokens=2048,
        schema_name="complexity_assessment_v1",
        schema_model=ComplexityAssessment,
    ),
    Purpose.PRD_NARRATIVE: PurposePin(
        purpose=Purpose.PRD_NARRATIVE,
        model=DEFAULT_MODEL,
        # high: the deliverable document; the one output the client pays
        # for, so quality over cost here above all.
        effort="high",
        # long-form narrative sections at high effort.
        max_tokens=16384,
        schema_name=None,
        schema_model=None,
    ),
    Purpose.DOCUMENT_GROUNDING: PurposePin(
        purpose=Purpose.DOCUMENT_GROUNDING,
        model=DEFAULT_MODEL,
        # high: every grounded statement carries a verbatim quote; the
        # same fidelity rule as extraction.
        effort="high",
        # grounded statements with quotes over document chunks.
        max_tokens=8192,
        schema_name=None,
        schema_model=None,
    ),
    Purpose.IMAGE_DESCRIPTION: PurposePin(
        purpose=Purpose.IMAGE_DESCRIPTION,
        model=DEFAULT_MODEL,
        # medium: a faithful description of one rendered page; thorough,
        # not evidence-critical — quotes cite the source text, not the
        # description.
        effort="medium",
        # one page's description.
        max_tokens=2048,
        schema_name=None,
        schema_model=None,
    ),
}

PURPOSE_PINS: Mapping[Purpose, PurposePin] = MappingProxyType(_PURPOSE_PINS)


def pin_for(purpose: Purpose | str) -> PurposePin:
    """Return the pin for *purpose* from the closed table.

    Args:
        purpose: A purpose member, or its snake_case id.

    Returns:
        The purpose's pin: model, effort, output schema and token
        budget.

    Raises:
        UnknownPurposeError: When the value matches no purpose the
            registry holds — never a fall-through to a default pin.
    """
    try:
        return PURPOSE_PINS[purpose]  # type: ignore[index]
    except KeyError:
        raise UnknownPurposeError(purpose) from None
