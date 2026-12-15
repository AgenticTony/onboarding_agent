"""The Supabase Admin API seam (WO-06 AC-1, WO-07 AC-2).

Two functions — :func:`get_or_create_user_by_email` for the bootstrap
command and :func:`get_confirmed_email` for invitation acceptance —
are the only places the application reaches Supabase's Auth Admin
API. Tests substitute them with stubs, and no test ever opens a
socket: the one HTTP exchange lives in
:meth:`SupabaseAdminClient._request` and nothing else in the
repository calls it.

The service key is a server-side secret — the ``service_role`` legacy
JWT or a new ``sb_secret_`` key — that bypasses row-level security on
Supabase's side. It is passed in explicitly, never logged, never
echoed, never placed in an error message: every failure this module
reports names a status code or an exception type and nothing else.
Both headers the Auth Admin endpoints read carry it (``apikey`` and
``Authorization: Bearer``, the pair the official SDKs send), so either
key format works.

Endpoints used (supabase.com, Auth Admin API reference):
``GET /auth/v1/admin/users`` with ``page`` and ``per_page`` to look a
user up by email — there is no by-email endpoint — and
``POST /auth/v1/admin/users`` to create one, with ``email_confirm``
set because the operator bootstrapping their own owner has asserted
the address; a 422 answers that the user already exists, which the
lookup missed only through a race, so it is re-read once and returned.
WO-07 adds ``GET /auth/v1/admin/users/{id}``: the user object by id,
whose ``email`` and ``email_confirmed_at`` decide whether a verified
subject's confirmed address may open the invitation it presents.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx2
from httpx2 import BaseTransport

from app.core.config import Settings

#: The whole-exchange timeout for one Admin API call, in seconds.
_TIMEOUT = 10.0

#: How many users one list page asks for; a short page (or the API's
#: own ``next_page`` marker, when it sends one) ends the scan.
_PER_PAGE = 1000

#: GoTrue's status for a refused create: either the email already
#: exists or the address itself failed validation.
_ALREADY_REGISTERED = 422

#: GoTrue's machine code for the first of those two cases — the only
#: one the re-read path answers. Hosted Supabase sends it; a self-hosted
#: GoTrue too old to carry ``error_code`` will misreport a genuine race
#: as a validation refusal, which fails closed either way.
_ERROR_USER_EXISTS = "user_already_exists"


class SupabaseAdminError(RuntimeError):
    """The Admin API could not be reached or answered unusably."""


class SupabaseAdminClient:
    """A minimal Auth Admin API client for one purpose.

    It holds the project URL and the service key, refuses anything but
    an HTTPS URL, and puts every HTTP exchange through the one
    :meth:`_request` method. It follows no redirects — a redirect
    chain could leave HTTPS — and reports failures as status codes
    and exception types only. An HTTP transport may be injected for
    tests, which is how the one HTTP call is exercised without a
    socket.
    """

    def __init__(
        self, supabase_url: str, service_key: str, *,
        transport: BaseTransport | None = None,
    ) -> None:
        """Hold the project URL and the service key.

        Args:
            supabase_url: The Supabase project URL
                (``https://<project>.supabase.co``).
            service_key: The server-side service key
                (``service_role`` JWT or ``sb_secret_``).
            transport: An ``httpx2`` transport to exchange every
                request against; the real network transport when
                ``None``. Tests inject a mock.

        Raises:
            SupabaseAdminError: When the URL is not HTTPS with a host,
                or the key is empty — fail closed before anything is
                called, the way the token verifier does.
        """
        split = urlsplit(supabase_url)
        if split.scheme != "https" or not split.netloc:
            raise SupabaseAdminError(
                "refusing to call the Admin API over anything but an"
                " HTTPS project URL")
        if not service_key:
            raise SupabaseAdminError("the service key is empty")
        self._base_url = supabase_url.rstrip("/")
        self._service_key = service_key
        self._transport = transport

    def get_or_create_user_by_email(self, email: str) -> uuid.UUID:
        """Return the user id for *email*, creating the user if absent.

        Args:
            email: The owner's email address, as given on the command
                line; matched case-insensitively, the way Supabase
                treats addresses.

        Returns:
            The user's id.

        Raises:
            SupabaseAdminError: On any transport failure, non-200
                answer, an address the API refuses, or a body that
                does not carry a usable user id.
        """
        found = self._find_user_by_email(email)
        if found is not None:
            return found
        status, body = self._request("POST", "/auth/v1/admin/users", json={
            "email": email, "email_confirm": True})
        if status == _ALREADY_REGISTERED:
            if body.get("error_code") != _ERROR_USER_EXISTS:
                # a 422 that is not the race: the API refused the
                # address itself. Never the body in the message.
                raise SupabaseAdminError(
                    "the Admin API refused the address (422)")
            # The race between two bootstraps: the loser's create hit
            # an existing user the lookup missed. Re-read and return.
            found = self._find_user_by_email(email)
            if found is not None:
                return found
            raise SupabaseAdminError(
                "the Admin API reports the user exists but lists no"
                " such email")
        user_id = _user_id(body)
        if user_id is not None:
            return user_id
        raise SupabaseAdminError("the create answer carried no user id")

    def get_user_by_id(self, user_id: uuid.UUID) -> dict[str, Any]:
        """Return one user's Admin API object, by id.

        Args:
            user_id: The Supabase user id — the verified token's own
                subject, never a value from a request body.

        Returns:
            The user object the Auth Admin API returns: ``id``,
            ``email``, ``email_confirmed_at`` and the rest. The
            caller judges the fields; this method only fetches.

        Raises:
            SupabaseAdminError: On any transport failure or non-200
                answer — a missing user included, because a subject
                whose user row is gone is the provider's problem to
                report, not this application's to guess at.
        """
        status, body = self._request(
            "GET", f"/auth/v1/admin/users/{user_id}")
        if status != 200:
            raise SupabaseAdminError(
                f"Admin API answered {status}")
        return body

    def _find_user_by_email(self, email: str) -> uuid.UUID | None:
        """Scan the Admin API's user list for one email.

        Args:
            email: The address to find, lowercased for the comparison.

        Returns:
            The user's id, or ``None`` when no page carries the
            address.
        """
        wanted = email.lower()
        page = 1
        while True:
            _, body = self._request(
                "GET", "/auth/v1/admin/users",
                params={"page": page, "per_page": _PER_PAGE})
            users = body.get("users") if isinstance(body, dict) else None
            if not isinstance(users, list):
                raise SupabaseAdminError("the user list is not a list")
            for user in users:
                if (isinstance(user, Mapping)
                        and isinstance(user.get("email"), str)
                        and user["email"].lower() == wanted):
                    user_id = _user_id(user)
                    if user_id is None:
                        raise SupabaseAdminError(
                            "a listed user carries no usable id")
                    return user_id
            next_page = body.get("next_page") if isinstance(body, dict) \
                else None
            if isinstance(next_page, int) and next_page:
                page = next_page
                continue
            if len(users) < _PER_PAGE:
                return None
            page += 1

    def _request(
        self, method: str, path: str, *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Perform the one HTTP exchange everything else goes through.

        Args:
            method: The HTTP method.
            path: The path under the project URL.
            json: The JSON body to send, when there is one.
            params: The query parameters, when there are any.

        Returns:
            The answer's status code and parsed JSON object.

        Raises:
            SupabaseAdminError: For a transport failure, a status
                outside 200 and 422, or a body that is not a JSON
                object. The message names the status or the exception
                type — never the key, never the body.
        """
        try:
            with httpx2.Client(
                    timeout=_TIMEOUT, follow_redirects=False,
                    transport=self._transport) as client:
                response = client.request(
                    method, f"{self._base_url}{path}",
                    headers={
                        "apikey": self._service_key,
                        "Authorization": f"Bearer {self._service_key}",
                    },
                    json=json, params=params)
        except httpx2.HTTPError as error:
            raise SupabaseAdminError(
                f"Admin API transport failed: {type(error).__name__}"
            ) from error
        if response.status_code not in (200, _ALREADY_REGISTERED):
            raise SupabaseAdminError(
                f"Admin API answered {response.status_code}")
        try:
            body = response.json()
        except ValueError as error:
            raise SupabaseAdminError("Admin API body is not JSON") from error
        if not isinstance(body, dict):
            raise SupabaseAdminError("Admin API body is not an object")
        return response.status_code, body


def _user_id(user: Mapping[str, Any]) -> uuid.UUID | None:
    """Extract one user's id, or ``None`` when it is not a uuid."""
    raw = user.get("id")
    if not isinstance(raw, str):
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def get_or_create_user_by_email(
    email: str, settings: Settings | None = None,
) -> uuid.UUID:
    """Return the Supabase user id for *email*, creating one if absent.

    The seam the bootstrap command calls and the tests stub. It builds
    its client from the application settings when none are handed in,
    and fails closed on an unset service key or project URL — never on
    a half-configured call.

    Args:
        email: The owner's email address.
        settings: The settings to read; the process's own when
            ``None``.

    Returns:
        The looked-up or created user's id.

    Raises:
        SupabaseAdminError: When the service key or the project URL is
            unset, or the Admin API cannot be used.
    """
    if settings is None:
        from app.core.config import get_settings

        settings = get_settings()
    if not settings.supabase_service_key or not settings.supabase_url:
        raise SupabaseAdminError(
            "the Admin API is not configured: PORTAL_SUPABASE_SERVICE_KEY"
            " and PORTAL_SUPABASE_URL must both be set")
    client = SupabaseAdminClient(
        settings.supabase_url, settings.supabase_service_key)
    return client.get_or_create_user_by_email(email)


def get_confirmed_email(
    user_id: uuid.UUID, settings: Settings | None = None,
) -> str | None:
    """Return the user's confirmed address, or ``None`` when unconfirmed.

    The second seam function (WO-07): the acceptance route calls it —
    through the cache — to learn whether the verified subject's
    address is confirmed and what it is, because an invitation is
    bound to one mailbox and only a confirmed mailbox may open it.
    ``email_confirmed_at`` is absent when the address is not
    confirmed (supabase.com, Auth Admin API: the user object carries
    ``email``, ``email_confirmed_at``), which is the ``None`` return —
    a quiet refusal the caller answers like every other refusal. Any
    outage is loud: :class:`SupabaseAdminError` propagates and the
    route fails closed at 503, having written nothing.

    Args:
        user_id: The verified subject's Supabase user id.
        settings: The settings to read; the process's own when
            ``None``.

    Returns:
        The confirmed address, or ``None`` when the address is not
        confirmed.

    Raises:
        SupabaseAdminError: When the service key or the project URL is
            unset, the Admin API cannot be used, or a confirmed user
            carries no usable address — a provider inconsistency this
            application refuses to guess around.
    """
    if settings is None:
        from app.core.config import get_settings

        settings = get_settings()
    if not settings.supabase_service_key or not settings.supabase_url:
        raise SupabaseAdminError(
            "the Admin API is not configured: PORTAL_SUPABASE_SERVICE_KEY"
            " and PORTAL_SUPABASE_URL must both be set")
    client = SupabaseAdminClient(
        settings.supabase_url, settings.supabase_service_key)
    user = client.get_user_by_id(user_id)
    if user.get("email_confirmed_at") is None:
        return None
    email = user.get("email")
    if not isinstance(email, str) or not email:
        raise SupabaseAdminError(
            "the Admin API reports a confirmed user with no address")
    return email
