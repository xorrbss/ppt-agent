"""Versioned background for opt-in, whole-page skill authoring.

Only decorative geometry belongs to this layer. All source text and assets
stay in the existing whole-page receipt and retain their source identities.
"""
from xml.etree import ElementTree as ET

from .fixed_geometry import extract_fixed_geometry


def resolve_header(snapshot: dict) -> dict:
    if (not snapshot.get("source_design_base") or not snapshot.get("design_skill_policy")
            or snapshot.get("svg_template") or snapshot.get("common_header")
            or snapshot.get("supplied_template_authoring") or not snapshot.get("source_output_view")
            or snapshot.get("source_authoring_contract") != {"version": "svg-source-whole-page/v1"}):
        raise ValueError("svg_skill_header_scope_invalid")
    canvas = snapshot["canvas"]
    geometry = extract_fixed_geometry(snapshot["template_design_instructions"]["text"],
                                      canvas["width"], canvas["height"])
    if not geometry or not {"title", "route"} <= geometry.keys():
        raise ValueError("svg_skill_header_geometry_required")
    title, route = geometry["title"], geometry["route"]
    if route["y"] + route["h"] > title["y"]:
        raise ValueError("svg_skill_header_rows_overlap")
    return {"version": "skill-header/v1", **geometry}


def header_rules(header: dict) -> str:
    def row(name):
        box = header[name]
        return f'x={box["x"]:.2f} baseline={box["y"] + box["h"] * .78:.2f} maxWidth={box["w"]:.2f}'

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
        "Avoid empty panels. Keep footer marks clear. Design the rest freely within the source contracts."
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
