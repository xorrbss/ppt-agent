"""Bounded layout changes for an explicitly directed, source-preserving preview."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from math import dist
from xml.etree.ElementTree import Element

from .design_variants import _color, _contrast, _intersects, _text_styles
from .typeset import render_text


def section_accents(objects, proposals, roles, permissions, theme, composition, relations):
    """Reuse a redundant bottom stripe as a section cue inside its existing header."""
    movable = permissions["position"] & permissions["size"] & permissions["style"]
    connected = {k for r in relations if r["kind"] == "connector" for k in r["object_ids"]}
    movable -= connected
    count = 0
    for i, top in enumerate(objects):
        if not i or top["id"] not in proposals or top["id"] not in movable:
            continue
        back = objects[i-1]
        if (back["id"] not in proposals or back.get("geometry") not in ("rect", "roundRect")
                or top.get("geometry") != "rect" or top.get("corners") or top.get("parent_id")
                or top.get("layer") != "decoration" or back.get("layer") != "decoration"
                or top["style"].get("stroke", "none") != "none"
                or top["style"].get("fill") != back["style"].get("fill")):
            continue
        x, y, w, h = back["box"]
        a, b, width, height = top["box"]
        if w < 4 * h or not .2 * h <= height <= .8 * h or max(
            abs(x-a), abs(w-width), abs(y+h-b-height)
        ) > .05:
            continue
        color = _color(back["style"]["fill"])
        accent = max((theme.accent, theme.ink), key=lambda shade: _contrast(color, shade))
        if _contrast(color, accent) < 3:
            continue
        stroke = round(h * (.085 if composition == "quiet" else .145), 4)
        inset = round(.18*h, 4)
        band = [x, y+inset, stroke, h-2*inset]
        front = [o for o in objects[i+1:] if _intersects(o["box"], back["box"])]
        if not any(o["id"] in roles for o in front):
            continue
        if any(o["kind"] != "text" or _intersects(o["box"], band, 1)
               or o["box"][0] < x + .25*h or o["box"][0]+o["box"][2] > x+w-.25*h
               for o in front):
            continue
        top["box"] = band
        top["style"] = {**top["style"], "fill": accent}
        count += 1
    return count


def _measure(obj, value):
    ink = []
    report = render_text(Element("text"), value, {**obj, "local_box": obj["box"]}, ink_bounds=ink)
    if report["overflow"] or report["font_missing"] or report["scale"] < .999 or not ink:
        return None
    return ink


def fit_emphasis(obj, value, role, composition, objects, canvas):
    """Use private source text in memory only. Keep existing lines and mixed run hierarchy."""
    if (obj["kind"] != "text" or not isinstance(value, str) or not value
            or len(value) > 1024 or sha256(value.encode("utf-8")).hexdigest() != obj.get("text_hash")
            or not obj.get("typography")):
        return False
    # A captured identity transform is common for PPTX text. Only a translation
    # preserves the local advances and page-space collision checks used below.
    x, y, w, h = obj["box"]
    corners = obj.get("corners")
    if corners is not None:
        expected = ((x, y), (x+w, y), (x+w, y+h), (x, y+h))
        if len(corners) != 4 or any(dist(a, b) > .001 for a, b in zip(corners, expected)):
            return False
    original = _measure(obj, value)
    if original is None:
        return False
    others = [o for o in objects if o is not obj and o["kind"] in ("image", "text", "table", "chart", "line")
              and _intersects(o["box"], obj["box"], 2)]
    focus = role == "focus"
    enlarge = (.15 if composition == "spotlight" else .105) if focus else .075
    for amount in (enlarge, enlarge / 2, .025):
        trial = deepcopy(obj)
        for style in _text_styles(trial):
            if "font_size" in style:
                style["font_size"] = round(style["font_size"] * (1 + amount), 4)
        paragraphs = trial["typography"]["paragraphs"]
        if (focus and composition in ("editorial", "blueprint") and w >= .7 * canvas[2]
                and len(original) > 1 and not others and all(p.get("align") == "center" for p in paragraphs)):
            for p in paragraphs:
                p["align"] = "left"
        ink = _measure(trial, value)
        if not ink or len(ink) != len(original):
            continue
        if any(l < x+.5 or r > x+w-.5 or t < y+.5 or b > y+h-.5
               or any(_intersects((l,t,r-l,b-t), o["box"], 1) for o in others)
               for l,t,r,b in ink):
            continue
        if any(one[3] + 1 > two[1] for one, two in zip(ink, ink[1:])):
            continue
        obj.update(style=trial["style"], typography=trial["typography"])
        return True
    return False
