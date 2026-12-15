"""Deterministic page-design/v1 planning over ordered design-content/v1 blocks."""

from __future__ import annotations

import json

from utils.hashing import canonical_json_bytes, canonical_json_sha256, sha256_hex

from .extraction.design_patterns import structured_pattern

_KINDS = {"text", "table", "chart", "shape", "image", "source_note"}
_HEADINGS = {"heading", "title", "subtitle", "header", "kicker"}
_PRIMARY = {"primary", "dominant", "hero", "focus", "main"}
_SUPPORT = {
    "support", "supporting", "caption", "legend", "annotation", "note", "footnote",
    "source", "source_note", "footer", "decoration", "decorative", "background", "logo",
}
_SUPPORT_EDGES = {"supports", "caption_of", "annotates", "note_for", "source_for"}
_SEQUENCE_EDGES = {"next", "precedes", "sequence", "flow"}


def _label(value: object) -> bool:
    return type(value) is str and bool(value.strip())


def _content_digest(content: dict) -> str:
    # JSON encoding alone silently coerces tuples and non-string object keys.
    try:
        encoded = canonical_json_bytes(content)
        if json.loads(encoded) != content:
            raise ValueError
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("invalid_design_content_json") from exc
    return sha256_hex(encoded)


def _validate_content(content: dict) -> None:
    if (
        type(content) is not dict
        or content.get("schema") != "design-content/v1"
        or not _label(content.get("unit_id"))
        or type(content.get("blocks")) is not list
        or not content["blocks"]
        or type(content.get("relations")) is not list
    ):
        raise ValueError("invalid_design_content")

    ids = set()
    previous = -1
    for block in content["blocks"]:
        if (
            type(block) is not dict
            or not _label(block.get("id"))
            or block["id"] in ids
            or not _label(block.get("kind"))
            or block["kind"] not in _KINDS
            or not _label(block.get("role"))
            or type(block.get("order")) is not int
            or block["order"] <= previous
        ):
            raise ValueError("invalid_design_block")
        ids.add(block["id"])
        previous = block["order"]

    seen = set()
    for edge in content["relations"]:
        if type(edge) is not dict:
            raise ValueError("invalid_design_relation")
        key = (edge.get("kind"), edge.get("source_id"), edge.get("target_id"))
        _, source, target = key
        if (
            not all(map(_label, key))
            or source not in ids
            or target not in ids
            or source == target
            or key in seen
        ):
            raise ValueError("invalid_design_relation")
        seen.add(key)


def _region(block: dict, supporting: set[str]) -> str:
    if block["kind"] == "source_note":
        return "source_note"
    if block["role"] in _HEADINGS:
        return "heading"
    if block["id"] in supporting or block["role"] in _SUPPORT:
        return "support"
    return "main"


def _layout(main: list[dict], support: list[dict], relations: list[dict]) -> str:
    """Select a pattern only when its structural requirements are observable."""
    if not main:
        return "freeform"

    sequence = {
        (edge["source_id"], edge["target_id"])
        for edge in relations if edge["kind"] in _SEQUENCE_EDGES
    }
    if sequence:
        # A path must already follow the source. Never sort blocks to fit it.
        path = {(a["id"], b["id"]) for a, b in zip(main, main[1:])}
        if sequence == path and all(b["kind"] in {"text", "shape"} for b in main):
            flow = {"type": "flow", "items": main}
            return structured_pattern(flow, None, repeated_cards=False) or "freeform"
        return "freeform"

    visuals = [b for b in main if b["kind"] != "text"]
    if visuals:
        if len(visuals) != 1:
            return "freeform"
        kind = visuals[0]["kind"]
        if kind in {"table", "chart"}:
            return "native_" + kind
        if kind == "image":
            notes = [b for b in main + support if b["kind"] == "text"]
            image = {**visuals[0], "type": "image", "items": notes}
            return structured_pattern(image, None, repeated_cards=False) or "freeform"
        return "freeform"

    # Use the visual-intent density bands only when text is available.
    texts = [b.get("text") for b in main]
    if all(map(_label, texts)):
        characters = sum(map(len, texts))
        lines = sum(len(text.splitlines()) for text in texts)
    else:
        measures = [b.get("metadata", {}) for b in main]
        if not all(type(m.get(k)) is int and m[k] >= 0 for m in measures
                   for k in ("character_count", "line_count")):
            return "narrative"
        characters = sum(m["character_count"] for m in measures)
        lines = sum(m["line_count"] for m in measures)
    if characters > 900 or lines > 16:
        return "dense_narrative"
    if characters < 240 and lines < 6:
        return "sparse_narrative"
    return "narrative"


def build_design_plan(content: dict, *, mode: str, template_digest: str) -> dict:
    """Bind one page to its full source, template and requested planning mode."""
    if mode not in ("fast", "premium") or not _label(template_digest):
        raise ValueError("invalid_design_context")
    _validate_content(content)
    content_digest = _content_digest(content)
    relations = content["relations"]
    supporting = {edge["source_id"] for edge in relations if edge["kind"] in _SUPPORT_EDGES}
    # Explicit focus outranks incidental media. Multiple competing primary
    # visuals still need a free composition.
    focus = {
        b["id"] for b in content["blocks"]
        if b["kind"] != "source_note" and b["role"] in _PRIMARY
    }
    if focus and not focus.intersection(supporting):
        supporting.update(b["id"] for b in content["blocks"] if b["id"] not in focus)

    groups: dict[str, list[dict]] = {}
    for block in content["blocks"]:
        role = _region(block, supporting)
        groups.setdefault(role, []).append(block)

    layout = _layout(groups.get("main", []), groups.get("support", []), relations)
    if focus.intersection(supporting):
        layout = "freeform"
    strategy = "free-svg" if mode == "premium" else "rules"
    if layout == "freeform":
        # A native table or chart in a composite page is a local anchor, not the whole layout.
        native = {b["kind"] for b in groups.get("main", []) if b["kind"] in {"table", "chart"}}
        if native:
            layout = "composite_" + "_".join(sorted(native))
        elif any(edge["kind"] in {"parent_of", "same_group"} for edge in relations):
            layout = "grouped"
        if mode == "fast":
            strategy = "structured" if layout != "freeform" else "free-svg"
    plan = {
        "schema": "page-design/v1",
        "unit_id": content["unit_id"],
        "content_digest": content_digest,
        "template_digest": template_digest,
        "mode": mode,
        "layout": layout,
        "strategy": strategy,
        "regions": [
            {"role": role, "block_ids": [block["id"] for block in blocks]}
            for role, blocks in groups.items()
        ],
    }
    return {**plan, "plan_digest": canonical_json_sha256(plan)}


def validate_design_plan(plan: dict, content: dict, *, mode: str, template_digest: str) -> None:
    """Replay from trusted inputs, including region order, even for rehashed plans."""
    expected = build_design_plan(content, mode=mode, template_digest=template_digest)
    if type(plan) is not dict or plan != expected:
        raise ValueError("invalid_page_design")
