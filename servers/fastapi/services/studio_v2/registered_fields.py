"""Shared source occurrences for the registered frame and its body layout."""
from __future__ import annotations

import re

from .composite_layout import infer_heading
from .composite_objects import _plain
from .composition import Composition, _bands


_NUMBER = re.compile(r"\d+(?:\.\d+)*[.)]?")
_PREFIX = re.compile(r"(\d+(?:\.\d+)*)([.)]?)\s+(.+)", re.DOTALL)


def split_number(value: str) -> tuple[str, str]:
    """Preserve source punctuation and leading zeroes in a separate number slot."""
    match = _PREFIX.fullmatch(value)
    return (match[1] + match[2], match[3]) if match else ("", value)


def _title_row(rows: list[list[dict]]) -> list[dict]:
    # A short ordinal and its neighbouring label form one heading, even if a
    # chapter above has larger type or a more detailed path below spans the page.
    numbered = []
    explicit = []
    for row in rows:
        if len(row) == 2:
            left, right = row
            gap = right["x"] - left["x"] - left["w"]
            if (_NUMBER.fullmatch(_plain(left["text"])) and _plain(right["text"])
                    and not _NUMBER.fullmatch(_plain(right["text"]))
                    and -left["h"] * .25 <= gap <= max(left["h"], right["h"])):
                numbered.append(row)
        if any(item.get("role") == "title" for item in row):
            explicit.append(row)

    if explicit:
        if len(explicit) != 1:
            raise ValueError("studio_frame_title_ambiguous")
        row = explicit[0]
        return row if row in numbered else [item for item in row if item.get("role") == "title"]
    if len(numbered) == 1:
        return numbered[0]
    if numbered:
        raise ValueError("studio_frame_title_ambiguous")

    # Inline parent numbers can give the same evidence as a separate ordinal.
    prefixes = [(row, _PREFIX.match(_plain(row[0]["text"]))) for row in rows if len(row) == 1]
    parents = [row for row, match in prefixes if match and any(
        child and child.group(1).startswith(match.group(1) + ".") for _, child in prefixes
    )]
    if len(parents) == 1:
        return parents[0]

    # For an ordinary unnumbered heading prefer unambiguous typography. Do
    # not promote the longest line (often a path) or break a tie by paint order.
    if any(len(row) != 1 for row in rows):
        raise ValueError("studio_frame_title_ambiguous")
    candidates = [row for row in rows if not _NUMBER.fullmatch(_plain(row[0]["text"]))]
    if len(candidates) == 1:
        return candidates[0]
    if candidates and all(row[0].get("font_px") for row in candidates):
        def prominence(row):
            return round(row[0]["font_px"], 1), bool(row[0].get("bold"))

        ranked = sorted(candidates, key=prominence, reverse=True)
        if prominence(ranked[0]) > prominence(ranked[1]):
            return ranked[0]
    raise ValueError("studio_frame_title_ambiguous")


def fields(page: Composition) -> dict[str, tuple[dict, ...]]:
    """Partition original shapes after infer_heading, never by matching text."""
    result = {}
    if page.heading:
        rows = _bands(page.heading, page.height * .008)
        title = _title_row(rows)
        result["title"] = tuple(title)
        identities = {item["id"] for item in title}
        result["subtitle"] = tuple(item for row in rows for item in row if item["id"] not in identities)
    if page.lead:
        result["lead"] = (page.lead,)
    notes = [s for s in page.elements if s["kind"] == "text"
             and s.get("role") != "footer" and (s.get("role") == "takeaway"
             or (s["y"] > page.height * .86 and s["w"] > page.width * .6))]
    if len(notes) == 1:
        result["takeaway"] = tuple(notes)
    return result


def field_text(items: tuple[dict, ...], separator: str = "   ") -> str:
    return separator.join(_plain(item["text"]) for item in items)


def source_fields(page: Composition) -> dict[str, str]:
    """Expose exactly the same occurrences as the body suppression contract."""
    return {key: field_text(items, " " if key == "title" else "   ")
            for key, items in fields(infer_heading(page)).items() if items}
