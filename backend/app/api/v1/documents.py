"""The document routes: upload, status, download (WO-16 S1).

Three routes. The upload is the client's: a project member streams
one file into quarantine storage (:mod:`app.documents.upload` holds
the machinery; this module holds the HTTP shape). The status route
is what a member reads a document's lifecycle through — the reject
reason included, for the screen Slice S2 builds. The download serves
a clean document's bytes as an attachment (:mod:`app.documents.
download` signs, fetches and wraps them server-side, because the
provider's signed-URL response cannot be made to carry
``X-Content-Type-Options``, so the API answers the client itself
with both headers rather than hand the URL out — a client must
never hold a URL that outlives their session's intent).

A foreign or missing document id is one indistinguishable 404, the
project-route rule: the row is read through the request session, so
row-level security has already decided the caller sees nothing, and
the route does not distinguish why. A document that is not clean
answers 409 — quarantined, rejected and failed are equally
undownloadable (invariant 6).

Identity enters only through the principal dependencies (WO-05's
rule, held by its structural test): the one ``request`` object the
upload route touches is handed whole to the streaming flow, and no
route here reads a header, a cookie or a query parameter.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app.auth.dependencies import (
    CurrentPrincipal,
    RequestDB,
    require_project_member,
)
from app.auth.principals import OrgPrincipal, Principal
from app.core.config import get_settings
from app.documents import download as download_flow
from app.documents import upload as upload_flow
from app.documents.upload import UploadRejected
from app.integrations.storage import StorageError
from app.models import Document

router = APIRouter(prefix="/api/v1")


def _not_found() -> HTTPException:
    """Return the one indistinguishable document 404."""
    return HTTPException(
        status_code=404,
        detail={"code": "not_found", "message": "No such document."})


@router.post(
    "/projects/{project_id}/documents", response_model=None)
async def upload_document(
    project_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_project_member)],
    session: RequestDB, request: Request,
) -> object:
    """Stream one upload into quarantine, for a member of the project.

    Args:
        project_id: The project the document is uploaded to; the
            dependency has already turned every foreign or missing
            id into one 404.
        principal: The verified principal; the uploader of record.
        session: The request session bound to that principal — the
            row is inserted under row-level security.
        request: The request carrying the multipart body.

    Returns:
        201 with the new document, or 200 with the existing row when
        the project already holds the same content.

    Raises:
        HTTPException: 413 over the size limit or against the
            declared size; 415 for a type this portal does not accept
            or a content that contradicts its name, and for text
            that is not UTF-8; 400 for a file name this portal
            refuses or a malformed body; 422 for a
            body without the declared-size field ahead of the file;
            429 with ``Retry-After`` when the in-flight bound or
            the account's share of it is full; 403 for an
            organisation viewer, before any work begins; 503 when
            Storage is unreachable or unconfigured, or the row could
            not be recorded. No row exists on any of those paths but
            one: a commit whose outcome the database could not
            confirm keeps its file, and a repeat upload settles it.
    """
    if (isinstance(principal, OrgPrincipal)
            and principal.role == "viewer"):
        # the matrix gives a viewer read only; refusing here, at
        # the dependency's edge, means no in-flight slot is taken,
        # no byte is read, nothing reaches Storage or the queue
        raise HTTPException(
            status_code=403,
            detail={
                "code": "forbidden",
                "message": "This account may read documents but not"
                           " upload them.",
            })
    try:
        status_code, body = await upload_flow.receive_upload(
            request=request, session=session, principal=principal,
            project_id=project_id, settings=get_settings())
    except UploadRejected as error:
        raise HTTPException(
            status_code=error.status_code,
            detail={"code": error.code, "message": error.message},
            headers=error.response_headers,
        ) from error
    except StorageError as error:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "service_unavailable",
                "message": "Document storage is temporarily"
                           " unavailable.",
            }) from error
    return JSONResponse(status_code=status_code, content=body)


@router.get("/documents/{document_id}")
def document_status(
    document_id: uuid.UUID,
    principal: CurrentPrincipal, session: RequestDB,
) -> object:
    """Answer one document's lifecycle state.

    Args:
        document_id: The document; a foreign or missing id is one
            indistinguishable 404.
        principal: The verified principal.
        session: The request session — row-level security decides
            which row exists for this caller.

    Returns:
        The document's id, name, type, status, size and scan verdict,
        with the matched rule when a scan rejected it.

    Raises:
        HTTPException: 404 for a document the caller may not see.
    """
    del principal  # the session already carries the principal's subject
    row = session.get(Document, document_id)
    if row is None:
        raise _not_found()
    body: dict[str, object] = {
        "id": str(row.id),
        "original_name": row.original_name,
        "sniffed_type": row.sniffed_type,
        "status": row.status,
        "size_bytes": row.size_bytes,
        "created_at": row.created_at.isoformat(),
        "scan": None,
    }
    if row.scan_verdict is not None:
        body["scan"] = {
            "verdict": row.scan_verdict,
            "matched_rule": row.scan_matched_rule,
        }
    return body


@router.get("/documents/{document_id}/download")
def download_document(
    document_id: uuid.UUID,
    principal: CurrentPrincipal, session: RequestDB,
) -> Response:
    """Serve one clean document's bytes, as an attachment.

    The signed URL is created and fetched on the server; the client
    receives bytes, headers and nothing that outlives the request.

    Args:
        document_id: The document; a foreign or missing id is one
            indistinguishable 404.
        principal: The verified principal.
        session: The request session — row-level security decides
            which row exists for this caller.

    Returns:
        The bytes, as ``attachment`` with the sniffed content type,
        ``X-Content-Type-Options: nosniff`` and ``Cache-Control:
        no-store``.

    Raises:
        HTTPException: 404 for a document the caller may not see;
            409 for a document that is not clean; 503 when Storage
            cannot sign or fetch.
    """
    del principal  # the session already carries the principal's subject
    row = session.get(Document, document_id)
    if row is None:
        raise _not_found()
    if row.status != "clean":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "not_clean",
                "message": "Only a document whose scan finished clean"
                           " can be downloaded.",
            })
    try:
        return download_flow.fetch_clean_document(
            row, settings=get_settings())
    except StorageError as error:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "service_unavailable",
                "message": "Document storage is temporarily"
                           " unavailable.",
            }) from error
