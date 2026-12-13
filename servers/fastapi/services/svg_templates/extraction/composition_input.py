"""Bounded adapters for the v6 authoring brief. Unknown provenance stays on v5."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .composition import ADVICE, propose
from .transfer_data import _number, _plain


@dataclass(frozen=True)
class Proposal:
    page: dict
    name: str
    paintable: bool

    def guidance(self, intent, index):
        advice = ADVICE[self.name]
        if (intent.get("repetition") or {}).get("comparable_pages"):
            advice += " Keep comparable scales and category order."
        elif any(n.get("page_index") == index - 1 and n.get("density") == "dense"
                 for n in intent.get("neighboring_intents") or ()):
            advice += " Lead with the main finding after the dense page."
        return {"pattern": self.name, "advice": "Respect explicit and native requirements. " + advice}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate composition key")
    return result


def _structured(content):
    # Only the exact, non-native transfer page contract can opt in. In particular,
    # never interpret arbitrary JSON (including source manifests) as slide data.
    from .transfer import _FIELDS, _OPTIONS
    page = json.loads(content, object_pairs_hook=_unique)
    if not isinstance(page, dict):
        return None
    kind = page.get("type")
    if kind not in ("chart", "table", "architecture", "timeline"):
        return None
    if set(page) - _OPTIONS.get(kind, set()) != _FIELDS[kind]:
        return None
    if page.get("visual", "auto") != "auto" or "merges" in page:
        return None
    for key in ("kicker", "title", "lead", "takeaway"):
        _plain(page[key], key)
    if kind == "chart":
        if not isinstance(page["series"], list) or not 3 <= len(page["series"]) <= 16:
            return None
        for point in page["series"]:
            if not isinstance(point, dict) or set(point) != {"label", "value"}:
                return None
            _number(point["value"], "value")
    if kind in ("timeline", "architecture"):
        items = page["items"]
        if not isinstance(items, list) or not 2 <= len(items) <= 6:
            return None
        for item in items:
            if not isinstance(item, dict) or set(item) != {"title", "metric", "body", "detail"}:
                return None
            for key, val in item.items():
                _plain(val, key)
        if kind == "architecture":
            from .vector_graphics import _routes
            _routes(page["links"], len(items))
    return page


def _table(lines):
    indices = [i for i, s in enumerate(lines) if "|" in s]
    if len(indices) < 5 or len(indices) > 16 or indices[-1] - indices[0] + 1 != len(indices):
        return None
    grid = [[field.strip() for field in lines[i].removeprefix("|").removesuffix("|").split("|")]
            for i in indices]
    if not all(re.fullmatch(r":?-{3,}:?", c) for c in grid[1]):
        return None
    if any(len(row) != len(grid[0]) for row in grid):
        return None
    return {"type": "table", "columns": grid[0], "rows": grid[2:],
            "title": " ".join(lines[:indices[0]]), "takeaway": " ".join(lines[indices[-1]+1:])}


def _relationships(lines):
    # A four-field record may describe a sequence or a graph. Require explicit
    # links for the latter and time evidence for the former. Never infer edges.
    rows = [s.split(" · ") for s in lines if " · " in s]
    if not 2 <= len(rows) <= 6 or any(len(row) != 4 or not all(row) for row in rows):
        return None
    items = [dict(zip(("title", "metric", "body", "detail"), row)) for row in rows]
    labels = [row[0] for row in rows]
    if len(set(labels)) != len(labels):
        return None
    edges = [s.split(" → ") for s in lines if "→" in s]
    if edges:
        if any(len(edge) != 2 or not set(edge) <= set(labels) for edge in edges):
            return None
        links = [[labels.index(a), labels.index(b)] for a, b in edges]
        from .vector_graphics import _routes
        _routes(links, len(labels))
        return {"type": "architecture", "items": items, "links": links}
    if all(re.search(r"\d+\s*(?:주|일|월|년|분기|days?|weeks?|months?)", row[1], re.I) for row in rows):
        return {"type": "timeline", "items": items}


def _series(lines):
    # Retain precision and annotation boundaries. Multiple series are ambiguous.
    matches = [(i, re.fullmatch(r"(.{1,80}?)\s+(-?\d{1,14}(?:\.\d{1,8})?)", line))
               for i, line in enumerate(lines)]
    data = [(i, m) for i, m in matches if m]
    if not 3 <= len(data) <= 16 or data[-1][0] - data[0][0] + 1 != len(data):
        return None
    start = data[0][0]
    if start == 0 or len(lines[start-1]) > 24:
        return None
    series = []
    for _, match in data:
        value = float(match[2]) if "." in match[2] else int(match[2])
        if str(value) != match[2]:
            return None  # Never change precision or silently drop leading zeroes.
        series.append({"label": match[1], "value": value})
    return {"type": "chart", "series": series, "unit": lines[start-1]}


def _is_unit(text):
    return bool(re.fullmatch(
        r"(?:(?:단위|units?)\s*[:：]?\s*)?(?:[%₩$€£¥]|(?:천|만|억|조|백만|십억)?\s*(?:원|명|건|개|대|회|시간|일|톤)|KRW|USD|EUR|kg|km|ms|months?|days?)",
        text, re.IGNORECASE))


def proposal(content, intent, role):
    if role in {"cover", "section", "contents", "ending"} or not content or len(content) > 65536:
        return None
    evidence = (intent or {}).get("source_evidence") or {}
    if (evidence.get("basis") == "original_source_facts" or
            set(evidence.get("source_kinds") or ()) & {"table", "chart", "image", "diagram"}):
        return None
    from .design_patterns import _NO_LAYOUT
    if _NO_LAYOUT.search(content) or re.search(r"\bnative\b|네이티브|편집 가능한 (?:차트|표)", content, re.I):
        return None
    try:
        value = content.strip()
        structured = value.startswith("{")
        if structured:
            page = _structured(value)
        elif value.startswith("[") or evidence.get("basis") == "unclassified_json":
            return None
        else:
            lines = [s.strip() for s in value.splitlines() if s.strip()]
            if "|" in value:
                page = _table(lines)
            elif " · " in value or "→" in value:
                page = _relationships(lines)
            else:
                page = _series(lines)
        if not page:
            return None
        if not structured and page["type"] == "chart":
            from .semantic_charts import _classify
            name = _classify(page)
        else:
            name = propose(page)
        if name in ADVICE:
            return Proposal(page, name, structured or page["type"] != "chart" or _is_unit(page["unit"]))
    except (ValueError, RecursionError, OverflowError):
        return None
    return None

