"""Project source objects into a registered body without painting frame furniture."""
from __future__ import annotations

from dataclasses import replace
from html import escape
from math import ceil, floor, isfinite

import regex
from defusedxml import ElementTree as ET

from services.svg_templates.frame_fonts import matched_font_asset, measure_text

from .composite_layout import infer_heading
from .composite_objects import _plain
from .composition import LayoutError
from .design import _Canvas, _NoRoom


def _fields(page):
    fields = {}
    if page.heading:
        title = max(page.heading, key=lambda s: (s["w"], s["y"]))
        fields["title"] = (title,)
        fields["subtitle"] = tuple(s for s in page.heading if s is not title)
    if page.lead:
        fields["lead"] = (page.lead,)
    notes = [s for s in page.elements if s["kind"] == "text"
             and s.get("role") != "footer" and (s.get("role") == "takeaway"
             or (s["y"] > page.height * .86 and s["w"] > page.width * .6))]
    if len(notes) == 1:
        fields["takeaway"] = tuple(notes)
    return fields


def source_fields(page):
    """Use the same source occurrences when proposing and consuming template fields."""
    return {key: "   ".join(_plain(s["text"]) for s in items)
            for key, items in _fields(infer_heading(page)).items() if items}


def _footer_ids(page, binding):
    # Only remove an exact, unambiguous footer occurrence. Never remove a footer image.
    texts = [s for s in page.elements if s["kind"] == "text"
             and (s.get("role") == "footer" or s["y"] >= page.height * .92)]
    fixed = set()
    for el in binding.frame.elements:
        if el.dynamic_key or el.bounds.y < page.height * .90:
            continue
        for node in ET.fromstring(el.svg).iter():
            if node.tag.rsplit("}", 1)[-1] == "text":
                fixed.add(_plain("".join(node.itertext())))
    removed = set()
    for item in texts:
        value = _plain(item["text"])
        numbered = (value.isdecimal() and int(value) == page.number
                    and binding.bound_fields.intersection({"page_number", "page"}))
        if (value in fixed or numbered) and sum(_plain(s["text"]) == value for s in texts) == 1:
            removed.add(item["id"])
    return removed


def _region(page, binding):
    box = binding.body_region
    values = box.x, box.y, box.width, box.height
    if (not all(map(isfinite, values)) or min(box.x, box.y) < 0
            or box.x + box.width > page.width or box.y + box.height > page.height
            or min(box.width, box.height) <= 4):
        raise LayoutError("Invalid registered body region")
    # Leave room for picture rounding and centered connector strokes.
    return ceil(box.x) + 1, ceil(box.y) + 1, floor(box.x + box.width) - 1, floor(box.y + box.height) - 1


def project_body(page, binding, backdrops):
    page = infer_heading(page)
    fields = _fields(page)
    omitted = _footer_ids(page, binding)
    omitted.update(s["id"] for key, items in fields.items() if key in binding.bound_fields for s in items)
    items = [*page.heading, *([page.lead] if page.lead else []), *page.elements]
    # Unbound header and footer objects participate in the same packing as ordinary content.
    items = [dict(s, role="body") if s.get("role") == "footer" else s
             for s in items if s["id"] not in omitted]
    left, top, right, end = _region(page, binding)
    # Inherited picture layers may contain art as well as full-bleed backgrounds.
    # Ordinary slide images are always in items, even when they cover the canvas.
    layers = [s for s in backdrops if s.get("required") or s.get("role") == "content"
              or (s.get("role") not in {"background", "decorative"}
                  and not (s["x"] <= 0 and s["y"] <= 0 and s["x"]+s["w"] >= page.width
                           and s["y"]+s["h"] >= page.height))]
    # Do not reserve the original header/footer space a second time.
    boxes = [(s["x"], s["y"], s["w"], s["h"]) for s in items]
    boxes.extend((g.x, g.y, g.w, g.h) for g in page.grids)
    boxes.extend((s["x"], s["y"], s["w"], s["h"]) for s in layers)
    if not boxes:
        return replace(page, elements=(), heading=(), lead=None), (), (left, top, right, end)
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    dx = max(x+w for x, y, w, h in boxes) - x0
    dy = max(y+h for x, y, w, h in boxes) - y0
    sx, sy = min(1., (right-left)/max(dx, 1)), min(1., (end-top)/max(dy, 1))
    x0 = left + (right-left-dx*sx)/2 - x0*sx
    y0 = top + (end-top-dy*sy)/2 - y0*sy

    def project(s):
        value = dict(s, x=x0+s["x"]*sx, y=y0+s["y"]*sy, w=s["w"]*sx, h=s["h"]*sy)
        if s.get("overlays"):
            value["overlays"] = [project(v) for v in s["overlays"]]
        return value

    grids = tuple(replace(g, x=x0+g.x*sx, y=y0+g.y*sy, w=g.w*sx, h=g.h*sy)
                  for g in page.grids)
    body = replace(page, heading=(), lead=None, grids=grids, elements=tuple(map(project, items)))
    return body, tuple(map(project, layers)), (left, top, right, end)


class BodyCanvas(_Canvas):
    """Use the registered font bytes for fitting, including native table and chart labels."""

    def __init__(self, page, binding, region):
        super().__init__(page.width, page.height)
        self.family = binding.body_font
        self.manifest = binding.frame.font_manifest
        self.region = region
        self.widths = {}
        self.fits = []

    def face(self, bold):
        asset = matched_font_asset(self.manifest, self.family, "700" if bold else "400")
        if asset is None:
            raise LayoutError("Registered body font unavailable")
        return asset

    def advance(self, value, px, bold):
        key = (value, px, bold)
        if key not in self.widths:
            self.widths[key] = measure_text(self.face(bold), value, px)[0] * 1.05
        return self.widths[key]

    def wrap(self, value, px, bold, width, limit):
        result = []
        for line in value.split("\n"):
            while self.advance(line, px, bold) > width:
                if len(result) + 1 >= limit:
                    return None
                chunks = regex.findall(r"\X", line)
                lo, hi = 0, len(chunks)
                while hi - lo > 1:
                    mid = (lo + hi) // 2
                    if self.advance("".join(chunks[:mid]), px, bold) <= width:
                        lo = mid
                    else:
                        hi = mid
                if not lo:
                    return None
                cut = "".join(chunks[:lo])
                space = cut.rfind(" ") + 1
                if space > len(cut) // 2:
                    cut = cut[:space]
                result.append(cut)
                line = line[len(cut):]
            result.append(line)
        return result if len(result) <= limit else None

    def text(self, s, x, y, w, h, size, color, bold=True, anchor="start", lines=1, minimum=16):
        if not s:
            return
        left, top, right, end = self.region
        if (w <= 0 or x < left-.01 or y < top-.01 or x+w > right+.01 or y+h > end+.01):
            raise LayoutError("Text outside registered body region")
        for px in range(size, max(14, minimum)-1, -1):
            pitch = 1.32 * px
            chunks = self.wrap(s, px, bold, w, min(lines, int(h/pitch)))
            if chunks:
                break
        else:
            raise _NoRoom("Registered body text cannot fit")
        if px < size:
            self.fits.append({"requested_px": size, "rendered_px": px})
        self.min_size = min(self.min_size, px)
        tx = x + {"start": 0, "middle": w/2, "end": w}[anchor]
        ty = y + (h - len(chunks)*pitch)/2 + px
        weight = self.face(bold).weight
        for chunk in chunks:
            self.parts.append(f'<text x="{tx:.2f}" y="{ty:.2f}" font-family="{escape(self.family)}" '
                              f'font-size="{px}" font-weight="{weight}" fill="{color}" '
                              f'text-anchor="{anchor}">{escape(chunk)}</text>')
            ty += pitch
        return px
