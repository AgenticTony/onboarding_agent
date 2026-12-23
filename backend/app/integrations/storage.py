"""The Supabase Storage seam (WO-16 AC-6).

One client class is the only place the application reaches Supabase
Storage's object API. Every exchange goes through :meth:`_request`,
which refuses anything but an HTTPS project URL, sends the service
key in both headers the API reads (``apikey`` and ``Authorization:
Bearer``, the pair the official SDKs send), follows no redirects —
anywhere, the signed fetch included, so the key can never be
forwarded to a host this client did not choose — and carries a
bounded per-phase timeout on every exchange. Tests substitute
the transport; no test ever opens a socket.

The service key is the server-side secret that bypasses Storage's
own row-level security. It is passed in explicitly, never logged,
never echoed, never placed in an error message: every failure this
module reports names a status code or an exception type and nothing
else — the same rule the Auth Admin client holds.

Endpoints used (supabase.com, Storage API reference):
``POST /storage/v1/object/{bucket}/{key}`` to upload with an explicit
``Content-Length`` and content type, ``POST /storage/v1/object/move``
with ``{bucketId, sourceKey, destinationKey}`` to move an object,
``DELETE /storage/v1/object/{bucket}/{key}`` to remove one,
``POST /storage/v1/object/sign/{bucket}/{key}`` with ``expiresIn``
to create a short-lived signed URL, and ``GET`` on that signed URL to
fetch the bytes. The signed URL's own response cannot be made to
carry ``X-Content-Type-Options`` (Storage adds defensive headers only
for active-content types, per its SECURITY.md), which is why the
download route signs and fetches server-side and answers the client
itself with both headers.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from urllib.parse import urlsplit

import httpx2
from httpx2 import BaseTransport

from app.core.config import Settings

logger = logging.getLogger(__name__)

#: The timeout budget for one Storage call, in seconds, applied by
#: the client library to each network phase — connect, read, write
#: and pool — so one exchange is bounded by 10 s per phase, not one
#: wall-clock span. Bounded hard: no setting exists to raise it,
#: because a storage call sits inside either a client's upload
#: request (whose patience is one request long) or a job's attempt
#: (whose lease is 300 s).
_TIMEOUT = 10.0

#: How long a download's signed URL lives, in seconds (AC-5: five
#: minutes, short-lived by design).
SIGN_EXPIRES_SECONDS = 300

#: What must never appear in a log record this module produces or
#: provokes: a signed URL's token and the service key are bearer
#: credentials (invariant 8). The client library logs every request
#: at INFO under its own logger, which production leaves
#: unsilenced — so a filter on that logger redacts the credentials
#: from its records here, at the one place that can create them.
_SECRET_PATTERN = re.compile(r"(token=)[^&\s]+")
_KEY_PATTERN = re.compile(r"(Bearer |apikey[=:] )[A-Za-z0-9._~+/=-]+")


def _redact_secrets(record: logging.LogRecord) -> bool:
    """Redact signed-URL tokens and keys from one client log record.

    Args:
        record: The record the client library is about to emit.

    Returns:
        True always — the filter edits in place, it drops nothing.
    """
    message = record.getMessage()
    redacted = _SECRET_PATTERN.sub(r"\1<redacted>", message)
    redacted = _KEY_PATTERN.sub(r"\1<redacted>", redacted)
    if redacted != message:
        record.msg = redacted
        record.args = None
    return True


def _install_log_redaction() -> None:
    """Attach the redaction filter to the client library's logger.

    Idempotent: a second call adds nothing. The filter lives on the
    ``httpx2`` logger itself, so every handler above it — capture,
    stdout, a shipper — sees the redacted text.
    """
    client_logger = logging.getLogger("httpx2")
    for installed in client_logger.filters:
        if getattr(installed, "_portal_redaction", False):
            return
    marker = _redact_secrets
    marker._portal_redaction = True  # type: ignore[attr-defined]
    client_logger.addFilter(marker)


_install_log_redaction()


class StorageError(RuntimeError):
    """Storage could not be reached, or answered unusably."""


class SupabaseStorageClient:
    """A minimal Supabase Storage client for the document flows.

    It holds the project URL, the service key and the bucket name,
    refuses anything but an HTTPS URL, and puts every HTTP exchange
    through the one :meth:`_request` method. An HTTP transport may
    be injected for tests, which is how every call is exercised
    without a socket.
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
                ``None``. Tests inject a stub.

        Raises:
            StorageError: When the URL is not HTTPS with a host, or
                the key is empty — fail closed before anything is
                called.
        """
        split = urlsplit(supabase_url)
        if split.scheme != "https" or not split.netloc:
            raise StorageError(
                "refusing to call Storage over anything but an HTTPS"
                " project URL")
        if not service_key:
            raise StorageError("the service key is empty")
        self._base_url = supabase_url.rstrip("/")
        self._service_key = service_key
        self._transport = transport

    # -- the one HTTP exchange -------------------------------------------
    def _request(
        self, method: str, path: str, *,
        content_type: str | None = None,
        content_length: int | None = None,
        body: bytes | Iterator[bytes] | None = None,
        json_body: dict[str, object] | None = None,
    ) -> httpx2.Response:
        """Perform the one HTTP exchange everything else goes through.

        Args:
            method: The HTTP method.
            path: The path under the project URL.
            content_type: The ``Content-Type`` header for a body
                upload; also Storage's stored object content type.
            content_length: An explicit ``Content-Length`` for a
                streamed body — the one way to promise a length
                while still handing Storage an iterable, because the
                client library skips its own chunked encoding when
                the header is set explicitly.
            body: The body: bytes, or an iterator of byte chunks
                relayed while the request streams.
            json_body: A JSON body, for the move and sign calls.

        Returns:
            The response, unchecked — each caller judges its status.

        Raises:
            StorageError: For any transport failure, naming the
                exception's class and nothing else.
        """
        headers = {
            "apikey": self._service_key,
            "Authorization": f"Bearer {self._service_key}",
        }
        if content_type is not None:
            headers["Content-Type"] = content_type
        if content_length is not None:
            headers["Content-Length"] = str(content_length)
        try:
            with httpx2.Client(
                    timeout=_TIMEOUT, follow_redirects=False,
                    transport=self._transport) as client:
                return client.request(
                    method, f"{self._base_url}{path}",
                    headers=headers, content=body, json=json_body)
        except httpx2.HTTPError as error:
            raise StorageError(
                f"Storage transport failed: {type(error).__name__}"
            ) from error

    @staticmethod
    def _checked(response: httpx2.Response) -> httpx2.Response:
        """Return *response* when Storage accepted the call.

        Args:
            response: The response to judge.

        Returns:
            The same response, for callers that read a body.

        Raises:
            StorageError: For any status outside the 200s — naming
                the status and nothing else.
        """
        if not 200 <= response.status_code < 300:
            raise StorageError(f"Storage answered {response.status_code}")
        return response

    # -- the document flows ------------------------------------------------
    def upload(
        self, bucket: str, key: str, chunks: Iterator[bytes], *,
        length: int, content_type: str,
    ) -> None:
        """Upload one object from streamed chunks, by declared length.

        Args:
            bucket: The private bucket.
            key: The generated object key.
            chunks: The byte chunks, relayed as they arrive.
            length: The exact byte count the chunks must add up to;
                sent as the explicit ``Content-Length`` so the body
                stays an iterable (no buffering) while Storage still
                knows the object's size.
            content_type: The sniffed content type; this is what
                Storage stores and what a read answers.

        Raises:
            StorageError: On any transport failure or non-200 answer.
        """
        response = self._request(
            "POST", f"/storage/v1/object/{bucket}/{key}",
            content_type=content_type, content_length=length,
            body=chunks)
        self._checked(response)

    def move(self, bucket: str, source_key: str, destination_key: str) -> None:
        """Move one object (promotion: quarantine to clean).

        Args:
            bucket: The private bucket.
            source_key: The object's current key.
            destination_key: The key the object moves to.

        Raises:
            StorageError: On any transport failure or non-200 answer.
        """
        response = self._request(
            "POST", "/storage/v1/object/move",
            json_body={
                "bucketId": bucket,
                "sourceKey": source_key,
                "destinationKey": destination_key,
            })
        self._checked(response)

    def delete(self, bucket: str, key: str) -> None:
        """Remove one object (a refused or interrupted upload's part).

        Args:
            bucket: The private bucket.
            key: The object key to remove.

        Raises:
            StorageError: On any transport failure or non-200 answer.
        """
        response = self._request(
            "DELETE", f"/storage/v1/object/{bucket}/{key}")
        self._checked(response)

    def sign(self, bucket: str, key: str, *, expires_in: int) -> str:
        """Create one short-lived signed URL for an object.

        Args:
            bucket: The private bucket.
            key: The object key.
            expires_in: The URL's lifetime in seconds; the download
                route passes the five-minute constant.

        Returns:
            The signed URL path with its token, as Storage returns
            it: ``/object/sign/...``, relative to the storage base
            (``/storage/v1``), which :meth:`fetch_signed` adds.

        Raises:
            StorageError: On any transport failure, a non-200 answer,
                or an answer that carries no URL.
        """
        response = self._request(
            "POST", f"/storage/v1/object/sign/{bucket}/{key}",
            json_body={"expiresIn": expires_in})
        self._checked(response)
        try:
            body = response.json()
        except ValueError as error:
            raise StorageError("Storage sign body is not JSON") from error
        signed = body.get("signedURL") if isinstance(body, dict) else None
        if not isinstance(signed, str) or not signed:
            raise StorageError("Storage sign answer carried no URL")
        return signed

    def fetch_signed(self, signed_url: str) -> httpx2.Response:
        """Fetch one signed URL's bytes — the server-side download.

        Redirects are refused here too, exactly like every other
        exchange: a redirect target is a destination this client did
        not choose, and the follow-up request would carry the
        service key — in the ``apikey`` header, which the library
        does not strip on cross-origin follows — to whatever host
        the redirect names. A 3xx is therefore a typed failure, and
        the key never leaves the configured storage host.

        Args:
            signed_url: The signed URL path :meth:`sign` returned.

        Returns:
            The response carrying the object's bytes — unchecked,
            for the download flow to judge.

        Raises:
            StorageError: For any transport failure, or any redirect
                answer: a destination other than the configured
                storage host must not be followed with the key.
        """
        try:
            with httpx2.Client(
                    timeout=_TIMEOUT, follow_redirects=False,
                    transport=self._transport) as client:
                response = client.request(
                    "GET", f"{self._base_url}/storage/v1{signed_url}",
                    headers={
                        "apikey": self._service_key,
                        "Authorization":
                            f"Bearer {self._service_key}",
                    })
        except httpx2.HTTPError as error:
            raise StorageError(
                f"Storage transport failed: {type(error).__name__}"
            ) from error
        if 300 <= response.status_code < 400:
            raise StorageError(
                f"Storage answered a redirect"
                f" ({response.status_code})")
        return response

    def read(self, bucket: str, key: str) -> bytes:
        """Read one object's bytes on the service path.

        The scanner and the extraction pipeline (WO-17, WO-18) read
        quarantined and clean bytes through this method; it is never
        exposed to a client.

        Args:
            bucket: The private bucket.
            key: The object key.

        Returns:
            The object's bytes.

        Raises:
            StorageError: On any transport failure or non-200 answer.
        """
        response = self._request(
            "GET", f"/storage/v1/object/{bucket}/{key}")
        self._checked(response)
        return response.content


def get_storage(settings: Settings | None = None) -> SupabaseStorageClient:
    """Return the process's storage client, or fail closed.

    The seam the upload, download and scan flows call and the tests
    stub. It builds its client from the application settings when
    none are handed in, and refuses — before anything is written —
    when the service key or the project URL is unset, which is every
    test and CI boot: the routes answer 503 and nothing reaches
    Storage.

    Args:
        settings: The settings to read; the process's own when
            ``None``.

    Returns:
        The one storage client.

    Raises:
        StorageError: When the service key or the project URL is
            unset, or the URL is unusable.
    """
    if settings is None:
        from app.core.config import get_settings

        settings = get_settings()
    if not settings.supabase_service_key or not settings.supabase_url:
        raise StorageError(
            "Storage is not configured: PORTAL_SUPABASE_SERVICE_KEY and"
            " PORTAL_SUPABASE_URL must both be set")
    return SupabaseStorageClient(
        settings.supabase_url, settings.supabase_service_key)
