"""Deterministic body layout using the extracted typefaces, panel styles and canvas."""
from __future__ import annotations

from base64 import b64decode
from io import BytesIO
from math import ceil, isfinite
from xml.etree.ElementTree import SubElement

from PIL import Image

from .assets import _approved_image
from .typeset import render_text
from .vector_graphics import svg_number as _number

_NO_CROP = object()


def _crop_geometry(uri, box, crop):
    if not (isinstance(crop, list) and len(crop) == 2
            and all(type(v) in (int, float) and 0 <= v <= 1 for v in crop)):
        raise ValueError("svg_transfer_image_crop")
    # The bytes were verified by _approved_image. Use display dimensions
    # without transposing, resampling or replacing the embedded image.
    with Image.open(BytesIO(b64decode(uri.partition(",")[2])), formats=["PNG", "JPEG"]) as photo:
        iw, ih = photo.size
        if photo.getexif().get(274) in (5, 6, 7, 8):
            iw, ih = ih, iw
    x, y, w, h = box
    scale = max(w / iw, h / ih)
    sw, sh = iw * scale, ih * scale
    dx = max(0, min(sw - w, crop[0] * sw - w / 2))
    dy = max(0, min(sh - h, crop[1] * sh - h / 2))
    return x - dx, y - dy, sw, sh


class Painter:
    def __init__(self, frame, root, style):
        self.root = root
        self.box = frame["body_box"]
        self.colors = style["colors"]
        self.fonts = style["fonts"]
        self.bounds = dict(frame["bounds"])
        self.bindings = dict(frame["bindings"])
        self.canvas = tuple(map(float, root.get("viewBox").split()))
        self.layer = SubElement(root, "g", {"data-layer": "content"})

    def _check(self, box):
        x, y, w, h = box
        l, t, width, height = self.box if self.box is not None else self.canvas
        if (not all(map(isfinite, box)) or min(w, h) < 0 or x < l-.01 or y < t-.01
                or x+w > l+width+.01 or y+h > t+height+.01):
            raise ValueError("svg_transfer_outside_body")

    def rect(self, x, y, w, h, fill, *, radius=0, stroke=None, sw=1):
        self._check((x, y, w, h))
        el = SubElement(self.layer, "rect", x=_number(x), y=_number(y), width=_number(w),
                        height=_number(h), fill=fill)
        if radius:
            el.set("rx", _number(radius))
        if stroke:
            el.set("stroke", stroke)
            el.set("stroke-width", _number(sw))

    def line(self, x1, y1, x2, y2, color, *, sw=1):
        self._check((min(x1, x2), min(y1, y2), abs(x2-x1), abs(y2-y1)))
        SubElement(self.layer, "line", {"stroke-width": _number(sw)}, x1=_number(x1),
                   y1=_number(y1), x2=_number(x2), y2=_number(y2), stroke=color)

    def circle(self, cx, cy, r, fill):
        self._check((cx-r, cy-r, 2*r, 2*r))
        SubElement(self.layer, "circle", cx=_number(cx), cy=_number(cy), r=_number(r), fill=fill)

    def text(self, key, value, box, size, *, color=None, weight=400, align="left", anchor="middle"):
        self._check(box)
        if not isinstance(value, str) or not value.strip() or len(value) > 4096 or key in self.bindings.values():
            raise ValueError("svg_transfer_invalid_field")
        slot = f"slot-body-{len(self.bindings)}"
        node = SubElement(self.layer, "text", id=slot)
        font = self.fonts["heading" if weight >= 600 else "paragraph"]
        style = {"font_family": font["font_family"], "font_size": size,
                 "font_weight": font["font_weight"], "text_color": color or self.colors["text"]}
        typography = {"anchor": anchor, "wrap": True,
                      "paragraphs": [{"align": align, "line_spacing": 1.14}]}
        render_text(node, value, {"local_box": box, "kind": "text", "style": style, "typography": typography})
        self.bounds[slot] = list(box)
        self.bindings[slot] = key

    def image(self, uri, box, *, crop=_NO_CROP):
        self._check(box)
        if not isinstance(uri, str):
            raise ValueError("svg_transfer_invalid_image")
        uri = _approved_image(uri)
        x, y, w, h = box
        parent = self.layer
        if crop is not _NO_CROP:
            geometry = _crop_geometry(uri, box, crop)
            if any(el.get("id") == "transfer-photo-clip" for el in self.root.iter()):
                raise ValueError("svg_transfer_duplicate_id")
            clip = SubElement(SubElement(parent, "defs"), "clipPath",
                              id="transfer-photo-clip", clipPathUnits="userSpaceOnUse")
            SubElement(clip, "rect", x=_number(x), y=_number(y), width=_number(w), height=_number(h))
            parent = SubElement(parent, "g", {"clip-path": "url(#transfer-photo-clip)"})
            x, y, w, h = geometry
        SubElement(parent, "image", id="content-image", x=_number(x), y=_number(y),
                   width=_number(w), height=_number(h), href=uri,
                   preserveAspectRatio="xMidYMid meet" if crop is _NO_CROP else "xMidYMid slice")


def _heading(p, box, index, title, size):
    x, y, w, h = box
    c = p.colors
    pad = h*.32
    p.rect(x, y, w, h, c["section"], radius=h*.10)
    p.rect(x, y+h*.55, w, h*.45, c["section"])
    p.text(f"ordinal.{index}", f"{index+1:02d}", [x+pad, y, h*.77, h], size*.92,
           color=c["highlight"], weight=800)
    p.text(f"items.{index}.title", title, [x+pad+h*.83, y, w-2*pad-h*.83, h],
           size, weight=800, color=c["paper"])


def draw_cards(p, items):
    """Use columns for comparisons, and a metric column per row for denser sets."""
    x, y, width, height = p.box
    c = p.colors
    u = min(width / 1180, height / 570)
    gap = 18*u
    count = len(items)
    if count not in range(2, 7):
        raise ValueError("svg_transfer_card_count")
    columns = count if count <= 3 else ceil(count/2)
    rows = ceil(count/columns)
    h = (height-gap*(rows-1))/rows
    for i, item in enumerate(items):
        row, col = divmod(i, columns)
        n = min(columns, count-row*columns)
        w = (width-(n-1)*gap)/n
        l, t = x+col*(w+gap), y+row*(h+gap)
        key = f"items.{i}."
        p.rect(l, t, w, h, c["paper"], radius=6*u, stroke=c["line"], sw=1.4*u)
        bar = (62 if rows == 1 else 50)*u
        _heading(p, [l, t, w, bar], i, item["title"], (24 if n == 2 else 21)*u)
        pad = 23*u
        bottom = t+h
        if rows == 1:
            p.rect(l+pad, t+bar+pad, w-2*pad, h*.26, c["soft"], radius=6*u)
            p.text(key+"metric", item["metric"], [l+pad*1.5, t+bar+pad, w-3*pad, h*.26],
                   (54 if n == 2 else 44)*u, color=c["section"], weight=800, align="center")
            p.line(l+w/2-26*u, t+h*.445, l+w/2+26*u, t+h*.445, c["accent"], sw=5*u)
            p.text(key+"body", item["body"], [l+pad, t+h*.49, w-2*pad, h*.34],
                   (25 if n == 2 else 22)*u)
            p.line(l+pad, bottom-h*.15, l+w-pad, bottom-h*.15, c["line"])
            p.text(key+"detail", item["detail"], [l+pad, bottom-h*.14, w-2*pad, h*.13],
                   18*u, weight=700, color=c["section"])
        else:
            # A stable two-column grid for four cards. Narrower cards stack the labels.
            if n == 2:
                p.rect(l+pad*.75, t+bar+pad*.75, w*.30, h-bar-1.5*pad, c["soft"], radius=5*u)
                p.text(key+"metric", item["metric"], [l+pad, t+bar+pad, w*.30-pad*.5, h-bar-2*pad],
                       27*u, weight=800, color=c["section"], align="center")
                tx = l+w*.30+pad*1.55
                p.text(key+"body", item["body"], [tx, t+bar+10*u, l+w-tx-pad, h-bar-80*u], 20*u)
                p.line(tx, bottom-64*u, l+w-pad, bottom-64*u, c["line"])
                p.text(key+"detail", item["detail"], [tx, bottom-60*u, l+w-tx-pad, 52*u],
                       16*u, color=c["section"], weight=700)
            else:
                p.text(key+"metric", item["metric"], [l+pad,t+bar,w-2*pad,56*u],
                       24*u, weight=800, color=c["section"])
                p.text(key+"body", item["body"], [l+pad,t+bar+56*u,w-2*pad,h-bar-110*u], 17*u)
                p.text(key+"detail", item["detail"], [l+pad,bottom-53*u,w-2*pad,48*u],
                       15*u, color=c["section"], weight=700)


def draw_flow(p, items):
    x, y, width, height = p.box
    c = p.colors
    count = len(items)
    if count not in range(2, 6):
        raise ValueError("svg_transfer_flow_count")
    u = min(width / 1180, height / 570)
    gap = 15*u
    w = (width-gap*(count-1))/count
    rail = y+height*.18
    p.line(x+w/2, rail, x+width-w/2, rail, c["section"], sw=3*u)
    for i, item in enumerate(items):
        key = f"items.{i}."
        l = x+i*(w+gap)
        mid = l+w/2
        p.text(key+"metric", item["metric"], [l,y,w,height*.13], 31*u, align="center",
               weight=800, color=c["ink"])
        p.circle(mid, rail, 13*u, c["section"])
        p.circle(mid, rail, 7*u, c["accent"])
        top = y+height*.26
        p.rect(l, top, w, height*.74, c["paper"], radius=6*u, stroke=c["line"])
        _heading(p, [l,top,w,58*u], i, item["title"], 19*u)
        p.text(key+"body", item["body"], [l+18*u,top+70*u,w-36*u,height*.60-86*u], 21*u)
        p.rect(l+10*u, y+height*.85, w-20*u, height*.13, c["soft"], radius=5*u)
        p.text(key+"detail", item["detail"], [l+17*u,y+height*.85,w-34*u,height*.13],
               17*u, weight=700, color=c["section"], align="center")


def draw_image(p, page, image):
    x, y, width, height = p.box
    u = min(width / 1180, height / 570)
    w = width*.59
    c = p.colors
    p.rect(x, y, w, height, c["paper"], stroke=c["line"], radius=7*u)
    p.image(image, [x+10*u, y+10*u, w-20*u, height-90*u], crop=page.get("crop", _NO_CROP))
    p.text("caption", page["caption"], [x+20*u, y+height-78*u, w-40*u, 72*u],
           17*u, color=c["section"], align="center")
    if len(page["items"]) not in range(1, 5):
        raise ValueError("svg_transfer_image_count")
    gap = 16*u
    h = (height+gap)/len(page["items"])-gap
    for i, item in enumerate(page["items"]):
        box = [x+w+gap, y+i*(h+gap), width-w-gap, 46*u]
        l, t, a, b = box
        p.rect(l, t, a, h, c["soft"], radius=5*u)
        _heading(p, box, i, item["title"], 20*u)
        p.text(f"items.{i}.body", item["body"], [l+18*u,t+b+6*u,a-36*u,h-b-12*u], 19*u)
