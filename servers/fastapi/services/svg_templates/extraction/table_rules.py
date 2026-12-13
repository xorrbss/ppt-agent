"""Table summary rows and normalized measures shared by selection and rendering."""

import re
from decimal import Decimal

_TOTALS = {"합계", "총계", "소계", "전체", "total", "subtotal", "grand total"}
INELIGIBLE = "svg_pattern_ineligible"
_PERCENT = re.compile(r"(?:[（(]\s*[%％]\s*[)）]|(?<!\d)[%％])\s*$")
_NUMBER = re.compile(r"[+−-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")
_AGGREGATE = re.compile(
    r"\b(?:totals?|subtotals?|average|avg|mean|median|overall|aggregate|sum)\b"
    r"|합계|총계|소계|누계|평균|전체|^계$"
)


def summary_rows(page):
    return {i for i, row in enumerate(page["rows"], 1) if row[0].strip().casefold() in _TOTALS}


def require_eligible(ok):
    if not ok:
        raise ValueError(INELIGIBLE)


def table_measures(page, signed):
    rows = page["rows"]
    totals = summary_rows(page)
    labels = [" ".join(row[0].casefold().split()) for row in rows]
    require_eligible(len(set(labels)) == len(rows) and len(rows) - len(totals) >= 2)
    require_eligible(all(i in totals or not _AGGREGATE.search(label) for i, label in enumerate(labels, 1)))
    headers = [h.strip().casefold() for h in page["columns"]]
    require_eligible(len(set(headers)) == len(headers))
    measures = {}
    for j, header in enumerate(headers[1:], 1):
        raw = [row[j].strip() for row in rows]
        marked = [v.endswith(("%", "％")) for v in raw]
        percent = bool(_PERCENT.search(header)) or all(marked)
        if signed:
            if not any(v.startswith(("-", "−")) for v in raw):
                continue
        elif not percent:
            continue
        require_eligible(not any(marked) or all(marked))
        values = {}
        for i, value in enumerate(raw, 1):
            if marked[i - 1]:
                value = value[:-1].rstrip()
            require_eligible(len(value) <= 32 and _NUMBER.fullmatch(value))
            number = Decimal(value.replace(",", "").replace("−", "-"))
            if not signed:
                require_eligible(0 <= number <= 100)
            if i not in totals:
                values[i] = number
        require_eligible(len(set(values.values())) > 1)
        if signed:
            require_eligible(min(values.values()) < 0 < max(values.values()))
        measures[j] = values
    require_eligible(len(measures) == 1 if signed else bool(measures))
    # Open-ended bars compare magnitudes, not progress toward an invented target.
    # All percent columns share one zero and scale. Totals never set the range.
    peak = max(abs(v) for values in measures.values() for v in values.values())
    return totals, {j: {i: float(v / peak) for i, v in values.items()} for j, values in measures.items()}
