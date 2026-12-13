"""Offline extraction boundary tests. No authentication, external I/O or app DB."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from PIL import Image

from services.svg_templates.skill_extraction import runtime as rt
from tests.unit.test_design_skill_extraction_evidence import (
    _bind_review_pair, _review, _seal, registration,  # noqa: F401
)
from tests.unit.test_design_skill_extraction_request import _answer
from utils.datetime_utils import get_current_utc_datetime
from utils.hashing import sha256_hex
from utils.llm_config import ChatGPTClientConfig, OpenAIApiType, OpenAIPlatformClientConfig
from utils.runtime_settings import RuntimeSettings


def _settings(provider, model="gpt-6.3-astra"):
    return RuntimeSettings({
        "LLM": provider, "PUBLIC_PROVIDER_PRICING_REVISION": "offline-v1",
        "PUBLIC_PROVIDER_PRICING_CATALOG": json.dumps({
            "schemaVersion": "public-provider-pricing-catalog/v1", "revision": "offline-v1",
            "entries": [{"providerId": provider, "modelId": model,
                         "inputMicrounitsPerMillionTokens": 1_000_000,
                         "outputMicrounitsPerMillionTokens": 2_000_000}],
        }),
    })


@pytest.mark.parametrize("provider", ["openai", "codex"])
def test_sdk_request_at_stubbed_transport(monkeypatch, provider, registration):
    package, profile = registration
    request = rt.build_design_extraction_request(package=package.model_dump(mode="json", by_alias=True),
                                                review_evidence=_review(package), style_projection=profile)
    if provider == "codex":
        config = ChatGPTClientConfig(access_token="offline")
    else:
        config = OpenAIPlatformClientConfig(api_key="offline", api_type=OpenAIApiType.RESPONSES)
    client = rt.get_client(config=config)
    sent, options = [], []

    class OfflineTransport:
        def with_options(self, **kwargs):
            options.append(kwargs)
            return self

        @property
        def responses(self):
            return self

        def create(self, **kwargs):
            sent.append(kwargs)
            raise RuntimeError("offline_stop")

    client._client = OfflineTransport()
    monkeypatch.setattr(rt, "get_llm_config", lambda *_: config)
    monkeypatch.setattr(rt, "get_client", lambda **_: client)
    images = [rt.ImageContentPart(data=b"first", mime_type="image/png"),
              rt.ImageContentPart(data=b"second", mime_type="image/png")]
    call = rt._prepare_call(_settings(provider), provider, request, images, "f" * 64)
    with pytest.raises(Exception):
        call()
    assert len(sent) == 1 and all(item["max_retries"] == 0 for item in options)
    wire = sent[0]
    assert wire["model"] == "gpt-6.3-astra" and wire["reasoning"]["effort"] == "high"
    assert wire["text"]["format"]["strict"] is True
    assert wire["text"]["format"]["schema"]["properties"]["evidence_id"]["enum"]
    parts = wire["input"][0]["content"]
    assert [part["type"] for part in parts] == ["input_text", "input_image", "input_image"]
    assert parts[0]["text"] == request["prompt"]
    assert parts[1]["image_url"].endswith("Zmlyc3Q=") and parts[2]["image_url"].endswith("c2Vjb25k")
    if provider == "openai":
        assert any(o.get("extra_headers", {}).get("Idempotency-Key") == "f" * 64 for o in options)


def test_preflight_refuses_unpriced_model_or_tier_drift(monkeypatch):
    with pytest.raises(ValueError, match="unpriced"):
        rt._pricing("codex", _settings("codex", model="other"))
    settings = _settings("codex")
    monkeypatch.setattr(rt, "tiered_generate_kwargs", lambda _, kw: {**kw, "model": "other"})
    monkeypatch.setattr(rt, "get_llm_config", lambda *_: pytest.fail("must reject before obtaining client"))
    with pytest.raises(ValueError, match="model_effort_mismatch"):
        rt._prepare_call(settings, "codex", {"model": "gpt-6.3-astra", "effort": "high",
                                             "prompt": "test", "response_schema": {"type": "object"}}, [], "key")


def test_registration_dispatch_and_duplicate_fence(monkeypatch, registration):
    package, profile = registration
    owner, op = uuid4(), uuid4()
    review = _review(package)
    store = {}
    for entry in review["frames"]:
        frame = next(f for f in package.frames if f.frame_id == entry["frame_id"])
        image = BytesIO()
        Image.new("RGB", (6, 4), (frame.source_page, 0, 0)).save(image, format="PNG")
        data = image.getvalue()
        digest = sha256_hex(data)
        store[UUID(entry["source_image_ref"]["artifact_id"])] = data
        entry["source_image_ref"]["sha256"] = digest
        entry["source_image_digest"] = "sha256:" + digest
        _bind_review_pair(review, entry, frame)
    _seal(review)
    kwargs = dict(operation_id=op, session=object(), package=package.model_dump(mode="json", by_alias=True),
                  review_evidence=review, style_projection=profile)
    request = rt.build_design_extraction_request(package=kwargs["package"], review_evidence=review,
                                                style_projection=profile)
    snapshot = SimpleNamespace(provider_id="uploaded_document",
                               content_sha256=profile["provenance"]["snapshot_content_sha256"],
                               asset_bindings=[SimpleNamespace(sha256=package.source_digest)])
    payload = {"template_id": str(uuid4()), "source_snapshot_id": profile["provenance"]["snapshot_id"],
               "extract_design_skill": True, "registration_mode": "framed"}
    row = SimpleNamespace(state="running", cancel_requested_at=None, attempt_number=1, max_attempts=1,
                          attempt_token="first", fencing_token=1, request_hash="a" * 64, deadline_at=None,
                          lease_expires_at=get_current_utc_datetime() + timedelta(minutes=1),
                          retry_of_operation_id=None, contract_version=None,
                          request_payload={"generation_settings": {"svg_template_registration": payload}})
    events, reserved, calls = [], set(), []

    @asynccontextmanager
    async def detached():
        yield SimpleNamespace(commit=AsyncMock())

    async def reserve(db, *, reservation_key_hash, **_):
        if reservation_key_hash in reserved:
            raise ValueError("provider_reservation_duplicate")
        reserved.add(reservation_key_hash)
        return object()

    async def resolve(session, *, artifact_id, owner_id, tenant_id, expected_digest, **_):
        assert session is kwargs["session"] and (owner_id, tenant_id) == (owner, "scope")
        return SimpleNamespace(artifact_id=artifact_id, owner_id=owner_id, tenant_id=tenant_id,
                               created_by_operation_id=op, sha256=expected_digest, kind="image-derivative",
                               media_type="image/png")

    async def read(ref, **_):
        return store[ref.artifact_id], SimpleNamespace(covers=lambda item: item is ref)

    class Call:
        terminal_outcome = None
        receipt = {"physicalCallCount": 1, "overloadRetryCount": 0}

        def __call__(self):
            calls.append(True)
            return SimpleNamespace(content=_answer(request), usage={"input_tokens": 7, "output_tokens": 5})

    monkeypatch.setattr(rt, "resolve_runtime_settings", lambda: _settings("openai"))
    monkeypatch.setattr(rt, "principal", lambda: (owner, "scope"))
    monkeypatch.setattr(rt, "_operation", AsyncMock(return_value=row))
    monkeypatch.setattr(rt, "admit_reference_snapshot", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(rt, "get_template", AsyncMock(return_value=SimpleNamespace(draft_operation_id=op)))
    monkeypatch.setattr(rt, "async_session_maker", detached)
    monkeypatch.setattr(rt, "configured_public_artifact_service", lambda: SimpleNamespace(
        resolve_ref=resolve, read_verified_ref_bytes=read))
    monkeypatch.setattr(rt, "provider_optional_limit", lambda _: None)
    monkeypatch.setattr(rt, "provider_required_int", lambda _, default: default)
    monkeypatch.setattr(rt, "_prepare_call", lambda *_: Call())
    monkeypatch.setattr(rt, "register_durable_budget", AsyncMock(return_value=SimpleNamespace(id=uuid4())))
    monkeypatch.setattr(rt, "admit_provider_rpm_and_circuit", AsyncMock())
    monkeypatch.setattr(rt, "reserve_provider_call", reserve)
    monkeypatch.setattr(rt, "reconcile_provider_call_detached", AsyncMock())
    monkeypatch.setattr(rt, "append_workspace_operation_event", AsyncMock(
        side_effect=lambda *_, **kw: events.append(kw["payload"])))

    async def analyze():
        return await rt.extract_design_instructions(**kwargs)

    artifact_id = next(iter(store))
    original = store[artifact_id]
    store[artifact_id] = b"changed"
    with pytest.raises(ValueError, match="source_image_invalid"):
        asyncio.run(analyze())
    store[artifact_id] = original
    row.cancel_requested_at = get_current_utc_datetime()
    with pytest.raises(ValueError, match="operation_unbound"):
        asyncio.run(analyze())
    row.cancel_requested_at = None
    assert not reserved
    result = asyncio.run(analyze())
    assert result["source"] == "extracted"
    # New loop, no process-local admission memory. The workspace key still fences the call.
    with pytest.raises(ValueError, match="already_reserved"):
        asyncio.run(analyze())
    assert len(reserved) == len(calls) == 1
    assert len(events) == 2 and events[0]["request_digest"] == events[1]["request_digest"]
    assert events[1]["actual_cost_microunits"] == 17
    assert events[1]["physical_call_count"] == 1
    assert request["prompt"] not in str(events) and result["text"] not in str(events)
