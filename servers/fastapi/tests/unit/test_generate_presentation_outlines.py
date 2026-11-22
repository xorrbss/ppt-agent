import asyncio
import json
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models.presentation_outline_model import PresentationOutlineModel
from tests.mocks.llm import content_event
from utils.llm_calls import generate_presentation_outlines as outline_module


def _collect_async_chunks(generator) -> list[Any]:
    async def _collect():
        chunks = []
        async for chunk in generator:
            chunks.append(chunk)
        return chunks

    return asyncio.run(_collect())


def test_get_user_prompt_uses_autodetect_defaults():
    prompt = outline_module.get_user_prompt(
        content="Build quarterly strategy deck",
        n_slides=None,
        language="  ",
        additional_context=None,
        tone="professional",
        instructions=None,
    )

    assert "Number of Slides: auto-detect" in prompt
    assert "Language: auto-detect" in prompt
    assert "Tone: professional" in prompt
    assert "Context: None" in prompt
    # No count to keep: nothing about a fixed count.
    assert "is fixed at" not in prompt


def test_a_requested_slide_count_outranks_instructions_that_imply_another():
    """2026-11-21: "one slide per chapter" with 10 chapters and 9 slides was answered with a question
    about the count on every page. The requested count is stated as fixed, right after it, and the
    system prompt does not move."""
    prompt = outline_module.get_user_prompt(
        content="Source", n_slides=9, language="Korean",
        instructions="One chapter per slide; never merge or split chapters.",
    )

    clause = (
        "Number of Slides: 9\n"
        "The number of slides is fixed at 9. If the instructions or the source imply a different structure "
        "(for example one slide per chapter with more or fewer chapters than slides), the slide count wins: "
        "still return exactly 9 slides of presentation content, merging sections or splitting one across "
        "slides to fit, without mentioning it.\nLanguage: Korean\n"
    )
    assert clause in prompt
    system = outline_module.get_messages("Source", 9, "Korean", verbosity="standard")[0].content
    assert "is fixed at" not in system


@pytest.mark.parametrize("n_slides", [None, 9])
def test_every_outline_prompt_keeps_slides_addressed_to_the_audience_and_grounding_silent(n_slides):
    """2026-11-21: questions to the requester and remarks about what the source lacks were published as
    slide text. Both rules are stated once, in the system prompt, whether or not a count was requested;
    the user prompt does not repeat them."""
    system, user = (message.content for message in outline_module.get_messages(
        "Source", n_slides, "Korean", verbosity="standard",
        instructions="One chapter per slide; never merge or split chapters."))

    audience = ("Every slide speaks to the presentation's audience, never to the person who requested it: "
                "never write a question or request to the requester, a request for confirmation, a promise "
                "of what will be written later, or a remark about the request, the instructions, the source "
                "documents, the scope or the slide count. When instructions conflict, settle the conflict "
                "yourself and write the slides.\n")
    silent = ("Apply these grounding rules silently: when the material does not support an item (a figure, "
              "date, definition, method or responsibility), leave that item out. Never write on a slide that "
              "something is not stated, not given or cannot be determined, unless the source itself says it "
              "is undecided.\n")
    assert system.count(audience) == 1 and system.count(silent) == 1
    # Right after the grounding rule they apply to.
    assert f"sources you are not confident about.\n{silent}{audience}Make sure data" in system
    assert "Never answer with a question" not in user
    assert "audience" not in user


def test_the_content_brief_leaves_unsupported_items_out_and_never_addresses_the_requester():
    from utils.llm_calls import generate_content_brief as brief_module

    system = brief_module.get_system_prompt("standard")
    assert ("Leave out what the sources do not support instead of noting that it is missing, and never "
            "address the requester or comment on the request or the instructions") in system


def test_generate_ppt_outline_streams_json_chunks_and_keeps_schema_shape():
    captured_kwargs = {}

    async def is_disconnected():
        return False

    async def fake_stream_generate_events(_client, **kwargs):
        captured_kwargs.update(kwargs)
        yield content_event('{"slides": [')
        yield content_event('{"content": "## Intro\\nBullet"}')
        yield content_event("]}")

    with patch.object(outline_module, "get_model", return_value="fake-model"), patch.object(
        outline_module, "get_client", return_value=object()
    ), patch.object(outline_module, "get_llm_config", return_value={}), patch.object(
        outline_module,
        "get_generate_kwargs",
        side_effect=lambda **kwargs: kwargs,
    ), patch.object(
        outline_module, "stream_generate_events", side_effect=fake_stream_generate_events
    ):
        chunks = _collect_async_chunks(
            outline_module.generate_ppt_outline(
                content="topic",
                n_slides=1,
                language="English",
                disconnect_checker=is_disconnected,
            )
        )

    parsed = json.loads("".join(chunks))
    validated = PresentationOutlineModel.model_validate(parsed)
    assert len(validated.slides) == 1
    assert validated.slides[0].content.startswith("## Intro")
    assert captured_kwargs["disconnect_checker"] is is_disconnected
    assert captured_kwargs["inactivity_timeout_seconds"] == 120
    # 2026-09-05: the outline no longer forces low reasoning; with no
    # CODEX_REASONING_EFFORT configured the provider default applies.
    assert "extra_body" not in captured_kwargs


def test_generate_ppt_outline_buffers_and_condenses_when_the_ceiling_is_on(monkeypatch):
    """OUTLINE_DENSITY_CEILING_ENABLED buffers the stream through the ceiling seam.

    Mirrors the floor's own buffering rule: a rewrite has to replace text the
    generator already yielded, so the whole outline is emitted in one chunk
    instead of streamed incrementally, and only the ceiling step runs when the
    floor is off (no source document to expand from).
    """
    monkeypatch.setenv("OUTLINE_DENSITY_CEILING_ENABLED", "true")
    calls: list = []

    async def fake_stream_generate_events(_client, **kwargs):
        yield content_event('{"slides": [{"content": "## Intro\\nBullet"}]}')

    async def fake_apply_density_ceiling_to_text(text, **kwargs):
        calls.append((text, kwargs))
        return "condensed-output"

    with patch.object(outline_module, "get_model", return_value="fake-model"), patch.object(
        outline_module, "get_client", return_value=object()
    ), patch.object(outline_module, "get_llm_config", return_value={}), patch.object(
        outline_module,
        "get_generate_kwargs",
        side_effect=lambda **kwargs: kwargs,
    ), patch.object(
        outline_module, "stream_generate_events", side_effect=fake_stream_generate_events
    ), patch.object(
        outline_module,
        "apply_density_ceiling_to_text",
        side_effect=fake_apply_density_ceiling_to_text,
    ):
        chunks = _collect_async_chunks(
            outline_module.generate_ppt_outline(
                content="topic",
                n_slides=1,
                language="English",
                verbosity="standard",
            )
        )

    assert chunks == ["condensed-output"]
    assert len(calls) == 1
    text, kwargs = calls[0]
    assert json.loads(text) == {"slides": [{"content": "## Intro\nBullet"}]}
    assert kwargs == {
        "verbosity": "standard",
        "ceiling": 700,
        "floor": 350,
        "content_budget": 1000,
        "budget_retry_slides": [],
        "semantic_slot_suffix": "",
        "canvas": None,
        "factor": None,
    }


def test_generate_ppt_outline_returns_http_exception_chunk_on_failure():
    async def failing_stream(_client, **_kwargs):
        raise TimeoutError("provider timed out")
        yield  # pragma: no cover

    with patch.object(outline_module, "get_model", return_value="fake-model"), patch.object(
        outline_module, "get_client", return_value=object()
    ), patch.object(
        outline_module,
        "get_llm_config",
        return_value={},
    ), patch.object(
        outline_module,
        "get_generate_kwargs",
        side_effect=lambda **kwargs: kwargs,
    ), patch.object(
        outline_module,
        "stream_generate_events",
        side_effect=failing_stream,
    ), patch.object(
        outline_module,
        "handle_llm_client_exceptions",
        return_value=HTTPException(status_code=408, detail="LLM timeout"),
    ):
        chunks = _collect_async_chunks(
            outline_module.generate_ppt_outline(
                content="topic",
                n_slides=1,
                language="English",
            )
        )

    assert len(chunks) == 1
    assert isinstance(chunks[0], HTTPException)
    assert chunks[0].status_code == 408


def test_generate_ppt_outline_raises_non_http_control_failure():
    class PublicControlFailure(RuntimeError):
        code = "public_provider_pricing_unavailable"
        retryable = False

    failure = PublicControlFailure("public_provider_pricing_required")

    async def failing_stream(_client, **_kwargs):
        raise failure
        yield  # pragma: no cover

    with patch.object(outline_module, "get_model", return_value="fake-model"), patch.object(
        outline_module, "get_client", return_value=object()
    ), patch.object(
        outline_module,
        "get_llm_config",
        return_value={},
    ), patch.object(
        outline_module,
        "get_generate_kwargs",
        side_effect=lambda **kwargs: kwargs,
    ), patch.object(
        outline_module,
        "stream_generate_events",
        side_effect=failing_stream,
    ), patch.object(
        outline_module,
        "handle_llm_client_exceptions",
        return_value=failure,
    ):
        with pytest.raises(
            PublicControlFailure, match="public_provider_pricing_required"
        ):
            _collect_async_chunks(
                outline_module.generate_ppt_outline(
                    content="topic",
                    n_slides=1,
                    language="English",
                )
            )


def test_presentation_outline_model_schema_validation_rejects_invalid_ai_payload():
    invalid_payload = {"slides": [{"not_content": "missing expected key"}]}

    with pytest.raises(ValidationError):
        PresentationOutlineModel.model_validate(invalid_payload)


@pytest.mark.parametrize(
    ("verbosity", "floor", "bullets"),
    [
        ("concise", "at least about 80 words", "3 to 4 bullets"),
        ("standard", "at least about 150 words", "4 to 6 bullets"),
        (None, "at least about 150 words", "4 to 6 bullets"),
        ("text-heavy", "at least about 250 words", "5 to 7 bullets"),
    ],
)
def test_slide_text_has_a_content_floor_per_verbosity(verbosity, floor, bullets):
    """Each verbosity states a floor of concrete content, not a per-bullet cap.

    The 08-19 ceiling (at most N bullets of M characters) plus the 08-28 low
    reasoning effort collapsed the outline from ~600 to 128 characters per
    slide on the same prompt. With free composition back, the floor returns:
    every bullet carries one concrete fact, and padding is forbidden by name.
    """
    system = outline_module.get_system_prompt(verbosity)

    assert floor in system
    assert bullets in system
    assert "one concrete fact, figure, date, named example" in system
    assert "never padding or repetition to reach the length" in system
    budget_line = system.split("Each slide's body")[1].splitlines()[0]
    assert "at most" not in budget_line


def test_the_ceiling_off_by_default_prompt_is_byte_identical_to_before_the_knob():
    """OUTLINE_DENSITY_CEILING_ENABLED defaults off; the prompt must not move.

    Pins the exact wording the pre-knob prompt used, so a future edit to the
    ceiling branch cannot silently leak into the default (off) path.
    """
    system = outline_module.get_system_prompt("standard")

    assert (
        "Each slide's body is a bullet list of at least about 150 words "
        "(Korean: about 500 characters) in 4 to 6 bullets. Every bullet is a "
        "full statement that carries one concrete fact, figure, date, named "
        "example, or cause-and-effect detail, not a label or a heading. The "
        "body is those bullets and nothing else: no restatement, no "
        "adjectives for their own sake, no connective prose, and never "
        "padding or repetition to reach the length — when the material "
        "honestly has less to say, say less.\n"
    ) in system
    assert "at most" not in system
    assert "budget fits" not in system


@pytest.mark.parametrize(
    ("verbosity", "ceiling"),
    [("concise", 400), ("standard", 700), (None, 700), ("text-heavy", 1100)],
)
def test_the_ceiling_on_states_the_per_verbosity_cap_and_the_trade(
    monkeypatch, verbosity, ceiling
):
    monkeypatch.setenv("OUTLINE_DENSITY_CEILING_ENABLED", "true")

    system = outline_module.get_system_prompt(verbosity)

    assert f"and at most about {ceiling} characters" in system
    assert (
        "When the source has more to say than that budget fits, keep the "
        "load-bearing facts and drop the rest rather than compressing every "
        "bullet into a heading." in system
    )


def test_title_slide_presenter_and_date_only_when_user_provided():
    prompt = outline_module.get_system_prompt(None, True, False)
    assert "only when the user's content, instructions or source documents state it" in prompt
    assert "leave that line out entirely" in prompt
    assert "Never write a placeholder such as [Presenter Name]" in prompt
    assert "never use today's date as the presentation date" in prompt
    assert "only when the user provided them" in prompt
    # The unconditional demand for a presenter/date line is gone.
    assert "Include presenter name in first slide." not in prompt
    assert "Title slide must only contain title, presenter name, date and overview." not in prompt


def test_svg_author_rules_forbid_invented_presenter_details():
    from services.generation_core.authoring.author_slide_svg import SVG_AUTHOR_RULES

    flat = " ".join(SVG_AUTHOR_RULES.split())
    assert "only when the slide content states it" in flat
    assert "bracketed placeholder such as [Presenter Name]" in flat


def _open_objects(node, path="$"):
    """Yield every object schema a strict structured-output provider rejects."""
    if isinstance(node, dict):
        if node.get("type") == "object" and node.get("additionalProperties") is not False:
            yield path
        for key, value in node.items():
            yield from _open_objects(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _open_objects(value, f"{path}[{index}]")


@pytest.mark.parametrize("n_slides", [5, None])
def test_outline_response_schema_omits_server_chapter_and_stays_strict(n_slides):
    # 2026-11-11: the server-filled `chapter` (dict | None) leaked into the
    # response schema as an open object and Codex rejected every outline call
    # with invalid_json_schema.
    captured_kwargs = {}

    async def fake_stream_generate_events(_client, **kwargs):
        captured_kwargs.update(kwargs)
        yield content_event('{"title": "Deck", "slides": [{"content": "## Intro"}]}')

    with patch.object(outline_module, "get_model", return_value="fake-model"), patch.object(
        outline_module, "get_client", return_value=object()
    ), patch.object(outline_module, "get_llm_config", return_value={}), patch.object(
        outline_module, "get_generate_kwargs", side_effect=lambda **kwargs: kwargs
    ), patch.object(
        outline_module, "stream_generate_events", side_effect=fake_stream_generate_events
    ):
        _collect_async_chunks(
            outline_module.generate_ppt_outline(content="topic", n_slides=n_slides, language="English")
        )

    schema = captured_kwargs["response_format"].json_schema
    assert "chapter" not in json.dumps(schema)
    assert list(_open_objects(schema)) == []
    # 2026-11-14: no content cap reaches the provider (it cut slides mid-sentence).
    assert "maxLength" not in json.dumps(schema)


# ---------------------------------------------------------------------------
# The per-slide content budget (2026-11-14): stated in the prompt, checked after
# the outline, one retry naming the overage, then condensation -- never a cut.
# ---------------------------------------------------------------------------


def _slide(chars: int, title: str = "Slide") -> str:
    """Slide content of exactly ``chars`` usable characters."""
    from utils.llm_calls.outline_density import usable_chars

    content = f"## {title}\n- " + "a" * (chars - len(f"## {title} - "))
    assert usable_chars(content) == chars
    return content


_SENTENCE = "- Revenue grew 12% in the third quarter as enterprise renewals closed.\n"


def _run_budgeted_outline(monkeypatch, stream_texts, *, condense_response=None, **kwargs):
    """Drive ``generate_ppt_outline`` with fake streams and a fake condense provider.

    Returns (chunks, outline stream kwargs, condense provider kwargs, receipts).
    """
    import llmai

    from utils import llm_config, llm_provider, llm_utils
    from utils.llm_calls import outline_density_ceiling as ceiling_mod

    streams = iter(stream_texts)
    stream_calls: list[dict] = []
    condense_calls: list[dict] = []
    receipts: list[dict] = []

    async def fake_stream_generate_events(_client, **stream_kwargs):
        stream_calls.append(stream_kwargs)
        yield content_event(next(streams))

    async def fake_generate(_client, _model, **condense_kwargs):
        condense_calls.append(condense_kwargs)
        return condense_response or {"slides": []}

    monkeypatch.setattr(llmai, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(llm_config, "get_llm_config", lambda *a, **k: None)
    monkeypatch.setattr(llm_config, "enforce_llm_egress_policy", lambda *a, **k: None)
    monkeypatch.setattr(llm_provider, "get_model", lambda *a, **k: "fake-model")
    monkeypatch.setattr(llm_utils, "generate_structured_with_schema_retries", fake_generate)
    monkeypatch.setattr(ceiling_mod, "_log_receipt", lambda receipt: receipts.append(dict(receipt)))

    with patch.object(outline_module, "get_model", return_value="fake-model"), patch.object(
        outline_module, "get_client", return_value=object()
    ), patch.object(outline_module, "get_llm_config", return_value={}), patch.object(
        outline_module, "get_generate_kwargs", side_effect=lambda **kw: kw
    ), patch.object(
        outline_module, "stream_generate_events", side_effect=fake_stream_generate_events
    ):
        chunks = _collect_async_chunks(
            outline_module.generate_ppt_outline(
                content="topic", language="English", verbosity="standard", **kwargs
            )
        )
    return chunks, stream_calls, condense_calls, receipts


def test_the_prompt_states_the_content_budget_and_nothing_else_moves():
    """The budget sentence is inserted after the body budget; every other byte stays."""
    system = outline_module.get_messages("topic", 5, "English", verbosity="standard")[0].content
    statement = (
        "Hard limit: each slide's content is at most 1000 characters, its ## title "
        "line included. An outline with a slide over that limit is sent back to be "
        "rewritten, so make the material fit by dropping its least load-bearing "
        "bullets, never by stopping a bullet mid-sentence.\n"
    )
    assert statement in system
    assert system.replace(statement, "", 1) == outline_module.get_system_prompt("standard")
    anchor = "honestly has less to say, say less.\n"
    assert system.index(anchor) + len(anchor) == system.index(statement)


def test_a_within_budget_outline_is_untouched_with_no_extra_provider_call(monkeypatch):
    text = json.dumps({"slides": [{"content": _slide(400)}, {"content": _slide(1000)}]})

    chunks, stream_calls, condense_calls, receipts = _run_budgeted_outline(
        monkeypatch, [text], n_slides=2
    )

    assert chunks == [text]
    assert len(stream_calls) == 1
    assert condense_calls == []
    assert receipts[-1]["contentBudget"] == 1000
    assert receipts[-1]["overBudget"] == []
    assert receipts[-1]["budgetRetried"] is False
    assert receipts[-1]["contentDropped"] is False


def test_an_over_budget_slide_is_retried_once_naming_the_overage(monkeypatch):
    first = json.dumps({"slides": [{"content": _slide(400)}, {"content": _slide(1240)}]})
    second = json.dumps({"slides": [{"content": _slide(400)}, {"content": _slide(900)}]})

    chunks, stream_calls, condense_calls, receipts = _run_budgeted_outline(
        monkeypatch, [first, second], n_slides=2, instructions="Use formal tone."
    )

    assert chunks == [second]
    assert len(stream_calls) == 2
    assert [call["is_retry"] for call in stream_calls] == [False, True]
    assert [call["semantic_slot_suffix"] for call in stream_calls] == ["", ".outline-budget-retry"]
    first_system = stream_calls[0]["messages"][0].content
    assert "Hard limit: each slide's content is at most 1000 characters" in first_system
    retry_user = stream_calls[1]["messages"][1].content
    assert (
        "Instructions: Use formal tone.\n\nThe previous outline went over the limit of "
        "1000 characters per slide: slide 2 has 1240 characters (240 over). Return the "
        "whole outline again with every slide at most 1000 characters"
    ) in retry_user
    assert condense_calls == []
    receipt = receipts[-1]
    assert receipt["budgetRetried"] is True
    assert receipt["budgetRetrySlides"] == [{"index": 1, "chars": 1240, "over": 240}]
    assert receipt["overBudget"] == []
    assert receipt["condensedSlides"] == []
    assert receipt["contentDropped"] is False


def test_a_slide_still_over_budget_after_the_retry_is_condensed_and_recorded(monkeypatch):
    first = json.dumps({"slides": [{"content": _slide(400)}, {"content": _slide(1240)}]})
    second = json.dumps({"title": "Deck", "slides": [
        {"content": _slide(400)}, {"content": _slide(1100)}]})
    condensed = ("## Slide\n" + _SENTENCE * 6).rstrip()

    chunks, stream_calls, condense_calls, receipts = _run_budgeted_outline(
        monkeypatch,
        [first, second],
        condense_response={"slides": [{"index": 1, "content": condensed}]},
        n_slides=2,
    )

    from utils.llm_calls.outline_density import usable_chars

    assert len(stream_calls) == 2
    assert len(condense_calls) == 1
    assert condense_calls[0]["semantic_slot_prefix"] == "outline-condensation"
    assert condense_calls[0]["semantic_slot_suffix"] == ""
    # The condense prompt names the budget it holds the slide to.
    assert "exceed the 1000-character ceiling" in condense_calls[0]["messages"][1].content
    assert len(chunks) == 1
    emitted = json.loads(chunks[0])
    assert emitted["title"] == "Deck"
    assert emitted["slides"][0]["content"] == _slide(400)
    # Whole sentences from the condensation, never a cut at the budget.
    assert emitted["slides"][1]["content"] == condensed
    assert emitted["slides"][1]["content"].endswith("renewals closed.")
    receipt = receipts[-1]
    assert receipt["condensed"] is True
    assert receipt["budgetRetrySlides"] == [{"index": 1, "chars": 1240, "over": 240}]
    assert receipt["condensedSlides"] == [
        {"index": 1, "originalChars": 1100, "finalChars": usable_chars(condensed)}
    ]
    assert receipt["contentDropped"] is True
    assert receipt["overBudget"] == []


def test_a_slide_the_condensation_cannot_shorten_stays_whole_and_is_listed(monkeypatch):
    over = json.dumps({"slides": [{"content": _slide(1100)}]})

    chunks, stream_calls, condense_calls, receipts = _run_budgeted_outline(
        monkeypatch, [over, over], n_slides=1
    )

    assert chunks == [over]
    assert len(stream_calls) == 2 and len(condense_calls) == 1
    assert receipts[-1]["overBudget"] == [0]
    assert receipts[-1]["condensedSlides"] == []
    assert receipts[-1]["contentDropped"] is False


def test_the_budget_retry_of_a_page_count_retry_keeps_both_suffixes(monkeypatch):
    first = json.dumps({"slides": [{"content": _slide(1240)}]})
    second = json.dumps({"slides": [{"content": _slide(900)}]})

    _, stream_calls, _, _ = _run_budgeted_outline(
        monkeypatch, [first, second], n_slides=1, is_retry=True
    )

    assert [call["semantic_slot_suffix"] for call in stream_calls] == [
        ".outline-retry", ".outline-retry.outline-budget-retry",
    ]
    assert [call["is_retry"] for call in stream_calls] == [True, True]
