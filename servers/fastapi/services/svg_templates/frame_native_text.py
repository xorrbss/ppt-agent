"""Narrow source-owned native text authority; never a general OOXML import API."""
from __future__ import annotations

from copy import deepcopy
import re
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from lxml import etree

from models.svg_template_frame import SvgTemplateNativeFixedText
from services.source_content.security import secure_xml
from services.svg_templates.frame_fonts import artifact_digest, bytes_digest, font_asset_for, named_family_weight, resolve_font_manifest

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
S = "http://www.w3.org/2000/svg"
NS = {"a": A, "p": P}
_ALLOWED = {
    (P, "spPr"): set(), (P, "txBody"): set(),
    (A, "xfrm"): set(), (A, "off"): {"x", "y"}, (A, "ext"): {"cx", "cy"},
    (A, "prstGeom"): {"prst"}, (A, "avLst"): set(), (A, "noFill"): set(),
    (A, "bodyPr"): {"wrap", "anchor", "lIns", "rIns", "tIns", "bIns"},
    (A, "noAutofit"): set(), (A, "lstStyle"): set(), (A, "p"): set(),
    (A, "pPr"): {"algn", "defTabSz"}, (A, "lnSpc"): set(), (A, "spcPct"): {"val"},
    (A, "spcBef"): set(), (A, "spcAft"): set(), (A, "spcPts"): {"val"},
    (A, "r"): set(), (A, "rPr"): {"sz", "b", "i", "lang", "strike", "spc", "u"}, (A, "solidFill"): set(),
    (A, "effectLst"): set(), (A, "uFillTx"): set(),
    (A, "srgbClr"): {"val"}, (A, "latin"): {"typeface"},
    (A, "ea"): {"typeface"}, (A, "cs"): {"typeface"},
    (A, "t"): {"{http://www.w3.org/XML/1998/namespace}space"},
    (A, "ln"): {"w"}, (A, "tabLst"): set(), (A, "tab"): {"pos", "algn"},
    (A, "endParaRPr"): {"sz", "b", "i", "lang", "strike", "spc", "u"},
}
_REQUIRED = {"bodyPr": {"anchor", "lIns", "rIns", "tIns", "bIns"}, "pPr": set(),
             "rPr": {"sz"}, "endParaRPr": {"sz"}, "t": set(), "ln": set()}


def _require(value):
    if not value:
        raise ValueError("svg_template_native_fixed_text_unsupported")


def _structure(node):
    return (node.tag, sorted(node.attrib.items()), node.text or "", tuple(_structure(child) for child in node))


def _xml(value):
    _require(isinstance(value, str) and len(value.encode()) <= 32768)
    _require("<!" not in value and "<?" not in value)
    node = secure_xml(value.encode(), part_name="native-fixed-text.xml")
    for child in node.iter():
        _require(isinstance(child.tag, str))
        name = etree.QName(child)
        allowed = _ALLOWED.get((name.namespace, name.localname))
        _require(allowed is not None and _REQUIRED.get(name.localname, allowed) <= set(child.attrib) <= allowed)
        _require(name.localname == "t" or not (child.text or "").strip())
        _require(not (child.tail or "").strip())
        _require(not any(ord(char) < 32 and char not in "\t\r\n" for char in (child.text or "")))
    return node


def _children(node, names):
    _require([etree.QName(child).localname for child in node] == names)


def _run_asset(properties, manifest, *, paragraph_end=False):
    _require(properties.get("b", "0") in {"0", "1"} and properties.get("i", "0") == "0")
    _require(properties.get("strike", "noStrike") == "noStrike")
    _require(properties.get("u", "none") == "none")
    _require(100 <= int(properties.get("sz", "0")) <= 40000)
    _require(-2000 <= int(properties.get("spc", "0")) <= 2000)
    _require(re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", properties.get("lang", "en-US")) is not None)
    names = [etree.QName(child).localname for child in properties]
    _require(names == [name for name in ("solidFill", "effectLst", "uFillTx", "latin", "ea", "cs") if name in names])
    for child in properties:
        if etree.QName(child).localname in {"effectLst", "uFillTx"}:
            _require(not child.attrib and len(child) == 0)
            if etree.QName(child).localname == "uFillTx":
                _require(properties.get("u") == "none")
    semantic = [child for child in properties if etree.QName(child).localname not in {"effectLst", "uFillTx"}]
    names = [etree.QName(child).localname for child in semantic]
    _require(names in (["solidFill", "latin", "ea"], ["solidFill", "latin", "ea", "cs"])
             or paragraph_end and names == ["solidFill", "latin"])
    _children(semantic[0], ["srgbClr"])
    color = semantic[0][0]
    _require(len(color) == 0 and re.fullmatch(r"[0-9A-Fa-f]{6}", color.get("val", "")) is not None)
    family = semantic[1].get("typeface")
    _require(family and all(len(face) == 0 and face.get("typeface") == family for face in semantic[1:]))
    if paragraph_end:
        # Paragraph marks contain no glyph. Preserve their explicit metadata;
        # only actual text runs belong to the rendered-font inventory.
        _require(len(family) <= 128 and not family.startswith("+") and not any(ord(char) < 32 for char in family))
        return None
    weight = named_family_weight(family, 700 if properties.get("b") == "1" else 400, manifest.assets)
    return font_asset_for(manifest, family, weight)


def validated_parts(record, canvas, font_manifest):
    """Validate the complete closed subset again at every trust boundary."""
    record = SvgTemplateNativeFixedText.model_validate(record)
    _require(record.digest == artifact_digest(record))
    _require(record.source_canvas_digest == artifact_digest(canvas))
    sp, body = _xml(record.sp_pr_xml), _xml(record.tx_body_xml)
    _require(sp.tag == f"{{{P}}}spPr" and body.tag == f"{{{P}}}txBody")
    _require([etree.QName(child).localname for child in sp] in (
        ["xfrm", "prstGeom", "noFill"], ["xfrm", "prstGeom", "noFill", "ln"]))
    transform, geometry, _paint = sp[:3]
    if len(sp) == 4:
        _require(sp[3].get("w", "0") == "0")
        _children(sp[3], ["noFill"])
        _require(len(sp[3][0]) == 0)
    _children(transform, ["off", "ext"])
    _children(geometry, ["avLst"])
    _require(geometry.get("prst") == "rect" and len(geometry[0]) == 0)
    x, y = (int(transform[0].get(key)) for key in ("x", "y"))
    cx, cy = (int(transform[1].get(key)) for key in ("cx", "cy"))
    _require(0 <= x and 0 <= y and cx > 0 and cy > 0
             and x + cx <= canvas.physical_size.width_emu and y + cy <= canvas.physical_size.height_emu)
    _require([etree.QName(child).localname for child in body] in (["bodyPr", "lstStyle", "p"], ["bodyPr", "p"]))
    props, paragraph = body[0], body[-1]
    listing = body.find("a:lstStyle", NS)
    # Missing wrap is DrawingML's square default. Extraction separately proves
    # that this one paragraph fits without a wrap; the original XML is retained.
    _require(props.get("wrap", "square") in {"none", "square"} and props.get("anchor") in {"t", "ctr", "b"})
    _require(all(0 <= int(props.get(key)) for key in ("lIns", "rIns", "tIns", "bIns")))
    _require(int(props.get("lIns")) + int(props.get("rIns")) < cx
             and int(props.get("tIns")) + int(props.get("bIns")) < cy)
    _children(props, ["noAutofit"])
    _require(len(props[0]) == 0 and (listing is None or len(listing) == 0))
    paragraph_props = paragraph.find("a:pPr", NS)
    _require(paragraph_props is not None and paragraph[0] is paragraph_props)
    _require(paragraph_props.get("algn", "l") in {"l", "ctr", "r"})
    if paragraph_props.get("defTabSz") is not None:
        _require(0 <= int(paragraph_props.get("defTabSz")) <= 91440000)
    names = [etree.QName(child).localname for child in paragraph_props]
    _require(len(names) == len(set(names)) and names == [name for name in ("lnSpc", "spcBef", "spcAft", "tabLst") if name in names])
    for spacing in paragraph_props:
        name = etree.QName(spacing).localname
        if name == "tabLst":
            for tab in spacing:
                _require(tab.tag == f"{{{A}}}tab" and len(tab) == 0
                         and tab.get("algn") in {"l", "ctr", "r", "dec"}
                         and 0 <= int(tab.get("pos", "-1")) <= 91440000)
        else:
            _children(spacing, ["spcPct" if name == "lnSpc" else "spcPts"])
            _require(len(spacing[0]) == 0 and 0 <= int(spacing[0].get("val", "-1")) <= 1000000)
    runs = paragraph.findall("a:r", NS)
    _require(1 <= len(runs) <= 100)
    expected = ["pPr"] + ["r"] * len(runs)
    end = paragraph.find("a:endParaRPr", NS)
    _children(paragraph, expected + (["endParaRPr"] if end is not None else []))
    used, values = {}, []
    for run in runs:
        _children(run, ["rPr", "t"])
        run_props, text_node = run
        asset = _run_asset(run_props, font_manifest)
        used[asset.asset_id] = asset.digest
        _require(len(text_node) == 0 and text_node.get("{http://www.w3.org/XML/1998/namespace}space", "default") in {"default", "preserve"})
        _require(bool(text_node.text))
        values.append(text_node.text or "")
    if end is not None:
        _run_asset(end, font_manifest, paragraph_end=True)
        _require(int(end.get("sz")) <= max(int(run[0].get("sz")) for run in runs))
    _require(record.font_asset_ids == tuple(sorted(used)) and record.font_digests == tuple(used[key] for key in sorted(used)))
    text = "".join(values)
    _require(text.strip() and len(text) <= 2000 and not any(char in text for char in "\r\n\t"))
    _require(record.text_digest == bytes_digest(text.encode()))
    # Every childless structural node must remain empty; reject hidden nested payloads.
    for node in (transform[0], transform[1], sp[2]):
        _require(len(node) == 0)
    return record, sp, body, (x, y, x + cx, y + cy)


def _validate_paragraph_defaults(body, layout):
    """Omitted properties must mean the same thing in source and export decks."""
    _require(isinstance(layout, dict))
    props = body.find("a:p/a:pPr", NS)
    _require(props is not None)
    _require(not layout.get("marginLeftEmu") and not layout.get("indentEmu"))
    if props.get("algn") is None:
        _require((layout.get("alignment") or "l") == "l")
    if props.find("a:lnSpc", NS) is None:
        _require(layout.get("lineSpacingPt") is None and layout.get("lineSpacingPct") in {None, 100})
    for name, prefix in (("spcBef", "spaceBefore"), ("spcAft", "spaceAfter")):
        if props.find("a:" + name, NS) is None:
            _require(layout.get(prefix + "Pt") in {None, 0} and layout.get(prefix + "Pct") in {None, 0})


def _validate_neutral_shape_style(style):
    if style is None:
        return
    _require(not style.attrib)
    _children(style, ["lnRef", "fillRef", "effectRef", "fontRef"])
    for reference in style[:3]:
        _require(set(reference.attrib) == {"idx"} and reference.get("idx") == "0")
        if len(reference) == 0:
            continue
        _children(reference, ["scrgbClr"])
        color = reference[0]
        _require(set(color.attrib) == {"r", "g", "b"} and all(value == "0" for value in color.attrib.values()) and len(color) == 0)
    font = style[3]
    _require(set(font.attrib) == {"idx"} and font.get("idx") in {"minor", "major"} and len(font) == 0)
    for node in style.iter():
        _require(not (node.text or "").strip() and not (node.tail or "").strip())


def _validate_effective_run_styles(body, context):
    from services.source_content.pptx_typography import ShapeTextContext
    standalone = ShapeTextContext()
    for paragraph in body.findall("a:p", NS):
        for run in paragraph.findall("a:r", NS):
            _require(context.run_style(run, paragraph) == standalone.run_style(run, paragraph))
        if paragraph.find("a:endParaRPr", NS) is not None:
            _require(context.mark_style(paragraph) == standalone.mark_style(paragraph))


def extract_native_fixed_text(shape, element, canvas, manifest, source_digest, *, source_text_context):
    _require(element.kind == "text" and element.dynamic_key is None)
    _require(shape.getparent() is not None and etree.QName(shape.getparent()).localname == "spTree")
    _validate_neutral_shape_style(shape.find("p:style", NS))
    _require(shape.find("p:nvSpPr/p:nvPr/p:ph", NS) is None)
    sp, body = shape.find("p:spPr", NS), shape.find("p:txBody", NS)
    _require(sp is not None and body is not None)
    _validate_paragraph_defaults(body, source_text_context.paragraph_layout(body.find("a:p", NS)))
    _validate_effective_run_styles(body, source_text_context)
    svg = secure_xml(element.svg.encode(), part_name="fixed-text.svg")
    texts = list(svg.iter(f"{{{S}}}text"))
    _require(len(texts) == 1 and all(child.tag == f"{{{S}}}tspan" and len(child) == 0 for child in texts[0]))
    _require(not any(node.get("transform") for node in svg.iter()))
    text = texts[0]
    assets = {asset.asset_id: asset for asset in manifest.assets}
    record = SvgTemplateNativeFixedText(
        source_digest=source_digest, source_xml_digest=element.source_xml_digest,
        source_canvas_digest=artifact_digest(canvas), svg_text_id=text.get("id"),
        svg_text_digest=artifact_digest(_structure(text)), text_digest=bytes_digest("".join(text.itertext()).encode()),
        font_asset_ids=element.font_asset_ids,
        font_digests=tuple(assets[key].digest for key in element.font_asset_ids),
        sp_pr_xml=etree.tostring(sp, encoding="unicode", with_tail=False),
        tx_body_xml=etree.tostring(body, encoding="unicode", with_tail=False), digest="")
    record = record.model_copy(update={"digest": artifact_digest(record)})
    validated_parts(record, canvas, manifest)
    return record


def native_frame_mapping(frame):
    result = {}
    for element in frame.elements:
        if element.dynamic_key is not None:
            _require(element.kind == "text" and element.native_fixed_text is None)
            from services.svg_templates.frame_header_typography import dynamic_source_identity, validate_dynamic_element_id
            validate_dynamic_element_id(element.element_id, dynamic_source_identity(element.dynamic_key,
                element.source_part, element.source_shape_id, element.source_xml_digest))
            continue
        if element.kind != "text":
            _require(element.native_fixed_text is None)
            continue
        record, _sp, _body, _bounds = validated_parts(element.native_fixed_text, frame.source_canvas, frame.font_manifest)
        _require(record.source_digest == frame.source_digest and record.source_xml_digest == element.source_xml_digest)
        _require(record.svg_text_id not in result and element.dynamic_key is None)
        result[record.svg_text_id] = record.model_dump(mode="json")
    return result


def validate_mapping(svg, mapping, canvas, manifest):
    root = ET.fromstring(svg) if isinstance(svg, str) else svg
    texts = list(root.iter(f"{{{S}}}text"))
    for identity, value in mapping.items():
        record, _sp, _body, _bounds = validated_parts(value, canvas, manifest)
        matches = [node for node in texts if node.get("id") == identity]
        _require(identity == record.svg_text_id and len(matches) == 1)
        _require(artifact_digest(_structure(matches[0])) == record.svg_text_digest)
    return mapping


class NativeFixedTextExport:
    """Invocation-local adapter consumed only by canonical convert_text."""
    def __init__(self, sources, receipts, canvas, manifest, *, source_manifests=None):
        _require(len(sources) == len(receipts))
        _require(source_manifests is None or len(source_manifests) == len(sources))
        self.pages, self.used, self.emitted = [], set(), {}
        self.canvas, self.manifest = canvas, manifest
        resolve_font_manifest(manifest)
        from services.svg_pptx_font_embedding import manifest_office_font_bindings
        self.office_font_bindings = manifest_office_font_bindings(manifest)
        for index, (source, receipt) in enumerate(zip(sources, receipts, strict=True)):
            binding = (receipt or {}).get("generated_template_frame", {})
            mapping = binding.get("native_fixed_text", {})
            if binding.get("schema_version") in {"svg-template-furniture/v2", "svg-template-furniture/v3"}:
                from services.svg_master_furniture import attested_svg_furniture
                attested_svg_furniture(source, receipt,
                    source_manifest=source_manifests[index] if source_manifests is not None else None,
                    width=canvas.width_px, height=canvas.height_px)
                _require(binding.get("font_manifest_digest") == manifest.digest
                         and bool(mapping or binding.get("dynamic_text_elements")))
                validate_mapping(source, mapping, canvas, manifest)
            else:
                _require(not mapping)
            self.pages.append(mapping)

    def convert(self, element, context):
        page = context.slide_num - 1
        _require(0 <= page < len(self.pages))
        value = self.pages[page].get(element.get("id"))
        if value is None:
            return None
        key = (page, element.get("id"))
        _require(key not in self.used and artifact_digest(_structure(element)) == value["svg_text_digest"])
        _require(context.translate_x == context.translate_y == 0 and context.scale_x == context.scale_y == 1
                 and context.transform_matrix == (1, 0, 0, 1, 0, 0) and context.opacity_multiplier == 1)
        _record, sp, body, bounds = validated_parts(value, self.canvas, self.manifest)
        shape = etree.Element(f"{{{P}}}sp", nsmap={"p": P, "a": A})
        nv = etree.SubElement(shape, f"{{{P}}}nvSpPr")
        shape_id = context.next_id()
        etree.SubElement(nv, f"{{{P}}}cNvPr", id=str(shape_id), name="Source fixed text")
        etree.SubElement(nv, f"{{{P}}}cNvSpPr", txBox="1")
        etree.SubElement(nv, f"{{{P}}}nvPr")
        shape.extend((deepcopy(sp), deepcopy(body)))
        self.used.add(key)
        self.emitted[key] = shape_id
        from svg_to_pptx.drawingml.context import ShapeResult
        return ShapeResult(xml=etree.tostring(shape, encoding="unicode"), bounds_emu=bounds)

    def verify(self, target):
        _require(self.used == {(index, key) for index, page in enumerate(self.pages) for key in page})
        with ZipFile(target) as archive:
            from services.source_content.pptx_package_parts import _relationship_map
            from services.source_content.pptx_typography import PptxTypographyResolver
            typography = PptxTypographyResolver(archive, relationship_map=_relationship_map)
            for (page, identity), shape_id in self.emitted.items():
                root = secure_xml(archive.read(f"ppt/slides/slide{page + 1}.xml"), part_name="fixed-text-readback.xml")
                matches = [shape for shape in root.iter(f"{{{P}}}sp")
                           if shape.find("p:nvSpPr/p:cNvPr", NS).get("id") == str(shape_id)]
                _require(len(matches) == 1)
                for ancestor in matches[0].iterancestors(f"{{{P}}}grpSp"):
                    transform = ancestor.find("p:grpSpPr/a:xfrm", NS)
                    _require(transform is not None and not transform.attrib)
                    _children(transform, ["off", "ext", "chOff", "chExt"])
                    _require([set(node.attrib) for node in transform] == [
                        {"x", "y"}, {"cx", "cy"}, {"x", "y"}, {"cx", "cy"}])
                    _require(all(len(node) == 0 for node in transform))
                    off, ext, child_off, child_ext = [dict(node.attrib) for node in transform]
                    _require({key: int(value) for key, value in off.items()} ==
                             {key: int(value) for key, value in child_off.items()})
                    _require({key: int(value) for key, value in ext.items()} ==
                             {key: int(value) for key, value in child_ext.items()}
                             and all(int(value) > 0 for value in ext.values()))
                _record, sp, body, _bounds = validated_parts(self.pages[page][identity], self.canvas, self.manifest)
                context = typography.shape_context(matches[0], part_name=f"ppt/slides/slide{page + 1}.xml")
                _validate_paragraph_defaults(body, context.paragraph_layout(matches[0].find("p:txBody/a:p", NS)))
                _validate_effective_run_styles(matches[0].find("p:txBody", NS), context)
                from services.svg_pptx_font_embedding import project_office_font_identity
                project_office_font_identity(body, self.office_font_bindings)
                _require(_structure(matches[0].find("p:spPr", NS)) == _structure(sp)
                         and _structure(matches[0].find("p:txBody", NS)) == _structure(body))
