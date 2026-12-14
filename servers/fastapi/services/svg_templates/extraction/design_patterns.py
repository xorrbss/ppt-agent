"""Content relationships shared by structured layout and approved-template authoring.

These are suggestions for source-backed facts, never templates containing customer content.
Keep the vocabulary and the selection rules frozen for previously admitted jobs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .table_rules import INELIGIBLE, table_measures


REVISION = "svg-comparison-guidance/v2"
STRUCTURE_REVISION = "svg-comparison-guidance/v3"
LAYOUT_REVISION = "svg-comparison-guidance/v4"
SEMANTIC_REVISION = "svg-comparison-guidance/v5"
COMPOSITION_REVISION = "svg-comparison-guidance/v6"
INTEGRATED_REVISION = "svg-comparison-guidance/v7"
ADAPTIVE_REVISION = "svg-comparison-guidance/v8"
INTEGRATED_REVISIONS = (INTEGRATED_REVISION, ADAPTIVE_REVISION)
COMPONENT_REVISIONS = (COMPOSITION_REVISION, *INTEGRATED_REVISIONS)


@dataclass(frozen=True)
class Pattern:
    purpose: str
    instruction: str


# Short enough to send one applicable instruction, never the reference library.
PATTERNS = {
    "summary_metrics": Pattern(
        "hierarchy",
        "Give the main supplied KPI visual priority, with supporting measures and qualifications nearby. "
        "Use equal weight if the source gives equal priority.",
    ),
    "metric_rows": Pattern(
        "comparison",
        "Align peer indicators, measures, context and decision criteria in reading order. "
        "Keep all conditions and exceptions visible.",
    ),
    "category_comparison": Pattern(
        "comparison",
        "Preserve the requested chart type, category order and units. Put labels beside marks. "
        "Use a zero baseline for bars. Do not infer a time axis.",
    ),
    "trend_focus": Pattern(
        "trend",
        "Show the supplied time series in order, with units and values beside their marks. "
        "Connect the relevant interval to its supplied explanation. Never invent a delta.",
    ),
    "paired_columns": Pattern(
        "comparison",
        "Group each supplied pair together, one shared zero scale and consistent series colors. "
        "Put values directly at their marks and keep category labels unambiguous.",
    ),
    "signed_focus": Pattern(
        "balance",
        "Keep one linear scale and visible zero. Distinguish negative and positive values by direction, "
        "sign and consistent color. Do not accumulate a series of period values.",
    ),
    "ruled_totals": Pattern(
        "lookup",
        "Retain every cell. Align numeric columns and headings right and separate supplied totals with a rule.",
    ),
    "metric_table": Pattern(
        "comparison",
        "Keep the full table and right-align values. If supported, add a row-aligned comparison "
        "for one explicit rate with a shared scale, excluding totals.",
    ),
    "balance_table": Pattern(
        "balance",
        "Preserve the table and right-align figures. If supported, compare one signed column about "
        "a common zero, excluding totals and keeping each value in its row.",
    ),
    "decision_steps": Pattern(
        "sequence",
        "Connect only the stated steps in order. Keep the action, owner and completion criterion "
        "together where supplied, with consistent alignment.",
    ),
    "map_notes": Pattern(
        "spatial",
        "Give the supplied image enough space to read. Keep its caption and related observations adjacent. "
        "Never add unverified locations, labels or routes.",
    ),
}


def table_pattern(columns, rows):
    """A tie or unknown scale keeps a plain table."""
    if (
        len(columns) < 2
        or len(columns) > 10
        or not rows
        or len(rows) > 14
        or any(len(row) != len(columns) or any(not value.strip() for value in row) for row in rows)
    ):
        return "ruled_totals"

    page = {"columns": columns, "rows": rows}
    matches = []
    for name in ("balance_table", "metric_table"):
        try:
            table_measures(page, signed=name == "balance_table")
        except ValueError as exc:
            if str(exc) != INELIGIBLE:
                raise
        else:
            matches.append(name)
    return matches[0] if len(matches) == 1 else "ruled_totals"


def structured_pattern(page, detected, *, repeated_cards):
    """Only after the standard renderer has validated and bound all fields."""
    kind = page["type"]
    if kind == "chart":
        if detected == "line":
            return "trend_focus"
        if detected == "diverging" and any(r["value"] > 0 for r in page["series"]):
            return "signed_focus"
        # Explicit choices and already grouped charts keep their existing treatment.
        return None
    if kind == "table" and not page.get("merges"):
        name = table_pattern(page["columns"], page["rows"])
        return None if name == "ruled_totals" else name
    if kind == "cards" and len(page["items"]) == 3:
        first = page["items"][0]
        headline = (page["title"] + " " + page["lead"]).casefold()
        cues = re.findall(r"[^\W\d_]{3,}", first["title"].casefold())
        if not repeated_cards and (
            first["metric"].casefold() in headline or any(word in headline for word in cues)
        ):
            return "summary_metrics"
        return "metric_rows"
    if kind == "flow" and 2 <= len(page["items"]) <= 4:
        return "decision_steps"
    if kind == "image" and "crop" not in page and len(page["items"]) <= 4:
        return "map_notes"
    return None


def _source_pattern(content, flow):
    # Only recognize actual table rows, not incidental pipe characters in a sentence.
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in content.splitlines()
        if line.count("|") >= 2
    ]
    if len(rows) >= 3 and all(re.fullmatch(r":?-{2,}:?", c) for c in rows[1]):
        return table_pattern(rows[0], rows[2:])
    if flow == "data_relationships" or re.search(
        r"\b(?:table|matrix|tabular)\b|테이블|(?:^|\s)표(?:로|를|에서)?(?:\s|$)", content, re.I
    ):
        return "ruled_totals"
    if re.search(r"!\[[^\]\n]*\]\(|\b(?:map|photo|image)\b|이미지|경로도|위치도|약도", content, re.I):
        return "map_notes"
    if flow == "ordered_sequence" or re.search(
        r"→|->|\b(?:steps|timeline)\b|단계별|후속 조치", content, re.I
    ):
        return "decision_steps"
    if re.search(r"기준.{0,25}실증|도입\s*전.{0,25}도입\s*후|\bbefore.{0,25}after\b", content, re.I):
        return "paired_columns"
    if re.search(
        r"\b(?:charts?|trends?|graphs?|series)\b|차트|그래프|추이|증감|손익|주별|월별|분기별",
        content,
        re.I,
    ):
        # Dates, list indices and negative-only rows are not evidence for a mixed sign axis.
        values = re.findall(
            r"(?<![\w.,−+-])([−+-]?\d+(?:,\d{3})*(?:\.\d+)?)(?![\d.,])"
            r"(?!\s*(?:년|월|일|주|분기))",
            content,
        )
        signs = {v[0] in "−-" for v in values if re.search(r"[1-9]", v)}
        if len(signs) == 2:
            return "signed_focus"
        if re.search(r"추이|주별|월별|분기별|\b(?:trends?|time series)\b", content, re.I):
            return "trend_focus"
        return "category_comparison"
    if flow == "comparison":
        return "metric_rows"
    if re.search(r"\bKPIs?\b|핵심\s*(?:성과|지표)|주요\s*지표", content, re.I):
        return "summary_metrics"
    return None


_CHART_KIND = re.compile(
    r"\b(?:bar|column|line|pie|donut|doughnut|area|scatter|waterfall|radar|bubble|stacked|combo)\b"
    r"|막대|열\s*차트|꺾은선|선\s*그래프|선형|원형|도넛|영역형|산점|분산형|폭포|방사형|버블|누적|혼합형",
    re.I,
)
_PERIOD = (
    r"(?:(?:\d{4}년?\s+)?(?:Q[1-4]|[1-4]분기|(?:0?[1-9]|1[0-2])월)"
    r"|(?:week |day )\d{1,3}|\d{4}년|\d{1,2}[주일])"
)
_OBSERVATION_PREFIX = (
    r"(?:[-*•]\s+)?(?:(?P<label>[^:：|]+?)\s*[:：]\s*"
    rf"|(?P<period>{_PERIOD})\s+)"
    r"(?P<value>[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
)
_OBSERVATION = re.compile(_OBSERVATION_PREFIX + r"(?P<unit>[%％]|[a-zA-Z가-힣]*)", re.I)
# Compound units are only recognized for the new admission version.
_SEMANTIC_OBSERVATION = re.compile(
    _OBSERVATION_PREFIX + r"(?P<unit>[%％]|[a-zA-Z가-힣]+(?:/[a-zA-Z가-힣]+)?)", re.I,
)


def _period_key(label):
    if not re.fullmatch(_PERIOD, label, re.I):
        return None
    year, _, period = label.casefold().rpartition(" ")
    year = year.strip()
    if year in ("week", "day"):
        return year, 0, int(period)
    kind = "분기" if period.startswith("q") or period.endswith("분기") else period[-1]
    number = period.removeprefix("q").removesuffix(kind)
    return kind, int(year.rstrip("년") or 0), int(number)


def _series_pattern(content, requested):
    """Use complete label/value rows only. Dates and numbers in prose are not observations."""
    rows = []
    for line in content.splitlines():
        match = _OBSERVATION.fullmatch(line.strip())
        if match:
            row = match.groupdict()
            if row["unit"] in {"년", "월", "일", "주", "분기"}:
                return None
            row["label"] = row["label"] or row["period"]
            rows.append(row)
        elif re.search(r"\d", line):
            return None
    if (len(rows) < 2 or len({r["unit"] for r in rows}) != 1
            or len({r["label"].casefold() for r in rows}) != len(rows)):
        return None
    signs = {r["value"][0] in "−-" for r in rows if re.search(r"[1-9]", r["value"])}
    if len(signs) == 2:
        return "signed_focus"
    periods = [_period_key(r["label"]) for r in rows]
    if len(rows) >= 3 and all(periods):
        units = {(kind, bool(year)) for kind, year, _ in periods}
        if len(units) == 1 and all(a < b for a, b in zip(periods, periods[1:])):
            return "trend_focus"
    if requested == "trend_focus" or any(periods) or any(r["label"].isdecimal() for r in rows):
        return None
    return "category_comparison"


_LAYOUT_ADVICE = {
    "scenario_columns": "Keep the ordered quantity scenarios as discrete columns on one zero-based "
                        "scale. Label amounts and units directly. No time trend or inferred target.",
    "period_line": "Plot the ordered series as a line. Preserve the baseline and all point labels. "
                   "Only draw a target rule for an explicit target with matching unit and scale.",
    "ranked_bars": "Use zero-based horizontal bars in source order. Align full category labels "
                   "and direct values, with equal units on a single scale.",
    "paired_dumbbell": "Connect each complete before/after pair on one shared scale. Label both "
                       "endpoints by phase and value. Keep group order and avoid crossing labels.",
    "value_bridge": "Show gross, subtract each expense once and end at net on a zero-based waterfall. "
                    "Keep the full table. Link marks to amount cells and skip the cost subtotal as a step.",
    "composition_bar": "Keep the complete table. Align one proportional strip with its additive "
                       "column. Key segments to rows and exclude the total from the parts.",
    "duration_schedule": "Map the supplied contiguous intervals to a common time axis. "
                         "Give each step a proportional bar and keep all dates and labels.",
    "native_chart": "Keep the native chart and its type intact. Reserve room inside its bounds for the "
                    "longest labels and legend. Keep commentary clear of marks and units.",
    "native_table": "Keep the editable grid, headers and merged spans intact. Size columns to the "
                    "longest entries and rows to wrapped labels. Keep notes outside the grid.",
    "ruled_totals": "Fit the full grid to its contents. Wrap descriptive cells first, keep values with "
                    "their units and align numeric columns under their own headers.",
    "metric_table": "Align rates by column with their original precision and units. Reserve a wider "
                    "label column and separate supplied totals without adding calculated cells.",
    "balance_table": "Reserve space for signs in each numeric column. Keep labels and signed values "
                     "on the same row and distinguish supplied totals without recomputing them.",
    "category_comparison": "Give category labels a shared margin. Keep each original value and unit "
                           "beside its mark, clear of adjacent categories.",
    "signed_focus": "Reserve label space on both sides of zero. Keep each sign and unit visible "
                    "and each annotation clear of the adjacent marks.",
    "trend_focus": "Keep periods in source order. Allow space for endpoint labels and place supplied "
                   "interval notes beside their periods without implying missing values.",
    "metric_rows": "Align corresponding attributes across peers. Give longer explanations more width "
                   "and keep qualifications beside the claims they modify.",
    "summary_metrics": "Keep each figure, unit and period together. Align figures on a common baseline "
                       "with their supplied labels directly below.",
    "decision_steps": "Align step labels along one reading path in source order. Size each explanation "
                      "to its text and leave a clear gap between stages.",
    "sparse_narrative": "Use a short focal line with supporting text close beneath it. Leave the "
                        "remaining area open instead of repeating empty panels.",
    "dense_narrative": "Group related paragraphs under supplied headings. Align their leading edges "
                       "and use larger gaps between topics than between lines within a topic.",
}


_NO_LAYOUT = re.compile(r"\b(?:do not|don't|avoid|without|no)\s+(?:use\s+)?(?:a\s+)?(?:\w+\s+)?"
                 r"(?:charts?|graphs?|tables?|layout)\b|(?:차트|그래프|표|레이아웃).{0,12}(?:금지|없이|쓰지|하지\s*마)", re.I)


def _layout_pattern(content, intent, flow, *, semantic=False):
    """Choose one local arrangement. Never project source excerpts into the hint."""
    evidence = intent.get("source_evidence") or {}
    kinds = set(evidence.get("source_kinds") or ())
    native = kinds & {"chart", "table"}
    if native:
        return "native_" + next(iter(native)) if len(native) == 1 else None
    if evidence.get("basis") == "unclassified_json":
        return None
    if evidence.get("basis") == "original_source_facts":
        content = "\n".join(b["text"] for b in evidence.get("blocks", ()) if b.get("text"))
    if not content.strip() or content.lstrip().startswith(("{", "[")):
        return None
    if _NO_LAYOUT.search(content):
        return None

    table = re.search(r"\b(?:tables?|matrix|tabular)\b|테이블|(?:^|\s)표(?:로|를|에서)?(?:\s|$)", content, re.I)
    chart = re.search(r"\b(?:charts?|graphs?)\b|차트|그래프", content, re.I)
    grid = [[c.strip() for c in line.strip().removeprefix("|").removesuffix("|").split("|")]
            for line in content.splitlines() if line.count("|") >= 2]
    if grid:
        if (chart or len(grid) < 3 or len(grid[0]) < 2
                or any(len(row) != len(grid[0]) or not all(row) for row in grid)
                or not all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in grid[1])):
            return None
        if re.search(r"\bnative\s+table\b|네이티브\s*표", content, re.I):
            return "native_table"
        if semantic:
            from .relationships import renderer

            if _CHART_KIND.search(content) or kinds & {"image", "diagram"}:
                return None
            if re.search(r"편집\s*가능|\beditable\b", content, re.I):
                return "native_table"
            related = renderer("table").propose({"type": "table", "columns": grid[0], "rows": grid[2:]})
            if related:
                return related
        return table_pattern(grid[0], grid[2:])
    if table and chart:
        return None
    if table or chart:
        if re.search(r"\bnative\b|네이티브|편집\s*가능", content, re.I):
            return "native_table" if table else "native_chart"
        if chart and _CHART_KIND.search(content):
            return None
    if semantic and not table and not kinds & {"image", "diagram"} and not _CHART_KIND.search(content):
        from .relationships import chart as chart_pattern, schedule

        if not chart:
            timeline = schedule(content)
            if timeline:
                return timeline
        related = chart_pattern(content, _SEMANTIC_OBSERVATION)
        if related:
            return related
    if flow == "data_relationships" and not table:
        return None
    name = _source_pattern(content, flow)
    if chart and name not in {"category_comparison", "trend_focus", "signed_focus"}:
        return None
    if name in {"category_comparison", "trend_focus", "signed_focus"}:
        return None if _CHART_KIND.search(content) else _series_pattern(content, name)
    if name == "paired_columns":
        return "metric_rows"
    if name == "summary_metrics" and not re.search(r"\d", content):
        return None
    if name:
        return name
    if kinds & {"image", "diagram"} or _CHART_KIND.search(content):
        return None
    if _series_pattern(content, "trend_focus") == "trend_focus":
        return "trend_focus"
    if flow != "message_and_evidence" or any(_OBSERVATION.fullmatch(line.strip()) for line in content.splitlines()):
        return None
    density = (intent.get("density") or {}).get("level")
    return density + "_narrative" if density in {"sparse", "dense"} else None


def author_pattern(content, intent, index, role, *, revision=REVISION):
    """Project only a fixed instruction, never excerpts from other slides or raw reference data."""
    return author_plan(content, intent, index, role, revision=revision)[0]


def author_plan(content, intent, index, role, *, revision):
    """Return the model hint and the same request-local, validated component plan.

    Source text must never enter a process-wide cache. Older revisions only
    produce advice and cannot acquire server-owned marks on replay.
    """
    if revision in COMPONENT_REVISIONS:
        from .composition_input import proposal

        if revision == ADAPTIVE_REVISION:
            from .composition_input import adaptive_hint

            choice = proposal(content, intent, role, adaptive=True)
            if choice is None:
                name = adaptive_hint(content, intent or {}, role)
                if name:
                    advice = ("Keep numbered items in source order with their original labels. "
                              "Do not infer dependencies or proportional durations."
                              if name == "ordered_list" else
                              _LAYOUT_ADVICE.get(name) or PATTERNS[name].instruction)
                    return {"pattern": name, "advice": advice}, None
        else:
            choice = proposal(content, intent, role)
        if choice is not None:
            return choice.guidance(intent or {}, index), choice
        revision = SEMANTIC_REVISION
    return _pattern_hint(content, intent, index, role, revision), None


def _pattern_hint(content, intent, index, role, revision):
    if role in {"cover", "section", "contents", "ending"}:
        return None
    intent = intent or {}
    flow = (intent.get("reading_flow") or {}).get("intent")
    if revision in (LAYOUT_REVISION, SEMANTIC_REVISION):
        semantic = revision == SEMANTIC_REVISION
        name = _layout_pattern(content, intent, flow, semantic=semantic)
        if not name:
            return None
        instruction = _LAYOUT_ADVICE.get(name) or PATTERNS[name].instruction
        if semantic and not name.startswith("native_"):
            repetition = intent.get("repetition") or {}
            if repetition.get("comparable_pages"):
                instruction += " Align comparable units, scales and reading order."
            elif any(n.get("page_index") == index - 1 and n.get("reading_flow") == flow
                     for n in intent.get("neighboring_intents") or () if flow):
                instruction += " Avoid repeating the preceding page's panel layout."
        return {"pattern": name, "advice": "Follow explicit user and source constraints first. " + instruction}
    name = _source_pattern(content, flow)
    if revision == STRUCTURE_REVISION:
        if name in {"paired_columns", "signed_focus", "trend_focus", "category_comparison"}:
            if _CHART_KIND.search(content):
                return None
            if name != "paired_columns":
                name = _series_pattern(content, name)
    elif revision != REVISION:
        raise ValueError("svg_template_design_pin_conflict")
    if not name:
        return None
    comparable = (intent.get("repetition") or {}).get("comparable_pages")
    neighbors = intent.get("neighboring_intents") or ()
    if comparable:
        rhythm = "Keep comparable pages aligned on the same scale and grid."
    elif any(n.get("page_index") == index - 1 and n.get("density") == "dense" for n in neighbors):
        rhythm = "After a dense page, isolate the main takeaway before details."
    elif (intent.get("density") or {}).get("level") == "dense":
        rhythm = "Give evidence more space before reducing type."
    else:
        rhythm = ""
    return {
        "pattern": name,
        "advice": " ".join(
            filter(
                None,
                (
                    "Honor explicit chart, native and source requirements first.",
                    PATTERNS[name].instruction,
                    rhythm,
                ),
            )
        ),
    }
