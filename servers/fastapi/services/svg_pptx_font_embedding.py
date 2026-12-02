"""Embed byte-verified trusted faces into a converted SVG pptx in place.

Neither python-pptx nor the vendored slide-master converter
(``vendor/slide_master/svg_to_pptx``) write OOXML embedded fonts. This module
adds exactly what PowerPoint itself would add (ECMA-376 §13.3,
``CT_Presentation.embeddedFontLst`` / ``CT_EmbeddedFont``) directly on the
already-converted zip archive, mirroring how authored embeds the same
Pretendard faces on the browser side
(``lib/authored-hybrid/pptx-font-embedding.ts``) but at the OOXML-part level
since the SVG pptx is assembled in Python, not in a browser.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from services.svg_trusted_fonts import FONT_FAMILY, read_trusted_pretendard_faces

NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
NS_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
FONT_RELATIONSHIP_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/font"
)
FONT_CONTENT_TYPE = "application/x-fontdata"
_WEIGHT_SLOT = {400: "regular", 700: "bold"}

ET.register_namespace("p", NS_P)
ET.register_namespace("r", NS_R)


def _manifest_office_faces(font_manifest):
    """Select Office's physical family only from byte-verified name metadata."""
    from io import BytesIO
    from fontTools.ttLib import TTFont
    from services.svg_templates.frame_fonts import resolve_font_manifest, _named_family_names

    bindings, lookup, physical_faces = {}, {}, {}
    for asset, payload in resolve_font_manifest(font_manifest):
        if asset.collection_index != 0 or payload[:4] == b"ttcf":
            raise ValueError("svg_template_export_font_face_unsupported")
        with TTFont(BytesIO(payload), fontNumber=asset.collection_index) as font:
            names = [record for record in font["name"].names if record.nameID == 1
                     and ((record.platformID == 3 and record.langID & 0x3ff == 9)
                          or (record.platformID == 1 and record.langID == 0))]
            names.sort(key=lambda record: (record.platformID != 3, record.langID != 0x409,
                                           record.platEncID != 1))
            physical = names[0].toUnicode() if names else ""
            named = _named_family_names(font)
        if not physical or "\0" in physical:
            raise ValueError("svg_template_export_font_legacy_name_unavailable")
        if asset.weight not in _WEIGHT_SLOT and physical.casefold() not in named:
            raise ValueError("svg_template_export_font_face_unsupported")
        slots = {_WEIGHT_SLOT.get(asset.weight, "regular")}
        if physical.casefold() in named:
            slots.add("regular")
        for slot in slots:
            physical_key = (physical.casefold(), slot)
            if physical_key in physical_faces and physical_faces[physical_key] != asset.digest:
                raise ValueError("svg_template_font_face_conflict")
            physical_faces[physical_key] = asset.digest
        keys = {(family.casefold(), asset.weight) for family in (asset.family, *asset.family_aliases, physical)}
        # An unbold legacy name identifies its intrinsic face. It never implies
        # that an explicit bold request may select that same intrinsic face.
        keys.update((family, 400) for family in named)
        for key in keys:
            if key in lookup and lookup[key][0].digest != asset.digest:
                raise ValueError("svg_template_font_face_conflict")
            bindings[key] = (physical, asset.digest)
            lookup[key] = (asset, payload)
    return bindings, lookup


def manifest_office_font_bindings(font_manifest):
    """Bind declared pairs and unique unbold legacy names to verified faces."""
    return _manifest_office_faces(font_manifest)[0]


def project_office_svg_text(source, font_manifest, *, native_text_ids=()):
    """Project a conversion copy; source-owned native text stays byte-equivalent."""
    bindings, _lookup = _manifest_office_faces(font_manifest)
    root = ET.fromstring(source)
    native_ids = set(native_text_ids)

    def weight_value(value):
        return {"normal": 400, "bold": 700}.get(str(value).lower(),
            int(value) if str(value).isdigit() else None)

    def visit(node, family=None, weight=400):
        if node.get("id") in native_ids:
            return
        style = {}
        for part in node.get("style", "").split(";"):
            if ":" in part:
                key, value = part.split(":", 1)
                style[key.strip().lower()] = value.strip()
        if ("font-weight" in style and node.get("font-weight") is not None
                and weight_value(style["font-weight"]) != weight_value(node.get("font-weight"))):
            raise ValueError("svg_template_export_font_weight_conflict")
        family = style.get("font-family", node.get("font-family", family))
        weight = weight_value(style.get("font-weight", node.get("font-weight", weight)))
        if node.tag.rsplit("}", 1)[-1] in {"text", "tspan"}:
            name = family.strip().strip("\"'") if isinstance(family, str) else ""
            bound = bindings.get((name.casefold(), weight))
            if bound is None and (node.text or "").strip():
                raise ValueError("svg_template_font_unavailable")
            projected = ({"font-family": bound[0], "font-weight": "400"}
                         if bound is not None and weight not in _WEIGHT_SLOT else {})
            for key, value in projected.items():
                if key in style:
                    style[key] = value
                    if key in node.attrib:
                        node.set(key, value)
                else:
                    node.set(key, value)
            if style:
                node.set("style", ";".join(f"{key}:{value}" for key, value in style.items()))
        for child in node:
            visit(child, family, weight)
    visit(root)
    return ET.tostring(root, encoding="unicode")


def project_office_font_identity(root, bindings):
    """Change only bound DrawingML typefaces; keep text and all style bits."""
    drawing = "http://schemas.openxmlformats.org/drawingml/2006/main"
    parents = {child: parent for parent in root.iter() for child in parent}
    properties = {f"{{{drawing}}}{name}" for name in ("rPr", "defRPr", "endParaRPr")}
    count = 0
    for props in root.iter():
        if props.tag not in properties:
            continue
        bold = props.get("b")
        if bold is None:
            parent = parents.get(props)
            while parent is not None and parent.tag != f"{{{drawing}}}p":
                parent = parents.get(parent)
            default = None if parent is None else parent.find(f"{{{drawing}}}pPr/{{{drawing}}}defRPr")
            bold = None if default is None else default.get("b")
        weight = 700 if bold in {"1", "true"} else 400
        for script in ("latin", "ea", "cs"):
            face = props.find(f"{{{drawing}}}{script}")
            if face is None:
                continue
            family = face.get("typeface", "")
            bound = bindings.get((family.casefold(), weight))
            if bound is not None and family != bound[0]:
                face.set("typeface", bound[0])
                count += 1
    return count


def _project_manifest_font_parts(entries, font_manifest):
    from lxml import etree
    from models.svg_template_frame import SvgTemplateFontManifest

    bindings = manifest_office_font_bindings(font_manifest)
    changed = 0
    for name, payload in list(entries.items()):
        if not _SLIDE_TEXT_PART.fullmatch(name):
            continue
        root = etree.fromstring(payload)
        count = project_office_font_identity(root, bindings)
        if count:
            entries[name] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
            changed += count
    manifest = SvgTemplateFontManifest.model_validate(font_manifest)
    return {"schemaVersion": "svg-template-office-font-identity/v1",
            "fontManifestDigest": manifest.digest, "rewrittenTypefaceCount": changed,
            "bindings": [{"declaredFamily": family, "weight": weight,
                          "officeFamily": physical, "sourceFontDigest": digest}
                         for (family, weight), (physical, digest) in sorted(bindings.items())]}


def bind_manifest_office_fonts(target, font_manifest):
    """Apply the same verified face selection when embedding is disabled."""
    with zipfile.ZipFile(target) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    readback = _project_manifest_font_parts(entries, font_manifest)
    if readback["rewrittenTypefaceCount"]:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, payload in entries.items():
                archive.writestr(name, payload)
    return readback


def _next_relationship_id(rels_root: ET.Element) -> int:
    existing = []
    for element in rels_root.findall(f"{{{NS_RELS}}}Relationship"):
        raw = (element.get("Id") or "").removeprefix("rId")
        if raw.isdigit():
            existing.append(int(raw))
    return (max(existing) + 1) if existing else 1


def _serialize_package_part(root: ET.Element, namespace: str) -> bytes:
    """Write a flat OPC part ([Content_Types].xml, .rels) in its default namespace.

    ElementTree emits these namespaces with a prefix (``<ct:Types>``) and its
    ``default_namespace`` option rejects their unqualified attributes, so the
    two flat structures (a root whose children carry only attributes) are
    written directly.
    """

    from xml.sax.saxutils import quoteattr

    def local(tag: str) -> str:
        if not tag.startswith(f"{{{namespace}}}"):
            raise ValueError("svg_pptx_package_part_namespace_invalid")
        return tag.split("}", 1)[1]

    children = []
    for child in root:
        if len(child) or (child.text or "").strip():
            raise ValueError("svg_pptx_package_part_not_flat")
        attributes = "".join(f" {name}={quoteattr(value)}" for name, value in child.attrib.items())
        children.append(f"<{local(child.tag)}{attributes}/>")
    text = (
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\n"
        f"<{local(root.tag)} xmlns=\"{namespace}\">{''.join(children)}</{local(root.tag)}>"
    )
    return text.encode("utf-8")


def _ensure_fntdata_content_type(content_types_root: ET.Element) -> None:
    for element in content_types_root.findall(f"{{{NS_CT}}}Default"):
        if element.get("Extension") == "fntdata":
            return
    default = ET.SubElement(content_types_root, f"{{{NS_CT}}}Default")
    default.set("Extension", "fntdata")
    default.set("ContentType", FONT_CONTENT_TYPE)


def _insert_embedded_font_list(presentation_root: ET.Element, embedded_font_lst: ET.Element) -> None:
    """Insert ``embeddedFontLst`` at its required schema position.

    ``CT_Presentation``'s sequence places it directly after ``notesSz`` (a
    required element) and before ``custShowLst``/``photoAlbum``/etc.
    """

    children = list(presentation_root)
    notes_sz_index = next(
        (index for index, child in enumerate(children) if child.tag == f"{{{NS_P}}}notesSz"),
        None,
    )
    if notes_sz_index is None:
        raise ValueError("svg_pptx_presentation_notes_size_missing")
    presentation_root.insert(notes_sz_index + 1, embedded_font_lst)
    presentation_root.set("embedTrueTypeFonts", "1")


def trusted_export_font_faces(font_usage=None, *, font_manifest=None):
    """Return only bounded trusted faces, keyed by actual OOXML family/slot."""
    if font_manifest is not None:
        bindings, lookup = _manifest_office_faces(font_manifest)
        if not lookup:
            raise ValueError("svg_template_font_manifest_invalid")
        requested = ([(family.casefold(), weight) for family, weights in font_usage.items() for weight in weights]
                     if font_usage is not None else list(lookup))
        result = {}
        for key in sorted(requested):
            if key not in lookup:
                raise ValueError("svg_template_font_unavailable")
            asset, payload = lookup[key]
            physical = bindings[key][0]
            slot = _WEIGHT_SLOT.get(key[1], "regular")
            result[physical, slot] = (physical, slot, asset.digest, payload)
        return tuple(result.values())
    if font_usage is None:
        return tuple((FONT_FAMILY, _WEIGHT_SLOT[weight], digest, payload)
            for weight, digest, payload in read_trusted_pretendard_faces())
    from utils.svg_template_fonts import FONT_FAMILY as NOTO, font_material, fallback_font_material

    result = []
    for family, weights in sorted(font_usage.items()):
        if not weights or not set(weights) <= {400, 700}:
            raise ValueError("svg_source_export_font_weight_unproven")
        if family == FONT_FAMILY:
            result.extend((family, _WEIGHT_SLOT[weight], digest, payload)
                for weight, digest, payload in read_trusted_pretendard_faces() if weight in weights)
        elif family == NOTO:
            for weight in sorted(weights):
                digest, payload = font_material(family, weight)
                result.append((family, _WEIGHT_SLOT[weight], digest, payload))
        else:
            fallback_family, weight, digest, payload = fallback_font_material()
            if family != fallback_family or weight != 400:
                raise ValueError("svg_source_export_font_family_unproven")
            # The real regular face is embedded; bold remains the original
            # OOXML requested weight and is synthesized as in Chromium.
            result.append((family, "regular", digest, payload))
    return tuple(result)


_TRUSTED_RUN_FAMILIES = (FONT_FAMILY, "Noto Sans KR")
_SLIDE_TEXT_PART = re.compile(r"ppt/(slides/slide|charts/chart)[0-9]+\.xml")
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def ooxml_trusted_font_usage(target: Path) -> dict[str, set[int]]:
    """Trusted families and weights the package's text runs actually name.

    Without this the generic converter embedded only the historical Pretendard
    faces, while ordinary SVG decks set their text in Noto Sans KR, so the
    embedded faces did not cover the deck. Families outside the bundled,
    embeddable set are left to the viewer, as before.
    """

    usage: dict[str, set[int]] = {}
    with zipfile.ZipFile(target) as archive:
        for name in archive.namelist():
            if not _SLIDE_TEXT_PART.fullmatch(name):
                continue
            root = ET.fromstring(archive.read(name))
            for properties in (*root.iter(f"{{{NS_A}}}rPr"), *root.iter(f"{{{NS_A}}}defRPr")):
                latin = properties.find(f"{{{NS_A}}}latin")
                family = None if latin is None else latin.get("typeface")
                if family in _TRUSTED_RUN_FAMILIES:
                    weight = 700 if properties.get("b") in {"1", "true"} else 400
                    usage.setdefault(family, set()).add(weight)
    return usage


def export_font_faces(target: Path, font_usage=None, *, font_manifest=None, subset: bool = True):
    """The faces ``embed_trusted_fonts`` writes into ``target``: trusted, then subset.

    Subsetting keeps only the glyphs the package's text uses (plus a small
    baseline set; see ``services/svg_pptx_font_subset.py``), so embedding adds
    hundreds of kilobytes instead of ~10 MB. The result depends only on the
    trusted faces and the package text, which embedding does not change, so a
    caller may compute it before embedding and compare.
    """

    faces = trusted_export_font_faces(font_usage, font_manifest=font_manifest)
    if font_manifest is not None:
        bindings, lookup = _manifest_office_faces(font_manifest)
        physical_faces = {(family, slot): (family, slot, digest, payload)
                          for family, slot, digest, payload in faces}
        # Native source runs can name an intrinsic face without b=1, while
        # ordinary SVG bold runs request its bold slot. Embed the actual slots.
        with zipfile.ZipFile(target) as archive:
            for name in archive.namelist():
                if not _SLIDE_TEXT_PART.fullmatch(name):
                    continue
                root = ET.fromstring(archive.read(name))
                parents = {child: parent for parent in root.iter() for child in parent}
                for props in root.iter():
                    if props.tag not in {f"{{{NS_A}}}rPr", f"{{{NS_A}}}defRPr"}:
                        continue
                    bold = props.get("b")
                    if bold is None:
                        paragraph = parents.get(props)
                        while paragraph is not None and paragraph.tag != f"{{{NS_A}}}p":
                            paragraph = parents.get(paragraph)
                        default = None if paragraph is None else paragraph.find(f"{{{NS_A}}}pPr/{{{NS_A}}}defRPr")
                        bold = None if default is None else default.get("b")
                    weight = 700 if bold in {"1", "true"} else 400
                    for script in ("latin", "ea", "cs"):
                        face = props.find(f"{{{NS_A}}}{script}")
                        key = ((face.get("typeface") or "").casefold(), weight) if face is not None else None
                        if key in bindings:
                            asset, payload = lookup[key]
                            physical = bindings[key][0]
                            slot = _WEIGHT_SLOT[weight]
                            physical_faces[physical, slot] = (physical, slot, asset.digest, payload)
        faces = tuple(physical_faces.values())
    if not subset:
        return faces
    from services.svg_pptx_font_subset import subset_faces, subset_text

    return subset_faces(faces, text=subset_text(target))


def embed_trusted_fonts(
    target: Path, *, font_usage=None, font_manifest=None, subset: bool = True,
    font_identity_readback=None,
) -> tuple[str, ...]:
    """Embed the trusted faces into the pptx at ``target``, in place.

    The default preserves the historical Pretendard contract. Whole-page
    callers supply actual OOXML font usage for Noto and the trusted fallback.
    Faces are subset to the package's glyphs unless ``subset`` is false.
    Returns each embedded face's digest for the export receipt to bind to.
    """

    faces = export_font_faces(target, font_usage, font_manifest=font_manifest, subset=subset)
    with zipfile.ZipFile(target) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}

    presentation_root = ET.fromstring(entries["ppt/presentation.xml"])
    rels_path = "ppt/_rels/presentation.xml.rels"
    rels_root = ET.fromstring(entries[rels_path])
    content_types_root = ET.fromstring(entries["[Content_Types].xml"])

    embedded_font_lst = ET.Element(f"{{{NS_P}}}embeddedFontLst")
    family_nodes = {}

    digests: list[str] = []
    next_id = _next_relationship_id(rels_root)
    for family, slot, digest, payload in faces:
        if family not in family_nodes:
            embedded_font = ET.SubElement(embedded_font_lst, f"{{{NS_P}}}embeddedFont")
            ET.SubElement(embedded_font, f"{{{NS_P}}}font", typeface=family)
            family_nodes[family] = embedded_font
        part_name = f"font{next_id}.fntdata"
        relationship_id = f"rId{next_id}"
        next_id += 1
        entries[f"ppt/fonts/{part_name}"] = payload
        relationship = ET.SubElement(rels_root, f"{{{NS_RELS}}}Relationship")
        relationship.set("Id", relationship_id)
        relationship.set("Type", FONT_RELATIONSHIP_TYPE)
        relationship.set("Target", f"fonts/{part_name}")
        slot_element = ET.SubElement(family_nodes[family], f"{{{NS_P}}}{slot}")
        slot_element.set(f"{{{NS_R}}}id", relationship_id)
        digests.append(digest)

    _insert_embedded_font_list(presentation_root, embedded_font_lst)
    _ensure_fntdata_content_type(content_types_root)

    entries["ppt/presentation.xml"] = ET.tostring(presentation_root, encoding="utf-8", xml_declaration=True)
    # The package parts must keep the default (unprefixed) namespace: LibreOffice
    # refuses a package whose [Content_Types].xml or .rels uses a prefix
    # (``<ct:Types>``), which ElementTree otherwise emits for these namespaces.
    entries[rels_path] = _serialize_package_part(rels_root, NS_RELS)
    entries["[Content_Types].xml"] = _serialize_package_part(content_types_root, NS_CT)
    if font_manifest is not None:
        identity = _project_manifest_font_parts(entries, font_manifest)
        if font_identity_readback is not None:
            font_identity_readback.update(identity)

    target.unlink()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return tuple(digests)


__all__ = [
    "embed_trusted_fonts", "export_font_faces", "ooxml_trusted_font_usage",
    "FONT_CONTENT_TYPE", "FONT_RELATIONSHIP_TYPE",
]
