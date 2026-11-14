import json

import pytest

from utils.outline_utils import (
    OUTLINE_PARSE_FAILED,
    OUTLINE_SLIDE_COUNT_SHORT,
    OutlineResponseError,
    parse_outline_response,
)


def _answer(count: int) -> str:
    return json.dumps({"slides": [{"content": f"# Slide {i}"} for i in range(count)]})


def test_overshoot_is_trimmed_to_the_requested_count():
    outline = parse_outline_response(_answer(5), 3)
    assert [slide.content for slide in outline.slides] == ["# Slide 0", "# Slide 1", "# Slide 2"]


def test_auto_count_keeps_every_slide():
    assert len(parse_outline_response(_answer(4), None).slides) == 4


def test_undershoot_is_a_named_error_without_a_parse_cause():
    with pytest.raises(OutlineResponseError) as caught:
        parse_outline_response(_answer(2), 3)
    assert caught.value.detail == OUTLINE_SLIDE_COUNT_SHORT
    assert caught.value.cause is None


def test_unparseable_answer_keeps_the_parse_cause():
    with pytest.raises(OutlineResponseError) as caught:
        parse_outline_response("{not json", 3)
    assert caught.value.detail == OUTLINE_PARSE_FAILED
    assert caught.value.cause is not None


def test_a_short_outline_retry_names_the_exact_count():
    import json

    from utils.outline_utils import outline_count_correction
    previous = json.dumps({"slides": [{"content": "a"}] * 9})
    note = outline_count_correction("Use formal tone.", 10, previous)
    assert note.startswith("Use formal tone.\n\n")
    assert "returned 9 slides" in note and "exactly 10 slides" in note
    assert "returned 0 slides" in outline_count_correction(None, 10, "not json")


def test_an_over_budget_retry_names_each_slide_and_its_overage():
    from utils.llm_calls.outline_density import content_budget_overages
    from utils.outline_utils import outline_budget_correction

    previous = json.dumps({"slides": [
        {"content": "a" * 300}, {"content": "b" * 1240}, {"content": "c" * 1001}]})
    overages = content_budget_overages(previous, budget=1000)
    assert overages == [
        {"index": 1, "chars": 1240, "over": 240},
        {"index": 2, "chars": 1001, "over": 1},
    ]
    note = outline_budget_correction("Use formal tone.", overages, 1000)
    assert note.startswith("Use formal tone.\n\n")
    assert (
        "over the limit of 1000 characters per slide: slide 2 has 1240 characters "
        "(240 over); slide 3 has 1001 characters (1 over)." in note
    )
    assert "every slide at most 1000 characters" in note
    assert outline_budget_correction(None, overages, 1000).startswith("The previous outline")
    # An unparseable outline is not an over-budget one; a fitting one has no overages.
    assert content_budget_overages("{not json", budget=1000) is None
    assert content_budget_overages(_answer(3), budget=1000) == []
