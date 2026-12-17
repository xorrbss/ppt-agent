"""Explicit paragraph markers for whole-page source SVGs."""
import math
import re

from services.svg_contract import SVG_NS


# Only Unicode bullet/family pairs with a known ordinary text cmap. Symbol
# encodings, theme references and font substitution are not equivalent.
_UNICODE_BULLET_FONTS = ("Arial", "Calibri", "Times New Roman", "Segoe UI")


def _supported_font(family, char):
    return char == "•" and family in _UNICODE_BULLET_FONTS


def project_bullet_font(properties, bullet):
    """Replace the converter's inherited font only for a proven explicit marker."""
    family = bullet.get("font_family")
    if family is None:
        return properties
    inherited = "<a:buFontTx/>"
    if (not _supported_font(family, bullet.get("char"))
            or properties.count(inherited) != 1 or "<a:buFont " in properties):
        raise ValueError("svg_source_bullet_font_conflict")
    return properties.replace(inherited, f'<a:buFont typeface="{family}"/>')


def verify_bullet_font(shape_element, family):
    if family is None:
        return
    fonts = shape_element.xpath(".//a:pPr[a:buChar]/a:buFont")
    if (len(fonts) != 1 or fonts[0].get("typeface") != family
            or shape_element.xpath(".//a:pPr/a:buFontTx")):
        raise ValueError("svg_source_bullet_font_readback_mismatch")


def paragraph_markers(payload, element_id):
    paragraphs = payload.get("paragraphs")
    if not isinstance(paragraphs, (list, tuple)) or len(paragraphs) < 2:
        return []
    result = []
    explicit_font = False
    for index, paragraph in enumerate(paragraphs):
        if not isinstance(paragraph, dict):
            return []
        char = paragraph.get("bulletChar")
        text = paragraph.get("text")
        if (paragraph.get("bulletKind") != "character" or paragraph.get("bullet") is not True
                or char not in ("■", "▪", "●", "•")
                or not isinstance(text, str) or not text.strip() or "\n" in text
                or text.lstrip()[0] in "·•●▪■◆◇◦‣"):
            return []
        family = paragraph.get("bulletFontFamily")
        if family is not None and not paragraph.get("bulletFontFollowsText"):
            if (paragraph.get("bulletFontFollowsText") is not False
                    or not _supported_font(family, char)):
                return []
            explicit_font = True
        result.append({"id": f"{element_id}-bullet-{index}", "char": char,
                       "shape": "rect" if char in "■▪" else "circle"})
    # Version the entire set, including inherited lines in mixed lists. Old
    # snapshots may contain ordinary decorations with the original IDs.
    if explicit_font:
        for index, marker in enumerate(result):
            marker["id"] = f"{element_id}-bullet-font-v1-{index}"
    return result if "\n".join(p["text"] for p in paragraphs) == payload.get("text") else []


def bound_markers(root, bindings, page):
    """No inferred ownership. Only complete, explicitly identified sibling sets qualify."""
    nodes = {node.get("id"): node for node in root.iter() if node.get("id")}
    if not any("-bullet-" in key for key in nodes):
        return {}
    from services.svg_export_whole_page_adapter import source_fragment_lines

    if len(nodes) != sum(bool(node.get("id")) for node in root.iter()):
        raise ValueError("svg_source_bullet_duplicate_id")
    parents = {child: node for node in root.iter() for child in node}
    blocks = {block.source_block_id: block for block in page.blocks}
    result = {}
    for binding in bindings:
        if binding["kind"] != "text":
            continue
        owner = binding["element_id"]
        if not any(key.startswith(owner + "-bullet-") for key in nodes):
            continue
        block = blocks[binding["source_id"]]
        markers = paragraph_markers(block.payload, owner)
        versioned = {key for key in nodes if key.startswith(owner + "-bullet-font-v1-")}
        if versioned and versioned != {marker["id"] for marker in markers}:
            raise ValueError("svg_source_bullet_font_binding_invalid")
        if not any(marker["id"] in nodes for marker in markers):
            continue
        text = nodes[owner]
        if (binding["text"] != block.payload["text"] or len(text) != len(markers)
                or len({child.get("x") for child in text}) != 1
                or source_fragment_lines(text, binding["text"], parents) is None):
            raise ValueError("svg_source_bullet_text_invalid")
        line_y = [float(line.attrib["y"]) for line in text]
        if any(a >= b for a, b in zip(line_y, line_y[1:])):
            raise ValueError("svg_source_bullet_offset_invalid")
        for index, marker in enumerate(markers):
            node = nodes.get(marker["id"])
            line = text[index]
            if (node is None or node.tag != f"{{{SVG_NS}}}{marker['shape']}"
                    or parents[node] is not parents[text] or len(node) or node.text
                    or set(node.attrib) - {"id", "fill", "x", "y", "width", "height", "cx", "cy", "r"}
                    or not re.fullmatch(r"#[0-9a-fA-F]{6}", node.get("fill", ""))
                    or (line.text or "").strip("\n") != block.payload["paragraphs"][index]["text"]):
                raise ValueError("svg_source_bullet_marker_invalid")
            try:
                if marker["shape"] == "rect":
                    left, top, width, height = (float(node.attrib[k]) for k in ("x", "y", "width", "height"))
                    middle = top + height / 2
                else:
                    radius = float(node.attrib["r"])
                    width = height = 2 * radius
                    left, middle = float(node.attrib["cx"]) - radius, float(node.attrib["cy"])
                gap = float(line.attrib["x"]) - left
            except (KeyError, ValueError, OverflowError):
                raise ValueError("svg_source_bullet_offset_invalid") from None
            # A matching ID alone cannot turn a distant decoration into a bullet.
            pitch = line_y[max(index, 1)] - line_y[max(index, 1) - 1]
            if (not all(math.isfinite(v) for v in (width, height, middle, gap, pitch))
                    or not 0 < width < gap <= 2 * pitch or not 0 < height < pitch
                    or not line_y[index] - pitch < middle <= line_y[index]):
                raise ValueError("svg_source_bullet_offset_invalid")
            paragraph = block.payload["paragraphs"][index]
            family = None if paragraph.get("bulletFontFollowsText") else paragraph.get("bulletFontFamily")
            result[marker["id"]] = (owner, index, marker["char"], gap, node.get("fill"), family)
    return result


def export_markers(root, receipt, manifest):
    if manifest is None or not any("-bullet-" in n.get("id", "") for n in root.iter()):
        return {}
    page = manifest.units[receipt["source_page_index"]]
    if (receipt["manifest_digest"] != manifest.manifest_digest
            or receipt["source_page_id"] != page.source_unit_id):
        raise ValueError("svg_source_bullet_manifest_mismatch")
    return bound_markers(root, receipt["bindings"], page)
