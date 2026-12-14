"""The ``LLMClient`` protocol, the call result and the typed errors.

One call is one request. The protocol's single method takes a purpose
from the closed registry, the rendered prompt text, and nothing else —
no tools, no agent loop, no per-call knobs (WO-12's order forbids both).
The provider is chosen by the registry behind ``PORTAL_LLM_PROVIDER``,
so the engine never names a vendor.

The result carries what the caller asked for and the facts a ledger
needs: the parsed output for a structured purpose or the reply text for
a plain one (never both), the stop reason — read before any content, so
a refusal is a refusal and not a failed parse — the model that
answered, the token counts, the latency and where inference ran as the
response reports it. It never carries the raw SDK response object, so a
later order cannot accidentally store or log one.

Error design: every failure is one of the typed errors below, each with
a static, content-free message. An SDK error's message can quote the
request, so the wrapped exceptions are chained away (``from None``) and
what survives is the exception's class name and, for HTTP errors, the
status code — those two attributes are what callers and the log line
see.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import pydantic

from app.llm.purposes import Purpose


class LLMError(RuntimeError):
    """Base of every typed failure a model call can raise.

    Messages are static categories: never prompt text, response text or
    an SDK error message, because the message is what a log line carries.
    """


class LLMConfigurationError(LLMError):
    """The provider cannot be used as configured.

    An unknown provider name, the fake provider in production, or the
    anthropic provider without a key: raised before any request is made.
    """


class LLMConnectionError(LLMError):
    """The provider could not be reached at all.

    Timeouts and connection failures after the SDK's own retry budget
    (the SDK retries connection errors and timeouts; this client adds no
    second loop — see the provider module's docstring).

    Attributes:
        error_class: The SDK exception's class name — ``APITimeoutError``
            against ``APIConnectError`` is the difference between raising
            the timeout and looking at the network. A category, never
            content.
    """

    def __init__(self, message: str, *, error_class: str | None = None) -> None:
        """Raise with the SDK's class name when there is one.

        Args:
            message: A static category, content-free.
            error_class: The wrapped SDK exception's class name.
        """
        super().__init__(message)
        self.error_class = error_class


class LLMProviderError(LLMError):
    """The provider answered with an HTTP error.

    Attributes:
        status_code: The HTTP status the provider answered, when it did.
        error_class: The SDK exception's class name — a category, never
            content.
    """

    def __init__(self, message: str, *, status_code: int | None,
                 error_class: str) -> None:
        """Raise with the two facts that survive.

        Args:
            message: A static category, content-free.
            status_code: The HTTP status, or ``None`` for a transport
                failure.
            error_class: The wrapped SDK exception's class name.
        """
        super().__init__(message)
        self.status_code = status_code
        self.error_class = error_class


class LLMSpendLimitError(LLMProviderError):
    """The provider refused the call: the workspace spend limit is reached.

    A spend-cap 429 carries no ``retry-after`` and keeps failing until
    the cap lifts, unlike a transient rate limit. Kept distinct from the
    generic provider error so the retry policy (Slice S2) never retries
    one blindly. The application's own per-organisation budget guard is
    a different mechanism and lands with the ledger in Slice S2.
    """


class LLMMalformedOutputError(LLMError):
    """Structured output did not parse against the purpose's schema.

    Never partially applied, never silently repaired, and never carrying
    the malformed content: the message names the purpose and the parse
    failure's class, nothing else.
    """


@dataclass(frozen=True)
class LLMResult:
    """The outcome of one model call, without the raw response.

    Attributes:
        purpose: The purpose the call was made for.
        model: The model that answered, as the response names it.
        stop_reason: The stop reason, read before any content: a refusal
            is reported as ``"refusal"`` with no content attached.
        text: The reply text for a plain purpose; ``None`` otherwise and
            for any stop reason that did not complete the turn.
        parsed: The validated output for a structured purpose; ``None``
            otherwise and for any stop reason that did not complete the
            turn.
        input_tokens: The input tokens the response reports.
        output_tokens: The output tokens the response reports (thinking
            tokens included; the model decides how it split them).
        latency_ms: The wall-clock time of the request, in milliseconds.
        inference_geo: Where the response says inference ran —
            ``"global"`` or ``"us"``; there is no EU value, so this is
            recorded, not promised.
    """

    purpose: Purpose
    model: str
    stop_reason: str | None
    text: str | None = None
    parsed: pydantic.BaseModel | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    inference_geo: str | None = None


@runtime_checkable
class LLMClient(Protocol):
    """The one interface every provider implements.

    One call is one request to one model, named by a purpose from the
    closed registry and pinned by that purpose's table entry: the caller
    chooses why the call is made and hands over the rendered prompt
    text; the pin decides the model, effort, output schema and token
    budget. Implementations must never log the prompt, the response or a
    credential (see the provider modules for the logging contract).
    """

    def complete(self, purpose: Purpose, rendered_input: str) -> LLMResult:
        """Make one model call for *purpose* and return its outcome.

        Args:
            purpose: The purpose from the closed registry; its pin names
                the model, effort, output schema and token budget.
            rendered_input: The fully rendered prompt text; the client
                sends it as the single user message, unmodified.

        Returns:
            The call's outcome: parsed output or reply text according to
            the purpose, the stop reason, token counts, latency and the
            reported inference geography.

        Raises:
            LLMConfigurationError: The provider is not usable as
                configured (checked by the registry before any call).
            LLMConnectionError: The provider could not be reached.
            LLMProviderError: The provider answered with an HTTP error.
            LLMSpendLimitError: The workspace spend limit stopped the
                call.
            LLMMalformedOutputError: Structured output did not parse
                against the purpose's schema.
        """
        ...
