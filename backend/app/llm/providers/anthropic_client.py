"""The Anthropic provider: the official SDK behind the LLMClient protocol.

One call is one ``messages.create`` request. The purpose's pin decides
the model, ``max_tokens``, the effort level and — for a structured
purpose — the output schema; the rendered prompt text is the single user
message, unmodified. No tools and no agent loop. :meth:`complete`
makes that request buffered; :meth:`stream` (WO-14) makes the same
request streamed.

Decisions, each read from the current documentation on 2026-12-14:

* **Who retries: the SDK, alone.** By default it retries twice, follows
  ``x-should-retry`` when present, otherwise retries connection errors,
  timeouts, 408, 409, 429 and 500+, and waits as long as ``retry-after``
  says, else backs off exponentially from 0.5 s to 8 s. This client adds
  no second loop around it — two loops multiply the attempts. It is
  constructed with an explicit ``max_retries`` (from settings, default 2)
  and an explicit timeout (from settings, default 120 s overall with the
  SDK's own 5 s connect timeout; the SDK's default overall timeout is
  ten minutes, far too long for an interview turn). **The retry
  *policy* is Slice S2's**, and the one fact it must know: **a 429 from
  a spend cap has no ``retry-after`` and keeps failing until the cap
  lifts** — it surfaces here as :class:`LLMSpendLimitError` so it is
  never retried blindly.
* **Thinking: never sent.** On ``claude-opus-5-5`` adaptive thinking is
  always on; ``thinking: {"type": "disabled"}`` and ``budget_tokens``
  are both rejected with a 400 at every effort level. Effort — inside
  ``output_config`` — is the control, and it is pinned per purpose.
* **Structured output** goes in the documented wire shape:
  ``output_config={"effort": ..., "format": {"type": "json_schema",
  "schema": ...}}``, with no ``name`` field in the format object. The
  schema on the wire is the SDK's :func:`anthropic.transform_schema`
  rendering of the pinned model: the API's grammar supports none of
  the constraint keywords (``minLength``, ``maxLength``, ``minimum``,
  ``maximum``, ``multipleOf``, ``maxItems``, ``minItems``), and a raw
  ``model_json_schema()`` carrying them is refused with a 400. The
  transform removes each one and states it in the field's
  description, and adds ``additionalProperties: false`` to every
  object — so the wire carries the shape and the caps' text, while
  the returned text is still parsed and validated here against the
  purpose's full pinned model, every constraint enforced: a failure
  is the typed :class:`LLMMalformedOutputError`, never a partial
  value.
* **Refusal** arrives as HTTP 200 with ``stop_reason == "refusal"`` (and
  a ``stop_details`` object that is ``null`` for every other stop
  reason). The stop reason is read before any content: a refusal
  returns no content at all, and Slice S2 turns it into its own
  outcome. Any stop reason that did not complete the turn
  (``max_tokens``, ``pause_turn``, …) likewise returns no content —
  truncated output must never look like a successful parse.
* **Residency:** no ``inference_geo`` request parameter is sent; the
  workspace default governs. The response's ``usage.inference_geo`` —
  ``"global"`` or ``"us"``, there is no EU value — reaches the result
  unchanged, so the ledger (Slice S2) records where inference actually
  ran.

Logging: one line per call — purpose, model, outcome (the stop reason,
or the failure category), latency and token counts. Never the prompt,
never the response text or parsed output, never a refusal's
explanation. On failure, the line carries the exception's class name
and status code only, and the SDK exception is chained away
(``from None``) because its message can quote the request.

Lifecycle: one instance holds one SDK client (and its connection pool)
for the life of the process; the registry constructs it once and tests
reset it through the registry. The constructor takes the SDK client
already built — the registry is the one place that builds one, with an
explicit key and base URL, so neither the credential nor the
destination can come from the SDK's environment — and a test hands in a
client over an in-memory transport; nothing else can construct a
provider with different settings.

A purpose given as its snake_case string id — an id read back from a
ledger, say — is coerced to the enum before anything is sent; an
unknown id is the typed :class:`UnknownPurposeError` raised before any
request is made, never an ``AttributeError`` after the call is paid
for.
"""

from __future__ import annotations

import collections.abc
import json
import logging
import time
from typing import TYPE_CHECKING, Any

import anthropic
import pydantic
from anthropic import transform_schema

from app.llm.client import (
    LLMConnectionError,
    LLMError,
    LLMMalformedOutputError,
    LLMProviderError,
    LLMResult,
    LLMSpendLimitError,
    completed_stop_reason,
)
from app.llm.purposes import Purpose, PurposePin, UnknownPurposeError, pin_for

if TYPE_CHECKING:
    from anthropic import Anthropic

logger = logging.getLogger(__name__)


def _coerce(purpose: Purpose | str) -> Purpose:
    """Return *purpose* as a purpose member, or refuse it.

    A caller may hand over a purpose's snake_case id — an id read back
    from a ledger, say — and it must become the enum member before
    anything is sent, so no ``str`` reaches code that reads
    ``purpose.value`` after the call is paid for.

    Args:
        purpose: A purpose member or its snake_case id.

    Returns:
        The purpose member.

    Raises:
        UnknownPurposeError: The value matches no purpose — raised
            before any request is made.
    """
    if isinstance(purpose, Purpose):
        return purpose
    try:
        return Purpose(purpose)
    except ValueError:
        raise UnknownPurposeError(purpose) from None


class AnthropicLLMClient:
    """The provider implementation through the official ``anthropic`` SDK."""

    def __init__(self, *, sdk_client: Anthropic) -> None:
        """Hold one SDK client for the process's calls.

        Args:
            sdk_client: The constructed SDK client — built by the
                registry in production, or by a test over an in-memory
                transport. It must have been constructed with an
                explicit API key, retry budget and timeout: a bare
                ``Anthropic()`` would pick up ``ANTHROPIC_API_KEY`` or a
                login profile from the environment.
        """
        self._sdk = sdk_client

    def complete(self, purpose: Purpose, rendered_input: str) -> LLMResult:
        """Make one request for *purpose* and return its outcome.

        Args:
            purpose: The purpose from the closed registry, or its
                snake_case id; its pin names the model, effort, output
                schema and token budget.
            rendered_input: The fully rendered prompt text; sent as the
                single user message, unmodified.

        Returns:
            The call's outcome: parsed output or reply text according to
            the purpose, the stop reason, token counts, latency and the
            reported inference geography. A stop reason that did not
            complete the turn returns no content.

        Raises:
            UnknownPurposeError: The purpose matches nothing in the
                closed registry — raised before any request is sent.
            LLMConnectionError: The provider could not be reached after
                the SDK's retry budget.
            LLMProviderError: The provider answered with an HTTP error.
            LLMSpendLimitError: The workspace spend limit stopped the
                call.
            LLMMalformedOutputError: Structured output did not parse
                against the purpose's schema.
        """
        purpose = _coerce(purpose)
        pin = pin_for(purpose)
        request = self._request_for(pin, rendered_input)
        started = time.monotonic()
        try:
            response = self._sdk.messages.create(**request)
        except anthropic.EnforcedSpendLimitReachedError as error:
            # chained away: the SDK message can quote the request
            failure = LLMSpendLimitError(
                "the provider refused the call: the workspace spend"
                " limit is reached and will keep refusing until it"
                " lifts",
                status_code=self._status_of(error),
                error_class=type(error).__name__,
            )
            self._log_failure(
                purpose, pin.model, failure,
                (time.monotonic() - started) * 1000.0)
            raise failure from None
        except anthropic.APIConnectionError as error:
            failure = LLMConnectionError(
                f"the provider could not be reached: {type(error).__name__}",
                error_class=type(error).__name__,
            )
            self._log_failure(
                purpose, pin.model, failure,
                (time.monotonic() - started) * 1000.0)
            raise failure from None
        except anthropic.APIError as error:
            failure = LLMProviderError(
                "the provider refused the call",
                status_code=self._status_of(error),
                error_class=type(error).__name__,
            )
            self._log_failure(
                purpose, pin.model, failure,
                (time.monotonic() - started) * 1000.0)
            raise failure from None
        latency_ms = (time.monotonic() - started) * 1000.0
        usage = response.usage
        tokens = (usage.input_tokens, usage.output_tokens)

        # the stop reason is read before any content: a refusal is a
        # refusal, and no other incomplete turn yields content
        stop_reason = response.stop_reason
        if not completed_stop_reason(stop_reason):
            self._log_success(
                purpose, response.model, stop_reason, latency_ms, tokens)
            return LLMResult(
                purpose=purpose,
                model=response.model,
                stop_reason=stop_reason,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_ms=latency_ms,
                inference_geo=usage.inference_geo,
            )

        text = self._text_of(response)
        if pin.schema_model is None:
            self._log_success(
                purpose, response.model, stop_reason, latency_ms, tokens)
            return LLMResult(
                purpose=purpose,
                model=response.model,
                stop_reason=stop_reason,
                text=text,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_ms=latency_ms,
                inference_geo=usage.inference_geo,
            )
        # the facts of a malformed attempt ride the typed error so the
        # ledger records the real spend: tokens, the model that
        # answered, the completed stop reason and the geography
        try:
            parsed = self._parse_structured(
                purpose, pin, text, latency_ms=latency_ms)
        except LLMMalformedOutputError as malformed:
            malformed.input_tokens = usage.input_tokens
            malformed.output_tokens = usage.output_tokens
            malformed.model = response.model
            malformed.stop_reason = stop_reason
            malformed.inference_geo = usage.inference_geo
            raise
        self._log_success(
            purpose, response.model, stop_reason, latency_ms, tokens)
        return LLMResult(
            purpose=purpose,
            model=response.model,
            stop_reason=stop_reason,
            parsed=parsed,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=latency_ms,
            inference_geo=usage.inference_geo,
        )

    def stream(
            self, purpose: Purpose, rendered_input: str, *,
            on_text: collections.abc.Callable[[str], None],
    ) -> LLMResult:
        """Make one streamed request for *purpose* (WO-14).

        The same request :meth:`complete` builds — the pin decides
        everything — consumed through the SDK's streaming helper: the
        reply's text is yielded piece by piece through *on_text* as
        the provider produces it, and the final message (its usage,
        stop reason and model) is read after the stream ends. Errors
        are typed exactly as the buffered call's are; an error event
        the provider sends mid-stream surfaces as
        :class:`anthropic.APIStatusError` while the body is read —
        carrying the stream's own 200 for its status, not an error
        status — and is mapped like any other HTTP error, to
        :class:`LLMProviderError`. The SDK retries nothing once the
        stream has begun, and neither does this client: a stream that
        already yielded cannot be replayed.

        Args:
            purpose: The purpose from the closed registry, or its
                snake_case id.
            rendered_input: The fully rendered prompt text.
            on_text: Called with each text piece as it arrives.

        Returns:
            The call's outcome, with the whole reply in ``text``.

        Raises:
            The same typed errors as :meth:`complete`.
        """
        purpose = _coerce(purpose)
        pin = pin_for(purpose)
        request = self._request_for(pin, rendered_input)
        started = time.monotonic()
        try:
            with self._sdk.messages.stream(**request) as stream:
                for piece in stream.text_stream:
                    on_text(piece)
                response = stream.get_final_message()
        except anthropic.EnforcedSpendLimitReachedError as error:
            failure = LLMSpendLimitError(
                "the provider refused the streamed call: the workspace"
                " spend limit is reached and will keep refusing until"
                " it lifts",
                status_code=self._status_of(error),
                error_class=type(error).__name__,
            )
            self._log_failure(
                purpose, pin.model, failure,
                (time.monotonic() - started) * 1000.0)
            raise failure from None
        except anthropic.APIConnectionError as error:
            failure = LLMConnectionError(
                f"the provider could not be reached: {type(error).__name__}",
                error_class=type(error).__name__,
            )
            self._log_failure(
                purpose, pin.model, failure,
                (time.monotonic() - started) * 1000.0)
            raise failure from None
        except anthropic.APIError as error:
            failure = LLMProviderError(
                "the provider refused the streamed call",
                status_code=self._status_of(error),
                error_class=type(error).__name__,
            )
            self._log_failure(
                purpose, pin.model, failure,
                (time.monotonic() - started) * 1000.0)
            raise failure from None
        latency_ms = (time.monotonic() - started) * 1000.0
        usage = response.usage
        stop_reason = response.stop_reason

        # the stop reason is read before any content, exactly as the
        # buffered call reads it: no incomplete turn yields content
        if not completed_stop_reason(stop_reason):
            self._log_success(
                purpose, response.model, stop_reason, latency_ms,
                (usage.input_tokens, usage.output_tokens))
            return LLMResult(
                purpose=purpose,
                model=response.model,
                stop_reason=stop_reason,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_ms=latency_ms,
                inference_geo=usage.inference_geo,
            )
        text = self._text_of(response)
        self._log_success(
            purpose, response.model, stop_reason, latency_ms,
            (usage.input_tokens, usage.output_tokens))
        return LLMResult(
            purpose=purpose,
            model=response.model,
            stop_reason=stop_reason,
            text=text,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=latency_ms,
            inference_geo=usage.inference_geo,
        )

    def _request_for(
            self, pin: PurposePin, rendered_input: str,
    ) -> dict[str, Any]:
        """Build the one request the pin and the input fully decide.

        Args:
            pin: The purpose's pin.
            rendered_input: The rendered prompt text.

        Returns:
            The ``messages.create`` keyword arguments: model, budget,
            one user message and the output config with its effort
            level and, for a structured purpose, the schema in the
            documented shape — the SDK's ``transform_schema`` rendering
            of the pinned model, whose constraint keywords the API's
            grammar would refuse with a 400. No ``thinking``
            parameter — see the module docstring — and no tools.
        """
        output_config: dict[str, Any] = {"effort": pin.effort}
        if pin.schema_model is not None:
            output_config["format"] = {
                "type": "json_schema",
                "schema": transform_schema(pin.schema_model),
            }
        return {
            "model": pin.model,
            "max_tokens": pin.max_tokens,
            "messages": [{"role": "user", "content": rendered_input}],
            "output_config": output_config,
        }

    @staticmethod
    def _text_of(response: anthropic.types.Message) -> str:
        """Return the response's text, from its text blocks only.

        Thinking blocks, when the response carries any, are skipped:
        the reply is the text.

        Args:
            response: The parsed SDK message.

        Returns:
            The concatenated text blocks.
        """
        return "\n".join(
            block.text
            for block in response.content
            if block.type == "text"
        )

    @staticmethod
    def _parse_structured(
        purpose: Purpose, pin: PurposePin, text: str, *, latency_ms: float,
    ) -> pydantic.BaseModel:
        """Parse and validate a structured purpose's output.

        The wire schema is the transformed rendering, whose
        descriptions state the caps but enforce nothing, so the
        response is validated here against the purpose's full pinned
        model.

        Args:
            purpose: The purpose, named in the error.
            pin: The purpose's pin, whose schema decides.
            text: The response's text.
            latency_ms: The call's duration, for the failure's log line.

        Returns:
            The validated output model.

        Raises:
            LLMMalformedOutputError: The text is not JSON, or does not
                validate. The error carries the purpose and the parse
                failure's class name — never the malformed content.
        """
        assert pin.schema_model is not None  # narrowed by the caller
        try:
            payload = json.loads(text)
            return pin.schema_model.model_validate(payload)
        except (ValueError, pydantic.ValidationError) as error:
            logger.info(
                "llm call failed: purpose=%s model=%s"
                " outcome=malformed_output error=%s latency_ms=%.0f",
                purpose.value, pin.model, type(error).__name__, latency_ms,
            )
            raise LLMMalformedOutputError(
                f"structured output for purpose {purpose.value} did not"
                f" parse against schema {pin.schema_name}:"
                f" {type(error).__name__}"
            ) from None

    @staticmethod
    def _status_of(error: anthropic.APIError) -> int | None:
        """Return the HTTP status of *error* when it carries one.

        Args:
            error: The SDK exception.

        Returns:
            The status code, or ``None`` for a transport failure.
        """
        return getattr(error, "status_code", None)

    @staticmethod
    def _log_success(
        purpose: Purpose,
        model: str,
        stop_reason: str | None,
        latency_ms: float,
        tokens: tuple[int, int],
    ) -> None:
        """Log one completed call: facts only, never content.

        Args:
            purpose: The purpose the call was made for.
            model: The model that answered.
            stop_reason: The outcome category.
            latency_ms: The wall-clock duration.
            tokens: The (input, output) token counts.
        """
        logger.info(
            "llm call complete: purpose=%s model=%s outcome=%s"
            " latency_ms=%.0f input_tokens=%d output_tokens=%d",
            purpose.value, model, stop_reason, latency_ms,
            tokens[0], tokens[1],
        )

    @staticmethod
    def _log_failure(
        purpose: Purpose, model: str, failure: LLMError, latency_ms: float,
    ) -> None:
        """Log one failed call: category, class name and status only.

        The class written is the underlying one the failure carries —
        the SDK's own class for connection and HTTP failures — so an
        operator can tell a timeout from a refused connection and a
        spend cap from a transient rate limit.

        Args:
            purpose: The purpose the call was made for.
            model: The model that was asked.
            failure: The typed failure being raised.
            latency_ms: The call's duration before the failure.
        """
        status = getattr(failure, "status_code", None)
        error_class = getattr(failure, "error_class", None) or type(failure).__name__
        logger.info(
            "llm call failed: purpose=%s model=%s outcome=error"
            " error=%s status=%s latency_ms=%.0f",
            purpose.value, model, error_class,
            status, latency_ms,
        )
