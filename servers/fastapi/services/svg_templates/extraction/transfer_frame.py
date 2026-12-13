"""Compile value-free donor frames and bind them to zero-based document pages."""

from __future__ import annotations

from copy import deepcopy
import math
import re
from xml.etree.ElementTree import Element

from .assets import build_assets, materialize_page
from .direction import direction_brief
from .typeset import render_text

_COVER = ("kicker", "title", "subtitle", "description", "date")
_BODY = ("kicker", "title", "brand", "edition", "lead", "takeaway", "folio")
_BODY_KINDS = {"cards", "architecture", "flow", "timeline", "image", "chart", "table"}
_INVALID = "svg_template_transfer_frame_invalid"


def _require(condition):
    if not condition:
        raise ValueError(_INVALID)


def _bottom(box):
    return box[1] + box[3]


def _right(box):
    return box[0] + box[2]


def _in_canvas(box, width, height, *, line=False, bleed=0):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and all(type(n) in (float, int) and math.isfinite(n) for n in box)
            and min(box[:2]) >= -bleed and min(box[2:]) >= 0
            and (max(box[2:]) if line else min(box[2:])) > 0
            and _right(box) <= width + bleed + 0.0001 and _bottom(box) <= height + bleed + 0.0001)


def _same_row(a, b):
    overlap = min(_bottom(a), _bottom(b)) - max(a[1], b[1])
    return overlap >= min(a[3], b[3]) / 2


def _ordered(boxes):
    for a, b in zip(boxes, boxes[1:]):
        _require(a[0] < b[0] if _same_row(a, b) else a[1] < b[1])


def _cover_icons(page, boxes, count):
    _ordered([boxes[name] for name in _COVER])
    titles = [boxes[f"items.{i}.title"] for i in range(count)]
    bodies = [boxes[f"items.{i}.body"] for i in range(count)]
    _ordered(titles)
    _ordered(bodies)
    for title, body in zip(titles, bodies):
        _ordered([title, body])

    # Source z-order is independent of the reading order of the cards.
    images = [obj["box"] for obj in page["objects"] if obj["kind"] == "image"]
    _require(len(images) == count and all(
        _in_canvas(box, page["width"], page["height"]) for box in images
    ))
    images.sort(key=lambda b: b[1])
    icons = []
    while images:
        first = images[0]
        row = [box for box in images if _same_row(first, box)]
        images = [box for box in images if not _same_row(first, box)]
        icons.extend(sorted(row, key=lambda b: b[0]))
    _ordered(icons)
    return icons


def _body_region(page, boxes, decoration):
    kicker, title, brand, edition, lead, takeaway, folio = (boxes[name] for name in _BODY)
    _ordered([kicker, title])
    _ordered([brand, edition])
    _require(kicker[0] < brand[0] and title[0] < edition[0])
    header = (kicker, title, brand, edition)
    _require(max(map(_bottom, header)) <= lead[1]
             and _bottom(lead) < takeaway[1] and _bottom(takeaway) <= folio[1])

    # A bar may extend beyond the text it carries. Never treat a full-page
    # backdrop or a panel spanning the content region as part of either band.
    middle = (_bottom(lead) + takeaway[1]) / 2
    top, bottom = _bottom(lead), takeaway[1]
    keep = set()
    for obj in decoration:
        box = obj["box"]
        if _bottom(box) < middle and box[1] <= _bottom(lead) and (
            _bottom(box) <= _bottom(lead) or _same_row(box, lead)
        ):
            keep.add(obj["id"])
            top = max(top, _bottom(box))
        elif (middle < box[1] <= takeaway[1] + 0.0001
              and _bottom(takeaway) <= _bottom(box) + 0.0001
              and box[0] <= takeaway[0] + 0.0001 and _right(box) + 0.0001 >= _right(takeaway)):
            keep.add(obj["id"])
            bottom = min(bottom, box[1])

    width, height = page["width"], page["height"]
    gap = min(width, height) / 64
    left = max(gap, min(kicker[0], title[0], lead[0]))
    right = min(width - gap, max(_right(brand), _right(edition), _right(lead)))
    interior = [left, top + gap, right - left, bottom - top - 2 * gap]
    _require(_in_canvas(interior, width, height))
    return keep, interior


def _project(obj, keys):
    return {key: obj[key] for key in keys if key in obj}


def _text_object(obj):
    # Keep paragraph layout, never donor run lengths, text digests or values.
    # Even minimal extractions use the typesetter so line breaks and fit
    # diagnostics survive materialization.
    typography = obj.get("typography") or {}
    layout = _project(typography, ("anchor", "wrap", "insets", "min_font_scale"))
    layout["paragraphs"] = [
        _project(p, ("align", "line_spacing", "line_px", "before", "after"))
        for p in typography.get("paragraphs") or [{}]
    ]
    style = _project(obj.get("style", {}), (
        "fill", "stroke", "stroke_width", "opacity", "stroke_opacity", "rotation",
        "font_family", "font_size", "font_weight", "text_color", "spacing", "italic",
    ))
    return {**obj, "style": style, "typography": layout, "text_hash": None}


def _background(page):
    bg = page.get("background") or {}
    result = _project(bg, ("kind", "color", "angle", "scaled"))
    if bg.get("kind") == "linear":
        result["stops"] = [_project(stop, ("position", "color")) for stop in bg["stops"]]
    return result


def _compile_page(page, rule, *, cover, fingerprint=None):
    names = _COVER if cover else _BODY
    expected = {"page", "fingerprint", *names}
    if cover:
        expected.add("items")
    if fingerprint is None:
        fingerprint = direction_brief(page)["fingerprint"]
    _require(set(rule) == expected and rule["fingerprint"] == fingerprint)
    width, height = page["width"], page["height"]
    _require(all(type(n) in (int, float) and 0 < n <= 1e7 for n in (width, height)))
    by_id = {o["id"]: o for o in page["objects"]}
    _require(len(by_id) == len(page["objects"]))
    roles = {key: rule[key] for key in names}
    if cover:
        _require(isinstance(rule["items"], list) and rule["items"])
        for i, pair in enumerate(rule["items"]):
            _require(isinstance(pair, dict) and set(pair) == {"title", "body"})
            roles.update({f"items.{i}.{key}": value for key, value in pair.items()})

    boxes = {}
    for key, oid in roles.items():
        _require(isinstance(oid, str) and oid in by_id and by_id[oid]["kind"] == "text")
        box = by_id[oid]["box"]
        _require(_in_canvas(box, width, height))
        boxes[key] = box
    keys = {oid: key for key, oid in roles.items()}
    _require(len(keys) == len(roles))

    # Edge-to-edge donor paint may bleed by a fraction of a pixel. The SVG
    # viewport clips it. Text, icon and body bounds stay strictly on canvas.
    decoration = [
        obj for obj in page["objects"]
        if obj["kind"] in ("shape", "line")
        and not any(obj.get(k) for k in ("chars", "text_hash", "asset_hash", "effects", "crop"))
        and _in_canvas(obj["box"], width, height, line=obj["kind"] == "line", bleed=1)
    ]
    if cover:
        icons = _cover_icons(page, boxes, len(rule["items"]))
        keep = {o["id"] for o in decoration}
        body_box = None
    else:
        icons = []
        keep, body_box = _body_region(page, boxes, decoration)

    objects = [
        _text_object(o) if o["id"] in keys else o for o in page["objects"]
        if o["id"] in keys or o["id"] in keep
    ]
    # Retain inferred slot identities, but do not expand into the cleared
    # content area using reservations computed for a different composition.
    slots = [_project(s, ("object_id", "id")) for s in page.get("slots", [])
             if s["object_id"] in keys]
    source = dict(source_page=page["source_page"], width=width, height=height, slots=slots)
    asset = build_assets({**source, "objects": objects})
    _require(not asset["unsupported"])
    bindings = {b["slot_id"]: keys[b["object_id"]] for b in asset["bindings"]}
    _require(len(bindings) == len(keys))
    return dict(asset=asset, background=_background(page), bindings=bindings,
                body_box=body_box, icon_boxes=icons)


def _index_pages(pages, rules):
    _require(isinstance(rules, dict) and type(rules.get("version")) is int
             and rules["version"] == 1 and isinstance(pages, list))
    donors = {}
    for page in pages:
        n = page["source_page"]
        _require(type(n) is int and n >= 0 and n + 1 not in donors)
        donors[n + 1] = page
    return donors


def compile_frame(pages: list[dict], rules: dict) -> dict:
    """Resolve one-based donor references. Styles and content layouts are separate."""
    try:
        donors = _index_pages(pages, rules)
        frames = {"version": 1}
        for role in ("cover", "body"):
            rule = rules[role]
            _require(isinstance(rule, dict) and type(rule.get("page")) is int)
            _require(role == "cover" or rule["page"] != rules["cover"]["page"])
            frames[role] = _compile_page(donors[rule["page"]], rule, cover=role == "cover")
        return deepcopy(frames)
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError(_INVALID) from exc


def _layout_index(donors, layouts):
    _require(isinstance(layouts, list) and 1 <= len(layouts) <= len(donors))
    result = {}
    for layout in layouts:
        _require(isinstance(layout, dict) and set(layout) == {"page", "kind", "fingerprint"})
        number, kind = layout["page"], layout["kind"]
        _require(type(number) is int and number in donors and number not in result
                 and isinstance(kind, str) and (kind == "cover" or kind in _BODY_KINDS)
                 and layout["fingerprint"] == direction_brief(donors[number])["fingerprint"])
        result[number] = layout
    return result


def _anchors(page):
    """Only unique, clean text positions may establish cross-slide correspondence."""
    by_box = {}
    for obj in page["objects"]:
        if obj["kind"] != "text":
            continue
        box = obj["box"]
        if not _in_canvas(box, page["width"], page["height"]):
            continue
        key = tuple(box)
        if key in by_box or obj.get("issues") or obj.get("clipped"):
            by_box[key] = None
            continue
        # Shape IDs are local to a slide. Match the full frame structure,
        # independent of literal text, run lengths, paint order and palette.
        style = obj.get("style", {})
        signature = (obj.get("layer"), obj.get("geometry"), obj.get("frame_member"),
                     style.get("font_family"), style.get("font_size"),
                     style.get("font_weight"), style.get("rotation"))
        by_box[key] = (obj["id"], signature)
    return {box: anchor for box, anchor in by_box.items() if anchor is not None}


def _pattern(page, rule):
    anchors = {oid: (box, style) for box, (oid, style) in _anchors(page).items()}
    if all(rule[key] in anchors for key in _BODY):
        return tuple(anchors[rule[key]] for key in _BODY)
    return None


def _matching_body(page, layout, patterns):
    anchors = _anchors(page)
    matches = {
        tuple(anchors[box][0] for box, _ in pattern)
        for pattern in patterns
        if all(box in anchors and anchors[box][1] == style for box, style in pattern)
    }
    if len(matches) != 1:
        return None
    return dict(page=layout["page"], fingerprint=layout["fingerprint"],
                **dict(zip(_BODY, matches.pop())))


def compile_frames(pages: list[dict], rules: dict) -> dict:
    """Keep the v1 pair and additional body frames with one-based layout references."""
    try:
        donors = _index_pages(pages, rules)
        layouts = _layout_index(donors, rules["layouts"])
        additional = rules.get("bodies", [])
        _require(isinstance(additional, list))
        used = set()
        patterns = {}

        def compile_rule(rule, *, cover=False, explicit=True):
            _require(isinstance(rule, dict) and type(rule.get("page")) is int)
            number = rule["page"]
            layout = layouts[number]
            _require(number not in used and (layout["kind"] == "cover") == cover)
            page = donors[number]
            frame = _compile_page(page, rule, cover=cover, fingerprint=layout["fingerprint"])
            used.add(number)
            if explicit and not cover:
                pattern = _pattern(page, rule)
                if pattern:
                    patterns.setdefault((page["width"], page["height"]), []).append(pattern)
            return {**layout, **frame}

        cover = compile_rule(rules["cover"], cover=True)
        body = compile_rule(rules["body"])
        bodies = [compile_rule(rule) for rule in additional]
        # Never chain inferred roles. All seven slots must trace directly to
        # an explicit rule on the same canvas, with one unambiguous mapping.
        for number, layout in sorted(layouts.items()):
            if number in used or layout["kind"] == "cover":
                continue
            page = donors[number]
            candidates = patterns.get((page["width"], page["height"]))
            if candidates:
                rule = _matching_body(page, layout, candidates)
                if rule:
                    bodies.append(compile_rule(rule, explicit=False))
        return deepcopy(dict(version=1, cover=cover, body=body, bodies=bodies))
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError(_INVALID) from exc


def _fits_body(frame, kind):
    _, _, width, height = frame["body_box"]
    if kind in ("chart", "table"):
        # Same hard canvas limits as transfer_data.draw_data. Content-specific
        # checks (including overfull cells) remain mandatory in the renderer.
        return 1 <= width / height <= 4 and min(width / 1160, height / 560) >= 0.6
    return width > 0 and height > 0


def _body_load(page):
    """Count records and their printable content, excluding frame and asset keys."""
    def length(value):
        if isinstance(value, list):
            return sum(map(length, value))
        if isinstance(value, dict):
            return sum(map(length, value.values()))
        return len(str(value))

    fields = ("items", "rows", "columns", "series", "notes")
    records = sum(len(page.get(key, ())) for key in (*fields, "links"))
    return records, sum(length(page[key]) for key in (*fields, "caption", "unit") if key in page)


def select_frame(frames: dict, document: dict, index: int) -> tuple[dict, int]:
    """Return a v1 render config and the selected one-based donor number."""
    try:
        pages = document["pages"]
        _require(type(frames["version"]) is int and frames["version"] == 1
                 and isinstance(pages, list) and type(index) is int and 0 <= index < len(pages))
        cover, body = frames["cover"], frames["body"]
        kind = pages[index]["type"]
        _require(type(cover["page"]) is int and cover["page"] > 0
                 and pages[0]["type"] == cover["kind"] == "cover"
                 and (kind == "cover") == (index == 0))
        if index:
            _require(kind in _BODY_KINDS and isinstance(frames["bodies"], list))
            eligible = []
            seen = {cover["page"]}
            for frame in (body, *frames["bodies"]):
                number = frame["page"]
                _require(type(number) is int and number > 0 and number not in seen
                         and frame["kind"] in _BODY_KINDS)
                seen.add(number)
                if frame["kind"] == kind and _fits_body(frame, kind):
                    eligible.append(frame)
            if not eligible:
                # Only the explicit v1 body is a general-purpose frame.
                _require(_fits_body(body, kind))
            elif len(eligible) == 1:
                body = eligible[0]
            else:
                # Allocate larger interiors to denser pages first. Cycle through
                # equally eligible layouts without mutable history or randomness.
                eligible.sort(key=lambda f: -(f["body_box"][2] * f["body_box"][3]))
                peers = [i for i, page in enumerate(pages) if page["type"] == kind]
                peers.sort(key=lambda i: _body_load(pages[i]), reverse=True)
                body = eligible[peers.index(index) % len(eligible)]
        selected = body if index else cover
        return {"version": 1, "cover": cover, "body": body}, selected["page"]
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError, ZeroDivisionError) as exc:
        raise ValueError(_INVALID) from exc


def _value(document, page, index, key):
    if key == "folio":
        return str(index + 1)
    if key.startswith("items."):
        _, number, field = key.split(".")
        value = page["items"][int(number)][field]
    elif key in ("brand", "edition"):
        value = document[key]
    else:
        value = page[key]
    _require(isinstance(value, str) and value.strip()
             and not re.search(r"<[!?/]?[a-zA-Z][^>]*>", value))
    return value


def _cover_title(binding, text):
    """Spend unused title space only if all authored lines still fit at full size."""
    paragraphs = binding.get("typography", {}).get("paragraphs", [])
    lines = text.count("\n") + 1
    if len(paragraphs) <= lines or not binding.get("style", {}).get("font_size"):
        return binding
    for factor in (1.25, 1.12):
        candidate = deepcopy(binding)
        candidate["style"]["font_size"] *= factor
        fit = render_text(Element("text"), text, candidate)
        if (not fit["overflow"] and not fit["font_missing"]
                and fit["lines"] == lines and fit["scale"] == 1):
            return candidate
    return binding


def render_frame(compiled: dict, document: dict, index: int) -> dict:
    """Return the materialized SVG and geometry keyed by its actual text slot IDs."""
    try:
        _require(type(compiled["version"]) is int and compiled["version"] == 1)
        pages = document["pages"]
        _require(isinstance(pages, list) and type(index) is int and 0 <= index < len(pages))
        first, page = pages[0], pages[index]
        _require(first["type"] == "cover" and (page["type"] == "cover") == (index == 0)
                 and isinstance(first["items"], list)
                 and len(first["items"]) == len(compiled["cover"]["icon_boxes"]))
        frame = compiled["cover" if index == 0 else "body"]
        values, bounds = {}, {}
        asset = {**frame["asset"], "bindings": []}
        for b in frame["asset"]["bindings"]:
            slot = b["slot_id"]
            key = frame["bindings"][slot]
            values[b["object_id"]] = _value(document, page, index, key)
            if index == 0 and key == "title":
                b = _cover_title(b, values[b["object_id"]])
            asset["bindings"].append(b)
            bounds[slot] = list(b["box"])
        svg = materialize_page({"objects": [], "asset": asset,
                                "background": frame["background"]}, values)
        return dict(svg=svg, bounds=bounds, bindings=dict(frame["bindings"]),
                    body_box=deepcopy(frame["body_box"]), icon_boxes=deepcopy(frame["icon_boxes"]))
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError(_INVALID) from exc
