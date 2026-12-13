"""Transient native chart evidence for template replay, never for export."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from zipfile import BadZipFile

from services.source_content.errors import SourceContentError
from services.source_content.pptx_semantics import _extract_chart
from services.svg_templates.frame_ooxml import xml_digest
from utils.hashing import canonical_json_digest
from .objects import C_NS, NS, R_NS, _CHART, _target

_C = f"{{{C_NS}}}"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _require(condition):
    if not condition:
        raise ValueError("svg_template_chart_unproven")


def _children(node, allowed, repeat=None):
    """Reject duplicate singleton fields and unrepresented chart semantics."""
    tags = {_C + name for name in allowed.split()}
    seen = set()
    for child in node:
        _require(child.tag in tags and (child.tag not in seen or child.tag == repeat))
        seen.add(child.tag)


def _val(node, key, default=None):
    element = node.find(_C + key)
    if element is None:
        return default
    _require(not len(element) and "val" in element.attrib)
    return element.get("val")


def _axis(plot, chart, facts, kind):
    category, value = plot.find("c:catAx", NS), plot.find("c:valAx", NS)
    axes = {axis["kind"]: axis for axis in facts["axes"]}
    _require(len(facts["axes"]) == 2 and set(axes) == {"catAx", "valAx"})
    positions = ("b", "l") if kind == "column" else ("l", "b")
    ids = [node.get("val") for node in chart.findall("c:axId", NS)]
    _require(len(ids) == 2 and len(set(ids)) == 2 and all(i and i.isdecimal() for i in ids))
    common = "axId scaling delete axPos numFmt majorTickMark minorTickMark tickLblPos spPr txPr crossAx crosses "
    for node, key, position in zip((category, value), ("catAx", "valAx"), positions):
        _children(node, common + ("auto lblAlgn lblOffset noMultiLvlLbl" if key == "catAx"
                                  else "crossBetween majorGridlines"))
        _children(node.find("c:scaling", NS), "orientation")
        axis = axes[key]
        _require(axis["id"] in ids and axis["crossAxisId"] in ids and axis["id"] != axis["crossAxisId"]
                 and not axis["title"] and axis["orientation"] == "minMax" and axis["crosses"] == "autoZero"
                 and _val(node, "axPos") == position and _val(node, "delete", "0") in {"0", "false"}
                 and _val(node, "tickLblPos", "nextTo") == "nextTo"
                 and axis["numberFormat"] in ({"General"} if key == "catAx" else {"General", "0"}))
    _require(_val(value, "crossBetween") == "between")
    fmt = axes["valAx"]["numberFormat"]
    # The shared export policy rejects all non-General axis formats. This
    # projection can also prove the identity format "0" on integer data only.
    # The axis allowlist above excludes bounds, units, logs and custom crossings.
    _require(facts["unsupported"] == (["axis_semantics"] if fmt == "0" else []))
    return {"minimum": None, "maximum": None, "majorUnit": None, "numberFormat": fmt,
            "orientation": "minMax", "crosses": "autoZero",
            "categoryPosition": positions[0], "valuePosition": positions[1]}


def _paint(series, axis):
    result = {}
    for key, node, path in (
        ("series", series, "c:spPr/a:solidFill"),
        ("label", series, "c:dLbls/c:txPr/a:p/a:pPr/a:defRPr/a:solidFill"),
        ("axis", axis, "c:txPr/a:p/a:pPr/a:defRPr/a:solidFill"),
        ("grid", axis, "c:majorGridlines/c:spPr/a:ln/a:solidFill"),
    ):
        fills = node.findall(path, NS)
        if len(fills) == 1 and len(fills[0]) == 1:
            rgb = fills[0].find("a:srgbClr", NS)
            if rgb is not None and not len(rgb) and re.fullmatch("[0-9a-fA-F]{6}", rgb.get("val", "")):
                result[key] = "#" + rgb.get("val").upper()
    return result


def _labels(chart, series):
    show, position = False, None
    for node in (chart.find("c:dLbls", NS), series.find("c:dLbls", NS)):
        if node is None:
            continue
        flags = "showLegendKey showCatName showSerName showPercent showBubbleSize showLeaderLines"
        _children(node, "spPr txPr dLblPos showVal extLst " + flags)
        _require(all(_val(node, key, "0") in {"0", "false"} for key in flags.split()))
        raw = _val(node, "showVal", "1" if show else "0")
        _require(raw in {"0", "false", "1", "true"})
        show = raw in {"1", "true"}
        position = _val(node, "dLblPos", position)
    _require(not show or position == "outEnd")
    return show


def _cache(series, field, kind, count):
    node = series.find(_C + field)
    _children(node, kind + "Ref")
    ref = node.find(_C + kind + "Ref")
    _children(ref, "f " + kind + "Cache")
    cache = ref.find(_C + kind + "Cache")
    _children(cache, "ptCount pt formatCode", _C + "pt")
    points = cache.findall("c:pt", NS)
    _require(len(points) == count and _val(cache, "ptCount") == str(count))
    for point in points:
        _children(point, "v")
        _require(len(point) == 1 and not len(point[0]))
    return cache


def _project(root, data, count):
    facts = data["nativeSource"]
    workbook = facts["workbook"]
    _require(facts["version"] == "pptx-native-chart-facts/v2" and workbook["cacheVerified"] is True
             and _DIGEST.fullmatch(facts["chartDigest"]) and _DIGEST.fullmatch(workbook["digest"])
             and facts["grouping"] == "clustered" and not facts["title"]
             and data["chartType"] in {"bar", "column"} and len(data["series"]) == 1)
    _require(len(facts["seriesIdentity"]) == 1 and
             all(v.isdecimal() for v in facts["seriesIdentity"][0].values()))
    _require(root.tag == _C + "chartSpace")
    _children(root, "date1904 lang roundedCorners style chart spPr txPr externalData printSettings")
    _require(_val(root.find("c:externalData", NS), "autoUpdate", "0") in {"0", "false"})
    body = root.find("c:chart", NS)
    _children(body, "autoTitleDeleted plotArea plotVisOnly dispBlanksAs showDLblsOverMax")
    _require(_val(body, "autoTitleDeleted") in {"1", "true"})
    plot = body.find("c:plotArea", NS)
    _children(plot, "layout barChart catAx valAx spPr")
    _require(plot.find("c:layout/c:manualLayout", NS) is None)
    chart = plot.find("c:barChart", NS)
    _children(chart, "barDir grouping varyColors ser dLbls gapWidth overlap axId", _C + "axId")
    _require(_val(chart, "barDir") == ("col" if data["chartType"] == "column" else "bar")
             and _val(chart, "varyColors", "0") in {"0", "false"} and _val(chart, "overlap", "0") == "0")
    gap = int(_val(chart, "gapWidth"))
    _require(0 <= gap <= 500)
    series = chart.find("c:ser", NS)
    _children(series, "idx order tx spPr invertIfNegative dLbls cat val extLst")
    # Only non-data extensions for identity and disabled leader lines.
    for ext in root.findall(".//c:ext", NS):
        for child in ext:
            _require(not len(child) and (
                child.tag == "{http://schemas.microsoft.com/office/drawing/2014/chart}uniqueId" or
                (child.tag == "{http://schemas.microsoft.com/office/drawing/2012/chart}showLeaderLines"
                 and child.get("val") in {"0", "false"})))
    item = data["series"][0]
    _require(item["name"].strip() and count == len(data["categories"]) == len(item["values"]) > 0
             and all(label.strip() for label in data["categories"])
             and all(type(v) is int and 0 <= v < 2**53 for v in item["values"]))
    _cache(series, "tx", "str", 1)
    _cache(series, "cat", "str", count)
    cache = _cache(series, "val", "num", count)
    axis = _axis(plot, chart, facts, data["chartType"])
    _require(cache.findtext("c:formatCode", namespaces=NS) == axis["numberFormat"])
    for point in cache.findall("c:pt", NS):
        _require(Decimal(point[0].text) == item["values"][int(point.get("idx"))])
    value_axis = plot.find("c:valAx", NS)
    value = {"chartType": data["chartType"], "categories": data["categories"], "series": [item],
             "axis": axis, "gapWidth": gap, "showValues": _labels(chart, series),
             "gridlines": value_axis.find("c:majorGridlines", NS) is not None,
             "source": {"chartDigest": facts["chartDigest"], "workbookDigest": workbook["digest"],
                        "cacheVerified": True}}
    if paint := _paint(series, value_axis):
        value["paint"] = paint
    return value


def chart_value(context, relationships, shape, obj) -> dict | None:
    """Unsupported or unverifiable charts stay missing in the template replay."""
    try:
        refs = shape.findall(_CHART, NS)
        if (len(refs) != 1 or obj["kind"] != "chart" or obj["issues"]
                or obj["source_xml_digest"] != xml_digest(shape)
                or obj["chart_types"] != ["barChart"] or obj["chart_type"] != "barChart"):
            return None
        target = _target(context, relationships, refs[0].get(f"{{{R_NS}}}id"), "chart")
        if not target:
            return None
        data, count = _extract_chart(context.package, target)
        value = _project(context.root(target), data, count)
        return value if "chart_digest" not in obj or matches_chart(value, obj) else None
    except (SourceContentError, ValueError, TypeError, AttributeError, LookupError,
            OverflowError, InvalidOperation, BadZipFile, OSError):
        return None


def matches_chart(value, obj) -> bool:
    try:
        return (isinstance(value, dict) and isinstance(obj, dict) and obj.get("kind") == "chart"
                and obj.get("chart_digest") == canonical_json_digest(value))
    except (ValueError, TypeError, OverflowError, RecursionError):
        return False
