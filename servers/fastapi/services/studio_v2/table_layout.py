"""Size one editable table from measured cell text and its source tracks."""
from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import accumulate

from .composition import Grid, LayoutError
from .design import _width, _wrap


# The SVG painter uses a 1.32em line box. Reserve the same rounding margin
# both when allocating space to the table and when fitting its cells.
def row_floor(size=14):
    return size * 1.32 + .04


@dataclass(frozen=True)
class ReadingGrid(Grid):
    """Extra horizontal breathing room requested by the registered layout."""
    extra_gutter: float = 12.0
    whole_labels: bool = False


@dataclass(frozen=True)
class Cell:
    row: int
    col: int
    rowspan: int
    colspan: int
    text: str
    active: bool

    @property
    def bold(self):
        return self.row == 0 or self.col == 0 or self.active


def _cells(grid, rows, emphasis):
    spans = {(r, c): (nr, nc) for r, c, nr, nc in grid.merges}
    covered = {(i, j) for (r, c), (nr, nc) in spans.items()
               for i in range(r, r + nr) for j in range(c, c + nc) if (i, j) != (r, c)}
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            if (i, j) in covered:
                continue
            active = i > 0 and j == emphasis and bool(re.search(r"\d", value))
            yield Cell(i, j, *spans.get((i, j), (1, 1)), value, active)


def _fit(preferred, minimum, extent):
    """Keep source proportions until a track hits its measured minimum."""
    if sum(minimum) > extent:
        return None
    sizes = list(minimum)
    free = set(range(len(sizes)))
    while free:
        scale = extent / sum(preferred[i] for i in free)
        fixed = {i for i in free if preferred[i] * scale < minimum[i]}
        if not fixed:
            for i in free:
                sizes[i] = preferred[i] * scale
            break
        extent -= sum(minimum[i] for i in fixed)
        free -= fixed
    return sizes


def _require(sizes, start, count, need):
    deficit = need - sum(sizes[start:start + count])
    if deficit > 0:
        for i in range(start, start + count):
            sizes[i] += deficit / count


def _width_options(grid, cells, sizes, pad, advance=_width):
    # Prefer intact headings and numbers. For vertical spans the available
    # lines are shared, so a long category cannot starve the detail columns.
    base = [2 * pad + 1] * len(grid.rows[0])
    natural = base.copy()
    for cell in sorted(cells, key=lambda cell: cell.colspan):
        if not cell.text:
            continue
        px = sizes[cell.row]
        width = max(advance(line, px, cell.bold) for line in cell.text.split("\n")) + .1
        fixed = not cell.row or re.fullmatch(r"[+-]?\d[\d,.]*%?", cell.text)
        if fixed:
            _require(base, cell.col, cell.colspan, width + 2 * pad)
        need = width if fixed else max(min(width, 2 * px), width / cell.rowspan)
        _require(natural, cell.col, cell.colspan, need + 2 * pad)

    preferred = grid.widths or (1,) * len(base)
    if isinstance(grid, ReadingGrid):
        # Share surplus width across tight columns before giving it back to
        # wide source tracks. Keep the original candidates at this same size
        # in case a merged category still needs another line.
        spare = grid.w - sum(natural)
        if spare > 0:
            extra = min(grid.extra_gutter, spare * .9 / len(natural))
            spaced = _fit(preferred, [width + extra for width in natural], grid.w)
            if spaced:
                yield spaced
    for weights, minimum in ((preferred, natural), (preferred, base), (natural, base)):
        result = _fit(weights, minimum, grid.w)
        if result:
            yield result
    # A long heading may itself need a second line.
    if sum(base) > grid.w and grid.w > 0:
        yield _fit(preferred, [0] * len(base), grid.w)


def _height_needs(cells, sizes, widths, height, pad, wrap=_wrap):
    # Leave room for SVG rounding at each edge of the 1.32em canvas line box.
    needs = [row_floor(px) for px in sizes]
    for cell in sorted(cells, key=lambda cell: cell.rowspan):
        if not cell.text:
            continue
        px = sizes[cell.row]
        width = sum(widths[cell.col:cell.col + cell.colspan]) - 2 * pad
        lines = wrap(cell.text, px, cell.bold, width, int(height / (px * 1.32)))
        if not lines or any(not line.strip() for line in lines):
            return None
        if len(lines) > 1 and re.fullmatch(r"[+-]?\d[\d,.]*%?", cell.text):
            return None
        _require(needs, cell.row, cell.rowspan, px * 1.32 * len(lines) + .04)
        if sum(needs) > height:
            return None
    return needs


def _keep_labels(grid, cells, sizes, widths, pad, advance):
    """Trade side padding for intact labels only if every measured line fits."""
    if not isinstance(grid, ReadingGrid) or not grid.whole_labels:
        return widths, pad
    natural = [1.] * len(widths)
    split = False
    for cell in sorted(cells, key=lambda item: item.colspan):
        if not cell.text:
            continue
        px = sizes[cell.row]
        ink = max(advance(line, px, cell.bold) for line in cell.text.split("\n")) + .1
        if cell.rowspan > 1 and ink + 2 * pad > sum(widths[cell.col:cell.col + cell.colspan]):
            split = True
        _require(natural, cell.col, cell.colspan, ink)
    if split:
        for inset in (pad, 4) if pad > 4 else (pad,):
            fitted = _fit(grid.widths or widths, [x + 2 * inset for x in natural], grid.w)
            if fitted:
                return fitted, inset
    return widths, pad


def table_layout(grid: Grid, rows, emphasis, top, height, *, advance=_width, wrap=_wrap):
    if grid.w <= 0 or height <= 0:
        raise LayoutError("Invalid table area")
    cells = tuple(_cells(grid, rows, emphasis))
    preferred = grid.heights or (1,) * len(rows)
    for body in range(16, 13, -1):
        for header in range(16, body - 1, -1):
            sizes = [header] + [body] * (len(rows) - 1)
            if sum(map(row_floor, sizes)) > height:
                continue
            for pad in (6, 4, 2):
                for widths in _width_options(grid, cells, sizes, pad, advance):
                    needs = _height_needs(cells, sizes, widths, height, pad, wrap)
                    if needs is None:
                        continue
                    heights = _fit(preferred, needs, height)
                    if heights is None:
                        continue
                    widths, inset = _keep_labels(grid, cells, sizes, widths, pad, advance)
                    xs = list(accumulate(widths, initial=grid.x))
                    ys = list(accumulate(heights, initial=top))
                    xs[-1], ys[-1] = grid.x + grid.w, top + height
                    return cells, sizes, xs, ys, inset
    raise LayoutError("Insufficient space for readable table cells")
