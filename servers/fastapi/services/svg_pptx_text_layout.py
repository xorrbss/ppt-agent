"""Bound single-line template text before DrawingML geometry is captured."""

from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
from math import ceil

from fontTools.ttLib import TTFont
from lxml import etree as ET
from PIL import ImageFont

from services.svg_pptx_font_embedding import _manifest_office_faces


_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_WRAPPER = (f'<root xmlns:p="{_P[1:-1]}" xmlns:a="{_A[1:-1]}" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">')


class _ManifestMetrics:
    """Use only the faces the embedding stage binds to the actual Office runs."""

    def __init__(self, manifest):
        _, self.lookup = _manifest_office_faces(manifest)
        self.faces = {}

    def advance(self, run):
        props = run.find(_A + "rPr")
        text = run.findtext(_A + "t")
        if (props is None or not text or text.splitlines() != [text] or "\t" in text
                or props.get("i") or props.get("baseline") or props.get("cap")):
            return None
        weight = 700 if props.get("b") in ("1", "true") else 400
        families = {(node.get("typeface") or "").casefold() for node in props
                    if node.tag in {_A + "latin", _A + "ea", _A + "cs"}}
        if len(families) != 1:
            return None
        bound = self.lookup.get((families.pop(), weight))
        if bound is None:
            return None
        asset, data = bound
        if asset.digest not in self.faces:
            with TTFont(BytesIO(data), fontNumber=asset.collection_index) as font:
                if "fvar" in font:
                    return None
                units = font["head"].unitsPerEm
                metrics = font["hmtx"].metrics
                widths = {code: metrics[glyph][0] for code, glyph in font.getBestCmap().items()}
            face = ImageFont.truetype(BytesIO(data), size=units, index=asset.collection_index)
            self.faces[asset.digest] = face, widths
        face, widths = self.faces[asset.digest]
        if any(ord(c) not in widths for c in text):
            return None
        # Office may disable kerning. Use the larger of shaped and nominal
        # advances at the emitted size, including DrawingML tracking in 1/100 pt.
        advance = max(face.getlength(text), sum(widths[ord(c)] for c in text))
        size = int(props.get("sz", 0))
        spacing = int(props.get("spc", 0))
        if size <= 0:
            return None
        return (advance * size / face.size + spacing * len(text)) * 127


def _fit_line(result, metrics, width_emu, height_emu):
    if result is None or not result.bounds_emu or "spAutoFit" not in result.xml:
        return result
    wrapper = ET.fromstring((_WRAPPER + result.xml + "</root>").encode())
    if len(wrapper) != 1 or wrapper[0].tag != _P + "sp":
        return result
    shape = wrapper[0]
    body = shape.find(_P + "txBody")
    transform = shape.find(_P + "spPr/" + _A + "xfrm")
    if body is None or transform is None or transform.attrib:
        return result
    props = body.find(_A + "bodyPr")
    paragraphs = body.findall(_A + "p")
    if (props is None or props.get("wrap") != "none" or props.find(_A + "spAutoFit") is None
            or any(props.get(side) != "0" for side in ("lIns", "rIns"))
            or len(paragraphs) != 1):
        return result
    paragraph = paragraphs[0]
    style = paragraph.find(_A + "pPr")
    if (style is None or len(style) or set(style.attrib) != {"algn"}
            or style.get("algn") not in {"l", "ctr", "r"}
            or any(child.tag not in {_A + "pPr", _A + "r"} for child in paragraph)):
        return result
    left, top, right, bottom = result.bounds_emu
    if not (0 <= left < right <= width_emu and 0 <= top < bottom <= height_emu):
        return result
    required = 0
    for run in paragraph.findall(_A + "r"):
        advance = metrics.advance(run)
        if advance is None:
            return result
        required += advance
    if required <= right - left:
        return result
    # Quantize only the proven deficit, rounding the required extent up to a point.
    growth = ceil(required / 12700) * 12700 - (right - left)
    align = style.get("algn")
    if align == "ctr":
        growth += growth % 2
    shift = {"l": 0, "ctr": growth // 2, "r": growth}[align]
    left, right = left - shift, right + growth - shift
    if left < 0 or right > width_emu:
        return result
    transform.find(_A + "off").set("x", str(left))
    transform.find(_A + "ext").set("cx", str(right - left))
    return replace(result, xml=ET.tostring(shape, encoding="unicode"), bounds_emu=(left, top, right, bottom))


@contextmanager
def measured_template_text(converter, manifest, width_emu, height_emu, *, on_fit=None):
    """Scope the adapter to this worker conversion, inside header and trace lifetimes."""
    metrics = _ManifestMetrics(manifest)
    original = converter._CONVERTERS["text"]

    def convert(element, context):
        result = original(element, context)
        if (context.use_transform_matrix or element.get("transform") or element.get("data-paragraph-line-height")
                or any(span.get("dy") is not None for span in element.iter())
                or len({span.get("y") for span in element.iter() if span.get("y") is not None}) > 1):
            return result
        fitted = _fit_line(result, metrics, width_emu, height_emu)
        if fitted is not result and on_fit is not None:
            on_fit(element, result.bounds_emu, fitted.bounds_emu)
        return fitted

    converter._CONVERTERS["text"] = convert
    try:
        yield
    finally:
        converter._CONVERTERS["text"] = original
