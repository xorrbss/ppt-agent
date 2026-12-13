"""Slide-tree inventory for an admitted PPTX. All references stay page-local."""
from __future__ import annotations

import hashlib
import math
import re

from lxml import etree
from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE

from models.svg_template_frame import SvgTemplateFrame
from services.source_content.errors import SourceContentError
from services.source_content.pptx_extraction_constants import (
    A_NS, C_NS, IDENTITY_TRANSFORM, NS, P_NS, R_NS,
)
from services.source_content.pptx_geometry import (
    _apply_affine, _compose_affine, _geometry, _group_child_transform,
)
from services.source_content.pptx_package_parts import _relationship_map
from services.source_content.security import MAX_ENTRY_BYTES
from services.svg_templates.extraction.object_style import read_style
from services.svg_templates.frame_ooxml import OoxmlFrameContext, xml_digest


_P = f"{{{P_NS}}}"
_A = f"{{{A_NS}}}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_CHARTS = frozenset(
    "areaChart area3DChart barChart bar3DChart bubbleChart doughnutChart lineChart "
    "line3DChart ofPieChart pieChart pie3DChart radarChart scatterChart stockChart "
    "surfaceChart surface3DChart".split()
)
_TRUE = {"true", "1", "on"}
_PRESETS = {s.xml_value for s in MSO_AUTO_SHAPE_TYPE if s.xml_value} | {
    "line", "lineInv", "straightConnector1", "bentConnector2", "bentConnector3",
    "bentConnector4", "bentConnector5", "curvedConnector2", "curvedConnector3",
    "curvedConnector4", "curvedConnector5",
}
_TABLE = "a:graphic/a:graphicData/a:tbl"
_CHART = "a:graphic/a:graphicData/c:chart"


def _units(value):
    if not math.isfinite(value):
        raise ValueError("invalid_coordinate")
    return round(float(value), 4) or 0.0


def _transform(context, part, shape, parent, item):
    """Map the four local corners first. Nested rotations cannot use intermediate AABBs."""
    if parent is None:
        raise ValueError("missing_parent_transform")
    group = item["kind"] == "group"
    if group:
        xfrm = shape.find("p:grpSpPr/a:xfrm", NS)
        matrix = _compose_affine(parent, _group_child_transform(shape))
        off, ext = xfrm.find("a:chOff", NS), xfrm.find("a:chExt", NS)
        x = float(off.get("x", "0")) if off is not None else 0.0
        y = float(off.get("y", "0")) if off is not None else 0.0
        w, h = float(ext.get("cx")), float(ext.get("cy"))
        flip_x = xfrm.get("flipH") in _TRUE
        flip_y = xfrm.get("flipV") in _TRUE
        rotation = float(xfrm.get("rot", "0")) / 60000
    else:
        chain = context.typography.placeholder_shape_chain(shape, part_name=part)
        geo = _geometry(shape, inherited_shapes=chain)
        if not geo:
            raise ValueError("missing_transform")
        x, y, w, h = (geo[k] for k in ("x", "y", "cx", "cy"))
        if geo["source"] != "slide":
            item["geometry_source"] = geo["source"]
        flip_x, flip_y = geo.get("flipH", False), geo.get("flipV", False)
        rotation = geo.get("rotationDegrees", 0)
        angle = math.radians(rotation)
        cos, sin = math.cos(angle), math.sin(angle)
        a, b = (-cos, -sin) if flip_x else (cos, sin)
        c, d = (sin, -cos) if flip_y else (-sin, cos)
        mx, my = x + w / 2, y + h / 2
        matrix = _compose_affine(parent, (a, b, c, d, mx - a*mx - c*my, my - b*mx - d*my))
    if rotation:
        item["style"]["rotation"] = _units(rotation)
    if flip_x or flip_y:
        item.update(flip_h=flip_x, flip_v=flip_y)
    points = [
        [_units(v / context.scale) for v in _apply_affine(matrix, px, py)]
        for px, py in ((x, y), (x+w, y), (x+w, y+h), (x, y+h))
    ]
    xs, ys = zip(*points)
    left, top = min(xs), min(ys)
    right, bottom = max(xs), max(ys)
    item["box"] = [left, top, _units(right-left), _units(bottom-top)]
    if rotation or flip_x or flip_y or parent != IDENTITY_TRANSFORM:
        # Corner order also records shear and reflections inherited from groups.
        item["corners"] = points
    if left < 0 or top < 0 or right > context.canvas.width_px or bottom > context.canvas.height_px:
        item["canvas_clipped"] = True
    if w == h == 0:
        item["issues"].append("empty_bounds")
    return matrix


def _paragraph_text(body):
    paragraphs = []
    for para in body.iterfind("a:p", NS):
        paragraphs.append("".join(
            "\n" if child.tag == _A + "br" else child.findtext("a:t", "", NS) or ""
            for child in para if child.tag in {_A+"r", _A+"fld", _A+"br"}
        ))
    return "\n".join(paragraphs)


def _record_text(item, value):
    if value.strip():
        item["text_hash"] = hashlib.sha256(value.encode("utf-8")).hexdigest()
        item["chars"] = len(value)


def _table(tbl, item, context, part):
    from .tables import read_grid
    item["grid"] = read_grid(tbl, resolve_color=lambda fill: context.color(fill, part))
    item["issues"].extend(item["grid"]["issues"])
    rows = [row.findall("a:tc", NS) for row in tbl.iterfind("a:tr", NS)]
    cols = len(tbl.findall("a:tblGrid/a:gridCol", NS))
    if not rows or not cols or any(len(row) != cols for row in rows):
        item["issues"].append("table_grid_incomplete")
    merged = any(
        cell.get("hMerge") in _TRUE or cell.get("vMerge") in _TRUE
        or cell.get("gridSpan", "1") != "1" or cell.get("rowSpan", "1") != "1"
        for row in rows for cell in row
    )
    item.update(rows=len(rows), cols=cols or max(map(len, rows), default=0), merged=merged)
    _record_text(item, "\n".join("\t".join(
        _paragraph_text(body) if (body := cell.find("a:txBody", NS)) is not None else ""
        for cell in row
    ) for row in rows))


def _target(context, relationships, rid, kind):
    target, rel_type = relationships.get(rid, ("", ""))
    # Relationships come from the admitted archive. Only read a package member
    # of the expected type and directory, never follow links or embedded OLE.
    folder = "media" if kind == "image" else "charts"
    if not rel_type.endswith("/" + kind) or not re.fullmatch(rf"ppt/{folder}/[^/\\]+", target):
        return None
    try:
        size = context.package.getinfo(target).file_size
    except KeyError:
        return None
    return target if 0 < size <= MAX_ENTRY_BYTES else None


def _slide_relationships(context, part):
    """Check inherited lookups before handing shapes to the frame's resolvers.

    A relationship type alone must not let another slide masquerade as a
    layout, master or theme. Both resolvers accept the first matching link.
    """
    relationships = current = _relationship_map(context.package, part)
    for kind, folder in (("slideLayout", "slideLayouts"), ("slideMaster", "slideMasters"),
                         ("theme", "theme")):
        targets = {path for path, rel in current.values() if rel.endswith("/" + kind)}
        if not targets:
            break
        if len(targets) != 1 or not re.fullmatch(rf"ppt/{folder}/[^/\\]+\.xml", next(iter(targets))):
            raise ValueError("invalid_frame_ancestry")
        if kind != "theme":
            current = _relationship_map(context.package, next(iter(targets)))
    return relationships


def _chart(context, relationships, chart, item):
    target = _target(context, relationships, chart.get(f"{{{R_NS}}}id"), "chart")
    if not target:
        item["issues"].append("chart_reference_invalid")
        return
    root = context.root(target)
    types = []
    for node in root.iterfind("c:chart/c:plotArea/*", NS):
        if isinstance(node.tag, str) and node.tag.startswith(f"{{{C_NS}}}"):
            name = etree.QName(node).localname
            if name in _CHARTS and name not in types:
                types.append(name)
    if types:
        item.update(chart_type=types[0], chart_types=types)
    else:
        item["issues"].append("chart_type_unsupported")


def _image(context, relationships, cache, fill, item):
    blip = fill.find("a:blip", NS)
    if blip is None:
        item["issues"].append("image_blip_missing")
        return
    if blip.get(f"{{{R_NS}}}link"):
        item["issues"].append("linked_image_unsupported")
    target = _target(context, relationships, blip.get(f"{{{R_NS}}}embed"), "image")
    if target:
        if target not in cache:
            with context.package.open(target) as stream:
                cache[target] = hashlib.file_digest(stream, "sha256").hexdigest()
        item["asset_hash"] = cache[target]
    else:
        item["issues"].append("image_reference_invalid")
    for path, key in (("a:srcRect", "crop"), ("a:stretch/a:fillRect", "fill_rect")):
        rect = fill.find(path, NS)
        if rect is not None:
            try:
                fractions = [_units(int(rect.get(k, "0")) / 100000) for k in "ltrb"]
                if any(fractions):
                    item[key] = fractions
            except (ValueError, OverflowError):
                item["issues"].append("image_crop_invalid")
    if fill.find("a:tile", NS) is not None:
        item["tiled"] = True
    if blip.find(".//{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip") is not None:
        # The standard embed is the compatibility image, not the vector original.
        item["issues"].append("alternate_vector_image")
    for child in blip:
        if child.tag == _A+"alphaModFix":
            amount = child.get("amt", "100000")
            if re.fullmatch(r"[0-9]{1,6}", amount) and int(amount) <= 100000:
                item["style"]["opacity"] = int(amount) / 100000
                continue
        if isinstance(child.tag, str) and child.tag != _A+"extLst":
            item["effects"] = True
            item["issues"].append("image_effect_unsupported")
            break


def _classify(context, part, shape, item):
    if shape.tag == _P + "grpSp":
        return "group", "group"
    if shape.tag == _P + "graphicFrame":
        if shape.find(_TABLE, NS) is not None:
            return "table", "table"
        if shape.find(_CHART, NS) is not None:
            return "chart", "chart"
    if shape.tag not in {_P+"sp", _P+"pic", _P+"cxnSp"}:
        item["issues"].append("object_unsupported")
        return "other", "unknown"
    preset = "line" if shape.tag == _P + "cxnSp" else "rect"
    inherited = context.typography.placeholder_shape_chain(shape, part_name=part)
    for candidate in (shape, *(node for _, node in inherited)):
        geom = candidate.find("p:spPr/a:prstGeom", NS)
        if geom is not None:
            value = geom.get("prst", "")
            if value in _PRESETS:
                preset = value
                adjustments = {}
                for guide in geom.findall("a:avLst/a:gd", NS):
                    name = guide.get("name", "")
                    literal = re.fullmatch(r"val (-?\d{1,10})", guide.get("fmla", ""))
                    if name not in {"adj", "adj1", "adj2"} or not literal or name in adjustments:
                        item["issues"].append("geometry_adjustment_unsupported")
                        continue
                    adjustments[name] = int(literal[1])
                if adjustments:
                    item["adjustments"] = adjustments
            else:
                preset = "unknown"
                item["issues"].append("geometry_invalid")
            break
        if candidate.find("p:spPr/a:custGeom", NS) is not None:
            preset = "custom"
            item["issues"].append("custom_geometry_unsupported")
            break
    if shape.tag == _P + "pic":
        return "image", preset
    body = shape.find("p:txBody", NS)
    if body is not None:
        _record_text(item, _paragraph_text(body))
        if item["chars"]:
            return "text", preset
    if shape.tag == _P + "cxnSp" or preset in {"line", "lineInv", "straightConnector1"}:
        return "line", preset
    return "shape", preset


def _layer(item, width, height):
    kind = item["kind"]
    if kind in {"chart", "table"}:
        return "data"
    if kind in {"shape", "image"}:
        x, y, w, h = item["box"]
        if x <= 1 and y <= 1 and x+w >= width-1 and y+h >= height-1:
            return "background"
    if kind == "image":
        return "image"
    if kind in {"text", "group", "other"}:
        return "content"
    return "decoration"


def _frame_ids(frame, part):
    result = set()
    for element in frame.elements:
        if element.source_part == part:
            result.add(element.source_shape_id)
        if element.raster_preservation:
            for ref in element.raster_preservation.shape_refs:
                source, _, sid = ref.partition("#")
                if source == part:
                    result.add(sid)
    return result


def _children(tree, issues):
    for shape in tree:
        if not isinstance(shape.tag, str) or shape.tag in {_P+"nvGrpSpPr", _P+"grpSpPr", _P+"extLst"}:
            continue
        if shape.tag == _MC + "AlternateContent":
            fallback = shape.find(_MC + "Fallback")
            if fallback is not None:
                issues.append("alternate_content_fallback")
                yield from _children(fallback, issues)
                continue
        marker = shape.find("*/p:cNvPr", NS)
        if marker is not None and marker.get("hidden", "0") in _TRUE:
            continue
        yield shape, marker


def _flags(shape, item):
    props = shape.find("p:grpSpPr" if item["kind"] == "group" else "p:spPr", NS)
    if props is not None and any(
        node.tag in {_A+"scene3d", _A+"sp3d"} or node.tag in {_A+"effectLst", _A+"effectDag"} and len(node)
        for node in props
    ):
        item["effects"] = True
        item["issues"].append("shape_effect_unsupported")
    body = shape.find("p:txBody/a:bodyPr", NS)
    if body is not None and (body.get("vertOverflow") in {"clip", "ellipsis"}
                             or body.get("horzOverflow") == "clip"):
        item["text_clipped"] = True


def read_page(context: OoxmlFrameContext, part: str, source_page: int, frame: SvgTemplateFrame, *,
              source_values=None) -> dict:
    """Inventory only the selected slide, with groups before their children in paint order.

    The frame is separate. frame_member marks slide objects also represented there;
    a mere match on a layout/master shape number is not enough. Invalid geometry
    retains its source pointer with zero bounds and an explicit issue.
    """
    if frame.source_page != source_page:
        raise ValueError("frame_source_page_mismatch")
    width, height = float(context.canvas.width_px), float(context.canvas.height_px)
    objects, issues = [], []
    page = dict(source_page=source_page, width=width, height=height,
                role=frame.role, objects=objects, issues=issues)
    tree = context.root(part).find("p:cSld/p:spTree", NS)
    if tree is None:
        issues.append("slide_tree_missing")
        return page
    relationships = _slide_relationships(context, part)
    from .background import read_background

    page["background"] = read_background(context, part)
    issues.extend(page["background"].get("issues", ()))
    frame_ids = _frame_ids(frame, part)
    seen, media = {}, {}

    def walk(container, parent, parent_matrix):
        for shape, marker in _children(container, issues):
            z = len(objects)
            sid = marker.get("id", "") if marker is not None else ""
            if not re.fullmatch("[0-9]{1,10}", sid):
                sid = ""
            item = dict(id=f"p{source_page}-s{sid}", source_id=sid, z=z,
                        box=[0.0] * 4, style={}, text_hash="", chars=0, asset_hash="",
                        source_xml_digest=xml_digest(shape), issues=[])
            if not sid or sid in seen:
                item["id"] = f"p{source_page}-z{z}"
                if not sid:
                    item["issues"].append("source_id_missing")
                else:
                    item["issues"].append("source_id_duplicate")
                    if "source_id_duplicate" not in seen[sid]["issues"]:
                        seen[sid]["issues"].append("source_id_duplicate")
            else:
                seen[sid] = item
            if parent is not None:
                item["parent_id"] = parent["id"]
            if (sid and sid in frame_ids) or (parent and parent.get("frame_member")):
                item["frame_member"] = True
            kind, geometry = _classify(context, part, shape, item)
            item.update(kind=kind, geometry=geometry)
            try:
                matrix = _transform(context, part, shape, parent_matrix, item)
            except (SourceContentError, ValueError, OverflowError, TypeError):
                matrix = None
                item["issues"].append("group_transform_invalid" if kind == "group" else "geometry_missing_or_invalid")
            _flags(shape, item)
            if kind in {"shape", "line", "text", "image"}:
                read_style(context, shape, part, item)
                fill = shape.find("p:blipFill" if kind == "image" else "p:spPr/a:blipFill", NS)
                if fill is not None:
                    _image(context, relationships, media, fill, item)
                elif kind == "image":
                    item["issues"].append("image_fill_missing")
            elif kind == "table":
                _table(shape.find(_TABLE, NS), item, context, part)
            elif kind == "chart":
                _chart(context, relationships, shape.find(_CHART, NS), item)
            if item.get("canvas_clipped") or item.get("text_clipped") or item.get("crop"):
                item["clipped"] = True
            item["layer"] = _layer(item, width, height)
            if source_values is not None:
                source_values.capture(context, relationships, source_page, shape, item)
            objects.append(item)
            issues.extend(item["issues"])
            if kind == "group":
                walk(shape, item, matrix)

    walk(tree, None, IDENTITY_TRANSFORM)
    page["issues"] = list(dict.fromkeys(issues))
    return page
