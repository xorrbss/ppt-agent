"""Small, source-conserving edits to repeated components, before receipt sealing."""
from collections import Counter, defaultdict, namedtuple
from math import hypot, isclose, isfinite
import re

from .peer_layout import SVG, _apply_badge, _bounds, _fit, _num, _plain


def _consensus(rows):
    """Require just one outlier in a repeated lane."""
    if len(rows) < 3:
        return None
    majority, support = Counter(key for key, _ in rows).most_common(1)[0]
    if support != len(rows)-1:
        return None
    return majority, next(item for key, item in rows if key != majority)


def _box(node):
    x, y, w, h = (_num(node, k) for k in ("x", "y", "width", "height"))
    if min(w, h) <= 0:
        raise ValueError
    return x, y, w, h


def _disjoint(intervals):
    ordered = sorted(intervals)
    return all(a[1] <= b[0] for a, b in zip(ordered, ordered[1:]))


_Badge = namedtuple("_Badge", "panel box shape texts layout")


def _oval(node):
    cx, cy = _num(node, "cx"), _num(node, "cy")
    rx, ry = ((_num(node, "r"),)*2 if node.tag == SVG+"circle"
              else (_num(node, "rx"), _num(node, "ry")))
    if min(rx, ry) <= 0:
        raise ValueError
    return cx, cy, rx, ry


def _badge_lanes(root, bound):
    """Identify local panels without moving nodes. An outer frame is not a row."""
    lanes = defaultdict(list)
    for parent in [root, *root.findall(SVG+"g")]:
        if len(parent) > 512:
            continue
        panels = []
        for i, shape in enumerate(parent):
            try:
                if shape.tag == SVG+"rect":
                    panels.append((shape, _box(shape)))
                if shape.tag not in (SVG+"ellipse", SVG+"circle") or shape.get("id") not in bound:
                    continue
                cx, cy, rx, ry = _oval(shape)
            except (ValueError, TypeError):
                continue
            texts = parent[i+1:i+3]
            for panel, box in panels:
                x, y, w, h = box
                if not (x <= cx-rx and cx+rx <= x+w and y <= cy-ry and cy+ry <= y+h):
                    continue
                badge = _Badge(panel, box, shape, texts, (rx, ry, cx-x, cy-y))
                for horizontal in (True, False):
                    lanes[horizontal, y if horizontal else x, w, h].append(badge)
    for (horizontal, _, w, h), lane in lanes.items():
        if len({item.panel for item in lane}) < 3:
            continue
        starts = [item.box[0 if horizontal else 1] for item in lane]
        yield lane, _disjoint((v, v+(w if horizontal else h)) for v in starts)


def _badge_style(item, sources, bound):
    shape = item.shape
    source = sources[bound[shape.get("id")]["source_id"]]
    geom = source.get("geometry") or {}
    diameter = geom.get("cx")
    if (source.get("preset") != "ellipse" or source.get("customGeometry")
            or type(diameter) not in (float, int) or not isfinite(diameter)
            or diameter <= 0 or diameter != geom.get("cy") or source.get("inherited")
            or any(geom.get(k) for k in ("rotation", "flipH", "flipV"))
            or shape.get("fill") in (None, "none", "transparent")
            or shape.get("stroke", "none") != "none" or len(shape)
            or "r" in shape.attrib and shape.tag == SVG+"ellipse"):
        raise ValueError
    heading, label = item.texts
    if (len(heading) or not heading.text or len(heading.text) > 128 or label.text
            or not 2 <= len(label) <= 6):
        raise ValueError
    cx, cy, _, ry = _oval(shape)
    style = []
    for text in item.texts:
        if (text.tag != SVG+"text" or bound[text.get("id")].get("kind", "text") != "text"
                or text.get("text-anchor") != "middle" or _num(text, "x") != cx
                or abs(_num(text, "y")-cy) >= ry or _num(text, "font-size") <= 0):
            raise ValueError
        style.append((text.get("font-family"), text.get("font-weight", "400"), _num(text, "font-size")))
    for line in label:
        if (line.tag != SVG+"tspan" or len(line) or set(line.attrib) != {"x", "y"}
                or _num(line, "x") != cx or abs(_num(line, "y")-cy) >= ry
                or not line.text or (line.tail or "").strip()):
            raise ValueError
    return diameter, shape.get("fill"), tuple(style)


def _mark_bounds(node):
    """Conservative paint bounds for simple siblings. Unknown geometry vetoes a move."""
    if node.tag in (SVG+"rect", SVG+"image"):
        x, y, w, h = _box(node)
        yield x, y, x+w, y+h
    elif node.tag in (SVG+"ellipse", SVG+"circle"):
        x, y, rx, ry = _oval(node)
        yield x-rx, y-ry, x+rx, y+ry
    elif node.tag in (SVG+"polygon", SVG+"polyline"):
        values = list(map(float, node.get("points", "").replace(",", " ").split()))
        if len(values) % 2 or not all(map(isfinite, values)):
            raise ValueError
        xs, ys = values[::2], values[1::2]
        yield min(xs), min(ys), max(xs), max(ys)
    elif node.tag == SVG+"line":
        x, y, u, v = (_num(node, k) for k in ("x1", "y1", "x2", "y2"))
        yield min(x, u), min(y, v), max(x, u), max(y, v)
    elif node.tag == SVG+"text":
        if len(node) and (node.text or "").strip():
            raise ValueError
        for line in list(node) or [node]:
            if line is not node and (line.tag != SVG+"tspan" or len(line) or (line.tail or "").strip()
                                     or set(line.attrib)-{"x", "y", "font-size", "font-weight", "fill"}):
                raise ValueError
            x, y = _num(line, "x"), _num(line, "y")
            size = _num(line if "font-size" in line.attrib else node, "font-size")
            if size <= 0 or not line.text or len(line.text) > 256:
                raise ValueError
            face = dict(node.attrib, **line.attrib)
            half, top, bottom = _bounds(face, line.text, size)
            anchor = node.get("text-anchor", "start")
            center = x + {"start": half, "middle": 0, "end": -half}[anchor]
            yield center-half, y+top, center+half, y+bottom
    else:
        raise ValueError


def _clear_badge(root, item, lane):
    # The new disk stays in the old bounding box, but a translated disk can
    # extend beyond the old curved edge. Require the entire box to be clear.
    cx, cy, rx, ry = _oval(item.shape)
    panel = item.panel
    x, y, w, h = item.box
    inset = max(float(panel.get("rx", 0)), float(panel.get("ry", 0)))
    # Test the nearest rounded corner using the larger radius on both axes.
    margin_x = min(cx-x, x+w-cx)-rx
    margin_y = min(cy-y, y+h-cy)-ry
    shield = (re.fullmatch(r"#(?:[0-9a-fA-F]{3}){1,2}", panel.get("fill", ""))
              and all(float(panel.get(k, 1)) == 1 for k in ("opacity", "fill-opacity"))
              and 0 <= inset <= min(w, h)/2
              and hypot(max(0, inset-margin_x), max(0, inset-margin_y)) <= inset)
    before = True
    for node in root.iter():
        if (not _plain(node) or any(k.startswith(("data-native", "data-chart")) for k in node.attrib)
                or node.tag == SVG+"g" and set(node.attrib)-{"id"}
                or any(k in node.attrib for k in ("dominant-baseline", "baseline-shift", "font-style",
                                                  "word-spacing", "direction", "alignment-baseline",
                                                  "marker-start", "marker-mid", "marker-end"))):
            return False
        if node is item.panel:
            before = False
            continue
        if node in (root, item.shape, *item.texts) or node.tag in (SVG+"g", SVG+"tspan"):
            continue
        pad = 0 if node.get("stroke", "none") == "none" else float(node.get("stroke-width", 1))
        if not isfinite(pad) or pad < 0:
            return False
        for l, t, r, b in _mark_bounds(node):
            if r+pad < cx-rx or l-pad > cx+rx or b+pad < cy-ry or t-pad > cy+ry:
                continue
            # Only a shared backdrop painted behind the opaque panels is safe.
            if before and shield and node.tag in (SVG+"rect", SVG+"image") and all(
                    l <= x and t <= y and x+w <= r and y+h <= b for x, y, w, h in (p.box for p in lane)):
                continue
            return False
    return True


def _correct_badge(root, lane, target, item, sources, bound):
    r, _, dx, dy = target
    a, b, old_x, old_y = item.layout
    if (r != target[1] or not b < a <= 1.5*r or b < r
            or old_y != dy or abs(old_x-dx)+r > a):
        return False
    if len({_badge_style(p, sources, bound) for p in lane}) != 1:
        return False
    heading, label = item.texts
    fit = _fit(heading, label, r, _num(heading, "font-size"), _num(label, "font-size"))
    if fit is None or not _clear_badge(root, item, lane):
        return False
    x, y = item.box[:2]
    _apply_badge(item.shape, heading, label, x+dx, y+dy, r, heading.get("font-size"), fit)
    return True


def badge_peers(root, bindings, shapes=None):
    """Without source payloads only report remaining elongated badge candidates."""
    records = [b for b in bindings if isinstance(b, dict) and b.get("element_id")]
    bound = {b["element_id"]: b for b in records}
    lanes = list(_badge_lanes(root, bound))
    membership = Counter(p.shape for lane, _ in lanes for p in lane)
    found, corrected = set(), set()
    ids = [n.get("id") for n in root.iter() if n.get("id")]
    source_ids = {b.get("source_id") for b in records if b.get("source_id")}
    unique = len(ids) == len(set(ids)) and len(bound) == len(records) == len(source_ids)
    for lane, disjoint in lanes:
        elongated = {p.shape for p in lane if p.layout[0] > p.layout[1]}
        if (not elongated or not any(p.layout[0] == p.layout[1] for p in lane)
                or not any(p.texts and p.texts[0].tag == SVG+"text" for p in lane)):
            continue
        found.update(elongated)
        result = _consensus([(p.layout, p) for p in lane])
        if (shapes is None or not result or not unique or not disjoint
                or any(membership[p.shape] != 1 for p in lane)):
            continue
        try:
            if _correct_badge(root, lane, *result, shapes, bound):
                corrected.add(result[1].shape)
        except (ValueError, TypeError, KeyError, OSError, OverflowError):
            continue
    return {k: len(v) for k, v in (("detected", found), ("corrected", corrected),
                                  ("uncorrected", found-corrected)) if v}


def _icons(root, sources):
    # Only source-identical dimensions on a common lane. Never infer the size
    # of a chart mark, crop an image, or stretch an asset to fill its box.
    lanes = defaultdict(list)
    for node in root.findall(SVG + "image"):
        data = sources.get(node.get("id"))
        if not data or not _plain(node) or any(k.startswith("data-") for k in node.attrib):
            continue
        if node.get("preserveAspectRatio", "xMidYMid meet") not in ("xMidYMid meet", "xMidYMid"):
            continue
        geometry = data.get("geometry") or {}
        sw, sh = geometry.get("cx"), geometry.get("cy")
        if not all(type(v) in (int, float) and v > 0 for v in (sw, sh)):
            continue
        crop = data.get("crop")
        if crop is not None and (not isinstance(crop, dict) or any(v != 0 for v in crop.values())):
            continue
        if data.get("inherited") or any(geometry.get(k) for k in ("rotation", "flipH", "flipV")):
            continue
        try:
            x, y, w, h = _box(node)
        except (TypeError, ValueError):
            continue
        for horizontal in (True, False):
            lane = (sw, sh, horizontal, y+h/2 if horizontal else x+w/2)
            lanes[lane].append(((w, h), (node, x, y, w, h)))
    pending = defaultdict(set)
    for (sw, sh, horizontal, _), rows in lanes.items():
        result = _consensus(rows)
        if not result or not _disjoint((x, x+w) if horizontal else (y, y+h)
                                       for _, (_, x, y, w, h) in rows):
            continue
        (tw, th), (node, x, y, w, h) = result
        if not isclose(tw/th, sw/sh, rel_tol=.01):
            continue
        # Restrict to one-axis drift. A proportionally larger icon may be intentional.
        if not (tw <= w <= tw*1.2 and th <= h <= th*1.2 and (tw == w or th == h)):
            continue
        pending[node].add((x+(w-tw)/2, y+(h-th)/2, tw, th))
    changed = 0
    for node, targets in pending.items():
        if len(targets) == 1:
            for attr, value in zip(("x", "y", "width", "height"), targets.pop()):
                node.set(attr, str(value))
            changed += 1
    return changed


def _cards(root):
    """Only simple aligned cards with unbound backgrounds and measured centered text."""
    lanes = defaultdict(list)
    for group in root.findall(SVG + "g"):
        if not 3 <= len(group) <= 64 or group.attrib or group[0].tag != SVG+"rect":
            continue
        if any(not _plain(n) or n.tag not in (SVG+"rect", SVG+"text", SVG+"line")
               or any(k.startswith("data-") for k in n.attrib) for n in group):
            continue
        if group[0].get("id") or group[0].get("fill") in (None, "none", "transparent"):
            continue
        texts = [n for n in group if n.tag == SVG+"text"]
        if len(texts) < 2 or any(t.get("text-anchor") != "middle" for t in texts):
            continue
        try:
            x, y, w, h = _box(group[0])
            style = tuple((t.get("font-family"), t.get("font-weight"), _num(t, "font-size")) for t in texts)
            # Major axes, typography and the complete sibling structure must agree.
            key = (tuple(n.tag for n in group), style, y, h, group[0].get("rx"))
            lanes[key].append((group, x, y, w, h, texts))
        except (TypeError, ValueError):
            continue
    changed = 0
    for cards in lanes.values():
        if len(cards) < 3 or not _disjoint((x, x+w) for _, x, _, w, _, _ in cards):
            continue
        widths = Counter(card[3] for card in cards)
        target, votes = widths.most_common(1)[0]
        if votes < len(cards)-1:
            continue
        try:
            off_center = {g for g, x, _, _, _, texts in cards if not _centered(texts, x+target/2)}
        except (TypeError, ValueError):
            continue
        for group, x, y, w, h, texts in cards:
            if (w == target and group not in off_center) or not target <= w <= 1.1*target:
                continue
            # A shared center must already be attested by the other panels.
            try:
                if off_center - {group}:
                    continue
                center = x+target/2
                changes = []
                for node in group:
                    if node.tag == SVG+"rect":
                        nx, ny, nw, nh = _box(node)
                        if nx != x or nw not in (target, w) or ny < y or ny+nh > y+h:
                            raise ValueError
                        if nw != target:
                            if node.get("id"):
                                raise ValueError
                            changes.append((node, "width", target))
                    elif node.tag == SVG+"line":
                        if not all(x <= _num(node, a) <= x+target for a in ("x1", "x2")):
                            raise ValueError
                    else:
                        fs = _num(node, "font-size")
                        if fs <= 0 or abs(_num(node, "x")-center) > min(fs, target*.05):
                            raise ValueError
                        if len(node) and ((node.text or "").strip() or any(
                                t.tag != SVG+"tspan" or len(t) or set(t.attrib) != {"x", "y"}
                                or (t.tail or "").strip() for t in node)):
                            raise ValueError
                        for line in list(node) or [node]:
                            if not line.text or len(line.text) > 256 or _num(line, "x") != _num(node, "x"):
                                raise ValueError
                            half, top, bottom = _bounds(node, line.text, fs)
                            baseline = _num(line, "y")
                            if half+fs*.4 > target/2 or baseline+top < y or baseline+bottom > y+h:
                                raise ValueError
                        if _num(node, "x") != center:
                            changes.extend((t, "x", center) for t in [node, *node])
            except (ValueError, TypeError, OSError):
                continue
            if changes:
                for node, attr, value in changes:
                    node.set(attr, str(value))
                changed += 1
    return changed


def _centered(texts, center):
    return all(abs(_num(t, "x")-center) < .01 for t in texts)


def fit_components(root, bindings, blocks):
    images = {b.source_block_id: b.payload for b in blocks if b.kind == "image"}
    sources = {b["element_id"]: images[b["source_id"]] for b in bindings if b["source_id"] in images}
    return {"cards": _cards(root), "icons": _icons(root, sources)}


def dense_pages(pages):
    """Spot upper outliers using existing browser-measured text area, never character count."""
    from math import isfinite
    from statistics import quantiles

    ratios = {}
    for index, (payload, _) in enumerate(pages):
        measure = (payload.get("quality") or {}).get("physical_readability")
        if not isinstance(measure, dict) or measure.get("measurement_complete") is not True:
            continue
        ratio = measure.get("text_area_ratio")
        if type(ratio) in (float, int) and isfinite(ratio) and ratio > 0:
            ratios[index] = ratio
    if len(ratios) < 4:
        return set()
    q1, _, q3 = quantiles(ratios.values(), n=4, method="inclusive")
    return {idx for idx, ratio in ratios.items() if ratio > q3 + 1.5*(q3-q1)}
