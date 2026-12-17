"""Deck-wide layout constraints for source-preserving skill authoring."""
from collections import Counter, defaultdict
import re
from xml.etree import ElementTree as ET

from .peer_layout import SVG, _num, _plain


def layout_guidance(header):
    rules = (
        " Keep the same roles consistent across slides. Use one header fill per table level. "
        "Within MD rules, size dense columns to measured content. Keep each quantity "
        "intact with its sign, precision and unit. Wrap prose and grow rows with "
        "consistent padding before shrinking type. Preserve every cell and value. "
        "Right-align comparable quantities per column at one inset, excluding IDs. "
        "Use regular weight for detail and reserve bold for source-defined totals "
        "or explicit highlights, never a whole column by default. "
        "Measure wrapped rows before allocating space to summaries. Align corresponding nodes "
        "in parallel stages on shared centerlines and leave connectors clear of glyphs. "
        "Keep repeated badge geometry identical, wrapping text inside the circle."
    )
    if not header:
        return rules
    left = header["title"]["x"]
    width = header["width"]
    top = header["header"]["h"]
    limit = (header.get("number") or {}).get("y", header["height"])
    if not (0 <= left < width/2 and top < limit):
        return rules
    return rules + (
        f" Use the same statement lane on each body page directly below y={top:.2f}, "
        f"centered at x={width/2:.2f}. Place a page-wide governing assertion here, "
        "not in the middle of a diagram. Keep local notes next to their evidence. "
        f"Use x={left:.2f}, width={width-2*left:.2f} for a separate closing strip "
        f"above y={limit:.2f}, clear of all footer logos and page numbers. "
        "Keep the skill's closing fill, ink, corners and inset consistent. If unspecified, "
        "reuse the header's dominant solid background and contrasting title ink for a "
        "distinct conclusion. Reserve the skill's accent for the same semantic role "
        "across governing text, data and actions. Never fill absent roles, "
        "repeat the same claim or force a strip over payload. Preserve explicit source styling."
    )


def _closing_strip(root, header):
    """Only compare simple centered labels inside a distinct lower strip."""
    width, height = header["width"], header["height"]
    limit = (header.get("number") or {}).get("y", height)
    candidates = []
    for parent in [root, *root.findall(SVG+"g")]:
        if not _plain(parent):
            continue
        for rect, label in zip(parent, list(parent)[1:]):
            if (rect.tag != SVG+"rect" or label.tag != SVG+"text"
                    or label.get("text-anchor") != "middle" or not _plain(rect) or not _plain(label)
                    or rect.get("fill") in (None, "none", "transparent") or not label.get("id")
                    or not "".join(label.itertext()).strip()):
                continue
            try:
                x, y, w, h = (_num(rect, k) for k in ("x", "y", "width", "height"))
                if not (w >= .6*width and 0 < h <= .15*height and y >= limit-.18*height
                        and y+h <= limit and abs(x+w/2-width/2) <= .02*width
                        and abs(_num(label, "x")-width/2) <= .02*width
                        and y < _num(label, "y") < y+h):
                    continue
                candidates.append((w, rect.get("fill").lower(), float(rect.get("rx", 0)) >= h*.45))
            except (TypeError, ValueError):
                continue
    return candidates[0] if len(candidates) == 1 else None


def strip_outliers(pages, header):
    """A missing role is valid. Flag only drift from a clear majority of comparable strips."""
    if not header:
        return set()
    samples = {}
    for index, (payload, _) in enumerate(pages):
        try:
            root = ET.fromstring(payload.get("svg_content") or "")
        except (TypeError, ValueError, ET.ParseError):
            continue
        if strip := _closing_strip(root, header):
            samples[index] = strip
    if len(samples) < 3:
        return set()
    outliers = set()
    for axis in range(3):
        values = [sample[axis] for sample in samples.values()]
        if axis == 0:
            target = sorted(values)[len(values)//2]
            divergent = {i for i, s in samples.items() if abs(s[axis]-target) > .04*header["width"]}
        else:
            target = Counter(values).most_common(1)[0][0]
            divergent = {i for i, s in samples.items() if s[axis] != target}
        if len(divergent)*2 < len(samples):
            outliers.update(divergent)
    return outliers


def table_review(root, receipt):
    """Flag outliers only in known table groups. Keep source colours and values intact."""
    table_ids = {t["element_id"] for t in receipt.get("native_tables") or [] if t.get("element_id")}
    issues = Counter()
    if not table_ids:
        return issues
    for group in root.iter(SVG+"g"):
        if group.get("id") not in table_ids or not _plain(group):
            continue
        try:
            rows = defaultdict(list)
            for cell in group.findall(SVG+"rect"):
                if _plain(cell) and cell.get("fill") not in (None, "transparent", "none"):
                    rows[_num(cell, "y")].append(cell)
            if not rows:
                continue
            header = sorted(rows[min(rows)], key=lambda cell: _num(cell, "x"))
            if len(header) < 3 or len({_num(c, "height") for c in header}) != 1:
                continue
            edges = [(_num(c, "x"), _num(c, "x")+_num(c, "width")) for c in header]
            if any(abs(a[1]-b[0]) > 1 for a, b in zip(edges, edges[1:])):
                continue
            colors = Counter(c.get("fill").lower() for c in header)
            if colors.most_common(1)[0][1] == len(header)-1:
                issues["tableHeaderFill"] += 1
            columns = defaultdict(list)
            for text in group.findall(SVG+"text"):
                if not _plain(text) or not re.fullmatch(r"[+−(\-]?[\d.,]+[%)]?", "".join(text.itertext()).strip()):
                    continue
                if _num(text, "y") <= min(rows)+_num(header[0], "height"):
                    continue
                x = _num(text, "x")
                for left, right in edges:
                    if left < x < right:
                        columns[left].append((text.get("text-anchor", "start"), x))
                        break
            for values in columns.values():
                if len(values) < 3:
                    continue
                anchor, x = Counter(values).most_common(1)[0][0]
                if sum(a != anchor or abs(b-x) > 1 for a, b in values) == 1:
                    issues["numericColumnAlignment"] += 1
        except (ValueError, TypeError):
            continue
    return issues
