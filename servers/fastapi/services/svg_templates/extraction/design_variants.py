"""Deterministic, source-relative styling of extracted objects before asset creation."""

from __future__ import annotations

import math
import re
from colorsys import rgb_to_hsv
from collections import Counter, defaultdict
from copy import deepcopy
from statistics import median


_LEVELS = ("tidy", "enhance", "redesign")
_PROTECTED = {
    "brand", "logo", "mark", "watermark", "footer", "page_number", "slide_number",
    "number", "numeric", "data", "background", "copyright", "page_no", "folio",
    "page_mark", "brand_mark", "page_counter", "pagination", "source_number",
}
_FIXED = {"fixed", "fixed_candidate", "locked", "preserve", "immutable"}
_RECT = {"", "rect", "textBox", "text"}
_SURFACES = {"rect", "roundRect", "chevron", "homePlate"}


def _valid_box(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in box)
            and min(box[2:]) >= 0)


def _inside(a, b):
    return all(b[i] <= a[i] and a[i] + a[i+2] <= b[i] + b[i+2] for i in (0, 1))


def _intersects(a, b, margin=0):
    return all(a[i] < b[i] + b[i+2] + margin and b[i] < a[i] + a[i+2] + margin
               for i in (0, 1))


def _color(value):
    return value.upper() if isinstance(value, str) and re.fullmatch("#[0-9a-fA-F]{6}", value) else None


def _rgb(color):
    return tuple(bytes.fromhex(color[1:]))


def _contrast(a, b):
    def luminance(color):
        channels = (v / 255 for v in _rgb(color))
        linear = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels)
        return 0.05 + sum(w * v for w, v in zip((0.2126, 0.7152, 0.0722), linear))

    x, y = luminance(a), luminance(b)
    return max(x, y) / min(x, y)


def _palette(objects):
    counts = Counter()
    for obj in objects:
        if obj.get("layer") in {"background", "data"}:
            continue
        for key in ("fill", "stroke", "text_color"):
            color = _color(obj.get("style", {}).get(key))
            if color and max(_rgb(color)) - min(_rgb(color)) >= 32:
                counts[color] += 1
    return [color for color, _ in counts.most_common(8)]


def _backing(obj, earlier):
    """Find the nearest solid support. A page background is paint, never a panel role."""
    if obj.get("style", {}).get("fill") not in (None, "none"):
        return obj
    for other in reversed(earlier):
        if other["kind"] == "group" or not _intersects(obj["box"], other["box"]):
            continue
        style = other.get("style", {})
        if (other["kind"] == "shape" and other.get("geometry") in _SURFACES
                and not other.get("asset_hash") and not other.get("effects")
                and not style.get("rotation") and style.get("opacity", 1) == 1
                and _inside(obj["box"], other["box"])):
            return other
        # Unknown image, crossing object, or partially covered label.
        return None
    return {}


def _is_text(obj):
    return obj["kind"] == "text" or (obj["kind"] == "shape" and bool(obj.get("chars")))


def _fixed(record, prop):
    """Content immutability is universal here. It says nothing about paint or geometry."""
    constraints = record.get("constraints", {})
    fixed = record.get("fixed_properties") or ()
    return (record.get("role") in _PROTECTED or record.get("fixed") or record.get("locked")
            or constraints.get("fixed") or constraints.get(prop) in _FIXED
            or record.get("fixed_" + prop) or prop in fixed
            or (prop != "style" and "geometry" in fixed))


def _eligible(obj, canvas):
    if (obj["kind"] not in ("text", "shape", "group") or obj.get("layer") in _PROTECTED
            or obj.get("style", {}).get("rotation") or not _inside(obj["box"], canvas)
            or min(obj["box"][2:]) <= 0):
        return False
    if any(obj.get(k) for k in ("frame_member", "asset_hash", "issues", "flip_h", "flip_v",
                                "effects", "clipped", "canvas_clipped", "text_clipped", "crop")):
        return False
    if "corners" in obj:
        x, y, w, h = obj["box"]
        expected = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
        if len(obj["corners"]) != 4 or any(
            math.dist(actual, point) > 0.001 for actual, point in zip(obj["corners"], expected)
        ):
            return False
    if _is_text(obj):
        # Short, unidentified counters and marks cannot be distinguished from labels by hash.
        return (obj.get("chars", 0) > 3 and obj.get("style", {}).get("font_size", 0) > 0
                and obj.get("geometry", "") in _RECT | {"roundRect"})
    return True


def _permissions(page, slots, canvas):
    objects = page["objects"]
    eligible = {o["id"] for o in objects if _eligible(o, canvas)}
    result = {}
    for prop in ("style", "position", "size"):
        locked = {o["id"] for o in objects if _fixed(o, prop) or _fixed(slots.get(o["id"], {}), prop)}
        for group in page.get("groups", ()):
            if _fixed(group, prop):
                locked.update(group["object_ids"])
        # Source parents precede their children in z order. Inferred containment, in
        # contrast, is spatial evidence and must not propagate a sibling's locks.
        for obj in objects:
            if obj.get("parent_id") in locked:
                locked.add(obj["id"])
        result[prop] = eligible - locked
    return result


def _links(page):
    for obj in page["objects"]:
        if obj.get("parent_id"):
            yield {obj["parent_id"], obj["id"]}
    for record in (*page.get("groups", ()), *page.get("relations", ())):
        if record["kind"] in {
            "source_group", "parent", "container", "containment", "icon_label", "connector",
        }:
            yield set(record["object_ids"])


def _related(links, seeds):
    """Follow nested groups in either direction, independently of extraction order."""
    neighbors = defaultdict(set)
    for link in links:
        if link:
            root = next(iter(link))
            neighbors[root].update(link)
            for key in link:
                neighbors[key].add(root)
    found = set(seeds)
    todo = list(found)
    while todo:
        adjacent = neighbors[todo.pop()] - found
        todo.extend(adjacent)
        found.update(adjacent)
    return found


def _headings(texts, slots, page):
    """Use explicit roles first, then the top hierarchy and each block's leading label."""
    roles = {o["id"]: slots.get(o["id"], {}).get("role") or o.get("role") for o in texts}
    titles = {key for key, role in roles.items() if role == "title"}
    heads = {key for key, role in roles.items()
             if role in {"heading", "subtitle", "section_title", "label"}}

    def size(o):
        return o["style"]["font_size"]

    if not titles:
        top = [o for o in texts if o["box"][1] < page["height"] * 0.30 and not roles[o["id"]]]
        if top:
            first = max(top, key=lambda o: (size(o), -o["box"][1]))
            peers = any(o is not first and size(o) == size(first)
                        and abs(o["box"][1] - first["box"][1]) < first["box"][3] / 2 for o in top)
            if (not peers and size(first) >= median(map(size, texts))
                    and first["box"][2] >= page["width"] * 0.25):
                titles.add(first["id"])

    by_id = {o["id"]: o for o in texts}
    for group in page.get("groups", ()):
        if group["kind"] not in ("container", "column", "source_group", "icon_label"):
            continue
        members = [by_id[k] for k in group["object_ids"] if k in by_id]
        if len(members) >= 2:
            first = min(members, key=lambda o: o["box"][1])
            if not roles[first["id"]] and size(first) > median(map(size, members)):
                heads.add(first["id"])
    return titles, heads - titles


def _fits(obj, factor, bold):
    """Reserve a full em per character plus headroom. Never depend on renderer autofit."""
    _, _, w, h = obj["box"]
    typo = obj.get("typography", {})
    left, top, right, bottom = typo.get("insets", (0, 0, 0, 0))
    height = top + bottom
    length = 0
    for paragraph in typo.get("paragraphs") or [{"length": obj["chars"]}]:
        width = size = 0
        count = 0
        for run in paragraph.get("runs") or [dict(obj["style"], length=paragraph["length"])]:
            em = run["font_size"] * factor
            size = max(em, size)
            count += run["length"]
            width += run["length"] * (em * (1.12 if bold else 1.06) + max(0, run.get("spacing", 0)))
        if count != paragraph["length"] or width > w - left - right:
            return False
        length += count + 1
        line = paragraph.get("line_px")
        if line is not None and line < size * 1.2:
            return False
        height += (line or size * max(1.3, paragraph.get("line_spacing", 1)))
        height += paragraph.get("before", 0) + paragraph.get("after", 0)
    return length - 1 == obj["chars"] and height <= h


def _text_styles(obj):
    paragraphs = obj.get("typography", {}).get("paragraphs", ())
    return [obj["style"], *(run for para in paragraphs for run in para["runs"])]


def text_backdrops(page):
    """Use the same solid paint evidence for design and independent replay review."""
    background = page.get("background", {"kind": "solid", "color": "#FFFFFF"}) or {}
    base = _color(background.get("color")) if background.get("kind") == "solid" else None
    for i, obj in enumerate(page["objects"]):
        if not _is_text(obj):
            continue
        support = _backing(obj, page["objects"][:i])
        color = base if support == {} else None
        if support and support["style"].get("opacity", 1) == 1:
            color = _color(support["style"].get("fill"))
        yield obj["id"], color


def _mix(a, b, amount):
    return "#" + "".join(f"{round(x + (y - x) * amount):02X}" for x, y in zip(_rgb(a), _rgb(b)))


def _accent(fill, palette):
    """Preserve semantic hue families, including warning and status colors."""
    hue, saturation, _ = rgb_to_hsv(*_rgb(fill))
    if saturation < 0.12:
        return palette[0] if palette else None
    for color in palette:
        difference = abs(rgb_to_hsv(*_rgb(color))[0] - hue)
        if min(difference, 1 - difference) < 0.055:
            return color
    return fill


def _style_text(obj, rank, level, background, palette, changes, *, can_resize):
    styles = _text_styles(obj)
    colors = {_color(s.get("text_color")) for s in styles}
    if background and len(colors) == 1 and None not in colors:
        old = colors.pop()
        new = old
        if rank and level:
            accent = _accent(background if max(_rgb(old)) - min(_rgb(old)) < 32 else old, palette)
            if accent and _contrast(background, "#000000") >= 4.5:
                ink = _mix(accent, "#000000", 0.15 if level == 1 else 0.38)
                if _contrast(ink, background) >= 4.5:
                    new = ink
            elif _contrast(background, "#FFFFFF") >= 4.5 and _contrast(old, background) < 7:
                new = "#FFFFFF"
        if _contrast(new, background) < 4.5:
            target = max(("#000000", "#FFFFFF"), key=lambda c: _contrast(c, background))
            shades = (_mix(old, target, t) for t in (0.25, 0.5, 0.75, 1))
            new = next(c for c in shades if _contrast(c, background) >= 4.5)
        if old != new:
            for s in styles:
                s["text_color"] = new
            changes.add("Improved text contrast" if _contrast(old, background) < 4.5
                        else "Applied source accent to headings")

    if not rank or not can_resize:
        return
    weights = {s.get("font_weight", 400) for s in styles}
    target = (500, 600, 700)[level]
    bold = len(weights) == 1 and min(weights) < target
    factor = 1 + (0, 0.03, 0.055)[level] * rank
    if not _fits(obj, factor, bold):
        factor = 1
        if not bold or not _fits(obj, factor, bold):
            return
    for s in styles:
        if bold:
            s["font_weight"] = target
        if factor > 1:
            s["font_size"] = round(s["font_size"] * factor, 4)
    if bold:
        changes.add("Strengthened heading weight")
    if factor > 1:
        changes.add("Increased heading size within existing bounds")


def _panel_index(objects, canvas):
    """Associate labels by visible backing paint, not transitive container membership."""
    supports, panels = {}, defaultdict(list)
    for i, obj in enumerate(objects):
        if not _is_text(obj):
            continue
        backing = _backing(obj, objects[:i])
        supports[obj["id"]] = backing
        if not backing or backing is obj or backing.get("layer") == "background":
            continue
        _, y, w, h = backing["box"]
        if (w * h > canvas[2] * canvas[3] * 0.55 or y + h <= canvas[3] * 0.12
                or y >= canvas[3] * 0.92 or not _color(backing.get("style", {}).get("fill"))):
            continue
        panels[backing["id"]].append(obj)
    # An outer card with several labelled child panels may have no direct text.
    # Recognize it by its immediate painted children, without inheriting their roles.
    inner = [o["box"] for o in objects if o["id"] in panels]
    for obj in objects:
        _, y, w, h = obj["box"]
        if (obj["id"] not in panels and obj["kind"] == "shape"
                and obj.get("geometry") in ("rect", "roundRect")
                and obj.get("layer") != "background" and _color(obj.get("style", {}).get("fill"))
                and y >= canvas[3] * 0.10 and w * h < canvas[2] * canvas[3] * 0.45
                and sum(_inside(box, obj["box"]) for box in inner) >= 2):
            panels[obj["id"]] = []
    return supports, panels


def _panel_heads(panels, by_id):
    heads = set()
    for key, labels in panels.items():
        if not labels:
            continue
        _, _, w, h = by_id[key]["box"]
        first = min(labels, key=lambda obj: obj["box"][1])
        sizes = [o.get("style", {}).get("font_size", 0) for o in labels]
        weights = [o.get("style", {}).get("font_weight", 400) for o in labels]
        if (len(labels) == 1 and w >= h and first.get("chars", 0) <= 32
                or len(labels) > 1 and (first["style"].get("font_size", 0) > median(sizes)
                                        or first["style"].get("font_weight", 400) > median(weights))):
            heads.add(first["id"])
    return heads


def _surface(panel, labels, foreground, permissions, palette, unit, strong, changes):
    """Style only known backplates. Do not reverse paint under unknown or mixed content."""
    key = panel["id"]
    style = panel["style"]
    fill = _color(style["fill"])
    accent = _accent(fill, palette)
    if not accent or key not in permissions["style"] or style.get("opacity", 1) != 1:
        return
    _, _, w, h = panel["box"]
    process = panel["geometry"] in ("homePlate", "chevron")
    bar = len(labels) == 1 and w >= 1.6 * h and h <= unit * 0.14
    dark = _contrast(fill, "#FFFFFF") > _contrast(fill, "#000000")
    label_ids = {o["id"] for o in labels}
    isolated = all(o["id"] in label_ids for o in foreground)
    colors = {_color(s.get("text_color")) for o in labels for s in _text_styles(o)}
    reverse = (strong and (bar or process) and (dark or not process)
               and isolated and label_ids <= permissions["style"]
               and len(colors) == 1 and None not in colors and labels[0].get("chars", 0) <= 32)
    # Use an inverse caption treatment for clean, standalone strips. Mixed-content
    # panels keep the source light/dark polarity and their existing emphasis colors.
    if reverse:
        candidate = _mix("#FFFFFF", accent, 0.14) if dark else _mix(accent, "#000000", 0.28)
        if not dark and _contrast(candidate, "#FFFFFF") < 4.5:
            reverse = False
    if not reverse:
        amount = 0.12 if strong else 0.045
        candidate = _mix(fill, "#000000" if dark else accent, amount)
        if (not isolated or None in colors or
                any(_contrast(c, candidate) < min(4.5, _contrast(c, fill)) for c in colors)):
            candidate = fill
    if candidate != fill:
        style["fill"] = candidate
        changes.add("Reversed section bar contrast" if reverse else "Toned panel and diagram fills")
        if reverse:
            ink = _mix(accent, "#000000", 0.40) if dark else "#FFFFFF"
            if _contrast(ink, candidate) < 4.5:
                ink = "#000000"
            for label in labels:
                for run in _text_styles(label):
                    run["text_color"] = ink

    # Keep added outlines within the source's clear edge space. Never add an outline
    # over a picture, overlaid caption, or connector crossing the panel boundary.
    width = min(unit * (0.0024 if strong else 0.0012), min(w, h) * 0.05)
    inset = [panel["box"][0] + width, panel["box"][1] + width, w - 2 * width, h - 2 * width]
    clear = bool(foreground) and all(_inside(o["box"], inset) for o in foreground)
    if clear and (strong or not dark) and style.get("stroke_opacity", 1) == 1:
        stroke = _mix(accent, "#FFFFFF", 0.24 if strong else 0.66)
        if style.get("stroke_width", 0) <= width and _contrast(candidate, stroke) >= 1.25:
            style.update(stroke=stroke, stroke_width=round(width, 4))
            changes.add("Defined panel and process outlines")
    if (strong and clear and panel["geometry"] == "roundRect"
            and key in permissions["size"] and min(w, h) > unit * 0.025):
        adj = panel.get("adjustments", {}).get("adj", 16667)
        # Narrow the radius of broad panels. Leave capsules and circular marks alone.
        radius = round(100000 * min(0.07, unit * 0.008 / min(w, h)))
        if radius < adj < 45000:
            panel.setdefault("adjustments", {})["adj"] = radius
            changes.add("Sharpened repeated panel corners")


def _gutters(panels, foreground, resizable, unit, changes):
    """Open tight gutters between parallel backplates without narrowing a single text box."""
    candidates = [p for p in panels if p["id"] in resizable and not p.get("corners")
                  and not p.get("parent_id") and p["geometry"] in ("rect", "roundRect")
                  and foreground[p["id"]]
                  and all(_inside(o["box"], p["box"]) for o in foreground[p["id"]])]
    # Work on original bounds so each facing pair receives the same inset.
    trim = defaultdict(lambda: [0.0, 0.0])
    for i, left in enumerate(candidates):
        a = left["box"]
        for right in candidates[i+1:]:
            b = right["box"]
            for axis in (0, 1):
                cross = 1 - axis
                if (abs(a[cross] - b[cross]) > unit * 0.006
                        or abs(a[cross+2] - b[cross+2]) > unit * 0.01):
                    continue
                gap = max(a[axis] - b[axis] - b[axis+2], b[axis] - a[axis] - a[axis+2])
                if not 0 <= gap < unit * 0.026:
                    continue
                amount = min((unit * 0.026 - gap) / 2, unit * 0.006,
                             min(a[axis+2], b[axis+2]) * 0.035)
                for panel in (left, right):
                    box = panel["box"]
                    for child in foreground[panel["id"]]:
                        c = child["box"]
                        amount = min(amount, c[axis] - box[axis] - unit * 0.002,
                                     box[axis] + box[axis+2] - c[axis] - c[axis+2] - unit * 0.002)
                if amount >= unit * 0.001:
                    for p in (left, right):
                        offsets = trim[p["id"]]
                        offsets[axis] = max(offsets[axis], round(amount, 4))
    for panel in candidates:
        for axis, offset in enumerate(trim.get(panel["id"], ())):
            if offset:
                panel["box"][axis] += offset
                panel["box"][axis+2] -= 2 * offset
                changes.add("Opened gutters between repeated panels")


def _spacing(blocks, axis, extent):
    """Redistribute free space between separated columns or rows, keeping each band rigid."""
    bands = []
    for obj in sorted(blocks, key=lambda o: o["box"][axis]):
        start = obj["box"][axis]
        end = start + obj["box"][axis + 2]
        if bands and start <= bands[-1][1] + extent * 0.008:
            bands[-1][1] = max(end, bands[-1][1])
            bands[-1][2].append(obj)
        else:
            bands.append([start, end, [obj]])
    if not 2 <= len(bands) <= 6:
        return {}

    # A diagonal sequence is not a set of parallel columns/rows.
    cross = 1 - axis
    spans = [(min(o["box"][cross] for o in members),
              max(o["box"][cross] + o["box"][cross + 2] for o in members))
             for _, _, members in bands]
    if min(b for _, b in spans) <= max(a for a, _ in spans):
        return {}
    occupied = sum(end - start for start, end, _ in bands)
    margin = extent * 0.035
    gap = min(extent * 0.06, (extent - occupied - 2 * margin) / (len(bands) - 1))
    if gap < extent * 0.02:
        return {}
    span = occupied + (len(bands) - 1) * gap
    cursor = max(margin, min(extent - margin - span, (bands[0][0] + bands[-1][1] - span) / 2))
    shifts = {}
    for start, end, members in bands:
        delta = round(cursor - start, 4)
        shifts.update((obj["id"], delta) for obj in members)
        cursor += end - start + gap
    return shifts


def _clear(objects, links, shifts, axis, canvas):
    extent = canvas[axis + 2]
    distance = max(map(abs, shifts.values()), default=0)
    if not extent * 0.005 <= distance <= extent * 0.08:
        return False
    if any(len({shifts.get(k, 0) for k in link}) != 1 for link in links):
        return False
    for obj in objects:
        delta = shifts.get(obj["id"], 0)
        if not delta:
            continue
        sweep = list(obj["box"])
        sweep[axis] += min(delta, 0)
        sweep[axis + 2] += abs(delta)
        edge = obj["box"][axis] + delta
        if (not _inside(sweep, canvas) or edge < extent * 0.015
                or edge + obj["box"][axis + 2] > extent * 0.985):
            return False
        for other in objects:
            other_delta = shifts.get(other["id"], 0)
            if delta == other_delta:
                continue
            if (other.get("layer") == "background" and other["kind"] == "shape"
                    and other.get("geometry") == "rect" and not other.get("asset_hash")
                    and _inside(canvas, other["box"]) and _color(other["style"].get("fill"))):
                continue
            obstacle = list(other["box"])
            obstacle[axis] += min(other_delta, 0)
            obstacle[axis + 2] += abs(other_delta)
            pad = (obj.get("style", {}).get("stroke_width", 0)
                   + other.get("style", {}).get("stroke_width", 0)) / 2
            if _intersects(sweep, obstacle, pad + min(canvas[2:]) * 0.008):
                return False
    return True


def _layout(objects, movable, titles, links, canvas, changes):
    body_ids = movable - _related(links, titles)
    body = [o for o in objects if o["id"] in body_ids]
    if not body:
        return
    options = [
        (0, _spacing(body, 0, canvas[2]), "Redistributed column gutters"),
        (1, _spacing(body, 1, canvas[3]), "Redistributed row spacing"),
    ]
    if titles:
        bottom = max(o["box"][1] + o["box"][3] for o in objects if o["id"] in titles)
        top = min(o["box"][1] for o in body)
        if top > bottom:
            delta = round(bottom + canvas[3] * 0.065 - top, 4)
            options.append((1, {o["id"]: delta for o in body}, "Balanced title and body whitespace"))
    for axis, shifts, reason in options:
        if not _clear(objects, links, shifts, axis, canvas):
            continue
        for obj in objects:
            delta = shifts.get(obj["id"], 0)
            if delta:
                obj["box"][axis] += delta
                for point in obj.get("corners", ()):
                    point[axis] += delta
        changes.add(reason)
        return


def _visible_stroke(obj):
    style = obj.get("style", {})
    if style.get("stroke") in (None, "none") or style.get("stroke_opacity") == 0:
        return 0
    width = style.get("stroke_width", 1)
    return width / 2 if isinstance(width, (int, float)) and math.isfinite(width) and width >= 0 else math.inf


def _safe_panel(obj, support, margin):
    """A backdrop must cover the whole padded text box, excluding painted edges."""
    if support is None:
        return False
    if not support:
        return True
    if (support.get("geometry", "") not in _RECT | {"roundRect"}
            or support.get("effects") or support.get("clipped") or support.get("parent_id")
            or (support is not obj and _is_text(support))):
        return False
    if support is obj:
        return support.get("geometry", "") in _RECT
    x, y, w, h = obj["box"]
    bx, by, bw, bh = support["box"]
    edge = margin + _visible_stroke(support)
    if not _inside([x - edge, y - edge, w + 2*edge, h + 2*edge], support["box"]):
        return False
    if support.get("geometry") == "roundRect":
        from .assets import round_rect_radius
        radius = round_rect_radius(bw, bh, support.get("adjustments", {}))
        # Only use the two unconditionally filled strips inside the curved edge.
        return (min(x-bx, bx+bw-x-w) >= radius + edge
                or min(y-by, by+bh-y-h) >= radius + edge)
    return True


def _local_text(variant, level, editable_ids, slots, permissions):
    """Limit automatic proposals to individually authorized source object IDs."""
    if level == "redesign" or isinstance(editable_ids, (str, bytes)):
        return
    objects = variant["objects"]
    allowed = permissions["style"].intersection(editable_ids)
    counts = Counter(s["object_id"] for s in variant.get("slots", ()))
    for record in (*variant.get("groups", ()), *variant.get("relations", ())):
        if record["kind"] not in {"row", "column", "alignment", "equal_gap", "layer",
                                  "container", "containment"}:
            allowed.difference_update(record["object_ids"])
    if not allowed:
        return

    # Include immutable titles in the hierarchy. A partial selection must not
    # promote the first editable body paragraph to the page title.
    texts = [o for o in objects if _is_text(o) and o.get("style", {}).get("font_size", 0) > 0]
    titles, heads = _headings(texts, slots, variant)
    title_floor = min((o["style"]["font_size"] for o in texts if o["id"] in titles), default=math.inf)
    backdrops = dict(text_backdrops(variant))
    changes = set()
    for index, obj in enumerate(objects):
        key = obj["id"]
        if key not in allowed or counts[key] != 1 or obj["kind"] != "text":
            continue
        slot = slots[key]
        if (slot.get("kind", "text") != "text" or obj.get("parent_id")
                or slot.get("constraints", {}).get("content") != "replaceable"
                or obj.get("constraints", {}).get("content") in _FIXED
                or obj.get("layer") == "decoration" or obj["style"].get("opacity", 1) != 1
                or any("runs" not in p for p in obj.get("typography", {}).get("paragraphs", ()))
                or not backdrops.get(key)):
            continue
        # Rounded corners and borders must stay outside the padded text box.
        support = _backing(obj, objects[:index])
        if not _safe_panel(obj, support, 1):
            continue
        # Opaque backplates shield lower decoration. Never recolor text
        # under a later overlay, or resize near neighbouring marks.
        if any(_intersects(obj["box"], other["box"], 1 + _visible_stroke(other))
               for other in objects[index+1:]):
            continue
        # A thick line can reach into the text box even if its path lies
        # outside it. Earlier strokes below an opaque support are occluded.
        blocked = False
        for other in reversed(objects[:index]):
            if other is support:
                break
            stroke = _visible_stroke(other)
            if stroke and _intersects(obj["box"], other["box"], 1 + stroke):
                blocked = True
                break
        if blocked:
            continue
        if not all(_color(s.get("text_color")) for s in _text_styles(obj)):
            continue

        # Separate each candidate even when the source shares style dictionaries.
        candidate = deepcopy(obj)
        _style_text(candidate, 0, 0, backdrops[key], (), changes, can_resize=False)
        rank = 2 if key in titles else int(key in heads)
        margin = max(1, obj["style"]["font_size"] * 0.12)
        if (level == "enhance" and rank and key in permissions["size"]
                and _safe_panel(obj, support, margin)
                and not any(other is not obj and other is not support
                            and _intersects(obj["box"], other["box"], margin + _visible_stroke(other))
                            for other in objects)):
            styles = _text_styles(candidate)
            size = obj["style"]["font_size"]
            larger = [o["style"]["font_size"] for o in texts if o["style"]["font_size"] > size]
            factor = 1 + 0.03 * rank
            target = round(size * factor, 4)
            if (all(s.get("font_size") == size for s in styles)
                    and (not larger or target < min(larger))
                    and (rank == 2 or target < title_floor)
                    and _fits(obj, factor, True)):
                for style in styles:
                    style["font_size"] = target
                changes.add("Increased heading size within existing bounds")
        objects[index] = candidate
    variant["design_changes"] = sorted(changes)


def design_variant(page: dict, level: str, *, editable_ids=None) -> dict:
    """Return an independent page. The caller rebuilds derived slots, assets and checks."""
    if level not in _LEVELS:
        raise ValueError("invalid_design_level")
    # Bindings may reference a source object's style. Isolate them from all edits here.
    variant = deepcopy({k: v for k, v in page.items() if k != "objects"})
    variant["objects"] = deepcopy(page["objects"])
    variant["design_changes"] = []
    objects = variant["objects"]
    canvas = [0, 0, page["width"], page["height"]]
    if (not _valid_box(canvas) or min(canvas[2:]) <= 0
            or len({o["id"] for o in objects}) != len(objects)
            or any(not _valid_box(o.get("box")) for o in objects)):
        return variant
    slots = {s["object_id"]: s for s in page.get("slots", ())}
    by_id = {o["id"]: o for o in objects}
    permissions = _permissions(variant, slots, canvas)
    if editable_ids is not None:
        _local_text(variant, level, editable_ids, slots, permissions)
        return variant
    texts = [o for o in objects if o["id"] in permissions["style"] and _is_text(o)]
    titles, heads = _headings(texts, slots, page)
    changes = set()
    palette = _palette(objects)
    supports, panels = _panel_index(objects, canvas)
    if level != "tidy":
        heads.update(_panel_heads(panels, by_id))
    unit = min(canvas[2:])
    movable = permissions["position"] - {
        key for key, slot in slots.items()
        if slot.get("constraints", {}).get("position") == "prefer_original"
    }
    if level == "redesign":
        links = list(_links(page))
        rigid = _related(links, (o["id"] for o in texts)) - _related(links, by_id.keys() - movable)
        _layout(objects, rigid & movable, titles, links, canvas, changes)
    if level != "tidy":
        foreground = {
            obj["id"]: [o for o in objects[i+1:] if o["kind"] != "group"
                        and _intersects(obj["box"], o["box"])]
            for i, obj in enumerate(objects) if obj["id"] in panels
        }
        if level == "redesign":
            # Symmetric inset preserves the preferred center of a repeated panel.
            # Explicit size and position locks still apply.
            resizable = permissions["position"] & permissions["size"] & permissions["style"]
            linked = {k for r in page.get("relations", ()) if r["kind"] == "connector"
                      for k in r["object_ids"]}
            _gutters([by_id[k] for k in panels], foreground, resizable - linked, unit, changes)
        for key, labels in panels.items():
            _surface(by_id[key], labels, foreground[key], permissions, palette, unit,
                     level == "redesign", changes)

    background = page.get("background", {"kind": "solid", "color": "#FFFFFF"}) or {}
    base = _color(background.get("color")) if background.get("kind") == "solid" else None
    for obj in texts:
        rank = 2 if obj["id"] in titles else int(obj["id"] in heads)
        backing = supports[obj["id"]]
        backdrop = base if backing == {} else _color(backing["style"].get("fill")) if backing else None
        _style_text(obj, rank, _LEVELS.index(level), backdrop, palette, changes,
                    can_resize=obj["id"] in permissions["size"])
    variant["design_changes"] = sorted(changes)
    return variant
