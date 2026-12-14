"""Contract tests for WO-12 Slice S1: the model provider door (AC-1, AC-2, AC-6).

``test_ac_1`` … ``test_ac_6`` mirror the acceptance criteria of
``BUILD-ORDER.md`` §WO-12 that Slice S1 owns: the one ``LLMClient``
protocol with two implementations behind a registry chosen by
``PORTAL_LLM_PROVIDER``, the closed purpose table, and the hermetic test
rig. AC-3 (validation and retry policy), AC-4 (prompt pins, a protected
path) and AC-5 (the ledger and its guards) belong to Slice S2 and are
deliberately not tested here.

Hermetic strategy — the transport is stubbed, the SDK is real. Every
provider call goes through a genuine ``anthropic.Anthropic`` client
constructed with an explicit dummy key — so the SDK's environment and
login-profile credential discovery never runs, per the SDK's documented
precedence — over an ``httpx2.MockTransport`` that answers from recorded
wire responses in the API's own JSON shape. The SDK's retry loop, its
``retry-after`` handling, its response parsing and its typed exceptions
are all exercised for real; only the socket never opens, which the
no-socket proof pins by replacing ``socket.socket`` with one that raises.

Nothing here is personal data or a secret: every input is an invented
string, the dummy key is not a credential, and no test reads
``ANTHROPIC_API_KEY`` except the one that sets a sentinel value to prove
the constructed client never picks it up.

The application imports sit inside the test functions on purpose (the
WO-04 convention): each criterion names its own missing module, and the
red run must show each test failing for its own reason, not the suite
dying at collection. ``anthropic``, ``httpx2`` and ``pytest`` are
infrastructure, imported at module level.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import socket
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anthropic
import httpx2
import pytest

if TYPE_CHECKING:
    # annotation-only imports: they never run, so the red-first
    # convention (application imports inside the tests) is untouched
    from app.core.logging import CaptureHandler
    from app.llm.providers.anthropic_client import AnthropicLLMClient

# The SDK logs every request at DEBUG, and the suite's capture handler
# captures at DEBUG: client-side noise like the httpx2 lines conftest
# already silences. Silenced here (conftest is not this order's to
# change); the assertions below read only the application's own lines.
logging.getLogger("anthropic").setLevel(logging.WARNING)

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

# An invented credential-shaped string, not a secret: passed explicitly so
# the SDK never consults ANTHROPIC_API_KEY or a login profile on disk.
DUMMY_KEY = "test-dummy-key-not-a-secret"
# The sentinel planted in ANTHROPIC_API_KEY to prove it is never read.
ENV_SENTINEL = "not-a-real-key-env-sentinel"
MODEL = "claude-opus-5-5"

# Invented interview strings; no personal data, no real client words.
_RECORDED_REPLY = "What deadline does the client have in mind for launch?"
_RENDERED_INPUT = "The client described a booking system for a hair salon."
# A sentinel prompt: the string a SDK debug line would carry if the
# silencing at the construction site ever stopped holding.
_PROMPT_SENTINEL = "sentinel-client-words-that-must-never-be-logged"


def _recorded_message(
    *,
    text: str = _RECORDED_REPLY,
    stop_reason: str = "end_turn",
    stop_details: dict[str, Any] | None = None,
    inference_geo: str = "us",
    input_tokens: int = 2095,
    output_tokens: int = 503,
) -> dict[str, Any]:
    """Return one recorded Messages API response body, as the API sends it.

    Args:
        text: The text content block's text.
        stop_reason: The stop reason the recording carries.
        stop_details: The stop-details object; a refusal carries one.
        inference_geo: Where the recording says inference ran.
        input_tokens: The recorded input token count.
        output_tokens: The recorded output token count.

    Returns:
        A JSON-serialisable body in the Messages API response shape, so
        the real SDK parses it exactly as it parses a live response.
    """
    return {
        "id": "msg_wo12_recording",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "stop_details": stop_details,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "inference_geo": inference_geo,
        },
    }


def _hermetic_sdk(
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    max_retries: int = 1,
) -> anthropic.Anthropic:
    """Return a real SDK client whose transport answers from *handler*.

    Args:
        handler: The MockTransport handler: request in, recorded response
            out. No socket is ever opened by it.
        max_retries: The retry budget the client under test carries;
            small, so retry-counting assertions stay exact.

    Returns:
        A genuine ``anthropic.Anthropic`` client — real retry loop, real
        parsing, real typed exceptions — over an in-memory transport,
        constructed with an explicit dummy key.
    """
    return anthropic.Anthropic(
        api_key=DUMMY_KEY,
        max_retries=max_retries,
        timeout=httpx2.Timeout(10.0, connect=2.0),
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )


def _anthropic_client(
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    max_retries: int = 1,
) -> AnthropicLLMClient:
    """Return the application's Anthropic client over a hermetic SDK."""
    from app.llm.providers.anthropic_client import AnthropicLLMClient

    return AnthropicLLMClient(sdk_client=_hermetic_sdk(handler, max_retries=max_retries))


def test_ac_1(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-1: one protocol, two implementations, one closed registry.

    The registry is chosen by ``PORTAL_LLM_PROVIDER`` through settings:
    ``anthropic`` through the official SDK and ``fake`` with scripted
    responses, the default in tests. Production refuses ``fake`` before
    any call is made; an unknown provider is a typed configuration error
    naming the value; the anthropic provider without a key fails closed
    rather than falling to the SDK's environment discovery; the one SDK
    construction site passes an explicit key, base URL, retry budget and
    timeout — so neither the credential nor the destination can come
    from the SDK's environment; the process-wide client is resolved once
    and resettable; and a purpose given as a string id is coerced or
    refused before any request is sent.
    """
    import pydantic

    from app.core.config import ANTHROPIC_BASE_URL_DEFAULT, Settings, get_settings
    from app.llm.client import LLMClient, LLMConfigurationError
    from app.llm.providers.anthropic_client import AnthropicLLMClient
    from app.llm.providers.fake_client import FakeLLMClient, UnscriptedPurposeError
    from app.llm.purposes import Purpose, UnknownPurposeError
    from app.llm.registry import PROVIDERS, get_client, reset_client, resolve_client

    # A developer's shell must not decide anything in this test: an
    # exported PORTAL_LLM_PROVIDER flows into every Settings whose
    # constructor does not name the field, so the variable is removed
    # before the first construction, not only around get_client.
    monkeypatch.delenv("PORTAL_LLM_PROVIDER", raising=False)

    # the registry is closed: exactly the two implementations, no more
    assert set(PROVIDERS) == {"anthropic", "fake"}

    # PORTAL_ENV=test with no provider set resolves to fake (AC-1, attack 3)
    assert isinstance(resolve_client(Settings(_env_file=None, env="test")), FakeLLMClient)

    # an explicit provider resolves to its implementation, behind the protocol
    anthropic_client = resolve_client(Settings(
        _env_file=None, env="dev", llm_provider="anthropic",
        anthropic_api_key=DUMMY_KEY))
    assert isinstance(anthropic_client, AnthropicLLMClient)
    assert isinstance(anthropic_client, LLMClient)
    assert isinstance(resolve_client(Settings(
        _env_file=None, env="dev", llm_provider="fake")), FakeLLMClient)
    assert isinstance(resolve_client(Settings(_env_file=None, env="test")), LLMClient)

    # the destination is a setting, never the SDK's environment: with
    # ANTHROPIC_BASE_URL exported, the constructed client still points
    # at the configured host (the SDK otherwise follows the variable —
    # kwarg > environment > profile > default, in its own source), and a
    # proxy is a deliberate PORTAL_ANTHROPIC_BASE_URL
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://not-the-provider.example")
    assert Settings(_env_file=None, env="dev").anthropic_base_url == (
        ANTHROPIC_BASE_URL_DEFAULT)
    resolved = resolve_client(Settings(
        _env_file=None, env="dev", llm_provider="anthropic",
        anthropic_api_key=DUMMY_KEY))
    assert str(resolved._sdk.base_url).rstrip("/") == ANTHROPIC_BASE_URL_DEFAULT
    proxied = resolve_client(Settings(
        _env_file=None, env="dev", llm_provider="anthropic",
        anthropic_api_key=DUMMY_KEY,
        anthropic_base_url="https://llm-proxy.internal"))
    assert str(proxied._sdk.base_url).rstrip("/") == "https://llm-proxy.internal"
    # a blank value falls back to the provider's own URL
    blank = resolve_client(Settings(
        _env_file=None, env="dev", llm_provider="anthropic",
        anthropic_api_key=DUMMY_KEY, anthropic_base_url="   "))
    assert str(blank._sdk.base_url).rstrip("/") == ANTHROPIC_BASE_URL_DEFAULT

    # the base URL is a bare HTTPS origin or refused, at first use like
    # everything else: the key and every client's words travel to it,
    # so one typo must not put them on the wire in clear — and a
    # username or password typed into the URL would replace the
    # application's credential, which is why anything beyond scheme and
    # host (a port allowed) is refused. The error names the setting,
    # never the value.
    for bad_url in ("http://llm-proxy.internal", "http://api.anthropic.com",
                    "llm-proxy.internal", "https://",
                    "https://llm-proxy.internal/v1",
                    "https://llm-proxy.internal/?upstream=1",
                    "https://llm-proxy.internal/#fragment",
                    "https://user:secret-password@host.example"):
        with pytest.raises(LLMConfigurationError, match="PORTAL_ANTHROPIC_BASE_URL"
                           ) as url_info:
            resolve_client(Settings(
                _env_file=None, env="dev", llm_provider="anthropic",
                anthropic_api_key=DUMMY_KEY, anthropic_base_url=bad_url))
        assert bad_url not in str(url_info.value)
    for good_origin in ("https://llm-proxy.internal",
                        "https://llm-proxy.internal/",
                        "https://llm-proxy.internal:8443"):
        origin_client = resolve_client(Settings(
            _env_file=None, env="dev", llm_provider="anthropic",
            anthropic_api_key=DUMMY_KEY, anthropic_base_url=good_origin))
        assert str(origin_client._sdk.base_url).rstrip("/") == (
            good_origin.rstrip("/"))

    # a key with surrounding whitespace is stripped before the SDK sees
    # it: the mistake is a 401 on every call otherwise
    padded = resolve_client(Settings(
        _env_file=None, env="dev", llm_provider="anthropic",
        anthropic_api_key=f"  {DUMMY_KEY}\n"))
    assert padded._sdk.api_key == DUMMY_KEY

    # the retry budget and timeout are constrained: zero and negative
    # values are refused at settings load, not discovered at first call
    for invalid in ({"anthropic_timeout_seconds": 0},
                    {"anthropic_timeout_seconds": -5},
                    {"anthropic_max_retries": -1}):
        with pytest.raises(pydantic.ValidationError):
            Settings(_env_file=None, env="test", **invalid)

    # production refuses fake before any call is made, named or defaulted
    with pytest.raises(LLMConfigurationError, match="fake"):
        resolve_client(Settings(_env_file=None, env="production", llm_provider="fake"))
    with pytest.raises(LLMConfigurationError, match="fake"):
        resolve_client(Settings(_env_file=None, env="production"))

    # an unknown provider is a typed error naming the value and the choices,
    # never a fall-through to a default
    with pytest.raises(LLMConfigurationError) as info:
        resolve_client(Settings(
            _env_file=None, env="test", llm_provider="weird-provider"))
    message = str(info.value)
    assert "weird-provider" in message
    assert "anthropic" in message and "fake" in message

    # the anthropic provider without a usable key fails closed: it never
    # hands the SDK a None key, which would fall back to ANTHROPIC_API_KEY
    # or an on-disk login profile
    for bad_key in (None, "", "   "):
        with pytest.raises(LLMConfigurationError, match="PORTAL_ANTHROPIC_API_KEY"):
            resolve_client(Settings(
                _env_file=None, env="production", llm_provider="anthropic",
                anthropic_api_key=bad_key))

    # a purpose given as a string id is coerced before anything is sent:
    # an unknown id is refused with the typed error, not paid for and
    # lost to an AttributeError after the call
    calls = {"count": 0}

    def counted(request: httpx2.Request) -> httpx2.Response:
        calls["count"] += 1
        return httpx2.Response(200, request=request, json=_recorded_message())

    with pytest.raises(UnknownPurposeError):
        _anthropic_client(counted).complete("not_a_purpose", _RENDERED_INPUT)
    assert calls["count"] == 0
    coerced = _anthropic_client(counted).complete(
        "interview_reply", _RENDERED_INPUT)
    assert coerced.purpose == Purpose.INTERVIEW_REPLY
    assert coerced.text == _RECORDED_REPLY
    with pytest.raises(UnknownPurposeError):
        FakeLLMClient().complete("not_a_purpose", _RENDERED_INPUT)

    # source-level: exactly one SDK construction site in app/llm — a
    # call to any of the SDK's client classes, bound or bare, or a class
    # defined on one — and it passes an explicit api_key, base_url,
    # max_retries and timeout (never a bare constructor, which would
    # consult the environment and disk profiles for both credential and
    # destination)
    sdk_client_classes = {
        "Anthropic", "AsyncAnthropic", "AnthropicAWS", "AsyncAnthropicAWS",
        "AnthropicBedrock", "AsyncAnthropicBedrock", "AnthropicVertex",
        "AsyncAnthropicVertex", "AnthropicGoogleCloud",
        "AsyncAnthropicGoogleCloud",
    }
    construction_sites: list[str] = []
    for module in sorted((BACKEND / "app" / "llm").rglob("*.py")):
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                function = node.func
                name = (
                    function.id if isinstance(function, ast.Name)
                    else function.attr if isinstance(function, ast.Attribute)
                    else None)
                if name in sdk_client_classes:
                    construction_sites.append(f"call {name} in {module.name}")
            elif isinstance(node, ast.ClassDef):
                for base in node.bases:
                    name = (
                        base.id if isinstance(base, ast.Name)
                        else base.attr if isinstance(base, ast.Attribute)
                        else None)
                    if name in sdk_client_classes:
                        construction_sites.append(
                            f"class {node.name} in {module.name}")
    assert construction_sites == ["call Anthropic in registry.py"], (
        f"app/llm must construct the SDK client in exactly one place:"
        f" {construction_sites}")

    # the process-wide client: resolved once from settings, resettable.
    # Both cached layers are cleared here — the settings cache an
    # earlier module may have filled from the shell, and the client
    # built from it — so the default under test is real.
    get_settings.cache_clear()
    reset_client()
    try:
        assert isinstance(get_client(), FakeLLMClient)
    finally:
        reset_client()
        get_settings.cache_clear()

    # the fake is deterministic and honest: it answers from a script the
    # test sets, raises on an unscripted purpose, and raises a scripted
    # exception when the script says so
    from app.llm.client import LLMResult

    fake = FakeLLMClient()
    with pytest.raises(UnscriptedPurposeError):
        fake.complete(Purpose.INTERVIEW_REPLY, _RENDERED_INPUT)
    scripted = LLMResult(
        purpose=Purpose.INTERVIEW_REPLY, model=MODEL, stop_reason="end_turn",
        text=_RECORDED_REPLY, parsed=None, input_tokens=10, output_tokens=5,
        latency_ms=1.0, inference_geo="us")
    fake.script(Purpose.INTERVIEW_REPLY, scripted)
    assert fake.complete(Purpose.INTERVIEW_REPLY, _RENDERED_INPUT) is scripted
    fake.script(Purpose.INTERVIEW_REPLY, UnscriptedPurposeError("scripted failure"))
    with pytest.raises(UnscriptedPurposeError, match="scripted failure"):
        fake.complete(Purpose.INTERVIEW_REPLY, _RENDERED_INPUT)
    # a script for one purpose never answers another
    with pytest.raises(UnscriptedPurposeError):
        fake.complete(Purpose.EXTRACTION, _RENDERED_INPUT)


def test_ac_2() -> None:
    """AC-2: eight purposes, one closed pin table, every pin complete.

    Exactly the eight purposes the order names exist; the table is keyed
    by exactly that set, so a ninth purpose without a pin fails here and
    so does a pin whose purpose went away; every pin names the whole
    model string ``claude-opus-5-5``, an explicit effort level, a token
    budget at or above the floor that keeps a structured output from
    truncating mid-thought, and a schema pair that is either both set or
    both unset. The table is immutable, and the one schema Slice S1 pins
    parses the shape its purpose returns.
    """
    import pydantic

    from app.llm.purposes import (
        DEFAULT_MODEL,
        PURPOSE_PINS,
        ComplexityAssessment,
        Purpose,
        PurposePin,
        UnknownPurposeError,
        pin_for,
    )

    expected = {
        "interview_reply", "extraction", "gap_analysis",
        "followup_generation", "complexity_assessment", "prd_narrative",
        "document_grounding", "image_description",
    }
    # exactly the eight purposes the order names, each snake_case
    assert {purpose.value for purpose in Purpose} == expected

    # the table is keyed by exactly the purpose set: a ninth purpose
    # without a pin fails here, and so does an orphaned pin
    assert set(PURPOSE_PINS) == set(Purpose)

    # the model for every purpose is exactly the default model string
    assert DEFAULT_MODEL == MODEL

    # the floor that keeps a structured output from being cut off
    # mid-thought: thinking tokens count toward max_tokens on this model
    max_tokens_floor = 1024

    for purpose in Purpose:
        pin = PURPOSE_PINS[purpose]
        assert isinstance(pin, PurposePin)
        assert pin.purpose == purpose
        # the whole model string, no date suffix, no cheaper model
        assert pin.model == MODEL
        # effort is pinned explicitly, from the documented levels
        assert pin.effort in {"low", "medium", "high", "xhigh", "max"}
        # the token budget is a positive integer at or above the floor
        assert isinstance(pin.max_tokens, int)
        assert pin.max_tokens >= max_tokens_floor
        # the schema pair is consistent: a name with a model, or neither
        assert (pin.schema_name is None) == (pin.schema_model is None)
        if pin.schema_model is not None:
            assert issubclass(pin.schema_model, pydantic.BaseModel)

    # the closed lookup refuses anything the table does not hold
    assert pin_for(Purpose.EXTRACTION).model == MODEL
    with pytest.raises(UnknownPurposeError):
        pin_for("not_a_purpose")

    # the table is immutable: writing to it fails
    with pytest.raises(TypeError):
        PURPOSE_PINS[Purpose.EXTRACTION] = PURPOSE_PINS[Purpose.EXTRACTION]  # type: ignore[index]

    # the one schema this slice pins — complexity, from ARCHITECTURE.md §5:
    # a level 1 to 4, reasons and cited requirement ids — parses its shape
    parsed = ComplexityAssessment.model_validate({
        "level": 2, "reasons": ["several integrations named"],
        "requirement_ids": ["req-1", "req-2"]})
    assert parsed.level == 2
    assert parsed.reasons == ["several integrations named"]
    assert parsed.requirement_ids == ["req-1", "req-2"]
    with pytest.raises(pydantic.ValidationError):
        ComplexityAssessment.model_validate({
            "level": 9, "reasons": [], "requirement_ids": []})
    with pytest.raises(pydantic.ValidationError):
        ComplexityAssessment.model_validate({"level": 2})


# ---------------------------------------------------------------------------
# AC-6: the seven recorded scenarios and the rig's own guarantees
# ---------------------------------------------------------------------------


def _scenario_plain_success() -> None:
    """A plain purpose returns the reply text and the recorded shape."""
    from app.llm.purposes import Purpose

    requests: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200, request=request, json=_recorded_message())

    result = _anthropic_client(handler).complete(
        Purpose.INTERVIEW_REPLY, _RENDERED_INPUT)

    assert result.purpose == Purpose.INTERVIEW_REPLY
    assert result.text == _RECORDED_REPLY
    assert result.parsed is None
    assert result.stop_reason == "end_turn"
    assert result.model == MODEL
    assert result.input_tokens == 2095
    assert result.output_tokens == 503
    assert result.inference_geo == "us"
    assert result.latency_ms >= 0.0

    # the request the door sent: the pin's model, budget and effort, one
    # user message, no tools, no agent loop, no thinking parameter (the
    # default model rejects every attempt to switch thinking off; effort
    # is the control)
    body = requests[0]
    assert body["model"] == MODEL
    assert body["max_tokens"] > 0
    assert body["output_config"]["effort"] in {"low", "medium", "high", "xhigh", "max"}
    assert body["messages"] == [{"role": "user", "content": _RENDERED_INPUT}]
    assert "tools" not in body
    assert "thinking" not in body
    assert "format" not in body["output_config"]


def _scenario_structured_success() -> None:
    """A structured purpose sends the schema and returns the parsed model."""
    from app.llm.purposes import PURPOSE_PINS, ComplexityAssessment, Purpose

    recorded = json.dumps({
        "level": 3,
        "reasons": ["three external systems must be integrated"],
        "requirement_ids": ["req-7"],
    })
    requests: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return httpx2.Response(200, request=request, json=_recorded_message(
            text=recorded, input_tokens=1500, output_tokens=210,
            inference_geo="global"))

    result = _anthropic_client(handler).complete(
        Purpose.COMPLEXITY_ASSESSMENT, _RENDERED_INPUT)

    assert isinstance(result.parsed, ComplexityAssessment)
    assert result.parsed.level == 3
    assert result.parsed.requirement_ids == ["req-7"]
    assert result.text is None
    assert result.stop_reason == "end_turn"
    assert result.inference_geo == "global"
    assert result.input_tokens == 1500 and result.output_tokens == 210

    # the request carried the schema in the documented shape: a
    # json_schema format object with a schema and no name field
    pin = PURPOSE_PINS[Purpose.COMPLEXITY_ASSESSMENT]
    output_config = requests[0]["output_config"]
    assert output_config["effort"] == pin.effort
    assert set(output_config["format"]) == {"type", "schema"}
    assert output_config["format"]["type"] == "json_schema"
    assert output_config["format"]["schema"] == ComplexityAssessment.model_json_schema()


def _scenario_refusal(log_capture: CaptureHandler) -> None:
    """A refusal is HTTP 200 with its own stop reason, read before content."""
    from app.llm.client import LLMResult
    from app.llm.purposes import Purpose

    refusal_text = "I can not help with that request."
    explanation = "the request could enable harm"

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, request=request, json=_recorded_message(
            text=refusal_text,
            stop_reason="refusal",
            stop_details={"type": "refusal", "category": None,
                          "explanation": explanation}))

    result = _anthropic_client(handler).complete(
        Purpose.INTERVIEW_REPLY, _RENDERED_INPUT)

    assert isinstance(result, LLMResult)
    assert result.stop_reason == "refusal"
    # the refusal's content is not the caller's to consume: the result
    # carries the stop reason and nothing of the message
    assert result.text is None
    assert result.parsed is None
    # and the log line carries the category, never the refusal text or
    # its explanation
    refusal_lines = [line for line in log_capture.lines if "refusal" in line]
    assert refusal_lines, "a refusal must be logged as its outcome"
    for line in refusal_lines:
        assert refusal_text not in line
        assert explanation not in line


def _scenario_malformed_output(log_capture: CaptureHandler) -> None:
    """Structured output that does not parse is a typed error, content-free."""
    from app.llm.client import LLMMalformedOutputError
    from app.llm.purposes import Purpose

    for malformed in (
        '{"level": "two", "reasons": [',  # not JSON at all
        '{"level": 2, "reasons": ["r"], "requirement_ids": ["a"], "extra": 1}',  # unknown field
        '{"level": 9, "reasons": [], "requirement_ids": []}',  # out of range
        '["not", "an", "object"]',  # wrong shape entirely
    ):

        def handler(request: httpx2.Request, payload: str = malformed
                    ) -> httpx2.Response:
            return httpx2.Response(200, request=request, json=_recorded_message(
                text=payload))

        with pytest.raises(LLMMalformedOutputError) as info:
            _anthropic_client(handler).complete(
                Purpose.COMPLEXITY_ASSESSMENT, _RENDERED_INPUT)
        # the error and its log line never carry the malformed content
        assert malformed not in str(info.value)
        assert all(
            malformed not in line for line in log_capture.lines
        ), "malformed output content must never reach a log line"


def _scenario_timeout(log_capture: CaptureHandler) -> None:
    """A transport timeout surfaces as a typed connection error."""
    from app.llm.client import LLMConnectionError
    from app.llm.purposes import Purpose

    attempts = {"count": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        attempts["count"] += 1
        raise httpx2.ConnectTimeout("connect timed out")

    with pytest.raises(LLMConnectionError) as info:
        _anthropic_client(handler, max_retries=1).complete(
            Purpose.INTERVIEW_REPLY, _RENDERED_INPUT)

    # the retries belong to the SDK alone: one original attempt plus the
    # retry budget, and then the typed error — our client adds no second
    # retry loop
    assert attempts["count"] == 2
    assert _RENDERED_INPUT not in str(info.value)
    # the failure line names the SDK's own class, so an operator can
    # tell a timeout from a refused connection
    assert any("APITimeoutError" in line for line in log_capture.lines), (
        "a timeout must be distinguishable from a refused connection in"
        " the log line")


def _scenario_rate_limited_then_success() -> None:
    """A transient 429 with retry-after is retried by the SDK, then succeeds."""
    from app.llm.purposes import Purpose

    attempts = {"count": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx2.Response(
                429, request=request, headers={"retry-after": "0"},
                json={"type": "error", "error": {
                    "type": "rate_limit_error", "message": "rate limited"}})
        return httpx2.Response(200, request=request, json=_recorded_message())

    result = _anthropic_client(handler, max_retries=1).complete(
        Purpose.INTERVIEW_REPLY, _RENDERED_INPUT)

    assert attempts["count"] == 2
    assert result.text == _RECORDED_REPLY
    assert result.stop_reason == "end_turn"


def _scenario_budget_exhausted() -> None:
    """A provider spend-cap 429 is its own typed error, not a plain 429."""
    from app.llm.client import LLMProviderError, LLMSpendLimitError
    from app.llm.purposes import Purpose

    attempts = {"count": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        attempts["count"] += 1
        # a spend-cap 429: no retry-after, the enforced_spend_limit_reached
        # error code, and it keeps failing until the cap lifts
        return httpx2.Response(
            429, request=request,
            json={"type": "error", "error": {
                "type": "rate_limit_error",
                "message": "You have reached your API usage limits",
                "details": {"error_code": "enforced_spend_limit_reached"}}})

    with pytest.raises(LLMSpendLimitError) as info:
        _anthropic_client(handler, max_retries=0).complete(
            Purpose.INTERVIEW_REPLY, _RENDERED_INPUT)

    # it is a provider error, but not the generic one a transient rate
    # limit raises: the caller can refuse to retry it blindly
    assert isinstance(info.value, LLMProviderError)
    assert _RENDERED_INPUT not in str(info.value)
    assert attempts["count"] == 1

    # a plain 429 without the spend-limit code is the generic provider
    # error even when it never stops — the two causes stay distinguishable
    def transient(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            429, request=request, headers={"retry-after": "0"},
            json={"type": "error", "error": {
                "type": "rate_limit_error", "message": "rate limited"}})

    with pytest.raises(LLMProviderError) as transient_info:
        _anthropic_client(transient, max_retries=0).complete(
            Purpose.INTERVIEW_REPLY, _RENDERED_INPUT)
    assert not isinstance(transient_info.value, LLMSpendLimitError)


_ALL_SCENARIOS: tuple[Callable[..., None], ...] = (
    _scenario_plain_success,
    _scenario_structured_success,
    _scenario_refusal,
    _scenario_malformed_output,
    _scenario_timeout,
    _scenario_rate_limited_then_success,
    _scenario_budget_exhausted,
)

# The scenarios that assert on captured log lines need the buffer
# emptied just for them.
_LOG_SCENARIOS = (_scenario_refusal, _scenario_malformed_output, _scenario_timeout)


def test_ac_6(log_capture: CaptureHandler, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-6: hermetic recorded scenarios, no socket, no key, gated smoke.

    Each of the seven recorded scenarios runs against a real SDK client
    over an in-memory transport. Then the rig's own guarantees: no
    scenario can open a socket (``socket.socket`` replaced with one that
    raises, then every scenario replayed), and no construction reads
    ``ANTHROPIC_API_KEY`` (a sentinel planted in the environment is
    neither picked up nor logged). The live smoke test is defined only
    when ``PORTAL_RUN_LLM_SMOKE`` is set, so the suite — and the Postgres
    leg's zero-skip guard — never sees it skipped.
    """
    for scenario in _ALL_SCENARIOS:
        if scenario in _LOG_SCENARIOS:
            log_capture.lines.clear()
            scenario(log_capture)
        else:
            scenario()

    # --- no socket is ever opened -------------------------------------
    class _GuardSocket(socket.socket):
        """A socket class that refuses to exist: any network reach fails."""

        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("a provider call tried to open a socket")

    monkeypatch.setattr(socket, "socket", _GuardSocket)
    for scenario in _ALL_SCENARIOS:
        if scenario in _LOG_SCENARIOS:
            log_capture.lines.clear()
            scenario(log_capture)
        else:
            scenario()

    # --- no key is ever present ---------------------------------------
    # The suite must pass with ANTHROPIC_API_KEY unset (it is, throughout
    # the above). Now prove it is never *read*: plant a sentinel, build
    # the hermetic client the way the rig always does — an explicit dummy
    # key — and confirm the SDK kept the dummy, and that neither the
    # sentinel nor any sk- prefixed string reached any log line.
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_SENTINEL)
    sdk_client = _hermetic_sdk(
        lambda request: httpx2.Response(
            200, request=request, json=_recorded_message()))
    assert sdk_client.api_key == DUMMY_KEY
    logged: list[str] = []
    for scenario in _ALL_SCENARIOS:
        log_capture.lines.clear()
        if scenario in _LOG_SCENARIOS:
            scenario(log_capture)
        else:
            scenario()
        logged.extend(log_capture.lines)
    for line in logged:
        assert ENV_SENTINEL not in line
        assert "sk-" not in line

    # --- the prompt never reaches a log line from below ---------------
    # The SDK logs its full request options — the body included — at
    # debug level, and those lines would flow through this application's
    # JSON handler. Force the root to DEBUG and the SDK's own logger and
    # its transport's to DEBUG as well, the way a deployment could, then
    # build through the registry: the construction site silences them,
    # so the sentinel prompt reaches no line whatever anything below the
    # application asks for. (The root level is set here, not assumed:
    # an earlier module's test can leave it at INFO.)
    from app.core.config import Settings
    from app.llm.purposes import Purpose
    from app.llm.registry import _build_anthropic

    root = logging.getLogger()
    previous_root_level = root.level
    root.setLevel(logging.DEBUG)
    logging.getLogger("anthropic").setLevel(logging.DEBUG)
    logging.getLogger("httpcore2").setLevel(logging.DEBUG)

    seen_request: dict[str, str] = {}

    def echo(request: httpx2.Request) -> httpx2.Response:
        seen_request["url"] = str(request.url)
        seen_request["authorization"] = request.headers.get(
            "authorization", "")
        return httpx2.Response(200, request=request, json=_recorded_message())

    built = _build_anthropic(
        Settings(_env_file=None, env="dev", anthropic_api_key=DUMMY_KEY),
        http_client=httpx2.Client(transport=httpx2.MockTransport(echo)),
    )
    assert logging.getLogger("anthropic").level == logging.WARNING
    assert logging.getLogger("httpcore2").level == logging.WARNING
    # httpx2's own request line stays at INFO: it names the host and
    # path, which is useful, and carries no content
    httpx2_logger = logging.getLogger("httpx2")
    previous_httpx2_level = httpx2_logger.level
    httpx2_logger.setLevel(logging.INFO)
    log_capture.lines.clear()
    try:
        sentinel_result = built.complete(Purpose.INTERVIEW_REPLY, _PROMPT_SENTINEL)
    finally:
        httpx2_logger.setLevel(previous_httpx2_level)
        root.setLevel(previous_root_level)
    assert sentinel_result.text == _RECORDED_REPLY
    # the explicit key is the only credential, and it rides a header:
    # the request line carries none (round 3 — a username and password
    # in the base URL would otherwise replace the key)
    assert seen_request["authorization"] == f"Bearer {DUMMY_KEY}"
    assert "@" not in seen_request["url"]
    # the application's success line carries the model a real-shaped
    # response names (round 2, finding 3)
    assert any(
        f"model={MODEL}" in line and "outcome=end_turn" in line
        for line in log_capture.lines
    ), "the success line must name the model that answered"
    assert any("HTTP Request" in line for line in log_capture.lines), (
        "the httpx2 request line is deliberately kept: host and path,"
        " never content")
    for line in log_capture.lines:
        assert _PROMPT_SENTINEL not in line


# The live smoke test is the one place a real call is allowed. It is
# defined only when PORTAL_RUN_LLM_SMOKE=1 (a Settings field, so the
# boot environment guard accepts the variable), so a normal run — and
# the Postgres leg, which refuses every skip — never collects it. It
# refuses the fake provider, because a scripted reply would prove
# nothing about the real door.
if os.environ.get("PORTAL_RUN_LLM_SMOKE") == "1":  # pragma: no cover

    def test_live_smoke() -> None:  # pragma: no cover
        """Make one real provider call, end to end, through the door.

        Opt-in, never in CI: requires ``PORTAL_RUN_LLM_SMOKE=1`` with the
        provider and its key configured. Asserts only shape and
        bookkeeping — never content.
        """
        from app.llm.client import LLMResult
        from app.llm.purposes import Purpose
        from app.llm.registry import get_client, reset_client

        client = get_client()
        try:
            from app.llm.providers.fake_client import FakeLLMClient

            if isinstance(client, FakeLLMClient):
                pytest.skip(
                    "the live smoke test refuses the fake provider:"
                    " a scripted reply proves nothing")
            result = client.complete(
                Purpose.INTERVIEW_REPLY,
                "Reply with the single word: ready.")
            assert isinstance(result, LLMResult)
            assert result.stop_reason == "end_turn"
            assert result.text
            assert result.input_tokens > 0 and result.output_tokens > 0
        finally:
            reset_client()
