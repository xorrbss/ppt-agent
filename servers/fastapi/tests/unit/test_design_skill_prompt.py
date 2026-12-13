"""Integration at the frozen template → page author boundary, without a provider."""
import json
from copy import deepcopy

import pytest

from services.generation_core.authoring.design_skill.prompt import (
    build_design_skill_prompt,
    design_skill_style_view,
)
from services.svg_design_skill_policy import SKILL_MODE, freeze_skill_policy
from services.svg_templates.design_instructions import freeze_design_instructions
from services.svg_templates.generation import SELECTION_SCHEMA
from utils.hashing import canonical_json_digest, sha256_prefixed


def _snapshot(text: str, source: str = "user") -> dict:
    selection = {
        "schema_version": SELECTION_SCHEMA,
        "style_projection": freeze_design_instructions({}, {"text": text, "source": source}),
    }
    selection["digest"] = canonical_json_digest(selection)
    snapshot = {
        "svg_template": selection,
        "canvas": {"width": 900, "height": 600},
        "tokens": {"heading_font": "12 Sans", "primary": "#103050", "wordmark": "sample-logo"},
        "reference_examples": [{"title": "sample-title"}],
        "design_pack_template": {"design_instructions": text, "icon": "sample-icon"},
        "common_guidance": ["sample-description"],
    }
    freeze_skill_policy(snapshot, SKILL_MODE)
    return snapshot


@pytest.mark.parametrize("source", ["user", "extracted"])
def test_author_receives_one_brief_and_preserves_page_bindings(source):
    brief = '강조할 관계를 "명확히" 구분한다.\n본문과 주석의 대비를 확인한다.'
    snapshot = _snapshot(brief, source)
    page = {
        "role": "content", "index": 0, "slide_count": 2,
        "instructions": "표와 원문을 유지한다.",
        "source_content": {"title": "표 1", "table": [["비율", "02.0%"]], "source_body_evidence": "user"},
        "source_images": {"i7": {"kind": "icon", "description": "사용자 아이콘", "required": True}},
        "common_header": {"body_box": {"y": 105}},
        "template_page": {
            "body_region": {"x": 50, "y": 120, "width": 800, "height": 400},
            "forbidden_regions": [{"x": 0, "y": 0, "width": 900, "height": 100}],
            "font_faces": [{"family": "12 Sans", "weight": 600}],
            "dynamic_values": {"title": "표 1"},
        },
        "required_literals": ["02.0%"],
        "correction": "텍스트 겹침을 해소한다.",
    }
    expected = deepcopy(page)
    page["template_exemplars"] = ["sample-copy"]
    page["template_style_examples"] = [{"icon": "sample-icon"}]
    page["reference_examples"] = ["sample-reference"]
    page["template_page"]["source_body_evidence"] = ["sample-caption"]
    before = deepcopy((snapshot, page))

    design = design_skill_style_view(snapshot)
    prompt = build_design_skill_prompt(style_snapshot=snapshot, page=page)

    assert (snapshot, page) == before
    assert design == {
        "canvas": snapshot["canvas"],
        "tokens": {"heading_font": "12 Sans", "primary": "#103050"},
    }
    request = json.loads(prompt.request_text)
    assert snapshot["design_skill_selection_revision"] == "svg-design-selection/v1"
    guidance = request.pop("design_guidance")
    assert set(guidance) == {
        "role", "frame", "flow", "hierarchy", "density", "image_share", "content_forms",
    }
    assert all(isinstance(guidance[key], str) and guidance[key] for key in guidance if key != "content_forms")
    assert isinstance(guidance["content_forms"], list)
    assert "02.0%" not in json.dumps(guidance)
    assert request == {**expected, "design_instructions": brief}
    assert "sample-" not in prompt.rules + prompt.request_text + json.dumps(design)
    receipt = prompt.receipt
    assert receipt["input_digest"] == receipt["selected_digest"] == sha256_prefixed(brief.encode())
    assert receipt["instructions_digest"] == snapshot["design_skill_policy"]["instructions_digest"]
    assert isinstance(receipt["reasons"], list)
    assert "강조할" not in json.dumps(receipt, ensure_ascii=False)
    assert "02.0%" not in json.dumps(receipt)
    for constraint in ("standalone SVG", "font-family", "digits", "contrast", "body_region", "slot IDs"):
        assert constraint in prompt.rules


def test_selection_is_page_local_and_receipt_distinguishes_the_frozen_input():
    common = "## 공통\n행과 열의 기준을 공유한다.\n"
    cover = "## 표지\n제목을 강조한다.\n"
    body = "## 본문\n근거와 조건을 연결한다.\n"
    brief = common + cover + body
    snapshot = _snapshot(brief)
    prompt = build_design_skill_prompt(style_snapshot=snapshot, page={"role": "content"})
    assert json.loads(prompt.request_text)["design_instructions"] == common + body
    assert prompt.receipt["input_digest"] == sha256_prefixed(brief.encode())
    assert prompt.receipt["selected_digest"] == sha256_prefixed((common + body).encode())
    assert prompt.receipt["reasons"]


def test_existing_template_instructions_do_not_activate_the_skill():
    snapshot = _snapshot("기존 템플릿의 디자인 지침")
    del snapshot["design_skill_policy"]
    assert design_skill_style_view(snapshot) is None
    assert build_design_skill_prompt(style_snapshot=snapshot, page={}) is None


def test_divergent_projection_or_second_brief_is_rejected():
    snapshot = _snapshot("밀도에 맞게 조판")
    with pytest.raises(ValueError, match="svg_design_skill_instructions_conflict"):
        build_design_skill_prompt(style_snapshot=snapshot, page={"design_instructions": "other"})
    snapshot["template_design_instructions"]["text"] = "changed"
    with pytest.raises(ValueError, match="svg_design_skill_instructions_conflict"):
        build_design_skill_prompt(style_snapshot=snapshot, page={})
