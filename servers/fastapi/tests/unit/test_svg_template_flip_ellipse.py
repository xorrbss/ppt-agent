import re
from types import SimpleNamespace

import pytest
from lxml import etree

from models.svg_template_frame import FrameRect
from services.source_content.pptx_extraction_constants import NS
from services.svg_templates.frame_composition import _adapt_path_data
from services.svg_templates.frame_ooxml import OoxmlFrameContext, group_leaves, preset_path, shape_bounds

A = NS["a"]
P = NS["p"]
BOUNDS = FrameRect(x=10, y=20, width=200, height=100)
NO_LINE = "<a:ln><a:noFill/></a:ln>"
LINE = '<a:ln w="12700"><a:solidFill><a:srgbClr val="445566"/></a:solidFill></a:ln>'


class _Typography:
    def placeholder_shape_chain(self, shape, part_name=None):
        return ()


def _shape(preset, adjusts="", *, kind="sp", line=NO_LINE, xfrm_attrs="", cx=1905000, cy=952500):
    return etree.fromstring(
        f'<p:{kind} xmlns:p="{P}" xmlns:a="{A}"><p:nvSpPr><p:cNvPr id="7" name="s"/></p:nvSpPr>'
        f'<p:spPr><a:xfrm{xfrm_attrs}><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="{preset}"><a:avLst>{adjusts}</a:avLst></a:prstGeom>'
        f'<a:solidFill><a:srgbClr val="112233"/></a:solidFill>{line}</p:spPr></p:{kind}>')


def _context():
    canvas = SimpleNamespace(emu_per_unit=9525, width_px=1280, height_px=720)
    return OoxmlFrameContext(None, _Typography(), canvas, None)


def _emit(shape, bounds=BOUNDS):
    return _context().emit(shape, "/ppt/slides/slide1.xml", element_id="e1", bounds=bounds)


def _bounds(shape):
    return shape_bounds(shape, _Typography(), "/ppt/slides/slide1.xml", 9525)


def test_round2_same_rect_flip_v_rounds_the_bottom_corners():
    shape = _shape("round2SameRect", xfrm_attrs=' flipV="1"')
    assert _bounds(shape) == FrameRect(x=0, y=0, width=200, height=100)
    node = etree.fromstring(_emit(shape).svg)
    assert "transform" not in node.attrib
    # Unflipped: top corners round; mirrored in y the rounded corners sit on the bottom edge
    # and each arc's sweep reverses.
    assert node.get("d") == ("M26.667 120 L193.333 120 A16.667 16.667 0 0 0 210 103.333 L210 20 "
                             "L10 20 L10 103.333 A16.667 16.667 0 0 0 26.667 120 Z")


def test_round2_same_rect_flip_h_is_the_same_shape_with_reversed_sweep():
    plain = preset_path("round2SameRect", _shape("round2SameRect").find("p:spPr/a:prstGeom", NS), BOUNDS)
    flipped = preset_path("round2SameRect", _shape("round2SameRect").find("p:spPr/a:prstGeom", NS), BOUNDS, flip_h=True)
    assert flipped != plain
    assert flipped.count("A") == plain.count("A") == 2 and " 0 0 0 " in flipped and " 0 0 1 " not in flipped


def test_chevron_flip_h_points_left():
    geometry = _shape("chevron").find("p:spPr/a:prstGeom", NS)
    assert preset_path("chevron", geometry, BOUNDS, flip_h=True) == "M210 20 L60 20 L10 70 L60 120 L210 120 L160 70 Z"


def test_unflipped_paths_keep_their_bytes():
    geometry = _shape("chevron").find("p:spPr/a:prstGeom", NS)
    assert preset_path("chevron", geometry, BOUNDS) == "M10 20 L160 20 L210 70 L160 120 L10 120 L60 70 Z"


@pytest.mark.parametrize("attrs, expected", [
    ("", (10, 20, 210, 120)),
    (' flipV="1"', (10, 120, 210, 20)),
    (' flipH="1"', (210, 20, 10, 120)),
    (' flipH="1" flipV="1"', (210, 120, 10, 20)),
])
@pytest.mark.parametrize("preset, kind", [("straightConnector1", "cxnSp"), ("line", "sp")])
def test_line_flips_swap_the_endpoints(preset, kind, attrs, expected):
    node = etree.fromstring(_emit(_shape(preset, kind=kind, line=LINE, xfrm_attrs=attrs)).svg)
    assert (etree.QName(node).localname, "transform" in node.attrib) == ("line", False)
    assert tuple(float(node.get(key)) for key in ("x1", "y1", "x2", "y2")) == expected


def test_rect_and_round_rect_flips_draw_the_same_geometry():
    for preset in ("rect", "roundRect"):
        assert _emit(_shape(preset, xfrm_attrs=' flipV="1"')).svg == _emit(_shape(preset)).svg


def test_ellipse_is_a_two_arc_path_with_the_shape_paint():
    element = _emit(_shape("ellipse"))
    node = etree.fromstring(element.svg)
    assert element.kind == "path" and node.get("fill") == "#112233" and node.get("stroke") == "none"
    assert node.get("d") == "M10 70 A100 50 0 0 1 210 70 A100 50 0 0 1 10 70 Z"
    # The frame adapter can scale and move it.
    assert _adapt_path_data(node.get("d"), 2, 5, 5) == "M25 145 A200 100 0 0 1 425 145 A200 100 0 0 1 25 145 Z"
    flipped = etree.fromstring(_emit(_shape("ellipse", xfrm_attrs=' flipH="1" flipV="1"')).svg)
    assert re.findall(r"[MA]", flipped.get("d")) == ["M", "A", "A"]


@pytest.mark.parametrize("attrs", [' rot="5400000"', ' rot="5400000" flipV="1"'])
def test_rotation_is_still_unsupported(attrs):
    with pytest.raises(ValueError, match="svg_template_transform_unsupported"):
        _bounds(_shape("round2SameRect", xfrm_attrs=attrs))


def test_flipped_text_shape_stays_unsupported():
    shape = _shape("rect", xfrm_attrs=' flipV="1"')
    body = etree.fromstring(f'<p:txBody xmlns:p="{P}" xmlns:a="{A}"><a:bodyPr/><a:p><a:r><a:t>x</a:t></a:r></a:p></p:txBody>')
    shape.append(body)
    with pytest.raises(ValueError, match="svg_template_transform_unsupported"):
        _bounds(shape)


def test_unsupported_preset_flip_stays_unsupported():
    with pytest.raises(ValueError, match="svg_template_transform_unsupported"):
        _bounds(_shape("triangle", xfrm_attrs=' flipV="1"'))


def _group(children, group_attrs=""):
    return etree.fromstring(
        f'<p:grpSp xmlns:p="{P}" xmlns:a="{A}"><p:nvGrpSpPr><p:cNvPr id="1" name="g"/></p:nvGrpSpPr>'
        f'<p:grpSpPr><a:xfrm{group_attrs}><a:off x="0" y="0"/><a:ext cx="1905000" cy="952500"/>'
        f'<a:chOff x="0" y="0"/><a:chExt cx="1905000" cy="952500"/></a:xfrm></p:grpSpPr>{children}</p:grpSp>')


def test_group_leaf_flip_is_accepted_but_group_flip_is_not():
    leaf = etree.tostring(_shape("straightConnector1", kind="cxnSp", line=LINE, xfrm_attrs=' flipV="1"')).decode()
    leaves = group_leaves(_group(leaf), 9525)
    assert [failure for _, _, failure in leaves] == [None]
    flipped_group = group_leaves(_group(leaf, ' flipH="1"'), 9525)
    assert [failure for _, _, failure in flipped_group] == ["svg_template_transform_unsupported"]
    picture = (f'<p:pic xmlns:p="{P}" xmlns:a="{A}"><p:nvPicPr><p:cNvPr id="3" name="p"/></p:nvPicPr><p:blipFill/>'
              '<p:spPr><a:xfrm flipH="1"><a:off x="0" y="0"/><a:ext cx="10" cy="10"/></a:xfrm></p:spPr></p:pic>')
    assert [failure for _, _, failure in group_leaves(_group(picture), 9525)] == ["svg_template_transform_unsupported"]


def _picture(blip_children):
    from io import BytesIO
    from PIL import Image
    import zipfile

    buffer = BytesIO()
    Image.new("RGB", (20, 10), "red").save(buffer, format="PNG")
    archive = BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("ppt/slides/_rels/slide1.xml.rels",
                         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                         'Target="../media/image1.png"/></Relationships>')
        package.writestr("ppt/media/image1.png", buffer.getvalue())
    from zipfile import ZipFile
    package = ZipFile(BytesIO(archive.getvalue()))
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    shape = etree.fromstring(
        f'<p:pic xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{r_ns}"><p:nvPicPr><p:cNvPr id="4" name="pic"/></p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="rId2">{blip_children}</a:blip><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="190500" cy="95250"/></a:xfrm></p:spPr></p:pic>')
    canvas = SimpleNamespace(emu_per_unit=9525, width_px=1280, height_px=720)
    return OoxmlFrameContext(package, _Typography(), canvas, None), shape


def test_blip_with_only_ext_lst_metadata_is_drawn():
    ext = '<a:extLst><a:ext uri="{28A0092B-C50C-407E-A947-70E740481C1C}"/></a:extLst>'
    context, shape = _picture(ext)
    element = context.emit(shape, "ppt/slides/slide1.xml", element_id="p1", bounds=FrameRect(x=0, y=0, width=20, height=10))
    assert element.kind == "image"


@pytest.mark.parametrize("effect", ['<a:alphaModFix amt="50000"/>', '<a:duotone/>', '<a:lum bright="10000"/>'])
def test_blip_with_a_real_effect_is_still_rejected(effect):
    context, shape = _picture(effect)
    with pytest.raises(ValueError, match="svg_template_image_effect_unsupported"):
        context.emit(shape, "ppt/slides/slide1.xml", element_id="p1", bounds=FrameRect(x=0, y=0, width=20, height=10))
