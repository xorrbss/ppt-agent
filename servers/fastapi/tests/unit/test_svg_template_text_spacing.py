from lxml import etree
from pptx import Presentation
import pytest

from services.svg_templates.frame import extract_template_package
from services.svg_templates.frame_fonts import bundled_font_assets, font_validation_scope

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
SVG = "{http://www.w3.org/2000/svg}"


def _paragraph(family, text, ppr_attrs="", ppr_children="", algn="l"):
    return (f'<a:p><a:pPr algn="{algn}"{ppr_attrs}>{ppr_children}</a:pPr><a:r><a:rPr sz="1200" b="0" i="0">'
            f'<a:solidFill><a:srgbClr val="202020"/></a:solidFill><a:latin typeface="{family}"/>'
            f'<a:ea typeface="{family}"/><a:cs typeface="{family}"/></a:rPr><a:t>{text}</a:t></a:r></a:p>')


def _source(path, family, paragraphs):
    deck = Presentation()
    deck.slide_width, deck.slide_height = 12192000, 6858000
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    shape = slide.shapes.add_textbox(457200, 5943600, 7315200, 914400)
    sp = etree.fromstring(f'''<p:spPr xmlns:p="{P}" xmlns:a="{A}"><a:xfrm><a:off x="457200" y="5943600"/>
      <a:ext cx="7315200" cy="914400"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>''')
    body = etree.fromstring(f'''<p:txBody xmlns:p="{P}" xmlns:a="{A}"><a:bodyPr wrap="none" anchor="t"
      lIns="0" rIns="0" tIns="0" bIns="0"><a:noAutofit/></a:bodyPr><a:lstStyle/>{"".join(paragraphs)}</p:txBody>''')
    for old in list(shape._element):
        if old.tag in {f"{{{P}}}spPr", f"{{{P}}}txBody"}:
            shape._element.remove(old)
    shape._element.extend((sp, body))
    deck.save(path)


def _lines(tmp_path, make):
    assets = tuple(asset for asset in bundled_font_assets() if asset.weight == 400)
    family = assets[0].family
    source = tmp_path / "source.pptx"
    _source(source, family, make(family))
    with font_validation_scope():
        package = extract_template_package(source, font_assets=assets)
    frame = package.frames[0]
    elements = [element for element in frame.elements if element.kind == "text"]
    return frame, elements


def _texts(element):
    root = etree.fromstring(element.svg.encode())
    return [(float(t.get("x")), float(t.get("y"))) for t in root.iter(f"{SVG}text")]


def _plain(family):
    return [_paragraph(family, "One"), _paragraph(family, "Two")]


def test_spacing_moves_lines_and_leaves_plain_text_alone(tmp_path):
    _, plain = _lines(tmp_path, _plain)
    base = _texts(plain[0])
    assert len(base) == 2
    pitch = base[1][1] - base[0][1]
    assert pitch > 0

    def spaced(family):
        return [_paragraph(family, "One", ' marL="228600" indent="0"',
                           '<a:lnSpc><a:spcPct val="150000"/></a:lnSpc>'),
                _paragraph(family, "Two", ' marL="228600" indent="0"',
                           '<a:lnSpc><a:spcPct val="150000"/></a:lnSpc><a:spcBef><a:spcPts val="600"/></a:spcBef>')]

    _, element = _lines(tmp_path, spaced)
    moved = _texts(element[0])
    scale = 12192000 / _canvas_width(tmp_path)
    assert moved[0][0] - base[0][0] == pytest.approx(228600 / scale)
    # 150% line box: the surplus goes above the baseline of the first line too.
    assert moved[0][1] - base[0][1] == pytest.approx(pitch * .5, rel=.05)
    assert moved[1][1] - moved[0][1] == pytest.approx(pitch * 1.5 + 6 * 12700 / scale, rel=.02)


def _canvas_width(tmp_path):
    frame, _ = _lines(tmp_path, _plain)
    return frame.source_canvas.width_px if frame.source_canvas.width_px else 1


def test_exact_line_spacing_and_space_after(tmp_path):
    def build(family):
        return [_paragraph(family, "One", "", '<a:lnSpc><a:spcPts val="2000"/></a:lnSpc><a:spcAft><a:spcPts val="500"/></a:spcAft>'),
                _paragraph(family, "Two", "", '<a:lnSpc><a:spcPts val="2000"/></a:lnSpc>')]

    frame, element = _lines(tmp_path, build)
    first, second = _texts(element[0])
    unit = 12192000 / frame.source_canvas.width_px
    assert second[1] - first[1] == pytest.approx((20 + 5) * 12700 / unit, rel=.001)


@pytest.mark.parametrize("attrs,algn", [(' marL="228600"', "ctr"), (' marL="228600" indent="-457200"', "l")])
def test_indent_is_rejected_unless_left_aligned_and_non_negative(tmp_path, attrs, algn):
    frame, element = _lines(tmp_path, lambda family: [_paragraph(family, "One", attrs, algn=algn)])
    assert not element
    assert any("text_spacing_unsupported" in str(issue) for issue in frame.issues)


def test_hanging_bullet_is_still_rejected(tmp_path):
    frame, element = _lines(tmp_path, lambda family: [
        _paragraph(family, "One", ' marL="228600" indent="-228600"', '<a:buChar char="-"/>')])
    assert not element
    assert any("text_paragraph_unsupported" in str(issue) for issue in frame.issues)
