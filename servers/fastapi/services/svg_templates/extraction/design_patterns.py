"""Content relationships shared by structured layout and approved-template authoring.

These are suggestions for source-backed facts, never templates containing customer content.
Keep the vocabulary and the selection rules frozen for previously admitted jobs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .table_rules import INELIGIBLE, table_measures


REVISION = "svg-comparison-guidance/v2"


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


def author_pattern(content, intent, index, role):
    """Project only a fixed instruction, never excerpts from other slides or raw reference data."""
    if role in {"cover", "section", "contents", "ending"}:
        return None
    intent = intent or {}
    flow = (intent.get("reading_flow") or {}).get("intent")
    name = _source_pattern(content, flow)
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
