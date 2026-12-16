"""Advisory diagnostics for stored registered restyles. Never a publication gate."""
from __future__ import annotations

import math
import re
import statistics
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from typing import NamedTuple

_FRAME = ("svg-system-template-background", "svg-system-template-foreground")
_BODY = "svg-system-template-body"


class _Box(NamedTuple):
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h

    def intersects(self, other):
        # Ignore shared edges, line leading and small alignment differences.
        return (min(self.right, other.right) - max(self.x, other.x) >= .2 * min(self.w, other.w)
                and min(self.bottom, other.bottom) - max(self.y, other.y) >= .3 * min(self.h, other.h))


def _box(raw, dx=0., dy=0.):
    if isinstance(raw, dict):
        raw = [raw.get(k) for k in ("x", "y", "width", "height")]
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        x, y, w, h = map(float, raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if w > 0 and h > 0 and all(map(math.isfinite, (x + dx, y + dy, w, h))):
        return _Box(x + dx, y + dy, w, h)


def _xml(value):
    if isinstance(value, str) and "<!DOCTYPE" not in value and "<!ENTITY" not in value:
        return ET.fromstring(value)


def _text(value):
    return "".join(str(value or "").split()).casefold()


def _walk(node, frame=False, dx=0., dy=0., style=None, *, stop_at=()):
    tag = node.tag.split("}")[-1]
    if tag not in ("svg", "g", "image", "text"):
        return
    attrs = {**(style or {}), **node.attrib}
    for pair in node.get("style", "").split(";"):
        key, _, value = pair.partition(":")
        if key.strip():
            attrs[key.strip()] = value.strip()
    if attrs.get("display") == "none" or attrs.get("visibility") == "hidden" or attrs.get("opacity") == "0":
        return
    transform = node.get("transform", "").strip()
    if transform:
        match = re.fullmatch(r"translate\(([^()]+)\)", transform)
        if not match:
            return  # no guessing for rotated, scaled or skewed artwork
        values = re.split(r"[,\s]+", match[1].strip())
        dx += float(values[0])
        dy += float(values[1]) if len(values) == 2 else 0
    key = node.get("id", "")
    frame = frame or key in _FRAME or (key.startswith("svg-system-") and key != _BODY)
    yield node, tag, frame, dx, dy, attrs
    if key in stop_at or tag == "text":
        return
    inherited = {k: attrs[k] for k in ("font-size", "text-anchor") if k in attrs}
    for child in node:
        yield from _walk(child, frame, dx, dy, inherited, stop_at=stop_at)


def _line(node, attrs, dx, dy):
    # A conservative ink estimate, not a browser measurement. Never count
    # positioned tspans as a single long line.
    value = node.text or ""
    if not value.strip() or "x" not in attrs or "y" not in attrs:
        return None
    size = float(attrs.get("font-size", "0").removesuffix("px"))
    width = float(attrs["textLength"]) if "textLength" in attrs else size * sum(
        .88 if unicodedata.east_asian_width(c) in ("W", "F") else .4 for c in value.strip())
    anchor = {"middle": .5, "end": 1}.get(attrs.get("text-anchor"), 0)
    return _box([float(attrs["x"]) - anchor * width, float(attrs["y"]) - .8 * size, width, size], dx, dy)


def _images(nodes):
    for node, tag, frame, dx, dy, attrs in nodes:
        if tag == "image":
            box = _box(attrs, dx, dy)
            href = node.get("href") or node.get("{http://www.w3.org/1999/xlink}href")
            if box and href:
                yield node.get("id"), href, box, frame


def _logos(nodes, furniture, canvas, body, issues):
    # A registered mark can be anywhere along the header. Top images alone
    # are not evidence of branding, and full-width frame rasters are not logos.
    actual = list(_images(nodes))
    expected = []
    for group in furniture.get("groups", []):
        root = _xml(group)
        if root is not None:
            expected.extend(_images(_walk(root, True)))
    counts = Counter(ref for _, ref, _, _ in actual)
    baseline = Counter(ref for _, ref, _, _ in expected)
    positions = {key: box for key, _, box, _ in actual if key}
    for key, ref, box, frame in expected or actual:
        if not frame or box.w > canvas.w * .32 or box.h > canvas.h * .22:
            continue
        if body.y < box.y + box.h / 2 < body.bottom:
            continue
        if counts[ref] > max(1, baseline[ref]):
            issues.add("duplicate_logo")
        current = positions.get(key)
        if current and max(abs(a - b) for a, b in zip(current, box)) > max(2, canvas.h * .005):
            issues.add("logo_drift")


def _audit(root, canvas, body, page, source, furniture, navigation_id):
    issues = set()
    bindings = {b["element_id"]: b for b in source["bindings"]}
    tables = {r["element_id"]: r.get("frame") for r in source.get("native_tables", [])}
    charts = {r["element_id"]: r["declaration"].get("box") for r in source.get("source_native_charts", [])}
    native = {**tables, **charts}
    nodes = list(_walk(root, stop_at=native))
    _logos(nodes, furniture, canvas, body, issues)
    pinned = {item["element_id"]: _box(item["box"])
              for item in source.get("source_footer_images", {}).values()}
    pending = set(pinned)
    title = _text(page.get("dynamic_values", {}).get("title"))
    sizes, headings, boxes = [], [], []
    footer, lower = Counter(), Counter()
    numeric_rows = []
    header_paint = footer_paint = False
    for node, tag, frame, dx, dy, attrs in nodes:
        key = node.get("id")
        binding = bindings.get(key, {})
        kind = binding.get("kind")
        if key in native and tag == "g":
            # Never count labels/cells against the group that owns them.
            box = _box(native[key], dx, dy)
            if box:
                boxes.append(box)
        if tag == "image":
            box = _box(attrs, dx, dy)
            if box and frame and not (box.w >= canvas.w * .95 and box.h >= canvas.h * .95):
                header_paint |= box.bottom <= body.y + 1
                footer_paint |= box.y >= body.bottom - 1
            if key in pinned:
                if key not in pending:
                    issues.add("duplicate_logo")
                pending.discard(key)
                if not box or not pinned[key] or any(abs(a-b) > .5 for a, b in zip(box, pinned[key])):
                    issues.add("logo_drift")
            elif box and kind == "image":
                boxes.append(box)
        if tag != "text":
            continue
        content = _text("".join(node.itertext()))
        if not content:
            continue
        lines = [_line(node, attrs, dx, dy)]
        for span in node:
            if span.tag.split("}")[-1] == "tspan" and ("x" in span.attrib or not any(lines)):
                lines.append(_line(span, {**attrs, **span.attrib}, dx, dy))
        lines = [line for line in lines if line]
        if not lines:
            continue
        y = lines[0].y + lines[0].h * .8
        if frame:
            header_paint |= y <= body.y
            footer_paint |= y >= body.bottom
            if content == title:
                headings.append(max(line.h for line in lines))
            if y >= body.bottom:
                footer[content] += 1
        elif kind == "text":
            sizes.append(max(line.h for line in lines))
            boxes.extend(dict.fromkeys(lines))
            if navigation_id and binding.get("source_id") == navigation_id and y > body.y + body.h * .5:
                issues.add("navigation_below_body")
            if content.isdecimal():
                numeric_rows.append((content, lines[0].x, y, lines[0].h))
            elif y >= body.y + body.h * .78:
                lower[content] += 1

    if pending:
        issues.add("logo_drift")
    # A page number can coincide with a value in a column of table cells.
    for value, x, y, height in numeric_rows:
        if not footer[value] or y < body.y + body.h * .78:
            continue
        rows = {round(other_y / max(1, height)) for _, other_x, other_y, _ in numeric_rows
                if abs(x - other_x) < height * .6 and abs(y - other_y) <= height * 5}
        if len(rows) < 3:
            lower[value] += 1
    if any(count > 1 or ((len(value) >= 4 or value.isdecimal()) and lower[value]) for value, count in footer.items()):
        issues.add("duplicate_footer")
    if headings and sizes and max(headings) <= statistics.median(sizes):
        issues.add("weak_hierarchy")
    if boxes and page.get("role", "body") == "body":
        if body.y - canvas.y >= .12 * canvas.h and not header_paint:
            issues.add("empty_header_band")
        if canvas.bottom - body.bottom >= .12 * canvas.h and not footer_paint:
            issues.add("empty_footer_band")
    # The saved authoring region is inset from the actual frame.
    margin = 5
    if any(b.x < body.x - margin or b.y < body.y - margin
           or b.right > body.right + margin or b.bottom > body.bottom + margin for b in boxes):
        issues.add("body_overflow")
    ordered = sorted(boxes, key=lambda b: b.y)
    for i, box in enumerate(ordered):
        for j in range(i + 1, len(ordered)):
            if ordered[j].y >= box.bottom:
                break
            if box.intersects(ordered[j]):
                issues.add("body_overlap")
                return sorted(issues)
    return sorted(issues)


def audit_page(svg: str, receipt: dict, *, navigation_id=None) -> list[str]:
    """Return sorted, unique observations only when a registered source page is available."""
    try:
        page = receipt.get("svg_template_page")
        source = receipt.get("source_preservation")
        if not page or not source or not isinstance(source.get("bindings"), list):
            return []
        body = _box(page.get("body_region"))
        root = _xml(svg)
        if not body or root is None or root.tag.split("}")[-1] != "svg":
            return []
        canvas = _box(re.split(r"[,\s]+", root.get("viewBox", "").strip())) or _box(
            [0, 0, root.get("width"), root.get("height")])
        if not canvas:
            return []
        furniture = (receipt.get("system_furniture") or {}).get("generated_template_frame") or {}
        return _audit(root, canvas, body, page, source, furniture, navigation_id)
    except (ET.ParseError, LookupError, AttributeError, TypeError, ValueError, OverflowError, RecursionError):
        return []
