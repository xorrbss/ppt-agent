"""Explicit paragraph markers for whole-page source SVGs."""
import math
import re

from services.svg_contract import SVG_NS


def paragraph_markers(payload, element_id):
    paragraphs = payload.get("paragraphs")
    if not isinstance(paragraphs, (list, tuple)) or len(paragraphs) < 2:
        return []
    result = []
    for index, paragraph in enumerate(paragraphs):
        if not isinstance(paragraph, dict):
            return []
        char = paragraph.get("bulletChar")
        text = paragraph.get("text")
        if (paragraph.get("bulletKind") != "character" or paragraph.get("bullet") is not True
                or char not in ("■", "▪", "●", "•")
                or (paragraph.get("bulletFontFamily") and not paragraph.get("bulletFontFollowsText"))
                or not isinstance(text, str) or not text.strip() or "\n" in text
                or text.lstrip()[0] in "·•●▪■◆◇◦‣"):
            return []
        result.append({"id": f"{element_id}-bullet-{index}", "char": char,
                       "shape": "rect" if char in "■▪" else "circle"})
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
            result[marker["id"]] = (owner, index, marker["char"], gap, node.get("fill"))
    return result


def export_markers(root, receipt, manifest):
    if manifest is None or not any("-bullet-" in n.get("id", "") for n in root.iter()):
        return {}
    page = manifest.units[receipt["source_page_index"]]
    if (receipt["manifest_digest"] != manifest.manifest_digest
            or receipt["source_page_id"] != page.source_unit_id):
        raise ValueError("svg_source_bullet_manifest_mismatch")
    return bound_markers(root, receipt["bindings"], page)
