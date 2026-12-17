"""Review a pinned skill without mutating the source package or its published MD."""
import base64
import io
import math
import re
from collections import Counter
from statistics import median
from xml.etree import ElementTree as ET

from PIL import Image, ImageChops, ImageDraw

from services.generation_core.authoring.design_skill.fixed_geometry import extract_fixed_geometry


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)


def _box(bounds):
    values = tuple(float(bounds[k]) for k in ("x", "y", "width", "height"))
    if not all(math.isfinite(v) and v >= 0 for v in values) or min(values[2:]) <= 0:
        raise ValueError
    return values


def _triangle(element, color):
    """Require an actual single-colour triangular mask, not just a picture at a seam."""
    node = ET.fromstring(element["svg"])
    if element["kind"] == "path":
        # Only absolute, closed triangles whose vertices are three box corners.
        if (node.get("fill", "").upper() != color.upper()
                or node.get("stroke", "none") != "none"
                or set(node.attrib) - {"d", "fill", "stroke", "stroke-width", "id"}):
            return None
        pair = r"([0-9]+(?:\.\d+)?)[ ,]+([0-9]+(?:\.\d+)?)"
        match = re.fullmatch(r"M\s*" + pair + (r"\s*L\s*" + pair)*2 + r"\s*[zZ]", node.get("d", "").strip())
        if not match:
            return None
        x, y, width, height = _box(element["bounds"])
        points = []
        values = iter(map(float, match.groups()))
        for a, b in zip(values, values):
            vertex = (int(a > x+width/2), int(b > y+height/2))
            if abs(x+vertex[0]*width-a) > .01 or abs(y+vertex[1]*height-b) > .01:
                return None
            points.append(vertex)
        return points if len(set(points)) == 3 else None
    url = node.get("href", "")
    if (not url.startswith("data:image/png;base64,") or len(url) > 2_000_000
            or node.get("transform") or node.get("opacity")):
        return None
    with Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2], validate=True)), formats=["PNG"]) as src:
        w, h = src.size
        if min(w, h) < 16 or w*h > 1_000_000:
            return None
        rgba = src.convert("RGBA")
    alpha = rgba.getchannel("A").point(lambda v: 255 if v >= 128 else 0)
    diff = ImageChops.difference(rgba.convert("RGB"), Image.new("RGB", src.size, color))
    if any(high > 5 for _, high in Image.composite(diff, Image.new("RGB", src.size), alpha).getextrema()):
        return None
    corners = [(0, 0), (1, 0), (1, 1), (0, 1)]
    for omit in corners:
        vertices = [pt for pt in corners if pt != omit]
        mask = Image.new("L", src.size)
        ImageDraw.Draw(mask).polygon([(x*(w-1), y*(h-1)) for x, y in vertices], fill=255)
        if ImageChops.difference(mask, alpha).histogram()[255] <= min(w+h, .02*w*h):
            return vertices
    return None


def _type_sample(run):
    if not run:
        return ""
    size, weight = run.get("size_px"), run.get("weight")
    if not isinstance(size, (int, float)) or not 0 < size < math.inf:
        return ""
    value = f"{size:g}px"
    if isinstance(weight, (int, float)) and 1 <= weight <= 1000:
        value += f"/{weight:g}"
    return value


def _majority(values):
    counts = Counter(values)
    if counts:
        value, count = counts.most_common(1)[0]
        if count * 2 > counts.total():
            return value
    return None


def _paint(value):
    return value.upper() if _hex(value) else ""


def _accent_signals(examples, components):
    signals = []
    for kind, component, label in (("mark", "accent_bar", "강조선"), ("chip", "number_chip", "번호 배경")):
        # One vote per page, so a dense list cannot dictate the deck's accent.
        votes = []
        for example in examples:
            color = _majority(_paint(i.get("fill")) for i in example.get("items") or []
                              if i.get("kind") == kind and _hex(i.get("fill")))
            if color:
                votes.append(color)
        measured = Counter()
        for item in components:
            if item.get("kind") == component and (color := _paint(item.get("fill"))):
                measured[color] += item.get("pages") or 0
        color = _majority(votes)
        recurring = _majority(measured)
        if len(votes) < 2:
            color = recurring if recurring and measured[recurring] >= 2 and (not votes or recurring in votes) else None
        if color and (not measured or recurring == color):
            signals.append(f"{label} {color}")
    return ", ".join(signals)


def _band_signals(exemplars, grammar):
    observations = {"top": [], "bottom": []}
    labels = {"top": "상단 핵심 주장", "bottom": "하단 결론"}
    for example in exemplars:
        height, width = example.get("region_height"), example.get("region_width")
        if not height or not width:
            continue
        items = example.get("items") or []
        bars = sum(i.get("kind") == "bar" for i in items)
        candidates = {}
        for item in items:
            kind, run = item.get("kind"), item.get("text")
            if kind not in ("bar", "text") or not run:
                continue
            if kind == "text" and (run.get("numbered") or (run.get("paragraphs") or 1) > 1):
                continue
            if item.get("w", 0) < width * .6 or not item.get("h") or item.get("y") is None:
                continue
            top, bottom = item["y"] / height, (item["y"] + item["h"]) / height
            if not 0 <= top < bottom <= 1:
                continue
            if top <= .15 and bottom < .5:
                role, distance = "top", top
            elif bottom >= .85 and top > .5:
                role, distance = "bottom", 1 - bottom
            else:
                continue
            if role not in candidates or distance < candidates[role][0]:
                candidates[role] = distance, item
        # Allow distinct opening and closing bands, but exclude repeated rows.
        paired = bars == 2 and len(candidates) == 2 and all(
            item["kind"] == "bar" for _, item in candidates.values())
        for role, (distance, item) in candidates.items():
            if item["kind"] == "bar" and bars > 1 and not paired:
                continue
            observations[role].append((item, distance))

    signals = []
    for role, samples in observations.items():
        kind = _majority(item["kind"] for item, _ in samples)
        selected = [(item, gap) for item, gap in samples if item["kind"] == kind]
        if role == "top" and not exemplars and (grammar.get("key_message_bar") or 0) > 0:
            signals.append("상단 핵심 주장 띠 참고")
        if not selected or (kind == "text" and len(selected) < 2):
            continue
        # Keep foreground and background together even when the type size varies.
        paints = _majority((_paint(item["text"].get("color")), _paint(item.get("fill")))
                           for item, _ in selected)
        typography = _majority(_type_sample(item["text"]) for item, _ in selected)
        # Text on a separate backing shape has no independently reusable ink.
        # Its original background may be absent on the destination page.
        if kind == "text" and not (typography or (paints and all(paints))):
            continue
        details = ["띠" if kind == "bar" else "문구", typography]
        if paints:
            ink, fill = paints
            if ink and fill and ink != fill:
                details.append("글자 " + ink)
            if fill:
                details.append("배경 " + fill)
        gaps = [gap for _, gap in selected]
        if len(gaps) >= 2 and max(gaps) - min(gaps) <= .03:
            edge = "위" if role == "top" else "아래"
            details.append(f"본문 {edge} 여백 약 {median(gaps):.1%}")
        signals.append(f"{labels[role]} 참고 형식은 " + " ".join(filter(None, details)))
    return ", ".join(signals)


def _design_summary(package):
    style = package.get("component_style") or {}
    composition = package.get("body_composition") or {}
    grammar = composition.get("grammar") or {}
    examples = composition.get("exemplars") or []
    items = [item for example in examples for item in example.get("items") or []]
    components = style.get("components") or []
    summary = {}
    ladder = style.get("type_ladder") or []
    runs = ladder or [item["text"] for item in items + components if item.get("text")]
    samples = Counter(filter(None, map(_type_sample, runs)))
    if samples:
        summary["typography"] = "본문 크기/굵기 " + ", ".join(k for k, _ in samples.most_common(5))

    inks = [color for run in runs for color in run.get("colors") or [run.get("color")]]
    palette = []
    for role, values in (("글자", inks), ("면", [i.get("fill") for i in components + items]),
                         ("선", [i.get("stroke") for i in components + items])):
        colors = Counter(v.upper() for v in values if _hex(v))
        if colors:
            palette.append(role + " " + "·".join(k for k, _ in colors.most_common(2)))
    if palette:
        summary["palette"] = ", ".join(palette)

    if accents := _accent_signals(examples, components):
        summary["accent"] = accents

    kinds = {kind for kind, share in grammar.get("kind_shares") or [] if share > 0}
    kinds.update(i.get("kind") for i in items)
    tables = style.get("tables") or [i for i in items if i.get("kind") == "table"]
    if tables:
        table = max(tables, key=lambda t: t.get("count", 0))
        parts = []
        for key, role in (("header_fill", "머리글"), ("body_fill", "본문"), ("rule_color", "구분선")):
            if _hex(table.get(key)):
                parts.append(f"{role} {table[key]}")
        for key, role in (("header_text", "머리글"), ("body_text", "본문")):
            run = table.get(key) or (table.get("text") if key == "body_text" else None)
            if sample := _type_sample(run):
                parts.append(f"{role} {sample}")
        if parts:
            summary["table"] = "표 " + ", ".join(parts)
    if "table" in kinds and "table" not in summary:
        summary["table"] = "표의 머리글 위계와 숫자 단위를 유지한다."

    if "chart" in kinds:
        names = {"bar": "막대", "line": "꺾은선", "pie": "원형", "doughnut": "도넛",
                 "area": "영역", "scatter": "산점", "radar": "방사형"}
        charts = Counter(i["chart"] for i in items if i.get("kind") == "chart" and i.get("chart") in names)
        types = "·".join(names[k] for k, _ in charts.most_common(3))
        summary["chart"] = (types + " 차트의 값과 범례를 보존한다.").strip()
    patterns = [label for kind, label in (("flow", "흐름"), ("hierarchy", "계층"), ("cards", "카드"),
                                         ("step", "단계"), ("arrow", "화살표")) if kind in kinds]
    if patterns:
        summary["diagram"] = "도식은 내용 관계에 맞춰 " + "·".join(patterns) + " 구성을 참고한다."
    if bands := _band_signals(examples, grammar):
        summary["bands"] = bands
    return summary


def _style_rules(summary):
    return [
        "## 본문 디자인",
        "원문·수치·관계와 편집성을 보존하고 고정 영역을 지킨다. 본문은 의미·밀도에 맞춰 구성한다. 반복 실측은 같은 역할에만 적용하고 예외는 근거가 있는 범위에 한정한다.",
        "거버닝은 장표 전체를 설명하는 원문 주장만 한 번 강조한다. 국소 설명은 근거 곁에 두고 별도 결론이 있을 때만 구분한다. 실측 없는 띠나 누락된 역할을 만들지 않는다.",
        "같은 역할의 위계·강조색을 통일하고 배경 대비를 확보한다. 원본 로고 비율·여백을 지키고 예시 문구·로고는 복제하지 않는다.",
        "표는 병합·머리글 계층과 모든 셀을 유지한다. 내용 폭과 줄바꿈에 맞춰 행 높이를 정하고 비교 수량은 부호·정밀도·단위를 지켜 우측 정렬한다.",
        "차트는 범주·계열·값·축·단위·범례의 대응을 유지한다. 도식은 상하위와 동급을 구분하고 연결 방향·분기를 보존하며 선과 글자를 분리한다.",
        *(f"- {value}" for value in summary.values()),
    ]


def _measured_md(package, width, height, summary):
    shared = package.get("shared_body_frame_id")
    # Before review there may be exactly one body layout and no shared choice.
    # Ambiguous layouts must wait for the reviewer's explicit selection.
    frame, = [f for f in package["frames"] if f["role"] == "body"
              and (not shared or f["frame_id"] == shared)]
    fields, styles, panels, images = {}, {}, [], []
    for element in frame["elements"]:
        field = (element.get("header_field") or {}).get("key") or element.get("dynamic_key")
        if field in ("breadcrumb", "title", "page_number"):
            if field in fields:
                return None
            fields[field] = _box(element.get("text_region") or element["bounds"])
            runs = list(ET.fromstring(element["svg"]).iter())
            inks = sorted({r.get("fill") for r in runs if _hex(r.get("fill"))})
            sizes = {float(r.get("font-size")) for r in runs if r.get("font-size")}
            if len(sizes) == 1 and 0 < (size := sizes.pop()) <= fields[field][3]:
                inks.append(f"{size:.2f}px")
            styles[field] = " ".join(inks) or "text"
        elif element["kind"] == "rect":
            x, y, w, h = _box(element["bounds"])
            if y == 0 and h <= frame["body_region"]["y"]:
                node = ET.fromstring(element["svg"])
                if not _hex(node.get("fill")) or any(k in node.attrib for k in ("transform", "opacity", "fill-opacity", "rx", "ry")):
                    return None
                panels.append((x, y, w, h, node.get("fill")))
        elif element["kind"] in ("image", "path"):
            images.append(element)
    # Sub-pixel OOXML rounding can extend a full-width strip beyond the canvas.
    strip, = [box for box in panels if box[0] == 0 and abs(box[2]-width) < 1]
    _, _, _, h, color = strip
    rows = [("header", (0, 0, width, h), color),
            ("route", fields["breadcrumb"], styles["breadcrumb"]),
            ("title", fields["title"], styles["title"])]
    note = ""
    if len(panels) > 1:
        right, = [box for box in panels if box != strip]
        x, _, w, rh, accent = right
        if abs(x+w-width) >= 1 or abs(rh-h) >= 1:
            return None
        rows.append(("right", (x, 0, width-x, h), accent))
        seams = []
        for image in images:
            ix, iy, iw, ih = _box(image["bounds"])
            if iy == 0 and abs(ih-h) < 1 and ix < x <= ix+iw+1:
                seams.append((image, ix, iw))
        if seams:
            (image, ix, iw), = seams
            vertices = _triangle(image, accent)
            if not vertices:
                return None
            rows.append(("diagonal", (ix, 0, iw, h), accent))
            note = " ".join(f"({ix+a*iw}, {b*h})" for a, b in vertices)
    lines = ["## 공통 영역 실측값", "", "|항목|값|", "|---|---|", f"|Canvas|{width} x {height} px|"]
    if "page_number" in fields:
        box = fields["page_number"]
        lines.append("|Page number|" + ", ".join(f"{k}={v}" for k, v in zip("xywh", box)) + "|")
    lines.extend(["", "|role|x|y|w|h|style|", "|---|---|---|---|---|---|"])
    for role, box, fill in rows:
        lines.append("|" + "|".join(map(str, (role, *box, fill))) + "|")
    return "\n".join([*lines, "", note, "", *_style_rules(summary)])


def skill_review(package, instructions):
    """Offer only a reversible candidate. Never edit authored instructions or invent missing slots."""
    result = {"fixedHeaderStatus": "unsupported", "candidate": None, "designSummary": {}}
    if not package:
        return result
    try:
        result["designSummary"] = _design_summary(package)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        # Incomplete legacy body evidence must not disable fixed-frame review.
        pass
    try:
        canvas = package["source_canvas"]["logicalSize"]
        w, h = canvas["width"], canvas["height"]
        text = (instructions or {}).get("text", "")
        def status(md):
            boxes = extract_fixed_geometry(md, w, h, typography=True)
            if not boxes or not {"route", "title"} <= boxes.keys():
                return "missing_geometry" if md.strip() else "missing_skill"
            route = boxes["route"]
            return "overlap" if route["y"] + route["h"] > boxes["title"]["y"] else "ready"

        result["fixedHeaderStatus"] = status(text)
        if result["fixedHeaderStatus"] in ("ready", "overlap") or (
                text.strip() and (instructions or {}).get("source") != "extracted"):
            return result
        supplement = _measured_md(package, w, h, result["designSummary"])
        if supplement:
            candidate = text + ("\n\n" if text else "") + supplement
            if status(candidate) == "ready":
                result["candidate"] = {"source": "extracted", "text": candidate}
    except (TypeError, KeyError, ValueError, OverflowError, OSError, ET.ParseError, Image.DecompressionBombError):
        pass
    return result
