"""The one door every model call goes through (WO-12 S2).

A caller never touches the provider client directly: it calls
:func:`make_call` with an organisation, a purpose from the closed
table, the rendered prompt text and the prompt version it rendered.
The helper owns the whole lifecycle, in this order per attempt:

1. **A seat from the process-wide gate.** A bounded number of calls run
   at once, with seats reserved for the interactive purposes; the seat
   is held for the whole attempt and returned on every path — the
   context manager guarantees it. A refused call holds its seat only
   for the check that refused it.
2. **The budget, inside the seat.** The organisation's ledger is summed
   for the current UTC calendar month — plus any spend a broken ledger
   could not record (below) — and checked against its monthly token and
   cost budgets: the organisation row's value when it has one, the
   settings default when the column is NULL, never "unlimited".
   Checking inside the seat is what bounds a burst: seats are few, and
   a finished call's ledger row is committed before its seat frees, so
   the calls queued behind it see its spend. **The limits this leaves,
   stated plainly:** calls in flight are not in the ledger yet, so a
   budget can be overshot by at most (the gate's cap minus 1) in-flight
   calls per process — every seat's own check sees the rows of every
   call that finished before it took the seat. And a budget is a stop
   line, not a reservation: a call is refused once the month's recorded
   spend has reached the budget, so a budget smaller than one call
   still admits one call — the spend of the call about to happen is
   unknowable in advance, and only the next call is refused.
3. **The provider call, with the one retry the SDK cannot do.** The
   client's own typed errors all propagate, each recorded in the
   ledger; a malformed structured response — HTTP 200 that does not
   parse — is retried at most the configured number of times with
   back-off and then raises. A refusal, a truncation and a spend-cap
   error are never retried; connection errors and timeouts stay the
   SDK's to retry (its budget, its ``retry-after``).
4. **The ledger row, still inside the seat.** One row per provider
   request — the attempts of a retried call included, because each
   attempt spent real tokens — written through the service factory,
   never a request session. If the row cannot be written, the call's
   validated answer is still returned, a warning is logged, and the
   attempt's tokens and exact-decimal cost are added to a process-local
   record of unwritten spend so the next budget check still sees them:
   a ledger that cannot be written must not blind the budget. The row
   holds facts only (see ``app/models/ai_calls.py``); nothing here ever
   logs a prompt, a response or an exception message, because those can
   carry either.
5. **The seat released**, and every stop reason the client did not
   complete — a refusal, a truncation, a pause, or a value the provider
   adds later — is its own typed outcome, never a contentless success.

The parsed output is returned whole or the typed error is raised: a
caller can never receive a partially validated model, and a structural
guard at the end of the success path refuses any result that carries
no content for its purpose, so a new stop reason can never be booked
as ``ok``.

**The unwritten-spend record, its rules and its limit:** one entry per
organisation **and month** whose ledger write failed, holding the
tokens and the exact-decimal cost that no row recorded, guarded by a
lock. It grows only when a write fails, and the current month's entry
never shrinks — the rows it stands for do not exist. A past month's
entry no longer counts once the month has turned over, and the next
budget check prunes it, so the record holds at most one entry per
organisation; the whole record leaves only through
:func:`reset_unwritten_spend` (the test reset). It is per process: a
restart forgets it, and the spend it stood for is then unaccounted
until the ledger is repaired by hand. Better visibly conservative than
silently blind.
"""

from __future__ import annotations

import datetime
import decimal
import json
import logging
import threading
import time
import uuid
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
from app.core.database import SessionLocal
from app.llm.client import (
    LLMBudgetExhaustedError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMIncompleteTurnError,
    LLMMalformedOutputError,
    LLMProviderError,
    LLMRefusalError,
    LLMResult,
    LLMSpendLimitError,
    LLMTruncationError,
    completed_stop_reason,
)
from app.llm.gate import CallGate
from app.llm.pricing import cost_of
from app.llm.purposes import Purpose, UnknownPurposeError, pin_for
from app.llm.registry import get_client
from app.models import AICall, Organisation

logger = logging.getLogger(__name__)

#: The process-wide gate and the settings it was built from, with the
#: lock that guards its lazy construction. Rebuilt when the settings'
#: gate knobs change; :func:`reset_gate` forgets it for tests.
_GATE: CallGate | None = None
_GATE_KEY: tuple[int, int, float] | None = None
_GATE_LOCK = threading.Lock()

#: The committed manifest's template stems, loaded once per process.
#: A ledger row's ``prompt_version`` must cite a real template, so an
#: unknown stem is refused before anything is sent or spent.
_PROMPT_VERSIONS: frozenset[str] | None = None
_PROMPT_VERSIONS_LOCK = threading.Lock()

#: Spend whose ledger row could not be written, keyed by organisation
#: and the month's start: (tokens, exact-decimal cost). See the module
#: docstring for the rules and the limit; past months' entries are
#: pruned by the next budget check, and
#: :func:`reset_unwritten_spend` is the only other exit.
_UNWRITTEN_SPEND: dict[
    tuple[uuid.UUID, datetime.datetime], tuple[int, decimal.Decimal]
] = {}
_UNWRITTEN_LOCK = threading.Lock()

#: The ledger's inference_geo column length: a reported value longer
#: than this is cut to it before the insert, so no geography string
#: can lose a paid row (the column's length is the cap).
_GEOGRAPHY_COLUMN_LENGTH = 32


def make_call(
    organisation_id: uuid.UUID,
    purpose: Purpose | str,
    rendered_input: str,
    *,
    prompt_version: str,
    project_id: uuid.UUID | None = None,
) -> LLMResult:
    """Make one model call through the door and return its validated result.

    Args:
        organisation_id: The organisation whose budget the call draws on.
        purpose: The purpose from the closed registry, or its
            snake_case id.
        rendered_input: The fully rendered prompt text; the caller
            rendered it from a pinned template version.
        prompt_version: The version of that template — the template's
            file stem as the committed manifest keys it; anything else
            is refused before any request.
        project_id: The project the call belongs to, when one does.

    Returns:
        The validated :class:`~app.llm.client.LLMResult`: parsed output
        or reply text according to the purpose, never a half-applied
        model and never a contentless success.

    Raises:
        UnknownPurposeError: The purpose matches nothing in the closed
            registry — raised before any budget check or request.
        LLMConfigurationError: The prompt version is not a template in
            the committed manifest — raised before any budget check or
            request.
        LLMError: Every typed failure the door can raise: budget
            exhaustion (before anything is sent), a gate timeout, the
            provider's own connection, provider and spend-limit errors,
            malformed structured output after the bounded retries, a
            refusal, a truncation, an incomplete turn, or a budget
            check that could not read the database.
    """
    if isinstance(purpose, str):
        try:
            purpose = Purpose(purpose)
        except ValueError:
            raise UnknownPurposeError(purpose) from None
    pin = pin_for(purpose)
    settings = get_settings()
    client = get_client()
    if prompt_version not in _prompt_versions():
        raise LLMConfigurationError(
            f"prompt version {prompt_version!r} is not a template in"
            " the committed manifest (backend/app/llm/prompts): a"
            " ledger row's prompt_version must cite a real template"
        )

    attempts = settings.llm_malformed_retry_limit + 1
    for attempt in range(attempts):
        retry_after_backoff = False
        with _gate().slot(purpose):
            # inside the seat: a burst is bounded by the seats, and a
            # refused call holds the seat only for this check
            _check_budget(organisation_id, settings)
            started = time.monotonic()
            try:
                result = client.complete(purpose, rendered_input)
            except LLMMalformedOutputError as error:
                _record_call(
                    organisation_id, purpose,
                    model=error.model or pin.model,
                    price_model=pin.model, prompt_version=prompt_version,
                    project_id=project_id,
                    input_tokens=error.input_tokens,
                    output_tokens=error.output_tokens,
                    latency_ms=_elapsed_ms(started),
                    outcome="malformed_output",
                    stop_reason=error.stop_reason,
                    inference_geo=error.inference_geo,
                    provider=settings.llm_provider,
                )
                if attempt + 1 < attempts:
                    # the back-off sleeps OUTSIDE the seat: holding a
                    # seat through it would idle the gate while nothing
                    # runs, and the next attempt takes a fresh seat and
                    # re-checks the budget
                    retry_after_backoff = True
                else:
                    raise
            except LLMSpendLimitError:
                _record_call(
                    organisation_id, purpose, model=pin.model,
                    price_model=pin.model, prompt_version=prompt_version,
                    project_id=project_id, input_tokens=0, output_tokens=0,
                    latency_ms=_elapsed_ms(started), outcome="spend_limit",
                    stop_reason=None, inference_geo=None,
                    provider=settings.llm_provider,
                )
                raise
            except LLMConnectionError:
                _record_call(
                    organisation_id, purpose, model=pin.model,
                    price_model=pin.model, prompt_version=prompt_version,
                    project_id=project_id, input_tokens=0, output_tokens=0,
                    latency_ms=_elapsed_ms(started),
                    outcome="connection_error", stop_reason=None,
                    inference_geo=None, provider=settings.llm_provider,
                )
                raise
            except LLMProviderError:
                _record_call(
                    organisation_id, purpose, model=pin.model,
                    price_model=pin.model, prompt_version=prompt_version,
                    project_id=project_id, input_tokens=0, output_tokens=0,
                    latency_ms=_elapsed_ms(started), outcome="provider_error",
                    stop_reason=None, inference_geo=None,
                    provider=settings.llm_provider,
                )
                raise
            else:
                # the stop reason is read before any content: a
                # refusal, a truncation and any other turn that did not
                # complete are each their own typed outcome, recorded
                # and raised
                if result.stop_reason == "refusal":
                    _record_call(
                        organisation_id, purpose, model=result.model,
                        price_model=pin.model, prompt_version=prompt_version,
                        project_id=project_id,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                        latency_ms=result.latency_ms, outcome="refusal",
                        stop_reason=result.stop_reason,
                        inference_geo=result.inference_geo,
                        provider=settings.llm_provider,
                    )
                    raise LLMRefusalError(
                        f"the model refused the request for purpose"
                        f" {purpose.value}: a refusal is an outcome, not"
                        " an answer"
                    )
                if result.stop_reason == "max_tokens":
                    _record_call(
                        organisation_id, purpose, model=result.model,
                        price_model=pin.model, prompt_version=prompt_version,
                        project_id=project_id,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                        latency_ms=result.latency_ms, outcome="truncated",
                        stop_reason=result.stop_reason,
                        inference_geo=result.inference_geo,
                        provider=settings.llm_provider,
                    )
                    raise LLMTruncationError(
                        f"the response for purpose {purpose.value} was"
                        " truncated at the max_tokens budget: an"
                        " incomplete structured output is never a"
                        " successful parse"
                    )
                if not completed_stop_reason(result.stop_reason):
                    _record_call(
                        organisation_id, purpose, model=result.model,
                        price_model=pin.model, prompt_version=prompt_version,
                        project_id=project_id,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                        latency_ms=result.latency_ms,
                        outcome="incomplete_turn",
                        stop_reason=result.stop_reason,
                        inference_geo=result.inference_geo,
                        provider=settings.llm_provider,
                    )
                    raise LLMIncompleteTurnError(
                        f"the turn for purpose {purpose.value} ended with"
                        f" stop_reason {result.stop_reason!r}, which"
                        " neither completed the turn nor names a known"
                        " outcome: no content is returned and the spend"
                        " is recorded"
                    )
                # the structural guard: a success must carry content
                # for its purpose, whatever stop reason arrived with it
                # — for a text purpose, empty or whitespace-only text
                # is as contentless as none
                if (pin.schema_model is not None
                        and result.parsed is None) or (
                    pin.schema_model is None
                    and (result.text is None
                         or not result.text.strip())):
                    _record_call(
                        organisation_id, purpose, model=result.model,
                        price_model=pin.model, prompt_version=prompt_version,
                        project_id=project_id,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                        latency_ms=result.latency_ms,
                        outcome="incomplete_turn",
                        stop_reason=result.stop_reason,
                        inference_geo=result.inference_geo,
                        provider=settings.llm_provider,
                    )
                    kind = (
                        "structured" if pin.schema_model is not None
                        else "text")
                    raise LLMIncompleteTurnError(
                        f"a {kind} purpose ({purpose.value}) returned no"
                        " usable content: a contentless result is never"
                        " a success"
                    )

                _record_call(
                    organisation_id, purpose, model=result.model,
                    price_model=pin.model, prompt_version=prompt_version,
                    project_id=project_id, input_tokens=result.input_tokens,
                    output_tokens=result.output_tokens,
                    latency_ms=result.latency_ms, outcome="ok",
                    stop_reason=result.stop_reason,
                    inference_geo=result.inference_geo,
                    provider=settings.llm_provider,
                )
                return result
        if retry_after_backoff:
            time.sleep(settings.llm_malformed_retry_backoff_seconds)
            continue
    raise AssertionError("unreachable: the retry loop always returns or raises")


def _month_start() -> datetime.datetime:
    """Return the start of the current calendar month, UTC.

    The one clock read the budget check and the unwritten-spend record
    share, so a test can move the month for both at once.

    Returns:
        The first moment of the current month, timezone-aware UTC.
    """
    return datetime.datetime.now(datetime.UTC).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0)


def _check_budget(organisation_id: uuid.UUID, settings: Settings) -> None:
    """Stop the call before any request when a monthly budget is reached.

    The effective budget is the organisation row's value when it has
    one and the settings default when the column is NULL — never
    "unlimited", and never a value read at migration time. The month's
    spend is the ledger's sum **plus** the current month's entry of the
    process-local unwritten-spend record, so a broken ledger cannot
    blind the budget; an earlier month's entry no longer counts and is
    dropped, because the budget's month has turned over.

    Args:
        organisation_id: The organisation whose ledger is summed.
        settings: The process settings, whose budget defaults bound an
            organisation with none of its own.

    Raises:
        LLMError: The organisation does not exist, or the check could
            not read the database — any driver failure becomes this
            typed error, with the driver's exception chained away and
            only its class logged.
        LLMBudgetExhaustedError: The month's token or cost total has
            reached its budget; the message names the budget, the
            organisation id and any spend that could not be written to
            the ledger — never any prompt or response content.
    """
    month_start = _month_start()
    try:
        with SessionLocal() as session:
            budgets = session.execute(
                select(
                    Organisation.monthly_token_budget,
                    Organisation.monthly_cost_budget,
                ).where(Organisation.id == organisation_id),
            ).first()
            if budgets is None:
                raise LLMError(
                    f"no organisation {organisation_id} to draw a model"
                    " budget from"
                )
            spent = session.execute(
                select(
                    func.coalesce(func.sum(
                        AICall.input_tokens + AICall.output_tokens), 0),
                    func.coalesce(func.sum(AICall.cost), 0),
                ).where(
                    AICall.organisation_id == organisation_id,
                    AICall.created_at >= month_start,
                ),
            ).one()
    except LLMError:
        raise
    except Exception as error:
        logger.warning(
            "llm budget check failed: organisation_id=%s error=%s",
            organisation_id, type(error).__name__,
        )
        raise LLMError(
            f"the monthly budget check for organisation"
            f" {organisation_id} could not read the ledger"
            f" ({type(error).__name__}): no call is made on an unread"
            " budget"
        ) from None
    tokens_used, cost_used = spent
    unwritten_tokens, unwritten_cost = _unwritten_spend(
        organisation_id, month_start)
    tokens_used += unwritten_tokens
    cost_used += unwritten_cost
    token_budget = (
        budgets[0] if budgets[0] is not None
        else settings.llm_default_monthly_token_budget)
    cost_budget = (
        budgets[1] if budgets[1] is not None
        else settings.llm_default_monthly_cost_budget)
    if tokens_used >= token_budget:
        message = (
            f"organisation {organisation_id} reached its monthly token"
            f" budget ({tokens_used} of {token_budget} tokens this"
            " month): the call was stopped before any request was sent"
        )
        if unwritten_tokens:
            message += (
                f", including {unwritten_tokens} tokens whose ledger"
                " rows could not be written"
            )
        raise LLMBudgetExhaustedError(message)
    if cost_used >= cost_budget:
        message = (
            f"organisation {organisation_id} reached its monthly cost"
            f" budget ({cost_used} of {cost_budget} this month): the"
            " call was stopped before any request was sent"
        )
        if unwritten_cost:
            message += (
                f", including {unwritten_cost} of cost whose ledger"
                " rows could not be written"
            )
        raise LLMBudgetExhaustedError(message)


def _record_call(
    organisation_id: uuid.UUID,
    purpose: Purpose,
    *,
    model: str,
    price_model: str,
    prompt_version: str,
    project_id: uuid.UUID | None,
    input_tokens: int,
    output_tokens: int,
    latency_ms: float,
    outcome: str,
    stop_reason: str | None,
    inference_geo: str | None,
    provider: str,
) -> None:
    """Write one ledger row of facts; never lose the answer to a failure.

    The row is written through the service factory — the request path
    runs as the client and must not write the ledger it can read — and
    priced by the model that was **requested** (``price_model``), so a
    response naming a string the price table does not hold cannot lose
    the row; the ledger's own ``model`` column keeps what the response
    said. Any failure here is logged and swallowed: an integrity error
    (a programming error, such as a project id from another
    organisation) is logged at ERROR naming the violated constraint
    and nothing else from the statement, and every other failure as a
    warning naming the purpose and the organisation id (categories and
    an id, never content). Either way the attempt's tokens and cost
    are added to the unwritten-spend record so the next budget check
    still sees them, and nothing is raised: a ledger failure must not
    lose a paid answer, and it must not blind the budget.

    Args:
        organisation_id: The organisation whose budget the call drew on.
        purpose: The purpose the call was made for.
        model: The model the response names, for the ledger row.
        price_model: The model that was requested (the pin) — what the
            call is priced by.
        prompt_version: The template version the call rendered.
        project_id: The project the call belonged to, when one did.
        input_tokens: The input tokens the attempt consumed.
        output_tokens: The output tokens the attempt consumed.
        latency_ms: The attempt's duration, measured from the seat.
        outcome: One of the ledger's closed outcome set.
        stop_reason: The response's stop reason, or ``None``.
        inference_geo: Where the response says inference ran.
        provider: The provider the process is configured for.
    """
    cost = cost_of(
        price_model, input_tokens, output_tokens, inference_geo=inference_geo)
    # a value the provider reports longer than the column holds is cut,
    # not refused: a geography string must never lose a paid row
    recorded_geo = (
        inference_geo[:_GEOGRAPHY_COLUMN_LENGTH] if inference_geo is not None
        else None)
    try:
        with SessionLocal() as session:
            session.add(AICall(
                id=uuid.uuid4(), organisation_id=organisation_id,
                project_id=project_id, purpose=purpose.value,
                provider=provider, model=model,
                prompt_version=prompt_version,
                input_tokens=input_tokens, output_tokens=output_tokens,
                cost=cost, latency_ms=int(latency_ms), outcome=outcome,
                stop_reason=stop_reason, inference_geo=recorded_geo,
            ))
            session.commit()
    except IntegrityError as error:
        # a violated constraint is a programming error (a project id
        # from another organisation, a value outside a CHECK's set),
        # not an outage: logged at ERROR naming the constraint and
        # nothing else from the statement. The answer still survives
        # and the spend still counts as unwritten.
        _add_unwritten(organisation_id, input_tokens + output_tokens, cost)
        diagnostic = getattr(error, "orig", None)
        constraint = getattr(
            getattr(diagnostic, "diag", None), "constraint_name", None)
        if constraint is None:
            # SQLite names no constraint on a foreign-key violation;
            # the driver's message says which kind failed
            constraint = (
                f"{type(diagnostic).__name__}:"
                f" {str(diagnostic).split(chr(10))[0]}" if diagnostic
                else type(error).__name__)
        logger.error(
            "llm ledger insert violated a constraint: purpose=%s"
            " organisation_id=%s constraint=%s",
            purpose.value, organisation_id, constraint,
        )
    except Exception as error:
        # the answer outranks the row, and the budget must not be
        # blinded: the spend joins the unwritten record first, then the
        # failure is logged — facts only: the purpose, the organisation
        # id, the outcome, the error's class
        _add_unwritten(organisation_id, input_tokens + output_tokens, cost)
        logger.warning(
            "llm ledger write failed: purpose=%s organisation_id=%s"
            " outcome=%s error=%s",
            purpose.value, organisation_id, outcome, type(error).__name__,
        )


def _elapsed_ms(started: float) -> float:
    """Return the milliseconds since *started*.

    Args:
        started: A ``time.monotonic()`` mark.

    Returns:
        The elapsed wall-clock time in milliseconds.
    """
    return (time.monotonic() - started) * 1000.0


def _prompt_manifest_path() -> Path:
    """Return the committed manifest's path, next to the templates.

    Returns:
        The path of ``backend/app/llm/prompts/manifest.json`` — a
        function of its own so a test can point it at a missing file.
    """
    return Path(__file__).parent / "prompts" / "manifest.json"


def _prompt_versions() -> frozenset[str]:
    """Return the committed manifest's template stems, loaded once.

    Returns:
        The file stems of every template the committed manifest pins —
        the version strings a ledger row's ``prompt_version`` cites.

    Raises:
        LLMConfigurationError: The manifest cannot be read or is not
            the shape the script writes — a door that cannot name a
            real template version refuses the call, typed, before
            anything is sent.
    """
    global _PROMPT_VERSIONS
    with _PROMPT_VERSIONS_LOCK:
        if _PROMPT_VERSIONS is None:
            try:
                manifest = json.loads(
                    _prompt_manifest_path().read_text(encoding="utf-8"))
                stems = frozenset(
                    Path(name).stem for name in manifest["templates"])
            except (OSError, ValueError, KeyError, TypeError) as error:
                logger.warning(
                    "the prompt manifest could not be read: %s",
                    type(error).__name__,
                )
                raise LLMConfigurationError(
                    "the committed prompt manifest"
                    " (backend/app/llm/prompts/manifest.json) could not"
                    f" be read ({type(error).__name__}): no call names a"
                    " prompt version until it is repaired — run"
                    " backend/scripts/update_prompt_manifest.py"
                ) from None
            _PROMPT_VERSIONS = stems
        return _PROMPT_VERSIONS


def reset_prompt_versions() -> None:
    """Forget the cached manifest stems (tests, and manifest reloads)."""
    global _PROMPT_VERSIONS
    with _PROMPT_VERSIONS_LOCK:
        _PROMPT_VERSIONS = None


def _unwritten_spend(
        organisation_id: uuid.UUID,
        month_start: datetime.datetime) -> tuple[int, decimal.Decimal]:
    """Return the current month's spend whose ledger rows could not be written.

    A past month's entry does not count — the budget's month has
    turned over — and reading prunes it: every entry whose month is not
    the current one is dropped, which also bounds the record to one
    entry per organisation.

    Args:
        organisation_id: The organisation whose record is read.
        month_start: The start of the month being checked.

    Returns:
        The (tokens, exact-decimal cost) of *month_start* that no ledger
        row records — zero and zero for an organisation whose writes
        never failed that month.
    """
    with _UNWRITTEN_LOCK:
        for key in [k for k in _UNWRITTEN_SPEND if k[1] != month_start]:
            del _UNWRITTEN_SPEND[key]
        return _UNWRITTEN_SPEND.get(
            (organisation_id, month_start), (0, decimal.Decimal(0)))


def _add_unwritten(
        organisation_id: uuid.UUID, tokens: int, cost: decimal.Decimal,
) -> None:
    """Add one failed write's spend to the organisation's current month.

    Args:
        organisation_id: The organisation whose ledger write failed.
        tokens: The attempt's total tokens.
        cost: The attempt's exact-decimal cost.
    """
    key = (organisation_id, _month_start())
    with _UNWRITTEN_LOCK:
        held_tokens, held_cost = _UNWRITTEN_SPEND.get(
            key, (0, decimal.Decimal(0)))
        _UNWRITTEN_SPEND[key] = (held_tokens + tokens, held_cost + cost)


def reset_unwritten_spend() -> None:
    """Forget the unwritten-spend record (the one test reset).

    The current month's entries never shrink on their own — the rows
    they stand for do not exist — and past months' entries are pruned
    by the next budget check; only the tests clear the whole record.
    """
    with _UNWRITTEN_LOCK:
        _UNWRITTEN_SPEND.clear()


def _gate() -> CallGate:
    """Return the process gate, building or rebuilding it from settings.

    Returns:
        The one :class:`CallGate`, its knobs read from the current
        settings; it is rebuilt only when those knobs change, so normal
        operation reuses one gate and its counters.
    """
    global _GATE, _GATE_KEY
    settings = get_settings()
    wanted = (
        settings.llm_gate_max_in_flight,
        settings.llm_gate_reserved_interactive,
        settings.llm_gate_wait_seconds,
    )
    with _GATE_LOCK:
        if _GATE is None or wanted != _GATE_KEY:
            _GATE = CallGate(
                max_in_flight=wanted[0],
                reserved_interactive=wanted[1],
                wait_seconds=wanted[2],
            )
            _GATE_KEY = wanted
        return _GATE


def reset_gate() -> None:
    """Forget the process gate (tests, and settings reloads)."""
    global _GATE, _GATE_KEY
    with _GATE_LOCK:
        _GATE = None
        _GATE_KEY = None


def gate_in_flight() -> int:
    """Return how many model calls hold gate seats right now.

    Returns:
        The process gate's in-flight count; for the tests that prove a
        seat returns on every path.
    """
    return _gate().in_flight()
