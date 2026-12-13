"""Local AI design review. No registration, provider calls or database access.

Run as a module from the backend with INPUT.pptx OUTPUT.json --pages 1 4 8.
The default output is a text-free brief to accompany the original images.
Supply --candidate medium=FILE.json --candidate high=FILE.json to render
the matching plan arrays instead. The resulting inspection file is private:
it includes original content, embedded images and font subsets.
"""
from __future__ import annotations

import argparse
import json
from math import dist, isfinite
from pathlib import Path
from xml.etree.ElementTree import Element, ParseError

from utils.hashing import canonical_json_bytes

from .assets import build_assets
from .bundle import design_case
from .design_variants import _color, _contrast, _inside, _intersects, _is_text
from .direction import bind_directions, direction_brief
from .preview_fonts import preview_fonts
from .relations import infer_relations
from .replay import SourceValues, replay_case
from .tables import table_svg
from .verification import ReplacementEvidence, verify_asset, verify_variants


def _bounds(page):
    return {b["slot_id"]: b["box"] for b in page["asset"]["bindings"] if b["kind"] == "text"}


def _ink_geometry(case, values):
    """Measure original-value line ink in page coordinates, not overlapping text frames."""
    from .typeset import render_text

    objects = {obj["id"]: obj for obj in case["objects"]}
    lines, obstacles = [], []
    for binding in case["asset"]["bindings"]:
        x, y, w, h = binding["box"]
        if binding["kind"] != "text":
            obstacles.append((x, y, x + w, y + h))
            continue
        key = binding["object_id"]
        obj = objects[key]
        if obj.get("style", {}).get("rotation") or obj.get("flip_h") or obj.get("flip_v"):
            raise ValueError
        corners = obj.get("corners")
        expected = ((x, y), (x+w, y), (x+w, y+h), (x, y+h))
        if corners and any(dist(a, b) > .001 for a, b in zip(corners, expected, strict=True)):
            raise ValueError
        ink = []
        report = render_text(Element("text"), values[key], binding, ink_bounds=ink)
        if report["font_missing"] or report["overflow"] or (values[key].strip() and not ink):
            raise ValueError
        dx, dy = x - binding["local_box"][0], y - binding["local_box"][1]
        lines.extend((l+dx, t+dy, r+dx, b+dy) for l, t, r, b in ink)
    if len(lines) + len(obstacles) > 2048:
        raise ValueError
    outside = collisions = 0
    seen = list(obstacles)
    for l, t, r, b in lines:
        if not all(map(isfinite, (l, t, r, b))) or l >= r or t >= b:
            raise ValueError
        outside += int(l < 0 or t < 0 or r > case["width"] or b > case["height"])
        collisions += sum(l < x2 and x1 < r and t < y2 and y1 < b for x1, y1, x2, y2 in seen)
        seen.append((l, t, r, b))
    return {"inkLines": len(lines), "collisions": collisions, "outsideCanvas": outside}


def _panel_rules(page):
    """Count legible boundaries on existing text panels, never decorative object count."""
    rules = {}
    for i, obj in enumerate(page["objects"]):
        if obj["kind"] != "shape" or _is_text(obj) or obj.get("geometry") != "rect":
            continue
        style = obj.get("style", {})
        stroke, fill = _color(style.get("stroke")), _color(style.get("fill"))
        width = style.get("stroke_width", 1)
        if (not stroke or not fill or not width or width < 1 or style.get("opacity", 1) != 1
                or style.get("stroke_opacity", 1) != 1 or _contrast(stroke, fill) < 3):
            continue
        x, y, w, h = obj["box"]
        inset = (x + width, y + width, w - 2 * width, h - 2 * width)
        front = [o for o in page["objects"][i + 1:] if o["kind"] != "group"
                 and _intersects(obj["box"], o["box"], width)]
        if (any(_is_text(o) for o in front) and all(_inside(o["box"], inset) for o in front)):
            rules[obj["id"]] = (_contrast(stroke, fill), width)
    return rules


def _review_case(case, values, svg, checks, metrics, original):
    from .quality_selection import _editable, _evidence, _fixed_text, _hierarchy, _measure

    replay, structure = checks["replay"], checks["structure"]
    counts = replay["counts"]
    rules = _panel_rules(case)
    metrics.update(panelRules=len(rules), geometryMatched=structure["counts"]["geometry_matched"],
                   text=counts.get("text", 0), overflow=counts.get("overflow", 0),
                   unverified=counts.get("unverified", 0), missing=counts.get("missing", 0),
                   cells=counts.get("cells", 0), images=counts.get("image", 0))
    if replay["status"] != "passed":
        return None, "source_fit"
    if "chart_data" in structure["unverified"] or "table_cells_and_merges" in structure["unverified"]:
        return None, "data_unverified"
    proof = ReplacementEvidence()
    replacement = verify_variants(case, case["asset"], proof=proof)
    text, stressed, images = _evidence(case, structure, replacement, proof.risks)
    editable = _editable(case, text, stressed)
    metrics.update(stressRisk=len(stressed), protectedText=len(text - editable))
    measured = _measure(case, values, svg, replay, editable)
    contrast = [item[2] for item in measured if item[2]]
    # Keep the hierarchy roles fixed even when a candidate changes font sizes.
    ratio = _hierarchy(original, measured)
    metrics.update(minFontSize=round(min(item[3] for item in measured), 3),
                   minContrast=round(min(contrast), 3) if contrast else None,
                   unknownContrast=sum(not item[2] for item in measured),
                   lowContrast=sum(0 < item[2] < 4.5 for item in measured),
                   titleBodyRatio=round(ratio, 3) if ratio is not None else None)
    geometry = _ink_geometry(case, values)
    metrics.update(geometry)
    if geometry["collisions"] or geometry["outsideCanvas"]:
        return None, "ink_collision" if geometry["collisions"] else "out_of_bounds"
    return dict(case=case, rules=rules, svg=svg, measured=measured, ratio=ratio, proof=proof, images=images,
                editable=editable, fixed=_fixed_text(case, svg, editable)), "verified"


def _gain_against_source(source, other, values):
    from .quality_selection import _gain, _same_source

    page, case = source["case"], other["case"]
    # Only paint and type changes verified by the normal preservation contract can win.
    # More ambitious geometry changes remain available as manual previews.
    if not _same_source(page, {k: v for k, v in case.items() if k != "direction_stats"}):
        return None, "source_changed"
    changed = {a["id"] for a, b in zip(page["objects"], case["objects"], strict=True)
               if a != b and _is_text(a)}
    panels = [a["box"] for a, b in zip(page["objects"], case["objects"], strict=True)
              if a != b and not _is_text(a)]
    affected = {obj["id"] for obj in page["objects"] if _is_text(obj)
                and any(_intersects(obj["box"], panel) for panel in panels)}
    # A contrast gain cannot be inferred from an unknown backdrop.
    if any(not old[2] or not new[2] for old, new in zip(source["measured"], other["measured"], strict=True)
           if old[0] in changed or old[0] in affected or old[2] != new[2]):
        return None, "contrast_unverified"
    if (not (changed | affected) <= source["editable"] & other["editable"] or source["fixed"] != other["fixed"]
            or not source["proof"].preserves(other["proof"], changed)):
        return None, "protected_or_replacement"
    if source["images"]:
        from .raster_evidence import raster_preserved
        if not raster_preserved(page, case, source["svg"], other["svg"], source_values=values):
            return None, "image_unverified"
    for key, (contrast, width) in source["rules"].items():
        new_contrast, new_width = other["rules"].get(key, (0, 0))
        if new_contrast < contrast or new_width < width:
            return None, "panel_regression"
    added_rules = len(other["rules"].keys() - source["rules"].keys())
    before, after = source["ratio"], other["ratio"]
    if before is not None and (after is None or after < before):
        return None, "hierarchy_regression"
    hierarchy = round(1000 * (after - before)) if before is not None else 0
    try:
        legibility, size, contrast = _gain(source["measured"], other["measured"])
    except ValueError:
        return None, "readability_regression"
    return (legibility, hierarchy, size, added_rules, contrast), "strict_gain"


def _recommend(cases, values, views, checks):
    """Expose aggregate evidence only. Ranking is independent of plan order and action count."""
    review = {"revision": 1, "selected": "source", "reason": "source_unverified", "candidates": {}}
    source = None
    winners = {}
    for name, case in cases.items():
        item = {"status": "rejected", "reason": "unverified", "metrics": {}}
        review["candidates"][name] = item
        if name not in views:
            item["reason"] = checks[name]["blocked"]
            counts = checks[name].get("structure", {}).get("counts", {})
            if counts:
                item["metrics"] = {"geometryMatched": counts.get("geometry_matched", 0),
                                   "unsupported": counts.get("unsupported", 0)}
            continue
        try:
            evidence, reason = _review_case(case, values, views[name], checks[name], item["metrics"], cases["source"])
            if evidence is None:
                item["reason"] = reason
            elif name == "source":
                source = evidence
                item.update(status="baseline", reason="verified")
                review["reason"] = "no_safe_gain"
            elif source is None:
                item["reason"] = "source_unverified"
            elif not checks[name]["changed"]:
                item.update(status="unchanged", reason="same_paint")
            else:
                gain, reason = _gain_against_source(source, evidence, values)
                if gain is None:
                    item["reason"] = reason
                elif not any(gain):
                    item.update(status="unchanged", reason="no_safe_gain")
                else:
                    winners[name] = gain
                    item.update(status="improved", reason=reason, gain=list(gain))
        except (ValueError, TypeError, KeyError, ArithmeticError, IndexError, AttributeError, ParseError):
            # A review failure never substitutes a guessed metric or promotes an unverified view.
            continue
    if winners:
        best = max(winners.values())
        matches = [name for name, gain in winners.items() if gain == best]
        if len(matches) == 1:
            review.update(selected=matches[0], reason="strict_gain")
        else:
            review["reason"] = "tie"
    return review


def compare_directions(pages: list[dict], source_values: SourceValues, candidates: dict) -> list[dict]:
    """Only verified views are exposed. A blocked source leaves its entire row previewless."""
    if not candidates or set(candidates) - {"medium", "high", "directed"}:
        raise ValueError("svg_template_direction_candidate_invalid")
    bound = {name: bind_directions(pages, plans) for name, plans in candidates.items()}
    rows = []
    for source in pages:
        # Match the persisted extraction's key order, including the table border paint order.
        page = json.loads(canonical_json_bytes(source))
        index = page["source_page"]
        values = source_values.pages.get(index, {})
        views, bounds, checks, cases = {}, {}, {}, {}
        for name in ("source", *bound):
            if name != "source" and "source" not in views:
                cases[name] = None
                checks[name] = {"blocked": "source_unverified"}
                continue
            if name == "source":
                case = dict(page)
                case["asset"] = build_assets(case)
            else:
                case = design_case(page, "directed", direction=bound[name][index], source_values=values)
            case["table_assets"] = {
                o["id"]: table_svg(o["grid"], o["box"]) for o in case["objects"]
                if o["kind"] == "table" and o.get("grid", {}).get("valid") and min(o["box"][2:]) > 0
            }
            structure = verify_asset(case, case["asset"])
            cases[name] = case
            if not all(structure["checks"].values()) or case["asset"]["unsupported"]:
                checks[name] = {"blocked": "structure_unverified", "structure": structure}
                continue
            if {b["object_id"] for b in case["asset"]["bindings"]} != set(values):
                raise ValueError("svg_template_direction_source_mismatch")
            svg, proof = replay_case(case, values, structure=structure)
            views[name] = svg
            bounds[name] = _bounds(case)
            checks[name] = {"replay": proof, "structure": structure}
            if name != "source":
                checks[name].update(
                    composition=bound[name][index]["composition"],
                    changed=svg != views["source"], actions=case["direction_stats"],
                )
        rows.append({
            "n": index + 1, "w": page["width"], "h": page["height"],
            "views": views, "viewBounds": bounds, "checks": checks,
            "review": _recommend(cases, values, views, checks),
        })
    return rows


def _load_plans(path: Path):
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("svg_template_direction_size_limit")

    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("svg_template_direction_duplicate_key")
        return value

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def main():
    from ..frame import extract_template_package

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pages", type=int, nargs="+", required=True)
    parser.add_argument("--candidate", action="append", default=[])
    args = parser.parse_args()
    candidates = {}
    for item in args.candidate:
        name, eq, filename = item.partition("=")
        if not eq or not filename or name in candidates or name not in {"medium", "high", "directed"}:
            parser.error("Expected unique directed, medium or high labels and a plan file.")
        candidates[name] = _load_plans(Path(filename))
    if args.output.exists():
        parser.error("Choose a new output file.")
    pages, values = [], SourceValues()
    package = extract_template_package(
        args.source, analyze_all_pages=True, extraction_pages=pages, extraction_values=values if candidates else None,
    )
    selected = [p for p in pages if p["source_page"] + 1 in args.pages]
    if [p["source_page"] + 1 for p in selected] != args.pages:
        parser.error("Select existing pages once each in source order.")
    if candidates:
        relations = infer_relations(pages)
        cases = [{**p, **relations[p["source_page"]]} for p in selected]
        rows = compare_directions(cases, values, candidates)
        result = {
            "sourceDigest": package.source_digest, "rows": rows,
            "fonts": preview_fonts(svg for row in rows for svg in row["views"].values()),
        }
    else:
        result = [direction_brief(p) for p in selected]
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
