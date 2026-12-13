"""JSON logging for the backend service.

Logging is configured once, at boot, as one JSON object per line on stdout.
Every line carries the request id of the request it belongs to (``null``
outside a request), so a line can always be traced to the request that
produced it — and a hostile header can never forge a line, because the id a
line carries is only ever the one the request-id middleware chose.

Tests do not read stdout: the test bootstrap replaces the root handler with a
``CaptureHandler`` that formats through the same JSON formatter, so the
lines a test asserts on are exactly the lines production would write.
"""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

_request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def bind_request_id(request_id: str) -> None:
    """Bind *request_id* as the id every subsequent log line carries.

    Args:
        request_id: The id chosen for the current request.
    """
    _request_id_var.set(request_id)


def get_request_id() -> str | None:
    """Return the request id bound for this request.

    Returns:
        The bound id, or ``None`` outside a request.
    """
    return _request_id_var.get()


class JsonFormatter(logging.Formatter):
    """Format one log record as a single JSON line.

    The line always carries a timestamp, the level, the logger, the message
    and the request id, so the lines a service writes can be followed by id
    without guessing at the format.
    """

    def format(self, record: logging.LogRecord) -> str:
        """Return the record as one JSON line.

        Args:
            record: The record to format.

        Returns:
            The formatted line, without a trailing newline.
        """
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": get_request_id(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload)


class CaptureHandler(logging.Handler):
    """A log handler that captures formatted lines, for tests.

    Installed by the test bootstrap in place of the stdout handler; it
    formats through the same ``JsonFormatter``, so a captured line is
    exactly the line production would have written.
    """

    def __init__(self) -> None:
        """Prepare an empty capture buffer."""
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Append one formatted line to the buffer.

        Args:
            record: The record to capture.
        """
        self.lines.append(self.format(record))


def _stdout_json_handler() -> logging.Handler:
    """Return the boot handler: JSON lines to stdout."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(JsonFormatter())
    return handler


def _repoint_server_loggers() -> None:
    """Point the ASGI server's own loggers at the root handler.

    uvicorn installs handlers of its own on ``uvicorn``, ``uvicorn.error``
    and ``uvicorn.access`` and turns propagation off, which would put
    non-JSON lines on stdout next to ours. Clearing their handlers and
    propagating to the root makes the whole process speak one log format.
    """
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True


def configure_logging() -> None:
    """Configure the process logging once, as JSON to stdout.

    Leaves the handlers untouched when the test bootstrap has installed a
    capture handler, so tests keep asserting on captured lines and boot
    does not fight the bootstrap over the root logger.
    """
    root = logging.getLogger()
    if any(isinstance(handler, CaptureHandler) for handler in root.handlers):
        return
    root.handlers.clear()
    root.addHandler(_stdout_json_handler())
    root.setLevel(logging.INFO)
    _repoint_server_loggers()


def install_capture_logging() -> CaptureHandler:
    """Replace the root handlers with one capturing handler, for tests.

    Returns:
        The installed handler, whose ``lines`` carry the formatted lines.
    """
    root = logging.getLogger()
    root.handlers.clear()
    handler = CaptureHandler()
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    _repoint_server_loggers()
    return handler
