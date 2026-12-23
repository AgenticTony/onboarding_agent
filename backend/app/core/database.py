"""The database core: URL normalisation, the engine, the two factories.

Exactly two session factories exist (WO-04 AC-2) and this module is the
only place that constructs them. ``SessionLocal`` is the service path —
jobs, boot, scripts, seeding — which runs as the deployment's login role
and scopes every statement itself. ``RequestSessionLocal`` is the
interactive request path: each of its transactions opens as the
``authenticated`` role with the verified subject's claim set, so
row-level security — never a remembered ``WHERE`` — is what isolates one
tenant from another (WO-04 S2; ARCHITECTURE.md §4).

Nothing here connects, reads settings or builds an engine at import
time: the engine appears on the first :func:`get_engine` after a URL is
configured through :func:`configure_database`, and is disposed and
forgotten by :func:`reset_engine`. A session created while nothing is
configured resolves its bind lazily on first use, so a process that
only ever sets ``PORTAL_DATABASE_URL`` — no ``configure_database`` call
— still works, on either factory. A request session is opened only
through :func:`open_request_session` or :func:`bind_request_subject`,
which accept a ``uuid.UUID`` or nothing — an unparsed string is never a
subject.

A failed statement never prints the values it carried (invariant 8).
Every engine the application builds comes from
:func:`create_engine_hiding_parameters`, which is the one place that
calls :func:`sqlalchemy.create_engine`: it builds the engine with
``hide_parameters=True``, so SQLAlchemy's own error names the
statement and not its parameters and its echo never logs them, and it
rewrites what the driver adds — on PostgreSQL the server's message
names the key that collided and prints the failing row. The SQL text
stays, the error keeps its type and its diagnostics, and nothing else
about logging changes.

The subject travels on ``session.info``, not a context variable:
FastAPI runs synchronous dependencies in a thread pool where a
contextvar copy would not reach the session. The ``after_begin``
listener fires at the start of every transaction on a request session —
the first and every later one on the same instance — and sets the role
and the claim with ``SET LOCAL`` semantics, so they hold exactly until
the transaction ends: a pooled connection can never carry a previous
request's identity into the next transaction, because the claim is
written (to the empty string when there is no principal) at every
transaction start, defeating any stale session-level value.

Deployment prerequisites on PostgreSQL, both of which hosted Supabase's
own ``postgres`` role satisfies and the test suite proves live: the
service login role needs ``BYPASSRLS`` for ``SessionLocal`` — the
tenant tables are under ``FORCE ROW LEVEL SECURITY``, which subjects
even their owner to the policies — and it needs membership in
``authenticated`` for ``SET LOCAL ROLE authenticated``; superusers have
both effects by definition. The policy package's provisioning grants
that membership to a non-superuser migration role that lacks it.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import (
    Connection,
    Engine,
    ExceptionContext,
    make_url,
)
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.orm import Session, sessionmaker

PSYCOPG_DRIVERNAME = "postgresql+psycopg"
# The accepted bare Postgres spellings, normalised to the driver above.
_BARE_POSTGRES_DRIVERNAMES = ("postgresql", "postgres")

# SQLSTATEs whose primary message is written about the value the server
# rejected and can therefore quote it: class 22 (Data Exception —
# "invalid input syntax for type uuid: ..." and its kind) and P0001,
# a RAISE EXCEPTION that stated no ERRCODE and so carries free text the
# routine's author composed. Every other server message describes the
# schema, a constraint or the connection's state, and is kept.
_WITHHELD_SQLSTATE_CLASSES = ("22",)
_WITHHELD_SQLSTATES = ("P0001",)

# What replaces a message that could quote a value. Each names why it
# went, so a log line stays honest about what it is missing.
_SERVER_MESSAGE_WITHHELD = (
    "[server message withheld: SQLSTATE {sqlstate} can quote the value"
    " it refused]")
_DRIVER_MESSAGE_WITHHELD = (
    "[driver message withheld: it quotes a value of the statement]")
_UNCHECKED_MESSAGE_WITHHELD = (
    "[message withheld: it could not be checked for the statement's"
    " values]")

# A bound value shorter than this is not worth the driver's own
# explanation its absence would erase: no message quotes a value this
# short in a form anyone could read back.
_SHORTEST_QUOTED_VALUE = 4

# The process's cached engine and the URL it was built from: None until
# a URL is configured and an engine is first requested. Guarded by the
# lock below — FastAPI runs sync dependencies in a thread pool, and two
# concurrent first requests would otherwise race two engines (and two
# connection pools) into existence.
_engine: Engine | None = None
_engine_url: str | None = None
# Reentrant: configure_database holds it while calling get_engine.
_engine_lock = threading.RLock()


def normalize_database_url(url: str) -> str:
    """Return *url* with the Postgres driver made explicit.

    Args:
        url: A database URL in any accepted spelling: ``postgresql://``,
            ``postgres://`` or an already-explicit driver name. Any other
            scheme is returned unchanged for the caller to judge.

    Returns:
        The URL as a string, with ``postgresql`` and ``postgres`` schemes
        rewritten to ``postgresql+psycopg://`` and everything else passed
        through. Rendered with ``hide_password=False``: ``str()`` on a
        URL redacts the password to ``***``, which would corrupt every
        authenticated URL this function returns.
    """
    parsed = make_url(url)
    if parsed.drivername in _BARE_POSTGRES_DRIVERNAMES:
        parsed = parsed.set(drivername=PSYCOPG_DRIVERNAME)
    return parsed.render_as_string(hide_password=False)


def _bound_values(parameters: object) -> Iterator[object]:
    """Yield every single value bound to a statement.

    Args:
        parameters: What the engine handed the cursor: a mapping, a
            sequence, a batch of either for ``executemany``, or a
            nested document. A string or bytes are one value, not a
            sequence of characters.

    Yields:
        The values that are neither mappings nor sequences.
    """
    if isinstance(parameters, Mapping):
        for value in parameters.values():
            yield from _bound_values(value)
    elif isinstance(parameters, Sequence) and not isinstance(
            parameters, (str, bytes, bytearray)):
        for value in parameters:
            yield from _bound_values(value)
    elif parameters is not None:
        yield parameters


def _printed_forms(value: object) -> list[str]:
    """Return how a driver could print *value*: its ``str`` and its ``repr``.

    Args:
        value: One bound value.

    Returns:
        The forms that are not empty. A value whose ``str`` or ``repr``
        raises prints in neither.
    """
    forms: list[str] = []
    for render in (str, repr):
        try:
            form = render(value)
        except Exception:
            continue
        if form:
            forms.append(form)
    return forms


def _quotes_a_bound_value(text: str, parameters: object) -> bool:
    """Return whether *text* holds a value the statement carried.

    Args:
        text: The driver's own message.
        parameters: The statement's bound values.

    Returns:
        True when any of them, as ``str`` or ``repr``, appears in the
        text — except a value too short to be read back as anyone's.
    """
    return any(
        len(form) >= _SHORTEST_QUOTED_VALUE and form in text
        for value in _bound_values(parameters)
        for form in _printed_forms(value))


def _permitted_driver_message(
        context: ExceptionContext) -> str | None:
    """Return what the driver's message may say, or nothing to keep it.

    A driver's message reaches a log record twice — as the first line
    of SQLAlchemy's error and as the exception it chains — and which
    driver wrote it decides what could be in it:

    * the PostgreSQL server's report carries ``DETAIL``, ``HINT`` and
      ``CONTEXT`` lines that quote the statement's values (the key
      that collided, the failing row), and for a data exception its
      primary message quotes the value it refused. The primary message
      is kept — it names the constraint, the column, the relation —
      and only a withheld SQLSTATE's is replaced;
    * a message the driver wrote itself, before or without the server
      (psycopg refuses a NUL on its way out), is kept when it holds
      none of the statement's values;
    * SQLite's messages name constraints and tables, never a bound
      value, and are kept as they are.

    Args:
        context: The error being handled.

    Returns:
        The message to show, or ``None`` when the one written is
        already permitted.

    Raises:
        Exception: Whatever reading the driver's diagnostics raises;
            the caller withholds the message whole when it does.
    """
    driver_error = context.original_exception
    diagnostics = getattr(driver_error, "diag", None)
    if diagnostics is None:
        return None
    primary = diagnostics.message_primary
    if not primary:
        if context.statement is None or not _quotes_a_bound_value(
                str(driver_error), context.parameters):
            return None
        return _DRIVER_MESSAGE_WITHHELD
    # the server's report: the secondary lines are dropped by not being
    # carried over
    sqlstate = diagnostics.sqlstate or ""
    if (sqlstate.startswith(_WITHHELD_SQLSTATE_CLASSES)
            or sqlstate in _WITHHELD_SQLSTATES):
        return _SERVER_MESSAGE_WITHHELD.format(sqlstate=sqlstate)
    return primary


def _withhold_row_values(context: ExceptionContext) -> None:
    """Keep a failed statement's values out of the driver error's message.

    A ``handle_error`` listener on every engine
    :func:`create_engine_hiding_parameters` builds: called once per
    error, after SQLAlchemy has wrapped the driver's exception and
    before it raises it. ``hide_parameters`` has already kept the bound
    values out of that wrapper's own text; this rewrites the driver's
    message, in the wrapper's first line and in the chained exception.

    Only the text changes. Both exceptions keep their identity and
    their type, and the driver error keeps its diagnostics — a caller
    reading ``orig.diag.constraint_name`` or ``sqlstate`` reads what it
    read before.

    Nothing here may raise. A listener that raised would replace the
    database's own error with ours, so a message that cannot be
    examined is withheld whole instead of shown unchecked.

    Args:
        context: The error being handled, carrying the driver's
            exception, SQLAlchemy's wrapper, the statement and its
            parameters.
    """
    driver_error = context.original_exception
    try:
        replacement = _permitted_driver_message(context)
        if replacement is None or replacement == str(driver_error):
            return
        shown = str(driver_error)
        driver_error.args = (replacement,)
        wrapper = context.sqlalchemy_exception
        if wrapper is None or not wrapper.args:
            return
        message = str(wrapper.args[0])
        # SQLAlchemy wrote the first line as the driver error's class
        # and its message; the same text is swapped for the replacement.
        # A first line that does not end that way is not one that can
        # be vouched for, and is withheld whole.
        first = (
            message[: len(message) - len(shown)] + replacement
            if not shown or message.endswith(shown)
            else _UNCHECKED_MESSAGE_WITHHELD)
        wrapper.args = (first, *wrapper.args[1:])
    except Exception:
        with suppress(BaseException):
            driver_error.args = (_UNCHECKED_MESSAGE_WITHHELD,)


def create_engine_hiding_parameters(url: str) -> Engine:
    """Build an engine whose failed statements never print their values.

    The one place the application calls :func:`sqlalchemy.create_engine`.
    The process engine (:func:`_build_engine`) and the migration
    environment (``backend/alembic/env.py``) both come from here, and
    ``test_every_application_engine_hides_statement_values`` holds the
    application to it. Two protections, one per way a value can reach a
    log record:

    * ``hide_parameters=True`` — SQLAlchemy's own error names the
      statement and not its parameters, and the line its engine logs
      with each statement never carries them;
    * :func:`_withhold_row_values` — the driver's message, which on
      PostgreSQL is the server's report, carries no value either.

    Args:
        url: The database URL to build from. Nothing else about the
            engine changes: its pool, its transaction settings and its
            logging are what :func:`sqlalchemy.create_engine` gives.

    Returns:
        The engine. ``create_engine`` connects lazily; nothing opens a
        database here.
    """
    engine = create_engine(url, hide_parameters=True)
    event.listen(engine, "handle_error", _withhold_row_values)
    return engine


def _build_engine(url: str) -> Engine:
    """Build one engine, enforcing SQLite's foreign keys on connect.

    Args:
        url: The normalised URL to build from. The engine connects
            lazily; nothing opens a database here.

    Returns:
        The engine, from :func:`create_engine_hiding_parameters`. On
        SQLite every fresh connection turns the ``PRAGMA foreign_keys``
        enforcement on, so the composite same-organisation foreign keys
        hold through the factories as they do on Postgres.
    """

    def _enforce_sqlite_foreign_keys(
            dbapi_connection: DBAPIConnection, _record: object) -> None:
        """Turn SQLite foreign-key enforcement on for one connection."""
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    engine = create_engine_hiding_parameters(url)
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _enforce_sqlite_foreign_keys)
    return engine


def get_engine() -> Engine:
    """Return the process's engine, building it on first use.

    The URL is the one :func:`configure_database` set, else the
    application setting; an engine is cached per URL and both factories
    are bound to it the moment it is built. Thread-safe: two concurrent
    first users get the one engine, not one each.

    Returns:
        The engine. Nothing has connected yet: engines connect lazily,
        on the first statement.

    Raises:
        RuntimeError: When no URL is configured and the application
            setting is unset — a process that never received a database
            fails here, not with a half-configured session.
    """
    global _engine, _engine_url
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                url = _engine_url
                if url is None:
                    from app.core.config import get_settings

                    settings_url = get_settings().database_url
                    if not settings_url:
                        raise RuntimeError(
                            "no database URL: call configure_database(url)"
                            " or set PORTAL_DATABASE_URL"
                        )
                    url = normalize_database_url(settings_url)
                engine = _build_engine(url)
                SessionLocal.configure(bind=engine)
                RequestSessionLocal.configure(bind=engine)
                _engine_url = url
                _engine = engine
    return _engine


def configure_database(url: str | None) -> None:
    """Point the process at *url*, rebuilding the engine on next use.

    Disposes the previous engine, if any, and unbinds both factories so
    the next session resolves the new engine lazily. Safe at any time;
    nothing connects until a session runs a statement.

    Args:
        url: The database URL, in any accepted spelling; ``None`` or an
            empty string hands the choice back to the application
            setting.
    """
    global _engine, _engine_url
    with _engine_lock:
        if _engine is not None:
            _engine.dispose()
        _engine = None
        _engine_url = normalize_database_url(url) if url else None
        SessionLocal.configure(bind=None)
        RequestSessionLocal.configure(bind=None)
        if _engine_url is not None:
            get_engine()


def reset_engine() -> None:
    """Dispose the engine and forget the configured URL.

    Both factories are unbound, so the next session resolves its bind
    from the application settings on first use — the documented way a
    test hands the process back after pointing it at a throwaway
    database.
    """
    global _engine, _engine_url
    with _engine_lock:
        if _engine is not None:
            _engine.dispose()
        _engine = None
        _engine_url = None
        SessionLocal.configure(bind=None)
        RequestSessionLocal.configure(bind=None)


class _LazyBoundSession(Session):
    """A session that resolves the process engine when first used.

    A session created before any engine exists — a process configured
    only through ``PORTAL_DATABASE_URL``, say — binds itself to
    :func:`get_engine` the first time it needs a connection, instead of
    failing with no bind. Once bound it stays bound for its own life;
    :func:`reset_engine` unbinds the factories for the sessions after
    it.
    """

    def get_bind(
        self, mapper: object = None, clause: object = None, **kw: object
    ) -> Engine | Connection:
        """Return this session's bind, resolving the engine if unbound.

        Args:
            mapper: Passed through to the parent implementation.
            clause: Passed through to the parent implementation.
            **kw: Passed through to the parent implementation.

        Returns:
            The bound engine or connection.

        Raises:
            RuntimeError: Through :func:`get_engine`, when no URL is
                configured at all — fail closed, at first use.
        """
        if self.bind is None:
            self.bind = get_engine()
        return super().get_bind(mapper=mapper, clause=clause, **kw)


#: The service factory: jobs, boot, scripts, seeding. Sessions run as
#: the deployment's login role — which must hold ``BYPASSRLS`` where the
#: tenant tables are forced under row-level security — and scope every
#: statement by organisation and project themselves, a discipline the
#: isolation tests cover (ARCHITECTURE.md §4).
SessionLocal = sessionmaker(class_=_LazyBoundSession)

#: The request factory: interactive paths. Every transaction opens as
#: ``authenticated`` with the verified subject's claim — see
#: ``_begin_request_identity``; the login role needs membership in
#: ``authenticated`` for that. Open one through
#: ``open_request_session``, or bind a subject to a raw session with
#: ``bind_request_subject``; a session with no subject matches no
#: policy, which is the fail-closed default.
RequestSessionLocal = sessionmaker(class_=_LazyBoundSession)


@event.listens_for(RequestSessionLocal, "after_begin")
def _begin_request_identity(
        session: Session, _transaction: object,
        connection: Connection) -> None:
    """Open every request transaction as ``authenticated``, as its subject.

    Called at the start of each transaction on the session — not only
    the first — with the transaction's connection, which is the
    documented way to run SQL from this hook. On any non-PostgreSQL
    dialect this is a no-op: SQLite has no row-level security. With a
    subject the claim is its canonical uuid string; without one it is
    the empty string, which ``auth.uid()`` maps to NULL. Either way the
    claim is *written*: a stale session-level value on a pooled
    connection cannot outlive the transaction that opens on it.

    The subject is validated before any SQL runs, so a value someone
    stuffed into ``session.info`` directly fails as a ``TypeError`` at
    the transaction's start rather than as a database error inside it.

    Args:
        session: The request session whose transaction is beginning.
        _transaction: The session transaction, unused.
        connection: The connection the transaction runs on.

    Raises:
        TypeError: When ``session.info['rls_sub']`` holds anything but
            a ``uuid.UUID`` or ``None`` — raised on every dialect,
            before any SQL runs.
    """
    raw_subject = session.info.get("rls_sub")
    if raw_subject is not None and not isinstance(raw_subject, uuid.UUID):
        raise TypeError(
            "request subject must be a uuid.UUID or None, got"
            f" {type(raw_subject).__name__}"
        )
    if connection.dialect.name != "postgresql":
        return
    connection.execute(text("SET LOCAL ROLE authenticated"))
    subject = "" if raw_subject is None else str(raw_subject)
    connection.execute(
        text("SELECT set_config('request.jwt.claim.sub', :subject, true)"),
        {"subject": subject},
    )


def bind_request_subject(
        session: Session, subject: uuid.UUID | None) -> Session:
    """Bind the verified principal's subject to one request session.

    Args:
        session: A session from ``RequestSessionLocal``.
        subject: The verified principal's user id, or ``None`` when the
            request carries no principal.

    Returns:
        The same session, for call chaining.

    Raises:
        TypeError: When *subject* is neither a ``uuid.UUID`` nor
            ``None``. An arbitrary string is never parsed into an
            identity: identity comes from the verified token (WO-05),
            and a string that parses today and breaks tomorrow is a
            policy hole, not a convenience.
    """
    if subject is not None and not isinstance(subject, uuid.UUID):
        raise TypeError(
            "request subject must be a uuid.UUID or None, got"
            f" {type(subject).__name__}"
        )
    session.info["rls_sub"] = subject
    return session


@contextmanager
def open_request_session(subject: uuid.UUID | None) -> Iterator[Session]:
    """Open one request session bound to a verified subject.

    The engine is resolved eagerly, so a process with no database URL
    fails here — before any caller work — rather than at first use.

    Args:
        subject: The verified principal's user id, or ``None``.

    Yields:
        The session, with the subject bound; its transaction identity —
        role and claim — is applied when the transaction begins.

    Raises:
        TypeError: When *subject* is neither a ``uuid.UUID`` nor
            ``None`` (raised by :func:`bind_request_subject`, before
            anything opens).
        RuntimeError: Through :func:`get_engine`, when no database URL
            is configured at all.
    """
    session = bind_request_subject(RequestSessionLocal(), subject)
    try:
        get_engine()
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
