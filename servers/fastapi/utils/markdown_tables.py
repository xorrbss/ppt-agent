"""The one reading of a Markdown table in slide content, and the rule that rewrites keep it.

The parser was ``services/generation_core/drivers/svg/native_requirements.py``'s private
``_table_cells``/``_tables``; it lives here so that the outline stage (``utils/llm_calls``,
which may not import ``services``) and the svg native-table requirement read a table
exactly the same way. ``native_requirements`` imports it unchanged.

A table an outline slide holds is what the svg author is later required to draw as a native
table (``native_requirements.requested_native_data``). Every step that rewrites an outline
after it was written (the content-budget retry, condensation, expansion) is a place the
table could silently become prose again, so each one accepts its rewrite only when
:func:`tables_kept` holds.
"""
from __future__ import annotations

import re
from collections import Counter

_TABLE_PREFIX = re.compile(r"^[^|]*?(?:\btable\b|(?<![가-힣])표)\s*[:：]\s*", re.I)
_CELL_BREAK = re.compile(r"<br[ \t]*/?>", re.I)
_SEPARATOR_CELL = re.compile(r":?-{3,}:?")


def markdown_table_cells(line: str) -> list[str] | None:
    """The cells of one table row line, or ``None`` when the line is not a table row."""
    line = _TABLE_PREFIX.sub("", line.strip(), count=1)
    if "|" not in line:
        return None
    enclosed = line.startswith("|") and line.endswith("|") and not line.endswith("\\|")
    if line.startswith("|"):
        line = line[1:]
        if line.endswith("|") and not line.endswith("\\|"):
            line = line[:-1]
    cells = [_CELL_BREAK.sub("\n", cell.strip().replace(r"\|", "|"))
             for cell in re.split(r"(?<!\\)\|", line)]
    return cells if len(cells) >= 2 or enclosed else None


def markdown_tables(content: str) -> list[dict]:
    """Every table in ``content``: ``{"id", "rows", "headerRows"}`` in reading order.

    A table is at least two rows of the same width; the separator row is not a row."""
    tables, rows = [], []
    single_column_header = False

    def flush():
        nonlocal single_column_header
        if (len(rows) >= 2 and len({len(row) for row in rows}) == 1
                and (len(rows[0]) > 1 or single_column_header)):
            tables.append({"id": f"table-{len(tables) + 1}", "rows": list(rows), "headerRows": 1})
        rows.clear()
        single_column_header = False

    for line in content.splitlines():
        cells = markdown_table_cells(line)
        if cells is None:
            flush()
        elif all(_SEPARATOR_CELL.fullmatch(cell) for cell in cells):
            if len(rows) > 1:
                header = rows.pop()
                flush()
                rows.append(header)
            if rows and len(cells) != len(rows[0]):
                flush()
            elif len(rows) == 1 and len(cells) == 1:
                single_column_header = True
        else:
            if rows and _TABLE_PREFIX.match(line.strip()):
                flush()
            rows.append(cells)
    flush()
    return tables


def _table_key(table: dict) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(row) for row in table["rows"])


def tables_kept(before: str, after: str) -> bool:
    """Whether ``after`` still holds every table of ``before``, cell for cell.

    A table is content, not wording: a rewrite may shorten or drop the prose around it,
    and may add a table, but it may not drop a table, drop or merge a row or a column, or
    reword a cell. Tables are compared as a multiset of their rows, so a rewrite of a whole
    outline may move a table to another slide but not lose one. Text without a table
    trivially keeps all of its (zero) tables.
    """
    wanted = Counter(_table_key(table) for table in markdown_tables(before or ""))
    if not wanted:
        return True
    found = Counter(_table_key(table) for table in markdown_tables(after or ""))
    return all(found[key] >= count for key, count in wanted.items())


__all__ = ["markdown_table_cells", "markdown_tables", "tables_kept"]
