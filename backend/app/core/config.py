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

The settings WO-07 adds: the four sliding-window limits for the
invitation preview and acceptance routes (``PORTAL_RATE_LIMIT_*``,
one budget per source address and one per presented token),
``PORTAL_EMAIL_CONFIRMATION_CACHE_TTL_SECONDS`` (ceiling 300, enforced
by validation so a user who confirms their address is accepted on the
next attempt), and the three trust settings of the source-address rule
— ``PORTAL_TRUSTED_PROXY_CIDRS``, ``PORTAL_BRIDGE_SECRET`` and
``PORTAL_CLIENT_ADDRESS_HEADER`` — which all default to unset, and
unset means the socket peer is the address.

The setting WO-13 adds: ``PORTAL_JOBS_DRAINER`` — ``off`` (the
default, and what tests and CI run) or ``thread`` (one drainer thread
inside the API process, started and stopped by the application's
lifespan). The foreground worker command shares the loop and reads no
setting of its own.

The settings WO-14 adds: the interview's message length cap, session
message count, per-user turn rate limits, the turn's wall-clock
deadline (bounded under the bridge's 300-second ceiling, because the
SDK's own timeout arithmetic can exceed it), the transcript window the
reply prompt carries, and the SSE heartbeat interval.
The settings WO-16 adds: ``PORTAL_STORAGE_BUCKET`` (the one private
Storage bucket documents live in), ``PORTAL_UPLOAD_MAX_BYTES`` (the
streaming size limit, 4 MiB by default per ADR-033, capped below the
bridge platform's 4.5 MB body limit with room for the multipart
envelope), ``PORTAL_UPLOAD_PIXEL_CAP`` (the decompression-bomb
guard, 40 million pixels by default) and
``PORTAL_UPLOAD_MAX_IN_FLIGHT`` (how many uploads may be open at
once; past it the route answers 429),
``PORTAL_UPLOAD_MAX_IN_FLIGHT_PER_USER`` (one user's share of that
bound) and ``PORTAL_UPLOAD_BODY_TIMEOUT_SECONDS`` (every upload ends
within it, whatever the client does).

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
import logging
import os
from collections.abc import Mapping
from functools import lru_cache
from typing import ClassVar, Literal

import pydantic
from pydantic import Field, field_validator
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


_logger = logging.getLogger(__name__)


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
    # The sliding-window limits for the invitation preview and
    # acceptance routes (WO-07 AC-5), one budget per source address
    # and one per presented token. The window is seconds because a
    # minute-granularity setting could not express "not yet" for a
    # window the client is waiting out; the minimum of one second
    # keeps the arithmetic honest. Attempts are counted, not
    # successes: an unknown token consumes its allowance exactly like
    # a known one.
    rate_limit_address_max: int = Field(default=30, ge=1)
    rate_limit_address_window_seconds: int = Field(default=600, ge=1)
    rate_limit_token_max: int = Field(default=10, ge=1)
    rate_limit_token_window_seconds: int = Field(default=600, ge=1)
    # How long a confirmed email address stays cached per user before
    # the acceptance route asks the Admin API again (WO-07 AC-2). The
    # ceiling of five minutes is validation, not a comment: a value
    # above 300 cannot load, because a user who confirms their address
    # must be accepted on their next attempt without a deployment in
    # between.
    email_confirmation_cache_ttl_seconds: int = Field(
        default=300, ge=1, le=300)
    # The three trust settings of the source-address rule (WO-07
    # AC-5). All three default to unset, and unset means: the socket
    # peer is the client's address, whatever any forwarded header
    # claims. A forwarded address is read — from the header named by
    # ``client_address_header`` — only when the socket peer is inside
    # ``trusted_proxy_cidrs`` or the request carries the right
    # ``bridge_secret`` in ``X-Portal-Bridge-Secret``. The CIDR list
    # is validated here so a typo fails boot, not a request.
    trusted_proxy_cidrs: str | None = None
    bridge_secret: str | None = None
    client_address_header: str | None = None
    # The job drainer's mode (WO-13 AC-2): "off" — the default —
    # starts no drainer, which is what tests and CI run (they drive
    # drain_once directly); "thread" starts one drainer thread inside
    # the API process, stopped by the application's lifespan at
    # shutdown. The third way to run a drainer — python -m app.worker,
    # in the foreground as its own process — reads no setting at all.
    jobs_drainer: Literal["off", "thread"] = "off"
    # The private Storage bucket every document lives in (WO-16): one
    # bucket for the whole application, with the quarantine and clean
    # prefixes inside it doing the separation. Not in
    # REQUIRED_IN_PRODUCTION: the storage seam fails closed at first
    # use — 503, nothing written — when the Supabase settings above
    # are unset, which is exactly what CI boots with.
    storage_bucket: str = "documents"
    # The upload size limit in bytes (WO-16 AC-1, ADR-033): 4 MiB by
    # default. The upper bound of 4_400_000 leaves 100 KiB of the
    # bridge platform's 4.5 MB request-body refusal for the multipart
    # envelope around the file — boundaries, part headers and the
    # size field, a few hundred bytes at most — so a limit at the
    # bound still cannot produce a bridge error the API's own answer
    # would explain better.
    upload_max_bytes: int = Field(default=4_194_304, ge=1, le=4_400_000)
    # The pixel cap an uploaded image's dimensions may multiply to
    # (WO-16 AC-3): 40 million pixels by default, the decompression-
    # bomb guard. The cap is on width times height, never on width or
    # height alone — a long thin scan is a legitimate document. The
    # upper bound of 400 million is the ceiling beyond which a
    # configuration would promise more pixels than the byte limit
    # could ever honestly carry.
    upload_pixel_cap: int = Field(
        default=40_000_000, ge=1, le=400_000_000)
    # How many uploads may be in flight at once (WO-16 AC-6): each
    # holds an in-flight slot for its request's lifetime, so a bound
    # keeps signed-in clients from stalling the API by holding
    # uploads open. Over the bound the route answers 429 with a
    # Retry-After hint.
    upload_max_in_flight: int = Field(default=8, ge=1, le=64)
    # How many of the in-flight slots one user may hold: past their
    # share the user's own uploads are refused while others still go
    # through. The default of 4 is half the default bound — one user
    # maxing their share always leaves the other half for everyone
    # else — and matches a client screen uploading a handful of
    # files at once (WO-16 S2/AC-7).
    upload_max_in_flight_per_user: int = Field(default=4, ge=1, le=64)
    # How long an upload may run once it holds its slot, seconds:
    # every upload ends within this budget whatever the client does —
    # parked, or trickling one byte at a time — answered with 408,
    # its partial object removed, its slot returned. Sixty seconds
    # carries a full 4 MiB upload over a slow (~0.5 Mbps) mobile
    # link with room to spare, and cuts a slowloris hold at one
    # minute per slot.
    upload_body_timeout_seconds: float = Field(
        default=60.0, ge=5.0, le=600.0)

    # The interview settings (WO-14). The message length cap counts
    # code points — Python's len() on the decoded text: one emoji is
    # one, a combining mark is one of its own — never bytes or UTF-16
    # units, and it may never exceed the extraction seam's own message
    # maximum (TURN_MESSAGE_MAX_LENGTH), so a message the API accepted
    # always passes the seam; the ceiling here repeats that number so
    # a wrong value stops settings load, not a job.
    interview_message_max_length: int = Field(default=8000, ge=1, le=20000)
    # At most this many messages per session; the turn that would push
    # the session past it is refused, and because one turn stores two
    # messages the check reserves room for the reply. The minimum of 2
    # is exactly one turn; the ceiling is the same as the seam's
    # per-message maximum is long — a session cap below its own
    # message cap would be a contradiction in terms.
    interview_max_messages_per_session: int = Field(default=200, ge=2)
    # The per-user turn budget: at most N turns in any window of W
    # seconds, through the same sliding-window limiter as the
    # invitation budgets, answering 429 with the exact Retry-After.
    interview_turn_rate_limit: int = Field(default=30, ge=1)
    interview_turn_rate_window_seconds: float = Field(
        default=60.0, gt=0, le=3600.0)
    # The turn's wall-clock deadline. The arithmetic that fixes it:
    # the bridge's streamed-response ceiling is 300 s (ADR-010); the
    # SDK's provider timeout is 120 s and it retries twice, so its own
    # worst case before a first byte is 360 s — over the ceiling,
    # which is exactly why the application owns a tighter deadline.
    # 240 s is twice the provider's single read timeout, so a
    # healthy-but-slow reply still completes, and it leaves a minute
    # under the ceiling for the heartbeats, the trailing writes and
    # the final events. The ceiling of 290 keeps any configured value
    # inside the bridge's budget with the same margin to move in.
    interview_turn_timeout_seconds: float = Field(
        default=240.0, gt=0, le=290.0)
    # How much of the transcript the reply prompt carries: the most
    # recent N messages, so a long interview cannot grow the prompt
    # without limit. The extraction reads each turn's own messages
    # directly and is not bounded by this.
    interview_transcript_window_messages: int = Field(default=20, ge=2)
    # The SSE heartbeat interval: while the provider yields nothing,
    # the stream sends a comment this many seconds apart, so no proxy
    # or client times a slow reply out. The floor of 0.05 s exists for
    # the tests; anything below a second in production is noise.
    interview_heartbeat_seconds: float = Field(
        default=5.0, ge=0.05, le=30.0)

    # Names of settings that must not be None when PORTAL_ENV=production.
    # WO-04 S2 adds database_url; later orders add names here.
    REQUIRED_IN_PRODUCTION: ClassVar[frozenset[str]] = frozenset(
        {"database_url"}
    )

    @pydantic.model_validator(mode="after")
    def _upload_share_leaves_room(self) -> Settings:
        """Refuse a per-user share that reaches the global bound.

        Returns:
            The settings, once the share leaves at least one global
            slot for another account.

        Raises:
            ValidationError: When the per-user share reaches or
                passes the in-flight bound: a share equal to the
                bound hands one account every slot, which is what
                the share exists to prevent — the same shape as the
                model gate's reserved-seats rule.
        """
        if (self.upload_max_in_flight_per_user
                >= self.upload_max_in_flight):
            raise ValueError(
                "PORTAL_UPLOAD_MAX_IN_FLIGHT_PER_USER must be below"
                " PORTAL_UPLOAD_MAX_IN_FLIGHT: a share that reaches"
                " the bound lets one account take every upload slot")
        return self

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

    @field_validator("jobs_drainer", mode="before")
    @classmethod
    def _blank_drainer_is_off(cls, value: object) -> object:
        """Normalise a blank drainer value to ``off``.

        Args:
            value: The raw value, from the environment or a file.

        Returns:
            ``off`` for an unset-looking blank; anything else passes
            through to the Literal, which refuses what is neither
            ``off`` nor ``thread``.
        """
        if isinstance(value, str) and not value.strip():
            return "off"
        return value

    @field_validator("trusted_proxy_cidrs")
    @classmethod
    def _cidrs_must_parse(cls, value: str | None) -> str | None:
        """Refuse a CIDR list that does not parse, at settings load.

        Args:
            value: The comma-separated networks, or ``None``/blank.

        Returns:
            The value, blank normalised to ``None``.

        Raises:
            ValueError: When any entry is not a network ``ipaddress``
                can parse — the fail-closed direction is fewer trusted
                proxies, but a setting that silently parsed to nothing
                would be worse than either. Also when any entry's
                prefix length is 0: ``0.0.0.0/0`` and ``::/0`` match
                every address there is, so either would make every
                peer a trusted proxy and the per-address budget
                meaningless.

        A bare address with no mask — ``10.0.0.1`` — is accepted, on
        purpose: ``ipaddress`` reads it as ``10.0.0.1/32``, one exact
        proxy trusted by name, which is a legitimate and narrower
        configuration than its network. Only the every-address
        networks are refused.
        """
        if value is None or not value.strip():
            return None
        import ipaddress

        for piece in value.split(","):
            network = ipaddress.ip_network(piece.strip())
            if network.prefixlen == 0:
                raise ValueError(
                    "a trusted proxy network must not match every"
                    f" address: {piece.strip()} trusts every peer, and"
                    " the per-address rate budget would mean nothing")
        return value

    @field_validator("client_address_header")
    @classmethod
    def _header_must_be_a_name(cls, value: str | None) -> str | None:
        """Normalise the header name; blank means unset.

        Args:
            value: The header name, or ``None``/blank.

        Returns:
            The stripped name, blank normalised to ``None``.

        Raises:
            ValueError: When the name carries a character a header
                name cannot carry — a setting that would never match
                any real header.
        """
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        if not all(char.isalnum() or char == "-" for char in stripped):
            raise ValueError(
                "the client address header name must be letters,"
                " digits and hyphens")
        return stripped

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
    _warn_unset_address_trust(settings)
    return settings


def _warn_unset_address_trust(settings: Settings) -> None:
    """Warn once, at a production boot, when the address rule is unset.

    Behind any proxy the socket peer is the proxy, so with all three
    trust settings unset every client shares the proxy's one
    per-address budget — one busy visitor locks out every invitee for
    the whole window. A warning does not stop that boot (the pipeline
    carries the values only from WO-30), but the operator is told: one
    line, naming the three settings and the consequence, and no
    request data in it.

    Args:
        settings: The loaded settings; the warning fires once for
            each process whose settings hold all three unset.
    """
    trust_unset = (
        settings.trusted_proxy_cidrs is None
        and settings.bridge_secret is None
        and settings.client_address_header is None)
    if settings.env == "production" and trust_unset:
        _logger.warning(
            "PORTAL_TRUSTED_PROXY_CIDRS, PORTAL_BRIDGE_SECRET and"
            " PORTAL_CLIENT_ADDRESS_HEADER are all unset: behind a proxy"
            " every client shares the proxy's one rate budget — set"
            " PORTAL_BRIDGE_SECRET with"
            " PORTAL_CLIENT_ADDRESS_HEADER=X-Portal-Client-Address for"
            " the frontend bridge, or PORTAL_TRUSTED_PROXY_CIDRS for a"
            " trusted proxy network")
