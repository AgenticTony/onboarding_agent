"""The closed provider registry, resolved from settings once per process.

``PORTAL_LLM_PROVIDER`` names the implementation — ``anthropic`` or
``fake`` — and :func:`resolve_client` turns settings into a client;
:func:`get_client` does the same through the cached application
settings, once per process, with :func:`reset_client` for tests and
settings reloads. This is the shape WO-05 used for its token verifier,
and for the same reason: one process-wide object built from settings,
with an injectable seam underneath for hermetic tests.

Refusals, all before any call is made and none of them at import or
boot (the CI docker job boots the production image with only
``PORTAL_DATABASE_URL``; the first use is where configuration is
checked, exactly as WO-05's verifier fails closed on an unset URL):

* an unknown provider name is a typed configuration error naming the
  value and the valid names — never a fall-through to a default;
* ``fake`` in production is refused outright: a scripted client must
  never sit behind a real deployment;
* ``anthropic`` without a usable ``PORTAL_ANTHROPIC_API_KEY`` is
  refused rather than constructed: the SDK client must be built with an
  explicit key, because a ``None`` key would make a bare constructor
  fall back to ``ANTHROPIC_API_KEY`` or an on-disk login profile — the
  developer's own credential, which this application never asks for.

The one SDK construction site lives here, and it passes an explicit
key, base URL, retry budget and timeout for one reason above all: the
SDK constructor reads its own environment whenever a value is not
passed — ``ANTHROPIC_API_KEY`` and a login profile for the credential,
``ANTHROPIC_BASE_URL`` for the destination. Passing the key isolates
the credential; passing the base URL isolates the destination, so an
exported variable can never silently send a client's words and the key
to a host this application did not choose. A proxy is a deliberate
``PORTAL_ANTHROPIC_BASE_URL`` — and it must be a bare HTTPS origin,
scheme and host only (a port allowed): the key and every client's
words travel there, so a plain-HTTP typo must be refused rather than
sent in clear, and a path, query, fragment or username must be refused
too — a username and password in the URL would silently replace the
application's credential with whatever was typed there. The contract
test pins that no other construction site exists.

The same site silences the SDK's own logging: the SDK writes its full
request options — the body included — at debug level, and those lines
flow through this application's JSON handler, so a deployment that
raised the level would log a client's words. ``anthropic`` and
``httpcore2`` are held at ``WARNING`` here, overriding whatever was
set below, so no root level can put a request body on a log line. The
``httpx2`` request line is deliberately left alone: it names the host
and path, which is useful, and carries no content.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from functools import lru_cache
from types import MappingProxyType
from urllib.parse import urlsplit

import anthropic
import httpx2

from app.core.config import ANTHROPIC_BASE_URL_DEFAULT, Settings
from app.llm.client import LLMClient, LLMConfigurationError
from app.llm.providers.anthropic_client import AnthropicLLMClient
from app.llm.providers.fake_client import FakeLLMClient

#: How the SDK client's connect timeout is kept at the SDK's own
#: default while the overall timeout comes from settings.
_CONNECT_TIMEOUT_SECONDS = 5.0


def _build_anthropic(
    settings: Settings, *, http_client: httpx2.Client | None = None,
) -> AnthropicLLMClient:
    """Build the Anthropic provider client from settings.

    The one place in the repository that constructs an SDK client: an
    explicit key (so the SDK's environment and login-profile credential
    discovery never runs), an explicit bare HTTPS origin as the base
    URL — scheme and host, a port allowed, nothing else, so its
    ``ANTHROPIC_BASE_URL`` variable never decides the destination, a
    plain-HTTP typo is refused, and a username or password typed into
    the URL can never replace the application's credential — an
    explicit retry budget (the SDK owns all retrying; this client adds
    no second loop) and an explicit overall timeout (the SDK's default
    is ten minutes — far too long for an interview turn). The key is
    stripped before it is handed over: surrounding whitespace would
    otherwise surface as a 401 on every call instead of a
    configuration error. The SDK's and its transport's loggers are held
    at ``WARNING`` so a request body can never reach a log line from
    below the application.

    Args:
        settings: The application settings.
        http_client: The transport holder; production leaves it to the
            SDK and a test hands in an in-memory transport, the WO-05
            injectable-fetcher shape.

    Returns:
        The provider client.

    Raises:
        LLMConfigurationError: The configured key is missing or blank,
            or the base URL is not a bare HTTPS origin.
    """
    key = settings.anthropic_api_key
    if key is None or not key.strip():
        raise LLMConfigurationError(
            "the anthropic provider needs PORTAL_ANTHROPIC_API_KEY: it"
            " refuses to construct a client that would fall back to the"
            " SDK's environment or login-profile credentials"
        )
    base_url = settings.anthropic_base_url.strip() or ANTHROPIC_BASE_URL_DEFAULT
    split = urlsplit(base_url)
    if (split.scheme != "https" or not split.netloc
            or split.path not in ("", "/")
            or split.query or split.fragment or split.username):
        raise LLMConfigurationError(
            "PORTAL_ANTHROPIC_BASE_URL must be an HTTPS origin — scheme"
            " and host only, a port allowed: a path, query or fragment"
            " would tamper with every request, and a username or"
            " password in the URL would replace the application's"
            " credential with whatever was typed there"
        )
    # The SDK logs its full request options — the body included — at
    # debug level, through whatever handlers the root logger holds:
    # ours would carry a client's words as a JSON line. Held at WARNING
    # here, at the one construction site, so no root or deployment
    # level below the application can log a request body. httpx2's own
    # request line is left alone on purpose: host and path, no content.
    logging.getLogger("anthropic").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)
    return AnthropicLLMClient(
        sdk_client=anthropic.Anthropic(
            api_key=key.strip(),
            base_url=base_url,
            max_retries=settings.anthropic_max_retries,
            timeout=httpx2.Timeout(
                settings.anthropic_timeout_seconds,
                connect=_CONNECT_TIMEOUT_SECONDS,
            ),
            http_client=http_client,
        ),
    )


def _build_fake(settings: Settings) -> FakeLLMClient:
    """Build the scripted provider: no scripts, no I/O.

    Args:
        settings: The application settings; unused beyond the
            registry's uniform constructor shape.

    Returns:
        A fake client that answers nothing until a test scripts it.
    """
    return FakeLLMClient()


#: The closed mapping from provider name to constructor. Adding a
#: provider means adding exactly one line here and its implementation
#: module; the contract test pins the set to the two implementations.
#: Immutable, so nothing can register a provider at runtime.
PROVIDERS: Mapping[str, Callable[[Settings], LLMClient]] = MappingProxyType({
    "anthropic": _build_anthropic,
    "fake": _build_fake,
})


def resolve_client(settings: Settings) -> LLMClient:
    """Resolve the configured provider's client from *settings*.

    Args:
        settings: The settings whose ``llm_provider`` and provider
            fields decide the client.

    Returns:
        The provider client, built and ready for its first call.

    Raises:
        LLMConfigurationError: The provider name is unknown (naming the
            value and the valid names), or the provider is ``fake``
            while the environment is production, or the provider is
            ``anthropic`` without a usable key.
    """
    provider = settings.llm_provider
    if provider not in PROVIDERS:
        raise LLMConfigurationError(
            f"unknown llm provider {provider!r}: it matches no"
            f" implementation; valid providers are"
            f" {', '.join(sorted(PROVIDERS))}"
        )
    if provider == "fake" and settings.env == "production":
        raise LLMConfigurationError(
            "the fake llm provider is refused in production: a"
            " scripted client must never answer a real deployment"
            " — set PORTAL_LLM_PROVIDER=anthropic"
        )
    return PROVIDERS[provider](settings)


@lru_cache(maxsize=1)
def _client_from_settings() -> LLMClient:
    """Build the process client once, from the application settings."""
    from app.core.config import get_settings

    return resolve_client(get_settings())


def get_client() -> LLMClient:
    """Return the process's model client.

    Resolved from ``PORTAL_LLM_PROVIDER`` on first use and reused — the
    SDK client underneath holds the connection pool for the life of the
    process. Tests and settings reloads call :func:`reset_client` for a
    fresh one; a resolution that raised is simply retried on the next
    call, so a configuration fix takes effect without a process restart.

    Returns:
        The one provider client for this process.

    Raises:
        LLMConfigurationError: On the first use, for any of the
            refusals :func:`resolve_client` makes.
    """
    return _client_from_settings()


def reset_client() -> None:
    """Forget the cached client (tests, and settings reloads)."""
    _client_from_settings.cache_clear()
