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


def registered_colors(case, style, *, table):
    """Prefer reviewed component roles to an unranked theme swatch list."""
    if not style or not case.get("registration"):
        return
    components = sorted(style.get("components", ()), key=lambda item: -item["count"])
    headers = sorted(style.get("tables", ()), key=lambda item: -item["count"])
    panels = [item.get("fill") for item in components if item["kind"] == "panel"]
    fills = [item["header_fill"] for item in headers]
    emphasis = [item.get("fill") for item in components
                if item["kind"] in ("number_chip", "accent_bar")]
    detail = [item.get("fill") for item in components if item["kind"] in ("tile", "label", "bar")]
    brand = dict(case.get("brand") or {})
    primary = (fills + panels if table else panels + fills) + detail
    for key, values in (("fill", primary), ("accent", emphasis)):
        colors = [_color(value) for value in values]
        if any(colors):
            brand[key] = list(dict.fromkeys(c for c in (*colors, *brand.get(key, ())) if c))[:8]
    case["brand"] = brand


def _adaptive_roles(palette, candidates):
    paper = palette["paper"]
    pole = max(("#000000", "#FFFFFF"), key=lambda c: _contrast(c, paper))
    text = _readable(palette["text"], pole, paper)
    section = _readable(palette["section"], pole, paper)
    # Keep a second observed hue only when distinct from the primary brand.
    hues = [c for c in candidates if rgb_to_hsv(*_rgb(c))[1] >= .2]
    primary = section if rgb_to_hsv(*_rgb(section))[1] >= .2 else None
    accent = next((c for c in hues if not primary or _distance(c, primary) >= .10), None)
    accent = accent or section
    secondary = next((c for c in hues if _distance(c, accent) >= .10
                      and (not primary or _distance(c, primary) >= .08)), section)

    def surface(hue, strength):
        for step in range(10, 0, -1):
            fill = _mix(paper, hue, strength * step / 10)
            if all(_contrast(c, fill) >= 4.5 for c in (text, section)):
                return fill
        return paper

    soft, focus = surface(section, .06), surface(accent, .13)
    backgrounds = paper, soft, focus
    focus_ink = _readable(accent, section, *backgrounds)
    series = _readable(_mix(secondary, paper, .22), section, *backgrounds)
    track = _mix(paper, section, .16)
    # Separate marks from the section stroke without inventing a new hue.
    mark = next((shade for step in range(21) for target in (paper, pole)
                 if _contrast((shade := _mix(accent, target, step / 20)), section) >= 2
                 and all(_contrast(shade, bg) >= 3 for bg in (*backgrounds, track))), focus_ink)
    palette.update(
        section=section, ink=section, text=text, soft=soft, focus_surface=focus,
        accent=mark, focus_ink=focus_ink, series=series,
        data_ink=_readable(secondary, section, *backgrounds),
        muted=_readable(palette["muted"], text, *backgrounds),
        highlight=_readable(accent, paper, section),
        line=_mix(paper, section, .24),
        track=track if min(_contrast(track, c) for c in (mark, series)) >= 3 else paper,
    )


def editorial_colors(colors, case, kind):
    """Current adaptive snapshots only. Leave frame and header paints intact."""
    paper, section = colors["paper"], colors["section"]
    pole = max(("#000000", "#FFFFFF"), key=lambda c: _contrast(c, paper))
    surface = _mix(paper, section, .10)
    if _contrast(pole, surface) >= 4.5:
        colors["message_surface"] = surface
    colors["message_ink"] = _readable(section, pole, colors["message_surface"])
    if kind not in ("chart", "table"):
        return

    # Prefer an observed contrasting hue over another shade of the brand.
    sources = (case.get("brand") or {}, case.get("local_style") or {})
    hues = dict.fromkeys(c for source in sources for key in ("accent", "fill", "stroke", "text_color")
                         for value in source.get(key, ()) if (c := _color(value))
                         and rgb_to_hsv(*_rgb(c))[1] >= .2)
    hue = max(hues, key=lambda c: _distance(c, section), default=section)
    if _distance(hue, section) < .08:
        hue = section
    focus = _mix(paper, hue, .13)
    if min(_contrast(focus, c) for c in (section, colors["text"], colors["muted"])) >= 4.5:
        colors["focus_surface"] = focus
    surfaces = paper, colors["soft"], colors["focus_surface"], colors["plot_surface"]
    colors["focus_ink"] = _readable(hue, pole, *surfaces)
    track = _mix(paper, section, .10)
    backgrounds = (*surfaces, track)

    def visible(color):
        return all(_contrast(color, bg) >= 3 for bg in backgrounds)

    # Preserve hue as far as the mark and stroke contrast budgets allow.
    shades = (_mix(hue, target, i / 40) for i in range(41) for target in (pole, paper))
    mark = next((c for c in shades if visible(c) and _contrast(c, section) >= 2), colors["accent"])
    # Separate the three ranks even when the source has only one hue.
    tones = (_mix(section, paper, i / 40) for i in range(41))
    series = max(filter(visible, tones),
                 key=lambda c: min(_contrast(c, section), _contrast(c, mark)),
                 default=section)
    colors.update(accent=mark, series=series,
                  track=track if min(_contrast(track, c) for c in (mark, series)) >= 3 else paper)


def role_colors(base, case=None, *, adaptive=False):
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
    if adaptive:
        if case is not None and case.get("registration"):
            candidates = dict.fromkeys((*brand.get("accent", ()), *brand.get("fill", ()), *candidates))
        _adaptive_roles(palette, candidates if case is not None else [accent])
    return palette
