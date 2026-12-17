"""The sliding-window rate limiter and the source-address rule (WO-07).

Two budgets guard the invitation routes: one per source address and
one per presented token, each ``N`` attempts in any window of ``W``
seconds, with the window's whole state in the ``rate_limit_buckets``
table so both dialects and every worker share one truth. WO-14 adds a
third through the same machinery: one budget per user for interview
turns, keyed by the user's id under a scope prefix.

**Sliding means sliding.** The limit is ``N`` attempts in *any*
window of ``W`` seconds, not per aligned minute: each key's row holds
the epochs of the attempts its window still counts, every attempt
appends its own epoch after dropping the ones older than ``now - W``,
and the attempt is allowed when the surviving list is still within
the limit. A fixed window would let two bursts through at its
boundary; this one refuses the second burst until the first has
actually left the window, and ``Retry-After`` answers the exact whole
second at which the oldest blocking attempt expires — never a guess.

**The count is one atomic statement.** One ``INSERT ... ON CONFLICT
DO UPDATE ... RETURNING`` prunes, appends and returns the window in a
single statement on both dialects (PostgreSQL: an upsert is an atomic
insert-or-update under concurrency; SQLite: the single-writer lock
serialises the same statement), so two concurrent requests at the
limit can never both pass — the suite races twenty threads against a
limit of five and exactly five pass. The events list is capped at a
bound of its own so a flood cannot grow one row without limit; the
cap only ever keeps *more* attempts inside the window than the truth,
so it can refuse too early, never too late.

**The limiter speaks before the token is looked up**, and it counts
attempts rather than successes: an unknown token consumes its
allowance exactly like a known one. The address budget is consumed
first, and a request it already refuses touches no token bucket —
a refused attempt writes no new row, or a flood of fresh tokens would
grow the table one row per request. The per-token key is the SHA-256
digest of the presented text — the same function the invitation ledger
uses — under a scope prefix, never the raw text: a rate-limit row must
not become a second place a token is stored.

**Lifecycle.** Every call prunes rows whose ``updated_at`` is older
than every configured window plus a grace minute — a key no request
has touched is gone, and a key that returns is simply inserted again
— so the table's size follows the number of live keys, not the number
of requests ever made. The prune runs in its own short transaction,
after the one that counted the attempt: inside it, the delete's lock
order could invert against another request's upserts and Postgres
would abort one of the two with a deadlock — a 503 for a user the
limiter meant to answer 429. A prune that fails is harmless; the next
request prunes again.

**The source address.** :func:`resolve_client_address` is the one
function that decides it: the socket peer — the peer the server hands
the application, which with uvicorn is the connection's peer only
while ``FORWARDED_ALLOW_IPS`` stays unset, and not even then for a
loopback peer, which uvicorn trusts by default and rewrites too —
and a forwarded address,
read only from the header ``PORTAL_CLIENT_ADDRESS_HEADER`` names, only
when the peer is inside ``PORTAL_TRUSTED_PROXY_CIDRS`` or the request
carries the right ``PORTAL_BRIDGE_SECRET`` in
``X-Portal-Bridge-Secret``, compared in constant time. An untrusted
``X-Forwarded-For`` decides nothing whatever it says, and a forwarded
value that is not one address falls back to the peer — loudly, with
an error line that carries no value. No address value is ever
logged.
"""

from __future__ import annotations

import dataclasses
import hmac
import ipaddress
import json
import logging
import math
import time
import uuid

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import SessionLocal, get_engine
from app.invitations.tokens import hash_invitation_token

logger = logging.getLogger(__name__)

#: The header the bridge presents its shared secret in (WO-08).
BRIDGE_SECRET_HEADER = "X-Portal-Bridge-Secret"

#: How many attempt epochs one row retains at most. A bound above
#: every sane limit: when a flood pushes past it, the retained window
#: is a prefix of the true one, which refuses too early and never too
#: late — the safe direction for a limiter.
_RETAINED_EVENTS_CAP = 64

#: The slack, in seconds, added to the longest configured window when
#: pruning: a row whose last touch is older than every window holds
#: only events every window would prune anyway.
_PRUNE_GRACE_SECONDS = 60

# The one atomic statement, per dialect. Parameters: the key, the
# JSON-encoded first attempt (the insert branch), the integer stamps,
# the cutoff (now - window), the attempt's own epoch, and the cap.
# The DO UPDATE branch prunes the surviving window by the cutoff,
# appends this attempt, keeps the newest ``cap`` epochs and returns
# the resulting window — one statement, one row lock, both dialects.
_UPSERT_SQLITE = """
INSERT INTO rate_limit_buckets (bucket_key, events, created_at, updated_at)
VALUES (:bucket_key, :events_json, :stamp, :stamp)
ON CONFLICT (bucket_key) DO UPDATE SET
    events = (
        SELECT json_group_array(v) FROM (
            SELECT v FROM (
                SELECT CAST(j.value AS REAL) AS v
                FROM json_each(rate_limit_buckets.events) AS j
                WHERE CAST(j.value AS REAL) > :cutoff
                UNION ALL
                SELECT CAST(:attempt AS REAL) AS v
            ) ORDER BY v DESC LIMIT :cap
        )
    ),
    updated_at = :stamp
RETURNING events
"""

_UPSERT_POSTGRESQL = """
INSERT INTO rate_limit_buckets (bucket_key, events, created_at, updated_at)
VALUES (:bucket_key, CAST(:events_json AS json), :stamp, :stamp)
ON CONFLICT (bucket_key) DO UPDATE SET
    events = (
        SELECT COALESCE(jsonb_agg(v ORDER BY v DESC), '[]'::jsonb) FROM (
            SELECT v FROM (
                SELECT (e.value #>> '{}')::float8 AS v
                FROM jsonb_array_elements(
                    rate_limit_buckets.events::jsonb) AS e
                WHERE (e.value #>> '{}')::float8 > :cutoff
                UNION ALL
                SELECT CAST(:attempt AS float8) AS v
            ) u ORDER BY v DESC LIMIT :cap
        ) kept
    ),
    updated_at = :stamp
RETURNING events
"""

#: SQLite's prune: the plain delete. One writer at a time means no
#: lock-order inversion is possible, and the write lock the counting
#: transaction holds is released before the prune's own transaction
#: waits for it.
_PRUNE_SQL = (
    "DELETE FROM rate_limit_buckets WHERE updated_at < :prune_before")

#: PostgreSQL's prune: the stale rows are selected FOR UPDATE SKIP
#: LOCKED and deleted by key, so the delete never waits on a row a
#: concurrent transaction holds. Without this, a request whose two
#: keys are both stale and returning — holding its address row between
#: its two upserts — meets a prune that has locked the token row and
#: wants the address row: each holds a row the other wants, and
#: Postgres aborts one with a deadlock (40P01), a 503 for a user the
#: limiter meant to answer 429. Rows the prune cannot lock are left
#: for the next prune, which is the harmless outcome.
_PRUNE_SKIP_LOCKED_SQL = """
DELETE FROM rate_limit_buckets WHERE bucket_key IN (
    SELECT bucket_key FROM rate_limit_buckets
    WHERE updated_at < :prune_before
    FOR UPDATE SKIP LOCKED
)
"""


class RateLimiterUnavailable(RuntimeError):
    """The limiter's table could not be reached or written."""


@dataclasses.dataclass(frozen=True)
class RateLimitDecision:
    """One request's verdict across every budget it touches.

    Attributes:
        allowed: True when every budget still has room.
        retry_after: When refused, the whole seconds until one more
            attempt can pass — the expiry of the oldest attempt that
            blocks it. Zero when allowed.
    """

    allowed: bool
    retry_after: int


def epoch_now() -> float:
    """Return the current time as epoch seconds.

    The limiter's only clock: tests freeze it, production reads the
    wall clock. Every window and every stamp derives from it, so a
    frozen clock freezes the window arithmetic exactly.
    """
    return time.time()


def resolve_client_address(request: Request, settings: Settings) -> str:
    """Return the client's source address for the limiter's key.

    The socket peer, unless the request proves it arrived through
    something this deployment trusts: a peer inside the configured
    proxy networks, or the bridge's shared secret compared in constant
    time. Only then is the header named by the client-address setting
    read, and an unparseable or list-valued header falls back to the
    peer — loudly, because a proxy that forwards wrong values must be
    visible (an error line that carries no value). An
    ``X-Forwarded-For`` from an untrusted peer decides nothing
    whatever it says.

    "The socket peer" means the peer the server hands the application
    — with uvicorn, the connection's peer only while
    ``FORWARDED_ALLOW_IPS`` and ``--forwarded-allow-ips`` stay unset.
    Uvicorn rewrites ``request.client`` with the ``X-Forwarded-For``
    value of every peer it trusts — loopback even with the variable
    unset, whatever it lists when it is set — so a set variable would
    hand this rule a forwarded value it never agreed to believe, and
    arrive as the "peer" here. That is why the deployment keeps the
    variable unset and this rule the single source of truth for whose
    forwarding is believed.

    Args:
        request: The inbound request.
        settings: The application settings.

    Returns:
        The address string — an IP's canonical form when the proof
        held, the raw peer otherwise.
    """
    peer = request.client.host if request.client else ""
    trusted = False
    networks = _trusted_networks(settings)
    if networks:
        try:
            address = ipaddress.ip_address(peer)
        except ValueError:
            address = None
        if address is not None and any(
                address in network for network in networks):
            trusted = True
    if not trusted and settings.bridge_secret:
        presented = request.headers.get(BRIDGE_SECRET_HEADER)
        if presented is not None and hmac.compare_digest(
                presented.encode(), settings.bridge_secret.encode()):
            trusted = True
    if not trusted:
        return peer
    if not settings.client_address_header:
        # the proof held but no header is configured to be read: the
        # deployment's own gap, and every client behind that proxy
        # would share the proxy's own budget — loud, like the rest
        logger.error(
            "the client-address header is not configured although a"
            " proxy or bridge proof held; falling back to the socket"
            " peer")
        return peer
    forwarded = request.headers.get(settings.client_address_header)
    if not forwarded:
        # an absent header after the proof held: the same failure and
        # the same line as an unparseable one
        logger.error(
            "the trusted client-address header carried no single"
            " address; falling back to the socket peer")
        return peer
    try:
        return str(ipaddress.ip_address(forwarded.strip()))
    except ValueError:
        # the proxy's own mistake, loud: a header that carries a
        # list, or anything but one address, puts every client
        # behind that proxy into one shared budget. The line carries
        # no value — an address never reaches a log line.
        logger.error(
            "the trusted client-address header carried no single"
            " address; falling back to the socket peer")
        return peer


def _trusted_networks(
        settings: Settings,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Return the parsed trusted-proxy networks, or an empty tuple."""
    if not settings.trusted_proxy_cidrs:
        return ()
    return tuple(
        ipaddress.ip_network(piece.strip())
        for piece in settings.trusted_proxy_cidrs.split(",")
        if piece.strip()
    )


def enforce_invitation_rate_limits(
    *, action: str, address: str, token: str, settings: Settings,
) -> RateLimitDecision:
    """Count one attempt against the budgets and return the verdict.

    The address budget is consumed first, and its refusal touches no
    token bucket: a request the address budget already refuses writes
    nothing new — no second row per refused request, or one client's
    flood of fresh tokens would grow the table one row per attempt for
    as long as rows live. The per-address key is the address itself;
    the per-token key is the SHA-256 digest of the presented text under
    a scope prefix, consumed only when the address still had room.
    Both run in one service-path transaction; the refusal carries the
    refusing budget's retry-after — the exact moment one more attempt
    can pass — and the stale-row prune runs in its own short
    transaction after it, where its failure is harmless and the next
    request prunes again.

    Args:
        action: The route's scope — ``preview`` or ``accept``.
        address: The source address the request resolved to.
        token: The presented token text; only its digest is stored.
        settings: The application settings, carrying the limits.

    Returns:
        The decision: allowed, or refused with the exact seconds to
        wait.

    Raises:
        RateLimiterUnavailable: When the limiter's table cannot be
            reached or written — fail closed and loud, like every
            other outage in this application.
    """
    now = epoch_now()
    address_budget = (
        f"{action}:addr:{address}",
        settings.rate_limit_address_max,
        settings.rate_limit_address_window_seconds,
    )
    token_budget = (
        f"{action}:tok:{hash_invitation_token(token)}",
        settings.rate_limit_token_max,
        settings.rate_limit_token_window_seconds,
    )
    try:
        with SessionLocal() as session:
            address_window = _consume(
                session, key=address_budget[0], limit=address_budget[1],
                window=address_budget[2], now=now)
            address_decision = _decide(
                address_window, address_budget[1],
                address_budget[2], now)
            token_decision: RateLimitDecision | None = None
            if address_decision.allowed:
                # only a request the address budget still allows may
                # touch the token bucket: the refused one writes no
                # row beyond its address's own accounting
                token_window = _consume(
                    session, key=token_budget[0], limit=token_budget[1],
                    window=token_budget[2], now=now)
                token_decision = _decide(
                    token_window, token_budget[1], token_budget[2], now)
            session.commit()
    except SQLAlchemyError as error:
        logger.warning(
            "rate limiter unavailable: %s", type(error).__name__)
        raise RateLimiterUnavailable(
            "the rate limiter's state could not be written") from error
    if not address_decision.allowed:
        _prune_stale(now, address_budget[2], token_budget[2])
        return address_decision
    assert token_decision is not None
    if not token_decision.allowed:
        _prune_stale(now, address_budget[2], token_budget[2])
        return token_decision
    _prune_stale(now, address_budget[2], token_budget[2])
    return RateLimitDecision(allowed=True, retry_after=0)


def enforce_turn_rate_limits(
        *, user_id: uuid.UUID, settings: Settings,
) -> RateLimitDecision:
    """Count one interview turn attempt against the user's budget.

    One budget, per user: ``N`` turns in any window of ``W`` seconds,
    through the same one-statement upsert and the same exact
    ``Retry-After`` as the invitation budgets. The key is the user's
    id under a scope prefix — a plain string in the existing table, so
    no schema change and no new row shape. Attempts are counted, not
    successes: a turn the provider failed consumed its allowance all
    the same, which is the honest accounting for a budget that exists
    to bound what one user can make the server do.

    Args:
        user_id: The verified principal posting the turn.
        settings: The process settings, carrying the turn limits.

    Returns:
        The decision: allowed, or refused with the exact seconds to
        wait.

    Raises:
        RateLimiterUnavailable: When the limiter's table cannot be
            reached or written — fail closed and loud.
    """
    now = epoch_now()
    key = f"interview:turn:user:{user_id}"
    limit = settings.interview_turn_rate_limit
    window = settings.interview_turn_rate_window_seconds
    try:
        with SessionLocal() as session:
            events = _consume(
                session, key=key, limit=limit, window=window, now=now)
            decision = _decide(events, limit, window, now)
            session.commit()
    except SQLAlchemyError as error:
        logger.warning(
            "rate limiter unavailable: %s", type(error).__name__)
        raise RateLimiterUnavailable(
            "the rate limiter's state could not be written") from error
    _prune_stale(now)
    return decision


def _prune_stale(now: float, *windows: float) -> None:
    """Delete rows no key has touched for longer than every window.

    Its own short transaction, after the one that counted the
    attempt, and on PostgreSQL its rows are selected FOR UPDATE SKIP
    LOCKED: a request whose two keys are both stale and returning
    holds its address row between its two upserts, and a plain delete
    that had locked the token row would wait for that address row —
    each holding a row the other wants, and Postgres aborts one with
    a deadlock (40P01), a 503 for a user the limiter meant to answer
    429. With SKIP LOCKED the prune never waits on a row any other
    transaction holds: it deletes what it can lock and leaves the
    rest for the next prune, which is the harmless outcome. A prune
    that fails is harmless — nothing about the verdict changes — so
    the failure is logged at INFO with the exception class alone and
    the next request prunes again.

    The retention covers every window any budget in this process is
    configured with — the settings' whole set, plus any the caller
    names — so a short-window budget's prune can never delete a row a
    longer window still counts (WO-14 added the turn window to the
    set).

    Args:
        now: The attempt's epoch, from the limiter's clock.
        *windows: Further windows the caller wants covered beyond the
            settings' own.
    """
    retention = max((*_configured_windows(), *windows)) + _PRUNE_GRACE_SECONDS
    statement = text(
        _PRUNE_SKIP_LOCKED_SQL
        if get_engine().dialect.name == "postgresql"
        else _PRUNE_SQL)
    try:
        with SessionLocal() as session:
            session.execute(statement, {
                "prune_before": int(now) - retention})
            session.commit()
    except SQLAlchemyError as error:
        logger.info(
            "rate limiter prune skipped: %s", type(error).__name__)


def _configured_windows() -> tuple[float, ...]:
    """Return every window the process's limiter budgets are configured with.

    Reads:
        The settings' invitation and turn budget windows — the whole
        set a prune must cover so no budget's rows are deleted while
        its window still counts them.

    Returns:
        The windows in seconds. An unreadable setting set collapses to
        the caller's own windows, which is the harmless direction for
        a prune that can only ever run too late.
    """
    try:
        settings = get_settings()
        return (
            settings.rate_limit_address_window_seconds,
            settings.rate_limit_token_window_seconds,
            settings.interview_turn_rate_window_seconds,
        )
    except Exception as error:
        logger.info(
            "rate limiter prune read no settings: %s",
            type(error).__name__)
        return ()


def _consume(
    session: Session, *, key: str, limit: int, window: float, now: float,
) -> list[float]:
    """Run the one atomic statement for one key and return its window.

    Args:
        session: The open service session.
        key: The budget's key, scope prefix and address or digest.
        limit: The budget's attempt limit, used only for the cap.
        window: The budget's window in seconds.
        now: The attempt's epoch, from the limiter's clock.

    Returns:
        The key's surviving window after this attempt was appended.
    """
    statement = text(
        _UPSERT_POSTGRESQL
        if get_engine().dialect.name == "postgresql"
        else _UPSERT_SQLITE
    )
    row = session.execute(statement, {
        "bucket_key": key,
        "events_json": json.dumps([now]),
        "stamp": int(now),
        "cutoff": now - window,
        "attempt": now,
        "cap": max(_RETAINED_EVENTS_CAP, limit + 1),
    }).one()
    return _as_events(row[0])


def _decide(
    window: list[float], limit: int, window_seconds: float, now: float,
) -> RateLimitDecision:
    """Judge one budget's surviving window.

    Args:
        window: The surviving epochs, this attempt included.
        limit: The budget's attempt limit.
        window_seconds: The budget's window in seconds.
        now: The attempt's epoch.

    Returns:
        Allowed when the window is within the limit; refused with the
        exact whole seconds until the oldest blocking attempt expires.
    """
    if len(window) <= limit:
        return RateLimitDecision(allowed=True, retry_after=0)
    ordered = sorted(window)
    blocking = ordered[len(window) - limit]
    retry_after = max(1, math.ceil(blocking + window_seconds - now))
    return RateLimitDecision(allowed=False, retry_after=retry_after)


def _as_events(value: object) -> list[float]:
    """Return one row's events as a list, from either driver.

    Args:
        value: The column's value: a parsed list on Postgres, the JSON
            text on SQLite.

    Returns:
        The event epochs.
    """
    if isinstance(value, list):
        return [float(item) for item in value]
    return [float(item) for item in json.loads(str(value))]
