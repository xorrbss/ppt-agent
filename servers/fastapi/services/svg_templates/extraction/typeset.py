"""Lay out text in a template's local canvas coordinates without changing its content."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, replace
from xml.etree import ElementTree as ET

import regex

from . import font_metrics
from ._svg_values import FONT_FAMILY as _FAMILY

_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_CLUSTER = regex.compile(r"\X")
_CJK = regex.compile(r"[\p{Hangul}\p{Han}\p{Hiragana}\p{Katakana}\p{East_Asian_Width=Wide}]")
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_MIN_SCALE = 0.8
_MIN_SIZE = 10.0


def _number(value, minimum=-1e7, maximum=1e7):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not minimum <= value <= maximum):
        raise ValueError("invalid_text_measurement")
    return float(value)


def _fmt(value):
    return f"{value:.5f}".rstrip("0").rstrip(".")


@dataclass(frozen=True)
class _Style:
    family: str
    weight: int
    size: float
    color: str
    spacing: float
    italic: bool
    original: str = ""
    alias: str = ""

    def attrs(self, scale):
        # Numeric words in a typeface name invalidate an unquoted CSS family
        # list, including the valid alias that precedes them.
        names = [self.alias, self.family] if self.alias else [self.family]
        attrs = {
            "font-family": ", ".join(
                name if name in {"sans-serif", "serif", "monospace"} else f"'{name}'" for name in names
            ),
            "font-weight": str(self.weight),
            "font-size": _fmt(self.size * scale), "fill": self.color,
            "font-style": "italic" if self.italic else "normal",
        }
        if self.spacing:
            attrs["letter-spacing"] = _fmt(self.spacing)
        if self.original:
            attrs["data-source-font-family"] = self.original
        return attrs


def _style(style):
    family = style.get("font_family") or "sans-serif"
    color = style.get("text_color", "#000000")
    weight = style.get("font_weight", 400)
    italic = style.get("italic", False)
    if (not isinstance(family, str) or not family.strip() or not _FAMILY.fullmatch(family)
            or not isinstance(color, str) or not re.fullmatch("#[0-9a-fA-F]{6}", color)
            or not isinstance(italic, bool)):
        raise ValueError("invalid_text_style")
    if isinstance(weight, str):
        if not re.fullmatch("normal|bold|[1-9][0-9]{0,2}|1000", weight):
            raise ValueError("invalid_text_weight")
        weight = int({"normal": "400", "bold": "700"}.get(weight, weight))
    if type(weight) is not int or not 1 <= weight <= 1000:
        raise ValueError("invalid_text_weight")
    return _Style(family.strip(), weight, _number(style.get("font_size", 16), 0.0001),
                  color, _number(style.get("spacing", 0)), italic)


def _paragraphs(value, binding, typography):
    """Keep the paragraph delimiter outside the source run offsets."""
    paragraphs = typography.get("paragraphs") or [{}]
    style = binding.get("style") or {}
    source = hashlib.sha256(value.encode("utf-8")).hexdigest() == binding.get("text_hash")
    if not source or not all("length" in p for p in paragraphs):
        for i, text in enumerate(value.split("\n")):
            yield paragraphs[min(i, len(paragraphs) - 1)], [(text, _style(style))]
        return

    start = 0
    for i, paragraph in enumerate(paragraphs):
        if i:
            if value[start:start + 1] != "\n":
                raise ValueError("invalid_text_paragraph_offset")
            start += 1
        count = paragraph["length"]
        if type(count) is not int or not 0 <= count <= len(value) - start:
            raise ValueError("invalid_text_paragraph_length")
        end = start + count
        runs = []
        for run in paragraph.get("runs", ()):
            length = run["length"]
            if type(length) is not int or not 0 <= length <= end - start:
                raise ValueError("invalid_text_run_length")
            runs.append((value[start:start + length], _style({**style, "italic": False, **run})))
            start += length
        if not runs:
            runs.append((value[start:end], _style(style)))
            start = end
        if start != end:
            raise ValueError("invalid_text_run_offset")
        yield paragraph, runs
    if start != len(value):
        raise ValueError("invalid_text_paragraph_offset")


@dataclass(frozen=True)
class _Glyph:
    text: str
    style: _Style
    advance: float
    left: float
    top: float
    right: float
    bottom: float
    ascent: float
    descent: float
    outer_ascent: float
    outer_descent: float
    cjk: bool

    @property
    def space(self):
        return self.text in (" ", "\t", "\u3000")


class _Measure:
    """Per-render cache. No source or replacement text enters the font cache."""

    def __init__(self):
        self.cache = {}
        self.faces = {}
        self.missing = False

    def _face(self, style):
        if style not in self.faces:
            face = font_metrics.resolve(style.family, style.weight, style.italic)
            resolved = style
            # A weight-specific legacy name may only be exposed to CSS through
            # its typographic family. Require both names to resolve to one face.
            if face:
                alias = face.face.family
                if (alias.casefold() != style.family.casefold() and _FAMILY.fullmatch(alias)
                        and font_metrics.resolve(alias, style.weight, style.italic) is face):
                    resolved = replace(style, alias=alias)
            self.faces[style] = face, resolved
        return self.faces[style]

    def glyph(self, text, style):
        key = text, style
        if key in self.cache:
            return self.cache[key]
        display = " " if text in ("", "\t", "\n") else text
        face, style = self._face(style)
        if face and not face.supports(display):
            substitute = font_metrics.substitute(display, style.weight)
            if substitute:
                family, face = substitute
                style = replace(style, original=style.family, family=family, alias="",
                                weight=style.weight if face.face.variable else face.face.weight,
                                italic=face.face.italic)
        if not face or not face.supports(display):
            self.missing = True
            face = font_metrics.fallback(style.weight)
        size = style.size
        if face and face.supports(display):
            advance, left, top, right, bottom = face.measure(display)
            ascent = face.ascent + face.leading / 2
            descent = face.descent + face.leading / 2
            outer_ascent = face.outer_ascent
            outer_descent = face.outer_descent
        else:
            # Unknown glyphs cannot be verified. Reserve a full em for placement.
            advance, left, top, right, bottom = 1, 0, -0.8, 1, 0.2
            ascent, descent = 0.8, 0.2
            outer_ascent, outer_descent = 1.0, 0.25
        cjk = bool(_CJK.match(text))
        if cjk or style.alias:
            # CJK line boxes can include the platform fallback's full em even
            # when a named face paints a shorter visible glyph.
            outer_ascent = max(outer_ascent, 1.09)
            outer_descent = max(outer_descent, 0.25)
        glyph = _Glyph(text, style, advance * size, left * size, top * size,
                       right * size, bottom * size, ascent * size, descent * size,
                       outer_ascent * size, outer_descent * size, cjk)
        self.cache[key] = glyph
        return glyph

    def hard_lines(self, runs):
        line = []
        blank = runs[0][1]
        for text, style in runs:
            for cluster in _CLUSTER.findall(text):
                if cluster == "\n":
                    yield line or [self.glyph("", style)]
                    line = []
                    blank = style
                else:
                    line.append(self.glyph(cluster, style))
        yield line or [self.glyph("", blank)]


def _glyph_bounds(g, advance, scale, left, right):
    """Include glyph overhang in both wrapping and horizontal placement."""
    if g.text:
        left = min(left, advance + g.left * scale)
        right = max(right, advance + max(g.right, g.advance) * scale)
    return left, right


def _wrap(glyphs, width, scale):
    """Prefer word boundaries, allowing breaks between CJK and inside long words."""
    start = 0
    while start < len(glyphs):
        advance = left = right = 0.0
        boundary = start
        for i in range(start, len(glyphs)):
            g = glyphs[i]
            if i > start:
                prev = glyphs[i - 1]
                if prev.space or ((prev.cjk or g.cjk) and g.text not in "、。，！？：；）】」』"):
                    boundary = i
                advance += prev.style.spacing
            left, right = _glyph_bounds(g, advance, scale, left, right)
            advance += g.advance * scale
            if right - left > width and i > start:
                end = boundary if boundary > start else i
                yield glyphs[start:end], True
                start = end
                break
        else:
            yield glyphs[start:], False
            return


@dataclass
class _Line:
    glyphs: list[_Glyph]
    x: list[float]
    baseline: float
    newline: bool
    gaps: set[int]


def _horizontal(glyphs, width, scale, align, soft, center_offset=0.0):
    positions = []
    advance = left = right = 0.0
    for g in glyphs:
        positions.append(advance)
        left, right = _glyph_bounds(g, advance, scale, left, right)
        advance += g.advance * scale + g.style.spacing
    # xml:space preserves trailing blanks, including their advance.
    extent = right - left
    gaps = set()
    free = width - extent
    if soft and align == "justify" and free > 0:
        gaps = {i for i, g in enumerate(glyphs[:-1]) if g.space and not glyphs[i + 1].space}
        if not gaps:
            gaps = {i for i, g in enumerate(glyphs[:-1]) if g.cjk and glyphs[i + 1].cjk}
    offset = -left + {"left": 0, "center": 0.5, "right": 1, "justify": 0}[align] * free
    if align == "center" and free > 0:
        offset += min(free / 2, max(-free / 2, center_offset))
    # Preserve spare space for glyph side bearings and fractional CSS rounding.
    # Never take it from the measured line width or shift a centered line.
    if free > 0 and not gaps and align in {"left", "right"}:
        bearing = min(free / 2, 1.5, glyphs[0].style.size * scale * 0.12)
        offset += bearing if align == "left" else -bearing
    for i in range(len(positions)):
        positions[i] += offset
        if i in gaps:
            offset += free / len(gaps)
    return positions, gaps, extent > width + 0.001


def _balance_words(glyphs, width, scale, count):
    """Repartition a short replacement paragraph without changing any glyphs.

    Keep the fitted line count. Prefer word boundaries, with Korean syllable
    boundaries available for long phrases. Never insert a hard line break.
    """
    n = len(glyphs)
    if not (2 <= count <= 10 and count < n <= 384 and any(g.space for g in glyphs)):
        return None
    prefix = [0.]
    stops = [(0, 0.)]
    for i, g in enumerate(glyphs, 1):
        prefix.append(prefix[-1] + g.advance * scale + g.style.spacing)
        if i == n:
            stops.append((i, 0.))
        elif not glyphs[i].space and glyphs[i].text not in ".,:;!?%、。，！？：；）】」』)]}":
            if g.space:
                stops.append((i, 0.))
            elif g.cjk and glyphs[i].cjk:
                stops.append((i, .13))
    target = prefix[-1] / count
    if target <= 0:
        return None
    states = {0: (0., [])}
    for line in range(count):
        pending = {}
        for end, penalty in stops[1:]:
            if (end == n) != (line == count-1):
                continue
            for start, (cost, breaks) in states.items():
                if end <= start:
                    continue
                span = prefix[end] - prefix[start] - glyphs[end-1].style.spacing
                if span > width or span <= 0:
                    continue
                score = cost + penalty + (span/target - 1)**2
                if end not in pending or score < pending[end][0]:
                    pending[end] = score, [*breaks, end]
        if not pending:
            return None
        states = pending
    if n not in states:
        return None
    result, start = [], 0
    for end in states[n][1]:
        part = glyphs[start:end]
        if _horizontal(part, width, scale, "left", True)[-1]:
            return None
        result.append((part, end < n))
        start = end
    return result


def _rows(hard, width, scale, balance):
    if not balance:
        return _wrap(hard, width, scale)
    rows = list(_wrap(hard, width, scale))
    if len(rows) > 1:
        balanced = _balance_words(hard, width, scale, len(rows))
        if balanced:
            return balanced
    if (len(rows) > 1 and len(rows[-1][0]) * 2 < len(rows[0][0])
            and all(g.cjk and g.text.isalnum() for g in hard)):
        # Redistribute a short last line only where every grapheme is a legal
        # break. Mixed widths still have to fit at the current font size.
        count = math.ceil(len(hard) / len(rows))
        chunks = [hard[i:i + count] for i in range(0, len(hard), count)]
        if all(sum(g.advance * scale + g.style.spacing for g in row)
               - row[-1].style.spacing <= width for row in chunks):
            return [(row, i < len(chunks) - 1) for i, row in enumerate(chunks)]
    return rows


def _layout(paragraphs, width, height, anchor, wrap, scale, balance=False,
            *, dense=False, anchor_offset=0.0, center_offset=0.0):
    lines = []
    cursor = 0.0
    upper, lower = math.inf, -math.inf
    previous_ink = -math.inf
    savings = 0.0
    envelopes = []
    overflow = False
    for p, hard_lines in paragraphs:
        align = p.get("align", "left")
        if align not in ("left", "center", "right", "justify"):
            raise ValueError("invalid_text_alignment")
        before = _number(p.get("before", 0), 0)
        after = _number(p.get("after", 0), 0)
        cursor += before
        for hard in hard_lines:
            for glyphs, soft in _rows(hard, width if wrap else math.inf, scale, balance):
                above = max(g.ascent for g in glyphs) * scale
                below = max(g.descent for g in glyphs) * scale
                natural = above + below
                step = (_number(p["line_px"], 0.0001) if p.get("line_px") is not None
                        else natural * _number(p.get("line_spacing", 1), 0.0001))
                baseline = cursor + above + (step - natural) / 2
                ink_above = max(-g.top for g in glyphs) * scale
                ink_below = max(g.bottom for g in glyphs) * scale
                # Preserve paragraph leading unless adjacent rows of actual
                # glyphs would overlap at the requested line advance.
                if ink_above + ink_below > 0:
                    shift = max(0.0, previous_ink + 0.5 + ink_above - baseline)
                    baseline += shift
                    cursor += shift
                    if (dense and lines and not lines[-1].newline
                            and p.get("line_px") is None and p.get("line_spacing", 1) == 1):
                        # Only soft wraps with automatic leading can give up
                        # slack. Keep at least an em of baseline advance and
                        # a visible gap even between tall adjacent glyphs.
                        em = max(g.style.size for g in glyphs) * scale
                        pitch = baseline - lines[-1].baseline
                        clearance = baseline - ink_above - previous_ink
                        savings += max(0.0, min(step * 0.2, pitch - em * 1.05,
                                               clearance - max(1.5, em * 0.13)))
                    previous_ink = baseline + ink_below
                positions, gaps, too_wide = _horizontal(glyphs, width, scale, align, soft, center_offset)
                lines.append(_Line(glyphs, positions, baseline, not soft, gaps))
                overflow |= too_wide
                # Chromium may round the baseline and font ascent independently.
                # Reserve the exposed top pixel without inflating every line step.
                top = baseline - math.ceil(max(ink_above, max(g.outer_ascent for g in glyphs) * scale)) - 1
                bottom = baseline + math.ceil(max(ink_below, max(g.outer_descent for g in glyphs) * scale))
                if len(lines) == 1:
                    top -= before
                upper = min(upper, top)
                lower = max(lower, bottom)
                if dense:
                    envelopes.append((top, bottom, savings))
                cursor += step
        cursor += after
    lower += after
    lines[-1].newline = False
    if savings and lower - upper > height:
        # Reclaim only the leading needed for this box. Recheck the full
        # outer metrics, including any taller intermediate runs.
        fraction = min(1.0, (lower - upper - height) / savings)
        for line, (_, _, saved) in zip(lines, envelopes, strict=True):
            line.baseline -= saved * fraction
        cursor -= savings * fraction
        upper = min(a - saved * fraction for a, _, saved in envelopes)
        lower = max(b - saved * fraction for _, b, saved in envelopes) + after
    # Preserve the natural baseline when possible. The browser rounds the
    # outside ascent and descent separately, including on fractional sizes.
    preferred = anchor_offset + (height - cursor) * {"top": 0, "middle": 0.5, "bottom": 1}[anchor]
    if lower - upper > height + 0.001:
        overflow = True
    else:
        preferred = max(-upper, min(preferred, height - lower))
    for line in lines:
        line.baseline += preferred
    return lines, overflow


def _compact_line(measure, paragraph, glyphs, width, height, anchor, scale):
    """Place a short unbroken label using the installed face's actual side bearings."""
    style = glyphs[0].style
    if (not 2 <= len(glyphs) <= 128 or style.spacing or style.original or style.italic
            or not all(g.cjk and g.text.isalnum() and g.style == style for g in glyphs)):
        return None
    size = style.size * scale
    advance = sum(g.advance for g in glyphs) * scale
    max_tracking = size * 0.04
    if advance - max_tracking * (len(glyphs) - 1) > width:
        return None
    face, _ = measure._face(style)
    if not face:
        return None
    # FreeType's layout bbox includes empty bearings. Measure the nonempty
    # pixels at the face's high resolution before moving any glyph closer.
    bearings = {}
    with face._lock:
        for g in glyphs:
            if g.text in bearings:
                continue
            mask, offset = face.font.getmask2(g.text, mode="L", anchor="ls")
            bbox = mask.getbbox()
            if not bbox:
                return None
            bearings[g.text] = ((bbox[0] + offset[0]) * size / face.font.size,
                                (bbox[2] + offset[0]) * size / face.font.size)
    left = max(0.0, 0.4 - bearings[glyphs[0].text][0])
    last = glyphs[-1]
    end = max(last.advance * scale, bearings[last.text][1])
    right = max(0.5, min(0.1 * size, size - end))
    room = width - left - right
    extent = advance + end - last.advance * scale
    tracking = max(0.0, (extent - room) / (len(glyphs) - 1))
    if tracking > max_tracking:
        return None
    for first, second in zip(glyphs, glyphs[1:]):
        gap = first.advance * scale - bearings[first.text][1] + bearings[second.text][0]
        if gap <= tracking or (tracking > 0.01 and gap - tracking < size * 0.06):
            return None
    tracked = replace(style, spacing=-tracking)
    positioned = [replace(g, style=tracked,
                          left=bearings[g.text][0] / scale, right=bearings[g.text][1] / scale)
                  for g in glyphs]
    lines, failed = _layout([(paragraph, [positioned])], room, height, anchor, False, scale)
    if failed:
        return None
    # Each origin is explicit. Do not combine these positions with SVG
    # length adjustment, negative letter spacing or outline scaling.
    line = lines[0]
    line.x = [pos + left for pos in line.x]
    line.glyphs = glyphs
    line.gaps = set(range(len(glyphs) - 1))
    return lines


def _center_tight_rows(lines, paragraph, height, scale):
    """Reposition wrapped rows when outer line boxes fail but real ink fits."""
    if (len(lines) < 2 or paragraph.get("line_px") is not None
            or paragraph.get("line_spacing", 1) != 1):
        return
    before, after = paragraph.get("before", 0), paragraph.get("after", 0)
    extents = [(max(-g.top for g in line.glyphs) * scale,
                max(g.bottom for g in line.glyphs) * scale) for line in lines]
    available = height - before - after - sum(a + b for a, b in extents)
    gap = min(1.5, available / (len(lines) + 1))
    if gap < 1.25:
        return
    cursor = before + (available - gap * (len(lines) - 1)) / 2
    for line, (above, below) in zip(lines, extents):
        line.baseline = cursor + above
        cursor = line.baseline + below + gap


def _paint(node, lines, x, y, width, scale, verified):
    tag = "{http://www.w3.org/2000/svg}tspan" if str(node.tag).startswith("{") else "tspan"
    substitutions = 0
    for line in lines:
        start = 0
        for i, glyph in enumerate(line.glyphs):
            if (i + 1 < len(line.glyphs) and i not in line.gaps
                    and line.glyphs[i + 1].style == glyph.style):
                continue
            part = line.glyphs[start:i + 1]
            style = glyph.style
            span = ET.SubElement(node, tag, style.attrs(scale),
                                 x=_fmt(x + line.x[start]), y=_fmt(y + line.baseline))
            span.text = "".join(g.text for g in part)
            if style.original:
                substitutions += len(part)
            # Limit accumulated advance drift at a run boundary or a tight
            # edge. The target is the measured advance, never the box width.
            # Spacing adjustment leaves every glyph's outline untouched.
            if verified and len(part) > 1 and not line.gaps and not span.text.isspace():
                length = sum(g.advance for g in part) * scale + style.spacing * (len(part) - 1)
                remaining = width - line.x[start] - length
                if (length > 0 and (style.alias or i + 1 < len(line.glyphs)
                                    or remaining < max(1.0, len(part) * 0.5))):
                    span.set("textLength", _fmt(round(length * 64) / 64))
                    span.set("lengthAdjust", "spacing")
            start = i + 1
        if line.newline:
            # A tail inherits the parent font and paints another preserved
            # space after the last glyph. Give the delimiter its own origin.
            delimiter = ET.SubElement(node, tag, line.glyphs[0].style.attrs(scale),
                                      x=_fmt(x), y=_fmt(y + line.baseline))
            delimiter.text = "\n"
    if substitutions:
        node.set("data-font-substitutions", str(substitutions))


def render_text(node: ET.Element, value: str, binding: dict, *, ink_bounds=None) -> dict:
    """Replace a text slot's children, returning fit evidence in local coordinates."""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    if _INVALID_XML.search(value):
        raise ValueError("invalid_xml_text")
    typography = binding.get("typography") or {}
    measure = _Measure()
    lines, overflow, scale = [], False, 1.0
    if value:
        x, y, width, height = map(_number, binding["local_box"])
        left, top, right, bottom = map(_number, typography.get("insets", (0, 0, 0, 0)))
        # Keep fractional advances off the outer pixel boundary.
        guard = min(0.5, max(0, width - left - right) / 16)
        replacement = (binding.get("kind") == "text" and
                       hashlib.sha256(value.encode("utf-8")).hexdigest() != binding.get("text_hash"))
        paragraphs = [(p, list(measure.hard_lines(runs)))
                      for p, runs in _paragraphs(value, binding, typography)]
        if replacement:
            # A CJK fallback can paint the full em beyond a narrower design
            # advance. Leave room for that bearing at either aligned edge.
            bearing = max((g.style.size - g.advance for g in measure.cache.values()
                           if g.cjk and not g.space), default=0.0)
            guard = max(guard, min(2.5, bearing + 0.5, max(0, width - left - right) / 8))
        width -= left + right + 2 * guard
        height -= top + bottom
        anchor = typography.get("anchor", "top")
        wrap = typography.get("wrap", True)
        if anchor not in ("top", "middle", "bottom") or not isinstance(wrap, bool):
            raise ValueError("invalid_text_layout")
        smallest = min(g.style.size for g in measure.cache.values())
        floor = max(_MIN_SCALE, _number(typography.get("min_font_scale", _MIN_SCALE), 0, 1),
                    min(1.0, _MIN_SIZE / smallest))
        anchor_offset = center_offset = 0.0
        reserved = binding.get("reflow_box")
        original = binding.get("box")
        if (replacement and reserved and original
                and binding["local_box"][2:] == reserved[2:]):
            # Keep center and vertical anchors as close to the source as
            # possible even when most whitespace is on one side.
            ratio = {"top": 0, "middle": 0.5, "bottom": 1}[anchor]
            anchor_offset = original[1] - reserved[1] + ratio * (original[3] - reserved[3])
            center_offset = original[0] - reserved[0] + (original[2] - reserved[2]) / 2

        def fit(at_scale):
            return _layout(paragraphs, width, height, anchor, wrap, at_scale, replacement,
                           dense=binding.get("kind") == "text" and not measure.missing,
                           anchor_offset=anchor_offset, center_offset=center_offset)

        lines, overflow = fit(scale)
        if overflow and floor < 1.0:
            scale = floor
            lines, overflow = fit(scale)
            if not overflow:
                high = 1.0
                for _ in range(7):
                    mid = (scale + high) / 2
                    candidate, failed = fit(mid)
                    if failed:
                        high = mid
                    else:
                        lines, scale = candidate, mid
        if (replacement and overflow and not measure.missing and len(paragraphs) == 1
                and len(paragraphs[0][1]) == 1):
            paragraph, hard = paragraphs[0]
            compact = _compact_line(measure, paragraph, hard[0], width + 2 * guard,
                                    height, anchor, scale)
            if compact:
                lines, overflow = compact, False
                width, guard = width + 2 * guard, 0.0
            elif len(lines) > 1:
                # Keep the conservative overflow report if full outer metrics
                # still do not fit, even after improving visible placement.
                _center_tight_rows(lines, paragraph, height, scale)
    node[:] = []
    node.text = None
    node.attrib.pop("xml:space", None)
    node.attrib.pop("data-font-substitutions", None)
    node.set(_SPACE, "preserve")
    node.set("data-fit", "overflow" if overflow else "unverified" if measure.missing else "ok")
    if lines:
        node.set("text-anchor", "start")
        node.set("text-rendering", "geometricPrecision")
        _paint(node, lines, x + left + guard, y + top, width, scale, not measure.missing)
        if ink_bounds is not None and not measure.missing:
            for line in lines:
                visible = [(pos, g) for pos, g in zip(line.x, line.glyphs) if g.text and not g.space]
                if visible:
                    origin, baseline = x + left + guard, y + top + line.baseline
                    ink_bounds.append((
                        origin + min(pos + g.left * scale for pos, g in visible),
                        baseline + min(g.top * scale for _, g in visible),
                        origin + max(pos + g.right * scale for pos, g in visible),
                        baseline + max(g.bottom * scale for _, g in visible),
                    ))
    return {"overflow": overflow, "lines": len(lines), "font_missing": measure.missing, "scale": scale}
