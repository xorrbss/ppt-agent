"""Local ink and paint-order checks for adaptive data components."""

from math import hypot, isfinite

from .typeset import _Measure, _Style

_EPS = .01  # Same SVG serialization tolerance as Painter and _data_geometry.


def _edges(box):
    x, y, w, h = box
    return x, y, x + w, y + h


def _inside(inner, outer):
    l, t, r, b = inner
    x, y, right, bottom = outer
    return (all(map(isfinite, inner)) and x - _EPS <= l <= r <= right + _EPS
            and y - _EPS <= t <= b <= bottom + _EPS)


def _ink(node, measure):
    # Projected SVG retains explicit origins but drops textLength. Use the
    # typesetter's glyph cache and natural advances at those emitted origins.
    for span in node:
        if not span.text or span.text.isspace():
            continue
        family = span.get("font-family").rsplit(", ", 1)[-1].strip("'")
        style = _Style(family, int(span.get("font-weight")), float(span.get("font-size")),
                       span.get("fill"), spacing=0, italic=False)
        x, y = float(span.get("x")), float(span.get("y"))
        for line in measure.hard_lines([(span.text, style)]):
            for glyph in line:
                if not glyph.space and glyph.text:
                    yield (x + glyph.left, y + glyph.top, x + glyph.right, y + glyph.bottom)
                x += glyph.advance


def _shapes(node):
    """Geometry emitted by Painter and the straight-segment graph router."""
    def numbers(keys):
        return tuple(float(node.get(k)) for k in keys.split())

    if node.tag == "rect":
        yield _edges(numbers("x y width height")), None
    elif node.tag == "circle":
        x, y, r = numbers("cx cy r")
        yield (x - r, y - r, x + r, y + r), (x, y, r)
    elif node.tag in ("line", "path", "polygon"):
        if node.tag == "line":
            points = [numbers("x1 y1"), numbers("x2 y2")]
        else:
            tokens = node.get("d" if node.tag == "path" else "points").split()
            points = [tuple(map(float, pair.split(","))) for pair in tokens if pair not in ("M", "L")]
        if node.tag == "polygon":
            xs, ys = zip(*points)
            yield (min(xs), min(ys), max(xs), max(ys)), None
            return
        half = float(node.get("stroke-width", "1")) / 2
        for (x, y), (u, v) in zip(points, points[1:]):
            # Butt caps do not extend the stroke past a line's endpoints.
            length = hypot(u - x, v - y)
            if not length:
                continue
            dx, dy = half * abs(v - y) / length, half * abs(u - x) / length
            yield (min(x, u)-dx, min(y, v)-dy, max(x, u)+dx, max(y, v)+dy), (x, y, u, v, half)
    else:
        raise ValueError("svg_template_component_shape_invalid")


def _covers(ink, bounds, geometry):
    l, t, r, b = ink
    x, y, right, bottom = bounds
    if min(r, right) - max(l, x) <= _EPS or min(b, bottom) - max(t, y) <= _EPS:
        return False
    if geometry is None:
        return True
    if len(geometry) == 3:
        cx, cy, radius = geometry
        return hypot(max(l-cx, cx-r, 0), max(t-cy, cy-b, 0)) < radius - _EPS
    # Project onto the stroke normal and tangent, not its enclosing rectangle.
    x, y, u, v, half = geometry
    dx, dy = u - x, v - y
    length = hypot(dx, dy)
    for a, c, extent in ((dx, dy, length / 2), (-dy, dx, half)):
        distance = abs((l + r - x - u) * a + (t + b - y - v) * c)
        if distance >= (r-l)*abs(a) + (b-t)*abs(c) + 2*length*(extent - _EPS):
            return False
    return True


def review_component(p, page):
    # Share the projection contract without importing the slot during module initialization.
    from .composition_slot import _values

    canvas, body = _edges(p.canvas), _edges(p.box)
    if not _inside(body, canvas):
        return "outside_canvas"
    expected = {**_values(page), **p.derived}
    cells = {p.bindings[slot]: _edges(box) for slot, box in p.cells.items()}
    if any(not _inside(box, body) for box in cells.values()):
        return "cell_overflow"
    measure = _Measure()
    painted = []
    marks = {}
    for node in p.layer.iter():
        if node.tag in ("g", "tspan"):
            continue
        if node.tag == "text":
            slot = node.get("id")
            key = p.bindings.get(slot)
            if key not in expected or "".join(node.itertext()) != expected.pop(key):
                return "field_mismatch"
            label = _edges(p.bounds[slot])
            if not _inside(label, body):
                return "label_overflow"
            if page["type"] == "table" and key not in p.derived and key not in cells:
                return "cell_unverified"
            glyphs = list(_ink(node, measure))
            if measure.missing or not glyphs or node.get("data-font-substitutions"):
                return "fit_unverified"
            if any(not _inside(box, label) for box in glyphs):
                return "ink_overflow"
            if key in marks and any(_covers(box, marks[key], None) for box in glyphs):
                return "mark_label_collision"
            painted.extend(glyphs)
            continue
        key = node.get("data-source-field")
        for bounds, geometry in _shapes(node):
            if not _inside(bounds, canvas):
                return "outside_canvas"
            if key is not None and (key not in cells or not _inside(bounds, cells[key])):
                return "mark_overflow"
            if key is not None:
                marks[key] = bounds
            # Earlier surfaces are backgrounds. Only later paint can obscure text.
            if any(_covers(box, bounds, geometry) for box in painted):
                return "label_obscured"
    return "field_missing" if expected else None
