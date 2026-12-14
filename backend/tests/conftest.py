"""Test bootstrap for the backend suite.

This module is the one place the test environment is prepared. It sets
``PORTAL_ENV=test`` before any application module is imported, turns the
dotenv source off for the whole suite (a developer's ``backend/.env`` must
never reach into a test run), chooses and guards the test database
(WO-04 AC-7), writes the database setting exactly once before the first
application import, replaces the root log handlers with a capturing one
(so tests assert on the exact lines that would otherwise go to stdout),
makes warnings fail the suite, and offers fixtures built through the
application factory. Nothing here reaches the network.

The environment is set at the top of the module, before the imports below
it, on purpose: pytest imports this file before it collects any test module
in this directory, so every application import in a test sees the test
environment. Ruff forgives the late imports for that reason.

The test database guard: ``PORTAL_TEST_DATABASE_URL`` unset, empty or
whitespace (the GitHub Actions sqlite leg passes the empty string) means
SQLite; any other value is validated by ``assert_safe_test_database_url``
before a single engine or connection exists, and a Postgres URL is
accepted only when its database name ends in ``_test`` or ``_ci``. This
module is the only writer of ``PORTAL_DATABASE_URL``; a source-level test
proves no other test module writes it.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# Forced before any application import: pytest imports this conftest before
# the test modules, and a test asserts the value it saw at collection time.
os.environ["PORTAL_ENV"] = "test"


class UnsafeTestDatabaseError(RuntimeError):
    """Raised when a test database URL names a database tests must not touch."""


# A Postgres test database must be named with one of these suffixes,
# case-sensitively: the naming rule ARCHITECTURE.md §13 publishes.
_TEST_DATABASE_SUFFIXES = ("_test", "_ci")
# Query parameters that override which database a Postgres URL really
# opens: psycopg turns each one into a connect kwarg, so ?dbname= (or a
# service= definition) redirects the connection away from the name this
# guard checked. They never belong in a test URL.
_OVERRIDING_QUERY_KEYS = frozenset({"dbname", "service", "servicefile"})
# The SQLite database of the suite when no Postgres URL is provided:
# in-memory, gone when the process ends.
SQLITE_TEST_URL = "sqlite://"


def assert_safe_test_database_url(url: str) -> str:
    """Refuse a test database URL that names anything but a throwaway database.

    Pure parsing: no engine, no connection, nothing opened — the refusal
    happens before the URL could ever be used.

    Args:
        url: The candidate ``PORTAL_TEST_DATABASE_URL``.

    Returns:
        The URL to run against, with ``postgresql`` and ``postgres``
        schemes normalised to the psycopg 3 driver; SQLite URLs pass
        through unchanged.

    Raises:
        UnsafeTestDatabaseError: For a URL that does not parse; for a
            Postgres URL whose database name is empty or does not end in
            ``_test`` or ``_ci``; for a Postgres query parameter that can
            redirect the connection (``dbname``, ``service``,
            ``servicefile``); for a Postgres driver other than psycopg 3;
            for a non-Postgres, non-SQLite scheme; and for a SQLite file
            that is not ``:memory:`` or an absolute path under the system
            temp directory (a relative path means whatever the working
            directory is, and a file elsewhere may be a developer's real
            database).
    """
    try:
        parsed = make_url(url)
    except ArgumentError as error:
        raise UnsafeTestDatabaseError(
            f"refusing test database URL that does not parse: {url!r}"
        ) from error
    drivername = parsed.drivername
    if drivername in ("postgresql", "postgres"):
        parsed = parsed.set(drivername="postgresql+psycopg")
        drivername = parsed.drivername
    if drivername == "postgresql+psycopg":
        name = parsed.database or ""
        if not name.endswith(_TEST_DATABASE_SUFFIXES):
            raise UnsafeTestDatabaseError(
                f"refusing test database {name or '<empty>'!r}: the name"
                " must end in _test or _ci — tests never touch a live,"
                " staging or default database"
            )
        # read the raw query string: SQLAlchemy drops empty-valued
        # parameters when parsing, and ?dbname= (empty) must be caught
        # as surely as ?dbname=postgres
        raw_query = url.split("?", 1)[1] if "?" in url else ""
        keys = {
            part.split("=", 1)[0].strip().lower()
            for part in raw_query.split("&")
            if part.strip()
        }
        overriding = keys & _OVERRIDING_QUERY_KEYS
        if overriding:
            raise UnsafeTestDatabaseError(
                f"refusing test database URL {url!r}: query parameter(s)"
                f" {sorted(overriding)} can redirect the connection away"
                " from the database this guard just approved"
            )
        # hide_password=False: str() would redact a passworded URL to
        # '***' and the suite would run with a corrupted credential.
        return parsed.render_as_string(hide_password=False)
    if drivername == "sqlite":
        database = parsed.database
        if database in (None, "", ":memory:"):
            return url
        path = Path(database)
        if not path.is_absolute():
            raise UnsafeTestDatabaseError(
                f"refusing sqlite file {database!r}: only :memory: or an"
                " absolute path under the system temp directory may be a"
                " test database — a relative path means whatever the"
                " working directory is"
            )
        temp_root = Path(tempfile.gettempdir()).resolve()
        if not path.resolve().is_relative_to(temp_root):
            raise UnsafeTestDatabaseError(
                f"refusing sqlite file {database!r}: it is outside the"
                " system temp directory and may be a real database"
            )
        return url
    raise UnsafeTestDatabaseError(
        f"refusing database URL with driver {drivername!r}: only"
        " postgresql (psycopg 3) and sqlite are accepted"
    )


def _resolve_test_database_url(
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolve the suite's database URL from the environment.

    Args:
        environ: The environment to read; the process environment when
            ``None``. Tests pass their own mapping.

    Returns:
        ``SQLITE_TEST_URL`` when ``PORTAL_TEST_DATABASE_URL`` is unset,
        empty or whitespace (the GitHub Actions sqlite leg of the matrix
        receives the empty string, which must never be read as a
        Postgres URL); otherwise the validated, normalised URL.
    """
    source = os.environ if environ is None else environ
    raw = source.get("PORTAL_TEST_DATABASE_URL")
    if raw is None or not raw.strip():
        return SQLITE_TEST_URL
    return assert_safe_test_database_url(raw.strip())


# Resolved and written once, before any application import: the settings
# the suite's application instances load already point at the guarded
# test database. This is the single write of PORTAL_DATABASE_URL.
TEST_DATABASE_URL = _resolve_test_database_url()
IS_POSTGRES = TEST_DATABASE_URL.startswith("postgresql")
os.environ["PORTAL_DATABASE_URL"] = TEST_DATABASE_URL

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings

# The dotenv source is off BEFORE the first application import:
# app.main's module level builds an app (and so settings) at import, and
# a developer's backend/.env must never reach that first, cached
# instantiation — without this ordering the suite silently runs with the
# developer's values, which is exactly how a test run ends up pointed at
# a real database. This is the documented disabling value (env_file=None);
# an explicit `_env_file=` argument still loads, which is what the AC-2
# environment-file test relies on.
Settings.model_config["env_file"] = None

from app.core.logging import CaptureHandler, install_capture_logging

# One capture handler for the whole session, installed before the first
# application import so that boot configuration leaves it in place.
_CAPTURE: CaptureHandler = install_capture_logging()

from app.main import create_app

# The client library logs every request at INFO: client-side noise, not a
# service line, and it carries no request id. Keep it out of the capture.
logging.getLogger("httpx2").setLevel(logging.WARNING)


def pytest_configure(config: pytest.Config) -> None:
    """Turn warnings into failures for the whole suite.

    A warning a test run would otherwise show in passing is a behaviour
    change waiting to be noticed ("passed, 1 warning" hid the client
    library's deprecation once). There is no pytest configuration file in
    this repository; this is the conftest equivalent of
    ``filterwarnings = error``.

    Args:
        config: The pytest configuration, not otherwise used.
    """
    config.addinivalue_line("filterwarnings", "error")


@pytest.fixture()
def app_client() -> TestClient:
    """Return a client for a factory-built app with a route that raises.

    The raising route exists only in tests: production registers no route
    that raises. ``raise_server_exceptions`` is false so the client returns
    the 500 response the server sends instead of re-raising to the test.
    """
    application: FastAPI = create_app()

    @application.get("/boom")
    async def boom() -> dict[str, str]:
        """Raise on purpose so tests can assert the 500 error shape."""
        raise RuntimeError("internal detail that must not reach a response")

    return TestClient(application, raise_server_exceptions=False)


@pytest.fixture()
def log_capture() -> CaptureHandler:
    """Return the capturing log handler with its lines emptied for one test."""
    _CAPTURE.lines.clear()
    return _CAPTURE
