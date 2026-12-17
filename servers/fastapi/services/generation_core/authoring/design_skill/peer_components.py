"""Small, source-conserving edits to repeated components, before receipt sealing."""
from collections import Counter, defaultdict
from math import isclose

from .peer_layout import SVG, _bounds, _num, _plain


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
