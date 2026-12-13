"""Select complete Markdown sections from the frozen template instruction text."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from utils.hashing import sha256_prefixed


@dataclass(frozen=True, slots=True)
class DesignSelection:
    instructions: str
    input_digest: str
    reasons: tuple[str, ...]


# Recognize whole headings only. Free prose, captions, examples and unknown
# headings are common text. Bracketed selectors also support custom role names.
_LABELS = {
    "common": {"common": ("공통", "전체", "global")},
    "role": {
        "cover": ("표지",),
        "contents": ("목차", "toc"),
        "section": ("간지", "구분지", "섹션"),
        "content": ("본문", "body"),
        "closing": ("마무리", "맺음말"),
        "architecture": ("구성도", "아키텍처"),
        "timeline": ("타임라인", "일정"),
        "data": ("데이터",),
    },
    "flow": {
        "comparison": ("비교",),
        "ordered_sequence": ("순서", "절차", "프로세스", "process"),
        "data_relationships": ("데이터 관계",),
        "message_and_evidence": ("메시지와 근거",),
    },
    "density": {"dense": ("고밀도",), "balanced": ("중밀도",), "sparse": ("저밀도",)},
    "kind": {"table": ("표",), "chart": ("차트",), "image": ("이미지", "사진")},
}
_HEADINGS = {
    name: (field, value)
    for field, labels in _LABELS.items()
    for value, aliases in labels.items()
    for name in (value, value.replace("_", " "), *aliases)
}
_SELECTOR = re.compile(r"\[(role|flow|density|kind)\s*[:=]\s*([\w.-]+)\](?:\s+.*)?")
SELECTION_REVISION = "svg-design-selection/v1"
_VERSION_LINE = f"<!-- {SELECTION_REVISION} -->"
_ADAPTIVE_SELECTOR = re.compile(r"\[(frame|hierarchy|image_share)\s*[:=]\s*([\w.-]+)\](?:\s+.*)?")
_ADAPTIVE_ROLES = {
    "agenda": "contents", "차례": "contents", "table of contents": "contents",
    "summary": "summary", "요약": "summary", "핵심 요약": "summary", "executive summary": "summary",
    "요약 및 결론": "summary", "key takeaways": "summary",
    "ending": "closing", "감사합니다": "closing", "thank you": "closing",
    "appendix": "appendix", "appendices": "appendix", "부록": "appendix", "첨부 자료": "appendix",
}
_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*))?$")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")


def _canonical(field: str, value: str) -> str:
    key = value.strip().casefold()
    label = _HEADINGS.get(key)
    return label[1] if label and label[0] == field else key


def adaptive_enabled(snapshot: dict) -> bool:
    """Check only frozen input. Existing unversioned briefs retain their original selection."""
    revision = snapshot.get("design_skill_selection_revision")
    if revision is not None:
        if revision != SELECTION_REVISION:
            raise ValueError("svg_design_skill_selection_revision_unsupported")
        return True
    # Explicit opt-in for uploaded Markdown without a change to the registration API.
    # A page, correction, fenced example or extracted observation cannot opt in.
    brief = snapshot["template_design_instructions"]
    return brief["source"] == "user" and brief["text"].partition("\n")[0].rstrip() == _VERSION_LINE


def adaptive_role(value: str) -> str:
    key = value.strip().casefold()
    return _ADAPTIVE_ROLES.get(key, _canonical("role", key))


def _scope(title: str, *, adaptive: bool = False) -> tuple[str, str] | None:
    title = re.sub(r"\s+#+$", "", title.strip()).casefold()
    if adaptive and (match := _ADAPTIVE_SELECTOR.fullmatch(title)):
        return match.groups()
    if match := _SELECTOR.fullmatch(title):
        field, value = match.groups()
        if adaptive and field == "role":
            return field, adaptive_role(value)
        return field, _canonical(field, value)
    title = re.sub(r"^\d+[.)]\s+", "", title)
    for suffix in (" rules", " guidelines", "규칙", "지침"):
        if title.endswith(suffix):
            title = title.removesuffix(suffix).rstrip()
            break
    if adaptive and title in _ADAPTIVE_ROLES:
        return "role", _ADAPTIVE_ROLES[title]
    return _HEADINGS.get(title)


def _headings(lines: list[str]) -> Iterator[tuple[int, int, str]]:
    """Yield original line offsets and heading levels, skipping fenced examples."""
    fence = ""
    for offset, line in enumerate(lines):
        line = line.rstrip("\r\n")
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        elif heading := _HEADING.fullmatch(line):
            yield offset, len(heading[1]), heading[2] or ""


def _mapping(value: object) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _source_kinds(content: object, intent: Mapping) -> set[str]:
    # The author can supply the original serialized page or its unwrapped
    # projection. Read only structural fields, never keywords from page copy.
    kinds = _mapping(intent.get("source_evidence")).get("source_kinds")
    found = {k for k in kinds if isinstance(k, str)} if isinstance(kinds, (list, tuple)) else set()
    if isinstance(content, str) and content.lstrip().startswith("{"):
        try:
            content = json.loads(content)
        except (json.JSONDecodeError, RecursionError):
            return found
    source = _mapping(content)
    facts = source.get("source_facts")
    if isinstance(facts, (list, tuple)):
        for fact in facts:
            kind = _mapping(fact).get("kind")
            if isinstance(kind, str):
                found.add(kind)
    for kind in ("table", "chart", "image"):
        if isinstance(source.get(kind), (list, dict)) and source[kind]:
            found.add(kind)
    return found


def _page_signals(page: Mapping[str, Any]) -> dict[str, set[str]]:
    intent = _mapping(page.get("visual_intent"))
    signals: dict[str, set[str]] = {}
    for field, value in (
        ("role", page.get("role") or intent.get("page_role")),
        ("flow", _mapping(intent.get("reading_flow")).get("intent")),
        ("density", _mapping(intent.get("density")).get("level")),
    ):
        if isinstance(value, str) and value.strip():
            signals[field] = {_canonical(field, value)}

    kinds = _source_kinds(page.get("source_content"), intent)
    if kinds:
        signals["kind"] = kinds
    # The image offer alone cannot establish the absence of a table or chart.
    if page.get("source_images") is not None:
        signals["image"] = {"image"} if page["source_images"] or "image" in kinds else set()
    return signals


def select_design_instructions(*, design_instructions: str, page: Mapping[str, Any],
                               adaptive_signals: dict[str, set[str]] | None = None) -> DesignSelection:
    """Keep common text and matching whole sections in their original order.

    A scope is a named Markdown heading or an explicit heading such as
    "## [role=cover] Title". It owns its subheadings through the next peer
    or ancestor. Missing evidence never justifies dropping a section. The
    digest covers the full original text, including excluded sections.
    """
    if not isinstance(design_instructions, str) or not isinstance(page, Mapping):
        raise TypeError("Expected design instruction text and a page mapping")

    digest = sha256_prefixed(design_instructions.encode("utf-8"))
    if "#" not in design_instructions and adaptive_signals is None:
        return DesignSelection(design_instructions, digest, ("verbatim",))

    signals = adaptive_signals
    lines = design_instructions.splitlines(keepends=True)
    reasons = []
    parts = []
    start = int(adaptive_signals is not None and bool(lines) and lines[0].rstrip() == _VERSION_LINE)
    scope_level = None
    parents = []
    keep = True
    for offset, level, title in _headings(lines):
        if adaptive_signals is None and scope_level is not None and level > scope_level:
            continue
        if keep:
            parts.extend(lines[start:offset])
        start = offset
        scope = _scope(title, adaptive=adaptive_signals is not None)
        # Only versioned briefs can refine a role with nested content selectors.
        # An excluded parent must never leak a matching child back into the prompt.
        while parents and parents[-1][0] >= level:
            parents.pop()
        keep = not parents or parents[-1][1]
        scope_level = level if scope else None
        if not scope:
            continue

        field, value = scope
        if signals is None:
            signals = _page_signals(page)
        evidence = signals.get(field)
        if field == "kind" and value == "image":
            evidence = signals.get("image", evidence)
        if not keep:
            decision = "excluded"
        elif field == "common":
            decision = "verbatim"
        elif evidence is None:
            decision = "unknown-kept"
        else:
            keep = value in evidence
            decision = "matched" if keep else "excluded"
        reasons.append(f"line:{offset + 1}:{field}:{decision}")
        if adaptive_signals is not None:
            parents.append((level, keep))

    if keep:
        parts.extend(lines[start:])
    return DesignSelection("".join(parts), digest, tuple(reasons) or ("verbatim",))
