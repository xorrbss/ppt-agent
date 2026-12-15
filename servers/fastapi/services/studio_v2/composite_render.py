"""Reflow a source composition on its own canvas, using Studio typography."""
from __future__ import annotations

from xml.etree import ElementTree as ET

from services.generation_core.drivers.svg.native_declarations import (
    bind_native_declarations,
    extract_native_declarations,
)
from utils.svg_validation import validate_svg

from .art_direction import FEATURES
from .composition import Composition, LayoutError
from .source_artwork import paint_backdrops
from .composite_flow import paint_diagram
from .composite_images import encode_slide
from .composite_objects import Palette, _color, _picture, _plain, paint_ring, paint_table
from .composite_layout import arrange, body_bounds, infer_heading
from .editorial import paint_editorial
from .design import _Canvas, _NoRoom, _width, _wrap
from .source_theme import PACKAGED_LAYOUTS, SHARED_SECTION_LAYOUTS


def _inside(s, box):
    return (box.x - 1 <= s["x"] and s["x"] + s["w"] <= box.x + box.w + 1
            and box.y - 1 <= s["y"] and s["y"] + s["h"] <= box.y + box.h + 1)


def _lead_lines(value, size, available):
    """Keep the designed line breaks in both SVG and editable PowerPoint text."""
    # Office sometimes substitutes wider glyphs in a mixed-script sentence.
    # Reserve that space before choosing the row height or the body origin.
    safe = available * .86
    lines = _wrap(value, size, True, safe, 6)
    if not lines:
        raise LayoutError("Governing statement exceeds the header area")
    if len(lines) > 1 and "\n" not in value:
        # Find the narrowest common measure that preserves the line count.
        lo, hi = safe / len(lines), safe
        for _ in range(7):
            probe = (lo + hi) / 2
            candidate = _wrap(value, size, True, probe, len(lines))
            if candidate:
                lines, hi = candidate, probe
            else:
                lo = probe
    return "\n".join(lines), 12 + len(lines) * size * 1.32


def _draw_header(c, page, p, brand, headline, focus, design):
    w, h = page.width, page.height
    margin = w * .035
    title = max(page.heading, key=lambda s: (s["w"], s["y"]))
    source = _plain(title["text"])
    subtitle = "   ".join(_plain(s["text"]) for s in page.heading if s is not title)
    if headline and headline != source:
        subtitle = "   ".join(filter(None, (subtitle, source)))
    # Template pins take precedence over an inferred headline treatment.
    variant = design.get("variant", "template")
    preserve = variant == "preserve"
    editorial = variant == "editorial"
    light = design.get("light_header", preserve)
    evidence = design.get("emphasis") == "evidence" or design.get("role") == "data"
    compact = design.get("density") == "compact"
    usable = w * (.785 if editorial or preserve else .74)
    # Budget the original heading separately when the director adds a headline.
    sub_lines = _wrap(subtitle, 16, True, usable, 5) if subtitle else []
    sub_h = 22 * len(sub_lines) if sub_lines is not None else 110
    main = headline or source
    main_h = 50 if _width(main, 27, True) <= usable and "\n" not in main else 72
    bar = max(h * .093, sub_h + main_h + 12)
    if light:
        # Reserve the same body origin for light, rule-led template headers.
        c.rect(margin, bar - 3, w - 2 * margin, 3, p.navy)
        c.rect(margin, bar - 3, w * .115, 3, p.accent)
        title_color, sub_color = p.navy, p.strong
    elif editorial and "light_header" not in design:
        c.rect(0, 0, w, bar, p.navy)
        cut = w * .87
        c.parts.append(f'<path d="M {cut} 0 L {w} 0 L {w} {bar} L {cut-bar*.5} {bar} Z" fill="{p.blue}"/>')
        c.rect(margin, bar - 4, w * (.13 if evidence else .075), 4, p.accent)
        title_color, sub_color = "#FFFFFF", p.tint
    else:
        c.rect(0, 0, w, bar, p.navy)
        c.parts.append(f'<path d="M {w*.86} 0 L {w} 0 L {w} {bar} L {w*.79} {bar} Z" fill="{p.blue}"/>')
        title_color = "#FFFFFF"
        sub_color = p.accent if any(s["id"] == focus for s in page.heading) else p.tint
    if subtitle:
        c.text(subtitle, margin, 6, usable, sub_h, 16, sub_color, lines=5, minimum=14)
    title_size = max(28, min(40, round(title.get("font_px", 34)))) if preserve else 36
    c.text(main, margin, 6 + sub_h, usable, bar - sub_h - 12, design.get("title_size", title_size),
           title_color, lines=2, minimum=17)
    label = brand or f"{page.number:02d}"
    c.text(label, w * .84, 0, w * .125, bar, 24, title_color, True, "end", lines=3, minimum=14)
    if page.lead:
        lead = _plain(page.lead["text"])
        y, width = bar + 10, w - 2 * margin
        lead_size = 21 if editorial else 20
        lead, required = _lead_lines(lead, lead_size, width - 36)
        height = max(h * (.061 if compact else .073), required)
        if editorial:
            # A short lead is an open quotation band, not another panel.
            if evidence:
                c.rect(margin, y, width, height, p.stripe)
            c.rect(margin, y + 4, 5, height - 8, p.accent if evidence else p.blue)
        elif not preserve:
            c.rect(margin, y, width, height, p.stripe)
            c.rect(margin, y, 5, height, p.accent if page.lead["id"] == focus else p.blue)
        else:
            c.line(margin, y + height, w - margin, y + height, p.tint, 2)
        c.text(lead, margin + 18, y + 4, width - 36, height - 8, lead_size,
               p.ink, True, "middle" if preserve else "start", lines=6, minimum=14)
        return y + height + (8 if compact else 12)
    return bar + 12


def _sparse(c, page, p, focus):
    """Give a short, single-column text slide a typographic hierarchy."""
    body = [s for s in page.elements if s.get("role") != "footer"]
    texts = sorted((s for s in body if s["kind"] == "text"), key=lambda s: s["y"])
    if (page.heading or page.grids or not 1 <= len(texts) <= 4
            or any(s["kind"] in {"chart", "image"} or s.get("connector") for s in body)
            or any(s["w"] < page.width * .4 or s.get("fill") for s in texts)
            or any(a["y"] + a["h"] > b["y"] + 1 for a, b in zip(texts, texts[1:]))):
        return set()
    x, width = page.width * .095, page.width * .81
    area = page.height * .76
    for scale in range(100, 34, -5):
        blocks = []
        for i, s in enumerate(texts):
            value = _plain(s["text"])
            emphasis = not i or s["id"] == focus or (i == 1 and len(value) < 32)
            size = max(14, round((44 if not i else 32 if emphasis else 22) * scale / 100))
            lines = _wrap(value, size, emphasis, width, int(area / (size * 1.32)))
            if not lines:
                break
            blocks.append((value, size, emphasis, len(lines) * size * 1.32 + 1, len(lines)))
        else:
            gap = page.height * .032
            height = sum(b[3] for b in blocks) + gap * (len(blocks) - 1)
            if height <= area:
                y = (page.height - height) / 2
                c.rect(0, 0, page.width, page.height, p.tint)
                c.rect(x, y - gap, width * .12, 6, p.blue)
                for i, (value, size, emphasis, h, lines) in enumerate(blocks):
                    ink = p.navy if not i else p.strong if emphasis else p.ink
                    c.text(value, x, y, width, h, size, ink, emphasis, lines=lines, minimum=14)
                    y += h + gap
                return {s["id"] for s in body}
    return set()


def _foreground(c, page, p, item, bounds, backgrounds, focus, design, *, band=None):
    x, y, w, h = bounds
    text = _plain(item["text"])
    if not text:
        return
    if band:
        from utils.color_contrast import blend, readable_ink

        kind, (bx, by, bw, bh) = band
        number = kind == "number"
        if getattr(c, "section_hierarchy", False):
            ink = (readable_ink(p.accent, "#FFFFFF", dark=p.navy) if number
                   else readable_ink(p.stripe, p.navy))
            c.text(text, bx, by, bw if number else bw - 5, bh,
                   16 if number else 20, ink, number, "middle" if number else "start",
                   lines=1, minimum=14)
            return
        ink = readable_ink(p.navy, blend("#FFFFFF", p.accent, .2) if number else "#FFFFFF")
        c.text(text, bx, by, bw if number else bw - 5, bh,
               18 if number else 19, ink, True, "middle" if number else "start",
               lines=1, minimum=14)
        return
    cx, cy = x + w / 2, y + h / 2
    boxes = [b for b in backgrounds if b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3]]
    backdrop = min(boxes, key=lambda b: b[2] * b[3]) if boxes else None
    bg = backdrop[-1] if backdrop else "#FFFFFF"
    section = w > page.width * .25 and any(
        0 <= x - bx - bw < 14 and by <= cy <= by + bh and bw < page.width * .05
        and shade in (p.navy, p.blue) for bx, by, bw, bh, shade in backgrounds)
    dark = bg in (p.navy, p.blue, p.strong)
    color = "#FFFFFF" if dark else p.strong if bg == p.highlight else p.ink
    metric = len(text) <= 7 and h >= 45 and any(ch.isdigit() for ch in text)
    selected = item["id"] == focus
    if selected:
        color = p.accent if dark else p.strong
    strong = selected or section or dark or bg == p.highlight or metric or h >= page.height * .065
    if getattr(c, "editorial", False):
        from .registered_emphasis import body_ink

        # The hierarchy of short source labels survives proportional compression.
        metric = metric or (item.get("font_px", 0) >= 20 and len(text) <= 8
                            and any(ch.isdigit() for ch in text) and h >= 25)
        strong = selected or section or metric or (dark and item.get("font_px", 0) >= 14) or (
            item.get("bold") or item.get("font_px", 0) >= 16)
        if getattr(c, "guide", None) and not (selected or section or metric or dark or item.get("bold")):
            # Preserve the contrast of the existing section bands. A longer
            # label in the same band must not become lighter than its peers.
            relative = (item.get("font_px") or 0) / (c.source_body_size or 16)
            threshold = c.guide.scale or (1.25 if c.guide.regular_body else 1.15)
            strong = relative >= threshold
        color = body_ink(item, bg, p, dark=dark, metric=metric, selected=selected)
    if y > page.height * .86 and w > page.width * .6 and not dark and design.get("registered_binding") is None:
        c.rect(x, y, w, h, p.navy)
        color, strong = "#FFFFFF", True
    anchor = "start" if section or (w > page.width * .39 and len(text) <= 36 and not dark and y < page.height * .86) else "middle"
    if w < 6 or h < 18.48:
        raise LayoutError("Text slot smaller than readable size")
    lines = max(1, int(h / 18.48))
    px = 30 if metric else 20 if section else 18 if strong else 16
    binding = design.get("registered_binding")
    if (binding and binding.origin.body_layout in PACKAGED_LAYOUTS
            and not (section or selected or dark or metric or bg == p.highlight)
            and page.width * .16 < w < page.width * .45 and h >= 3 * 18.48
            and len(text) >= 48):
        # Long narrow copy needs a stable reading edge. Reserve the heavy
        # face for column headings and metrics, including on illustrated pages.
        anchor, strong, px = "start", False, 17
    if design.get("variant") == "preserve":
        px = max(14, min(64, round(item.get("font_px", px))))
        strong = item.get("bold", strong)
    elif design.get("variant") == "editorial":
        if metric and design.get("emphasis") == "evidence":
            px = 36
        elif section or selected:
            px = max(px, 21)
        elif design.get("density") == "airy" and not dark:
            px = max(px, 18)
    advance = getattr(c, "advance", _width)
    wrap = getattr(c, "wrap", _wrap)
    if "\n" not in text and len(text) <= 14 and advance(text, 14, strong) <= w - 4:
        lines = 1
    inset = 2
    if dark and backdrop and anchor == "middle" and w >= 64 and "\n" not in text:
        # Keep side bearings inside the actual fill after icon separation.
        left = max(x, backdrop[0])
        right = min(x + w, backdrop[0] + backdrop[2])
        if advance(text, 14, strong) <= right - left - 12:
            x, w, inset = left, right - left, 6
            lines = 1
        elif getattr(c, "editorial", False) and right - left > 18:
            # Keep the text on its own plate after reserving the pictogram.
            # Use the available second line instead of a label touching the edge.
            inner = right - left - 8
            rows = max(1, int(h / 18.48))
            if wrap(text, 14, strong, inner, rows):
                x, w, inset = left, right - left, 4
                lines = 1 if advance(text, 14, strong) <= inner else rows
    # Preserve deliberate line breaks when a second wrap would orphan the
    # last glyph. The measured width already includes a 5% safety margin.
    parts = text.split("\n")
    if 1 < len(parts) <= lines and all(advance(t, 14, strong) <= w for t in parts):
        inset, lines = 0, len(parts)
    elif len(parts) > 1 and not wrap(text, 14, strong, w - 2 * inset, lines):
        # Multiline demand uses the entire slot, including when a source
        # line itself wraps. Only spend the optional inset if it still fits.
        inset = 0
    try:
        c.text(text, x + inset, y, w - 2 * inset, h, px, color, strong, anchor, lines=lines, minimum=14)
    except _NoRoom as exc:
        raise LayoutError(f"Insufficient text space for {item['id']}") from exc


def render_composition(page: Composition, *, palette=Palette(), brand="",
                       design: dict | None = None, backdrops=(), on_body_text=None) -> dict:
    design = design or {}
    binding = design.get("registered_binding")
    if binding is not None:
        from services.svg_templates.frame_fonts import font_validation_scope
        from .registered_body import BodyCanvas, _region, project_body

        with font_validation_scope():
            c = BodyCanvas(page, binding, _region(page, binding))
            c.adaptive_v2 = binding.origin.body_layout in PACKAGED_LAYOUTS
            try:
                opening = binding.origin.body_layout in SHARED_SECTION_LAYOUTS and design.get("role") in FEATURES
                ink = palette
                if opening:
                    from services.svg_templates.frame_composition import body_background
                    from .registered_opening import opening_palette, paint_registered_opening
                    ink = opening_palette(palette, body_background(binding.frame)["tone"] == "dark")

                body, layers, region, pictures = project_body(
                    page, binding, backdrops, c, ink, inherited=design.get("inherited_text", ()),
                    opening=opening)
                start = len(c.parts)
                placements, dark = paint_backdrops(c, layers, region=region if opening else None)
                if opening and dark is not None:
                    # A fitted image may leave gutters. Cover only the inner body,
                    # behind the picture and clear of all reserved text bands.
                    left, top, right, bottom = region
                    c.rect(left, top, right-left, bottom-top, palette.navy if dark else "#FFFFFF")
                    c.parts.insert(start, c.parts.pop())
                    ink = opening_palette(palette, dark)
                # Backdrop receipts index images by paint order.
                for image, slot in pictures:
                    _picture(c, image, slot)
                def bounds(item):
                    return item["x"], item["y"], item["w"], item["h"]

                if opening:
                    if paint_registered_opening(c, body, ink, design["role"], region,
                                                artwork=bool(placements)):
                        return _finish(c, body.number, 0, placements, registered=True)
                    palette = ink

                # Reflow only recognized matrices. Native tables, charts and
                # authored paths stay on the original geometry-preserving path.
                if binding.origin.body_layout in ("adaptive-v1", *PACKAGED_LAYOUTS) and not any(
                    s.get("geometry") for s in body.elements
                ):
                    used = paint_diagram(c, body, palette, bounds, design.get("focus"),
                                         design.get("flow", False), body_top=region[1])
                    if used:
                        if any(s["id"] not in used for s in body.elements
                               if s["kind"] not in {"shape", "line"}):
                            raise LayoutError("Unassigned registered diagram content")
                        return _finish(c, body.number, 0, placements, registered=True)
                return _paint_body(c, body, palette, design, body.elements, placements,
                                   bounds, region[1], region[3], region=region, on_body_text=on_body_text)
            except _NoRoom as exc:
                raise LayoutError("Registered body cannot fit at readable size") from exc

    headline = _plain(design.get("headline") or "")
    focus = design.get("focus")
    c = _Canvas(page.width, page.height)
    w, h = page.width, page.height
    c.rect(0, 0, w, h, "#FFFFFF")
    placements, light_ink = paint_backdrops(c, backdrops)
    if design.get("role") in FEATURES:
        from .feature_pages import paint_feature
        used = paint_feature(c, page, palette, role=design["role"], backdrop=bool(placements),
                             design={**design, "light_ink": light_ink})
        if used is not None:
            return _finish(c, page.number, 0, placements)
        raise LayoutError("Feature page could not preserve all foreground elements")
    page = infer_heading(page)
    top = _draw_header(c, page, palette, brand, headline, focus, design) if page.heading else 0
    bounds, top, end = body_bounds(page, top)
    used = None
    if design.get("variant") == "editorial" and page.heading:
        used = paint_editorial(c, page, palette, top, end, focus)
    if not used:
        used = _sparse(c, page, palette, focus)
    if not used:
        used = paint_diagram(c, page, palette, bounds, focus, design.get("flow", False), body_top=top)
    remaining = [s for s in page.elements if s["id"] not in used]
    return _paint_body(c, page, palette, design, remaining, placements, bounds, top, end,
                       number_page=bool(brand or not page.heading))


def _large_white_fill(fill, width, height, w, h):
    return fill == "#FFFFFF" and width * height >= w * h * .06


def _align_paint(items, placed, top, end, w, h):
    from .drawn_rows import align_drawn_rows
    from .panel_bounds import align_panel_bounds

    def visible(item):
        # The renderer omits large white plates. An invisible section background
        # cannot collide with the last row of a table in the preceding section.
        if (item["kind"] != "shape" or item.get("primitive") not in {"rect", "roundRect"}
                or item.get("connector") or item.get("geometry")):
            return True
        x, y, width, height = placed(item)
        return not _large_white_fill(item.get("fill"), min(w, x + width) - max(0, x),
                                     min(h, y + height) - max(top, y), w, h)

    rows = align_drawn_rows((item for item in items if visible(item)), placed)
    return align_panel_bounds(items, rows, end)



def _paint_body(c, page, palette, design, remaining, placements, bounds, top, end, *,
                number_page=False, region=None, on_body_text=None):
    w, h = page.width, page.height
    focus = design.get("focus")
    options = (dict(region=region, advance=c.advance, wrap=c.wrap,
                    adaptive=design["registered_binding"].origin.body_layout in ("adaptive-v1", *PACKAGED_LAYOUTS),
                    adaptive_v2=c.adaptive_v2, dense_table=c.dense_table,
                    whole_labels=design["registered_binding"].origin.whole_labels)
               if region else {})
    bounds, grids = arrange(page, remaining, bounds, top, end, **options)
    if (region and design["registered_binding"].origin.body_layout in ("adaptive-v3", *SHARED_SECTION_LAYOUTS)
            and not grids and not any(s["kind"] == "chart" or s.get("role") == "footer"
                                      for s in remaining)):
        bounds = _align_paint(remaining, bounds, top, end, w, h)
        if getattr(c, "section_hierarchy", False):
            from .panel_bounds import align_label_panels

            bounds = align_label_panels(remaining, bounds, top, end)
    if region and getattr(design["registered_binding"].origin, "align_inset_rules", False):
        from .drawn_rows import align_inset_rules

        bounds = align_inset_rules(remaining, bounds, grids)
    editorial = getattr(c, "editorial", False)
    hierarchy = editorial and getattr(c, "section_hierarchy", False)
    badge_parts = {} if hierarchy else None
    panels = []
    if hierarchy:
        from .registered_emphasis import rounded_surface
        from utils.color_contrast import blend
        outline = blend(palette.navy, "#FFFFFF", .16)
    backgrounds = []
    for item in remaining:
        if item["kind"] not in ("shape", "line", "text"):
            continue
        if any(_inside(item, grid) for grid in page.grids):
            continue
        x, y, width, height = bounds(item)
        if item["kind"] == "line" or item.get("connector") or min(width, height) < 1:
            if y >= top - 1 and y + height <= h:
                c.line(x, y, x + width, y + height, "#7194B8", 1.6)
            continue
        if y + height <= top or y >= h or x >= w or x + width <= 0:
            continue
        width, height = min(w, x + width) - max(0, x), min(h, y + height) - max(top, y)
        x, y = max(0, x), max(top, y)
        primitive = item.get("primitive")
        outlined = (not item.get("fill") and item.get("group_id")
                    and primitive in {"rect", "roundRect", "ellipse"})
        if not item.get("fill") and not outlined:
            continue
        fill = _color(item.get("fill"), palette)
        rounded = (hierarchy and item["kind"] == "shape" and primitive == "roundRect"
                   and not outlined and not item.get("geometry") and min(width, height) > 2)
        border = None
        if rounded and fill == "#FFFFFF":
            large = _large_white_fill(fill, width, height, w, h)
            if large and placements:
                # Retain the earlier exclusion over source artwork.
                continue
            nested = any(px <= x and py <= y and x+width <= px+pw and y+height <= py+ph
                         for px, py, pw, ph in panels)
            if large and not nested:
                panels.append((x, y, width, height))
                fill = palette.stripe
            border = outline
        elif fill == "#FFFFFF" and not outlined:
            if _large_white_fill(fill, width, height, w, h):
                continue
            fill = palette.stripe
        if (editorial and primitive in {"leftArrow", "rightArrow"} and width <= w*.09
                and height <= h*.08 and fill in (palette.stripe, palette.tint)):
            # Small connectors must remain legible on a pale panel.
            fill = palette.blue
        if primitive == "custom" and item.get("geometry"):
            from services.source_content.pptx_custom_geometry import flatten_custom_geometry
            geometry = item["geometry"]
            path = flatten_custom_geometry(geometry, x=x, y=y, width=width, height=height)
            if geometry["fill"] != "norm":
                raise LayoutError("Unsupported custom path fill")
            c.parts.append(f'<path d="{path}" fill="{fill}"/>')
            continue
        if editorial and primitive == "diamond":
            c.parts.append(f'<path d="M {x + width/2} {y} L {x + width} {y + height/2} '
                           f'L {x + width/2} {y + height} L {x} {y + height/2} Z" fill="{fill}"/>')
        elif primitive in {"rightArrow", "leftArrow", "chevron"} or (editorial and primitive == "homePlate"):
            tip = min(width * .32, height * .5)
            inset = tip if primitive == "chevron" else 0
            left, right = x, x + width
            if primitive == "leftArrow":
                left, right, tip = right, left, -tip
            c.parts.append(f'<path d="M {left} {y} L {right-tip} {y} '
                           f'L {right} {y+height/2} L {right-tip} {y+height} '
                           f'L {left} {y+height} L {left+inset} {y+height/2} Z" fill="{fill}"/>')
        elif primitive == "ellipse" or outlined:
            attr = f'fill="{fill}"' if not outlined else f'fill="none" stroke="{palette.blue}"'
            if primitive == "ellipse":
                c.parts.append(f'<ellipse cx="{x+width/2}" cy="{y+height/2}" '
                               f'rx="{width/2}" ry="{height/2}" {attr}/>')
            else:
                c.parts.append(f'<rect x="{x}" y="{y}" width="{width}" height="{height}" {attr}/>')
            if outlined:
                continue
        elif rounded:
            if fill in (palette.navy, palette.blue):
                key = (x, y, width, height, fill)
                badge_parts[key] = None if key in badge_parts else len(c.parts)
            c.parts.append(rounded_surface(x, y, width, height, fill, border=border))
        else:
            c.rect(x, y, width, height, fill)
        backgrounds.append((x, y, width, height, fill))

    bands = {}
    if editorial:
        from .registered_emphasis import section_bands

        bands = section_bands(c, palette, remaining, bounds, backgrounds, badge_parts=badge_parts)
    for s in remaining:
        if s["kind"] == "image":
            _picture(c, s, bounds(s))
        elif s["kind"] == "text":
            start = len(c.parts)
            _foreground(c, page, palette, s, bounds(s), backgrounds, focus, design,
                        band=bands.get(s["id"]))
            if on_body_text is not None:
                on_body_text(s["id"], c.parts[start:])

    for i, (grid, y, height) in enumerate(grids):
        paint_table(c, palette, grid, i, y, height, style=design.get("table_style"))
    charts = [s for s in page.elements if s["kind"] == "chart"]
    for i, s in enumerate(charts):
        x, y, width, height = bounds(s)
        paint_ring(c, palette, s, i, (x, y, width, height))

    if number_page and not any(
            s["y"] + s["h"] >= h * .96 and s["x"] <= w * .55 and s["x"] + s["w"] >= w * .45
            for s in page.elements if s["kind"] in {"text", "image"}):
        c.text(str(page.number), w * .45, h * .965, w * .10, h * .03, 14,
               palette.ink, True, "middle", minimum=14)
    return _finish(c, page.number, len(charts) + len(page.grids), placements,
                   registered=region is not None)


def _finish(c, number, expected_objects, placements, *, registered=False):
    w, h = c.width, c.height
    tree = ET.fromstring("".join(c.parts) + "</svg>")
    if registered:
        # Frame composition reserves all non-body IDs. Seal native declarations
        # with the same group IDs that survive into the final, composed tree.
        for group in tree.iter("{http://www.w3.org/2000/svg}g"):
            if group.get("data-native-chart") or group.get("data-native-table"):
                group.set("id", "body-" + group.attrib["id"])
    declarations = extract_native_declarations(tree)
    for el in tree.iter():
        el.tag = el.tag.removeprefix("{http://www.w3.org/2000/svg}")
        el.attrib.pop("data-native-chart", None)
        el.attrib.pop("data-native-table", None)
    tree.set("xmlns", "http://www.w3.org/2000/svg")
    svg, derivatives = encode_slide(tree)
    validate_svg(svg, width=w, height=h, allow_image_only=registered)
    result = {"svg_content": svg, "number": number, "minimum_px": c.min_size,
              "expected_objects": expected_objects}
    if placements:
        result["backdrop_placements"] = placements
    if derivatives:
        result["image_derivatives"] = derivatives
    if registered:
        # The caller will bind these once to the final SVG after frame composition.
        result["native_declarations"] = declarations
        if c.fits:
            result["body_font_fits"] = c.fits
    else:
        bind_native_declarations(result, svg, declarations)
    return result
