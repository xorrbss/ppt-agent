"""Read fixed header geometry from declarative Markdown, without emitting prose."""

import math
import re


_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_SIZE = re.compile(
    rf"(?:약\s*|~\s*)?({_NUMBER})\s*[x×]\s*({_NUMBER})\s*(in|mm|px|emu)?", re.I
)
_POINT = re.compile(r"\(\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*\)")
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
_AXES = ("x", "y", "w", "h")


def _tables(text):
    fence = None
    lines = iter(text.splitlines())
    line = next(lines, None)
    while line is not None:
        line = line.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = None
        elif match := re.match(r"`{3,}|~{3,}", line):
            fence = match[0]
        elif "|" in line:
            block = []
            while line and "|" in line:
                cells = line.strip().strip("|").split("|")
                block.append([v.strip().strip("*`").strip() for v in cells])
                line = next(lines, None)
            while line is not None and not line.strip():
                line = next(lines, None)
            if len(block) >= 3 and all(re.fullmatch(r":?-+:?", v) for v in block[1]):
                yield [v.lower() for v in block[0]], block[2:], line or ""
            continue
        line = next(lines, None)


def _number(value):
    if not re.fullmatch(_NUMBER, value):
        raise ValueError
    result = float(value.replace(",", ""))
    if not math.isfinite(result) or result < 0:
        raise ValueError
    return result


def _fill(style, colors):
    values = set()
    for word in re.findall(r"#[\w-]+|[\w-]+", style):
        if word.startswith("#"):
            if not _HEX.fullmatch(word):
                raise ValueError
            values.add(word.upper())
        elif word in colors:
            values.add(colors[word])
    value, = values
    return value


def _role(label):
    if re.search(r"사선|대각|\bdiagonal\b", label, re.I):
        return "diagonal"
    if re.search(r"경로|\b(route|breadcrumb)\b", label, re.I):
        return "route"
    if re.search(r"제목|\btitle\b", label, re.I):
        return "title"
    if re.search(r"오른쪽|우측|\bright\b", label, re.I):
        return "right"
    if re.search(r"헤더|머리글|\bheader\b", label, re.I):
        return "header"
    return None


def _geometry(rows, sizes, colors, note, width, height):
    boxes = {}
    for role, coordinates, style in rows:
        if role in boxes:
            raise ValueError
        boxes[role] = (tuple(map(_number, coordinates)), style)
    (x, y, w, h), _ = boxes["header"]
    (cw, ch), = {size for size in sizes if size[0] == w}
    if x or y or not 0 < h < ch or cw <= 0:
        raise ValueError
    sx, sy = width / cw, height / ch
    if not all(math.isfinite(v) and v > 0 for v in (sx, sy)):
        raise ValueError
    result = {"width": width, "height": height}
    for role, ((x, y, w, tall), style) in boxes.items():
        if not w or not tall or x + w > cw + math.ulp(cw) or y + tall > h + math.ulp(h):
            raise ValueError
        if role == "right" and (y or tall != h or abs(x + w - cw) > math.ulp(cw) or not x):
            raise ValueError
        if role == "diagonal":
            points = [(float(a), float(b)) for a, b in _POINT.findall(note)]
            if len(points) != 3 or len(set(points)) != 3:
                raise ValueError
            for a, b in points:
                if (min(abs(a - x), abs(a - x - w)) > math.ulp(cw)
                        or min(abs(b - y), abs(b - y - tall)) > math.ulp(ch)):
                    raise ValueError
            result[role] = {
                "points": [[a * sx, b * sy] for a, b in points],
                "fill": _fill(style + " " + note, colors),
            }
            continue
        box = dict(zip(_AXES, (x * sx, y * sy, w * sx, tall * sy)))
        if role in ("header", "right"):
            box["fill"] = _fill(style, colors)
        result[role] = box
    return result


def extract_fixed_geometry(text: str, width: int, height: int, *, typography=False) -> dict | None:
    """Scale one explicit full-width header table to the requested pixel canvas."""
    if not isinstance(text, str) or any(type(n) is not int or n <= 0 for n in (width, height)):
        return None
    colors = {}
    sizes = {}
    candidates = []
    page_boxes = []
    try:
        for columns, rows, note in _tables(text):
            if typography:
                for row in rows:
                    if len(row) == 2 and re.fullmatch(r"페이지\s*번호|page\s*number", row[0], re.I):
                        match = re.fullmatch(r"\s*,\s*".join(
                            rf"{key}\s*=\s*([0-9]+(?:\.[0-9]+)?)" for key in _AXES), row[1], re.I)
                        if match:
                            page_boxes.append(tuple(map(_number, match.groups())))
            if "hex" in columns and ("token" in columns or "토큰" in columns):
                token = columns.index("token" if "token" in columns else "토큰")
                for row in rows:
                    key, value = row[token], row[columns.index("hex")].upper()
                    if not _HEX.fullmatch(value) or colors.setdefault(key, value) != value:
                        return None
            elif all(axis in columns for axis in _AXES):
                fields = [i for i, name in enumerate(columns) if name not in _AXES]
                if not fields:
                    continue
                selected = []
                for row in rows:
                    role = _role(row[fields[0]])
                    if role:
                        coords = [row[columns.index(axis)] for axis in _AXES]
                        selected.append((role, coords, " ".join(row[i] for i in fields[1:])))
                if any(role == "header" for role, _, _ in selected):
                    if len(set(columns)) != len(columns) or any(len(r) != len(columns) for r in rows):
                        return None
                    candidates.append((selected, note))
            else:
                for row in rows:
                    if len(row) < 2 or not re.search(
                        r"canvas|slide size|캔버스|슬라이드 크기|환산", row[0], re.I
                    ):
                        continue
                    match = _SIZE.fullmatch(row[1].replace("*", "").replace("`", ""))
                    if match:
                        size = (_number(match[1]), _number(match[2]))
                        unit = (match[3] or "").lower()
                        if min(size) <= 0 or sizes.setdefault(unit, size) != size:
                            return None
        (selected, note), = candidates
        result = _geometry(selected, sizes.values(), colors, note, width, height)
        if typography:
            header_width = next(_number(coords[2]) for role, coords, _ in selected if role == "header")
            (unit, (cw, ch)), = [(k, s) for k, s in sizes.items() if s[0] == header_width]
            if len(page_boxes) == 1:
                x, y, w, h = page_boxes[0]
                if w > 0 and h > 0 and x+w <= cw and y+h <= ch and y >= .8 * ch:
                    result["number"] = dict(x=x*width/cw, y=y*height/ch, w=w*width/cw, h=h*height/ch)
            inches = {"in": 1, "mm": 25.4, "emu": 914400}.get(unit)
            for role, _, style in selected:
                pts = re.findall(r"(?<![.\d])([0-9]+(?:\.[0-9]+)?)\s*pt\b", style, re.I)
                if role == "title" and inches and len(pts) == 1:
                    px = round(_number(pts[0]) * width * inches / (72 * cw), 2)
                    if 0 < px <= result[role]["h"]:
                        result["title_px"] = px
                elif role == "title" and unit == "px" and not pts:
                    sizes_px = re.findall(r"(?<![.\d])([0-9]+(?:\.[0-9]+)?)\s*px\b", style, re.I)
                    if len(sizes_px) == 1:
                        px = round(_number(sizes_px[0]) * width / cw, 2)
                        if 0 < px <= result[role]["h"]:
                            result["title_px"] = px
        return result
    except (IndexError, ValueError, OverflowError):
        return None
