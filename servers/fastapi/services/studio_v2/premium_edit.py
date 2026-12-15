"""Edit only independent, already placed text in a sealed premium composition."""
from __future__ import annotations

from collections import Counter


def editable_targets(plan):
    """Map a unique, selected source id to its retained line count."""
    if not plan or plan.get("premium_state") != "completed":
        return {}
    saved = plan.get("premium_layer") or {}
    if saved.get("free_layout") is not True:
        return {}
    from .premium_layout import _version

    boxes, layer = saved["boxes"], saved["layer"]
    if layer["version"] != _version(boxes):
        return {}
    ids = Counter(b.get("source_id") for b in boxes)
    moved = {m[0] for m in layer["moves"]}
    return {b["source_id"]: b.get("line_count", 1) for i, b in enumerate(boxes)
            if i in moved and b.get("movable") is True and b["kind"] == "text"
            and "node_index" in b and b.get("source_id") and ids[b["source_id"]] == 1}


def bind_edits(original, current, plan):
    """Reconstruct the approved base before replaying its exact geometry.

    The current cumulative source edit batch still drives the editor and history.
    The frozen batch predates the first premium edit, so edits never accumulate
    rounding error or depend on a previous child's SVG.
    """
    from .source_edits import apply_edits

    targets = editable_targets(plan)
    if not targets:
        raise ValueError("studio_premium_edit_locked")
    pinned = plan["premium_edit_base"]
    base = apply_edits(original, pinned, revision=pinned["revision"]) if pinned else original
    changes = {}
    for old, new in zip(base["items"], current["items"], strict=True):
        if old["id"] != new["id"]:
            raise ValueError("studio_premium_base_changed")
        if old.get("text") != new.get("text"):
            if old["id"] not in targets:
                raise ValueError("studio_premium_edit_locked")
            changes[old["id"]] = new["text"]
    return {**base, "premium_text_edits": changes}


def replacement_lines(value, box, node, canvas):
    """Use the pinned typeface and keep each paragraph's original line slots."""
    count = box.get("line_count", 1)
    parts = value.split("\n")
    if len(parts) < count:
        bold = node.get("font-weight") == str(canvas.face(True).weight)
        parts = canvas.wrap(value, box["px"], bold, box["w"] * 1.05, count,
                            balance=canvas.balance_tail)
    if not parts or len(parts) != count or any(not part.strip() for part in parts):
        raise ValueError("studio_premium_edit_fit")
    return parts
