"""Exact per-call cost from integer token counts (WO-12 AC-5).

A cost is a ``Decimal`` computed from integer token counts and Decimal
prices pinned in code — never a float, never a binary fraction, so a
sum of costs equals the sum of the calls it covers to the cent. The
prices below are the ones read from the provider's pricing page
(``platform.claude.com/docs/en/about-claude/pricing``) on
**2026-12-14**: ``claude-opus-5-5`` at $4 per million base input tokens
and $20 per million output tokens, with a 1.1x multiplier on all token
pricing when the response reports ``inference_geo: "us"`` (global
routing is standard pricing). The page is the source; when it changes,
this table changes with it and the read date with that.

Assumption, stated because the reference invites breaking it: this
application sends no prompt-caching directives, so every input token
is billed at the base input price. The Messages reference's ``usage``
object also reports ``cache_creation_input_tokens`` and
``cache_read_input_tokens``; an order that enables caching must price
those categories here (the page prices cache writes above and cache
reads far below the base rate) before its calls are costed.

A geography the table does not know — the reference types
``usage.inference_geo`` as a string or null, not a closed set, so the
provider can report a value this table has never seen — is priced with
the dearest multiplier the table holds (the US one) and a warning
names the value: wrong in the safe direction, and visible.

The table is closed over the purpose table's models: every pin names
``claude-opus-5-5`` (ADR-006), so exactly one entry exists, and a call
for a model the table does not hold is a configuration error raised
before anything is computed — never a silent zero cost. Rows are
priced by the model that was **requested** (the pin), whatever string
the response names, so a response naming an unmapped snapshot string
cannot lose a paid answer's ledger row.

Results are quantised to six decimal places (``Numeric(12, 6)``, the
ledger column's scale) with ``ROUND_HALF_UP``, so the value the ledger
stores is exactly the value this function computed and decimal sums of
stored rows never drift from sums of computed costs.
"""

from __future__ import annotations

import decimal
import logging
from types import MappingProxyType

from app.llm.client import LLMConfigurationError

logger = logging.getLogger(__name__)

#: Prices per million tokens, by the whole model string. Read from the
#: provider's pricing page on 2026-12-14; changing a price is a code
#: change with that date.
_MODEL_PRICES: dict[str, tuple[decimal.Decimal, decimal.Decimal]] = {
    # (base input per MTok, output per MTok)
    "claude-opus-5-5": (decimal.Decimal("4"), decimal.Decimal("20")),
}

#: The closed, immutable price table.
MODEL_PRICES: MappingProxyType[str, tuple[decimal.Decimal, decimal.Decimal]] = (
    MappingProxyType(_MODEL_PRICES)
)

#: The US-only inference multiplier the pricing page names: 1.1x on all
#: token pricing categories when the response reports "us".
_US_INFERENCE_MULTIPLIER = decimal.Decimal("1.1")

#: The geographies the pricing page names, with their multipliers.
#: A value not in this mapping is priced with the dearest multiplier
#: and a warning.
_INFERENCE_MULTIPLIERS: dict[str, decimal.Decimal] = {
    "global": decimal.Decimal("1"),
    "us": _US_INFERENCE_MULTIPLIER,
}

#: The ledger cost column's scale: every computed cost is quantised to
#: it so stored and computed values never drift.
_COST_QUANTUM = decimal.Decimal("0.000001")

_TOKENS_PER_MEGATOKEN = decimal.Decimal(1_000_000)


def cost_of(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    inference_geo: str | None = None,
) -> decimal.Decimal:
    """Return the exact cost of one model call.

    Args:
        model: The whole model string of the **request** — the purpose
            pin's model, which is what was billed.
        input_tokens: The input tokens the response reports.
        output_tokens: The output tokens the response reports.
        inference_geo: Where the response says inference ran. ``"us"``
            applies the pricing page's 1.1x multiplier to both token
            categories; ``"global"`` and ``None`` are standard pricing;
            any other value is priced with the dearest multiplier the
            table holds and a warning names it.

    Returns:
        The call's cost as a Decimal quantised to six places: exactly
        what the ledger column stores.

    Raises:
        LLMConfigurationError: The model has no pinned price — a closed
            table must fail loudly, never cost a call at zero.
    """
    try:
        input_price, output_price = _MODEL_PRICES[model]
    except KeyError:
        raise LLMConfigurationError(
            f"no pinned price for model {model!r}: the price table in"
            " app/llm/pricing.py is closed over the purpose table's"
            " models — add the price and its read date there"
        ) from None
    cost = (
        decimal.Decimal(input_tokens) * input_price
        + decimal.Decimal(output_tokens) * output_price
    ) / _TOKENS_PER_MEGATOKEN
    if inference_geo in _INFERENCE_MULTIPLIERS:
        cost *= _INFERENCE_MULTIPLIERS[inference_geo]
    elif inference_geo is not None:
        logger.warning(
            "unrecognised inference_geo %r priced with the dearest"
            " multiplier (the US one): wrong in the safe direction,"
            " and visible",
            inference_geo)
        cost *= _US_INFERENCE_MULTIPLIER
    return cost.quantize(_COST_QUANTUM, rounding=decimal.ROUND_HALF_UP)
