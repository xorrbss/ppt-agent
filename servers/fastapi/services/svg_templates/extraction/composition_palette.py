"""Color roles derived from the admitted document, shared by transfer and authoring."""
from colorsys import rgb_to_hsv

from .design_variants import _color, _contrast, _mix, _rgb


def _distance(a, b):
    hue, sat, _ = rgb_to_hsv(*_rgb(a))
    other, _, _ = rgb_to_hsv(*_rgb(b))
    return min(abs(hue - other), 1 - abs(hue - other)) * sat


def _readable(candidate, fallback, *backgrounds):
    for pct in range(0, 101, 5):
        color = _mix(candidate, fallback, pct / 100)
        if all(_contrast(color, bg) >= 4.5 for bg in backgrounds):
            return color
    return fallback


def accent_sample(brand, observations):
    """Keep one contrasting source hue even if neutral colors dominate the top four."""
    fills = brand.get("fill", ())
    anchor = next((v for v in fills if rgb_to_hsv(*_rgb(v))[1] >= .24), None)
    if not anchor:
        return None
    candidates = (v for v in observations if _distance(v, anchor) >= .12)
    return max(candidates, key=lambda v: (_distance(v, anchor), observations[v], v), default=None)


def role_colors(base, case=None):
    """Return a new palette. Explicit transfer roles take priority over heuristics."""
    paper = base["paper"]
    section, accent, ink = base["section"], base["accent"], base["text"]
    if case is not None:
        brand = case.get("brand") or {}
        local = case.get("local_style") or {}
        fills = [_color(v) for v in brand.get("fill", ())]
        section = next((v for v in fills if v and _contrast(v, paper) >= 4.5
                        and rgb_to_hsv(*_rgb(v))[1] >= .2), section)
        candidates = dict.fromkeys(
            color for source in (local, brand) for key in ("accent", "fill", "stroke", "text_color")
            for v in source.get(key, ()) if (color := _color(v)) and color != paper
        )
        distinct = [v for v in candidates if _distance(v, section) >= .12]
        # Do not turn a neutral label into an accent on a monochrome template.
        accent = max(distinct, key=lambda c: (_distance(c, section), _contrast(c, paper)), default=section)
        if _contrast(accent, paper) < 2:
            accent = next((_mix(accent, ink, i / 20) for i in range(1, 21)
                           if _contrast(_mix(accent, ink, i / 20), paper) >= 2), section)
    palette = dict(base)
    if case is not None:
        palette.update(ink=section, section=section, accent=accent, soft=_mix(paper, section, .06),
                       line=_mix(paper, section, .2), muted=_readable(_mix(ink, section, .45), ink, paper))
    # A subtle fill is optional. A readable label is mandatory on either surface.
    for key, fill in (("soft", palette["soft"]), ("focus_surface", _mix(paper, accent, .13))):
        palette[key] = (fill if all(_contrast(fg, fill) >= 4.5
                                   for fg in (ink, section, palette["ink"])) else paper)
    palette.update(
        focus_ink=_readable(accent, ink, palette["focus_surface"], paper),
        series=next((_mix(section, paper, i / 20) for i in range(7, -1, -1)
                     if _contrast(_mix(section, paper, i / 20), paper) >= 3), section),
        highlight=_readable(accent, paper, section),
        muted=_readable(palette["muted"], ink, paper, palette["soft"]),
    )
    return palette

