"""The ``LLMClient`` protocol, the call result and the typed errors.

One call is one request. The protocol's two methods take a purpose
from the closed registry, the rendered prompt text, and nothing else —
no tools, no agent loop, no per-call knobs (WO-12's order forbids
both). :meth:`LLMClient.complete` returns the buffered outcome;
:meth:`LLMClient.stream` (WO-14) yields the reply's text as the
provider produces it, under the same pins. The provider is chosen by
the registry behind ``PORTAL_LLM_PROVIDER``, so the engine never
names a vendor.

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

import collections.abc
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
    Through the streamed door also a purpose it does not serve, a
    prompt version no committed template holds, or a deadline that is
    not positive — each before any request, any seat or any budget
    check, as the door's own refusals.
    """


class LLMConnectionError(LLMError):
    """The provider could not be reached at all.

    Timeouts and connection failures after the SDK's own retry budget
    (the SDK retries connection errors and timeouts; this client adds no
    second loop — see the provider module's docstring).

    Attributes:
        error_class: The SDK exception's class name — ``APITimeoutError``
            against ``APIConnectionError`` is the difference between a
            request that timed out and one that could not connect. A
            category, never content.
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
            For an ``error`` event the provider sends inside a stream
            this is the stream's own 200 — the request succeeded and the
            stream then failed — and the error class tells the two
            apart.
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

    Attributes:
        input_tokens: The tokens the failed attempt consumed, when the
            response reported them — the spend was real even though the
            output was not usable, and the ledger records it. A category,
            never content.
        output_tokens: The output tokens of the same failed attempt.
        model: The model the response names — the response completed its
            turn and only the content failed to parse, so the attempt's
            facts ride the error to the ledger.
        stop_reason: The response's stop reason (a completed one: the
            turn ended and the text did not parse).
        inference_geo: Where the response says inference ran.
    """

    def __init__(self, message: str) -> None:
        """Raise with no response facts; the client fills in what it has.

        Args:
            message: A static category, content-free.
        """
        super().__init__(message)
        self.input_tokens: int = 0
        self.output_tokens: int = 0
        self.model: str | None = None
        self.stop_reason: str | None = None
        self.inference_geo: str | None = None


class LLMRefusalError(LLMError):
    """The model refused the request: ``stop_reason == "refusal"``.

    A refusal arrives as HTTP 200 and is billed, but it is not an
    answer: it is its own outcome, never retried and never carrying the
    refusal's text or its explanation. The call helper raises it after
    writing the ledger row, so the spent tokens stay accounted.
    """


class LLMTruncationError(LLMError):
    """The response was cut off: ``stop_reason == "max_tokens"``.

    A truncated structured output must never look like a successful
    parse: whatever text arrived is incomplete by definition, so it is
    discarded and this typed outcome is raised instead. Not retried at
    the same budget — the pin's ``max_tokens`` is what it is, and a
    retry would produce the same truncation.
    """


class LLMIncompleteTurnError(LLMError):
    """The turn ended in a state that is neither a known outcome nor ok.

    The reference's stop-reason set is open: ``pause_turn`` and values
    added later are neither completed turns nor the known refusal and
    truncation outcomes, and the client returns no content for any of
    them. Booking such a response as a success would hand the caller a
    result whose ``text`` and ``parsed`` are both ``None`` after the
    call was paid for — so the door records the spend and raises this
    typed error instead, and a structural guard raises it even for a
    completed stop reason that somehow carried no content.
    """


class LLMBudgetExhaustedError(LLMError):
    """The organisation's own monthly budget stopped the call.

    Raised before any request is sent, so nothing is spent: the message
    names which budget was reached — token or cost — and the
    organisation id, never any prompt or response content. The month is
    the calendar month in UTC; a new month starts the budget over.
    """


class LLMGateTimeoutError(LLMError):
    """The concurrency gate could not offer a seat in time.

    The process-wide gate caps calls in flight; a call that waits past
    the configured wait budget fails with this typed error instead of
    blocking the caller forever. Interactive purposes hold reserved
    seats, so this is the batch path's outcome in practice.
    """


class LLMTurnTimeoutError(LLMError):
    """A streamed call outlived the turn's deadline (WO-14).

    The interview turn runs under a wall-clock deadline the application
    owns, because the SDK's own timeout arithmetic (the provider
    timeout retried twice) can exceed the bridge's ceiling for the
    streamed response. The streamed door checks the deadline before
    the request and between the provider's events; a provider that
    streams nothing at all stays the SDK's own read timeout's to end.
    Whatever tokens had arrived are discarded — an incomplete reply is
    never a success — and the spend the response reported is recorded
    first, so the deadline costs nothing unaccounted.
    """


#: The stop reasons that completed the turn, so content may be read —
#: the public mirror of the provider client's private set. Every other
#: stop reason (a refusal, ``max_tokens``, ``pause_turn``, and anything
#: the provider adds later) yields no content, and the call helper maps
#: each to a typed non-ok outcome.
COMPLETED_STOP_REASONS: frozenset[str] = frozenset(
    {"end_turn", "stop_sequence"})


def completed_stop_reason(stop_reason: str | None) -> bool:
    """Return whether *stop_reason* completed the turn.

    Args:
        stop_reason: The response's stop reason.

    Returns:
        True only for the stop reasons whose content the caller may
        read (``end_turn``, ``stop_sequence``); False for a refusal,
        ``max_tokens``, ``pause_turn``, ``None`` and any value the
        provider adds later.
    """
    return stop_reason in COMPLETED_STOP_REASONS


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

    def stream(
            self, purpose: Purpose, rendered_input: str, *,
            on_text: collections.abc.Callable[[str], None],
    ) -> LLMResult:
        """Make one streamed model call for *purpose*.

        The same contract as :meth:`complete` — the purpose's pin
        decides everything, the prompt travels as the single user
        message — except the reply's text is yielded piece by piece
        through *on_text* **as the provider produces it** (WO-14
        AC-2: never one burst after the whole reply), and the returned
        result carries the whole reply. Used by the streamed door
        (:func:`app.llm.streaming.stream_call`) for the purposes a
        client sits waiting on.

        Args:
            purpose: The purpose from the closed registry; its pin
                names the model, effort, output schema and token
                budget.
            rendered_input: The fully rendered prompt text.
            on_text: Called with each piece of the reply text as it
                arrives, from the calling thread. May be called zero
                times (a refusal yields no content), but a completed
                reply arrives in pieces, not as one.

        Returns:
            The call's outcome, with the whole reply in ``text`` for a
            plain purpose — the same fields :meth:`complete` returns.

        Raises:
            The same typed errors as :meth:`complete`, raised after the
            stream ended or failed; a mid-stream provider error is an
            :class:`LLMProviderError` or :class:`LLMConnectionError`
            like its buffered counterpart. In the SDK this repository
            pins (``anthropic`` 2.20.0), measured: an ``error`` event
            the provider sends inside the stream is raised by the SDK
            as its own status error while the body is read, with the
            stream's 200 for a status, and maps to
            :class:`LLMProviderError`; a connection that drops or stalls
            while the body is read is wrapped by the SDK in its own
            connection error and maps to :class:`LLMConnectionError`.
            The vendor's errors page lists ``httpx2.TransportError`` for
            the second, so an SDK upgrade must re-measure both — the
            mapping tests in ``backend/tests/test_wo14.py`` do, through
            this client over the in-memory transport.
        """
        ...
