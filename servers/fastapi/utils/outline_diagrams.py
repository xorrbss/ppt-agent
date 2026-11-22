"""Diagram-language blocks in a model's outline become plain step text (2026-11-21).

Asked for a deck "with flow charts and tables", the outline writer answered 8 pages of 3 of 15
benchmark decks with fenced Mermaid (```` ```mermaid flowchart LR A["추출"] --> B["정제"] ...```` ````);
the input had none. The slide author draws the flow, but on 6 of those 8 pages it also copied the
edge list onto the slide, for example a table of ``D -->`` and ``E["승인"]`` cells next to the drawn
flow. The outline prompt now says to describe a flow in words (``_PLAIN_CONTENT_RULE`` in
``utils.llm_calls.generate_presentation_outlines``); a diagram block that still arrives is rewritten
here, deterministically and without another provider call, before the outline is shown, stored or
handed to an author.

* A Mermaid ``flowchart``/``graph`` becomes its steps in order with every edge kept: a run of
  consecutive steps on one line (``1. 추출 → 2. 정제 → 3. 적재 → 4. 검증 — 불일치율 0.1% 이하 → 5. 승인``),
  then each other edge, a branch or a return, as a bullet with its label
  (``- 4. 검증 — 불일치율 0.1% 초과 → 2. 정제``). Subgraph titles stay as a bullet naming their steps.
* Any other diagram block (PlantUML, Graphviz, other Mermaid diagrams, or a flowchart this parser
  does not read) loses its fence and syntax but keeps its text, one bullet per line, with arrows
  written as ``→``.

Other fenced blocks (``json``, ``python``, ``html`` ...) are left exactly as they are and only
logged: a code excerpt cannot be turned into words without losing it, and a deck about software can
quote the code its source shows. The prompt allows code only in that case.
"""

from __future__ import annotations

import logging
import re

from models.presentation_outline_model import PresentationOutlineModel

LOGGER = logging.getLogger(__name__)

# A fenced block: three or more backticks or tildes and an info string, indented or not (a fence
# inside a list item is still a fence to the author); it ends at a closing fence of the same
# character at least as long, or at the end of the page when the model never closed it.
_FENCE = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\n`]*?)[ \t]*\r?\n"
    r"(?P<body>.*?)"
    r"(?:^[ \t]*(?P=fence)[`~]*[ \t]*(?:\r?\n|\Z)|\Z)",
    re.MULTILINE | re.DOTALL,
)

_DIAGRAM_LANGUAGES = frozenset({
    "mermaid", "mmd", "plantuml", "puml", "uml", "dot", "graphviz", "gv", "d2", "nomnoml",
    "flowchart", "flow", "sequence", "diagram",
})
# Info strings that say nothing about the language: the first line of the body decides.
_UNNAMED_LANGUAGES = frozenset({"", "text", "txt", "plain", "plaintext"})
_DIAGRAM_FIRST_LINE = re.compile(
    r"\s*(?:(?:flowchart|graph)(?:\s+(?:TB|TD|BT|RL|LR))?\s*;?\s*$"
    r"|(?:sequenceDiagram|classDiagram|stateDiagram(?:-v2)?|erDiagram|gantt|pie|journey|mindmap"
    r"|timeline|gitGraph|quadrantChart|requirementDiagram|C4Context|block-beta|sankey-beta"
    r"|xychart-beta)\b"
    r"|@start(?:uml|mindmap|wbs|gantt)\b"
    r"|(?:strict\s+)?(?:di)?graph\b[^{\n]*\{)",
    re.IGNORECASE,
)


def _fence_language(info: str) -> str:
    words = info.strip().strip("{}").split()
    return words[0].lstrip(".").lower() if words else ""


def _is_diagram(info: str, body: str) -> bool:
    language = _fence_language(info)
    if language in _DIAGRAM_LANGUAGES:
        return True
    if language not in _UNNAMED_LANGUAGES:
        return False
    first = next((line for line in body.splitlines() if line.strip()), "")
    return bool(_DIAGRAM_FIRST_LINE.match(first))


# --- Mermaid flowchart -------------------------------------------------------------------------

_FLOW_HEADER = re.compile(r"\s*(?:flowchart|graph)(?:\s+(?:TB|TD|BT|RL|LR))?\s*;?\s*$", re.IGNORECASE)
_FLOW_SKIP = re.compile(
    r"\s*(?:%%|(?:classDef|class|style|linkStyle|click|direction|accTitle|accDescr)\b)", re.IGNORECASE)
_SUBGRAPH = re.compile(r"\s*subgraph\b\s*(?P<rest>.*)$", re.IGNORECASE)
_END = re.compile(r"\s*end\s*;?\s*$", re.IGNORECASE)
_NODE_ID = re.compile(r"[^\W_]\w*(?:[.\-]\w+)*|_\w*")
# Node shapes, longest opener first; an opener may have more than one closer ([/ .. /] and [/ .. \]).
_SHAPES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("(((", (")))",)), ("((", ("))",)), ("([", ("])",)), ("[[", ("]]",)), ("[(", (")]",)),
    ("[/", ("/]", "\\]")), ("[\\", ("\\]", "/]")), ("{{", ("}}",)),
    ("[", ("]",)), ("(", (")",)), ("{", ("}",)), (">", ("]",)),
)
# An edge with its text between the two halves: A -- text --> B, A == text ==> B, A -. text .-> B.
_TEXT_EDGE = re.compile(
    r"\s*<?(?:--|==|-\.)\s*(?P<text>\"[^\"]*\"|[^\-=.|>\s\"][^|>\"]*?)\s*(?:-{2,}>|={2,}>|\.-+>|-{3,}|={3,}|\.-+)")
_ARROW = re.compile(r"\s*<?(?:-{2,}|={2,}|-\.+-|~{3,})(?:>|[ox](?=\s|$))?")
_PIPE_LABEL = re.compile(r"\s*\|(?P<label>\"[^\"]*\"|[^|]*)\|")
_AMPERSAND = re.compile(r"\s*&")


class _Unreadable(ValueError):
    pass


def _clean_label(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    if len(text) >= 2 and text[0] == text[-1] == "`":
        text = text[1:-1]
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = text.replace("#quot;", '"').replace("&quot;", '"').replace("**", "")
    return " ".join(text.split())


class _Flowchart:
    def __init__(self) -> None:
        self.labels: dict[str, str] = {}
        self.edges: list[tuple[str, str, str]] = []
        self.groups: list[tuple[str, list[str]]] = []
        self._open_groups: list[int] = []

    def node(self, node_id: str, label: str | None) -> None:
        if node_id not in self.labels:
            self.labels[node_id] = label or node_id
            for group in self._open_groups:
                self.groups[group][1].append(node_id)
        elif label:
            self.labels[node_id] = label

    def open_group(self, rest: str) -> None:
        rest = rest.strip()
        match = _NODE_ID.match(rest)
        title = rest
        if match and match.end() < len(rest) and rest[match.end():].lstrip()[:1] in "[(":
            title = rest[match.end():].strip().strip("[]()")
        self.groups.append((_clean_label(title), []))
        self._open_groups.append(len(self.groups) - 1)

    def close_group(self) -> None:
        if not self._open_groups:
            raise _Unreadable("end without subgraph")
        self._open_groups.pop()


def _read_node(text: str, position: int) -> tuple[str, str | None, int]:
    match = _NODE_ID.match(text, position)
    if not match:
        raise _Unreadable(f"no node at {position}")
    node_id, position = match.group(0), match.end()
    for opener, closers in _SHAPES:
        if not text.startswith(opener, position):
            continue
        start = position + len(opener)
        inner = start
        while inner < len(text) and text[inner] == " ":
            inner += 1
        if inner < len(text) and text[inner] == '"':
            quote_end = text.find('"', inner + 1)
            if quote_end < 0:
                raise _Unreadable("unclosed quote")
            after = quote_end + 1
            while after < len(text) and text[after] == " ":
                after += 1
            closer = next((c for c in closers if text.startswith(c, after)), None)
            if closer is None:
                raise _Unreadable("quoted label without closer")
            return node_id, _clean_label(text[inner:quote_end + 1]), after + len(closer)
        ends = [(text.find(c, start), c) for c in closers]
        ends = [(end, c) for end, c in ends if end >= 0]
        if not ends:
            raise _Unreadable("shape without closer")
        end, closer = min(ends)
        return node_id, _clean_label(text[start:end]), end + len(closer)
    return node_id, None, position


def _read_group(text: str, position: int, chart: _Flowchart) -> tuple[list[str], int]:
    ids = []
    while True:
        while position < len(text) and text[position].isspace():
            position += 1
        node_id, label, position = _read_node(text, position)
        chart.node(node_id, label)
        ids.append(node_id)
        more = _AMPERSAND.match(text, position)
        if not more:
            return ids, position
        position = more.end()


def _read_edge(text: str, position: int) -> tuple[str, int] | None:
    match = _TEXT_EDGE.match(text, position)
    if match:
        return _clean_label(match.group("text")), match.end()
    match = _ARROW.match(text, position)
    if not match:
        return None
    position = match.end()
    label = _PIPE_LABEL.match(text, position)
    if label:
        return _clean_label(label.group("label")), label.end()
    return "", position


def _statements(line: str) -> list[str]:
    """``line`` split at ``;`` outside quotes and brackets."""
    parts, depth, quoted, start = [], 0, False, 0
    for index, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        elif not quoted and char in "[({":
            depth += 1
        elif not quoted and char in "])}":
            depth -= 1
        elif not quoted and depth <= 0 and char == ";":
            parts.append(line[start:index])
            start = index + 1
    parts.append(line[start:])
    return [part.strip() for part in parts if part.strip()]


def _read_statement(text: str, chart: _Flowchart) -> None:
    sources, position = _read_group(text, 0, chart)
    while position < len(text):
        edge = _read_edge(text, position)
        if edge is None:
            if text[position:].strip():
                raise _Unreadable(f"unexpected text {text[position:]!r}")
            return
        label, position = edge
        targets, position = _read_group(text, position, chart)
        chart.edges.extend((source, target, label) for source in sources for target in targets)
        sources = targets


def _parse_flowchart(body: str) -> _Flowchart | None:
    lines = [line for line in body.splitlines() if line.strip()]
    if not lines or not _FLOW_HEADER.match(lines[0]):
        return None
    chart = _Flowchart()
    try:
        for line in lines[1:]:
            if _FLOW_SKIP.match(line):
                continue
            subgraph = _SUBGRAPH.match(line)
            if subgraph:
                chart.open_group(subgraph.group("rest"))
                continue
            if _END.match(line):
                chart.close_group()
                continue
            for statement in _statements(line):
                _read_statement(statement, chart)
    except _Unreadable:
        return None
    return chart if chart.labels else None


def _components(chart: _Flowchart) -> list[list[str]]:
    """Connected groups of nodes, each in step order.

    Step order follows the edges depth first, from the group's nodes without an incoming edge
    (in order of appearance), so a flow reads in the order it runs however its lines were
    written; a node only a cycle reaches comes in order of appearance.
    """
    parent = {node: node for node in chart.labels}

    def root(node: str) -> str:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    children: dict[str, list[str]] = {node: [] for node in chart.labels}
    entered: set[str] = set()
    for source, target, _ in chart.edges:
        parent[root(source)] = root(target)
        if target not in children[source]:
            children[source].append(target)
        if target != source:
            entered.add(target)
    groups: dict[str, list[str]] = {}
    for node in chart.labels:
        groups.setdefault(root(node), []).append(node)
    ordered = []
    for members in groups.values():
        order: list[str] = []
        seen: set[str] = set()
        for start in [node for node in members if node not in entered] + members:
            stack = [start]
            while stack:
                node = stack.pop()
                if node in seen:
                    continue
                seen.add(node)
                order.append(node)
                stack.extend(reversed(children[node]))
        ordered.append(order)
    return ordered


def _edge_text(name: dict[str, str], source: str, target: str, label: str) -> str:
    return f"{name[source]} — {label} → {name[target]}" if label else f"{name[source]} → {name[target]}"


def _render_flowchart(chart: _Flowchart) -> str:
    """Steps in order, each consecutive run on one line, then every other edge as a bullet.

    Each connected group is written in turn and numbered from 1, its other edges (branches and
    returns) right after its steps.
    """
    lines: list[str] = []
    used: set[int] = set()
    for component in _components(chart):
        name = {}
        for number, node in enumerate(component, start=1):
            label = chart.labels[node]
            # A label that already carries its own number ("1단계 ...", "2. ...") keeps it.
            name[node] = label if len(component) == 1 or re.match(r"\s*\d", label) else f"{number}. {label}"
        run = name[component[0]]
        for current, following in zip(component, component[1:], strict=False):
            edge = next((index for index, (source, target, _) in enumerate(chart.edges)
                         if index not in used and source == current and target == following), None)
            if edge is None:
                lines.append(run)
                run = name[following]
                continue
            used.add(edge)
            label = chart.edges[edge][2]
            run += f" — {label} → {name[following]}" if label else f" → {name[following]}"
        lines.append(run)
        lines.extend("- " + _edge_text(name, source, target, label)
                     for index, (source, target, label) in enumerate(chart.edges)
                     if index not in used and source in name)
        used.update(index for index, (source, _, _) in enumerate(chart.edges) if source in name)
    groups = [f"- {title}: {', '.join(chart.labels[node] for node in members)}"
              for title, members in chart.groups if title and members]
    return "\n".join(lines + groups)


# --- Any other diagram: the text without the syntax --------------------------------------------

_SYNTAX_ONLY_LINE = re.compile(
    r"\s*(?:%%|'|//|#(?!\s*\d)|@end\w*|@start\w*|skinparam\b|!theme\b|classDef\b|style\b|linkStyle\b"
    r"|direction\b|(?:node|edge|graph)\s*\[|rankdir\b|[{}]\s*;?\s*$|end\s*;?\s*$"
    r"|(?:strict\s+)?(?:(?:di)?graph|subgraph)\b[^{\n]*\{\s*$)",
    re.IGNORECASE)
_DIAGRAM_KEYWORD = re.compile(
    r"\s*(?:flowchart|graph|sequenceDiagram|classDiagram|stateDiagram(?:-v2)?|erDiagram|gantt|journey"
    r"|mindmap|timeline|gitGraph|quadrantChart|requirementDiagram|C4Context|block-beta|sankey-beta"
    r"|xychart-beta|(?:strict\s+)?(?:di)?graph|subgraph|participant|actor|state|title|section|pie)\b"
    r"(?:\s+(?:TB|TD|BT|RL|LR)\b)?\s*",
    re.IGNORECASE)
# An ASCII node id right before its shape: ``A["label"]`` keeps only ``label``.
_SHAPE_ID = re.compile(
    r"(?:(?<=^)|(?<=[\s>&|;]))[A-Za-z_][\w-]*(?=\s*(?:\(\(|\[(?!\s*\w+\s*=)|\(|\{|>(?!>)))")
# Graphviz attributes: a label keeps its text, any other attribute (shape=box) goes.
_LABEL_ATTRIBUTE = re.compile(r"\b(?:x|head|tail)?label\s*=\s*", re.IGNORECASE)
_OTHER_ATTRIBUTE = re.compile(r"\b\w+\s*=\s*(?:\"[^\"]*\"|[\w.#-]+)\s*,?")
_FALLBACK_ARROW = re.compile(r"\s*(?:<?[-=.~]*[-=~]>+|<[-=.~]+|-{2,}|={2,}|\.{2,}>?|~{3,})\s*")
_PIPE = re.compile(r"\|\s*\"?([^|\"]*)\"?\s*\|")
_BRACKETS = re.compile(r"[\[\](){}\"`;]")


def _plain_diagram_text(body: str) -> str:
    lines = []
    for line in body.splitlines():
        if not line.strip() or _SYNTAX_ONLY_LINE.match(line):
            continue
        while (keyword := _DIAGRAM_KEYWORD.match(line)) and keyword.end():
            line = line[keyword.end():]
        line = re.sub(r"<br\s*/?>", " ", line, flags=re.IGNORECASE)
        line = _SHAPE_ID.sub("", line)
        line = _LABEL_ATTRIBUTE.sub("", line)
        line = _OTHER_ATTRIBUTE.sub("", line)
        line = _PIPE.sub(r" \1 ", line)
        line = _FALLBACK_ARROW.sub(" → ", line)
        line = _BRACKETS.sub(" ", line)
        line = " ".join(line.split()).strip(" →:,")
        if re.search(r"[^\W_]", line):
            lines.append(f"- {line}")
    return "\n".join(lines)


def diagram_block_text(info: str, body: str) -> str:
    """The words of one diagram block: a Mermaid flowchart's steps, or any diagram's text."""
    chart = _parse_flowchart(body)
    return _render_flowchart(chart) if chart is not None else _plain_diagram_text(body)


def plain_diagram_blocks(content: str) -> str:
    """``content`` with every fenced diagram block rewritten as text; other text is untouched."""
    if "```" not in content and "~~~" not in content:
        return content

    def replace(match: re.Match[str]) -> str:
        if not _is_diagram(match.group("info"), match.group("body")):
            return match.group(0)
        text = diagram_block_text(match.group("info"), match.group("body"))
        if not text:
            return ""
        return text + ("\n" if match.group(0).endswith("\n") else "")

    return _FENCE.sub(replace, content)


def _has_code_fence(content: str) -> bool:
    return any(not _is_diagram(match.group("info"), match.group("body"))
               for match in _FENCE.finditer(content or ""))


def plain_outline_diagrams(outline: PresentationOutlineModel) -> PresentationOutlineModel:
    """The outline with its diagram blocks written as text; the same object when it has none."""
    changed: dict[int, str] = {}
    for index, slide in enumerate(outline.slides):
        content = plain_diagram_blocks(slide.content)
        if content != slide.content:
            # As the model's validator leaves a parsed page: no trailing whitespace.
            changed[index] = content.rstrip()
    code_pages = [index for index, slide in enumerate(outline.slides)
                  if _has_code_fence(changed.get(index, slide.content))]
    if code_pages:
        LOGGER.warning("outline advisory: %d of %d page(s) carry a fenced code block, kept as written (pages %s)",
                       len(code_pages), len(outline.slides), ", ".join(str(index + 1) for index in code_pages))
    if not changed:
        return outline
    LOGGER.info("outline: diagram blocks written as steps on %d page(s) (pages %s)",
                len(changed), ", ".join(str(index + 1) for index in changed))
    return outline.model_copy(update={"slides": [
        slide.model_copy(update={"content": changed[index]}) if index in changed else slide
        for index, slide in enumerate(outline.slides)]})
