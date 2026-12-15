"""Measure the occupied slide area and share vertical space between adjacent rows."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .composition import LayoutError, _bands, _bottom
from .composite_objects import _plain
from .design import _width, _wrap


def infer_heading(page):
    """Recognize a separated title block even when a table follows immediately."""
    if page.heading or page.lead:
        return page
    body = [s for s in page.elements if s.get("role") != "footer"]
    texts = [s for s in body if s["kind"] == "text"]
    bands = _bands(texts, page.height * .008)
    if not bands or bands[0][0]["y"] > page.height * .09:
        return page
    edge = min([g.y for g in page.grids] + [
        s["y"] for s in body if s["kind"] in {"image", "chart"}
        or (s["kind"] == "shape" and s["w"] > page.width * .4 and s["h"] > page.height * .15)
    ] + [page.height])
    rows = []
    for band in bands:
        if (len(band) > 3 or any(s.get("fill") for s in band)
                or min(s["x"] for s in band) > page.width * .15
                or max(map(_bottom, band)) > min(edge + 1, page.height * .24)):
            break
        rows.append(band)
    if not rows or (len(rows) == 1 and rows[0][0]["w"] < page.width * .5):
        return page
    heading = tuple(s for row in rows for s in row)
    rest = tuple(s for s in page.elements if s not in heading)
    if not page.grids and not any(s["kind"] in {"text", "chart", "image"}
                                  and s.get("role") != "footer" for s in rest):
        return page
    return replace(page, heading=heading, elements=rest)


def body_bounds(page, top):
    """Map the whole body continuously. Leave master/footer pictures in place."""
    footer = min([s["y"] for s in page.elements if s.get("role") == "footer"]
                 + [page.height * .965])
    end = footer - 6
    contents = [s for s in page.elements if s["kind"] in {"text", "image", "chart"}
                and s.get("role") != "footer"]
    start = min([s["y"] for s in contents] + [g.y for g in page.grids] + [end])
    last = max([_bottom(s) for s in contents] + [g.y + g.h for g in page.grids] + [start])
    if not page.heading:
        top = min(start, page.height * .035)
    if last <= start:
        return lambda s: (s["x"], s["y"], s["w"], s["h"]), top, end
    scale = min(1.35 if page.heading else 1., (end - top) / (last - start))
    offset = top + min(max(0, start - top), max(0, end - top - scale * (last - start)) / 2)

    def bounds(s):
        if s.get("role") == "footer":
            return s["x"], s["y"], s["w"], s["h"]
        y = offset + (s["y"] - start) * scale
        return s["x"], y, s["w"], s["h"] * scale

    return bounds, top, end


@dataclass
class _Slot:
    item: dict
    x: float
    y: float
    w: float
    h: float
    need: float = 0

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h

    def beside(self, other):
        return self.x >= other.right - 1 or other.x >= self.right - 1


def _separate(a, b, advance=_width):
    """Reserve inline icons and split overlapping label slots at their shared edge."""
    if a.item["kind"] == "image" and b.item["kind"] == "text" and a.w < b.w / 2:
        b.w, b.x = b.right - a.right - 5, a.right + 5
    elif a.item["kind"] == "text" and b.item["kind"] == "image" and b.w < a.w / 2:
        if b.right <= a.x + a.w / 2:
            a.w, a.x = a.right - b.right - 5, b.right + 5
        else:
            a.w = b.x - a.x - 5
    elif a.item["kind"] == b.item["kind"] == "text":
        # A small label nested at the leading edge (e.g. a numbered badge)
        # owns that edge. Splitting at its left would invert the label box.
        if b.right <= a.x + a.w / 2 and b.x - a.x <= b.w:
            a.w, a.x = a.right - b.right - 5, b.right + 5
            return
        split = b.x
        if b.right <= a.right + 2:
            split = max(b.x, a.x + min(a.w / 2, advance(_plain(a.item["text"]), 16, True) + 8))
        a.w = split - a.x
        b.w, b.x = b.right - split, split


def _demand(slot, wrap=_wrap):
    item = slot.item
    if item["kind"] == "table":
        from .table_layout import row_floor

        return max(slot.h * .90, len(item["grid"].rows) * row_floor() + .1)
    if item["kind"] == "image":
        return max(1, slot.h * .72)
    if item["kind"] == "chart":
        return slot.h
    text = _plain(item["text"])
    lines = wrap(text, 14, True, slot.w if "\n" in text else slot.w - 4, 100)
    if not lines:
        raise LayoutError(f"Too narrow for text {item['id']}")
    return 18.48 * len(lines) + .2


def _share_caption_space(slots, table, advance):
    """Fit a heading with a shorter trailing source note on the same line."""
    prior = [slot for slot in slots if slot.item["kind"] == "text" and slot.bottom <= table.y
             and slot.x >= table.x and slot.right <= table.right]
    if not prior:
        return
    baseline = max(s.bottom for s in prior)
    labels = sorted((s for s in prior if s.y < baseline and abs(s.bottom - baseline) < 5),
                    key=lambda s: s.x)
    if len(labels) < 2:
        return
    title, note = labels[-2:]
    if title.w < table.w * .45 or note.x < title.right or note.w > table.w * .3:
        return
    a, b = (_plain(s.item["text"]) for s in (title, note))
    if "\n" in a or "\n" in b:
        return
    needed = advance(b, 15, True) + 10
    free = title.w - advance(a, 20, True) - 14
    change = min(free, needed - note.w)
    if change > 0:
        title.w -= change
        note.x -= change
        note.w += change


def _balance_columns(rows, remaining, placed, end, page_height, advance):
    """Use spare space inside repeated icon panels and above their caption group."""
    for i, (icons, labels) in enumerate(zip(rows, rows[1:])):
        if len(icons) < 3 or len(icons) != len(labels):
            continue
        icons = sorted(icons, key=lambda s: s.x)
        labels = sorted(labels, key=lambda s: s.x)
        if not all(icon.item["kind"] == "image" and label.item["kind"] == "text"
                   and icon.w < label.w * .4 and label.h > 2 * icon.h
                   and abs(icon.x + icon.w / 2 - label.x - label.w / 2) <= label.w * .08
                   and 0 <= label.y - icon.bottom < icon.h
                   for icon, label in zip(icons, labels)):
            continue

        # Avoid detaching an icon from a small individual badge. Both the
        # picture and its label must belong to the same column backplate.
        panels = [placed(s) for s in remaining if s["kind"] == "shape"
                  and s.get("primitive") in {"rect", "roundRect"}]
        if not all(any(x <= min(icon.x, label.x) and max(icon.right, label.right) <= x + w
                       and y <= icon.y and label.bottom <= y + h and w < 1.5 * label.w
                       for x, y, w, h in panels) for icon, label in zip(icons, labels)):
            continue

        # Only borrow symmetric blank margins from explicit multiline labels.
        # Preserve the text centre, emphasis threshold and room for the largest
        # editorial face. The picture keeps its original dimensions.
        inset = min(icon.h * .45 for icon in icons)
        for label in labels:
            lines = _plain(label.item["text"]).split("\n")
            if len(lines) < 2 or any(advance(line, 14, True) > label.w for line in lines):
                inset = 0
                break
            px = max(21, round(label.item.get("font_px") or 18))
            needed = max(page_height * .065 + 1, 1.32 * px * len(lines) + 1)
            inset = min(inset, (label.h - needed) / 2)

        # Move the entire following section, including connectors and fills,
        # only across a clear horizontal gap. Never split a spanning object.
        cut = end
        lift = 0
        tail = sorted(rows[-1], key=lambda s: s.x)
        if (i + 2 < len(rows) and rows[i + 2][0].y > labels[0].bottom and len(tail) == len(labels)
                and all(s.item["kind"] == "text" and s.x <= icon.x and icon.right <= s.right
                        for s, icon in zip(tail, icons))):
            cut = (labels[0].bottom + rows[i + 2][0].y) / 2
            boxes = [placed(item) for item in remaining]
            above = max(y + h for _, y, _, h in boxes if y < cut)
            below = min(y for _, y, _, _ in boxes if y >= cut)
            lift = max(0, min(16 - (end - tail[0].bottom), (below - above) / 2))

        pictures = {s.item["id"] for s in icons}
        captions = {s.item["id"] for s in labels}

        def balanced(item):
            x, y, w, h = placed(item)
            if inset > 0 and item["id"] in pictures:
                return x, y + inset, w, h
            if inset > 0 and item["id"] in captions:
                return x, y + inset, w, h - 2 * inset
            return x, (y - lift if y >= cut else y), w, h

        return balanced
    return placed


def arrange(page, remaining, bounds, top, end, *, region=None, advance=_width, wrap=_wrap,
            adaptive=False, adaptive_v2=False, dense_table=False, whole_labels=False):
    """Fit equal-height peers together, constraining only rows sharing a column."""
    min_x, max_x = (region[0], region[2]) if region else (0, page.width)
    tables = [dict(kind="table", grid=g, x=g.x, y=g.y, w=g.w, h=g.h) for g in page.grids]
    slots = [_Slot(s, *bounds(s)) for s in [*remaining, *tables]
             if s["kind"] in {"text", "image", "chart", "table"} and s.get("role") != "footer"]
    for slot in slots:
        if slot.item["kind"] == "text":
            # PPTX boxes can extend beyond the slide even when their glyphs
            # are visible. Reflow the complete text in the visible interval.
            right = min(max_x, slot.right)
            slot.x = max(min_x, slot.x)
            slot.w = right - slot.x
            if slot.w <= 0:
                raise LayoutError(f"Text outside canvas {slot.item['id']}")
    if adaptive:
        for table in slots:
            if table.item["kind"] == "table" and table.w >= .7 * (max_x - min_x):
                _share_caption_space(slots, table, advance)
    inline = sorted((s for s in slots if s.item["kind"] in {"text", "image"}),
                    key=lambda s: (s.x, s.w))
    for chart in (s for s in slots if s.item["kind"] == "chart"):
        # Source charts often include a wide, empty legend margin beside live labels.
        right = min((b.x for b in inline if b.item["kind"] == "text"
                     and b.x > chart.x + chart.w / 2 and chart.y < b.y < chart.bottom),
                    default=chart.right + 6)
        chart.w = min(chart.w, right - chart.x - 6)
    for i, a in enumerate(inline):
        for b in inline[i + 1:]:
            if b.x >= a.right:
                break
            if (min(a.bottom, b.bottom) - max(a.y, b.y) > min(a.h, b.h) * .65
                    and abs(a.y + a.h / 2 - b.y - b.h / 2) < max(a.h, b.h) * .35):
                _separate(a, b, advance)
    rows = []
    for s in sorted(slots, key=lambda s: (s.y, s.x)):
        s.need = _demand(s, wrap)
        if (not rows or abs(rows[-1][0].y - s.y) > 2 or abs(rows[-1][0].h - s.h) > 2
                or any(not s.beside(a) for a in rows[-1])):
            rows.append([])
        rows[-1].append(s)
    before = [[j for j, prev in enumerate(rows[:i])
               if any(not a.beside(b) for a in row for b in prev)]
              for i, row in enumerate(rows)]
    required = [max(a.need for a in row) for row in rows]
    # Reserve some space on both sides of a full-width table caption.
    # Prefer tighter gaps to taking space from native cells or clipping text.
    captions = {i for i, row in enumerate(rows) if adaptive_v2 and any(
        s.item["kind"] == "table" and s.w >= .7 * (max_x - min_x) for s in row)}
    def deadlines(gap):
        latest = [end] * len(rows)
        for i in reversed(range(len(rows))):
            for j in before[i]:
                latest[j] = min(latest[j], latest[i] - required[i] - gap)
        return latest

    gaps = (5, 4, 3, 1) if dense_table else (7, 5, 3, 1)
    for gap in (gaps if captions else (1,)):
        latest = deadlines(gap)
        if all(bound - need >= top for bound, need in zip(latest, required)):
            break

    if dense_table and len(captions) == 1:
        # Reinvest space recovered from the bands in the dominant grid before
        # scaling unrelated tiles. Keep the measured minimum of every neighbor.
        from .table_layout import row_floor

        index = next(iter(captions))
        earliest = []
        for i in range(index + 1):
            earliest.append(max([earliest[j] + required[j] + gap for j in before[i]] + [top]))
        grid = next(s.item["grid"] for s in rows[index] if s.item["kind"] == "table")
        # Size for a 15px body with a little separation beyond the line box.
        target = len(grid.rows) * (row_floor(15) + .8)
        available = latest[index] - earliest[index]
        if min(target, available) > required[index]:
            required[index] = min(target, available)
            latest = deadlines(gap)

    used = []
    for i, row in enumerate(rows):
        lo = max([used[j] + gap for j in before[i]] + [top])
        room = latest[i] - lo
        if room < required[i] - .01:
            raise LayoutError("Content cannot fit at the export text floor")
        h = min(room, max(required[i], row[0].h))
        y = min(latest[i] - h, max(lo, row[0].y + (row[0].h - h) / 2))
        for s in row:
            s.y, s.h = y, h
        used.append(y + h)

    adjusted = {a.item["id"]: (a.x, a.y, a.w, a.h) for a in slots if "id" in a.item}
    grids = []
    for table in tables:
        s = next(a for a in slots if a.item is table)
        above, below = top, end
        for b in slots:
            if s is b or s.beside(b):
                continue
            if b.bottom <= s.y:
                edge = (s.y + b.bottom) / 2 if b.item["kind"] == "table" else b.bottom
                above = max(above, edge + gap)
            elif b.y >= s.bottom:
                edge = (s.bottom + b.y) / 2 if b.item["kind"] == "table" else b.y
                below = min(below, edge - gap)
        left = min(page.width * .035, s.x)
        right = max(page.width * .965, s.right)
        for b in slots:
            if s is b or (b.item["kind"] != "table" and (b.bottom <= above or b.y >= below)):
                continue
            if b.right <= s.x:
                left = max(left, (b.right + s.x) / 2 + 2)
            elif b.x >= s.right:
                right = min(right, (b.x + s.right) / 2 - 2)
        if region:
            left, right = max(min_x, left), min(max_x, right)
        grid = replace(table["grid"], x=left, w=right - left)
        if adaptive_v2 and grid.w >= .7 * (max_x - min_x) and len(grid.rows[0]) >= 4:
            from .table_layout import ReadingGrid, row_floor

            if below - above < len(grid.rows) * row_floor(16):
                grid = ReadingGrid(**vars(grid), extra_gutter=12,
                                   whole_labels=dense_table and whole_labels)
        grids.append((grid, above, below - above))

    # Track the new row height but keep the entire horizontal backplate.
    # A text slot may have been narrowed to make room for a white icon.
    backplates = {
        tuple(round(a.item[k]) for k in ("x", "y", "w", "h")): (a.item["x"], a.y, a.item["w"], a.h)
        for a in slots if a.item["kind"] == "text"
    }

    if adaptive:
        # A summary tile can own a number and an explanation in separate
        # text boxes. Keep the common fill on their *final* row height.
        for shape in remaining:
            if shape["kind"] != "shape" or shape.get("primitive") not in {"rect", "roundRect"}:
                continue
            x, y, width, height = bounds(shape)
            if width >= (max_x - min_x) * .5 or height < 30:
                continue
            owners = [a for a in slots if a.item["kind"] == "text"
                      and abs(a.item["y"]-y) < 1 and abs(a.item["h"]-height) < 1
                      and x <= a.item["x"] and a.item["x"]+a.item["w"] <= x+width+1]
            if len(owners) > 1:
                start = min(a.y for a in owners)
                stop = max(a.bottom for a in owners)
                backplates[tuple(round(v) for v in (x, y, width, height))] = (x, start, width, stop-start)

    def placed(s):
        if s["kind"] == "shape":
            key = tuple(round(s[k]) for k in ("x", "y", "w", "h"))
            if key in backplates:
                return backplates[key]
        return adjusted[s["id"]] if s["id"] in adjusted else bounds(s)

    if adaptive_v2 and not grids and not any(
            s["kind"] == "chart" or s.get("role") == "footer" for s in remaining):
        placed = _balance_columns(rows, remaining, placed, end, page.height, advance)
    return placed, grids
