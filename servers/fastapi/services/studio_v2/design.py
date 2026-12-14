"""Studio v2 page geometry in 1280 × 720 SVG user units."""
from __future__ import annotations

import math
from decimal import Decimal
import re
from collections import Counter
from html import escape

import regex
from defusedxml import ElementTree

from services.svg_text_advance import text_advance

NAVY, BLUE, TEAL = "#0B2E5D", "#00508D", "#00736F"
INK, MUTED, RULE, LIGHT = "#122F50", "#50667E", "#D6E1EC", "#F0F5FA"
ORANGE, WHITE = "#AA470C", "#FFFFFF"
FONT = "Pretendard"


class _NoRoom(ValueError):
    """Only geometric failures can eliminate an individual layout."""


def _width(s, size, bold):
    if re.search(r"[\x00-\x09\x0b-\x1f\ud800-\udfff\ufffe\uffff]", s):
        raise ValueError("표시할 수 없는 문자가 있습니다.")
    width = text_advance(s, size, "700" if bold else "400", FONT)
    if width is None:
        raise ValueError("지원하지 않는 글자가 있습니다.")
    return width * 1.05


def _wrap(s, size, bold, w, limit):
    lines = []
    for part in s.split("\n"):
        while _width(part, size, bold) > w:
            if len(lines) + 1 >= limit or not w > 0:
                return None
            clusters = regex.findall(r"\X", part)
            lo, hi = 0, len(clusters)
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if _width("".join(clusters[:mid]), size, bold) <= w:
                    lo = mid
                else:
                    hi = mid
            if not lo:
                return None
            cut = "".join(clusters[:lo])
            space = cut.rfind(" ") + 1
            if space > len(cut) // 2:
                cut = cut[:space]
            lines.append(cut)
            part = part[len(cut):]
        lines.append(part)
        if len(lines) > limit:
            return None
    return lines


class _Canvas:
    def __init__(self, width: int = 1280, height: int = 720):
        self.width, self.height = width, height
        self.parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
                      f'viewBox="0 0 {width} {height}">']
        self.min_size = 32
        self.wraps = 0
        self.pressure = 0.

    def rect(self, x, y, w, h, fill):
        if w < 0 or h < 0 or x < 0 or y < 0 or x + w > self.width or y + h > self.height:
            raise _NoRoom
        self.parts.append(f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" fill="{fill}"/>')

    def line(self, x, y, end_x, end_y, color=RULE, weight=1):
        self.parts.append(f'<line x1="{x:.2f}" y1="{y:.2f}" x2="{end_x:.2f}" y2="{end_y:.2f}" '
                          f'stroke="{color}" stroke-width="{weight}"/>')

    def text(self, s, x, y, w, h, size, color=INK, bold=True, anchor="start", lines=1, minimum=16):
        if not s:
            return
        if w <= 0 or x < 0 or y < 0 or x+w > self.width or y+h > self.height:
            raise _NoRoom
        for px in range(size, minimum - 1, -1):
            pitch = 1.32 * px
            limit = min(lines, int(h / pitch))
            if limit and (chunks := _wrap(s, px, bold, w, limit)):
                break
        else:
            raise _NoRoom
        self.wraps += len(chunks) - 1
        self.min_size = min(self.min_size, px)
        tx = x + {"start": 0, "middle": w/2, "end": w}[anchor]
        ty = y + (h - len(chunks)*pitch)/2 + px
        for chunk in chunks:
            self.pressure = max(self.pressure, _width(chunk, px, bold)/w)
            self.parts.append(f'<text x="{tx:.2f}" y="{ty:.2f}" font-family="{FONT}" font-size="{px}" '
                              f'font-weight="{700 if bold else 400}" fill="{color}" text-anchor="{anchor}">'
                              f'{escape(chunk)}</text>')
            ty += pitch
        return px


def _frame(c, p, index, total, position):
    c.rect(0, 0, 1280, 720, WHITE)
    c.rect(0, 0, 1280, 116, NAVY)
    c.parts.append(f'<path d="M 1060 0 L 1280 0 L 1280 116 L 968 116 Z" fill="{BLUE}"/>')
    c.text(p["title"], 48, 8, 904, 100, 42, WHITE, lines=2, minimum=26)
    c.text(f"{index+1:02} / {total:02}", 1080, 0, 152, 116, 24, WHITE, True, "end")
    c.line(48, 686, 1232, 686)
    c.rect(48, 684, 1184*(index+1)/total, 4, TEAL)
    msg = p["message"]
    if not msg:
        return 48, 150, 1184, 508
    if position == "side":
        c.rect(48, 150, 312, 508, LIGHT)
        c.rect(72, 181, 54, 5, TEAL)
        c.text(msg, 72, 204, 264, 412, 32, NAVY, lines=12, minimum=21)
        return 396, 150, 836, 508
    if position == "bottom":
        c.rect(48, 562, 1184, 96, LIGHT)
        c.rect(48, 562, 6, 96, TEAL)
        c.text(msg, 78, 567, 1130, 86, 30, NAVY, lines=2, minimum=20)
        return 48, 146, 1184, 390
    c.rect(48, 163, 6, 38, TEAL)
    c.text(msg, 74, 132, 1158, 100, 34, lines=3, minimum=20)
    return 48, 244, 1184, 414


def _number(value):
    if type(value) not in (int, float) or abs(value) > 1e100 or not math.isfinite(value):
        raise ValueError("차트 수치를 확인해 주세요.")
    return str(int(value)) if isinstance(value, float) and value.is_integer() and abs(value) < 1e16 else str(value)


def _trend(c, p, box, style):
    x, y, w, h = box
    values, unit, target = p["values"], p["unit"], p["target"]
    labels = p["labels"]
    amounts = [_number(v)+unit for v in values]
    domain = list(values)
    goal = ""
    if target is not None:
        goal = "목표 " + _number(target) + unit
        domain.append(target)
    bars = style == "columns"
    if bars:
        domain.append(0)
    low, high = min(domain), max(domain)
    gutter = max(104, math.ceil(_width(goal, 19, True)) + 24)
    if w - gutter < 300:
        raise _NoRoom
    left, right = x + 12, x+w-gutter
    top, bottom = y+36, y+h-122
    step = (right-left)/len(values)
    if step < 44:
        raise _NoRoom

    def ordinate(v):
        if high == low:
            return (top+bottom)/2
        return bottom - (v-low)/(high-low)*(bottom-top)

    for i in range(5):
        gy = top + (bottom-top)*i/4
        c.line(left, gy, right, gy)
    if not bars and high != low:
        for value in (high, low):
            gy = ordinate(value)
            if target is None or abs(ordinate(target)-gy) >= 32:
                c.text(_number(value)+unit, right+14, gy-16, gutter-14, 32, 18, MUTED, False)
    if bars:
        zero = ordinate(0)
        c.line(left, zero, right, zero, MUTED, 2)
    points = [(left + (i+.5)*step, ordinate(v)) for i, v in enumerate(values)]
    for i, (cx, cy) in enumerate(points):
        if bars:
            bw = min(100, step*.55)
            if values[i] and abs(cy-zero) < 1:
                raise _NoRoom
            if values[i]:
                c.rect(cx-bw/2, min(cy, zero), bw, abs(cy-zero), TEAL if i == len(values)-1 else BLUE)
        elif i:
            c.line(*points[i-1], cx, cy, BLUE, 4)
        bx = cx-step/2+4
        c.text(amounts[i], bx, bottom+21, step-8, 42, 28, TEAL if i == len(values)-1 else NAVY, True, "middle")
        c.text(labels[i], bx, bottom+64, step-8, 58, 20, MUTED, False, "middle", lines=2)
    if goal:
        gy = ordinate(target)
        for tick in range(left, right, 16):
            c.line(tick, gy, min(right, tick+10), gy, ORANGE, 2)
        c.text(goal, right+14, gy-18, gutter-14, 36, 19, ORANGE)
    if not bars:
        for i, (cx, cy) in enumerate(points):
            color = TEAL if i == len(points)-1 else BLUE
            c.parts.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="8" fill="{color}" stroke="#FFFFFF" stroke-width="3"/>')


def _table(c, p, box, style):
    x, y, w, h = box
    rows = [p["columns"], *p["rows"]]
    height = h/len(rows)
    if height < 27:
        raise _NoRoom
    columns = list(zip(*rows, strict=True))
    widths = [max(72, max(_width(s, 22, True) for s in col)+28) for col in columns]
    # Share surplus equally, or compress the longest columns first.
    spare = w - sum(widths)
    if spare >= 0:
        widths = [a + spare/len(columns) for a in widths]
    else:
        remain = w
        for k, j in enumerate(sorted(range(len(columns)), key=widths.__getitem__)):
            widths[j] = min(widths[j], remain/(len(columns)-k))
            remain -= widths[j]
    for r in range(len(rows)):
        c.rect(x, y+r*height, w, height, NAVY if not r else LIGHT if r % 2 else WHITE)
    left = x
    for j, col in enumerate(columns):
        numeric = any(col[1:]) and all(not s or re.match(r"^[+−-]?\d", s) for s in col[1:])
        emphasis = p.get("emphasis_column") == j
        bars = []
        if emphasis and all(re.fullmatch(r"\d+(?:,\d{3})*(?:\.\d+)?%?", v) for v in col[1:]):
            if len({v.endswith("%") for v in col[1:]}) == 1:
                bars = [Decimal(v.rstrip("%").replace(",", "")) for v in col[1:]]
        peak = max(bars, default=0)
        for r, s in enumerate(col):
            if emphasis and r and peak and bars[r-1] > 0:
                amount = float(bars[r-1] / peak)
                if (widths[j]-12)*amount >= 1:
                    c.rect(left+6, y+r*height+3, (widths[j]-12)*amount, height-6, "#D6EFEA")
            color = WHITE if r == 0 else TEAL if emphasis else INK
            c.text(s, left+12, y+r*height+2, widths[j]-24, height-4, 23, color,
                   r == 0 or j == 0 or emphasis, "end" if numeric else "start",
                   lines=1 if numeric and r else 4)
        left += widths[j]
    c.line(x, y+h, x+w, y+h, NAVY, 2)


def _steps(c, p, box, style):
    x, y, w, h = box
    n = len(p["steps"])
    cols = {"list": 1, "grid": 2, "flow": min(n, 4)}[style]
    rows = math.ceil(n/cols)
    gap = 14 if rows <= 4 else 6
    cw, ch = (w+gap)/cols-gap, (h+gap)/rows-gap
    for i, s in enumerate(p["steps"]):
        left, top = x+(i%cols)*(cw+gap), y+(i//cols)*(ch+gap)
        color = TEAL if i == n-1 else BLUE
        active = style == "flow" and i == n-1 and n > 1 and ch >= 124
        c.rect(left, top, cw, ch, NAVY if active else LIGHT)
        if style == "flow" and ch >= 124:
            foreground = WHITE if active else INK
            marker = "#77E1D1" if active else color
            c.rect(left, top, cw, 5, marker)
            c.text(f"{i+1:02}", left+20, top+12, cw-40, min(70, ch*.34), 36, marker)
            offset = min(96, ch*.45)
            if ch >= 215 and cw >= 180:
                mid = top+offset
                c.line(left+22, mid, left+cw-22, mid, "#52728C" if active else RULE, 3)
                run = (cw-44)*(i+1)/n
                c.line(left+22, mid, left+22+run, mid, marker, 4)
                c.parts.append(f'<circle cx="{left+22+run:.2f}" cy="{mid:.2f}" r="7" fill="{marker}"/>')
                offset += 16
            c.text(s, left+20, top+offset, cw-40, ch-offset-12, 27, foreground, lines=10, minimum=17)
        else:
            c.rect(left, top, 60, ch, color)
            c.text(f"{i+1:02}", left, top, 60, ch, 23, WHITE, True, "middle")
            c.text(s, left+80, top+4, cw-98, ch-8, 25, lines=6, minimum=17)


# Position of the takeaway and the evidence representation are independent.
_LAYOUTS = {
    "trend": (_trend, [("line", "top", "추세 중심"), ("columns", "bottom", "막대 비교"),
                       ("line", "side", "왼쪽 요약과 추세"), ("columns", "top", "요약 후 막대 비교")]),
    "table": (_table, [("table", "top", "요약 후 상세 표"), ("table", "side", "왼쪽 요약과 표"),
                       ("table", "bottom", "표와 하단 결론")]),
    "steps": (_steps, [("flow", "top", "단계별 흐름"), ("list", "side", "세로 순서와 요약"),
                       ("grid", "bottom", "두 열과 하단 결론"), ("list", "top", "세로 목록")]),
}


def _creative(p, svg):
    # The caller sanitizes the document. Count visible labels with multiplicity,
    # excluding shape metadata and non-rendered definitions.
    try:
        root = ElementTree.fromstring(svg)
    except ElementTree.ParseError as exc:
        raise ValueError("창작 SVG 형식이 올바르지 않습니다.") from exc
    view = root.get("viewBox", "").replace(",", " ").split()
    if root.tag.split("}")[-1] != "svg" or view != ["0", "0", "1280", "720"]:
        raise ValueError("창작 SVG 화면 크기를 확인해 주세요.")
    labels = Counter()
    for node in root.iter():
        tag = node.tag.split("}")[-1]
        if (tag in {"defs", "symbol", "clipPath", "mask"} or node.get("display") == "none"
                or node.get("visibility") == "hidden" or float(node.get("opacity", "1")) <= 0):
            raise ValueError("숨겨진 요소는 허용되지 않습니다.")
        if tag == "text":
            s = "".join(node.itertext()).strip()
            if not s:
                continue
            x, y = float(node.get("x", 0)), float(node.get("y", 0))
            px = float(node.get("font-size", root.get("font-size", "16")).removesuffix("px"))
            width = _width(s, px, node.get("font-weight") not in ("400", "normal"))
            left = x - width * {"middle": .5, "end": 1}.get(node.get("text-anchor"), 0)
            if (node.get("fill") in ("none", "transparent") or float(node.get("fill-opacity", "1")) <= 0
                    or not (px >= 12 and 0 <= left <= 1280-width and px*.85 <= y <= 720-px*.2)):
                raise ValueError("창작 SVG의 텍스트가 보이지 않거나 화면을 벗어납니다.")
            labels[s] += 1
    required = [p["title"], p["message"], *p["labels"], *p["columns"], *p["steps"]]
    required.extend(cell for row in p["rows"] for cell in row)
    for s in required:
        if s.strip():
            labels[s.strip()] -= 1
    if p["kind"] == "trend":
        unit = p["unit"]
        shared = labels[unit] > 0 if unit else False
        for value, is_goal in [(v, False) for v in p["values"]] + [(p["target"], True)]:
            if value is None:
                continue
            number = _number(value)
            forms = [number+unit] + ([number] if shared else [])
            if is_goal:
                forms = [prefix+v for prefix in ("목표 ", "목표: ") for v in forms] + forms
            key = next((key for key in forms if labels[key] > 0), forms[0])
            labels[key] -= 1
    if any(n < 0 for n in labels.values()):
        raise ValueError("창작 SVG에서 원문 또는 수치와 단위를 확인할 수 없습니다.")
    return {"id": "creative", "score": 90, "reason": "창작 배치 · 원문과 데이터 대조", "svg": svg}


def render_page(page: dict, *, index: int, total: int, creative_svg: str | None = None) -> dict:
    kind = page["kind"]
    if kind not in _LAYOUTS or not 0 <= index < total <= 10:
        raise ValueError("페이지 유형 또는 순서를 확인해 주세요.")
    if kind == "trend" and (not page["values"] or len(page["values"]) != len(page["labels"])):
        raise ValueError("차트 항목과 값의 개수를 확인해 주세요.")
    if kind == "table" and (not page["columns"] or not page["rows"] or
                            any(len(row) != len(page["columns"]) for row in page["rows"])):
        raise ValueError("표의 열과 행을 확인해 주세요.")
    if kind == "steps" and (not page["steps"] or any(not s.strip() for s in page["steps"])):
        raise ValueError("단계를 입력해 주세요.")
    requested = page["layout"]
    candidates = []
    if creative_svg is not None:
        candidates.append(_creative(page, creative_svg))
    draw, variants = _LAYOUTS[kind]
    seen = set()
    for style, position, title in variants:
        key = f"{style}-{position}"
        if page["locked"] and requested and key != requested:
            continue
        if not page["message"] and style in seen and key != requested:
            continue
        seen.add(style)
        c = _Canvas()
        try:
            box = _frame(c, page, index, total, position)
            draw(c, page, box, style)
        except _NoRoom:
            continue
        # Prefer large type with spare space and few forced line breaks.
        penalty = max(0, 24-c.min_size)*2 + min(18, c.wraps*2) + round(max(0, c.pressure-.8)*40)
        score = 98 - penalty
        if kind == "trend" and style == "columns" and len(page["values"]) > 1:
            score -= 6
        if kind == "steps":
            count = len(page["steps"])
            score -= min(12, max(0, count-4)*3) if style == "flow" else max(0, 6-count)
        candidates.append({"id": key, "score": score, "reason": f"{title} · 최소 {c.min_size}px · 줄바꿈 {c.wraps}회",
                           "svg": "".join(c.parts) + "</svg>"})
    candidates.sort(key=lambda item: -item["score"])
    selected = requested
    if selected is None and creative_svg is not None:
        selected = "creative"
    chosen = next((item for item in candidates if selected is None or item["id"] == selected), None)
    if not chosen:
        raise ValueError("선택한 배치를 사용할 수 없거나 내용이 화면을 벗어납니다.")
    return {"page": page, "svg": chosen["svg"], "candidates": [chosen] if page["locked"] else candidates,
            "selected": chosen["id"]}
