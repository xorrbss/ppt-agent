"""Plan source-slide treatments without rewriting any source object."""

import asyncio
import json
import re
import unicodedata

from utils.owner_context import get_current_owner_id, get_request_scope_active

from . import author
from .composition import Composition, compose


_SYSTEM = author._SYSTEM + (
    "Return only a JSON object with exactly the input page keys. Each value must "
    'be {"headline":string,"focus":string|null}. Write a concise, specific Korean '
    "takeaway headline (one line, 12 to 40 characters, maximum 48) for each page. "
    "Base the claim solely on its governing statement. Keep the subject, action, "
    "qualification and intent. Never convert plans into results or invent benefits. "
    "Copy proper names exactly or omit them. Never shorten or combine team names. "
    "Use the title and short labels only for context. Avoid generic slogans, "
    "numbers, markup and URLs. For focus select one exact key from that page's "
    "labels that supports the takeaway, or null if none. Never output source bodies."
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


def _cues(page: Composition, plan: dict) -> dict | None:
    # compose already separates native and drawn tables, header and lead.
    body = [s for s in page.elements if s.get("role") != "footer"]
    texts = [s for s in body if s["kind"] == "text" and s["text"].strip()]
    if _has_flow(texts, page):
        plan.update(flow=True, route="creative")
    mixed = page.grids or any(s["kind"] in ("image", "chart") for s in body)
    if not page.heading or not page.lead or not (mixed or plan["flow"] or len(texts) >= 4):
        return None
    governing = " ".join(page.lead["text"].split())
    if not re.search(r"[가-힣a-zA-Z]", governing):
        return None
    title = max(page.heading, key=lambda s: s["w"])
    labels = {}
    for item in sorted(texts, key=lambda s: (s["y"], s["x"])):
        label = item["text"].strip()
        if (0 < len(item["id"]) <= 80 and len(label) <= 36 and label.isprintable()
                and re.search(r"[가-힣a-zA-Z]", label)):
            labels[item["id"]] = label
            if len(labels) == 6:
                break
    return {"title": " ".join(title["text"].split())[:80],
            "governing": governing[:280], "labels": labels}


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
        if not isinstance(choice, dict) or choice.keys() != {"headline", "focus"}:
            raise ValueError(f"studio_director_choice_invalid:{key}")
        headline, focus = choice["headline"], choice["focus"]
        # Match Studio's conservative numeric policy. All numbers remain in the
        # original lead and objects, never in a newly generated assertion.
        if (not isinstance(headline, str) or not 4 <= len(headline.strip()) <= 48
                or not headline.isprintable() or not re.search(r"[가-힣]", headline)
                or any(c.isnumeric() for c in headline) or re.search(r"://|[<>]", headline)):
            raise ValueError(f"studio_director_headline_invalid:{key}")
        if focus is not None and (not isinstance(focus, str) or focus not in cues["labels"]):
            raise ValueError(f"studio_director_focus_invalid:{key}")
        plan = plans[int(key) - 1]
        plan.update(headline=headline.strip(), focus=focus,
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
