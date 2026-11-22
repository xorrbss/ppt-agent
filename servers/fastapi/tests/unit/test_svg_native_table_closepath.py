"""A table grid path may close its subpaths with Z (synthetic data only).

Measured 2026-11-21: every dropped table had one plain grid path whose only
unsupported token was closepath, so ``native_table_path_unsupported`` turned
a correctly drawn table into ``native_requested_table_missing`` and a repair.
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from test_svg_native_template_tables import ROWS, WRAPPED, _attr, _authored
from services.generation_core.drivers.svg.native_geometry import NativeRejection
from services.generation_core.drivers.svg.native_publish import page_native_objects
from services.generation_core.drivers.svg.native_requirements import (
    TABLE_PAINT_DROP_REASONS, TABLE_STRUCTURE_DROP_FIXES, native_table_repair_hint,
)
from services.generation_core.drivers.svg.native_table import table_path_segments

EXPLICIT = "M100 200 H700 V380 H100 V200 M300 200 V380 M100 260 H700 M100 320 H700"
CLOSED = "M100 200 H700 V380 H100 Z M300 200 V380 M100 260 H700 M100 320 H700"
RELATIVE = "m100 200 h600 v180 h-600 z m200 0 v180 M100 260 H700 M100 320 H700"


def _segments(d: str):
    node = ET.Element("path", {"d": d, "fill": "none", "stroke": "#333333"})
    return table_path_segments(node, dict(node.attrib))


def _group(d: str) -> str:
    return (f'<g id="body-native-table-scope" data-native-table=\'{_attr({"rows": ROWS, "headerRows": 1})}\'>'
            f'<path d="{d}" fill="none" stroke="#333333"/>{WRAPPED}</g>')


def test_closepath_is_a_segment_back_to_the_subpath_start():
    assert _segments(CLOSED) == _segments(EXPLICIT)
    # Relative commands after a closepath start from the closed subpath's start.
    assert _segments(RELATIVE) == _segments(EXPLICIT)
    # A second subpath closes to its own start, not to the first one's.
    assert _segments("M0 0 H10 V10 H0 Z M50 50 H60 Z") == [
        (0.0, 0.0, 10.0, 0.0), (10.0, 0.0, 10.0, 10.0), (10.0, 10.0, 0.0, 10.0),
        (0.0, 10.0, 0.0, 0.0), (50.0, 50.0, 60.0, 50.0), (60.0, 50.0, 50.0, 50.0)]


@pytest.mark.parametrize("d", [
    "M0 0 H10 V10 Z",       # the closing edge is diagonal
    "M0 0 Z",                 # nothing drawn
    "Z",                      # no subpath
    "M0 0 H10 Z 5",           # closepath takes no arguments
    "M0 0 H10 V10 z 5 5",
])
def test_a_non_orthogonal_or_malformed_closepath_is_rejected(d):
    with pytest.raises(NativeRejection, match="native_table_path_unsupported"):
        _segments(d)


def test_a_closed_grid_path_gives_the_same_native_table_as_the_explicit_path():
    results = []
    for d in (EXPLICIT, CLOSED, RELATIVE):
        payload, _drawn, _ = _authored(_group(d))
        wire, summary = page_native_objects(payload, pt_per_px=0.75)
        assert summary["accepted"] == 1 and summary["dropped"] == []
        results.append(json.dumps(wire, sort_keys=True))
    assert results[0] == results[1] == results[2]


def test_every_projection_drop_reason_has_its_own_repair_fix():
    reasons = {"native_table_path_unsupported", "native_table_grid_undetermined",
               "native_table_grid_not_rectangular", "native_table_json_invalid",
               "native_table_frame_missing", "native_table_text_outside_frame",
               "native_table_text_unaccounted", "native_table_cell_not_drawn",
               "native_table_cell_drawn_twice", "native_table_cell_position_mismatch",
               "native_table_paragraph_pitch_nonuniform", "native_group_element_unsupported",
               "native_group_transform_unsupported", "native_table_background_not_solid",
               "native_table_border_partial", "native_table_border_invalid"}
    assert reasons <= TABLE_STRUCTURE_DROP_FIXES.keys() | TABLE_PAINT_DROP_REASONS.keys()
    # Structure fixes must not leak into the paint verdict's key set.
    assert not TABLE_STRUCTURE_DROP_FIXES.keys() & TABLE_PAINT_DROP_REASONS.keys()
    for reason in reasons:
        quality = {"failures": [{"kind": "native_requested_table_missing"}],
                   "requestedNativeObjects": {"projection": {"dropped": [
                       {"id": "t", "kind": "table", "reason": reason}]}}}
        hint = json.loads(native_table_repair_hint(quality))
        assert hint["fixes"][reason]
