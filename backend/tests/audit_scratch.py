"""Empty the audit trail of a scratch test database (WO-26 S1).

The append-only guard refuses every ``UPDATE``, ``DELETE`` and
``TRUNCATE`` on ``audit_events`` — for the table owner and for a
superuser too — so a test that seeded committed audit rows cannot
simply delete them, and the foreign key from ``audit_events`` to
``projects`` will not let the project go first.

This module is the one way a *test* does it, and nothing under
``app/`` knows it exists: the guard is disabled by name for a single
transaction, the rows go, and the guard is armed again before that
transaction commits. A failure anywhere in between rolls the whole
transaction back, the disabled state with it, because a trigger's
enabled state is catalog data like any other (postgresql.org,
``ALTER TABLE``, "DISABLE/ENABLE TRIGGER").

The guard's name is read from the policy module, never spelled here,
and the module proves it is armed again — in the transaction and once
more after the commit — so a purge can never leave a scratch database
unguarded for the next test without this module failing first.

On SQLite — no row-level security, no guard — and on a database below
the revision that brings the guard, the delete is plain.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy import Delete


def guard_armed() -> bool:
    """Return whether the append-only guard exists and is armed.

    On SQLite there is no guard to arm, and the question is answered
    ``True``: nothing there can change history by another door.

    Returns:
        ``False`` only on PostgreSQL, when the guard is missing or is
        not in the fire-always mode.
    """
    from app.core import database
    from app.core.rls import member_policies
    from app.models import AuditEvent

    engine = database.get_engine()
    with engine.connect() as connection:
        if connection.dialect.name != "postgresql":
            return True
        trigger = member_policies.TRIGGERS[AuditEvent.__tablename__]
        state = connection.exec_driver_sql(
            "SELECT tgenabled FROM pg_trigger"
            " WHERE tgname = %s AND NOT tgisinternal", (trigger,),
        ).scalar_one_or_none()
    return state == "A"


def purge_audit_events(*statements: Delete) -> int:
    """Run DELETE statements on ``audit_events`` with the guard lifted.

    Args:
        *statements: The ``sqlalchemy.delete`` statements to run, in
            order, inside one transaction of their own.

    Returns:
        The number of rows the statements deleted.

    Raises:
        AssertionError: When, after the work, the guard is not armed.
        sqlalchemy.exc.DBAPIError: For a statement the database
            refuses; the transaction has then been rolled back, the
            guard's state with it.
    """
    from app.core import database
    from app.core.rls import member_policies
    from app.models import AuditEvent

    engine = database.get_engine()
    deleted = 0
    with engine.connect() as connection:
        postgres = connection.dialect.name == "postgresql"
        present = None
        transaction = connection.begin()
        try:
            if postgres:
                table = AuditEvent.__tablename__
                trigger = member_policies.TRIGGERS[table]
                present = connection.exec_driver_sql(
                    "SELECT 1 FROM pg_trigger"
                    " WHERE tgname = %s AND NOT tgisinternal", (trigger,),
                ).first()
                if present is not None:
                    connection.exec_driver_sql(
                        f'ALTER TABLE public."{table}"'
                        f' DISABLE TRIGGER "{trigger}"'
                    )
            for statement in statements:
                deleted += connection.execute(statement).rowcount or 0
        except BaseException:
            transaction.rollback()
            raise
        if postgres and present is not None:
            connection.exec_driver_sql(
                f'ALTER TABLE public."{table}"'
                f' ENABLE ALWAYS TRIGGER "{trigger}"'
            )
        transaction.commit()
    if not guard_armed():
        raise AssertionError(
            "the append-only guard is not armed after a purge")
    return deleted
