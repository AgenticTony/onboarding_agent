"""The streaming upload flow (WO-16 AC-1, AC-2, AC-3, AC-6).

A client's file travels from the request body to quarantine storage
while it streams. The route never lets the web framework parse the
form: ``UploadFile`` spools parts over a megabyte to disk, which
AC-1 forbids, so the request's raw chunks are fed straight into
python-multipart's parser and the file part's bytes are relayed into
the storage PUT as they arrive.

What is held, exactly, and why (the honest bound AC-1 asks to be
stated): for the relayed types — PDF, TXT, CSV — the process holds
one request chunk (whatever the server's chunk size is; the tests
send 64 KiB), the parser's own small buffers, a head buffer of at
most 64 bytes for the signature check, an incremental UTF-8
decoder's few pending bytes, and up to four 64 KiB chunks queued in
front of the storage PUT (the backpressure bound): well under half
a megabyte, for the lifetime of one request. The proofs for the
other types need the whole content — an image's pixel cap is judged
on the header but its structure walk needs every byte, and a DOCX or
XLSX is proven by its ZIP central directory, which sits at the end
of the file — so images and OOXML containers are held whole, in
memory, never on disk, bounded by the size limit the streaming
already enforces (4 MiB by default), for the duration of one
request, and freed the moment the storage PUT takes them.

The declared size arrives as a form field before the file part and
becomes the PUT's explicit ``Content-Length``: the length Storage
needs without a buffer. A declared size over the limit is refused
before any file byte is read; a body that disagrees with it in
either direction is refused with 413, and so is a body that simply
ends before the file part does — an object already opened for any
of them is deleted. The content hash is computed while streaming
and is the retry identity: a repeat upload of the same content
returns the existing row, deletes the duplicate object it wrote,
and re-offers the scan job — healing a row that lost its own.

Three availability rules hold the whole path. One upload holds one
in-flight slot — and one slot of its user's share of them — and
runs its storage exchanges on a dedicated executor, never the
application's shared request pool: a client holding uploads open
can neither stall every authenticated request, nor slip past the
bound or its share (429 with a retry hint), nor hold a slot past
the body timeout, which ends every upload within its budget of
taking the slot, whatever the client does (408). The row commits before
its scan job is offered, so a worker that claims the job always
finds the row it scans; an offer that fails removes the row it was
for, scoped by its tenant, and the object follows it out — the
failure order is object, then row, then job, and every refusal
cleans up everything before it.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import dataclasses
import hashlib
import logging
import queue
import threading
import uuid
from concurrent import futures
from functools import partial
from typing import Final

import filetype
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from app.auth.principals import Principal
from app.core.config import Settings
from app.documents import validation
from app.integrations import storage as storage_seam
from app.integrations.storage import StorageError
from app.jobs import queue as job_queue
from app.models import Document

logger = logging.getLogger(__name__)

#: The declared types whose bytes are relayed into the storage PUT
#: while they stream: their proofs complete on the head or the pass.
RELAYED_TYPES: Final[frozenset[str]] = frozenset({"pdf", "txt", "csv"})

#: The declared types held whole for their proof: an image's
#: structure walk and an OOXML container's central directory.
HELD_TYPES: Final[frozenset[str]] = frozenset({
    "png", "jpg", "docx", "xlsx"})

#: How many bytes of head the signature checks need at most.
_HEAD_BYTES: Final = 64

#: The queue depth in front of the storage PUT: the backpressure
#: bound on in-flight bytes per upload.
_PIPE_DEPTH: Final = 4

#: The chunk size the relay slices into, bounding one queue slot.
_RELAY_CHUNK: Final = 64 * 1024

#: How long the PUT's body iterator waits for one chunk before
#: giving up, seconds — a feeder that died must not hang a worker.
_PIPE_GET_TIMEOUT: Final = 30.0

#: The slice the PUT's body iterator waits in before re-checking the
#: abort flag, seconds — an abort is seen within one slice, not one
#: budget.
_PIPE_POLL_SECONDS: Final = 0.25

#: The most bytes the declared-size field may occupy: a decimal byte
#: count never needs more, so a longer field is not a size and is
#: refused before it can be buffered.
_SIZE_FIELD_MAX_BYTES: Final = 32

#: The scan job's kind and attempt budget (AC-4, AC-6). Five
#: attempts ride out about 75 seconds of continuous storage outage
#: under the queue's back-off curve (waits of 5, 10, 20 and 40 s
#: between them); anything longer parks the job dead, which stays
#: WO-29's to requeue, as the order says.
SCAN_KIND: Final = "scan.document"
SCAN_MAX_ATTEMPTS: Final = 5

#: The one refusal message for every type lie; static, so no
#: client-claimed name or byte ever rides in an error.
_TYPE_LIE = (
    "The file's content does not match its declared type, or the"
    " type is not one this portal accepts.")

#: Text in another encoding is a real text file, so its refusal names
#: the rule and the way out instead of accusing it of a false type.
#: Excel's plain CSV format on Windows is the common case.
_NOT_UTF8 = (
    "Text and CSV files must be saved as UTF-8. In Excel, save the"
    " sheet as \"CSV UTF-8\" and upload it again.")


class UploadRejected(Exception):
    """One refusal on the upload path, with a static message.

    Attributes:
        status_code: The HTTP status the route answers with.
        code: The machine error code.
        message: The human message; never repeats client input.
        response_headers: Extra response headers the refusal
            carries — the ``Retry-After`` hint on the in-flight
            bound's 429 — or ``None``.
    """

    def __init__(
            self, status_code: int, code: str, message: str, *,
            response_headers: dict[str, str] | None = None) -> None:
        """Hold the refusal's answer.

        Args:
            status_code: The HTTP status.
            code: The machine code.
            message: The static human message.
            response_headers: Extra response headers, when the
                refusal carries any.
        """
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.response_headers = response_headers


class _Aborted(Exception):
    """The PUT's body iterator was told to stop early."""


class _Pipe:
    """A bounded queue feeding the storage PUT's body iterator.

    The async side offers chunks; a full queue is the backpressure —
    when Storage is slower than the client, the queue fills and the
    request stops reading. The consumer (the PUT's worker thread)
    pulls in short slices and re-checks the abort flag, and the
    PUT's exit sets that flag, so a consumer that dies releases the
    feeder instead of leaving it blocked on a full queue — and a
    feeder that refuses releases the consumer the same way. Every
    piece the consumer takes also wakes the feeder at once (through
    the loop the pipe is attached to), so a full queue costs the
    relay a wakeup, not a poll slice per piece. The slices remain
    as the fallback: a stalled exchange never pins anything
    forever, and the pull gives up after its budget.
    """

    def __init__(self) -> None:
        """Hold the bounded queue and the abort flag."""
        self._queue: queue.Queue[bytes | None] = queue.Queue(
            maxsize=_PIPE_DEPTH)
        self._aborted = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._consumed = asyncio.Event()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Remember the loop the feeder waits on.

        Args:
            loop: The event loop driving this upload; the consumer
                thread wakes the feeder through it.
        """
        self._loop = loop

    def clear_consumed(self) -> None:
        """Arm the consumed signal (the feeder, on the loop)."""
        self._consumed.clear()

    async def wait_consumed(self) -> None:
        """Wait for the consumer's next take (the feeder)."""
        await self._consumed.wait()

    def _wake_feeder(self) -> None:
        """Signal the feeder that the queue has space, from any thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._consumed.set)

    def offer(self, chunk: bytes | None) -> bool:
        """Try to push one chunk without waiting.

        Args:
            chunk: The chunk, or ``None`` to end the body.

        Returns:
            True when the chunk was queued; ``False`` when the queue
            was full — the caller waits a slice and tries again.
        """
        try:
            self._queue.put_nowait(chunk)
            return True
        except queue.Full:
            return False

    def abort(self) -> None:
        """Stop the body mid-stream; never blocks."""
        self._aborted.set()

    @property
    def aborted(self) -> bool:
        """Return whether the body has been aborted."""
        return self._aborted.is_set()

    def __iter__(self) -> _Pipe:
        """Return the body iterator the PUT consumes."""
        return self

    def __next__(self) -> bytes:
        """Return the next chunk, or stop.

        Raises:
            _Aborted: When the feeder aborted the body, or when no
                chunk arrived for the whole wait budget — a feeder
                that died must not hang a worker.
        """
        waited = 0.0
        while True:
            if self._aborted.is_set():
                raise _Aborted() from None
            try:
                item = self._queue.get(timeout=_PIPE_POLL_SECONDS)
            except queue.Empty:
                waited += _PIPE_POLL_SECONDS
                if waited >= _PIPE_GET_TIMEOUT:
                    raise _Aborted() from None
                continue
            if item is None:
                raise StopIteration
            if self._aborted.is_set():
                raise _Aborted() from None
            self._wake_feeder()
            return item


#: The dedicated executor every storage exchange of the upload path
#: runs on. It is deliberately not the application's shared thread
#: pool: a storage exchange lasts as long as the request does, and
#: a stalled upload must not consume a thread every authenticated
#: request depends on. Sized generously over the in-flight bound so
#: the bound's own exchanges never queue behind each other.
_executor: futures.ThreadPoolExecutor | None = None
_executor_lock = threading.Lock()


def _storage_executor() -> futures.ThreadPoolExecutor:
    """Return the process's storage executor, creating it once.

    Returns:
        The one bounded executor for the upload path's storage
        exchanges.
    """
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = futures.ThreadPoolExecutor(
                max_workers=32, thread_name_prefix="portal-storage")
        return _executor


_slots: threading.BoundedSemaphore | None = None
_slots_lock = threading.Lock()
_in_flight_count = 0
_in_flight_bound: int | None = None


def _in_flight_slot(limit: int) -> bool:
    """Try to take one upload-in-flight slot, without waiting.

    Args:
        limit: The setting's bound, sizing the semaphore on first
            use.

    Returns:
        True when a slot was taken; ``False`` when the bound is
        full — the caller refuses with 429 rather than queueing,
        because a queued upload would hold its connection anyway.
    """
    global _slots, _in_flight_count, _in_flight_bound
    with _slots_lock:
        # the bound is sized on first use and re-sized only when a
        # different limit arrives with nothing in flight — the one
        # caller that changes limits mid-process is a test
        if (_slots is None
                or (_in_flight_bound != limit and _in_flight_count == 0)):
            _slots = threading.BoundedSemaphore(limit)
            _in_flight_bound = limit
            _in_flight_count = 0
        acquired = _slots.acquire(blocking=False)
        if acquired:
            _in_flight_count += 1
    return acquired


def _release_in_flight_slot() -> None:
    """Return one upload-in-flight slot."""
    global _in_flight_count
    with _slots_lock:
        if _slots is not None:
            _slots.release()
            _in_flight_count -= 1


def in_flight_usage() -> tuple[int | None, dict[uuid.UUID, int]]:
    """Return the free global slots and each user's open uploads.

    The tests' proof that every holding attack ends with both
    counts back where they started.

    Returns:
        The count of free global slots (``None`` before the first
        upload sized the bound), and a copy of the per-user counts.
    """
    with _slots_lock:
        free = (None if _in_flight_bound is None
                else _in_flight_bound - _in_flight_count)
        return free, dict(_user_slots)


#: One user's open uploads, counted: the per-user share of the
#: in-flight bound. Entries vanish at zero, so the mapping tracks
#: active uploaders, not every user who ever uploaded.
_user_slots: dict[uuid.UUID, int] = {}


def _take_user_slot(user: uuid.UUID, limit: int) -> bool:
    """Try to take one of *user*'s share of the in-flight slots.

    Args:
        user: The verified principal's user id.
        limit: The setting's per-user share.

    Returns:
        True when the user's count is below the share and was
            raised; ``False`` when the share is full — one user
            maxing their share never takes the whole bound with
            them.
    """
    with _slots_lock:
        current = _user_slots.get(user, 0)
        if current >= limit:
            return False
        _user_slots[user] = current + 1
        return True


def _release_user_slot(user: uuid.UUID) -> None:
    """Return one of *user*'s in-flight uploads."""
    with _slots_lock:
        current = _user_slots.get(user, 0)
        if current <= 1:
            _user_slots.pop(user, None)
        else:
            _user_slots[user] = current - 1


def _split_header_params(value: str) -> list[str]:
    """Split a header value on semicolons, outside quotes only.

    Args:
        value: The header value after the main token.

    Returns:
        The parameter pieces, quotes intact.
    """
    pieces: list[str] = []
    current: list[str] = []
    quoted = False
    escaped = False
    for character in value:
        if escaped:
            current.append(character)
            escaped = False
            continue
        if character == "\\" and quoted:
            current.append(character)
            escaped = True
            continue
        if character == '"':
            quoted = not quoted
            current.append(character)
            continue
        if character == ";" and not quoted:
            pieces.append("".join(current))
            current = []
            continue
        current.append(character)
    pieces.append("".join(current))
    return pieces


def _decode_header(raw: bytes) -> str:
    """Decode one complete header fragment, UTF-8 first.

    Browsers send a multipart file name as raw UTF-8; a header that
    is not valid UTF-8 falls back to latin-1, which never fails and
    matches what a strictly-latin-1 client would have sent.

    Args:
        raw: The joined bytes of one header name or value.

    Returns:
        The decoded text.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _unquote(value: str) -> str:
    """Return one parameter's value, quotes and escapes removed.

    Args:
        value: The raw piece after ``=``.

    Returns:
        The unquoted, unescaped string.
    """
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        inner = value[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\")
    return value


def _content_disposition(headers: dict[str, str]) -> dict[str, str]:
    """Return the Content-Disposition parameters of one part.

    Args:
        headers: The part's headers, lower-cased by name.

    Returns:
        The parsed parameters — ``name`` and ``filename`` among
        them; empty when the header is missing.
    """
    raw = headers.get("content-disposition")
    if not raw:
        return {}
    pieces = _split_header_params(raw)
    if not pieces:
        return {}
    parameters: dict[str, str] = {}
    for piece in pieces[1:]:
        key, sep, value = piece.partition("=")
        if sep:
            parameters[key.strip().lower()] = _unquote(value)
    return parameters


def _boundary(content_type: str) -> bytes:
    """Return the multipart boundary the request declared.

    Args:
        content_type: The request's Content-Type header.

    Returns:
        The boundary, as bytes for the parser.

    Raises:
        UploadRejected: 415 when the type is not multipart form
            data or carries no usable boundary.
    """
    main, _, remainder = content_type.partition(";")
    if main.strip().lower() != "multipart/form-data":
        raise UploadRejected(
            415, "unsupported_media_type",
            "Uploads must arrive as multipart/form-data.")
    for piece in _split_header_params(remainder):
        key, sep, value = piece.partition("=")
        if sep and key.strip().lower() == "boundary":
            boundary = _unquote(value)
            if boundary:
                return boundary.encode()
    raise UploadRejected(
        415, "unsupported_media_type",
        "The multipart body carries no boundary.")


class _RelayText:
    """The streaming proof for the text family.

    The head must prove nothing but text (no PDF, image or ZIP
    signature in the first bytes), no chunk may carry a NUL, and the
    whole must decode as UTF-8 — proven incrementally, so the bytes
    never wait anywhere to be judged.
    """

    def __init__(self) -> None:
        """Hold the pending head and the incremental decoder."""
        self._head = b""
        self._head_checked = False
        self._decoder = codecs.getincrementaldecoder("utf-8")()

    def feed(self, chunk: bytes) -> None:
        """Judge one chunk as it passes.

        Args:
            chunk: The bytes passing through.

        Raises:
            UploadRejected: 415 the moment the content proves itself
                not text.
        """
        if not self._head_checked:
            self._head += chunk[:_HEAD_BYTES - len(self._head)]
            if len(self._head) >= _HEAD_BYTES:
                self._check_head()
        if b"\x00" in chunk:
            raise UploadRejected(415, "unsupported_media_type", _TYPE_LIE)
        try:
            self._decoder.decode(chunk)
        except UnicodeDecodeError as error:
            raise UploadRejected(
                415, "unsupported_text_encoding", _NOT_UTF8) from error

    def finish(self) -> str:
        """Complete the proof and return the sniffed type.

        Returns:
            ``text``.

        Raises:
            UploadRejected: 415 when a short file's head proves a
                non-text type, or a multibyte sequence was cut off.
        """
        if not self._head_checked:
            self._check_head()
        try:
            self._decoder.decode(b"", final=True)
        except UnicodeDecodeError as error:
            raise UploadRejected(
                415, "unsupported_text_encoding", _NOT_UTF8) from error
        return "text"

    def _check_head(self) -> None:
        """Refuse a head that carries a non-text signature."""
        self._head_checked = True
        if not self._head:
            return
        if self._head[:4] == b"PK\x03\x04":
            raise UploadRejected(415, "unsupported_media_type", _TYPE_LIE)
        guess = filetype.guess(self._head)
        if guess is not None and guess.mime in (
                "application/pdf", "image/png", "image/jpeg"):
            raise UploadRejected(415, "unsupported_media_type", _TYPE_LIE)


class _RelayPdf:
    """The streaming proof for PDF: the head must be the signature."""

    def __init__(self) -> None:
        """Hold the pending head."""
        self._head = b""
        self._checked = False

    def feed(self, chunk: bytes) -> None:
        """Judge one chunk as it passes.

        Args:
            chunk: The bytes passing through.

        Raises:
            UploadRejected: 415 once the head proves the content is
                not a PDF.
        """
        if self._checked:
            return
        self._head += chunk
        if len(self._head) >= 5:
            self._checked = True
            if not self._head.startswith(b"%PDF-"):
                raise UploadRejected(
                    415, "unsupported_media_type", _TYPE_LIE)

    def finish(self) -> str:
        """Complete the proof and return the sniffed type.

        Returns:
            ``pdf``.

        Raises:
            UploadRejected: 415 when a file too short to carry the
                signature was declared a PDF.
        """
        if not self._checked:
            self._checked = True
            if not self._head.startswith(b"%PDF-"):
                raise UploadRejected(
                    415, "unsupported_media_type", _TYPE_LIE)
        return "pdf"


class _Collector:
    """The multipart callbacks that carry one upload through.

    Everything the parser learns lands here; the async loop drains
    ``relay_pending`` after every chunk it feeds, which is how the
    file's bytes move from the request to the PUT without ever being
    awaited from inside a parser callback.
    """

    def __init__(self, *, limit: int) -> None:
        """Hold the upload's state machine.

        Args:
            limit: The size limit, from the settings.
        """
        self._limit = limit
        self._header_name: list[bytes] = []
        self._header_value: list[bytes] = []
        self._headers: dict[str, str] = {}
        self._part_name: str | None = None
        self._size_bytes = bytearray()
        self.size: int | None = None
        self.file_started = False
        self.file_finished = False
        self.filename: str | None = None
        self.declared_type: str | None = None
        self.relay: _RelayText | _RelayPdf | None = None
        self.relay_pending: list[bytes] = []
        self.held = bytearray()
        self.count = 0
        self.hasher = hashlib.sha256()

    # -- the parser's callbacks -----------------------------------------
    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        """Receive one header-name fragment.

        A name arriving means the previous header's value is
        complete, so it is flushed first — a part carries several
        headers and they would otherwise concatenate.
        """
        if self._header_value:
            self._flush_header()
        self._header_name.append(data[start:end])

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        """Receive one header-value fragment."""
        self._header_value.append(data[start:end])

    def on_headers_finished(self) -> None:
        """Close the part's headers and decide what the part is."""
        self._flush_header()
        parameters = _content_disposition(self._headers)
        self._part_name = parameters.get("name")
        if self._part_name == "file":
            self._begin_file(parameters.get("filename"))

    def on_part_begin(self) -> None:
        """Open one part; its headers arrive next."""
        self._headers = {}
        self._part_name = None

    def _flush_header(self) -> None:
        """Fold the accumulated name and value into the part's headers.

        The fragments are bytes, because a UTF-8 sequence can split
        across callbacks; they are joined and decoded once, UTF-8
        first — the way browsers send file names (ADR-015's second
        language is Swedish, and å ä ö must survive) — with latin-1
        as the fallback for a header that genuinely is not UTF-8.
        """
        if self._header_name:
            name = _decode_header(b"".join(self._header_name))
            value = _decode_header(b"".join(self._header_value))
            self._headers[name.strip().lower()] = value.strip()
        self._header_name = []
        self._header_value = []

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        """Receive one fragment of the current part's content.

        Raises:
            UploadRejected: 422 when the declared-size field alone
                has grown past any number's length — a field that
                big is not a size, and must not be buffered.
        """
        chunk = data[start:end]
        if self._part_name == "size":
            self._size_bytes.extend(chunk)
            if len(self._size_bytes) > _SIZE_FIELD_MAX_BYTES:
                raise UploadRejected(
                    422, "validation_error",
                    "The declared size must be a number of bytes.")
        elif self.file_started and not self.file_finished:
            self._feed_file(chunk)

    def on_part_end(self) -> None:
        """Close one part.

        The size field's and the file's proofs complete here.
        """
        if self._part_name == "size":
            self.feed_size(self._size_bytes.decode("latin-1"))
            self._size_bytes = bytearray()
        elif self.file_started and not self.file_finished:
            self._finish_file()
        self._part_name = None

    def on_end(self) -> None:
        """The whole body ended; nothing to carry."""

    # -- the file part ----------------------------------------------------
    def _begin_file(self, filename: str | None) -> None:
        """Open the file part: name, type and strategy decided now.

        Raises:
            UploadRejected: For a second file part (400), a missing
                file name (422), a name this portal refuses (400),
                a declared type outside the allowed set (415), or a
                declared size that was never stated before the file
                (422) or is over the limit (413).
        """
        if self.file_started:
            raise UploadRejected(
                400, "invalid_request", "One upload carries one file.")
        if filename is None:
            raise UploadRejected(
                422, "validation_error",
                "The file part carries no file name.")
        _, extension = validation.validate_name(filename)
        if extension not in validation.ALLOWED_EXTENSIONS:
            raise UploadRejected(
                415, "unsupported_media_type", _TYPE_LIE)
        if self.size is None:
            raise UploadRejected(
                422, "validation_error",
                "The declared size must arrive before the file part.")
        if self.size > self._limit:
            raise UploadRejected(
                413, "payload_too_large",
                "The file exceeds this portal's upload size limit.")
        self.filename = filename
        self.declared_type = extension
        self.file_started = True
        if extension in RELAYED_TYPES:
            self.relay = (
                _RelayPdf() if extension == "pdf" else _RelayText())

    def _feed_file(self, chunk: bytes) -> None:
        """Move one fragment of the file through its strategy.

        Raises:
            UploadRejected: 413 the moment the streamed bytes pass
                the declared size; 415 when a relayed type's proof
                fails on the passing bytes.
        """
        self.count += len(chunk)
        if self.count > (self.size if self.size is not None else 0):
            raise UploadRejected(
                413, "payload_too_large",
                "The request body does not match its declared size.")
        self.hasher.update(chunk)
        if self.relay is not None:
            self.relay.feed(chunk)
            # sliced here, not at the drain: a single large request
            # chunk must never sit whole in front of the PUT
            self.relay_pending.extend(_slice_for_relay(chunk))
        else:
            self.held.extend(chunk)

    def _finish_file(self) -> None:
        """Complete the file part's streaming checks.

        Raises:
            UploadRejected: 413 when the streamed count disagrees
                with the declared size.
        """
        self.file_finished = True
        if self.count != self.size:
            raise UploadRejected(
                413, "payload_too_large",
                "The request body does not match its declared size.")

    # -- the size field ----------------------------------------------------
    def feed_size(self, raw: str) -> None:
        """Judge the declared size field.

        Args:
            raw: The size field's value.

        Raises:
            UploadRejected: 422 when the value is not a non-negative
                integer, or the field arrived after the file part.
        """
        if self.file_started:
            raise UploadRejected(
                422, "validation_error",
                "The declared size must arrive before the file part.")
        try:
            size = int(raw.strip())
        except ValueError as error:
            raise UploadRejected(
                422, "validation_error",
                "The declared size must be a number of bytes.") from error
        if size < 0:
            raise UploadRejected(
                422, "validation_error",
                "The declared size must be a number of bytes.")
        self.size = size


def _slice_for_relay(chunk: bytes) -> list[bytes]:
    """Return one chunk sliced to the relay bound."""
    if len(chunk) <= _RELAY_CHUNK:
        return [chunk]
    return [chunk[at:at + _RELAY_CHUNK]
            for at in range(0, len(chunk), _RELAY_CHUNK)]


def _mime_for_relay(collector: _Collector) -> str:
    """Return the content type a relay's PUT opens with."""
    if isinstance(collector.relay, _RelayText):
        return validation.MIME_BY_TYPE["text"]
    return validation.MIME_BY_TYPE["pdf"]


async def receive_upload(
    *,
    request: Request,
    session: Session,
    principal: Principal,
    project_id: uuid.UUID,
    settings: Settings,
) -> tuple[int, dict[str, object]]:
    """Stream one upload from the request into quarantine storage.

    One upload holds one in-flight slot — and one slot of its user's
    share of them — for its whole lifetime, runs its storage
    exchanges on the dedicated executor, and ends within the body
    timeout of taking its slots whatever the client does: a client
    holding uploads open can neither take the API's request pool
    hostage, nor slip past the bound (429 with a retry hint), nor
    keep its slot for longer than the timeout allows (408).

    Args:
        request: The request carrying the multipart body.
        session: The request session bound to the principal — the
            row is inserted under row-level security, as the client.
        principal: The verified principal; the uploader of record.
        project_id: The project the document belongs to.
        settings: The application settings: the limit, the pixel
            cap, the bounds and timeouts, and the bucket name.

    Returns:
        The response's status code (201 for a new document, 200 for
        a repeat of content the project already holds) and its body.

    Raises:
        UploadRejected: Every refusal on the upload path, each with
            a static message — the 429s over the in-flight bound or
            the user's share, and the 408 past the body timeout.
        StorageError: When Storage is unconfigured, unreachable or
            unusable — the route answers 503, and no row exists.
    """
    if not _in_flight_slot(settings.upload_max_in_flight):
        raise UploadRejected(
            429, "too_many_requests",
            "Too many uploads are in flight; retry shortly.",
            response_headers={"Retry-After": "5"})
    if not _take_user_slot(
            principal.user_id, settings.upload_max_in_flight_per_user):
        _release_in_flight_slot()
        raise UploadRejected(
            429, "too_many_requests",
            "Too many of this account's uploads are in flight;"
            " retry shortly.",
            response_headers={"Retry-After": "5"})
    try:
        return await _stream_upload(
            request=request, session=session, principal=principal,
            project_id=project_id, settings=settings)
    finally:
        _release_user_slot(principal.user_id)
        _release_in_flight_slot()


async def _stream_upload(
    *,
    request: Request,
    session: Session,
    principal: Principal,
    project_id: uuid.UUID,
    settings: Settings,
) -> tuple[int, dict[str, object]]:
    """Carry one in-flight-slot-held upload through, start to row.

    Raises:
        UploadRejected: Every refusal on the upload path.
        StorageError: On any storage failure — the route answers
            503, and no row exists.
    """
    from python_multipart import MultipartParser
    from python_multipart.exceptions import MultipartParseError

    boundary = _boundary(request.headers.get("content-type", ""))
    collector = _Collector(limit=settings.upload_max_bytes)
    parser = MultipartParser(boundary, {
        "on_header_field": collector.on_header_field,
        "on_header_value": collector.on_header_value,
        "on_headers_finished": collector.on_headers_finished,
        "on_part_begin": collector.on_part_begin,
        "on_part_data": collector.on_part_data,
        "on_part_end": collector.on_part_end,
        "on_end": collector.on_end,
    })
    client = storage_seam.get_storage()
    bucket = settings.storage_bucket
    organisation_id = principal.organisation_id
    key = (f"quarantine/{organisation_id}/{project_id}/"
           f"{validation.generated_object_name()}")
    executor = _storage_executor()
    loop = asyncio.get_running_loop()
    pipe: _Pipe | None = None
    put_future: asyncio.Future[None] | None = None
    object_written = False
    keep_object = False

    def _run_upload(body_pipe: _Pipe, length: int,
                    content_type: str) -> None:
        """Run one PUT on the executor.

        Its exit always aborts the pipe, so a dead consumer releases
        the feeder at once — and whatever killed it leaves this
        module as the one typed error the route knows: no raw
        internal exception can escape the upload path as a 500.
        """
        try:
            client.upload(
                bucket, key, iter(body_pipe),
                length=length, content_type=content_type)
        except StorageError:
            raise
        except Exception as error:
            raise StorageError(
                f"the storage exchange failed:"
                f" {type(error).__name__}") from error
        finally:
            body_pipe.abort()

    async def _feed(chunk: bytes | None, *, deadline: float) -> None:
        """Offer one chunk, woken by the consumer, deadline-bounded.

        Raises:
            UploadRejected: 408 when the body deadline passes while
                the pipe is full — the refusal arrives by the
                deadline, not the pipe's own backstop.
            _Aborted: When the pipe aborted while waiting — the
                consumer is gone; the caller surfaces the PUT's own
                error.
        """
        waited = 0.0
        while True:
            if put_future is not None and put_future.done():
                # the PUT's own failure is the refusal
                await put_future
            assert pipe is not None
            if pipe.offer(chunk):
                return
            if pipe.aborted:
                raise _Aborted() from None
            if loop.time() >= deadline:
                raise UploadRejected(
                    408, "upload_timeout",
                    "The upload did not complete within the body"
                    " time budget.") from None
            # wake on the consumer's next take; the slice is only
            # the fallback for a lost or racing wakeup
            pipe.clear_consumed()
            if pipe.offer(chunk):
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    pipe.wait_consumed(),
                    timeout=_PIPE_POLL_SECONDS)
            waited += _PIPE_POLL_SECONDS
            if waited >= _PIPE_GET_TIMEOUT:
                raise _Aborted() from None

    async def _open_put(length: int, content_type: str) -> None:
        """Open the storage PUT on the pipe, in the executor."""
        nonlocal pipe, put_future
        pipe = _Pipe()
        pipe.attach_loop(loop)
        put_future = loop.run_in_executor(
            executor, partial(
                _run_upload, pipe, length, content_type))

    async def _put_whole(data: bytes, content_type: str) -> None:
        """Upload held content as one exchange on the executor."""
        nonlocal object_written
        await loop.run_in_executor(
            executor, partial(
                client.upload, bucket, key, iter([data]),
                length=len(data), content_type=content_type))
        object_written = True

    async def _delete_partial() -> None:
        """Delete the partial object of a refused or failed attempt."""
        with contextlib.suppress(StorageError):
            await loop.run_in_executor(
                executor, partial(client.delete, bucket, key))

    async def _reap_put() -> None:
        """Await an opened PUT, swallowing its failure.

        The caller is already refusing, and the abort's noise is not
        the refusal.
        """
        if put_future is not None:
            with contextlib.suppress(Exception):
                await put_future

    async def _abandon() -> None:
        """Abort an opened PUT and delete the partial object.

        Once a row may name the object, the object is the record: a
        refusal after that point deletes nothing. A file no row names
        is a leftover; a row whose file is gone is a lost document.
        """
        if pipe is not None:
            pipe.abort()
            await _reap_put()
        if not keep_object and (object_written or put_future is not None):
            await _delete_partial()

    # the body deadline: an absolute moment, armed HERE — when the
    # request already holds its slots, before the first read — that
    # the whole body phase must beat. A body that never begins
    # holds a slot exactly as long as one that trickles, so both
    # are answered with 408 inside the budget.
    deadline = loop.time() + settings.upload_body_timeout_seconds

    def _remaining() -> float:
        return deadline - loop.time()

    try:
        try:
            stream = request.stream().__aiter__()
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        stream.__anext__(), timeout=_remaining())
                except TimeoutError as error:
                    raise UploadRejected(
                        408, "upload_timeout",
                        "The upload did not complete within the body"
                        " time budget.") from error
                except StopAsyncIteration:
                    break
                try:
                    parser.write(chunk)
                except MultipartParseError as error:
                    raise UploadRejected(
                        400, "invalid_request",
                        "The multipart body is malformed.") from error
                if (pipe is None and collector.file_started
                        and collector.relay is not None
                        and collector.count > 0
                        and collector.size is not None):
                    # opened as soon as the first file bytes have
                    # passed the parser — the same write may have
                    # finished the part, which changes nothing about
                    # the relay
                    await _open_put(
                        collector.size, _mime_for_relay(collector))
                while collector.relay_pending:
                    piece = collector.relay_pending.pop(0)
                    await _feed(piece, deadline=deadline)
        except ClientDisconnect as error:
            # the client is gone; the cleanup has run and the
            # refusal is quiet — no traceback for a dead connection
            raise UploadRejected(
                413, "payload_too_large",
                "The request body ended before its declared"
                " size.") from error
        try:
            parser.finalize()
        except MultipartParseError as error:
            raise UploadRejected(
                400, "invalid_request",
                "The multipart body is malformed.") from error
        if collector.file_started and not collector.file_finished:
            # the body ended before the file part did: never a
            # complete upload, whatever the byte count says
            if collector.count != collector.size:
                raise UploadRejected(
                    413, "payload_too_large",
                    "The request body does not match its declared"
                    " size.")
            raise UploadRejected(
                400, "invalid_request",
                "The multipart body ended before the file part"
                " ended.")
        if collector.filename is None:
            raise UploadRejected(
                422, "validation_error", "The upload carries no file part.")

        sniffed_type: str
        if collector.relay is not None:
            sniffed_type = collector.relay.finish()
            if pipe is None:
                # a relayed file that produced no chunks: an empty
                # text file is the only shape that reaches here
                await _open_put(0, validation.MIME_BY_TYPE[sniffed_type])
            await _feed(None, deadline=deadline)
            assert put_future is not None
            await put_future
            object_written = True
        else:
            data = bytes(collector.held)
            collector.held = bytearray()
            # the proof of a held type — the sniff, which reads a
            # container's whole directory, and the image decode —
            # is client-sized CPU work and runs on the executor,
            # never the event loop: no other request waits out a
            # client's picture
            sniffed_type = await loop.run_in_executor(
                executor,
                lambda: validation.check_type_match(
                    collector.declared_type or "",
                    validation.sniff(data)))
            if collector.declared_type in ("png", "jpg"):
                await loop.run_in_executor(
                    executor,
                    partial(
                        validation.validate_image, data,
                        pixel_cap=settings.upload_pixel_cap))
            await _put_whole(
                data, validation.MIME_BY_TYPE[sniffed_type])

        digest = collector.hasher.hexdigest()
        document = Document(
            id=uuid.uuid4(),
            organisation_id=organisation_id,
            project_id=project_id,
            uploaded_by_user_id=principal.user_id,
            original_name=collector.filename,
            declared_type=collector.declared_type or "",
            sniffed_type=sniffed_type,
            storage_key=key,
            status="quarantined",
            size_bytes=collector.count,
            content_sha256=digest,
        )
        # the write, the commit and the offer can each wait — on the
        # pool, on a lock — so they run on the executor: on the event
        # loop, that wait would be every request's. Nothing can stop
        # the thread once it runs, so the object is kept until its
        # outcome is known, and a cancelled request still waits for
        # that outcome before its session is closed underneath it.
        keep_object = True
        recording = loop.run_in_executor(
            executor, partial(_record_document, session, document))
        try:
            recorded = await asyncio.shield(recording)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                keep_object = (await recording).keeps_object
            raise
        keep_object = recorded.keeps_object
        if recorded.refusal is not None:
            raise recorded.refusal
        if not keep_object:
            await _delete_partial()
        return recorded.status_code, recorded.body
    except _Aborted as error:
        # an internal cut of the relay: the typed storage failure is
        # the answer, never an unhandled exception
        await _abandon()
        raise StorageError(
            "the storage exchange did not complete") from error
    except validation.Rejection as error:
        # this module's refusals carry their own HTTP answer; the
        # route speaks UploadRejected, so it is translated here with
        # the static message intact
        await _abandon()
        raise UploadRejected(
            error.status_code, error.code, error.message) from error
    except BaseException:
        await _abandon()
        raise


@dataclasses.dataclass(frozen=True)
class _Recorded:
    """What recording one uploaded document came to.

    Attributes:
        keeps_object: Whether a row names, or may name, the object
            this upload wrote. ``False`` lets the caller delete it.
        status_code: The answer's status when nothing was refused.
        body: The answer's body when nothing was refused.
        refusal: The refusal to raise instead of answering.
    """

    keeps_object: bool
    status_code: int = 201
    body: dict[str, object] = dataclasses.field(default_factory=dict)
    refusal: Exception | None = None


def _record_document(session: Session, document: Document) -> _Recorded:
    """Write one document's row, commit it and offer its scan job.

    Synchronous on purpose: it runs on the executor, never on the
    event loop. It touches no storage; what it returns tells the
    caller what the object's fate is.

    Args:
        session: The request session; the row is inserted under
            row-level security, as the client.
        document: The row to write.

    Returns:
        The answer to give, or the refusal to raise, and whether the
        object this upload wrote must be kept.
    """
    document_id = document.id
    organisation_id = document.organisation_id
    project_id = document.project_id
    digest = document.content_sha256
    # rendered before the commit, which expires the row: after a
    # commit whose answer was lost, nothing could be read again
    body = _body(document)
    session.add(document)
    try:
        session.flush()
    except IntegrityError as error:
        # (first, because it is a DBAPIError subclass and the
        # duplicate case is this route's own) the content's hash
        # already exists for this project: a retry of an upload that
        # already landed — return the existing row, let the duplicate
        # object this attempt wrote go, and make sure the existing
        # row's scan job will run: absent, or spent without the
        # document ever being scanned, it is re-offered so the retry
        # heals
        try:
            session.rollback()
            existing = session.scalars(
                select(Document).where(
                    Document.organisation_id == organisation_id,
                    Document.project_id == project_id,
                    Document.content_sha256 == digest,
                )
            ).first()
            if existing is None:
                return _Recorded(keeps_object=False, refusal=error)
            if (existing.status == "quarantined"
                    and existing.scan_verdict is None):
                _retire_spent_scan_job(
                    existing.id, organisation_id, project_id)
            _offer_scan_job(existing.id, organisation_id, project_id)
        except Exception as failure:
            # no row names this attempt's object, whatever went wrong
            return _Recorded(keeps_object=False, refusal=failure)
        return _Recorded(
            keeps_object=False, status_code=200, body=_body(existing))
    except DBAPIError as error:
        # the database refused or failed the write. Only a privilege
        # refusal is a permission answer; everything else — a lost
        # connection, a lock timeout — is an outage. Either way it is
        # explained and logged (class and SQLSTATE only: the
        # statement and its parameters never reach a log line), and
        # the object is cleaned up.
        return _Recorded(
            keeps_object=False, refusal=_row_write_failure(error))
    # the row commits first, so a worker that claims the job always
    # finds the row it scans; the single-writer leg's lock never sees
    # two open writers at once
    try:
        session.commit()
    except DBAPIError as error:
        # a failed commit is not proof that nothing was written: the
        # connection can die after the server committed, while the
        # answer travels back. The database is asked, and only a
        # clear "no such row" lets the object go.
        refusal = _row_write_failure(error)
        with contextlib.suppress(DBAPIError):
            session.rollback()
        recorded = _document_was_recorded(
            document_id, organisation_id, project_id)
        if not recorded:
            return _Recorded(
                keeps_object=recorded is None, refusal=refusal)
    try:
        _offer_scan_job(document_id, organisation_id, project_id)
    except Exception as error:
        # a row must not outlive its missing job: the row just
        # written is removed again — scoped by id, organisation and
        # project on the service path — and the object follows it
        # out. Exception, not BaseException: a shutdown keeps its row
        # and its traceback, and is not a storage failure.
        _remove_document_row(document_id, organisation_id, project_id)
        logger.error(
            "the scan job could not be offered: class=%s",
            type(error).__name__)
        refusal = UploadRejected(
            503, "service_unavailable",
            "The upload could not be recorded; retry shortly.")
        refusal.__cause__ = error
        return _Recorded(keeps_object=False, refusal=refusal)
    return _Recorded(keeps_object=True, body=body)


def _offer_scan_job(
        document_id: uuid.UUID, organisation_id: uuid.UUID,
        project_id: uuid.UUID) -> None:
    """Offer one document's scan job; a repeat offer changes nothing.

    Args:
        document_id: The document to scan.
        organisation_id: The tenant the job belongs to.
        project_id: The project the job belongs to.
    """
    job_queue.offer(
        kind=SCAN_KIND,
        job_key=f"scan:{document_id}",
        organisation_id=organisation_id,
        project_id=project_id,
        max_attempts=SCAN_MAX_ATTEMPTS,
    )


def _document_was_recorded(
        document_id: uuid.UUID, organisation_id: uuid.UUID,
        project_id: uuid.UUID) -> bool | None:
    """Ask, on a fresh connection, whether a document's row exists.

    Args:
        document_id: The row a commit may or may not have written.
        organisation_id: The tenant the row must belong to.
        project_id: The project the row must belong to.

    Returns:
        Whether the row exists; ``None`` when the database could not
        be asked, which is not the same as "no".
    """
    from app.core.database import SessionLocal

    try:
        with SessionLocal() as session:
            return session.scalars(
                select(Document.id).where(
                    Document.id == document_id,
                    Document.organisation_id == organisation_id,
                    Document.project_id == project_id)
            ).first() is not None
    except SQLAlchemyError as error:
        logger.error(
            "a document's commit could not be checked: class=%s",
            type(error).__name__)
        return None


#: The SQLSTATE of a privilege refusal — the one database failure
#: at the row's write that is a permission answer.
_PRIVILEGE_REFUSED = "42501"


def _row_write_failure(error: DBAPIError) -> UploadRejected:
    """Map one row-write database failure to its HTTP refusal.

    Logs the error's class and SQLSTATE — nothing else: the
    statement and its parameters carry client words and never
    reach a log line (invariant 8).

    Args:
        error: The DBAPI error the flush or the commit raised.

    Returns:
        The 403 refusal for a privilege refusal; the honest 503
        for every other database failure.
    """
    sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
    logger.error(
        "the document row's write failed: class=%s sqlstate=%s",
        type(error).__name__, sqlstate)
    if sqlstate == _PRIVILEGE_REFUSED:
        return UploadRejected(
            403, "forbidden",
            "This account may not upload documents.")
    return UploadRejected(
        503, "service_unavailable",
        "The upload could not be recorded; retry shortly.")


def _remove_document_row(
        document_id: uuid.UUID, organisation_id: uuid.UUID,
        project_id: uuid.UUID) -> None:
    """Remove one just-committed document row, scoped by its tenant.

    The offer-failure path's rollback: the row must not outlive its
    missing scan job, so it is deleted on the service path by id,
    organisation and project — nothing else is touched.

    Args:
        document_id: The row to remove.
        organisation_id: The tenant the row must belong to.
        project_id: The project the row must belong to.
    """
    from sqlalchemy import delete as sa_delete

    from app.core.database import SessionLocal

    with SessionLocal() as session:
        landed = session.execute(
            sa_delete(Document).where(
                Document.id == document_id,
                Document.organisation_id == organisation_id,
                Document.project_id == project_id)
        ).rowcount
        session.commit()
    if landed:
        logger.info(
            "a document row was removed: its scan job could not be"
            " offered")


def _retire_spent_scan_job(
        document_id: uuid.UUID, organisation_id: uuid.UUID,
        project_id: uuid.UUID) -> None:
    """Retire a terminal scan job of an unscanned quarantined row.

    A quarantined document with no verdict whose job row is already
    terminal (succeeded or dead) can only exist when something went
    wrong around it; a retry of its content must end with it
    scanned, and the queue's offer is idempotent for a job's whole
    life — so the spent row is removed and the re-offer creates a
    fresh one. Dead-after-attempts from a real scanner verdict
    never reaches here: those rows carry a verdict, and stay
    WO-29's to requeue.

    Args:
        document_id: The unscanned document.
        organisation_id: The tenant the job must belong to.
        project_id: The project the job must belong to.
    """
    from sqlalchemy import delete as sa_delete

    from app.core.database import SessionLocal
    from app.models import Job

    with SessionLocal() as session:
        session.execute(
            sa_delete(Job).where(
                Job.kind == SCAN_KIND,
                Job.job_key == f"scan:{document_id}",
                Job.organisation_id == organisation_id,
                Job.project_id == project_id,
                Job.status.in_(("succeeded", "dead")))
        )
        session.commit()


def _body(document: Document) -> dict[str, object]:
    """Render one document row as the upload response's body."""
    return {
        "id": str(document.id),
        "original_name": document.original_name,
        "status": document.status,
        "sniffed_type": document.sniffed_type,
        "size_bytes": document.size_bytes,
    }
