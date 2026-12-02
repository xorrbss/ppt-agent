"""Offline admission-to-native proof; optional captured inputs never required in CI."""
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from lxml import etree
from pptx import Presentation
import pytest

from models.svg_template_frame import SvgTemplateFontAsset, SvgTemplatePackage
from services.svg_templates.frame import extract_template_package
from services.svg_templates.frame_attestation import template_furniture_receipt
from services.svg_templates.frame_composition import adapt_frame, compose_frame_svg
from services.svg_templates.frame_fonts import artifact_digest, bundled_font_assets, font_validation_scope
from services.svg_templates.frame_native_text import A, P, NS, NativeFixedTextExport, _structure, validated_parts
from services.svg_templates.generation import template_page_context
from services.svg_export_bundle import build_svg_export_bundle
from utils.hashing import canonical_json_digest
from workers.public_svg_pptx_convert import convert_pptx


def _bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def test_saved_template_page_rejoins_publication_manifest(monkeypatch):
    from services.generation_core.drivers.svg.publish import svg_slide_content
    from services.svg_document_mutations import validate_saved_template_pages
    from services.svg_templates import generation

    svg = '<svg xmlns="http://www.w3.org/2000/svg"/>'
    manifest = {"screenPlacement": {"sha256": "a" * 64}, "slideRevision": "revision-1"}
    payload = {"svg_content": svg, "quality": {}, "svgAssetManifest": manifest}
    content = svg_slide_content(payload, role="content", source="Slide title", pt_per_px=0.75)
    assert "svgAssetManifest" not in content["svgReceipt"]
    observed = []

    def validate(_snapshot, pages, outline):
        observed.append((pages[0][0]["svgAssetManifest"], outline.slides[0].content))

    monkeypatch.setattr(generation, "validate_template_publication", validate)
    slide = SimpleNamespace(index=0, content=content, svg_content=svg)
    validate_saved_template_pages({"svg_template": {"mode": "template-redesign"}}, [slide])
    assert observed == [(manifest, "Slide title")]


def _portable_source(path, family):
    deck = Presentation()
    deck.slide_width, deck.slide_height = 12192000, 6858000
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    # Independent physical reference: original header/footer boxes and explicit
    # layout are authored before extraction or converter code sees the fixture.
    for text, y, size in (("Fixed header", 182880, 1800), ("Fixed footer", 6400800, 1200)):
        shape = slide.shapes.add_textbox(457200, y, 7315200, 457200)
        sp = etree.fromstring(f'''<p:spPr xmlns:p="{P}" xmlns:a="{A}"><a:xfrm><a:off x="457200" y="{y}"/>
          <a:ext cx="7315200" cy="457200"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>''')
        body = etree.fromstring(f'''<p:txBody xmlns:p="{P}" xmlns:a="{A}"><a:bodyPr wrap="none" anchor="t"
          lIns="0" rIns="0" tIns="0" bIns="0"><a:noAutofit/></a:bodyPr><a:lstStyle/><a:p><a:pPr algn="l">
          <a:lnSpc><a:spcPct val="100000"/></a:lnSpc><a:spcBef><a:spcPts val="0"/></a:spcBef>
          <a:spcAft><a:spcPts val="0"/></a:spcAft></a:pPr><a:r><a:rPr sz="{size}" b="0" i="0">
          <a:solidFill><a:srgbClr val="202020"/></a:solidFill><a:latin typeface="{family}"/>
          <a:ea typeface="{family}"/><a:cs typeface="{family}"/></a:rPr><a:t>{text}</a:t></a:r></a:p></p:txBody>''')
        for old in list(shape._element):
            if old.tag in {f"{{{P}}}spPr", f"{{{P}}}txBody"}:
                shape._element.remove(old)
        shape._element.extend((sp, body))
    deck.save(path)


def _case(source_path, assets, output, actual_svg=None, frame_reviews=None,
          package_transform=None, composed_check=None, expected_fixed_family=None):
    before = source_path.read_bytes()
    package = extract_template_package(source_path, font_assets=assets, native_fixed_text_layout=True,
                                       frame_reviews=frame_reviews)
    assert package.schema_version.endswith("/v2") and package.compiler_version == "ooxml-frame/2"
    if package_transform is not None:
        package = package_transform(package)
    frame = package.frames[0]
    assert not any(issue.severity == "blocked" for issue in frame.issues)
    fixed = [element for element in frame.elements if element.kind == "text"]
    assert len(fixed) == 2
    adaptation = adapt_frame(frame, frame.source_canvas)
    assert adaptation.frame == frame
    changed_canvas = frame.source_canvas.model_copy(update={
        "physical_size": frame.source_canvas.physical_size.model_copy(update={"height_emu": 6858001})})
    with pytest.raises(ValueError, match="canvas_adaptation_unsupported"):
        adapt_frame(frame, changed_canvas)
    selection = {"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
                 "package": package.model_dump(mode="json"), "frame_map": {"1": frame.frame_id},
                 "adaptations": {frame.frame_id: adaptation.model_dump(mode="json")}}
    if frame.schema_version.endswith("/v3"):
        selection["template_pin"] = {"templateId": "00000000-0000-0000-0000-000000000001",
                                     "revision": 1, "digest": package.digest}
    selection["digest"] = canonical_json_digest(selection)
    snapshot = {"svg_template": selection}
    page = template_page_context(snapshot, 0, 1, "Slide title")
    family = frame.font_manifest.assets[0].family
    body_source = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
        f'<text id="body-test" x="300" y="300" font-family="{family}" font-size="24" fill="#202020">Body content</text></svg>')
    if actual_svg is not None:
        # The immutable old full SVG belongs to v1. Reuse only its unowned body
        # in a distinct future v2 composition; never retag the old pin/artifact.
        with pytest.raises(ValueError, match="furniture_mismatch"):
            template_furniture_receipt(actual_svg, snapshot, width=1280, height=720, index=0, count=1, page_context=page)
        actual_root = etree.fromstring(actual_svg.encode())
        body = next(node for node in actual_root if node.get("id") == "svg-system-template-body")
        body_root = etree.Element(actual_root.tag, attrib=dict(actual_root.attrib), nsmap=actual_root.nsmap)
        body_root.extend(deepcopy(list(body)))
        body_source = etree.tostring(body_root, encoding="unicode")
    source = compose_frame_svg(adaptation, body_source, dynamic_values={})
    if actual_svg is not None:
        assert source != actual_svg
    receipt = template_furniture_receipt(source, snapshot, width=1280, height=720, index=0, count=1, page_context=page)
    binding = receipt["generated_template_frame"]
    assert binding["schema_version"] == "svg-template-furniture/v" + frame.schema_version.rsplit("/v", 1)[1]
    if composed_check is not None:
        composed_check(package, source, snapshot, page, receipt)
    mapping = binding["native_fixed_text"]
    assert len(mapping) == 2
    claim = SimpleNamespace(expected_revision=1, presentation_id="offline-fixture")
    bundle_args = dict(claim=claim, slide_refs=[{"sha256": hashlib.sha256(source.encode()).hexdigest()}],
        source_digests=[hashlib.sha256(source.encode()).hexdigest()], notes=[""],
        canvas=frame.source_canvas.model_dump(mode="json"), export_format="pptx", font_embedding=True,
        assets=[None], font_manifest=frame.font_manifest)
    bundle = build_svg_export_bundle(**bundle_args, system_furniture=[receipt])
    bundle = json.loads(json.dumps(bundle))
    changed_authority = deepcopy(receipt)
    changed_value = changed_authority["generated_template_frame"]["native_fixed_text"][next(iter(mapping))]
    changed_sp = etree.fromstring(changed_value["sp_pr_xml"].encode())
    changed_off = changed_sp.find("a:xfrm/a:off", NS)
    changed_off.set("x", str(int(changed_off.get("x")) + 1))
    changed_value["sp_pr_xml"] = etree.tostring(changed_sp, encoding="unicode")
    # Keep the previous binding digest: the identity must hash the actual
    # native authority payload, not merely copy its claimed digest.
    assert bundle["canonicalExportIdentity"] != build_svg_export_bundle(
        **bundle_args, system_furniture=[changed_authority])["canonicalExportIdentity"]
    with pytest.raises(ValueError, match="binding_mismatch"):
        NativeFixedTextExport([source], [changed_authority], frame.source_canvas, frame.font_manifest)
    altered = deepcopy(receipt)
    altered["generated_template_frame"]["native_fixed_text"].pop(next(iter(mapping)))
    altered["generated_template_frame"]["binding_digest"] = artifact_digest({
        k: v for k, v in altered["generated_template_frame"].items() if k != "binding_digest"})
    assert bundle["canonicalExportIdentity"] != build_svg_export_bundle(
        **bundle_args, system_furniture=[altered])["canonicalExportIdentity"]
    with pytest.raises(ValueError, match="binding_mismatch"):
        NativeFixedTextExport([source], [altered], frame.source_canvas, frame.font_manifest)
    invalid = deepcopy(next(iter(mapping.values())))
    invalid["sp_pr_xml"] = invalid["sp_pr_xml"].replace("<a:noFill", '<a:noFill bad="1"', 1)
    invalid["digest"] = artifact_digest({k: v for k, v in invalid.items() if k != "digest"})
    with pytest.raises(ValueError, match="unsupported"):
        validated_parts(invalid, frame.source_canvas, frame.font_manifest)
    invalid_tail = deepcopy(next(iter(mapping.values())))
    invalid_tail["tx_body_xml"] = invalid_tail["tx_body_xml"].replace("</a:rPr>", "</a:rPr>hidden", 1)
    invalid_tail["digest"] = artifact_digest({k: v for k, v in invalid_tail.items() if k != "digest"})
    with pytest.raises(ValueError, match="unsupported"):
        validated_parts(invalid_tail, frame.source_canvas, frame.font_manifest)
    legacy_downgrade = package.model_dump(mode="json")
    legacy_downgrade.update(schema_version="svg-template-package/v1", compiler_version="ooxml-frame/1")
    with pytest.raises(ValueError, match="version_mismatch"):
        SvgTemplatePackage.model_validate(legacy_downgrade)
    output.mkdir()
    path = output / "slide-001.svg"
    path.write_text(source, encoding="utf-8")
    from services.svg_renderer import _template_manifest_materials
    _manifest, _entries, used = _template_manifest_materials(frame.font_manifest.model_dump(mode="json"), source)
    usage = {}
    for name, weight, _asset in used:
        usage.setdefault(name, set()).add(weight)
    target = output / "native.pptx"
    result = convert_pptx([path], target, [""], frame.source_canvas, font_embedding=True,
        font_manifest=bundle["fontManifest"], font_usage=usage, native_coverage_sources=[source],
        system_furniture=[bundle["slides"][0]["systemFurniture"]])
    assert result["nativeFixedText"] == {"schemaVersion": "svg-template-native-fixed-text-readback/v1", "converted": 2, "complete": True}
    assert result["genericNativeCoverageOoxml"]["passed"] is True
    with ZipFile(BytesIO(before)) as archive:
        original = etree.fromstring(archive.read("ppt/slides/slide1.xml"))
    if expected_fixed_family is not None:
        for face in original.iter():
            if face.tag in {f"{{{A}}}{script}" for script in ("latin", "ea", "cs")}:
                face.set("typeface", (expected_fixed_family.get(face.get("typeface"), face.get("typeface"))
                                      if isinstance(expected_fixed_family, dict) else expected_fixed_family))
    with ZipFile(target) as archive:
        native = etree.fromstring(archive.read("ppt/slides/slide1.xml"))
    verifier = NativeFixedTextExport([source], [receipt], frame.source_canvas, frame.font_manifest)
    verifier.used = {(0, key) for key in mapping}
    first_native = None
    for element in fixed:
        original_shape = next(shape for shape in original.iter(f"{{{P}}}sp")
            if shape.find("p:nvSpPr/p:cNvPr", NS).get("id") == element.source_shape_id)
        text = "".join(original_shape.find("p:txBody", NS).itertext()).strip()
        # Full native XML equality includes original EMU box/insets/anchor,
        # paragraph/run styling and text, with only the expected physical face projection.
        matches = [shape for shape in native.iter(f"{{{P}}}sp")
                   if shape.find("p:txBody", NS) is not None
                   and _structure(shape.find("p:txBody", NS)) == _structure(original_shape.find("p:txBody", NS))]
        assert text and len(matches) == 1
        assert _structure(matches[0].find("p:spPr", NS)) == _structure(original_shape.find("p:spPr", NS))
        verifier.emitted[(0, element.native_fixed_text.svg_text_id)] = int(matches[0].find("p:nvSpPr/p:cNvPr", NS).get("id"))
        first_native = first_native if first_native is not None else matches[0]
    if expected_fixed_family is not None:
        face = first_native.find("p:txBody/a:p/a:r/a:rPr/a:ea", NS)
        previous_face = face.get("typeface")
        face.set("typeface", "Unverified Office Face")
        wrong_face = output / "font-tampered.pptx"
        with ZipFile(target) as original_archive, ZipFile(wrong_face, "w") as changed_archive:
            for member in original_archive.infolist():
                changed_archive.writestr(member, etree.tostring(native) if member.filename == "ppt/slides/slide1.xml" else original_archive.read(member))
        with pytest.raises(ValueError, match="native_fixed_text"):
            verifier.verify(wrong_face)
        face.set("typeface", previous_face)
    group = next(first_native.iterancestors(f"{{{P}}}grpSp"))
    offset = group.find("p:grpSpPr/a:xfrm/a:off", NS)
    offset.set("x", str(int(offset.get("x")) + 1))
    tampered = output / "ancestor-tampered.pptx"
    with ZipFile(target) as original_archive, ZipFile(tampered, "w") as changed_archive:
        for member in original_archive.infolist():
            changed_archive.writestr(member, etree.tostring(native) if member.filename == "ppt/slides/slide1.xml"
                                    else original_archive.read(member.filename))
    with pytest.raises(ValueError, match="unsupported"):
        verifier.verify(tampered)
    # Generic unowned text must retain its existing converter result.
    generic = output / "generic.pptx"
    convert_pptx([path], generic, [""], frame.source_canvas, font_manifest=frame.font_manifest)
    def bodies(deck):
        with ZipFile(deck) as archive:
            root = etree.fromstring(archive.read("ppt/slides/slide1.xml"))
        return sorted(repr(_structure(shape.find("p:txBody", NS))) for shape in root.iter(f"{{{P}}}sp")
                      if shape.find("p:txBody", NS) is not None and not any(
                          _structure(shape.find("p:txBody", NS)) == _structure(original_shape.find("p:txBody", NS))
                          for original_shape in original.iter(f"{{{P}}}sp")))
    # Match unowned text by content, because fixed text intentionally differs.
    generic_bodies = bodies(generic)
    assert all(body in generic_bodies for body in bodies(target))
    adapter = NativeFixedTextExport([source], [receipt], frame.source_canvas, frame.font_manifest)
    from svg_to_pptx.drawingml.context import ConvertContext
    text_node = next(node for node in etree.fromstring(source.encode()).iter() if node.get("id") in mapping)
    with pytest.raises(ValueError, match="unsupported"):
        adapter.convert(text_node, ConvertContext(translate_x=1))
    assert adapter.convert(text_node, ConvertContext()) is not None
    with pytest.raises(ValueError, match="unsupported"):
        adapter.convert(text_node, ConvertContext())
    with pytest.raises(ValueError, match="unsupported"):
        adapter.verify(target)
    assert source_path.read_bytes() == before
    return {"source_sha256": hashlib.sha256(before).hexdigest(), "package_digest": package.digest,
            "frame_digest": frame.digest, "font_manifest_digest": frame.font_manifest.digest,
            "svg_sha256": hashlib.sha256(source.encode()).hexdigest(), "binding_digest": binding["binding_digest"],
            "canonical_export_identity": bundle["canonicalExportIdentity"],
            "native_pptx_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "native_pptx_path": str(target), "fixed_text_count": len(fixed), "geometry_error_emu": 0,
            "canonical_product_artifact": False, "office_visual_acceptance": False}


def _declared_font_export_contract(tmp_path):
    """Read native runs back: verified custom aliases keep Hangul in their face."""
    from fontTools.ttLib import TTFont
    from services.document_canvas import document_canvas_for_orientation
    from services.svg_templates.frame_fonts import (
        build_font_manifest, font_asset_from_bytes, verify_font_asset,
    )
    from workers.public_svg_pptx_convert import VENDOR_ROOT, converter_digest, converter_source_state
    from services.verifier_revisions import CONVERTER_LEDGER

    family, alias = "Declared Korean Family", "Declared Korean 4 Regular"
    bold_alias = "Declared Korean 7 Bold"
    assets = []
    for asset in bundled_font_assets():
        if asset.weight not in {400, 700}:
            continue
        with TTFont(BytesIO(verify_font_asset(asset))) as font:
            for record in font["name"].names:
                if record.nameID in {1, 16}:
                    legacy = bold_alias if asset.weight == 700 else alias
                    record.string = (family if record.nameID == 16 else legacy).encode(record.getEncoding())
            assert ord("한") in font.getBestCmap() and ord("글") in font.getBestCmap()
            assert ord("🧬") not in font.getBestCmap()
            if asset.weight == 700:
                for table in font["cmap"].tables:
                    if table.isUnicode():
                        table.cmap.pop(ord("글"), None)
            content = BytesIO()
            font.save(content)
        assets.append(font_asset_from_bytes(content.getvalue()))
    assert {asset.weight for asset in assets} == {400, 700}
    regular = build_font_manifest(tuple(asset for asset in assets if asset.weight == 400))
    incomplete = build_font_manifest(tuple(assets))
    canvas = document_canvas_for_orientation("landscape")
    cases = [(family, "한글 ABC"), (alias.lower(), "한글 ABC"),
             (family, "한글 ABC🧬"), (family, "한 ABC")]
    source = tmp_path / "declared-font.svg"
    source.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas.width_px}" '
        f'height="{canvas.height_px}" viewBox="0 0 {canvas.width_px} {canvas.height_px}">'
        + "".join(f'<text x="80" y="{100 + index * 70}" font-family="{name}" '
                  f'font-size="24">{text}</text>' for index, (name, text) in enumerate(cases))
        + '</svg>', encoding="utf-8")
    for label, manifest, expected in (
        ("declared", regular, [alias, alias, "Microsoft YaHei", alias]),
        ("partial", incomplete, ["Microsoft YaHei", alias, "Microsoft YaHei", alias]),
        ("unregistered", None, ["Microsoft YaHei"] * 4),
    ):
        target = tmp_path / f"{label}.pptx"
        convert_pptx([source], target, [""], canvas, font_manifest=manifest)
        with ZipFile(target) as archive:
            slide = etree.fromstring(archive.read("ppt/slides/slide1.xml"))
        runs = slide.findall(".//a:r", NS)
        assert [run.find("a:t", NS).text for run in runs] == [text for _, text in cases]
        assert [run.find("a:rPr/a:latin", NS).get("typeface") for run in runs] == (
            [name for name, _ in cases] if manifest is None else [alias] * len(cases))
        assert [run.find("a:rPr/a:ea", NS).get("typeface") for run in runs] == expected

    # Native chart defaults own cached category/series text, not DrawingML runs.
    from svg_to_pptx.conversion_context import ConversionContext, scoped_conversion_context
    from svg_to_pptx.native_objects.chart_data import _chart_data
    from svg_to_pptx.native_objects.chart_xml import _chart_xml
    from svg_to_pptx.native_objects.chart_style import _resolve_declared_chart_fonts
    from workers.public_svg_pptx_convert import _declared_font_coverage
    from xml.etree import ElementTree as StdET

    @scoped_conversion_context
    def chart_xml(payload, *, conversion_context=None):
        return _chart_xml(StdET.fromstring('<g/>'), payload, chart_rels_id='rId1',
                          chart_data=_chart_data(payload))

    chart_payload = dict(type='column', categories=['한', 'ABC'],
        series=[dict(name='ABC', values=[1, 2])], title='한 ABC', font_family=family,
        data_labels=dict(show_value=True, bold=True), plot_layout=dict(x=.1, y=.2, w=.8, h=.6))
    chart_context = ConversionContext(declared_font_coverage=_declared_font_coverage(incomplete))
    original_chart = etree.fromstring(chart_xml(chart_payload))
    declared_chart = etree.fromstring(chart_xml(chart_payload, conversion_context=chart_context))
    chart_props = declared_chart.xpath('//a:rPr[a:latin]|//a:defRPr[a:latin]', namespaces=NS)
    assert any(node.get('b') == '1' for node in chart_props)
    assert any(node.get('b') != '1' for node in chart_props)
    assert {node.find('a:ea', NS).get('typeface') for node in chart_props} == {family}
    # Only EA typefaces change: chart geometry, caches, text and bold flags are exact.
    normalized_chart = deepcopy(declared_chart)
    for node in normalized_chart.findall('.//a:ea', NS):
        node.set('typeface', 'Microsoft YaHei')
    assert etree.tostring(normalized_chart, method='c14n') == etree.tostring(original_chart, method='c14n')
    for missing in ('한글', '한🧬'):
        insufficient = {**chart_payload, 'categories': [missing, 'ABC']}
        assert chart_xml(insufficient, conversion_context=chart_context) == chart_xml(insufficient)
    @scoped_conversion_context
    def empty_chart(*, conversion_context=None):
        return _resolve_declared_chart_fonts(b'<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"/>')
    assert empty_chart(conversion_context=chart_context) == empty_chart()

    # Actual embedded bytes and regular/bold slots retain their original identities.
    from services.svg_pptx_font_embedding import embed_trusted_fonts
    embedded = tmp_path / "declared-native-table.pptx"
    _portable_source(embedded, family)
    deck = Presentation(embedded)
    table = deck.slides[0].shapes.add_table(1, 2, 457200, 914400, 7315200, 457200).table
    for index in range(2):
        run = table.cell(0, index).text_frame.paragraphs[0].add_run()
        run.text, run.font.name, run.font.bold = "한 ABC", family, bool(index)
        for script in ("ea", "cs"):
            etree.SubElement(run._r.get_or_add_rPr(), f"{{{A}}}{script}", typeface=family)
    # A run without its own b flag must use the paragraph's explicit default.
    paragraph = table.cell(0, 1).text_frame.paragraphs[0]
    default = etree.SubElement(paragraph._p.get_or_add_pPr(), f"{{{A}}}defRPr", b="1")
    for script in ("latin", "ea", "cs"):
        etree.SubElement(default, f"{{{A}}}{script}", typeface=family)
    paragraph.runs[0]._r.get_or_add_rPr().attrib.pop("b")
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    native_chart_data = CategoryChartData()
    native_chart_data.categories = chart_payload['categories']
    native_chart_data.add_series('ABC', [1, 2])
    native_chart = deck.slides[0].shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED,
        457200, 1828800, 4572000, 2743200, native_chart_data)
    native_chart.chart.part._element = declared_chart
    deck.save(embedded)
    with ZipFile(embedded) as archive:
        original_slide = etree.fromstring(archive.read("ppt/slides/slide1.xml"))
    identity = {}
    digests = embed_trusted_fonts(embedded, font_manifest=incomplete, font_usage={family: {400, 700}},
                                 subset=False, font_identity_readback=identity)
    assert set(digests) == {asset.digest for asset in assets}
    assert identity["fontManifestDigest"] == incomplete.digest
    with ZipFile(embedded) as archive:
        mapped_slide = etree.fromstring(archive.read("ppt/slides/slide1.xml"))
        mapped_chart = etree.fromstring(archive.read('ppt/charts/chart1.xml'))
        mapped_props = mapped_chart.xpath('//a:rPr[a:latin]|//a:defRPr[a:latin]', namespaces=NS)
        for props in mapped_props:
            expected_face = bold_alias if props.get('b') == '1' else alias
            assert props.find('a:latin', NS).get('typeface') == expected_face
            assert props.find('a:ea', NS).get('typeface') == expected_face
        presentation = etree.fromstring(archive.read("ppt/presentation.xml"))
        embedded_fonts = presentation.findall("p:embeddedFontLst/p:embeddedFont", NS)
        assert {(font.find("p:font", NS).get("typeface"), etree.QName(font[1]).localname)
                for font in embedded_fonts} == {(alias, "regular"), (bold_alias, "bold")}
        assert {archive.read(name) for name in archive.namelist() if name.startswith("ppt/fonts/")} == {
            verify_font_asset(asset) for asset in assets}
    original_nodes, mapped_nodes = list(original_slide.iter()), list(mapped_slide.iter())
    assert len(original_nodes) == len(mapped_nodes)
    for old, new in zip(original_nodes, mapped_nodes, strict=True):
        assert old.tag == new.tag and old.text == new.text
        if "typeface" in old.attrib:
            assert new.get("typeface") in {alias, bold_alias}
            old.set("typeface", new.get("typeface"))
        assert dict(old.attrib) == dict(new.attrib)
    table_runs = mapped_slide.findall(".//a:tbl//a:r", NS)
    assert [run.find("a:rPr/a:latin", NS).get("typeface") for run in table_runs] == [alias, bold_alias]
    assert mapped_slide.find(".//a:tbl//a:defRPr/a:ea", NS).get("typeface") == bold_alias
    fixed_source = tmp_path / "declared-fixed-source.pptx"
    _portable_source(fixed_source, family)
    _case(fixed_source, regular.assets, tmp_path / "declared-fixed", expected_fixed_family=alias)

    from svg_to_pptx.conversion_context import ConversionContext
    from svg_to_pptx.drawingml.utils import parse_font_family, resolve_text_run_fonts
    supplied = {family: {ord("한")}}
    context = ConversionContext(declared_font_coverage=supplied)
    supplied[family].clear()
    assert context.declared_font_coverage[family.casefold()] == frozenset({ord("한")})
    with pytest.raises(TypeError):
        context.declared_font_coverage[family.casefold()] = frozenset()
    assert resolve_text_run_fonts("한", parse_font_family(family))["ea"] == "Microsoft YaHei"
    invalid = regular.model_copy(update={"digest": "sha256:" + "0" * 64})
    with pytest.raises(ValueError, match="font_manifest_digest_mismatch"):
        convert_pptx([source], tmp_path / "invalid.pptx", [""], canvas, font_manifest=invalid)

    state = converter_source_state()  # Includes every manifest-covered executed byte.
    assert CONVERTER_LEDGER.current == "svg-pptx-converter/4"
    assert CONVERTER_LEDGER.revision_of(state) == CONVERTER_LEDGER.current
    assert converter_digest() == CONVERTER_LEDGER.derived_identity(CONVERTER_LEDGER.current)
    manifest = json.loads((VENDOR_ROOT / "MANIFEST.json").read_text())
    patch = Path(__file__).parents[4] / "compatibility/slide-master/patches/declared-font-coverage-1.patch"
    assert hashlib.sha256(patch.read_bytes()).hexdigest() == manifest["patches"][patch.name]
    chart_patch = patch.with_name('declared-chart-font-coverage-1.patch')
    assert hashlib.sha256(chart_patch.read_bytes()).hexdigest() == manifest['patches'][chart_patch.name]



def _named_weight_export_contract(tmp_path):
    """Verified intrinsic weights survive admission, dynamic and native export."""
    from fontTools.ttLib import TTFont
    from services.document_canvas import document_canvas_for_orientation
    from services.svg_templates.frame_fonts import build_font_manifest, font_asset_from_bytes, verify_font_asset
    from services.svg_templates.font_admission import validate_template_export_fonts
    from services.svg_pptx_font_embedding import project_office_svg_text, embed_trusted_fonts

    family = "Metadata Weighted Family"
    aliases = {400: "Metadata Base", 500: "Metadata Medium", 700: "Metadata Bold", 800: "Metadata Heavy"}
    base = next(asset for asset in bundled_font_assets() if asset.weight == 400)
    assets = []
    for weight, legacy in aliases.items():
        with TTFont(BytesIO(verify_font_asset(base))) as font:
            font["OS/2"].usWeightClass = weight
            for record in font["name"].names:
                value = legacy if record.nameID == 1 else family if record.nameID == 16 else None
                if record.nameID in {2, 17}:
                    value = legacy.removeprefix("Metadata ")
                if value is not None:
                    record.string = value.encode(record.getEncoding())
            content = BytesIO()
            font.save(content)
        assets.append(font_asset_from_bytes(content.getvalue()))
    manifest = build_font_manifest(tuple(assets))
    assert validate_template_export_fonts(manifest) == manifest
    canvas = document_canvas_for_orientation("landscape")
    source = tmp_path / "named-weights.svg"
    source.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas.width_px}" height="{canvas.height_px}" viewBox="0 0 {canvas.width_px} {canvas.height_px}">'
        + ''.join(f'<text x="80" y="{100 + i * 70}" font-family="{family}" font-weight="{weight}" '
                  f'font-size="24"><tspan>Face {weight}</tspan></text>' for i, weight in enumerate(aliases))
        + f'<text x="80" y="400" style="font-family:{family};font-weight:bold;font-size:24px">Explicit bold</text></svg>',
        encoding="utf-8")
    canonical = source.read_bytes()
    target = tmp_path / "named-weights.pptx"
    convert_pptx([source], target, [""], canvas, font_manifest=manifest)
    digests = embed_trusted_fonts(target, font_manifest=manifest,
        font_usage={family: set(aliases)}, subset=False)
    assert source.read_bytes() == canonical
    assert set(digests) == {asset.digest for asset in assets}
    with ZipFile(target) as archive:
        slide = etree.fromstring(archive.read("ppt/slides/slide1.xml"))
        runs = slide.findall(".//a:r", NS)
        assert [run.find("a:rPr/a:latin", NS).get("typeface") for run in runs] == [
            aliases[400], aliases[500], aliases[700], aliases[800], aliases[700]]
        assert [run.find("a:rPr", NS).get("b") == "1" for run in runs] == [False, False, True, False, True]
        assert {archive.read(name) for name in archive.namelist() if name.startswith("ppt/fonts/")} == {
            verify_font_asset(asset) for asset in assets}
    conflict = canonical.decode().replace('font-weight="500"', 'font-weight="500" style="font-weight:bold"')
    with pytest.raises(ValueError, match="font_weight_conflict"):
        project_office_svg_text(conflict, manifest)
    explicit_wrong_face = canonical.decode().replace(f'font-family="{family}" font-weight="800"',
        f'font-family="{aliases[800]}" font-weight="bold"')
    with pytest.raises(ValueError, match="font_unavailable"):
        project_office_svg_text(explicit_wrong_face, manifest)
    no_named_faces = []
    for asset in assets:
        if asset.weight != 500:
            continue
        with TTFont(BytesIO(verify_font_asset(asset))) as font:
            for record in font["name"].names:
                if record.nameID == 1:
                    record.string = family.encode(record.getEncoding())
            content = BytesIO()
            font.save(content)
        no_named_faces.append(font_asset_from_bytes(content.getvalue()))
    with pytest.raises(ValueError, match="font_face_unsupported"):
        validate_template_export_fonts(build_font_manifest(tuple(no_named_faces)))
    with TTFont(BytesIO(verify_font_asset(assets[1]))) as font:
        for record in font["name"].names:
            if record.nameID == 1:
                record.string = aliases[800].encode(record.getEncoding())
        content = BytesIO()
        font.save(content)
    collision = font_asset_from_bytes(content.getvalue())
    with pytest.raises(ValueError, match="font_face_conflict"):
        validate_template_export_fonts(build_font_manifest((collision, assets[3])))
    from fontTools.ttLib import TTCollection
    collection = TTCollection()
    collection.fonts = [TTFont(BytesIO(verify_font_asset(assets[1])))]
    content = BytesIO()
    collection.save(content)
    ttc = font_asset_from_bytes(content.getvalue(), collection_index=0)
    with pytest.raises(ValueError, match="font_face_unsupported"):
        validate_template_export_fonts(build_font_manifest((ttc,)))

    # Native policy verifies original source before a500/800-weight header is projected.
    from tests.unit.test_svg_native_objects_export_scene import _chart_group, _chart_object, _table_group, _table_object, _sidecar
    from services.generation_core.drivers.svg.export_native_wire import PageNativeObjects
    from services.svg_source_charts import SOURCE_CHART_CONTRACT, chart_semantics
    from services.source_content.digests import digest_json
    from services.svg_contract import source_digest
    object_paths, pages, originals = [], [], []
    for index, (group, item) in enumerate(((_chart_group("weighted-chart", "Chart"), _chart_object("weighted-chart", "Chart")),
                                          (_table_group("weighted-table"), _table_object("weighted-table")))):
        object_source = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas.width_px}" height="{canvas.height_px}" '
            f'viewBox="0 0 {canvas.width_px} {canvas.height_px}"><text x="80" y="60" font-family="{family}" '
            f'font-size="24" font-weight="{800 if index == 0 else 500}">Header</text>'
            + group.replace('Noto Sans KR', family) + '</svg>')
        path = tmp_path / f"weighted-object-{index}.svg"
        path.write_text(object_source, encoding="utf-8")
        page = _sidecar(item)
        if index == 0:
            chart = page.sidecar.by_id()["weighted-chart"]
            policy = {"contract": SOURCE_CHART_CONTRACT, "svgDigest": source_digest(object_source),
                      "charts": [{"id": chart.id, "numericDigest": digest_json(chart_semantics(chart.payload))}]}
            page = PageNativeObjects(sidecar=page.sidecar, source_chart_policy=policy)
        object_paths.append(path)
        originals.append(object_source)
        pages.append(page)
    readback = convert_pptx(object_paths, tmp_path / "weighted-native-objects.pptx", ["", ""], canvas,
        font_manifest=manifest, font_embedding=True, native_objects=pages, native_coverage_sources=originals)
    assert readback["nativeObjects"]["native"] == 2 and readback["nativeObjects"]["fellBack"] == 0
    assert readback["genericNativeCoverageOoxml"]["passed"] is True
    assert [path.read_text(encoding="utf-8") for path in object_paths] == originals
    tampered = tmp_path / "weighted-object-tampered.svg"
    tampered.write_text(originals[0].replace('Header', 'Changed'), encoding="utf-8")
    with pytest.raises(ValueError, match="source_chart_export_svg_mismatch"):
        convert_pptx([tampered], tmp_path / "weighted-native-rejected.pptx", [""], canvas,
            font_manifest=manifest, native_objects=pages[:1])

    native_source = tmp_path / "named-fixed-source.pptx"
    _portable_source(native_source, family)
    deck = Presentation(native_source)
    paragraph = deck.slides[0].shapes[0]._element.find("p:txBody/a:p", NS)
    first = paragraph.find("a:r", NS)
    for index, weight in enumerate((500, 800, 700)):
        run = first if index == 0 else deepcopy(first)
        for face in run.find("a:rPr", NS):
            if face.tag in {f"{{{A}}}{script}" for script in ("latin", "ea", "cs")}:
                face.set("typeface", aliases[weight])
        run.find("a:t", NS).text = f"Native{weight}"
        if index:
            paragraph.append(run)
    deck.save(native_source)
    _case(native_source, tuple(assets), tmp_path / "named-native-fixed",
          expected_fixed_family={family: aliases[400], **{name: name for name in aliases.values()}})


def test_native_fixed_text_post_admission_normalization(tmp_path):
    from models.svg_template_frame import SvgTemplateNativeFixedText, SvgTemplateNativeFixedTextNormalization
    from services.svg_templates.frame_fonts import bytes_digest
    from services.svg_templates.frame_normalization import normalize_native_fixed_text_body
    from services.svg_templates.frame_ooxml import _normalize_admitted_native_text

    legacy = Path(__file__).parents[1] / "fixtures/svg_template_native/legacy-v1-package.json"
    stored = legacy.read_bytes()
    assert _bytes(SvgTemplatePackage.model_validate_json(stored).model_dump(mode="json")) == stored
    assets = tuple(asset for asset in bundled_font_assets() if asset.weight == 400)
    source = tmp_path / "normalization-source.pptx"
    _portable_source(source, assets[0].family)
    with font_validation_scope():
        package = extract_template_package(source, font_assets=assets, native_fixed_text_layout=True)
        fixed = [element.native_fixed_text for frame in package.frames for element in frame.elements
                 if element.native_fixed_text is not None]
        assert fixed
        native = fixed[0]
        legacy_payload = native.model_dump(mode="json")
        assert "normalization_receipt" not in legacy_payload
        assert native.digest == bytes_digest(_bytes({key: value for key, value in legacy_payload.items() if key != "digest"}))
        assert _normalize_admitted_native_text(native, package.source_canvas, package.font_manifest) is native
        assert SvgTemplateNativeFixedText.model_validate(legacy_payload).model_dump(mode="json") == legacy_payload

        body = etree.fromstring(native.tx_body_xml.encode())
        properties = body.find("a:p/a:r/a:rPr", NS)
        properties.set("u", "none")
        properties.insert(1, etree.Element(f"{{{A}}}uFillTx"))
        original = etree.tostring(body)
        normalized, receipt = normalize_native_fixed_text_body(body)
        assert receipt.removal_count == 1
        assert etree.tostring(body) == original
        expected = deepcopy(body)
        expected.find("a:p/a:r/a:rPr", NS).remove(expected.find("a:p/a:r/a:rPr/a:uFillTx", NS))
        assert etree.tostring(normalized) == etree.tostring(expected)
        assert normalized.find("a:p/a:r/a:rPr", NS).get("u") == "none"
        assert normalize_native_fixed_text_body(normalized)[1].removal_count == 0

        # Each exception remains byte-identical, including duplicates and other underline modes.
        for case in ("duplicate", "attribute", "child", "text", "tail", "underline", "implicit", "run"):
            changed = deepcopy(body)
            props = changed.find("a:p/a:r/a:rPr", NS)
            candidate = props.find("a:uFillTx", NS)
            if case == "duplicate":
                props.append(deepcopy(candidate))
            elif case == "attribute":
                candidate.set("unexpected", "1")
            elif case == "child":
                etree.SubElement(candidate, f"{{{A}}}noFill")
            elif case in {"text", "tail"}:
                setattr(candidate, case, "unexpected")
            elif case == "underline":
                props.set("u", "sng")
            elif case == "implicit":
                props.attrib.pop("u")
            else:
                etree.SubElement(props.getparent(), f"{{{A}}}t")
            unchanged, skipped = normalize_native_fixed_text_body(changed)
            assert skipped.removal_count == 0
            assert etree.tostring(unchanged) == etree.tostring(changed)

        marked = native.model_copy(update={"tx_body_xml": original.decode()})
        marked = marked.model_copy(update={"digest": artifact_digest(marked)})
        # Integrated source admission accepts only the explicit neutral form.
        validated_parts(marked, package.source_canvas, package.font_manifest)
        result = _normalize_admitted_native_text(marked, package.source_canvas, package.font_manifest)
        validated_parts(result, package.source_canvas, package.font_manifest)
        evidence = result.normalization_receipt
        assert isinstance(evidence, SvgTemplateNativeFixedTextNormalization)
        assert evidence.legacy_digest == marked.digest and evidence.removal_count == 1
        assert evidence.source_tx_body_digest == bytes_digest(original)
        assert evidence.normalized_tx_body_digest == bytes_digest(result.tx_body_xml.encode())
        assert result.source_xml_digest == marked.source_xml_digest
        assert result.source_digest == marked.source_digest
        assert result.digest == artifact_digest(result) and result.digest != marked.digest
        assert SvgTemplateNativeFixedText.model_validate_json(result.model_dump_json()) == result


def test_native_fixed_text_versioned_contract(tmp_path):
    legacy = Path(__file__).parents[1] / "fixtures/svg_template_native/legacy-v1-package.json"
    stored = legacy.read_bytes()
    assert hashlib.sha256(stored).hexdigest() == "47b97c607a0cc6ba880eb8d0b6283143f7cacfec55e66ce9fa70f05a48b5d0f2"
    assert _bytes(SvgTemplatePackage.model_validate_json(stored).model_dump(mode="json")) == stored
    assets = tuple(asset for asset in bundled_font_assets() if asset.weight == 400)
    assert len(assets) == 1
    source = tmp_path / "source.pptx"
    _portable_source(source, assets[0].family)
    with font_validation_scope():
        _declared_font_export_contract(tmp_path)
        _named_weight_export_contract(tmp_path)
        results = {"portable": _case(source, assets, tmp_path / "portable")}
        baseline_path = os.environ.get("PPT_AGENT_NATIVE_FIXED_TEXT_CAPTURED_BASELINE")
        source_path = os.environ.get("PPT_AGENT_NATIVE_FIXED_TEXT_CAPTURED_SOURCE")
        if baseline_path or source_path:
            assert baseline_path and source_path
            baseline_bytes = Path(baseline_path).read_bytes()
            assert hashlib.sha256(baseline_bytes).hexdigest() == "b1442cfb9574c94a2948e17364f96572ce897c829f2a56e8ef2f0ff3346b2edb"
            baseline = json.loads(baseline_bytes)
            package = baseline["presentation"]["theme"]["svg"]["styleSnapshot"]["svg_template"]["package"]
            assert _bytes(SvgTemplatePackage.model_validate(package).model_dump(mode="json", by_alias=True)) == _bytes(package)
            source_path = Path(source_path)
            assert hashlib.sha256(source_path.read_bytes()).hexdigest() == "e30208cf62b6ffcdb2d5e70e57bc41e49361493441355e4a6619c7b5a3a12618"
            svg = baseline["slides"][0]["svg_content"]
            assert hashlib.sha256(svg.encode()).hexdigest() == "4f51876efcbcad0f45fa5337af4986da031d1ce8632b1a846c5272e27f0fb7f9"
            captured_assets = tuple(SvgTemplateFontAsset.model_validate(asset) for asset in package["font_manifest"]["assets"])
            frame = package["frames"][0]
            reviews = {frame["frame_id"]: {"fixed_shape_ids": [element["source_part"] + "#" + element["source_shape_id"]
                for element in frame["elements"] if element["kind"] == "text"],
                "body_region": frame["body_region"], "role": frame["role"]}}
            results["captured"] = _case(source_path, captured_assets, tmp_path / "captured", actual_svg=svg, frame_reviews=reviews)
            assert results["captured"]["package_digest"] != package["digest"]
            assert Path(baseline_path).read_bytes() == baseline_bytes
        proof_path = os.environ.get("PPT_AGENT_NATIVE_FIXED_TEXT_PROOF_OUTPUT")
        if proof_path:
            with Path(proof_path).open("x", encoding="utf-8") as stream:
                json.dump({"schema_version": "native-fixed-text-offline-contract-proof/v1", "cases": results,
                           "old_pin_reinterpreted": False, "live_execution": False}, stream, indent=2)


def test_native_fixed_text_preserves_only_explicit_neutral_ooxml_forms(tmp_path):
    from services.svg_templates.frame_native_text import _validate_neutral_shape_style
    from services.svg_templates.frame_normalization import normalize_native_fixed_text_body
    from services.svg_templates.frame_fonts import bytes_digest

    assets = tuple(asset for asset in bundled_font_assets() if asset.weight == 400)
    source = tmp_path / "neutral.pptx"
    _portable_source(source, assets[0].family)
    deck = Presentation(source)
    shape = deck.slides[0].shapes[0]
    body = shape._element.find("p:txBody", NS)
    body.remove(body.find("a:lstStyle", NS))
    paragraph = body.find("a:p", NS)
    end = deepcopy(paragraph.find("a:r/a:rPr", NS))
    end.tag = f"{{{A}}}endParaRPr"
    paragraph.append(end)
    for props in (paragraph.find("a:r/a:rPr", NS), end):
        props.set("u", "none")
        props.insert(1, etree.Element(f"{{{A}}}effectLst"))
        props.insert(2, etree.Element(f"{{{A}}}uFillTx"))
    style = etree.Element(f"{{{P}}}style")
    for name in ("lnRef", "fillRef", "effectRef"):
        etree.SubElement(style, f"{{{A}}}" + name, idx="0")
    etree.SubElement(style, f"{{{A}}}fontRef", idx="minor")
    shape._element.insert(shape._element.index(body), style)
    shape_id = str(shape.shape_id)
    deck.save(source)
    original = source.read_bytes()
    with ZipFile(BytesIO(original)) as package:
        root = etree.fromstring(package.read("ppt/slides/slide1.xml"))
        actual = next(item for item in root.findall("p:cSld/p:spTree/p:sp", NS)
                      if item.find("p:nvSpPr/p:cNvPr", NS).get("id") == shape_id)
        expected_sp = etree.tostring(actual.find("p:spPr", NS), encoding="unicode", with_tail=False)
        expected_body = etree.tostring(actual.find("p:txBody", NS), encoding="unicode", with_tail=False)
    with font_validation_scope():
        extracted = extract_template_package(source, font_assets=assets, native_fixed_text_layout=True)
        frame = extracted.frames[0]
        assert not any(issue.severity == "blocked" for issue in frame.issues)
        record = next(element.native_fixed_text for element in frame.elements if element.source_shape_id == shape_id)
        expected_normalized, normalized_receipt = normalize_native_fixed_text_body(etree.fromstring(expected_body.encode()))
        assert record.sp_pr_xml == expected_sp
        assert record.tx_body_xml == etree.tostring(expected_normalized, encoding="unicode", with_tail=False)
        assert normalized_receipt.removal_count == record.normalization_receipt.removal_count == 1
        assert record.normalization_receipt.source_tx_body_digest == bytes_digest(expected_body.encode())
        assert record.source_xml_digest == bytes_digest(etree.tostring(actual, method="c14n"))
        admitted = record.model_copy(update={"tx_body_xml": expected_body, "normalization_receipt": None})
        assert record.normalization_receipt.legacy_digest == artifact_digest(admitted)
        assert record.tx_body_xml.count("uFillTx") == 1  # Paragraph-end marker is preserved.
        assert source.read_bytes() == original
        restored = SvgTemplatePackage.model_validate_json(extracted.model_dump_json())
        assert restored.digest == extracted.digest and restored.frames[0].digest == frame.digest
        validated_parts(record, frame.source_canvas, frame.font_manifest)
        for variant in ("active_underline", "inherited_underline", "nonempty_effect", "attributed_effect", "nonempty_underline_fill"):
            changed = etree.fromstring(expected_body.encode())
            props = changed.find("a:p/a:r/a:rPr", NS)
            if variant == "active_underline":
                props.set("u", "sng")
            elif variant == "inherited_underline":
                props.attrib.pop("u")
            elif variant == "nonempty_effect":
                etree.SubElement(props.find("a:effectLst", NS), f"{{{A}}}noFill")
            elif variant == "attributed_effect":
                props.find("a:effectLst", NS).set("name", "hidden")
            else:
                etree.SubElement(props.find("a:uFillTx", NS), f"{{{A}}}noFill")
            invalid = record.model_copy(update={"tx_body_xml": etree.tostring(changed, encoding="unicode", with_tail=False), "digest": ""})
            invalid = invalid.model_copy(update={"digest": artifact_digest(invalid)})
            with pytest.raises(ValueError, match="svg_template_native_fixed_text_unsupported"):
                validated_parts(invalid, frame.source_canvas, frame.font_manifest)
    for reference in range(3):
        invalid_style = deepcopy(style)
        invalid_style[reference].set("idx", "1")
        with pytest.raises(ValueError, match="svg_template_native_fixed_text_unsupported"):
            _validate_neutral_shape_style(invalid_style)


def test_native_export_font_rebinding_preserves_original_authority(tmp_path):
    from services.svg_templates.frame_attestation import rebind_template_furniture_font_manifest, rebind_template_asset_furniture
    from services.svg_templates.frame_fonts import build_font_manifest

    assets = bundled_font_assets()
    regular = next(asset for asset in assets if asset.weight == 400)
    bold = next(asset for asset in assets if asset.family == regular.family and asset.weight == 700)
    source = tmp_path / "font-authority.pptx"
    _portable_source(source, regular.family)

    def materials(package):
        frame = package.frames[0]
        adaptation = adapt_frame(frame, frame.source_canvas)
        selection = {"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
                     "package": package.model_dump(mode="json"), "frame_map": {"1": frame.frame_id},
                     "adaptations": {frame.frame_id: adaptation.model_dump(mode="json")}}
        selection["digest"] = canonical_json_digest(selection)
        snapshot = {"svg_template": selection}
        page = template_page_context(snapshot, 0, 1, "## Current page")
        body = ('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
                f'<text id="body-export-probe" x="300" y="300" font-family="{regular.family}" '
                'font-size="24" fill="#202020">Body content</text></svg>')
        svg = compose_frame_svg(adaptation, body, dynamic_values=page["dynamic_values"])
        receipt = template_furniture_receipt(svg, snapshot, width=1280, height=720, index=0, count=1, page_context=page)
        return frame, snapshot, svg, receipt

    with font_validation_scope():
        package = extract_template_package(source, font_assets=(regular,), native_fixed_text_layout=True)
        frame, snapshot, svg, receipt = materials(package)
        original = deepcopy(receipt)
        target = build_font_manifest((regular, bold), required_families=frame.font_manifest.required_families)
        with pytest.raises(ValueError, match="svg_template_native_fixed_text_unsupported"):
            NativeFixedTextExport([svg], [receipt], frame.source_canvas, target)
        rebound = rebind_template_furniture_font_manifest(svg, snapshot, receipt, target)
        NativeFixedTextExport([svg], [rebound], frame.source_canvas, target)
        assert receipt == original and rebound is not receipt
        original_binding, sealed_binding = receipt["generated_template_frame"], rebound["generated_template_frame"]
        assert sealed_binding["font_manifest_digest"] == target.digest
        assert sealed_binding["binding_digest"] != original_binding["binding_digest"]
        assert {key: value for key, value in original_binding.items() if key not in {"font_manifest_digest", "binding_digest"}} == {
            key: value for key, value in sealed_binding.items() if key not in {"font_manifest_digest", "binding_digest"}}
        assert {key: value for key, value in receipt.items() if key != "generated_template_frame"} == {
            key: value for key, value in rebound.items() if key != "generated_template_frame"}
        asset_binding = {"sourceManifest": {"digest": "source-cas"}, "placementManifest": {"digest": "placement-cas"},
                         "sourceLineage": {"digest": "lineage"}, "systemFurniture": receipt}
        asset_original = deepcopy(asset_binding)
        sealed_assets = rebind_template_asset_furniture([asset_binding], [receipt], [rebound])
        assert sealed_assets[0]["systemFurniture"] is rebound
        assert asset_binding == asset_original
        assert {key: value for key, value in sealed_assets[0].items() if key != "systemFurniture"} == {
            key: value for key, value in asset_binding.items() if key != "systemFurniture"}
        assert rebind_template_asset_furniture(None, [receipt], [rebound]) is None
        assert rebind_template_asset_furniture([None], [receipt], [rebound]) == [None]
        assert rebind_template_asset_furniture([{}], [receipt], [rebound]) == [{}]
        assert rebind_template_asset_furniture([{"systemFurniture": None}], [receipt], [rebound]) == [{"systemFurniture": None}]
        with pytest.raises(ValueError, match="svg_template_export_font_binding_mismatch"):
            rebind_template_asset_furniture([{**asset_binding, "systemFurniture": rebound}], [receipt], [rebound])
        assert rebind_template_furniture_font_manifest(svg, snapshot, receipt, frame.font_manifest) is receipt
        missing = build_font_manifest((bold,))
        changed = build_font_manifest((bold.model_copy(update={"asset_id": regular.asset_id}),))
        candidates = [missing, changed]
        for extra in (regular, regular.model_copy(update={"asset_id": "alias-collision"})):
            candidate = target.model_copy(update={"assets": (regular, extra, bold), "digest": ""})
            candidates.append(candidate.model_copy(update={"digest": artifact_digest(candidate)}))
        for candidate in candidates:
            with pytest.raises(ValueError):
                rebind_template_furniture_font_manifest(svg, snapshot, receipt, candidate)
        for variant in ("wrong_source_manifest", "stale_binding", "tampered_mapping"):
            tampered = deepcopy(receipt)
            binding = tampered["generated_template_frame"]
            if variant == "wrong_source_manifest":
                binding["font_manifest_digest"] = target.digest
                binding["binding_digest"] = artifact_digest({key: value for key, value in binding.items() if key != "binding_digest"})
            elif variant == "stale_binding":
                binding["binding_digest"] = "sha256:" + "0" * 64
            else:
                identity = next(iter(binding["native_fixed_text"]))
                binding["native_fixed_text"][identity]["text_digest"] = "sha256:" + "0" * 64
            with pytest.raises(ValueError):
                rebind_template_furniture_font_manifest(svg, snapshot, tampered, target)
        deck = Presentation(source)
        fields = {str(shape.shape_id): {"key": "title" if index == 0 else "page_number"}
                  for index, shape in enumerate(deck.slides[0].shapes)}
        dynamic_package = extract_template_package(source, font_assets=(regular,), native_fixed_text_layout=True,
                                                   frame_reviews={"frame-1": {"header_fields": fields}})
        dynamic_frame, dynamic_snapshot, dynamic_svg, dynamic_receipt = materials(dynamic_package)
        assert dynamic_receipt["generated_template_frame"]["native_fixed_text"] == {}
        dynamic_rebound = rebind_template_furniture_font_manifest(dynamic_svg, dynamic_snapshot, dynamic_receipt, target)
        NativeFixedTextExport([dynamic_svg], [dynamic_rebound], dynamic_frame.source_canvas, target)
        legacy = {"generated_template_frame": {"schema_version": "svg-template-furniture/v1"}}
        assert rebind_template_furniture_font_manifest(svg, snapshot, legacy, target) is legacy


def test_reviewed_header_typography_native_contract(tmp_path):
    """Actual OOXML -> reviewed values -> strict receipt -> editable native PPTX."""
    from models.svg_template_frame import SvgTemplateHeaderField
    from services.svg_master_furniture import attested_svg_furniture
    from services.svg_templates.frame_composition import render_frame_svg
    from services.svg_templates.header_fields import bind_header_fields, field_dependencies, uses_chapters

    legacy = Path(__file__).parents[1] / "fixtures/svg_template_native/legacy-v1-package.json"
    stored = legacy.read_bytes()
    assert _bytes(SvgTemplatePackage.model_validate_json(stored).model_dump(mode="json")) == stored

    assets = bundled_font_assets()
    family = next(asset.family for asset in assets if asset.weight == 400)
    assets = tuple(asset for asset in assets if asset.family == family and asset.weight in {400, 700})
    assert {asset.weight for asset in assets} == {400, 700}
    source = tmp_path / "reviewed.pptx"
    _portable_source(source, family)
    deck = Presentation(source)
    slide = deck.slides[0]
    header = slide.shapes[0]
    body = header._element.find("p:txBody", NS)
    body.find("a:bodyPr", NS).attrib.pop("wrap")  # square default, explicit zero insets
    paragraph = body.find("a:p", NS)
    paragraph.find("a:pPr", NS).attrib.pop("algn")
    for name in ("spcBef", "spcAft"):
        paragraph.find("a:pPr", NS).remove(paragraph.find("a:pPr/a:" + name, NS))
    paragraph.find("a:pPr", NS).set("defTabSz", "914400")
    tabs = etree.SubElement(paragraph.find("a:pPr", NS), f"{{{A}}}tabLst")
    etree.SubElement(tabs, f"{{{A}}}tab", pos="0", algn="l")
    first = paragraph.find("a:r", NS)
    first.find("a:t", NS).text = "Brand "
    props = first.find("a:rPr", NS)
    props.attrib.pop("i"); props.set("lang", "en-US"); props.set("strike", "noStrike"); props.set("spc", "-1")
    props.remove(props.find("a:cs", NS))
    second = deepcopy(first)
    second.find("a:t", NS).text = "Identity"
    second.find("a:rPr", NS).set("b", "1")
    second.find("a:rPr/a:solidFill/a:srgbClr", NS).set("val", "0070C0")
    paragraph.append(second)
    end = deepcopy(second.find("a:rPr", NS)); end.tag = f"{{{A}}}endParaRPr"
    end.remove(end.find("a:ea", NS))
    end.find("a:latin", NS).set("typeface", "Arial")
    end.find("a:solidFill/a:srgbClr", NS).set("val", "000000")
    paragraph.append(end)
    line = etree.SubElement(header._element.find("p:spPr", NS), f"{{{A}}}ln", w="0")
    etree.SubElement(line, f"{{{A}}}noFill")
    style = etree.Element(f"{{{P}}}style")
    for kind in ("lnRef", "fillRef", "effectRef"):
        reference = etree.SubElement(style, f"{{{A}}}" + kind, idx="0")
        etree.SubElement(reference, f"{{{A}}}scrgbClr", r="0", g="0", b="0")
    etree.SubElement(style, f"{{{A}}}fontRef", idx="minor")
    header._element.insert(header._element.index(body), style)

    def add_dynamic(y, lines):
        shape = slide.shapes.add_textbox(457200, y, 7315200, 1371600 if len(lines) > 1 else 457200)
        sp = deepcopy(header._element.find("p:spPr", NS))
        sp.find("a:xfrm/a:off", NS).set("y", str(y))
        sp.find("a:xfrm/a:ext", NS).set("cy", str(1371600 if len(lines) > 1 else 457200))
        tx = deepcopy(body)
        for child in tx.findall("a:p", NS):
            tx.remove(child)
        for values in lines:
            p = etree.SubElement(tx, f"{{{A}}}p")
            ppr = deepcopy(paragraph.find("a:pPr", NS))
            ppr.find("a:lnSpc/a:spcPct", NS).set("val", "112000")
            p.append(ppr)
            for index, value in enumerate(values):
                run = deepcopy(first)
                run.find("a:t", NS).text = value
                run.find("a:rPr", NS).set("b", "1" if len(values) > 1 and index == 0 else "0")
                if len(values) > 1 and index == 2:
                    run.find("a:rPr/a:solidFill/a:srgbClr", NS).set("val", "0070C0")
                p.append(run)
        for old in list(shape._element):
            if old.tag in {f"{{{P}}}spPr", f"{{{P}}}txBody"}:
                shape._element.remove(old)
        shape._element.extend((sp, tx))
        return f"ppt/slides/slide1.xml#{shape.shape_id}"

    breadcrumb_id = add_dynamic(731520, [["Old", " / ", "Chapter"]])
    title_id = add_dynamic(1371600, [["Old cover"], ["Second line"], ["Third line"]])
    deck.save(source)
    original = source.read_bytes()
    refs = [f"ppt/slides/slide1.xml#{shape.shape_id}" for shape in slide.shapes]
    review = {"fixed_shape_ids": refs, "body_region": {"x": 48, "y": 330, "width": 1180, "height": 270},
              "role": "body", "header_fields": {
                  breadcrumb_id: {"key": "breadcrumb", "run_templates": ["{chapter_number}", " / ", "{chapter_title}"]},
                  title_id: {"key": "title", "fit_policy": "shrink-wrap/v1"}}}
    with font_validation_scope():
        inherited = tmp_path / "inherited.pptx"
        with ZipFile(BytesIO(original)) as incoming, ZipFile(inherited, "w") as outgoing:
            for info in incoming.infolist():
                content = incoming.read(info.filename)
                if info.filename == "ppt/slideMasters/slideMaster1.xml":
                    master = etree.fromstring(content)
                    defaults = master.find("p:txStyles/p:otherStyle/a:lvl1pPr", NS)
                    spacing = defaults.find("a:spcAft", NS)
                    if spacing is not None:
                        defaults.remove(spacing)
                    spacing = etree.SubElement(defaults, f"{{{A}}}spcAft")
                    etree.SubElement(spacing, f"{{{A}}}spcPts", val="100")
                    content = etree.tostring(master)
                outgoing.writestr(info, content)
        inherited_package = extract_template_package(inherited, font_assets=assets, native_fixed_text_layout=True,
                                                      frame_reviews={"frame-1": review})
        assert any(issue.reason_code == "svg_template_native_fixed_text_unsupported" for issue in inherited_package.frames[0].issues)
        for variant in ("effect", "marker_size", "visible_marker_face", "marker_only"):
            invalid_source = tmp_path / (variant + ".pptx")
            with ZipFile(BytesIO(original)) as incoming, ZipFile(invalid_source, "w") as outgoing:
                for info in incoming.infolist():
                    content = incoming.read(info.filename)
                    if info.filename == "ppt/slides/slide1.xml":
                        xml = etree.fromstring(content)
                        shape = xml.findall("p:cSld/p:spTree/p:sp", NS)[0]
                        if variant == "effect":
                            shape.find("p:style/a:effectRef", NS).set("idx", "1")
                        elif variant == "marker_size":
                            shape.find("p:txBody/a:p/a:endParaRPr", NS).set("sz", "40000")
                        elif variant == "visible_marker_face":
                            props = shape.find("p:txBody/a:p/a:r/a:rPr", NS)
                            props.find("a:latin", NS).set("typeface", "Arial")
                            props.remove(props.find("a:ea", NS))
                        else:
                            for value in shape.findall("p:txBody/a:p/a:r/a:t", NS):
                                value.text = None
                        content = etree.tostring(xml)
                    outgoing.writestr(info, content)
            rejected = extract_template_package(invalid_source, font_assets=assets, native_fixed_text_layout=True,
                                                frame_reviews={"frame-1": review})
            assert any(issue.severity == "blocked" and issue.shape_id == str(header.shape_id)
                       for issue in rejected.frames[0].issues)
        for patterns, reason in ((None, "run_template_required"), (["{chapter_number}"], "run_inventory_mismatch")):
            bad = deepcopy(review)
            bad["header_fields"][breadcrumb_id]["run_templates"] = patterns
            rejected = extract_template_package(source, font_assets=assets, native_fixed_text_layout=True,
                                                frame_reviews={"frame-1": bad})
            assert any(issue.severity == "blocked" and reason in issue.reason_code for issue in rejected.frames[0].issues)
        for invalid in ({"key": "breadcrumb", "run_templates": ["{unknown}"]},
                        {"key": "breadcrumb", "text_template": "{breadcrumb}", "run_templates": ["{breadcrumb}"]}):
            with pytest.raises(ValueError, match="header_format_invalid"):
                SvgTemplateHeaderField.model_validate(invalid)
        package = extract_template_package(source, font_assets=assets, native_fixed_text_layout=True,
                                            frame_reviews={"frame-1": review})
        frame = package.frames[0]
        assert not any(issue.severity == "blocked" for issue in frame.issues)
        rich_source = next(element for element in frame.elements if element.source_part + "#" + element.source_shape_id == breadcrumb_id)
        dependency_field = SvgTemplateHeaderField(key="breadcrumb", run_templates=(
            "{chapter_number}", " / ", "{chapter_title} {requirement_id}"))
        assert field_dependencies(dependency_field) == {"chapter_number", "chapter_title", "requirement_id"}
        dependency_frame = frame.model_copy(update={"elements": (
            rich_source.model_copy(update={"header_field": dependency_field}),)})
        assert uses_chapters(dependency_frame)
        bound = bind_header_fields(dependency_frame, content="RFP ID: TEST-100", title="New title",
                                   chapter={"number": "III", "title": "Fresh chapter"}, explicit_requirements=True)
        assert bound["requirement_id"] == "TEST-100" and bound["chapter_number"] == "III"
        assert bound["chapter_title"] == "Fresh chapter"
        assert field_dependencies(SvgTemplateHeaderField(key="title")) == {"title"}
        assert field_dependencies(SvgTemplateHeaderField(key="breadcrumb", text_template="{chapter_title} / {title}")) == {"chapter_title", "title"}
        assert len([element for element in frame.elements if element.native_fixed_text]) == 2
        assert all(asset.family != "Arial" for asset in frame.font_manifest.assets)
        source_preview = etree.fromstring(render_frame_svg(frame).encode())
        assert len(source_preview.findall(f".//{{http://www.w3.org/2000/svg}}text")) == 6
        adaptation = adapt_frame(frame, frame.source_canvas)
        selection = {"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
                     "package": package.model_dump(mode="json"), "frame_map": {"1": frame.frame_id},
                     "adaptations": {frame.frame_id: adaptation.model_dump(mode="json")}}
        selection["digest"] = canonical_json_digest(selection)
        snapshot = {"svg_template": selection}
        values = {"title": "Reviewed complete header " * 12, "breadcrumb": "Chapter", "chapter_number": "03", "chapter_title": "New topic"}
        context = template_page_context(snapshot, 0, 1, "# New topic")
        context["dynamic_values"] = values
        context["digest"] = canonical_json_digest({key: value for key, value in context.items() if key != "digest"})
        body_svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
                    f'<text id="body-test" x="300" y="450" font-family="{family}" font-size="24" fill="#202020">'
                    'New body content</text></svg>')
        svg = compose_frame_svg(adaptation, body_svg, dynamic_values=values)
        root = etree.fromstring(svg.encode())
        identities = [node.get("id") for node in root.iter() if node.get("id")]
        assert len(identities) == len(set(identities)) and all(len(identity) <= 101 for identity in identities)
        assert svg == compose_frame_svg(adaptation, body_svg, dynamic_values=values)
        rich = next(element for element in frame.elements if element.source_part + "#" + element.source_shape_id == breadcrumb_id)
        rich_node = next(node for node in root.iter() if node.get("id") == rich.element_id)
        text = next(rich_node.iter("{http://www.w3.org/2000/svg}text"))
        assert [text.text, *[child.text for child in text]] == ["03", " / ", "New topic"]
        assert text.get("font-weight") == "700" and text[0].get("font-weight") == "400"
        assert text[1].get("fill") == "#0070C0"
        assert all(float(run.get("letter-spacing")) < 0 for run in (text, *text))
        uniform = next(element for element in frame.elements if element.source_part + "#" + element.source_shape_id == title_id)
        uniform_node = next(node for node in root.iter() if node.get("id") == uniform.element_id)
        title = next(uniform_node.iter("{http://www.w3.org/2000/svg}text"))
        assert "".join(title.itertext()) == values["title"] and len(title) > 1
        from services.svg_templates.frame_fonts import measure_text
        asset = next(asset for asset in assets if asset.weight == 400)
        _, ascent, descent = measure_text(asset, title[0].text, float(title.get("font-size")))
        assert float(title[1].get("y")) - float(title[0].get("y")) == pytest.approx((ascent + descent) * 1.12)
        receipt = template_furniture_receipt(svg, snapshot, width=1280, height=720, index=0, count=1, page_context=context)
        attested_svg_furniture(svg, receipt, width=1280, height=720)
        binding = receipt["generated_template_frame"]
        assert len(binding["native_fixed_text"]) == 2 and len(binding["dynamic_text_elements"]) == 2
        for kind in ("missing", "overlap", "noncanonical", "source_part", "source_shape_id", "source_xml_digest", "key", "ancestor"):
            forged = deepcopy(receipt)
            changed = forged["generated_template_frame"]
            identity = next(iter(changed["dynamic_text_elements"]))
            if kind == "missing":
                changed["native_fixed_text"].pop(next(iter(changed["native_fixed_text"])))
            elif kind == "overlap":
                changed["dynamic_text_elements"][identity]["text_ids"].append(next(iter(changed["native_fixed_text"])))
            elif kind == "noncanonical":
                changed["dynamic_text_elements"][identity]["key"] = "fixed"
            elif kind == "ancestor":
                metadata = changed["dynamic_text_elements"].pop(identity)
                metadata["text_ids"] = [node.get("id") for node in root[2].iter() if node.tag == "{http://www.w3.org/2000/svg}text"]
                changed["dynamic_text_elements"][root[2].get("id")] = metadata
                changed["native_fixed_text"] = {}
            else:
                changed["dynamic_text_elements"][identity][kind] = "title" if kind == "key" else "changed"
            changed["binding_digest"] = artifact_digest({key: value for key, value in changed.items() if key != "binding_digest"})
            with pytest.raises(ValueError, match="native_layout_binding_mismatch"):
                attested_svg_furniture(svg, forged, width=1280, height=720)
        svg_path = tmp_path / "composed.svg"; svg_path.write_text(svg, encoding="utf-8")
        from services.svg_renderer import _template_manifest_materials
        _, _, used = _template_manifest_materials(frame.font_manifest.model_dump(mode="json"), svg)
        usage = {}
        for name, weight, _asset in used:
            usage.setdefault(name, set()).add(weight)
        target = tmp_path / "reviewed-export.pptx"
        result = convert_pptx([svg_path], target, [""], frame.source_canvas, font_embedding=True,
            font_manifest=frame.font_manifest.model_dump(mode="json"), font_usage=usage,
            native_coverage_sources=[svg], system_furniture=[receipt])
        assert result["nativeFixedText"]["converted"] == 2 and result["nativeFixedText"]["complete"]
        with ZipFile(target) as archive:
            output = etree.fromstring(archive.read("ppt/slides/slide1.xml"))
        brand = [shape for shape in output.iter(f"{{{P}}}sp")
                 if "".join(shape.itertext()).find("Brand Identity") >= 0]
        assert len(brand) == 1
        assert source.read_bytes() == original


def test_fixed_glyph_preview_versioned_contract(tmp_path, monkeypatch):
    """Existing immutable PDF, pure geometry and editable native export; no raster/Office."""
    pdf_path = os.environ.get("PPT_AGENT_FIXED_GLYPH_CAPTURED_PDF")
    source_path = os.environ.get("PPT_AGENT_NATIVE_FIXED_TEXT_CAPTURED_SOURCE")
    baseline_path = os.environ.get("PPT_AGENT_NATIVE_FIXED_TEXT_CAPTURED_BASELINE")
    if not (pdf_path and source_path and baseline_path):
        pytest.skip("immutable source/PDF inputs were not supplied")
    from services.svg_templates.frame_glyphs import (
        build_preview_package, source_frame_projection_digest, validate_frame_glyph_authority)
    from services.svg_templates.frame_composition import render_frame_svg
    from services.svg_templates.generation import validate_template_publication, validate_template_publication_page
    from services.svg_templates.frame_fonts import bytes_digest
    from models.svg_template_glyph import SvgTemplateFixedGlyphPreview, glyph_authority_digest
    from utils.svg_template_glyph_materialization import materialize_fixed_glyph_svg
    from utils.svg_validation import validate_svg
    source_path, pdf_path = Path(source_path), Path(pdf_path)
    source_bytes, pdf_bytes = source_path.read_bytes(), pdf_path.read_bytes()
    assert hashlib.sha256(source_bytes).hexdigest() == "e30208cf62b6ffcdb2d5e70e57bc41e49361493441355e4a6619c7b5a3a12618"
    assert hashlib.sha256(pdf_bytes).hexdigest() == "54e7bd53d1ded86ada7f1f178228b30d0795e8b391d17fd2bd2d810bfcdf5ea5"
    baseline_bytes = Path(baseline_path).read_bytes()
    assert hashlib.sha256(baseline_bytes).hexdigest() == "b1442cfb9574c94a2948e17364f96572ce897c829f2a56e8ef2f0ff3346b2edb"
    baseline = json.loads(baseline_bytes)
    pinned = baseline["presentation"]["theme"]["svg"]["styleSnapshot"]["svg_template"]["package"]
    assets = tuple(SvgTemplateFontAsset.model_validate(a) for a in pinned["font_manifest"]["assets"])
    source_frame = pinned["frames"][0]
    reviews = {source_frame["frame_id"]: {"fixed_shape_ids": [e["source_part"] + "#" + e["source_shape_id"]
        for e in source_frame["elements"] if e["kind"] == "text"],
        "body_region": source_frame["body_region"], "role": source_frame["role"]}}
    authority_result = {}
    def transform(package):
        before = _bytes(package.model_dump(mode="json"))
        from services.svg_templates.source_pdf_worker import capture_source_pdf
        from services.svg_templates import source_review
        from utils import get_env
        from utils.renderer_worker_policy import build_worker_environment, assert_no_provider_secrets
        from workers import public_svg_pptx_render as renderer
        environment = build_worker_environment({"PATH": "synthetic-path", "DATABASE_URL": "synthetic-db",
            "OPENAI_API_KEY": "synthetic-key", "USER_CONFIG_PATH": "synthetic-config"})
        assert_no_provider_secrets(environment)
        assert environment["PATH"] == "synthetic-path"
        assert not {"DATABASE_URL", "OPENAI_API_KEY", "USER_CONFIG_PATH"} & environment.keys()
        # Fail before Win32 imports/activation, then prove durable fencing survives a fresh call.
        with monkeypatch.context() as patch:
            patch.setattr(get_env, "get_app_data_directory_env", lambda: str(tmp_path / "capture-store"))
            patch.setattr(source_review, "_require_installed_fonts", lambda _manifest: None)
            patch.setattr(renderer, "_available_memory", lambda: 0)
            scope = dict(operation_id="00000000-0000-0000-0000-000000000001",
                         owner_id="00000000-0000-0000-0000-000000000002", tenant_id="test-tenant")
            with pytest.raises(ValueError, match="capture_failed"):
                capture_source_pdf(source_path, package, **scope)
            markers = list((tmp_path / "capture-store").rglob("once.json"))
            assert len(markers) == 1
            once = markers[0].read_bytes()
            failed = json.loads(markers[0].with_name("receipt.json").read_text())
            assert failed["status"] == "failed_no_retry" and failed["export_calls"] == 0
            assert failed["failure"]["stage"] == "capability_preconditions"
            with pytest.raises(ValueError, match="already_attempted"):
                capture_source_pdf(source_path, package, **scope)
            assert markers[0].read_bytes() == once
            for delta in ({"tenant_id": "different-tenant"},
                          {"owner_id": "00000000-0000-0000-0000-000000000003"},
                          {"operation_id": "00000000-0000-0000-0000-000000000004"}):
                with pytest.raises(ValueError, match="capture_failed"):
                    capture_source_pdf(source_path, package, **{**scope, **delta})
            assert len(list((tmp_path / "capture-store").rglob("once.json"))) == 4
        from pdfminer.pdftypes import PDFStream
        from pdfminer.psparser import LIT
        from services.svg_templates.frame_glyphs import _bounded_stream
        import zlib
        with pytest.raises(ValueError, match="decoded_stream_limit"):
            _bounded_stream(PDFStream({"Filter": LIT("FlateDecode")}, zlib.compress(b"x" * 100)), 32)
        # Deliberate mocked owned-capture boundary. Historical failed receipts are never changed.
        receipt = {"status": "captured", "source_digest": package.source_digest,
            "package_digest": package.digest, "pdf_digest": bytes_digest(pdf_bytes),
            "source_unchanged": True, "owned_job_closed": True, "export_calls": 1,
            "producer_version": "16.0", "producer_build": "20326", "test_capture_boundary": True}
        result = build_preview_package(package, source_path, pdf_bytes, receipt)
        assert _bytes(package.model_dump(mode="json")) == before
        old, frame = package.frames[0], result.frames[0]
        authority = validate_frame_glyph_authority(frame)
        authority_result["value"] = authority
        assert source_frame_projection_digest(frame) == old.digest
        assert render_frame_svg(frame) == render_frame_svg(old)
        assert len(authority.text_objects) == 2
        chars = [c for obj in authority.text_objects for c in obj.characters]
        assert len(chars) == 20 and len({c.unicode for c in chars}) == 16
        assert sum(len(c.path_pdf) for c in chars) == 665
        assert authority.approved_font_digest == "sha256:0086c19e81d293a542e7d75564c645fb58070cc850aefebf8fa1c397858e510c"
        invalid = authority.model_dump(mode="json")
        invalid["text_objects"][0]["characters"][0]["path_pdf"][0][1] = 0
        invalid["authority_digest"] = glyph_authority_digest(invalid)
        with pytest.raises(ValueError, match="clip_not_inert"):
            SvgTemplateFixedGlyphPreview.model_validate(invalid)
        changed = deepcopy(receipt)
        changed["pdf_digest"] = "sha256:" + "0" * 64
        with pytest.raises(ValueError):
            build_preview_package(package, source_path, pdf_bytes, changed)
        with pytest.raises(ValueError, match="version_mismatch"):
            SvgTemplatePackage.model_validate({**result.model_dump(mode="json"), "schema_version": "svg-template-package/v2"})
        return result
    def composed(package, source, snapshot, page, furniture):
        frame = package.frames[0]
        authority = frame.fixed_glyph_preview
        validate_svg(source, width=1280, height=720)
        from services.svg_renderer import svg_preview_html, _svg_fragment, template_manifest_font_css
        resolved = _svg_fragment(svg_preview_html(source, width=1280, height=720,
            font_manifest=frame.font_manifest)).group(1)
        css = template_manifest_font_css(frame.font_manifest, resolved)
        materialized = materialize_fixed_glyph_svg(source, resolved, authority, trusted_font_css=css)
        assert materialized.svg != source and materialized.canonical_digest == bytes_digest(source.encode())
        assert materialized.authority_digest == authority.authority_digest
        assert materialized.svg.count("data-fixed-glyph") >= 1 or "<path" in materialized.svg
        with pytest.raises(ValueError):
            validate_svg(materialized.svg, width=1280, height=720)
        changed = authority.model_copy(update={"authority_digest": "sha256:" + "0" * 64})
        with pytest.raises(ValueError):
            materialize_fixed_glyph_svg(source, resolved, changed, trusted_font_css=css)
        # Actual PNG bytes here are a mock render witness, not a raster fidelity claim.
        png = b"mock-render-witness"
        shared = {"version": "svg-fixed-glyph-preview/v1", "authorityDigest": authority.authority_digest,
            "materializerCodeDigest": authority.materializer_code_digest, "canonicalSvgDigest": bytes_digest(source.encode()),
            "screenDisplaySvgDigest": materialized.display_digest, "screenRenderSvgDigest": materialized.render_digest,
            "qidProjectionDigest": materialized.projection_digest,
            "trustedFontCssDigest": materialized.trusted_font_css_digest, "pngDigest": bytes_digest(png)}
        marker = {**shared, "fontManifestDigest": frame.font_manifest.digest, "screenPlacementDigest": "a" * 64,
            "slideRevision": "test-revision", "templatePin": snapshot["svg_template"]["template_pin"], "frameId": frame.frame_id,
            "frameDigest": frame.digest, "adaptationDigest": page["adaptation_digest"]}
        quality = {"measurement_complete": True, "source_digest": bytes_digest(source.encode()),
            "png_digest": bytes_digest(png), "fixed_glyph_preview": shared,
            "trusted_font_materialization": {"manifest_digest": frame.font_manifest.digest},
            "template_preservation": {"page_context_digest": page["digest"], "frame_digest": frame.digest,
                "adaptation_digest": page["adaptation_digest"], "svg_digest": canonical_json_digest({"svg": source}),
                "body_paint_measured": True}}
        payload = {"svg_content": source, "svg_template_page": page, "system_furniture": furniture,
            "quality": quality, "fixedGlyphPreview": marker, "png_sha256": hashlib.sha256(png).hexdigest(),
            "svgAssetManifest": {"slideRevision": "test-revision", "screenPlacement": {"sha256": "a" * 64}}}
        validate_template_publication_page(snapshot, payload, index=0, count=1, content="Slide title")
        outline = SimpleNamespace(slides=[SimpleNamespace(content="Slide title")])
        validate_template_publication(snapshot, [(payload, png)], outline)
        with pytest.raises(ValueError, match="png_mismatch"):
            validate_template_publication(snapshot, [(payload, png + b"wrong")], outline)
        for key in ("authorityDigest", "materializerCodeDigest", "canonicalSvgDigest", "pngDigest",
                    "screenPlacementDigest", "screenRenderSvgDigest", "qidProjectionDigest", "trustedFontCssDigest",
                    "slideRevision", "frameDigest", "adaptationDigest"):
            changed = deepcopy(payload)
            changed["fixedGlyphPreview"][key] = "invalid"
            with pytest.raises(ValueError, match="identity_mismatch"):
                validate_template_publication_page(snapshot, changed, index=0, count=1, content="Slide title")
        missing = deepcopy(payload)
        missing.pop("fixedGlyphPreview")
        with pytest.raises(ValueError, match="identity_mismatch"):
            validate_template_publication_page(snapshot, missing, index=0, count=1, content="Slide title")
    with font_validation_scope():
        result = _case(source_path, assets, tmp_path / "future-v3", frame_reviews=reviews,
                       package_transform=transform, composed_check=composed)
    assert source_path.read_bytes() == source_bytes and pdf_path.read_bytes() == pdf_bytes
    proof_path = os.environ.get("PPT_AGENT_FIXED_GLYPH_PROOF_OUTPUT")
    if proof_path:
        with Path(proof_path).open("x", encoding="utf-8") as stream:
            json.dump({"schema_version": "fixed-glyph-preview-offline-contract-proof/v1", "case": result,
                "authority_digest": authority_result["value"].authority_digest, "selected_characters": 20,
                "selected_control_points": 665, "mocked_capture_and_png": True,
                "office_calls": 0, "browser_calls": 0, "pdf_raster_calls": 0,
                "preview_precision_accepted": False}, stream, indent=2)


def test_v3_furniture_public_worker_keeps_source_native_fixed_shapes(tmp_path):
    """A v3 template must reach the source-owned native adapter in the public worker."""
    import asyncio
    import time
    import uuid

    from services.svg_master_furniture import attested_svg_furniture
    from tests.unit.test_svg_vector_pdf_export import MemoryStore
    from workers.public_svg_export_worker import execute_svg_export

    assets = tuple(asset for asset in bundled_font_assets() if asset.weight == 400)
    assert len(assets) == 1
    source_path = tmp_path / "source.pptx"
    _portable_source(source_path, assets[0].family)
    with font_validation_scope():
        package = extract_template_package(source_path, font_assets=assets, native_fixed_text_layout=True)
        frame = package.frames[0]
        adaptation = adapt_frame(frame, frame.source_canvas)
        selection = {"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
                     "package": package.model_dump(mode="json"), "frame_map": {"1": frame.frame_id},
                     "adaptations": {frame.frame_id: adaptation.model_dump(mode="json")}}
        selection["digest"] = canonical_json_digest(selection)
        page = template_page_context({"svg_template": selection}, 0, 1, "Slide title")
        body = (f'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" '
                f'viewBox="0 0 1280 720"><text id="body-test" x="300" y="300" '
                f'font-family="{assets[0].family}" font-size="24" fill="#202020">Body content</text></svg>')
        svg = compose_frame_svg(adaptation, body, dynamic_values={})
        receipt = template_furniture_receipt(
            svg, {"svg_template": selection}, width=1280, height=720,
            index=0, count=1, page_context=page)
        binding = receipt["generated_template_frame"]
        assert binding["schema_version"] == "svg-template-furniture/v2"
        # The worker routes on the attested furniture version. This synthetic
        # v3 routing fixture retains the complete v2 source-native XML authority.
        binding.update(schema_version="svg-template-furniture/v3", compiler_version="ooxml-frame/3",
                       fixed_glyph_preview_digest="sha256:" + hashlib.sha256(b"offline-v3-routing").hexdigest())
        binding["binding_digest"] = artifact_digest({k: v for k, v in binding.items() if k != "binding_digest"})
        attested_svg_furniture(svg, receipt, width=1280, height=720)

        store, operation_id = MemoryStore(tmp_path), uuid.uuid4()
        svg_ref = store.put(svg.encode(), operation_id=operation_id,
                            kind="slide-svg", media_type="image/svg+xml")
        claim = SimpleNamespace(expected_revision=1, presentation_id=uuid.uuid4())
        bundle = build_svg_export_bundle(
            claim=claim, slide_refs=[svg_ref.to_wire()],
            source_digests=[hashlib.sha256(svg.encode()).hexdigest()], notes=[""],
            canvas=frame.source_canvas.model_dump(mode="json"), export_format="pptx",
            font_embedding=True, assets=[None], font_manifest=frame.font_manifest,
            system_furniture=[receipt])
        bundle_ref = store.put(_bytes(bundle), operation_id=operation_id,
                               kind="export-bundle", media_type="application/json")
        job = SimpleNamespace(input_artifact=bundle_ref, operation_id=operation_id,
                              deadline_epoch_seconds=time.time() + 300)
        output = asyncio.run(execute_svg_export(job, store))

    with ZipFile(source_path) as original, ZipFile(BytesIO(store.read(output.artifact))) as exported:
        source_xml = etree.fromstring(original.read("ppt/slides/slide1.xml"))
        result_xml = etree.fromstring(exported.read("ppt/slides/slide1.xml"))
    fixed_count = 0
    for element in frame.elements:
        if element.native_fixed_text is None:
            continue
        fixed_count += 1
        source_shape = next(shape for shape in source_xml.iter(f"{{{P}}}sp")
                            if shape.find("p:nvSpPr/p:cNvPr", NS).get("id") == element.source_shape_id)
        exact = [shape for shape in result_xml.iter(f"{{{P}}}sp")
                 if shape.find("p:spPr", NS) is not None and shape.find("p:txBody", NS) is not None
                 and _structure(shape.find("p:spPr", NS)) == _structure(source_shape.find("p:spPr", NS))
                 and _structure(shape.find("p:txBody", NS)) == _structure(source_shape.find("p:txBody", NS))]
        assert len(exact) == 1
    assert fixed_count == 2
