"""Offline selection against the page mapping used by the SVG author."""

import json
from copy import deepcopy
from dataclasses import FrozenInstanceError
from hashlib import sha256

import pytest

from services.generation_core.authoring.design_skill.selection import DesignSelection, select_design_instructions


def test_unscoped_text_and_fenced_examples_are_lossless_at_any_length():
    text = (
        "  규칙 전체\r\n## 표지와 본문에 공통으로 적용\r\n"
        "~~~md\r\n## [role=closing]\r\n~~~\r\n"
        + "간격과 글꼴을 유지한다.  \r\n" * 6000
        + "끝까지 보존  "
    )
    result = select_design_instructions(design_instructions=text, page={"role": "cover"})
    assert result == DesignSelection(text, "sha256:" + sha256(text.encode()).hexdigest(), ("verbatim",))
    with pytest.raises(FrozenInstanceError):
        result.instructions = "changed"


def test_whole_common_sections_and_all_matching_rules_retain_bytes_and_order():
    common = "# 원칙\r\n## 1. 공통 규칙\r\n### 표지\r\n항상 유지\r\n"
    cover = "## 표지 지침\r\n표지 전용\r\n### 예시\r\n하위 내용\r\n"
    first = "## 본문\r\n첫째  \r\n"
    other = "## 설명\r\n## [role=body] Second\r\n둘째\r\n"
    tail = "## Common rules\r\n마지막 공통 규칙"
    text = common + cover + first + other + tail
    page = {"role": "content", "index": 0, "slide_count": 1}
    result = select_design_instructions(design_instructions=text, page=page)
    assert result.instructions == common + first + other + tail
    assert "line:5:role:excluded" in result.reasons
    assert "line:9:role:matched" in result.reasons
    changed = select_design_instructions(design_instructions=text.replace("전용", "수정"), page=page)
    assert changed.instructions == result.instructions
    assert result.input_digest != changed.input_digest
    assert select_design_instructions(design_instructions=text, page={"role": "cover"}).input_digest == result.input_digest


def test_current_page_evidence_only_and_no_page_copy_in_receipt_or_text():
    text = (
        "## 비교\nA\n## 절차\nB\n## [density=dense] Fit\nC\n## 저밀도\nD\n"
        "## 차트\nE\n## 표\nF\n## 이미지\nG\n## [role=custom] Extra\nH"
    )
    page = {
        "role": "custom",
        "instructions": "Private request: ## 절차",
        "source_content": {"title": "Private text: 차트"},
        "source_images": {"slot": {"description": "Private description"}},
        "visual_intent": {
            "reading_flow": {"intent": "comparison"},
            "density": {"level": "dense"},
            "source_evidence": {"source_kinds": ["table"], "message_candidates": ["Private evidence"]},
            "neighboring_intents": [{"reading_flow": "ordered_sequence", "density": "sparse"}],
        },
    }
    before = deepcopy(page)
    result = select_design_instructions(design_instructions=text, page=page)
    assert result.instructions == "## 비교\nA\n## [density=dense] Fit\nC\n## 표\nF\n## 이미지\nG\n## [role=custom] Extra\nH"
    assert "Private" not in repr(result)
    assert page == before
    assert result == select_design_instructions(design_instructions=text, page=dict(reversed(page.items())))


@pytest.mark.parametrize("serialize", [False, True])
def test_native_fact_kinds_from_the_frozen_page(serialize):
    content = {"source_facts": [{"kind": "chart", "data": {"title": "table"}}]}
    page = {"source_content": json.dumps(content) if serialize else content, "source_images": {}}
    text = "Shared\n## [kind=table]\nA\n## Chart\nB\n## Image\nC"
    result = select_design_instructions(design_instructions=text, page=page)
    assert result.instructions == "Shared\n## Chart\nB\n"


def test_structured_table_and_empty_image_offer_are_independent_of_the_page_title():
    page = {"source_content": {"title": "Chart", "table": [["Cost"]]}, "source_images": {}}
    text = "## Table\nA\n## Chart\nB\n## Image\nC"
    result = select_design_instructions(design_instructions=text, page=page)
    assert result.instructions == "## Table\nA\n"


def test_missing_signals_preserve_ambiguous_sections_and_no_page_number_is_assumed():
    page = {"index": 0, "slide_count": 2, "source_images": {"photo": {}}, "source_content": "비교 차트"}
    text = "## Cover\nA\n## Closing\nB\n## [flow=comparison]\nC\n## 표\nD\n## 차트\nE"
    result = select_design_instructions(design_instructions=text, page=page)
    assert result.instructions == text
    assert all(reason.endswith("unknown-kept") for reason in result.reasons)


def test_no_matching_rule_does_not_substitute_irrelevant_guidance():
    text = "## [role=cover]\nA\n## [role=closing]\nB"
    result = select_design_instructions(design_instructions=text, page={"role": "content"})
    assert result.instructions == ""
    assert result.reasons == ("line:1:role:excluded", "line:3:role:excluded")
