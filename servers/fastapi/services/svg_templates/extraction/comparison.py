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
from pathlib import Path

from utils.hashing import canonical_json_bytes

from .assets import build_assets
from .bundle import design_case
from .direction import bind_directions, direction_brief
from .preview_fonts import preview_fonts
from .relations import infer_relations
from .replay import SourceValues, replay_case
from .tables import table_svg
from .verification import verify_asset


def _bounds(page):
    return {b["slot_id"]: b["box"] for b in page["asset"]["bindings"] if b["kind"] == "text"}


def compare_directions(pages: list[dict], source_values: SourceValues, candidates: dict) -> list[dict]:
    """Render all requested alternatives independently of each other."""
    if not candidates or set(candidates) - {"medium", "high", "directed"}:
        raise ValueError("svg_template_direction_candidate_invalid")
    bound = {name: bind_directions(pages, plans) for name, plans in candidates.items()}
    rows = []
    for source in pages:
        # Match the persisted extraction's key order, including the table border paint order.
        page = json.loads(canonical_json_bytes(source))
        index = page["source_page"]
        values = source_values.pages.get(index, {})
        views, bounds, checks = {}, {}, {}
        for name in ("source", *bound):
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
            if not all(structure["checks"].values()) or case["asset"]["unsupported"]:
                raise ValueError("svg_template_direction_unverified")
            if {b["object_id"] for b in case["asset"]["bindings"]} != set(values):
                raise ValueError("svg_template_direction_source_mismatch")
            svg, proof = replay_case(case, values)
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
