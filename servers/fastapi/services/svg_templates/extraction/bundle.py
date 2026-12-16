"""Build the local, unpainted design library independently of the frame wire format."""
from __future__ import annotations

from collections import Counter
from math import isfinite
import re

from utils.hashing import canonical_json_bytes, canonical_json_digest
from .assets import build_assets
from .holdout import validate_holdout
from .library import build_library
from .relations import infer_relations
from .tables import table_svg
from .verification import ReplacementEvidence, verify_asset, verify_variants

SCHEMA = "svg-design-extraction/v1"
MAX_BYTES = 64 * 1024 * 1024


def _tokens(objects: list[dict]) -> dict:
    # Keep distinct observed values, never average font sizes or sample colors.
    keys = ("font_family", "font_size", "font_weight", "text_color", "fill", "stroke",
            "stroke_width", "opacity", "stroke_opacity", "rotation")
    result = {}
    for key in keys:
        observed = Counter(o["style"][key] for o in objects if key in o["style"])
        if observed:
            result[key] = [{"value": v, "count": n} for v, n in observed.most_common()]
    return result


def _validate_pages(pages: list[dict], package) -> None:
    expected = [f.source_page for f in package.frames]
    if not expected or [p["source_page"] for p in pages] != expected or len(set(expected)) != len(expected):
        raise ValueError("svg_template_extraction_page_mismatch")
    for page in pages:
        ids = [o["id"] for o in page["objects"]]
        if len(ids) != len(set(ids)) or any(
            len(o["box"]) != 4 or not all(isfinite(x) for x in o["box"]) for o in page["objects"]
        ):
            raise ValueError("svg_template_extraction_object_mismatch")


def design_case(page: dict, level: str, *, direction: dict | None = None, source_values=None,
                editable_ids: set[str] | None = None) -> dict:
    """Derive a separate case, retaining the original and its immutable source bindings."""
    from .design_variants import design_variant

    if level not in {"tidy", "enhance", "redesign", "directed"} or (level == "directed") != (direction is not None):
        raise ValueError("svg_template_extraction_level_invalid")
    # Generated material belongs to a particular geometry. Never reuse the old SVG.
    source = {k: v for k, v in page.items() if k not in {"asset", "table_assets", "checks", "design"}}
    if direction is not None:
        from .art_direction import apply_direction
        from .direction import validate_direction

        validate_direction(source, direction)
        target = apply_direction(source, direction, source_values=source_values)
    else:
        target = design_variant(source, level, editable_ids=editable_ids)
    for before, after in zip(page["objects"], target["objects"], strict=True):
        for key in ("id", "kind", "source_xml_digest", "text_hash", "asset_hash", "rows", "cols", "merged"):
            if before.get(key) != after.get(key):
                raise ValueError("svg_template_design_identity_mismatch")
        if before["kind"] == "table":
            for left, right in zip(before["grid"]["cells"], after["grid"]["cells"], strict=True):
                if any(left.get(k) != right.get(k) for k in (
                    "id", "covered_by", "row_span", "col_span", "text_hash"
                )):
                    raise ValueError("svg_template_design_cell_mismatch")
    target["asset"] = build_assets(target)
    target["tokens"] = _tokens(target["objects"])
    return target


def _review_replay(page, values):
    from .replay import replay_case

    try:
        _, result = replay_case(page, values, structure=page.get("checks", {}).get("structure"))
        return result
    except (ValueError, KeyError, OverflowError):
        return {"status": "failed", "reason": "svg_template_source_replay_failed"}


def build_bundle(pages: list[dict], package, *, source_values=None, design_level=None) -> dict:
    """Use only the pages admitted by the frame reader. No provider, persistence or UI."""
    _validate_pages(pages, package)
    # A fresh fit on training pages only. No roles, template rules or cross-page groups as input.
    holdout = validate_holdout(pages)
    relationships = infer_relations(pages)
    cases = []
    total = 0
    for original in pages:
        page = {**original, **relationships[original["source_page"]]}
        objects = page["objects"]
        if [s["object_id"] for s in page["slots"]] != [o["id"] for o in objects]:
            raise ValueError("svg_template_extraction_slot_mismatch")
        page["tokens"] = _tokens(objects)
        page["asset"] = build_assets(page)
        # Table slots in the composition are only previews. Authoritative, editable
        # cell geometry is kept separately, including merged-cell anchor IDs.
        page["table_assets"] = {
            obj["id"]: table_svg(obj["grid"], obj["box"])
            for obj in objects if obj.get("grid", {}).get("valid")
            and min(obj["box"][2:]) > 0
        }
        proof = ReplacementEvidence() if design_level == "auto" else None
        page["checks"] = {
            "structure": verify_asset(page, page["asset"]),
            "replacement": verify_variants(page, page["asset"], proof=proof),
        }
        values = source_values.pages.get(page["source_page"], {}) if source_values is not None else None
        if values is not None and design_level != "auto":
            page["checks"]["source_replay"] = _review_replay(page, values)
        if design_level is not None:
            level = design_level
            if level == "auto":
                from .quality_selection import select_design

                level, candidate, review, replay = select_design(page, values, proof=proof)
                # All check records must expose coverage, including a retained
                # original for which the comparison could not be completed.
                incomplete = bool(review.get("limits")) or review["reason"] in {
                    "missing_replay", "source_unverified",
                }
                review["status"] = "partial" if incomplete else "passed"
                page["checks"]["quality_selection"] = review
                page["checks"].update(replay)
            else:
                candidate = design_case(page, level)
            # Preserve the original. Only independently derived, value-free style/placement
            # changes go into the draft; document text and media remain in the source.
            changes = {}
            for obj, new in zip(objects, candidate["objects"], strict=True):
                diff = {k: v for k, v in new.items() if k not in obj or obj[k] != v}
                if diff:
                    changes[obj["id"]] = diff
            page["design"] = {"level": level, "changes": changes,
                              "reasons": [] if level == "source" else candidate.get("design_changes", [])}
            if values is not None and design_level != "auto":
                page["checks"]["design_replay"] = _review_replay(candidate, values)
        total += len(canonical_json_bytes(page))
        if total > MAX_BYTES:
            raise ValueError("svg_template_extraction_size_limit")
        cases.append(page)
    return {
        "schema_version": SCHEMA, "source_digest": package.source_digest,
        "package_digest": package.digest, "pages": cases, "library": build_library(cases),
        "holdout": holdout, "visual_analysis": None, "design_level": design_level,
    }


def _run_samples(page: dict) -> list[list]:
    """One containing box per distinct run style. Never infer individual glyph positions."""
    styles = {}
    for obj in page["objects"]:
        if obj["kind"] != "text":
            continue
        for paragraph in obj.get("typography", {}).get("paragraphs", []):
            for run in paragraph["runs"]:
                family, size = run.get("font_family"), run.get("font_size")
                weight, paint = run.get("font_weight"), run.get("text_color")
                if (not run.get("length") or not isinstance(family, str)
                        or not isinstance(size, (int, float)) or not isfinite(size) or size <= 0
                        or type(weight) is not int or not 1 <= weight <= 1000
                        or not isinstance(paint, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", paint)):
                    continue
                x, y, w, h = obj["box"]
                if min(w, h) <= 0 or not (0 <= x < page["width"] and 0 <= y < page["height"]):
                    continue
                key = (family, size, weight, paint)
                if key not in styles or run["length"] > styles[key][0]:
                    styles[key] = (run["length"], x, y)
    # Give each face a witness before filling remaining space with size variants.
    ordered = sorted(styles, key=lambda k: (-k[1], -styles[k][0]))
    faces = {}
    for key in ordered:
        faces.setdefault(key[0], key)
    selected = list(dict.fromkeys([*faces.values(), *ordered]))[:8]
    return [[round(styles[k][1] / page["width"], 3), round(styles[k][2] / page["height"], 3),
             k[1], k[2], k[3], k[0]] for k in selected]


def page_signals(bundle: dict) -> dict[int, dict]:
    """Compact observed context, never expose bindings, source copy or media to the prompt."""
    result = {}
    for page, case in zip(bundle["pages"], bundle["library"]["cases"], strict=True):
        if page["source_page"] != case["source_page"]:
            raise ValueError("svg_template_extraction_case_mismatch")
        result[page["source_page"]] = {
            "case_types": case["types"],
            "layout_candidates": dict(Counter(g["kind"] for g in page["groups"])),
            "relation_candidates": dict(Counter(r["kind"] for r in page["relations"])),
            "slot_candidates": dict(Counter(s["constraints"]["content"] for s in page["slots"])),
            "layers": dict(Counter(o["layer"] for o in page["objects"])),
            "type_runs": _run_samples(page),
            "grids": [list(grid) for grid in sorted({
                (o["rows"], o["cols"], o["merged"]) for o in page["objects"] if o["kind"] == "table"
            })],
        }
    return result


def summary(bundle: dict, *, include: set[int] | None = None) -> dict:
    """Only a bounded, content-free projection goes to the registration review panel."""
    lib = bundle["library"]
    by_page = {case["source_page"]: case for case in lib["cases"]}
    reps = set(lib["representatives"])
    rows = []
    verified = 0
    for page in bundle["pages"]:
        i = page["source_page"]
        if include is not None and i not in include:
            continue
        flags = set(page["issues"])
        checks = page["checks"]
        structure = checks["structure"]
        # The UI counts structural matches only. Media fidelity and text fit
        # remain independent review warnings even when all coordinates match.
        if (not structure["failed"] and not page["asset"]["unsupported"]
                and structure["counts"].get("geometry_checked", 0) > 0
                and not structure["counts"].get("missing")):
            verified += 1
        if structure["status"] != "passed":
            flags.add("asset_review")
        if checks["replacement"]["status"] in {"partial", "failed"}:
            flags.add("replacement_review")
        for check in ("source_replay", "design_replay"):
            if check in checks and checks[check]["status"] != "passed":
                flags.add(check + "_review")
        if any(o.get("canvas_clipped") for o in page["objects"]):
            flags.add("canvas_clipping")
        if len(page["objects"]) > 512 or len(page["groups"]) >= 64 or len(page["relations"]) >= 128:
            flags.add("relationship_limit")
        rows.append({
            "sourcePage": i, "role": page["role"], "types": by_page[i]["types"],
            "objects": len(page["objects"]), "groups": len(page["groups"]), "slots": len(page["slots"]),
            "unsupported": len(page["asset"]["unsupported"]), "warnings": sorted(flags),
            "representative": i in reps,
        })
        level = bundle.get("design_level") or "source"
        if level == "auto":
            level = page["design"]["level"]
            rows[-1].update(level=level, qualitySelection=checks["quality_selection"])
        if "source_replay" in checks:
            result = checks.get("design_replay", checks["source_replay"])
            counts = result.get("counts", {})
            long_case = checks["replacement"].get("cases", {}).get("long", {})
            rows[-1]["layout"] = {
                "level": level,
                "overflow": counts.get("overflow", 0) if "counts" in result else None,
                "unverified": counts.get("unverified", 0) if "counts" in result else None,
                "longOverflow": long_case.get("overflow_risk"),
            }
    holdout = bundle["holdout"]
    visual = bundle.get("visual_analysis") or {}
    coverage = {}
    if visual.get("scope") == VISUAL_REVIEW_POLICY:
        shown = {row["sourcePage"] for row in rows}
        coverage["visualReviewPages"] = [i for i in visual["source_pages"] if i in shown]
    return {
        **coverage,
        "schemaVersion": SCHEMA, "pageCount": len(rows), "pages": rows,
        "objectCount": sum(r["objects"] for r in rows), "groupCount": sum(r["groups"] for r in rows),
        "representativePages": [r["sourcePage"] for r in rows if r["representative"]],
        "patternCount": len(lib["patterns"]), "unsupportedCount": sum(r["unsupported"] for r in rows),
        "verifiedPageCount": verified,
        "holdout": {"trainCount": len(holdout["train_source_pages"]), "testCount": len(holdout["test_source_pages"])},
    }


VISUAL_REVIEW_POLICY = "representative-pages/v1"


def visual_review_pages(bundle: dict, *, page_fonts: dict[int, list[str]] | None = None) -> tuple[int, ...]:
    """Keep bookends, constrained layouts and witnesses for eligible rendered faces."""
    pages = bundle["pages"]
    numbers = tuple(p["source_page"] for p in pages)
    if (not numbers or len(set(numbers)) != len(numbers)
            or (page_fonts is not None and set(page_fonts) != set(numbers))):
        raise ValueError("svg_template_extraction_case_mismatch")
    if len(pages) <= 10:
        return numbers

    families = {}
    for page, case in zip(pages, bundle["library"]["cases"], strict=True):
        if page["source_page"] != case["source_page"]:
            raise ValueError("svg_template_extraction_case_mismatch")
        key = page["role"], tuple(sorted(case["types"]))
        checks = page["checks"]
        counts = checks.get("replacement", {}).get("counts", {})
        risk = (bool(page["asset"]["unsupported"]), checks["structure"]["status"] != "passed",
                counts.get("overflow_risk", 0), counts.get("fit_unknown", 0), len(page["objects"]))
        families.setdefault(key, []).append((risk, page["source_page"]))

    # Ten is a target, never a reason to silently drop a distinct family.
    selected = {numbers[0], numbers[-1]}
    for examples in families.values():
        selected.add(max(examples)[1])
    if page_fonts is not None:
        # A sparse middle page may carry the only usable text face. Cover the
        # most missing faces first, breaking ties by the original package order.
        faces = {i: set(page_fonts[i]) for i in numbers}
        missing = set().union(*faces.values())
        for i in selected:
            missing.difference_update(faces[i])
        while missing:
            witness = max(numbers, key=lambda i: len(faces[i] & missing))
            selected.add(witness)
            missing.difference_update(faces[witness])
    # Include contrasting sparse examples for the most common layouts.
    for examples in sorted(families.values(), key=len, reverse=True):
        if len(selected) >= 10:
            break
        selected.add(min(examples)[1])
    return tuple(number for number in numbers if number in selected)


def bind_visual_analysis(bundle: dict, visual: dict, *, representative: bool = False,
                         page_fonts: dict[int, list[str]] | None = None) -> None:
    """Keep validated Astra observations separately from measured geometry and inferred slots."""
    signals = page_signals(bundle)
    expected = list(visual_review_pages(bundle, page_fonts=page_fonts)) if representative else list(signals)
    if (visual.get("source_digest") != bundle["source_digest"]
            or visual.get("source_pages") != expected
            or visual.get("signals_digest") != canonical_json_digest([signals[i] for i in expected])):
        raise ValueError("svg_template_extraction_source_mismatch")
    if representative:
        visual = {**visual, "scope": VISUAL_REVIEW_POLICY, "available_pages": len(signals)}
    bundle["visual_analysis"] = visual
