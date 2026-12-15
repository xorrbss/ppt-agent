"""Map source hierarchy to the registered palette after measuring the final layout."""
from __future__ import annotations

import re
import unicodedata

from utils.color_contrast import blend, readable_ink


def _pigment(color, palette):
    # Source chroma identifies emphasis only. All paint comes from the design.
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        return None
    r, g, b = bytes.fromhex(color[1:])
    if max(r, g, b) - min(r, g, b) < 45:
        return None
    if r > max(g, b):
        return palette.strong
    return palette.navy if max(r, g, b) < 155 else palette.blue


def body_ink(item, background, palette, *, dark, metric, selected):
    """Preserve secondary labels, highlighted values and numeric hierarchy."""
    source = _pigment(item.get("font_color"), palette)
    if dark:
        preferred = "#FFFFFF"
        if selected:
            preferred = palette.accent
        elif metric or source:
            preferred = blend(palette.blue, "#FFFFFF", .28)
    elif selected or background == palette.highlight:
        preferred = palette.strong
    else:
        preferred = source or (palette.blue if metric else palette.ink)
    return readable_ink(background, preferred, dark=palette.navy)


def _join_word_endings(text, colors, muted):
    """Keep a short neutral ending on the same run as its accented word.

    Colors are indexed by non-space source characters, before soft wrapping.
    Leave numbers, mixed accents, compound identifiers and ties as authored.
    """
    offset = 0
    for token in text.split():
        start, offset = offset, offset + len(token)
        accent = colors[start]
        if accent in muted or colors[offset - 1] not in muted:
            continue
        cut = next(i for i in range(start + 1, offset) if colors[i] != accent)
        if cut - start <= offset - cut or len(set(colors[cut:offset])) != 1:
            continue
        stem = token[:cut - start]
        if not stem.isalpha():
            continue
        ending = token[cut - start:]
        if len(ending) > 2:
            continue
        # Preserve changes of letter category in names, and keep separators
        # such as underscores and hyphens distinct from terminal punctuation.
        if all((c.isalpha() and unicodedata.category(c) == unicodedata.category(stem[-1]))
               or unicodedata.category(c) in {"Pe", "Pf", "Po"} for c in ending):
            colors[cut:offset] = [accent] * len(ending)


def color_lead(parts, source, palette, background, default, *, word_emphasis=False):
    """Apply original run emphasis only when each visible character still aligns."""
    from defusedxml.ElementTree import fromstring
    from xml.etree import ElementTree as ET

    runs = source.get("color_runs")
    if not runs:
        return parts
    nodes = [fromstring(line) for line in parts]
    raw = "".join(source["text"].split())
    if (sum(count for count, _ in runs) != len(raw)
            or "".join("".join((node.text or "").split()) for node in nodes) != raw):
        return parts

    colors = []
    for length, rgb in runs:
        pigment = _pigment(rgb, palette)
        color = readable_ink(background, pigment, dark=palette.navy) if pigment else default
        colors.extend([color] * length)
    if len(set(colors)) < 2:
        return parts
    if word_emphasis:
        neutral = readable_ink(background, palette.navy, dark=palette.navy)
        _join_word_endings(source["text"], colors, {default, neutral})

    cursor = 0
    for node in nodes:
        spans = []
        for ch in node.text or "":
            if ch.isspace() and spans:
                ink = spans[-1][0]
            else:
                ink = colors[cursor] if cursor < len(colors) else default
            if not ch.isspace():
                cursor += 1
            if not spans or spans[-1][0] != ink:
                spans.append((ink, []))
            spans[-1][1].append(ch)
        if len(spans) == 1:
            node.set("fill", spans[0][0])
        elif spans:
            node.text = None
            for ink, chars in spans:
                ET.SubElement(node, "tspan", fill=ink).text = "".join(chars)
    return [ET.tostring(node, encoding="unicode") for node in nodes]


def rounded_surface(x, y, w, h, fill, *, border=None, badge=False):
    """Keep the original footprint, including the outside edge of the stroke."""
    inset = .5 if border else 0
    radius = min(w, h) / 2 if badge else min(5, h * .12, w * .12)
    stroke = f' stroke="{border}" stroke-width="1"' if border else ""
    return (f'<rect x="{x+inset:.2f}" y="{y+inset:.2f}" width="{w-2*inset:.2f}" '
            f'height="{h-2*inset:.2f}" rx="{radius:.2f}" fill="{fill}"{stroke}/>')


def section_bands(canvas, palette, items, bounds, backgrounds, *, badge_parts=None):
    """Join an aligned index and an adjacent section heading inside their original row."""
    labels = [(s, bounds(s)) for s in items if s["kind"] == "text"]
    media = [bounds(s) for s in items if s["kind"] in ("image", "chart")]
    markers = {}
    for badge, (x, y, w, h) in labels:
        if (not re.fullmatch(r"\d{1,2}", badge["text"].strip())
                or w > canvas.width * .05 or h < 18 or w > 2.8*h):
            continue
        cx, cy = x+w/2, y+h/2
        plate = next((b for b in backgrounds if b[4] in (palette.navy, palette.blue)
                      and abs(b[0]+b[2]/2-cx) < w*.15 and abs(b[1]+b[3]/2-cy) < h*.2
                      and .7*w <= b[2] <= 1.35*w and .65*h <= b[3] <= 1.35*h), None)
        if plate is None:
            continue
        min_height = h * (.7 if badge_parts is not None else .75)
        candidates = [(s, box) for s, box in labels if 0 <= box[0]-x-w <= w*.65
                      and box[2] >= max(3.5*w, canvas.width*.10) and min_height <= box[3] <= h*1.8
                      and abs(box[1]+box[3]/2-cy) < h*.25 and s["text"].strip()]
        if len(candidates) != 1:
            continue
        label, (lx, ly, lw, lh) = candidates[0]
        left, right = plate[0], lx + lw
        top, bottom = min(ly, plate[1]), max(ly+lh, plate[1]+plate[3])
        if not (canvas.region[0] <= left < right <= canvas.region[2]
                and canvas.region[1] <= top < bottom <= canvas.region[3]):
            continue

        def crosses(box):
            bx, by, bw, bh = box
            return (min(right, bx+bw) - max(left, bx) > 1 and
                    min(bottom, by+bh) - max(top, by) > 1)

        # Never cover a chart, picture or a neighbouring label. Overlaid side
        # notes keep their original plate and need the occupied width reserved.
        if any(crosses(box) for box in media):
            continue
        notes = [box for s, box in labels if s["id"] not in (badge["id"], label["id"]) and crosses(box)]
        if notes:
            right = min(box[0] for box in notes) - 5
        if (right-lx < canvas.advance(label["text"], 14, True) + 5
                or "\n" in label["text"] or "\v" in label["text"]):
            continue
        if badge_parts is not None:
            # A source badge belongs to one label only. Do not cover a title
            # with a new full-width strip, or recolor a native table header.
            part = badge_parts.get(plate)
            if part is None or label["id"] in markers or badge["id"] in markers:
                continue
            if (min(plate[3], lh) < 14 * 1.32 or canvas.advance(badge["text"].strip(), 14, True) > plate[2]
                    or canvas.advance(label["text"], 14, False) > right-lx-5):
                continue
            if any(box[0] <= lx+lw/2 <= box[0]+box[2] and box[1] <= cy <= box[1]+box[3]
                   and box[4] in (palette.navy, palette.blue, palette.strong) for box in backgrounds):
                continue
            canvas.parts[part] = rounded_surface(*plate[:4], palette.accent, badge=True)
            markers[badge["id"]] = ("number", plate[:4])
            markers[label["id"]] = ("heading", (lx, ly, right-lx, lh))
            continue
        canvas.rect(left, top, right-left, bottom-top, palette.navy)
        markers[badge["id"]] = ("number", (x, top, w, bottom-top))
        markers[label["id"]] = ("heading", (lx, top, right-lx, bottom-top))
    return markers
