"""The confirmed-address cache for invitation acceptance (WO-07 AC-2).

Acceptance must ask Supabase, through the one Admin API seam, whether
the verified subject's address is confirmed and what it is — and it
must not ask on every single call: the invitation routes are exactly
the routes a rate limiter guards, and a per-request Admin API round
trip would multiply the outage surface. So a confirmed address is
remembered per user, for at most the ``PORTAL_EMAIL_CONFIRMATION_
CACHE_TTL_SECONDS`` setting's seconds — a ceiling of five minutes,
enforced by validation on the setting itself, because a user who was
refused for an unconfirmed address and then confirms it must be
accepted on their next attempt without a deployment in between.

**Only confirmations are cached.** An unconfirmed address (the seam's
``None``) is never stored: the next call asks again, which is what
makes the confirm-then-retry flow work. A user whose stored address
changed in Supabase is served the old one for at most the TTL; that
is the documented cost of the ceiling, and the ceiling is the bound
on it.

**How entries leave.** Three ways, all local: the TTL expires and a
read drops the entry; the bound (:data:`MAX_ENTRIES`) is reached and
the oldest-inserted entry is evicted to admit the new one; the
process restarts and the in-memory store is simply gone. There is no
invalidation protocol to forget — the cache is a timing optimisation
over a seam that stays the source of truth, and
:func:`reset_confirmation_cache` exists for tests and for settings
reloads.

The store is an ``OrderedDict`` under one lock: FastAPI runs sync
routes in a thread pool, so two acceptances of different users may
touch the cache concurrently. The clock is the module's own
:func:`_now`, read at call time — never captured at construction —
so a test that freezes it freezes the cache, not just the first
call.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict

from app.core.config import get_settings

#: The cache's hard size bound. Entries leave it by TTL expiry, by
#: this bound's eviction of the oldest-inserted entry, or by process
#: restart — whichever comes first.
MAX_ENTRIES = 1024


def _now() -> float:
    """Return the clock the cache reads, at call time.

    Returns:
        Epoch seconds. A module-level function on purpose: tests
        freeze the cache by replacing this name, and an instance built
        before the freeze obeys it too.
    """
    return time.time()


class ConfirmationCache:
    """A thread-safe, size-bounded, TTL-expiring address cache.

    Attributes:
        ttl_seconds: How long one confirmed address is served before
            the seam is asked again.
        max_entries: The bound; the oldest-inserted entry is evicted
            when a new one would exceed it.
    """

    def __init__(self, *, ttl_seconds: int, max_entries: int) -> None:
        """Prepare an empty cache.

        Args:
            ttl_seconds: The time-to-live for one entry, in seconds.
            max_entries: The size bound.
        """
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[uuid.UUID, tuple[float, str]] = (
            OrderedDict())

    def get(self, user_id: uuid.UUID) -> str | None:
        """Return the user's cached confirmed address, if still fresh.

        Args:
            user_id: The verified subject.

        Returns:
            The remembered address, or ``None`` when nothing fresh is
            remembered — including when an entry existed but its TTL
            has passed, in which case it is dropped here.
        """
        with self._lock:
            entry = self._entries.get(user_id)
            if entry is None:
                return None
            expires_at, email = entry
            if _now() >= expires_at:
                del self._entries[user_id]
                return None
            return email

    def put(self, user_id: uuid.UUID, email: str) -> None:
        """Remember one confirmed address for the TTL.

        Args:
            user_id: The verified subject.
            email: The confirmed address, as the seam returned it.
        """
        with self._lock:
            now = _now()
            expired = [
                key for key, (expires_at, _) in self._entries.items()
                if now >= expires_at
            ]
            for key in expired:
                del self._entries[key]
            while len(self._entries) >= self.max_entries:
                self._entries.popitem(last=False)
            self._entries[user_id] = (now + self.ttl_seconds, email)

    def clear(self) -> None:
        """Drop every entry."""
        with self._lock:
            self._entries.clear()


_cache: ConfirmationCache | None = None
_cache_lock = threading.Lock()


def confirmation_cache() -> ConfirmationCache:
    """Return the process's cache, building it from settings once.

    Returns:
        The one cache, sized by the settings read at first use.
    """
    global _cache
    with _cache_lock:
        if _cache is None:
            settings = get_settings()
            _cache = ConfirmationCache(
                ttl_seconds=settings.email_confirmation_cache_ttl_seconds,
                max_entries=MAX_ENTRIES,
            )
        return _cache


def reset_confirmation_cache() -> None:
    """Forget the process's cache.

    Tests call this between stubs; a settings reload that changed the
    TTL calls it too, so the new ceiling applies to the next build
    rather than the previous one's entries.
    """
    global _cache
    with _cache_lock:
        _cache = None


def cached_address(user_id: uuid.UUID) -> str | None:
    """Return the user's fresh cached address, or ``None``.

    The route's read half: a miss means "ask the seam", never
    "refused" — only confirmations are ever stored here.

    Args:
        user_id: The verified subject.

    Returns:
        The remembered confirmed address, or ``None``.
    """
    return confirmation_cache().get(user_id)


def remember_address(user_id: uuid.UUID, email: str) -> None:
    """Remember one confirmed address.

    The route's write half, called only for an address the seam just
    confirmed.

    Args:
        user_id: The verified subject.
        email: The confirmed address.
    """
    confirmation_cache().put(user_id, email)
