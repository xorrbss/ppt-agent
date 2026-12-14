"""Content-driven alternatives to source coordinates for aligned, illustrated groups."""
from __future__ import annotations

from .composition import _bands, _right
from .composite_objects import _picture, _plain
from .design import _Canvas, _NoRoom, _wrap


def _cx(item):
    return item["x"] + item["w"] / 2


def _aligned(columns, items):
    return len(columns) == len(items) and all(
        col["x"] <= _cx(item) <= _right(col) for col, item in zip(columns, items)
    )


def _heading(row, width):
    return (1 <= len(row) <= 2 and row[-1]["w"] >= width * .55
            and (len(row) == 1 or row[0]["w"] < width * .1))


def _pair_lanes(c, p, texts, images, top, bottom, focus):
    """Transpose two sequences only when their row and icon anchors correspond."""
    if len(images) != 2 or len(texts) != 6:
        return False
    first, titles, notes, second, actions, details = texts
    if not all(_heading(r, c.width) for r in (first, second)):
        return False
    if not (3 <= len(titles) <= 7 and
            all(_aligned(titles, band) for band in [notes, actions, details, *images])):
        return False
    if not (titles[0]["y"] < images[0][0]["y"] < notes[0]["y"]
            and second[0]["y"] < images[1][0]["y"] < actions[0]["y"]):
        return False
    x = round(c.width * .037)
    w = c.width - 2*x
    seam = round(w*.61)
    heading = max(42, round((bottom-top)*.078))
    row_h = (bottom - top - heading) / len(titles)
    if row_h < 70:
        return False
    for row, x0, width, fill in [(first, x, seam-4, p.navy), (second, x+seam, w-seam, p.blue)]:
        c.rect(x0, top, width, heading, fill)
        c.text("  ".join(_plain(s["text"]) for s in row), x0 + 18, top, width-36,
               heading, 21, "#FFFFFF", lines=2, minimum=15)
    for j, (title, note, action, detail, icon, marker) in enumerate(
            zip(titles, notes, actions, details, *images, strict=True)):
        y = top + heading + row_h*j
        accent = any(t["id"] == focus for t in (title, note, action, detail))
        shade = p.strong if accent else p.blue
        c.rect(x, y+3, seam-4, row_h-3, "#FFFFFF" if j%2 == 0 else p.stripe)
        c.rect(x+seam, y+3, w-seam, row_h-3, p.highlight if accent else p.tint)
        c.rect(x, y+3, 5, row_h-3, p.accent if accent else p.blue)
        size = min(52, row_h*.47)
        _picture(c, icon, (x+19, y+(row_h-size)/2, size, size))
        label_left = x+size+34
        label_w = seam*.28
        c.text(_plain(title["text"]), label_left, y+6, label_w, row_h-10,
               22, p.navy, lines=3, minimum=16)
        text_left = label_left + label_w + 12
        c.text(_plain(note["text"]), text_left, y+5, x+seam-text_left-16, row_h-8,
               18, p.ink, False, lines=5, minimum=14)
        mid = y + row_h*.5
        r = min(20, row_h*.2)
        cx = x + seam + r + 25
        if j:
            c.line(cx, mid-row_h+r, cx, mid-r, p.blue, 2)
        c.parts.append(f'<circle cx="{cx}" cy="{mid}" r="{r}" fill="{shade}"/>')
        _picture(c, marker, (cx-r*.64, mid-r*.64, r*1.28, r*1.28))
        tx = cx + r + 19
        dw = x + w - tx - 15
        c.text(_plain(action["text"]), tx, y+5, dw, row_h*.47, 21, shade, lines=2, minimum=15)
        c.text(_plain(detail["text"]), tx, mid-1, dw, row_h*.45, 17,
               p.ink, False, lines=2, minimum=14)
    return True


def _gallery(c, p, texts, images, top, bottom, focus):
    """Group images under column titles, then align evidence and shared conclusions."""
    if len(images) != 1 or len(texts) < 5 or not _heading(texts[0], c.width):
        return False
    lead, titles, *rows = texts
    n = len(titles)
    if not 2 <= n <= 4 or max(s["w"] for s in titles) > 1.2*min(s["w"] for s in titles):
        return False
    foot = rows.pop() if len(rows[-1]) == 2*n else []
    if not (2 <= len(rows) <= 6 and all(_aligned(titles, r) for r in rows)):
        return False
    if not (titles[0]["y"] < images[0][0]["y"] < rows[-1][0]["y"]):
        return False
    assigned = [[] for _ in titles]
    for item in images[0]:
        matches = [j for j, t in enumerate(titles) if t["x"] <= _cx(item) <= _right(t)]
        if len(matches) != 1:
            return False
        assigned[matches[0]].append(item)
    if not all(assigned) or not all(a["w"] >= c.width*.065 for a in images[0]):
        return False
    margin, gap = c.width*.032, c.width*.014
    width = c.width-2*margin
    col = (width-gap*(n-1))/n
    h = bottom-top
    heading, tab, strip = h*.078, h*.083, h*.10 if foot else 0
    inset = 11
    # Size text rows together, keeping source paragraph breaks and a common baseline.
    for size in range(18, 13, -1):
        layouts = []
        for i, row in enumerate(rows):
            is_label = i == 0 and all(len(s["text"]) <= 16 for s in row)
            px = size+2 if is_label else size
            wraps = [_wrap(_plain(s["text"]), px, is_label, col-2*inset, 12) for s in row]
            if not all(wraps):
                break
            layouts.append((px, is_label, max(map(len, wraps))*px*1.32 + 9))
        space = h-heading-tab-strip-sum(z[2] for z in layouts)-10
        if len(layouts)==len(rows) and space >= h*.15:
            break
    else:
        return False
    c.text("  ".join(_plain(s["text"]) for s in lead), margin, top, width, heading,
           23, p.navy, lines=2, minimum=16)
    for i, (title, pictures) in enumerate(zip(titles, assigned, strict=True)):
        x, y = margin+i*(col+gap), top+heading
        active = title["id"] == focus or any(row[i]["id"] == focus for row in rows)
        c.rect(x, y, col, tab, p.blue if active else p.navy)
        c.text(_plain(title["text"]), x+inset, y, col-2*inset, tab, 20, "#FFFFFF",
               anchor="middle", lines=2, minimum=14)
        y += tab
        c.rect(x, y, col, space, "#FFFFFF")
        sw = (col-2*inset)/len(pictures)
        for j, image in enumerate(pictures):
            _picture(c, image, (x+inset+j*sw, y+8, sw-3, space-16))
        y += space
        c.rect(x, y-3, col, 3, p.accent if active else p.blue)
        for row, (px, label, rh) in zip(rows, layouts, strict=True):
            c.rect(x, y, col, rh, p.tint if label else p.stripe)
            c.text(_plain(row[i]["text"]), x+inset, y, col-2*inset, rh, px,
                   p.blue if label else p.ink, label, lines=12, minimum=px)
            y += rh
    for i, item in enumerate(foot):
        span = width/len(foot)
        x = margin + i*span
        c.rect(x, bottom-strip, span-2, strip, p.navy if i%2 == 0 else p.tint)
        c.text(_plain(item["text"]), x+7, bottom-strip, span-16, strip, 17,
               "#FFFFFF" if i%2 == 0 else p.ink, anchor="middle", lines=3, minimum=14)
    return True


def paint_editorial(c, page, palette, top, end, focus):
    if page.grids or any(t["kind"] == "chart" for t in page.elements):
        return None
    body = [s for s in page.elements if s.get("role") != "footer"]
    texts, images = (_bands([s for s in body if s["kind"] == kind], c.height * .012)
                     for kind in ("text", "image"))
    for paint in (_pair_lanes, _gallery):
        stage = _Canvas(c.width, c.height)
        try:
            fits = paint(stage, palette, texts, images, top, end-4, focus)
        except _NoRoom:
            fits = False
        if fits:
            c.parts.extend(stage.parts[1:])
            c.min_size = min(c.min_size, stage.min_size)
            c.wraps += stage.wraps
            c.pressure = max(c.pressure, stage.pressure)
            return {s["id"] for s in body}
    return None
