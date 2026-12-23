"""The operator CLI (WO-06 AC-1): ``python -m app.cli``.

One command exists, ``bootstrap-owner``, and it exists because the
first organisation and its first owner are the hardest thing in the
system to create: nothing exists yet that could authorise the call, so
no route can be the door. The command runs from a terminal, by an
operator holding the Supabase service key, and never over HTTP.

The service path and the request path stay separate by design
(``ARCHITECTURE.md`` §4): the bootstrap writes through the service
factory (``SessionLocal``) because there is no principal to act as —
this command is what creates the first one — while every route in this
order runs on ``RequestDB`` only. Never open a ``SessionLocal``
inside a route to work around a row-level-security refusal.

Fail-closed order of operations: the settings are checked before a
session is opened and before the Admin API seam is called, so a
missing service key can write nothing and contact nothing. The key is
never logged, echoed or placed in a message. Refusals print one plain
line to stderr and exit non-zero; success prints one line to stdout.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Callable

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit.recorder import record
from app.core.config import Settings, SettingsError
from app.core.database import SessionLocal
from app.integrations import supabase_admin
from app.models import Organisation, OrgMember, ProjectMember
from app.organisations.slugs import slugify, unique_slug

#: What the seam looks like to this module: an email in, a user id out.
AdminSeam = Callable[[str], uuid.UUID]

#: The ``organisations.name`` column length; a longer name is refused,
#: not truncated — a name is the organisation's identity, and SQLite
#: would silently accept what Postgres refuses.
_NAME_MAX_LENGTH = 120

#: The longest email accepted (the ``clients.contact_email`` column
#: length is the house style for addresses).
_EMAIL_MAX_LENGTH = 255


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser with the one subcommand this order defines.
    """
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Operator commands for the discovery portal.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    bootstrap = subparsers.add_parser(
        "bootstrap-owner",
        help="create an organisation and its owner membership")
    bootstrap.add_argument(
        "--email", required=True,
        help="the owner's email address, a Supabase Auth user")
    bootstrap.add_argument(
        "--org", required=True, dest="org_name",
        help="the organisation's name; its slug is derived from it")
    return parser


def _serialise_per_user(session: Session, user_id: uuid.UUID) -> None:
    """Serialise concurrent bootstraps of one account, in-transaction.

    Two runs of the same email would otherwise both read "no
    memberships", both create an organisation, and leave one owner of
    two organisations — an account the resolver then refuses on every
    route. The lock is taken before the membership read and held to
    the end of the transaction: on Postgres a transaction-scoped
    advisory lock keyed on the user id; on SQLite, which has no
    advisory locks, a zero-row write statement that takes the
    database's write lock for the rest of the transaction, so the
    second run waits here until the first commits.

    Args:
        session: The service session the bootstrap runs on.
        user_id: The account every concurrent run of this email
            resolves to.
    """
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:u, 0))"),
            {"u": str(user_id)},
        )
    else:
        session.execute(text("UPDATE organisations SET slug = slug WHERE 0"))


def bootstrap_owner(
    *,
    email: str,
    org_name: str,
    settings: Settings,
    admin: AdminSeam,
    session_factory: Callable[[], Session],
) -> tuple[int, str]:
    """Create one organisation with one owner, or recognise it exists.

    The idempotency key is the pair (Supabase user, organisation
    name): the seam resolves the email to a user id — creating the
    Supabase user when absent — and the run then looks at every
    membership row that user already holds, under a per-user lock so
    a concurrent run of the same email cannot create a second
    organisation between the read and the write.

    * No rows at all: the organisation and the owner membership are
      created and one audit event is written.
    * An active owner row in an organisation with exactly this name:
      nothing is written and the command succeeds — the honest
      double-run.
    * Anything else the account holds — an owner row under another
      name, a lesser or suspended role, a stray project membership,
      rows spanning two organisations: refused. A person owns one
      organisation and belongs to one (the resolver's
      one-organisation rule), and the refusal message names neither
      organisation's private data.

    Args:
        email: The owner's email address, as given on the command line.
        org_name: The organisation name, as given on the command line;
            stripped of surrounding whitespace before anything else.
        settings: The application settings; the service key and the
            project URL are checked before anything else happens.
        admin: The Admin API seam — an email in, a user id out.
        session_factory: The service session factory to write through.

    Returns:
        The exit status (0 on success, 1 on refusal) and the one line
        to print — to stdout on success, to stderr on refusal.
    """
    if not settings.supabase_service_key:
        return 1, ("refusing: PORTAL_SUPABASE_SERVICE_KEY is not set;"
                   " the bootstrap will not run without the service key")
    if not settings.supabase_url:
        return 1, ("refusing: PORTAL_SUPABASE_URL is not set; the"
                   " bootstrap cannot reach the Admin API")
    org_name = org_name.strip()
    if not org_name or len(org_name) > _NAME_MAX_LENGTH:
        return 1, ("refusing: the organisation name must be 1 to"
                   f" {_NAME_MAX_LENGTH} characters long")
    if (not email or len(email) > _EMAIL_MAX_LENGTH or "@" not in email):
        return 1, "refusing: the email address is not usable"
    user_id = admin(email)
    with session_factory() as session:
        _serialise_per_user(session, user_id)
        org_rows = session.scalars(
            select(OrgMember).where(OrgMember.user_id == user_id)
        ).all()
        project_rows = session.scalars(
            select(ProjectMember).where(ProjectMember.user_id == user_id)
        ).all()
        organisations = {
            row.organisation_id for row in org_rows
        } | {
            row.organisation_id for row in project_rows
        }
        if organisations:
            if len(organisations) > 1:
                return 1, _REFUSED_ALREADY_A_MEMBER
            existing = session.get(Organisation, next(iter(organisations)))
            already_owner = (
                existing is not None
                and existing.name == org_name
                and any(
                    row.role == "owner" and row.status == "active"
                    for row in org_rows
                )
            )
            if not already_owner:
                return 1, _REFUSED_ALREADY_A_MEMBER
            return 0, ("organisation already bootstrapped with this"
                       " owner; nothing to do")
        base = slugify(org_name)
        slug = unique_slug(
            set(session.scalars(select(Organisation.slug))), base)
        for _attempt in (1, 2):
            organisation = Organisation(name=org_name, slug=slug)
            try:
                # the savepoint keeps the per-user lock alive when the
                # slug race loses: only the insert is rolled back
                with session.begin_nested():
                    session.add(organisation)
                    session.flush()
            except IntegrityError:
                # a concurrent bootstrap of the same fresh name
                # committed this slug between the read and the insert:
                # re-read what is taken and derive a fresh candidate
                slug = unique_slug(
                    set(session.scalars(select(Organisation.slug))), base)
                continue
            break
        else:
            return 1, "refusing: the organisation slug could not be made" \
                      " unique"
        session.add(OrgMember(
            organisation_id=organisation.id,
            user_id=user_id,
            role="owner",
            status="active",
        ))
        session.flush()
        record(
            session,
            organisation_id=organisation.id,
            actor_type="system",
            actor_user_id=None,
            action="organisation.bootstrapped",
            object_type="organisation",
            object_id=str(organisation.id),
            details={"owner_user_id": str(user_id)},
        )
        session.commit()
        return 0, f"organisation bootstrapped (slug {slug})"


#: The one refusal for an account that already belongs somewhere. It
#: deliberately names nothing: not the organisation, not its slug, not
#: its id — private data stays out of operator output.
_REFUSED_ALREADY_A_MEMBER = (
    "refusing: this account already holds a membership; an owner is"
    " created once, for one organisation, by the first bootstrap")


def main(
    argv: list[str] | None = None, *,
    settings: Settings | None = None,
    admin: AdminSeam | None = None,
) -> int:
    """Run the CLI.

    Args:
        argv: The argument vector; the process's own when ``None``.
        settings: The settings to run under; loaded from the process
            environment when ``None``. Tests hand theirs in.
        admin: The Admin API seam; the real one when ``None``. Tests
            hand their stub in — no test opens a socket.

    Returns:
        The process exit status: 0 on success, 1 on a refusal, 2 on a
        usage error (argparse's own code).
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    if settings is None:
        from app.core.config import get_settings

        try:
            settings = get_settings()
        except SettingsError as error:
            print(f"refusing: {error}", file=sys.stderr)
            return 1
    try:
        status, message = bootstrap_owner(
            email=args.email,
            org_name=args.org_name,
            settings=settings,
            admin=admin or supabase_admin.get_or_create_user_by_email,
            session_factory=SessionLocal,
        )
    except supabase_admin.SupabaseAdminError as error:
        # A plain line, never a traceback and never the key: the
        # message the seam raised names a status or a type and nothing
        # else.
        print(f"refusing: {error}", file=sys.stderr)
        return 1
    if status == 0:
        print(message)
    else:
        print(message, file=sys.stderr)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
