"""Bounded adapters for the v6 authoring brief. Unknown provenance stays on v5."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .composition import ADVICE, propose
from .transfer_data import _array, _number, _plain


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


def _exact_number(token):
    # Transfer readback uses str(value). Never silently change a supplied token.
    value = _number(float(token) if any(c in token for c in ".eE") else int(token), "value")
    if str(value) != token:
        raise ValueError("inexact composition number")
    return value


_ITEM_KEYS = ("title", "metric", "body", "detail")


def _diagram(page):
    items = _array(page["items"], 2, 6, "items")
    labels = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != set(_ITEM_KEYS):
            return None
        for key, val in item.items():
            _plain(val, key)
        labels.add(" ".join(item["title"].casefold().split()))
    if len(labels) != len(items):
        return None
    if page["type"] == "architecture":
        from .vector_graphics import _routes
        _routes(page["links"], len(items))
    return page


def _structured(content, *, frame_only=False):
    """Read a closed transfer page. Only the paint path restricts renderer choices."""
    from .transfer import _FIELDS, _OPTIONS

    page = json.loads(content, object_pairs_hook=_unique, parse_int=_exact_number,
                      parse_float=_exact_number, parse_constant=_exact_number)
    if not isinstance(page, dict):
        return None
    kind = page.get("type")
    fields = ("kicker", "title", "lead", "takeaway")
    if not isinstance(kind, str) or kind not in _FIELDS or not set(fields) <= _FIELDS[kind]:
        return None
    if set(page) - _OPTIONS.get(kind, set()) != _FIELDS[kind]:
        return None
    if not frame_only and (kind not in ("chart", "table", "architecture", "timeline")
                           or page.get("visual", "auto") != "auto" or "merges" in page):
        return None
    for key in fields:
        _plain(page[key], key)
    if frame_only:
        return {key: page[key] for key in fields}
    # Chart and table renderers validate their own data in propose().
    return page


def _table(lines, *, adaptive=False):
    indices = [i for i, s in enumerate(lines) if "|" in s]
    if len(indices) < (3 if adaptive else 5) or len(indices) > 16 or indices[-1] - indices[0] + 1 != len(indices):
        return None
    grid = [[field.strip() for field in lines[i].removeprefix("|").removesuffix("|").split("|")]
            for i in indices]
    if adaptive and (len(grid[0]) < 2 or any(not all(row) for row in grid)):
        return None
    if not all(re.fullmatch(r":?-{3,}:?", c) for c in grid[1]):
        return None
    if any(len(row) != len(grid[0]) for row in grid):
        return None
    return {"type": "table", "columns": grid[0], "rows": grid[2:],
            "title": " ".join(lines[:indices[0]]), "takeaway": " ".join(lines[indices[-1]+1:])}


def _relationships(lines):
    rows = [s.split(" · ") for s in lines if " · " in s]
    if not 2 <= len(rows) <= 6 or any(len(row) != 4 for row in rows):
        return None
    items = [dict(zip(_ITEM_KEYS, row)) for row in rows]
    labels = [row[0] for row in rows]
    edges = [s.split(" → ") for s in lines if "→" in s]
    if edges:
        if any(len(edge) != 2 or not set(edge) <= set(labels) for edge in edges):
            return None
        links = [[labels.index(a), labels.index(b)] for a, b in edges]
        return {"type": "architecture", "items": items, "links": links}
    if all(re.search(r"\d+\s*(?:주|일|월|년|분기|days?|weeks?|months?)", row[1], re.I) for row in rows):
        return {"type": "timeline", "items": items}


_POINT = re.compile(r"(.{1,80}?)\s+(-?[0-9]{1,14}(?:\.[0-9]{1,8})?)")


def _series(lines, data):
    if not 3 <= len(data) <= 16 or data[-1][0] - data[0][0] + 1 != len(data):
        return None
    start = data[0][0]
    if start == 0 or len(lines[start-1]) > 24:
        return None
    markers = {m[1][:2] if m[1].startswith(("- ", "* ", "+ ")) else "" for _, m in data}
    if len(markers) != 1:
        return None
    marker = markers.pop()
    series = [{"label": match[1].removeprefix(marker), "value": _exact_number(match[2])}
              for _, match in data]
    return {"type": "chart", "series": series, "unit": lines[start-1]}


def _markdown(value, *, adaptive=False):
    lines = [s.strip() for s in value.splitlines() if s.strip()]
    if any(s.startswith(("{", "[", "~~~", "```")) or "\\|" in s for s in lines):
        return None
    table = "|" in value
    relationships = " · " in value or "→" in value
    data = [(i, m) for i, s in enumerate(lines)
            if "|" not in s and " · " not in s and "→" not in s and (m := _POINT.fullmatch(s))]
    if (table and relationships) or ((table or relationships) and len(data) >= 2):
        return None
    if relationships and any("→" in s and " · " in s for s in lines):
        return None
    if table:
        return _table(lines, adaptive=adaptive)
    if relationships:
        return _relationships(lines)
    if any(re.search(r"\s[+−-]?[0-9][\d.,eE+%-]*$", s) and not _POINT.fullmatch(s)
           for s in lines):
        return None
    return _series(lines, data)


def _is_unit(text):
    return bool(re.fullmatch(
        r"(?:(?:단위|units?)\s*[:：]?\s*)?(?:[%₩$€£¥]|(?:천|만|억|조|백만|십억)?\s*(?:원|명|건|개|대|회|시간|일|톤)|KRW|USD|EUR|kg|km|ms|months?|days?)",
        text, re.IGNORECASE))


_DIRECTIVE = re.compile(
    r"\bnative\b|네이티브|편집\s*가능|draw(?:ing)?ml|source_facts|^#\s*원본\s*\d+\s*페이지"
    r"|\b(?:do not|don't|never|avoid|without|use|draw|render|show|create|editable|no)"
    r"\s+(?:[\w-]+\s+){0,4}(?:charts?|graphs?|tables?|diagrams?|timelines?|layouts?|visuals?)\b"
    r"|(?:차트|그래프|테이블|(?:^|\s)표|레이아웃|도식|다이어그램|타임라인|시각화)"
    r"(?:으?로|[을를]?\s*(?:금지|제외|없이|쓰지|사용|그려|만들|표현|작성|하지\s*마))"
    r"|\b(?:visual|layout|chart type)\s*[:=]", re.I | re.M)


def _restricted(text):
    from .design_patterns import _NO_LAYOUT
    return _NO_LAYOUT.search(text) or _DIRECTIVE.search(text)


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, dict)):
        for child in value.values() if isinstance(value, dict) else value:
            yield from _strings(child)


def markdown_structure(value):
    """Return a type and count only. Uncertain numbers stay narrative text."""
    if len(value) > 65536 or _restricted(value):
        return None, 0
    try:
        page = _markdown(value, adaptive=True)
        if page:
            kind = page["type"]
            if kind == "chart" and not _is_unit(page["unit"]):
                return None, 0
            return kind, len(page[{"table": "rows", "chart": "series"}.get(kind, "items")])
    except (ValueError, OverflowError):
        return None, 0
    lines = [s.strip() for s in value.splitlines() if s.strip() and not s.lstrip().startswith("#")]
    if len(lines) < 2 or any("|" in line or line.startswith(("```", "~~~")) for line in lines):
        return None, 0
    if all(re.match(r"[-*+]\s+\S", line) for line in lines):
        return "cards", len(lines)
    if all(re.match(r"\d+[.)]\s+\S", line) for line in lines):
        return "ordered_list", len(lines)
    return None, 0


def adaptive_hint(content, intent, role):
    """Advisory layouts for non-paintable inputs. Never reinterpret a numeric literal."""
    if (role != "body" or not isinstance(content, str) or len(content) > 65536
            or _restricted(content) or not isinstance(intent, dict)):
        return None
    evidence = intent.get("source_evidence", {})
    if (not isinstance(evidence, dict) or evidence.get("source_kinds")
            or evidence.get("authoring_context") or evidence.get("evidence_context")
            or evidence.get("visual_semantic_context")
            or evidence.get("basis") not in (None, "source_lines", "unclassified_json")):
        return None
    if not content.lstrip().startswith(("{", "[")):
        kind, _ = markdown_structure(content)
        return {"cards": "metric_rows", "ordered_list": "ordered_list"}.get(kind)
    try:
        from .transfer import _FIELDS, _OPTIONS
        page = json.loads(content, object_pairs_hook=_unique, parse_int=_exact_number,
                          parse_float=_exact_number, parse_constant=_exact_number)
        if not isinstance(page, dict):
            return None
        kind = page.get("type")
        if (not isinstance(kind, str) or kind not in _FIELDS
                or set(page) - _OPTIONS.get(kind, set()) != _FIELDS[kind]
                or any(_restricted(value) for value in _strings(page))):
            return None
        if kind == "table" and isinstance(page["columns"], list) and isinstance(page["rows"], list):
            return "native_table" if "merges" in page else "ruled_totals"
        if kind in ("cards", "flow", "image") and isinstance(page["items"], list) and page["items"]:
            return {"cards": "metric_rows", "flow": "decision_steps", "image": "map_notes"}[kind]
    except (ValueError, RecursionError, OverflowError):
        return None
    return None


def proposal(content, intent, role, *, adaptive=False):
    if not isinstance(content, str) or not content or len(content) > 65536:
        return None
    if role in ("cover", "section", "contents", "ending"):
        return None
    if intent is not None and not isinstance(intent, dict):
        return None
    evidence = (intent or {}).get("source_evidence", {})
    if not isinstance(evidence, dict) or evidence.get("basis", "source_lines") not in (
            "source_lines", "unclassified_json"):
        return None
    if (evidence.get("source_kinds", []) not in ([], ())
            or evidence.get("authoring_context") or evidence.get("evidence_context")
            or evidence.get("visual_semantic_context")):
        return None
    try:
        value = content.strip()
        structured = value.startswith("{")
        if structured:
            page = _structured(value)
        elif value.startswith("[") or evidence.get("basis") == "unclassified_json" or _restricted(value):
            return None
        else:
            page = _markdown(value, adaptive=adaptive)
        if not page:
            return None
        if adaptive and page["type"] == "chart" and (
                not isinstance(page.get("unit"), str) or not page["unit"].strip()
                or not structured and not _is_unit(page["unit"])):
            return None
        if page["type"] in ("architecture", "timeline") and not _diagram(page):
            return None
        if not structured and page["type"] == "chart":
            from .semantic_charts import _classify
            name = _classify(page)
        else:
            name = propose(page)
        if name in ADVICE:
            # Inspect decoded strings, including Unicode-escaped instructions.
            if structured and any(_restricted(t) for t in _strings(page)):
                return None
            return Proposal(page, name, structured or page["type"] != "chart" or _is_unit(page["unit"]))
    except (ValueError, RecursionError, OverflowError):
        return None
    return None
