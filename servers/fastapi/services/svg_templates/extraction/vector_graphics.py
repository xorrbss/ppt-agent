"""Bounded, editable SVG diagrams for structured content transfer."""
from __future__ import annotations

import re
from contextlib import contextmanager
from math import isfinite
from xml.etree.ElementTree import SubElement


def svg_number(v):
    if not isfinite(v):
        raise ValueError("svg_transfer_invalid_coordinate")
    return f"{v:.4f}".rstrip("0").rstrip(".") or "0"


@contextmanager
def _group(p, name, **attrs):
    parent = p.layer
    p.layer = SubElement(parent, "g", id=f"transfer-{name}", **attrs)
    try:
        yield
    finally:
        p.layer = parent


def _definitions(p, kind, u):
    c = p.colors
    defs = SubElement(p.layer, "defs")
    stripe = SubElement(defs, "linearGradient", id="transfer-stripe", x2="100%", y2="0%")
    for offset, color in (("0%", c["section"]), ("100%", c["accent"])):
        SubElement(stripe, "stop", {"offset": offset, "stop-color": color})
    if kind == "timeline":
        halo = SubElement(defs, "radialGradient", id="transfer-halo")
        for offset, alpha in (("65%", "0.6"), ("100%", "0")):
            SubElement(halo, "stop", {"offset": offset, "stop-color": c["accent"], "stop-opacity": alpha})
        marker = SubElement(defs, "g", id="transfer-marker")
        SubElement(marker, "circle", r=svg_number(33 * u), fill="url(#transfer-halo)")
        SubElement(marker, "circle", r=svg_number(23 * u), fill=c["section"])
    else:
        grid = SubElement(defs, "pattern", id="transfer-grid", patternUnits="userSpaceOnUse",
                          width=svg_number(16 * u), height=svg_number(16 * u))
        SubElement(grid, "circle", cx=svg_number(8 * u), cy=svg_number(8 * u),
                   r=svg_number(u), fill=c["section"], opacity="0.16")


def _point(x, y):
    return f"{svg_number(x)},{svg_number(y)}"


def _arrow(p, i, j, path, tip, direction, u):
    """Separate filled tip avoids marker scaling and external marker references."""
    x, y = tip
    dx, dy = direction
    base = (x - 11 * u * dx, y - 11 * u * dy)
    points = [tip] + [(base[0] + k * dy * u, base[1] - k * dx * u) for k in (-6, 6)]
    with _group(p, f"edge-{i}-{j}", **{"data-from": str(i), "data-to": str(j)}):
        # A paper-coloured casing distinguishes paths where two routes cross.
        for weight, color in ((7, "paper"), (2.8, "section")):
            SubElement(p.layer, "path", {"stroke-width": svg_number(weight * u)}, d=path,
                       stroke=p.colors[color], fill="none")
        SubElement(p.layer, "polygon", points=" ".join(_point(*v) for v in points),
                   fill=p.colors["section"])


def _panel(p, index, item, box, u, *, numbered):
    x, y, w, h = box
    c = p.colors
    key = f"items.{index}."
    with _group(p, f"item-{index}"):
        p.rect(x, y, w, h, c["paper"], radius=9 * u, stroke=c["line"], sw=1.5 * u)
        p.rect(x + 12 * u, y + 8 * u, w - 24 * u, 4 * u, "url(#transfer-stripe)", radius=2 * u)
        left = 12 * u
        if numbered:
            p.circle(x + 30 * u, y + 45 * u, 19 * u, c["section"])
            p.text(f"ordinal.{index}", f"{index + 1:02d}", [x + 14*u, y + 33*u, 32*u, 24*u],
                   16 * u, color=c["paper"], weight=800, align="center")
            left = 56 * u
        p.text(key + "title", item["title"], [x + left, y + 15*u, w - left - 12*u, 60*u],
               21 * u, weight=800, color=c["section"], align="left" if numbered else "center")
        p.text(key + "metric", item["metric"], [x + 12*u, y + 75*u, w - 24*u, 44*u],
               26 * u, color=c["ink"], weight=800, align="center")
        p.text(key + "body", item["body"], [x + 14*u, y + 121*u, w - 28*u, h - 179*u],
               18 * u, align="center")
        p.rect(x + 8*u, y + h - 52*u, w - 16*u, 44*u, c["soft"], radius=6 * u)
        p.text(key + "detail", item["detail"], [x + 13*u, y + h - 52*u, w - 26*u, 44*u],
               16 * u, color=c["section"], weight=700, align="center")


def _timeline(p, items, u):
    x, y, w, h = p.box
    rail = y + h / 2
    step = w / (len(items) + 1)
    centers = [x + (i + 1) * step for i in range(len(items))]
    panel_h = h / 2 - 40 * u
    with _group(p, "sequence"):
        for i, cx in enumerate(centers):
            sign = 1 if i % 2 else -1
            p.line(cx, rail, cx, rail + sign * 38 * u, p.colors["section"], sw=2 * u)
            if i:
                start, end = centers[i-1] + 25 * u, cx - 26 * u
                path = f"M{_point(start, rail)} L{_point(end - 8*u, rail)}"
                _arrow(p, i - 1, i, path, (end, rail), (1, 0), u)
    for i, (cx, item) in enumerate(zip(centers, items)):
        with _group(p, f"milestone-{i}"):
            p._check((cx - 33*u, rail - 33*u, 66*u, 66*u))
            SubElement(p.layer, "use", href="#transfer-marker", x=svg_number(cx), y=svg_number(rail))
            p.text(f"ordinal.{i}", f"{i + 1:02d}", [cx - 18*u, rail - 14*u, 36*u, 28*u],
                   18 * u, color=p.colors["paper"], weight=800, align="center")
        top = rail + 38*u if i % 2 else y + 2*u
        _panel(p, i, item, (cx - step + 8*u, top, 2*step - 16*u, panel_h), u, numbered=False)


def _routes(links, count):
    if not isinstance(links, list) or not 1 <= len(links) <= 12:
        raise ValueError("svg_transfer_architecture_links")
    edges = set()
    for link in links:
        if not (isinstance(link, list) and len(link) == 2
                and all(type(v) is int and 0 <= v < count for v in link)
                and link[0] != link[1] and tuple(link) not in edges):
            raise ValueError("svg_transfer_architecture_edge")
        edges.add(tuple(link))

    # Shorter spans take the inside tracks. Disjoint spans can reuse a track.
    # Prefer the other side over a crossing, with at most six tracks per side.
    sides = {-1: [], 1: []}
    routes = []
    for i, j in sorted(edges, key=lambda edge: (abs(edge[1] - edge[0]), edge)):
        a, b = sorted((i, j))
        choices = []
        for side, placed in sides.items():
            if len(placed) == 6:
                continue
            blocked = set()
            crossings = 0
            for l, r, lane in placed:
                if l <= b and a <= r:
                    blocked.add(lane)
                crossings += l < a < r < b or a < l < b < r
            lane = next(k for k in range(6) if k not in blocked)
            choices.append((crossings, lane, len(placed), side))
        _, lane, _, side = min(choices)
        sides[side].append((a, b, lane))
        routes.append((i, j, side, lane))
    return routes


def _architecture(p, items, routes, u):
    x, y, w, h = p.box
    gap = 20 * u
    width = (w - 4*u - (len(items) - 1) * gap) / len(items)
    left = [x + 2*u + i * (width + gap) for i in range(len(items))]
    ports = {}
    margin = {-1: 16*u, 1: 16*u}
    for i, j, side, lane in routes:
        margin[side] = max(margin[side], (55 + lane * 19) * u)
        for node, peer in ((i, j), (j, i)):
            ports.setdefault((node, side), []).append((peer, lane, i, j))
    top = y + margin[-1]
    bottom = y + h - margin[1]
    anchors = {}
    for (node, side), incident in ports.items():
        # Keep nearer neighbours on the outside, leaving room for longer arcs.
        incident.sort(key=lambda e: (e[0] > node, -e[0], e[1] if e[0] < node else -e[1]))
        pitch = min(28*u, (width - 36*u) / max(1, len(incident) - 1))
        if pitch < 16*u:
            raise ValueError("svg_transfer_architecture_ports")
        for k, (_, _, i, j) in enumerate(incident):
            offset = (k - (len(incident) - 1) / 2) * pitch
            anchors[node, i, j] = left[node] + width / 2 + offset

    p.rect(x, y, w, h, "url(#transfer-grid)", radius=10*u)
    with _group(p, "connections"):
        for i, j, side, lane in routes:
            sx, tx = anchors[i, i, j], anchors[j, i, j]
            edge = top if side == -1 else bottom
            track = edge + side * (38 + 19 * lane) * u
            bend = 16 * u
            dx = bend if sx < tx else -bend
            dy = side * bend
            tip = (tx, edge + side * 2*u)
            path = (
                f"M{_point(sx, edge + side * 5*u)} L{_point(sx, track - dy)} "
                f"C{_point(sx, track - dy/2)} {_point(sx + dx/2, track)} {_point(sx + dx, track)} "
                f"L{_point(tx - dx, track)} "
                f"C{_point(tx - dx/2, track)} {_point(tx, track - dy/2)} {_point(tx, track - dy)} "
                f"L{_point(tx, edge + side * 10*u)}"
            )
            _arrow(p, i, j, path, tip, (0, -side), u)
            p.circle(sx, edge + side * 5*u, 4*u, p.colors["section"])
    for i, item in enumerate(items):
        _panel(p, i, item, (left[i], top, width, bottom - top), u, numbered=True)


def draw_diagram(painter, page):
    """Render a sequential timeline or an explicit directed graph inside the frame body."""
    if not isinstance(page, dict):
        raise ValueError("svg_transfer_diagram_page")
    kind, items = page.get("type"), page.get("items")
    if kind not in ("timeline", "architecture") or (kind == "timeline" and "links" in page):
        raise ValueError("svg_transfer_diagram_type")
    if not isinstance(items, list) or not 2 <= len(items) <= 6:
        raise ValueError("svg_transfer_diagram_count")
    if any(not isinstance(item, dict) or set(item) != {"title", "metric", "body", "detail"}
           for item in items):
        raise ValueError("svg_transfer_diagram_fields")
    routes = _routes(page.get("links"), len(items)) if kind == "architecture" else None
    box = painter.box
    if not (isinstance(box, (tuple, list)) and len(box) == 4
            and all(type(v) in (int, float) and 0 <= v <= 10_000_000 for v in box)):
        raise ValueError("svg_transfer_diagram_box")
    _, _, w, h = box
    u = min(w / 1180, h / 570)
    if u < 0.6 or not 1 <= w / h <= 4:
        raise ValueError("svg_transfer_diagram_box")
    for name in ("accent", "section", "paper", "soft", "text", "ink", "line"):
        color = painter.colors.get(name)
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("svg_transfer_diagram_color")
    if any(node.get("id", "").startswith("transfer-") for node in painter.root.iter()):
        raise ValueError("svg_transfer_duplicate_id")
    with _group(painter, kind):
        _definitions(painter, kind, u)
        if kind == "timeline":
            _timeline(painter, items, u)
        else:
            _architecture(painter, items, routes, u)
        if any(node.get("data-fit") == "overflow" for node in painter.layer.iter("text")):
            raise ValueError("svg_transfer_diagram_text_overflow")
