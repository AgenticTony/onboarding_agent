"""The one row-level-security package.

``apply_rls(connection)`` is the single entry point the migrations and
the test bootstrap call (AC-3, widened by S2). The registry holds one
module per group of tables — one line per module, so two work orders
never edit the same policy file: an order that adds tables adds its own
module and its own registry line, and declares its tables in the
module's ``TABLES``. ``declared_tables()`` is the union, and
``fail_closed_statements(table)`` routes to the module that owns the
table — together they let a source-level test prove that every table in
the ORM metadata is declared by exactly the registered modules.

The foundation module (S1) provisions the Supabase-compatible context
and fails every foundation table closed: REVOKE, ENABLE, FORCE. The
member-policy module (S2) attaches to the same six tables — the
foundation stays first in the registry, so fail-closed ownership never
moves — and adds the ``authenticated`` DML grants, the private-schema
``SECURITY DEFINER`` helpers and the per-table member policies of
``ARCHITECTURE.md`` §4. The discovery module (WO-11 S1) owns the four
discovery tables: the same member policies on them, the project-member
read of a project's requirements, evidence and questions, and the
``BEFORE UPDATE`` triggers that hold a project member to the
confirmation columns and stamp the confirmer. The invitation module
(WO-06 S2) owns the ``invitations`` table: organisation members read
and the working roles write, and a project member has no policy on it
at all. The ai_calls module (WO-12 S2) owns the model-usage ledger: an
organisation member reads their own organisation's rows,
``authenticated`` holds SELECT only, and no project-member policy
exists at all — the ledger is written on the service path. The
consents module (WO-07) owns ``consents``: organisation members read,
project members read and insert their own rows, and no one updates or
deletes a consent. The rate-limit module (WO-07) owns
``rate_limit_buckets``: fail-closed and nothing else — the limiter
runs before a principal exists, on the service path alone. The jobs
module (WO-13) owns ``jobs``: fail-closed and nothing else — the queue
runs on the service path alone, scoped by the job's own organisation
and project. The finding-link module (WO-13 S2) owns
``finding_requirements``: the same member policies as findings — a
project member holds nothing on it at all. The interview module
(WO-14) owns ``discovery_sessions`` and ``messages``: an organisation
member reads and writes sessions and reads messages, a project member
reads their own project's session and messages, pauses the session
through the column-freezing trigger, and inserts their own client
message alone.
project member holds nothing on it at all. The document module
(WO-16) owns ``documents``: organisation members read and the
working roles write, a project member reads their own project's
documents and inserts their own uploads, and no project-member
update or delete policy exists at all — a client can never change a
document's status or key.
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.engine import Connection

from app.core.rls import (
    ai_call_policies,
    consents_policies,
    discovery_policies,
    document_policies,
    finding_link_policies,
    foundation,
    interview_policies,
    invitation_policies,
    job_policies,
    member_policies,
    ratelimit_policies,
)


class PolicyModule(Protocol):
    """The contract every module in ``RLS_MODULES`` satisfies."""

    #: The tenant tables this module is responsible for.
    TABLES: tuple[str, ...]

    def table_statements(self, table: str) -> tuple[str, ...]:
        """Return the fail-closed statements for one of ``TABLES``.

        Args:
            table: The table name.

        Returns:
            The REVOKE, ENABLE and FORCE statements for it.
        """

    def apply(self, connection: Connection) -> None:
        """Apply the module's SQL, idempotently, to one connection.

        Args:
            connection: The connection the migration or bootstrap runs on.
        """


# One module per group of tenant tables. The foundation module stays
# first: fail_closed_statements routes to the first module that
# declares a table, and fail-closed ownership of the foundation tables
# is the foundation module's to keep. The discovery and invitation
# modules run after the member module, and their policies and triggers
# call the membership helpers the member module provisions in the
# private schema. The consents module likewise calls those helpers; the
# rate-limit module grants nothing at all; the ai_calls module's ledger
# is written on the service path alone.
RLS_MODULES: tuple[PolicyModule, ...] = (
    foundation, member_policies, discovery_policies, invitation_policies,
    consents_policies, ratelimit_policies, ai_call_policies, job_policies,
    finding_link_policies, interview_policies, document_policies,
)


def declared_tables() -> frozenset[str]:
    """Return every table any registered policy module declares.

    Returns:
        The union of all ``TABLES`` across ``RLS_MODULES``.
    """
    return frozenset(
        table for module in RLS_MODULES for table in module.TABLES
    )


def fail_closed_statements(table: str) -> tuple[str, ...]:
    """Return the fail-closed statements from the module owning *table*.

    Args:
        table: The table name.

    Returns:
        The REVOKE, ENABLE and FORCE statements for it.

    Raises:
        KeyError: When no registered module declares the table.
    """
    for module in RLS_MODULES:
        if table in module.TABLES:
            return module.table_statements(table)
    raise KeyError(
        f"no policy module in RLS_MODULES declares the table {table!r}"
    )


def apply_rls(connection: Connection) -> None:
    """Apply every policy module, in registry order, to one connection.

    Args:
        connection: The connection the migration or bootstrap runs on.
    """
    for module in RLS_MODULES:
        module.apply(connection)
