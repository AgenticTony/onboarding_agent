"""Contract tests for WO-02, the backend walking skeleton.

``test_ac_1`` to ``test_ac_6`` mirror the acceptance criteria of
``BUILD-ORDER.md`` §WO-02 one for one. The tests after them pin details the
criteria imply but do not name: the validation of the inbound request id, the
impossibility of forging a log line, the 405/422 error paths, debug mode and
an exception raised inside middleware.

The suite runs offline: every client is the in-process Starlette test client
and every subprocess is the suite's own collection or its own lock checker.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Annotated, ClassVar
from urllib.parse import urlparse

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)
from starlette.types import ASGIApp, Receive, Scope, Send

from app import main as app_main
from app.core.config import (
    Settings,
    SettingsError,
    check_environment,
    get_settings,
    validate_required_for_production,
)
from app.core.logging import CaptureHandler
from app.main import RequestIdMiddleware, create_app

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

# Captured when pytest imported this module — that is, at collection time,
# after conftest.py had already forced PORTAL_ENV=test. The assertion lives
# in test_ac_5.
_COLLECTED_ENV = os.environ.get("PORTAL_ENV")

_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")


class EchoPayload(BaseModel):
    """A validating request body used by the error-path tests."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)


class AccountPayload(BaseModel):
    """A validating request body with a secret field and a plain one."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=100)
    password: str = Field(min_length=12, max_length=128)
    display_name: str = Field(min_length=1, max_length=100)


class CodePayload(BaseModel):
    """A validating request body whose item values are secrets."""

    model_config = ConfigDict(extra="forbid")

    otp_codes: list[Annotated[str, StringConstraints(min_length=6)]]


@pytest.fixture()
def echo_client() -> TestClient:
    """Return a client for a factory-built app with a validating route."""
    application: FastAPI = create_app()

    @application.post("/echo")
    async def echo(payload: EchoPayload) -> dict[str, str]:
        """Echo the name back."""
        return {"name": payload.name}

    return TestClient(application, raise_server_exceptions=False)


def test_ac_1_factory_health_errors_and_request_id(app_client: TestClient) -> None:
    """AC-1: factory, health, JSON errors, request ids.

    The application exists through a factory; ``GET /health`` answers 200; an
    unknown route and a route that raises answer JSON without a stack trace;
    every response carries ``X-Request-Id``.
    """
    # the factory and the module-level uvicorn entry point
    assert callable(create_app)
    assert isinstance(app_main.app, FastAPI)

    response = app_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert _REQUEST_ID_PATTERN.fullmatch(response.headers["X-Request-Id"])

    response = app_client.get("/no-such-route")
    assert response.status_code == 404
    body = response.json()
    assert sorted(body) == ["error", "request_id"]
    assert sorted(body["error"]) == ["code", "message"]
    assert body["error"]["code"] == "not_found"
    assert body["request_id"] == response.headers["X-Request-Id"]
    assert "Traceback" not in response.text

    response = app_client.get("/boom")
    assert response.status_code == 500
    body = response.json()
    assert sorted(body) == ["error", "request_id"]
    assert body["error"]["code"] == "internal_error"
    assert body["request_id"] == response.headers["X-Request-Id"]
    assert "Traceback" not in response.text
    assert "must not reach" not in response.text  # no exception detail either


def test_ac_2_one_settings_class_prefix_and_refusals(tmp_path: Path) -> None:
    """AC-2: one settings class, refusals, the environment guard.

    One typed settings class with the ``PORTAL_`` prefix; unknown keys are
    refused from the constructor and the environment file, naming the key;
    boot refuses unknown ``PORTAL_*`` process variables, naming the variable
    and the nearest setting; production validates required values; no module
    outside ``app/core/config.py`` reads the environment directly.
    """
    assert Settings.model_config["env_prefix"] == "PORTAL_"
    assert Settings.model_config["extra"] == "forbid"

    # the constructor refuses an unknown key, naming it
    with pytest.raises(ValidationError, match="typo_catcher"):
        Settings(_env_file=None, typo_catcher="1")

    # the environment file refuses an unknown prefixed key, naming it
    # (pydantic lower-cases the name in its error)
    env_file = tmp_path / "settings.env"
    env_file.write_text("PORTAL_NOPE=1\n", encoding="utf-8")
    with pytest.raises(ValidationError, match=r"(?i)PORTAL_NOPE"):
        Settings(_env_file=env_file)
    # ... and honours a known one
    env_file.write_text("PORTAL_DEBUG=true\n", encoding="utf-8")
    assert Settings(_env_file=env_file).debug is True

    # boot refuses a misspelled variable, naming it and the nearest setting
    with pytest.raises(SettingsError) as info:
        check_environment({"PORTAL_DBG": "1"})
    message = str(info.value)
    assert "PORTAL_DBG" in message
    assert "PORTAL_DEBUG" in message

    # an unrelated variable changes nothing, whatever tool owns it
    check_environment(
        {
            "SOME_OTHER_TOOL": "1",
            "ANTHROPIC_API_KEY": "x",
            "SENTRY_DSN": "y",
            "RENDER_GIT_BRANCH": "main",
            "NEXT_TELEMETRY_DISABLED": "1",
        }
    )
    # every real setting name is accepted
    check_environment(
        {
            "PORTAL_ENV": "production",
            "PORTAL_DEBUG": "false",
            "PORTAL_TEST_DATABASE_URL": "postgresql://localhost/ci_test",
        }
    )

    # required values are validated in production (mechanism, on a subclass)
    class RequiredSettings(Settings):
        """A settings class with one value required in production."""

        REQUIRED_IN_PRODUCTION: ClassVar[frozenset[str]] = frozenset({"llm_api_key"})
        llm_api_key: str | None = None

    with pytest.raises(SettingsError, match="llm_api_key"):
        validate_required_for_production(RequiredSettings(_env_file=None, env="production"))
    filled = RequiredSettings(_env_file=None, env="production", llm_api_key="configured")
    assert validate_required_for_production(filled) is None
    assert validate_required_for_production(
        RequiredSettings(_env_file=None, env="test")) is None

    # the source-level guarantee: nothing outside app/core/config.py reads the
    # process environment
    offenders = _modules_reading_environment(BACKEND / "app")
    assert not offenders, f"modules reading os.environ outside app/core/config.py: {offenders}"


def test_ac_3_locks_judged_by_the_checker(tmp_path: Path) -> None:
    """AC-3: the three dependency files, judged by the checker.

    ``check_dev_lock.py`` fails when the dev lock is not a version-identical
    superset of the production lock or when a development tool reaches the
    production lock, naming each violation.
    """
    result = _run_lock_check()
    assert result.returncode == 0, result.stderr + result.stdout

    requirements = (BACKEND / "requirements.txt").read_text(encoding="utf-8")
    production = (BACKEND / "requirements.lock").read_text(encoding="utf-8")
    development = (BACKEND / "requirements.dev.lock").read_text(encoding="utf-8")

    # a pin bumped in the dev lock only fails, naming the package
    result = _mutated_case(tmp_path, "dev-pin-bumped", development=re.sub(
        r"(?m)^pydantic==.*$", "pydantic==0.0.1", development))
    assert result.returncode == 1
    assert "pydantic" in result.stderr

    # a direct dependency absent from the locks fails, naming it
    result = _mutated_case(tmp_path, "ghost-dependency",
                           requirements=requirements + "ghost-package>=1,<2\n")
    assert result.returncode == 1
    assert "ghost-package" in result.stderr

    # pytest in the production lock fails, naming it
    result = _mutated_case(tmp_path, "pytest-in-production",
                           production=production + "pytest==9.9.9\n")
    assert result.returncode == 1
    assert "pytest" in result.stderr

    # a lock line that is not name==version fails, naming the line
    result = _mutated_case(tmp_path, "not-a-pin", production=re.sub(
        r"(?m)^httpx2==.*$", "httpx2>=1", production))
    assert result.returncode == 1
    assert "httpx2" in result.stderr


def test_ac_4_deployment_contract_pinned_in_source() -> None:
    """AC-4: the Dockerfile and the CI workflow, pinned in source.

    Slim base image, production lock only, non-root user; a backend job
    with ruff and the suite on SQLite and a Postgres service; a docker
    job that builds the image and requests ``/health``; no frontend job;
    no password anywhere in the CI database setup; and no image pulled
    from Docker Hub, whose login GitHub's hosted runners carry and which
    the registry refused platform-wide on 2026-12-16, stopping every job
    before its first step.
    """
    dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
    # The base is the official slim image, and only the build argument
    # BASE_IMAGE may name it elsewhere: CI passes the same image on a
    # mirror of Docker Hub, while a local build and the deployment pull
    # it from Docker Hub under its own name.
    assert re.search(r"(?m)^ARG BASE_IMAGE=python:3\.12-slim$", dockerfile)
    from_lines = [line.rstrip() for line in dockerfile.splitlines()
                  if line.startswith("FROM")]
    assert from_lines == ["FROM ${BASE_IMAGE}"]
    assert "-r requirements.lock" in dockerfile
    assert "requirements.dev.lock" not in dockerfile
    assert "requirements.txt" not in dockerfile
    user_lines = [line.split()[1] for line in dockerfile.splitlines()
                  if line.startswith("USER")]
    assert user_lines, "no USER directive in the Dockerfile"
    assert user_lines[-1] != "root"

    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "pull_request_target" not in workflow
    assert "secrets." not in workflow
    assert "frontend" not in workflow  # WO-03 ships its own workflow file

    jobs = _workflow_jobs(workflow)
    assert sorted(jobs) == ["backend", "docker"]
    for name, block in jobs.items():
        assert "permissions:" in block, f"the {name} job declares no permissions"
        assert "contents: read" in block, f"the {name} job is not read-only"
        assert "timeout-minutes:" in block, f"the {name} job has no timeout"

    backend = jobs["backend"]
    assert "ruff check" in backend
    # the pip cache is wired to the dev lock, not to whatever requirements
    # file happens to lie around
    assert "cache: pip" in backend
    assert "cache-dependency-path: backend/requirements.dev.lock" in backend
    assert "pytest" in backend
    assert "matrix:" in backend
    # both database legs are in the matrix itself, not merely mentioned
    matrix = re.search(r"(?m)^\s*database: \[(?P<legs>[a-z0-9, ]+)\]$", backend)
    assert matrix, "no matrix database line in the backend job"
    legs = [leg.strip() for leg in matrix.group("legs").split(",")]
    assert legs == ["sqlite", "postgres"]
    # every image the workflow pulls names a registry host, and names the
    # official image: an unqualified name is pulled from Docker Hub
    images = re.findall(r"(?m)^\s*image:\s*(\S+)\s*$", workflow)
    assert images, "the workflow names no service image"
    assert "image: " in backend, "the backend job has no service image"
    assert [image for image in images if "library/postgres:17" in image], (
        f"no Postgres 17 service image among {images}")
    for image in images:
        # as the image reference grammar decides it: a first component
        # holding a dot or a port, or the word localhost, is a registry;
        # anything else is a path on Docker Hub
        parts = image.split("/", 1)
        registry = parts[0] if len(parts) == 2 else ""
        assert "." in registry or ":" in registry or registry == "localhost", (
            f"{image} names no registry host, so it is pulled from Docker"
            " Hub")
    assert "pg_isready" in backend
    # the database URL reaches exactly the postgres leg of the matrix
    assert "PORTAL_TEST_DATABASE_URL" in backend
    assert backend.count("PORTAL_TEST_DATABASE_URL") == 1
    assert "matrix.portal_test_database_url" in backend

    # no CI password anywhere: the ephemeral service container
    # authenticates by trust, and the URL carries no password segment
    assert "POSTGRES_PASSWORD" not in workflow
    assert "POSTGRES_HOST_AUTH_METHOD: trust" in backend
    service_url = re.search(r"(?m)^\s*portal_test_database_url: (\S+)$",
                            backend)
    assert service_url, "no portal_test_database_url line in the backend job"
    parsed = urlparse(service_url.group(1))
    assert parsed.password is None
    assert parsed.username == "postgres"

    docker = jobs["docker"]
    assert "docker build" in docker
    # the build names the Dockerfile's own base on the same registry as
    # the service image, so one workflow pulls from one place
    build = re.search(r"--build-arg BASE_IMAGE=(\S+)", docker)
    assert build, "the docker job's build names no base image"
    base = build.group(1)
    assert base.endswith("/library/python:3.12-slim"), base
    assert len(base.split("/")) >= 3, f"{base} names no registry host"
    registries = {image.split("/", 1)[0] for image in images}
    registries.add(base.split("/", 1)[0])
    assert len(registries) == 1, (
        f"the workflow pulls from more than one registry: {sorted(registries)}")
    assert "/health" in docker
    assert "id -u" in docker


def test_ac_5_suite_offline_contract_checks_and_floor() -> None:
    """AC-5: offline suite, contract checks in CI, the test floor.

    Conftest forced ``PORTAL_ENV=test`` before any application import (proved
    at collection time); the CI workflow runs the lock-split check and
    ``check_queue_sync.py`` as required steps; ``min_tests`` in the baselines
    is a floor no higher than the collected count.
    """
    # the collection-time proof: this value was captured when pytest imported
    # this module, which happens only after conftest.py ran
    assert _COLLECTED_ENV == "test"

    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "check_dev_lock.py" in workflow
    assert "check_queue_sync.py" in workflow

    collected = _collected_test_count()
    baselines = json.loads((ROOT / ".factory" / "baselines.json").read_text(
        encoding="utf-8"))
    floor = baselines["min_tests"]
    assert isinstance(floor, int)
    assert 0 < floor <= collected


def test_ac_6_json_logging_once_with_request_id(
        log_capture: CaptureHandler, app_client: TestClient) -> None:
    """AC-6: JSON logging once, with the request id on every line.

    Logging is configured once at boot as JSON to stdout, every line carries
    the request id, and tests capture the lines instead.
    """
    root = logging.getLogger()
    assert any(isinstance(handler, CaptureHandler) for handler in root.handlers)

    response = app_client.get("/boom")
    assert response.status_code == 500
    header_id = response.headers["X-Request-Id"]

    assert log_capture.lines, "the 500 handler logged nothing"
    lines = [json.loads(line) for line in log_capture.lines]
    error_lines = [line for line in lines if line["level"] == "ERROR"]
    assert len(error_lines) == 1
    assert error_lines[0]["request_id"] == header_id
    assert error_lines[0]["message"] == "unhandled exception"
    assert error_lines[0]["logger"] == "app.main"
    for line in lines:
        assert "request_id" in line

    # boot configures logging once: two factory calls leave one root handler.
    # The root level is saved with the handlers: boot sets it to INFO, and
    # leaving it there would change every later test that captures at DEBUG.
    saved = root.handlers[:]
    saved_level = root.level
    try:
        root.handlers.clear()
        create_app()
        create_app()
        assert len(root.handlers) == 1
        handler = root.handlers[0]
        from app.core.logging import JsonFormatter
        assert isinstance(handler.formatter, JsonFormatter)
        assert handler.stream is sys.stdout
    finally:
        root.handlers[:] = saved
        root.setLevel(saved_level)


def test_boot_refuses_unknown_portal_variable(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Boot itself refuses an unknown ``PORTAL_*`` process variable.

    With ``PORTAL_ENV=production`` set and a misspelled variable in the
    process environment (pydantic-settings would silently ignore it),
    ``create_app()`` refuses, naming the variable and the nearest setting.
    An unrelated variable changes nothing: production still boots, with
    the database URL the bootstrap set satisfying the one value
    production requires (WO-04 S2).
    """
    monkeypatch.setenv("PORTAL_ENV", "production")
    monkeypatch.setenv("PORTAL_DBG", "1")
    get_settings.cache_clear()
    try:
        with pytest.raises(SettingsError) as info:
            create_app()
        message = str(info.value)
        assert "PORTAL_DBG" in message
        assert "PORTAL_DEBUG" in message

        # every process that loads settings is guarded, not only the
        # factory: workers and CLIs come later, and they call this
        get_settings.cache_clear()
        with pytest.raises(SettingsError, match="PORTAL_DBG"):
            get_settings()
    finally:
        get_settings.cache_clear()

    monkeypatch.delenv("PORTAL_DBG")
    monkeypatch.setenv("SOME_OTHER_TOOL", "1")
    application = create_app()
    assert isinstance(application, FastAPI)


def test_request_id_is_server_generated(app_client: TestClient) -> None:
    """The server generates every request id; no inbound value is adopted.

    Well-formed or hostile, an inbound ``X-Request-Id`` never becomes the
    request id: two requests cannot wear the same identity in responses
    and logs, and a header carrying a fake log line never reaches one.
    """
    # sent as raw bytes: exactly what a client puts on the wire (the client
    # library would refuse to encode the non-ASCII one itself)
    inbound = [
        b"client-supplied-42",  # well formed, but not the server's to accept
        b"..-.",  # the pattern's whole alphabet, but still client-chosen
        b"a" * 64,  # exactly the pattern's maximum length
        ("x" * 10_000).encode(),  # far too long
        "evil\r\n2026-12-14T00:00:00Z INFO forged log line".encode("latin-1"),
        b"control\x00\x01\x02chars",  # control characters
        "über-id".encode("latin-1"),  # non-ASCII
        b"a" * 65,  # one character too long
    ]
    for value in inbound:
        sent = value.decode("latin-1")
        response = app_client.get("/health", headers={"X-Request-Id": value})
        served = response.headers["X-Request-Id"]
        assert served != sent, "a client-chosen request id was adopted"
        assert _REQUEST_ID_PATTERN.fullmatch(served)

    # two requests carrying the same id get different ids of their own
    first = app_client.get("/health", headers={"X-Request-Id": "111"})
    second = app_client.get("/health", headers={"X-Request-Id": "111"})
    first_id = first.headers["X-Request-Id"]
    second_id = second.headers["X-Request-Id"]
    assert first_id != second_id
    assert second_id != "111"


def test_forged_request_id_never_reaches_a_log(
        log_capture: CaptureHandler, app_client: TestClient) -> None:
    """A header carrying a fake log line must not reach a log.

    The 500 log line carries the fresh id, and the forged text appears in
    no captured line.
    """
    forged = "evil\r\n2026-12-14T00:00:00Z INFO forged log line"
    response = app_client.get(
        "/boom", headers={"X-Request-Id": forged.encode("latin-1")})
    served = response.headers["X-Request-Id"]
    assert served != forged

    assert log_capture.lines
    # the forged text appears in no captured line, raw or parsed
    assert all(forged not in line for line in log_capture.lines)
    assert all("forged log line" not in line for line in log_capture.lines)
    lines = [json.loads(line) for line in log_capture.lines]
    service_lines = [line for line in lines if line["logger"] == "app.main"]
    assert service_lines
    for payload in service_lines:
        assert payload["request_id"] == served


def test_error_paths_are_json_and_name_the_field(echo_client: TestClient) -> None:
    """405 and every 422 answer the one JSON shape and name the field.

    Malformed JSON, wrong type, extra field and a rejected value each
    answer 422 naming the field and the rejected input, carrying the same
    id in body and header; 405 answers the same shape.
    """
    response = echo_client.post(
        "/echo", content=b"{not json", headers={"content-type": "application/json"})
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["request_id"] == response.headers["X-Request-Id"]
    assert "field body" in body["error"]["message"]
    assert "Traceback" not in response.text

    for payload, expected, reason in (
        ({"name": 3}, "field body.name rejected input 3",
         "Input should be a valid string"),
        ({"name": ""}, "field body.name rejected input ''",
         "at least 1 character"),
        ({"name": "ok", "extra": "surprise"},
         "field body.extra rejected input 'surprise'",
         "Extra inputs are not permitted"),
    ):
        response = echo_client.post("/echo", json=payload)
        assert response.status_code == 422
        body = response.json()
        assert body["error"]["code"] == "validation_error"
        assert body["request_id"] == response.headers["X-Request-Id"]
        assert expected in body["error"]["message"]
        assert reason in body["error"]["message"]
        assert "Traceback" not in response.text

    response = echo_client.post("/health")
    assert response.status_code == 405
    body = response.json()
    assert body["error"]["code"] == "method_not_allowed"
    assert body["request_id"] == response.headers["X-Request-Id"]
    assert "Traceback" not in response.text


def test_rejected_secret_is_not_echoed() -> None:
    """A 422 names the location and the reason, never a value it should not.

    A secret-named field, a secret list item (whose last location segment
    is an index) and a container — the whole object pydantic hands for a
    missing field, or the whole list for a body that is not an object —
    never come back in the response; a plain scalar field in the same
    response still shows its rejected input, so the message stays
    diagnosable.
    """
    application = create_app()

    @application.post("/account")
    async def account(payload: AccountPayload) -> dict[str, str]:
        """Accept an account."""
        return {"email": payload.email}

    @application.post("/codes")
    async def codes(payload: CodePayload) -> dict[str, int]:
        """Accept codes."""
        return {"accepted": len(payload.otp_codes)}

    client = TestClient(application, raise_server_exceptions=False)

    response = client.post("/account", json={
        "email": "me@example.com", "password": "hunter2!", "display_name": "Tony"})
    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert "field body.password" in message
    assert "12 characters" in message  # the validator's reason is carried
    assert "hunter2" not in message
    assert "hunter2" not in response.text  # nowhere in the response

    # a plain field in the same response still names its rejected input
    response = client.post("/account", json={
        "email": "a", "password": "short", "display_name": "Tony"})
    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert "field body.email rejected input 'a'" in message
    assert "field body.password" in message
    assert "'short'" not in message  # the secret is never echoed
    assert "short" not in response.text

    # a secret checked item by item: the last location segment is an
    # index, the secret sits one level above it
    response = client.post("/codes", json={"otp_codes": ["123456", "12"]})
    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert "field body.otp_codes.1" in message
    assert "6 characters" in message
    assert "'12'" not in message
    assert "'12'" not in response.text  # the rejected item stays out
    assert "123456" not in response.text  # and so does the passing one

    # a missing field: pydantic hands the whole containing object, and
    # printing it would print the sibling secret with it
    response = client.post("/account", json={"password": "hunter2-is-long"})
    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert "field body.email rejected:" in message
    assert "field body.display_name rejected:" in message
    assert "rejected input" not in message  # a container is never printed
    assert "hunter2-is-long" not in message
    assert "hunter2-is-long" not in response.text

    # a body that is not an object: pydantic hands the whole list
    response = client.post("/codes", json=[{"otp_codes": ["123456", "12"]}])
    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert "field body rejected:" in message
    assert "valid dictionary" in message
    assert "rejected input" not in message
    assert "otp_codes" not in message
    assert "123456" not in response.text


def test_http_exception_headers_reach_the_response() -> None:
    """Headers raised with an ``HTTPException`` reach the response.

    ``WWW-Authenticate`` on a 401 and ``Retry-After`` on a 429 arrive
    together with the request id: later orders depend on both.
    """
    application = create_app()

    @application.get("/unauthorized")
    async def unauthorized() -> dict[str, str]:
        """Raise 401 with a WWW-Authenticate header."""
        raise HTTPException(status_code=401, detail="no token",
                             headers={"WWW-Authenticate": "Bearer"})

    @application.get("/busy")
    async def busy() -> dict[str, str]:
        """Raise 429 with a Retry-After header."""
        raise HTTPException(status_code=429, detail="slow down",
                             headers={"Retry-After": "42"})

    client = TestClient(application, raise_server_exceptions=False)

    response = client.get("/unauthorized")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    body = response.json()
    assert body["error"]["code"] == "unauthorized"
    assert body["request_id"] == response.headers["X-Request-Id"]

    response = client.get("/busy")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "42"
    body = response.json()
    assert body["error"]["code"] == "too_many_requests"
    assert body["request_id"] == response.headers["X-Request-Id"]


def test_docs_are_served_only_in_dev(
        app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The API reference — docs, OpenAPI, redoc — is served only in dev.

    This API is same-origin behind the bridge and has no anonymous
    reader: in test and production the paths answer 404, in dev they
    answer 200.
    """
    # PORTAL_ENV is test in the suite: the reference is off
    for path in ("/docs", "/openapi.json", "/redoc"):
        response = app_client.get(path)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"

    # in dev it is served, and the OpenAPI document is real
    monkeypatch.setenv("PORTAL_ENV", "dev")
    get_settings.cache_clear()
    try:
        application = create_app()
        client = TestClient(application, raise_server_exceptions=False)
        for path in ("/docs", "/openapi.json", "/redoc"):
            assert client.get(path).status_code == 200
        openapi = client.get("/openapi.json").json()
        assert openapi["info"]["title"] == "AI Client Discovery Portal API"
        assert "/health" in openapi["paths"]
    finally:
        get_settings.cache_clear()


def test_unset_environment_defaults_to_production(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """With ``PORTAL_ENV`` unset the settings say production.

    The service fails closed (ADR-030): a boot with nothing set is a
    production boot — no API reference, required values validated — and
    ``dev`` and ``test`` are opted in explicitly, never defaulted into.
    """
    monkeypatch.delenv("PORTAL_ENV", raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.env == "production"
        application = create_app()
        client = TestClient(application, raise_server_exceptions=False)
        for path in ("/docs", "/openapi.json", "/redoc"):
            assert client.get(path).status_code == 404
        assert client.get("/health").status_code == 200
    finally:
        get_settings.cache_clear()


def test_dotenv_source_is_off_for_the_suite(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's ``backend/.env`` cannot change what the suite runs with.

    The bootstrap turns the dotenv source off for the whole suite, so a
    ``.env`` in the working directory — even one that would set a setting
    — never reaches a Settings instance built in this process.
    """
    (tmp_path / ".env").write_text("PORTAL_DEBUG=true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PORTAL_DEBUG", raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.debug is False
        assert settings.env == "test"
    finally:
        get_settings.cache_clear()


def test_debug_true_still_answers_json_without_traceback(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """``PORTAL_DEBUG=true`` does not change the error contract.

    The 500 stays JSON with a request id and without a stack trace.
    """
    monkeypatch.setenv("PORTAL_DEBUG", "true")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.debug is True
    assert settings.env == "test"

    application = create_app()

    @application.get("/boom")
    async def boom() -> dict[str, str]:
        """Raise so the test can assert the 500 shape under debug."""
        raise RuntimeError("secret detail that must not leak")

    client = TestClient(application, raise_server_exceptions=False)
    response = client.get("/boom")
    assert response.status_code == 500
    assert "Traceback" not in response.text
    assert "secret detail" not in response.text
    body = response.json()
    assert body["error"]["code"] == "internal_error"
    assert body["request_id"] == response.headers["X-Request-Id"]


def test_request_id_survives_an_exception_raised_inside_middleware() -> None:
    """The request id rides on a 500 raised inside another middleware.

    An exception raised in middleware under the request-id middleware still
    produces a response that carries the id, in header and body both.
    """
    application = create_app()

    class BoomMiddleware:
        """Pure ASGI middleware that raises before reaching the router."""

        def __init__(self, app: ASGIApp) -> None:
            self.app = app

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            raise RuntimeError("middleware blew up")

    # added after the factory's middleware, so it runs inside the new one
    application.add_middleware(BoomMiddleware)
    application.add_middleware(RequestIdMiddleware)
    client = TestClient(application, raise_server_exceptions=False)

    response = client.get("/health")
    assert response.status_code == 500
    served = response.headers["X-Request-Id"]
    assert _REQUEST_ID_PATTERN.fullmatch(served)
    body = response.json()
    assert body["error"]["code"] == "internal_error"
    assert body["request_id"] == served
    assert "Traceback" not in response.text


def _modules_reading_environment(package: Path) -> list[str]:
    """Return every module under *package* that reads the environment.

    Reads counted are ``os.environ`` and ``os.getenv``, through any import
    alias; ``app/core/config.py`` is exempt because it is the one owner.
    """
    offenders: list[str] = []
    for module in sorted(package.rglob("*.py")):
        relative = module.relative_to(package)
        if relative == Path("core/config.py"):
            continue
        tree = ast.parse(module.read_text(encoding="utf-8"))
        os_names: set[str] = set()
        bare_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "os" or alias.name.startswith("os."):
                        os_names.add(alias.asname or "os")
            elif isinstance(node, ast.ImportFrom) and node.module == "os":
                for alias in node.names:
                    if alias.name in ("environ", "getenv"):
                        bare_names.add(alias.asname or alias.name)
        for node in ast.walk(tree):
            attribute_read = (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in os_names
                and node.attr in ("environ", "getenv")
            )
            name_read = isinstance(node, ast.Name) and node.id in bare_names
            if attribute_read or name_read:
                offenders.append(str(relative))
    return offenders


def _run_lock_check(backend_dir: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run the lock checker, optionally against a mutated copy of the files.

    Args:
        backend_dir: A directory holding replacement requirements files;
            the repository's own files when absent.

    Returns:
        The completed subprocess, never checked.
    """
    command = [sys.executable, str(BACKEND / "scripts" / "check_dev_lock.py")]
    if backend_dir is not None:
        command.append(str(backend_dir))
    return subprocess.run(command, capture_output=True, text=True, check=False)


def _mutated_case(
        tmp_path: Path, name: str, **files: str) -> subprocess.CompletedProcess[str]:
    """Write one mutated copy of the three requirements files and check it.

    Args:
        tmp_path: The test's scratch directory.
        name: The case name, used as the copy's directory name.
        files: The mutated file contents, keyed by role: ``requirements``,
            ``production`` or ``development``; the repository's content
            for every role not given.

    Returns:
        The completed checker subprocess for the mutated copy.
    """
    case_dir = tmp_path / name
    case_dir.mkdir()
    roles = {
        "requirements": "requirements.txt",
        "production": "requirements.lock",
        "development": "requirements.dev.lock",
    }
    for role, path in roles.items():
        content = files.get(role)
        if content is None:
            content = (BACKEND / path).read_text(encoding="utf-8")
        (case_dir / path).write_text(content, encoding="utf-8")
    return _run_lock_check(case_dir)


def _workflow_jobs(workflow: str) -> dict[str, str]:
    """Split a workflow into its jobs, mapping each job id to its block.

    Args:
        workflow: The workflow file's text.

    Returns:
        Each job id mapped to the lines under it.

    Raises:
        AssertionError: When the workflow has no ``jobs:`` line.
    """
    lines = workflow.splitlines()
    for index, line in enumerate(lines):
        if line == "jobs:":
            return _collect_job_blocks(lines[index + 1:])
    raise AssertionError("no jobs: line in the workflow")


def _collect_job_blocks(lines: list[str]) -> dict[str, str]:
    """Collect the job blocks that follow the ``jobs:`` line.

    Args:
        lines: Every line after ``jobs:``.

    Returns:
        Each job id mapped to its lines.
    """
    collected: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            collected[current] = []
            continue
        if current is None:
            continue
        if line and not line.startswith(" "):
            current = None  # back at the workflow's top level
            continue
        collected[current].append(line)
    return {name: "\n".join(block) for name, block in collected.items()}


def _collected_test_count() -> int:
    """Return how many tests the backend suite collects.

    Returns:
        The number of tests ``pytest --collect-only`` reports.
    """
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "--collect-only", "-q"],
        cwd=BACKEND, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    summary = [line for line in result.stdout.splitlines() if line.strip()][-1]
    match = re.search(r"(\d+) tests? collected", summary)
    assert match, f"no collection count in {summary!r}"
    return int(match.group(1))
