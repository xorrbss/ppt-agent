"""Wires the canvas content budget into outline generation.

Pins docs/canvas-expansion-content-budget-spec-20260929.md (rev 3) sections
4-6: f=1 canvases (and no canvas budget at all) must produce today's exact
prompt targets; f<1 canvases must scale the prompt targets, ceiling phrase,
content budget and floor per the spec table, and add the slide-count sentence
only when the slide count is unconstrained. Rev 3: the content budget is no
longer a schema ``maxLength`` (the decoder cut slides mid-sentence at it); it
is stated in the prompt and checked after the outline, which buffers it.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime as real_datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.mocks.llm import content_event
from utils.get_dynamic_models import outline_model
from utils.llm_calls import generate_presentation_outlines as outline_module
from utils.llm_calls.outline_canvas_budget import budget_for_canvas

FIXTURE_DIR = Path(__file__).parent.parent / "fixtures" / "outline_prompt_baseline"

FLOOR_CHARS = 350

# f=1: 16:9 baseline and A4 landscape (different aspect ratio, same factor).
WIDE_16X9 = budget_for_canvas("wide-16x9", 1280, 720, 64, floor_chars=FLOOR_CHARS)
A4_LANDSCAPE = budget_for_canvas("a4-landscape", 1188, 840, 60, floor_chars=FLOOR_CHARS)
# f=0.51: the spec's worked 1:1 example.
SQUARE_1X1 = budget_for_canvas("square-1x1", 720, 720, 64, floor_chars=FLOOR_CHARS)


def _collect_async_chunks(generator) -> list[Any]:
    async def _collect():
        chunks = []
        async for chunk in generator:
            chunks.append(chunk)
        return chunks

    return asyncio.run(_collect())


class _FixedDatetime(real_datetime):
    @classmethod
    def now(cls, tz=None):
        return real_datetime(2026, 1, 1)


# ---------------------------------------------------------------------------
# Invariant 4: f=1 (and no budget at all) is byte-identical to today.
# ---------------------------------------------------------------------------


def test_system_prompt_is_byte_identical_at_f_equal_one_and_with_no_budget():
    expected = json.loads((FIXTURE_DIR / "system_prompts.json").read_text(encoding="utf-8"))
    for verbosity in (None, "concise", "standard", "text-heavy"):
        for include_title in (True, False):
            for include_toc in (False, True):
                key = f"{verbosity}|{include_title}|{include_toc}"
                baseline = expected[key]
                assert (
                    outline_module.get_system_prompt(verbosity, include_title, include_toc)
                    == baseline
                )
                for budget in (WIDE_16X9, A4_LANDSCAPE):
                    assert (
                        outline_module.get_system_prompt(
                            verbosity, include_title, include_toc, budget
                        )
                        == baseline
                    )


def test_user_prompt_is_byte_identical_at_f_equal_one_and_with_no_budget(monkeypatch):
    monkeypatch.setattr(outline_module, "datetime", _FixedDatetime)
    expected = json.loads((FIXTURE_DIR / "user_prompts.json").read_text(encoding="utf-8"))
    for n_slides in (None, 8):
        for language in (None, "English", "  "):
            key = f"{n_slides}|{language}"
            baseline = expected[key]
            kwargs = dict(
                content="Build quarterly strategy deck",
                n_slides=n_slides,
                language=language,
                additional_context=None,
                tone="professional",
                instructions=None,
            )
            assert outline_module.get_user_prompt(**kwargs) == baseline
            for budget in (WIDE_16X9, A4_LANDSCAPE):
                assert (
                    outline_module.get_user_prompt(**kwargs, canvas_budget=budget) == baseline
                )


def test_the_schema_carries_no_content_cap_and_keeps_its_other_bounds():
    """Rev 3: ``maxLength`` left the schema; floor and slide count did not."""
    baseline = json.loads(
        (FIXTURE_DIR / "schema_max_length_8.json").read_text(encoding="utf-8")
    )
    for verbosity in (None, "concise", "standard", "text-heavy"):
        key = f"{verbosity}|8"
        expected_props = baseline[key]["$defs"]["SlideOutlineModelWithNSlides"]["properties"]
        expected_min_length = expected_props["content"]["minLength"]
        schema = outline_model(8).model_json_schema()
        props = schema["$defs"]["SlideOutlineModelWithNSlides"]["properties"]
        assert "maxLength" not in props["content"]
        assert props["content"]["minLength"] == expected_min_length
        assert schema["properties"]["slides"]["minItems"] == 8
        assert schema["properties"]["slides"]["maxItems"] == 8
        expected_content = dict(expected_props["content"])
        del expected_content["maxLength"]
        assert props["content"] == expected_content


def _run_outline(budget, *, n_slides=1, stream_texts=('{"slides": [{"content": "## Intro\\nBullet"}]}',)):
    """Run ``generate_ppt_outline`` against fake streams; return (chunks, stream kwargs, condense calls)."""
    streams = iter(stream_texts)
    stream_calls: list[dict] = []
    condense_calls: list[dict] = []

    async def fake_stream_generate_events(_client, **kwargs):
        stream_calls.append(kwargs)
        yield content_event(next(streams))

    async def fake_apply_density_ceiling_to_text(text, **kwargs):
        condense_calls.append(kwargs)
        return text

    with patch.object(
        outline_module, "get_model", return_value="fake-model"
    ), patch.object(outline_module, "get_client", return_value=object()), patch.object(
        outline_module, "get_llm_config", return_value={}
    ), patch.object(
        outline_module, "get_generate_kwargs", side_effect=lambda **kwargs: kwargs
    ), patch.object(
        outline_module,
        "stream_generate_events",
        side_effect=fake_stream_generate_events,
    ), patch.object(
        outline_module,
        "apply_density_ceiling_to_text",
        side_effect=fake_apply_density_ceiling_to_text,
    ):
        chunks = _collect_async_chunks(
            outline_module.generate_ppt_outline(
                content="topic",
                n_slides=n_slides,
                language="English",
                canvas_budget=budget,
            )
        )
    return chunks, stream_calls, condense_calls


def test_a_given_slide_count_buffers_and_checks_the_budget_on_every_canvas():
    """Rev 3: the budget check can replace the outline, so it is buffered.

    Within budget, the one buffered chunk is the provider's bytes untouched
    and exactly one provider stream ran.
    """
    for budget, expected in ((None, 1000), (WIDE_16X9, 1000), (A4_LANDSCAPE, 1000), (SQUARE_1X1, 510)):
        chunks, stream_calls, condense_calls = _run_outline(budget)
        assert chunks == ['{"slides": [{"content": "## Intro\\nBullet"}]}']
        assert len(stream_calls) == 1
        assert len(condense_calls) == 1
        assert condense_calls[0]["content_budget"] == expected
        assert condense_calls[0]["budget_retry_slides"] == []


# ---------------------------------------------------------------------------
# f<1: the spec's worked 1:1 (720x720, margin 64) example.
# ---------------------------------------------------------------------------


def test_square_1x1_factor_matches_the_spec_worked_example():
    assert SQUARE_1X1.factor == Decimal("0.51")
    assert SQUARE_1X1.floor == 179
    assert SQUARE_1X1.ceiling["standard"] == 357
    assert SQUARE_1X1.content_budget["standard"] == 510


def test_square_1x1_standard_system_prompt_states_the_scaled_budget():
    system = outline_module.get_system_prompt("standard", True, False, SQUARE_1X1)
    assert "about 77 words (Korean: about 255 characters) in 2 to 3 bullets" in system
    assert "at most about 357 characters" in system


def test_square_1x1_budget_is_510_in_the_prompt_with_and_without_n_slides():
    for n_slides in (8, None):
        system = outline_module.get_messages(
            "topic", n_slides, "English", verbosity="standard", canvas_budget=SQUARE_1X1
        )[0].content
        assert "Hard limit: each slide's content is at most 510 characters" in system
        model = outline_model(n_slides)
        schema = model.model_json_schema()
        props = schema["$defs"]["SlideOutlineModelWithNSlides"]["properties"]
        assert "maxLength" not in props["content"]
        if n_slides is None:
            assert "minItems" not in schema["properties"]["slides"]
            assert "maxItems" not in schema["properties"]["slides"]
        else:
            assert schema["properties"]["slides"]["minItems"] == 8
            assert schema["properties"]["slides"]["maxItems"] == 8


def test_square_1x1_user_prompt_adds_the_slide_count_sentence_only_when_n_slides_is_none():
    with_none = outline_module.get_user_prompt(
        content="topic", n_slides=None, language="English", canvas_budget=SQUARE_1X1
    )
    assert (
        "Choose the slide count so that each slide fits its budget; prefer "
        "more slides over denser slides." in with_none
    )

    with_n_slides = outline_module.get_user_prompt(
        content="topic", n_slides=8, language="English", canvas_budget=SQUARE_1X1
    )
    assert "Choose the slide count" not in with_n_slides

    no_budget = outline_module.get_user_prompt(
        content="topic", n_slides=None, language="English"
    )
    assert "Choose the slide count" not in no_budget

    f_equal_one = outline_module.get_user_prompt(
        content="topic", n_slides=None, language="English", canvas_budget=WIDE_16X9
    )
    assert "Choose the slide count" not in f_equal_one


def test_generate_ppt_outline_passes_the_scaled_floor_to_the_floor_step():
    """floor=179 (the 1:1 scaled floor), not 350, reaches the floor step."""

    calls: list = []

    async def fake_stream_generate_events(_client, **kwargs):
        yield content_event('{"slides": [{"content": "## Intro\\nBullet"}]}')

    async def fake_apply_density_floor_to_text(text, **kwargs):
        calls.append(kwargs)
        return text

    with patch.object(outline_module, "get_model", return_value="fake-model"), patch.object(
        outline_module, "get_client", return_value=object()
    ), patch.object(outline_module, "get_llm_config", return_value={}), patch.object(
        outline_module, "get_generate_kwargs", side_effect=lambda **kwargs: kwargs
    ), patch.object(
        outline_module, "stream_generate_events", side_effect=fake_stream_generate_events
    ), patch.object(
        outline_module,
        "apply_density_floor_to_text",
        side_effect=fake_apply_density_floor_to_text,
    ):
        _collect_async_chunks(
            outline_module.generate_ppt_outline(
                content="topic",
                n_slides=1,
                language="English",
                additional_context="a source document",
                canvas_budget=SQUARE_1X1,
            )
        )

    assert len(calls) == 1
    assert calls[0]["floor"] == 179


def test_generate_ppt_outline_knob_ceiling_still_needs_the_flag_even_when_the_canvas_scales(
    monkeypatch,
):
    """Invariant: the canvas scales the ceiling NUMBER, not the knob mechanism.

    Rev 3: the content budget is enforced without a flag, so the condensation
    step runs, but with the knob ceiling off (0) and only the scaled budget.
    """
    monkeypatch.delenv("OUTLINE_DENSITY_CEILING_ENABLED", raising=False)

    chunks, stream_calls, condense_calls = _run_outline(SQUARE_1X1)

    assert chunks == ['{"slides": [{"content": "## Intro\\nBullet"}]}']
    assert len(stream_calls) == 1
    assert condense_calls == [
        {
            "verbosity": None,
            "ceiling": 0,
            "floor": 179,
            "content_budget": 510,
            "budget_retry_slides": [],
            "semantic_slot_suffix": "",
            "canvas": "square-1x1",
            "factor": 0.51,
        }
    ]


def test_an_unconstrained_slide_count_at_f_equal_one_has_no_budget_and_still_streams():
    """No budget applies where no schema cap applied: bytes and streaming unchanged."""

    chunks_in = ('{"slides": [', '{"content": "## Intro"}', "]}")

    async def fake_stream_generate_events(_client, **kwargs):
        for chunk in chunks_in:
            yield content_event(chunk)

    for budget in (None, WIDE_16X9):
        system = outline_module.get_messages(
            "topic", None, "English", verbosity="standard", canvas_budget=budget
        )[0].content
        assert system == outline_module.get_system_prompt("standard")
        assert "Hard limit" not in system
        with patch.object(
            outline_module, "get_model", return_value="fake-model"
        ), patch.object(outline_module, "get_client", return_value=object()), patch.object(
            outline_module, "get_llm_config", return_value={}
        ), patch.object(
            outline_module, "get_generate_kwargs", side_effect=lambda **kwargs: kwargs
        ), patch.object(
            outline_module, "stream_generate_events", side_effect=fake_stream_generate_events
        ), patch.object(outline_module, "log_outline_density") as fake_log:
            chunks = _collect_async_chunks(
                outline_module.generate_ppt_outline(
                    content="topic", n_slides=None, language="English", canvas_budget=budget
                )
            )
        assert chunks == list(chunks_in)
        assert fake_log.call_count == 1


def test_receipt_carries_canvas_and_factor():
    from utils.llm_calls.outline_density import (
        RECEIPT_SCHEMA_VERSION,
        outline_density_receipt,
    )

    outline = type("Outline", (), {"slides": []})()
    receipt = outline_density_receipt(outline, canvas="square-1x1", factor=0.51)
    assert receipt["schemaVersion"] == RECEIPT_SCHEMA_VERSION == "outline-density/v3"
    assert receipt["canvas"] == "square-1x1"
    assert receipt["factor"] == 0.51
    # v3 adds the content budget keys; no budget reads as 0 and empty.
    assert receipt["contentBudget"] == 0
    assert receipt["overBudget"] == []
    assert receipt["budgetRetried"] is False
    assert receipt["budgetRetrySlides"] == []
    assert receipt["condensedSlides"] == []
    assert receipt["contentDropped"] is False

    default_receipt = outline_density_receipt(outline)
    assert default_receipt["canvas"] is None
    assert default_receipt["factor"] is None
