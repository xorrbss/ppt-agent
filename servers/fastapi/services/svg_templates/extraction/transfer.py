"""Offline transfer of a verified source style to new, structured presentation content.

No provider or persistence. Only the donor roles and bounded style values are
reused. A failed content check invalidates the entire candidate, never a field.
"""
from __future__ import annotations

import hashlib
import re
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import fromstring

from utils.hashing import canonical_json_digest
from .design_variants import _color, _contrast, _mix
from .direction import direction_brief
from .transfer_data import draw_data
from .transfer_frame import compile_frames, render_frame, select_frame
from .transfer_layout import Painter, draw_cards, draw_flow, draw_image
from .pattern_review import ADAPTIVE_POLICY, LEGACY_POLICY, POLICY as SEMANTIC_POLICY, STRUCTURED_POLICY, select_body
from .composition import INTEGRATED_POLICY, POLICY, try_body
from .composition_palette import role_colors
from .transfer_review import POLICY as PREVIOUS_POLICY, review_body

_SCHEMA = "svg-content-transfer/v2"
_LEGACY = "svg-content-transfer/v1"
_SHAPES = {"section", "accent", "ink", "soft", "muted", "panel"}
_COMMON = {"type", "kicker", "title", "lead", "takeaway"}
_FIELDS = {
    "cover": {"type", "kicker", "title", "subtitle", "description", "date", "items"},
    "cards": _COMMON | {"items"}, "flow": _COMMON | {"items"},
    "timeline": _COMMON | {"items"}, "architecture": _COMMON | {"items", "links"},
    "image": _COMMON | {"caption", "imageKey", "items"},
    "table": _COMMON | {"rows", "columns"},
    "chart": _COMMON | {"series", "unit", "notes"},
}
_OPTIONS = {"chart": {"visual"}, "table": {"merges"}, "image": {"crop"}}
_NON_TEXT = {"type", "imageKey", "links", "visual", "merges", "crop"}


def _require(ok, reason):
    if not ok:
        raise ValueError("svg_transfer_" + reason)


def _extract_style(page, roles):
    _require(isinstance(roles, dict) and set(roles) == _SHAPES | {"paragraph", "heading"}, "style_roles")
    objects = {o["id"]: o for o in page["objects"]}
    colors, fonts = {}, {}
    for name, oid in roles.items():
        _require(isinstance(oid, str) and oid in objects, "style_object")
        obj = objects[oid]
        style = obj["style"]
        if name in _SHAPES:
            _require(obj["kind"] == "shape", "style_shape")
            colors["paper" if name == "panel" else name] = _color(style.get("fill"))
            if name == "panel":
                colors["line"] = _color(style.get("stroke"))
        else:
            _require(obj["kind"] == "text" and style.get("font_family"), "style_text")
            fonts[name] = {k: style[k] for k in ("font_family", "font_size", "font_weight")}
            if name == "paragraph":
                colors["text"] = _color(style.get("text_color"))
    _require(all(colors.values()), "palette")
    for fg, bg in (("paper", "section"), ("section", "soft"), ("text", "paper"),
                   ("ink", "paper"), ("text", "soft")):
        _require(_contrast(colors[fg], colors[bg]) >= 4.5, "palette_contrast")
    colors["highlight"] = next(
        c for c in (_mix(colors["accent"], colors["paper"], i / 10) for i in range(11))
        if _contrast(c, colors["section"]) >= 4.5
    )
    return {"colors": colors, "fonts": fonts}


def compile_transfer(pages, rules):
    """Compile once from admitted extraction pages. A plan only selects existing objects."""
    _require(isinstance(rules, dict) and set(rules) - {"bodies"} == {"version", "cover", "body", "layouts", "styles"}
             and type(rules["version"]) is int and rules["version"] == 1, "rules")
    by_page = {p["source_page"]+1: p for p in pages}
    _require(len(by_page) == len(pages), "duplicate_page")
    layouts = rules["layouts"]
    _require(isinstance(layouts, list) and 1 <= len(layouts) <= len(pages), "layouts")
    roles = {}
    for entry in layouts:
        _require(isinstance(entry, dict) and set(entry) == {"page", "kind", "fingerprint"}, "layout")
        number = entry["page"]
        _require(type(number) is int and number in by_page and number not in roles
                 and isinstance(entry["kind"], str) and entry["kind"] in
                 ("cover", "cards", "architecture", "flow", "table", "timeline", "chart", "image")
                 and entry["fingerprint"] == direction_brief(by_page[number])["fingerprint"], "layout_source")
        roles[number] = entry["kind"]
    for name in ("cover", "body"):
        ref = rules[name]
        _require(isinstance(ref, dict) and type(ref.get("page")) is int and ref["page"] in roles
                 and (roles[ref["page"]] == "cover") == (name == "cover"), "frame_role")
    extras = rules.get("bodies", [])
    _require(isinstance(extras, list) and len(extras) < len(layouts), "body_count")
    bodies, palettes = [], {}
    for entry in extras:
        _require(isinstance(entry, dict), "body_rule")
        number = entry.get("page")
        _require(type(number) is int and number in roles and roles[number] != "cover"
                 and number != rules["body"]["page"] and number not in palettes, "body_source")
        palettes[number] = (_extract_style(by_page[number], entry["styles"])
                            if "styles" in entry else None)
        bodies.append({k: v for k, v in entry.items() if k != "styles"})
    frame = compile_frames(pages, {**rules, "bodies": bodies})
    style = _extract_style(by_page[rules["body"]["page"]], rules["styles"])
    return {"schema": _SCHEMA, "source": canonical_json_digest(rules), "frame": frame, "style": style,
            "design_review": INTEGRATED_POLICY,
            "palettes": {str(n): p for n, p in palettes.items() if p is not None},
            "layouts": {str(n): kind for n, kind in roles.items()}}


def _check_document(document):
    _require(isinstance(document, dict) and set(document) == {"brand", "edition", "pages"}, "document")
    pages = document["pages"]
    _require(isinstance(pages, list) and 2 <= len(pages) <= 128, "page_count")
    for i, page in enumerate(pages):
        kind = page.get("type") if isinstance(page, dict) else None
        _require(isinstance(kind, str) and kind in _FIELDS
                 and set(page) - _OPTIONS.get(kind, set()) == _FIELDS[kind]
                 and (kind == "cover") == (i == 0), "page_fields")
        if "items" in page:
            fields = {"title", "body"}
            if kind in {"cards", "flow", "architecture", "timeline"}:
                fields |= {"metric", "detail"}
            _require(isinstance(page["items"], list) and 1 <= len(page["items"]) <= 32 and all(
                isinstance(item, dict) and set(item) == fields for item in page["items"]
            ), "item_fields")
        if kind == "image":
            _require(isinstance(page["imageKey"], str) and page["imageKey"], "image_key")


def _chart_visual(page):
    """Prefer an explicit relationship. Infer only from ordered labels and sign."""
    visual = page.get("visual", "auto")
    _require(isinstance(visual, str), "chart_visual")
    if visual != "auto":
        return visual
    series = page["series"]
    _require(isinstance(series, list) and series and all(
        isinstance(row, dict) and isinstance(row.get("label"), str)
        and type(row.get("value")) in (float, int) for row in series), "chart_series")
    if any(row["value"] < 0 for row in series):
        return "diverging"
    labels = [row["label"].strip() for row in series]
    if len(labels) >= 4 and len(labels) % 2 == 0:
        # Every category must carry the same two series, in the same order.
        grouped = [s.rsplit(None, 1) for s in labels]
        if all(len(parts) == 2 for parts in grouped):
            first, second = grouped[0][1], grouped[1][1]
            if (first != second and len({parts[0] for parts in grouped}) == len(grouped) // 2
                    and all(a[0] == b[0] and a[1] == first and b[1] == second
                            for a, b in zip(grouped[::2], grouped[1::2]))):
                return "dumbbell"
    periods = [re.fullmatch(r"(\D*)(\d{1,6})(년|분기|개월|월|주차|주|일|시|분|Q)?", s) for s in labels]
    if len(periods) >= 3 and all(periods):
        units = {(m[1], m[3]) for m in periods}
        order = [int(m[2]) for m in periods]
        if len(units) == 1 and (periods[0][3] or periods[0][1].lower() in {"q", "week ", "day "}) \
                and all(a < b for a, b in zip(order, order[1:])):
            return "line"
    return "bar"


def _leaves(obj, key):
    if isinstance(obj, list):
        for i, item in enumerate(obj):
            yield from _leaves(item, f"{key}.{i}")
    elif isinstance(obj, dict):
        for name, value in obj.items():
            _require(isinstance(name, str) and "." not in name, "field_name")
            yield from _leaves(value, f"{key}.{name}")
    else:
        _require((isinstance(obj, str) and obj.strip() and len(obj) <= 4096)
                 or (key.startswith("series.") and key.endswith(".value") and type(obj) in (int, float)),
                 "field_value")
        yield key, str(obj)


def _readback(svg, painter, expected, image):
    nodes, changed, warnings = {}, 0, []
    root = fromstring(svg, forbid_dtd=True)
    images = []
    for node in root.iter():
        name = node.tag.rsplit("}", 1)[-1]
        if name == "image":
            images.append(node.get("href"))
        if name != "text":
            continue
        slot = node.get("id")
        _require(slot in painter.bindings and slot not in nodes, "slot")
        nodes[slot] = "".join(node.itertext())
        if node.get("data-fit") != "ok":
            warnings.append(slot)
        changed += bool(node.get("data-reflow-box"))
    _require(images == ([] if image is None else [image]), "image_retention")
    _require(set(nodes) == set(painter.bounds) == set(painter.bindings), "slot_coverage")
    values = {painter.bindings[k]: value for k, value in nodes.items()}
    _require(len(values) == len(nodes), "slot_coverage")
    for key, source in getattr(painter, "repeats", {}).items():
        _require(key == "repeat." + source and source.startswith("rows.") and source in expected
                 and key not in expected and values.pop(key, None) == expected[source],
                 "repeated_value")
    _require(values == expected, "content_retention")
    return {"fields": len(values), "images": len(images), "reflowed": changed,
            "digest": canonical_json_digest(values), "warnings": warnings}


def render_transfer(compiled, document, *, images=None):
    """Render every page in source order, retaining explicit fit warnings for review."""
    _require(compiled.get("schema") in (_SCHEMA, _LEGACY), "schema")
    legacy = compiled["schema"] == _LEGACY
    # Existing compilations keep the precise chart and body behavior they were admitted with.
    review = "design_review" in compiled
    policies = (PREVIOUS_POLICY, LEGACY_POLICY, STRUCTURED_POLICY, ADAPTIVE_POLICY, SEMANTIC_POLICY, POLICY, INTEGRATED_POLICY)
    _require(not review or (not legacy and compiled["design_review"] in policies), "design_review")
    _check_document(document)
    images = images or {}
    _require({p["imageKey"] for p in document["pages"] if p["type"] == "image"} == set(images), "image_set")
    results = []
    seen_cards = False
    previous_cards = None
    for index, page in enumerate(document["pages"]):
        kind = page["type"]
        _require(not legacy or (kind not in {"timeline", "architecture"}
                 and not _OPTIONS.get(kind, set()).intersection(page)), "legacy_features")
        expected = dict(pair for k, v in page.items() if k not in _NON_TEXT and k != "rows"
                        for pair in _leaves(v, k))
        if kind == "table":
            _require(isinstance(page["rows"], list), "rows")
            for ri, row in enumerate(page["rows"]):
                _require(isinstance(row, list), "row")
                for ci, cell in enumerate(row):
                    # The table renderer rejects uncovered blanks and non-empty covered cells.
                    if cell == "" and page.get("merges"):
                        continue
                    expected.update(_leaves(cell, f"rows.{ri}.{ci}"))
        if index:
            for k in ("brand", "edition"):
                expected.update(_leaves(document[k], k))
            expected["folio"] = str(index+1)
        config, donor = ((compiled["frame"], None) if legacy else
                         select_frame(compiled["frame"], document, index))
        frame = render_frame(config, document, index)
        root = fromstring(frame["svg"], forbid_dtd=True)
        for node in root.iter():
            node.tag = node.tag.removeprefix("{http://www.w3.org/2000/svg}")
        root.set("xmlns", "http://www.w3.org/2000/svg")
        style = compiled.get("palettes", {}).get(str(donor), compiled["style"])
        if compiled.get("design_review") == INTEGRATED_POLICY:
            style = {**style, "colors": role_colors(style["colors"])}
        painter = Painter(frame, root, style)
        painter.cells = {}
        visual = kind
        detected = None
        image = None
        # A dedicated layout can fit when the existing side-note layout
        # cannot. Both must still pass the final SVG and cell readback.
        composed = compiled.get("design_review") in (POLICY, INTEGRATED_POLICY)
        candidate, trial = try_body(painter, frame, style, page) if composed else (None, None)
        if candidate is not None:
            painter, decision = candidate, trial
            if candidate.derived:
                expected.update(candidate.derived)
                decision["derived_fields"] = list(candidate.derived)
            if kind in ("architecture", "timeline"):
                expected.update({f"ordinal.{i}": f"{i + 1:02d}" for i in range(len(page["items"]))})
        elif kind == "cover":
            for i, box in enumerate(frame["icon_boxes"]):
                key = f"ordinal.{i}"
                text = expected[key] = f"{i+1:02d}"
                painter.text(key, text, box, min(box[2:])*.54, weight=800, align="center",
                             color=painter.colors["paper"])
        elif kind == "chart":
            visual = "bar" if legacy else _chart_visual(page)
            if review and page.get("visual", "auto") == "auto":
                detected = visual
                # A time label or a repeated suffix alone cannot justify replacing bars.
                visual = "diverging" if detected == "diverging" else "bar"
            draw_data(painter, page if legacy else {**page, "visual": visual})
        elif kind == "table":
            draw_data(painter, page)
        else:
            expected.update({f"ordinal.{i}": f"{i+1:02d}" for i in range(len(page["items"]))})
            if kind == "image":
                image = images[page["imageKey"]]
                draw_image(painter, page, image)
            elif kind == "flow":
                draw_flow(painter, page["items"])
            elif kind in {"timeline", "architecture"}:
                from .vector_graphics import draw_diagram
                draw_diagram(painter, page)
            else:
                draw_cards(painter, page["items"])
        if review and candidate is None:
            if compiled["design_review"] == PREVIOUS_POLICY:
                painter, decision = review_body(painter, frame, style, page, detected,
                                                repeated_cards=seen_cards)
            else:
                painter, decision = select_body(painter, frame, style, page, detected,
                                                repeated_cards=seen_cards, image=image,
                                                policy=SEMANTIC_POLICY if composed else compiled["design_review"], previous_cards=previous_cards)
                if trial:
                    decision["attempts"].insert(0, trial)
                if kind == "cards":
                    previous_cards = decision["selected"]
        if review:
            seen_cards |= kind == "cards"
            if decision["selected"] == "paired_columns":
                visual = "grouped_bar"
            if compiled["design_review"] in (SEMANTIC_POLICY, POLICY, INTEGRATED_POLICY) and kind == "chart":
                visual = {
                    "period_line": "line", "ranked_bars": "horizontal_bar",
                    "paired_dumbbell": "dumbbell", "signed_focus": "diverging",
                }.get(decision["selected"], visual)
        svg = ET.tostring(root, encoding="unicode")
        proof = _readback(svg, painter, expected, image)
        if getattr(painter, "repeats", None):
            proof["repeat_sources"] = dict(painter.repeats)
        if review:
            proof["design_review"] = {"policy": compiled["design_review"], **decision}
        if image is not None:
            proof["image_digest"] = hashlib.sha256(image.encode("ascii")).hexdigest()
        if not legacy:
            proof.update(source_page=donor, source_layout=compiled["layouts"][str(donor)],
                         visual=visual, plan_digest=canonical_json_digest(page))
            if kind == "table":
                slots = {slot for slot, key in painter.bindings.items()
                         if key.startswith(("columns.", "rows."))}
                _require(slots and slots == set(painter.cells), "table_cell_coverage")
        results.append({"n": index+1, "kind": kind, "svg": svg, "bounds": painter.bounds,
                        "bindings": painter.bindings, "cells": painter.cells,
                        "proof": proof, "w": painter.canvas[2], "h": painter.canvas[3]})
    return results
