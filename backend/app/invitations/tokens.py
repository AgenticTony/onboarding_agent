"""Invitation tokens: generate, hash, discard (WO-06 S2).

The raw token exists in the creating route's local variables and in
the one response that carries its URL — nowhere else. It never
reaches the database, the logs, the audit rows or an exception
message, and there is no way to recover it after the response is gone:
the stored form is the SHA-256 hexdigest alone, and a digest is not a
token.

The token is 32 random bytes from the operating system's most secure
source (``secrets.token_urlsafe(32)`` — the Python documentation's
own "How many bytes should tokens use?" judges 32 bytes sufficient for
hard-to-guess URLs), carried in the URL as URL-safe base64 without
padding: 43 characters from the URL-safe alphabet. The digest is taken
over the encoded ASCII form, because the encoded form is what a client
presents back at acceptance and what WO-07 will hash to find the row.

**The lookup rule for WO-07**, so it is written down where the token
is made: when acceptance compares a presented token against the stored
digest, it must hash the presentation and compare the two digests with
``hmac.compare_digest`` — a plain ``==`` short-circuits on the first
differing character and leaks how many leading characters matched
(the Python ``hmac`` documentation's own warning under
``HMAC.digest()``), and a URL that answers differently for a wrong
token in a different number of milliseconds is an oracle. Nothing in
this slice looks a token up; acceptance is WO-07's.
"""

from __future__ import annotations

import hashlib
import secrets

#: How many random bytes one invitation token carries.
TOKEN_BYTES = 32

#: The encoded token's length: URL-safe base64 without padding — four
#: characters per three bytes, the padding dropped — which is 43 for
#: 32 bytes. The shape a presented token must have before anything
#: looks it up (WO-07).
TOKEN_LENGTH = 4 * ((TOKEN_BYTES + 2) // 3) - (3 - TOKEN_BYTES % 3) % 3

#: The path an invitation URL appends after the configured base. The
#: client-facing page behind it is WO-07's; the shape of the link is
#: this order's, because the link is what the creation returns.
INVITATION_URL_PATH = "/invite/"


def generate_invitation_token() -> str:
    """Return one fresh invitation token.

    Returns:
        A URL-safe base64 string without padding — 43 characters from
        the URL-safe alphabet — encoding 32 cryptographically random
        bytes. Fit for a URL path segment (Python ``secrets``
        documentation, "Generating tokens").

    The value exists for the caller to put in one response and hash
    for storage; there is deliberately no seed, no length argument and
    no second form of it.
    """
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_invitation_token(token: str) -> str:
    """Return the SHA-256 hexdigest of one invitation token.

    Args:
        token: The URL-safe token string, as generated and as a client
            presents it back. Any `str` — the function is total: a
            digest must not be able to raise. Real tokens are ASCII,
            so encoding them as UTF-8 produces the same bytes and the
            same digest the ledger has always stored; a non-ASCII
            presentation digests to some stable value instead of
            blowing up in the middle of a route.

    Returns:
        The 64-character hexadecimal digest — the only form ever
        stored, compared or audited.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def build_invitation_url(base: str, token: str) -> str:
    """Return the invitation URL for one token.

    Args:
        base: The public base of the application, from the
            ``PORTAL_INVITATION_URL_BASE`` setting — the application
            does not know its own public address. A trailing slash is
            tolerated and stripped; a base with a query or a fragment
            would make a broken link, and the setting's documentation
            names the shape expected.
        token: The URL-safe token string.

    Returns:
        ``{base}/invite/{token}`` — the whole secret the response
        carries, in the body only: no ``Location`` header, because
        proxies log headers.
    """
    return f"{base.rstrip('/')}{INVITATION_URL_PATH}{token}"
