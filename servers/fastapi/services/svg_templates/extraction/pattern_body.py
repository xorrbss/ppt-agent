"""Editorial body compositions for validated transfer pages."""

from .transfer_layout import Painter


_INELIGIBLE = "svg_pattern_ineligible"


def _summary(p, items, u):
    x, y, w, h = p.box
    c = p.colors
    panel = 0.405 * w
    pad = 32 * u
    left = x + pad
    inner = panel - 2 * pad
    first = items[0]
    p.rect(x, y, panel, h, c["section"])
    p.text(
        "ordinal.0",
        "01",
        [left, y + 0.06 * h, 48 * u, 0.10 * h],
        23 * u,
        color=c["highlight"],
        weight=800,
    )
    p.text(
        "items.0.title",
        first["title"],
        [left + 52 * u, y + 0.06 * h, inner - 52 * u, 0.10 * h],
        28 * u,
        color=c["paper"],
        weight=700,
    )
    p.text(
        "items.0.metric",
        first["metric"],
        [left, y + 0.20 * h, inner, 0.215 * h],
        64 * u,
        color=c["paper"],
        weight=800,
    )
    p.text(
        "items.0.body",
        first["body"],
        [left, y + 0.465 * h, inner, 0.30 * h],
        23 * u,
        color=c["paper"],
        anchor="top",
    )
    p.line(left, y + 0.80 * h, left + inner, y + 0.80 * h, c["highlight"], sw=1.5 * u)
    p.text(
        "items.0.detail",
        first["detail"],
        [left, y + 0.82 * h, inner, 0.13 * h],
        20 * u,
        color=c["highlight"],
        weight=700,
    )

    left = x + panel + 42 * u
    right = x + w - 10 * u
    width = right - left
    inset = 48 * u
    p.line(left, y + h / 2, right, y + h / 2, c["line"], sw=2 * u)
    for i, item in enumerate(items[1:], 1):
        top = y + (i - 1) * h / 2
        key = f"items.{i}."
        p.text(
            f"ordinal.{i}",
            f"{i + 1:02d}",
            [left, top + 0.045 * h, inset, 0.105 * h],
            21 * u,
            color=c["section"],
            weight=800,
        )
        p.text(
            key + "title",
            item["title"],
            [left + inset, top + 0.045 * h, 0.57 * width - inset, 0.105 * h],
            26 * u,
            color=c["ink"],
            weight=700,
        )
        p.text(
            key + "metric",
            item["metric"],
            [left + 0.59 * width, top + 0.025 * h, 0.41 * width, 0.145 * h],
            44 * u,
            color=c["section"],
            weight=800,
            align="right",
        )
        p.text(
            key + "body",
            item["body"],
            [left + inset, top + 0.185 * h, width - inset, 0.16 * h],
            22 * u,
            anchor="top",
        )
        p.text(
            key + "detail",
            item["detail"],
            [left + inset, top + 0.37 * h, width - inset, 0.09 * h],
            20 * u,
            color=c["section"],
            weight=700,
        )


def _metric_rows(p, items, u, *, adaptive=False):
    """Keep the original headline scale while aligning peer metrics by row."""
    x, y, w, h = p.box
    c = p.colors
    row = h / len(items)
    label_space = metric_space = 0
    body_size = 22 * u
    if adaptive:
        from .transfer_data import _width

        # Retain a common grid across all rows. Reassign unused label and
        # number space to the explanation, never to a single highlighted row.
        def reserve(field, size):
            return max(_width(item[field]) for item in items) * size * u * 1.12 + 8 * u

        label_need = max(reserve("title", 26), reserve("detail", 20))
        label_space = min(0.06 * w, max(0, 0.23 * w - label_need))
        metric_space = min(0.06 * w, max(0, 0.24 * w - reserve("metric", 44)))
        body_size *= min(1.15, 1 + (label_space + metric_space) / (0.39 * w))
    spare = label_space + metric_space
    p.rect(x + 0.31 * w - label_space, y, 0.26 * w - metric_space, h, c["soft"])
    p.line(x, y, x + w, y, c["section"], sw=3 * u)
    for i, item in enumerate(items):
        t = y + i * row
        key = f"items.{i}."
        p.line(x, t + row, x + w, t + row, c["line"], sw=1.5 * u)
        p.text(
            f"ordinal.{i}",
            f"{i + 1:02d}",
            [x, t + 0.18 * row, 0.06 * w, 0.3 * row],
            21 * u,
            color=c["section"],
            weight=700,
            align="center",
        )
        p.text(
            key + "title",
            item["title"],
            [x + 0.065 * w, t + 0.18 * row, 0.23 * w - label_space, 0.30 * row],
            26 * u,
            color=c["ink"],
            weight=700,
        )
        p.text(
            key + "detail",
            item["detail"],
            [x + 0.065 * w, t + 0.49 * row, 0.23 * w - label_space, 0.4 * row],
            20 * u,
            color=c["text"],
        )
        p.text(
            key + "metric",
            item["metric"],
            [x + 0.32 * w - label_space, t + 0.07 * row, 0.24 * w - metric_space, 0.86 * row],
            44 * u,
            color=c["section"],
            weight=800,
            align="center",
        )
        p.text(
            key + "body",
            item["body"],
            [x + 0.60 * w - spare, t + 0.05 * row, 0.39 * w + spare, 0.9 * row],
            body_size,
            color=c["text"],
        )


def _sequence(p, items, u):
    x, y, w, h = p.box
    c = p.colors
    n = len(items)
    gap = 28 * u
    pitch = (w + gap) / n
    width = pitch - gap
    rail = y + 0.105 * h
    radius = 27 * u
    # The connectors share a baseline. Leave each number on its own solid disc.
    start = x + width / 2
    p.line(start, rail, start + (n - 1) * pitch, rail, c["section"], sw=4 * u)
    p.rect(x, y + 0.82 * h, w, 0.16 * h, c["soft"])
    for i, item in enumerate(items):
        key = f"items.{i}."
        left = x + i * pitch
        mid = left + width / 2
        if i:
            edge = left - gap / 2
            p.line(edge, y + 0.22 * h, edge, y + 0.765 * h, c["line"], sw=1.25 * u)
            p.line(edge, y + 0.85 * h, edge, y + 0.95 * h, c["line"], sw=1.25 * u)
        p.circle(mid, rail, radius, c["section"])
        p.text(
            f"ordinal.{i}",
            f"{i + 1:02d}",
            [mid - 21 * u, rail - 17 * u, 42 * u, 34 * u],
            21 * u,
            color=c["paper"],
            weight=800,
            align="center",
        )
        p.text(
            key + "title",
            item["title"],
            [left, y + 0.20 * h, width, 0.11 * h],
            26 * u,
            color=c["ink"],
            weight=800,
            align="center",
        )
        p.text(
            key + "metric",
            item["metric"],
            [left, y + 0.325 * h, width, 0.115 * h],
            38 * u,
            color=c["section"],
            weight=800,
            align="center",
        )
        p.text(
            key + "body",
            item["body"],
            [left + 5 * u, y + 0.49 * h, width - 10 * u, 0.29 * h],
            21 * u,
            anchor="top",
        )
        p.text(
            key + "detail",
            item["detail"],
            [left + 5 * u, y + 0.835 * h, width - 10 * u, 0.13 * h],
            20 * u,
            color=c["section"],
            weight=700,
            align="center",
        )


def _map(p, page, image, u):
    x, y, w, h = p.box
    c = p.colors
    picture = w - 445 * u
    caption = 58 * u
    # Painter uses centered meet when crop is omitted.
    p.image(image, [x, y, picture, h - caption])
    p.text(
        "caption",
        page["caption"],
        [x, y + h - caption, picture, caption],
        19 * u,
        color=c["section"],
        align="center",
        weight=700,
    )
    left = x + picture + 32 * u
    width = x + w - left
    row = h / len(page["items"])
    for i, item in enumerate(page["items"]):
        top = y + i * row
        key = f"items.{i}."
        p.line(left, top, x + w, top, c["line"] if i else c["section"], sw=(1.5 if i else 3) * u)
        p.text(
            f"ordinal.{i}",
            f"{i + 1:02d}",
            [left, top + 0.08 * row, 50 * u, 0.28 * row],
            24 * u,
            color=c["section"],
            weight=800,
        )
        p.text(
            key + "title",
            item["title"],
            [left + 54 * u, top + 0.08 * row, width - 54 * u, 0.28 * row],
            23 * u,
            color=c["ink"],
            weight=800,
        )
        p.text(
            key + "body",
            item["body"],
            [left, top + 0.405 * row, width, 0.55 * row],
            20 * u,
            anchor="top",
        )


def draw_body_pattern(p: Painter, page, pattern, image=None, *, adaptive=False):
    """Paint one eligible body. The caller discards a rejected candidate."""
    kind = page["type"]
    items = page.get("items", ())
    _, _, w, h = p.box
    u = min(w / 1180, h / 570)
    if u <= 0:
        raise ValueError(_INELIGIBLE)
    try:
        if pattern == "summary_metrics" and kind == "cards" and len(items) == 3:
            _summary(p, items, u)
        elif pattern == "metric_rows" and kind == "cards" and len(items) == 3:
            _metric_rows(p, items, u, adaptive=adaptive)
        elif pattern == "decision_steps" and kind == "flow" and 2 <= len(items) <= 4:
            _sequence(p, items, u)
        elif (
            pattern == "map_notes"
            and kind == "image"
            and image
            and "crop" not in page
            and 1 <= len(items) <= 4
        ):
            _map(p, page, image, u)
        else:
            raise ValueError(_INELIGIBLE)
        for node in p.layer.iter("text"):
            if node.get("data-fit") != "ok":
                raise ValueError(_INELIGIBLE)
            for span in node.iter():
                if "font-size" in span.attrib and float(span.get("font-size")) + 0.001 < 19 * u:
                    raise ValueError(_INELIGIBLE)
    except ValueError as exc:
        if str(exc) == _INELIGIBLE:
            raise
        raise ValueError(_INELIGIBLE) from exc
