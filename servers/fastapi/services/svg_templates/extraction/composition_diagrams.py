"""Optional v6 compositions for directed dependencies and ordered milestones."""

from copy import copy

from .transfer_data import _width
from .transfer_layout import Painter
from .vector_graphics import _arrow, _point, _routes


def propose(page: dict) -> str | None:
    return {"architecture": "dependency_graph", "timeline": "milestone_strip"}.get(page.get("type"))


def _layers(links, count):
    # Reuse transfer's edge validation, but derive ranks independently of source order.
    parents = [set() for _ in range(count)]
    for a, b, _, _ in _routes(links, count):
        parents[b].add(a)
    pending = set(range(count))
    groups = []
    while pending:
        group = sorted(i for i in pending if parents[i].isdisjoint(pending))
        if not 1 <= len(group) <= 2:  # cycle or excessive fan-out
            raise ValueError("v6_layout_ineligible")
        groups.append(group)
        pending.difference_update(group)

    if len({i for edge in links for i in edge}) != count:
        raise ValueError("v6_layout_ineligible")
    for left, right in zip(groups, groups[1:]):
        # Every route must fit in a single gutter. Opposing diagonals would
        # share the same vertical segment and obscure the actual endpoints.
        if any(not parents[i].issubset(left) for i in right):
            raise ValueError("v6_layout_ineligible")
        if (len(left) == len(right) == 2
                and left[0] in parents[right[1]] and left[1] in parents[right[0]]):
            raise ValueError("v6_layout_ineligible")
    return groups


def _single_line_size(value, width, unit, floor, preferred):
    available = width / (1.12 * max(1, _width(value)))
    return max(floor * unit, min(preferred * unit, available))


def _graph(p, items, links, u):
    groups = _layers(links, len(items))
    x, y, w, h = p.box
    adaptive = "data_ink" in p.colors
    gap = 65 * u
    if adaptive:
        # Allocate more of a narrow column to labels, retaining arrow clearance.
        gap = min(gap, max(44 * u, .16 * w / len(groups)))
    width = (w - gap * (len(groups) - 1)) / len(groups)
    height = 242 * u
    if adaptive:
        height = min(300 * u, h / max(map(len, groups)) - 24 * u)
    if width < 225 * u:
        raise ValueError("v6_layout_ineligible")
    centers = {}
    for col, group in enumerate(groups):
        for row, i in enumerate(group):
            centers[i] = x + col * (width + gap), y + h * (row + .5) / len(group)

    c = p.colors
    v7 = "focus_surface" in c
    upstream = {a for a, _ in links}
    degree = [sum(b == i for _, b in links) for i in range(len(items))]
    focus = {i for i in upstream if degree[i] != 1}
    if v7:
        joins = {i for i, count in enumerate(degree) if count > 1}
        # Prefer joins that feed a later stage over the final collection point.
        highlighted = (joins & upstream) or joins
        # Share the drawing layer while keeping the arrow palette local.
        ordinary, incoming = copy(p), copy(p)
        ordinary.colors = {**c, "section": c["series"]}
        incoming.colors = {**c, "section": c["accent"]}

    for a, b in sorted(links):
        left, start = centers[a]
        right, end = centers[b]
        left += width
        right -= 3 * u
        mid = (left + right) / 2
        # Separate upper and lower ports at both forks and joins.
        if start != end:
            offset = 42 * u if start < end else -42 * u
            start += offset
            end -= offset
        path = f"M {_point(left, start)}"
        if start != end:
            path += f" L {_point(mid, start)} L {_point(mid, end)}"
        path += f" L {_point(right, end)}"
        pen = p
        if v7:
            pen = incoming if b in highlighted else ordinary
        _arrow(pen, a, b, path, (right, end), (1, 0), u)

    for i, item in enumerate(items):
        left, center = centers[i]
        top = center - height / 2
        dark = i in focus
        panel = c["section"] if dark else c["soft"]
        heading = c["paper"] if dark else c["section"]
        stripe = c["accent" if dark else "section"]
        body = metric = heading
        if v7:
            if i not in upstream:
                panel, heading = c["focus_surface"], c["ink"]
                stripe, metric, body = c["accent"], c["focus_ink"], c["text"]
            elif dark:
                stripe = c["accent" if i in highlighted else "series"]
            else:
                stripe, heading, body = c["series"], c["ink"], c["text"]
        if adaptive:
            if panel == c["section"]:
                metric = stripe = c["highlight"]
            elif i in upstream:
                metric = c["data_ink"]
        p.rect(left, top, width, height, panel)
        p.rect(left, top, width, 5 * u, stripe)
        l, inner = left + 14 * u, width - 28 * u
        p.text(f"ordinal.{i}", f"{i + 1:02d}", [l, top + 11*u, 38*u, 36*u],
               20*u, color=heading, weight=700)
        key = f"items.{i}."
        p.text(key + "detail", item["detail"], [l + 44*u, top + 11*u, inner - 44*u, 36*u],
               20*u, color=heading, align="right")
        title_size, metric_size = 27*u, 22*u
        if adaptive:
            title_size = _single_line_size(item["title"], inner, u, 20, 28)
            metric_size = _single_line_size(item["metric"], inner, u, 19, 24)
        p.text(key + "title", item["title"], [l, top + 49*u, inner, 46*u],
               title_size, color=heading, weight=800)
        p.line(l, top + 101*u, l + inner, top + 101*u, c["line"], sw=1.5*u)
        p.text(key + "metric", item["metric"], [l, top + 107*u, inner, 40*u],
               metric_size, color=metric, weight=700)
        body_h = height - 162*u if adaptive else 82*u
        p.text(key + "body", item["body"], [l, top + 150*u, inner, body_h], 21*u, color=body)


def _milestone_index(items, title):
    """Highlight only an unambiguous named milestone, otherwise the endpoint."""
    import re

    words = set(re.findall(r"\w{2,}", title.casefold()))
    # Shared date anchors describe the schedule, not a named action.
    words = {word for word in words if sum(word in i["metric"].casefold() for i in items) < 2}
    matches = [i for i, item in enumerate(items)
               if words.intersection(re.findall(r"\w{2,}", item["title"].casefold()))]
    return matches[0] if len(matches) == 1 else len(items)-1


def _strip(p, items, u, title=""):
    x, y, w, h = p.box
    c = p.colors
    pitch = w / len(items)
    rail = y + .374 * h
    end = x + w - 12*u
    v7 = "focus_surface" in c
    if v7:
        focus = _milestone_index(items, title)
        start = x + pitch/2
        finish = start + focus*pitch
        p.rect(x + focus*pitch, rail - 166*u, pitch, 506*u, c["focus_surface"])
        p.line(x+12*u, rail, finish, rail, c["series"], sw=4*u)
        p.line(finish, rail, end, rail, c["line"], sw=4*u)
        for sign in (-1, 1):
            p.line(end - 13*u, rail + sign*9*u, end, rail, c["series"], sw=4*u)
    else:
        p.line(x + 22*u, rail, end, rail, c["section"], sw=3*u)
        for sign in (-1, 1):
            p.line(end - 12*u, rail + sign*8*u, end, rail, c["section"], sw=3*u)
    for i, item in enumerate(items):
        left, width = x + pitch*i + 7*u, pitch - 24*u
        metric, detail, rule = c["ink"], c["section"], c["line"]
        if v7:
            left, width = x + pitch*i + 10*u, pitch - 20*u
            if "data_ink" in c:
                inset = min(20*u, .055*pitch)
                left, width = x + pitch*i + inset, pitch - 2*inset
                metric = c["data_ink"]
            center = start + i*pitch
            if i == focus:
                metric = detail = c["focus_ink"]
                rule = c["accent"]
            p.circle(center, rail, 27*u, c["accent" if i == focus else "soft"])
            p.circle(center, rail, 23*u, c["section"])
            p.text(f"ordinal.{i}", f"{i + 1:02d}", [center - 19*u, rail - 18*u, 38*u, 36*u],
                   21*u, color=c["paper"], weight=700, align="center")
        else:
            p.circle(left + 15*u, rail, 13*u, c["section"])
            p.circle(left + 15*u, rail, 7*u, c["accent" if i == 0 else "paper"])
            p.text(f"ordinal.{i}", f"{i + 1:02d}", [left, rail - 169*u, width, 42*u],
                   23*u, color=c["section"], weight=700)
        key = f"items.{i}."
        if v7:
            p.text(key + "title", item["title"], [left, rail - 161*u, width, 55*u],
                   24*u, color=detail, weight=700, align="center")
            metric_size = 32*u
            if "data_ink" in c:
                metric_size = _single_line_size(item["metric"], width, u, 21, 32)
            else:
                metric = c["ink"]
            p.text(key + "metric", item["metric"], [left, rail - 106*u, width, 68*u],
                   metric_size, color=metric, weight=800, align="center")
            p.text(key + "body", item["body"], [left, rail + 52*u, width, 128*u],
                   23*u, align="center")
            p.line(left + 12*u, rail + 205*u, left + width - 12*u, rail + 205*u, rule, sw=1.5*u)
            p.text(key + "detail", item["detail"], [left, rail + 226*u, width, 85*u],
                   23*u, color=detail, weight=700, align="center")
            continue
        p.text(key + "metric", item["metric"], [left, rail - 120*u, width, 92*u],
               32*u, color=metric, weight=800)
        p.text(key + "title", item["title"], [left, rail + 35*u, width, 68*u],
               29*u, color=c["ink"], weight=800)
        p.text(key + "body", item["body"], [left, rail + 108*u, width, 112*u], 23*u)
        p.line(left, rail + 233*u, left + width, rail + 233*u, rule, sw=1.5*u)
        p.text(key + "detail", item["detail"], [left, rail + 247*u, width, 72*u],
               22*u, color=detail, weight=700)


def draw(p: Painter, page: dict, name: str) -> int:
    if not name or name != propose(page):
        raise ValueError("v6_layout_ineligible")
    items = page.get("items")
    if not isinstance(items, list) or not 2 <= len(items) <= 6:
        raise ValueError("svg_transfer_diagram_count")
    if any(not isinstance(item, dict) or set(item) != {"title", "metric", "body", "detail"}
           for item in items):
        raise ValueError("svg_transfer_diagram_fields")
    _, _, w, h = p.box
    u = min(w / 1193, h / 577)
    if u < .6 or not 1 <= w / h <= 4:
        raise ValueError("v6_layout_ineligible")
    if name == "dependency_graph":
        _graph(p, items, page.get("links"), u)
    else:
        if "links" in page:
            raise ValueError("svg_transfer_diagram_type")
        _strip(p, items, u, page.get("title", ""))
    return len(items)
