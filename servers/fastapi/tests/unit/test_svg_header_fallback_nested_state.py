"""A nested ``state`` dict in a page payload is not an unsettled header outcome."""

import pytest

from services import svg_common_header_design_plan as policy
from utils.hashing import canonical_json_digest


def test_nested_state_dict_is_not_unsettled():
    assert policy._unsettled_header_outcome({"x": {"state": {"a": 1}}}) is False
    assert policy._unsettled_header_outcome({"status": {"a": 1}}) is False


@pytest.mark.parametrize("marker", ["status", "state"])
def test_string_markers_stay_unsettled(marker):
    assert policy._unsettled_header_outcome({marker: "unknown"}) is True
    assert policy._unsettled_header_outcome([{"nested": {marker: "started"}}]) is True
    assert policy._unsettled_header_outcome({"inflight": {"k": 1}}) is True


def test_validate_header_fallback_accepts_last_valid_render_record(monkeypatch):
    monkeypatch.setattr(policy, "permits_header_fallback", lambda *args: True)
    plan = {"plan_digest": "p", "input_digest": "i", "free_compatible": False,
            "policy": {"fallbacks": ["reduced"]}}
    outcome = {"mode": "reduced", "contract": {"version": "svg-common-header/v2"}, "bindings": []}
    selection = {"version": "svg-common-header-fallback/v1", "reason": "svg_common_header_text_overlap",
                 "plan_digest": "p", "input_digest": "i", "mode": "reduced", "outcome": outcome}
    selection["digest"] = canonical_json_digest(dict(selection), allow_nan=True)
    document = {"status": "reduced", "fallback": selection, "plan_digest": "p", "input_digest": "i"}
    pages = [{"last_valid_render": {"svg_sha256": "a" * 64, "state": {"attempt": 1, "phase": "render"}}}]
    assert policy.validate_header_fallback(plan, selection, document, pages) == outcome
