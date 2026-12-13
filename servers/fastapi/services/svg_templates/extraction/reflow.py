"""Reserve adjacent whitespace for changed copy, including paired label fills."""
from __future__ import annotations

from math import dist


def _expand(obj, slot, obstacles, width, height, pending):
    style = obj.get("style", {})
    constraints = slot.get("constraints", {})
    if (obj["kind"] != "text" or obj.get("frame_member")
            or obj.get("layer") != "content" or obj.get("clipped") or obj.get("text_clipped")
            or style.get("rotation") or style.get("fill", "none") != "none"
            or style.get("stroke", "none") != "none"
            or constraints.get("content") != "replaceable" or constraints.get("size") != "fit_text"):
        return None
    x, y, w, h = obj["box"]
    right, bottom = x + w, y + h
    if min(w, h) <= 0 or x < 0 or y < 0 or right > width or bottom > height:
        return None
    corners = obj.get("corners")
    if corners and any(dist(p, q) > 0.01 for p, q in zip(
            corners, ((x, y), (right, y), (right, bottom), (x, bottom)), strict=True)):
        return None
    # Never cross panel edges, rules, another slot, or an earlier reservation.
    # A small gutter is retained even when the next slot also needs space.
    em = style.get("font_size") or 12.0
    gap = min(5.0, max(1.0, em / 5))
    left, top, far, low = gap, gap, width - gap, height - gap

    def limit(edge, stop, key):
        # Split a gutter once between two potential consumers. Fixed artwork
        # and already committed reservations need only their safety margin.
        return (edge + stop) / 2 if key in pending else stop

    for key, (a, b, cw, ch) in obstacles.items():
        if key == obj["id"]:
            continue
        c, d = a + cw, b + ch
        if a <= x and b <= y and c >= right and d >= bottom:
            left, top = max(left, a + gap), max(top, b + gap)
            far, low = min(far, c - gap), min(low, d - gap)
        elif b < bottom and d > y:
            if c <= x:
                left = max(left, limit(x, c + gap, key))
            elif a >= right:
                far = min(far, limit(right, a - gap, key))
            else:
                return None
    paragraphs = obj.get("typography", {}).get("paragraphs", [])
    align = paragraphs[0].get("align", "left") if paragraphs else "left"
    dx = min(w, max(0, x - left))
    dw = min(w, max(0, far - right))
    if align == "right":
        dw = 0
    elif align != "center":
        dx = 0
    for key, (a, b, cw, ch) in obstacles.items():
        if key == obj["id"] or a >= right + dw or a + cw <= x - dx:
            continue
        if b + ch <= y:
            top = max(top, limit(y, b + ch + gap, key))
        elif b >= bottom:
            low = min(low, limit(bottom, b - gap, key))
    reach = max(h, 2.5 * em)
    dy = min(reach, max(0, y - top))
    dh = min(reach, max(0, low - bottom))
    if dx + dw + dy + dh < 1:
        return None
    return [round(n, 4) for n in (x - dx, y - dy, w + dx + dw, h + dy + dh)]


def _inside_groups(obj, objects):
    """Only use whitespace inside every enclosing axis-aligned group."""
    x, y, w, h = obj["box"]
    parent_id = obj.get("parent_id")
    seen = set()
    while parent_id:
        parent = objects.get(parent_id)
        if (parent_id in seen or not parent or parent["kind"] != "group"
                or parent.get("clipped") or parent.get("frame_member")
                or parent.get("style", {}).get("rotation")):
            return False
        a, b, cw, ch = parent["box"]
        if a > x or b > y or a + cw < x + w or b + ch < y + h:
            return False
        corners = parent.get("corners")
        rect = ((a, b), (a + cw, b), (a + cw, b + ch), (a, b + ch))
        if corners and any(dist(p, q) > 0.01 for p, q in zip(corners, rect, strict=True)):
            return False
        seen.add(parent_id)
        parent_id = parent.get("parent_id")
    return True


def _label_panel(text, panel):
    """Only a single ungrouped, exactly coincident fill can follow a label."""
    style = panel.get("style", {})
    return (text["kind"] == "text" and not text.get("parent_id")
            and panel["kind"] == "shape" and panel.get("layer") == "decoration"
            and panel.get("geometry") in {"rect", "roundRect"}
            and text["box"] == panel["box"]
            and not any(panel.get(k) for k in ("frame_member", "parent_id", "chars", "text_hash",
                                               "clipped", "effects", "asset_hash", "issues"))
            and style.get("fill", "none") != "none"
            and style.get("stroke", "none") == "none" and not style.get("rotation"))


def reserve_whitespace(page, slots, *, panels=None):
    if len(page["objects"]) > 512:
        return {}
    boxes = {o["id"]: o["box"] for o in page["objects"]}
    objects = {o["id"]: o for o in page["objects"]}
    pending = {key for key, slot in slots.items()
               if slot.get("constraints", {}).get("content") == "replaceable"
               and slot["constraints"].get("size") == "fit_text"}
    result = {}
    for i, obj in enumerate(page["objects"]):
        key = obj["id"]
        pending.discard(key)
        if obj.get("parent_id") and not _inside_groups(obj, objects):
            continue
        previous = page["objects"][i - 1] if i else None
        paired = (panels is not None and previous is not None and _label_panel(obj, previous))
        obstacles = boxes if not paired else {k: v for k, v in boxes.items() if k != previous["id"]}
        box = _expand(obj, slots.get(key, {}), obstacles, page["width"], page["height"], pending)
        if paired and box:
            # Grow horizontally into reserved whitespace only. Keep the original
            # height, baseline region and corner radii, even if more room exists.
            x, y, w, h = obj["box"]
            extra = min(h / 2, x - box[0])
            right = min(x + w + h / 2, box[0] + box[2])
            if right - x + extra < w + 1:
                continue
            box = [round(x - extra, 4), y, round(right - x + extra, 4), h]
            panels[key] = previous["id"]
            boxes[previous["id"]] = box
        if box:
            boxes[key] = result[key] = box
    return result


def separate_rows(placements):
    """Refit a colliding replacement within its original or reserved box."""
    if not 1 < len(placements) <= 512 or sum(len(item[3]) for item in placements) > 2048:
        return
    from xml.etree import ElementTree as ET

    from .typeset import render_text

    def intersects(a, b):
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    def collides(bounds, other):
        return any(intersects(first, second) for first in bounds for second in other)

    # Try changing the leftmost label first. If it cannot fit, the peer
    # still gets a turn, including when the obstruction is above or below.
    for binding, node, value, ink in sorted(placements, key=lambda item: item[0]["box"][0]):
        if not value:
            continue
        box = binding["reflow_box"] if node.get("data-reflow-box") else binding["box"]
        x, y, w, h = box
        left, top, right, bottom = x, y, x + w, y + h
        for _, _, _, other in placements:
            if other is ink or not collides(ink, other):
                continue
            a = min(line[0] for line in other)
            b = min(line[1] for line in other)
            c = max(line[2] for line in other)
            d = max(line[3] for line in other)
            if a - x >= x + w - c:
                right = min(right, a - 2)
            else:
                left = max(left, c + 2)
            if b - y >= y + h - d:
                bottom = min(bottom, b - 2)
            else:
                top = max(top, d + 2)

        if (left, top, right, bottom) == (x, y, x + w, y + h):
            continue
        best = None
        regions = [(left, y, right - left, h), (x, top, w, bottom - top),
                   (left, top, right - left, bottom - top)]
        for region in dict.fromkeys(regions):
            if region == tuple(box) or min(region[2:]) <= 0:
                continue
            candidate = ET.Element(node.tag, dict(node.attrib))
            narrower = {**binding, "local_box": region}
            trial = []
            result = render_text(candidate, value, narrower, ink_bounds=trial)
            if (result["overflow"] or result["font_missing"] or not trial
                    or "".join(candidate.itertext()) != value):
                continue
            if any(collides(trial, other) for _, _, _, other in placements if other is not ink):
                continue
            score = (result["scale"], -result["lines"], region[2] * region[3])
            if best is None or score > best[0]:
                best = score, candidate, trial
        if best:
            _, candidate, trial = best
            node.attrib = candidate.attrib
            node.text = candidate.text
            node[:] = list(candidate)
            ink[:] = trial
