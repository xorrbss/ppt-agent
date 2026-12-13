"""Describe selected pages without retaining text, asset bytes or source names."""

from collections import Counter, defaultdict
from hashlib import sha256
import json
import re


_ROLES = {"cover", "contents", "section", "body", "ending"}
_KINDS = {"text", "shape", "image", "table", "chart", "line", "group", "other"}
_CHARTS = {
    "area", "area3d", "bar", "bar3d", "bubble", "column", "doughnut", "line",
    "line3d", "ofpie", "pie", "pie3d", "radar", "scatter", "stock", "surface",
    "surface3d", "combo", "treemap", "sunburst", "histogram", "boxwhisker",
    "waterfall", "funnel", "regionmap", "pareto",
}
_PATTERNS_PER_KIND = 12
_EVIDENCE_PAGES = 8


def _chart_types(obj: dict) -> list[str]:
    raw = obj.get("chart_types") or obj.get("chart_type") or obj.get("geometry")
    result = set()
    for value in raw if isinstance(raw, list) else [raw]:
        name = str(value).lower().removeprefix("c:").removesuffix("chart")
        result.add(name if name in _CHARTS else "unknown")
    return sorted(result)


def _style_tokens(style: dict):
    for key in ("fill", "stroke", "text_color"):
        value = style.get(key)
        if isinstance(value, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
            yield key, value.upper()
    for key in ("font_size", "stroke_width", "font_weight"):
        value = style.get(key)
        if type(value) in (int, float) and 0 < value <= 10000:
            yield key, round(value, 2)


def _describe(page: dict) -> tuple[dict, set]:
    width, height = page["width"], page["height"]
    counts = Counter()
    tokens = set()
    layout = []
    tables, charts = [], []
    chars = max_chars = text_slots = small_visuals = 0
    uncertain = set()
    role = page["role"] if page["role"] in _ROLES else "unknown"
    if role == "unknown":
        uncertain.add("unknown_role")
    if page.get("issues"):
        uncertain.add("source_issues")

    for index, obj in enumerate(page["objects"]):
        kind = obj["kind"] if obj["kind"] in _KINDS else "other"
        counts[kind] += 1
        tokens.update(_style_tokens(obj.get("style") or {}))
        x, y, w, h = obj["box"]
        if kind != "group":
            # Compare placement on a coarse grid, independent of canvas size.
            # A group wrapper must not count as a second copy of its children.
            cell = (kind, round(8 * x / width), round(8 * y / height),
                    round(8 * w / width), round(8 * h / height))
            layout.append(cell)
            tokens.add(("placement_grid_8", cell))
        if kind in {"shape", "text"} and obj["chars"] > 0:
            chars += obj["chars"]
            max_chars = max(max_chars, obj["chars"])
            text_slots += 1
        if (kind in {"image", "shape"} and not obj["chars"]
                and obj["layer"] not in {"brand", "background"}
                and 0 < max(w, h) <= min(width, height) * 0.15
                and min(w, h) >= max(w, h) * 0.5):
            small_visuals += 1
        if kind == "table":
            rows, cols = obj.get("rows"), obj.get("cols")
            merged = obj.get("merged")
            if not rows or not cols or merged is None:
                uncertain.add("incomplete_table_metadata")
            else:
                tokens.add(("table_grid", (rows, cols, merged)))
            tables.append({"object_index": index, "rows": rows, "cols": cols,
                           "merged": merged})
        if kind == "chart":
            names = _chart_types(obj)
            if "unknown" in names:
                uncertain.add("unknown_chart_type")
            else:
                tokens.add(("chart_types", tuple(names)))
            charts.append({"object_index": index, "types": names})

    if small_visuals:
        uncertain.add("icon_candidates_by_size_only")
    if not layout:
        uncertain.add("no_visible_layout_evidence")
    signature = sha256(json.dumps(sorted(layout)).encode()).hexdigest()[:24]
    types = sorted(counts)
    if small_visuals >= 4:
        types.append("icon_heavy_candidate")
    if any(table["merged"] for table in tables):
        types.append("merged_table")
    if layout:
        tokens.add(("layout_signature", signature))
    tokens.add(("role", role))
    return {
        "source_page": page["source_page"],
        "role": role,
        "types": types,
        "layout_signature": signature,
        "density": {"objects": len(layout), "text_chars": chars,
                    "text_objects": text_slots},
        "evidence": {
            "kind_counts": dict(sorted(counts.items())),
            "small_visuals": small_visuals,
            "tables": tables,
            "charts": charts,
            "issue_count": len(page.get("issues", [])),
        },
        "capacity": {"basis": "observed_only", "max_chars_in_text_object": max_chars,
                     "text_objects": text_slots, "text_chars": chars},
        "constraints": ["preserve_source_content", "preserve_layer_order"]
        + (["preserve_table_grid_and_merges"] if tables else [])
        + (["preserve_chart_types_and_data"] if charts else []),
        "change_rules": {
            "observed": "source_layout",
            "validated_variants": [],
            "proposed_variants_require": ["fit_check", "source_preservation_check"],
        },
        "uncertainty": sorted(uncertain),
    }, tokens


def _representatives(cases: list[dict]) -> list[int]:
    """Cover each observed combination and each independent capacity extreme."""
    winners = {}

    def consider(key, case, score=0):
        # Prefer issue-free evidence on ties, then the earliest source page.
        rank = (score, -case["evidence"]["issue_count"], -case["source_page"])
        if key not in winners or rank > winners[key][0]:
            winners[key] = rank, case

    for case in cases:
        evidence = case["evidence"]
        consider(("layout", case["role"], case["layout_signature"]), case)
        for metric, value in case["density"].items():
            if value:
                consider(("max_" + metric,), case, value)
        if "icon_heavy_candidate" in case["types"]:
            consider(("icon_heavy_candidate",), case, evidence["small_visuals"])
        for table in evidence["tables"]:
            rows, cols = table["rows"], table["cols"]
            consider(("table_variant", rows, cols, table["merged"]), case)
            if rows and cols:
                consider(("largest_table",), case, rows * cols)
        for chart in evidence["charts"]:
            consider(("chart_variant", *chart["types"]), case)

    reasons = defaultdict(set)
    for key, (_, case) in winners.items():
        reasons[case["source_page"]].add(key[0])
    for case in cases:
        case["representative_reasons"] = sorted(reasons.get(case["source_page"], ()))
    return sorted(reasons)


def _patterns(support: dict) -> list[dict]:
    """Repeated occurrences on one page never establish a cross-page rule."""
    by_kind = defaultdict(list)
    for (kind, value), pages in support.items():
        if len(pages) >= 2 and value != "unknown":
            by_kind[kind].append((value, pages))
    patterns = []
    for kind in sorted(by_kind):
        ranked = sorted(by_kind[kind], key=lambda item: (-len(item[1]), item[0]))
        for value, pages in ranked[:_PATTERNS_PER_KIND]:
            if kind == "placement_grid_8":
                value = {"kind": value[0], "box_eighths": list(value[1:])}
            elif kind == "table_grid":
                value = dict(zip(("rows", "cols", "merged"), value))
            elif kind == "chart_types":
                value = list(value)
            patterns.append({
                "kind": kind, "value": value, "support": len(pages),
                "source_pages": pages[:_EVIDENCE_PAGES],
                "status": "observed_repeat",
            })
    return patterns


def build_library(pages: list[dict]) -> dict:
    """Build a deterministic index. Object indices refer to the input z-order."""
    cases = []
    support = defaultdict(list)
    for page in sorted(pages, key=lambda item: item["source_page"]):
        if cases and cases[-1]["source_page"] == page["source_page"]:
            raise ValueError("duplicate source_page in extraction library")
        case, tokens = _describe(page)
        cases.append(case)
        for token in tokens:
            support[token].append(case["source_page"])
    layouts = Counter(case["layout_signature"] for case in cases)
    for case in cases:
        case["rarity"] = {
            "role_pages": len(support["role", case["role"]]),
            "layout_pages": layouts[case["layout_signature"]],
        }
    return {"cases": cases, "representatives": _representatives(cases),
            "patterns": _patterns(support)}
