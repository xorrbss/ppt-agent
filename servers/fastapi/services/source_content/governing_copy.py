"""Explicit grounded additions, disjoint from immutable original source text.

Evidence ranges prove what the author cited. They do not prove entailment;
semantic review remains required and no source-preservation claim covers copy.
"""
from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET

from services.source_content.digests import digest_json
from services.svg_contract import SVG_NS

KEY = "source_governing_copy"
DECLARATION = "data-source-governing"
VERSION = "svg-source-governing-copy/v1"
ELEMENT_ID = "governing-copy"


def governing_request(policy, manifest, index, context):
    originals = [b.source_block_id for b in manifest.units[index].blocks
                 if b.kind == "text" and b.semantic_role in {"governing", "summary"}]
    existing_frame_copy = bool(context.get("dynamic_values", {}).get("governing"))
    required = policy["governing"] == "grounded-body" and not originals and not existing_frame_copy
    candidates = sorted((block for block in manifest.units[index].blocks
                         if block.kind == "text" and block.payload.get("text", "").strip()),
                        key=lambda block: (-len(block.payload["text"]), block.order))[:8]
    return {"version": VERSION, "required": required, "owner": "body",
        "original_governing_source_ids": originals, "original_governing_in_frame": existing_frame_copy,
        "offered_evidence": [{"source_id": block.source_block_id, "start": 0,
                              "end": min(160, len(block.payload["text"])),
                              "quote": block.payload["text"][:160]} for block in candidates] if required else [],
        "protocol": (
            "Write exactly one additional visible governing sentence in the free body, with id governing-copy. "
            "It is newly written copy, never an original source fact. Support it only with this page's source "
            "facts and retain all originals independently. At the SVG root emit data-source-governing as "
            "XML-escaped JSON {element_id:'governing-copy',text:'exact rendered copy',evidence:["
            "{source_id:'original text block ID',start:0,end:12,quote:'exact original substring'}]}. "
            "Use double-quoted valid JSON, one to eight nonempty exact evidence ranges and at most400 characters. "
            "Copy relevant objects from offered_evidence verbatim into evidence; their source_id is an original "
            "source block ID, not an output element_id. Do not invent IDs or recalculate the offered ranges. "
            "Do not invent evidence IDs or claim citation verification proves factual entailment."
            if required else "No governing addition is authorized; retain any original governing exactly.")}


def _validate_record(svg, record, manifest, index, *, style_digest):
    if (not isinstance(record, dict) or record.get("version") != VERSION
            or record.get("digest") != digest_json({k: v for k, v in record.items() if k != "digest"})
            or record.get("manifest_digest") != manifest.manifest_digest
            or record.get("source_page_id") != manifest.units[index].source_unit_id
            or record.get("style_digest") != style_digest or record.get("owner") != "body"
            or record.get("element_id") != ELEMENT_ID or record.get("evidence_verified") is not True
            or record.get("semantic_review") != "required"):
        raise ValueError("svg_source_governing_record_invalid")
    text, evidence = record.get("text"), record.get("evidence")
    if (not isinstance(text, str) or not text.strip() or len(text) > 400
            or not isinstance(evidence, list) or not 1 <= len(evidence) <= 8):
        raise ValueError("svg_source_governing_evidence_invalid")
    blocks = {b.source_block_id: b for b in manifest.units[index].blocks}
    for span in evidence:
        if not isinstance(span, dict) or set(span) != {"source_id", "start", "end", "quote"}:
            raise ValueError("svg_source_governing_evidence_invalid")
        block = blocks.get(span["source_id"])
        if block is None or block.kind != "text":
            raise ValueError("svg_source_governing_source_missing")
        original = block.payload.get("text", "")
        start, end = span["start"], span["end"]
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(original)
                or span["quote"] != original[start:end] or not span["quote"].strip()):
            raise ValueError("svg_source_governing_source_range_mismatch")
    root = ET.fromstring(svg)
    nodes = [node for node in root.iter() if node.get("id") == ELEMENT_ID]
    if (len(nodes) != 1 or nodes[0].tag != f"{{{SVG_NS}}}text"
            or "".join(nodes[0].itertext()) != text):
        raise ValueError("svg_source_governing_text_mismatch")
    parents = {child: parent for parent in root.iter() for child in parent}
    for item in nodes[0].iter():
        node = item
        while node is not None:
            for key in ("opacity", "fill-opacity"):
                try:
                    opacity = float(node.get(key, "1"))
                except (ValueError, TypeError) as error:
                    raise ValueError("svg_source_governing_hidden") from error
                if not math.isfinite(opacity) or opacity <= 0:
                    raise ValueError("svg_source_governing_hidden")
            if node.get("display") == "none" or node.get("visibility") in {"hidden", "collapse"}:
                raise ValueError("svg_source_governing_hidden")
            node = parents.get(node)
        if item.get("fill") == "none":
            raise ValueError("svg_source_governing_hidden")
    return {ELEMENT_ID}


def extract_governing(root, *, policy, manifest, index, context, style_digest):
    raw = root.attrib.pop(DECLARATION, None)
    if policy is None:
        if raw is not None:
            raise ValueError("svg_source_governing_not_authorized")
        return None
    required = governing_request(policy, manifest, index, context)["required"]
    if not required:
        if raw is not None:
            raise ValueError("svg_source_governing_not_authorized")
        return None
    if raw is None or len(raw) > 16384:
        raise ValueError("svg_source_governing_declaration_required")
    declaration = json.loads(raw)
    if not isinstance(declaration, dict) or set(declaration) != {"element_id", "text", "evidence"}:
        raise ValueError("svg_source_governing_declaration_invalid")
    record = dict(version=VERSION, owner="body", manifest_digest=manifest.manifest_digest,
        source_page_id=manifest.units[index].source_unit_id, style_digest=style_digest,
        policy_digest=policy["digest"], template_profile_digest=policy["template_profile_digest"],
        evidence_verified=True, semantic_review="required", **declaration)
    record["digest"] = digest_json(record)
    _validate_record(ET.tostring(root, encoding="unicode"), record, manifest, index, style_digest=style_digest)
    return record


def verify_governing(svg, record, manifest, index, *, style_digest, policy=None):
    if record is None:
        return set()
    ids = _validate_record(svg, record, manifest, index, style_digest=style_digest)
    if policy is not None and (policy["governing"] != "grounded-body"
            or record["policy_digest"] != policy["digest"]
            or record["template_profile_digest"] != policy["template_profile_digest"]):
        raise ValueError("svg_source_governing_policy_mismatch")
    return ids


def replay_governing(root, *, snapshot, manifest, index, outline):
    """Re-derive a raw response's addition from its frozen admission, not metadata."""
    from services.svg_templates.supplied_authoring import read_policy
    from services.svg_templates.generation import template_page_context
    policy = read_policy(snapshot)
    context = {}
    if policy is not None:
        slide = outline["slides"][index]
        context = template_page_context(snapshot, index, len(manifest.units), slide["content"],
            slide.get("page_role") or "content", chapter=slide.get("chapter"))
    return extract_governing(root, policy=policy, manifest=manifest, index=index,
                             context=context, style_digest=snapshot["digest"])
