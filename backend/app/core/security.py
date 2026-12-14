"""JWT verification against the Supabase project's JWKS (WO-05).

Supabase Auth owns identities and signs access tokens with asymmetric
keys (ES256 today, RS256 as the alternative; the legacy HS256 shared
secret is never published on a JWKS). This module verifies those
tokens — never merely decodes them — against the project's JSON Web
Key Set at ``<supabase_url>/auth/v1/.well-known/jwks.json``, fetched
over HTTPS only, and returns exactly one thing: the verified subject
as a ``uuid.UUID``. Claims are not returned, because nothing
downstream may authorise from a claim the user can edit
(ARCHITECTURE.md §4): the principal is resolved from membership rows.

The verification posture, each point from the OWASP JSON Web Token
Cheat Sheet and the PyJWT documentation read on 2026-12-14:

* **Asymmetric only.** ``algorithms`` is strictly ``("ES256", "RS256")``
  — never ``none``, never an HMAC family, so the public-key-as-HMAC-
  secret confusion attack cannot even be attempted: PyJWT selects the
  algorithm from the token header and refuses what the allowlist does
  not name.
* **``kid`` is a pointer, never a trust source.** The key id is read
  from the unverified header solely to select a key inside the
  already-trusted JWKS — the OWASP rule for ``jwk``/``jku``/``kid``
  — and is validated as a short printable token before it touches
  anything, so it is not an injection vector.
* **Strict claims.** ``iss`` must equal ``<supabase_url>/auth/v1``,
  ``aud`` must be exactly ``"authenticated"`` (``strict_aud``: a list
  audience is refused, matching the single-value Supabase signs), and
  ``exp``, ``iss``, ``aud`` and ``sub`` must all be present
  (``require``; PyJWT verifies presence only when asked). ``nbf`` and
  ``iat`` are verified when present, as PyJWT does by default, with a
  30-second leeway: Supabase signs ``iat = now`` on every access
  token, so an API host whose clock trails the issuer by a few
  seconds must not refuse fresh logins.
* **``sub`` is a uuid.** PyJWT only checks that ``sub`` is a string;
  the subject is parsed here and refused when it is not a uuid.
* **Fail closed.** An unset or plain-HTTP ``PORTAL_SUPABASE_URL`` is a
  configuration error raised before the token's header is even read —
  no fetch, no decode — and a failed JWKS fetch is an outage, not a
  client fault.

The JWKS cache lifecycle: one set is fetched per process, held under
a lock with a TTL (default 300s), served from memory while fresh, and
refreshed when it goes stale or when a token names an unknown ``kid``
— but a refresh *attempt*, successful or failed, happens at most once
per cooldown window (default 30s, PyJWT's own default rhythm), so a
flood of crafted tokens or a failing JWKS endpoint cannot turn the
verifier into a fetch-per-request DoS amplifier. While any key set is
held — fresh or stale — it keeps serving: a brief outage serves
cached keys instead of signing everyone out, and only a process with
no keys at all, or a kid no fetched set has ever named, fails.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit

import httpx2
import jwt
from jwt import PyJWK

logger = logging.getLogger(__name__)

#: The audience Supabase signs its access tokens for.
AUDIENCE = "authenticated"

#: Strictly asymmetric algorithms, in the order the JWKS may offer
#: them. Adding anything here is a security decision, not a
#: convenience: an HMAC entry would open the algorithm-confusion
#: attack the tuple exists to close.
ASYMMETRIC_ALGORITHMS: tuple[str, ...] = ("ES256", "RS256")

#: How long a fetched JWKS stays fresh, in seconds.
JWKS_CACHE_TTL = 300.0
#: The minimum spacing between refresh attempts — successful or
#: failed — in seconds.
JWKS_REFRESH_COOLDOWN = 30.0
#: The JWKS fetch timeout, in seconds.
JWKS_FETCH_TIMEOUT = 5.0
#: Clock-skew leeway for the time claims, in seconds.
CLAIM_LEEWAY = 30.0

# A key id: short, printable, no whitespace — validated before it is
# used to look anything up (OWASP: ``kid`` reaches lookups as an
# injection vector otherwise).
_KID_PATTERN = re.compile(r"\A[A-Za-z0-9._-]{1,128}\Z")

#: What fetches a JWKS document: URL and timeout in, dict out. A
#: callable type so tests inject an in-memory stub and production
#: keeps exactly one network implementation.
JwksFetcher = Callable[[str, float], "dict[str, object]"]


class TokenVerificationError(Exception):
    """A token was refused: unreadable, forged, expired or foreign.

    The message is a static category for the log line — never the
    token, a claim or any part of the Authorization header.
    """


class JwksUnavailableError(Exception):
    """The JWKS could not be fetched: an outage, not a client fault.

    Mapped to 503 by the dependency layer; the message carries no
    personal data.
    """


class VerifierConfigurationError(Exception):
    """The verifier is not configured: unset or plain-HTTP project URL.

    Fail closed: raised before anything about the request's token is
    read. Mapped to 503 — a client cannot fix a server-side
    configuration gap by re-authenticating.
    """


def _fetch_jwks_over_https(url: str, timeout: float) -> dict[str, object]:
    """Fetch one JWKS document over HTTPS, or refuse.

    Args:
        url: The JWKS URL; anything but an HTTPS URL is refused before
            a client is opened — the scheme check lives here as well
            as in the verifier, so no future caller can bypass it.
        timeout: The timeout for the whole exchange, in seconds.

    Returns:
        The parsed JSON Web Key Set document.

    Raises:
        JwksUnavailableError: For a non-HTTPS URL, a transport or
            server failure, or a body that is not a JSON object with a
            ``keys`` list.
    """
    split = urlsplit(url)
    if split.scheme != "https" or not split.netloc:
        raise JwksUnavailableError(
            "refusing to fetch a JWKS over anything but HTTPS")
    try:
        # No redirects followed: a redirect chain could leave HTTPS.
        with httpx2.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.get(url)
    except httpx2.HTTPError as error:
        raise JwksUnavailableError(
            f"JWKS fetch failed: {type(error).__name__}"
        ) from error
    if response.status_code != 200:
        raise JwksUnavailableError(
            f"JWKS endpoint answered {response.status_code}")
    try:
        document = response.json()
    except ValueError as error:
        raise JwksUnavailableError("JWKS body is not JSON") from error
    if not isinstance(document, dict) or not isinstance(
            document.get("keys"), list):
        raise JwksUnavailableError("JWKS body is not a key set")
    return document


class JwksCache:
    """One JWKS document in memory, refreshed on a bounded schedule.

    The lifecycle is explicit: a fetch replaces the whole key set (a
    rotation must also retire keys), a fresh set is served from
    memory, and a refresh attempt — whatever its outcome — runs at
    most once per cooldown window, so token floods and endpoint
    outages alike cannot amplify into fetch storms. While a set is
    held, stale included, it keeps serving: an outage degrades to
    cached keys, not to 503s. All state sits behind one lock — FastAPI
    runs sync dependencies in a thread pool — and the lock is held
    across the fetch, which also makes a concurrent first-use
    stampede impossible.
    """

    def __init__(
        self,
        url: str,
        *,
        fetch: JwksFetcher | None = None,
        algorithms: tuple[str, ...] = ASYMMETRIC_ALGORITHMS,
        ttl: float = JWKS_CACHE_TTL,
        cooldown: float = JWKS_REFRESH_COOLDOWN,
        timeout: float = JWKS_FETCH_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Hold the JWKS at *url*.

        Args:
            url: The HTTPS JWKS URL to fetch from.
            fetch: The fetcher; the HTTPS-only network fetcher unless a
                test injects an in-memory stub.
            algorithms: The algorithms a key may declare; every other
                key in the document is ignored.
            ttl: How long a fetched set stays fresh, in seconds.
            cooldown: The minimum spacing between refresh attempts,
                successful or failed, in seconds.
            timeout: Passed to the fetcher with every call.
            clock: The monotonic clock, injectable for tests.
        """
        self._url = url
        self._fetch = fetch or _fetch_jwks_over_https
        self._algorithms = algorithms
        self._ttl = ttl
        self._cooldown = cooldown
        self._timeout = timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, PyJWK] | None = None
        self._fetched_at: float | None = None
        self._last_attempt_at: float | None = None

    def key_for(self, kid: str) -> PyJWK | None:
        """Return the signing key for *kid*, or ``None`` when absent.

        Serves from memory while a set is held; attempts a fetch — at
        most one per cooldown window, whatever its outcome — when
        there is no set, when it went stale, or when *kid* is unknown
        to a fresh set. A held set keeps serving through a failed
        refresh: only a process with no keys at all raises.

        Args:
            kid: The validated key id from the token header.

        Returns:
            The pinned key, or ``None`` — an unknown kid is simply an
            unknown key.

        Raises:
            JwksUnavailableError: When no key set has ever been
                fetched and the fetch fails or is cooling down after a
                failure.
        """
        now = self._clock()
        with self._lock:
            fresh = (
                self._keys is not None
                and self._fetched_at is not None
                and now - self._fetched_at < self._ttl
            )
            if self._keys is not None and fresh and kid in self._keys:
                return self._keys[kid]
            if not self._attempt_allowed(now):
                # inside the cooldown window: no fetch happens. A held
                # set — fresh or stale — keeps serving; an unknown kid
                # on a fresh set stays unknown; no keys at all is an
                # outage, reported without another fetch attempt.
                if self._keys is not None:
                    return self._keys.get(kid)
                raise JwksUnavailableError(
                    "JWKS unavailable and a fetch attempt is still"
                    " cooling down")
            try:
                self._refresh_locked(now)
            except JwksUnavailableError:
                if self._keys is not None:
                    # a stale set beats signing everyone out: serve it
                    return self._keys.get(kid)
                raise
            assert self._keys is not None
            return self._keys.get(kid)

    def _attempt_allowed(self, now: float) -> bool:
        """Return whether a refresh attempt may run at *now*.

        The cooldown is measured from the last *attempt*, not the last
        success: a failing endpoint costs one attempt per window, never
        one per request. The lock is held.
        """
        return (
            self._last_attempt_at is None
            or now - self._last_attempt_at >= self._cooldown
        )

    def refresh(self) -> None:
        """Fetch the key set now, whatever the clock says."""
        with self._lock:
            self._refresh_locked(self._clock())

    def clear(self) -> None:
        """Forget the cached set; the next lookup fetches again."""
        with self._lock:
            self._keys = None
            self._fetched_at = None
            self._last_attempt_at = None

    def _refresh_locked(self, now: float) -> None:
        """Fetch and replace the whole key set. The lock is held.

        The attempt time is recorded before the fetch runs, so even an
        attempt that hangs for the whole timeout counts against the
        cooldown. Whatever the fetcher raises arrives here as one
        :class:`JwksUnavailableError`: the cache owns the exception
        contract, so no fetcher implementation can turn an outage into
        an unhandled error on a request path.
        """
        self._last_attempt_at = now
        try:
            document = self._fetch(self._url, self._timeout)
        except JwksUnavailableError:
            raise
        except Exception as error:
            raise JwksUnavailableError(
                f"JWKS fetch failed: {type(error).__name__}"
            ) from error
        keys: dict[str, PyJWK] = {}
        for entry in document["keys"]:
            if not isinstance(entry, dict):
                continue
            use = entry.get("use")
            if use is not None and use != "sig":
                continue
            try:
                jwk = PyJWK.from_dict(entry)
            # KeyError arrives from entries missing their key material
            # (``oct`` without ``k``, and friends) and is not a
            # PyJWTError: one malformed entry must not brick
            # authentication. It is skipped, and if it was the signing
            # key the tokens name, verification refuses them.
            except (jwt.PyJWTError, KeyError, TypeError, ValueError):
                logger.warning("skipping an unreadable JWKS entry")
                continue
            if jwk.algorithm_name not in self._algorithms:
                continue
            if isinstance(jwk.key_id, str) and jwk.key_id:
                keys[jwk.key_id] = jwk
        self._keys = keys
        self._fetched_at = now


class JWTVerifier:
    """Verify Supabase Auth access tokens against the project JWKS.

    One instance per process, built from settings (see the dependency
    layer); the JWKS URL and the issuer are both derived from the one
    configured project URL, so a token from another project can match
    neither the issuer nor the keys.
    """

    def __init__(
        self,
        supabase_url: str | None,
        *,
        audience: str = AUDIENCE,
        algorithms: tuple[str, ...] = ASYMMETRIC_ALGORITHMS,
        fetch: JwksFetcher | None = None,
        cache_ttl: float = JWKS_CACHE_TTL,
        refresh_cooldown: float = JWKS_REFRESH_COOLDOWN,
        fetch_timeout: float = JWKS_FETCH_TIMEOUT,
    ) -> None:
        """Prepare verification for one Supabase project.

        Args:
            supabase_url: The project URL, ``https://…supabase.co``.
                ``None`` or any non-HTTPS value leaves the verifier
                unconfigured: every verification fails closed.
            audience: The expected audience claim.
            algorithms: The asymmetric allowlist.
            fetch: The JWKS fetcher; the network fetcher unless a test
                injects a stub.
            cache_ttl: The JWKS cache TTL in seconds.
            refresh_cooldown: The unknown-``kid`` refresh cooldown.
            fetch_timeout: The JWKS fetch timeout in seconds.
        """
        self._audience = audience
        self._algorithms = algorithms
        self._misconfigured: str | None = None
        url = (supabase_url or "").strip().rstrip("/")
        try:
            split = urlsplit(url) if url else None
        except ValueError:
            # an unparseable URL (a bare '[typo', for instance) is a
            # misconfiguration like any other: fail closed as 503, not
            # as a 500 on every request
            split = None
        if not url:
            self._misconfigured = (
                "supabase_url is not configured: set PORTAL_SUPABASE_URL")
        elif split is None or split.scheme != "https" or not split.netloc:
            self._misconfigured = (
                "supabase_url must be an HTTPS URL, refusing to verify"
                " against it")
        self._issuer = f"{url}/auth/v1"
        self._jwks_url = f"{url}/auth/v1/.well-known/jwks.json"
        self._cache = JwksCache(
            self._jwks_url,
            fetch=fetch,
            algorithms=algorithms,
            ttl=cache_ttl,
            cooldown=refresh_cooldown,
            timeout=fetch_timeout,
        )

    @property
    def configured(self) -> bool:
        """Return whether the verifier can verify at all."""
        return self._misconfigured is None

    @property
    def issuer(self) -> str:
        """Return the issuer every accepted token must carry."""
        return self._issuer

    @property
    def jwks_url(self) -> str:
        """Return the HTTPS JWKS URL the keys are fetched from."""
        return self._jwks_url

    def reset(self) -> None:
        """Clear the JWKS cache; the next verification fetches again."""
        self._cache.clear()

    def verify_access_token(self, token: str) -> uuid.UUID:
        """Verify one access token and return its subject.

        Args:
            token: The bearer credential from the Authorization header.

        Returns:
            The verified ``sub`` claim as a ``uuid.UUID`` — the only
            value that leaves this method. No claim, header or token
            fragment is returned, logged or stored.

        Raises:
            VerifierConfigurationError: The project URL is unset or not
                HTTPS — raised before anything about *token* is read.
            TokenVerificationError: The token is unreadable, unsigned,
                signed by an unknown or wrong key, expired, immature,
                or foreign in issuer, audience or subject shape.
            JwksUnavailableError: The JWKS could not be fetched.
        """
        if self._misconfigured is not None:
            raise VerifierConfigurationError(self._misconfigured)
        if not isinstance(token, str) or not token.strip():
            raise TokenVerificationError("empty credential")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as error:
            raise TokenVerificationError(
                f"unreadable token header: {type(error).__name__}"
            ) from error
        algorithm = header.get("alg")
        if algorithm not in self._algorithms:
            # the algorithm value is attacker-controlled header content:
            # it is never interpolated into the message, because the
            # message is what the log line carries (AC-6)
            raise TokenVerificationError("algorithm not allowed")
        kid = header.get("kid")
        if not isinstance(kid, str) or not _KID_PATTERN.match(kid):
            raise TokenVerificationError("missing or invalid key id")
        key = self._cache.key_for(kid)
        if key is None:
            raise TokenVerificationError("unknown key id")
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=list(self._algorithms),
                audience=self._audience,
                issuer=self._issuer,
                leeway=CLAIM_LEEWAY,
                options={
                    "require": ["exp", "iss", "aud", "sub"],
                    "strict_aud": True,
                },
            )
        # PyJWTError covers every claim and signature refusal;
        # TypeError and ValueError appear when the key type cannot
        # match the algorithm (an EC key handed to RSA and friends) —
        # a forged-token outcome, not a server error.
        except (jwt.PyJWTError, TypeError, ValueError) as error:
            raise TokenVerificationError(
                f"token rejected: {type(error).__name__}"
            ) from error
        if not isinstance(claims, Mapping):
            raise TokenVerificationError("token payload is not an object")
        subject = claims.get("sub")
        try:
            return uuid.UUID(str(subject))
        except (ValueError, AttributeError) as error:
            raise TokenVerificationError(
                "subject is not a uuid"
            ) from error
