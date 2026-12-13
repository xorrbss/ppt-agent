import json
from pathlib import Path

import pytest

from services.generation_core.authoring.skill_evidence import summarize_source_evidence
from services.svg_source_layout import compose_source_common_header
from test_svg_source_layout import assemble, manifest_for
from test_svg_source_pages_memo import _table_manifest, _table_pages


def test_occurrences_survive_fragmentation_and_repeated_assets_without_leaking_content():
    image = {"assetId": "asset", "contentDigest": "sha256:image", "crop": {"left": 0}}
    manifest = manifest_for([("text", {"text": "Private 10%\nPrivate 10%"}), ("image", image), ("image", image)])
    slots = {"p0:1": "source-slot-one", "p0:2": "source-slot-two"}
    result = assemble(manifest, source_images={s: {"required": True} for s in slots.values()}, image_slots=slots)
    payload = {"svg_content": result.svg_content, "source_preservation": result.receipt}
    summary = summarize_source_evidence(manifest, [payload])
    assert summary["receipt_verified"]
    assert summary["expected"] == summary["verified"] == {"text": 1, "image": 2}
    assert "Private" not in json.dumps(summary)
    assert result.receipt["rendering_verified"] is False

    changed = dict(payload, svg_content=result.svg_content.replace("Private", "Other"))
    failed = summarize_source_evidence(manifest, [changed])
    assert not failed["receipt_verified"] and not failed["verified"]
    assert failed["pages"][0]["error"] == "svg_source_receipt_input_mismatch"
    assert failed["pages"][0]["missing_bindings"] == {}


def test_selected_whole_page_tables_use_original_indices_and_reject_swapped_outputs():
    manifest = _table_manifest(4)
    outputs = [payload for payload, _ in _table_pages(manifest)]
    selected = [outputs[1], outputs[3]]
    summary = summarize_source_evidence(manifest, selected, page_indices=[1, 3])
    assert summary["receipt_verified"]
    assert summary["verified"] == {"table": 2, "table_cell": 4}
    assert summary["witnesses"]["native_table_groups"] == 2
    assert [page["page_index"] for page in summary["pages"]] == [1, 3]
    assert summarize_source_evidence(manifest, selected[::-1], page_indices=[1, 3])["verified_pages"] == 0
    assert summarize_source_evidence(manifest, outputs + [outputs[0]])["extra_pages"] == 1
    with pytest.raises(ValueError, match="selection_invalid"):
        summarize_source_evidence(manifest, selected, page_indices=[1, 1])


def test_missing_receipt_identity_and_missing_page_are_distinct_from_verified_coverage():
    manifest = _table_manifest(3)
    first, second = [payload for payload, _ in _table_pages(manifest)][:2]
    second["source_preservation"]["bindings"].pop()
    summary = summarize_source_evidence(manifest, [first, second])
    assert not summary["receipt_verified"]
    assert summary["verified_pages"] == 1
    assert summary["verified"] == {"table": 1, "table_cell": 2}
    assert summary["pages"][1]["missing_bindings"] == {"table_cell": 1}
    assert summary["pages"][2]["error"] == "svg_source_page_missing"
    assert summary["pages"][2]["missing_bindings"] == {"table_cell": 2}


def test_unproven_header_cannot_replace_body_evidence():
    manifest = manifest_for([("text", {"text": "Title"})])
    result = assemble(manifest)
    receipt = dict(result.receipt, bindings=[], common_header_composition={"title": "Title"})
    summary = summarize_source_evidence(manifest, [{"svg_content": result.svg_content,
                                                    "source_preservation": receipt}])
    assert not summary["receipt_verified"]
    assert summary["witnesses"] == {}
    assert summary["pages"][0]["missing_bindings"] == {"text": 1}


def test_composed_header_keeps_one_body_and_only_its_verified_groups():
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "svg_common_header_frozen_measurements"
    frozen = json.loads((fixtures / "v2_glyph_paint_v3.json").read_text(encoding="utf-8"))
    manifest = _table_manifest(len(frozen["bindings"]))
    payload, _ = _table_pages(manifest)[0]
    svg, receipt = compose_source_common_header(
        payload["svg_content"], payload["source_preservation"], manifest, 0,
        snapshot={"common_header": frozen["contract"]}, binding=frozen["bindings"][0],
    )
    result = summarize_source_evidence(manifest, [{"svg_content": svg, "source_preservation": receipt}],
                                       page_indices=[0])
    assert result["verified"] == {"table": 1, "table_cell": 2}
    assert result["witnesses"]["common_header_pages"] == 1
    assert result["witnesses"]["native_table_groups"] == 1


def test_absent_chart_output_reports_input_values_without_claiming_native_proof():
    manifest = manifest_for([("chart", {"series": [{"name": "A", "values": [0, 2, 2]}]})])
    summary = summarize_source_evidence(manifest, [None])
    assert summary["expected"] == {"chart": 1, "chart_value": 3}
    assert summary["pages"][0]["missing_bindings"] == {"chart": 1}
    assert not summary["verified"] and not summary["witnesses"]
