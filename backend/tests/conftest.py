"""Test bootstrap for the backend suite.

This module is the one place the test environment is prepared. It sets
``PORTAL_ENV=test`` before any application module is imported, turns the
dotenv source off for the whole suite (a developer's ``backend/.env`` must
never reach into a test run), replaces the root log handlers with a
capturing one (so tests assert on the exact lines that would otherwise go
to stdout), makes warnings fail the suite, and offers fixtures built
through the application factory. Nothing here reaches the network.

The environment is set at the top of the module, before the imports below
it, on purpose: pytest imports this file before it collects any test module
in this directory, so every application import in a test sees the test
environment. Ruff forgives the late imports for that reason.
"""

from __future__ import annotations

import logging
import os

# Forced before any application import: pytest imports this conftest before
# the test modules, and a test asserts the value it saw at collection time.
os.environ["PORTAL_ENV"] = "test"

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.logging import CaptureHandler, install_capture_logging
from app.main import create_app

# The dotenv source is off for the whole suite. Without this, a developer's
# backend/.env would reach into Settings() through the working directory
# and the suite would silently run with the developer's values — exactly
# how a test run ends up pointed at a real database. This is the documented
# disabling value (env_file=None); an explicit `_env_file=` argument still
# loads, which is what the AC-2 environment-file test relies on.
Settings.model_config["env_file"] = None

# One capture handler for the whole session, installed before the first
# application import so that boot configuration leaves it in place.
_CAPTURE: CaptureHandler = install_capture_logging()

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
