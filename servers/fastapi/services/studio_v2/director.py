"""Plan source-slide treatments without rewriting any source object."""

import asyncio
import json
import re
import unicodedata

from utils.owner_context import get_current_owner_id, get_request_scope_active

from . import author
from .composite_layout import infer_heading
from .composition import Composition, compose


_SYSTEM = author._SYSTEM + (
    "Return JSON only, exactly the input page keys, each with headline, focus, "
    "emphasis and density. Choose emphasis=evidence for key tables/charts, "
    "structure for sequences or grouped relationships, balanced otherwise. "
    "Use compact density for crowded content, airy for sparse, regular otherwise. "
    "Focus one exact labels key supporting the main idea, else null. "
    "Headline: one specific Korean takeaway (12–40 chars, max 48) from governing, "
    "keeping a distinctive source term, subject, action, qualifications and intent. "
    "When a complete numeric_quote directly supports the point, prefer it. "
    "Preserve names exactly. No generic title repetition, invented benefits, "
    "plans as results, markup or URLs. For numbers copy one numeric_quotes entry "
    "verbatim. Without governing use only such a quote. If no clear supported "
    "takeaway or no title, use null. Never infer units from raw chart values."
)
_EMPHASIS = ("evidence", "structure", "balanced")
_DENSITY = ("airy", "compact", "regular")
_MEASURE = re.compile(
    r"(?<![\w.,/+\-])[-+−]?\d+(?:,\d{3})*(?:\.\d+)?\s*"
    r"(?:%p?|％|퍼센트|배|개|건|명|회|대|시간|분|초|일|개월|년|"
    r"(?:천|만|백만|억|조)?\s*원|[KMGT]?B(?:/s)?|[KMGT]?bps|ms)"
    r"(?=$|[\s.,()·]|(?:이상|이하|미만|초과|까지|에서|으로|로|의|을|를|가|이|는|은|씩|당|입니다)\b)", re.IGNORECASE,
)
_STEP = re.compile(
    r"^(?:(?:step|단계)\s*[-.:#]?\s*0*(\d{1,2})(?!\d)|"
    r"(?:제\s*)?0*(\d{1,2})\s*단계)", re.IGNORECASE,
)


def _has_flow(texts: list[dict], page: Composition) -> bool:
    """Require consecutive, explicitly marked steps on a common row or column."""
    steps = []
    for item in texts:
        match = _STEP.match(item["text"].strip())
        if match:
            steps.append((int(match[1] or match[2]), item))
        elif item["text"].strip()[:1] in "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳":
            steps.append((int(unicodedata.numeric(item["text"].strip()[0])), item))
    if len(steps) < 2:
        return False
    steps.sort(key=lambda pair: pair[0])
    if [n for n, _ in steps] != list(range(1, len(steps) + 1)):
        return False
    xs = [s["x"] + s["w"] / 2 for _, s in steps]
    ys = [s["y"] + s["h"] / 2 for _, s in steps]
    return (
        max(ys) - min(ys) <= page.height * .05 and all(a < b for a, b in zip(xs, xs[1:]))
    ) or (
        max(xs) - min(xs) <= page.width * .05 and all(a < b for a, b in zip(ys, ys[1:]))
    )


def _numeric_quote(text: str) -> bool:
    """Only whole, labelled measurements. Reject IDs, ordinals and bare numbers."""
    if not 4 <= len(text) <= 48 or not text.isprintable() or re.search(r"://|[<>]", text):
        return False
    remainder, count = _MEASURE.subn(" ", text)
    return (count > 0 and not any(c.isnumeric() for c in remainder)
            and bool(re.search(r"[가-힣]{2,}", remainder)))


def _evidence(page: Composition, charts: list[dict], governing: str) -> dict:
    # Do not manufacture units, convert chart floats to percentages, or turn
    # truncated samples into assertions. Keep table cells in their original row.
    sentences = re.split(r"(?<=[.!?])\s+", governing)
    quotes = [line for line in sentences if _numeric_quote(line)]
    # Preserve physical statements before whitespace folding loses their boundaries.
    if page.lead and governing:
        for text in page.lead["text"].splitlines():
            line = " ".join(text.split())
            if (_numeric_quote(line) and line in governing and line not in quotes
                    and line.endswith(("다", ".", "요", "임", "함", "됨"))):
                quotes.append(line)
    tables = []
    for grid in page.grids[:2]:
        rows = [[" ".join(cell.split()) for cell in row[:5]] for row in grid.rows[:4]]
        tables.append({"size": [len(grid.rows), len(grid.rows[0])],
                       "sample": [[cell[:32] for cell in row] for row in rows]})
        if grid.merges or len(grid.rows[0]) != 2:
            continue
        for row in rows[1:]:
            line = " ".join(row)
            if (all(row) and not any(c.isnumeric() for c in row[0])
                    and re.search(r"[가-힣]{2,}", row[0]) and _numeric_quote(line)):
                quotes.append(line)
    plots = []
    for chart in charts[:2]:
        plots.append({
            "type": chart["chart_type"], "title": (chart.get("title") or "")[:60],
            "series": (chart.get("series_name") or "")[:40], "count": len(chart["values"]),
            "points": [[str(label)[:32], value] for label, value in
                       zip(chart["labels"][:5], chart["values"][:5])],
        })
    return {"tables": tables, "charts": plots, "numeric_quotes": quotes[:4]}


def _cues(page: Composition, plan: dict) -> dict | None:
    page = infer_heading(page)
    body = [s for s in page.elements if s.get("role") != "footer"]
    texts = [s for s in body if s["kind"] == "text" and s["text"].strip()]
    plan["flow"] = _has_flow(texts, page)
    charts = [s for s in body if s["kind"] == "chart"]
    images = sum(s["kind"] == "image" for s in body)
    if not (page.grids or charts or plan["flow"] or len(texts) >= 4
            or (images and (texts or page.lead))):
        return None
    title = max(page.heading, key=lambda s: s["w"], default=None)
    governing = " ".join(page.lead["text"].split()) if page.lead else ""
    if not re.search(r"[가-힣a-zA-Z]", governing) or len(governing) > 280:
        governing = ""
    labels = {}
    for item in sorted(texts, key=lambda s: (s["y"], s["x"])):
        label = " ".join(item["text"].split())
        if (0 < len(item["id"]) <= 80 and len(label) <= 48 and label.isprintable()
                and re.search(r"[가-힣a-zA-Z]", label)):
            labels[item["id"]] = label
            if len(labels) == 8:
                break
    if not (labels or governing or page.grids or charts):
        return None
    return {
        "title": " ".join(title["text"].split())[:80] if title else "",
        "governing": governing, "labels": labels,
        "structure": {"flow": plan["flow"], "texts": len(texts), "images": images,
                      "characters": sum(len(s["text"]) for s in texts),
                      "tables": len(page.grids), "charts": len(charts),
                      "groups": len({s["group_id"] for s in body if s.get("group_id")}),
                      "connectors": sum(bool(s.get("connector")) for s in body)},
        **_evidence(page, charts, governing),
    }


def _valid_headline(headline: str, cues: dict) -> bool:
    if (not isinstance(headline, str) or not headline.isprintable()
            or not 4 <= len(headline.strip()) <= 48 or not re.search(r"[가-힣]", headline)
            or re.search(r"://|[<>]", headline) or not cues["title"]):
        return False
    text = headline.strip()
    if "".join(text.split()) == "".join(cues["title"].split()):
        return False
    if any(c.isnumeric() for c in text):
        return text in cues.get("numeric_quotes", ())
    # Require a shared source term even when Korean particles change.
    terms = re.findall(r"[가-힣]{2,}|[a-zA-Z]{2,}", cues["governing"])
    for term in terms:
        if len(term) >= 3 and term[-1] in "을를이가은는의":
            term = term[:-1]
        if term in text:
            return True
    return False


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _apply(plans: list[dict], inputs: dict, raw: str) -> None:
    try:
        choices = json.loads(raw, object_pairs_hook=_unique_object)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("studio_director_json_invalid") from None
    if not isinstance(choices, dict) or choices.keys() != inputs.keys():
        raise ValueError("studio_director_pages_invalid")
    for key, cues in inputs.items():
        choice = choices[key]
        if (not isinstance(choice, dict) or not {"headline", "focus"} <= choice.keys()
                or choice.keys() - {"headline", "focus", "emphasis", "density"}):
            raise ValueError(f"studio_director_choice_invalid:{key}")
        headline, focus = choice["headline"], choice["focus"]
        if headline is not None and not _valid_headline(headline, cues):
            raise ValueError(f"studio_director_headline_invalid:{key}")
        if focus is not None and (not isinstance(focus, str) or focus not in cues["labels"]):
            raise ValueError(f"studio_director_focus_invalid:{key}")
        for field, options in (("emphasis", _EMPHASIS), ("density", _DENSITY)):
            if field in choice and choice[field] not in options:
                raise ValueError(f"studio_director_{field}_invalid:{key}")
        plan = plans[int(key) - 1]
        plan.update(choice, headline=headline.strip() if headline else None,
                    route="creative" if plan["flow"] else "hybrid")


async def direct_pages(pages: list[dict], mode: str, *, user_id: str) -> tuple[list[dict], dict]:
    """Use request positions as batch keys since read_pages permits repeats."""
    if not isinstance(user_id, str) or not user_id.strip() or mode not in ("engine", "auto"):
        raise ValueError("studio_director_request_invalid")
    owner = get_current_owner_id()
    if (get_request_scope_active() or owner is not None) and (owner is None or str(owner) != user_id):
        raise ValueError("studio_author_owner_invalid")
    if not pages:
        raise ValueError("studio_pages_invalid")
    plans = [dict(headline=None, focus=None, flow=False, route="engine") for _ in pages]
    usage = {"model": None, "calls": 0, "input_tokens": 0, "output_tokens": 0}
    if mode == "engine":
        return plans, usage

    inputs = {}
    for index, page in enumerate(pages, 1):
        cues = _cues(compose(page), plans[index - 1])
        if cues:
            inputs[str(index)] = cues
    for start in range(0, len(inputs), 8):
        batch = dict(list(inputs.items())[start:start + 8])
        budget = 512 + 160 * len(batch)
        try:
            raw, counts = await asyncio.to_thread(author._generate, _SYSTEM, batch, budget)
        except Exception:
            raise ValueError("studio_astra_low_unavailable") from None
        usage.update(model=author._MODEL, calls=usage['calls'] + 1)
        for key in ("input_tokens", "output_tokens"):
            count = getattr(counts, key, None)
            usage[key] = (usage[key] + count if usage[key] is not None
                          and type(count) is int and count >= 0 else None)
        _apply(plans, batch, raw)
    return plans, usage
