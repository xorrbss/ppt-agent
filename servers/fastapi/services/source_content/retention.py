"""Versioned content obligations over an unchanged source extraction manifest.

Eligibility is not a decoration verdict. Only the image-aware author's explicit
review can exclude eligible background art; all uncertainty remains required.
"""
from __future__ import annotations

import json
import math
import re

from services.source_content.digests import digest_json

KEY = "source_content_retention"
POLICY = {"version": "source-content-retention/v1"}
DECLARATION = "data-source-retention"
_GENERIC_NAME = re.compile(r"(?:picture|image|그림|이미지)\s*\d*", re.I)
_BACKGROUND_DESCRIPTION = re.compile(r"\b(?:abstract|background|backdrop|texture|pattern)\b|추상|배경|무늬", re.I)
_CONTENT_DESCRIPTION = re.compile(
    r"\b(?:logo|wordmark|brand|chart|graph|diagram|table|certificate|screenshot|map|workflow|organization)\b"
    r"|로고|상표|차트|그래프|도표|표\s|조직|인증|증명|화면|지도|흐름|\d", re.I)
_RELATION_KEYS = ("headEnd", "tailEnd", "stCxn", "endCxn")


def retention_policy(snapshot):
    value = (snapshot or {}).get(KEY)
    if value is not None and (value != POLICY or (snapshot or {}).get("svg_template") is None):
        raise ValueError("svg_source_retention_policy_invalid")
    return dict(POLICY) if value is not None else None


def _related(page):
    targets = {str(connection.get("id")) for block in page.blocks
               for key in ("stCxn", "endCxn")
               if isinstance(connection := block.payload.get(key), dict)}
    return {b.source_block_id for b in page.blocks
            if b.semantic_role == "connector" or any(k in b.payload for k in _RELATION_KEYS)
            or str(b.payload.get("shapeId")) in targets}


def reviewable_backgrounds(manifest, page):
    """Conservative candidate set, never an automatic exclusion rule.

    Protect first-page art, named/labelled pictures, small logos, slide-local
    evidence, relationships and fallback-region owners. Repetition alone never
    grants eligibility, and opacity is deliberately not a semantic signal.
    """
    if page.source_index == 0 or manifest.slide_size is None:
        return {}
    related = _related(page)
    result = {}
    for block in page.blocks:
        p = block.payload
        description = str(p.get("accessibilityDescription") or "").strip()
        description_protects = bool(description and (
            not _BACKGROUND_DESCRIPTION.search(description) or _CONTENT_DESCRIPTION.search(description)))
        if (block.kind != "image" or p.get("inherited") is not True
                or p.get("sourceLayer") not in {"layout", "master"}
                or block.source_block_id in related or block.fallback_asset_id
                or description_protects or p.get("accessibilityTitle")
                or not _GENERIC_NAME.fullmatch(str(p.get("altText", "")).strip())
                or p.get("inheritanceAmbiguity")):
            continue
        g = p.get("geometry") or {}
        try:
            width, height = float(g["cx"]), float(g["cy"])
            if (not all(math.isfinite(v) and v > 0 for v in (width, height))
                    or width < manifest.slide_size.cx * .7 or height < manifest.slide_size.cy * .4):
                continue
        except (KeyError, ValueError, TypeError):
            continue
        asset_digest = p.get("contentDigest")
        repeated_pages = {unit.source_index for unit in manifest.units for other in unit.blocks
                          if other.kind == "image" and other.payload.get("contentDigest") == asset_digest}
        if len(repeated_pages) >= 2:
            result[block.source_block_id] = block
    return result


def reviewable_occurrences(manifest, snapshot):
    if manifest is None or retention_policy(snapshot) is None:
        return frozenset()
    return frozenset(sid for page in manifest.units for sid in reviewable_backgrounds(manifest, page))


def _invisible_shapes(page):
    related = _related(page)
    return [b for b in page.blocks if b.kind == "shape" and not b.fallback_asset_id
            and b.source_block_id not in related and not b.payload.get("text")
            and b.payload.get("retentionEvidence") == {"visibility": "no_paint", "basis": "explicit_no_fill_and_line"}]


def _record(manifest, page, policy, reviewed):
    if policy != POLICY:
        raise ValueError("svg_source_retention_policy_invalid")
    eligible = reviewable_backgrounds(manifest, page)
    excluded = []
    seen = set()
    keys = {"source_id", "asset_digest", "reason", "evidence", "contains_text",
            "contains_data", "contains_identity", "contains_relationships"}
    if not isinstance(reviewed, list) or len(reviewed) > len(eligible):
        raise ValueError("svg_source_retention_review_invalid")
    for item in reviewed:
        if not isinstance(item, dict) or set(item) != keys:
            raise ValueError("svg_source_retention_review_invalid")
        sid = item["source_id"]
        if not isinstance(sid, str):
            raise ValueError("svg_source_retention_review_invalid")
        block = eligible.get(sid)
        if (block is None or sid in seen or item["asset_digest"] != block.payload.get("contentDigest")
                or item["reason"] != "background_decoration"
                or not isinstance(item["evidence"], str) or not 20 <= len(item["evidence"]) <= 1000
                or any(item[k] is not False for k in keys if k.startswith("contains_"))):
            raise ValueError("svg_source_retention_review_invalid")
        seen.add(sid)
        excluded.append({**item, "kind": "image", "review": "author_visual",
                         "content_digest": block.content_digest})
    for block in _invisible_shapes(page):
        seen.add(block.source_block_id)
        excluded.append(dict(source_id=block.source_block_id, kind="shape", review="source_flags",
                             reason="no_visible_paint", content_digest=block.content_digest))
    order = {b.source_block_id: i for i, b in enumerate(page.blocks)}
    excluded.sort(key=lambda item: order[item["source_id"]])
    body = dict(policy=dict(policy), manifest_digest=manifest.manifest_digest,
                source_page_id=page.source_unit_id,
                required_block_ids=[b.source_block_id for b in page.blocks
                                    if b.kind != "source_note" and b.source_block_id not in seen],
                excluded_blocks=excluded)
    return {**body, "digest": digest_json(body)}


def retention_from_author_root(root, manifest, page_index, policy):
    raw = root.get(DECLARATION)
    if policy is None:
        if raw is not None:
            raise ValueError("svg_source_retention_unpinned")
        return None
    try:
        value = json.loads(raw) if raw is not None else {"excluded_images": []}
    except (ValueError, TypeError) as error:
        raise ValueError("svg_source_retention_review_invalid") from error
    if not isinstance(value, dict) or set(value) != {"excluded_images"}:
        raise ValueError("svg_source_retention_review_invalid")
    result = _record(manifest, manifest.units[page_index], policy, value["excluded_images"])
    # Capture and validate before stripping untrusted output-only metadata.
    root.attrib.pop(DECLARATION, None)
    return result


def project_retained_page(manifest, page_index, retention, page=None):
    page = manifest.units[page_index] if page is None else page
    if retention is None:
        return page
    if not isinstance(retention, dict):
        raise ValueError("svg_source_retention_receipt_invalid")
    exclusions = retention.get("excluded_blocks")
    if not isinstance(exclusions, list) or any(not isinstance(item, dict) for item in exclusions):
        raise ValueError("svg_source_retention_receipt_invalid")
    reviewed = [{k: v for k, v in item.items() if k not in {"kind", "review", "content_digest"}}
                for item in exclusions if item.get("review") == "author_visual"]
    expected = _record(manifest, manifest.units[page_index], retention.get("policy"), reviewed)
    if retention != expected or page.source_unit_id != expected["source_page_id"]:
        raise ValueError("svg_source_retention_receipt_invalid")
    required = set(expected["required_block_ids"])
    return page.model_copy(update={"blocks": tuple(b for b in page.blocks if b.source_block_id in required)})


def source_content_view(facts):
    """Keep exact content/relationships separate from extraction appearance."""
    evidence_keys = {"geometry", "runStyles", "dominantSizePt", "textBody", "sourcePart",
                     "sourceSlideIndex", "sourceShapeIndex", "sourceZOrder", "sourceParentTransform",
                     "columnWidthsEmu", "rowHeightsEmu"}
    return [{**fact, "data": {k: v for k, v in fact["data"].items() if k not in evidence_keys},
             "source_evidence": {k: v for k, v in fact["data"].items() if k in evidence_keys}}
            for fact in facts]


def extraction_retention_evidence(element):
    """Only an explicitly paint-free, text-free leaf proves invisibility."""
    from services.source_content.pptx_extraction_constants import NS
    properties = element.find("./*/p:cNvPr", NS)
    result = {}
    if properties is not None:
        for attribute, key in (("descr", "accessibilityDescription"), ("title", "accessibilityTitle")):
            if properties.get(attribute):
                result[key] = properties.get(attribute)
    if (element.tag == f"{{{NS['p']}}}sp" and not element.findall(".//a:t", NS)
            and element.find("./p:spPr/a:noFill", NS) is not None
            and element.find("./p:spPr/a:ln/a:noFill", NS) is not None
            and element.find("./p:style", NS) is None
            and element.find("./p:spPr/a:effectLst", NS) is None
            and element.find("./p:spPr/a:effectDag", NS) is None):
        result["retentionEvidence"] = {"visibility": "no_paint", "basis": "explicit_no_fill_and_line"}
    return result
