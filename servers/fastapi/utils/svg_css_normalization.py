"""Lossless lowering of a bounded static author CSS subset to SVG attributes.

This is not admission: unhandled input is returned unchanged for the shared
validator to reject. IDs, author declarations and resource attributes stay intact.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import tinycss2


_SELECTOR = re.compile(r"(?:[.#][A-Za-z_][A-Za-z0-9_-]*|[A-Za-z][A-Za-z0-9]*)\Z")
_LENGTHS = {"font-size", "stroke-width", "letter-spacing"}
_NUMBERS = _LENGTHS | {"opacity", "fill-opacity", "stroke-opacity"}
_ENUMS = {
    "text-anchor": {"start", "middle", "end"},
    "stroke-linecap": {"butt", "round"},
    "stroke-linejoin": {"miter", "round"},
    "font-weight": {"normal", "bold", *map(str, range(100, 1000, 100))},
}
_GLOBALS = {"inherit", "initial", "unset", "revert", "revert-layer"}


def _declarations(content):
    result = []
    items = tinycss2.parse_declaration_list(content, skip_comments=True, skip_whitespace=True)
    if len(items) > 64:
        raise ValueError
    for item in items:
        if item.type != "declaration":
            raise ValueError
        prop = item.lower_name
        tokens = [t for t in item.value if t.type not in {"whitespace", "comment"}]
        value = tinycss2.serialize(item.value).strip()
        if not tokens or any(t.type in {"error", "url", "function"} for t in tokens):
            raise ValueError
        if prop in {"fill", "stroke"}:
            if not re.fullmatch(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?|none|black|white", value):
                raise ValueError
        elif prop in _NUMBERS:
            if len(tokens) != 1:
                raise ValueError
            token = tokens[0]
            if token.type == "dimension" and prop in _LENGTHS and token.lower_unit == "px":
                value = token.representation
            elif token.type == "number" and (prop not in {"font-size", "letter-spacing"} or token.value == 0):
                value = token.representation
            else:
                raise ValueError
        elif prop in _ENUMS:
            if value not in _ENUMS[prop]:
                raise ValueError
        elif prop == "font-family":
            # Keep the CSS family spelling, quoting and fallback order. Escapes
            # outside the existing font contract will still fail validation.
            groups = [[]]
            for token in tokens:
                if token.type == "literal" and token.value == ",":
                    groups.append([])
                elif token.type in {"ident", "string"} and token.value.lower() not in _GLOBALS:
                    groups[-1].append(token)
                else:
                    raise ValueError
            if any(not group or (any(t.type == "string" for t in group) and len(group) != 1)
                   for group in groups):
                raise ValueError
        else:
            raise ValueError
        result.append((prop, value, item.important))
    return result


def normalize_svg_styles(svg: str, *, namespace: str, allowed_elements: set[str],
                         author_text_paint=None) -> str:
    """Lower simple element/.class/#id lists and inline presentation declarations.

    CSS importance, inline specificity, selector specificity and source order
    win over presentation attributes. No at-rules, combinators, geometry CSS,
    relative units or unsupported effects are guessed or discarded.
    """
    if (len(svg.encode("utf-8")) > 2 * 1024 * 1024 or re.search(r"<!|<\?", svg)
            or not re.search(r"(?:\bstyle\s*=|<(?:\w+:)?style\b)", svg)):
        return svg
    try:
        root = ET.fromstring(svg)
        prefix = "{" + namespace + "}"
        if root.tag != prefix + "svg":
            return svg
        nodes, parents, stack = [], {}, [(root, 0)]
        allowed_tags = {prefix + name for name in allowed_elements | {"defs", "style"}}
        while stack:
            node, depth = stack.pop()
            if depth > 32 or len(nodes) >= 4096:
                return svg
            if node.tag not in allowed_tags:
                return svg
            nodes.append(node)
            for child in reversed(list(node)):
                parents[child] = node
                stack.append((child, depth + 1))
        sheets = [node for node in nodes if node.tag == prefix + "style"]
        rules = []
        for sheet in sheets:
            if (list(sheet) or set(sheet.attrib) - {"type"}
                    or sheet.get("type", "text/css") != "text/css"
                    or parents.get(sheet) is None
                    or parents[sheet].tag not in {prefix + "svg", prefix + "defs"}):
                return svg
            for rule in tinycss2.parse_stylesheet(sheet.text or "", skip_comments=True, skip_whitespace=True):
                if rule.type != "qualified-rule":
                    return svg
                selectors = [s.strip() for s in tinycss2.serialize(rule.prelude).split(",")]
                if not all(_SELECTOR.fullmatch(s) for s in selectors):
                    return svg
                declarations = _declarations(rule.content)
                rules.extend((selector, declarations) for selector in selectors)
                if len(rules) > 256:
                    return svg
        explicit_fills = {}
        for node in nodes:
            if node in sheets or node.tag == prefix + "defs":
                if "style" in node.attrib or "class" in node.attrib:
                    return svg
                continue
            winners = {}

            def apply(declarations, specificity, order):
                for position, (prop, value, important) in enumerate(declarations):
                    priority = (important, specificity, order, position)
                    if prop not in winners or priority >= winners[prop][0]:
                        winners[prop] = (priority, value)

            for order, (selector, declarations) in enumerate(rules):
                matches = (selector[1:] in node.get("class", "").split() if selector.startswith(".")
                           else node.get("id") == selector[1:] if selector.startswith("#")
                           else node.tag == prefix + selector)
                if matches:
                    apply(declarations, 2 if selector.startswith("#") else 1 if selector.startswith(".") else 0, order)
            if "style" in node.attrib:
                apply(_declarations(node.get("style")), 3, len(rules))
            # Only an ordinary global text rule can be an accidental default.
            # Keep the cascade intact; the author may inspect these conflicts
            # once all backing shapes have their effective CSS paint.
            if (author_text_paint is not None and node.tag == prefix + "text" and not len(node)
                    and node.get("fill") and "class" not in node.attrib and "style" not in node.attrib
                    and "fill" in winners and node.get("fill") != winners["fill"][1]
                    and all(not important and specificity == 0
                            for (important, specificity, _, _), _ in winners.values())):
                explicit_fills[node] = node.get("fill")
            for prop, (_, value) in winners.items():
                node.set(prop, value)
            node.attrib.pop("style", None)
            node.attrib.pop("class", None)
        for sheet in sheets:
            parent = parents[sheet]
            index = list(parent).index(sheet)
            if sheet.tail:
                if index:
                    sibling = parent[index - 1]
                    sibling.tail = (sibling.tail or "") + sheet.tail
                else:
                    parent.text = (parent.text or "") + sheet.tail
            parent.remove(sheet)
        if explicit_fills:
            author_text_paint(root, explicit_fills)
        return ET.tostring(root, encoding="unicode")
    except (ET.ParseError, ValueError):
        return svg
