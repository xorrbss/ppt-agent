"""Exact-duplicate removal from the svg authoring request (svg-author-input-dedup/v2)."""
from __future__ import annotations

import asyncio
import copy
import json
import re
from types import SimpleNamespace

import pytest

from services.generation_core.authoring.author_input_dedup import (
    INPUT_DEDUP_RULES, INPUT_DEDUP_V2, SNAPSHOT_KEY, admission_input_dedup, dedup_design_examples,
    dedup_source_content, dedup_visual_intent, parse_input_dedup_knob, snapshot_input_dedup,
)

WHOLE_PAGE = {"version": "svg-source-whole-page/v1"}
STYLE_A = {"sizePt": 12, "bold": True, "textStart": 0, "textEnd": 6}
STYLE_B = {"sizePt": 12, "bold": False, "textStart": 6, "textEnd": 10}
GEOMETRY = {"x": 0, "y": 0, "cx": 10, "cy": 10, "source": "slide",
            "sources": {"x": "slide", "y": "slide", "cx": "slide", "cy": "slide"}, "sourceBlockId": "p0:0"}


def _text_payload():
    return copy.deepcopy({"text": "Alpha Beta",
            "paragraphs": [{"runs": ["Alpha ", "Beta"], "text": "Alpha Beta", "runStyles": [STYLE_A, STYLE_B],
                            "level": 0}],
            "runs": ["Alpha ", "Beta"], "runStyles": [STYLE_A, STYLE_B], "geometry": GEOMETRY,
            "textBody": {"anchor": "t"}})


def _single_run_payload(text="Gamma"):
    return copy.deepcopy({"text": text, "paragraphs": [{"runs": [text], "text": text, "runStyles": [STYLE_A]}],
                          "runs": [text], "runStyles": [STYLE_A]})


def _rebuild(content):
    """Every omitted copy rebuilt by the rules the model is given."""
    content = copy.deepcopy(content)

    def body(value):
        paragraphs = value.get("paragraphs")
        if not isinstance(paragraphs, list) or not paragraphs:
            return
        for paragraph in paragraphs:
            if "runs" not in paragraph:
                paragraph["runs"] = [paragraph["text"]]
        for key in ("runs", "runStyles"):
            if key not in value:
                value[key] = [item for paragraph in paragraphs for item in paragraph[key]]

    for fact in content["source_facts"]:
        body(fact["data"])
        geometry = fact["data"].get("geometry")
        if isinstance(geometry, dict):
            geometry.setdefault("sourceBlockId", fact["source_id"])
            geometry.setdefault("sources", {axis: geometry["source"] for axis in ("x", "y", "cx", "cy")})
        for row in fact["data"].get("rows") or []:
            for cell in row:
                body(cell)
    return content


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


@pytest.mark.parametrize("value", [None, "", "off", "OFF", "0", "false", "no", "none", "v1", " v1 "])
def test_knob_off_values_pin_nothing(value):
    assert parse_input_dedup_knob(value) is None


def test_knob_v2_pins_the_revision_and_typos_fail_loudly():
    assert parse_input_dedup_knob("v2") == parse_input_dedup_knob(" V2 ") == INPUT_DEDUP_V2
    for value in ("v3", "on", "2", "v2,v1"):
        with pytest.raises(ValueError, match="svg_author_input_dedup_knob_invalid"):
            parse_input_dedup_knob(value)


def test_font_binary_projection_preserves_source_data_and_frozen_identity():
    from copy import deepcopy
    from services.generation_core.authoring.author_slide_svg import svg_prompt_design
    from utils.hashing import canonical_json_digest

    binding = {
        "version": "svg-template-glyph-fallback/v1", "digest": "binding-digest",
        "template_pin": {"version_id": "frozen-version"}, "base_manifest_digest": "base-digest",
        "manifest": {"digest": "font-manifest-digest", "required_families": ["Supplement"],
                     "assets": [{"asset_id": "font-1", "family": "Supplement", "face": "Regular",
                                 "weight": 400, "digest": "font-digest", "data_base64": "AA=="}]},
    }
    expected_binding = deepcopy(binding)
    del expected_binding["manifest"]["assets"][0]["data_base64"]
    # A similarly named source field is not a font file, even under manifest/assets.
    source = {"manifest": {"assets": [{"data_base64": "required-source-content", "text": "125%"}]}}
    for version in (None, 7, 9):
        snapshot = {"digest": "frozen-style", "template_glyph_fallback": deepcopy(binding),
                    "source_evidence": deepcopy(source),
                    "nested": {"template_glyph_fallback": deepcopy(binding)}}
        if version is not None:
            snapshot["authoring_profile"] = {"id": "art-direction-v1", "version": version}
            snapshot["digest"] = canonical_json_digest(
                {key: value for key, value in snapshot.items() if key != "digest"}, allow_nan=True)
        before = deepcopy(snapshot)
        projected = svg_prompt_design(snapshot)
        assert projected["template_glyph_fallback"] == expected_binding
        assert projected["nested"]["template_glyph_fallback"] == expected_binding
        assert projected["source_evidence"] == source
        assert snapshot == before
        if version is not None:
            snapshot["template_glyph_fallback"]["manifest"]["assets"][0]["data_base64"] = "AQ=="
            with pytest.raises(ValueError, match="svg_authoring_profile_snapshot_digest_mismatch"):
                svg_prompt_design(snapshot)


def test_admission_reads_the_knob_only_for_source_restyle(monkeypatch):
    restyle = SimpleNamespace(source_mode="source_content_restyle")
    monkeypatch.delenv("SVG_AUTHOR_INPUT_DEDUP_VERSION", raising=False)
    assert admission_input_dedup(restyle) == INPUT_DEDUP_V2
    monkeypatch.setenv("SVG_AUTHOR_INPUT_DEDUP_VERSION", "off")
    assert admission_input_dedup(restyle) is None
    monkeypatch.setenv("SVG_AUTHOR_INPUT_DEDUP_VERSION", "v1")
    assert admission_input_dedup(restyle) is None
    monkeypatch.setenv("SVG_AUTHOR_INPUT_DEDUP_VERSION", "bogus")
    for mode in (None, "raster_reconstruction", "source_content_verbatim"):
        assert admission_input_dedup(SimpleNamespace(source_mode=mode)) is None
    with pytest.raises(ValueError, match="svg_author_input_dedup_knob_invalid"):
        admission_input_dedup(restyle)


def test_snapshot_pin_is_validated_and_fails_closed():
    assert snapshot_input_dedup({"source_authoring_contract": WHOLE_PAGE}) is None
    assert snapshot_input_dedup(None) is None
    assert snapshot_input_dedup({SNAPSHOT_KEY: INPUT_DEDUP_V2, "source_authoring_contract": WHOLE_PAGE}) == INPUT_DEDUP_V2
    with pytest.raises(ValueError, match="svg_author_input_dedup_unsupported"):
        snapshot_input_dedup({SNAPSHOT_KEY: "svg-author-input-dedup/v9", "source_authoring_contract": WHOLE_PAGE})
    with pytest.raises(ValueError, match="svg_author_input_dedup_scope_invalid"):
        snapshot_input_dedup({SNAPSHOT_KEY: INPUT_DEDUP_V2})


def test_source_copies_are_omitted_and_rebuild_exactly():
    content = {"source_authoring_contract": WHOLE_PAGE, "source_page_id": "p0", "source_facts": [
        {"source_id": "p0:0", "kind": "text", "element_id": "f1", "data": _text_payload()},
        {"source_id": "p0:1", "kind": "text", "element_id": "f2", "data": _single_run_payload()},
        {"source_id": "p0:2", "kind": "table", "element_id": "t1", "data": {
            "rows": [[{"sourceCellId": "c0", **_single_run_payload("Cell")}]]}},
    ]}
    original = copy.deepcopy(content)
    value, omitted = dedup_source_content(content)

    assert content == original  # the canonical value is never altered
    assert omitted == len(json.dumps(original, ensure_ascii=False).encode()) - len(
        json.dumps(value, ensure_ascii=False).encode()) > 0
    first, single, table = (fact["data"] for fact in value["source_facts"])
    assert "runs" not in first and "runStyles" not in first
    assert first["paragraphs"][0]["runs"] == ["Alpha ", "Beta"]  # two runs are not a copy of the text
    assert first["geometry"] == {"x": 0, "y": 0, "cx": 10, "cy": 10, "source": "slide"}
    assert first["text"] == "Alpha Beta" and first["paragraphs"][0]["text"] == "Alpha Beta"
    assert first["textBody"] == {"anchor": "t"}
    assert "runs" not in single["paragraphs"][0] and "runs" not in single
    cell = table["rows"][0][0]
    assert cell["sourceCellId"] == "c0" and "runs" not in cell and "runStyles" not in cell
    assert "runs" not in cell["paragraphs"][0]
    assert _canonical(_rebuild(value)) == _canonical(original)


@pytest.mark.parametrize("change", ["style_value", "int_vs_float", "bool_vs_int", "extra_run",
                                    "foreign_block_id", "mixed_sources", "partial_axes", "run_differs"])
def test_values_that_are_not_byte_identical_copies_are_kept(change):
    data = _text_payload()
    data["paragraphs"].append({"runs": ["Delta"], "text": "Delta", "runStyles": [STYLE_A]})
    data["runs"].append("Delta")
    data["runStyles"].append(STYLE_A)
    kept = {"style_value": ("runStyles", lambda d: d["runStyles"][0].update(sizePt=13)),
            "int_vs_float": ("runStyles", lambda d: d["runStyles"][0].update(sizePt=12.0)),
            "bool_vs_int": ("runStyles", lambda d: d["runStyles"][0].update(bold=1)),
            "extra_run": ("runs", lambda d: d["runs"].append("Omega")),
            "foreign_block_id": ("sourceBlockId", lambda d: d["geometry"].update(sourceBlockId="p0:9")),
            "mixed_sources": ("sources", lambda d: d["geometry"]["sources"].update(x="layout")),
            "partial_axes": ("sources", lambda d: d["geometry"]["sources"].pop("cy")),
            "run_differs": ("paragraph_runs", lambda d: d["paragraphs"][1].update(runs=["Delt", "a"]))}
    key, mutate = kept[change]
    data["runStyles"] = copy.deepcopy(data["runStyles"])
    mutate(data)
    fact = {"source_id": "p0:0", "kind": "text", "element_id": "f1", "data": data}
    value, _ = dedup_source_content({"source_facts": [fact]})
    shown = value["source_facts"][0]["data"]
    if key in ("sourceBlockId", "sources"):
        assert shown["geometry"][key] == data["geometry"][key]
    elif key == "paragraph_runs":
        assert shown["paragraphs"][1]["runs"] == ["Delt", "a"]
    else:
        assert shown[key] == data[key]


def test_unparsed_source_content_is_returned_unchanged():
    assert dedup_source_content("plain source") == ("plain source", None)
    assert dedup_source_content({"source_page_id": "p0"}) == ({"source_page_id": "p0"}, None)


def test_evidence_text_is_omitted_only_where_its_path_resolves_to_the_same_string():
    shown = {"source_facts": [{"data": {"text": "Alpha", "paragraphs": [{"text": "Alpha"}],
                                        "rows": [[{"paragraphs": [{"text": "Cell"}]}]]}}]}
    blocks = [{"source_path": "source_facts[0].data.text", "text": "Alpha", "source_kind": "text"},
              {"source_path": "source_facts[0].data.paragraphs[0].text", "text": "Alpha", "source_kind": "text"},
              {"source_path": "source_facts[0].data.rows[0][0].paragraphs[0].text", "text": "Cell"},
              {"source_path": "source_facts[0].data.runs[0]", "text": "Alpha"},
              {"source_path": "source_facts[3].data.text", "text": "Alpha"},
              {"source_path": "source_facts[0].data.text", "text": "Other"},
              {"source_path": "source_facts[0]..data.text", "text": "Alpha"},
              {"source_path": "", "text": "Alpha"}]
    intent = {"contract_version": "svg-visual-intent/v1",
              "source_evidence": {"basis": "original_source_facts", "blocks": blocks}}
    original = copy.deepcopy(intent)
    value, omitted = dedup_visual_intent(intent, shown)
    assert intent == original and omitted > 0
    assert [("text" in block) for block in value["source_evidence"]["blocks"]] == [
        False, False, False, True, True, True, True, True]
    assert value["contract_version"] == intent["contract_version"]
    assert dedup_visual_intent(intent, "plain source") == (intent, 0)
    assert dedup_visual_intent({"page_index": 1}, shown) == ({"page_index": 1}, 0)


def test_design_example_advice_copies_become_indices():
    advice = [{"basis": "a", "role": "data"}, {"basis": "b", "role": "content"}]
    examples = [{"role": "data", "digest": "d1", "image_index": 0, "use_for": [advice[1], advice[0]]},
                {"role": "content", "digest": "d2", "image_index": 1, "use_for": [{"basis": "c"}]},
                {"role": "content", "digest": "d3", "image_index": 2}]
    original = copy.deepcopy(examples)
    value, omitted = dedup_design_examples(advice, examples)
    assert examples == original and omitted > 0
    assert value[0] == {"role": "data", "digest": "d1", "image_index": 0, "use_for_advice": [1, 0]}
    assert value[1:] == original[1:]
    assert [[advice[i] for i in value[0]["use_for_advice"]]] == [original[0]["use_for"]]


# --- the author call -------------------------------------------------------------------------------

def _author_run(monkeypatch, *, pinned):
    from test_author_slide_svg_asset_offer import _stub_provider, _style
    from test_svg_source_layout import manifest_for
    from services.generation_core.authoring.author_source_svg_layout import (
        _whole_page_element_id, author_source_svg_layout,
    )

    source = manifest_for([("text", _text_payload()), ("text", _single_run_payload())])
    first, second = source.units[0].blocks
    response = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
        f'<text id="{_whole_page_element_id(first.source_block_id)}" x="40" y="80" font-family="Inter" '
        'font-size="32" fill="#111111">Alpha Beta</text>'
        f'<text id="{_whole_page_element_id(second.source_block_id)}" x="40" y="200" font-family="Inter" '
        'font-size="32" fill="#111111">Gamma</text></svg>')
    seen = {}
    _stub_provider(monkeypatch, response, seen)
    style = {**_style(), "source_authoring_contract": WHOLE_PAGE,
             **({SNAPSHOT_KEY: INPUT_DEDUP_V2} if pinned else {})}
    before = source.model_dump(mode="json", by_alias=True)
    result = asyncio.run(author_source_svg_layout(source, 0, style, source_images={}, image_slots={},
                                                  min_font_size_px=18))
    assert source.model_dump(mode="json", by_alias=True) == before
    system = "\n".join(m.content if isinstance(m.content, str) else "".join(
        getattr(part, "text", "") for part in m.content)
        for m in seen["messages"] if type(m).__name__ == "SystemMessage")
    user = "\n".join(m.content if isinstance(m.content, str) else "".join(
        getattr(part, "text", "") for part in m.content)
        for m in seen["messages"] if type(m).__name__ != "SystemMessage")
    return result, system, user


def _source_content(user):
    value, _ = json.JSONDecoder().raw_decode(user, user.index('{"role"'))
    return value["source_content"]


def test_pinned_deck_sends_the_deduplicated_source_and_its_rules(monkeypatch):
    off, off_system, off_user = _author_run(monkeypatch, pinned=False)
    on, on_system, on_user = _author_run(monkeypatch, pinned=True)

    for result in (off, on):
        assert result.receipt["validation_error"] is None
    assert on.svg_content == off.svg_content
    assert on.receipt["source_preservation"] == off.receipt["source_preservation"]
    # Unpinned: today's request and receipt, no rule, no v2 receipt entry.
    assert INPUT_DEDUP_RULES.strip() not in off_system + off_user
    assert "input_dedup_v2" not in off.receipt
    assert off.receipt["input_assembly_version"] == "svg-author-input-dedup/v1"
    assert '"sourceBlockId"' in off_user and '"sources"' in off_user
    # Pinned: the deck-stable rule rides the system block, copies are gone, nothing else is.
    assert INPUT_DEDUP_RULES.strip() in on_system
    assert on.receipt["input_assembly_version"] == INPUT_DEDUP_V2
    assert on.receipt["input_dedup_v2"]["source_copy_bytes"] > 0
    assert on.receipt["input_dedup"] == off.receipt["input_dedup"]
    assert '"sourceBlockId"' not in on_user and '"sources"' not in on_user
    assert len(on_user) < len(off_user)
    assert SNAPSHOT_KEY not in on_system + on_user
    shown_off, shown_on = _source_content(off_user), _source_content(on_user)
    assert _canonical(_rebuild(shown_on)) == _canonical(shown_off)
    # The parts of the request outside source_content are unchanged.
    pattern = re.compile(r'"source_content": \{.*?\}, "correction"', flags=re.S)
    assert pattern.sub("", on_user) == pattern.sub("", off_user)


def test_restyle_admission_pins_the_revision_by_default(monkeypatch):
    from fastapi import HTTPException
    from models.generate_presentation_request import GeneratePresentationRequest
    from services.document_canvas import document_canvas_for_orientation
    from services.generation_core.authoring.author_slide_svg import svg_prompt_design
    from services.svg_generation_admission import pin_svg_style
    from utils.hashing import canonical_json_digest

    def restyle():
        request = GeneratePresentationRequest(content="Fixture message", strategy="svg", n_slides=1,
            source_mode="source_content_restyle", language="en", common_header_mode="free",
            template="authored", authored_style="academic-edge", content_policy={},
            source_content_manifest_pin={"manifest_id": "fixture-manifest", "digest": "sha256:" + "f" * 64})
        request._document_canvas = document_canvas_for_orientation("landscape")
        return request

    monkeypatch.delenv("SVG_AUTHOR_INPUT_DEDUP_VERSION", raising=False)
    on = pin_svg_style(restyle())
    assert on[SNAPSHOT_KEY] == INPUT_DEDUP_V2
    monkeypatch.setenv("SVG_AUTHOR_INPUT_DEDUP_VERSION", "off")
    off = pin_svg_style(restyle())
    assert SNAPSHOT_KEY not in off and on["digest"] != off["digest"]
    assert {k: v for k, v in on.items() if k not in {SNAPSHOT_KEY, "digest"}} == \
        {k: v for k, v in off.items() if k != "digest"}
    assert SNAPSHOT_KEY not in svg_prompt_design(on)
    content = pin_svg_style(GeneratePresentationRequest(content="Fixture message", strategy="svg",
                                                        n_slides=1, language="en", common_header_mode="free"))
    assert SNAPSHOT_KEY not in content
    monkeypatch.setenv("SVG_AUTHOR_INPUT_DEDUP_VERSION", "v3")
    with pytest.raises(HTTPException) as invalid:
        pin_svg_style(restyle())
    assert (invalid.value.status_code, invalid.value.detail) == (422, "svg_author_input_dedup_knob_invalid")
    frozen = restyle()
    future = {**off, SNAPSHOT_KEY: "svg-author-input-dedup/v9"}
    future["digest"] = canonical_json_digest({k: v for k, v in future.items() if k != "digest"}, allow_nan=True)
    frozen._svg_style_snapshot = future
    with pytest.raises(HTTPException) as unsupported:
        pin_svg_style(frozen)
    assert (unsupported.value.status_code, unsupported.value.detail) == (409, "svg_author_input_dedup_unsupported")
