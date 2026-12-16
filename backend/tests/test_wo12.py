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
import contextlib
import datetime
import json
import logging
import os
import socket
import threading
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anthropic
import conftest as the_bootstrap
import httpx2
import pytest
from sqlalchemy import delete as sa_delete
from sqlalchemy import select as sa_select

if TYPE_CHECKING:
    # annotation-only imports: they never run, so the red-first
    # convention (application imports inside the tests) is untouched
    from app.core.config import Settings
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
    model: str = MODEL,
    inference_geo: str = "us",
    input_tokens: int = 2095,
    output_tokens: int = 503,
) -> dict[str, Any]:
    """Return one recorded Messages API response body, as the API sends it.

    Args:
        text: The text content block's text.
        stop_reason: The stop reason the recording carries.
        stop_details: The stop-details object; a refusal carries one.
        model: The model string the recording names.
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
        "model": model,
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
    # the wire schema is the SDK's transformed rendering, not the raw
    # model_json_schema(): the API's grammar supports no constraint
    # keywords and refuses them with a 400 (WO-13 S2)
    from anthropic import transform_schema

    assert output_config["format"]["schema"] == transform_schema(
        ComplexityAssessment)


def test_structured_wire_schema_is_transformed() -> None:
    """Every structured purpose sends a wire schema the API supports.

    The API's grammar for structured outputs supports none of the
    constraint keywords (``minLength``, ``maxLength``, ``minimum``,
    ``maximum``, ``multipleOf``, ``maxItems``, and ``minItems`` beyond
    0 or 1) and refuses a request carrying one with a 400 — so a raw
    ``model_json_schema()``, whose pydantic caps are exactly those
    keywords, would make every structured call fail. The client sends
    the SDK's ``transform_schema`` rendering instead: the caps move
    into each field's description and every object carries
    ``additionalProperties: false``. The answer is still validated
    against the full pinned model by the client itself.
    """
    from anthropic import transform_schema

    from app.llm.purposes import PURPOSE_PINS, Purpose

    structured_answers = {
        Purpose.COMPLEXITY_ASSESSMENT:
            '{"level": 2, "reasons": ["one reason"],'
            ' "requirement_ids": ["r-1"]}',
        Purpose.EXTRACTION:
            '{"candidates": [], "updates": [],'
            ' "contradictions": [], "clarifications": []}',
    }
    unsupported = {
        "minLength", "maxLength", "minimum", "maximum", "multipleOf",
        "maxItems",
    }

    def _objects(node: object) -> Iterator[dict[str, Any]]:
        """Yield every JSON object in the schema, at any depth."""
        if isinstance(node, dict):
            if node.get("type") == "object" or "properties" in node:
                yield node
            for value in node.values():
                yield from _objects(value)
        elif isinstance(node, list):
            for value in node:
                yield from _objects(value)

    def _offenders(node: object, path: str = "$") -> list[str]:
        """Return every unsupported keyword the schema carries."""
        found: list[str] = []
        if isinstance(node, dict):
            for key, value in node.items():
                if key in unsupported or (
                        key == "minItems" and value not in (0, 1)):
                    found.append(f"{path}.{key} = {value!r}")
                else:
                    found += _offenders(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                found += _offenders(value, f"{path}[{index}]")
        return found

    structured = [
        purpose for purpose in Purpose
        if PURPOSE_PINS[purpose].schema_model is not None
    ]
    all_offenders: dict[str, list[str]] = {}
    all_objects: dict[str, list[dict[str, Any]]] = {}
    wire_schemas: dict[str, dict[str, Any]] = {}
    assert set(structured) == set(structured_answers), (
        "a structured purpose gained no scripted answer: extend"
        f" structured_answers for {set(structured) - set(structured_answers)}"
    )
    for purpose in structured:
        requests: list[dict[str, Any]] = []
        answer = structured_answers[purpose]

        def handler(
                request: httpx2.Request,
                *, sink: list[dict[str, Any]] = requests,
                reply: str = answer,
        ) -> httpx2.Response:
            """Record the request body and answer from the script."""
            sink.append(json.loads(request.content))
            return httpx2.Response(
                200, request=request,
                json=_recorded_message(text=reply))

        client = _anthropic_client(handler)
        result = client.complete(purpose, _RENDERED_INPUT)
        assert result.parsed is not None, (
            f"{purpose.value}: the scripted answer did not validate")

        schema = requests[0]["output_config"]["format"]["schema"]
        all_offenders[purpose.value] = _offenders(schema)
        all_objects[purpose.value] = list(_objects(schema))
        wire_schemas[purpose.value] = schema
    # every structured purpose at once, so one red line names them all
    carrying = {value: offenders for value, offenders
                in all_offenders.items() if offenders}
    assert not carrying, (
        "constraint keywords the API refuses with a 400, per purpose: "
        + "; ".join(f"{value}: {len(offenders)} of them, first"
                    f" {offenders[:3]}" for value, offenders
                    in carrying.items()))
    for value, objects in all_objects.items():
        assert objects, f"{value}: the wire schema has no objects"
        for index, node in enumerate(objects):
            assert node.get("additionalProperties") is False, (
                f"{value}: object {index} does not refuse unknown"
                " properties")
    for value, schema in wire_schemas.items():
        assert schema == transform_schema(
            PURPOSE_PINS[Purpose(value)].schema_model), (
            f"{value}: the wire schema is not the transformed rendering"
            " of the pinned model")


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


# ---------------------------------------------------------------------------
# Slice S2: the call helper, retries, the prompt manifest, the ledger, the
# guards (AC-3, AC-4, AC-5)
# ---------------------------------------------------------------------------

# Sentinels for the content proofs: a prompt and a response string that
# must never reach a ledger column or a log line, in any test below.
_LEDGER_PROMPT_SENTINEL = "sentinel-prompt-that-must-never-be-stored"
_LEDGER_REPLY_SENTINEL = "sentinel-response-that-must-never-be-stored"
# The prompt version the S2 tests cite — the fixture template's version.
_PROMPT_VERSION = "probe_v1"


def _s2_settings(**overrides: object) -> Settings:
    """Return test settings with every S2 knob small and explicit.

    Args:
        **overrides: Field overrides on top of the S2 test base.

    Returns:
        Settings whose retry budget, gate and budget knobs are small
        enough for exact counting assertions.
    """
    from app.core.config import Settings

    base: dict[str, object] = {
        "env": "test",
        "llm_malformed_retry_limit": 2,
        "llm_malformed_retry_backoff_seconds": 0.0,
        "llm_gate_max_in_flight": 3,
        "llm_gate_reserved_interactive": 1,
        "llm_gate_wait_seconds": 0.2,
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


def _alembic_config_for(url: str) -> object:
    """Return an Alembic configuration pinned to one database URL."""
    from alembic.config import Config

    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["sqlalchemy_url"] = url
    return config


class _LedgerWorld:
    """The two organisation ids the S2 ledger world seeds."""

    org_a: uuid.UUID
    org_b: uuid.UUID

    def __init__(self, org_a: uuid.UUID, org_b: uuid.UUID) -> None:
        """Hold the two seeded organisation ids.

        Args:
            org_a: The organisation most scenarios spend under.
            org_b: The untouched neighbour for per-organisation proofs.
        """
        self.org_a = org_a
        self.org_b = org_b


@contextlib.contextmanager
def _llm_world(tmp_path: Path) -> Iterator[_LedgerWorld]:
    """Migrate, seed two organisations, and leave nothing behind.

    The S2 criteria exercise the call helper end to end, so they need
    the ledger table and organisation rows on the configured database:
    migrations on the Postgres leg, ``create_all`` on SQLite (the
    WO-06 pattern).

    Args:
        tmp_path: The test's scratch directory (the SQLite leg's file).

    Yields:
        A ``_LedgerWorld`` with ``org_a`` and ``org_b`` ids.
    """
    from alembic import command
    from app.core import database
    from app.models import AICall, Base, Organisation

    url = (
        the_bootstrap.TEST_DATABASE_URL
        if the_bootstrap.IS_POSTGRES
        else f"sqlite:///{tmp_path / 'wo12_s2.db'}"
    )
    database.configure_database(url)
    if the_bootstrap.IS_POSTGRES:
        command.upgrade(_alembic_config_for(url), "head")
    else:
        Base.metadata.create_all(database.get_engine())
    world = _LedgerWorld(org_a=uuid.uuid4(), org_b=uuid.uuid4())
    with database.SessionLocal() as session:
        session.add(Organisation(
            id=world.org_a, name="Ledger Alpha",
            slug=f"ledger-alpha-{uuid.uuid4().hex}"))
        session.add(Organisation(
            id=world.org_b, name="Ledger Beta",
            slug=f"ledger-beta-{uuid.uuid4().hex}"))
        session.commit()
    try:
        yield world
    finally:
        with database.SessionLocal() as session:
            session.execute(sa_delete(AICall).where(AICall.organisation_id.in_(
                (world.org_a, world.org_b))))
            session.execute(sa_delete(Organisation).where(
                Organisation.id.in_((world.org_a, world.org_b))))
            session.commit()
        database.reset_engine()
        database.configure_database(the_bootstrap.TEST_DATABASE_URL)


def _wire_helper(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    settings: Settings | None = None,
    sdk_max_retries: int = 1,
) -> None:
    """Point the call helper at a hermetic client and small settings.

    Args:
        monkeypatch: The test's patcher.
        handler: The MockTransport handler the client answers from.
        settings: The settings the helper reads; the S2 base when None.
        sdk_max_retries: The SDK client's own retry budget.
    """
    from app.llm import calls

    monkeypatch.setattr(
        calls, "get_client",
        lambda: _anthropic_client(handler, max_retries=sdk_max_retries))
    monkeypatch.setattr(
        calls, "get_settings",
        lambda: settings if settings is not None else _s2_settings())
    calls.reset_gate()
    calls.reset_unwritten_spend()


class _AddRefusedSession:
    """A session proxy whose ``add`` fails: reads still work.

    The seam for a broken ledger: the budget check's reads pass through
    to the real session, and the row insert raises inside the helper's
    own guarded write.
    """

    def __init__(self, real: object) -> None:
        """Wrap one real session.

        Args:
            real: The real ``SessionLocal`` session.
        """
        self._real = real

    def add(self, *_args: object, **_kwargs: object) -> None:
        """Refuse the ledger insert: the paid answer must survive."""
        raise RuntimeError("the ledger insert failed")

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)

    def __enter__(self) -> _AddRefusedSession:
        self._real.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        self._real.__exit__(*exc)


def _month_after(month: datetime.datetime) -> datetime.datetime:
    """Return the start of the month after *month*.

    Args:
        month: A month's start, as the budget check computes one.

    Returns:
        The first moment of the following month, timezone-aware UTC.
    """
    rolled = month.replace(day=28) + datetime.timedelta(days=4)
    return rolled.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _counting_handler(
    body: Callable[[int], dict[str, Any]] | None = None,
) -> tuple[Callable[[httpx2.Request], httpx2.Response], dict[str, int]]:
    """Return a handler that counts requests and answers recorded bodies.

    Args:
        body: Given the 1-based request number, returns the response
            body; the plain recorded reply when None.

    Returns:
        The handler and its ``{"count": n}`` counter.
    """
    counter = {"count": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        counter["count"] += 1
        payload = (
            body(counter["count"]) if body is not None
            else _recorded_message())
        return httpx2.Response(200, request=request, json=payload)

    return handler, counter


def _seed_call_row(
    organisation_id: uuid.UUID,
    *,
    created_at: datetime.datetime | None = None,
    input_tokens: int = 1_000,
    output_tokens: int = 500,
    cost: str = "0.010000",
) -> None:
    """Write one ledger row directly, service path (budget fixtures).

    Args:
        organisation_id: The organisation the row belongs to.
        created_at: The row's timestamp; now when None.
        input_tokens: The row's input token count.
        output_tokens: The row's output token count.
        cost: The row's cost, as a decimal string.
    """
    import decimal

    from app.core import database
    from app.models import AICall
    from app.models.base import utcnow

    with database.SessionLocal() as session:
        session.add(AICall(
            id=uuid.uuid4(), organisation_id=organisation_id,
            purpose="interview_reply", provider="fake", model=MODEL,
            prompt_version=_PROMPT_VERSION,
            input_tokens=input_tokens, output_tokens=output_tokens,
            cost=decimal.Decimal(cost), latency_ms=10, outcome="ok",
            stop_reason="end_turn", inference_geo="us",
            created_at=created_at if created_at is not None else utcnow(),
        ))
        session.commit()


def test_ac_3(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: CaptureHandler,
) -> None:
    """AC-3: the one call helper, typed outcomes, malformed-only retries.

    One function is the door to the model: it validates, retries exactly
    the one failure the SDK cannot (a malformed structured response,
    which arrives as HTTP 200), and turns a refusal and a truncated
    response into their own typed, content-free outcomes. A malformed
    response is retried at most N times with back-off and then raises;
    a refusal, a spend-cap error and a budget stop are never retried; a
    timeout is left to the SDK's own budget. The parsed output is
    returned whole or the typed error is raised — never a half-applied
    model — and the helper is the only caller of ``complete()`` outside
    ``backend/app/llm/``.
    """
    # the slice's own surface first, so the red run fails on the
    # criterion, not on the shared rig
    from app.llm.calls import make_call, reset_gate
    from app.llm.client import (
        LLMError,
        LLMMalformedOutputError,
        LLMRefusalError,
        LLMTruncationError,
    )
    from app.llm.purposes import Purpose

    assert issubclass(LLMRefusalError, LLMError)
    assert issubclass(LLMTruncationError, LLMError)

    with _llm_world(tmp_path) as world:

        refusal_text = "I will not help with that request."
        refusal_why = "the request could enable harm"
        handler, counter = _counting_handler(
            lambda _n: _recorded_message(
                text=refusal_text, stop_reason="refusal",
                stop_details={"type": "refusal", "category": None,
                              "explanation": refusal_why}))
        _wire_helper(monkeypatch, handler)
        try:
            with pytest.raises(LLMRefusalError) as refusal_info:
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            # a refusal is never retried: exactly one request, and the
            # error and the log lines carry none of the refusal's words
            assert counter["count"] == 1
            message = str(refusal_info.value)
            assert refusal_text not in message and refusal_why not in message
            assert _RENDERED_INPUT not in message
            for line in log_capture.lines:
                assert refusal_text not in line and refusal_why not in line

            # a truncated structured output is its own outcome and is
            # never a successful parse: one request, no partial model
            handler, counter = _counting_handler(
                lambda _n: _recorded_message(
                    text='{"level": 2, "reasons": ["r"],',
                    stop_reason="max_tokens"))
            _wire_helper(monkeypatch, handler)
            with pytest.raises(LLMTruncationError) as truncated_info:
                make_call(world.org_a, Purpose.COMPLEXITY_ASSESSMENT,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert counter["count"] == 1
            assert _RENDERED_INPUT not in str(truncated_info.value)

            # any other stop reason the reference lists — pause_turn,
            # and whatever the provider adds later — is its own typed
            # outcome with the spend recorded, never a contentless
            # success, for a text purpose and a structured one alike
            from app.core import database
            from app.llm.client import LLMIncompleteTurnError
            from app.models import AICall

            handler, counter = _counting_handler(
                lambda _n: _recorded_message(stop_reason="pause_turn"))
            _wire_helper(monkeypatch, handler)
            with pytest.raises(LLMIncompleteTurnError) as paused_info:
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert counter["count"] == 1
            assert "pause_turn" in str(paused_info.value)
            with database.SessionLocal() as session:
                paused_rows = session.execute(sa_select(AICall).where(
                    AICall.outcome == "incomplete_turn")).scalars().all()
                assert len(paused_rows) == 1
                assert paused_rows[0].stop_reason == "pause_turn"
                assert paused_rows[0].purpose == "interview_reply"
            handler, counter = _counting_handler(
                lambda _n: _recorded_message(
                    text='{"level": 3}', stop_reason="pause_turn"))
            _wire_helper(monkeypatch, handler)
            with pytest.raises(LLMIncompleteTurnError):
                make_call(world.org_a, Purpose.COMPLEXITY_ASSESSMENT,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert counter["count"] == 1

            # the structural guard: a completed stop reason that still
            # carries no content for its purpose is refused, whatever
            # the client did — proven with a stub client, because the
            # real one never returns contentless completed turns
            from app.llm.client import LLMResult

            class _Contentless:
                """A client whose completed answers carry no content."""

                def complete(self, purpose: Purpose,
                             rendered_input: str) -> LLMResult:
                    """Return a completed turn with nothing in it."""
                    return LLMResult(
                        purpose=purpose, model=MODEL, stop_reason="end_turn")

            from app.llm import calls as calls_module

            handler, counter = _counting_handler()
            _wire_helper(monkeypatch, handler)
            monkeypatch.setattr(
                calls_module, "get_client", lambda: _Contentless())
            with pytest.raises(LLMIncompleteTurnError):
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)

            # a prompt version the committed manifest does not hold is
            # refused before anything is sent or spent
            handler, counter = _counting_handler()
            _wire_helper(monkeypatch, handler)
            from app.llm.client import LLMConfigurationError

            with pytest.raises(LLMConfigurationError, match="manifest"):
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version="interview_v99")
            assert counter["count"] == 0
        finally:
            reset_gate()

        # --- malformed output: bounded retries, then the typed error ---
        malformed_bodies = [
            '{"level": "two", "reasons": [',  # not JSON at all
            # valid JSON that fails the schema halfway through: the
            # level parses, the unknown field then refuses the model —
            # a caller must never receive the half-applied result
            '{"level": 2, "reasons": ["r"], "requirement_ids": ["a"],'
            ' "extra": 1}',
            '{"level": 9, "reasons": [], "requirement_ids": []}',
        ]
        for malformed in malformed_bodies:
            def _malformed_body(text: str = malformed,
                                ) -> Callable[[int], dict[str, Any]]:
                return lambda _n: _recorded_message(text=text)

            handler, counter = _counting_handler(_malformed_body())
            _wire_helper(monkeypatch, handler)
            try:
                with pytest.raises(LLMMalformedOutputError):
                    make_call(
                        world.org_a, Purpose.COMPLEXITY_ASSESSMENT,
                        _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
                # one original attempt plus exactly the configured
                # retries: the budget is bounded
                assert counter["count"] == 3, (
                    f"malformed output must be retried exactly the"
                    f" configured number of times, saw"
                    f" {counter['count']} requests"
                )
            finally:
                reset_gate()

        # a retry that then succeeds returns the validated model whole
        good = json.dumps({
            "level": 3, "reasons": ["three external systems named"],
            "requirement_ids": ["req-7"]})
        handler, counter = _counting_handler(
            lambda n: _recorded_message(
                text='{"level": "two", "reasons": [' if n == 1 else good))
        _wire_helper(monkeypatch, handler)
        try:
            recovered = make_call(
                world.org_a, Purpose.COMPLEXITY_ASSESSMENT, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION)
            from app.llm.purposes import ComplexityAssessment

            assert counter["count"] == 2
            assert isinstance(recovered.parsed, ComplexityAssessment)
            assert recovered.parsed.level == 3
        finally:
            reset_gate()

        # --- never retried: refusal, spend cap; timeout stays the SDK's
        spend = {"count": 0}

        def spend_handler(request: httpx2.Request) -> httpx2.Response:
            spend["count"] += 1
            return httpx2.Response(
                429, request=request,
                json={"type": "error", "error": {
                    "type": "rate_limit_error",
                    "message": "usage limit reached",
                    "details": {"error_code":
                                "enforced_spend_limit_reached"}}})

        _wire_helper(monkeypatch, spend_handler, sdk_max_retries=0)
        from app.llm.client import LLMSpendLimitError

        try:
            with pytest.raises(LLMSpendLimitError):
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert spend["count"] == 1
        finally:
            reset_gate()

        timeouts = {"count": 0}

        def timeout_handler(request: httpx2.Request) -> httpx2.Response:
            timeouts["count"] += 1
            raise httpx2.ConnectTimeout("connect timed out")

        _wire_helper(monkeypatch, timeout_handler, sdk_max_retries=1)
        from app.llm.client import LLMConnectionError

        try:
            with pytest.raises(LLMConnectionError):
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            # the SDK's budget alone: one original attempt plus its one
            # retry — the helper adds no attempt of its own
            assert timeouts["count"] == 2
        finally:
            reset_gate()

        # --- the settings are constrained to sensible ranges ----------
        import pydantic

        for invalid in (
            {"llm_malformed_retry_limit": -1},
            {"llm_malformed_retry_backoff_seconds": -0.1},
            {"llm_gate_max_in_flight": 0},
            {"llm_gate_reserved_interactive": -1},
            # reserved >= cap would starve every batch call forever
            {"llm_gate_max_in_flight": 2,
             "llm_gate_reserved_interactive": 2},
            {"llm_gate_wait_seconds": -1.0},
            {"llm_default_monthly_token_budget": 0},
            {"llm_default_monthly_cost_budget": "0"},
            {"llm_default_monthly_cost_budget": "-1"},
        ):
            with pytest.raises(pydantic.ValidationError):
                _s2_settings(**invalid)

        # --- every numeric limit has an upper bound --------------------
        # A typo must not turn a bounded retry into a paid barrage or a
        # queue into a worker pin: each maximum plus one is refused.
        for over_the_top in (
            {"llm_malformed_retry_limit": 6},
            {"llm_malformed_retry_backoff_seconds": 30.1},
            {"llm_gate_max_in_flight": 65},
            {"llm_gate_wait_seconds": 300.1},
            {"anthropic_max_retries": 11},
            {"anthropic_timeout_seconds": 600.1},
        ):
            with pytest.raises(pydantic.ValidationError):
                _s2_settings(**over_the_top)
        # and each maximum itself is accepted
        _s2_settings(
            llm_malformed_retry_limit=5,
            llm_malformed_retry_backoff_seconds=30.0,
            llm_gate_max_in_flight=64,
            llm_gate_wait_seconds=300.0,
            anthropic_max_retries=10,
            anthropic_timeout_seconds=600.0,
        )

        # --- the gate holds its cap against interactive callers --------
        # Interactive callers may lawfully hold every seat; batch work
        # must then wait — never push the total past the cap.
        from app.llm.gate import CallGate as DirectGate

        packed = DirectGate(max_in_flight=4, reserved_interactive=1,
                            wait_seconds=5.0)
        interactive_seats = [threading.Event() for _ in range(4)]
        pack_release = threading.Event()

        def hold_interactive(seat: threading.Event) -> None:
            with packed.slot(Purpose.INTERVIEW_REPLY):
                seat.set()
                pack_release.wait(timeout=10)

        holders = [threading.Thread(target=hold_interactive, args=(seat,))
                   for seat in interactive_seats]
        for holder in holders:
            holder.start()
        for seat in interactive_seats:
            assert seat.wait(timeout=5), "all four seats are interactive"

        admitted = threading.Event()

        def batch_waits() -> None:
            with packed.slot(Purpose.EXTRACTION):
                admitted.set()

        batch_caller = threading.Thread(target=batch_waits)
        batch_caller.start()
        batch_caller.join(timeout=0.5)
        try:
            assert batch_caller.is_alive(), (
                "a batch call must wait while interactive callers hold"
                " every seat")
            assert packed.in_flight() == 4
            # one seat frees, and only then is the batch call admitted
            pack_release.set()
            holders[0].join(timeout=5)
            assert admitted.wait(timeout=5)
            batch_caller.join(timeout=5)
            assert not batch_caller.is_alive()
        finally:
            pack_release.set()
            for holder in holders:
                holder.join(timeout=5)
        assert packed.in_flight() == 0

        # --- the retry back-off does not hold the seat -----------------
        # A malformed first attempt sleeps outside the seat: with a
        # one-seat gate and a 0.3 s back-off, a second caller runs to
        # completion during the sleep.
        import time as sleep_time


        def malformed_first(n: int) -> dict[str, Any]:
            return _recorded_message(
                text='{"level": "two", "reasons": [' if n == 1
                else json.dumps({"level": 3, "reasons": ["fine"],
                                 "requirement_ids": ["req-1"]}))

        handler, counter = _counting_handler(malformed_first)
        _wire_helper(
            monkeypatch, handler,
            settings=_s2_settings(
                llm_gate_max_in_flight=1, llm_gate_reserved_interactive=0,
                llm_gate_wait_seconds=5.0,
                llm_malformed_retry_backoff_seconds=0.3))
        try:
            first_started: dict[str, float] = {}

            def first_caller() -> None:
                first_started["at"] = sleep_time.monotonic()
                make_call(world.org_a, Purpose.COMPLEXITY_ASSESSMENT,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)

            first = threading.Thread(target=first_caller)
            first.start()
            sleep_time.sleep(0.1)  # the first attempt is in flight
            second_started = {"at": 0.0}

            def second_caller() -> None:
                second_started["at"] = sleep_time.monotonic()
                make_call(world.org_b, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)

            second = threading.Thread(target=second_caller)
            second.start()
            second.join(timeout=5)
            assert not second.is_alive(), (
                "the back-off must not hold the seat: the second caller"
                " runs during it")
            assert counter["count"] >= 2
            assert second_started["at"] > 0.0
            first.join(timeout=5)
            assert not first.is_alive()
            assert counter["count"] == 3  # malformed, second, retry
        finally:
            reset_gate()

        # --- an empty or whitespace reply is not a success -------------
        # The structural guard reads content, not just presence: an
        # interview that shows a blank reply is a failed turn.
        class _BlankReplies:
            """A client whose completed answers are blank or spaces."""

            def __init__(self) -> None:
                self.replies = ["", "   "]
                self.served = 0

            def complete(self, purpose: Purpose,
                         rendered_input: str) -> LLMResult:
                """Return a completed turn with unusable text."""
                reply = self.replies[min(self.served, len(self.replies) - 1)]
                self.served += 1
                return LLMResult(
                    purpose=purpose, model=MODEL, stop_reason="end_turn",
                    text=reply)

        handler, counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        blank = _BlankReplies()
        monkeypatch.setattr(calls_module, "get_client", lambda: blank)
        for _ in blank.replies:
            with pytest.raises(LLMIncompleteTurnError):
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)

        # --- the helper is the door ------------------------------------
        # No module outside backend/app/llm calls the client directly:
        # a caller that bypassed the door would skip the budget check,
        # the gate and the ledger. Attribute calls named ``complete``
        # are scanned everywhere under backend/app except app/llm.
        outside_calls: list[str] = []
        app_dir = BACKEND / "app"
        for module in sorted(app_dir.rglob("*.py")):
            if "app/llm" in module.relative_to(BACKEND).as_posix():
                continue
            tree = ast.parse(module.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "complete"):
                    outside_calls.append(
                        f"{module.relative_to(BACKEND)}:{node.lineno}")
        assert outside_calls == [], (
            f"complete() must be called only through the call helper in"
            f" app/llm — direct calls found: {outside_calls}")

        # --- the gate releases its slot on every path ------------------
        from app.llm.gate import CallGate

        gate = CallGate(max_in_flight=1, reserved_interactive=0,
                        wait_seconds=0.05)
        with pytest.raises(RuntimeError, match="caller code failed"), \
                gate.slot(Purpose.EXTRACTION):
            raise RuntimeError("caller code failed")
        assert gate.in_flight() == 0
        # and after every typed failure the process gate is empty again
        handler, counter = _counting_handler(
            lambda _n: _recorded_message(
                text='{"level": "two",', stop_reason="max_tokens"))
        _wire_helper(monkeypatch, handler)
        from app.llm.calls import gate_in_flight

        try:
            with pytest.raises((LLMTruncationError, LLMMalformedOutputError)):
                make_call(world.org_a, Purpose.COMPLEXITY_ASSESSMENT,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert gate_in_flight() == 0
        finally:
            reset_gate()

        # the wait budget is a deadline, not a per-wake timeout: a
        # notify that frees nothing must not restart the clock
        import time as _time

        from app.llm.client import LLMGateTimeoutError

        gate = CallGate(max_in_flight=1, reserved_interactive=0,
                        wait_seconds=0.2)
        holding = threading.Event()
        release = threading.Event()

        def hold_the_seat() -> None:
            with gate.slot(Purpose.EXTRACTION):
                holding.set()
                release.wait(timeout=5)

        holder = threading.Thread(target=hold_the_seat)
        holder.start()
        assert holding.wait(timeout=5)

        def churn_notifications() -> None:
            """Wake the waiter every 50 ms without freeing the seat."""
            for _ in range(18):
                with gate._seat_free:
                    gate._seat_free.notify_all()
                _time.sleep(0.05)

        churning = threading.Thread(target=churn_notifications)
        churning.start()
        started = _time.monotonic()
        try:
            with pytest.raises(LLMGateTimeoutError), gate.slot(Purpose.EXTRACTION):
                pass
            waited = _time.monotonic() - started
            assert waited < 0.35, (
                f"a 0.2s wait budget stretched to {waited:.2f}s: every"
                " wake must wait only for the time left")
        finally:
            release.set()
            holder.join(timeout=5)
            churning.join(timeout=5)
        assert gate.in_flight() == 0


def test_ac_4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log_capture: CaptureHandler,
) -> None:
    """AC-4: the prompt manifest, and a ledger of facts with no content.

    The manifest script hashes every template into a stable, sorted
    manifest, and one edit to one template changes exactly one hash.
    Every call through the helper writes one ledger row per provider
    request holding provider, model, purpose, prompt version, token
    counts, cost as an exact decimal, latency, outcome, stop reason and
    inference geography — and no column can hold a prompt, a response or
    an error message that quotes either: a sentinel prompt and a
    sentinel response are searched for in every column of every row,
    including after a failure whose SDK message quotes the prompt. A
    ledger row that cannot be written loses no answer: the call's
    validated result is still returned and a warning names the purpose
    and the organisation.
    """
    import shutil
    import subprocess
    import sys

    # --- the manifest script: stable, sorted, one edit = one hash -----
    prompts_dir = BACKEND / "app" / "llm" / "prompts"
    assert prompts_dir.is_dir(), (
        "backend/app/llm/prompts must exist and hold the fixture template")
    templates = sorted(prompts_dir.glob("*.md"))
    assert templates, "at least one template file must ship"

    script = BACKEND / "scripts" / "update_prompt_manifest.py"
    assert script.is_file(), (
        "backend/scripts/update_prompt_manifest.py must exist")

    sandbox = tmp_path / "prompts"
    shutil.copytree(prompts_dir, sandbox)
    # sandboxed runs point the script at the copy; the committed
    # manifest is never touched by a test
    completed = subprocess.run(
        [sys.executable, str(script), "--dir", str(sandbox)],
        capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stderr
    manifest = json.loads(
        (sandbox / "manifest.json").read_text(encoding="utf-8"))
    import hashlib

    entries = manifest["templates"]
    assert sorted(entries) == [path.name for path in templates]
    for path in templates:
        entry = entries[path.name]
        assert entry["sha256"] == hashlib.sha256(
            path.read_bytes()).hexdigest()
        assert entry["version"], "every entry names its version"

    # one changed character in one template is one changed hash
    before = dict(entries)
    victim = sandbox / templates[0].name
    victim.write_text(
        victim.read_text(encoding="utf-8") + " changed", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(script), "--dir", str(sandbox)],
        capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stderr
    after = json.loads(
        (sandbox / "manifest.json").read_text(encoding="utf-8"))["templates"]
    changed = sorted(
        name for name in after
        if after[name]["sha256"] != before[name]["sha256"])
    assert changed == [templates[0].name]

    # a template with no version in its filename is refused by the
    # script: the version is what a ledger row cites
    versionless = sandbox / "no_version.md"
    versionless.write_text("versionless template", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(script), "--dir", str(sandbox)],
        capture_output=True, text=True, timeout=60)
    assert completed.returncode != 0
    assert "no_version.md" in completed.stderr

    # --- the ledger row: facts only, never content --------------------
    with _llm_world(tmp_path) as world:
        from app.llm.calls import make_call, reset_gate
        from app.llm.client import LLMMalformedOutputError
        from app.llm.purposes import Purpose
        from app.models import AICall

        handler, counter = _counting_handler(
            lambda _n: _recorded_message(
                text=_LEDGER_REPLY_SENTINEL, input_tokens=2095,
                output_tokens=503, inference_geo="us"))
        _wire_helper(monkeypatch, handler)
        try:
            result = make_call(
                world.org_a, Purpose.INTERVIEW_REPLY,
                _LEDGER_PROMPT_SENTINEL, prompt_version=_PROMPT_VERSION)
            assert result.text == _LEDGER_REPLY_SENTINEL
            assert counter["count"] == 1
        finally:
            reset_gate()

        from app.core import database

        with database.SessionLocal() as session:
            rows = session.execute(
                sa_select(AICall).where(
                    AICall.organisation_id == world.org_a)
            ).scalars().all()
            assert len(rows) == 1
            row = rows[0]
            # the facts a ledger row holds
            assert row.purpose == "interview_reply"
            assert row.provider == "fake"
            assert row.model == MODEL
            assert row.prompt_version == _PROMPT_VERSION
            assert row.input_tokens == 2095
            assert row.output_tokens == 503
            import decimal

            from app.llm.pricing import cost_of

            assert row.cost == cost_of(
                MODEL, 2095, 503, inference_geo="us")
            assert isinstance(row.cost, decimal.Decimal)
            assert row.latency_ms >= 0
            assert row.outcome == "ok"
            assert row.stop_reason == "end_turn"
            assert row.inference_geo == "us"
            assert row.project_id is None

            # and nothing a column could hold as content: both
            # sentinels are searched for in every column of every row
            for candidate in session.execute(sa_select(AICall)).scalars():
                for column in AICall.__table__.columns:
                    value = getattr(candidate, column.name)
                    rendered = "" if value is None else str(value)
                    assert _LEDGER_PROMPT_SENTINEL not in rendered, (
                        f"prompt content reached {column.name}")
                    assert _LEDGER_REPLY_SENTINEL not in rendered, (
                        f"response content reached {column.name}")
        for line in log_capture.lines:
            assert _LEDGER_PROMPT_SENTINEL not in line
            assert _LEDGER_REPLY_SENTINEL not in line

        # --- a failure whose SDK message quotes the prompt ------------
        # The provider error the SDK raises carries its response body,
        # which quotes the request; the typed failure must chain it away
        # and the ledger row must still hold no content.
        def quoting_failure(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                500, request=request,
                json={"type": "error", "error": {
                    "type": "api_error",
                    "message": f"could not process {_LEDGER_PROMPT_SENTINEL}"}})

        _wire_helper(monkeypatch, quoting_failure, sdk_max_retries=0)
        from app.llm.client import LLMProviderError

        try:
            with pytest.raises(LLMProviderError):
                make_call(
                    world.org_a, Purpose.INTERVIEW_REPLY,
                    _LEDGER_PROMPT_SENTINEL, prompt_version=_PROMPT_VERSION)
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            for candidate in session.execute(sa_select(AICall)).scalars():
                for column in AICall.__table__.columns:
                    rendered = str(getattr(candidate, column.name) or "")
                    assert _LEDGER_PROMPT_SENTINEL not in rendered
                    assert _LEDGER_REPLY_SENTINEL not in rendered
        for line in log_capture.lines:
            assert _LEDGER_PROMPT_SENTINEL not in line

        # --- one row per provider request, the outcome per attempt ----
        malformed_then_good = [
            '{"level": "two", "reasons": [',
            json.dumps({"level": 3, "reasons": ["named integrations"],
                        "requirement_ids": ["req-1"]}),
        ]
        handler, counter = _counting_handler(
            lambda n: _recorded_message(text=malformed_then_good[
                min(n, len(malformed_then_good)) - 1]))
        _wire_helper(monkeypatch, handler)
        try:
            structured = make_call(
                world.org_a, Purpose.COMPLEXITY_ASSESSMENT,
                _LEDGER_PROMPT_SENTINEL, prompt_version=_PROMPT_VERSION)
            assert structured.parsed is not None
            assert counter["count"] == 2
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            outcomes = sorted(
                row.outcome for row in session.execute(
                    sa_select(AICall).where(
                        AICall.purpose == "complexity_assessment")
                ).scalars())
            assert outcomes == ["malformed_output", "ok"]

        # a malformed attempt that never recovers records no success
        handler, counter = _counting_handler(
            lambda _n: _recorded_message(text='{"level": "two",'))
        _wire_helper(monkeypatch, handler)
        try:
            with pytest.raises(LLMMalformedOutputError):
                make_call(
                    world.org_a, Purpose.COMPLEXITY_ASSESSMENT,
                    _LEDGER_PROMPT_SENTINEL, prompt_version=_PROMPT_VERSION)
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            assert [
                row.outcome for row in session.execute(
                    sa_select(AICall).where(
                        AICall.purpose == "complexity_assessment",
                        AICall.outcome == "ok")
                ).scalars()
            ].count("ok") == 1  # the recovered call alone

        # --- money is exact --------------------------------------------
        from decimal import Decimal

        from app.llm.pricing import MODEL_PRICES
        from app.llm.purposes import PURPOSE_PINS, Purpose

        assert set(MODEL_PRICES) == {"claude-opus-5-5"}
        # every pinned model has a price, so the ledger path can never
        # raise on a purpose the table holds
        assert {pin.model for pin in PURPOSE_PINS.values()} == set(MODEL_PRICES)
        # (2095 * 4 + 503 * 20) / 1e6 = 0.018440 exactly; the US-only
        # 1.1x multiplier is exact decimal arithmetic too
        assert cost_of(MODEL, 2095, 503) == Decimal("0.018440")
        assert cost_of(MODEL, 2095, 503, inference_geo="us") == (
            Decimal("0.018440") * Decimal("1.1"))
        # a sum of 10,000 costs equals 10,000 times one cost
        one = cost_of(MODEL, 2095, 503, inference_geo="us")
        assert sum((one for _ in range(10_000)), Decimal(0)) == one * 10_000

        # --- the ledger's closed lists are pinned together -------------
        # The Purpose enum, the model's CHECK lists and the migration's
        # CHECK are three hand-kept copies: a ninth purpose in the enum
        # would fail the database's CHECK on every ledger write, so the
        # model's lists are pinned to the enum here and to the live
        # catalog on the Postgres leg (test_ac_5_postgres).
        import re as value_pattern

        def _check_values(constraint_name: str,
                          expected: set[str]) -> None:
            """Assert one model CHECK holds exactly *expected*."""
            constraint = next(
                item for item in AICall.__table_args__
                if getattr(item, "name", None)
                == f"ck_ai_calls_{constraint_name}")
            quoted = value_pattern.findall(
                r"'([^']+)'", str(constraint.sqltext))
            assert set(quoted) == expected, (
                f"{constraint_name} drifted from the closed list:"
                f" {sorted(set(quoted) ^ expected)}")

        _check_values("purpose_values", {p.value for p in Purpose})
        _check_values("outcome_values", {
            "ok", "refusal", "truncated", "malformed_output",
            "spend_limit", "provider_error", "connection_error",
            "incomplete_turn",
        })

        # --- a response naming a model the table does not hold ---------
        # The request went to the pin's model and that is what is
        # billed; the ledger keeps the response's own string, and the
        # paid answer is not lost to a price lookup
        snapshot_model = "claude-opus-5-5-20260101"
        handler, counter = _counting_handler(
            lambda _n: _recorded_message(model=snapshot_model))
        _wire_helper(monkeypatch, handler)
        try:
            renamed = make_call(
                world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION)
            assert renamed.text == _RECORDED_REPLY
            assert counter["count"] == 1
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            renamed_row = session.execute(sa_select(AICall).where(
                AICall.model == snapshot_model)).scalar_one()
            assert renamed_row.cost == cost_of(
                MODEL, 2095, 503, inference_geo="us")

        # --- a geography the price table does not know ------------------
        # The reference types inference_geo as a string or null, not a
        # closed set: the row records the value as reported, the cost
        # errs high with the dearest multiplier, and a warning names it
        handler, counter = _counting_handler(
            lambda _n: _recorded_message(inference_geo="eu"))
        _wire_helper(monkeypatch, handler)
        log_capture.lines.clear()
        try:
            eu_result = make_call(
                world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION)
            assert eu_result.text == _RECORDED_REPLY
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            eu_row = session.execute(sa_select(AICall).where(
                AICall.inference_geo == "eu")).scalar_one()
            assert eu_row.cost == cost_of(
                MODEL, 2095, 503, inference_geo="us")
        assert any(
            "eu" in line and "inference_geo" in line
            for line in log_capture.lines), (
            "an unrecognised geography must be visible in a warning")

        # --- a long reported geography is cut, never lost ---------------
        # The reference types the field as a string, so a value longer
        # than the column holds is cut to the column's length before
        # the insert — a geography string must not lose a paid row, on
        # either leg
        for reported, stored in (
            ("eu-central-1", "eu-central-1"),  # fits the widened column
            ("a" * 40, "a" * 32),  # longer than the column: cut, kept
        ):
            handler, counter = _counting_handler(
                lambda _n, reported=reported: _recorded_message(
                    inference_geo=reported))
            _wire_helper(monkeypatch, handler)
            try:
                long_geo = make_call(
                    world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                    prompt_version=_PROMPT_VERSION)
                assert long_geo.text == _RECORDED_REPLY
            finally:
                reset_gate()
            with database.SessionLocal() as session:
                assert session.execute(sa_select(AICall).where(
                    AICall.inference_geo == stored)).scalar_one() is not None

        # --- a manifest that cannot be read is a typed refusal ----------
        from app.llm import calls as calls_for_manifest
        from app.llm.client import LLMConfigurationError

        handler, counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        calls_for_manifest.reset_prompt_versions()
        with monkeypatch.context() as scoped:
            scoped.setattr(
                calls_for_manifest, "_prompt_manifest_path",
                lambda: Path(tmp_path / "missing-manifest.json"))
            try:
                with pytest.raises(LLMConfigurationError, match="manifest"):
                    make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                              _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
                assert counter["count"] == 0
            finally:
                reset_gate()
        calls_for_manifest.reset_prompt_versions()
        # the real manifest loads again after the repair
        assert "probe_v1" in calls_for_manifest._prompt_versions()

        # --- a malformed attempt keeps the response's own facts ---------
        handler, counter = _counting_handler(
            lambda _n: _recorded_message(
                text='{"level": "two", "reasons": [', inference_geo="us"))
        _wire_helper(monkeypatch, handler)
        try:
            with pytest.raises(LLMMalformedOutputError):
                make_call(
                    world.org_a, Purpose.COMPLEXITY_ASSESSMENT,
                    _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            malformed_rows = session.execute(sa_select(AICall).where(
                AICall.outcome == "malformed_output")).scalars().all()
            assert malformed_rows
            for malformed_row in malformed_rows:
                assert malformed_row.inference_geo == "us"
                assert malformed_row.stop_reason == "end_turn"
                assert malformed_row.cost == cost_of(
                    MODEL, malformed_row.input_tokens,
                    malformed_row.output_tokens, inference_geo="us")

        # --- the recorded latency excludes the gate's wait ---------------
        import time as _time

        from app.llm.calls import reset_unwritten_spend
        from app.llm.gate import CallGate as _Gate

        tight_gate = _Gate(max_in_flight=1, reserved_interactive=0,
                           wait_seconds=5.0)
        from app.llm import calls as calls_module

        seated = threading.Event()
        release = threading.Event()
        original_gate = calls_module._gate

        def _hold_the_gate() -> None:
            with tight_gate.slot(Purpose.EXTRACTION):
                seated.set()
                release.wait(timeout=5)

        holder = threading.Thread(target=_hold_the_gate)
        holder.start()
        assert seated.wait(timeout=5)
        handler, counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        monkeypatch.setattr(calls_module, "_gate", lambda: tight_gate)

        def waiting_call() -> object:
            return make_call(
                world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION)

        caller = threading.Thread(target=waiting_call)
        wall_started = _time.monotonic()
        caller.start()
        # the caller queues behind the holder for a while
        _time.sleep(0.5)
        release.set()
        holder.join(timeout=5)
        caller.join(timeout=5)
        wall = _time.monotonic() - wall_started
        monkeypatch.setattr(calls_module, "_gate", original_gate)
        assert not caller.is_alive()
        with database.SessionLocal() as session:
            waited_row = session.execute(sa_select(AICall).where(
                AICall.outcome == "ok").order_by(
                AICall.created_at.desc())).scalars().first()
            assert waited_row is not None
            assert waited_row.latency_ms < (wall * 1000.0) - 300, (
                f"latency_ms {waited_row.latency_ms} must exclude the"
                f" {wall:.2f}s wall time spent waiting for a seat")
        reset_unwritten_spend()

        # --- a ledger that cannot be written loses no answer ----------
        # The insert must fail INSIDE the helper's own guarded write:
        # the session factory is wrapped so reads (the budget check)
        # pass through to the real session and the row insert raises.
        from app.llm import calls

        real_factory = calls.SessionLocal
        monkeypatch.setattr(
            calls, "SessionLocal",
            lambda: _AddRefusedSession(real_factory()))

        handler, _counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        log_capture.lines.clear()
        try:
            surviving = make_call(
                world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION)
            assert surviving.text == _RECORDED_REPLY
        finally:
            reset_gate()
        warnings_logged = [
            line for line in log_capture.lines if "ledger" in line]
        assert warnings_logged, (
            "a ledger failure must be visible: a warning naming the"
            " purpose and the organisation id")
        for line in warnings_logged:
            assert "interview_reply" in line
            assert str(world.org_a) in line
            assert _RENDERED_INPUT not in line
            assert _RECORDED_REPLY not in line

        # --- a broken ledger must not blind the budget ------------------
        # The unwritten spend stands in for the rows that were never
        # written: one call past the check is answered, every call
        # after it is refused before any request, and the refusal names
        # the spend that could not be written. When writes recover the
        # record still counts — the rows it stands for do not exist.
        from app.llm.client import LLMBudgetExhaustedError

        with database.SessionLocal() as session:
            session.execute(sa_delete(AICall).where(
                AICall.organisation_id == world.org_a))
            session.commit()
        calls.reset_unwritten_spend()
        handler, burst_counter = _counting_handler()
        _wire_helper(
            monkeypatch, handler,
            settings=_s2_settings(llm_default_monthly_token_budget=1_000))
        refused = 0
        answered = 0
        for _ in range(20):
            try:
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
                answered += 1
            except LLMBudgetExhaustedError as error:
                refused += 1
                assert "could not be written" in str(error)
        assert answered == 1, "only the first call may pass its check"
        assert refused == 19
        assert burst_counter["count"] == 1, (
            "a blinded budget must stop everything after the first call")
        # writes recover: the record still counts against an empty ledger
        monkeypatch.setattr(calls, "SessionLocal", real_factory)
        with pytest.raises(LLMBudgetExhaustedError):
            make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                      _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
        with database.SessionLocal() as session:
            remaining = session.execute(sa_select(AICall).where(
                AICall.organisation_id == world.org_a)).scalars().all()
            assert remaining == [], "no row was ever written"
        # a call whose write succeeds adds nothing to the record
        calls.reset_unwritten_spend()
        handler, _counter = _counting_handler()
        _wire_helper(
            monkeypatch, handler,
            settings=_s2_settings(llm_default_monthly_token_budget=1_000))
        recovered = make_call(
            world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
            prompt_version=_PROMPT_VERSION)
        assert recovered.text == _RECORDED_REPLY
        assert calls._unwritten_spend(
            world.org_a, calls._month_start()) == (0, Decimal(0))

        # --- a budget check that cannot read the database ---------------
        # Any driver failure becomes the typed LLMError the docstring
        # promises, chained away, with nothing sent
        class _BrokenSession:
            """A session whose every use fails, like a dropped database."""

            def __enter__(self) -> None:
                raise RuntimeError("the database is gone")

            def __exit__(self, *exc: object) -> None:
                return None

        handler, counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        monkeypatch.setattr(calls, "SessionLocal", lambda: _BrokenSession())
        from app.llm.client import LLMError as _LLMError

        with pytest.raises(_LLMError, match="budget") as broken_info:
            make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                      _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
        assert not isinstance(broken_info.value, LLMBudgetExhaustedError)
        assert counter["count"] == 0

        # --- an integrity error is a programming error, not an outage --
        # A project id from outside the organisation fails the composite
        # foreign key on every call: one ERROR line names the
        # constraint and nothing else from the statement, the paid
        # answer still returns, and the spend still counts as unwritten.
        monkeypatch.setattr(calls, "SessionLocal", real_factory)
        calls.reset_unwritten_spend()
        with database.SessionLocal() as session:
            session.execute(sa_delete(AICall).where(
                AICall.organisation_id == world.org_a))
            session.commit()
        foreign_project = uuid.uuid4()
        handler, _counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        log_capture.lines.clear()
        try:
            kept = make_call(
                world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION, project_id=foreign_project)
            assert kept.text == _RECORDED_REPLY
        finally:
            reset_gate()
        constraint_lines = [
            line for line in log_capture.lines if "constraint" in line]
        assert len(constraint_lines) == 1, constraint_lines
        assert "insert violated" in constraint_lines[0]
        assert str(foreign_project) not in constraint_lines[0]
        assert _RENDERED_INPUT not in constraint_lines[0]
        # the spend still counts, in the unwritten record
        assert calls._unwritten_spend(
            world.org_a, calls._month_start())[0] == 2_598
        calls.reset_unwritten_spend()


def test_ac_5(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """AC-5: monthly budgets before any request, and the concurrency gate.

    Each organisation is bounded by a monthly token budget and a
    monthly cost budget — its own when the column holds one, the
    settings default when it is NULL, never "unlimited" — checked
    inside the gate seat before any request is sent: when the current
    UTC calendar month's ledger total reaches either one, the call
    raises a typed error naming the budget and the transport records
    zero requests. A burst cannot spend past the budget whole, because
    the check runs inside the seat and the row commits before the seat
    frees — at most (cap - 1) in-flight calls past the budget per
    process. The month turns over in UTC, the budget is per
    organisation, and the gate caps calls in flight with a reserved
    seat for the interactive purposes, never above the cap, releasing
    its slot on every path.
    """
    import datetime as _datetime
    from decimal import Decimal

    # the slice's own surface first, so the red run fails on the
    # criterion, not on the shared rig
    from app.core.config import (
        DEFAULT_LLM_MONTHLY_COST_BUDGET,
        DEFAULT_LLM_MONTHLY_TOKEN_BUDGET,
    )
    from app.llm.calls import gate_in_flight, make_call, reset_gate
    from app.llm.client import LLMBudgetExhaustedError, LLMGateTimeoutError
    from app.llm.purposes import Purpose

    with _llm_world(tmp_path) as world:
        from app.core import database
        from app.models import AICall, Organisation

        # --- an organisation without a budget of its own is NULL -------
        # NULL is the design: the settings defaults bound such an
        # organisation. The default is not frozen into the database —
        # a new value applies as soon as the process has loaded it,
        # with no migration and no change to any row
        with database.SessionLocal() as session:
            fresh = session.execute(
                sa_select(Organisation).where(
                    Organisation.id == world.org_b)).scalar_one()
            assert fresh.monthly_token_budget is None
            assert fresh.monthly_cost_budget is None
        # the settings defaults are what a NULL-budget organisation is
        # bounded by, and they are real: refusing is a matter of the
        # ledger's sum reaching them
        assert DEFAULT_LLM_MONTHLY_TOKEN_BUDGET == 2_000_000
        assert Decimal(DEFAULT_LLM_MONTHLY_COST_BUDGET) == Decimal("25.00")

        # --- NULL budgets follow the settings, never "unlimited" -------
        _seed_call_row(world.org_b, input_tokens=1_000, output_tokens=500)
        handler, counter = _counting_handler()
        _wire_helper(
            monkeypatch, handler,
            settings=_s2_settings(llm_default_monthly_token_budget=1))
        try:
            with pytest.raises(LLMBudgetExhaustedError) as setting_info:
                make_call(world.org_b, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert "token" in str(setting_info.value)
            assert counter["count"] == 0
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            session.execute(sa_delete(AICall).where(
                AICall.organisation_id == world.org_b))
            session.commit()
        _seed_call_row(world.org_b, cost="0.010000")
        handler, counter = _counting_handler()
        _wire_helper(
            monkeypatch, handler,
            settings=_s2_settings(
                llm_default_monthly_cost_budget="0.000001"))
        try:
            with pytest.raises(LLMBudgetExhaustedError) as cost_setting_info:
                make_call(world.org_b, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert "cost" in str(cost_setting_info.value)
            assert counter["count"] == 0
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            session.execute(sa_delete(AICall).where(
                AICall.organisation_id == world.org_b))
            session.commit()

        # the helper reads the default from the settings instance on
        # every call (the patched get_settings here hands it different
        # instances): a big default passes, the call spends, a default
        # of one then refuses — a new value governs as soon as the
        # process loads it
        handler, counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        try:
            passes = make_call(world.org_b, Purpose.INTERVIEW_REPLY,
                               _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert passes.text == _RECORDED_REPLY
        finally:
            reset_gate()
        handler, counter = _counting_handler()
        _wire_helper(
            monkeypatch, handler,
            settings=_s2_settings(llm_default_monthly_token_budget=1))
        try:
            with pytest.raises(LLMBudgetExhaustedError):
                make_call(world.org_b, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert counter["count"] == 0
        finally:
            reset_gate()

        # --- an explicit budget bounds whatever the settings say ------
        _seed_call_row(world.org_b, input_tokens=1_000, output_tokens=500)
        with database.SessionLocal() as session:
            org_b = session.execute(sa_select(Organisation).where(
                Organisation.id == world.org_b)).scalar_one()
            org_b.monthly_token_budget = 10_000_000
            session.commit()
        handler, counter = _counting_handler()
        _wire_helper(
            monkeypatch, handler,
            settings=_s2_settings(llm_default_monthly_token_budget=1))
        try:
            explicit = make_call(world.org_b, Purpose.INTERVIEW_REPLY,
                                 _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert explicit.text == _RECORDED_REPLY
        finally:
            reset_gate()
        with database.SessionLocal() as session:
            org_b = session.execute(sa_select(Organisation).where(
                Organisation.id == world.org_b)).scalar_one()
            org_b.monthly_token_budget = None
            session.execute(sa_delete(AICall).where(
                AICall.organisation_id == world.org_b))
            session.commit()

        # --- the token budget stops the next call before it is sent ---
        _seed_call_row(world.org_a, input_tokens=1_000, output_tokens=500)
        with database.SessionLocal() as session:
            org = session.execute(sa_select(Organisation).where(
                Organisation.id == world.org_a)).scalar_one()
            org.monthly_token_budget = 1_500  # the seeded month total
            session.commit()

        handler, counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        try:
            with pytest.raises(LLMBudgetExhaustedError) as token_info:
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            message = str(token_info.value)
            assert "token" in message
            assert world.org_a is not None and str(world.org_a) in message
            assert _RENDERED_INPUT not in message
            assert counter["count"] == 0, (
                "an exhausted budget must stop the call before any"
                " request is sent")
            assert gate_in_flight() == 0

            # --- the cost budget is its own stop -----------------------
            with database.SessionLocal() as session:
                session.execute(
                    sa_delete(AICall).where(
                        AICall.organisation_id == world.org_a))
                session.commit()
            _seed_call_row(world.org_a, cost="3.000000")
            with database.SessionLocal() as session:
                org = session.execute(sa_select(Organisation).where(
                    Organisation.id == world.org_a)).scalar_one()
                org.monthly_token_budget = 10_000_000
                org.monthly_cost_budget = Decimal("3.000000")
                session.commit()
            with pytest.raises(LLMBudgetExhaustedError) as cost_info:
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert "cost" in str(cost_info.value)
            assert counter["count"] == 0

            # --- the month is the calendar month in UTC ----------------
            with database.SessionLocal() as session:
                session.execute(
                    sa_delete(AICall).where(
                        AICall.organisation_id == world.org_a))
                session.commit()
            month_start = _datetime.datetime.now(
                _datetime.UTC).replace(
                    day=1, hour=0, minute=0, second=0, microsecond=0)
            last_month = month_start - _datetime.timedelta(days=1)
            # last month's spend is at the budget; this month is empty
            _seed_call_row(
                world.org_a, created_at=last_month,
                input_tokens=1_000, output_tokens=500)
            with database.SessionLocal() as session:
                org = session.execute(sa_select(Organisation).where(
                    Organisation.id == world.org_a)).scalar_one()
                org.monthly_token_budget = 1_500
                org.monthly_cost_budget = Decimal("3.000000")
                session.commit()
            fresh_month = make_call(
                world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION)
            assert fresh_month.text == _RECORDED_REPLY

            # --- the budget is per organisation ------------------------
            with pytest.raises(LLMBudgetExhaustedError):
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            # organisation B's own ledger is empty and its budget is the
            # default: its call goes through
            neighbours = make_call(
                world.org_b, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION)
            assert neighbours.text == _RECORDED_REPLY
        finally:
            reset_gate()

        # --- the unwritten-spend record turns over with the month ------
        # The record is keyed by organisation and month: month one's
        # failed write refuses month one's next call, and month two —
        # ledger healthy, empty for that month — goes through. A past
        # month's entry is pruned once it is no longer the current
        # month.
        from app.llm import calls as calls_module

        with database.SessionLocal() as session:
            session.execute(sa_delete(AICall).where(
                AICall.organisation_id == world.org_a))
            org = session.execute(sa_select(Organisation).where(
                Organisation.id == world.org_a)).scalar_one()
            org.monthly_token_budget = 2_095 + 503  # exactly one call
            session.commit()

        real_factory = calls_module.SessionLocal
        calls_module.reset_unwritten_spend()
        this_month = calls_module._month_start()
        next_month = _month_after(this_month)

        # month one: the write fails, the answer survives, the record
        # holds the spend against the rest of month one
        handler, counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        with monkeypatch.context() as scoped:
            scoped.setattr(
                calls_module, "SessionLocal",
                lambda: _AddRefusedSession(real_factory()))
            month_one = make_call(
                world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                prompt_version=_PROMPT_VERSION)
            assert month_one.text == _RECORDED_REPLY
        try:
            with pytest.raises(LLMBudgetExhaustedError) as unwritten_info:
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert "could not be written" in str(unwritten_info.value)
        finally:
            reset_gate()

        # month two: the ledger is healthy and empty, and the past
        # month's entry does not count — the call goes through
        with monkeypatch.context() as scoped:
            scoped.setattr(
                calls_module, "_month_start", lambda: next_month)
            handler, month_two_counter = _counting_handler()
            _wire_helper(monkeypatch, handler)
            try:
                month_two = make_call(
                    world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                    prompt_version=_PROMPT_VERSION)
                assert month_two.text == _RECORDED_REPLY
                assert month_two_counter["count"] == 1
            finally:
                reset_gate()
        # the month-one entry was pruned by month two's check
        assert (world.org_a, this_month) not in calls_module._UNWRITTEN_SPEND

        # two failed writes in different months each count only in
        # their own month, and both are pruned by a later month's check
        calls_module.reset_unwritten_spend()
        with database.SessionLocal() as session:
            session.execute(sa_delete(AICall).where(
                AICall.organisation_id == world.org_a))
            session.commit()
        handler, _counter = _counting_handler()
        _wire_helper(monkeypatch, handler)
        with monkeypatch.context() as scoped:
            scoped.setattr(
                calls_module, "SessionLocal",
                lambda: _AddRefusedSession(real_factory()))
            make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                      _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert calls_module._unwritten_spend(
                world.org_a, this_month)[0] == 2_598
        with monkeypatch.context() as scoped:
            scoped.setattr(calls_module, "_month_start", lambda: next_month)
            with monkeypatch.context() as also_scoped:
                also_scoped.setattr(
                    calls_module, "SessionLocal",
                    lambda: _AddRefusedSession(real_factory()))
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            # month two's check sees only month two's spend: one failed
            # write of 2,598 tokens against a budget of 2,598 refuses;
            # month one's spend does not add to it — equality, not 5,196
            with pytest.raises(LLMBudgetExhaustedError) as month_two_info:
                make_call(world.org_a, Purpose.INTERVIEW_REPLY,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
            assert "2,598" in str(month_two_info.value).replace(
                ",", "") or "2598" in str(month_two_info.value)
            assert "5196" not in str(month_two_info.value)
        third_month = _month_after(next_month)
        with monkeypatch.context() as scoped:
            scoped.setattr(calls_module, "_month_start", lambda: third_month)
            handler, _counter = _counting_handler()
            _wire_helper(monkeypatch, handler)
            try:
                assert make_call(
                    world.org_a, Purpose.INTERVIEW_REPLY, _RENDERED_INPUT,
                    prompt_version=_PROMPT_VERSION).text == _RECORDED_REPLY
            finally:
                reset_gate()
        # both earlier months' entries are gone: the record is bounded
        assert (world.org_a, this_month) not in calls_module._UNWRITTEN_SPEND
        assert (world.org_a, next_month) not in calls_module._UNWRITTEN_SPEND
        calls_module.reset_unwritten_spend()

        # --- a burst cannot spend past the budget whole -----------------
        # The check runs inside the seat and the row commits before the
        # seat frees, so a burst is bounded by the seats: with a cap of
        # two and a budget of exactly one call's tokens, exactly two of
        # six concurrent calls reach the transport — the documented
        # overshoot of at most (cap - 1) — and the rest are refused
        # before any request.
        import threading
        import time as _wall_time

        with database.SessionLocal() as session:
            session.execute(sa_delete(AICall).where(
                AICall.organisation_id == world.org_a))
            session.commit()
            burst_org = session.execute(sa_select(Organisation).where(
                Organisation.id == world.org_a)).scalar_one()
            burst_org.monthly_token_budget = 2_095 + 503  # one call
            session.commit()

        burst_requests = {"count": 0}

        def slow_transport(request: httpx2.Request) -> httpx2.Response:
            burst_requests["count"] += 1
            _wall_time.sleep(0.3)
            return httpx2.Response(200, request=request,
                                   json=_recorded_message())

        _wire_helper(
            monkeypatch, slow_transport,
            settings=_s2_settings(
                llm_gate_max_in_flight=2, llm_gate_reserved_interactive=0,
                llm_gate_wait_seconds=5.0))
        outcomes: list[object] = []

        def one_burst_call() -> None:
            try:
                # PRD narrative: a batch purpose that stays plain text.
                # WO-13 S2 pinned the extraction purpose's structured
                # schema, so a text fixture template can no longer
                # answer it; this call needs a batch seat and a plain
                # answer, and prd_narrative is both by design.
                make_call(world.org_a, Purpose.PRD_NARRATIVE,
                          _RENDERED_INPUT, prompt_version=_PROMPT_VERSION)
                outcomes.append("ok")
            except LLMBudgetExhaustedError:
                outcomes.append("refused")

        threads = [threading.Thread(target=one_burst_call) for _ in range(6)]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
            assert not any(thread.is_alive() for thread in threads)
            assert outcomes.count("ok") == 2, outcomes
            assert outcomes.count("refused") == 4, outcomes
            assert burst_requests["count"] == 2, (
                "only the calls that held a seat may reach the transport")
            with database.SessionLocal() as session:
                burst_rows = session.execute(sa_select(AICall).where(
                    AICall.organisation_id == world.org_a)).scalars().all()
                assert len(burst_rows) == 2
        finally:
            reset_gate()

        # --- the gate holds under concurrency --------------------------
        import time

        from app.llm.gate import CallGate

        gate = CallGate(max_in_flight=3, reserved_interactive=1,
                        wait_seconds=1.0)
        observed = {"current": 0, "max": 0}
        lock = threading.Lock()

        def hold_then_release() -> None:
            with gate.slot(Purpose.EXTRACTION):  # a batch purpose
                with lock:
                    observed["current"] += 1
                    observed["max"] = max(observed["max"],
                                          observed["current"])
                time.sleep(0.05)
                with lock:
                    observed["current"] -= 1

        threads = [threading.Thread(target=hold_then_release)
                   for _ in range(8)]  # cap + 5
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert not any(thread.is_alive() for thread in threads)
        assert observed["max"] <= 2, (  # cap minus the reserved seat
            f"batch calls held {observed['max']} slots at once")
        assert gate.in_flight() == 0

        # with every batch seat taken, an interactive call still runs
        release = threading.Event()
        seats = [threading.Event() for _ in range(2)]

        def hold_seat(seat: threading.Event) -> None:
            with gate.slot(Purpose.EXTRACTION):
                seat.set()
                release.wait(timeout=10)

        holders = [threading.Thread(target=hold_seat, args=(seat,))
                   for seat in seats]
        for holder in holders:
            holder.start()
        for seat in seats:
            assert seat.wait(timeout=5), "both batch seats must be taken"

        # one interactive call proceeds while both batch seats are held
        def interactive() -> None:
            with gate.slot(Purpose.INTERVIEW_REPLY):
                pass

        interactive_thread = threading.Thread(target=interactive)
        interactive_thread.start()
        interactive_thread.join(timeout=5)
        assert not interactive_thread.is_alive(), (
            "an interactive call must take a reserved seat while batch"
            " calls hold every regular one")
        assert gate.in_flight() == 2
        release.set()
        for holder in holders:
            holder.join(timeout=5)
        assert gate.in_flight() == 0

        # a batch call that cannot get a seat in time fails typed: hold
        # every batch seat again, wait out the gate's wait budget
        release = threading.Event()
        blocked_seats = [threading.Event() for _ in range(2)]
        holders = [threading.Thread(target=hold_seat, args=(seat,))
                   for seat in blocked_seats]
        for holder in holders:
            holder.start()
        for seat in blocked_seats:
            assert seat.wait(timeout=5), "both batch seats must be held"
        try:
            with pytest.raises(LLMGateTimeoutError), \
                    gate.slot(Purpose.EXTRACTION):
                pass
        finally:
            release.set()
            for holder in holders:
                holder.join(timeout=5)
        assert gate.in_flight() == 0


@pytest.mark.skipif(
    not the_bootstrap.IS_POSTGRES,
    reason="the live ledger isolation proof needs the Postgres leg",
)
def test_ac_5_postgres(tmp_path: Path) -> None:
    """AC-5 live on Postgres: a client never reads the organisation ledger.

    A project member's unscoped SELECT through their own request session
    returns zero rows — the ledger is the organisation's, and a client
    never sees what the organisation spent or which models it called —
    while an organisation member reads exactly their organisation's
    rows. The module grants ``authenticated`` SELECT only: no INSERT,
    no UPDATE, no DELETE, and no project-member policy exists at all.
    """
    import uuid as _uuid

    from sqlalchemy import text as sa_text

    from app.core import database
    from app.core.rls import ai_call_policies
    from app.models import Client, Organisation, OrgMember, Project, ProjectMember

    with _llm_world(tmp_path) as world:
        # --- an organisation that predates 0005 has NULL budgets ------
        # The migration adds the columns additively: a row created
        # before it exists keeps its xmin and reads NULL for both
        # budgets, which is the state the settings defaults govern. The
        # restore in the finally keeps the shared leg at head whatever
        # fails in between.
        from alembic import command

        alembic_config = _alembic_config_for(the_bootstrap.TEST_DATABASE_URL)
        predecessor = _uuid.uuid4()
        try:
            command.downgrade(alembic_config, "0004")
            with database.SessionLocal() as session:
                session.execute(sa_text(
                    "INSERT INTO organisations"
                    " (id, name, slug, created_at, updated_at)"
                    " VALUES (:id, 'Predecessor', :slug, now(), now())"),
                    {"id": predecessor, "slug": f"pre-{predecessor.hex}"})
                session.commit()
            command.upgrade(alembic_config, "head")
            with database.SessionLocal() as session:
                aged = session.execute(sa_select(Organisation).where(
                    Organisation.id == predecessor)).scalar_one()
                assert aged.monthly_token_budget is None
                assert aged.monthly_cost_budget is None
        finally:
            command.upgrade(alembic_config, "head")
            with database.SessionLocal() as session:
                session.execute(sa_text(
                    "DELETE FROM organisations WHERE id = :id"),
                    {"id": predecessor})
                session.commit()

        org_member_user = _uuid.uuid4()
        client_user = _uuid.uuid4()
        client_id = _uuid.uuid4()
        project_id = _uuid.uuid4()
        with database.SessionLocal() as session:
            session.add(OrgMember(
                id=_uuid.uuid4(), organisation_id=world.org_a,
                user_id=org_member_user, role="viewer"))
            session.add(Client(
                id=client_id, organisation_id=world.org_a, name="Ledger CA"))
            session.flush()
            session.add(Project(
                id=project_id, organisation_id=world.org_a,
                client_id=client_id, title="Ledger Alpha one"))
            session.flush()
            session.add(ProjectMember(
                id=_uuid.uuid4(), organisation_id=world.org_a,
                project_id=project_id, user_id=client_user))
            session.commit()

        _seed_call_row(world.org_a)
        _seed_call_row(world.org_b)
        try:
            # a project member reads nothing: no policy admits them
            with database.open_request_session(client_user) as session:
                visible = session.execute(sa_text(
                    'SELECT count(*) FROM public."ai_calls"')).scalar_one()
                assert visible == 0, (
                    "a client must never read the organisation's ledger")

            # an organisation member reads exactly their organisation
            with database.open_request_session(org_member_user) as session:
                visible = session.execute(sa_text(
                    'SELECT count(*) FROM public."ai_calls"')).scalar_one()
                assert visible == 1

            # the catalog: exactly the member select policy, and
            # authenticated holds SELECT only
            with database.SessionLocal() as session:
                policies = session.execute(sa_text(
                    "SELECT policyname FROM pg_policies"
                    " WHERE tablename = 'ai_calls'")).scalars().all()
                assert policies == ["ai_calls_member_select"]
                grants = session.execute(sa_text(
                    "SELECT privilege_type FROM information_schema"
                    ".role_table_grants"
                    " WHERE table_name = 'ai_calls'"
                    " AND grantee = 'authenticated'")).scalars().all()
                assert grants == ["SELECT"]
                # the live CHECKs equal the model's closed lists, so
                # the migration's frozen copy cannot drift from either
                import re as live_value_pattern

                from app.llm.purposes import Purpose as LivePurpose
                from app.models import AICall as LiveAICall

                for name in ("purpose_values", "outcome_values"):
                    model_constraint = next(
                        item for item in LiveAICall.__table_args__
                        if getattr(item, "name", None)
                        == f"ck_ai_calls_{name}")
                    model_values = set(live_value_pattern.findall(
                        r"'([^']+)'", str(model_constraint.sqltext)))
                    live_definition = session.execute(sa_text(
                        "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
                        " WHERE conrelid = 'public.ai_calls'::regclass"
                        " AND conname = :name"),
                        {"name": f"ck_ai_calls_{name}"}).scalar_one()
                    live_values = set(live_value_pattern.findall(
                        r"'([^']+)'", live_definition))
                    assert live_values == model_values, (
                        f"the live CHECK {name} drifted from the model:"
                        f" {sorted(live_values ^ model_values)}")
                    if name == "purpose_values":
                        assert model_values == {
                            p.value for p in LivePurpose}
            assert ai_call_policies.DML_GRANTS == {"ai_calls": "SELECT"}
        finally:
            with database.SessionLocal() as session:
                session.execute(sa_text(
                    "DELETE FROM public.project_members"
                    " WHERE organisation_id = :org"), {"org": world.org_a})
                session.execute(sa_text(
                    "DELETE FROM public.projects"
                    " WHERE organisation_id = :org"), {"org": world.org_a})
                session.execute(sa_text(
                    "DELETE FROM public.clients"
                    " WHERE organisation_id = :org"), {"org": world.org_a})
                session.execute(sa_text(
                    "DELETE FROM public.org_members"
                    " WHERE organisation_id = :org"), {"org": world.org_a})
                session.commit()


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
