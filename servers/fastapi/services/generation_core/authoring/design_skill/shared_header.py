"""Versioned background for opt-in, whole-page skill authoring.

Only decorative geometry belongs to this layer. All source text and assets
stay in the existing whole-page receipt and retain their source identities.
"""
import math
from xml.etree import ElementTree as ET

from .fixed_geometry import extract_fixed_geometry


def resolve_header(snapshot: dict, *, version="skill-header/v3") -> dict:
    if version not in {"skill-header/v1", "skill-header/v2", "skill-header/v3"}:
        raise ValueError("svg_skill_header_version_invalid")
    if (not snapshot.get("source_design_base") or not snapshot.get("design_skill_policy")
            or snapshot.get("svg_template") or snapshot.get("common_header")
            or snapshot.get("supplied_template_authoring") or not snapshot.get("source_output_view")
            or snapshot.get("source_authoring_contract") != {"version": "svg-source-whole-page/v1"}):
        raise ValueError("svg_skill_header_scope_invalid")
    canvas = snapshot["canvas"]
    geometry = extract_fixed_geometry(snapshot["template_design_instructions"]["text"],
                                      canvas["width"], canvas["height"], typography=version != "skill-header/v1")
    if not geometry or not {"title", "route"} <= geometry.keys():
        raise ValueError("svg_skill_header_geometry_required")
    title, route = geometry["title"], geometry["route"]
    if route["y"] + route["h"] > title["y"]:
        raise ValueError("svg_skill_header_rows_overlap")
    return {"version": version, **geometry}


def header_rules(header: dict) -> str:
    def row(name):
        box = header[name]
        return f'x={box["x"]:.2f} baseline={box["y"] + box["h"] * .78:.2f} maxWidth={box["w"]:.2f}'

    sizing = ""
    if header.get("title_px"):
        sizing += f' Title font-size {header["title_px"]}px; keep the whole heading on one line when it fits.'
    if header.get("number"):
        sizing += " Reserve the number box. Server numbers body pages. Preserve any existing source number exactly once."
    return (
        "\nMandatory skill_header geometry supersedes advisory frame styling only. "
        "The server paints the header background, accent and diagonal behind your text. "
        "Start with a flat canvas background rect. Do NOT draw header panels or artwork. "
        f'All body ink starts at or below y={header["header"]["h"]:.2f}. '
        "YOU must draw all source text exactly once with original source ids. "
        f'Place chapter, section number and section name left-to-right in route ({row("route")}); '
        f'place the most specific page heading in title ({row("title")}), left aligned, high contrast. '
        "Keep compound headings intact including separators. Never promote a chapter over a page title. "
        "Leave missing roles empty. Use a governing strip below only for a distinct source assertion; "
        "never repeat a title there. Reserve bottom conclusion ink only for an actual separate takeaway. "
        "Avoid empty panels. Keep footer marks clear. Design the rest freely within the source contracts." + sizing
    )


def paint_header(root: ET.Element, geometry: dict) -> str:
    """Paint behind source ink in both live authoring and exact raw replay."""
    namespace = root.tag.rpartition("}")[0] + "}" if "}" in root.tag else ""
    index = 0
    for child in root:
        if child.tag in {namespace + name for name in ("defs", "title", "desc", "metadata", "style")}:
            index += 1
            continue
        if child.tag == namespace + "rect" and not child.get("transform"):
            try:
                canvas = all(float(child.get(k, "0")) == 0 for k in ("x", "y")) and all(
                    child.get(k) == "100%" or float(child.get(k, "0")) == geometry[k]
                    for k in ("width", "height"))
            except ValueError:
                canvas = False
            if canvas:
                index += 1
        break
    for key in ("header", "right", "diagonal"):
        if key not in geometry:
            continue
        box = geometry[key]
        if key == "diagonal":
            points = " ".join(f"{x:.4f},{y:.4f}" for x, y in box["points"])
            node = ET.Element(namespace + "polygon", points=points, fill=box["fill"])
        else:
            node = ET.Element(namespace + "rect", x=str(box["x"]), y=str(box["y"]),
                              width=str(box["w"]), height=str(box["h"]), fill=box["fill"])
        root.insert(index, node)
        index += 1
    return geometry["version"]


def finish_body_header(root, snapshot, page, template):
    """Adjust only a proven single-line source heading; reuse master numbering."""
    from services.source_content.digests import digest_json
    from utils.svg_template_fonts import measure_font

    geometry = snapshot["skill_fixed_header"]
    box = geometry["title"]
    baseline = box["y"] + box["h"] * .78
    texts = list(root.iter("{http://www.w3.org/2000/svg}text"))
    try:
        titles = [t for t in texts if abs(float(t.get("y", "-1")) - baseline) < 1]
        if len(titles) != 1 or titles[0] not in root:
            return template
        node = titles[0]
        if (len(node) or not node.text or node.get("transform") or node.get("style")
                or node.get("text-anchor", "start") != "start"
                or abs(float(node.get("x", "-1")) - box["x"]) >= 1):
            return template
        size = geometry.get("title_px")
        if size and not any(k in node.attrib for k in ("textLength", "letter-spacing", "dx", "dy")):
            face = measure_font(node.get("font-family"), node.get("font-weight", "400"), 100)
            limit = min(box["w"], geometry.get("right", {}).get("x", geometry["width"]) - box["x"])
            if "diagonal" in geometry:
                limit = min(limit, min(x for x, y in geometry["diagonal"]["points"]) - box["x"])
            left, top, right, bottom = face.getbbox(node.text, anchor="ls")
            if (right * size / 100 <= limit and top * size / 100 >= box["y"] - baseline
                    and bottom * size / 100 <= box["y"] + box["h"] - baseline):
                node.set("font-size", str(size))
        number = geometry.get("number")
        if not number or template.get("system_furniture"):
            return template
        if any(b.payload.get("placeholderType") in ("sldNum", "ctrTitle")
               or b.semantic_role in ("page_number", "cover", "closing") for b in page.blocks):
            return template
        for text in texts:
            if float(text.get("y", "0")) >= number["y"] - 2:
                return template
        for img in root.iter("{http://www.w3.org/2000/svg}image"):
            x, y, w, h = (float(img.get(key, "0")) for key in ("x", "y", "width", "height"))
            if (x < number["x"] + number["w"] and x + w > number["x"]
                    and y < number["y"] + number["h"] and y + h > number["y"]):
                return template
    except (TypeError, ValueError, OSError):
        # Unmeasurable title or non-scalar coordinates: leave source layout intact.
        return template
    size = min(12, number["h"] * .8)
    if geometry["version"] == "skill-header/v3" and snapshot.get("readability_policy"):
        from services.document_canvas_generation import svg_quality_font_floor

        floor = svg_quality_font_floor(snapshot["readability_policy"])
        size = max(size, math.ceil(floor * 2) / 2)
        if size > number["h"] * .8 or size * 2 > number["w"]:
            # Never shrink below the print floor or enlarge a reserved footer.
            return template
    item = dict(id="svg-system-master-page-number", kind="pageNumber",
                x=number["x"], y=number["y"], width=number["w"], height=number["h"],
                font_family=snapshot["tokens"]["body_font"], font_size=size,
                font_weight=400, fill=geometry["header"]["fill"])
    return {**template, "system_furniture": {"elements": [item], "digest": digest_json([item])}}
