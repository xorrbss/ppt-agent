"""Admit the reviewed extraction once and select body layout hints from its frozen projection."""

from __future__ import annotations

import asyncio
from collections import Counter
from copy import deepcopy
from math import isfinite
import re

from fastapi import HTTPException

from models.sql.public_artifact import ArtifactRef
from models.svg_template_frame import FrameRect, SvgTemplateFrame, SvgTemplatePackage
from services.svg_templates.catalog import admitted_template_version
from services.svg_templates.frame_review import validate_frame_review
from utils.hashing import canonical_json_bytes

from .persistence import load_analysis

SCHEMA = "svg-template-design/v1"
_MAX_BYTES = 64 * 1024
_GROUPS = ("row", "column", "container", "icon_label", "source_group")
_COLORS = ("fill", "stroke", "text_color")


def _approved_tokens(page: dict) -> dict:
    """Derive paint hints from a proven auto choice without mutating source evidence."""
    decision = page["checks"].get("quality_selection")
    if not decision:
        return page["tokens"]
    design = page["design"]
    level = decision["selected"]
    if level != design["level"] or level not in {"source", "tidy", "enhance"}:
        raise ValueError("inconsistent design selection")
    if level == "source":
        return page["tokens"]
    if (decision["reason"] != "strict_gain" or
            decision["candidates"][level]["status"] != "improved" or
            page["checks"]["design_replay"]["status"] != "passed"):
        raise ValueError("unverified design selection")
    changes = design["changes"]
    if not changes or not changes.keys() <= {obj["id"] for obj in page["objects"]}:
        raise ValueError("invalid design change")
    if any(not isinstance(patch, dict) or set(patch) - {"style", "typography"}
           for patch in changes.values()):
        raise ValueError("invalid design fields")
    from .bundle import _tokens
    return _tokens([{**obj, **changes.get(obj["id"], {})} for obj in page["objects"]])


def _brand(pages: list[dict]) -> dict:
    # Rank by page support first, so one intricate page cannot dominate the deck.
    result = {}
    approved = [_approved_tokens(page) for page in pages]
    for key in (*_COLORS, "font_size", "font_weight", "stroke_width"):
        support, frequency = Counter(), Counter()
        for tokens in approved:
            values = Counter()
            for token in tokens.get(key, ()):
                value = token["value"]
                if key in _COLORS:
                    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                        continue
                    value = value.upper()
                elif type(value) in (int, float) and 0 < value <= 10000:
                    value = round(value, 2)
                else:
                    continue
                values[value] += token["count"]
            support.update(values.keys())
            frequency.update(values)
        if support:
            result[key] = sorted(support, key=lambda v: (-support[v], -frequency[v], v))[:4]
    return result


def _body_box(box, region: FrameRect) -> list[float] | None:
    x, y, w, h = box
    if not all(type(n) in (int, float) and isfinite(n) for n in box):
        raise ValueError("invalid geometry")
    left = round(max(0, (x - region.x) / region.width), 3)
    top = round(max(0, (y - region.y) / region.height), 3)
    right = round(min(1, (x + w - region.x) / region.width), 3)
    bottom = round(min(1, (y + h - region.y) / region.height), 3)
    if left < right and top < bottom:
        return [left, top, round(right - left, 3), round(bottom - top, 3)]
    return None


def _case(frame: SvgTemplateFrame, page: dict, case: dict) -> dict:
    if (type(page["source_page"]) is not int or page["source_page"] != frame.source_page
            or type(case["source_page"]) is not int
            or page["role"] != frame.role or case["role"] != frame.role
            or page["width"] != frame.source_canvas.width_px
            or page["height"] != frame.source_canvas.height_px):
        raise ValueError("frame mismatch")

    region = frame.body_region
    if not (region.width > 0 and region.height > 0):
        raise ValueError("invalid body")
    slots = []
    body_ids = set()
    chars = text_objects = 0
    for obj, slot in zip(page["objects"], page["slots"], strict=True):
        if obj["id"] != slot["object_id"] or obj["kind"] != slot["kind"]:
            raise ValueError("slot mismatch")
        if (obj.get("frame_member") or obj["layer"] in ("brand", "background")
                or slot["constraints"]["content"] == "fixed_candidate"):
            continue
        box = _body_box(obj["box"], region)
        if box is None:
            continue
        body_ids.add(obj["id"])
        if slot["constraints"]["content"] != "replaceable":
            continue
        family = obj["kind"]
        if family == "shape" and obj["chars"]:
            family = "text"
        if family not in ("text", "image", "table", "chart"):
            continue
        if family == "text":
            if type(obj["chars"]) is not int or obj["chars"] < 0:
                raise ValueError("invalid text density")
            chars += obj["chars"]
            text_objects += 1
        slots.append((family, box))

    groups = Counter(g["kind"] for g in page["groups"]
                     if g["kind"] in _GROUPS and body_ids.issuperset(g["object_ids"]))
    structure = {key: groups[key] for key in _GROUPS if groups[key]}
    gaps = {"row": [], "column": []}
    for relation in page["relations"]:
        if not body_ids.issuperset(relation["object_ids"]):
            continue
        if relation["kind"] == "connector":
            structure["connector"] = structure.get("connector", 0) + 1
        elif relation["kind"] == "equal_gap":
            direction = relation["direction"]
            size = region.width if direction == "row" else region.height
            gap = round(relation["gap"] / size, 3)
            if 0 < gap < 1:
                gaps[direction].append(gap)
    for direction, values in gaps.items():
        if values:
            structure[direction + "_gap"] = sorted(values)[len(values) // 2]

    # Keep each family, fill remaining slots by area, then restore reading order.
    slots.sort(key=lambda item: (-item[1][2] * item[1][3], item[1][1], item[1][0]))
    families = sorted({family for family, _ in slots})
    chosen = [next(item for item in slots if item[0] == family) for family in families]
    for item in slots:
        if len(chosen) >= 5:
            break
        if item not in chosen:
            chosen.append(item)
    chosen.sort(key=lambda item: (item[1][1], item[1][0]))
    return {
        "source_page": frame.source_page, "role": frame.role, "families": families,
        "structure": structure,
        "density": {"objects": len(body_ids), "text_objects": text_objects, "text_chars": chars},
        "areas": [{"family": family, "box": box} for family, box in chosen],
    }


def _project(package: SvgTemplatePackage, bundle: dict, digest: str) -> dict:
    from services.svg_templates.frame import MAX_TEMPLATE_PAGES

    cases = bundle["library"]["cases"]
    by_page = {case["source_page"]: case for case in cases}
    approved = {frame.source_page for frame in package.frames}
    if (not 1 <= len(approved) <= MAX_TEMPLATE_PAGES or len(approved) != len(package.frames)
            or len(cases) != len(approved) or by_page.keys() != approved):
        raise ValueError("case mismatch")
    pages = bundle["pages"]
    design = {
        "schema_version": SCHEMA, "artifact_sha256": digest, "brand": _brand(pages),
        "cases": [_case(frame, page, by_page[frame.source_page])
                  for frame, page in zip(package.frames, pages, strict=True)],
    }
    if len(canonical_json_bytes(design)) > _MAX_BYTES:
        raise ValueError("projection too large")
    return design


def _approved_package(selection: dict, evidence: dict) -> SvgTemplatePackage:
    package = SvgTemplatePackage.model_validate(selection["package"])
    validate_frame_review(package, evidence,
                          selected_frame_ids=tuple(frame.frame_id for frame in package.frames))
    return package


async def admit_design(session, selection: dict, *, allow_archived: bool = False) -> dict | None:
    """Resolve only a pinned framed redesign. Legacy versions have no extraction key."""
    if selection.get("mode") != "template-redesign":
        return None
    pin = selection.get("template_pin")
    if not isinstance(pin, dict):
        raise HTTPException(409, "svg_template_pin_stale")
    if str(pin.get("templateId", "")).startswith("builtin:"):
        return None
    version = await admitted_template_version(session, pin, allow_archived=allow_archived)
    if version.kind != "framed":
        return None
    if (selection.get("version_id") != str(version.id)
            or selection.get("source_snapshot_id") != str(version.source_snapshot_id)):
        raise HTTPException(409, "svg_template_design_pin_conflict")
    evidence = version.review_evidence
    if isinstance(evidence, dict) and "design_extraction" not in evidence:
        return None
    try:
        record = evidence["design_extraction"]
        package = await asyncio.to_thread(_approved_package, selection, evidence)
        material = ArtifactRef.model_validate(version.package["artifact_ref"])
        bundle = await load_analysis(session, record, package, operation_id=material.created_by_operation_id)
        ref = ArtifactRef.model_validate(record["artifact"])
        return await asyncio.to_thread(_project, package, bundle, ref.sha256)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, ArithmeticError, RecursionError) as exc:
        raise HTTPException(409, "svg_template_extraction_material_mismatch") from exc


_CUES = {
    "table": r"\b(?:tables?|matrix|grid|tabular)\b|(?<!\w)표(?:로|를|에서)?(?:\s|$)|테이블|행렬|\|[^\n|]+\|",
    "chart": r"\b(?:charts?|graphs?|trends?|plot|growth)\b|차트|그래프|추이|증감|전년|성장률",
    "image": r"\b(?:images?|photos?|illustrations?|screenshots?)\b|이미지|사진|삽화|스크린샷|!\[",
    "flow": r"\b(?:process|flow|stages?|steps?|timeline)\b|단계|절차|프로세스|흐름|→|->",
}


def comparison_guidance(content: str) -> list[str]:
    """Keep advice short, page-local and subordinate to explicit source requirements."""
    hints = []
    if re.search(_CUES["chart"], content, re.I) or re.search(
        r"(?:기준.{0,20}실증|전년.{0,12}금년|도입\s*전.{0,20}도입\s*후|before.{0,20}after)", content, re.I
    ):
        hints.append(
            "Respect the required chart type. Otherwise keep legible columns for short time series. "
            "Group paired bars by category on one scale with stable colors. Use a visible zero for signed "
            "bars. Place values beside their marks, keeping units and labels readable."
        )
    if re.search(_CUES["table"], content, re.I):
        hints.append(
            "Align comparable numeric columns right. Distinguish supplied total rows with one rule "
            "and stronger type. Preserve row order and every cell."
        )
    return hints


def design_guidance(design: dict, *, role: str, content: str, index: int, count: int,
                    source_page: int | None = None) -> dict:
    """Choose one observed layout. A shared frame can serve many different body slides."""
    cases = design["cases"]
    if design["schema_version"] != SCHEMA or not cases or not 0 <= index < count:
        raise ValueError("svg_template_design_invalid")
    active = next((case for case in cases if case["source_page"] == source_page), None)
    if source_page is not None and active is None:
        raise ValueError("svg_template_design_page_mismatch")
    candidates = [case for case in cases if case["role"] == role]
    if not candidates:
        candidates = [active] if active else [case for case in cases if case["role"] == "body"]
    if not candidates:
        return {}

    cues = {key for key, pattern in _CUES.items() if re.search(pattern, content, re.IGNORECASE)}
    wanted = cues - {"flow"}
    chars = len(content.strip())
    lines = sum(bool(line.strip()) for line in content.splitlines())

    def rank(case: dict) -> tuple:
        families = set(case["families"])
        flow = any(key in case["structure"] for key in ("connector", "row", "column"))
        density = case["density"]
        # Bucket similar capacities together. Observations are not content limits.
        observed = density["text_chars"]
        distance = abs(observed - chars) / max(40, observed, chars)
        return (
            len(wanted - families), "flow" in cues and not flow,
            not case["areas"], bool(chars and "text" not in families and not wanted),
            len(families - wanted - {"text"}),
            int(distance * 4), min(3, abs(lines - density["text_objects"])),
        )

    best = min(map(rank, candidates))
    pool = [case for case in candidates if rank(case) == best]
    pool.sort(key=lambda case: (case is not active, case["source_page"]))
    # Rotate distinct structures before repeating the same geometry on another page.
    layouts = {}
    for case in pool:
        key = canonical_json_bytes([case["structure"], case["areas"]])
        layouts.setdefault(key, case)
    choices = list(layouts.values())
    chosen = choices[index % len(choices)]
    return {
        **deepcopy(chosen), "brand": deepcopy(design["brand"]),
        "constraints": {
            "box_units": "body_relative_xywh_0_to_1",
            "gap_units": "row_over_body_width_column_over_body_height",
            "density_basis": "observed_only",
            "preserve_all_input_content": True, "use_only_supplied_data_and_media": True,
            "respect_active_frame_and_exclusions": True, "adapt_to_fit": True,
        },
    }
