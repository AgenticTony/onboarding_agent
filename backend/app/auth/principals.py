"""Resolve a verified subject to membership rows (WO-05 AC-2).

A principal is a fact about the database, never a fact about the
token: Supabase's ``user_metadata``, ``app_metadata`` and custom
claims are user-editable or issuer-side noise, and this module does
not read them. The only input is the subject the verifier already
authenticated, and the only outputs come from ``org_members`` and
``project_members`` rows with ``status = 'active'``.

Resolution precedence (documented, and what the row-level-security
policies of WO-04 S2 already enforce in the database):

* An active ``org_members`` row makes an :class:`OrgPrincipal`. An
  organisation member sees every project in their organisation
  (ARCHITECTURE.md §4), so that is the widest membership and it wins.
* Otherwise, active ``project_members`` rows make a
  :class:`ProjectPrincipal` over exactly those projects.
* Otherwise there is no principal at all — 403 ``not_a_member``, and
  a suspended membership counts as none, on either table.
* The one-organisation rule spans both tables: every active row an
  account holds — organisation and project — must name the one
  organisation. A user active in two organisations, in any
  combination of rows, is ambiguous — the database's policies would
  show them two tenants at once — and is refused
  (:class:`AmbiguousMembershipError`), never guessed. A user whose
  active rows all name one organisation is fine, however many
  projects that spans.

Lookups run through the service factory (:data:`SessionLocal`),
explicitly scoped by ``user_id`` and ``status`` — never through a
request session: under WO-04 S2's policies ``org_members`` and
``project_members`` are deny-all for clients (a client resolving
their own principal through RLS would see nothing, and a lookalike
table with weaker policies would hand out memberships). Each lookup
closes its service session before the caller opens the request
session bound to the verified subject (``RequestSessionLocal``),
so the two never share a transaction.
"""

from __future__ import annotations

import dataclasses
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.models import OrgMember, Project, ProjectMember


class AmbiguousMembershipError(RuntimeError):
    """The subject holds active memberships across organisations.

    Refused rather than resolved: a principal naming one organisation
    would be a guess between tenants, and the caller sees 403.
    """


@dataclasses.dataclass(frozen=True)
class OrgPrincipal:
    """An active organisation member: the widest membership.

    Attributes:
        user_id: The verified subject.
        organisation_id: The one organisation the membership names.
        role: ``owner``, ``admin``, ``analyst`` or ``viewer`` — from
            the row, never from a claim.
    """

    user_id: uuid.UUID
    organisation_id: uuid.UUID
    role: str


@dataclasses.dataclass(frozen=True)
class ProjectMembership:
    """One active project membership row.

    Attributes:
        organisation_id: The organisation the project belongs to.
        project_id: The project the membership names.
        role: The row's role, ``client`` for a client.
    """

    organisation_id: uuid.UUID
    project_id: uuid.UUID
    role: str


@dataclasses.dataclass(frozen=True)
class ProjectPrincipal:
    """An active project member: a client, over their own projects.

    All memberships must name one organisation — enforced at
    construction, because a principal spanning organisations is the
    ambiguity :class:`AmbiguousMembershipError` exists for.
    """

    user_id: uuid.UUID
    memberships: tuple[ProjectMembership, ...]

    def __post_init__(self) -> None:
        """Refuse memberships that span organisations."""
        organisations = {row.organisation_id for row in self.memberships}
        if len(organisations) > 1:
            raise AmbiguousMembershipError(
                "project memberships span more than one organisation")

    @property
    def organisation_id(self) -> uuid.UUID:
        """Return the one organisation every membership names."""
        return self.memberships[0].organisation_id

    @property
    def project_ids(self) -> frozenset[uuid.UUID]:
        """Return every project an active membership names."""
        return frozenset(row.project_id for row in self.memberships)

    @property
    def role(self) -> str:
        """Return the memberships' role (one client, one role)."""
        return self.memberships[0].role


#: What :func:`resolve_principal` returns for a member of anything.
Principal = OrgPrincipal | ProjectPrincipal


def _active_membership_organisations(
        session: Session, user_id: uuid.UUID) -> set[uuid.UUID]:
    """Return every organisation the subject holds an active row in.

    Both tables, ``org_members`` and ``project_members``: the
    one-organisation rule is about all of an account's active rows
    together, not each table separately.

    Args:
        session: The open service session to read through.
        user_id: The subject whose rows are collected.

    Returns:
        The organisations named by any active membership row.
    """
    organisations = {
        row.organisation_id
        for row in session.scalars(
            select(OrgMember).where(
                OrgMember.user_id == user_id,
                OrgMember.status == "active",
            )
        ).all()
    }
    organisations.update(
        row.organisation_id
        for row in session.scalars(
            select(ProjectMember).where(
                ProjectMember.user_id == user_id,
                ProjectMember.status == "active",
            )
        ).all()
    )
    return organisations


def resolve_principal(user_id: uuid.UUID) -> Principal | None:
    """Resolve a verified subject to their membership rows.

    Args:
        user_id: The subject the token verifier authenticated.

    Returns:
        The principal the database justifies, or ``None`` when the
        subject holds no active membership on either table — the
        403 ``not_a_member`` case. Suspended rows count as none.

    Raises:
        AmbiguousMembershipError: When active rows across the two
            tables name more than one organisation: refused, never
            guessed.
    """
    with SessionLocal() as session:
        organisations = _active_membership_organisations(session, user_id)
        if not organisations:
            return None
        if len(organisations) > 1:
            raise AmbiguousMembershipError(
                "active memberships span more than one organisation")
        org_row = session.scalars(
            select(OrgMember).where(
                OrgMember.user_id == user_id,
                OrgMember.status == "active",
            )
        ).first()
        if org_row is not None:
            principal: Principal | None = OrgPrincipal(
                user_id=user_id,
                organisation_id=org_row.organisation_id,
                role=org_row.role,
            )
        else:
            project_rows = session.scalars(
                select(ProjectMember).where(
                    ProjectMember.user_id == user_id,
                    ProjectMember.status == "active",
                )
            ).all()
            principal = ProjectPrincipal(
                user_id=user_id,
                memberships=tuple(
                    ProjectMembership(
                        organisation_id=row.organisation_id,
                        project_id=row.project_id,
                        role=row.role,
                    )
                    for row in project_rows
                ),
            )
    # the service session is closed; the caller opens the request
    # session bound to the subject on its own, never on this one
    return principal


def may_access_project(user_id: uuid.UUID, project_id: uuid.UUID) -> bool:
    """Return whether *user_id* may see *project_id*.

    The project-route rule (ARCHITECTURE.md §4): an active
    ``project_members`` row for exactly this project, or an active
    ``org_members`` row for the project's organisation — an
    organisation member sees every project in their organisation, a
    project member sees only their own. A project that does not exist
    answers ``False`` like any other foreign project, so the caller
    answers one indistinguishable 404. And the one-organisation rule
    of :func:`resolve_principal` is applied here too: an account
    whose active rows span organisations — a stray project row in
    another organisation, say — is refused, never admitted through
    the stray row.

    Args:
        user_id: The verified subject.
        project_id: The project the route names.

    Returns:
        True only for a real project this subject is a member of,
        directly or through their organisation, with every active row
        the account holds naming that one organisation.
    """
    with SessionLocal() as session:
        project = session.get(Project, project_id)
        if project is None:
            return False
        admitted = (
            session.scalars(
                select(ProjectMember).where(
                    ProjectMember.user_id == user_id,
                    ProjectMember.project_id == project_id,
                    ProjectMember.status == "active",
                )
            ).first()
            is not None
            or session.scalars(
                select(OrgMember).where(
                    OrgMember.user_id == user_id,
                    OrgMember.organisation_id == project.organisation_id,
                    OrgMember.status == "active",
                )
            ).first()
            is not None
        )
        if not admitted:
            return False
        # the same ambiguity rule the resolver enforces: no stray row
        # of another organisation can carry this user into a project
        return len(
            _active_membership_organisations(session, user_id)
        ) == 1
