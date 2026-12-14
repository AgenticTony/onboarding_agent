"""The member-policy migration: grants and policies for authenticated.

``apply_rls`` applies the live policy registry, whatever modules it
holds when it runs: on a fresh database, revision 0001 — which calls
the same entry point — already converges to the full package, so this
revision's upgrade is what carries a pre-S2 database (fail-closed, no
grants) up to the member-policy state. Its ``downgrade()`` is where the
reversal lives: it strips the member layer back to the fail-closed S1
state — policies dropped, grants revoked, ``portal_rls`` gone — which
is what makes ``upgrade head → downgrade 0001 → downgrade base →
upgrade head`` genuinely reversible on PostgreSQL; on SQLite both
directions are documented no-ops.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op
from app.core.rls import apply_rls, member_policies

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the policy package: provisioning, grants, policies."""
    apply_rls(op.get_bind())


def downgrade() -> None:
    """Remove this slice's policies and grants, drop the private schema."""
    member_policies.remove(op.get_bind())
