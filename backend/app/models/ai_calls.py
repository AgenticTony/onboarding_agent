"""The ``ai_calls`` ledger: one row of facts per provider request (WO-12 S2).

Every model call the door makes writes one row here per provider
request — the retry attempts of one call included, because each attempt
spent real tokens. The row holds facts only: the purpose, the provider,
the model, the prompt version, the token counts, the cost as an exact
decimal, the latency, the outcome, the stop reason and where the
response says inference ran. **No column can hold text content** —
never a prompt, never a response, never an error message — so nothing
a client said or the model answered can leak through the ledger.

The row is written on the service path (:class:`app.core.database.\
SessionLocal`), never a request session: a request session runs as the
client, and a client must not write — or read — the organisation's
ledger. An organisation member reads their own organisation's rows and
nothing else; a project member has no policy on this table at all,
because what the organisation spent and which models it called are not
a client's business (the policy module implements exactly this).

The outcome set is closed: ``ok`` for a completed turn, ``refusal`` and
``truncated`` for their own typed outcomes, ``malformed_output`` for a
structured response that did not parse, ``incomplete_turn`` for a stop
reason that neither completed the turn nor named a known outcome
(``pause_turn`` and anything the provider adds later), and
``spend_limit``, ``provider_error`` and ``connection_error`` for the
failures the provider raised. A budget-exhausted call writes no row —
nothing was sent, nothing was spent.

Append-only like ``audit_events``: a ledger row is never edited, so
there is no ``updated_at``.
"""

from __future__ import annotations

import datetime
import decimal
import uuid

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import TenantBase, utcnow

# The closed purpose set of app/llm/purposes.py and the closed outcome
# set of the call helper, spelled here so the database holds both shut.
# Three copies exist — the Purpose enum, these lists, and the
# migration's CHECK — and they are kept together by contract test
# (test_wo12.py pins the model's lists to the enum and, on the
# Postgres leg, the live CHECKs to the model's lists), not by hope.
_PURPOSE_VALUES = (
    "'interview_reply', 'extraction', 'gap_analysis',"
    " 'followup_generation', 'complexity_assessment', 'prd_narrative',"
    " 'document_grounding', 'image_description'"
)

_OUTCOME_VALUES = (
    "'ok', 'refusal', 'truncated', 'malformed_output', 'spend_limit',"
    " 'provider_error', 'connection_error', 'incomplete_turn'"
)


class AICall(TenantBase):
    """One provider request's facts: what was asked about, what it cost.

    Attributes:
        id: The row's id.
        organisation_id: The organisation whose budget the call drew on.
        project_id: The project the call belonged to, when one did;
            nullable, through the composite same-organisation key.
        purpose: The purpose from the closed table.
        provider: The provider that answered (``anthropic``, ``fake``).
        model: The whole model string that answered.
        prompt_version: The version of the prompt template the call
            rendered, from the committed manifest.
        input_tokens: The input tokens the response reported.
        output_tokens: The output tokens the response reported.
        cost: The call's exact cost, computed by ``app.llm.pricing``.
        latency_ms: The request's wall-clock duration in milliseconds.
        outcome: The closed outcome set above.
        stop_reason: The response's stop reason, or ``None`` when the
            provider raised instead of answering.
        inference_geo: Where the response says inference ran, recorded
            as reported — the reference types it a string or null, not
            a closed set, so no CHECK constrains it; a value longer
            than the column's 32 characters is cut to that length
            before the insert, so no geography string can lose a row.
        created_at: When the row was written, aware UTC; the monthly
            budget sum reads it.
    """

    __tablename__ = "ai_calls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "project_id"],
            ["projects.organisation_id", "projects.id"],
        ),
        CheckConstraint(
            f"purpose IN ({_PURPOSE_VALUES})", name="purpose_values"),
        CheckConstraint(
            f"outcome IN ({_OUTCOME_VALUES})", name="outcome_values"),
        CheckConstraint("input_tokens >= 0", name="input_tokens_non_negative"),
        CheckConstraint(
            "output_tokens >= 0", name="output_tokens_non_negative"),
        CheckConstraint("cost >= 0", name="cost_non_negative"),
        CheckConstraint("latency_ms >= 0", name="latency_non_negative"),
        # the monthly budget sum: one organisation's rows in created_at
        # order. Explicitly named — the naming convention would derive
        # the same prefix as TenantBase's single-column organisation
        # index, and two indexes starting with the same column must not
        # collide on one name.
        Index(
            "ix_ai_calls_organisation_id_created_at",
            "organisation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True,
                                          default=uuid.uuid4)
    project_id: Mapped[uuid.UUID | None] = mapped_column()
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost: Mapped[decimal.Decimal] = mapped_column(
        Numeric(12, 6), nullable=False)
    latency_ms: Mapped[int] = mapped_column(nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    inference_geo: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime.datetime] = mapped_column(
        default=utcnow, nullable=False)
