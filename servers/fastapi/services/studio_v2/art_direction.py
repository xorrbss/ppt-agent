"""Page-level art direction shared by the worker and the SVG projection."""
from __future__ import annotations

from typing import Literal

Variant = Literal["preserve", "template", "editorial"]
FEATURES = {"cover", "contents", "section"}


def page_role(raw, page):
    content = [s for s in raw["items"] if s.get("role") != "footer"]
    texts = [s for s in content if s["kind"] == "text" and s["text"].strip()]
    if page.grids or any(s["kind"] == "chart" for s in content):
        return "data"
    if any(s["kind"] == "image" for s in content):
        return "mixed"
    full_art = any(s["w"] >= .9 * page.width and s["h"] >= .85 * page.height
                   for s in raw.get("backdrops", ()))
    if not texts:
        return "body"
    # Infer features from visual hierarchy, not slide number or template names.
    sizes = [s.get("font_px") or 0 for s in texts]
    display = max(sizes) >= page.height * .043
    rows = []
    for s in sorted(texts, key=lambda x: x["y"] + x["h"] / 2):
        cy = s["y"] + s["h"] / 2
        if not rows or cy - rows[-1][0] > page.height * .028:
            rows.append((cy, []))
        rows[-1][1].append(s)
    paired = [row for _, row in rows if len(row) >= 2]
    if (full_art and len(texts) >= 6 and len(paired) >= 3
            and max(len(row) for row in paired) <= 3):
        return "contents"
    if (full_art or display) and len(texts) <= 6 and not page.lead:
        if len(texts) <= 4 and any(len(s["text"]) >= 42 or "\n" in s["text"] for s in texts):
            return "section"
        if max(len(s["text"]) for s in texts) < 100:
            return "cover"
    return "body"


def finish_plan(plan, role, variant):
    plan = {**plan, "role": role, "variant": variant}
    if plan.get("flow") and role in {"mixed", "body"}:
        plan["role"] = "flow"
    if variant == "preserve" or role in FEATURES:
        plan.update(headline=None, focus=None)
    return plan
