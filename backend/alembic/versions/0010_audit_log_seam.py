"""The audit log's own columns and its append-only guard (WO-26 S1).

``audit_events`` gains the two columns the record seam needs —
``actor_type``, from the closed set a person in an organisation, a
client, a job, the system, and ``request_id``, the request the event
was written in — plus the check constraint that keeps the pair honest:
a person carries a user id, a job and the system carry none. Both are
nullable, and the rows that predate them keep ``NULL``: back-filling a
guess would rewrite history, which is exactly what this table exists
to make impossible.

The upgrade then re-applies the policy package, which from this source
onwards installs the guard: one statement-level trigger refusing
``UPDATE``, ``DELETE`` and ``TRUNCATE`` for every role, the table
owner included, armed to fire under every replication role. A fresh
database has had the same guard since revision 0001 for the same
reason — every table-creating revision applies the whole live package.

The downgrade removes the guard before anything that depends on it —
the function cannot drop while the trigger stands — then the
constraint and the columns.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.core.rls import apply_rls, member_policies

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

# The actor-shape rule, identical to the ORM model's
# (app/models/tenants.py).
_ACTOR_SHAPE = (
    "actor_type IS NULL"
    " OR (actor_type IN ('org_member', 'client')"
    "     AND actor_user_id IS NOT NULL)"
    " OR (actor_type IN ('job', 'system')"
    "     AND actor_user_id IS NULL)"
)


def upgrade() -> None:
    """Add the seam's columns and their rule; arm the guard."""
    # Batch mode: SQLite has no ALTER ADD CONSTRAINT, so the columns
    # and the rule travel through Alembic's copy-and-move there and as
    # plain statements on PostgreSQL.
    with op.batch_alter_table("audit_events") as batch:
        batch.add_column(sa.Column(
            "actor_type", sa.String(length=16), nullable=True,
            comment=(
                "Who acted: an organisation member or a client carries a"
                " user id; a job or the system carries none. NULL marks"
                " the rows written before this column existed.")))
        batch.add_column(sa.Column(
            "request_id", sa.String(length=64), nullable=True,
            comment=(
                "The request the event was written in, the id the response"
                " carried. NULL outside a request — a job, the bootstrap.")))
        batch.create_check_constraint("actor_shape", _ACTOR_SHAPE)
    # The package installs the guard now that the columns exist.
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Disarm the guard, then remove the rule and the columns."""
    member_policies.remove_audit_guard(op.get_bind())
    with op.batch_alter_table("audit_events") as batch:
        batch.drop_constraint("actor_shape", type_="check")
        batch.drop_column("actor_type")
        batch.drop_column("request_id")
