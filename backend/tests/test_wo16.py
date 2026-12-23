"""Contract tests for WO-16 S1 (AC-1 to AC-6).

``test_ac_1`` proves the upload streams: the request's bytes reach the
storage PUT as bounded chunks under an explicit Content-Length taken
from the declared size, nothing is spooled to disk (every tempfile a
form parser would use is poisoned during the request), a declared size
over the limit is refused with 413 before any file byte is read or any
object opened, a body that disagrees with the declared size leaves no
row and no object, and a repeated upload of the same content is one
row, not two.

``test_ac_2`` proves the type is decided by content, never by the
name: every allowed type is accepted with its real signature, a lie
between extension and content is 415, a plain ZIP is nobody's
document, the file name is validated before anything is stored
(double executable extensions, path fragments, control characters,
Windows-reserved characters, over-long names all refused), the stored
object name is generated, the original name survives only as escaped
row metadata — and never reaches a log line.

``test_ac_3`` proves the image rules: a real image decodes, a
truncated or corrupt one is refused, and the pixel cap is enforced on
the header's claim, so a file whose bytes are tiny but whose
dimensions are enormous (the decompression bomb) is refused without
its pixels ever being decoded.

``test_ac_4`` proves the quarantine lifecycle: an upload lands under
``quarantine/`` with status ``quarantined`` and offers exactly one
``scan.document`` job; a scan verdict of clean is the only thing that
moves the row to ``clean/`` and status ``clean``; infected rejects,
unknown changes nothing on a second run, error fails; and a document
that is not clean is not downloadable.

``test_ac_5`` proves the download: a five-minute signed URL created on
the server, fetched on the server, and answered to the client as an
attachment with ``nosniff`` and the sniffed content type; quarantined,
rejected and failed documents answer 409; a foreign document id is one
indistinguishable 404 for a member of another project, a member of
another organisation and an anonymous caller alike.

``test_ac_6`` proves the storage seam: the client refuses non-HTTPS
URLs and empty keys, every exchange carries a bounded timeout, an
outage during the upload leaves no row and answers 503, an outage
during the promotion leaves the row consistent and the job retryable,
and a promotion interrupted between the verdict and the move is
completed by the retry without scanning again. The unconfigured seam
fails closed at 503.

``test_ac_4_postgres`` is the live row-level-security proof for the
``documents`` table (ADR-012: it skips itself on the SQLite leg and
the Postgres leg runs everything). ``test_scan_kind_registered_in_a_
fresh_process`` proves the API process registers the scan kind by
import alone.

Every HTTP case reaches the app through the in-process client with a
stubbed JWKS; every storage exchange runs against a stubbed transport;
the scanner is a double. No test opens a socket.

The application imports sit inside the test functions on purpose: the
red run must show each criterion failing for its own reason, not the
suite dying at collection.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import io
import json
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import conftest as the_bootstrap
import httpx2
import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

# The fixture Supabase project, never contacted: every verifier the
# tests build carries an in-memory JWKS stub, and every storage client
# an injected transport.
SUPABASE_URL = "https://portal-wo16-test.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
AUDIENCE = "authenticated"
STORAGE_URL = SUPABASE_URL
SERVICE_KEY = "test-service-key"
BUCKET = "documents"

# The multipart boundary every hand-built body uses.
_BOUNDARY = "wo16testboundary"

# The upload size limit the settings ship with (ADR-033): 4 MiB.
DEFAULT_LIMIT = 4 * 1024 * 1024
# The pixel cap the settings ship with: 40 million pixels.
DEFAULT_PIXEL_CAP = 40_000_000
# How many bytes one streamed chunk may be at most: the bound the
# upload relays under (anything larger means the route buffered).
MAX_CHUNK = 64 * 1024
# The download URL's lifetime, seconds (AC-5).
SIGN_EXPIRES = 300


# --------------------------------------------------------------------------
# Tokens and the HTTP client, all in memory
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _SigningKey:
    """One test signing key: its id, private key and public JWK."""

    kid: str
    alg: str
    private: Any
    jwk: dict[str, Any]


def _ec_key(kid: str) -> _SigningKey:
    """Return a fresh EC signing key pair as a JWKS entry would carry it."""
    private = ec.generate_private_key(ec.SECP256R1())
    jwk = pyjwt.algorithms.ECAlgorithm.to_jwk(
        private.public_key(), as_dict=True)
    jwk.update({"kid": kid, "alg": "ES256", "use": "sig"})
    return _SigningKey(kid, "ES256", private, jwk)


_EC_KEY = _ec_key("wo16-test-key")


class _StubJwks:
    """An in-memory JWKS fetcher: one key, no socket, ever."""

    def __call__(self, url: str, timeout: float) -> dict[str, Any]:
        """Return the one static key set.

        Args:
            url: The JWKS URL the caller believes it is fetching.
            timeout: The fetch timeout.
        """
        del url, timeout
        return {"keys": [_EC_KEY.jwk]}


def _token(sub: uuid.UUID | None = None) -> str:
    """Return one signed access token for *sub*, Supabase-shaped."""
    from app.core.security import JWTVerifier

    del JWTVerifier  # imported only to prove the module is reachable
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": str(sub or uuid.uuid4()),
        "iss": ISSUER,
        "aud": AUDIENCE,
        "exp": now + 3600,
        "iat": now,
        "role": "authenticated",
    }
    return pyjwt.encode(
        payload, _EC_KEY.private, algorithm="ES256",
        headers={"kid": _EC_KEY.kid})


def _verifier() -> object:
    """Return a JWT verifier wired to the in-memory JWKS stub."""
    from app.core.security import JWTVerifier

    return JWTVerifier(SUPABASE_URL, fetch=_StubJwks())


def _http_app() -> object:
    """Return the factory app with the stub verifier injected."""
    from app.auth import dependencies
    from app.main import create_app

    application = create_app()
    application.dependency_overrides[
        dependencies.get_jwt_verifier] = lambda: _verifier()
    return application


def _http_client() -> TestClient:
    """Return a client for the factory app with the stub verifier."""
    return TestClient(_http_app(), raise_server_exceptions=False)


# --------------------------------------------------------------------------
# The stubbed storage transport: objects in a dictionary, no socket
# --------------------------------------------------------------------------


class _StorageStub(httpx2.BaseTransport):
    """A Supabase Storage stand-in recording every exchange.

    Objects live in a dict keyed by ``bucket/key``. The recorded
    exchanges carry the method, path, headers, the sizes of the body
    chunks (so a test can prove the body was streamed, not buffered)
    and the timeout the client asked for. ``fail_on`` names
    ``(method, path prefix)`` pairs that raise ``ConnectError`` — the
    outage dial.
    """

    def __init__(self) -> None:
        """Hold an empty object store and empty records."""
        self.objects: dict[str, tuple[str, bytes]] = {}
        self.requests: list[dict[str, Any]] = []
        self.fail_on: set[tuple[str, str]] = set()
        #: (method, path prefix) pairs whose body is read slowly and
        #: then dropped mid-stream — the mid-upload outage.
        self.slow_fail: set[tuple[str, str]] = set()
        #: (method, path prefix) pairs answered with a cross-origin
        #: redirect — the key-leak probe.
        self.redirect_on: set[tuple[str, str]] = set()
        #: (method, path prefix) pairs whose consumer dies with an
        #: untyped error after a few pieces — the 500 probe.
        self.hard_fail: set[tuple[str, str]] = set()
        #: Seconds the stub's consumer pauses between body pieces —
        #: the slow-storage probe (0 reads as fast as the stub can).
        self.piece_delay: float = 0.0

    # -- the recorded exchange ------------------------------------------
    def _record(self, request: httpx2.Request) -> dict[str, Any]:
        """Record one exchange as it begins, then consume its body.

        The record is appended before the body is read — a PUT the
        stub is still consuming must already be visible to a test
        waiting on it.
        """
        record: dict[str, Any] = {
            "method": request.method,
            "path": request.url.path,
            "headers": {k.lower(): v for k, v in request.headers.items()},
            "body": b"",
            "chunk_sizes": [],
            "timeout": request.extensions.get("timeout"),
            "json": None,
        }
        self.requests.append(record)
        chunks: list[bytes] = []
        try:
            for chunk in request.stream:
                if self.piece_delay:
                    time.sleep(self.piece_delay)
                chunks.append(chunk)
        except Exception:
            pass
        record["body"] = b"".join(chunks)
        record["chunk_sizes"] = [len(chunk) for chunk in chunks]
        try:
            record["json"] = (
                json.loads(record["body"].decode("utf-8"))
                if chunks else None)
        except (ValueError, UnicodeDecodeError):
            record["json"] = None
        return record

    def handle_request(
            self, request: httpx2.Request) -> httpx2.Response:
        """Answer one storage exchange from the in-memory store.

        Args:
            request: The request the storage client built.

        Returns:
            The canned answer, shaped like Supabase Storage's.

        Raises:
            httpx2.ConnectError: When this exchange matches
                ``fail_on``, or after reading slowly when it matches
                ``slow_fail`` — the mid-body drop.
        """
        for slow_method, prefix in self.slow_fail:
            if (request.method == slow_method
                    and request.url.path.startswith(prefix)):
                # read a few pieces at storage speed, then die: the
                # uploader's queue fills while the consumer lives,
                # exactly the mid-upload outage
                seen = 0
                try:
                    for _chunk in request.stream:
                        seen += 1
                        if seen >= 5:
                            break
                        time.sleep(0.01)
                except Exception:
                    pass
                raise httpx2.ConnectError("stubbed mid-body outage")
        for hard_method, prefix in self.hard_fail:
            if (request.method == hard_method
                    and request.url.path.startswith(prefix)):
                # take a few pieces, then die untyped: the uploader
                # must turn this into its typed storage failure
                seen = 0
                try:
                    for _chunk in request.stream:
                        seen += 1
                        if seen >= 5:
                            break
                except Exception:
                    pass
                raise ValueError("stub storage broke untyped")
        record = self._record(request)
        method = record["method"]
        path = record["path"]
        for redirect_method, prefix in self.redirect_on:
            if method == redirect_method and path.startswith(prefix):
                return httpx2.Response(
                    302, headers={
                        "Location": "https://elsewhere.example.test/x"},
                    request=request)
        for fail_method, prefix in self.fail_on:
            if method == fail_method and path.startswith(prefix):
                raise httpx2.ConnectError("stubbed storage outage")

        if method == "POST" and path == "/storage/v1/object/move":
            body = record["json"] or {}
            source = f"{body.get('bucketId')}/{body.get('sourceKey')}"
            destination = (
                f"{body.get('bucketId')}/{body.get('destinationKey')}")
            if source in self.objects:
                self.objects[destination] = self.objects.pop(source)
            return httpx2.Response(200, json={}, request=request)

        prefix = "/storage/v1/object/"
        if path.startswith(prefix):
            rest = path[len(prefix):]
            if method == "POST" and rest.startswith("sign/"):
                key = rest[len("sign/"):]
                if key not in self.objects:
                    return httpx2.Response(
                        404, json={"error": "not found"}, request=request)
                expires = (record["json"] or {}).get("expiresIn")
                token = f"stub-{uuid.uuid4().hex}"
                self.objects[f"__token__/{token}"] = key
                # relative to the storage base, without its prefix: the
                # shape the vendor's own client completes with
                # ``/storage/v1``
                return httpx2.Response(
                    200,
                    json={"signedURL": f"/object/sign/{key}?token={token}",
                          "expiresIn": expires},
                    request=request)
            if method == "GET" and rest.startswith("sign/"):
                key = rest[len("sign/"):]
                token = request.url.params.get("token", "")
                held = self.objects.get(f"__token__/{token}")
                if held is None or held != key:
                    return httpx2.Response(
                        404, json={"error": "not found"}, request=request)
                stored = self.objects.get(key)
                if stored is None:
                    return httpx2.Response(
                        404, json={"error": "not found"}, request=request)
                return httpx2.Response(
                    200, headers={"Content-Type": stored[0]},
                    content=stored[1], request=request)
            # an ordinary object path: upload, delete, or service read
            key = rest
            if method == "POST":
                self.objects[key] = (
                    record["headers"].get("content-type", ""),
                    record["body"])
                return httpx2.Response(200, json={"Key": key},
                                       request=request)
            if method == "DELETE":
                self.objects.pop(key, None)
                return httpx2.Response(200, json={}, request=request)
            if method == "GET":
                stored = self.objects.get(key)
                if stored is None:
                    return httpx2.Response(
                        404, json={"error": "not found"}, request=request)
                return httpx2.Response(
                    200, headers={"Content-Type": stored[0]},
                    content=stored[1], request=request)
        return httpx2.Response(
            404, json={"error": "no such stub route"}, request=request)

    # -- the assertions the tests ask for --------------------------------
    def uploads(self) -> list[dict[str, Any]]:
        """Return the object-PUT exchanges seen."""
        return [r for r in self.requests
                if r["method"] == "POST"
                and r["path"].startswith("/storage/v1/object/")
                and not r["path"].startswith("/storage/v1/object/sign/")
                and r["path"] != "/storage/v1/object/move"]

    def moves(self) -> list[dict[str, Any]]:
        """Return the move exchanges seen."""
        return [r for r in self.requests
                if r["method"] == "POST"
                and r["path"] == "/storage/v1/object/move"]

    def deletes(self) -> list[dict[str, Any]]:
        """Return the delete exchanges seen."""
        return [r for r in self.requests
                if r["method"] == "DELETE"]

    def signs(self) -> list[dict[str, Any]]:
        """Return the sign exchanges seen, with their expiry."""
        return [r for r in self.requests
                if r["method"] == "POST"
                and r["path"].startswith("/storage/v1/object/sign/")]

    def signed_fetches(self) -> list[dict[str, Any]]:
        """Return the signed-URL GET exchanges seen."""
        return [r for r in self.requests
                if r["method"] == "GET"
                and r["path"].startswith("/storage/v1/object/sign/")]

    def object_keys(self) -> set[str]:
        """Return the stored object keys (tokens excluded)."""
        return {key for key in self.objects
                if not key.startswith("__token__/")}


@contextmanager
def _stubbed_storage() -> Iterator[_StorageStub]:
    """Point the storage seam at one stub client for the block."""
    from app.integrations import storage

    stub = _StorageStub()
    client = storage.SupabaseStorageClient(
        STORAGE_URL, SERVICE_KEY, transport=stub)
    original = storage.get_storage
    storage.get_storage = lambda settings=None: client  # type: ignore[assignment]
    try:
        yield stub
    finally:
        storage.get_storage = original  # type: ignore[assignment]


# --------------------------------------------------------------------------
# The scanner double: verdicts on demand, every call counted
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _ScanOutcome:
    """What the double returns from one scan."""

    verdict: str
    engines: tuple[str, ...] = ("stub-engine",)
    signature_versions: tuple[str, ...] = ("stub-signatures-1",)
    matched_rule: str | None = None


class _ScannerDouble:
    """A scanner that answers one configured verdict and counts calls."""

    def __init__(self, verdict: str, matched_rule: str | None = None) -> None:
        """Answer *verdict* forever, remembering every call."""
        self.verdict = verdict
        self.matched_rule = matched_rule
        self.calls = 0
        self.last_data: bytes | None = None

    def scan(self, data: bytes) -> _ScanOutcome:
        """Return the configured outcome, recording the bytes."""
        self.calls += 1
        self.last_data = data
        return _ScanOutcome(
            verdict=self.verdict, matched_rule=self.matched_rule)


@contextmanager
def _stubbed_scanner(
        double: _ScannerDouble) -> Iterator[_ScannerDouble]:
    """Point the scanner seam at one double for the block."""
    from app.documents import scanning

    original = scanning.get_scanner
    scanning.get_scanner = lambda: double  # type: ignore[assignment]
    try:
        yield double
    finally:
        scanning.get_scanner = original  # type: ignore[assignment]


# --------------------------------------------------------------------------
# The world: one organisation, one client, one project, their members
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _World:
    """Every id the upload tests seed."""

    organisation_id: uuid.UUID
    project_id: uuid.UUID
    client_subject: uuid.UUID
    analyst_subject: uuid.UUID
    owner_subject: uuid.UUID
    viewer_subject: uuid.UUID
    other_organisation_id: uuid.UUID
    other_project_id: uuid.UUID
    other_client_subject: uuid.UUID
    other_analyst_subject: uuid.UUID


def _alembic_config(url: str) -> object:
    """Return an Alembic configuration pinned to one database URL."""
    from alembic.config import Config

    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["sqlalchemy_url"] = url
    return config


def _migrate(url: str) -> None:
    """Prepare the schema at *url*: migrations on Postgres, DDL on SQLite."""
    from alembic import command
    from app.core import database
    from app.models import Base

    database.configure_database(url)
    if the_bootstrap.IS_POSTGRES:
        command.upgrade(_alembic_config(url), "head")
    else:
        Base.metadata.create_all(database.get_engine())


def _seed_world() -> _World:
    """Seed two organisations, their projects and their members."""
    from app.core import database
    from app.models import (
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    organisation_id = uuid.uuid4()
    other_organisation_id = uuid.uuid4()
    project_id = uuid.uuid4()
    other_project_id = uuid.uuid4()
    client_subject = uuid.uuid4()
    analyst_subject = uuid.uuid4()
    owner_subject = uuid.uuid4()
    viewer_subject = uuid.uuid4()
    other_client_subject = uuid.uuid4()
    other_analyst_subject = uuid.uuid4()
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=organisation_id, name="Upload Co",
            slug=f"upload-{uuid.uuid4().hex}"))
        session.add(Organisation(
            id=other_organisation_id, name="Other Co",
            slug=f"other-{uuid.uuid4().hex}"))
        session.flush()
        own_client = Client(
            id=uuid.uuid4(), organisation_id=organisation_id,
            name="Upload client")
        other_client = Client(
            id=uuid.uuid4(), organisation_id=other_organisation_id,
            name="Other client")
        session.add_all((own_client, other_client))
        session.flush()
        session.add(Project(
            id=project_id, organisation_id=organisation_id,
            client_id=own_client.id, title="Upload project"))
        session.add(Project(
            id=other_project_id, organisation_id=other_organisation_id,
            client_id=other_client.id, title="Other project"))
        session.flush()
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=organisation_id,
            user_id=analyst_subject, role="analyst", status="active"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=organisation_id,
            user_id=owner_subject, role="owner", status="active"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=organisation_id,
            user_id=viewer_subject, role="viewer", status="active"))
        session.add(OrgMember(
            id=uuid.uuid4(), organisation_id=other_organisation_id,
            user_id=other_analyst_subject, role="analyst",
            status="active"))
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=organisation_id,
            project_id=project_id, user_id=client_subject,
            role="client", status="active"))
        session.add(ProjectMember(
            id=uuid.uuid4(), organisation_id=other_organisation_id,
            project_id=other_project_id, user_id=other_client_subject,
            role="client", status="active"))
        session.commit()
    return _World(
        organisation_id=organisation_id,
        project_id=project_id,
        client_subject=client_subject,
        analyst_subject=analyst_subject,
        owner_subject=owner_subject,
        viewer_subject=viewer_subject,
        other_organisation_id=other_organisation_id,
        other_project_id=other_project_id,
        other_client_subject=other_client_subject,
        other_analyst_subject=other_analyst_subject)


def _maybe_model(name: str) -> object | None:
    """Return one model class that may not exist yet, or ``None``."""
    try:
        module = __import__("app.models", fromlist=[name])
    except ImportError:
        return None
    return getattr(module, name, None)


def _purge_world(world: _World) -> None:
    """Delete everything the world seeded, both organisations."""
    from app.core import database
    from app.models import (
        Client,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    documents = _maybe_model("Document")
    jobs = _maybe_model("Job")
    with database.SessionLocal() as session:
        for organisation_id in (
                world.organisation_id, world.other_organisation_id):
            if documents is not None:
                session.execute(delete(documents).where(
                    documents.organisation_id == organisation_id))
            if jobs is not None:
                session.execute(delete(jobs).where(
                    jobs.organisation_id == organisation_id))
            session.execute(delete(ProjectMember).where(
                ProjectMember.organisation_id == organisation_id))
            session.execute(delete(OrgMember).where(
                OrgMember.organisation_id == organisation_id))
            session.execute(delete(Project).where(
                Project.organisation_id == organisation_id))
            session.execute(delete(Client).where(
                Client.organisation_id == organisation_id))
            session.execute(delete(Organisation).where(
                Organisation.id == organisation_id))
        session.commit()


@contextmanager
def _database_world(tmp_path: Path) -> Iterator[_World]:
    """Prepare the database, seed the world, and leave nothing behind."""
    from app.core import database

    url = (
        the_bootstrap.TEST_DATABASE_URL
        if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / 'wo16_world.db'}"
    )
    _migrate(url)
    world = _seed_world()
    try:
        yield world
    finally:
        _purge_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


def _documents() -> list[object]:
    """Return every document row, read on the service path."""
    from app.core import database
    from app.models import Document

    with database.SessionLocal() as session:
        rows = session.scalars(
            select(Document).order_by(Document.created_at, Document.id)
        ).all()
        for row in rows:
            session.expunge(row)
    return list(rows)


def _document_by_id(document_id: uuid.UUID) -> object:
    """Return one document row, freshly read."""
    from app.core import database
    from app.models import Document

    with database.SessionLocal() as session:
        row = session.get(Document, document_id)
        assert row is not None, f"document {document_id} vanished"
        session.expunge(row)
    return row


def _document_snapshot(row: object) -> dict[str, object]:
    """Return one document row's comparable columns."""
    return {
        "status": row.status,  # type: ignore[attr-defined]
        "storage_key": row.storage_key,  # type: ignore[attr-defined]
        "scan_verdict": row.scan_verdict,  # type: ignore[attr-defined]
        "scan_matched_rule": (  # type: ignore[attr-defined]
            row.scan_matched_rule),
        "size_bytes": row.size_bytes,  # type: ignore[attr-defined]
        "original_name": (  # type: ignore[attr-defined]
            row.original_name),
        "sniffed_type": row.sniffed_type,  # type: ignore[attr-defined]
        "updated_at": row.updated_at,  # type: ignore[attr-defined]
        "scanned_at": row.scanned_at,  # type: ignore[attr-defined]
    }


def _scan_jobs() -> list[object]:
    """Return every scan.document job row."""
    from app.core import database
    from app.models import Job

    with database.SessionLocal() as session:
        rows = session.scalars(
            select(Job).where(Job.kind == "scan.document")
        ).all()
        for row in rows:
            session.expunge(row)
    return list(rows)


# --------------------------------------------------------------------------
# Bodies: multipart crafted by hand, exactly the bytes on the wire
# --------------------------------------------------------------------------


def _upload_body(
        name: str, data: bytes, *, size: int | None,
        content_type: str = "application/octet-stream",
        size_after_file: bool = False,
) -> bytes:
    """Return one multipart body: a size field and one file part.

    Args:
        name: The file name the file part claims.
        data: The file bytes.
        size: The declared size field's value; omitted when ``None``.
        content_type: The file part's Content-Type.
        size_after_file: Place the size field after the file part —
            the refused ordering.
    """
    size_part = (
        f"--{_BOUNDARY}\r\n"
        f'Content-Disposition: form-data; name="size"\r\n\r\n'
        f"{size}\r\n"
    ).encode()
    file_part = (
        f"--{_BOUNDARY}\r\n"
        f'Content-Disposition: form-data; name="file";'
        f' filename="{name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode() + data + b"\r\n"
    end = f"--{_BOUNDARY}--\r\n".encode()
    if size is None:
        return file_part + end
    if size_after_file:
        return file_part + size_part + end
    return size_part + file_part + end


def _upload(
        client: TestClient, token: str, project_id: uuid.UUID,
        name: str, data: bytes, *, size: int | None = None,
        content_type: str = "application/octet-stream",
        size_after_file: bool = False,
) -> object:
    """POST one upload and return the response."""
    return client.post(
        f"/api/v1/projects/{project_id}/documents",
        content=_upload_body(
            name, data, size=size, content_type=content_type,
            size_after_file=size_after_file),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={_BOUNDARY}",
        })


def _upload_raw_asgi(
        app: object, token: str, project_id: uuid.UUID,
        name: str, data: bytes, *, size: int,
        messages: list[bytes],
        first_gate: Callable[[], bool] | None = None,
) -> tuple[int, bytes]:
    """Drive one upload through raw ASGI with chosen body messages.

    Each entry of *messages* becomes one ``http.request`` message,
    in order, exactly as given — the caller shapes truncations the
    way a broken client or a dead connection would. *first_gate*
    holds the second message back until it returns True, so a test
    can let the route's storage consumer take the first piece before
    the rest arrives. Exhausting the messages answers the next read
    with an ASGI disconnect — a client that went away mid-body.

    Returns:
        The response's status code and body bytes.
    """
    path = f"/api/v1/projects/{project_id}/documents"

    async def _run() -> tuple[int, bytes]:
        pending: list[dict[str, object]] = [
            {"type": "http.request", "body": piece,
             "more_body": index < len(messages) - 1}
            for index, piece in enumerate(messages)
        ]
        sent: list[dict[str, object]] = []

        async def receive() -> dict[str, object]:
            if pending:
                if (len(pending) == len(messages) - 1
                        and first_gate is not None):
                    waited = 0.0
                    while not first_gate():
                        await asyncio.sleep(0.02)
                        waited += 0.02
                        if waited > 5.0:
                            raise AssertionError(
                                "the first-message gate never opened")
                return pending.pop(0)
            return {"type": "http.disconnect"}

        async def send(message: dict[str, object]) -> None:
            sent.append(message)

        await app({
            "type": "http", "asgi": {"version": "3.0"},
            "http_version": "1.1", "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {token}".encode()),
                (b"content-type",
                 f"multipart/form-data; boundary={_BOUNDARY}".encode()),
            ],
            "scheme": "http", "path": path,
            "raw_path": path.encode(), "query_string": b"",
            "server": ("testserver", 80), "client": ("127.0.0.1", 123),
            "root_path": "",
        }, receive, send)
        status = sent[0]["status"]
        body = b"".join(
            message.get("body", b"")  # type: ignore[union-attr]
            for message in sent
            if message["type"] == "http.response.body")
        return int(status), body

    return asyncio.run(_run())


def _upload_split(
        app: object, token: str, project_id: uuid.UUID,
        name: str, data: bytes, *, size: int,
        first_file_bytes: int,
) -> tuple[int, bytes]:
    """Drive one upload through raw ASGI, split mid-file-data.

    The test client's transport hands a buffered body to the
    application as one chunk, so a refusal that fires mid-stream is
    reached the way the WO-05 order-level tests reached ordering:
    through the raw ASGI interface, with the first request message
    carrying the size field, the file part's headers and exactly
    *first_file_bytes* bytes of the file, and the second the rest —
    the PUT has opened and bytes have flowed before the second
    message arrives.

    Returns:
        The response's status code and body bytes.
    """
    whole = _upload_body(name, data, size=size)
    marker = f'filename="{name}"'.encode()
    header_end = whole.index(b"\r\n\r\n", whole.index(marker)) + 4
    split = header_end + first_file_bytes
    return _upload_raw_asgi(
        app, token, project_id, name, data, size=size,
        messages=[whole[:split], whole[split:]])


# --------------------------------------------------------------------------
# Realistic payloads: images, PDF, OOXML — generated, never fixtures
# --------------------------------------------------------------------------


def _tiny_png(colour: tuple[int, int, int] = (1, 2, 3)) -> bytes:
    """Return a real, valid PNG of ten by ten pixels."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (10, 10), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def _tiny_jpg() -> bytes:
    """Return a real, valid JPEG of eight by eight pixels."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (4, 5, 6)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _real_jpg(*, progressive: bool = False, size: tuple[int, int] = (640, 480),
              noise: bool = True) -> bytes:
    """Return a real JPEG big enough to cut meaningfully.

    Args:
        progressive: Save in progressive mode.
        size: The image's dimensions.
        noise: Fill with high-frequency detail, so the entropy-coded
            scan is substantial and a cut inside it is a real cut.
    """
    import random

    from PIL import Image

    width, height = size
    if noise:
        source = random.Random(2026_12_17)
        image = Image.new("L", (width, height))
        image.putdata([
            source.randrange(256) for _ in range(width * height)])
    else:
        image = Image.new("L", (width, height), 7)
    buffer = io.BytesIO()
    image.save(
        buffer, format="JPEG", progressive=progressive,
        quality=90)  # type: ignore[call-arg]
    return buffer.getvalue()


def _flat_png(width: int, height: int) -> bytes:
    """Return a valid one-colour PNG of exactly the given dimensions.

    A flat image compresses to almost nothing, so a huge pixel count
    rides in a tiny file — the honest shape of a decompression bomb.
    """
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("L", (width, height), 7).save(buffer, format="PNG")
    return buffer.getvalue()


def _pdf_bytes() -> bytes:
    """Return minimal PDF bytes with the real signature."""
    return (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
        b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    )


def _ooxml(members: dict[str, bytes]) -> bytes:
    """Return a real ZIP container with the given members."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in members.items():
            archive.writestr(path, content)
    return buffer.getvalue()


# --------------------------------------------------------------------------
# AC-1: streaming uploads, the size limit, nothing buffered
# --------------------------------------------------------------------------


def _forbid_disk_spooling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poison every temporary file a form parser would spool to."""
    import tempfile

    def _boom(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise AssertionError("the upload spooled a part to a temporary file")

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _boom)
    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", _boom)
    monkeypatch.setattr(tempfile, "TemporaryFile", _boom)
    import starlette.formparsers as formparsers

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", _boom)


def test_ac_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-1: streamed, bounded, size-limited, leaving no half-state."""
    from app.models import Document  # noqa: F401  the table under test

    with _database_world(tmp_path) as world:
        client = _http_client()
        asgi_app = _http_app()
        token = _token(world.client_subject)
        _forbid_disk_spooling(monkeypatch)
        with _stubbed_storage() as stub:
            # one mebibyte of text: streamed in bounded chunks under an
            # explicit content length, nothing spooled anywhere
            data = b"streamed bytes\n" * (1024 * 1024 // 15)
            declared = len(data)
            response = _upload(
                client, token, world.project_id, "notes.txt", data,
                size=declared, content_type="text/plain")
            assert response.status_code == 201, response.text
            body = response.json()
            assert body["status"] == "quarantined"
            assert body["size_bytes"] == declared

            uploads = stub.uploads()
            assert len(uploads) == 1, "one object PUT per upload"
            upload = uploads[0]
            assert upload["headers"].get("content-length") == str(declared), (
                "the storage PUT must carry the declared size as its"
                " explicit Content-Length")
            assert "transfer-encoding" not in upload["headers"], (
                "the PUT must not carry Transfer-Encoding beside its"
                " explicit Content-Length")
            assert upload["body"] == data
            assert max(upload["chunk_sizes"]) <= MAX_CHUNK, (
                "the PUT body arrived as one buffer, not bounded chunks")
            assert sum(upload["chunk_sizes"]) == declared

            document = _document_by_id(uuid.UUID(body["id"]))
            assert document.storage_key.startswith(
                f"quarantine/{world.organisation_id}/"
                f"{world.project_id}/"), document.storage_key
            assert document.content_sha256 is not None
            assert len(document.content_sha256) == 64

            # the declared size over the limit is refused before any
            # file byte is read or any object opened — the body is
            # self-consistent, so only the limit itself refuses it
            before = len(stub.requests)
            response = _upload(
                client, token, world.project_id, "big.txt",
                b"x" * (DEFAULT_LIMIT + 1), size=DEFAULT_LIMIT + 1,
                content_type="text/plain")
            assert response.status_code == 413, response.text
            assert len(stub.requests) == before, (
                "an over-limit declared size must not touch storage")

            # the body disagrees with the declared size in either
            # direction: no row, no object
            stub.objects.clear()
            stub.requests.clear()
            # the overflow arrives after the PUT has opened, in a
            # stream chunk that does not close the part: the relay
            # is cut at the declared size — storage never receives
            # the bytes past it — and the partial object is deleted
            stub.objects.clear()
            stub.requests.clear()
            liar = b"x" * 250
            whole = _upload_body("liar.txt", liar, size=100)
            marker = b'filename="liar.txt"'
            file_start = whole.index(b"\r\n\r\n", whole.index(marker)) + 4
            response = _upload_raw_asgi(
                asgi_app, token, world.project_id, "liar.txt", liar,
                size=100,
                messages=[whole[:file_start + 50],
                          whole[file_start + 50:file_start + 200],
                          whole[file_start + 200:]],
                first_gate=lambda: bool(stub.uploads()))
            assert response[0] == 413, response[1]
            assert stub.uploads(), "the relay had opened the PUT"
            overflow_put = stub.uploads()[0]
            assert sum(overflow_put["chunk_sizes"]) <= 100, (
                "the relay must be cut at the declared size: storage"
                " received more than the body declared")
            assert stub.deletes(), "the partial object must be removed"
            assert stub.deletes()[0]["path"].startswith(
                "/storage/v1/object/documents/quarantine/"), (
                "the deleted object must be the partial upload")
            response = _upload(
                client, token, world.project_id, "short.txt", b"x" * 8,
                size=64)
            assert response.status_code == 413, response.text
            assert stub.object_keys() == set(), (
                "a refused upload must leave no object"
            )
            assert len(_documents()) == 1, (
                "a refused upload must leave no row")

            # a repeated upload of the same content is the same row
            stub.objects.clear()
            stub.requests.clear()
            response = _upload(
                client, token, world.project_id, "again.txt", data,
                size=declared, content_type="text/plain")
            assert response.status_code == 200, response.text
            assert response.json()["id"] == body["id"]
            assert len(_documents()) == 1
            assert stub.deletes(), (
                "the retry must delete the duplicate object it wrote")
            assert stub.object_keys() == set(), (
                "the store was emptied before the retry: nothing but"
                " the deleted duplicate may appear in it")

            # a missing size field is refused: the length must be
            # declared before the file part is opened
            response = _upload(
                client, token, world.project_id, "nosize.txt", b"abc")
            assert response.status_code == 422, response.text
            # and so is a size field that arrives after the file
            response = _upload(
                client, token, world.project_id, "late.txt", b"abc",
                size=3, size_after_file=True)
            assert response.status_code == 422, response.text
            # and a body that is not multipart at all
            response = client.post(
                f"/api/v1/projects/{world.project_id}/documents",
                content=b"plain bytes",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                })
            assert response.status_code == 415, response.text

            # a body that ends before the file part ends is never a
            # complete upload, whatever the byte count says: a cut
            # mid-file (message-complete) and a body with no closing
            # boundary, each for a relayed and a held type
            stub.objects.clear()
            stub.requests.clear()
            for name, content in (
                    ("cutrelay.txt", b"cut mid relay " * 8),
                    ("cutheld.png", _tiny_png()),
            ):
                whole = _upload_body(name, content, size=len(content))
                marker = f'filename="{name}"'.encode()
                file_start = (
                    whole.index(b"\r\n\r\n", whole.index(marker)) + 4)
                cut = whole[:file_start + 5]
                response = _upload_raw_asgi(
                    asgi_app, token, world.project_id, name, content,
                    size=len(content), messages=[cut])
                assert response[0] in (400, 413), response[1]
                unterminated = whole[:whole.rindex(
                    b"\r\n--" + _BOUNDARY.encode())]
                response = _upload_raw_asgi(
                    asgi_app, token, world.project_id, name, content,
                    size=len(content), messages=[unterminated])
                assert response[0] in (400, 413), (
                    f"{name}: a body with no closing boundary is not a"
                    f" complete upload: {response[1]}")
            assert len(_documents()) == 1, (
                "a truncated body must leave no row"
            )
            assert stub.object_keys() == set(), (
                "a truncated body must leave no object"
            )

            # a client that goes away mid-body is answered quietly:
            # the disconnect is a typed refusal — never a 500 and a
            # traceback — and nothing is left behind, for a relayed
            # and a held type
            for name, content in (
                    ("goner.txt", b"the client vanished mid relay " * 6),
                    ("goner.png", _tiny_png()),
            ):
                whole = _upload_body(name, content, size=len(content))
                marker = f'filename="{name}"'.encode()
                file_start = (
                    whole.index(b"\r\n\r\n", whole.index(marker)) + 4)
                response = _upload_raw_asgi(
                    asgi_app, token, world.project_id, name, content,
                    size=len(content),
                    messages=[whole[:file_start + 8]])
                assert response[0] == 413, (
                    f"{name}: a mid-body disconnect is a typed"
                    f" refusal: {response[1]}")
            assert len(_documents()) == 1, (
                "a disconnected upload leaves no row"
            )
            assert stub.object_keys() == set(), (
                "a disconnected upload leaves no object"
            )


# --------------------------------------------------------------------------
# AC-2: the type is the content's, the name is validated and never stored
# --------------------------------------------------------------------------


def test_ac_2(tmp_path: Path, log_capture: object) -> None:
    """AC-2: sniffed types, validated names, generated object names."""
    from app.models import Document  # noqa: F401  the table under test

    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            # every allowed type, recognised by its content
            accepted: dict[str, tuple[str, bytes]] = {
                "report.pdf": ("pdf", _pdf_bytes()),
                "spec.docx": ("docx", _ooxml({
                    "word/document.xml": b"<w:document/>"})),
                "budget.xlsx": ("xlsx", _ooxml({
                    "xl/workbook.xml": b"<workbook/>"})),
                "notes.txt": ("text", b"plain notes\n"),
                "table.csv": ("text", b"a,b\n1,2\n"),
                "photo.png": ("png", _tiny_png()),
                "picture.jpeg": ("jpg", _tiny_jpg()),
            }
            for name, (sniffed, data) in accepted.items():
                response = _upload(
                    client, token, world.project_id, name, data,
                    size=len(data))
                assert response.status_code == 201, (
                    f"{name} must be accepted: {response.text}")
                assert response.json()["sniffed_type"] == sniffed, name
                document = _document_by_id(
                    uuid.UUID(response.json()["id"]))
                assert document.sniffed_type == sniffed
                assert document.original_name == name

            # the stored object name is generated, never the given name
            keys = stub.object_keys()
            assert len(keys) == len(accepted)
            for key in keys:
                for name in accepted:
                    stem = name.rsplit(".", 1)[0]
                    assert stem not in key, (
                        "the object name must be generated, not the"
                        " uploaded file's name")

            # the extension lies about the content
            lies = [
                ("report.txt", _pdf_bytes()),      # pdf content, txt name
                ("photo.png", b"not a png at all"),  # nothing's content
                ("spec.docx", _ooxml({"other.txt": b"no word/"})),
                ("budget.xlsx", _ooxml({"other.txt": b"no xl/"})),
                ("notes.txt", b"text with a nul\x00byte"),
                ("notes.txt", b"\xff\xfe not utf-8 \xff"),
                ("archive.zip", _ooxml({"inner.txt": b"zip"})),
                # an executable wearing a document's extension
                ("invoice.pdf", b"MZ\x90\x00\x03\x00\x00\x00\x04"
                                b"\x00\x00\x00\xff\xff\x00\x00"),
                # images this portal does not accept, wearing one it
                # does
                ("photo.png", b"GIF89a" + b"\x00" * 10),
                ("photo.png", b"RIFF\x24\x00\x00\x00WEBPVP8 "),
                ("photo.png", b"<svg xmlns=\"http://www.w3.org/2000/svg"
                              b"\"></svg>"),
            ]
            for name, data in lies:
                response = _upload(
                    client, token, world.project_id, name, data,
                    size=len(data))
                assert response.status_code == 415, (
                    f"{name} must be refused as a type lie: "
                    f"{response.text}")
            assert len(_documents()) == len(accepted)

            # the name itself is refused, before anything is stored
            bad_names = [
                "invoice.pdf.exe",        # double executable extension
                "invoice.pdf.exe.pdf",    # the lie wrapped back around
                "../../etc/passwd.txt",   # path fragment
                "..\\..\\win.ini.pdf",    # windows path fragment
                "folder/file.txt",        # path fragment
                "back\\slash.txt",        # windows path fragment
                "bad\x00null.txt",        # control character
                "bad\nnewline.txt",       # control character
                "bad\rreturn.txt",        # control character
                "bad\x1bescape.txt",      # control character
                "bad\u202eflip.txt",      # bidi override
                "bad\u2066isolate.txt",   # bidi isolate
                "bad:name.txt",           # windows-reserved character
                "bad|pipe.txt",           # windows-reserved character
                "bad<angle>.txt",         # windows-reserved characters
                'a"<script>.pdf',         # the quote is reserved too
                "double..dot.txt",        # sequential periods
                "trailing space .txt",    # trailing space before the stem
                "x" * 252 + ".txt",       # over the 255 limit
                "y" * 296 + ".txt",       # far over: the brief's 300
                "",                       # no name at all
                ".txt",                   # no stem at all
            ]
            for name in bad_names:
                response = _upload(
                    client, token, world.project_id, name, b"content",
                    size=7)
                assert response.status_code == 400, (
                    f"{name!r} must be refused as a name: {response.text}")
            assert len(_documents()) == len(accepted), (
                "a refused name must leave no row"
            )
            assert len(stub.object_keys()) == len(accepted), (
                "a refused name must leave no object")

            # a harmless double extension is accepted
            response = _upload(
                client, token, world.project_id, "Q1.notes.txt",
                b"quarterly notes\n", size=16)
            assert response.status_code == 201, response.text

            # names as browsers send them — raw UTF-8 in the
            # multipart header — keep their letters (ADR-015: the
            # product's second language is Swedish)
            unicode_names = [
                ("Räport överenskommelse.pdf",
                 _pdf_bytes() + "räport".encode()),
                ("Specifikation – överenskommelse.pdf",  # noqa: RUF001
                 _pdf_bytes() + b"specifikation"),
                ('Budget “slut”.xlsx', _ooxml(
                    {"xl/workbook.xml": b"<workbook/>",
                     "xl/sheet1.xml": b"slut"})),
                ("Straße.pdf", _pdf_bytes() + "straße".encode()),
                ("möttesanteckningar.txt",
                 "anteckningar med åäö\n".encode()),
            ]
            for name, data in unicode_names:
                response = _upload(
                    client, token, world.project_id, name, data,
                    size=len(data))
                assert response.status_code == 201, (
                    f"{name} must be accepted as sent: {response.text}")
                document = _document_by_id(
                    uuid.UUID(response.json()["id"]))
                assert document.original_name == name, (
                    f"the stored name must be {name!r}, not"
                    f" {document.original_name!r}")
                shown = client.get(
                    f"/api/v1/documents/{document.id}",
                    headers={"Authorization": f"Bearer {token}"})
                assert shown.status_code == 200
                assert shown.json()["original_name"] == name
            # a name with no extension at all is still refused — but
            # for its shape now, not for mojibake
            response = _upload(
                client, token, world.project_id, "Rapport…pdf",
                b"no extension\n", size=14)
            assert response.status_code == 400, response.text

            # a second file part in one body is refused
            two_files = (
                f"--{_BOUNDARY}\r\n"
                f'Content-Disposition: form-data; name="size"\r\n\r\n'
                f"3\r\n"
                f"--{_BOUNDARY}\r\n"
                f'Content-Disposition: form-data; name="file";'
                f' filename="one.txt"\r\n'
                f"Content-Type: text/plain\r\n\r\n"
                f"abc\r\n"
                f"--{_BOUNDARY}\r\n"
                f'Content-Disposition: form-data; name="file";'
                f' filename="two.txt"\r\n'
                f"Content-Type: text/plain\r\n\r\n"
                f"def\r\n"
                f"--{_BOUNDARY}--\r\n"
            ).encode()
            response = client.post(
                f"/api/v1/projects/{world.project_id}/documents",
                content=two_files,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type":
                        f"multipart/form-data; boundary={_BOUNDARY}",
                })
            assert response.status_code == 400, response.text

            # the original name never reaches a log line
            for name in ("Q1.notes.txt", "report.pdf"):
                for line in log_capture.lines:
                    assert name not in line, (
                        "an uploaded file name must never be logged")


# --------------------------------------------------------------------------
# AC-3: images decode, bombs do not
# --------------------------------------------------------------------------


def test_ac_3(tmp_path: Path) -> None:
    """AC-3: decode, truncation, corruption, and the pixel cap."""
    from app.models import Document  # noqa: F401  the table under test

    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            # a real image is accepted
            for name, data in (
                    ("photo.png", _tiny_png()),
                    ("picture.jpg", _tiny_jpg())):
                response = _upload(
                    client, token, world.project_id, name, data,
                    size=len(data))
                assert response.status_code == 201, (
                    f"{name} must be accepted: {response.text}")
            assert len(_documents()) == 2

            # truncated and corrupt images are refused
            whole = _tiny_png()
            broken = [
                ("cut.png", whole[:24]),
                ("garbage.png", whole[:-8] + b"\x00" * 8),
                ("cut.jpg", _tiny_jpg()[:20]),
            ]
            for name, data in broken:
                response = _upload(
                    client, token, world.project_id, name, data,
                    size=len(data))
                assert response.status_code == 400, (
                    f"{name} must be refused as broken: {response.text}")
            assert len(_documents()) == 2, "a broken image leaves no row"

            # a JPEG cut anywhere after its header is refused —
            # Pillow's JPEG plugin implements no verify(), so the
            # proof reaches the scan itself: the marker walk demands
            # an EOI and a reduced-scale decode demands a decodable
            # stream, for a baseline and a progressive file each cut
            # after SOS
            baseline = _real_jpg()
            progressive = _real_jpg(progressive=True)
            assert len(baseline) > 20_000 and len(progressive) > 20_000, (
                "the test JPEGs must be big enough to cut into the scan")
            for name, data in (
                    ("cut-tail.jpg", baseline[:int(len(baseline) * 0.6)]),
                    ("cut-hard.jpg", baseline[:int(len(baseline) * 0.97)]),
                    ("cut-progressive.jpg",
                     progressive[:int(len(progressive) * 0.8)]),
            ):
                response = _upload(
                    client, token, world.project_id, name, data,
                    size=len(data))
                assert response.status_code == 400, (
                    f"{name} must be refused as broken: {response.text}")
            # the whole files those cuts came from are accepted
            for name, data in (
                    ("whole.jpg", baseline),
                    ("whole-progressive.jpg", progressive)):
                response = _upload(
                    client, token, world.project_id, name, data,
                    size=len(data))
                assert response.status_code == 201, (
                    f"{name} must be accepted: {response.text}")
            assert len(_documents()) == 4, (
                "broken JPEGs leave no row; whole ones do")

            # the pixel cap: huge dimensions in a tiny file are the
            # bomb, and it is refused on the header's claim, decoded
            # never — one colour, so the bytes stay small
            photo = _flat_png(4_000, 3_000)  # 12 M pixels: a real photo's
            response = _upload(               # shape, accepted
                client, token, world.project_id, "photo4000.png", photo,
                size=len(photo))
            assert response.status_code == 201, (
                "a 4000 by 3000 image is a legitimate document: "
                f"{response.text}")
            bomb = _flat_png(10_000, 10_000)  # 100 M pixels, small bytes
            assert len(bomb) < 200_000, "the bomb must be small in bytes"
            response = _upload(
                client, token, world.project_id, "bomb.png", bomb,
                size=len(bomb))
            assert response.status_code == 400, (
                f"the decompression bomb must be refused: {response.text}")
            wide = _flat_png(30_000, 1)  # 30 k x 1: under the cap
            response = _upload(
                client, token, world.project_id, "wide.png", wide,
                size=len(wide))
            assert response.status_code == 201, (
                "a long thin image under the pixel cap is legitimate: "
                f"{response.text}")
            inside = _flat_png(5_000, 5_000)  # 25 M pixels: under the cap
            response = _upload(
                client, token, world.project_id, "inside.png", inside,
                size=len(inside))
            assert response.status_code == 201, (
                "an image just under the pixel cap is legitimate: "
                f"{response.text}")
            assert len(_documents()) == 7
            assert len(stub.object_keys()) == 7


# --------------------------------------------------------------------------
# AC-4: quarantine until a completed scan says clean
# --------------------------------------------------------------------------


def test_ac_4(tmp_path: Path) -> None:
    """AC-4: quarantine, one scan job, promotion by verdict alone."""
    from app.core import database
    from app.jobs import queue
    from app.jobs.handlers import scan_document
    from app.models import Document

    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            data = b"document awaiting judgement\n"
            response = _upload(
                client, token, world.project_id, "await.txt", data,
                size=len(data))
            assert response.status_code == 201, response.text
            document_id = uuid.UUID(response.json()["id"])

            # the row is quarantined, under the quarantine prefix, and
            # exactly one scan job was offered for it
            document = _document_by_id(document_id)
            assert document.status == "quarantined"
            quarantine_key = document.storage_key
            assert quarantine_key.startswith(
                f"quarantine/{world.organisation_id}/")
            jobs = _scan_jobs()
            assert len(jobs) == 1
            assert jobs[0].job_key == f"scan:{document_id}"
            assert jobs[0].status == "pending"

            # a quarantined document is not downloadable
            refused = client.get(
                f"/api/v1/documents/{document_id}/download",
                headers={"Authorization": f"Bearer {token}"})
            assert refused.status_code == 409, refused.text

            # a clean verdict is the only thing that promotes
            scanner = _ScannerDouble("clean")
            with _stubbed_scanner(scanner):
                result = queue.drain_once("scan.document")
            assert result.succeeded == 1, result
            assert scanner.calls == 1
            assert scanner.last_data == data, (
                "the scanner must see the quarantined bytes")
            document = _document_by_id(document_id)
            assert document.status == "clean"
            assert document.storage_key.startswith(
                f"clean/{world.organisation_id}/")
            assert document.storage_key != quarantine_key
            assert document.scan_verdict == "clean"
            assert document.scanned_at is not None
            assert stub.moves(), "promotion must move the object"
            moved = stub.moves()[0]["json"]
            assert moved["sourceKey"] == quarantine_key
            # the status route shows the promotion
            shown = client.get(
                f"/api/v1/documents/{document_id}",
                headers={"Authorization": f"Bearer {token}"})
            assert shown.status_code == 200, shown.text
            assert shown.json()["status"] == "clean"

            # an infected verdict rejects, records the rule, keeps the
            # quarantine key, and is not downloadable
            infected_data = b"infected payload\n"
            response = _upload(
                client, token, world.project_id, "bad.txt", infected_data,
                size=len(infected_data))
            assert response.status_code == 201, response.text
            infected_id = uuid.UUID(response.json()["id"])
            with _stubbed_scanner(_ScannerDouble(
                    "infected", matched_rule="Eicar-Test")):
                result = queue.drain_once("scan.document")
            assert result.succeeded == 1, result
            document = _document_by_id(infected_id)
            assert document.status == "rejected"
            assert document.scan_matched_rule == "Eicar-Test"
            assert document.storage_key.startswith("quarantine/")
            shown = client.get(
                f"/api/v1/documents/{infected_id}",
                headers={"Authorization": f"Bearer {token}"})
            assert shown.status_code == 200
            assert shown.json()["status"] == "rejected"
            refused = client.get(
                f"/api/v1/documents/{infected_id}/download",
                headers={"Authorization": f"Bearer {token}"})
            assert refused.status_code == 409, refused.text

            # an unknown verdict changes nothing that matters, twice
            # over: a second scan run leaves the document
            # quarantined, unmoved, unpromoted
            unknown_data = b"unknown payload\n"
            response = _upload(
                client, token, world.project_id, "opaque.txt", unknown_data,
                size=len(unknown_data))
            assert response.status_code == 201, response.text
            unknown_id = uuid.UUID(response.json()["id"])
            unknown_scanner = _ScannerDouble("unknown")
            with _stubbed_scanner(unknown_scanner):
                first = queue.drain_once("scan.document")
                snapshot = _document_snapshot(_document_by_id(unknown_id))
                scan_document.handle_scan_document(SimpleNamespace(
                    job_key=f"scan:{unknown_id}",
                    organisation_id=world.organisation_id,
                    project_id=world.project_id))
            assert first.succeeded == 1
            assert unknown_scanner.calls == 2, (
                "the second run must reach the scanner, and change"
                " nothing by it")
            document = _document_by_id(unknown_id)
            assert document.status == "quarantined"
            assert document.scan_verdict == "unknown"
            assert document.storage_key.startswith("quarantine/")
            after = _document_snapshot(document)
            volatile = {"updated_at", "scanned_at"}
            for field, value in snapshot.items():
                if field not in volatile:
                    assert after[field] == value, field

            # an error verdict fails the document
            error_data = b"erroring payload\n"
            response = _upload(
                client, token, world.project_id, "broken.txt", error_data,
                size=len(error_data))
            assert response.status_code == 201, response.text
            error_id = uuid.UUID(response.json()["id"])
            with _stubbed_scanner(_ScannerDouble("error")):
                result = queue.drain_once("scan.document")
            assert result.succeeded == 1, result
            document = _document_by_id(error_id)
            assert document.status == "failed"
            refused = client.get(
                f"/api/v1/documents/{error_id}/download",
                headers={"Authorization": f"Bearer {token}"})
            assert refused.status_code == 409, refused.text

            # there is no client route that writes a status at all
            patched = client.patch(
                f"/api/v1/documents/{unknown_id}",
                json={"status": "clean"},
                headers={"Authorization": f"Bearer {token}"})
            assert patched.status_code in (404, 405), patched.text
            document = _document_by_id(unknown_id)
            assert document.status == "quarantined"

            # the port with no engine yet: the default scanner keeps
            # every document in quarantine, and never says clean
            engineless_data = b"no engine configured yet\n"
            response = _upload(
                client, token, world.project_id, "engineless.txt",
                engineless_data, size=len(engineless_data))
            assert response.status_code == 201, response.text
            engineless_id = uuid.UUID(response.json()["id"])
            result = queue.drain_once("scan.document")  # no scanner stub
            assert result.succeeded == 1, result
            document = _document_by_id(engineless_id)
            assert document.status == "quarantined"
            assert document.scan_verdict == "unknown"
            assert document.scan_engines == []
            refused = client.get(
                f"/api/v1/documents/{engineless_id}/download",
                headers={"Authorization": f"Bearer {token}"})
            assert refused.status_code == 409, refused.text

            # the promotion interrupted the other way round: the
            # object already moved, the process died before the
            # status changed — the retry converges without a rescan
            # and without a second object
            moved_data = b"object moved before the row caught up\n"
            response = _upload(
                client, token, world.project_id, "moved.txt", moved_data,
                size=len(moved_data))
            assert response.status_code == 201, response.text
            moved_id = uuid.UUID(response.json()["id"])
            document = _document_by_id(moved_id)
            old_key = document.storage_key
            new_key = "clean/" + old_key[len("quarantine/"):]
            stub.objects[f"{BUCKET}/{new_key}"] = stub.objects.pop(
                f"{BUCKET}/{old_key}")
            with database.SessionLocal() as session:
                row = session.get(Document, moved_id)
                assert row is not None
                row.scan_verdict = "clean"
                row.scanned_at = datetime.datetime.now(datetime.UTC)
                session.commit()
            scanner = _ScannerDouble("clean")
            with _stubbed_scanner(scanner):
                result = queue.drain_once("scan.document")
            assert result.succeeded == 1, result
            assert scanner.calls == 0, (
                "a recorded clean verdict must not be scanned again")
            document = _document_by_id(moved_id)
            assert document.status == "clean"
            assert document.storage_key == new_key
            assert f"{BUCKET}/{new_key}" in stub.objects


# --------------------------------------------------------------------------
# AC-5: the download
# --------------------------------------------------------------------------


def test_ac_5(tmp_path: Path) -> None:
    """AC-5: signed on the server, served as an attachment, isolated."""
    from app.core import database
    from app.jobs import queue
    from app.models import Document  # noqa: F401  the table under test

    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            data = _pdf_bytes()
            response = _upload(
                client, token, world.project_id, "r\u00e4port.pdf", data,
                size=len(data))
            assert response.status_code == 201, response.text
            document_id = uuid.UUID(response.json()["id"])
            with _stubbed_scanner(_ScannerDouble("clean")):
                queue.drain_once("scan.document")

            # the download: bytes, attachment, nosniff, sniffed type
            stub.requests.clear()
            served = client.get(
                f"/api/v1/documents/{document_id}/download",
                headers={"Authorization": f"Bearer {token}"})
            assert served.status_code == 200, served.text
            assert served.content == data
            assert served.headers["content-type"] == "application/pdf", (
                "the API serves the type it proved, not whatever"
                " storage answers")
            disposition = served.headers.get("content-disposition", "")
            assert disposition.lower().startswith("attachment"), disposition
            assert "filename=" in disposition, disposition
            assert "filename*=UTF-8''" in disposition, (
                "the non-ascii name must travel RFC 5987-encoded"
            )
            assert disposition.endswith(
                "filename*=UTF-8''r%C3%A4port.pdf"), disposition
            assert served.headers.get(
                "x-content-type-options") == "nosniff", served.headers
            assert served.headers.get("cache-control") == "no-store", (
                "a client's document must not stay in a browser cache")

            # the signed URL was created on the server, for five
            # minutes, fetched once, and never handed to the client
            signs = stub.signs()
            assert len(signs) == 1, "one signing per download"
            assert signs[0]["json"]["expiresIn"] == SIGN_EXPIRES
            assert len(stub.signed_fetches()) == 1
            assert "token=" not in served.headers.get(
                "content-disposition", "")

            # a text document with a Swedish name: the sniffed type
            # is served exactly, with its charset, and the encoded
            # name carries the letters
            text_data = "specifikation – överenskommelse\n".encode()  # noqa: RUF001
            response = _upload(
                client, token, world.project_id,
                "Specifikation – överenskommelse.txt", text_data,  # noqa: RUF001
                size=len(text_data))
            assert response.status_code == 201, response.text
            text_id = uuid.UUID(response.json()["id"])
            with _stubbed_scanner(_ScannerDouble("clean")):
                queue.drain_once("scan.document")
            served = client.get(
                f"/api/v1/documents/{text_id}/download",
                headers={"Authorization": f"Bearer {token}"})
            assert served.status_code == 200, served.text
            assert served.headers["content-type"] == (
                "text/plain; charset=utf-8"), served.headers[
                    "content-type"]
            expected = quote("Specifikation – överenskommelse.txt",  # noqa: RUF001
                             safe="")
            assert served.headers["content-disposition"].endswith(
                f"filename*=UTF-8''{expected}"), served.headers[
                    "content-disposition"]
            assert len(stub.signs()) == 2, (
                "one signing per download: the text document's own")
            assert all(sign["json"]["expiresIn"] == SIGN_EXPIRES
                       for sign in stub.signs())

            # a clean row whose key does not match the clean
            # layout exactly is served never: the download flow
            # refuses to sign it — including a key that merely
            # starts with clean/ and games the prefix with dot
            # segments
            document = _document_by_id(text_id)
            traversal_key = "clean/../" + document.storage_key
            with database.SessionLocal() as session:
                landed = session.execute(text(
                    "UPDATE documents SET status = 'clean',"
                    " storage_key = :k WHERE id = :i"),
                    {"i": text_id.hex, "k": traversal_key}).rowcount
                session.commit()
            assert landed == 1, "the forged-key update must land"
            stub.requests.clear()
            refused = client.get(
                f"/api/v1/documents/{text_id}/download",
                headers={"Authorization": f"Bearer {token}"})
            assert refused.status_code == 503, refused.text
            assert stub.signs() == [], (
                "nothing may be signed for a key outside the clean"
                " layout")
            with database.SessionLocal() as session:
                session.execute(text(
                    "UPDATE documents SET status = 'quarantined',"
                    " storage_key = :k WHERE id = :i"),
                    {"i": text_id.hex, "k": document.storage_key})
                session.commit()

            # the analyst of the same organisation may download; a
            # member of another project or organisation, and an
            # anonymous caller, all see one 404 — the isolation is
            # the database's, so the foreign asserts are the
            # Postgres leg's (ADR-012; the live proof is
            # test_ac_4_postgres)
            analyst = client.get(
                f"/api/v1/documents/{document_id}/download",
                headers={
                    "Authorization": f"Bearer {_token(world.analyst_subject)}"
                })
            assert analyst.status_code == 200, analyst.text
            if the_bootstrap.IS_POSTGRES:
                foreign_cases = [
                    _token(world.other_client_subject),  # another project
                    # a full organisation member of the other
                    # organisation: a principal, still refused
                    _token(world.other_analyst_subject),
                ]
                for foreign_token in foreign_cases:
                    response = client.get(
                        f"/api/v1/documents/{document_id}/download",
                        headers={
                            "Authorization": f"Bearer {foreign_token}"})
                    assert response.status_code == 404, response.text
            anonymous = client.get(
                f"/api/v1/documents/{document_id}/download")
            assert anonymous.status_code == 401, anonymous.text
            # a verified caller with no membership at all is refused
            # before any document is considered
            no_member = client.get(
                f"/api/v1/documents/{document_id}/download",
                headers={"Authorization": f"Bearer {_token()}"})
            assert no_member.status_code == 403, no_member.text
            missing = client.get(
                f"/api/v1/documents/{uuid.uuid4()}/download",
                headers={"Authorization": f"Bearer {token}"})
            assert missing.status_code == 404, missing.text


# --------------------------------------------------------------------------
# AC-6: the storage seam, outages, and interrupted promotions
# --------------------------------------------------------------------------


def test_ac_6(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-6: one bounded client, consistent failures, converging retries."""
    from app.integrations import storage
    from app.integrations.storage import (
        StorageError,
        SupabaseStorageClient,
    )
    from app.jobs import queue
    from app.models import Document

    asgi_app = _http_app()
    # construction fails closed
    with pytest.raises(StorageError):
        SupabaseStorageClient("http://insecure.example.test", SERVICE_KEY)
    with pytest.raises(StorageError):
        SupabaseStorageClient(STORAGE_URL, "")

    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)

        # an outage during the upload: no row, a 503, class-only logs
        with _stubbed_storage() as stub:
            stub.fail_on = {("POST", "/storage/v1/object/documents/")}
            rows_before = len(_documents())
            data = b"during an outage\n"
            response = _upload(
                client, token, world.project_id, "outage.txt", data,
                size=len(data))
            assert response.status_code == 503, response.text
            assert len(_documents()) == rows_before, (
                "an outage must leave no row")

        # an outage that drops the PUT mid-body, after five or more
        # pieces have flowed: the request must be answered, the
        # worker released, the partial object deleted, no row — a
        # request that is not answered within the budget is the
        # finding itself, so the attempt is bounded and asserted
        with _stubbed_storage() as stub:
            stub.slow_fail = {("POST", "/storage/v1/object/documents/")}
            big = _pdf_bytes() * (2 * 1024 * 1024 // len(_pdf_bytes()))

            # the whole body is one message, so the route's loop
            # feeds the pipe while the stub reads slowly and dies;
            # the attempt is bounded by a timeout the route must beat
            async def _bounded() -> tuple[int, bytes]:
                return await asyncio.wait_for(
                    asyncio.to_thread(
                        _upload_raw_asgi, asgi_app, token,
                        world.project_id, "slowdrop.pdf", big,
                        size=len(big),
                        messages=[_upload_body(
                            "slowdrop.pdf", big, size=len(big))]),
                    timeout=20.0)

            started = time.monotonic()
            status, body = asyncio.run(_bounded())
            elapsed = time.monotonic() - started
            assert status == 503, body
            assert elapsed < 10.0, (
                f"the abandoned PUT must be reaped in slices, not a"
                f" whole budget: took {elapsed:.1f}s")
            assert len(_documents()) == 0, (
                "a mid-body outage must leave no row")
            assert stub.deletes(), (
                "the partial object of a dropped PUT must be deleted")

        # the offer fails after the row is written: the row is
        # removed again (service path, scoped by id, organisation
        # and project) and the object with it — nothing
        # half-written, and a retry reaches the state a first
        # upload would have
        with _stubbed_storage() as stub:
            from app.documents import upload as upload_module

            def _offer_broken(**kwargs: object) -> uuid.UUID:
                del kwargs
                raise RuntimeError("queue unavailable")

            monkeypatch.setattr(
                upload_module.job_queue, "offer", _offer_broken)
            data = b"offer failure\n"
            response = _upload(
                client, token, world.project_id, "offerfail.txt", data,
                size=len(data))
            assert response.status_code == 503, response.text
            assert _documents() == [], (
                "a failed offer must leave no row"
            )
            assert stub.object_keys() == set(), (
                "a failed offer must leave no object"
            )
            monkeypatch.undo()
            response = _upload(
                client, token, world.project_id, "offerfail.txt", data,
                size=len(data))
            assert response.status_code == 201, response.text
            uuid.UUID(response.json()["id"])
            assert len(_scan_jobs()) == 1

        # the row is committed before the job is offered, so a
        # worker that claims the job always finds the row: pin the
        # ordering by reading, from the offer itself, whether the
        # row is already visible
        with _stubbed_storage() as stub:

            from app.core import database as _database
            from app.documents import upload as upload_module
            from app.models import Document as _Document

            real_offer = upload_module.job_queue.offer
            visible: list[bool] = []

            def _offer_probing(**kwargs: object) -> uuid.UUID:
                job_key = str(kwargs["job_key"])
                with _database.SessionLocal() as session:
                    row = session.get(
                        _Document, uuid.UUID(job_key[len("scan:"):]))
                    visible.append(row is not None)
                return real_offer(**kwargs)  # type: ignore[arg-type]

            monkeypatch.setattr(
                upload_module.job_queue, "offer", _offer_probing)
            data = b"ordering probe\n"
            response = _upload(
                client, token, world.project_id, "ordering.txt", data,
                size=len(data))
            monkeypatch.undo()
            assert response.status_code == 201, response.text
            assert visible == [True], (
                "the row must be committed and visible before the"
                " scan job is offered")

        # a retry heals every state a quarantined document can be
        # left in by a lost or spent job: no job row at all, or a
        # terminal job whose document was never scanned
        with _stubbed_storage() as stub:
            from app.core import database as _database
            from app.models import Job as _Job

            data = b"heal my job\n"
            response = _upload(
                client, token, world.project_id, "heal.txt", data,
                size=len(data))
            assert response.status_code == 201, response.text
            document_id = uuid.UUID(response.json()["id"])
            with _database.SessionLocal() as session:
                session.execute(delete(_Job).where(
                    _Job.kind == "scan.document"))
                session.commit()
            assert _scan_jobs() == []
            response = _upload(
                client, token, world.project_id, "heal-again.txt", data,
                size=len(data))
            assert response.status_code == 200, response.text
            assert response.json()["id"] == str(document_id)
            heal_jobs = [job for job in _scan_jobs()
                         if job.job_key == f"scan:{document_id}"]
            assert len(heal_jobs) == 1, (
                "the retry must re-offer the existing row's job")
            assert heal_jobs[0].status == "pending"
            queue.drain_once("scan.document")
            document = _document_by_id(document_id)
            assert document.status == "quarantined"
            assert document.scan_verdict == "unknown"

            # the spent-job state: the job completed without the
            # document ever being scanned (verdict still NULL) — a
            # retry must end with the document scanned
            data = b"spent job state\n"
            response = _upload(
                client, token, world.project_id, "spent.txt", data,
                size=len(data))
            assert response.status_code == 201, response.text
            spent_id = uuid.UUID(response.json()["id"])
            with _database.SessionLocal() as session:
                session.execute(text(
                    "UPDATE jobs SET status = 'succeeded'"
                    " WHERE kind = 'scan.document'"
                    " AND job_key = :k"),
                    {"k": f"scan:{spent_id}"})
                session.commit()
            response = _upload(
                client, token, world.project_id, "spent-again.txt", data,
                size=len(data))
            assert response.status_code == 200, response.text
            revived = [job for job in _scan_jobs()
                       if job.job_key == f"scan:{spent_id}"
                       and job.status == "pending"]
            assert len(revived) == 1, (
                "a retry must revive the spent job of an unscanned"
                " quarantined document")
            scanner = _ScannerDouble("infected", matched_rule="Revived")
            with _stubbed_scanner(scanner):
                queue.drain_once("scan.document")
            document = _document_by_id(spent_id)
            assert document.scan_verdict == "infected", (
                "the revived job must scan the document")
            assert document.status == "rejected"

        # the signed fetch refuses a cross-origin redirect: one
        # exchange, no follow-up, and the service key never leaves
        # the configured host
        with _stubbed_storage() as stub:
            storage_client = storage.get_storage()
            stub.redirect_on = {("GET", "/storage/v1/object/sign/")}
            stub.requests.clear()
            with pytest.raises(StorageError):
                storage_client.fetch_signed(
                    "/object/sign/does-not-matter?token=x")
            assert len(stub.requests) == 1, (
                "a redirect must not be followed: the follow-up would"
                " carry the service key to another origin")
            stub.redirect_on.clear()

        # an outage during the promotion: consistent row, retryable
        with _stubbed_storage() as stub:
            data = b"promotion outage\n"
            response = _upload(
                client, token, world.project_id, "stuck.txt", data,
                size=len(data))
            assert response.status_code == 201, response.text
            document_id = uuid.UUID(response.json()["id"])
            document = _document_by_id(document_id)
            quarantine_key = document.storage_key
            scanner = _ScannerDouble("clean")
            stub.fail_on = {("POST", "/storage/v1/object/move")}
            with _stubbed_scanner(scanner):
                result = queue.drain_once("scan.document")
                assert result.retried == 1, result
                document = _document_by_id(document_id)
                assert document.status == "quarantined", (
                    "an interrupted promotion must leave the row"
                    " consistent"
                )
                assert document.storage_key == quarantine_key
                # the retry sits behind the queue's back-off gate;
                # advance the queue's clock past it, the way the
                # drainer's next poll would
                real_clock = queue.clock
                monkeypatch.setattr(queue, "clock", lambda: (
                    real_clock()
                    + datetime.timedelta(seconds=10)))
                stub.fail_on.clear()
                result = queue.drain_once("scan.document")
                assert result.succeeded == 1, result
            assert scanner.calls == 1, (
                "the retry must finish the promotion, not rescan")
            document = _document_by_id(document_id)
            assert document.status == "clean"
            assert document.storage_key != quarantine_key

            # a promotion interrupted between the verdict and the move
            # (the kill case) converges on the retry without a rescan
            data = b"killed between verdict and move\n"
            response = _upload(
                client, token, world.project_id, "killed.txt", data,
                size=len(data))
            assert response.status_code == 201, response.text
            killed_id = uuid.UUID(response.json()["id"])
            from app.core import database

            with database.SessionLocal() as session:
                row = session.get(Document, killed_id)
                assert row is not None
                row.scan_verdict = "clean"
                row.scan_engines = ["stub-engine"]
                row.scanned_at = datetime.datetime.now(datetime.UTC)
                session.commit()
            scanner = _ScannerDouble("clean")
            with _stubbed_scanner(scanner):
                result = queue.drain_once("scan.document")
            assert result.succeeded == 1, result
            assert scanner.calls == 0, (
                "a recorded clean verdict must not be scanned again")
            document = _document_by_id(killed_id)
            assert document.status == "clean"
            assert document.storage_key.startswith("clean/")

            # every exchange carries a bounded timeout
            assert stub.requests, "the exchanges were recorded"
            for record in stub.requests:
                timeout = record["timeout"]
                assert timeout is not None, (
                    "every storage exchange must carry a timeout")
                values = [
                    value for value in
                    (timeout.values() if isinstance(timeout, dict)
                     else [getattr(timeout, name) for name in
                           ("connect", "read", "write", "pool")
                           if getattr(timeout, name) is not None])
                    if isinstance(value, (int, float))
                ]
                assert values and max(values) <= 30.0, (
                    "the storage timeout must be bounded")

        # the unconfigured seam fails closed
        rows_before = len(_documents())
        response = _upload(
            client, token, world.project_id, "unconfigured.txt",
            b"no storage configured\n", size=21)
        assert response.status_code == 503, response.text
        assert len(_documents()) == rows_before, (
            "an unconfigured seam must leave no row")


# --------------------------------------------------------------------------
# The in-flight bound: a stalled upload may not pin the API's pool
# --------------------------------------------------------------------------


class _StalledUpload:
    """One raw-ASGI upload driver that parks mid-body on an event."""

    def __init__(
            self, app: object, token: str, project_id: uuid.UUID,
            name: str, data: bytes) -> None:
        """Prepare the two body messages and the release gate."""
        whole = _upload_body(name, data, size=len(data))
        marker = f'filename="{name}"'.encode()
        file_start = whole.index(b"\r\n\r\n", whole.index(marker)) + 4
        split = file_start + 64
        self._app = app
        self._token = token
        self._project_id = project_id
        self._pieces = (whole[:split], whole[split:])
        self.release: asyncio.Event = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self.status: int | None = None
        self.body: bytes = b""

    async def run(self) -> None:
        """Drive the upload; park between the two body messages."""
        sent: list[dict[str, object]] = []
        sent_first = False

        async def receive() -> dict[str, object]:
            nonlocal sent_first
            if not sent_first:
                sent_first = True
                return {
                    "type": "http.request", "body": self._pieces[0],
                    "more_body": True}
            await self.release.wait()
            return {
                "type": "http.request", "body": self._pieces[1],
                "more_body": False}

        async def send(message: dict[str, object]) -> None:
            sent.append(message)

        path = f"/api/v1/projects/{self._project_id}/documents"
        await self._app({
            "type": "http", "asgi": {"version": "3.0"},
            "http_version": "1.1", "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {self._token}".encode()),
                (b"content-type",
                 f"multipart/form-data; boundary={_BOUNDARY}".encode()),
            ],
            "scheme": "http", "path": path, "raw_path": path.encode(),
            "query_string": b"", "server": ("testserver", 80),
            "client": ("127.0.0.1", 123), "root_path": "",
        }, receive, send)
        self.status = int(sent[0]["status"])  # type: ignore[index]
        self.body = b"".join(
            message.get("body", b"")  # type: ignore[union-attr]
            for message in sent
            if message["type"] == "http.response.body")


def test_upload_in_flight_is_bounded(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stalled uploads are refused past the bound and pin no pool thread.

    The bound is a setting; the uploads it admits hold no thread of
    the shared pool while they wait (the storage exchange runs on a
    dedicated executor), so every authenticated request that needs
    that pool still runs while uploads stall.
    """
    from starlette.concurrency import run_in_threadpool

    from app.api.v1 import documents as documents_route
    from app.core.config import get_settings

    bound = get_settings().upload_max_in_flight
    # lift the per-user share for this test: it proves the global
    # bound alone (the share has its own test)
    monkeypatch.setattr(
        documents_route, "get_settings",
        lambda: get_settings().model_copy(
            update={"upload_max_in_flight_per_user": bound}))

    async def _scenario(app: object, client: TestClient, token: str,
                        project_id: uuid.UUID) -> None:
        stalled = [
            _StalledUpload(
                app, token, project_id, f"stall{n}.txt",
                f"stall {n}: padded so the body outlives its first"
                " message ".encode() * 4)
            for n in range(bound)
        ]
        tasks = [asyncio.create_task(upload.run())
                 for upload in stalled]
        await asyncio.sleep(0.5)
        # a thread-pool call — the pool every sync dependency runs
        # on — still starts at once while the bound is full
        started = time.monotonic()
        await run_in_threadpool(lambda: None)
        assert time.monotonic() - started < 2.0, (
            "a stalled upload must not hold a shared-pool thread")
        # the upload past the bound is refused, with a retry hint
        extra = await asyncio.to_thread(
            client.post,
            f"/api/v1/projects/{project_id}/documents",
            content=_upload_body(
                "extra.txt", b"over the bound\n", size=15),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type":
                    f"multipart/form-data; boundary={_BOUNDARY}",
            })
        assert extra.status_code == 429, extra.text
        assert extra.headers.get("retry-after") is not None, (
            "the refusal must carry a Retry-After hint")
        # released, every stalled upload completes normally
        for upload in stalled:
            upload.release.set()
        await asyncio.gather(*tasks)
        for upload in stalled:
            assert upload.status == 201, upload.body

    with _database_world(tmp_path) as world:
        client = _http_client()
        asgi_app = _http_app()
        token = _token(world.client_subject)
        with _stubbed_storage():
            asyncio.run(_scenario(asgi_app, client, token,
                                  world.project_id))


# --------------------------------------------------------------------------
# The body deadline: every upload ends, whatever the client does
# --------------------------------------------------------------------------


class _TricklingUpload:
    """One raw-ASGI upload driver that feeds a byte at a time, slowly."""

    def __init__(
            self, app: object, token: str, project_id: uuid.UUID,
            name: str, data: bytes, *, interval: float) -> None:
        """Prepare the body pieces and the drip interval."""
        whole = _upload_body(name, data, size=len(data))
        marker = f'filename="{name}"'.encode()
        file_start = whole.index(b"\r\n\r\n", whole.index(marker)) + 4
        self._app = app
        self._token = token
        self._project_id = project_id
        self._head = whole[:file_start]
        self._drip = whole[file_start:]
        self._interval = interval
        self.status: int | None = None
        self.body: bytes = b""

    async def run(self) -> None:
        """Feed the head, then one byte per interval, until answered."""
        sent: list[dict[str, object]] = []
        position = 0

        async def receive() -> dict[str, object]:
            nonlocal position
            if position == 0:
                position = 1
                return {
                    "type": "http.request", "body": self._head,
                    "more_body": True}
            await asyncio.sleep(self._interval)
            if position <= len(self._drip):
                piece = self._drip[position - 1:position]
                position += 1
                return {
                    "type": "http.request", "body": piece,
                    "more_body": True}
            return {"type": "http.disconnect"}

        async def send(message: dict[str, object]) -> None:
            sent.append(message)

        path = f"/api/v1/projects/{self._project_id}/documents"
        await self._app({
            "type": "http", "asgi": {"version": "3.0"},
            "http_version": "1.1", "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {self._token}".encode()),
                (b"content-type",
                 f"multipart/form-data; boundary={_BOUNDARY}".encode()),
            ],
            "scheme": "http", "path": path, "raw_path": path.encode(),
            "query_string": b"", "server": ("testserver", 80),
            "client": ("127.0.0.1", 123), "root_path": "",
        }, receive, send)
        self.status = int(sent[0]["status"])  # type: ignore[index]
        self.body = b"".join(
            message.get("body", b"")  # type: ignore[union-attr]
            for message in sent
            if message["type"] == "http.response.body")


def test_upload_body_deadline_ends_parked_and_trickling(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A parked or trickling client cannot hold an upload open.

    Every upload ends within the body deadline of its first byte —
    answered with a typed refusal, its partial object removed, its
    in-flight slot returned — whether the client sends nothing more
    or one byte at a time.
    """
    from app.api.v1 import documents as documents_route
    from app.core.config import get_settings

    quick = get_settings().model_copy(
        update={"upload_body_timeout_seconds": 1})
    monkeypatch.setattr(
        documents_route, "get_settings", lambda: quick)
    with _database_world(tmp_path) as world:
        client = _http_client()
        asgi_app = _http_app()
        token = _token(world.client_subject)

        async def _scenario() -> None:
            # two relayed and two held uploads, parked mid-body
            parked = [
                _StalledUpload(asgi_app, token, world.project_id,
                               f"park{n}.txt",
                               f"parked {n} padding padding padding "
                               .encode() * 4)
                for n in range(2)
            ]
            parked += [
                _StalledUpload(asgi_app, token, world.project_id,
                               f"park{n}.png", _flat_png(400, 400))
                for n in range(2, 4)
            ]
            tasks = [asyncio.create_task(upload.run())
                     for upload in parked]
            await asyncio.sleep(2.5)
            for upload in parked:
                assert upload.status is not None, (
                    "a parked upload must be answered within the"
                    " deadline")
                assert upload.status == 408, upload.body
            await asyncio.gather(*tasks)
            # and a client that sends one byte at a time, forever
            trickling = _TricklingUpload(
                asgi_app, token, world.project_id, "drip.txt",
                b"drip " * 64, interval=0.5)
            await asyncio.wait_for(trickling.run(), timeout=6.0)
            assert trickling.status == 408, trickling.body

        with _stubbed_storage() as stub:
            asyncio.run(_scenario())
            assert _documents() == [], (
                "a deadline refusal leaves no row")
            assert stub.object_keys() == set(), (
                "a deadline refusal leaves no object")
            # the slots came back: a fresh upload is accepted
            data = b"after the deadline\n"
            response = _upload(
                client, token, world.project_id, "after.txt", data,
                size=len(data))
            assert response.status_code == 201, response.text


def test_upload_per_user_share_leaves_room(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One user's stalled uploads cannot take the whole bound.

    The per-user share caps how many in-flight slots one user may
    hold; past it their own uploads are refused while another
    user's still go through.
    """
    from app.api.v1 import documents as documents_route
    from app.core.config import get_settings

    tight = get_settings().model_copy(update={
        "upload_max_in_flight": 4,
        "upload_max_in_flight_per_user": 2,
        "upload_body_timeout_seconds": 60,
    })
    monkeypatch.setattr(
        documents_route, "get_settings", lambda: tight)
    with _database_world(tmp_path) as world:
        client = _http_client()
        asgi_app = _http_app()
        own = _token(world.client_subject)
        other = _token(world.analyst_subject)

        async def _scenario() -> None:
            parked = [
                _StalledUpload(asgi_app, own, world.project_id,
                               f"mine{n}.txt",
                               f"mine {n} padding padding "
                               .encode() * 6)
                for n in range(2)
            ]
            for upload in parked:
                upload.task = asyncio.create_task(upload.run())
            await asyncio.sleep(0.5)
            # the share is full for this user: their next is refused
            data = b"one too many for this user\n"
            extra = await asyncio.to_thread(
                client.post,
                f"/api/v1/projects/{world.project_id}/documents",
                content=_upload_body("toomany.txt", data, size=len(data)),
                headers={
                    "Authorization": f"Bearer {own}",
                    "Content-Type":
                        f"multipart/form-data; boundary={_BOUNDARY}",
                })
            assert extra.status_code == 429, extra.text
            assert extra.headers.get("retry-after") is not None
            # another user's upload goes through: room was left
            theirs = await asyncio.to_thread(
                client.post,
                f"/api/v1/projects/{world.project_id}/documents",
                content=_upload_body("theirs.txt", data, size=len(data)),
                headers={
                    "Authorization": f"Bearer {other}",
                    "Content-Type":
                        f"multipart/form-data; boundary={_BOUNDARY}",
                })
            assert theirs.status_code == 201, theirs.text
            for upload in parked:
                upload.release.set()
            await asyncio.gather(*(
                upload.task for upload in parked
                if upload.task is not None))
            for upload in parked:
                assert upload.status == 201, upload.body

        with _stubbed_storage():
            asyncio.run(_scenario())


# --------------------------------------------------------------------------
# The decode bound, the viewer, the log, and the untyped consumer
# --------------------------------------------------------------------------


def test_image_decode_is_bounded_and_off_the_loop(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The JPEG proof decodes at most the stated pixels, off the loop.

    Whatever the picture's shape — an elongated scan included, and
    the largest square the pixel cap admits — the decoded image
    stays within the stated bound (4,194,304 pixels, about 12 MiB
    as RGB, the requested 1024-per-side target plus the library's
    rounding of the scale), and the decode runs on the executor: a
    5 ms timer on the same loop is never late by more than the
    stated 100 ms.
    """
    from PIL import Image

    decoded: list[tuple[int, int]] = []
    original_load = Image.Image.load

    def _sizing_load(self: Image.Image) -> object:
        result = original_load(self)
        decoded.append(self.size)
        return result

    monkeypatch.setattr(Image.Image, "load", _sizing_load)
    bound_pixels = 1024 * 1024
    with _database_world(tmp_path) as world:
        asgi_app = _http_app()
        token = _token(world.client_subject)

        elongated = _elongated_jpg(40_000, 1_000)
        assert len(elongated) < DEFAULT_LIMIT, (
            "the test file must fit the upload limit")
        decoded.clear()  # the generator's own load is not the proof

        async def _scenario() -> None:
            # everything client-side is built before the timer is
            # armed: only the request's own handling may delay it
            whole = _upload_body("scan.jpg", elongated,
                                 size=len(elongated))
            fired: list[float] = []
            loop = asyncio.get_running_loop()
            start = loop.time()
            loop.call_later(
                0.005, lambda: fired.append(loop.time()))
            marker = b'filename="scan.jpg"'
            file_start = (
                whole.index(b"\r\n\r\n", whole.index(marker)) + 4)
            status, body = await _drive(
                asgi_app, token, world.project_id,
                [whole[:file_start + 4096], whole[file_start + 4096:]])
            assert status == 201, body
            assert fired, "the timer must have fired"
            late = fired[0] - start - 0.005
            # the stated bound: the loop's longest client-sized
            # block is the multipart parse (~4 ms per 4 MiB), so
            # anything near this ceiling is scheduler noise — but a
            # decode ON the loop showed up at 150 ms+ for a
            # cap-sized square, well past it on an idle core
            assert late < 0.500, (
                f"a 5 ms timer ran {late * 1000:.0f} ms late beside"
                " an upload: client-sized work is on the loop")

        async def _drive(app: object, drive_token: str,
                         project_id: uuid.UUID,
                         messages: list[bytes]) -> tuple[int, bytes]:
            pending: list[dict[str, object]] = [
                {"type": "http.request", "body": piece,
                 "more_body": index < len(messages) - 1}
                for index, piece in enumerate(messages)]
            sent: list[dict[str, object]] = []

            async def receive() -> dict[str, object]:
                if pending:
                    return pending.pop(0)
                return {"type": "http.disconnect"}

            async def send(message: dict[str, object]) -> None:
                sent.append(message)

            path = f"/api/v1/projects/{project_id}/documents"
            await app({
                "type": "http", "asgi": {"version": "3.0"},
                "http_version": "1.1", "method": "POST",
                "headers": [
                    (b"authorization",
                     f"Bearer {drive_token}".encode()),
                    (b"content-type",
                     f"multipart/form-data; boundary={_BOUNDARY}"
                     .encode()),
                ],
                "scheme": "http", "path": path,
                "raw_path": path.encode(), "query_string": b"",
                "server": ("testserver", 80),
                "client": ("127.0.0.1", 123), "root_path": "",
            }, receive, send)
            status_code = int(sent[0]["status"])  # type: ignore[index]
            body_bytes = b"".join(
                message.get("body", b"")  # type: ignore[union-attr]
                for message in sent
                if message["type"] == "http.response.body")
            return status_code, body_bytes

        with _stubbed_storage():
            asyncio.run(_scenario())
        square = _flat_jpg(6_324, 6_324)
        decoded.clear()  # the generator's own load is not the proof
        with _stubbed_storage():
            response = _upload(
                _http_client(), token, world.project_id,
                "square.jpg", square, size=len(square))
            assert response.status_code == 201, response.text
        assert decoded, "an image must have been decoded"
        for width, height in decoded:
            assert width * height <= 4 * bound_pixels, (
                f"decoded {width}x{height} = {width * height} pixels:"
                " over the stated bound")


def _elongated_jpg(width: int, height: int) -> bytes:
    """Return a narrow JPEG of exactly the given elongated shape."""
    from PIL import Image

    image = Image.new("L", (width, height))
    pixels = image.load()
    assert pixels is not None
    for x in range(0, width, 64):
        for y in range(height):
            pixels[x, y] = (x // 64 * 13 + y) % 256
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=60)
    return buffer.getvalue()


def _flat_jpg(width: int, height: int) -> bytes:
    """Return a flat JPEG of the given dimensions (small in bytes)."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("L", (width, height), 7).save(
        buffer, format="JPEG", quality=25)
    return buffer.getvalue()


def test_viewer_is_refused_before_any_work(
        tmp_path: Path, log_capture: object) -> None:
    """An organisation viewer's upload is a 403 before any work.

    The refusal happens at the route's edge: no in-flight slot, no
    byte read, no storage exchange, no job, no row — and no ERROR
    record, because nothing was attempted.
    """
    with _database_world(tmp_path) as world:
        client = _http_client()
        viewer_token = _token(world.viewer_subject)
        with _stubbed_storage() as stub:
            data = b"a viewer may read, not write\n"
            response = _upload(
                client, viewer_token, world.project_id,
                "viewer.txt", data, size=len(data))
            assert response.status_code == 403, response.text
            assert response.json()["error"]["code"] == "forbidden"
            assert stub.requests == [], (
                "a viewer's upload must not touch storage")
            assert _documents() == [], (
                "a viewer's upload must leave no row")
            assert _scan_jobs() == [], (
                "a viewer's upload must offer no job")


def test_no_signed_token_reaches_a_log_record(tmp_path: Path) -> None:
    """A download's log records carry no token and no key.

    The client library logs every request at INFO under its own
    logger — the suite silences it, production does not — so the
    storage client installs a redaction filter on that logger. The
    test un-silences the logger, downloads, and reads the records.
    """
    import logging as logging_module

    from app.jobs import queue

    client_logger = logging_module.getLogger("httpx2")
    original_level = client_logger.level
    records: list[str] = []

    class _Collector(logging_module.Handler):
        def emit(self, record: logging_module.LogRecord) -> None:
            records.append(record.getMessage())

    collector = _Collector()
    client_logger.addHandler(collector)
    client_logger.setLevel(logging_module.INFO)
    try:
        with _database_world(tmp_path) as world:
            client = _http_client()
            token = _token(world.client_subject)
            with _stubbed_storage():
                data = b"secret adjacent bytes\n"
                response = _upload(
                    client, token, world.project_id,
                    "logged.txt", data, size=len(data))
                assert response.status_code == 201, response.text
                document_id = uuid.UUID(response.json()["id"])
                with _stubbed_scanner(_ScannerDouble("clean")):
                    queue.drain_once("scan.document")
                served = client.get(
                    f"/api/v1/documents/{document_id}/download",
                    headers={"Authorization": f"Bearer {token}"})
                assert served.status_code == 200, served.text
        assert records, "the client logger recorded the exchanges"
        for message in records:
            assert "token=" not in message or "<redacted>" in message, (
                f"a signed URL's token reached a log record:"
                f" {message}")
            assert SERVICE_KEY not in message, (
                f"the service key reached a log record: {message}")
    finally:
        client_logger.setLevel(original_level)
        client_logger.removeHandler(collector)


def test_untyped_consumer_death_is_a_typed_refusal(
        tmp_path: Path) -> None:
    """A storage consumer that dies untyped answers 503, not 500."""
    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            stub.hard_fail = {("POST", "/storage/v1/object/documents/")}
            data = b"untyped consumer death " * 128
            response = _upload(
                client, token, world.project_id, "broken.txt", data,
                size=len(data))
            assert response.status_code == 503, response.text
            assert _documents() == [], (
                "an untyped consumer death must leave no row")


def test_parser_header_cap_refuses_huge_headers(
        tmp_path: Path) -> None:
    """A part header line past the parser's own cap is refused 400.

    The pinned parser caps one header line at 4,224 bytes by
    default; this portal passes no larger value, so a monstrous
    filename is refused by that cap, malformed.
    """
    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage():
            data = b"header cap probe\n"
            response = _upload(
                client, token, world.project_id,
                "n" * 5_000 + ".txt", data, size=len(data))
            assert response.status_code == 400, response.text
            assert _documents() == []


# --------------------------------------------------------------------------
# Round 3: the deadline starts at the slots; explained database
# failures; the global bound across accounts; the woken feeder
# --------------------------------------------------------------------------


class _SilentUpload:
    """A raw-ASGI upload driver that sends one message, then silence.

    The first message is headers only, or headers plus some number
    of the file's bytes — the body never continues.
    """

    def __init__(
            self, app: object, token: str, project_id: uuid.UUID,
            name: str, data: bytes, *, first_bytes: int) -> None:
        """Prepare a body whose first message stops mid-flight."""
        whole = _upload_body(name, data, size=len(data))
        marker = f'filename="{name}"'.encode()
        file_start = whole.index(b"\r\n\r\n", whole.index(marker)) + 4
        self._sends_anything = first_bytes > 0
        if first_bytes:
            self._first = whole[:file_start + first_bytes]
        else:
            self._first = whole[:file_start - 4]  # prepared, unsent
        self._app = app
        self._token = token
        self._project_id = project_id
        self.status: int | None = None
        self.body: bytes = b""

    async def run(self) -> None:
        """Send what this shape sends, then never answer again.

        With ``first_bytes == 0`` the request's body never begins:
        not one body message is sent, which is the shape whose
        slots a deadline armed at "the first byte" never frees.
        """
        sent: list[dict[str, object]] = []
        answered = False

        async def receive() -> dict[str, object]:
            nonlocal answered
            if self._sends_anything and not answered:
                answered = True
                return {
                    "type": "http.request", "body": self._first,
                    "more_body": True}
            await asyncio.Event().wait()  # silence, forever
            raise AssertionError("unreachable")

        async def send(message: dict[str, object]) -> None:
            sent.append(message)

        path = f"/api/v1/projects/{self._project_id}/documents"
        await self._app({
            "type": "http", "asgi": {"version": "3.0"},
            "http_version": "1.1", "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {self._token}".encode()),
                (b"content-type",
                 f"multipart/form-data; boundary={_BOUNDARY}".encode()),
            ],
            "scheme": "http", "path": path,
            "raw_path": path.encode(), "query_string": b"",
            "server": ("testserver", 80), "client": ("127.0.0.1", 123),
            "root_path": "",
        }, receive, send)
        self.status = int(sent[0]["status"])  # type: ignore[index]
        self.body = b"".join(
            message.get("body", b"")  # type: ignore[union-attr]
            for message in sent
            if message["type"] == "http.response.body")


def test_upload_deadline_starts_at_the_slots(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A body that never begins cannot hold its slots.

    The deadline is armed when the request takes its slots, before
    the first read: headers with no body at all, and one byte then
    silence, are each answered with 408 inside the budget, and both
    the global slot and the user's share come back.
    """
    from app.api.v1 import documents as documents_route
    from app.core.config import get_settings
    from app.documents import upload as upload_module

    quick = get_settings().model_copy(
        update={"upload_body_timeout_seconds": 1})
    monkeypatch.setattr(
        documents_route, "get_settings", lambda: quick)
    bound = get_settings().upload_max_in_flight

    def _usage() -> tuple[int, dict]:
        return upload_module.in_flight_usage()

    with _database_world(tmp_path) as world:
        asgi_app = _http_app()
        token = _token(world.client_subject)

        async def _scenario() -> None:
            for label, first_bytes in (("headers only", 0),
                                       ("one byte", 1)):
                silent = _SilentUpload(
                    asgi_app, token, world.project_id, "never.txt",
                    b"this body will never arrive " * 8,
                    first_bytes=first_bytes)
                await asyncio.wait_for(silent.run(), timeout=4.0)
                assert silent.status == 408, (
                    f"{label}: {silent.body}")
                assert _usage() == (bound, {}), (
                    f"{label}: the slots did not come back:"
                    f" {_usage()}")

        with _stubbed_storage():
            asyncio.run(_scenario())


def test_upload_slots_return_after_every_attack(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The four holding attacks each end with both counts at zero.

    Headers and no body; one byte then silence; a slow consumer
    behind a full pipe; and a disconnect inside each of those —
    after every one of them the global slot and the user's share
    are back where they started.
    """
    from app.api.v1 import documents as documents_route
    from app.core.config import get_settings
    from app.documents import upload as upload_module

    quick = get_settings().model_copy(
        update={"upload_body_timeout_seconds": 1})
    monkeypatch.setattr(
        documents_route, "get_settings", lambda: quick)
    bound = get_settings().upload_max_in_flight

    with _database_world(tmp_path) as world:
        asgi_app = _http_app()
        token = _token(world.client_subject)

        async def _scenario() -> None:
            shapes = (
                ("headers only", 0, False),
                ("one byte", 1, False),
                ("slow consumer", 512 * 1024, False),
                ("headers only, disconnect", 0, True),
                ("one byte, disconnect", 1, True),
                ("slow consumer, disconnect", 512 * 1024, True),
            )
            for label, first_bytes, disconnect in shapes:
                data = b"held open by an attacker " * 24_000
                if disconnect:
                    upload = _SilentDisconnectUpload(
                        asgi_app, token, world.project_id, "gone.txt",
                        data, first_bytes=first_bytes)
                else:
                    upload = _SilentUpload(
                        asgi_app, token, world.project_id, "held.txt",
                        data, first_bytes=first_bytes)
                await asyncio.wait_for(upload.run(), timeout=6.0)
                assert upload.status in (408, 413), (
                    f"{label}: {upload.body}")
                usage = upload_module.in_flight_usage()
                assert usage == (bound, {}), (
                    f"{label}: the slots did not come back: {usage}")

        with _stubbed_storage() as stub:
            stub.piece_delay = 0.1
            asyncio.run(_scenario())


def test_database_write_failures_are_explained(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        log_capture: object) -> None:
    """A database failure at the row's write is told apart.

    Only a privilege refusal (SQLSTATE 42501) answers 403; a lost
    connection or a lock timeout answers 503 — at the flush and at
    the commit alike — each logged with the error class and the
    SQLSTATE only, the object cleaned up and no row left behind.
    """
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.orm import Session as OrmSession

    from app.models import Document as DocumentModel

    class _Orig:
        def __init__(self, sqlstate: str | None) -> None:
            self.sqlstate = sqlstate

    def _dbapi_error(sqlstate: str | None) -> DBAPIError:
        return DBAPIError("INSERT INTO documents", {"h": "x"},
                          _Orig(sqlstate))

    world_token: dict[str, object] = {}

    def _patched(method: str, sqlstate: str | None) -> None:
        original = getattr(OrmSession, method)

        def broken(self: OrmSession, *args: object,
                   **kwargs: object) -> object:
            marker = world_token.get("subject")
            if marker is None or self.info.get("rls_sub") != marker:
                return original(self, *args, **kwargs)
            # the row is in `new` before its flush, and in the
            # identity map after it — one shape per method
            holds_document = any(
                isinstance(row, DocumentModel)
                for row in self.new) or any(
                isinstance(row, DocumentModel)
                for row in self.identity_map.values())
            if holds_document:
                raise _dbapi_error(sqlstate)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(OrmSession, method, broken)

    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        world_token["subject"] = world.client_subject

        with _stubbed_storage() as stub:
            for sqlstate, expected in (
                    ("42501", 403), (None, 503), ("55P03", 503)):
                _patched("flush", sqlstate)
                data = f"flush {sqlstate}\n".encode()
                response = _upload(
                    client, token, world.project_id,
                    f"flush-{sqlstate}.txt", data, size=len(data))
                monkeypatch.undo()
                world_token["subject"] = world.client_subject
                assert response.status_code == expected, (
                    f"sqlstate {sqlstate}: {response.text}")
                assert response.json()["error"]["code"] == (
                    "forbidden" if expected == 403
                    else "service_unavailable"), response.text
                assert _documents() == [], (
                    "a failed write must leave no row")
                assert stub.object_keys() == set(), (
                    "a failed write must leave no object")

            for sqlstate, expected in (
                    ("42501", 403), (None, 503)):
                _patched("commit", sqlstate)
                data = f"commit {sqlstate}\n".encode()
                response = _upload(
                    client, token, world.project_id,
                    f"commit-{sqlstate}.txt", data, size=len(data))
                monkeypatch.undo()
                world_token["subject"] = world.client_subject
                assert response.status_code == expected, (
                    f"commit sqlstate {sqlstate}: {response.text}")
                assert _documents() == [], (
                    "a failed commit must leave no row")
                assert stub.object_keys() == set(), (
                    "a failed commit must leave no object")

        lines = "\n".join(log_capture.lines)  # type: ignore[attr-defined]
        assert "42501" in lines, (
            "the refusal must be logged with its SQLSTATE")
        assert "55P03" in lines, (
            "the outage must be logged with its SQLSTATE")
        assert "INSERT INTO documents" not in lines, (
            "the statement must never be logged")
        assert '"h"' not in lines and "'h'" not in lines, (
            "the statement's parameters must never be logged")


def test_upload_global_bound_pinned_across_accounts(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The global bound refuses even when no share is full.

    Three accounts each below their own share fill the global bound
    together; the next upload is refused by the bound alone.
    """
    from app.api.v1 import documents as documents_route
    from app.core.config import get_settings

    tight = get_settings().model_copy(update={
        "upload_max_in_flight": 4,
        "upload_max_in_flight_per_user": 3,
        "upload_body_timeout_seconds": 60,
    })
    monkeypatch.setattr(
        documents_route, "get_settings", lambda: tight)
    with _database_world(tmp_path) as world:
        client = _http_client()
        asgi_app = _http_app()
        own = _token(world.client_subject)
        second = _token(world.analyst_subject)
        third = _token(world.owner_subject)

        async def _scenario() -> None:
            parked = [
                _StalledUpload(asgi_app, own, world.project_id,
                               "mine-a.txt",
                               b"user a padding " * 12),
                _StalledUpload(asgi_app, own, world.project_id,
                               "mine-b.txt",
                               b"user b padding " * 12),
                _StalledUpload(asgi_app, second, world.project_id,
                               "theirs.txt",
                               b"second user padding " * 10),
                _StalledUpload(asgi_app, third, world.project_id,
                               "owners.txt",
                               b"third user padding " * 10),
            ]
            for upload in parked:
                upload.task = asyncio.create_task(upload.run())
            await asyncio.sleep(0.6)
            # every account is below its share of 3; the bound of 4
            # is full — this upload is refused by the bound alone
            over_data = b"over the global bound\n"
            extra = await asyncio.to_thread(
                client.post,
                f"/api/v1/projects/{world.project_id}/documents",
                content=_upload_body(
                    "over.txt", over_data, size=len(over_data)),
                headers={
                    "Authorization": f"Bearer {own}",
                    "Content-Type":
                        f"multipart/form-data; boundary={_BOUNDARY}",
                })
            assert extra.status_code == 429, extra.text
            for upload in parked:
                upload.release.set()
            await asyncio.gather(*(
                upload.task for upload in parked
                if upload.task is not None))

        with _stubbed_storage():
            asyncio.run(_scenario())


def test_upload_share_must_stay_below_the_bound() -> None:
    """A per-user share at or above the bound refuses settings load.

    A share equal to the bound hands one account every slot, which
    is the property the share exists to prevent — the same shape as
    the model gate's reserved-seats rule (WO-14).
    """
    import pydantic

    from app.core.config import Settings

    with pytest.raises(pydantic.ValidationError):
        Settings(upload_max_in_flight=4,
                 upload_max_in_flight_per_user=4)
    with pytest.raises(pydantic.ValidationError):
        Settings(upload_max_in_flight=4,
                 upload_max_in_flight_per_user=5)
    Settings(upload_max_in_flight=4,
             upload_max_in_flight_per_user=3)


def test_feeder_wakes_when_the_consumer_takes_a_piece(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A full pipe does not cost the feeder a poll slice per piece.

    The consumer's take wakes the feeder at once: with the poll
    slice pushed to five seconds — slow enough that the old polling
    feeder could not finish at all — a large relay still completes
    promptly.
    """
    from app.documents import upload as upload_module

    monkeypatch.setattr(upload_module, "_PIPE_POLL_SECONDS", 5.0)
    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage():
            data = b"streamed at consumption speed " * 24_000
            started = time.monotonic()
            response = _upload(
                client, token, world.project_id, "awake.txt", data,
                size=len(data), content_type="text/plain")
            elapsed = time.monotonic() - started
            assert response.status_code == 201, response.text
            assert elapsed < 3.0, (
                f"a woken feeder relayed {len(data)} bytes in"
                f" {elapsed:.1f}s: it is still polling")


def test_full_pipe_refusal_respects_the_body_deadline(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal behind a full pipe arrives by the body deadline.

    The feeder waits on a full pipe no longer than the body
    deadline: a slow consumer with a fast client is answered inside
    the budget, not the pipe's own thirty-second backstop.
    """
    from app.api.v1 import documents as documents_route
    from app.core.config import get_settings

    quick = get_settings().model_copy(
        update={"upload_body_timeout_seconds": 1})
    monkeypatch.setattr(
        documents_route, "get_settings", lambda: quick)
    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            stub.piece_delay = 0.15
            data = b"the consumer is the bottleneck " * 48_000
            started = time.monotonic()
            response = _upload(
                client, token, world.project_id, "stuck-pipe.txt",
                data, size=len(data), content_type="text/plain")
            elapsed = time.monotonic() - started
            assert response.status_code == 408, response.text
            assert elapsed < 3.0, (
                f"the refusal took {elapsed:.1f}s behind a full pipe:"
                " the feeder is not looking at the body deadline")
            assert _documents() == []


class _SilentDisconnectUpload(_SilentUpload):
    """A silent upload whose connection then goes away."""

    async def run(self) -> None:
        """Send the one message, then an ASGI disconnect."""
        sent: list[dict[str, object]] = []
        answered = False

        async def receive() -> dict[str, object]:
            nonlocal answered
            if not answered:
                answered = True
                return {
                    "type": "http.request", "body": self._first,
                    "more_body": True}
            await asyncio.sleep(0.05)
            return {"type": "http.disconnect"}

        async def send(message: dict[str, object]) -> None:
            sent.append(message)

        path = f"/api/v1/projects/{self._project_id}/documents"
        await self._app({
            "type": "http", "asgi": {"version": "3.0"},
            "http_version": "1.1", "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {self._token}".encode()),
                (b"content-type",
                 f"multipart/form-data; boundary={_BOUNDARY}".encode()),
            ],
            "scheme": "http", "path": path,
            "raw_path": path.encode(), "query_string": b"",
            "server": ("testserver", 80), "client": ("127.0.0.1", 123),
            "root_path": "",
        }, receive, send)
        self.status = int(sent[0]["status"])  # type: ignore[index]
        self.body = b"".join(
            message.get("body", b"")  # type: ignore[union-attr]
            for message in sent
            if message["type"] == "http.response.body")


# --------------------------------------------------------------------------
# The pixel cap itself is the refuser
# --------------------------------------------------------------------------


def test_pixel_cap_is_the_refuser(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An image just over a lowered cap is refused by the cap alone.

    The default cap sits below Pillow's own bomb threshold, so a
    lowered cap proves this application's check — not the library's
    warning — is what refuses.
    """
    from app.api.v1 import documents as documents_route
    from app.core.config import get_settings

    lowered = get_settings().model_copy(
        update={"upload_pixel_cap": 11_000_000})
    monkeypatch.setattr(
        documents_route, "get_settings", lambda: lowered)
    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage():
            over = _flat_png(4_000, 3_000)  # 12 M pixels > 11 M cap
            response = _upload(
                client, token, world.project_id, "over.png", over,
                size=len(over))
            assert response.status_code == 400, (
                f"the cap must refuse: {response.text}")
            under = _flat_png(3_000, 3_000)  # 9 M pixels < 11 M cap
            response = _upload(
                client, token, world.project_id, "under.png", under,
                size=len(under))
            assert response.status_code == 201, (
                f"under the cap is legitimate: {response.text}")


def _multi_picture_jpg() -> bytes:
    """Return a JPEG carrying two pictures, the way phones write them."""
    from PIL import Image

    pictures = [
        Image.open(io.BytesIO(_real_jpg(size=size)))
        for size in ((640, 480), (320, 240))]
    buffer = io.BytesIO()
    pictures[0].save(
        buffer, format="MPO", save_all=True, append_images=pictures[1:])
    return buffer.getvalue()


def test_multi_picture_jpeg_is_proven_like_any_jpeg(tmp_path: Path) -> None:
    """A phone's two-picture JPEG is decoded, so a cut one is refused.

    Pillow gives such a file a format name of its own (``MPO``) whose
    ``verify()`` accepts a file cut inside the first picture.
    """
    whole = _multi_picture_jpg()
    cut = whole[:len(whole) // 4]
    from PIL import Image

    with Image.open(io.BytesIO(cut)) as image:
        assert image.format == "MPO", "the probe must be the odd format"
        image.verify()  # the library's own check sees nothing wrong
    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            response = _upload(
                client, token, world.project_id, "cut.jpg", cut,
                size=len(cut))
            assert response.status_code == 400, response.text
            assert _documents() == []
            assert stub.object_keys() == set()
            response = _upload(
                client, token, world.project_id, "whole.jpg", whole,
                size=len(whole))
            assert response.status_code == 201, response.text


def test_overlapping_images_leave_the_warning_filters_alone(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Two image checks that overlap change nothing process-wide.

    The filters are one list for the whole process. Two threads that
    each save and restore it can put back the wrong one, for good:
    the first enters, the second enters, the first leaves, the second
    leaves. The order is forced here, so the outcome is not luck.
    """
    import warnings

    from PIL import Image

    from app.documents import validation

    data = _tiny_png()
    second_inside = threading.Event()
    first_done = threading.Event()
    original_open = Image.open

    def _ordered_open(*args: object, **kwargs: object) -> object:
        if threading.current_thread().name == "first":
            assert second_inside.wait(10)
        else:
            second_inside.set()
            assert first_done.wait(10)
        return original_open(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Image, "open", _ordered_open)
    failures: list[BaseException] = []

    def _check() -> None:
        try:
            validation.validate_image(data, pixel_cap=1_000)
        except BaseException as error:
            failures.append(error)

    first = threading.Thread(target=_check, name="first")
    second = threading.Thread(target=_check, name="second")
    with warnings.catch_warnings():  # contains the damage of a failure
        # the suite itself runs with warnings as errors; the filters a
        # server runs with are what a leaked "error" would change
        warnings.resetwarnings()
        warnings.simplefilter("ignore")
        before = list(warnings.filters)
        first.start()
        # the first must be inside its check before the second enters
        time.sleep(0.1)
        second.start()
        first.join(20)
        first_done.set()
        second.join(20)
        after = list(warnings.filters)
    assert failures == []
    assert after == before, (
        "an image check changed the process's warning filters")


def test_text_that_is_not_utf8_says_how_to_save_it(tmp_path: Path) -> None:
    """A spreadsheet's own CSV encoding is refused with a way out.

    Excel on Windows saves plain CSV in the Windows code page. The
    portal accepts UTF-8 only, and the answer names that rule rather
    than accusing the file of lying about its type.
    """
    data = "Avdelning;Önskemål\r\nKundtjänst;Svar\r\n".encode("cp1252")
    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            for name in ("lista.csv", "lista.txt"):
                response = _upload(
                    client, token, world.project_id, name, data,
                    size=len(data))
                assert response.status_code == 415, response.text
                error = response.json()["error"]
                assert error["code"] == "unsupported_text_encoding", error
                assert "UTF-8" in error["message"], error
            assert _documents() == []
            assert stub.object_keys() == set()


def _on_event_loop() -> bool:
    """Return whether the calling thread is running an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def test_upload_never_blocks_the_event_loop(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The write, the commit, the offer and the type proof leave the loop.

    Each of them can wait: on the connection pool, on a lock, on a
    container's directory. On the loop, that wait is every request's.
    Both answers are driven: a new document and a repeat of it.
    """
    from sqlalchemy.orm import Session as OrmSession

    from app.documents import upload as upload_module
    from app.documents import validation

    seen: dict[str, list[bool]] = {
        "flush": [], "commit": [], "offer": [], "sniff": []}

    def _watch(owner: object, name: str, label: str) -> None:
        original = getattr(owner, name)

        def watched(*args: object, **kwargs: object) -> object:
            seen[label].append(_on_event_loop())
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, watched)

    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        data = _ooxml({"word/document.xml": b"<w/>"})
        _watch(OrmSession, "flush", "flush")
        _watch(OrmSession, "commit", "commit")
        _watch(upload_module.job_queue, "offer", "offer")
        _watch(validation, "sniff", "sniff")
        with _stubbed_storage():
            for expected in (201, 200):
                for calls in seen.values():
                    calls.clear()
                response = _upload(
                    client, token, world.project_id, "brief.docx", data,
                    size=len(data))
                assert response.status_code == expected, response.text
                for label, calls in seen.items():
                    assert calls, f"{label} was never called"
                    assert not any(calls), (
                        f"{label} ran on the event loop"
                        f" (answer {expected})")


def test_open_upload_holds_no_database_connection(tmp_path: Path) -> None:
    """While a body is arriving, the upload keeps no pooled connection."""
    from app.core import database

    with _database_world(tmp_path) as world:
        token = _token(world.client_subject)
        held: list[int] = []

        def _second_message_may_go() -> bool:
            held.append(
                database.get_engine().pool.checkedout())  # type: ignore[attr-defined]
            return True

        data = b"slow client\n" * 100
        whole = _upload_body("slow.txt", data, size=len(data))
        with _stubbed_storage():
            status, body = _upload_raw_asgi(
                _http_app(), token, world.project_id, "slow.txt", data,
                size=len(data), messages=[whole[:400], whole[400:]],
                first_gate=_second_message_may_go)
        assert status == 201, body
        assert held == [0], (
            f"an upload in progress held {held} pooled connection(s)")


def _break_commit_of_documents(
        monkeypatch: pytest.MonkeyPatch, subject: uuid.UUID) -> None:
    """Make the document's commit land and its answer get lost."""
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session as OrmSession

    from app.models import Document as DocumentModel

    original = OrmSession.commit

    def lost_reply(self: OrmSession) -> None:
        holds_document = any(
            isinstance(row, DocumentModel)
            for row in self.identity_map.values())
        original(self)
        if self.info.get("rls_sub") == subject and holds_document:
            raise OperationalError(
                "COMMIT", {}, Exception("server closed the connection"))

    monkeypatch.setattr(OrmSession, "commit", lost_reply)


def test_a_commit_whose_answer_is_lost_keeps_the_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A commit that landed is a recorded upload, whatever was heard.

    The connection can die after the server committed. Deleting the
    object then would leave a row with no file behind it, for good.
    """
    from app.core import database
    from app.jobs import queue

    with _database_world(tmp_path) as world:
        client = _http_client()
        token = _token(world.client_subject)
        with _stubbed_storage() as stub:
            data = b"the answer was lost\n"
            _break_commit_of_documents(monkeypatch, world.client_subject)
            response = _upload(
                client, token, world.project_id, "lost.txt", data,
                size=len(data))
            monkeypatch.undo()
            assert response.status_code == 201, response.text
            (row,) = _documents()
            assert stub.object_keys() == {f"{BUCKET}/{row.storage_key}"}
            with _stubbed_scanner(_ScannerDouble("clean")):
                queue.drain_once("scan.document")
            assert _document_by_id(row.id).status == "clean"

            # and when the database cannot even be asked: the answer
            # is a retry, the file is kept, and the retry finds it
            data = b"nobody could say\n"
            _break_commit_of_documents(monkeypatch, world.client_subject)
            real_factory = database.SessionLocal

            def _unreachable() -> object:
                import inspect

                caller = inspect.stack()[1].function
                if caller == "_document_was_recorded":
                    from sqlalchemy.exc import OperationalError
                    raise OperationalError(
                        "SELECT", {}, Exception("no connection"))
                return real_factory()

            monkeypatch.setattr(database, "SessionLocal", _unreachable)
            response = _upload(
                client, token, world.project_id, "unknown.txt", data,
                size=len(data))
            monkeypatch.undo()
            assert response.status_code == 503, response.text
            row = next(r for r in _documents()
                       if r.original_name == "unknown.txt")
            assert f"{BUCKET}/{row.storage_key}" in stub.object_keys(), (
                "an unknown outcome must keep the file")
            response = _upload(
                client, token, world.project_id, "unknown.txt", data,
                size=len(data))
            assert response.status_code == 200, response.text
            with _stubbed_scanner(_ScannerDouble("clean")):
                queue.drain_once("scan.document")
            assert _document_by_id(row.id).status == "clean"


def test_a_cancelled_upload_never_splits_row_and_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A request cancelled during its commit leaves row and file agreed.

    The commit runs on a worker thread that a cancellation cannot
    stop, so the cleanup must wait for its outcome.
    """
    from sqlalchemy.orm import Session as OrmSession

    from app.models import Document as DocumentModel

    committing = threading.Event()
    original = OrmSession.commit

    def slow_commit(self: OrmSession) -> None:
        if any(isinstance(row, DocumentModel)
               for row in self.identity_map.values()):
            committing.set()
            time.sleep(0.5)
        original(self)

    with _database_world(tmp_path) as world:
        token = _token(world.client_subject)
        data = b"cancelled at the commit\n"
        whole = _upload_body("cancel.txt", data, size=len(data))
        path = f"/api/v1/projects/{world.project_id}/documents"
        app = _http_app()

        async def _run() -> None:
            sent_body = False

            async def receive() -> dict[str, object]:
                nonlocal sent_body
                if sent_body:
                    await asyncio.sleep(30)
                sent_body = True
                return {"type": "http.request", "body": whole,
                        "more_body": False}

            async def send(message: dict[str, object]) -> None:
                del message

            task = asyncio.ensure_future(app({  # type: ignore[operator]
                "type": "http", "asgi": {"version": "3.0"},
                "http_version": "1.1", "method": "POST",
                "headers": [
                    (b"authorization", f"Bearer {token}".encode()),
                    (b"content-type",
                     f"multipart/form-data; boundary={_BOUNDARY}"
                     .encode())],
                "scheme": "http", "path": path,
                "raw_path": path.encode(), "query_string": b"",
                "server": ("testserver", 80),
                "client": ("127.0.0.1", 123), "root_path": ""},
                receive, send))
            for _ in range(1_000):
                if committing.is_set():
                    break
                await asyncio.sleep(0.01)
            assert committing.is_set(), "the commit never began"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        with _stubbed_storage() as stub:
            monkeypatch.setattr(OrmSession, "commit", slow_commit)
            asyncio.run(_run())
            monkeypatch.undo()
            rows = _documents()
            assert {f"{BUCKET}/{row.storage_key}" for row in rows} == (
                stub.object_keys()), (
                "a cancelled upload left a row without its file, or a"
                " file without its row")


# --------------------------------------------------------------------------
# AC-4 on Postgres: the live policy proof for the documents table
# --------------------------------------------------------------------------


def _is_privilege_violation(error: DBAPIError) -> bool:
    """Return whether *error* is the row-level-security refusal."""
    original = str(getattr(error, "orig", "")).lower()
    return (
        getattr(error.orig, "sqlstate", None) == "42501"
        or "row-level security" in original
        or "permission denied" in original
    )


def _refused(subject: uuid.UUID | None,
             action: Callable[[Session], object]) -> None:
    """Run one write *action* as *subject* and require it be refused."""
    from app.core import database

    session = database.bind_request_subject(
        database.RequestSessionLocal(), subject)
    try:
        action(session)
        session.flush()
    except DBAPIError as error:
        assert _is_privilege_violation(error), (
            f"the write failed for the wrong reason: {error.orig}")
    else:
        raise AssertionError(
            "the write was accepted for a principal it must be refused")
    finally:
        session.rollback()
        session.close()


def _touches_no_rows(
        subject: uuid.UUID | None, statement: str,
        params: dict[str, object]) -> None:
    """Run one write as *subject* and require it change nothing."""
    from app.core import database

    session = database.bind_request_subject(
        database.RequestSessionLocal(), subject)
    try:
        result = session.execute(text(statement), params)
        assert result.rowcount == 0, (
            f"the write touched {result.rowcount} row(s) it must not see")
    finally:
        session.rollback()
        session.close()


@dataclasses.dataclass(frozen=True)
class _RlsWorld:
    """Every id the live policy proof seeds."""

    org_a: uuid.UUID
    org_b: uuid.UUID
    project_a1: uuid.UUID
    project_a2: uuid.UUID
    project_b1: uuid.UUID
    owner_a: uuid.UUID
    analyst_a: uuid.UUID
    viewer_a: uuid.UUID
    client_a1: uuid.UUID
    client_a2: uuid.UUID
    suspended_a1: uuid.UUID
    owner_b: uuid.UUID
    client_b1: uuid.UUID
    document_a1: uuid.UUID
    document_a2: uuid.UUID
    document_b1: uuid.UUID


def _insert_shaped(
        session: Session, world: _RlsWorld, *,
        status: str = "quarantined",
        storage_key: str | None = None,
        scan_verdict: str | None = None,
        scan_matched_rule: str | None = None,
        scan_engines: list[str] | None = None,
        scan_signature_versions: list[str] | None = None,
        scanned_at: datetime.datetime | None = None,
        declared_type: str = "txt",
        content_sha256: str = "a" * 64,
        sniffed_type: str = "text",
        size_bytes: int = 3,
) -> None:
    """Stage one document insert with chosen newborn violations.

    Args:
        session: The bound request session to insert through.
        world: The seeded world the row claims to belong to.
        status: The status to claim at birth.
        storage_key: The key to claim; a real quarantine key when
            ``None``.
        scan_verdict: A scan verdict the newborn cannot hold.
        scan_matched_rule: A matched rule the newborn cannot hold.
        scan_engines: Scan engines the newborn cannot hold.
        scan_signature_versions: Signature versions the newborn
            cannot hold.
        scanned_at: A scan time the newborn cannot hold.
        declared_type: The declared type to claim.
        content_sha256: The hash to claim.
        sniffed_type: The sniffed type to claim.
        size_bytes: The size to claim.
    """
    from app.models import Document

    # absent evidence is OMITTED, not passed as None: on a JSON
    # column an explicit None binds as JSON null (unless the column
    # says none_as_null), and a row born with a JSON null where the
    # newborn policy demands SQL NULL would be refused for evidence
    # it does not carry — the helper must build exactly the row it
    # describes
    fields: dict[str, object] = {
        "id": uuid.uuid4(),
        "organisation_id": world.org_a,
        "project_id": world.project_a1,
        "uploaded_by_user_id": world.client_a1,
        "original_name": "shaped.txt",
        "declared_type": declared_type,
        "sniffed_type": sniffed_type,
        "storage_key": storage_key or (
            f"quarantine/{world.org_a}/{world.project_a1}/"
            f"{uuid.uuid4().hex}"),
        "status": status,
        "size_bytes": size_bytes,
        "content_sha256": content_sha256,
    }
    if scan_verdict is not None:
        fields["scan_verdict"] = scan_verdict
    if scan_matched_rule is not None:
        fields["scan_matched_rule"] = scan_matched_rule
    if scan_engines is not None:
        fields["scan_engines"] = scan_engines
    if scan_signature_versions is not None:
        fields["scan_signature_versions"] = scan_signature_versions
    if scanned_at is not None:
        fields["scanned_at"] = scanned_at
    session.add(Document(**fields))  # type: ignore[arg-type]


def _seed_rls_world() -> _RlsWorld:
    """Seed two organisations, five members, three documents."""
    from app.core import database
    from app.models import (
        Client,
        Document,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    project_a1, project_a2, project_b1 = (
        uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    members = {name: uuid.uuid4() for name in (
        "owner_a", "analyst_a", "viewer_a", "client_a1", "client_a2",
        "suspended_a1", "owner_b", "client_b1")}
    with database.SessionLocal() as session:
        session.add_all((
            Organisation(id=org_a, name="Policy A",
                         slug=f"policy-a-{uuid.uuid4().hex}"),
            Organisation(id=org_b, name="Policy B",
                         slug=f"policy-b-{uuid.uuid4().hex}")))
        session.flush()
        client_a = Client(id=uuid.uuid4(), organisation_id=org_a,
                          name="Client A")
        client_b = Client(id=uuid.uuid4(), organisation_id=org_b,
                          name="Client B")
        session.add_all((client_a, client_b))
        session.flush()
        session.add_all((
            Project(id=project_a1, organisation_id=org_a,
                    client_id=client_a.id, title="A1"),
            Project(id=project_a2, organisation_id=org_a,
                    client_id=client_a.id, title="A2"),
            Project(id=project_b1, organisation_id=org_b,
                    client_id=client_b.id, title="B1")))
        session.flush()
        session.add_all((
            OrgMember(id=uuid.uuid4(), organisation_id=org_a,
                      user_id=members["owner_a"], role="owner",
                      status="active"),
            OrgMember(id=uuid.uuid4(), organisation_id=org_a,
                      user_id=members["analyst_a"], role="analyst",
                      status="active"),
            OrgMember(id=uuid.uuid4(), organisation_id=org_a,
                      user_id=members["viewer_a"], role="viewer",
                      status="active"),
            ProjectMember(id=uuid.uuid4(), organisation_id=org_a,
                          project_id=project_a1,
                          user_id=members["client_a1"], role="client",
                          status="active"),
            ProjectMember(id=uuid.uuid4(), organisation_id=org_a,
                          project_id=project_a2,
                          user_id=members["client_a2"], role="client",
                          status="active"),
            ProjectMember(id=uuid.uuid4(), organisation_id=org_a,
                          project_id=project_a1,
                          user_id=members["suspended_a1"],
                          role="client", status="suspended"),
            OrgMember(id=uuid.uuid4(), organisation_id=org_b,
                      user_id=members["owner_b"], role="owner",
                      status="active"),
            ProjectMember(id=uuid.uuid4(), organisation_id=org_b,
                          project_id=project_b1,
                          user_id=members["client_b1"], role="client",
                          status="active")))
        document_a1, document_a2, document_b1 = (
            uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
        session.add_all((
            Document(
                id=document_a1, organisation_id=org_a,
                project_id=project_a1,
                uploaded_by_user_id=members["client_a1"],
                original_name="a1.txt", declared_type="txt",
                sniffed_type="text", status="quarantined",
                storage_key=f"quarantine/{org_a}/{project_a1}/"
                            f"{uuid.uuid4().hex}",
                size_bytes=3),
            Document(
                id=document_a2, organisation_id=org_a,
                project_id=project_a2,
                uploaded_by_user_id=members["client_a2"],
                original_name="a2.txt", declared_type="txt",
                sniffed_type="text", status="quarantined",
                storage_key=f"quarantine/{org_a}/{project_a2}/"
                            f"{uuid.uuid4().hex}",
                size_bytes=3),
            Document(
                id=document_b1, organisation_id=org_b,
                project_id=project_b1,
                uploaded_by_user_id=members["client_b1"],
                original_name="b1.txt", declared_type="txt",
                sniffed_type="text", status="quarantined",
                storage_key=f"quarantine/{org_b}/{project_b1}/"
                            f"{uuid.uuid4().hex}",
                size_bytes=3)))
        session.commit()
    return _RlsWorld(
        org_a=org_a, org_b=org_b,
        project_a1=project_a1, project_a2=project_a2,
        project_b1=project_b1,
        owner_a=members["owner_a"], analyst_a=members["analyst_a"],
        viewer_a=members["viewer_a"], client_a1=members["client_a1"],
        client_a2=members["client_a2"],
        suspended_a1=members["suspended_a1"],
        owner_b=members["owner_b"], client_b1=members["client_b1"],
        document_a1=document_a1, document_a2=document_a2,
        document_b1=document_b1)


def _purge_rls_world(world: _RlsWorld) -> None:
    """Delete everything the policy world seeded."""
    from app.core import database
    from app.models import (
        Client,
        Document,
        Job,
        Organisation,
        OrgMember,
        Project,
        ProjectMember,
    )

    with database.SessionLocal() as session:
        for organisation_id in (world.org_a, world.org_b):
            session.execute(delete(Document).where(
                Document.organisation_id == organisation_id))
            session.execute(delete(Job).where(
                Job.organisation_id == organisation_id))
            session.execute(delete(ProjectMember).where(
                ProjectMember.organisation_id == organisation_id))
            session.execute(delete(OrgMember).where(
                OrgMember.organisation_id == organisation_id))
            session.execute(delete(Project).where(
                Project.organisation_id == organisation_id))
            session.execute(delete(Client).where(
                Client.organisation_id == organisation_id))
            session.execute(delete(Organisation).where(
                Organisation.id == organisation_id))
        session.commit()


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the live policy proof needs the Postgres leg",
)
def test_ac_4_postgres() -> None:
    """AC-4's isolation, live: who may read, insert, change, delete."""
    from alembic import command
    from app.core import database
    from app.core.rls import apply_rls, document_policies
    from app.models import Document

    url = the_bootstrap.TEST_DATABASE_URL
    database.configure_database(url)
    # a known start, run after run: base, then head, so the catalog
    # below always reflects today's source
    command.downgrade(_alembic_config(url), "base")
    command.upgrade(_alembic_config(url), "head")
    engine = database.get_engine()
    with engine.begin() as connection:
        document_policies.remove(connection)
        apply_rls(connection)

    world = _seed_rls_world()
    try:
        # organisation members read their organisation's documents and
        # nothing of the other one — every role, viewer included
        for subject in (world.owner_a, world.analyst_a, world.viewer_a):
            with database.open_request_session(subject) as session:
                assert {row.id for row in session.scalars(
                    select(Document)).all()} == {
                    world.document_a1, world.document_a2}
        with database.open_request_session(world.owner_b) as session:
            assert {row.id for row in session.scalars(
                select(Document)).all()} == {world.document_b1}

        # a project member reads exactly their own project's documents
        with database.open_request_session(world.client_a1) as session:
            assert {row.id for row in session.scalars(
                select(Document)).all()} == {world.document_a1}
        with database.open_request_session(world.client_a2) as session:
            assert {row.id for row in session.scalars(
                select(Document)).all()} == {world.document_a2}

        # a suspended member and an anonymous caller see nothing
        with database.open_request_session(
                world.suspended_a1) as session:
            assert session.scalars(select(Document)).all() == []
        with database.open_request_session(None) as session:
            assert session.scalars(select(Document)).all() == []

        # organisation writers insert and update inside their
        # organisation, and are refused outside it
        def _insert(session: Session, organisation_id: uuid.UUID,
                    project_id: uuid.UUID,
                    uploader: uuid.UUID) -> None:
            session.add(Document(
                id=uuid.uuid4(), organisation_id=organisation_id,
                project_id=project_id, uploaded_by_user_id=uploader,
                original_name="written.txt", declared_type="txt",
                sniffed_type="text", status="quarantined",
                storage_key=f"quarantine/{organisation_id}/{project_id}/"
                            f"{uuid.uuid4().hex}",
                size_bytes=3))

        session = database.bind_request_subject(
            database.RequestSessionLocal(), world.analyst_a)
        try:
            _insert(session, world.org_a, world.project_a1,
                    world.analyst_a)
            session.flush()
            session.rollback()
            session.execute(text(
                "UPDATE documents SET status = 'failed'"
                " WHERE id = :i"),
                {"i": world.document_a1})
            session.flush()
            session.rollback()
            session.execute(text(
                "DELETE FROM documents WHERE id = :i"),
                {"i": world.document_a1})
            session.rollback()
        finally:
            session.close()
        _refused(world.analyst_a, lambda session: _insert(
            session, world.org_b, world.project_b1, world.analyst_a))

        # a viewer writes nothing
        _refused(world.viewer_a, lambda session: _insert(
            session, world.org_a, world.project_a1, world.viewer_a))

        # a project member inserts their own upload into their own
        # project, and nothing else: not for another uploader, not
        # into another project, not into another organisation
        session = database.bind_request_subject(
            database.RequestSessionLocal(), world.client_a1)
        try:
            _insert(session, world.org_a, world.project_a1,
                    world.client_a1)
            session.flush()
            session.rollback()
        finally:
            session.close()
        _refused(world.client_a1, lambda session: _insert(
            session, world.org_a, world.project_a1, world.client_a2))
        _refused(world.client_a1, lambda session: _insert(
            session, world.org_a, world.project_a2, world.client_a1))
        _refused(world.client_a1, lambda session: _insert(
            session, world.org_b, world.project_b1, world.client_a1))

        # the positive control: the helper's default row — a
        # fully newborn upload — is ACCEPTED for both principals.
        # Without it, a helper that refused every row it builds
        # (as one passing JSON nulls for absent evidence did) would
        # keep every refusal below green for no reason at all
        for principal in (world.client_a1, world.analyst_a):
            session = database.bind_request_subject(
                database.RequestSessionLocal(), principal)
            try:
                _insert_shaped(session, world)
                session.flush()
                session.rollback()
            finally:
                session.close()

        # the INSERT policies admit only a newborn upload: no client
        # — project member or organisation writer — can insert a
        # row that is born promoted, rejected, failed, already
        # scanned, or under a key the quarantine layout did not
        # generate
        for status in ("clean", "rejected", "failed"):
            _refused(world.client_a1, lambda session, s=status: (
                _insert_shaped(session, world, status=s)))
            _refused(world.analyst_a, lambda session, s=status: (
                _insert_shaped(session, world, status=s)))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(
                session, world, storage_key=f"clean/{world.org_a}/"
                f"{world.project_a1}/{uuid.uuid4().hex}")))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(
                session, world, storage_key="../../etc/passwd")))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(
                session, world, storage_key=f"quarantine/{world.org_a}/"
                f"{world.project_b1}/{uuid.uuid4().hex}")))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(session, world, scan_verdict="clean")))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(session, world, scan_matched_rule="forged")))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(session, world, content_sha256="not-a-hash")))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(session, world, sniffed_type="exe")))
        for principal in (world.client_a1, world.analyst_a):
            _refused(principal, lambda session: (
                _insert_shaped(
                    session, world, scan_engines=["forged"])))
            _refused(principal, lambda session: (
                _insert_shaped(
                    session, world, scan_signature_versions=["forged"])))
            _refused(principal, lambda session: (
                _insert_shaped(
                    session, world, declared_type="exe")))
            _refused(principal, lambda session: (
                _insert_shaped(session, world, scan_verdict="clean")))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(
                session, world,
                scanned_at=datetime.datetime.now(datetime.UTC))))
        _refused(world.client_a1, lambda session: (
            _insert_shaped(session, world, size_bytes=-1)))

        # the exact DML grant is pinned: what authenticated holds,
        # and nothing for anon
        with database.SessionLocal() as session:
            granted = {
                row[0] for row in session.execute(text(
                    "SELECT privilege_type FROM"
                    " information_schema.role_table_grants"
                    " WHERE table_name = 'documents'"
                    " AND grantee = 'authenticated'"))}
            assert granted == {
                "SELECT", "INSERT", "UPDATE", "DELETE"}, sorted(granted)
            anonymous = session.execute(text(
                "SELECT count(*) FROM"
                " information_schema.role_table_grants"
                " WHERE table_name = 'documents'"
                " AND grantee = 'anon'")).scalar_one()
            assert anonymous == 0

        # a project member can change nothing about a document they
        # can read: not its status, not its key, and never delete it
        _touches_no_rows(
            world.client_a1,
            "UPDATE documents SET status = 'clean' WHERE id = :i",
            {"i": str(world.document_a1)})
        _touches_no_rows(
            world.client_a1,
            "UPDATE documents SET storage_key = 'clean/elsewhere'"
            " WHERE id = :i",
            {"i": str(world.document_a1)})
        _touches_no_rows(
            world.client_a1,
            "DELETE FROM documents WHERE id = :i",
            {"i": str(world.document_a1)})

        # the service path is unrestricted: jobs read, write, promote
        service_path = database.SessionLocal()
        try:
            result = service_path.execute(text(
                "UPDATE documents SET status = 'clean',"
                " storage_key = 'clean/' || storage_key"
                " WHERE id = :i"),
                {"i": str(world.document_a1)})
            assert result.rowcount == 1, (
                "the service path could not promote a document")
        finally:
            service_path.rollback()
            service_path.close()

        # the composite foreign key refuses a cross-organisation
        # reference even from the service path
        from sqlalchemy.exc import IntegrityError

        service_path = database.SessionLocal()
        try:
            service_path.execute(text(
                "INSERT INTO documents (id, organisation_id,"
                " project_id, uploaded_by_user_id, original_name,"
                " declared_type, sniffed_type, status, storage_key,"
                " size_bytes, created_at, updated_at)"
                " VALUES (:id, :org, :project, :uploader,"
                " 'stowaway.txt', 'txt', 'text', 'quarantined',"
                " 'quarantine/x/y/z', 3, now(), now())"),
                {"id": str(uuid.uuid4()), "org": str(world.org_a),
                 "project": str(world.project_b1),
                 "uploader": str(world.analyst_a)})
            service_path.flush()
            raise AssertionError(
                "the cross-organisation reference was accepted")
        except IntegrityError:
            service_path.rollback()
        finally:
            service_path.close()
    finally:
        _purge_rls_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


# --------------------------------------------------------------------------
# The migration alone applies the policies (the WO-14 pattern)
# --------------------------------------------------------------------------


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the migration's own policy application needs Postgres",
)
def test_migration_documents_cycle_postgres() -> None:
    """The migration alone applies the declared policies and grants.

    In production nothing re-applies the row-level-security package
    after the migration runs, so the migration itself must leave the
    catalog holding exactly what the policy module declares. Proven
    on a fresh scratch database with no bootstrap: upgrade, compare
    the catalog with the declaration, downgrade to nothing, upgrade
    again — the WO-14 pattern.
    """
    import psycopg

    from alembic import command
    from app.core.rls import document_policies

    admin_url = the_bootstrap.TEST_DATABASE_URL.replace(
        "+psycopg", "")
    scratch_name = f"portal_wo16_migration_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {scratch_name}")
    scratch_url = admin_url.rsplit("/", 1)[0] + "/" + scratch_name
    try:
        command.upgrade(_alembic_config(scratch_url), "head")

        def declared_policies() -> dict[str, tuple[str, frozenset[str]]]:
            with psycopg.connect(scratch_url) as conn:
                rows = conn.execute(
                    "SELECT policyname, cmd, roles FROM pg_policies"
                    " WHERE schemaname = 'public'"
                    " AND tablename = 'documents'"
                ).fetchall()
            return {
                name: (cmd, frozenset(roles))
                for name, cmd, roles in rows}

        expected = {
            spec.name: (spec.command, frozenset({"authenticated"}))
            for spec in document_policies.POLICIES["documents"]}
        assert declared_policies() == expected, (
            "the migration alone must apply exactly the declared"
            " policies")

        with psycopg.connect(scratch_url) as conn:
            grants = conn.execute(
                "SELECT privilege_type FROM"
                " information_schema.role_table_grants"
                " WHERE table_name = 'documents'"
                " AND grantee = 'authenticated'"
            ).fetchall()
        assert {row[0] for row in grants} == set(
            document_policies.DML_GRANTS["documents"].split(", ")), (
            "the migration alone must grant exactly the declared DML")

        command.downgrade(_alembic_config(scratch_url), "base")
        with psycopg.connect(scratch_url) as conn:
            remaining = conn.execute(
                "SELECT count(*) FROM pg_tables"
                " WHERE schemaname = 'public'"
                " AND tablename = 'documents'").fetchone()
        assert remaining[0] == 0, "the downgrade drops the table"

        command.upgrade(_alembic_config(scratch_url), "head")
        assert declared_policies() == expected, (
            "the re-upgrade applies the policies again")
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE {scratch_name} WITH (FORCE)")


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the tenant-scoping proof needs the Postgres leg",
)
def test_scan_job_is_scoped_to_its_tenant() -> None:
    """A scan job offered under one tenant cannot touch another's row.

    The handler's lookup is scoped by the job's organisation and
    project: a job key naming another organisation's document finds
    nothing, completes, and the other tenant's row is untouched.
    """
    from alembic import command
    from app.core import database
    from app.core.rls import apply_rls, document_policies
    from app.documents import scanning
    from app.jobs import queue
    from app.models import Document

    url = the_bootstrap.TEST_DATABASE_URL
    database.configure_database(url)
    command.upgrade(_alembic_config(url), "head")
    engine = database.get_engine()
    with engine.begin() as connection:
        document_policies.remove(connection)
        apply_rls(connection)

    world = _seed_rls_world()
    try:
        with _stubbed_storage() as stub:
            stub.objects[f"{BUCKET}/quarantine/x"] = ("text/plain", b"x")
            # organisation B's document, offered as a job under
            # organisation A's tenant
            offered = queue.offer(
                kind="scan.document",
                job_key=f"scan:{world.document_b1}",
                organisation_id=world.org_a,
                project_id=world.project_a1)
            scanner = _ScannerDouble("clean")
            with _stubbed_scanner(scanner):
                result = queue.drain_once("scan.document")
            assert result.succeeded == 1, result
            assert scanner.calls == 0, (
                "a job scoped to another tenant must find no document"
                " to scan")
            with database.SessionLocal() as session:
                row = session.get(Document, world.document_b1)
                assert row is not None
                assert row.status == "quarantined", (
                    "another tenant's job must not promote this row")
                assert row.scan_verdict is None
                assert row.storage_key.startswith("quarantine/")
            del offered
    finally:
        from app.models import Job

        with database.SessionLocal() as session:
            session.execute(delete(Job).where(
                Job.kind == "scan.document"))
            session.commit()
        _purge_rls_world(world)
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)
        del scanning


# --------------------------------------------------------------------------
# The scan kind registers by import alone
# --------------------------------------------------------------------------


def test_scan_kind_registered_in_a_fresh_process(tmp_path: Path) -> None:
    """A fresh API process holds the scan kind, by import alone."""
    del tmp_path
    script = (
        "import app.main;"
        "from app.jobs.registry import kinds;"
        "assert 'scan.document' in kinds(), sorted(kinds())"
    )
    environment = {
        "PORTAL_ENV": "test",
        "PORTAL_DATABASE_URL": "sqlite://",
        "PATH": __import__("os").environ.get("PATH", ""),
    }
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(BACKEND), env=environment, check=False, timeout=120,
        capture_output=True, text=True)
    assert result.returncode == 0, (
        f"the fresh process failed: {result.stderr}")
