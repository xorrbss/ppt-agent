"""Source-only composition and savings bridges above complete editable tables."""

import re
from fractions import Fraction

from .design_variants import _contrast, _mix
from .pattern_charts import _accent
from .table_rules import _AGGREGATE, _NUMBER, require_eligible as _require
from .transfer_data import _table

_WON = {"원": 1, "천원": 1000, "만원": 10000, "백만원": 10**6, "억원": 10**8}
_UNIT = re.compile(r"(백만원|천원|만원|억원|원|건|개|명|대|krw|usd|eur)$")
_TOTAL = {"합계", "총계", "전체", "total", "grandtotal"}
_AMOUNT = re.compile(r"(?:연간|월간|annual|monthly)?(?:금액|amount)(?:\((.+)\))?")


def _compact(text):
    return "".join(text.casefold().split())


def _values(rows, j, header_unit=None, *, money=False):
    """Require one explicit dimension and one consistent location for units."""
    result = []
    units = set()
    for row in rows:
        raw = row[j].strip().casefold()
        match = _UNIT.search(raw.replace(" ", ""))
        unit = match[0] if match else header_unit
        _require(unit and _UNIT.fullmatch(unit) and bool(match) != bool(header_unit))
        if match:
            raw = re.sub(r"\s*".join(unit) + "$", "", raw).rstrip()
        _require(len(raw) <= 32 and raw[0:1].isdigit() and _NUMBER.fullmatch(raw))
        value = Fraction(raw.replace(",", "")) * _WON.get(unit, 1)
        _require(value > 0)
        units.add("krw" if unit in _WON else unit)
        result.append(value)
    _require(len(units) == 1 and (not money or units <= {"krw", "usd", "eur"}))
    return result


def _bridge(headers, labels, rows):
    amounts = [(j, m[1]) for j, h in enumerate(headers) if (m := _AMOUNT.fullmatch(h))]
    roles = [j for j, h in enumerate(headers) if h in {"구분", "분류", "type", "category"}]
    _require(len(amounts) == len(roles) == 1 and len(rows) >= 4)
    j, unit = amounts[0]
    _require(j and roles[0])
    kinds = [_compact(row[roles[0]]) for row in rows]
    _require(re.fullmatch(r"(?:[\w·]+)?절감(?:액)?|(?:gross)?savings", labels[0]))
    _require(not labels[0].startswith("순") and labels[-1] in {"순절감", "순절감액", "netsavings"})
    _require(re.fullmatch(r"(?:운영비|비용|운영비용)(?:소계|합계|계)|(?:totalcosts?|costsubtotal)", labels[-2]))
    _require(kinds[-2] in {"차감", "deduction", "subtract"})
    _require(all(k in {"비용", "cost", "expense"} for k in kinds[1:-2]))
    _require(kinds[-1] in {"연간", "월간", "순액", "순절감", "annual", "monthly", "net", "netsavings"})
    _require(re.fullmatch(r"절감|편익|총액|gross|savings|benefit|(?:건|개|대|인|시간|회|일)당[0-9,.]+[천만억]?원", kinds[0]))
    _require(not any(re.search(r"[+＋]|가산|더하기", cell) for cell in rows[-1]))
    for cell in rows[-1]:
        formula = _compact(cell).replace("−", "-")
        if "-" in formula:
            _require(re.fullmatch(r"(?:총절감액?|grosssavings)-(?:운영비용?|비용|costs?)", formula))
    _require(not any(re.search(r"[+＋−-]|차감|환급|가산|credit", _compact(cell))
                     for row in rows[1:-2] for cell in row))
    _require(not any(_AGGREGATE.search(label) or re.search(r"순절감|차감|가산|환급|수익|credit|income", label)
                     for label in labels[1:-2]))
    values = _values(rows, j, unit, money=True)
    _require(sum(values[1:-2]) == values[-2] == values[0] - values[-1])
    return "value_bridge", j, values


def _plan(page):
    _require(isinstance(page, dict) and page.get("type") == "table" and not page.get("merges") and "visual" not in page)
    columns, rows = page.get("columns"), page.get("rows")
    _require(isinstance(columns, list) and 2 <= len(columns) <= 10)
    _require(isinstance(rows, list) and 3 <= len(rows) <= 14)
    _require(all(isinstance(r, list) and len(r) == len(columns) and
                 all(isinstance(v, str) and v.strip() and "\n" not in v for v in r)
                 for r in [columns, *rows]))
    headers = list(map(_compact, columns))
    labels = [_compact(row[0]) for row in rows]
    _require(len(set(headers)) == len(headers) and len(set(labels)) == len(labels))
    if labels[-1] not in _TOTAL:
        return _bridge(headers, labels, rows)
    _require(not any(_AGGREGATE.search(label) or label in _TOTAL for label in labels[:-1]))
    # Prefer the final additive measure, skipping rates and descriptive columns.
    for j in reversed(range(1, len(headers))):
        header = headers[j]
        if re.search(r"[%％/]|비율|평균|단가|건당|rate|average|price", header):
            continue
        suffix = re.search(r"\(([^()]+)\)$", header)
        try:
            values = _values(rows, j, suffix[1] if suffix else None)
        except ValueError:
            continue
        _require(sum(values[:-1]) == values[-1])
        return "composition_bar", j, values
    raise ValueError("svg_pattern_ineligible")


def propose(page, *, repeated=False):
    try:
        return _plan(page)[0]
    except ValueError:
        return None


def _mark(p, box, color, field):
    p.rect(*box, color)
    node = p.layer[-1]
    node.set("data-source-field", field)
    actual = [float(node.get(k)) for k in ("x", "y", "width", "height")]
    _require(min(actual[2:]) > 0 and node.get("fill") == color)
    _require(all(abs(a - b) < .001 for a, b in zip(actual, box)))


def draw(p, page, name):
    pattern, j, values = _plan(page)
    _require(name == pattern and not p.cells)
    x, y, w, h = p.box
    s = min(w / 1160, h / 560)
    _require(s > 0)
    c = p.colors
    accent = _accent(c)
    bridge = name == "value_bridge"
    height = (104 if bridge else 76) * s
    label_band = 70 * s if bridge else 0
    offset = height + label_band + 18 * s
    _table(p, page, x, y + offset, w, h - offset, s, c, emphasis=True)
    p.repeats = {}
    slots = {field: slot for slot, field in p.bindings.items()}
    _require(all(t.get("data-fit") == "ok" for t in p.layer.iter("text")))
    # Match each mark to its original amount cell without duplicating text.
    indices = [*range(len(values) - 2), len(values) - 1] if bridge else range(len(values) - 1)
    pitch = w / len(indices)
    scale = height / values[0] if bridge else w / values[-1]
    running = values[0] if bridge else 0
    for k, i in enumerate(indices):
        field = f"rows.{i}.{j}"
        value = values[i]
        if bridge:
            endpoint = i in (0, len(values) - 1)
            color = c["section"] if endpoint else accent
            top = y + height - running * scale
            left = x + pitch * (k + .14)
            if k:
                p.line(left - pitch * .28, top, left, top, c["muted"], sw=s)
                line = p.layer[-1]
                coords = (left - pitch * .28, top, left, top)
                _require(all(abs(float(line.get(a)) - b) < .001
                             for a, b in zip(("x1", "y1", "x2", "y2"), coords)))
            box = (left, top, pitch * .72, value * scale)
            if not endpoint:
                running -= value
            else:
                _require(running == value)
        else:
            color = accent if k == len(indices) - 1 else _mix(c["section"], c["paper"], .29 * (k % 2))
            box = (x + running * scale, y, value * scale, height)
            running += value
        _require(min(box[2:]) >= 3 * s and _contrast(color, c["paper"]) >= 2)
        _mark(p, box, color, field)
        # Every label is an exact second view of a retained, editable cell.
        # Leave a narrow composition segment keyed by color instead of clipping.
        left, _, width, _ = box
        if bridge or width >= 95 * s:
            label_x = x + pitch*k if bridge else left
            label_w = pitch if bridge else width
            inks = (c["paper"], c["ink"], c["text"], c["section"])
            tone = c["ink"] if bridge else max(inks, key=lambda ink: _contrast(color, ink))
            if not bridge:
                _require(_contrast(color, tone) >= 4.5)
            for line_index, column in enumerate((0, j)):
                source = f"rows.{i}.{column}"
                key = "repeat." + source
                label_y = y + (height if bridge else 0) + (3 + 34 * line_index) * s
                p.text(key, page["rows"][i][column],
                       [label_x + 4*s, label_y, label_w - 8*s, 33*s],
                       (19 if line_index == 0 else 22) * s,
                       weight=700, align="center", color=tone)
                p.repeats[key] = source
                _require(p.layer[-1].get("data-fit") == "ok" and all(
                    float(span.get("font-size")) >= 16*s for span in p.layer[-1].iter("tspan")
                ))
        cx, cy, _, ch = p.cells[slots[field]]
        p.rect(cx, cy + ch * .18, 6 * s, ch * .64, color)
    _require(running == values[-1])
    return len(indices)
