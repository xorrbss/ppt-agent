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
from .source_theme import EDITORIAL_LAYOUTS, GUIDED_LAYOUT, MEASURED_TABLE_LAYOUTS, PACKAGED_LAYOUTS
from .table_layout import row_floor
from .registered_bands import reserve_bands
from .registered_opening import cover_column_items
from .registered_fields import fields as _fields, source_fields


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


def _cover_background(binding):
    """A registered background must actually paint the available body region."""
    region = binding.body_region
    for element in binding.frame.elements:
        if element.layer != "background" or element.kind not in {"rect", "image"}:
            continue
        box = element.bounds
        if (box.x > region.x + .5 or box.y > region.y + .5
                or box.x + box.width < region.x + region.width - .5
                or box.y + box.height < region.y + region.height - .5):
            continue
        node = ET.fromstring(element.svg)
        if not regex.fullmatch(r"1(?:\.0+)?|100%", node.get("opacity", "1")):
            continue
        if (element.kind == "rect" and regex.fullmatch(r"1(?:\.0+)?|100%", node.get("fill-opacity", "1"))
                and regex.fullmatch(r"#[0-9a-fA-F]{6}", node.get("fill", ""))):
            return True
        if element.kind == "image" and any(
                n.tag.rsplit("}", 1)[-1] == "image" and n.get("href", "").startswith("data:image/")
                for n in node.iter()):
            return True
    return False


def _inherited_photo(page, layer):
    """Recognize only ungrouped master/layout photographs with decorative evidence."""
    # The reader gives slide pictures and direct background fills different IDs.
    # Do not infer inheritance from coverage or a background role alone.
    owner = regex.fullmatch(rf"p{page.number}-(layout|master)-[0-9]+-[0-9]+", layer.get("id", ""))
    if (not owner or layer.get("kind") != "image" or layer.get("mime") != "image/jpeg"
            or layer.get("primitive") not in (None, "rect")):
        return False

    def plain(item):
        return (not item.get("required") and item.get("role") in (None, "background", "decorative")
                and not any(item.get(k) for k in ("group_id", "text", "geometry", "connector")))

    def full_bleed(item):
        # Permit a small registration offset and bleed, never a partial panel.
        tolerance = min(page.width, page.height) * .01
        return all(-extent * .1 <= start <= tolerance
                   and extent-tolerance <= start+length <= extent * 1.1
                   for start, length, extent in ((item["x"], item["w"], page.width),
                                                 (item["y"], item["h"], page.height)))

    if not plain(layer) or not full_bleed(layer):
        return False
    decorative = layer.get("role") in {"background", "decorative"}
    for fill in layer.get("overlays", ()):
        if (fill.get("kind") != "overlay" or not plain(fill)
                or not regex.fullmatch(rf"p{page.number}-{owner[1]}-[0-9]+-[0-9]+", fill.get("id", ""))):
            return False
        # Unlabelled pictures need a full-page contrast scrim as independent
        # evidence. Plain pictures, logos and isolated fills remain artwork.
        if full_bleed(fill) and len({rgba[3] for _, rgba in fill.get("stops", ())}) > 1:
            decorative = True
    return decorative


def project_body(page, binding, backdrops, canvas, palette, *, inherited=(), opening=False):
    """Reserve measured bands, then project every remaining object into their inner rectangle."""
    page = infer_heading(page)
    fields = _fields(page)
    running = []
    others = []
    for item in inherited:
        if item["kind"] == "unsupported_field":
            raise LayoutError("Inherited live field requires an explicit source binding")
        if item["kind"] == "folio":
            others.append(dict(item, kind="text", role="footer", text=str(page.number)))
        elif item["y"] + item["h"] / 2 < page.height * .15:
            running.append(item)
        elif item["y"] + item["h"] / 2 > page.height * .85:
            others.append(dict(item, kind="text", role="footer"))
        else:
            others.append(dict(item, kind="text"))
    if others:
        page = replace(page, elements=(*others, *page.elements))
    omitted = _footer_ids(page, binding)
    omitted.update(s["id"] for key, items in fields.items() if key in binding.bound_fields for s in items)
    cover = opening and getattr(canvas, "editorial", False) and binding.frame.role == "cover"
    subtitles = ()
    if cover:
        # Keep ambiguous layers, including full-canvas images with no proof
        # of decorative inheritance. Never filter slide or inline pictures.
        replace_photo = _cover_background(binding)
        layers = [s for s in backdrops if not (replace_photo and _inherited_photo(page, s))]
        if (not layers and not page.grids and "title" in binding.bound_fields
                and cover_column_items(page.elements)):
            # Reserve running and footer occurrences normally. Rejoin only
            # unbound cover context to the body for measured display type.
            subtitles = tuple(s for s in fields.get("subtitle", ()) if s["id"] not in omitted)
            omitted.update(s["id"] for s in subtitles)
    else:
        layers = [s for s in backdrops if s.get("required") or s.get("role") == "content"
                  or (s.get("role") not in {"background", "decorative"}
                      and not (s["x"] <= 0 and s["y"] <= 0 and s["x"]+s["w"] >= page.width
                               and s["y"]+s["h"] >= page.height))]
    # Source table pitch and the registered area's measured capacity are
    # independent. Keep multi-panel and already spacious pages unchanged.
    canvas.dense_table = False
    if (binding.origin.body_layout in MEASURED_TABLE_LAYOUTS
            and not opening and len(page.grids) == 1):
        grid = page.grids[0]
        demand = len(grid.rows) * row_floor(16)
        canvas.dense_table = (grid.w >= .7 * page.width and grid.h < demand
                              and demand >= .5 * (canvas.region[3] - canvas.region[1]))
    items, region, pictures = reserve_bands(canvas, page, fields, omitted, palette,
                                            running=running, compact=canvas.dense_table, opening=opening)
    if subtitles:
        items = (*subtitles, *items)
        canvas.cover_subtitles = frozenset(s["id"] for s in subtitles)
    left, top, right, end = region
    canvas.region = region

    # Only foreground objects and required source layers determine diagram extents.
    # An inherited illustration may extend beyond those bounds; keep its pixels
    # inside the usable area without making the diagram pay for those margins.
    boxes = [(s["x"], s["y"], s["w"], s["h"]) for s in items]
    boxes.extend((g.x, g.y, g.w, g.h) for g in page.grids)
    boxes.extend((s["x"], s["y"], s["w"], s["h"]) for s in layers
                 if s.get("required") or s.get("role") == "content")
    if not boxes:
        boxes.append((0, 0, page.width, page.height))
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1 = max(x+w for x, y, w, h in boxes)
    y1 = max(y+h for x, y, w, h in boxes)

    def transform(x, y, far_x, far_y):
        dx, dy = far_x-x, far_y-y
        sx = min(1.35, (right-left)/max(dx, 1))
        sy = min(1.35, (end-top)/max(dy, 1))
        return left + (right-left-dx*sx)/2 - x*sx, top + (end-top-dy*sy)/2 - y*sy, sx, sy

    def project(s, mapping):
        x, y, sx, sy = mapping
        value = dict(s, x=x+s["x"]*sx, y=y+s["y"]*sy, w=s["w"]*sx, h=s["h"]*sy)
        if s.get("overlays"):
            value["overlays"] = [project(v, mapping) for v in s["overlays"]]
        return value

    mapping = transform(x0, y0, x1, y1)
    x, y, sx, sy = mapping
    grids = tuple(replace(g, x=x+g.x*sx, y=y+g.y*sy, w=g.w*sx, h=g.h*sy)
                  for g in page.grids)
    body = replace(page, heading=(), lead=None, grids=grids,
                   elements=tuple(project(s, mapping) for s in items))
    projected = []
    for layer in layers:
        if (opening and not layer.get("required") and layer.get("role") != "content"
                and layer["w"] >= .9 * page.width and layer["h"] >= .9 * page.height):
            # Outlying source text boxes must not shrink a slide-wide background.
            # Apply the same transform to the picture and its attached fills.
            sx, sy = (right-left) / layer["w"], (end-top) / layer["h"]
            projected.append(project(layer, (left-layer["x"]*sx, top-layer["y"]*sy, sx, sy)))
            continue
        limits = transform(min(x0, layer["x"]), min(y0, layer["y"]),
                           max(x1, layer["x"]+layer["w"]), max(y1, layer["y"]+layer["h"]))
        projected.append(project(layer, limits))
    return body, projected, region, pictures


class BodyCanvas(_Canvas):
    """Use the registered font bytes for fitting, including native table and chart labels."""

    def __init__(self, page, binding, region):
        super().__init__(page.width, page.height)
        self.family = binding.body_font
        self.manifest = binding.frame.font_manifest
        self.body_font_manifest = getattr(binding.origin, "body_font_manifest", None)
        self.balance_tail = binding.origin.body_layout in PACKAGED_LAYOUTS
        self.editorial = binding.origin.body_layout in EDITORIAL_LAYOUTS
        self.paired_ratios = binding.origin.body_layout in ("adaptive-v7", GUIDED_LAYOUT)
        self.guide = None
        policy = getattr(binding.origin, "emphasis_policy", None)
        self.word_emphasis = policy in ("word-emphasis/v1", "body-hierarchy/v1")
        self.section_hierarchy = policy == "body-hierarchy/v1" and binding.frame.role == "body"
        if (binding.origin.body_layout == GUIDED_LAYOUT and binding.frame.role == "body"
                and binding.source_role != "section"):
            from .body_guidance import source_size
            matches = [g for g in binding.origin.guides if g.frame_id == binding.frame.frame_id]
            if len(matches) != 1:
                raise LayoutError("Registered body guidance is not bound to this frame")
            self.guide = matches[0]
            self.source_body_size = source_size(page)
        self.cover_subtitles = frozenset()
        self.region = region
        self.widths = {}
        self._faces = {}
        self.fits = []

    def face(self, bold):
        if bold in self._faces:
            return self._faces[bold]
        asset = matched_font_asset(self.manifest, self.family, "700" if bold else "400")
        if asset is None:
            raise LayoutError("Registered body font unavailable")
        self._faces[bold] = asset
        return asset

    def advance(self, value, px, bold):
        key = (value, px, bold)
        if key not in self.widths:
            asset = self.face(bold)
            if self.body_font_manifest is None:
                width = measure_text(asset, value, px)[0]
            else:
                from services.svg_templates.glyph_fallback import measure_body_text

                width = measure_body_text(asset, value, px, self.manifest, self.body_font_manifest)
            self.widths[key] = width * 1.05
        return self.widths[key]

    def wrap(self, value, px, bold, width, limit, *, balance=False):
        result = []
        for line in value.split("\n"):
            first = len(result)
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
                # Keep balanced qualifiers, unit labels and closing punctuation
                # with their preceding words. Work on grapheme boundaries.
                stops = [i for i in range(1, lo + 1) if chunks[i-1].isspace()]
                cut_at = stops[-1] if stops and stops[-1] > lo // 2 else lo
                paired = [i for i in range(1, cut_at) if chunks[i] in "([（［"
                          and self.advance("".join(chunks[i:]), px, bold) <= width]
                if paired:
                    cut_at = paired[-1]
                while cut_at > 1 and (chunks[cut_at] in ")]）］,.;:!?·、。%"
                                      or chunks[cut_at-1] in "([（［"):
                    cut_at -= 1
                cut = "".join(chunks[:cut_at])
                result.append(cut)
                line = line[len(cut):]
            result.append(line)
            if balance and len(result) - first > 1:
                self._balance_tail(result, px, bold, width)
        return result if len(result) <= limit else None

    def _balance_tail(self, chunks, px, bold, width):
        """Move a soft break earlier without changing the fitted height or the source."""
        head, tail = chunks[-2:]
        if self.section_hierarchy and regex.match(r"[A-Za-z0-9]", tail):
            # A soft break inside a product identifier may leave a single
            # glyph on the following line. Preserve it as a unit if it fits.
            suffix = regex.search(r"[A-Za-z0-9]+$", head)
            if suffix and head[:suffix.start()].strip():
                whole = suffix.group() + tail
                if self.advance(whole, px, bold) <= width:
                    chunks[-2:] = head[:suffix.start()], whole
                    return
        if " " not in head.rstrip() or not tail.strip():
            return
        first = self.advance(head, px, bold)
        last = self.advance(tail, px, bold)
        if last >= first * .65:
            return

        # Only split after complete whitespace runs, outside bracketed qualifiers.
        cuts = []
        depth = 0
        start = len(head) - len(head.lstrip())
        for match in regex.finditer(r"\X", head):
            token, end = match.group(), match.end()
            if token in "([（［":
                depth += 1
            elif token in ")]）］":
                depth = max(0, depth - 1)
            elif (not depth and token == " " and start < end < len(head)
                  and not head[end].isspace() and head[end] not in ")]）］,.;:!?·、。%"):
                cuts.append(end)

        # Probe the two sides of the measured midpoint, not every word in a long lead.
        whole = head + tail
        gap = first - last
        lo, hi = 0, len(cuts)
        while lo < hi:
            mid = (lo + hi) // 2
            cut = cuts[mid]
            left = self.advance(whole[:cut], px, bold)
            right = self.advance(whole[cut:], px, bold)
            if max(left, right) <= width and abs(left - right) < gap:
                chunks[-2:] = whole[:cut], whole[cut:]
                gap = abs(left - right)
            if left < right:
                lo = mid + 1
            else:
                hi = mid

    def text(self, s, x, y, w, h, size, color, bold=True, anchor="start", lines=1, minimum=16):
        if not s:
            return
        left, top, right, end = self.region
        if (w <= 0 or x < left-.01 or y < top-.01 or x+w > right+.01 or y+h > end+.01):
            raise LayoutError("Text outside registered body region")
        for px in range(size, max(14, minimum)-1, -1):
            pitch = 1.32 * px
            chunks = self.wrap(s, px, bold, w, min(lines, int(h/pitch)), balance=self.balance_tail)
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
