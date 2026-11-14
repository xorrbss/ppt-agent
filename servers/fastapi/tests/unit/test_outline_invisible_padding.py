"""An outline slide never carries zero-width padding, and the schema never asks for it.

Regression for 2026-09-05: with a 150-character schema floor under a prompt whose
honest agenda page ran 73 characters, the outline model appended a "페이지: N"
line and 700 U+200B characters to close the string. The padding then counted as
slide content downstream.
"""

from __future__ import annotations

from models.presentation_outline_model import (
    PresentationOutlineModel,
    SlideOutlineModel,
    strip_invisible_format_chars,
)
from utils.get_dynamic_models import (
    OUTLINE_CONTENT_MIN_LENGTH,
    get_presentation_outline_model_with_n_slides,
)
from utils.llm_calls.outline_canvas_budget import CONTENT_BUDGETS_BY_VERBOSITY

_PADDED = "## 목차\n- Ⅰ. 제안사 소개\n- 페이지: 목차-1" + "​" * 700


def test_zero_width_padding_is_removed_on_parse() -> None:
    slide = SlideOutlineModel(content=_PADDED)
    assert "​" not in slide.content
    assert slide.content == "## 목차\n- Ⅰ. 제안사 소개\n- 페이지: 목차-1"


def test_every_invisible_format_character_is_stripped() -> None:
    assert strip_invisible_format_chars("a​b‌c‍d⁠e﻿") == "abcde"


def test_ordinary_text_is_untouched() -> None:
    text = "- 법인·재무·신용정보 최근 3개년\n- PM·아키텍트 12개 역할"
    assert SlideOutlineModel(content=text).content == text


def test_the_schema_floor_cannot_ask_for_padding() -> None:
    # A minimum length is the only reason a decoder pads; one character means
    # "the slide exists" and nothing more.
    assert OUTLINE_CONTENT_MIN_LENGTH == 1
    content = get_presentation_outline_model_with_n_slides(2).model_json_schema()[
        "$defs"
    ]["SlideOutlineModelWithNSlides"]["properties"]["content"]
    assert content["minLength"] == 1
    # Nor can a schema ceiling cut a slide mid-sentence (2026-11-14): the
    # per-slide budget lives in the prompt and the post-outline check.
    assert "maxLength" not in content
    for verbosity, budget in CONTENT_BUDGETS_BY_VERBOSITY.items():
        assert budget >= 400, verbosity


def test_the_dynamic_model_accepts_an_honest_short_page() -> None:
    model = get_presentation_outline_model_with_n_slides(2)
    parsed = model.model_validate(
        {"slides": [{"content": "## 목차\n- Ⅰ. 제안사 소개\n- Ⅱ. 제안개요"}, {"content": _PADDED}]}
    )
    assert isinstance(parsed, PresentationOutlineModel)
    assert all("​" not in slide.content for slide in parsed.slides)
