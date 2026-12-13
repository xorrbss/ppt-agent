"""Bounded DrawingML table descriptors and a reusable, source-text-free grid."""

from __future__ import annotations

from hashlib import sha256
import re

from lxml import etree as ET

from ._svg_values import format_svg_number_4dp

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_SVG = "http://www.w3.org/2000/svg"
_MAX_CELLS = 1024
_MAX_AXIS = 256
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_FAMILY = re.compile(r"[\w ()+-]{1,80}")
_BOOLEAN = {"0": False, "false": False, "1": True, "true": True}
# A grid is read before its frame is placed. Keep lengths at 96 dpi here,
# then transform the whole typography record into the frame's local pixels.
_PX_PER_PT = 96 / 72
_ALIGN = {"l": "left", "ctr": "center", "r": "right", "just": "justify",
          "justLow": "justify", "dist": "justify", "thaiDist": "justify"}
_ANCHOR = {"t": "top", "ctr": "middle", "b": "bottom"}
_DASH = {"dash": (4, 3), "dot": (1, 3), "dashDot": (4, 3, 1, 3),
         "lgDash": (8, 3), "lgDashDot": (8, 3, 1, 3), "lgDashDotDot": (8, 3, 1, 3, 1, 3),
         "sysDash": (3, 1), "sysDot": (1, 1), "sysDashDot": (3, 1, 1, 1),
         "sysDashDotDot": (3, 1, 1, 1, 1, 1)}


class _InvalidTable(ValueError):
    """Only constant reason codes may flow into extraction metadata."""


def _require(condition, code="invalid_table_grid"):
    if not condition:
        raise _InvalidTable(code)


def _positive(value: str) -> int:
    _require(re.fullmatch(r"[0-9]{1,12}", value) and int(value) > 0, "invalid_table_dimension")
    return int(value)


def _shape(rows: int, cols: int) -> None:
    _require(type(rows) is int and type(cols) is int and rows > 0 and cols > 0)
    _require(max(rows, cols) <= _MAX_AXIS and rows * cols <= _MAX_CELLS, "table_size_limit")


def _paint(props, issues: set[str], resolve_color) -> str | None:
    if props is None:
        return None
    if props.find(_A + "noFill") is not None:
        return "none"
    fill = props.find(_A + "solidFill")
    if fill is not None:
        rgb = fill.find(_A + "srgbClr")
        if len(fill) == 1 and rgb is not None and not len(rgb):
            value = "#" + rgb.get("val", "")
            if _COLOR.fullmatch(value):
                return value.upper()
        if resolve_color is not None:
            try:
                resolved = resolve_color(fill)
                if isinstance(resolved, str) and _COLOR.fullmatch(resolved):
                    return resolved.upper()
            except (ValueError, TypeError, IndexError, RecursionError, SyntaxError):
                pass
        issues.add("unresolved_color")
    elif any(props.find(_A + k) is not None for k in ("gradFill", "blipFill", "pattFill", "grpFill")):
        issues.add("unsupported_fill")
    return None


def _run_style(props, issues: set[str], resolve_color) -> dict:
    style = {}
    if props is None:
        return style
    color = _paint(props, issues, resolve_color)
    if color == "none":
        issues.add("unsupported_text_fill")
    elif color:
        style["text_color"] = color
    size = props.get("sz", "")
    if size:
        if re.fullmatch(r"[0-9]{1,6}", size) and 100 <= int(size) <= 400000:
            style["font_size_pt"] = int(size) / 100
        else:
            issues.add("unsupported_font_size")
    bold = props.get("b")
    if bold is not None:
        if bold in _BOOLEAN:
            style["font_weight"] = 700 if _BOOLEAN[bold] else 400
        else:
            issues.add("unsupported_font_weight")
    for name in ("latin", "ea"):
        font = props.find(_A + name)
        if font is not None:
            family = font.get("typeface", "")
            if _FAMILY.fullmatch(family) and not family.startswith("+"):
                style["font_family"] = family
                break
            issues.add("unresolved_font_family")
    if props.get("spc") is not None:
        style["spacing_pt"] = _amount(props.get("spc"), 0, issues, -400000, 400000) / 100
    return style


def _borders(props, issues: set[str], resolve_color) -> dict:
    borders = {}
    if props is None:
        return borders
    for side in ("L", "R", "T", "B", "TlToBr", "BlToTr"):
        line = props.find(_A + "ln" + side)
        if line is None:
            continue
        color = _paint(line, issues, resolve_color)
        if color == "none" or line.get("w") == "0":
            borders[side] = {"color": "none", "width_pt": 0}
            continue
        width = line.get("w", "12700")
        dash = line.find(_A + "prstDash")
        pattern = dash.get("val") if dash is not None else "solid"
        if (not color or not re.fullmatch(r"[0-9]{1,8}", width)
                or int(width) > 20116800 or line.get("cmpd", "sng") != "sng"
                or (pattern != "solid" and pattern not in _DASH)
                or line.find(_A + "custDash") is not None):
            issues.add("custom_borders_unsupported")
            continue
        borders[side] = {"color": color, "width_pt": int(width) / 12700, "dash": pattern}
    return borders


def _amount(raw, default, issues, minimum=0, maximum=51206400):
    if raw is None:
        return default
    if re.fullmatch(r"-?[0-9]{1,10}", raw) and minimum <= int(raw) <= maximum:
        return int(raw)
    issues.add("unsupported_table_spacing")
    return default


def _layout(tc, props, issues):
    body = tc.find(f"{_A}txBody/{_A}bodyPr")
    attrs = body.attrib if body is not None else {}
    cell = props.attrib if props is not None else {}
    anchor = cell.get("anchor", attrs.get("anchor", "t"))
    wrap = attrs.get("wrap", "square")
    if anchor not in _ANCHOR or wrap not in ("none", "square") or cell.get("vert", "horz") != "horz":
        issues.add("unsupported_cell_alignment")
    margins = [
        _amount(cell.get("mar" + side, attrs.get(side.lower() + "Ins")), default, issues) / 9525
        for side, default in (("L", 91440), ("T", 45720), ("R", 91440), ("B", 45720))
    ]
    fit = body.find(_A + "normAutofit") if body is not None else None
    scale = _amount(fit.get("fontScale"), 100000, issues, 1000, 100000) if fit is not None else 100000
    reduction = _amount(fit.get("lnSpcReduction"), 0, issues, 0, 20000) if fit is not None else 0
    return {"anchor": _ANCHOR.get(anchor, "top"), "wrap": wrap != "none",
            "insets": margins, "paragraphs": []}, scale / 100000, 1 - reduction / 100000


def _paragraph(tc, p, issues, resolve_color):
    props = p.find(_A + "pPr")
    level = _amount(props.get("lvl"), 0, issues, 0, 8) if props is not None else 0
    base = f"{_A}txBody/{_A}lstStyle/"
    defaults = {}
    align = "l"
    spacing = {}
    for layer in (tc.find(base + _A + "defPPr"), tc.find(base + _A + f"lvl{level + 1}pPr"), props):
        if layer is None:
            continue
        defaults.update(_run_style(layer.find(_A + "defRPr"), issues, resolve_color))
        align = layer.get("algn", align)
        for name in ("lnSpc", "spcBef", "spcAft"):
            node = layer.find(_A + name)
            if node is not None and len(node):
                spacing[name] = node[0]
    if align not in _ALIGN:
        issues.add("unsupported_cell_alignment")
    para = {"align": _ALIGN.get(align, "left"), "line_spacing": 1.0, "before": 0.0, "after": 0.0}
    for name, node in spacing.items():
        line = name == "lnSpc"
        if node.tag == _A + "spcPts":
            value = _amount(node.get("val"), 0, issues, maximum=158400) * _PX_PER_PT / 100
            if line and value:
                para["line_px"] = value
        elif node.tag == _A + "spcPct":
            value = _amount(node.get("val"), 100000 if line else 0, issues, maximum=13200000) / 100000
            if line:
                para["line_spacing"] = value or 1.0
            else:
                para["before_pct" if name == "spcBef" else "after_pct"] = value
                continue
        else:
            issues.add("unsupported_table_spacing")
            continue
        if not line:
            para["before" if name == "spcBef" else "after"] = value
    return para, defaults


def _run_record(hints, length, scale):
    return {
        "length": length, "font_family": hints.get("font_family", "sans-serif"),
        "font_size": hints.get("font_size_pt", 12) * _PX_PER_PT * scale,
        "font_weight": hints.get("font_weight", 400),
        "text_color": hints.get("text_color", "#000000"),
        "spacing": hints.get("spacing_pt", 0) * _PX_PER_PT,
    }


def _content(tc, issues: set[str], resolve_color, inherited_fill):
    props = tc.find(_A + "tcPr")
    fill = _paint(props, issues, resolve_color) or inherited_fill
    borders = _borders(props, issues, resolve_color)
    layout, scale, line_scale = _layout(tc, props, issues)
    paragraphs = []
    common = None
    for p in tc.iterfind(f"{_A}txBody/{_A}p"):
        para, defaults = _paragraph(tc, p, issues, resolve_color)
        runs = []
        parts = []
        for run in p:
            if run.tag in (_A + "pPr", _A + "endParaRPr"):
                continue
            if run.tag == _A + "br":
                part = "\n"
            elif run.tag in (_A + "r", _A + "fld"):
                if run.tag == _A + "fld":
                    issues.add("cached_field_text")
                part = _normalize(run.findtext(_A + "t", ""))
            else:
                issues.add("unsupported_text_run")
                continue
            parts.append(part)
            hints = defaults | _run_style(run.find(_A + "rPr"), issues, resolve_color)
            if part:
                runs.append(_run_record(hints, len(part), scale))
            if part and run.tag != _A + "br":
                if common is None:
                    common = hints
                elif hints != common:
                    issues.add("mixed_text_style")
                    common = {k: v for k, v in common.items() if hints.get(k) == v}
        paragraph = "".join(parts)
        em = max((run["font_size"] for run in runs),
                 default=defaults.get("font_size_pt", 12) * _PX_PER_PT * scale)
        for key in ("before", "after"):
            if key + "_pct" in para:
                para[key] = para.pop(key + "_pct") * em
        para["line_spacing"] *= line_scale
        if "line_px" in para:
            para["line_px"] *= line_scale
        paragraphs.append(paragraph)
        layout["paragraphs"].append({**para, "length": len(paragraph), "runs": runs})
    text = "\n".join(paragraphs)
    style = common or {}
    if "font_size_pt" in style:
        style["font_size_pt"] *= scale
    if borders:
        style["borders"] = borders
    if fill:
        style["fill"] = fill
    return {"chars": len(text), "text_hash": sha256(text.encode("utf-8")).hexdigest() if text else "",
            "style": style, "typography": layout}


def _normalize(value):
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _claim(owners: dict, cell: dict, rows: int, cols: int) -> None:
    """Claim an anchor's rectangle once, rejecting crossing or off-grid spans."""
    r, c = cell["row"], cell["col"]
    h, w = cell.get("row_span"), cell.get("col_span")
    _require(
        type(h) is int and type(w) is int and 0 < h <= rows - r and 0 < w <= cols - c,
        "invalid_table_span",
    )
    for i in range(r, r + h):
        for j in range(c, c + w):
            _require((i, j) not in owners, "overlapping_table_merge")
            owners[i, j] = cell


def _row_fill(tr, props, index, count, issues, resolve_color):
    for layer in (tr.find(_A + "trPr"), tr):
        fill = _paint(layer, issues, resolve_color)
        if fill:
            return fill
    if props is None:
        return None
    # Inline table styles can supply band/header fills. External tableStyleId
    # references need package context and remain explicitly unresolved.
    inline = props.find(_A + "tblStyle")
    if inline is not None:
        first = _BOOLEAN.get(props.get("firstRow"))
        regions = []
        if first and index == 0:
            regions.append("firstRow")
        if _BOOLEAN.get(props.get("lastRow")) and index == count - 1:
            regions.append("lastRow")
        if _BOOLEAN.get(props.get("bandRow")):
            regions.append("band1H" if (index - int(bool(first))) % 2 == 0 else "band2H")
        for name in (*regions, "wholeTbl"):
            layer = inline.find(f"{_A}{name}/{_A}tcStyle/{_A}fill")
            fill = _paint(layer, issues, resolve_color)
            if fill:
                return fill
    return _paint(props, issues, resolve_color)


def _read_cells(trs: list, cols: int, issues: set[str], resolve_color, props) -> list[dict]:
    owners = {}
    cells = []
    for r, tr in enumerate(trs):
        row_fill = _row_fill(tr, props, r, len(trs), issues, resolve_color)
        tcs = tr.findall(_A + "tc")
        _require(len(tcs) == cols, "table_grid_incomplete")
        for c, tc in enumerate(tcs):
            owner = owners.get((r, c))
            h = _positive(tc.get("rowSpan", "1"))
            w = _positive(tc.get("gridSpan", "1"))
            horizontal = _BOOLEAN.get(tc.get("hMerge", "0"))
            vertical = _BOOLEAN.get(tc.get("vMerge", "0"))
            _require(
                horizontal == bool(owner and c > owner["col"])
                and vertical == bool(owner and r > owner["row"]),
                "invalid_merge_flags",
            )
            if owner:
                # DrawingML can repeat the origin's span along the top or left edge.
                _require(
                    (h == 1 or (not vertical and h == owner["row_span"]))
                    and (w == 1 or (not horizontal and w == owner["col_span"])),
                    "invalid_continuation_span",
                )
            cell = {
                "id": f"r{r}c{c}", "row": r, "col": c,
                "row_span": 1 if owner else h, "col_span": 1 if owner else w,
                "covered_by": owner["id"] if owner else None,
                **_content(tc, issues, resolve_color, row_fill),
            }
            if not owner:
                _claim(owners, cell, len(trs), cols)
            elif cell["chars"]:
                issues.add("covered_cell_has_text")
            cells.append(cell)
    return cells


def read_grid(tbl, *, resolve_color=None) -> dict:
    """Read every physical cell, using fractions of table width and height.

    A false valid flag indicates unusable geometry. Style issues are advisory.
    """
    try:
        _require(ET.iselement(tbl) and tbl.tag == _A + "tbl", "invalid_table_root")
        length = 0
        for count, node in enumerate(tbl.iter(), 1):
            _require(count <= 32768, "table_node_limit")
            _require(isinstance(node.tag, str), "unsupported_table_node")
            length += len(node.text or "") + sum(len(s) for s in node.attrib.values())
            _require(length <= 262144, "table_content_limit")
        grids = tbl.findall(_A + "tblGrid")
        _require(len(grids) == 1, "table_grid_incomplete")
        columns = grids[0].findall(_A + "gridCol")
        trs = tbl.findall(_A + "tr")
        _shape(len(trs), len(columns))
        heights = [_positive(tr.get("h", "")) for tr in trs]
        widths = [_positive(col.get("w", "")) for col in columns]
        height, width = sum(heights), sum(widths)
        issues = set()
        props = tbl.find(_A + "tblPr")
        if props is not None and any(n.tag not in (_A + "solidFill", _A + "noFill") for n in props):
            issues.add("table_style_unresolved")
        if props is not None:
            _require(props.get("rtl", "0") in ("0", "false"), "unsupported_table_direction")
        cells = _read_cells(trs, len(columns), issues, resolve_color, props)
        return {
            "valid": True, "issues": sorted(issues),
            "rows": len(trs), "cols": len(columns),
            "merged": any(cell["covered_by"] for cell in cells),
            "row_heights": [v / height for v in heights],
            "col_widths": [v / width for v in widths],
            "height_pt": height / 12700,
            "cells": cells,
        }
    except _InvalidTable as exc:
        return {"valid": False, "issues": [str(exc)], "cells": []}


def _number(value) -> float:
    _require(type(value) in (int, float) and -1e12 <= value <= 1e12, "invalid_table_number")
    return float(value)


def _fmt(value: float) -> str:
    return format_svg_number_4dp(value) or "0"


def _edges(start: float, extent: float, sizes, count: int) -> list[float]:
    _require(isinstance(sizes, list) and len(sizes) == count and extent > 0)
    points = [round(start, 4)]
    total = 0.0
    for size in sizes:
        total += _number(size)
        end = round(start + total * extent, 4)
        _require(end > points[-1], "invalid_table_dimension")
        points.append(end)
    _require(abs(total - 1) < 1e-8, "invalid_table_dimension")
    return points


def _color(value) -> str:
    _require(
        isinstance(value, str) and (value == "none" or _COLOR.fullmatch(value)),
        "invalid_table_color",
    )
    return value


def _font(style, size, spacing=0):
    family = style.get("font_family", "sans-serif")
    weight = style.get("font_weight", 400)
    _require(isinstance(family, str) and _FAMILY.fullmatch(family)
             and type(weight) is int and weight in (400, 700)
             and 0 < size <= 1e7, "invalid_table_font")
    color = _color(style.get("text_color", "#000000"))
    _require(color != "none", "invalid_table_color")
    return {"font_family": family, "font_weight": weight, "font_size": size,
            "text_color": color, "spacing": spacing}


def _binding(cell, box, value, scale):
    style = cell["style"]
    size = (_number(style["font_size_pt"]) * scale if "font_size_pt" in style
            else min(16.0, box[3] * 0.75))
    font = _font(style, size, _number(style.get("spacing_pt", 0)) * scale)
    layout = cell.get("typography", {})
    _require(isinstance(layout, dict), "invalid_table_style")
    ratio = scale / _PX_PER_PT
    insets = layout.get("insets")
    if insets is None:
        # Legacy grids have no extracted margins or vertical alignment.
        margins = [2.0, 0.0, 2.0, 0.0]
    else:
        _require(isinstance(insets, list) and len(insets) == 4, "invalid_table_style")
        margins = [_number(v) * ratio for v in insets]
    paragraphs = layout.get("paragraphs", [])
    anchor = layout.get("anchor", "middle")
    wrap = layout.get("wrap", True)
    _require(isinstance(paragraphs, list) and anchor in _ANCHOR.values()
             and type(wrap) is bool, "invalid_table_style")
    same = bool(value) and cell.get("text_hash") == sha256(value.encode("utf-8")).hexdigest()
    records = []
    for para in paragraphs:
        _require(isinstance(para, dict) and para.get("align") in _ALIGN.values(), "invalid_table_style")
        record = {"align": para["align"], "line_spacing": _number(para.get("line_spacing", 1)),
                  "before": _number(para.get("before", 0)) * ratio,
                  "after": _number(para.get("after", 0)) * ratio, "runs": []}
        if para.get("line_px") is not None:
            record["line_px"] = _number(para["line_px"]) * ratio
        if same:
            # The shared renderer validates the source offsets and the complete
            # paragraph/run coverage before measuring source text.
            _require(isinstance(para.get("runs"), list), "invalid_table_style")
            record["length"] = para.get("length")
            for run in para["runs"]:
                _require(isinstance(run, dict), "invalid_table_style")
                face = _font(run, _number(run.get("font_size", size / ratio)) * ratio,
                             _number(run.get("spacing", 0)) * ratio)
                record["runs"].append({"length": run.get("length"), **face})
        records.append(record)
    return {"style": font, "text_hash": cell.get("text_hash", ""), "local_box": box,
            "typography": {"anchor": anchor, "wrap": wrap, "insets": margins, "paragraphs": records}}


def _label(group, bounds, value, cell, scale):
    from xml.etree import ElementTree as XML
    from .typeset import render_text

    value = _normalize(value)
    box = [float(bounds[k]) for k in ("x", "y", "width", "height")]
    binding = _binding(cell, box, value, scale)
    font = binding["style"]
    text = XML.Element("text", {
        "font-family": font["font_family"], "font-weight": str(font["font_weight"]),
        "font-size": _fmt(font["font_size"]), "fill": font["text_color"],
        "{http://www.w3.org/XML/1998/namespace}space": "preserve",
    })
    report = render_text(text, value, binding)
    if report["overflow"]:
        # Recover internal padding before going below the text size floor. The
        # physical and merged cell boundaries never change.
        margins = binding["typography"]["insets"]
        compact = [min(n, 1.0 if i % 2 == 0 else 0.5) for i, n in enumerate(margins)]
        if compact != margins:
            retry = {**binding, "typography": {**binding["typography"], "insets": compact}}
            report = render_text(text, value, retry)
            text.set("data-padding-adjusted", "true")
    _require("".join(text.itertext()) == value, "table_text_mismatch")
    if report["overflow"]:
        text.set("data-fit", "overflow")
    # ElementTree serializes literal text as escaped XML, including user edits.
    rendered = ET.fromstring(XML.tostring(text, encoding="utf-8"))
    _require(all(node.tag in ("tspan", f"{{{_SVG}}}tspan") and "id" not in node.attrib
                 for node in rendered.iterdescendants()) and "id" not in rendered.attrib, "invalid_table_text")
    group.append(rendered)
    return report


def _draw_borders(group, borders: dict, x0, y0, x1, y1, scale):
    edges = {"T": (x0, y0, x1, y0), "B": (x0, y1, x1, y1),
             "L": (x0, y0, x0, y1), "R": (x1, y0, x1, y1),
             "TlToBr": (x0, y0, x1, y1), "BlToTr": (x0, y1, x1, y0)}
    for side, border in borders.items():
        _require(side in edges and isinstance(border, dict), "invalid_table_border")
        width = _number(border["width_pt"]) * scale
        color = _color(border["color"])
        if not width or color == "none":
            continue
        _require(0 < width <= 1e7, "invalid_table_border")
        line = ET.SubElement(group, "line", stroke=color, **{"stroke-width": _fmt(width)})
        for key, value in zip(("x1", "y1", "x2", "y2"), edges[side]):
            line.set(key, _fmt(value))
        pattern = border.get("dash", "solid")
        if pattern != "solid":
            _require(isinstance(pattern, str) and pattern in _DASH, "invalid_table_border")
            array = _DASH[pattern]
            line.set("stroke-dasharray", " ".join(_fmt(v * width) for v in array))


def _cell_borders(group, cell, grid, xs, ys, scale):
    r, c = cell["row"], cell["col"]
    end_r, end_c = r + cell["row_span"], c + cell["col_span"]
    borders = cell["style"].get("borders", {})
    _require(isinstance(borders, dict), "invalid_table_border")
    bounds = (xs[c], ys[r], xs[end_c], ys[end_r])
    if (end_r, end_c) == (r + 1, c + 1):
        _draw_borders(group, borders, *bounds, scale)
        return

    # Merged cells can store their outer strokes on the physical continuation
    # cells. Only use those edges, never draw internal grid lines.
    remaining = borders.copy()
    for side in ("L", "R", "T", "B"):
        if side in ("L", "R"):
            edge = [(i, c if side == "L" else end_c - 1) for i in range(r, end_r)]
        else:
            edge = [(r if side == "T" else end_r - 1, j) for j in range(c, end_c)]
        parts = []
        for i, j in edge:
            source = grid["cells"][i * grid["cols"] + j]
            _require(isinstance(source, dict) and isinstance(source.get("style"), dict))
            segment = source["style"].get("borders", {})
            _require(isinstance(segment, dict), "invalid_table_border")
            parts.append(segment.get(side, borders.get(side)))
        if all(part == borders.get(side) for part in parts):
            continue
        remaining.pop(side, None)
        for (i, j), part in zip(edge, parts):
            if part is not None:
                _draw_borders(group, {side: part}, xs[j], ys[i], xs[j + 1], ys[i + 1], scale)
    _draw_borders(group, remaining, *bounds, scale)


def table_svg(
    grid: dict, box: list[float], values: dict | None = None, *, diagnostics: dict | None = None,
) -> str:
    """Draw one rectangle per anchor. Only supplied r0c0-style keys add text.

    Optional diagnostics receive fit reports keyed by cell ID, without text.
    Invalid geometry, coverage or substitutions raise ValueError with a safe code.
    """
    _require(isinstance(grid, dict) and grid.get("valid") is True)
    rows, cols = grid.get("rows"), grid.get("cols")
    _shape(rows, cols)
    cells = grid.get("cells")
    _require(isinstance(cells, list) and len(cells) == rows * cols)
    _require(isinstance(box, (list, tuple)) and len(box) == 4, "invalid_table_box")
    x, y, w, h = map(_number, box)
    xs = _edges(x, w, grid.get("col_widths"), cols)
    ys = _edges(y, h, grid.get("row_heights"), rows)
    height_pt = _number(grid.get("height_pt"))
    _require(height_pt > 0, "invalid_table_dimension")
    if values is None:
        values = {}
    _require(isinstance(values, dict) and len(values) <= len(cells), "invalid_table_values")
    root = ET.Element(
        "svg", nsmap={None: _SVG}, x=_fmt(x), y=_fmt(y),
        width=_fmt(w), height=_fmt(h), viewBox=" ".join(map(_fmt, (x, y, w, h))),
    )
    _require(diagnostics is None or isinstance(diagnostics, dict), "invalid_table_diagnostics")
    root.set("overflow", "visible")
    reports = {}
    owners = {}
    used = 0
    length = 0
    for i, cell in enumerate(cells):
        r, c = divmod(i, cols)
        key = f"r{r}c{c}"
        _require(
            isinstance(cell, dict) and cell.get("id") == key
            and type(cell.get("row")) is int and cell["row"] == r
            and type(cell.get("col")) is int and cell["col"] == c
        )
        owner = owners.get((r, c))
        if owner:
            _require(
                cell.get("covered_by") == owner["id"]
                and cell.get("row_span") == cell.get("col_span") == 1,
                "invalid_table_coverage",
            )
            continue
        _require(cell.get("covered_by") is None, "invalid_table_coverage")
        _claim(owners, cell, rows, cols)
        rs, cs = cell["row_span"], cell["col_span"]
        bounds = {
            "x": _fmt(xs[c]), "y": _fmt(ys[r]),
            "width": _fmt(xs[c + cs] - xs[c]), "height": _fmt(ys[r + rs] - ys[r]),
        }
        style = cell.get("style")
        _require(isinstance(style, dict), "invalid_table_style")
        group = ET.SubElement(root, "g", {
            "id": key, "data-row": str(r), "data-col": str(c),
            "data-row-span": str(rs), "data-col-span": str(cs),
        })
        ET.SubElement(group, "rect", **bounds, fill=_color(style.get("fill", "none")))
        _cell_borders(group, cell, grid, xs, ys, h / height_pt)
        if key in values:
            value = values[key]
            _require(isinstance(value, str) and len(value) <= 2048, "invalid_table_value")
            used += 1
            length += len(value)
            _require(length <= 65536, "table_value_limit")
            try:
                reports[key] = _label(group, bounds, value, cell, h / height_pt)
            except _InvalidTable:
                raise
            except (ValueError, OverflowError, ET.XMLSyntaxError):
                raise _InvalidTable("invalid_table_value") from None
    _require(grid.get("merged") is any(c.get("covered_by") for c in cells), "invalid_table_coverage")
    _require(used == len(values), "invalid_table_value_key")
    if diagnostics is not None:
        diagnostics.update(reports)
    return ET.tostring(root, encoding="unicode")
