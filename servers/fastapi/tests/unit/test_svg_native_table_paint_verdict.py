"""A requested table only the paint projection dropped is a layout failure (synthetic data only).

Measured 2026-11-20 on dense template decks: every outline table was drawn with
exactly its rows, and the export projection dropped each one only because a
picture showed through its cells (``native_table_background_not_solid``). The
verdict called that content loss (``native_requested_table_missing``), so
flag-only could not keep the page and the deck failed. A deck admitted with the
table-paint pin (``native_requirements.TABLE_PAINT_SNAPSHOT_KEY``) calls it
``native_requested_table_not_editable`` and names the drop reason in its repair.
"""
from __future__ import annotations

import json

import pytest

from test_svg_native_template_tables import GRID, ROWS, SOURCE, WRAPPED, _authored, _group
from services.generation_core.drivers.svg.native_publish import page_native_objects
from services.generation_core.drivers.svg.native_requirements import (
    TABLE_PAINT_DROP_REASONS, TABLE_PAINT_REVISION, TABLE_PAINT_SNAPSHOT_KEY, apply_requested_native_quality,
    native_table_repair_hint, table_paint_policy,
)
from services.generation_core.quality.page_failure_kind import (
    CONTENT, LAYOUT, page_failure_kind, quality_keeps_content,
)

#: A filled circle painted before the table: it shows through every cell.
BLOB = '<circle cx="400" cy="290" r="320" fill="#EEF2F7"/>'


def _verdict(body: str, *, pin: bool, source: str = SOURCE) -> dict:
    payload, drawn, _declarations = _authored(body)
    quality = {"passed": True}
    apply_requested_native_quality(quality, payload, drawn, source, pt_per_px=0.75, table_paint=pin)
    return quality


def _kinds(quality: dict) -> list[str]:
    return [failure["kind"] for failure in quality.get("failures", [])]


def test_the_fixture_is_dropped_by_paint_only():
    payload, _drawn, _ = _authored(BLOB + _group(WRAPPED))
    wire, summary = page_native_objects(payload, pt_per_px=0.75)
    assert wire is None
    assert summary["dropped"] == [{"id": "body-native-table-scope", "kind": "table",
                                   "reason": "native_table_background_not_solid"}]
    # Without the picture the same table is accepted.
    payload, _drawn, _ = _authored(_group(WRAPPED))
    assert page_native_objects(payload, pt_per_px=0.75)[1]["accepted"] == 1


def test_a_paint_only_drop_is_a_layout_failure_with_the_pin():
    quality = _verdict(BLOB + _group(WRAPPED), pin=True)
    [failure] = quality["failures"]
    assert failure["kind"] == "native_requested_table_not_editable"
    assert failure["reason"] == "native_table_background_not_solid"
    assert failure["declarationId"] == "body-native-table-scope"
    assert quality["passed"] is False
    assert page_failure_kind(failure["kind"]) == LAYOUT
    assert quality_keeps_content(quality) is True


def test_without_the_pin_the_same_page_keeps_todays_content_verdict():
    quality = _verdict(BLOB + _group(WRAPPED), pin=False)
    assert _kinds(quality) == ["native_requested_table_missing"]
    assert page_failure_kind("native_requested_table_missing") == CONTENT
    assert quality_keeps_content(quality) is False


@pytest.mark.parametrize("body", [
    # Declared and drawn consistently, but not the outline's rows: the page lost content.
    BLOB + _group(WRAPPED.replace(">6개월<", ">7개월<"),
                  rows=[["구분", "내용"], ["범위", "주문, 재고, 출하 모듈"], ["기간", "7개월"]]),
    # A drawn cell that does not spell its declared cell: rejected before the paint step.
    BLOB + _group(WRAPPED.replace(">출하 모듈<", ">출고 모듈<")),
    # No table at all.
    BLOB + f'<g id="body-plain">{GRID}{WRAPPED}</g>',
], ids=["different_rows", "respelled_cell", "no_table"])
def test_a_missing_or_different_table_stays_content(body):
    quality = _verdict(body, pin=True)
    assert _kinds(quality) == ["native_requested_table_missing"]
    assert quality_keeps_content(quality) is False


def test_each_dropped_declaration_answers_one_requirement_only():
    source = SOURCE + "\n" + SOURCE.split("\n", 1)[1]  # the same table requested twice
    quality = _verdict(BLOB + _group(WRAPPED), pin=True, source=source)
    assert sorted(_kinds(quality)) == ["native_requested_table_missing", "native_requested_table_not_editable"]


def test_the_repair_hint_names_the_drop_reason_and_its_fix():
    payload, drawn, _ = _authored(BLOB + _group(WRAPPED))
    quality = {"passed": True}
    apply_requested_native_quality(quality, payload, drawn, SOURCE, pt_per_px=0.75, table_paint=True)
    hint = json.loads(native_table_repair_hint(quality))
    assert hint["kind"] == "native_table_projection_repair"
    assert hint["dropped"] == [{"id": "body-native-table-scope", "reason": "native_table_background_not_solid"}]
    assert hint["fixes"] == {"native_table_background_not_solid":
                             TABLE_PAINT_DROP_REASONS["native_table_background_not_solid"]}
    assert "own opaque fill" in hint["fixes"]["native_table_background_not_solid"]
    # Nothing to name without a table failure.
    assert native_table_repair_hint({"passed": True}) is None
    assert native_table_repair_hint({"passed": False, "failures": [{"kind": "text_overlap"}]}) is None


def test_the_pin_is_read_only_at_its_exact_revision():
    assert table_paint_policy({TABLE_PAINT_SNAPSHOT_KEY: TABLE_PAINT_REVISION}) is True
    assert table_paint_policy({TABLE_PAINT_SNAPSHOT_KEY: "svg-native-table-paint/v0"}) is False
    assert table_paint_policy({}) is False and table_paint_policy(None) is False
    assert ROWS[0] == ["구분", "내용"]  # the fixture's rows are the outline's
