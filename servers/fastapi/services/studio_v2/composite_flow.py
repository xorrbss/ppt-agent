"""Reflow diagrams only when repeated edges and content ownership agree."""
from __future__ import annotations

from statistics import median

from .composite_objects import _color, _picture, _plain
from .composition import _bands, _bottom, _right
from .design import _NoRoom, _wrap


def _center_in(item, box):
    return (box["x"] <= item["x"] + item["w"] / 2 <= _right(box)
            and box["y"] <= item["y"] + item["h"] / 2 <= _bottom(box))


def _matrix(items, kind, w, h):
    """Look for aligned, separated cells. Never absorb native table rows."""
    tol = w / 400
    cells = [s for s in items if s["kind"] == kind and w * .075 <= s["w"] < w * .6
             and h * .035 <= s["h"] < h * .25 and (kind != "text" or s.get("fill"))]
    if kind == "shape":
        cells = [s for s in cells if not any(b["w"] > s["w"] and b["h"] > s["h"]
                                             and _center_in(s, b) for b in cells)]
    rows = []
    for band in _bands(cells, tol):
        if len(band) < 3 or max(map(_bottom, band)) - min(map(_bottom, band)) > tol:
            continue
        if any(_right(a) >= b["x"] for a, b in zip(band, band[1:])):
            continue
        if rows and (len(rows[-1]) != len(band)
                     or any(abs(a[k] - b[k]) > tol for a, b in zip(rows[-1], band)
                            for k in ("x", "w"))
                     or not 0 <= band[0]["y"] - _bottom(rows[-1][0]) <= h * .04):
            if len(rows) >= 3:
                break
            rows = []
        rows.append(band)
    if len(rows) >= 3:
        return rows


def _stack(c, texts, box, color, size, *, anchor="middle", bold=False, secondary=None):
    """Lay out a whole stack using measured line counts, sharing spare height."""
    x, y, w, h = box
    for px in range(size, 13, -1):
        heights = []
        for i, text in enumerate(texts):
            font = max(14, px - 2) if i else px
            chunks = getattr(c, "wrap", _wrap)(text, font, bold or i == 0, w, int(h / (1.32 * font)))
            if not chunks:
                break
            heights.append((font, len(chunks) * 1.32 * font + .1, len(chunks)))
        else:
            used = sum(v[1] for v in heights)
            if used > h:
                continue
            gap = min(6, h * .05, (h - used) / max(1, len(texts) - 1))
            used += gap * (len(texts) - 1)
            top = y + (h - used) / 2
            for i, (text, (font, height, lines)) in enumerate(zip(texts, heights)):
                ink = secondary if i and secondary else color
                c.text(text, x, top, w, height, font, ink, bold or i == 0, anchor,
                       lines=lines, minimum=font)
                top += height + gap
            return
    raise _NoRoom


def _arrow(c, x, y, size, color):
    c.parts.append(f'<path d="M {x-size} {y-size} L {x} {y-size} L {x+size} {y} '
                   f'L {x} {y+size} L {x-size} {y+size} L {x} {y} Z" fill="{color}"/>')


def _lanes(contents):
    """Split side-by-side groups, allowing a caption that spans all groups."""
    left = min(s["x"] for s in contents)
    width = max(map(_right, contents)) - left
    captions = [s for s in contents if s["kind"] == "text" and s["w"] > width * .85
                and all(_bottom(other) <= s["y"] for other in contents if other is not s)]
    lanes = []
    for s in sorted((s for s in contents if s not in captions), key=lambda s: s["x"]):
        if not lanes or s["x"] >= max(map(_right, lanes[-1])) - 1:
            lanes.append([])
        lanes[-1].append(s)
    return [sorted(lane, key=lambda s: s["y"]) for lane in lanes], captions


def _panel_box(c, x, y, w, h, fill, edge=None, *, radius=5):
    stroke = f' stroke="{edge}" stroke-width="1"' if edge else ''
    c.parts.append(f'<rect x="{x+.5:.2f}" y="{y+.5:.2f}" width="{w-1:.2f}" '
                   f'height="{h-1:.2f}" rx="{radius}" fill="{fill}"{stroke}/>')


def _share_width(widths, preferred):
    """Borrow only unused space. Keep the original proportions for very long labels."""
    spare = [min(w * .20, max(0., w - need)) for w, need in zip(widths, preferred, strict=True)]
    wants = [min(w * .35, max(0., need - w)) for w, need in zip(widths, preferred, strict=True)]
    offered, requested = sum(spare), sum(wants)
    if not offered or not requested:
        return widths
    moved = min(offered, requested)
    return [w + moved * (want / requested - give / offered)
            for w, want, give in zip(widths, wants, spare, strict=True)]


def _natural_width(c, texts, size):
    """Width before discretionary wrapping, using the same weights as _stack."""
    return max((c.advance(line, size if not i else max(14, size - 2), not i)
                for i, text in enumerate(texts) for line in text.split("\n")), default=0.)


def _result_widths(c, cells, last_column, width):
    """Align paired result rails. Let narrative copy wrap before short metric labels."""
    pairs = [lanes for i, j, _, _, lanes, _ in cells if i and j == last_column]
    if not pairs or any(len(pair) != 2 for pair in pairs):
        return None
    preferred = [0., 0.]
    for pair in pairs:
        if any(s["kind"] != "text" for lane in pair for s in lane):
            return None
        main, metric = ([_plain(s["text"]) for s in lane] for lane in pair)
        if not _is_metric(metric, 1, True):
            return None
        preferred[0] = max(preferred[0], _natural_width(c, main[:1], 18) + 2)
        preferred[1] = max(preferred[1], _natural_width(c, metric[:1], 32) + 2,
                           _natural_width(c, metric[1:], 18) + 2)
    weights = [median(max(s["w"] for s in lane) for lane in column)
               for column in zip(*pairs, strict=True)]
    space = width - 3 * min(10, width * .022)
    return _share_width([space * weight / sum(weights) for weight in weights], preferred)


def _is_metric(labels, index, registered):
    return len(labels[0]) <= 5 and (any(t.isdigit() for t in labels[0])
                                   or (registered and index and len(labels) > 1))


def _support_ink(ink, fill):
    """Keep the theme tint where small secondary labels have enough contrast."""
    from .source_theme import _luminance, _mix

    background = _luminance(fill) + .05
    target = "#FFFFFF" if background < .23 else "#000000"
    for step in range(6):
        candidate = _mix(ink, target, step / 5)
        value = _luminance(candidate) + .05
        if max(value, background) >= 5 * min(value, background):
            return candidate
    return target


def _panels(c, p, rows, content, bounds, focus, flow, *, emphasized=None):
    # A short header band above similarly sized multi-object panels.
    if rows[0][0]["h"] > median(row[0]["h"] for row in rows[1:]) * .65:
        return set()
    cells = []
    for i, row in enumerate(rows):
        for j, box in enumerate(row):
            members = [s for s in content if _center_in(s, box)]
            if not members or (not i and (len(members) != 1 or members[0]["kind"] != "text")):
                return set()
            lanes, captions = _lanes(members) if i else ([[members[0]]], [])
            if not lanes or any(sum(s["kind"] == "image" for s in lane) > 1 for lane in lanes):
                return set()
            cells.append((i, j, box, members, lanes, captions))

    assignments = [s["id"] for _, _, _, members, _, _ in cells for s in members]
    if len(set(assignments)) != len(assignments):
        return set()
    registered = emphasized is not None
    improve = registered and getattr(c, "adaptive_v2", False)
    if registered:
        from .source_theme import _mix

        if set(assignments) != {s["id"] for s in content}:
            return set()
        edge = _mix(p.blue, "#FFFFFF", .82)
        light = _mix(p.blue, "#FFFFFF", .55)
        supporting = _support_ink(_mix(p.blue, "#FFFFFF", .84), p.navy) if improve else light
        warm_ink = _support_ink(p.strong, p.highlight) if improve else p.strong
    result_widths = (_result_widths(c, cells, len(rows[0])-1, bounds(rows[0][-1])[2])
                     if improve else None)
    consumed = set()
    for i, j, box, members, lanes, captions in cells:
        x, y, w, h = bounds(box)
        last = j == len(rows[i]) - 1
        selected = any(s["id"] == focus for s in [box, *members])
        fill = p.navy if last or (not i and not j) else p.blue if not i else (
            p.highlight if selected else p.stripe if i % 2 else p.tint)
        if registered:
            warm = i in emphasized or selected
            if not i:
                fill = p.navy
            elif last:
                fill = p.highlight if warm else p.navy
            else:
                fill = p.stripe if captions else "#FFFFFF"
            outline = p.accent if warm else edge
            _panel_box(c, x, y, w, h, fill, outline if i and (not last or warm) else None)
            if i and not j:
                c.rect(x, y + 1, 4, h - 2, p.accent if warm else p.blue)
        else:
            c.rect(x, y, w, h, fill)
        consumed.update(s["id"] for s in members)
        if not i:
            if selected:
                c.rect(x, y + h - 3, w, 3, p.accent)
            _stack(c, [_plain(members[0]["text"])], (x + 8, y, w - 16, h), "#FFFFFF", 18)
            continue
        if selected and not registered:
            c.rect(x, y, 5, h, p.accent)
        if not last and flow:
            gap = (bounds(rows[i][j + 1])[0] - x - w if registered
                   else rows[i][j + 1]["x"] - _right(box))
            _arrow(c, x + w + gap / 2, y + h / 2, min(8, gap * .36), p.blue)
        color = "#FFFFFF" if last else p.ink
        if registered and last and warm:
            color = warm_ink
        if captions:
            ch = h * .21
            _stack(c, [_plain(s["text"]) for s in captions], (x+6, y+h-ch, w-12, ch),
                   p.accent if last else p.blue, 15)
            h -= ch
        widths = [max(s["w"] for s in lane) for lane in lanes]
        gap = min(10, w * .022)
        cursor = x + gap
        for k, (lane, weight) in enumerate(zip(lanes, widths)):
            span = (result_widths[k] if result_widths and last else
                    (w - (len(lanes) + 1) * gap) * weight / sum(widths))
            images = [s for s in lane if s["kind"] == "image"]
            labels = [_plain(s["text"]) for s in lane if s["kind"] == "text"]
            top, room = y + 1, h - 2
            badge = images and lane[0]["kind"] == "text"
            if registered and captions:
                _panel_box(c, cursor, top + 3, span, room - 4, "#FFFFFF", edge, radius=4)
                top, room = top + 5, room - 7
            if registered and last and k:
                c.line(cursor-gap/2, top+room*.19, cursor-gap/2, top+room*.81,
                       p.accent if warm else light, 1)
            if images:
                # Reserve real line heights first. Keep the picture fully inside its lane.
                needed = 0
                for index, label in enumerate(labels):
                    lines = getattr(c, "wrap", _wrap)(label, 14, index == 0, span, int(room / 18.48))
                    if not lines:
                        raise _NoRoom
                    needed += 18.48 * len(lines) + .2
                side = min(span * .83, room * (.52 if badge else .37), room - needed - 4)
                if side < 8:
                    raise _NoRoom
                if badge and registered:
                    fill = p.strong if warm else p.blue
                    face = min(span - 4, room - needed - 10)
                    if face < 12:
                        raise _NoRoom
                    diameter = min(face, room * .5)
                    badge_height = min(room - diameter - 6, max(26, needed + 4))
                    by = top + (room - badge_height - diameter - 6) / 2
                    _panel_box(c, cursor, by, span, badge_height, fill, radius=badge_height/2)
                    cx, cy = cursor + span/2, by + badge_height + 6 + diameter/2
                    c.parts.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{diameter/2:.2f}" fill="{fill}"/>')
                    side = diameter * .64
                    iy = cy - side/2
                    top, room = by, badge_height
                elif badge:
                    c.rect(cursor, y + 1, span, h - 2, p.strong if selected else p.blue)
                    iy = top + room - side - 2
                    room = iy - top - 2
                else:
                    iy = top + 2
                    top = iy + side + 2
                    room = y + h - top - (3 if registered and captions else 1)
                _picture(c, images[0], (cursor + (span-side)/2, iy, side, side))
            if labels:
                metric = last and _is_metric(labels, k, registered)
                if metric:
                    metric_ink = (p.strong if warm else light) if registered else p.accent
                    c.text(labels[0], cursor, top, span, room * .48, 32, metric_ink, True,
                           "middle", minimum=14)
                    top, room, labels = top + room * .48, room * .52, labels[1:]
                if labels:
                    _stack(c, labels, (cursor, top, span, room),
                           "#FFFFFF" if images and badge else color, 16 if images else 18,
                       anchor="start" if not images and (not last or (registered and not k))
                       and len(labels) > 1 else "middle",
                       secondary=supporting if registered and last and not warm and not k else None)
            if captions and flow and k < len(lanes) - 1:
                _arrow(c, cursor + span + gap / 2, y + h / 2, gap * .34, p.blue)
            cursor += span + gap
    return consumed


def _ribbon(c, p, steps, captions, rect, focus, flow):
    x, y, width, h = rect
    span = width / len(steps)
    tip = min(span * .09, h * .18) if flow else 0
    for i, (step, caption) in enumerate(zip(steps, captions)):
        left = x + i * span
        right = left + span - 3
        inset = tip if i else 0
        point = tip if i + 1 < len(steps) else 0
        active = focus in (step["id"], caption["id"])
        fill = p.strong if active else p.navy if i % 2 == 0 else p.blue
        mid = y + h / 2
        c.parts.append(f'<path d="M {left} {y} L {right} {y} L {right+point} {mid} '
                       f'L {right} {y+h} L {left} {y+h} L {left+inset} {mid} Z" fill="{fill}"/>')
        _stack(c, [_plain(step["text"]), _plain(caption["text"])],
               (left + inset + 4, y, span - inset - 11, h), "#FFFFFF", 18)


def _layer_widths(c, p, rows, focus, col_w, side_w, side_need):
    """Share the matrix's unused width with its longest columns and adjacent note."""
    preferred = []
    for j, column in enumerate(zip(*rows, strict=True)):
        width = 0.
        for cell in column:
            bold = not j or cell["id"] == focus or _color(cell["fill"], p) == p.highlight
            for line in _plain(cell["text"]).split("\n"):
                width = max(width, c.advance(line, 17, bold))
        preferred.append(width + 15)
    return _share_width([col_w] * len(preferred) + [side_w], [*preferred, side_need])


def _layers(c, p, rows, items, body, focus, flow, body_top):
    """Promote side cards to a summary row and pair each step with its caption."""
    top, bottom = rows[0][0]["y"], _bottom(rows[-1][0])
    left, right = rows[0][0]["x"], _right(rows[0][-1])
    cards = sorted((s for s in items if s["kind"] == "shape" and _right(s) <= left
                    and top - 2 <= s["y"] and _bottom(s) <= bottom + 2
                    and s["w"] > left * .5), key=lambda s: s["y"])
    panels = [s for s in items if s["kind"] == "shape" and s["x"] >= right
              and abs(s["y"] - top) <= 3 and abs(_bottom(s) - bottom) <= 3]
    if len(cards) < 2 or len(panels) != 1:
        return False
    texts = [s for s in body if s["kind"] == "text"]
    below = [s for s in texts if s["y"] >= bottom and s["x"] >= left - 2]
    bands = _bands(below, c.width / 400)
    if len(bands) != 3 or len(bands[0]) != 1:
        return False
    heading, steps, captions = bands
    if len(steps) < 3 or len(captions) != len(steps) or not all(
        s.get("fill") and abs(s["x"] - t["x"]) < s["w"] * .2
        and abs(s["w"] - steps[0]["w"]) <= steps[0]["w"] * .1 for s, t in zip(steps, captions)
    ):
        return False

    summaries = []
    assigned = [s for row in rows for s in row] + below
    for card in cards:
        icons = [s for s in body if s["kind"] == "image" and _center_in(s, card)]
        labels = [s for s in texts if _center_in(s, card)]
        if len(icons) != 1 or not labels:
            return False
        summaries.append((icons[0], labels))
        assigned.extend(icons + labels)
    side = [s for s in texts if _center_in(s, panels[0])]
    note = [s for s in texts if s["y"] >= bottom and s["x"] < left - 2]
    assigned.extend(side + note)
    if not side or sorted(s["id"] for s in assigned) != sorted(s["id"] for s in body):
        return False

    def labels_of(group):
        return [_plain(s["text"]) for s in sorted(group, key=lambda s: s["y"])]

    if hasattr(c, "region"):
        x, y, right_edge, end = c.region
        width, height = right_edge - x, end - y
    else:
        x, y = c.width * .035, body_top
        width, height = c.width - 2*x, c.height * .94 - y
    gap = height * .018
    card_h, ribbon_h, label_h = height * .125, height * .145, height * .06
    card_w = (width + gap) / len(cards) - gap
    for i, (icon, labels) in enumerate(summaries):
        cx = x + i * (card_w + gap)
        active = any(s["id"] == focus for s in [icon, *labels])
        c.rect(cx, y, card_w, card_h, p.highlight if active else p.stripe)
        size = card_h * .64
        cy = y + (card_h - size) / 2
        c.rect(cx + gap, cy, size, size, p.strong if active else p.blue)
        _picture(c, icon, (cx + gap + size*.15, cy + size*.15, size*.7, size*.7))
        _stack(c, labels_of(labels), (cx + 2*gap + size, y, card_w - size - 3*gap, card_h),
               p.ink, 20, anchor="start")

    y += card_h + gap
    table_h = height - card_h - ribbon_h - label_h - 2*gap
    side_w = width * min(.33, max(.22, panels[0]["w"] / (right - left + panels[0]["w"])))
    data_w = width - side_w - gap
    row_h = table_h / len(rows)
    col_w = data_w / len(rows[0])
    columns = None
    if hasattr(c, "region") and getattr(c, "adaptive_v2", False):
        side_need = 33 + max(_natural_width(c, labels_of(side), 21),
                             _natural_width(c, labels_of(note), 18))
        side_need = min(width * .33, max(width * .22, side_need))
        widths = _layer_widths(c, p, rows, focus, col_w, side_w, side_need)
        columns, side_w = widths[:-1], widths[-1]
        data_w = width - side_w - gap
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            if columns:
                cx, cy = x + sum(columns[:j]), y + i * row_h
                col_w = columns[j]
            else:
                cx, cy = x + j * col_w, y + i * row_h
            active = cell["id"] == focus or _color(cell["fill"], p) == p.highlight
            fill = p.highlight if active else (_color(cell["fill"], p) if not j else
                                                p.stripe if i % 2 else p.tint)
            dark = fill in (p.navy, p.blue, p.strong)
            c.rect(cx, cy, col_w - 2, row_h - 2, fill)
            ink = "#FFFFFF" if dark else p.strong if active else p.ink
            c.text(_plain(cell["text"]), cx + 6, cy, col_w - 14, row_h - 2, 17, ink,
                   active or not j, "middle", lines=2, minimum=14)

    sx = x + data_w + gap
    side_h = table_h * .72 if note else table_h
    c.rect(sx, y, side_w, side_h - 2, p.navy)
    side_focus = any(s["id"] == focus for s in side)
    c.rect(sx + 16, y + 14, side_w * (.5 if side_focus else .17), 4, p.accent)
    _stack(c, labels_of(side), (sx + 16, y + 18, side_w - 32, side_h - 24),
           "#FFFFFF", 21, anchor="start")
    if note:
        nh = table_h - side_h - gap
        c.rect(sx, y + side_h + gap, side_w, nh - 2, p.highlight)
        if any(s["id"] == focus for s in note):
            c.rect(sx, y + side_h + gap, 4, nh - 2, p.accent)
        _stack(c, labels_of(note), (sx + 16, y + side_h + gap, side_w - 32, nh - 2),
               p.strong, 18, anchor="start")
    y += table_h + gap
    title_color = p.strong if heading[0]["id"] == focus else p.navy
    c.text(_plain(heading[0]["text"]), x, y, width, label_h, 19, title_color, minimum=14)
    interlocked = all(_right(a) >= b["x"] for a, b in zip(steps, steps[1:]))
    _ribbon(c, p, steps, captions, (x, y + label_h, width, ribbon_h), focus, flow or interlocked)
    return True


def _panel_bounds(region, rows, *, adaptive_v2=False):
    """Share the safe frame area across all columns and rows, including connectors."""
    left, top, right, bottom = region
    gx = min((right - left) * .017, 20)
    gy = min((bottom - top) * .014, 9)
    header = min(40, (bottom - top) * .085)
    if adaptive_v2:
        # Transfer some internal spacing to the final edge before the closing band.
        bottom -= gy * .65
        gy *= .9
    height = (bottom - top - header) / (len(rows)-1) - gy
    width = right - left - gx * (len(rows[0])-1)
    scale = width / sum(cell["w"] for cell in rows[0])
    positions = {}
    y = top
    for i, row in enumerate(rows):
        x = left
        h = height if i else header
        for ref, cell in zip(rows[0], row, strict=True):
            w = ref["w"] * scale
            positions[cell["id"]] = (x, y, w, h)
            x += w + gx
        y += h + gy
    return lambda cell: positions[cell["id"]]


def paint_diagram(c, page, p, bounds, focus, flow, *, body_top=None):
    if page.grids or any(s["kind"] == "chart" for s in page.elements):
        return set()
    body = [s for s in page.elements if s["kind"] in {"text", "image"}
            and s.get("role") != "footer"]
    if (page.heading and not page.lead) or hasattr(c, "region"):
        rows = _matrix(body, "text", c.width, c.height)
        if rows and _layers(c, p, rows, page.elements, body, focus, flow,
                            body_top if body_top is not None else c.height * .16):
            return {s["id"] for s in page.elements if s.get("role") != "footer"}
    rows = _matrix(page.elements, "shape", c.width, c.height)
    if not rows:
        return set()
    frame = dict(x=rows[0][0]["x"], y=rows[0][0]["y"],
                 w=_right(rows[0][-1]) - rows[0][0]["x"],
                 h=_bottom(rows[-1][0]) - rows[0][0]["y"])
    decorations = {s["id"] for s in page.elements if s["kind"] in {"shape", "line"}
                   and _center_in(s, frame)}
    linked = all(any(s["kind"] == "shape" and _right(a) <= s["x"] and _right(s) <= b["x"]
                     and a["y"] < s["y"] and _bottom(s) < _bottom(a) for s in page.elements)
                 for row in rows[1:] for a, b in zip(row, row[1:]))
    emphasized = None
    if hasattr(c, "region"):
        emphasized = {i for i, row in enumerate(rows) if i and any(
            _color(s.get("fill"), p) == p.strong and any(_center_in(s, box) for box in row)
            for s in page.elements if s["kind"] == "shape")}
        bounds = _panel_bounds(c.region, rows, adaptive_v2=getattr(c, "adaptive_v2", False))
    used = _panels(c, p, rows, body, bounds, focus, flow or linked, emphasized=emphasized)
    return used | decorations if used else set()
