"""Typed settings: the one reader of the process environment.

Every setting the application owns is a field of one ``Settings`` class with
the prefix ``PORTAL_``. A key that matches no setting is refused from the
environment file and from the constructor, naming the key.

pydantic-settings ignores a misspelled variable in the process environment
even with the prefix set and ``extra="forbid"`` — checked against its
documentation on 2026-12-13 — so this module adds the boot guard
``check_environment``: any ``PORTAL_*`` variable that matches no setting
stops boot, naming the variable and the nearest setting. This is the only
module that reads ``os.environ``; a source-level test in the suite proves
that nothing else does.

Variables owned by other tools keep their names — ``ANTHROPIC_API_KEY``,
``SENTRY_DSN``, ``RENDER_GIT_BRANCH``, ``NEXT_TELEMETRY_DISABLED`` — and the
application never defines them under its own prefix.

The settings WO-12 adds: ``PORTAL_LLM_PROVIDER`` (the provider behind
the one LLMClient door; ``fake`` by default, refused in production at
first use), ``PORTAL_ANTHROPIC_API_KEY`` (passed explicitly to the SDK;
``ANTHROPIC_API_KEY`` itself belongs to the SDK and is never read),
``PORTAL_ANTHROPIC_BASE_URL`` (the destination of every model call,
passed explicitly for the same reason — the SDK reads its own
``ANTHROPIC_BASE_URL`` when no base URL is given, and an exported
variable must never decide where client words and the key go),
``PORTAL_ANTHROPIC_MAX_RETRIES`` and ``PORTAL_ANTHROPIC_TIMEOUT_SECONDS``
(the SDK client's retry budget and overall timeout, constrained to
non-negative and positive), and ``PORTAL_RUN_LLM_SMOKE`` (the opt-in
live smoke test flag, a setting because the boot guard refuses unknown
``PORTAL_*`` variables).

The settings WO-12 Slice S2 adds: ``PORTAL_LLM_MALFORMED_RETRY_LIMIT``
and ``PORTAL_LLM_MALFORMED_RETRY_BACKOFF_SECONDS`` (the bounded retry
budget for the one failure the SDK cannot retry — a malformed
structured response, which arrives as HTTP 200),
``PORTAL_LLM_DEFAULT_MONTHLY_TOKEN_BUDGET`` and
``PORTAL_LLM_DEFAULT_MONTHLY_COST_BUDGET`` (what an organisation
without an explicit budget is bounded by; never "unlimited"), and
``PORTAL_LLM_GATE_MAX_IN_FLIGHT``,
``PORTAL_LLM_GATE_RESERVED_INTERACTIVE`` and
``PORTAL_LLM_GATE_WAIT_SECONDS`` (the process-wide concurrency gate,
with seats reserved for the interactive purposes and a typed timeout
instead of an endless wait).

Required values are validated when ``PORTAL_ENV`` is ``production``:
``REQUIRED_IN_PRODUCTION`` names the settings that must not be ``None``.
The database URL is required there since WO-04 S2 shipped the session
factories that connect to it — a production boot without a database
fails closed, naming the setting. WO-05 adds ``supabase_url`` as a
setting but deliberately not to that set: the deployment pipelines do
not carry the value until WO-27/WO-30, so the token verifier fails
closed on an unset or plain-HTTP URL itself, per request, without ever
decoding an unverified token.
"""

from __future__ import annotations

import decimal
import difflib
import os
from collections.abc import Mapping
from functools import lru_cache
from typing import ClassVar, Literal

import pydantic
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_PREFIX = "PORTAL_"

#: The Anthropic API's own URL: the default destination of every model
#: call, so a proxy is a deliberate ``PORTAL_ANTHROPIC_BASE_URL`` and
#: never an accident of the SDK's environment.
ANTHROPIC_BASE_URL_DEFAULT = "https://api.anthropic.com"

#: The default monthly token budget for an organisation with no budget
#: of its own (WO-12 AC-5): the organisation's column is NULL, so the
#: call helper reads this setting per call. "No budget configured"
#: never means "unlimited".
DEFAULT_LLM_MONTHLY_TOKEN_BUDGET = 2_000_000

#: The default monthly cost budget, as an exact decimal string: the
#: ``Settings`` field parses it into a Decimal, never a float, because
#: it is compared against exact decimal ledger sums.
DEFAULT_LLM_MONTHLY_COST_BUDGET = "25.00"


class SettingsError(RuntimeError):
    """Raised when boot refuses the environment or the settings."""


class Settings(BaseSettings):
    """The one settings class the application owns.

    Fields are set only through ``PORTAL_``-prefixed variables, a matching
    environment file, or the constructor. Unknown keys are refused, never
    silently ignored.
    """

    model_config = SettingsConfigDict(
        env_prefix="PORTAL_", env_file=".env", extra="forbid"
    )

    # Fails closed (ADR-030): an unset environment is a production boot —
    # dev and test are opted in explicitly, never defaulted into.
    env: Literal["dev", "test", "production"] = "production"
    debug: bool = False
    test_database_url: str | None = None
    # The application database. Required in production since WO-04 S2:
    # the session factories connect to it, so a boot without one fails.
    database_url: str | None = None
    # The Supabase project URL (WO-05): the base the token verifier
    # derives its JWKS endpoint and issuer from. Deliberately NOT in
    # REQUIRED_IN_PRODUCTION yet — CI and Render do not carry it until
    # WO-27/WO-30 wire the production secret checklist — so the
    # verifier itself fails closed on an unset or plain-HTTP value
    # instead of boot failing here.
    supabase_url: str | None = None
    # The Supabase service key (WO-06): the server-side secret — the
    # legacy service_role JWT or a new sb_secret_ key — the bootstrap
    # command's Admin API seam authenticates with. The name says
    # "service", never "publishable": the anon/publishable key grants
    # nothing on the Admin API. Like supabase_url it is deliberately
    # NOT required in production at boot: only the CLI reads it, and
    # it fails closed there, before any write, when unset.
    supabase_service_key: str | None = None

    # The model provider behind the one LLMClient door (WO-12):
    # "anthropic" or "fake". The default is "fake" because local
    # development and the suite need no provider setting — and the
    # registry refuses "fake" at first use in production, so the
    # default can never put a scripted client behind a real deployment
    # (which is also why this is not in REQUIRED_IN_PRODUCTION: the CI
    # docker job boots the production image with no provider set).
    llm_provider: str = "fake"
    # The Anthropic API key, passed explicitly to the SDK client. The
    # SDK's own ANTHROPIC_API_KEY variable belongs to the SDK and is
    # never read by this application; when this setting is unset, the
    # registry refuses to construct the anthropic client rather than
    # letting the SDK fall back to the environment or a login profile.
    # Not in REQUIRED_IN_PRODUCTION for the same CI reason as above.
    anthropic_api_key: str | None = None
    # The destination of every model call, passed explicitly to the SDK
    # client. The SDK reads its own ANTHROPIC_BASE_URL variable whenever
    # no base URL is passed — so without this setting, an exported
    # variable would silently send every client's words and the key to
    # whichever host it names. A proxy is therefore a deliberate
    # configuration here, never an accident of the environment; it must
    # be a bare HTTPS origin — scheme and host only, a port allowed,
    # refused at first use — because a username or password typed into
    # a URL would replace the application's credential. An empty value
    # falls back to the provider's own URL.
    anthropic_base_url: str = ANTHROPIC_BASE_URL_DEFAULT
    # The SDK client's retry budget and overall timeout (WO-12). The
    # SDK owns all retrying — twice by default, honouring retry-after —
    # and this application adds no second loop around it; the numbers
    # are settings so the owner can tune them without a code change.
    # Constrained at both ends: a non-positive timeout or a negative
    # retry budget is a mistake that must stop settings load, not every
    # call at first use; and no upper end may run away — at most 10
    # retries, because the SDK's documented default is 2 and ten
    # attempts on top of the provider's own retry-after behaviour is
    # already pathological; at most 600 s of timeout, because the SDK's
    # own default of ten minutes is the ceiling this setting exists to
    # lower, and a longer one would pin a worker past every other
    # timeout in the stack. The timeout (default 120 s) keeps the SDK's
    # 5 s connect timeout and caps the whole exchange.
    anthropic_max_retries: int = Field(default=2, ge=0, le=10)
    anthropic_timeout_seconds: float = Field(default=120.0, gt=0, le=600.0)
    # The opt-in live smoke test flag (WO-12 AC-6): PORTAL_RUN_LLM_SMOKE
    # is a real setting precisely because it carries the PORTAL_ prefix
    # — the boot environment guard refuses any PORTAL_* variable that
    # matches no setting (ADR-026), so the flag the order names must be
    # one. It gates the one test allowed to make a real provider call;
    # it is never set in CI.
    run_llm_smoke: bool = False
    # The public base of invitation URLs (WO-06 S2). The application
    # does not know its own public address, so the one place that
    # builds an invitation link reads it from here — never a
    # NEXT_PUBLIC_ variable, which would bake a frontend build's
    # guess into the link; the base is server-side configuration. Not
    # in REQUIRED_IN_PRODUCTION for the same CI reason as the Supabase
    # settings above: the creation route fails closed, answering 503
    # and writing nothing, when the value is unset or blank at first
    # use.
    invitation_url_base: str | None = None
    # The default expiry, in days, of an invitation whose creation
    # body omits one (WO-06 S2): fourteen by default, and always
    # inside the 1-90 window the body validator enforces — a value of
    # zero would hand back a link that is born expired and can never
    # be reissued, so the minimum is one day (round-1 review finding
    # 6). The default can never produce a row the route itself would
    # refuse.
    invitation_default_expiry_days: int = Field(default=14, ge=1, le=90)

    # The malformed-output retry budget (WO-12 AC-3): the one failure
    # the SDK cannot retry — a structured response that arrives as HTTP
    # 200 and does not parse — is retried at most this many times, with
    # back-off, before the typed error is raised. HTTP-level retries
    # stay the SDK's alone (anthropic_max_retries above): two loops
    # would multiply the attempts. Constrained at both ends: a negative
    # budget is a mistake that must stop settings load, and at most 5
    # retries, because each retry is a full paid request and a
    # persistent malformation does not deserve more than six attempts.
    llm_malformed_retry_limit: int = Field(default=1, ge=0, le=5)
    # At most 30 s of back-off per retry: a longer pause holds an
    # interview turn open far past any client's patience, and the SDK's
    # own back-off ceiling is 8 s.
    llm_malformed_retry_backoff_seconds: float = Field(default=0.5, ge=0, le=30.0)

    # The spend guards (WO-12 AC-5). The two organisation columns are
    # nullable: NULL means the organisation has no budget of its own
    # and these settings bound it. The default is not frozen into the
    # database: a new value applies to every NULL-budget organisation
    # as soon as the process has loaded it — no migration, no change to
    # any row (settings are cached per process, so loading one means a
    # restart or a redeploy). Never "unlimited". The cost budget is a
    # decimal parsed from its string form, never a float, because it is
    # compared against exact decimal ledger sums. Constrained to
    # positive values: a zero or negative default budget would stop
    # every such organisation's calls and is a configuration mistake.
    llm_default_monthly_token_budget: int = Field(
        default=DEFAULT_LLM_MONTHLY_TOKEN_BUDGET, ge=1)
    llm_default_monthly_cost_budget: decimal.Decimal = Field(
        default=decimal.Decimal(DEFAULT_LLM_MONTHLY_COST_BUDGET), gt=0)

    # The process-wide concurrency gate (WO-12 AC-5): at most this many
    # model calls run at once, with this many seats reserved for the
    # interactive purposes (interview_reply, followup_generation) — a
    # client waiting on a reply must not queue behind a wall of batch
    # work. A call that cannot take a seat within the wait budget fails
    # with a typed error instead of blocking forever. Reserved must be
    # below the cap: reserving every seat would starve batch work
    # forever, which the validator below refuses at settings load. The
    # cap is at most 64, because one process hosting more concurrent
    # model calls than that has left tuning and entered a
    # misconfiguration; the wait budget is at most 300 s, because five
    # minutes of queueing already outlasts every request timeout in
    # the stack.
    llm_gate_max_in_flight: int = Field(default=4, ge=1, le=64)
    llm_gate_reserved_interactive: int = Field(default=1, ge=0)
    llm_gate_wait_seconds: float = Field(default=30.0, ge=0, le=300.0)

    # Names of settings that must not be None when PORTAL_ENV=production.
    # WO-04 S2 adds database_url; later orders add names here.
    REQUIRED_IN_PRODUCTION: ClassVar[frozenset[str]] = frozenset(
        {"database_url"}
    )

    @pydantic.model_validator(mode="after")
    def _reserved_seats_leave_batch_capacity(self) -> Settings:
        """Refuse a gate that reserves every seat.

        Returns:
            The settings, once the reservation leaves at least one seat
            for batch work.

        Raises:
            ValidationError: When the reserved seats reach the cap: every
                seat reserved for interactive purposes means a batch
                call can never run, which is a configuration mistake
                that must stop settings load, not a deadlock at first
                batch call.
        """
        if self.llm_gate_reserved_interactive >= self.llm_gate_max_in_flight:
            raise ValueError(
                "PORTAL_LLM_GATE_RESERVED_INTERACTIVE must be below"
                " PORTAL_LLM_GATE_MAX_IN_FLIGHT: reserving every seat"
                " would starve every batch call"
            )
        return self

    @classmethod
    def setting_names(cls) -> frozenset[str]:
        """Return every setting name as the environment spells it.

        Returns:
            The prefixed, upper-cased name of every field, matching the
            case-insensitive way pydantic-settings reads variables.
        """
        return frozenset(
            f"{ENV_PREFIX}{name}".upper() for name in cls.model_fields
        )


def check_environment(
    environ: Mapping[str, str] | None = None,
    settings_class: type[Settings] = Settings,
) -> None:
    """Refuse any ``PORTAL_*`` variable that matches no setting.

    The guard pydantic-settings cannot give: it ignores misspelled
    variables in the process environment, so boot checks them itself.

    Args:
        environ: The environment to check; the process environment when
            ``None``.
        settings_class: The settings class whose names are allowed; the
            application's own unless a test passes a subclass.

    Raises:
        SettingsError: Naming the variable and the nearest setting.
    """
    source: Mapping[str, str] = os.environ if environ is None else environ
    names = settings_class.setting_names()
    prefix = ENV_PREFIX.upper()
    for variable in sorted(source):
        upper = variable.upper()
        if not upper.startswith(prefix) or upper in names:
            continue
        nearest = difflib.get_close_matches(upper, sorted(names), n=1, cutoff=0.3)
        hint = f"; nearest setting is {nearest[0]}" if nearest else ""
        raise SettingsError(
            f"unknown {ENV_PREFIX} variable {variable}: it matches no setting"
            f"{hint}"
        )


def validate_required_for_production(settings: Settings) -> None:
    """Refuse a production boot when a required setting is unset.

    Args:
        settings: The loaded settings.

    Raises:
        SettingsError: When ``env`` is ``production`` and a setting named in
            ``REQUIRED_IN_PRODUCTION`` is ``None``, naming each missing one.
    """
    if settings.env != "production":
        return
    missing = sorted(
        name
        for name in settings.REQUIRED_IN_PRODUCTION
        if getattr(settings, name) is None
    )
    if missing:
        raise SettingsError(
            f"settings required in production are unset: {', '.join(missing)}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load the settings once, validating them for the environment.

    Every process that loads settings is guarded here — the application,
    workers, CLIs — not only the factory: the environment is refused
    before anything is instantiated.

    Returns:
        The one settings instance for this process.

    Raises:
        SettingsError: When the environment carries an unknown
            ``PORTAL_*`` variable, or a value required in production is
            unset.
    """
    check_environment()
    settings = Settings()
    validate_required_for_production(settings)
    return settings
