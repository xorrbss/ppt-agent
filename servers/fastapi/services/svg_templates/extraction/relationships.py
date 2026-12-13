"""Local relationship recognizers shared by approved authoring and transfer.

Only the selected instruction is projected into model context. The full
observations and render candidates never enter a prompt through this path.
"""
import math
import re


def renderer(kind):
    if kind == "table":
        from . import semantic_tables as module
    elif kind == "chart":
        from . import semantic_charts as module
    elif kind in ("cards", "flow"):
        from . import semantic_body as module
    else:
        return None
    return module


def schedule(content):
    """Require complete, consecutive duration labels. Do not infer periods from prose."""
    from .semantic_body import _durations

    items = []
    for line in content.splitlines():
        line = line.strip().removeprefix("- ").strip()
        if not re.search(r"\d", line):
            continue
        parts = re.split(r"\s*[:：]\s*", line)
        if len(parts) != 2 or not all(parts):
            return None
        periods = [value for value in parts if _durations([{"metric": value}])]
        # "7주: 258건" is an observation, not a task lasting seven weeks.
        if len(periods) != 1 or any(
            re.search(r"\d", part) for part in parts if part not in periods
        ):
            return None
        items.append({"metric": periods[0]})
        if len(items) > 6:
            return None
    if len(items) >= 2 and _durations(items):
        return "duration_schedule"
    return None


def chart(content, observation):
    """Recover only complete, uniquely labelled, single-unit numeric rows."""
    series = []
    unit = None
    for line in content.splitlines():
        match = observation.fullmatch(line.strip())
        if not match:
            if re.search(r"\d", line):
                return None
            continue
        label = match["label"] or match["period"]
        if unit is None:
            unit = match["unit"]
        if not unit or unit != match["unit"] or unit in {"년", "월", "주", "일", "분기"}:
            return None
        raw = match["value"].replace(",", "").replace("−", "-")
        if len(raw) > 30 or len(series) >= 24:
            return None
        value = float(raw)
        if not math.isfinite(value):
            return None
        series.append({"label": label, "value": value})
    if len(series) < 2 or len({r["label"].casefold() for r in series}) != len(series):
        return None
    return renderer("chart").propose({"type": "chart", "series": series, "unit": unit})
