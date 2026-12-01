"""The content brief's schema retry: its cause and the log line that names it.

On the 2026-11-21 bench, 22 of 32 content briefs were written twice. The worker
logs showed why: the first reply fell one item short of a per-section minItems
floor (``key_points`` 3, or ``facts_figures`` 2 at text-heavy) because the
model packed two claims into one item, and the schema feedback loop resent the
whole brief. The floors were enforced by the schema but never stated in the
prompt. These tests pin that the prompt states the schema's own floors, and
that every structured schema failure is logged with its stage and errors but
without the model's text. Since 2026-11-22 (owner decision) the brief call
makes no validation resend at all: a reply below a floor is accepted as it is,
logged once, and stored and reused by the checkpoint like any other brief.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from llmai.shared import JSONSchemaResponse, SystemMessage, UserMessage

import utils.llm_utils as llm_utils
from utils.get_dynamic_models import content_brief_floors, get_content_brief_model
from utils.llm_calls import generate_content_brief as brief_module
from utils.schema_utils import (
    describe_schema_validation_errors,
    get_schema_validation_errors,
    prepare_schema_for_validation,
)
from utils.stage_model_tiers import provider_stage

#: Text the model wrote; it must never reach a log line.
MODEL_TEXT = "플랫폼은 위에서부터 사용자 계층으로 구성한다."


def _brief_schema(verbosity: str) -> dict:
    return prepare_schema_for_validation(
        get_content_brief_model(verbosity).model_json_schema(), strict=False
    )


def _section(points: int, facts: int) -> dict:
    return {
        "heading": "계층 구조",
        "key_points": [f"{MODEL_TEXT} {i}" for i in range(points)],
        "facts_figures": [f"{MODEL_TEXT} 사실 {i}" for i in range(facts)],
        "data_points": [],
    }


def _brief(sections: list[dict]) -> dict:
    return {"title": "제안", "overview": None, "sections": sections}


@pytest.mark.parametrize("verbosity", ["concise", "standard", "text-heavy"])
def test_the_prompt_states_the_floors_the_schema_enforces(verbosity):
    floors = content_brief_floors(verbosity)
    schema = get_content_brief_model(verbosity).model_json_schema()
    section = schema["$defs"]["BriefSectionWithFloor"]["properties"]
    assert schema["properties"]["sections"]["minItems"] == floors.sections
    assert section["key_points"]["minItems"] == floors.key_points
    assert section["facts_figures"]["minItems"] == floors.facts_figures

    system = brief_module.get_system_prompt(verbosity)
    assert (
        f"Write at least {floors.sections} sections. Every section needs at least "
        f"{floors.key_points} key_points and at least {floors.facts_figures} facts_figures."
    ) in system
    assert ("Put one claim or one fact in each list item: when an item would hold two separate "
            "claims or facts, write them as two items.") in system


def test_the_floors_keep_their_values():
    # Stating the floors must not lower them: no fewer sections, points or facts.
    assert content_brief_floors("concise") == (2, 2, 1)
    assert content_brief_floors("standard") == (3, 3, 1)
    assert content_brief_floors(None) == (3, 3, 1)
    assert content_brief_floors("text-heavy") == (4, 3, 2)


def test_the_bench_failure_is_a_per_section_item_floor():
    # The shape of the 2026-11-21 first replies: four full sections and one
    # section with two key points and one fact, at text-heavy.
    reply = _brief([_section(3, 2)] * 4 + [_section(2, 1)])
    errors = describe_schema_validation_errors(_brief_schema("text-heavy"), reply)
    assert errors == [
        "$.sections[4].facts_figures: minItems=2 (got 1 items)",
        "$.sections[4].key_points: minItems=3 (got 2 items)",
    ]
    assert not describe_schema_validation_errors(
        _brief_schema("text-heavy"), _brief([_section(3, 2)] * 5)
    )


def test_described_errors_carry_no_model_text():
    schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "maxLength": 5},
            "kind": {"enum": ["a", "b"]},
            "items": {"type": "array", "minItems": 2, "items": {"type": "string"}},
        },
        "required": ["title", "kind", "count"],
        "additionalProperties": False,
    }
    instance = {"title": MODEL_TEXT, "kind": MODEL_TEXT, "items": [MODEL_TEXT], MODEL_TEXT: 1}
    # jsonschema's own messages quote the value; the descriptions must not.
    assert any(MODEL_TEXT in error for error in get_schema_validation_errors(schema, instance))
    described = describe_schema_validation_errors(schema, instance)
    assert all(MODEL_TEXT not in error for error in described)
    assert sorted(described) == sorted([
        "$: additionalProperties (got 1 unexpected keys)",
        "$: required (missing ['count'])",
        "$.items: minItems=2 (got 1 items)",
        f"$.kind: enum (got {len(MODEL_TEXT)} chars)",
        f"$.title: maxLength=5 (got {len(MODEL_TEXT)} chars)",
    ])


def _run_structured(monkeypatch, replies: list[dict], schema: dict, *, loops: int = 4):
    sent: list[list] = []

    async def fake_call(_client, **kwargs):
        sent.append(list(kwargs["messages"]))
        return replies.pop(0)

    monkeypatch.setattr(llm_utils, "_generate_structured_content_with_transient_retries", fake_call)
    monkeypatch.setattr(llm_utils, "get_extra_body", lambda: None)

    async def run():
        with provider_stage("content_brief"):
            return await llm_utils.generate_structured_with_schema_retries(
                object(),
                "fake-model",
                messages=[SystemMessage(content="s"), UserMessage(content="u")],
                response_format=JSONSchemaResponse(name="response", json_schema=schema, strict=False),
                json_schema=schema,
                validate_schema=True,
                validate_schema_max_loop_count=loops,
            )

    return asyncio.run(run()), sent


def _validation_lines(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "utils.llm_utils" and "failed schema validation" in record.getMessage()
    ]


def test_a_schema_resend_logs_its_stage_and_errors_without_content(monkeypatch, caplog):
    schema = _brief_schema("text-heavy")
    short = _brief([_section(3, 2)] * 4 + [_section(2, 1)])
    full = _brief([_section(3, 2)] * 5)
    caplog.set_level(logging.WARNING, logger="utils.llm_utils")

    result, sent = _run_structured(monkeypatch, [short, full], schema)

    assert result == full
    assert len(sent) == 2
    lines = _validation_lines(caplog)
    assert len(lines) == 1
    line = lines[0]
    assert "stage=content_brief" in line
    assert "slot=structured.initial," in line
    assert "validation_attempt=1/" in line
    assert "resending with validation feedback" in line
    assert "$.sections[4].key_points: minItems=3 (got 2 items)" in line
    assert "$.sections[4].facts_figures: minItems=2 (got 1 items)" in line
    assert all(MODEL_TEXT not in record.getMessage() for record in caplog.records)


def test_a_first_reply_that_meets_the_floors_is_sent_once_and_logs_nothing(monkeypatch, caplog):
    schema = _brief_schema("standard")
    full = _brief([_section(3, 1)] * 3)
    caplog.set_level(logging.WARNING, logger="utils.llm_utils")

    result, sent = _run_structured(monkeypatch, [full], schema)

    assert result == full
    assert len(sent) == 1
    assert _validation_lines(caplog) == []


def test_the_final_clamp_also_logs_without_content(monkeypatch, caplog):
    schema = _brief_schema("standard")
    short = _brief([_section(2, 1)] * 3)
    caplog.set_level(logging.WARNING, logger="utils.llm_utils")

    result, sent = _run_structured(monkeypatch, [short], schema, loops=1)

    assert result == short
    assert len(sent) == 1
    lines = _validation_lines(caplog)
    assert len(lines) == 1
    assert "accepted; errors remain after final clamp" in lines[0]
    assert "errors (3)" in lines[0]
    assert all(MODEL_TEXT not in record.getMessage() for record in caplog.records)


# -- the brief call accepts its first reply (owner decision 2026-11-22) -------


def _fake_brief_provider(monkeypatch, replies: list[dict]) -> list[dict]:
    calls: list[dict] = []

    async def fake_call(_client, **kwargs):
        calls.append({"slot": kwargs["semantic_slot"], "messages": list(kwargs["messages"])})
        return replies.pop(0)

    monkeypatch.setattr(llm_utils, "_generate_structured_content_with_transient_retries", fake_call)
    monkeypatch.setattr(llm_utils, "get_extra_body", lambda: None)
    monkeypatch.setattr(brief_module, "get_client", lambda **_kwargs: object())
    monkeypatch.setattr(brief_module, "get_llm_config", lambda: None)
    monkeypatch.setattr(brief_module, "get_model", lambda: "fake-model")
    return calls


def test_the_brief_call_never_resends_on_a_schema_failure():
    assert brief_module.CONTENT_BRIEF_VALIDATION_LOOPS == 1


def test_a_below_floor_brief_is_accepted_with_one_provider_call(monkeypatch, caplog):
    short = _brief([_section(3, 2)] * 4 + [_section(2, 1)])
    full = _brief([_section(3, 2)] * 5)
    calls = _fake_brief_provider(monkeypatch, [short, full])
    caplog.set_level(logging.WARNING, logger="utils.llm_utils")

    async def run():
        with provider_stage("content_brief"):
            return await brief_module.generate_content_brief(
                "내용", "Korean", verbosity="text-heavy"
            )

    brief = asyncio.run(run())

    assert len(calls) == 1
    assert calls[0]["slot"] == "structured.initial"
    assert brief.sections[4].key_points == short["sections"][4]["key_points"]
    assert len(brief.sections[4].facts_figures) == 1
    assert "(fact)" in brief.to_prompt_context()
    lines = _validation_lines(caplog)
    assert len(lines) == 1
    assert "stage=content_brief" in lines[0]
    assert "accepted; errors remain after final clamp" in lines[0]
    assert "$.sections[4].key_points: minItems=3 (got 2 items)" in lines[0]
    assert all(MODEL_TEXT not in record.getMessage() for record in caplog.records)


def test_a_brief_that_meets_the_floors_logs_nothing(monkeypatch, caplog):
    calls = _fake_brief_provider(monkeypatch, [_brief([_section(3, 1)] * 3)])
    caplog.set_level(logging.WARNING, logger="utils.llm_utils")

    brief = asyncio.run(brief_module.generate_content_brief("내용", "Korean", verbosity="standard"))

    assert len(calls) == 1
    assert len(brief.sections) == 3
    assert _validation_lines(caplog) == []


def test_a_below_floor_brief_flows_through_the_checkpoint_and_is_reused(tmp_path, monkeypatch):
    from services.authored_content_brief_checkpoint import run_content_brief_with_checkpoint
    from services.content_brief_policy import (
        BRIEF_STATUS_APPLIED,
        BRIEF_STATUS_REUSED,
        merge_brief_context,
    )
    from tests.unit.test_content_brief_checkpoint import (
        _checkpoint_database,
        _next_attempt,
        _running_job,
    )

    short = _brief([_section(2, 1)] * 2)  # below every standard floor
    calls = _fake_brief_provider(monkeypatch, [short])
    inputs = {
        "content": "내용", "language": "Korean", "additional_context": None,
        "tone": "default", "verbosity": "standard", "instructions": None,
        "writing_policy": "ppt-writing-policy/v1",
    }

    async def scenario():
        engine, maker = await _checkpoint_database(tmp_path, monkeypatch)
        try:
            job = await _running_job(maker)
            first = await run_content_brief_with_checkpoint(
                brief_module.generate_content_brief, generation_job=job, **inputs
            )
            resumed = await run_content_brief_with_checkpoint(
                brief_module.generate_content_brief,
                generation_job=await _next_attempt(job, maker),
                **inputs,
            )
            return first, resumed
        finally:
            await engine.dispose()

    first, resumed = asyncio.run(scenario())

    assert len(calls) == 1
    assert first.status == BRIEF_STATUS_APPLIED
    assert resumed.status == BRIEF_STATUS_REUSED
    assert resumed.brief == first.brief
    assert [len(s.key_points) for s in resumed.brief.sections] == [2, 2]
    assert MODEL_TEXT in merge_brief_context("source", resumed.brief)
