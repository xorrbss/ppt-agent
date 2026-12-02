"""Deterministic values for reviewed template header fields; no design generation."""
from __future__ import annotations

import re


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
                       explicit_requirements: bool = False) -> dict[str, str]:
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
    return values
