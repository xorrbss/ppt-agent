"""Exact source title blocks for the registered-template outline projection.

Source geometry establishes hierarchy only; it never supplies output geometry.
No body excerpt, first-in-extraction-order fallback, or generated text is used.
"""
from __future__ import annotations

import math
from statistics import median


def source_template_title_block(unit, *, page_height=None):
    """Return one evidenced title block ID, or None for absent/ambiguous titles."""
    from utils.outline_utils import explicit_outline_title

    blocks = [block for block in unit["blocks"] if block["kind"] == "text"
              and str(block["payload"].get("text") or "").strip()]

    def usable(block):
        text = str(block["payload"].get("text") or "").strip()
        return (len(text) <= 200 and "\n" not in text and "\r" not in text
                and explicit_outline_title("# " + text) == text)

    # Explicit source semantics take precedence over visual inference. Multiple
    # title objects are not arbitrarily reduced to the first one.
    for roles, placeholders in (({"title"}, {"title", "ctrTitle"}),
                                ({"heading", "section"}, set())):
        selected = [block for block in blocks if block.get("semanticRole") in roles
                    or block["payload"].get("placeholderType") in placeholders]
        if selected:
            return selected[0]["sourceBlockId"] if len(selected) == 1 and usable(selected[0]) else None

    def size(block):
        value = block["payload"].get("dominantSizePt")
        return float(value) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else 0

    def geometry(block):
        box = block["payload"].get("geometry") or {}
        if (all(isinstance(box.get(key), (int, float)) and math.isfinite(box[key])
                for key in ("x", "y", "cx", "cy")) and box["cx"] > 0 and box["cy"] > 0):
            return box
        return None

    sized = [block for block in blocks if size(block) > 0]
    typical = median(size(block) for block in sized) if sized else 0
    ranked = sorted(sized, key=size, reverse=True)
    prominent = (ranked[0] if len(ranked) >= 2 and usable(ranked[0])
                 and size(ranked[0]) >= size(ranked[1]) * 1.4 else None)
    # A separated top header must dominate the other text in its header band.
    # Exclude page-number-only strings without discarding competing prose.
    if isinstance(page_height, (int, float)) and math.isfinite(page_height) and page_height > 0:
        band = [block for block in blocks if geometry(block) is not None
                and 0 <= geometry(block)["y"] < page_height * .15
                and any(char.isalpha() for char in block["payload"]["text"])]
        if band:
            first = min(band, key=lambda block: geometry(block)["y"])
            peers = [block for block in band if block is not first]
            box = geometry(first)
            if (usable(first) and size(first) >= typical * 1.15 and size(first) > 0
                    and all(
                    geometry(peer)["y"] >= box["y"] + box["cy"]
                    and size(first) >= size(peer) * 1.2 for peer in peers)):
                if prominent is not None and prominent is not first:
                    return None  # Two independent title signals disagree.
                return first["sourceBlockId"]
            if size(first) >= typical * 1.15:
                return None

    # Cover/section pages can place their unique, clearly prominent title below
    # the header band. Equal-size alternatives remain ambiguous.
    return prominent["sourceBlockId"] if prominent is not None else None
