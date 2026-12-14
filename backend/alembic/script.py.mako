"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""

from __future__ import annotations
${imports if imports else ""}
import sqlalchemy as sa

from alembic import op

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    """Apply this revision's changes."""
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    """Undo this revision's changes."""
    ${downgrades if downgrades else "pass"}
