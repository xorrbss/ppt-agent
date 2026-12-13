"""Compile a validated, source-bound art direction without creating drawing objects."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from math import dist

from .design_variants import (
    _color, _contrast, _fits, _inside, _intersects, _is_text, _mix, _palette,
    _permissions, _rgb, _text_styles, _valid_box,
)


_WHITE, _BLACK = "#FFFFFF", "#000000"
_MEDIA = {"image", "chart", "table", "other"}
_PANELS = {"rect", "roundRect", "chevron", "homePlate"}


@dataclass(frozen=True)
class _Theme:
    ink: str
    accent: str
    tint: str
    paper: str
    focus_fill: str
    focus_text: str
    heading_text: str
    focus_scale: float
    heading_scale: float
    rule: float


def _theme(objects, composition):
    palette = _palette(objects)
    brand = palette[0] if palette else "#444444"
    signal = max(palette, key=lambda c: max(_rgb(c)) - min(_rgb(c)), default=brand)
    if composition == "editorial":
        return _Theme(_mix(brand, _BLACK, .72), _mix(brand, _BLACK, .12),
                      _mix(_WHITE, brand, .10), _mix(_WHITE, brand, .018),
                      "ink", "ink", "accent", 1.13, 1.055, .0018)
    if composition == "blueprint":
        return _Theme(_mix(brand, _BLACK, .40), _mix(brand, _BLACK, .25),
                      _mix(_WHITE, brand, .20), _mix(_WHITE, brand, .065),
                      "outline", "accent", "ink", 1.055, 1.025, .0024)
    if composition == "spotlight":
        return _Theme(_mix(brand, _BLACK, .60), signal, _mix(_WHITE, signal, .24),
                      _mix(_WHITE, signal, .035), "accent", "accent", "ink", 1.18, 1.04, .003)
    if composition == "quiet":
        muted = _mix(brand, "#777777", .60)
        return _Theme(_mix(muted, _BLACK, .48), muted, _mix(_WHITE, muted, .125),
                      _WHITE, "tint", "ink", "accent", 1.035, 1.015, .0011)
    raise ValueError("invalid_art_composition")


def _subtract(box, mask):
    """Disjoint rectangular parts of box left visible after opaque paint."""
    if not _intersects(box, mask):
        return [box]
    x, y, w, h = box
    a, b, mw, mh = mask
    l, t = max(x, a), max(y, b)
    r, bottom = min(x + w, a + mw), min(y + h, b + mh)
    pieces = ((x, y, w, t-y), (x, bottom, w, y+h-bottom),
              (x, t, l-x, bottom-t), (r, t, x+w-r, bottom-t))
    return [part for part in pieces if min(part[2:]) > 0]


def _opaque_cores(obj):
    """Only subtract guaranteed opaque interiors. Rounded corners can expose another layer."""
    x, y, w, h = obj["box"]
    geometry = obj.get("geometry", "rect")
    if geometry in ("rect", "textBox", "text", ""):
        return [obj["box"]]
    if geometry == "roundRect":
        radius = min(w, h) * min(50000, max(0, obj.get("adjustments", {}).get("adj", 16667))) / 100000
        cores = [(x+radius, y, w-2*radius, h), (x, y+radius, w, h-2*radius)]
        return [box for box in cores if min(box[2:]) > 0]
    if geometry in ("chevron", "homePlate"):
        depth = min(w, min(w, h) * max(0, obj.get("adjustments", {}).get("adj", 50000)) / 100000)
        start = depth if geometry == "chevron" else 0
        if w > start + depth:
            return [(x+start, y, w-start-depth, h)]
    return []


def _layers(objects, index):
    """Trace foreground to background, including labels spanning several stacked stripes."""
    label = objects[index]
    x, y, w, h = label["box"]
    l, t, r, b = label.get("typography", {}).get("insets", (0, 0, 0, 0))
    area = (x+l, y+t, w-l-r, h-t-b)
    if min(area[2:]) <= 0:
        return None
    for later in objects[index+1:]:
        if (later["kind"] in _MEDIA or later.get("asset_hash") or _color(later.get("style", {}).get("fill"))):
            if _intersects(area, later["box"]):
                return None
    pending = [area]
    visible = set()
    for i in range(index, -1, -1):
        obj = objects[i]
        if obj["kind"] == "group" or not any(_intersects(part, obj["box"]) for part in pending):
            continue
        style = obj.get("style", {})
        if obj["kind"] in _MEDIA or obj.get("asset_hash") or obj.get("effects"):
            return None
        if i < index and style.get("stroke_width", 0) and _color(style.get("stroke")):
            # A rule crossing the text could be an additional background color.
            sx, sy, sw, sh = obj["box"]
            pad = style["stroke_width"] / 2
            safe = (sx+pad, sy+pad, sw-2*pad, sh-2*pad)
            if any(_intersects(part, obj["box"]) and not _inside(part, safe) for part in pending):
                return None
        if style.get("fill") in (None, "none"):
            continue
        if (style.get("opacity", 1) != 1 or style.get("rotation")
                or not _color(style["fill"]) or obj.get("flip_h") or obj.get("flip_v")):
            return None
        visible.add(obj["id"])
        for core in _opaque_cores(obj):
            pending = [piece for part in pending for piece in _subtract(part, core)]
            if len(pending) > 64:
                return None
        if not pending:
            return visible
    visible.add(None)  # Page paint, if the source declares a solid background.
    return visible


def _readable(color, backgrounds):
    return all(_contrast(color, bg) >= 4.5 for bg in backgrounds)


def _shades(color):
    yield color
    for step in range(1, 21):
        for end in (_BLACK, _WHITE):
            yield _mix(color, end, step / 20)


def _foreground(obj, backgrounds, theme, role, editable):
    """Return an atomic color substitution, preserving distinct emphasis runs."""
    colors = list(dict.fromkeys(_color(s.get("text_color")) for s in _text_styles(obj)))
    if None in colors or None in backgrounds:
        return None
    if not editable:
        return {} if all(_readable(c, backgrounds) for c in colors) else None
    result = {}
    for old in colors:
        preferred = old
        if old == _WHITE and not _readable(old, backgrounds):
            preferred = theme.ink
        elif role and len(colors) == 1 and old != _WHITE:
            preferred = getattr(theme, theme.focus_text if role == "focus" else theme.heading_text)
        for new in (*_shades(preferred), old):
            if not _readable(new, backgrounds):
                continue
            if (_readable(old, backgrounds) and new != old
                    and min(_contrast(new, bg) for bg in backgrounds)
                    < min(_contrast(old, bg) for bg in backgrounds) * .85):
                continue
            # Do not collapse a semantic color distinction into two nearly identical greys.
            if any(dist(_rgb(new), _rgb(value)) < min(48, dist(_rgb(old), _rgb(key)) * .7)
                   for key, value in result.items()):
                continue
            result[old] = new
            break
        else:
            return None
    return result


def _emphasize(obj, theme, role, changes):
    """Leave uncertain line breaks, sizes and run hierarchy to the source typesetter."""
    styles = _text_styles(obj)
    paragraphs = obj.get("typography", {}).get("paragraphs", ())
    if (not paragraphs or any(len(p["runs"]) != 1 for p in paragraphs)
            or any(s.get("font_size", 0) <= 0 or s.get("italic") for s in styles)
            or min(obj.get("typography", {}).get("insets", (0,))) < 0):
        return
    weights = {s.get("font_weight", 400) for s in styles}
    target = 700 if role == "focus" else 600
    bold = len(weights) == 1 and min(weights) < target
    factor = theme.focus_scale if role == "focus" else theme.heading_scale
    # Leave additional room for wide glyphs. Never reduce source font size or box width.
    if not _fits(obj, factor * 1.12, bold):
        if not bold or not _fits(obj, 1.12, True):
            return
        factor = 1
    for style in styles:
        if factor > 1:
            style["font_size"] = round(style["font_size"] * factor, 4)
        if bold:
            style["font_weight"] = target
    changes.add("Emphasized focus typography" if role == "focus" else "Strengthened heading typography")


def _surface(objects, index, treatment, theme, canvas, focused, blueprint):
    """Propose a style only on an existing, visible, opaque source surface."""
    obj = objects[index]
    style = obj.get("style", {})
    if (obj["kind"] != "shape" or obj.get("geometry") not in _PANELS
            or _is_text(obj) or obj.get("text_hash") or not _color(style.get("fill"))
            or style.get("opacity", 1) != 1):
        return None
    box = obj["box"]
    x, y, w, h = box
    width = round(min(min(canvas[2:]) * theme.rule, min(w, h) * .055), 4)
    can_outline = (width > 0 and style.get("stroke_opacity", 1) == 1
                   and _inside((x-width, y-width, w+2*width, h+2*width), canvas))
    inset = (x+width, y+width, w-2*width, h-2*width)
    remaining = [box]
    for j, other in enumerate(objects):
        if j == index or other["kind"] == "group" or not _intersects(box, other["box"], width):
            continue
        if other["kind"] in _MEDIA or other.get("asset_hash"):
            return None
        if _is_text(other):
            if j < index and _intersects(box, other["box"]):
                return None
            can_outline &= _inside(other["box"], inset)
        elif j > index:
            if other.get("frame_member") or other.get("layer") in ("brand", "data"):
                return None
            top = other.get("style", {})
            if _color(top.get("fill")) and top.get("opacity", 1) == 1:
                for core in _opaque_cores(other):
                    remaining = [part for rect in remaining for part in _subtract(rect, core)]
                    if not remaining or len(remaining) > 64:
                        return None
    if treatment == "outline" and not can_outline:
        return None
    fill = theme.paper if treatment == "outline" else getattr(theme, treatment)
    result = dict(style, fill=style["fill"] if fill == _color(style["fill"]) else fill)
    if can_outline and (treatment == "outline" or blueprint or focused):
        # A defined rule belongs to the existing object's paint, never a new overlay.
        stroke = next(c for c in _shades(theme.accent) if _contrast(c, fill) >= 3)
        result.update(stroke=stroke, stroke_width=width)
    return result if result != style else None


def _resolve(objects, proposals, roles, editable, base, theme):
    """Resolve all stripes under a label together, then discard incompatible proposals."""
    by_id = {obj["id"]: obj for obj in objects}
    contexts = []
    for i, label in enumerate(objects):
        if not _is_text(label):
            continue
        key = label["id"]
        affected = {k for k in proposals if _intersects(label["box"], by_id[k]["box"])}
        if not affected and key not in roles:
            continue
        layers = _layers(objects, i)
        if layers is None:
            for k in affected:
                proposals.pop(k, None)
            continue
        contexts.append((label, layers))

    # Removing one treatment can expose the original color under a different label.
    # Each retry strictly reduces the finite set of pending surface edits.
    while True:
        rejected = set()
        colors = {}
        for label, layers in contexts:
            key = label["id"]
            changing = layers & proposals.keys()
            if not changing and key not in roles:
                continue
            backgrounds = {base if layer is None else
                           _color(proposals.get(layer, by_id[layer]["style"]).get("fill"))
                           for layer in layers}
            mapping = _foreground(label, backgrounds, theme, roles.get(key), key in editable)
            if mapping is None:
                rejected.update(changing)
            elif key in editable:
                colors[key] = mapping
        if not rejected:
            return colors
        for key in rejected:
            del proposals[key]


def apply_direction(page: dict, direction: dict, *, source_values=None) -> dict:
    """Compile validated IDs against the original page. The caller rebuilds all derived assets.

    Counts refer to distinct requested objects. Contrast repairs on unrequested labels
    are necessary for the surface action but never increase the applied count.
    """
    result = deepcopy({k: v for k, v in page.items() if k != "objects"})
    objects = result["objects"] = [deepcopy(obj) for obj in page["objects"]]
    result["design_changes"] = []
    focus = set(direction["focus"])
    headings = set(direction["headings"])
    surfaces = {s["id"]: s["treatment"] for s in direction["surfaces"]}
    requested = focus | headings | surfaces.keys()
    result["direction_stats"] = {"applied": 0, "skipped": len(requested)}
    canvas = [0, 0, page["width"], page["height"]]
    by_id = {o["id"]: o for o in objects}
    if (not requested or len(by_id) != len(objects) or not _valid_box(canvas)
            or min(canvas[2:]) <= 0 or any(not _valid_box(o.get("box")) for o in objects)):
        return result

    slots = {s["object_id"]: s for s in page.get("slots", ())}
    permissions = _permissions(result, slots, canvas)
    editable = permissions["style"]
    theme = _theme(objects, direction["composition"])
    roles = {}
    proposals = {}
    for i, obj in enumerate(objects):
        key = obj["id"]
        if key not in editable or key not in requested:
            continue
        if _is_text(obj) and (key in focus or key in headings):
            roles[key] = "focus" if key in focus else "heading"
        elif key in surfaces or key in focus:
            treatment = surfaces.get(key, theme.focus_fill)
            style = _surface(objects, i, treatment, theme, canvas, key in focus,
                             direction["composition"] == "blueprint")
            if style:
                proposals[key] = style

    bg = page.get("background", {"kind": "solid", "color": _WHITE}) or {}
    base = _color(bg.get("color")) if bg.get("kind") == "solid" else None
    colors = _resolve(objects, proposals, roles, editable, base, theme)
    changes = set()
    for key, style in proposals.items():
        by_id[key]["style"] = style
        changes.add("Applied " + surfaces.get(key, theme.focus_fill) + " surface treatment")
    from .directed_layout import fit_emphasis, section_accents

    if section_accents(objects, proposals, roles, permissions, theme, direction["composition"],
                       page.get("relations", ())):
        changes.add("Reshaped section accents")
    for key, mapping in colors.items():
        obj = by_id[key]
        if any(old != new for old, new in mapping.items()):
            for style in _text_styles(obj):
                old = _color(style["text_color"])
                if old != mapping[old]:
                    style["text_color"] = mapping[old]
            changes.add("Set text hierarchy" if key in roles else "Restored label contrast")
        if key in roles and key in permissions["size"]:
            if source_values is None:
                _emphasize(obj, theme, roles[key], changes)
            elif fit_emphasis(obj, source_values.get(key), roles[key], direction["composition"], objects, canvas):
                changes.add("Fitted hierarchy to original line count")
    applied = sum(a["id"] in requested and a != b for a, b in zip(page["objects"], objects))
    result["direction_stats"] = {"applied": applied, "skipped": len(requested) - applied}
    result["design_changes"] = sorted(changes)
    return result
