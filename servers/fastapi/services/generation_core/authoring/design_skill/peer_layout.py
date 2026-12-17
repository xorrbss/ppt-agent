"""Conservative peer correction before source receipt sealing and browser verification."""
from collections import Counter, defaultdict
from copy import deepcopy
from math import hypot, isfinite
import re
from xml.etree import ElementTree as ET

from utils.svg_template_fonts import measure_font

SVG = "{http://www.w3.org/2000/svg}"
LEGACY_POLICY = "source-peer-layout/v1"
POLICY = "source-peer-layout/v4"
DENSITY_POLICIES = ("source-peer-layout/v3", POLICY)
COMPONENT_POLICIES = ("source-peer-layout/v2", *DENSITY_POLICIES)
SUPPORTED = (LEGACY_POLICY, *COMPONENT_POLICIES)


def density_guidance(page):
    intent = page.get("visual_intent")
    density = intent.get("density") if isinstance(intent, dict) else None
    if not isinstance(density, dict) or density.get("level") != "dense":
        return ""
    return (
        " For dense grids reserve row height for the measured line count before allocating "
        "summary panels. Keep row labels and figures readable. Align repeated headers by role "
        "and use a consistent fill. Keep numeric columns neutral, with accent only on "
        "evidence-backed exceptions or totals. Preserve explicit source emphasis."
    )


COMPONENT_GUIDANCE = (
    " Allocate space by measured content: reduce unused decoration before tightening gutters. "
    "Keep shared edges and label clearance in rows of cards. Size icons by role, without distortion. "
    "Keep connectors off text and terminate at the intended node. Preserve branch direction. "
    "Give dense tables room for wrapped headers and numeric alignment. Highlight data, not column labels."
)
GUIDANCE = (
    " Treat repeated peers as one design: share shape ratios, alignment, type scale and padding. "
    "Fit the longest label first; wrap at word boundaries before resizing a group. "
    "Preserve intentional hierarchy and data-scaled marks."
)


def _num(node, key):
    value = float(node.get(key, ""))
    if not isfinite(value):
        raise ValueError
    return value


def _plain(element):
    return not any(key in element.attrib for key in (
        "style", "transform", "class", "clip-path", "mask", "filter", "dx", "dy",
        "textLength", "letter-spacing", "rotate", "writing-mode", "display", "visibility",
    ))


def _line_crossings(root, bound_ids):
    """Review simple source-bound strokes through sibling label interiors, never reroute."""
    hits = 0
    for group in [root, *root.findall(SVG+"g")]:
        if not _plain(group) or len(group) > 512:
            continue
        order = {elem: i for i, elem in enumerate(group)}
        segments = []
        for line in group.findall(SVG+"line"):
            if (line.get("id") not in bound_ids or not _plain(line)
                    or line.get("stroke") in (None, "none", "transparent")
                    or line.get("opacity") == "0" or line.get("stroke-opacity") == "0"):
                continue
            try:
                x, y, u, v = (_num(line, k) for k in ("x1", "y1", "x2", "y2"))
                if float(line.get("stroke-width", "1")) > 0 and ((x == u) != (y == v)):
                    segments.append((min(x, u), min(y, v), max(x, u), max(y, v), order[line]))
            except (TypeError, ValueError):
                continue
        if not segments or len(segments) > 128:
            continue
        covers = []
        for rect in group.findall(SVG+"rect"):
            if not _plain(rect) or not re.fullmatch(r"#(?:[0-9a-fA-F]{3}){1,2}", rect.get("fill", "")):
                continue
            try:
                if any(float(rect.get(k, "1")) != 1 for k in ("opacity", "fill-opacity")):
                    continue
                x, y, w, h = (_num(rect, k) for k in ("x", "y", "width", "height"))
                inset = max(float(rect.get("rx", "0")), float(rect.get("ry", "0")))
                covers.append((x+inset, y, x+w-inset, y+h, order[rect]))
            except (ValueError, TypeError):
                continue
        for node in group.findall(SVG+"text"):
            if not _plain(node) or node.get("id") not in bound_ids:
                continue
            anchor = node.get("text-anchor", "start")
            if anchor not in ("start", "middle", "end"):
                continue
            try:
                size = _num(node, "font-size")
                if size <= 0:
                    continue
                for span in list(node) or [node]:
                    if (span is not node and (span.tag != SVG+"tspan" or set(span.attrib) != {"x", "y"})):
                        continue
                    if not span.text or len(span.text) > 256 or len(span):
                        continue
                    x, y = _num(span, "x"), _num(span, "y")
                    if not any(t < y+size and b > y-size for _, t, _, b, _ in segments):
                        continue
                    half, top, bottom = _bounds(node, span.text, size)
                    center = x + {"start": half, "middle": 0, "end": -half}[anchor]
                    margin = min(size*.15, half*.5, (bottom-top)*.25)
                    shield = max((z for l, t, r, b, z in covers if z < order[node]
                                  and l <= center-half and r >= center+half
                                  and t <= y+top and b >= y+bottom), default=-1)
                    if any(z > shield and l < center+half-margin and r > center-half+margin
                           and t < y+bottom-margin and b > y+top+margin
                           for l, t, r, b, z in segments):
                        hits += 1
                        break
            except (ValueError, OSError, TypeError):
                continue
    return hits


def _empty_canvas(node):
    """Unknown paint, including a single image, path or use, prevents a blank verdict."""
    pending = list(node)
    while pending:
        child = pending.pop()
        if child.tag in (SVG+"defs", SVG+"title", SVG+"desc", SVG+"metadata"):
            continue
        if child.tag == SVG+"g":
            pending.extend(child)
            continue
        if child.tag == SVG+"text" and not "".join(child.itertext()).strip():
            continue
        return False
    return True


def _low_contrast_labels(root, bound_ids):
    """Only compare plain labels fully inside their immediately preceding opaque panel."""
    from utils.color_contrast import contrast_ratio

    if not _plain(root) or root.find(".//"+SVG+"style") is not None:
        return 0
    hits = 0
    for group in [root, *root.findall(SVG+"g")]:
        if not _plain(group) or any(k in group.attrib or k in root.attrib
                                    for k in ("stroke", "fill-opacity", "opacity", "text-anchor")):
            continue
        for panel, label in zip(group, list(group)[1:]):
            if (panel.tag != SVG+"rect" or label.tag != SVG+"text"
                    or label.get("id") not in bound_ids or len(label)
                    or not label.text or not label.text.strip() or len(label.text) > 256):
                continue
            if any(not _plain(e) or not re.fullmatch(r"#[0-9a-fA-F]{6}", e.get("fill", ""))
                   or any(k in e.attrib for k in ("stroke", "opacity", "fill-opacity", "rx", "ry",
                                                  "dominant-baseline", "alignment-baseline"))
                   for e in (panel, label)):
                continue
            if contrast_ratio(panel.get("fill"), label.get("fill")) >= 2:
                continue
            try:
                x, y, w, h = (_num(panel, k) for k in ("x", "y", "width", "height"))
                cx, cy, size = (_num(label, k) for k in ("x", "y", "font-size"))
                anchor = label.get("text-anchor", "start")
                if size <= 0 or anchor not in ("start", "middle", "end"):
                    continue
                half, top, bottom = _bounds(label, label.text, size)
                cx += {"start": half, "middle": 0, "end": -half}[anchor]
                if x <= cx-half < cx+half <= x+w and y <= cy+top < cy+bottom <= y+h:
                    hits += 1
            except (ValueError, OSError, TypeError):
                continue
    return hits


def observe_peers(svg, *, bindings=(), flat=False, receipt=None):
    """Advisory only. Compare aligned sibling groups at homologous positions."""
    issues = Counter()
    try:
        root = ET.fromstring(svg)
    except (ET.ParseError, ValueError, TypeError):
        return {}
    if flat and root.tag == SVG+"svg" and _empty_canvas(root):
        issues["blankCanvas"] = 1
    if flat and receipt:
        from .deck_rules import table_review
        issues.update(table_review(root, receipt))
    if bindings:
        if flat:
            from .peer_components import badge_peers
            remaining = badge_peers(root, bindings).get("uncorrected")
            if remaining:
                issues["uncorrected"] = remaining
        bound_ids = {b["element_id"] for b in bindings if isinstance(b, dict) and b.get("element_id")}
        crossings = _line_crossings(root, bound_ids)
        if flat:
            low_contrast = _low_contrast_labels(root, bound_ids)
            if low_contrast:
                issues["lowContrast"] = low_contrast
        if crossings:
            issues["lineThroughText"] = crossings
    families = defaultdict(list)
    anchors = defaultdict(set)
    for group in root.findall(SVG + "g"):
        if len(group) and _plain(group):
            try:
                start = group[0]
                x, y = _num(start, "x"), _num(start, "y")
                anchors["x", y].add(x)
                anchors["y", x].add(y)
            except (TypeError, ValueError):
                pass
        if not (2 <= len(group) <= 256 and _plain(group)):
            continue
        if any("chart" in k.lower() or "native" in k.lower() for k in group.attrib):
            continue
        roles, features = [], []
        try:
            for node in group:
                if not _plain(node):
                    raise ValueError
                kind = node.tag.removeprefix(SVG)
                props = {}
                if kind in {"circle", "ellipse"}:
                    x, y = _num(node, "cx"), _num(node, "cy")
                    w, h = ((_num(node, "r"),) * 2 if kind == "circle"
                            else (_num(node, "rx"), _num(node, "ry")))
                    props.update(width=w*2, height=h*2, aspect=w/h)
                    kind = "oval"
                elif kind in {"rect", "image", "text"}:
                    x, y = _num(node, "x"), _num(node, "y")
                    if kind == "text":
                        props["font"] = _num(node, "font-size")
                    else:
                        props.update(width=_num(node, "width"), height=_num(node, "height"))
                else:
                    roles.append(kind)
                    continue
                roles.append(kind)
                features.append(dict(x=x, y=y, **props))
        except (ValueError, TypeError, ZeroDivisionError):
            continue
        if roles[0] in ("rect", "image", "oval") and "text" in roles:
            families[tuple(roles)].append(features)
    for family in families.values():
        if len(family) < 3:
            continue
        for axis in ("x", "y"):
            cross = "y" if axis == "x" else "x"
            starts = [row[0][axis] for row in family]
            if (len(set(starts)) != len(family)
                    or len({row[0][cross] for row in family}) != 1):
                continue
            for column in zip(*family):
                for prop in column[0]:
                    if prop == "y" and "font" in column[0]:
                        continue  # Wrapping can move the first baseline.
                    values = [round(cell[prop] - (start if prop == axis else 0), 3)
                              for cell, start in zip(column, starts)]
                    mode, count = Counter(values).most_common(1)[0]
                    if count != len(values)-1:
                        continue
                    threshold = (1 if prop in ("x", "y") else abs(mode)*.04)
                    if max(abs(x-mode) for x in values) > threshold:
                        issues["alignment" if prop in ("x", "y") else prop] += 1
            if len(starts) >= 4:
                ordered = sorted(starts)
                # A structurally different row in the same lane is not empty space.
                if any(ordered[0] < p < ordered[-1] for p in anchors[axis, family[0][0][cross]].difference(starts)):
                    continue
                gaps = [round(b-a, 2) for a, b in zip(ordered, ordered[1:])]
                step, count = Counter(gaps).most_common(1)[0]
                if count == len(gaps)-1 and max(abs(g-step) for g in gaps) > max(1, step*.04):
                    issues["spacing"] += 1
    return dict(issues)


def _peers(root, sources):
    """Match independent sibling panels, never infer equivalence from proximity alone."""
    for group in root.findall(SVG + "g"):
        if len(group) > 256 or not _plain(group) or any(k.startswith("data-") for k in group.attrib):
            continue
        if any(any(k.startswith(("data-native", "data-chart")) for k in child.attrib) for child in group):
            continue
        panels = []
        for elem in group:
            if elem.tag == SVG + "rect" and _plain(elem):
                panels.append(elem)
            if elem.tag not in (SVG + "ellipse", SVG + "circle") or not _plain(elem):
                continue
            source = sources.get(elem.get("id"), {})
            geom = source.get("geometry") or {}
            if (source.get("preset") != "ellipse" or source.get("customGeometry")
                    or not geom.get("cx") or geom.get("cx") != geom.get("cy")):
                continue
            try:
                cx, cy = _num(elem, "cx"), _num(elem, "cy")
                rx, ry = ((_num(elem, "r"),) * 2 if elem.tag == SVG + "circle"
                          else (_num(elem, "rx"), _num(elem, "ry")))
                if min(rx, ry) <= 0:
                    continue
                containing = []
                for panel in panels:
                    x, y, w, h = (_num(panel, k) for k in ("x", "y", "width", "height"))
                    if x <= cx-rx and cx+rx <= x+w and y <= cy-ry and cy+ry <= y+h:
                        containing.append((panel, x, y, w, h))
                if len(containing) != 1:
                    continue
                panel, x, y, w, h = containing[0]
                inside = [t for t in group if t.tag == SVG+"text"
                          and abs(_num(t, "x")-cx) < rx and abs(_num(t, "y")-cy) < ry]
                if len(inside) != 2 or any(not _plain(t) or t.get("text-anchor") != "middle"
                                           or _num(t, "x") != cx for t in inside):
                    continue
                heading, label = sorted(inside, key=lambda t: _num(t, "y"))
                if (not all(t.get("id") for t in inside) or len(heading) or not heading.text or not len(label) or label.text
                        or min(_num(t, "font-size") for t in inside) <= 0
                        or any(t.tag != SVG+"tspan" or len(t) or set(t.attrib) != {"x", "y"}
                               or _num(t, "x") != cx or not t.text or (t.tail or "").strip() for t in label)):
                    continue
                if any(c.tag not in {SVG+"text", SVG+"rect", SVG+"ellipse", SVG+"circle"}
                       or not _plain(c) for c in list(group)[list(group).index(panel):]):
                    continue
                key = (geom["cx"], w, h, elem.get("fill"), elem.get("stroke"),
                       tuple((t.get("font-family"), t.get("font-weight")) for t in inside),
                       tuple(c.tag if c.tag != SVG+"ellipse" else SVG+"circle" for c in group),
                       list(group).index(panel), list(group).index(elem))
                layout = (rx, ry, cx-x, cy-y, _num(heading, "font-size"), _num(label, "font-size"))
                yield key, layout, (elem, heading, label, x, y)
            except (ValueError, TypeError):
                continue


def _bounds(node, text, size):
    font = measure_font(node.get("font-family"), node.get("font-weight", "400"), 100)
    left, top, right, bottom = font.getbbox(text, anchor="ms")
    return max(-left, right)*size/100, top*size/100, bottom*size/100


def _fit(heading, label, radius, title_size, size):
    """Keep every character including original line separators. Only split plain spans."""
    spans = list(label)
    if len(spans) < 2 or len(spans) > 6:
        return None
    pitch = _num(spans[1], "y") - _num(spans[0], "y")
    gap = _num(spans[0], "y") - _num(heading, "y")
    if not size <= pitch <= size*2 or gap <= 0:
        return None
    limit = radius * .92
    lines = []
    for span in spans:
        if len(span.text) > 128:
            return None
        if _bounds(label, span.text, size)[0] <= limit:
            lines.append(deepcopy(span))
            continue
        breaks = [m.end() for m in re.finditer(r"\s+", span.text) if 0 < m.start() and m.end() < len(span.text)]
        if not breaks:
            return None
        cut = min(breaks, key=lambda i: max(_bounds(label, part, size)[0]
                                            for part in (span.text[:i], span.text[i:])))
        first, second = deepcopy(span), deepcopy(span)
        first.text, first.tail, second.text = span.text[:cut], None, span.text[cut:]
        lines.extend((first, second))
    bounds = [_bounds(heading, heading.text, title_size)] + [_bounds(label, t.text, size) for t in lines]
    offsets = [0] + [gap + i*pitch for i in range(len(lines))]
    center = (bounds[0][1] + offsets[-1] + bounds[-1][2])/2
    last = -radius
    for (half, top, bottom), offset in zip(bounds, offsets):
        y = offset - center
        if y+top <= last or hypot(half, max(abs(y+top), abs(y+bottom))) > limit:
            return None
        last = y + bottom
    return lines, [v-center for v in offsets]


def _apply_badge(shape, heading, label, cx, cy, radius, title_size, fit):
    lines, offsets = fit
    shape.tag = SVG+"circle"
    del shape.attrib["rx"], shape.attrib["ry"]
    shape.set("r", str(radius))
    shape.set("cx", str(cx))
    heading.set("font-size", str(title_size))
    label[:] = lines
    for node, offset in zip([heading, *lines], offsets):
        node.set("x", str(cx))
        node.set("y", str(cy+offset))
    label.set("x", heading.get("x"))
    label.set("y", lines[0].get("y"))


def normalize_peers(root, bindings, blocks, *, flat=False):
    """Return text-free diagnostics. Require a strict majority and a unique outlier."""
    shapes = {b.source_block_id: b.payload for b in blocks if b.kind == "shape"}
    sources = {b["element_id"]: shapes[b["source_id"]] for b in bindings if b["source_id"] in shapes}
    groups = defaultdict(list)
    for key, layout, nodes in _peers(root, sources):
        groups[key].append((layout, nodes))
    counts = Counter()
    for peers in groups.values():
        if len(peers) < 3:
            continue
        target, support = Counter(layout for layout, _ in peers).most_common(1)[0]
        if support == len(peers):
            continue
        counts["detected"] += 1
        if support != len(peers)-1 or target[0] != target[1]:
            continue
        origins = [nodes[-2:] for _, nodes in peers]
        if len(set(origins)) != len(peers) or not any(len(set(axis)) == 1 for axis in zip(*origins)):
            continue
        current, (shape, heading, label, x, y) = next(p for p in peers if p[0] != target)
        r, _, dx, dy, title_size, size = target
        # A smaller disk inside the original ellipse cannot collide with adjacent marks.
        if (current[0] == current[1] or min(current[:2]) < r or size != current[5]
                or abs(current[3]-dy) > 1e-6 or abs(current[2]-dx)+r > current[0]
                or current[0] <= current[1] or max(current[:2]) > 1.5*r or len(heading.text) > 128):
            continue
        # Maximize the ellipse equation on the translated circle boundary.
        a, b = current[:2]
        shift = abs(current[2]-dx)
        t = min(1., shift*b*b / (r*(a*a-b*b)))
        if ((shift+r*t)/a)**2 + (r/b)**2*(1-t*t) > 1:
            continue
        try:
            fit = _fit(heading, label, r, title_size, size)
        except (ValueError, OSError, TypeError):
            continue
        if fit is None:
            continue
        _apply_badge(shape, heading, label, x+dx, y+dy, r, title_size, fit)
        counts["corrected"] += 1
    if flat:
        # Keep the proven grouped fit (including heading-size consensus) first.
        # Rescan only remaining elongated badges so overlapping lanes count once.
        from .peer_components import badge_peers
        remaining = Counter(badge_peers(root, bindings, shapes))
        if counts["corrected"]:
            remaining["detected"] += counts["corrected"]
            remaining["corrected"] += counts["corrected"]
        return dict(remaining)
    return dict(counts)
