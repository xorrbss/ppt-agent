import re
from types import SimpleNamespace

import pytest
from lxml import etree

from models.svg_template_frame import FrameRect
from services.source_content.pptx_extraction_constants import NS
from services.svg_source_preset_shapes import source_preset_paths
from services.svg_templates.frame_composition import _adapt_path_data
from services.svg_templates.frame_ooxml import OoxmlFrameContext, preset_path

A = NS["a"]
P = NS["p"]
BOUNDS = FrameRect(x=10, y=20, width=200, height=100)
NO_LINE = "<a:ln><a:noFill/></a:ln>"


class _Typography:
    def placeholder_shape_chain(self, shape, part_name=None):
        return ()


def _shape(preset, adjusts="", *, kind="sp", line=NO_LINE):
    return etree.fromstring(
        f'<p:{kind} xmlns:p="{P}" xmlns:a="{A}"><p:nvSpPr><p:cNvPr id="7" name="s"/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1905000" cy="952500"/></a:xfrm>'
        f'<a:prstGeom prst="{preset}"><a:avLst>{adjusts}</a:avLst></a:prstGeom>'
        f'<a:solidFill><a:srgbClr val="112233"/></a:solidFill>{line}</p:spPr></p:{kind}>')


def _emit(shape):
    canvas = SimpleNamespace(emu_per_unit=9525, width_px=1280, height_px=720)
    context = OoxmlFrameContext(None, _Typography(), canvas, None)
    return context.emit(shape, "/ppt/slides/slide1.xml", element_id="e1", bounds=BOUNDS)


def _d(preset, adjusts=""):
    return preset_path(preset, _shape(preset, adjusts).find("p:spPr/a:prstGeom", NS), BOUNDS)


def test_chevron_default_adjust_follows_the_preset_formula():
    element = _emit(_shape("chevron"))
    node = etree.fromstring(element.svg)
    assert element.kind == "path" and etree.QName(node).localname == "path"
    assert node.get("fill") == "#112233" and "transform" not in node.attrib
    # ss = 100, x1 = 50% of ss = 50, x2 = 150.
    assert node.get("d") == "M10 20 L160 20 L210 70 L160 120 L10 120 L60 70 Z"


def test_chevron_adjust_is_pinned_to_the_width_limit():
    # maxAdj = 100000 * w / ss = 200000, so x1 = 200 and x2 = 0.
    assert _d("chevron", '<a:gd name="adj" fmla="val 500000"/>') == "M10 20 L10 20 L210 70 L10 120 L10 120 L210 70 Z"


def test_round2_same_rect_defaults_round_only_the_top_corners():
    d = etree.fromstring(_emit(_shape("round2SameRect")).svg).get("d")
    # adj1 16667 of ss 100 -> radius 16.667 flattened into chords; adj2 0 -> square bottom corners.
    assert d.startswith("M26.667 20 L193.333 20 L195.5085 20.1426")
    assert " L210 36.667 L210 120 L10 120 L10 36.667 L" in d and d.endswith("L24.4915 20.1426 Z")
    assert not re.search(r"[^MLZ0-9.\s-]", d)


def test_round2_same_rect_bottom_corners_use_adj2_and_pin_at_half():
    adjusts = '<a:gd name="adj1" fmla="val 0"/><a:gd name="adj2" fmla="val 90000"/>'
    d = _d("round2SameRect", adjusts)
    # Radius pinned at 50: a 12-chord quarter turn from (210, 70) to (160, 120), likewise at the left.
    assert d.startswith("M10 20 L210 20 L210 70 L") and " L160 120 L60 120 L" in d and d.endswith("L10 70 Z")
    assert d.count(" L") == 1 + 1 + 12 + 1 + 12
    assert not re.search(r"[^MLZ0-9.\s-]", d)


def _vertices(d):
    return [(float(x), float(y)) for x, y in re.findall(r"(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)(?= [LMZ]|$)", d)]


@pytest.mark.parametrize("preset", ["chevron", "round2SameRect"])
def test_default_geometry_matches_the_bundled_preset_registry(preset):
    reference = source_preset_paths(preset, x=10, y=20, width=200, height=100, background="#112233", stroke="none")
    reference_points = [tuple(map(float, pair)) for pair in re.findall(r"(-?\d+(?:\.\d+)?)[ ,](-?\d+(?:\.\d+)?)", reference[0]["d"])]
    mine = _vertices(_d(preset))
    # The registry flattens its corner arcs coarsely; every point of it that is a plain vertex
    # (not a chord point of a rounded corner) must also be a vertex here, and all of ours stay inside the box.
    corners = {(26.667, 20), (193.333, 20), (210, 36.667), (210, 120), (10, 120), (10, 36.667)}
    for rx, ry in reference_points:
        if preset == "chevron" or (rx, ry) in corners:
            assert any(abs(x - rx) < .05 and abs(y - ry) < .05 for x, y in mine), (rx, ry)
    assert all(10 - .01 <= x <= 210.01 and 20 - .01 <= y <= 120.01 for x, y in mine)


def test_non_val_adjust_formula_is_rejected():
    with pytest.raises(ValueError, match="svg_template_primitive_unsupported"):
        _emit(_shape("chevron", '<a:gd name="adj" fmla="*/ w 1 2"/>'))


def test_straight_connector_is_a_line_and_arrowheads_stay_rejected():
    plain_line = '<a:ln w="12700"><a:solidFill><a:srgbClr val="445566"/></a:solidFill></a:ln>'
    plain = _emit(_shape("straightConnector1", kind="cxnSp", line=plain_line))
    assert plain.kind == "line" and etree.fromstring(plain.svg).get("stroke") == "#445566"
    arrow = plain_line.replace("</a:ln>", '<a:tailEnd type="triangle"/></a:ln>')
    with pytest.raises(ValueError, match="svg_template_line_style_unsupported"):
        _emit(_shape("straightConnector1", kind="cxnSp", line=arrow))


def test_other_presets_still_unsupported_and_rect_unchanged():
    with pytest.raises(ValueError, match="svg_template_primitive_unsupported"):
        _emit(_shape("triangle"))
    rect = etree.fromstring(_emit(_shape("rect")).svg)
    assert rect.get("fill") == "#112233" and rect.get("width") == "200.0"


def test_path_data_adaptation_moves_and_scales_absolute_commands():
    data = "M26.667 20 A16.667 16.667 0 0 1 210 36.667 L10 120 Z"
    assert _adapt_path_data(data, 2, 5, -5) == "M58.334 35 A33.334 33.334 0 0 1 425 68.334 L25 235 Z"
