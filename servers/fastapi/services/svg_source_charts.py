"""Immutable source-chart admission and exact source-to-native projection proof."""
from copy import deepcopy
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP, localcontext
import math
import re
from xml.etree import ElementTree as ET

from services.source_content.digests import digest_json
from services.generation_core.native_objects.payload import parse_chart_payload

LEGACY_SOURCE_CHART_CONTRACT = {"version": "svg-source-native-chart/v1",
    "sourceFacts": "pptx-native-chart-facts/v1", "projection": "authored-native-chart/v1",
    "axisPolicy": "automatic-linear-general/v1",
    "supportedChartTypes": ["bar", "column", "pie", "donut"]}
SOURCE_CHART_CONTRACT = {**LEGACY_SOURCE_CHART_CONTRACT,
    "version": "svg-source-native-chart/v2", "sourceFacts": "pptx-native-chart-facts/v2",
    "dataLabels": "source-chart-labels/v1"}


def validate_source_chart_contract(value):
    if value is not None and value not in (LEGACY_SOURCE_CHART_CONTRACT, SOURCE_CHART_CONTRACT):
        raise ValueError("svg_source_chart_contract_invalid")
    return value


def admitted_source_chart_contract(request, manifest=None):
    """Select once at source admission; saved identities always own replay."""
    snapshot = getattr(request, "_svg_style_snapshot", None)
    if snapshot is not None:
        from services.svg_authoring_profile import validate_profile_agreement
        validate_profile_agreement(request, snapshot)
        return validate_source_chart_contract(snapshot.get("source_chart_contract"))
    binding = getattr(request, "_svg_source_binding", None)
    if binding is not None:
        return validate_source_chart_contract(binding.get("sourceChartContract"))
    if getattr(request, "_svg_authoring_profile_selected", False):
        return None  # Explicit historical 0-8 selection keeps its old route.
    manifest = manifest if manifest is not None else getattr(request, "_source_content_manifest", None)
    if manifest is not None:
        versions = {block.payload.get("nativeSource", {}).get("version")
                    for unit in manifest.units for block in unit.blocks if block.kind == "chart"}
        if versions == {LEGACY_SOURCE_CHART_CONTRACT["sourceFacts"]}:
            return deepcopy(LEGACY_SOURCE_CHART_CONTRACT)
        if versions - {SOURCE_CHART_CONTRACT["sourceFacts"]}:
            raise ValueError("svg_source_chart_unsupported_provenance")
    return deepcopy(SOURCE_CHART_CONTRACT)


def source_chart_payload(block, contract):
    if validate_source_chart_contract(contract) is None:
        raise ValueError("svg_source_chart_unsupported")
    raw = block.payload
    if raw.get("chartType") not in SOURCE_CHART_CONTRACT["supportedChartTypes"]:
        raise ValueError("svg_source_chart_type_unsupported")
    facts = raw.get("nativeSource") or {}
    book = facts.get("workbook") or {}
    if (facts.get("version") != contract["sourceFacts"] or facts.get("unsupported") != []
            or not facts.get("chartDigest") or not book.get("digest") or book.get("cacheVerified") is not True):
        raise ValueError("svg_source_chart_unsupported_provenance")
    try:
        payload = parse_chart_payload({key: deepcopy(raw[key]) for key in ("chartType", "categories", "series")})
        if len(set(payload["categories"])) != len(payload["categories"]) or any(not x for x in payload["categories"]):
            raise ValueError("categories_ambiguous")
        if any(not x["name"] for x in payload["series"]):
            raise ValueError("series_identity_missing")
        if payload["chartType"] in {"pie", "donut"} and len(payload["series"]) != 1:
            raise ValueError("pie_series_invalid")
        if any(x <= 0 for item in payload["series"] for x in item["values"]):
            raise ValueError("values_nonprojectable")
    except (ValueError, TypeError, OverflowError, KeyError) as error:
        raise ValueError("svg_source_chart_numeric_invalid") from error
    if facts.get("title"):
        payload["title"] = facts["title"]
    for axis in facts.get("axes", []):
        if axis.get("title"):
            payload["categoryAxis" if axis["kind"] == "catAx" else "valueAxis"] = {"title": axis["title"]}
    source_chart_label_policy(block, contract, payload)
    try:
        return parse_chart_payload(payload)
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError("svg_source_chart_metadata_unprojectable") from error


def chart_semantics(payload):
    return {key: deepcopy(payload[key]) for key in ("chartType", "categories", "title", "categoryAxis", "valueAxis") if key in payload} | {
        "series": [{"name": item["name"], "values": item["values"]} for item in payload["series"]]}


def _formatted_source_value(value, number_format, *, display=False):
    """Keep exact-value labels for old proofs, apply fixed precision only for indexed display.

    Unquoted percent, scaling, sections, dates, conditions and linked formats
    are not interpreted. Always validate the exact form before formatting a
    display value. The original Office format stays sealed for editable export.
    """
    if number_format == "General":
        return f"{value:g}"
    if not isinstance(number_format, str):
        raise ValueError("svg_source_chart_label_format_unsupported")
    match = re.fullmatch(r'(?P<prefix>"[^"\\;\n\r\t\[\]*_@]{1,8}")?'
                         r'(?P<body>0|#,##0)(?:\.(?P<decimals>0{1,12}))?'
                         r'(?P<suffix>"[^"\\;\n\r\t\[\]*_@]{1,8}")?', number_format)
    if match is None:
        raise ValueError("svg_source_chart_label_format_unsupported")
    number = Decimal(str(value))
    precision = len(match["decimals"] or "")
    digits = max(precision, max(0, -number.as_tuple().exponent))
    grouping = "," if match["body"].startswith("#") else ""
    prefix, suffix = (match["prefix"] or "").strip('"'), (match["suffix"] or "").strip('"')
    result = prefix + format(value, grouping + f".{digits}f") + suffix
    from services.generation_core.drivers.svg.native_geometry import parse_label_number
    if parse_label_number(result) != value:
        raise ValueError("svg_source_chart_label_format_unsupported")
    if display:
        # A quoted percent is literal. Never scale or round the underlying value.
        with localcontext() as context:
            context.rounding = ROUND_HALF_UP
            return prefix + format(number, grouping + f".{precision}f") + suffix
    return result


def source_label_texts(payload, policy, *, display):
    return [[_formatted_source_value(value, point["numberFormat"], display=display)
             for value, point in zip(series["values"], labels["points"], strict=True)]
            for series, labels in zip(payload["series"], policy["series"], strict=True)]


def _validate_label_policy(policy, payload):
    if (not isinstance(policy, dict) or set(policy) != {"version", "series"}
            or policy["version"] != "source-chart-labels/v1"
            or not isinstance(policy["series"], list) or len(policy["series"]) != len(payload["series"])):
        raise ValueError("svg_source_chart_label_policy_invalid")
    shown, formats_by_value = set(), {}
    for series, values in zip(policy["series"], payload["series"], strict=True):
        if (not isinstance(series, dict) or set(series) != {"points"}
                or not isinstance(series["points"], list) or len(series["points"]) != len(values["values"])):
            raise ValueError("svg_source_chart_label_policy_invalid")
        for index, (point, value) in enumerate(zip(series["points"], values["values"], strict=True)):
            if (not isinstance(point, dict) or set(point) != {"index", "numberFormat", "showValue",
                    "showPercent", "showCategory", "showSeries"} or type(point["index"]) is not int
                    or point["index"] != index or type(point["showValue"]) is not bool
                    or any(point[key] is not False for key in ("showPercent", "showCategory", "showSeries"))):
                raise ValueError("svg_source_chart_label_policy_invalid")
            _formatted_source_value(value, point["numberFormat"])
            previous = formats_by_value.setdefault(value, point["numberFormat"])
            if previous != point["numberFormat"]:
                raise ValueError("svg_source_chart_label_identity_ambiguous")
            shown.add(point["showValue"])
    if len(shown) != 1:
        raise ValueError("svg_source_chart_partial_labels_unsupported")
    return policy


def source_chart_label_policy(block, contract, payload):
    if contract != SOURCE_CHART_CONTRACT:
        return None
    raw = block.payload["nativeSource"].get("dataLabels")
    if raw is None:
        return None
    if not isinstance(raw, dict) or len(raw.get("series", [])) != len(payload["series"]):
        raise ValueError("svg_source_chart_label_policy_invalid")
    properties = [raw.get("chart", {}), *(p["properties"] for p in raw.get("points", []))]
    for series in raw["series"]:
        properties.extend([series.get("properties", {}), *(p["properties"] for p in series.get("points", []))])
    # The new proof is required for explicit non-General display formats.
    # Sources without such a format retain the established General-label route.
    if not any(p.get("numberFormat", "General") != "General" for p in properties):
        return None
    def point_map(points, count):
        result = {}
        for point in points:
            index = point.get("index")
            if (not isinstance(index, str) or not index.isdecimal() or int(index) >= count
                    or int(index) in result):
                raise ValueError("svg_source_chart_label_index_invalid")
            result[int(index)] = point["properties"]
        return result
    policy = {"version": "source-chart-labels/v1", "series": []}
    for series, values in zip(raw["series"], payload["series"], strict=True):
        count = len(values["values"])
        chart_points = point_map(raw.get("points", []), count)
        series_points = point_map(series.get("points", []), count)
        points = []
        for index in range(count):
            effective = {**raw.get("chart", {}), **chart_points.get(index, {}),
                         **series.get("properties", {}), **series_points.get(index, {})}
            if (effective.get("sourceLinked", "0") not in {"0", "false"}
                    or any(effective.get(key, False) for key in ("showPercent", "showCatName",
                        "showSerName", "showLegendKey", "showBubbleSize"))):
                raise ValueError("svg_source_chart_label_semantics_unsupported")
            points.append({"index": index, "numberFormat": effective.get("numberFormat", "General"),
                           "showValue": effective.get("showVal", False) and not effective.get("delete", False),
                           "showPercent": False, "showCategory": False, "showSeries": False})
        policy["series"].append({"points": points})
    return _validate_label_policy(policy, payload)


def _verify_indexed_labels(group, payload, policy, children):
    """Bind each shown series/category pair to its own replayed text child."""
    texts = source_label_texts(payload, policy, display=True)
    expected = {(s, p): texts[s][p] for s, labels in enumerate(policy["series"])
                for p, point in enumerate(labels["points"]) if point["showValue"]}
    if not isinstance(children, list) or len(children) != len(expected):
        raise ValueError("svg_source_chart_label_mismatch")
    used = set()
    for row in children:
        if not isinstance(row, list) or len(row) != 3 or any(type(i) is not int for i in row):
            raise ValueError("svg_source_chart_label_mismatch")
        series, point, index = row
        text = expected.pop((series, point), None)
        if (text is None or index in used or not 0 <= index < len(group)
                or not group[index].tag.endswith("}text") or len(group[index]) or group[index].text != text):
            raise ValueError("svg_source_chart_label_mismatch")
        used.add(index)
    return {group[i].text for i in used}


def _verify_source_labels(group, payload, policy):
    from services.generation_core.drivers.svg.native_geometry import normalize_text
    expected = Counter(_formatted_source_value(value, point["numberFormat"])
        for series, labels in zip(payload["series"], policy["series"], strict=True)
        for value, point in zip(series["values"], labels["points"], strict=True) if point["showValue"])
    actual = Counter(normalize_text("".join(node.itertext())) for node in group.iter()
                     if node.tag.endswith("}text"))
    if expected - actual:
        raise ValueError("svg_source_chart_label_mismatch")
    return set(expected)


def source_chart_render_labels(source, index, snapshot):
    """Server-owned label policies keyed by canonical chart id, never author JSON."""
    from services.generation_core.drivers.svg.server_chart import SOURCE_LABEL_RENDERERS
    if source is None or snapshot.get("server_chart_render") not in SOURCE_LABEL_RENDERERS:
        return None
    from services.generation_core.authoring.author_source_svg_layout import whole_page_view_facts
    page = source.units[index]
    blocks = {block.source_block_id: block for block in page.blocks if block.kind == "chart"}
    contract = snapshot.get("source_chart_contract")
    return {fact["element_id"]: source_chart_label_policy(blocks[fact["source_id"]], contract,
                source_chart_payload(blocks[fact["source_id"]], contract))
            for fact in whole_page_view_facts(page) if fact["kind"] == "chart"}


def source_chart_record(svg, block, element_id, declaration, contract):
    expected = source_chart_payload(block, contract)
    if (not isinstance(declaration, dict) or declaration.get("id") != element_id
            or declaration.get("kind") != "chart" or not isinstance(declaration.get("raw"), dict)):
        raise ValueError("svg_source_chart_declaration_missing")
    from services.generation_core.drivers.svg.native_publish import _entry, _canvas_size
    from services.generation_core.drivers.svg.native_declarations import native_binding_digest
    root = ET.fromstring(svg)
    group = next((node for node in root.iter() if node.get("id") == element_id), None)
    if group is None:
        raise ValueError("svg_source_chart_group_missing")
    label_policy = source_chart_label_policy(block, contract, expected)
    from services.generation_core.drivers.svg.server_chart import SOURCE_LABEL_RENDERERS, INDEXED_RENDERERS
    indexed = label_policy is not None and declaration.get("render") in INDEXED_RENDERERS
    if declaration.get("render") in SOURCE_LABEL_RENDERERS:
        style = declaration.get("style") or {}
        if ("sourceLabels" not in style or style["sourceLabels"] != label_policy
                or style.get("sourceLabelDigest") != (digest_json(label_policy) if label_policy is not None else None)):
            raise ValueError("svg_source_chart_label_policy_mismatch")
    from services.generation_core.drivers.svg.native_geometry import normalize_text
    labels = set(expected["categories"]) | {item["name"] for item in expected["series"]}
    labels.update(expected[key]["title"] for key in ("categoryAxis", "valueAxis") if key in expected)
    if expected.get("title"):
        labels.add(expected["title"])
    if indexed:
        labels.update(_verify_indexed_labels(group, expected, label_policy, style.get("sourcePointChildren")))
    elif label_policy is not None:
        labels.update(_verify_source_labels(group, expected, label_policy))
    binding_digest = native_binding_digest(svg)
    if binding_digest is None:
        raise ValueError("svg_source_native_chart_unprojectable")
    from services.generation_core.drivers.svg.server_chart import _label_unit, trusted_server_chart_ids
    # Trust only the exact replayed drawing, never the marker alone.
    trusted = element_id in trusted_server_chart_ids(
        {"svgDigest": binding_digest, "objects": [declaration]}, svg)
    if indexed and not trusted:
        raise ValueError("svg_source_chart_label_mismatch")
    unit = _label_unit(expected.get("title"), expected["series"]) if trusted else ""
    if unit and label_policy is None:
        # The renderer repeats a series/title unit on General data labels.
        # Admit only its exact spelling of a value present in the source.
        from services.generation_core.drivers.svg.server_chart import AS_WRITTEN_RENDERERS
        from services.generation_core.drivers.svg.server_chart_v4 import AS_WRITTEN, value_label
        token = AS_WRITTEN.set(declaration.get("render") in AS_WRITTEN_RENDERERS)
        try:
            labels.update(value_label(value) + unit for series in expected["series"]
                          for value in series["values"])
        finally:
            AS_WRITTEN.reset(token)
    normalized_labels = {normalize_text(label) for label in labels}
    # Arbitrary unit/furniture wording must not bypass original source facts.
    for node in group.iter():
        if node.tag.endswith("}text"):
            text = normalize_text("".join(node.itertext()))
            if text not in normalized_labels:
                # A replayed axis may repeat the unit already in the source.
                if unit == "%" and re.fullmatch(r"[+\-]?\d+(?:\.\d+)?%", text):
                    continue
                if not re.fullmatch(r"[+\-]?[\d,.]+", text):
                    raise ValueError("svg_source_chart_label_mismatch")
    width, height = _canvas_size(root)
    record = {"source_id": block.source_block_id, "element_id": element_id,
              "content_digest": block.content_digest, "numeric_digest": digest_json(chart_semantics(expected)),
              "native_source_digest": digest_json(block.payload["nativeSource"]),
              "axis_policy": SOURCE_CHART_CONTRACT["axisPolicy"],
              "declaration": deepcopy(declaration)}
    if contract == SOURCE_CHART_CONTRACT:
        record.update(source_chart_contract=deepcopy(contract), data_labels=label_policy,
                      label_digest=digest_json(label_policy) if label_policy is not None else None)
    try:
        # Same native projector used at publication/export; exact drawing proof.
        # This proof owns this source chart, not all sibling native groups. Carry
        # its real source identity and drawing digest without claiming complete
        # sibling ownership or permitting generated fixed-axis source overrides.
        entry = _entry(root, declaration, width=width, height=height, pt_per_px=1.,
                       svg=svg, source_preservation={"source_chart_contract": contract,
                           "source_native_charts": [record]},
                       native_group_ids=frozenset({element_id}),
                       native_group_ids_complete=False, binding_digest=binding_digest,
                       trusted=trusted)
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        raise ValueError("svg_source_native_chart_unprojectable") from error
    projected_semantics, expected_semantics = chart_semantics(entry.payload), chart_semantics(expected)
    if (trusted and "title" not in expected_semantics and len(expected["series"]) == 1
            and projected_semantics.get("title") == expected["series"][0]["name"]):
        # Server renderers can use the original sole series name as their title.
        # Seal that exact, replay-proven duplicate into the export numeric proof.
        expected_semantics["title"] = expected["series"][0]["name"]
    if projected_semantics != expected_semantics:
        raise ValueError("svg_source_chart_numeric_mismatch")
    record["numeric_digest"] = digest_json(projected_semantics)
    appearance = declaration["raw"]
    if not {"categoryOrder", "valueLabels", "markers"} <= set(appearance):
        raise ValueError("svg_source_chart_appearance_proof_required")
    if label_policy is not None and appearance["valueLabels"].get("shown") != label_policy["series"][0]["points"][0]["showValue"]:
        raise ValueError("svg_source_chart_label_mismatch")
    return {**record, "projection_digest": digest_json(entry.to_wire())}


def verify_source_charts(svg, receipt, page):
    contract = validate_source_chart_contract(receipt.get("source_chart_contract"))
    blocks = {b.source_block_id: b for b in page.blocks if b.kind == "chart"}
    records = receipt.get("source_native_charts") or []
    if not blocks and not records:
        return set(), set()
    if len(records) != len(blocks) or {r.get("source_id") for r in records} != set(blocks):
        raise ValueError("svg_source_chart_coverage_mismatch")
    root = ET.fromstring(svg)
    owned, visible = set(), set()
    for record in records:
        expected = source_chart_record(svg, blocks[record["source_id"]], record["element_id"], record["declaration"], contract)
        if record != expected:
            raise ValueError("svg_source_chart_receipt_mismatch")
        group = next((n for n in root.iter() if n.get("id") == record["element_id"]), None)
        if group is None:
            raise ValueError("svg_source_chart_group_missing")
        owned.update(n.get("id") for n in group.iter() if n.get("id"))
        visible.update(n.get("id") for n in group.iter() if n.tag.endswith("}text"))
    return owned, visible


def source_chart_export_policy(content, sidecar):
    """Carry only sealed source semantics into the normal export bundle."""
    receipt = (content.get("svgReceipt") or {}).get("source_preservation") or {}
    records = receipt.get("source_native_charts") or []
    if not records:
        return None
    validate_source_chart_contract(receipt.get("source_chart_contract"))
    if receipt.get("source_chart_contract") is None:
        raise ValueError("svg_source_chart_export_contract_missing")
    policy = {"contract": deepcopy(receipt["source_chart_contract"]), "svgDigest": receipt["svg_digest"],
              "charts": [{"id": record["element_id"], "numericDigest": record["numeric_digest"]}
                         for record in records]}
    if policy["contract"] == SOURCE_CHART_CONTRACT:
        for sealed, exported in zip(records, policy["charts"], strict=True):
            if sealed.get("source_chart_contract") != policy["contract"]:
                raise ValueError("svg_source_chart_label_policy_invalid")
            exported.update(dataLabels=deepcopy(sealed["data_labels"]), labelDigest=sealed["label_digest"])
    validate_source_chart_export_policy(policy, sidecar)
    return policy


def validate_source_chart_export_policy(policy, sidecar, svg=None):
    if policy is None:
        return set()
    from services.svg_contract import source_digest
    if (not isinstance(policy, dict) or set(policy) != {"contract", "svgDigest", "charts"}
            or validate_source_chart_contract(policy.get("contract")) is None
            or not isinstance(policy["svgDigest"], str) or not policy["svgDigest"].startswith("sha256:")
            or not isinstance(policy["charts"], list) or not 1 <= len(policy["charts"]) <= 32):
        raise ValueError("svg_source_chart_export_policy_invalid")
    if svg is not None and policy["svgDigest"] != source_digest(svg):
        raise ValueError("svg_source_chart_export_svg_mismatch")
    objects = sidecar.by_id() if sidecar is not None else {}
    ids = set()
    for record in policy["charts"]:
        keys = {"id", "numericDigest"}
        if policy["contract"] == SOURCE_CHART_CONTRACT:
            keys |= {"dataLabels", "labelDigest"}
        if (not isinstance(record, dict) or set(record) != keys
                or not isinstance(record["id"], str) or record["id"] in ids):
            raise ValueError("svg_source_chart_export_policy_invalid")
        item = objects.get(record["id"])
        if (item is None or item.kind != "chart"
                or digest_json(chart_semantics(item.payload)) != record["numericDigest"]):
            raise ValueError("svg_source_chart_export_numeric_mismatch")
        if policy["contract"] == SOURCE_CHART_CONTRACT:
            labels = record["dataLabels"]
            if record["labelDigest"] != (digest_json(labels) if labels is not None else None):
                raise ValueError("svg_source_chart_export_label_mismatch")
            if labels is not None:
                _validate_label_policy(labels, item.payload)
        ids.add(record["id"])
    return ids


def _fit_ring_labels(projected, labels, policy):
    """Office centers values on the ring even when the SVG uses a separate legend."""
    from services.generation_core.drivers.svg.server_chart_v4 import _inside_slice, _sizes

    plot = projected.get("plot_layout")
    size = labels.get("font_size")
    if (not plot or not size or not labels.get("show_value") or not labels.get("bold")
            or not projected.get("hole_size") or len(projected["series"]) != 1
            or any("font_size" in point for point in labels["points"])):
        return
    radius = min(projected["width"] * plot["w"], projected["height"] * plot["h"]) / 2
    hole = projected["hole_size"] / 100
    reach = radius * (1 + hole) / 2
    values = projected["series"][0]["values"]
    texts = source_label_texts(projected, policy, display=True)[0]
    total = sum(values)
    angle = -math.pi / 2
    slices = []
    for value, text in zip(values, texts, strict=True):
        sweep = math.tau * value / total
        slices.append((angle + sweep / 2, sweep, text))
        angle += sweep
    # Preserve the drawing's size unless a smaller size within the renderer's
    # existing range proves clearance for every label, including the inner rim.
    for candidate in _sizes(size):
        if candidate <= size and all(
            _inside_slice(reach, middle, sweep, radius, hole, text, candidate)
            for middle, sweep, text in slices
        ):
            labels["font_size"] = candidate
            return


def _contrast_inside_labels(projected, labels, series_index):
    """Point overrides in the converter need explicit ink for each inside value."""
    from services.generation_core.drivers.svg.fallback import _contrast as contrast_ratio
    from services.generation_core.drivers.svg.server_chart import _contrast as text_on_fill

    style = projected.get("style", {})
    ring = projected["type"] == "doughnut"
    fills = projected["series"][series_index].get("point_colors")
    palette = style.get("colors")
    if not fills and palette:
        fills = palette if ring else [palette[series_index % len(palette)]]
    if not fills:
        return
    inks = labels.get("colors") or []
    for point in labels["points"]:
        if not ring and point.get("position", labels.get("position")) not in {
            "center", "insideEnd", "insideBase"
        }:
            continue
        idx = point["idx"]
        fill = fills[idx % len(fills)]
        ink = point.get("color") or (inks[idx] if idx < len(inks) else None)
        ink = ink or labels.get("color") or style.get("text_color")
        if not isinstance(fill, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", fill):
            continue
        if isinstance(ink, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", ink):
            if contrast_ratio(fill, ink) >= 4.5:
                point["color"] = ink
                continue
        point["color"] = text_on_fill(fill)


def apply_original_chart_labels(projected, label_policy):
    """Apply sealed source display semantics after SVG style inference."""
    if label_policy is None:
        return
    def settings(point):
        return {"number_format": point["numberFormat"], "show_value": point["showValue"],
                "show_percent": point["showPercent"], "show_category": point["showCategory"],
                "show_series": point["showSeries"]}
    def apply(existing, series):
        result = deepcopy(existing) if isinstance(existing, dict) else {}
        result.update(settings(series["points"][0]))
        old_points = {point["idx"]: point for point in result.get("points", [])}
        result["points"] = [{**old_points.get(point["index"], {}), "idx": point["index"],
                             **settings(point)} for point in series["points"]]
        return result
    projected["data_labels"] = apply(projected.get("data_labels"), label_policy["series"][0])
    if projected["type"] == "doughnut" and len(projected["series"]) == 1:
        _contrast_inside_labels(projected, projected["data_labels"], 0)
        _fit_ring_labels(projected, projected["data_labels"], label_policy)
    if projected["type"] in {"bar", "column"}:
        for index, (series, labels) in enumerate(zip(projected["series"], label_policy["series"], strict=True)):
            series["data_labels"] = apply(series.get("data_labels", projected["data_labels"]), labels)
            _contrast_inside_labels(projected, series["data_labels"], index)


def apply_original_chart_axes(projected):
    """Supported originals have automatic linear General axes, never fixed ones."""
    for axis in projected.get("axes", {}).values():
        for key in ("minimum", "maximum", "major_unit", "minor_unit", "log_base", "reverse"):
            axis.pop(key, None)
