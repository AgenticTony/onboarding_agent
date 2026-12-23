"""The download flow (WO-16 AC-5).

A clean document's bytes reach the client through this one
function: the five-minute signed URL is created on the server,
fetched on the server, and answered to the client as an attachment
with ``nosniff`` and the sniffed content type. The signed URL never
leaves the server — the provider's signed-URL response cannot be
made to carry ``X-Content-Type-Options`` (its SECURITY.md adds
defensive headers only for active-content types), so the API serves
the bytes itself with both headers rather than hand out a URL that
outlives the caller's intent.

The disposition carries both spellings (MDN, Content-Disposition):
an ASCII-safe ``filename`` every client understands, and the RFC
5987 ``filename*`` carrying the real name percent-encoded, which
browsers prefer when both are present. The stored name is already
validated — no control characters, no quotes, no separators — so it
cannot break out of the header.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi.responses import Response

from app.core.config import Settings
from app.documents.validation import MIME_BY_TYPE
from app.integrations import storage as storage_seam
from app.integrations.storage import SIGN_EXPIRES_SECONDS, StorageError
from app.models import Document


def fetch_clean_document(row: Document, *, settings: Settings) -> Response:
    """Serve one clean document's bytes, as an attachment.

    Args:
        row: The document row; the caller has already proved it is
            clean and visible to this caller.
        settings: The application settings: the bucket name.

    Returns:
        The bytes, as ``attachment`` with the content type this API's
        own sniffing proved for the document (never whatever Storage
        answers), ``X-Content-Type-Options: nosniff`` and
        ``Cache-Control: no-store`` — no browser or proxy keeps a
        client's document after the request.

    Raises:
        StorageError: When the row's key does not match the clean
            layout exactly — a corrupted or forged key is served
            never — or when Storage cannot sign or fetch; the route
            answers 503, having served nothing.
    """
    import re

    layout = re.compile(
        r"^clean/" + re.escape(str(row.organisation_id)) + "/"
        + re.escape(str(row.project_id)) + r"/[0-9a-f]{32}$")
    if layout.match(row.storage_key) is None:
        # a clean row must point at exactly the clean layout's one
        # generated shape for its own organisation and project —
        # not merely start with "clean/", which a dotted path
        # segment could game — and this flow signs nothing else
        raise StorageError(
            "refusing to serve a key outside the clean layout")
    client = storage_seam.get_storage(settings)
    signed = client.sign(
        settings.storage_bucket, row.storage_key,
        expires_in=SIGN_EXPIRES_SECONDS)
    fetched = client.fetch_signed(signed)
    if fetched.status_code != 200:
        raise StorageError(f"Storage answered {fetched.status_code}")
    content_type = MIME_BY_TYPE.get(
        row.sniffed_type, "application/octet-stream")
    return Response(
        content=fetched.content,
        media_type=content_type,
        headers={
            "Content-Disposition": _disposition(row.original_name),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        })


def _disposition(original_name: str) -> str:
    """Return the attachment disposition for one stored name.

    Args:
        original_name: The validated stored name.

    Returns:
        The header value, with both filename spellings.
    """
    fallback = "".join(
        character if (
            character.isascii()
            and (character.isalnum() or character in "._- "))
        else "_"
        for character in original_name).strip() or "document"
    return (
        "attachment;"
        f' filename="{fallback}";'
        f" filename*=UTF-8''{quote(original_name, safe='')}"
    )
