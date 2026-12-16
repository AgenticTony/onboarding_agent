"""The structured output the extraction purpose asks for (WO-13 S2).

This is the schema pinned to the ``extraction`` purpose in
``backend/app/llm/purposes.py``: the model answers one turn with
candidates, updates, contradictions and clarifications, and nothing
else. The pin's ``schema_model`` is :class:`ExtractionOutput`, so the
provider validates the answer against this model before the handler
ever sees it — and everything here is checked *again*, item by item,
against the source, by :mod:`app.discovery.extraction.rules`.

Design notes, each from the documented behaviour of structured output
(platform.claude.com, "Structured outputs", read 2026-12-16):

* **No enums.** The API does not guarantee the capitalisation of enum
  values, so closed sets (the MoSCoW priority) arrive as plain strings
  and are judged here in code, where the comparison is exact.
* **Required-and-nullable over optional.** Every parameter the grammar
  would otherwise treat as optional is required and may be ``null``
  (``evidence`` on an inference): fewer grammar branches, and the
  model states the absence instead of the schema implying it.
* **Everything capped.** Statements, quotes, summaries and questions
  carry length caps, and lists carry item bounds. The wire schema the
  provider sends is the SDK's ``transform_schema`` rendering, which
  moves each cap into the field's description because the API's
  grammar supports no constraint keywords — the answer is still
  validated against this full model, so an answer beyond a cap does
  not parse: the malformed-answer path, not a silent trim.
* ``extra="forbid"`` everywhere: a field the schema does not name is
  a schema change, not an answer.

Ids are strings, never UUIDs: the wire schema carries no UUID format,
and an id that is not one of the project's own resolves to nothing in
validation — which is exactly the rule.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ExtractedQuote(BaseModel):
    """One quote tying an item to the message it cites.

    Attributes:
        message_id: The cited message's id, as the turn holds it.
        quote: What the message said, claimed verbatim; the rules
            check it against the message before anything is stored.
    """

    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1, max_length=64)
    quote: str = Field(min_length=1, max_length=2000)


class ExtractedCandidate(BaseModel):
    """One proposed requirement extracted from the turn.

    Attributes:
        slot_id: The discovery slot the requirement would fill.
        statement: What the requirement says, in the model's words.
        priority: The MoSCoW class the model proposes: ``must``,
            ``should``, ``could`` or ``wont``, case-insensitively.
        inferred: Whether the model flags the statement as its own
            inference rather than something the client said.
        evidence: The quote supporting the statement, or ``null`` for
            an inference that cites nothing.
    """

    model_config = ConfigDict(extra="forbid")

    slot_id: str = Field(min_length=1, max_length=64)
    statement: str = Field(min_length=1, max_length=2000)
    priority: str = Field(min_length=1, max_length=8)
    inferred: bool
    evidence: ExtractedQuote | None


class ExtractedUpdate(BaseModel):
    """One new piece of evidence for an existing requirement.

    Attributes:
        requirement_id: The existing requirement the quote supports,
            as its id string.
        evidence: The quote, which must verify against its message
            before anything is stored.
    """

    model_config = ConfigDict(extra="forbid")

    requirement_id: str = Field(min_length=1, max_length=64)
    evidence: ExtractedQuote


class ExtractedContradiction(BaseModel):
    """One reported contradiction between existing requirements.

    Attributes:
        requirement_ids: The ids of the requirements that disagree,
            all of the job's own project. How many distinct ids it
            takes to disagree is the rules' judgement, not the
            schema's: a list that names too few is dropped there and
            counted, never fatal to the whole answer.
        summary: What the contradiction is, in the model's words.
        evidence: The quote in which the contradiction shows.
    """

    model_config = ConfigDict(extra="forbid")

    requirement_ids: list[str] = Field(min_length=1, max_length=8)
    summary: str = Field(min_length=1, max_length=1000)
    evidence: ExtractedQuote


class ExtractedClarification(BaseModel):
    """One clarification the turn left open.

    Attributes:
        slot_id: The slot the clarification is about.
        question: The question to put to the client.
        could_not_answer: Whether the client could not answer in this
            turn; a question they could not answer is recorded as
            unresolved rather than left blocking.
        evidence: The quote showing the ambiguity, or ``null``.
    """

    model_config = ConfigDict(extra="forbid")

    slot_id: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=1000)
    could_not_answer: bool
    evidence: ExtractedQuote | None


class ExtractionOutput(BaseModel):
    """The whole structured answer for one turn.

    Attributes:
        candidates: New requirements proposed from this turn.
        updates: New evidence for existing requirements.
        contradictions: Contradictions reported between existing
            requirements.
        clarifications: Clarifications this turn left open.
    """

    model_config = ConfigDict(extra="forbid")

    candidates: list[ExtractedCandidate] = Field(max_length=50)
    updates: list[ExtractedUpdate] = Field(max_length=50)
    contradictions: list[ExtractedContradiction] = Field(max_length=20)
    clarifications: list[ExtractedClarification] = Field(max_length=20)
