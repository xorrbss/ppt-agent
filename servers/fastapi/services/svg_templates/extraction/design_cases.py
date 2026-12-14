"""Select a layout from one already admitted, immutable template projection."""
from __future__ import annotations

import json
import re
from collections import Counter
from copy import deepcopy
from itertools import groupby
from math import isfinite

from services.generation_core.drivers.svg.visual_intent import source_content_evidence
from utils.hashing import canonical_json_bytes

_MEDIA = {"table", "chart", "image"}
_FLOW = {"flow", "timeline", "architecture"}
_TEXT_FIELDS = ("kicker", "title", "subtitle", "description", "lead", "takeaway", "caption", "date")


def registered_design(package, profile, schema):
    """Reviewed frames without a replacement analysis supply hints, never slots."""
    pages = {frame.source_page for frame in package.frames}
    if not pages or len(pages) != len(package.frames):
        raise ValueError("ambiguous registered frames")
    examples = {}
    if package.body_composition:
        for item in package.body_composition.exemplars:
            if item.source_page in pages:
                if item.source_page in examples:
                    raise ValueError("ambiguous registered exemplar")
                examples[item.source_page] = item
    outlines = {item.source_page: item for item in package.body_evidence if item.source_page in pages}
    palette = profile.get("tokens", {}).get("palette", [])
    if not isinstance(palette, list):
        raise ValueError("invalid registered palette")
    colors = [c for c in palette if isinstance(c, str) and re.fullmatch("#[0-9a-fA-F]{6}", c)]
    weights = sorted({asset.weight for asset in package.font_manifest.assets})
    brand = {}
    if colors:
        brand["fill"] = list(dict.fromkeys(colors))[:8]
    if weights:
        brand["font_weight"] = weights
    cases = []
    for frame in package.frames:
        if not (frame.body_region.width > 0 and frame.body_region.height > 0):
            raise ValueError("invalid registered body")
        sample = examples.get(frame.source_page)
        outline = outlines.get(frame.source_page)
        items = sample.items if sample else ()
        texts = [item.text for item in items if item.text]
        families = {item.kind for item in items if item.kind in _MEDIA}
        if any(item.kind == "picture" for item in items):
            families.add("image")
        if texts:
            families.add("text")
        if not sample and outline and "pic" in outline.body_kinds:
            families.add("image")
        structure = {}
        if sample:
            structure["sections"] = sample.sections
            if "flow" in sample.kinds or "hierarchy" in sample.kinds:
                structure["flow"] = True
        case = {
            "source_page": frame.source_page, "role": frame.role, "areas": [],
            "families": sorted(families), "structure": structure,
            "density": {"objects": len(items) if sample or not outline else len(outline.body_shape_ids),
                        "text_objects": len(texts),
                        "text_chars": sum(t.chars for t in texts)},
            "registration": {"basis": "exemplar" if sample else "reviewed_frame",
                             "body_aspect": round(frame.body_region.width / frame.body_region.height, 3)},
        }
        if sample:
            sizes = Counter((round(item.w / sample.region_width, 3), round(item.h / sample.region_height, 3))
                            for item in items if 0 < item.w <= sample.region_width and 0 < item.h <= sample.region_height)
        else:
            region = frame.body_region
            sizes = Counter((round(b.width / region.width, 3), round(b.height / region.height, 3))
                            for b in (outline.body_bounds if outline else ())
                            if region.x <= b.x and region.y <= b.y
                            and b.x + b.width <= region.x + region.width
                            and b.y + b.height <= region.y + region.height)
        repeats = [size for size in sizes if sizes[size] >= 2 and min(size) > 0]
        if repeats:
            case["layout_profile"] = {"repeated_wh": list(min(repeats, key=lambda s: (-sizes[s], s)))}
        style = {}
        for key, values in (("text_color", [t.color for t in texts]),
                            ("font_weight", [t.weight for t in texts]),
                            ("font_size", [t.size_px for t in texts]),
                            ("fill", [item.fill for item in items]),
                            ("stroke", [item.stroke for item in items])):
            counts = Counter(v for v in values if v and v != "none")
            if counts:
                style[key] = sorted(counts, key=lambda v: (-counts[v], v))[:2]
        if style:
            case["local_style"] = style
        cases.append(case)
    return {"schema_version": schema, "registration_digest": package.digest,
            "case_style_revision": 1, "brand": brand, "cases": cases}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def _valid_media(page, kind):
    if kind == "table":
        columns, rows = page.get("columns"), page.get("rows")
        return (isinstance(columns, list) and bool(columns)
                and isinstance(rows, list) and bool(rows)
                and all(isinstance(row, list) and len(row) == len(columns) for row in rows))
    if kind == "chart":
        series = page.get("series")
        return (isinstance(series, list) and bool(series)
                and all(isinstance(item, dict) and isinstance(item.get("label"), str)
                        and type(item.get("value")) in (int, float) for item in series))
    return kind == "image" and isinstance(page.get("imageKey"), str) and bool(page["imageKey"])


def _demand(content, cues):
    """Separate narrative demand from data marks and JSON transport overhead."""
    evidence = source_content_evidence(content)
    basis = evidence["basis"]
    blocks = [b["text"] for b in evidence["blocks"] if b.get("source_kind") not in _MEDIA]
    media = []
    flow = False
    units = 0
    if basis == "source_lines" and content.lstrip().startswith(("{", "[")):
        basis = "unclassified_json"
        blocks = []
    elif basis == "source_lines":
        text = evidence["text"]
        hints = {name for name, pattern in cues.items() if re.search(pattern, text, re.I)}
        flow = "flow" in hints
        media = sorted(hints & _MEDIA)
        # Only explicit, exactly parseable units establish a numeric series.
        from .composition_input import markdown_structure
        kind, units = markdown_structure(text)
        if kind:
            basis = "markdown_" + kind
        if kind == "chart":
            media = ["chart"]
            blocks = [line for line in blocks if not re.search(r"\s-?\d+(?:\.\d+)?$", line.strip())]
        if kind in _FLOW or kind == "ordered_list":
            flow = True
        # Keyword matches influence ranking but never authorize geometry.
        if kind == "table":
            blocks = [line for line in blocks if "|" not in line]
            media = ["table"]
    else:
        try:
            page = json.loads(content, object_pairs_hook=_unique)
        except ValueError:
            page = None
        if basis == "original_source_facts" and isinstance(page, dict):
            facts = page["source_facts"]
            if all(isinstance(f, dict) and f.get("kind") in (*_MEDIA, "text", "shape", "source_note")
                   and isinstance(f.get("data"), dict) for f in facts):
                media = [f["kind"] for f in facts if f["kind"] in _MEDIA]
                units = len(media)
            else:
                basis = "unclassified_json"
        elif isinstance(page, dict) and page.get("type") in (*_MEDIA, *_FLOW, "cards", "cover"):
            kind = page["type"]
            basis = kind
            media = [kind] if kind in _MEDIA else []
            flow = kind in _FLOW
            blocks = [page[k] for k in _TEXT_FIELDS if isinstance(page.get(k), str)]
            items = page.get({"table": "rows", "chart": "series"}.get(kind, "items"))
            if isinstance(items, list):
                units = len(items)
                if kind not in ("table", "chart"):
                    blocks.extend(v for item in items if isinstance(item, dict)
                                  for k, v in item.items() if k in ("title", "body", "detail", "metric")
                                  and isinstance(v, str))
            if kind in _MEDIA and not _valid_media(page, kind):
                basis = "unclassified_json"
        else:
            basis = "unclassified_json"
    return {
        "basis": basis, "families": sorted(set(media)), "media_count": len(media),
        "flow": flow, "units": units, "text_chars": sum(len(b.strip()) for b in blocks),
        "text_blocks": sum(bool(b.strip()) for b in blocks),
    }


def _observed_box(case, demand):
    # Admission samples at most five areas. A unique sampled slot does not
    # prove uniqueness if other non-text objects were omitted.
    if (demand["basis"] not in (*_MEDIA, "original_source_facts")
            or demand["media_count"] != 1 or case.get("fidelity", {}).get("replay") != "passed"):
        return None
    density = case["density"]
    if density["objects"] - density["text_objects"] != 1:
        return None
    areas = [a for a in case["areas"] if a["family"] != "text"]
    if len(areas) != 1 or areas[0]["family"] not in demand["families"]:
        return None
    box = areas[0].get("box")
    if (not isinstance(box, list) or len(box) != 4
            or not all(type(n) in (int, float) and isfinite(n) and 0 <= n <= 1 for n in box)):
        return None
    x, y, w, h = box
    if w > 0 and h > 0 and x + w <= 1 and y + h <= 1:
        return box.copy()
    return None


def _shortlist(ranked, index):
    """Rotate distinct equal-fit layouts only. Keep alternatives local to this page."""
    def fit(pair):
        return tuple(v for k, v in pair[0].items() if k not in ("different_frame", "page"))

    ranked.sort(key=lambda pair: (fit(pair), pair[0]["different_frame"], pair[0]["page"]))
    seen = set()
    choices = []
    for _, group in groupby(ranked, key=fit):
        unique = []
        for rank, case in group:
            key = canonical_json_bytes([case.get(k) for k in (
                "families", "structure", "areas", "layout_profile", "local_style", "registration",
            )])
            if key not in seen:
                seen.add(key)
                unique.append((rank, case))
        if unique:
            start = index % len(unique)
            choices.extend((unique[start:] + unique[:start])[:3 - len(choices)])
            if len(choices) == 3:
                break
    return choices


def select_case(candidates, active, role, content, cues, *, index=0):
    options = layout_candidates(candidates, active, role, content, cues, index=index)
    return options[0] if options else {}


def layout_candidates(candidates, active, role, content, cues, *, index):
    """Prepare up to three separate contracts, never a multi-case prompt."""
    demand = _demand(content, cues)
    wanted = set(demand["families"])
    if demand["text_chars"] or not wanted:
        wanted.add("text")

    def score(case):
        families = set(case["families"])
        observed = case["density"]
        chars = observed["text_chars"]
        blocks = observed["text_objects"]
        flow = any(case["structure"].get(k) for k in ("connector", "row", "column", "flow"))
        return {
            "missing_media": len((wanted & _MEDIA) - families),
            "missing_text": int("text" in wanted and "text" not in families),
            "missing_flow": int(demand["flow"] and not flow),
            "empty": int(not case["areas"] and not families),
            "extra_media": len((families & _MEDIA) - wanted),
            "density_delta_bp": round(10000 * abs(chars - demand["text_chars"])
                                      / max(1, chars, demand["text_chars"])),
            "block_delta": abs(blocks - demand["text_blocks"]),
            "unverified_slot": int(bool(wanted & _MEDIA) and not (
                case is active and case["role"] == role and _observed_box(case, demand))),
            "different_frame": int(case is not active),
            "page": case["source_page"],
        }

    ranked = [(score(case), case) for case in candidates
              if case.get("fidelity", {}).get("replay") != "failed"]
    choices = _shortlist(ranked, index)
    return [_project_choice(rank, case, active, role, demand, wanted, len(choices), len(ranked))
            for rank, case in choices]


def _project_choice(rank, chosen, active, role, demand, wanted, count, evaluated):
    contract = {
        "version": "layout/v1", "source_page": chosen["source_page"],
        "active_page": active["source_page"] if active else None,
        "role_match": chosen["role"] == role, "candidate_count": count,
        "evaluated": evaluated,
        "demand": deepcopy(demand), "observed": deepcopy(chosen["density"]), "rank": rank,
        "matched_families": sorted(wanted.intersection(chosen["families"])),
        "capacity_basis": ("unknown" if chosen.get("registration", {}).get("basis") == "reviewed_frame"
                           else "observed_only"),
    }
    if (chosen is active and chosen["role"] == role
            and not rank["missing_media"] and not rank["extra_media"]):
        box = _observed_box(chosen, demand)
        if box is not None:
            contract["body_box"] = box
    # Never expose the library or copy arbitrary analysis fields to the prompt.
    result = {key: deepcopy(chosen[key]) for key in (
        "role", "source_page", "families", "structure", "density", "fidelity",
        "local_style", "layout_profile", "registration",
    ) if key in chosen}
    result["areas"] = ([{"family": demand["families"][0], "box": contract["body_box"].copy()}]
                       if "body_box" in contract else [])
    result["layout_contract"] = contract
    return result
