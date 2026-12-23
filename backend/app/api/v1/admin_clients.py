"""Admin routes for clients (WO-06 AC-2).

The organisation-side surface the dashboard lists and creates clients
through. Reads are for any active organisation member; writes are for
``owner``, ``admin`` and ``analyst`` — the same roles the database's
own INSERT policy on ``clients`` admits, an agreement test_ac_2 pins
from both sides — and a ``viewer`` is refused at 403 before any row or
audit event exists. Every query runs on the request session bound to
the verified principal: no route adds a ``WHERE organisation_id`` for
isolation, because row-level security is the isolation (invariants 1
and 9) and a remembered filter is what those invariants forbid
relying on.

Every write is one transaction with exactly one audit event through
the shared helper: the client row is flushed first, then
:func:`app.audit.recorder.record` appends and flushes the event,
so a write whose event cannot be stored does not happen.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import select

from app.audit.recorder import record
from app.auth.dependencies import RequestDB, require_org_member
from app.auth.principals import OrgPrincipal
from app.models import Client

router = APIRouter(prefix="/api/v1/admin")


class ClientCreate(BaseModel):
    """The body of a client creation.

    Strict and closed: a body with an unknown field, a value of the
    wrong type, an empty name, an over-long value or a malformed
    email is a 422, and the caps match the column lengths. Whitespace
    is stripped first, so a name of blanks is empty and refused, not
    stored.
    """

    model_config = ConfigDict(
        strict=True, extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    contact_email: EmailStr | None = Field(default=None, max_length=255)


class ClientResponse(BaseModel):
    """One client, as an organisation member may see it."""

    id: uuid.UUID
    name: str
    contact_email: str | None
    created_at: datetime.datetime


@router.get("/clients", response_model=list[ClientResponse])
def list_clients(
    principal: Annotated[OrgPrincipal, Depends(require_org_member())],
    session: RequestDB,
) -> list[ClientResponse]:
    """List the clients the caller's organisation rows let them see.

    No scope is added to the statement: the request session runs as
    the verified subject under row-level security, and the policies
    are what one organisation's whole client list comes from.

    Args:
        principal: Any active organisation member.
        session: The request session bound to that principal.

    Returns:
        The clients visible to the caller, and nothing else.
    """
    del principal  # the session already carries the principal's subject
    clients = session.scalars(
        select(Client).order_by(Client.created_at, Client.id)
    ).all()
    return [
        ClientResponse(
            id=client.id,
            name=client.name,
            contact_email=client.contact_email,
            created_at=client.created_at,
        )
        for client in clients
    ]


@router.post("/clients", response_model=ClientResponse, status_code=201)
def create_client(
    payload: ClientCreate,
    principal: Annotated[
        OrgPrincipal, Depends(require_org_member("owner", "admin", "analyst"))
    ],
    session: RequestDB,
) -> ClientResponse:
    """Create one client in the caller's organisation (201, RFC 9110).

    The organisation comes from the principal, never from the body:
    tenancy is identity, and identity comes only from the principal
    dependencies. The write and its audit event share one transaction.

    Args:
        payload: The validated creation body.
        principal: An active ``owner``, ``admin`` or ``analyst``.
        session: The request session bound to that principal.

    Returns:
        The created client, described in the response body.
    """
    client = Client(
        organisation_id=principal.organisation_id,
        name=payload.name,
        contact_email=payload.contact_email,
    )
    session.add(client)
    session.flush()
    record(
        session,
        organisation_id=principal.organisation_id,
        actor_type="org_member",
        actor_user_id=principal.user_id,
        action="client.created",
        object_type="client",
        object_id=str(client.id),
    )
    return ClientResponse(
        id=client.id,
        name=client.name,
        contact_email=client.contact_email,
        created_at=client.created_at,
    )
