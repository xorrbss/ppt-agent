"""Per-stage Codex model tiers (SVG_STAGE_MODEL_TIERS): frozen at admission, one choke point."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
import uuid

import pytest
from fastapi import HTTPException

from utils import stage_model_tiers as tiers


@pytest.fixture(autouse=True)
def _knob_unset(monkeypatch):
    monkeypatch.delenv("SVG_STAGE_MODEL_TIERS", raising=False)
    # The header design plan seeds itself at random; fix it so two pins compare byte for byte.
    monkeypatch.setattr("services.svg_common_header_design_plan.secrets.token_hex", lambda n: "0" * (2 * n))


def _request():
    from models.generate_presentation_request import GeneratePresentationRequest

    return GeneratePresentationRequest(content="deck", strategy="svg")


def _pin(request=None):
    from services.svg_generation_admission import pin_svg_style

    return pin_svg_style(request or _request())


class _RecordingClient:
    """A provider client without a cloneable transport: generate() sees the request as sent."""

    def __init__(self):
        self.sent = []

    def generate(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(content="ok")


def _send(kwargs, provider_id="codex"):
    from utils.provider_idempotency import provider_generate_call

    client = _RecordingClient()
    provider_generate_call(client, provider_id=provider_id, kwargs=kwargs, idempotency_key=None)()
    return client.sent[0]


def _stage(stage):
    from services.provider_usage_instrumentation import provider_usage_scope

    return provider_usage_scope(job_id=None, operation="authored_generation", stage=stage)


LUNA = {"revision": tiers.REVISION, "provider": "codex", "stages": tiers.PROFILES["luna"]}


# --- knob grammar ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "off", "OFF", " false "])
def test_off_values_select_nothing(value):
    assert tiers.parse_stage_model_tiers(value) is None
    assert tiers.admitted_stage_model_tiers(value, provider_id="openai") is None


def test_profiles_move_the_four_cheap_stages_and_keep_vqa_on_the_deck_model():
    for name, model in (("luna", "gpt-6-luna"), ("terra", "gpt-6.1-terra")):
        stages = tiers.parse_stage_model_tiers(name)
        assert stages == {stage: {"model": model}
                          for stage in ("outline", "content_brief", "illustrate", "header")}


def test_explicit_map_with_effort():
    assert tiers.parse_stage_model_tiers(
        "outline=gpt-6-luna, content_brief=gpt-6-luna@low ,vqa=gpt-6.1-sol@medium") == {
        "outline": {"model": "gpt-6-luna"},
        "content_brief": {"model": "gpt-6-luna", "effort": "low"},
        "vqa": {"model": "gpt-6.1-sol", "effort": "medium"},
    }


@pytest.mark.parametrize(("value", "code"), [
    ("author=gpt-6-luna", "svg_stage_model_tiers_stage_fixed"),
    ("outline=gpt-6-luna,repair=gpt-6-luna", "svg_stage_model_tiers_stage_fixed"),
    ("deck_plan=gpt-6-luna", "svg_stage_model_tiers_stage_unknown"),
    ("outline=gpt-6.2-luna", "svg_stage_model_tiers_model_unsupported"),
    ("outline=gpt-6-terra", "svg_stage_model_tiers_model_unsupported"),
    ("outline=gpt-6-luna@xhigh", "svg_stage_model_tiers_effort_unsupported"),
    ("outline", "svg_stage_model_tiers_invalid"),
    ("outline=gpt-6-luna,outline=gpt-6-luna", "svg_stage_model_tiers_invalid"),
    ("mars", "svg_stage_model_tiers_invalid"),
])
def test_invalid_values_are_refused(value, code):
    with pytest.raises(ValueError, match=code):
        tiers.parse_stage_model_tiers(value)


def test_only_codex_may_tier():
    with pytest.raises(ValueError, match="svg_stage_model_tiers_requires_codex_provider"):
        tiers.admitted_stage_model_tiers("luna", provider_id="openai")
    assert tiers.admitted_stage_model_tiers("luna", provider_id="codex") == LUNA


# --- admission --------------------------------------------------------------------------------

def test_knob_off_snapshot_is_unchanged(monkeypatch):
    unset = _pin()
    monkeypatch.setenv("SVG_STAGE_MODEL_TIERS", "off")
    off = _pin()
    assert tiers.SNAPSHOT_KEY not in unset
    assert json.dumps(off, sort_keys=True) == json.dumps(unset, sort_keys=True)


def test_knob_on_freezes_the_resolved_map(monkeypatch):
    monkeypatch.setenv("LLM", "codex")
    baseline = _pin()
    monkeypatch.setenv("SVG_STAGE_MODEL_TIERS", "luna")
    snapshot = _pin()
    assert snapshot[tiers.SNAPSHOT_KEY] == LUNA
    assert snapshot["digest"] != baseline["digest"]
    assert {key: value for key, value in snapshot.items() if key not in {tiers.SNAPSHOT_KEY, "digest"}} == {
        key: value for key, value in baseline.items() if key != "digest"}
    del snapshot[tiers.SNAPSHOT_KEY], snapshot["digest"], baseline["digest"]
    assert json.dumps(snapshot, sort_keys=True) == json.dumps(baseline, sort_keys=True)


@pytest.mark.parametrize(("llm", "value", "code"), [
    ("openai", "luna", "svg_stage_model_tiers_requires_codex_provider"),
    ("codex", "author=gpt-6-luna", "svg_stage_model_tiers_stage_fixed"),
    ("codex", "outline=gpt-6.2-terra", "svg_stage_model_tiers_model_unsupported"),
])
def test_invalid_tiers_are_refused_at_admission(monkeypatch, llm, value, code):
    monkeypatch.setenv("LLM", llm)
    monkeypatch.setenv("SVG_STAGE_MODEL_TIERS", value)
    with pytest.raises(HTTPException) as refused:
        _pin()
    assert refused.value.status_code == 422 and refused.value.detail == code


def test_an_unpriced_tier_model_is_refused_when_pricing_is_active(monkeypatch):
    monkeypatch.setenv("LLM", "codex")
    monkeypatch.setenv("SVG_STAGE_MODEL_TIERS", "terra")
    monkeypatch.setenv("PUBLIC_PROVIDER_PRICING_REVISION", "test-rev")
    monkeypatch.setenv("PUBLIC_PROVIDER_PRICING_CATALOG", json.dumps({
        "schemaVersion": "public-provider-pricing-catalog/v1", "revision": "test-rev",
        "entries": [{"providerId": "codex", "modelId": "gpt-6.1-sol", "inputMicrounitsPerMillionTokens": 0,
                     "outputMicrounitsPerMillionTokens": 0, "currency": "USD"}]}))
    with pytest.raises(HTTPException) as refused:
        _pin()
    assert refused.value.detail == "svg_stage_model_tiers_unpriced"


def test_every_accepted_tier_model_is_in_the_default_codex_catalog():
    from constants.settings_registry import get_settings_by_key

    catalog = get_settings_by_key()["PUBLIC_PROVIDER_PRICING_CATALOG"]
    default = catalog["default"]
    priced = {entry["modelId"] for entry in default["entries"] if entry["providerId"] == "codex"}
    assert tiers.CODEX_TIER_MODELS <= priced


def test_a_resumed_deck_keeps_its_frozen_map_after_the_knob_changes(monkeypatch):
    monkeypatch.setenv("LLM", "codex")
    monkeypatch.setenv("SVG_STAGE_MODEL_TIERS", "luna")
    request = _request()
    admitted = _pin(request)
    monkeypatch.setenv("SVG_STAGE_MODEL_TIERS", "terra")
    # A staged or resumed request carries its frozen snapshot; the knob is never read again.
    assert _pin(request)[tiers.SNAPSHOT_KEY] == LUNA
    with tiers.bind_stage_model_tiers(admitted[tiers.SNAPSHOT_KEY]), _stage("outline"):
        assert _send({"model": "gpt-6.1-sol"})["model"] == "gpt-6-luna"


def test_a_tampered_frozen_map_is_refused(monkeypatch):
    monkeypatch.setenv("LLM", "codex")
    monkeypatch.setenv("SVG_STAGE_MODEL_TIERS", "luna")
    request = _request()
    _pin(request)
    request._svg_style_snapshot[tiers.SNAPSHOT_KEY] = {**LUNA, "stages": {"author": {"model": "gpt-6-luna"}}}
    with pytest.raises(HTTPException) as refused:
        _pin(request)
    assert refused.value.status_code == 409


# --- the choke point -----------------------------------------------------------------------

def _deck_request():
    return {"model": "gpt-6.1-sol", "messages": ["m"], "stream": False,
            "extra_body": {"reasoning": {"effort": "medium"}}}


def test_without_a_bound_map_every_request_is_sent_unchanged():
    for stage in tiers.TIERABLE_STAGES + tiers.FIXED_STAGES:
        with _stage(stage):
            assert _send(_deck_request()) == _deck_request()
    assert tiers.tiered_generate_kwargs("codex", request := _deck_request()) is request


def test_each_tiered_stage_gets_its_model_and_author_and_repair_keep_the_deck_model():
    frozen = {"revision": tiers.REVISION, "provider": "codex", "stages": tiers.parse_stage_model_tiers(
        "outline=gpt-6-luna,content_brief=gpt-5.6-luna,illustrate=gpt-5.6-terra,header=gpt-6.1-terra,"
        "vqa=gpt-6.1-sol@low")}
    expected = {"outline": "gpt-6-luna", "content_brief": "gpt-5.6-luna", "illustrate": "gpt-5.6-terra",
                "header": "gpt-6.1-terra", "vqa": "gpt-6.1-sol", "author": "gpt-6.1-sol",
                "repair": "gpt-6.1-sol"}
    with tiers.bind_stage_model_tiers(frozen):
        for stage, model in expected.items():
            with _stage(stage):
                sent = _send(_deck_request())
            assert sent["model"] == model
            assert sent["extra_body"]["reasoning"]["effort"] == ("low" if stage == "vqa" else "medium")
            assert {key: value for key, value in sent.items() if key not in {"model", "extra_body"}} == {
                "messages": ["m"], "stream": False}
        # A call outside any stage, or on another provider, is never tiered.
        assert _send(_deck_request()) == _deck_request()
        with _stage("outline"):
            assert _send(_deck_request(), provider_id="openai") == _deck_request()


def test_an_effort_only_tier_adds_a_reasoning_block_when_the_request_had_none():
    frozen = {"revision": tiers.REVISION, "provider": "codex",
              "stages": {"header": {"model": "gpt-6-luna", "effort": "low"}}}
    with tiers.bind_stage_model_tiers(frozen), _stage("header"):
        assert _send({"model": "gpt-6.1-sol"}) == {
            "model": "gpt-6-luna", "extra_body": {"reasoning": {"effort": "low"}}}


# --- receipts --------------------------------------------------------------------------------

def test_receipts_name_the_tier_model(monkeypatch):
    from services.provider_usage_instrumentation import provider_usage_scope, record_provider_call

    async def scenario():
        receipts = []

        async def receipt(value):
            receipts.append(value)

        monkeypatch.setattr(
            "services.provider_usage_receipt_service.record_provider_usage_receipt_detached", receipt)
        response = SimpleNamespace(usage=SimpleNamespace(input_tokens=10, output_tokens=2))
        with tiers.bind_stage_model_tiers(LUNA):
            for stage in ("outline", "illustrate", "vqa", "author"):
                with provider_usage_scope(job_id=uuid.uuid4(), operation="authored_generation",
                                          stage=stage, attempt_number=1):
                    await record_provider_call(provider="codex", model="gpt-6.1-sol",
                                               response=response, latency_ms=1)
        return [(value.stage, value.model) for value in receipts]

    assert asyncio.run(scenario()) == [("outline", "gpt-6-luna"), ("illustrate", "gpt-6-luna"),
                                       ("vqa", "gpt-6.1-sol"), ("author", "gpt-6.1-sol")]
