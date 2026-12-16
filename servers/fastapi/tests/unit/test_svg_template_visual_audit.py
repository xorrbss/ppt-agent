from copy import deepcopy

import pytest

from services.svg_templates.visual_audit import audit_page


def _receipt():
    return {
        "svg_template_page": {
            "role": "body", "dynamic_values": {"title": "Heading"},
            "body_region": {"x": 30, "y": 120, "width": 940, "height": 560},
        },
        "source_preservation": {"bindings": [
            {"element_id": "copy", "kind": "text"},
            {"element_id": "photo", "kind": "image"},
        ]},
        "system_furniture": {"generated_template_frame": {"groups": [_FRAME]}},
    }


_MARK = '<image id="mark" href="asset:brand" x="650" y="0" width="70" height="98"/>'
_FRAME = f"""<g id="svg-system-template-foreground">{_MARK}
    <text x="30" y="78" font-size="30"><tspan>Heading</tspan></text>
    <text x="500" y="775" font-size="14">Private footer</text></g>"""
_COPY = '<text id="copy" x="40" y="160" font-size="18">Private fact</text>'


def _svg(body=_COPY, frame=_FRAME):
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 800">
        <g id="svg-system-template-body">{body}</g>{frame}</svg>"""


def test_off_center_mark_and_multiple_upper_images_are_not_duplicate_logos():
    images = "".join(f'<image href="asset:{i}" x="{50*i}" y="125" width="40" height="20"/>'
                     for i in range(18))
    receipt = _receipt()
    original = deepcopy(receipt)
    assert audit_page(_svg(images + _COPY), receipt) == []
    assert receipt == original


def test_logo_uses_attested_position_and_repeated_asset():
    frame = _FRAME.replace('x="650"', 'x="690"')
    photo = _MARK.replace('id="mark"', 'id="photo"').replace('y="0"', 'y="200"')
    assert audit_page(_svg(photo + _COPY, frame), _receipt()) == ["duplicate_logo", "logo_drift"]


def test_reserved_bands_only_on_body_pages():
    receipt = _receipt()
    assert audit_page(_svg(frame=""), receipt) == ["empty_footer_band", "empty_header_band"]
    receipt["svg_template_page"]["role"] = "cover"
    assert audit_page(_svg(frame=""), receipt) == []


def test_duplicate_footer_and_weak_title_do_not_disclose_text():
    body = _COPY.replace("Private fact", "Private  footer").replace('y="160"', 'y="650"')
    frame = _FRAME.replace('font-size="30"', 'font-size="15"')
    assert audit_page(_svg(body, frame), _receipt()) == ["duplicate_footer", "weak_hierarchy"]


def test_native_bounds_and_translations_without_internal_false_positives():
    receipt = _receipt()
    source = receipt["source_preservation"]
    source["native_tables"] = [{"element_id": "table", "frame": dict(x=40, y=140, width=200, height=80)}]
    chart = {"element_id": "chart", "declaration": {"box": [240, 140, 200, 80]}}
    source["source_native_charts"] = [chart]
    body = f'<g id="table">{_COPY}</g><g id="chart"/>'
    assert audit_page(_svg(body), receipt) == []
    chart["declaration"]["box"] = [200, 140, 800, 80]
    assert audit_page(_svg(body), receipt) == ["body_overflow", "body_overlap"]
    del chart["declaration"]["box"]
    assert audit_page(_svg(body), receipt) == []
    assert audit_page(_svg(f'<g transform="translate(0 500)">{body}</g>'), receipt) == ["body_overflow"]


def test_positioned_spans_and_body_image():
    text = """<text id="copy" font-size="18" text-anchor="end">
        <tspan x="970" y="150">First</tspan><tspan x="970" y="175">Second</tspan></text>"""
    assert audit_page(_svg(text), _receipt()) == []
    photo = '<image id="photo" x="900" y="140" width="80" height="120"/>'
    assert audit_page(_svg(text + photo), _receipt()) == ["body_overflow", "body_overlap"]


@pytest.mark.parametrize("svg, receipt", [
    (_svg(), {}), (_svg(), {"svg_template_page": {}}), ("<svg>", _receipt()),
    ('<!DOCTYPE svg><svg/>', _receipt()), (_svg(), {"source_preservation": {"bindings": []}}),
])
def test_unavailable_evidence_is_advisory(svg, receipt):
    assert audit_page(svg, receipt) == []
