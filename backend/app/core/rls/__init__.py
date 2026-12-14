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

S1 ships only the foundation module: context provisioning plus the
fail-closed REVOKE/ENABLE/FORCE on the six foundation tables. It grants
nothing to ``authenticated`` and defines no policies yet; S2's modules
add those for organisation members and project members.
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.engine import Connection

from app.core.rls import foundation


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


# One module per group of tenant tables; S2 appends the member-policy
# module here, one line, without touching this module's files.
RLS_MODULES: tuple[PolicyModule, ...] = (foundation,)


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
