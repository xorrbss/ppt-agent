"""Derive a conservative literal label edit without rewriting unrelated SVG bytes."""

from xml.parsers import expat
from xml.sax.saxutils import escape

from utils.outline_utils import explicit_outline_title


class ExactSvgTextEditError(ValueError):
    """A bounded refusal suitable for a tool result."""


def exact_svg_text_replacement(*, source: str, svg: str, old_text: str,
                               new_text: str) -> tuple[str, str]:
    """Return source/candidate inputs for the ordinary body-edit validation path.

    Only one complete XML character-data run may match. Split labels, native
    objects, frozen furniture and ambiguous source occurrences require the
    ordinary authoring tool instead. Byte offsets retain every unrelated byte,
    including namespaces, asset attributes, whitespace and quote choices.
    """
    try:
        raw = svg.encode("utf-8")
        source_bytes = source.encode("utf-8")
        replacement = escape(new_text).encode("utf-8")
    except UnicodeError:
        raise ExactSvgTextEditError("svg_exact_text_edit_input_invalid") from None
    if (not old_text.strip() or not new_text.strip() or old_text == new_text
            or any(c in old_text + new_text for c in "\r\n\t")
            or len(source_bytes) > 256 * 1024 or len(raw) > 2 * 1024 * 1024
            or "<!" in svg or "<?" in svg):
        raise ExactSvgTextEditError("svg_exact_text_edit_input_invalid")
    occurrence = source.find(old_text)
    if occurrence < 0 or source.find(old_text, occurrence + 1) >= 0:
        raise ExactSvgTextEditError("svg_exact_text_edit_source_ambiguous")
    proposed = source.replace(old_text, new_text, 1)
    if explicit_outline_title(proposed) != explicit_outline_title(source):
        raise ExactSvgTextEditError("svg_exact_text_edit_frozen_title")

    parser = expat.ParserCreate(namespace_separator="}")
    stack: list[tuple[str, bool]] = []
    runs: list[tuple[int, int, str, bool]] = []
    chunks: list[str] = []
    run_start = 0
    root_name: str | None = None

    def flush(end: int) -> None:
        if chunks and stack and stack[-1][0] in {"text", "tspan"}:
            runs.append((run_start, end, "".join(chunks), stack[-1][1]))
        chunks.clear()

    def start(name: str, attrs: dict[str, str]) -> None:
        nonlocal root_name
        flush(parser.CurrentByteIndex)
        local = name.rsplit("}", 1)[-1]
        if root_name is None:
            root_name = local
        node_id = attrs.get("id", "")
        protected = (bool(stack and stack[-1][1])
            or local in {"defs", "symbol", "clipPath", "mask", "pattern", "metadata"}
            or (node_id.startswith("svg-system-") and node_id != "svg-system-template-body")
            or node_id.startswith(("native-chart-", "native-table-"))
            or any(key.rsplit("}", 1)[-1] in {
                "data-native-chart", "data-native-table", "data-chart-ref", "data-chart-render"
            } for key in attrs))
        stack.append((local, protected))

    def end(_name: str) -> None:
        flush(parser.CurrentByteIndex)
        stack.pop()

    def text(value: str) -> None:
        nonlocal run_start
        if not chunks:
            run_start = parser.CurrentByteIndex
        chunks.append(value)

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    try:
        parser.Parse(raw, True)
    except expat.ExpatError:
        raise ExactSvgTextEditError("svg_exact_text_edit_svg_invalid") from None
    if root_name != "svg":
        raise ExactSvgTextEditError("svg_exact_text_edit_svg_invalid")
    matches = [run for run in runs if run[2] == old_text]
    if (len(matches) != 1 or sum(run[2].count(old_text) for run in runs) != 1
            or "".join(run[2] for run in runs).count(old_text) != 1):
        raise ExactSvgTextEditError("svg_exact_text_edit_label_ambiguous")
    begin, finish, _, protected = matches[0]
    if protected:
        raise ExactSvgTextEditError("svg_exact_text_edit_protected_label")
    candidate = (raw[:begin] + replacement + raw[finish:]).decode("utf-8")
    try:
        expat.ParserCreate().Parse(candidate.encode("utf-8"), True)
    except expat.ExpatError:
        raise ExactSvgTextEditError("svg_exact_text_edit_input_invalid") from None
    return proposed, candidate
