"""Review a pinned skill without mutating the source package or its published MD."""
import base64
import io
import math
import re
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


def _style_rules(package):
    style = package.get("component_style") or {}
    lines = [
        "## 본문 디자인",
        "제목과 구별되는 핵심 주장은 헤더 아래에, 별도 결론은 하단에 한 번만 둔다. 근거가 없는 띠는 만들지 않는다.",
        "원문 로고의 비율과 여백을 지키고 고정 영역과 겹치지 않게 한다. 예시의 고유 문구와 로고를 복제하지 않는다.",
        "표 머리글은 같은 위계에서 통일하고 숫자는 단위와 자릿수를 맞춘다. 차트는 값과 범례를 보존하고 핵심 차이만 강조한다.",
    ]
    tables = style.get("tables") or []
    if tables:
        table = max(tables, key=lambda t: t.get("count", 0))
        for key, role in (("header_fill", "표 머리글"), ("body_fill", "표 본문"), ("rule_color", "표 구분선")):
            if _hex(table.get(key)):
                lines.append(f"- {role} 기준색 {table[key]}")
    return lines


def _measured_md(package, width, height):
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
    return "\n".join([*lines, "", note, "", *_style_rules(package)])


def skill_review(package, instructions):
    """Offer only a reversible candidate. Never edit authored instructions or invent missing slots."""
    result = {"fixedHeaderStatus": "unsupported", "candidate": None}
    if not package:
        return result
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
                text.strip() and instructions["source"] != "extracted"):
            return result
        supplement = _measured_md(package, w, h)
        if supplement:
            candidate = text + ("\n\n" if text else "") + supplement
            if status(candidate) == "ready":
                result["candidate"] = {"source": "extracted", "text": candidate}
    except (TypeError, KeyError, ValueError, OverflowError, OSError, ET.ParseError, Image.DecompressionBombError):
        pass
    return result
