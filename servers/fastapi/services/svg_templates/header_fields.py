"""Deterministic values for reviewed template header fields; no design generation."""
from __future__ import annotations

import re

from utils.hashing import canonical_json_digest


GOVERNING_SOURCE_V1 = "governing-lead/v1"
GOVERNING_SOURCE_V2 = "governing-lead/v2"


def governing_source(content: str, *, revision: str = GOVERNING_SOURCE_V1) -> tuple[str, dict]:
    if revision == GOVERNING_SOURCE_V1:
        return _governing_source_v1(content)
    if revision == GOVERNING_SOURCE_V2:
        return _governing_source_v2(content)
    raise ValueError("svg_template_governing_revision_invalid")


def _governing_source_v1(content: str) -> tuple[str, dict]:
    """Copy a single plain lead between the explicit page title and first section."""
    proof = {"revision": "governing-lead/v1", "status": "absent", "reason": "missing_title",
             "content_digest": canonical_json_digest({"content": content}), "source_span": None}
    lines = content.splitlines(keepends=True)
    titles = [index for index, line in enumerate(lines) if re.match(r"^ {0,3}##[ \t]+\S", line)]
    if len(titles) != 1:
        proof["reason"] = "ambiguous_title" if titles else "missing_title"
        return "", proof
    title = titles[0]
    if any(line.strip() for line in lines[:title]):
        proof["reason"] = "ambiguous_title"
        return "", proof
    boundary = next((index for index in range(title + 1, len(lines))
                     if re.match(r"^ {0,3}###[ \t]+\S", lines[index])), None)
    if boundary is None:
        proof["reason"] = "missing_section_boundary"
        return "", proof
    lead = [index for index in range(title + 1, boundary) if lines[index].strip()]
    if len(lead) != 1:
        proof["reason"] = "multiple_lead_lines" if lead else "missing_lead"
        return "", proof
    index = lead[0]
    line = lines[index].rstrip("\r\n")
    value = line.strip()
    if (re.match(r"^(?: {4}|\t)", line)
            or re.match(r"^(?:#{1,6}(?:\s|$)|[-+*]\s|\d+[.)]\s|>|```|~~~|!\[|\|)", value)
            or re.search(r"[`|*_\[\]<>\\]|~~|&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);", value)):
        proof["reason"] = "not_plain_paragraph"
        return "", proof
    if len(value) > 500:
        raise ValueError("svg_template_governing_overflow")
    start = sum(map(len, lines[:index])) + len(line) - len(line.lstrip())
    proof.update(status="bound", reason="exact_plain_lead", source_span={"start": start, "end": start + len(value)},
                 value_digest=canonical_json_digest({"value": value}))
    return value, proof


def _governing_source_v2(content: str) -> tuple[str, dict]:
    """Copy only the first plain lead under a unique H1 or H2 page title."""
    proof = {"revision": GOVERNING_SOURCE_V2, "status": "absent", "reason": "missing_title",
             "content_digest": canonical_json_digest({"content": content}), "source_span": None}
    lines = content.splitlines(keepends=True)
    headings = [(index, len(match.group(1))) for index, line in enumerate(lines)
                if (match := re.match(r"^ {0,3}(#{1,6})[ \t]+\S", line))]
    if not headings or headings[0][1] not in {1, 2}:
        return "", proof
    title, level = headings[0]
    if any(line.strip() for line in lines[:title]) or sum(depth <= level for _, depth in headings) != 1:
        proof["reason"] = "ambiguous_title"
        return "", proof

    def body_start(index):
        line = lines[index].rstrip("\r\n")
        if re.match(r"^(?: {4}|\t)", line):
            return False  # Indented code remains an ambiguous, non-plain source.
        value = line.strip()
        if (re.fullmatch(r"(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}", value)
                or re.fullmatch(r"(?:[-+*]|[0-9]{1,9}[.)])[ \t]*", value)):
            return True
        if re.match(r"^(?:#{1,6}[ \t]+\S|[-+*]\s|\d+[.)]\s|\|)", value):
            return True
        return ("|" in value and index + 1 < len(lines) and re.fullmatch(
            r"\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?", lines[index + 1].strip()) is not None)

    lead = []
    for index in range(title + 1, len(lines)):
        if not lines[index].strip():
            continue
        if body_start(index):
            break
        lead.append(index)
    if len(lead) != 1:
        proof["reason"] = "multiple_lead_lines" if lead else "missing_lead"
        return "", proof
    index = lead[0]
    line = lines[index].rstrip("\r\n")
    value = line.strip()
    if (re.match(r"^(?: {4}|\t)", line)
            or re.match(r"^(?:#{1,6}(?:\s|$)|[-+*]\s|\d+[.)]\s|>|```|~~~|!\[|\|)", value)
            or re.search(r"[`|*_\[\]<>\\]|~~|&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);", value)):
        proof["reason"] = "not_plain_paragraph"
        return "", proof
    if len(value) > 500:
        raise ValueError("svg_template_governing_overflow")
    start = sum(map(len, lines[:index])) + len(line) - len(line.lstrip())
    proof.update(status="bound", reason="exact_plain_lead", source_span={"start": start, "end": start + len(value)},
                 value_digest=canonical_json_digest({"value": value}))
    return value, proof


def field_dependencies(field) -> set[str]:
    from string import Formatter
    if field.key == "fixed":
        return set()
    run_templates = getattr(field, "run_templates", None)
    patterns = run_templates if run_templates is not None else (field.text_template or "{" + field.key + "}",)
    return {name for pattern in patterns for _, name, _, _ in Formatter().parse(pattern)
            if name is not None}


def uses_chapters(frame) -> bool:
    chapter_fields = {"chapter_number", "chapter_title", "breadcrumb", "breadcrumb_number"}
    for element in frame.elements:
        field = element.header_field
        if field is not None and field_dependencies(field) & chapter_fields:
            return True
    return False



def requires_chapter_plan(frame) -> bool:
    """Only mandatory chapter slots require creating an outline chapter plan.

    Reviewed optional paths use supplied chapters, or stay hidden when absent.
    Unreviewed chapter tabs and paths retain their legacy planning contract.
    """
    chapter_fields = {"chapter_number", "chapter_title", "breadcrumb", "breadcrumb_number"}
    for element in frame.elements:
        field = element.header_field
        if field is None:
            if element.dynamic_key in chapter_fields:
                return True
        elif not field.hide_when_missing and field_dependencies(field) & chapter_fields:
            return True
    return False

def reviewed_chapter_values(frame, chapter: dict | None, *, cover: bool = False) -> dict[str, str]:
    """Reviewed slots can hide missing values; legacy chapter tabs stay strict."""
    from services.svg_templates.chapters import chapter_values

    fields = {"chapter_number", "chapter_title"} & set(frame.dynamic_fields)
    if not fields:
        return {}
    reviewed = {element.dynamic_key for element in getattr(frame, "elements", ())
                if element.header_field is not None}
    legacy = {element.dynamic_key for element in getattr(frame, "elements", ())
              if element.header_field is None}
    if not fields <= reviewed or fields & legacy:
        return chapter_values(frame, chapter, cover=cover)
    chapter = chapter if isinstance(chapter, dict) else {}
    return {key: str(chapter.get(key.removeprefix("chapter_")) or "") for key in fields}


def explicit_requirement_ids(content: str) -> list[str]:
    """Copy literal codes only from explicitly labelled requirement fields.

    Unlabelled standards, product codes and prose are not RFP identity evidence.
    A mixed or ambiguous field is omitted rather than guessed.
    """
    label = re.compile(
        r"^\s*(?:[-*+]\s*)?(?:\*\*)?(?:RFP(?:\s*(?:IDs?|번호))?|"
        r"Requirements?\s*IDs?|요구사항\s*(?:ID|번호|식별자))(?:\*\*)?\s*[:：=]\s*(.*?)\s*$",
        re.IGNORECASE,
    )
    code = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?")
    result = []
    for line in (content or "").splitlines():
        field = label.match(line)
        if field is None:
            continue
        value = field.group(1)
        tokens = code.findall(value)
        remainder = code.sub("", value)
        if (not tokens or any(not any(char.isdigit() for char in token) for token in tokens)
                or re.sub(r"[\s,;/|·&`*\[\](){}.+-]", "", remainder)):
            continue
        result.extend(tokens)
    return list(dict.fromkeys(result))


def bind_header_fields(frame, *, content: str, title: str, chapter: dict | None,
                       explicit_requirements: bool = False, governing: str | None = None) -> dict[str, str]:
    from services.svg_templates.chapters import chapter_ordinal, header_values

    if not any(element.header_field is not None for element in frame.elements):
        return {}
    chapter = chapter if isinstance(chapter, dict) else {}
    number = str(chapter.get("number") or "")
    values = {"title": title, "chapter_number": number,
              "chapter_title": str(chapter.get("title") or ""),
              "breadcrumb_number": str(chapter_ordinal(number) or "")}
    values.update(header_values(frame, title, chapter, all_fields=True))
    required = set(frame.dynamic_fields)
    for element in frame.elements:
        if element.header_field is not None:
            required.update(field_dependencies(element.header_field))
    if "requirement_id" in required:
        # Copy identifiers present in this page's source only. A missing ID
        # leaves the optional slot empty; never borrow one from the template.
        ids = (explicit_requirement_ids(content) if explicit_requirements else re.findall(
            r"(?<![A-Za-z0-9-])[A-Z]{2,10}-\d{2,6}(?:-[A-Z0-9]{1,8})?(?![A-Za-z0-9-])", content or ""))
        values["requirement_id"] = ", ".join(dict.fromkeys(ids))
    if any(element.header_field is not None and element.header_field.key == "governing" for element in frame.elements):
        values["governing"] = governing_source(content)[0] if governing is None else governing
    return values
