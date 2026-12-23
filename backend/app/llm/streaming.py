"""The streamed door: one seat, one budget check, one ledger row (WO-14).

A streamed model call goes through exactly what :func:`app.llm.calls.make_call`
puts around a buffered one, in the same order, with the one difference
the streaming itself demands — the reply's text is handed to a caller's
callback as the provider yields it, so a client watches the reply grow.

Per attempt:

1. **A seat from the process-wide gate** — the same gate, the same
   reserved interactive seats; the interview reply holds its seat for
   the whole stream, on every exit path.
2. **The budget, inside the seat, before the first byte** — an
   organisation over budget is refused before anything is sent, and
   the stream says so; the caller's error event is the client's, not
   a hung connection.
3. **The provider call**, through the provider client's own
   ``stream`` method. Every text piece crosses ``on_text``, and the
   deadline is checked before the request and inside every crossing:
   a stream that drips past the turn's deadline is cut by
   :class:`LLMTurnTimeoutError` rather than pinning a seat under a
   bridge that has already gone. A provider that yields nothing at
   all cannot be interrupted from this thread — the SDK's own read
   timeout ends that call — which is exactly why the deadline this
   module checks is the *caller's* backstop, not the only bound: the
   route stops waiting on its own clock (``ARCHITECTURE.md`` §9's
   300-second ceiling is the caller's to hold).
4. **The ledger row, still inside the seat, on every exit that a
   result or a typed error comes out of** — success, refusal,
   truncation, connection failure, provider error and the deadline
   itself. Whatever usage the response reported rides the typed errors
   to the ledger, exactly as the buffered door's do; when nothing
   arrived, the row records the attempt with zero tokens and the
   outcome's category, because even a failed attempt is a fact. Two
   kinds of exit write no row. A refusal before the call — a
   configuration error, an exhausted budget, a gate that offered no
   seat — sends nothing and spends nothing. An untyped failure — an
   exception no typed outcome names, because the provider client has
   no mapping clause for it — carries no fact a row could hold: its
   tokens are unknown and its outcome would be a guess. The turn engine
   logs that failure with its class and the place it was raised; its
   repair is a mapping clause in the provider client, which makes it
   typed, and so recorded.

No retries happen here. A streamed reply that failed mid-stream has
already shown its tokens to a client; replaying them would forge a
second answer out of one question. The SDK's own retries apply only
before the first event, and that is the whole retry budget a streamed
turn gets.

The purpose must be a plain-text one: structured output through this
door would need the malformed-retry loop, and a retry that has to
resend tokens a client already saw is the thing this door exists not
to do.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

from app.llm import calls as _calls
from app.llm.client import (
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMIncompleteTurnError,
    LLMRefusalError,
    LLMResult,
    LLMSpendLimitError,
    LLMTruncationError,
    LLMTurnTimeoutError,
    completed_stop_reason,
)
from app.llm.purposes import Purpose, UnknownPurposeError, pin_for
from app.llm.registry import get_client

if TYPE_CHECKING:
    from app.core.config import Settings

logger = logging.getLogger(__name__)


def stream_call(
        organisation_id: uuid.UUID,
        purpose: Purpose | str,
        rendered_input: str,
        *,
        prompt_version: str,
        on_text: Callable[[str], None],
        deadline_seconds: float,
        project_id: uuid.UUID | None = None,
) -> LLMResult:
    """Stream one model call through the door and return its result.

    Args:
        organisation_id: The organisation whose budget the call draws on.
        purpose: The purpose from the closed registry, or its
            snake_case id; it must be a plain-text purpose.
        rendered_input: The fully rendered prompt text.
        prompt_version: The version of the template the prompt was
            rendered from — the committed manifest's key; anything
            else is refused before any request.
        on_text: Called with each piece of the reply as it arrives,
            from this thread. May be called zero times.
        deadline_seconds: The wall-clock budget for the whole stream,
            in seconds; the call is refused or cut at the deadline so
            the caller never waits past its own ceiling.
        project_id: The project the call belongs to, when one does.

    Returns:
        The validated :class:`~app.llm.client.LLMResult` with the whole
        reply text; never a contentless success.

    Raises:
        UnknownPurposeError: The purpose matches nothing in the closed
            registry — before any budget check or request.
        LLMConfigurationError: The prompt version is not a template in
            the committed manifest, or the purpose is structured —
            both before any budget check or request.
        LLMTurnTimeoutError: The stream outlived *deadline_seconds*;
            whatever spend the response reported is recorded first.
        LLMError: Every other typed failure the buffered door raises:
            budget exhaustion, a gate timeout, the provider's own
            connection, provider and spend-limit errors, a refusal, a
            truncation, or an incomplete turn.
    """
    if isinstance(purpose, str):
        try:
            purpose = Purpose(purpose)
        except ValueError:
            raise UnknownPurposeError(purpose) from None
    pin = pin_for(purpose)
    if pin.schema_model is not None:
        raise LLMConfigurationError(
            f"the streamed door serves plain-text purposes only:"
            f" {purpose.value} carries the structured schema"
            f" {pin.schema_name!r} — a structured answer cannot be"
            " retried past tokens a client has already seen"
        )
    if prompt_version not in _calls._prompt_versions():
        raise LLMConfigurationError(
            f"prompt version {prompt_version!r} is not a template in"
            " the committed manifest (backend/app/llm/prompts): a"
            " ledger row's prompt_version must cite a real template"
        )
    if deadline_seconds <= 0:
        raise LLMConfigurationError(
            "the streamed call's deadline must be positive: a"
            " deadline that is already past would pin a gate seat"
            " against a stream nobody can wait for"
        )

    client = get_client()
    settings = _settings()
    deadline = time.monotonic() + deadline_seconds
    started = time.monotonic()

    def _on_text(piece: str) -> None:
        """Hand one piece over, after the deadline check.

        Raises:
            LLMTurnTimeoutError: When the stream crossed the deadline —
                raised from inside the provider's iteration, which
                unwinds its stream naturally.
        """
        if time.monotonic() >= deadline:
            raise LLMTurnTimeoutError(
                "the streamed reply outlived the turn's deadline: an"
                " incomplete reply is discarded, never returned"
            )
        on_text(piece)

    with _calls._gate().slot(purpose):
        # inside the seat: the budget is checked before the first byte,
        # and a refused call holds its seat only for this check
        _calls._check_budget(organisation_id, settings)
        try:
            result = client.stream(
                purpose, rendered_input, on_text=_on_text)
        except LLMError as error:
            # every typed failure — the provider client's own mapping,
            # and this door's deadline — records its attempt first
            _record_stream_failure(
                organisation_id, purpose, pin=pin,
                prompt_version=prompt_version, project_id=project_id,
                started=started, error=error)
            raise

        # the stop reason is read before any content: a refusal, a
        # truncation and any other turn that did not complete are each
        # their own typed outcome, recorded and raised
        if result.stop_reason == "refusal":
            _record(
                organisation_id, purpose, pin, prompt_version,
                project_id, started, result, outcome="refusal")
            raise LLMRefusalError(
                f"the model refused the request for purpose"
                f" {purpose.value}: a refusal is an outcome, not an"
                " answer")
        if result.stop_reason == "max_tokens":
            _record(
                organisation_id, purpose, pin, prompt_version,
                project_id, started, result, outcome="truncated")
            raise LLMTruncationError(
                f"the streamed reply for purpose {purpose.value} was"
                " truncated at the max_tokens budget: an incomplete"
                " reply is never a success")
        if not completed_stop_reason(result.stop_reason):
            _record(
                organisation_id, purpose, pin, prompt_version,
                project_id, started, result,
                outcome="incomplete_turn")
            raise LLMIncompleteTurnError(
                f"the streamed turn for purpose {purpose.value} ended"
                f" with stop_reason {result.stop_reason!r}, which"
                " neither completed the turn nor names a known"
                " outcome: no content is returned and the spend is"
                " recorded")
        # the structural guard: a success must carry its text — for a
        # text purpose, empty or whitespace-only is as contentless as
        # none
        if result.text is None or not result.text.strip():
            _record(
                organisation_id, purpose, pin, prompt_version,
                project_id, started, result, outcome="incomplete_turn")
            raise LLMIncompleteTurnError(
                f"a text purpose ({purpose.value}) returned no usable"
                " reply: a contentless result is never a success")

        _record(
            organisation_id, purpose, pin, prompt_version, project_id,
            started, result, outcome="ok")
        return result


def _outcome_of(error: LLMError) -> str:
    """Return the ledger outcome a typed failure maps to.

    Args:
        error: The typed failure the stream raised.

    Returns:
        The closed outcome set's member for it.
    """
    if isinstance(error, LLMTurnTimeoutError):
        return "incomplete_turn"
    return {
        LLMRefusalError: "refusal",
        LLMTruncationError: "truncated",
        LLMIncompleteTurnError: "incomplete_turn",
        LLMConnectionError: "connection_error",
        LLMSpendLimitError: "spend_limit",
    }.get(type(error), "provider_error")


def _record_stream_failure(
        organisation_id: uuid.UUID,
        purpose: Purpose,
        *,
        pin: object,
        prompt_version: str,
        project_id: uuid.UUID | None,
        started: float,
        error: LLMError,
) -> None:
    """Record one failed streamed attempt on the ledger.

    The facts the typed error carries (a structured-purpose error's
    token counts; nothing for a stream that died before usage) ride to
    the row, exactly as the buffered door's failures do.

    Args:
        organisation_id: The organisation whose budget the call drew on.
        purpose: The purpose the call was made for.
        pin: The purpose's pin (its model prices the attempt).
        prompt_version: The template version the call rendered.
        project_id: The project the call belonged to, when one did.
        started: The monotonic mark the attempt began at.
        error: The typed failure being raised.
    """
    from app.llm.calls import _record_call

    _record_call(
        organisation_id, purpose,
        model=getattr(error, "model", None) or _pin_model(pin),
        price_model=_pin_model(pin), prompt_version=prompt_version,
        project_id=project_id,
        input_tokens=getattr(error, "input_tokens", 0) or 0,
        output_tokens=getattr(error, "output_tokens", 0) or 0,
        latency_ms=(time.monotonic() - started) * 1000.0,
        outcome=_outcome_of(error),
        stop_reason=getattr(error, "stop_reason", None),
        inference_geo=getattr(error, "inference_geo", None),
        provider=_provider_name(),
    )


def _record(
        organisation_id: uuid.UUID,
        purpose: Purpose,
        pin: object,
        prompt_version: str,
        project_id: uuid.UUID | None,
        started: float,
        result: LLMResult,
        *,
        outcome: str,
) -> None:
    """Record one streamed attempt's outcome on the ledger.

    Args:
        organisation_id: The organisation whose budget the call drew on.
        purpose: The purpose the call was made for.
        pin: The purpose's pin (its model prices the attempt).
        prompt_version: The template version the call rendered.
        project_id: The project the call belonged to, when one did.
        started: The monotonic mark the attempt began at.
        result: The provider's result, carrying the usage facts.
        outcome: The closed outcome set's member for this attempt.
    """
    from app.llm.calls import _record_call

    _record_call(
        organisation_id, purpose,
        model=result.model or _pin_model(pin),
        price_model=_pin_model(pin), prompt_version=prompt_version,
        project_id=project_id,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=(time.monotonic() - started) * 1000.0,
        outcome=outcome, stop_reason=result.stop_reason,
        inference_geo=result.inference_geo,
        provider=_provider_name(),
    )


def _pin_model(pin: object) -> str:
    """Return the pin's model — what the attempt is priced by."""
    return pin.model


def _provider_name() -> str:
    """Return the configured provider's name, for the ledger row."""
    return _settings().llm_provider


def _settings() -> Settings:
    """Return the process settings (the door's own read point)."""
    from app.core.config import get_settings

    return get_settings()
