"""Bounded, source-backed deck context; never a replacement for page facts."""
from __future__ import annotations

from collections.abc import Mapping
import json
import math
import re

from services.source_content.template_titles import source_template_page_evidence


_MAX_BYTES = 24_000
_MAX_TEXT = 400
_MAX_PAGES = 128
_MAX_LABELS = 64
_CHAPTER_LABEL = re.compile(
    r"(?:(?:PART|CHAPTER)\s+)?([ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]+|[IVX]+|\d+)[.)]\s*.+",
    re.IGNORECASE,
)


def _field(value, camel, snake=None, default=None):
    if isinstance(value, Mapping):
        return value.get(camel, value.get(snake or camel, default))
    return getattr(value, snake or camel, default)


def _units(manifest):
    """Read just the evidence classifier's inputs, without dumping the manifest."""
    units = []
    unit_ids, indexes, block_ids = set(), set(), set()
    for unit in _field(manifest, "units", default=()):
        unit_id = _field(unit, "sourceUnitId", "source_unit_id")
        index = _field(unit, "sourceIndex", "source_index")
        if (not isinstance(unit_id, str) or not unit_id or unit_id in unit_ids
                or type(index) is not int or index < 0 or index in indexes):
            raise ValueError("author_document_context_source_ambiguous")
        unit_ids.add(unit_id)
        indexes.add(index)
        blocks = []
        for block in _field(unit, "blocks", default=()):
            block_id = _field(block, "sourceBlockId", "source_block_id")
            payload = _field(block, "payload")
            if (not isinstance(block_id, str) or not block_id or block_id in block_ids
                    or not isinstance(payload, Mapping)):
                raise ValueError("author_document_context_source_ambiguous")
            block_ids.add(block_id)
            blocks.append({"sourceBlockId": block_id, "kind": _field(block, "kind"),
                           "semanticRole": _field(block, "semanticRole", "semantic_role"),
                           "order": _field(block, "order", default=0), "payload": payload})
        blocks.sort(key=lambda block: (block["order"], block["sourceBlockId"]))
        units.append({"source_unit_id": unit_id, "source_index": index, "blocks": blocks})
    return sorted(units, key=lambda unit: unit["source_index"])


def _pages(units, manifest, snapshot, digest):
    frozen = _field(snapshot, "source_template_page_evidence")
    if frozen is None:
        size = _field(manifest, "slideSize", "slide_size")
        return source_template_page_evidence(units, page_height=_field(size, "cy"))
    from utils.hashing import canonical_json_digest

    if (not isinstance(frozen, Mapping)
            or frozen.get("schema_version") != "source-template-page-evidence/v1"
            or frozen.get("manifest_digest") != digest
            or frozen.get("digest") != canonical_json_digest(
                {key: value for key, value in frozen.items() if key != "digest"})
            or not isinstance(frozen.get("pages"), (list, tuple))
            or len(frozen["pages"]) != len(units)):
        raise ValueError("author_document_context_evidence_mismatch")
    for unit, page in zip(units, frozen["pages"]):
        if (not isinstance(page, Mapping)
                or page.get("source_unit_id") != unit["source_unit_id"]
                or page.get("source_index") != unit["source_index"]
                or page.get("role") not in {None, "cover", "contents", "section"}
                or not isinstance(page.get("source_fields"), Mapping)):
            raise ValueError("author_document_context_evidence_mismatch")
        blocks = {block["sourceBlockId"]: block for block in unit["blocks"]}
        for source in page["source_fields"].values():
            ids = source.get("source_block_ids") if isinstance(source, Mapping) else None
            block = blocks.get(ids[0]) if isinstance(ids, (list, tuple)) and len(ids) == 1 and isinstance(ids[0], str) else None
            if (block is None or block["kind"] != "text"
                    or not isinstance(source.get("text"), str)
                    or source["text"] != block["payload"].get("text")):
                raise ValueError("author_document_context_evidence_mismatch")
    return frozen["pages"]


def _witness(unit, source):
    if not source:
        return None
    return {"text": source["text"], "source_unit_id": unit["source_unit_id"],
            "source_index": unit["source_index"],
            "source_block_ids": list(source["source_block_ids"])}


def _source_navigation(units, pages, manifest):
    """Project corroborated navigation without changing frozen page roles."""
    from services.svg_templates.chapters import chapter_ordinal

    height = _field(_field(manifest, "slideSize", "slide_size"), "cy")
    if not isinstance(height, (int, float)) or not math.isfinite(height) or height <= 0:
        return None
    normalize = lambda text: re.sub(r"\s+", "", text)
    titles = {}
    for unit, page in zip(units, pages):
        source = (page.get("source_fields") or {}).get("title")
        if source:
            titles.setdefault(normalize(source["text"]), []).append(_witness(unit, source))

    candidates = []
    for unit, page in zip(units, pages):
        if page.get("role") is not None:
            continue
        labels = []
        for block in unit["blocks"]:
            payload = block["payload"]
            text, size, box = payload.get("text"), payload.get("dominantSizePt"), payload.get("geometry")
            if block["kind"] != "text" or not isinstance(text, str):
                continue
            match = _CHAPTER_LABEL.fullmatch(text.strip())
            ordinal = chapter_ordinal(match[1]) if match else None
            if (ordinal is not None and ordinal > 0 and "\n" not in text.strip() and "\r" not in text.strip()
                    and isinstance(size, (int, float)) and math.isfinite(size) and size > 0):
                labels.append((block, ordinal, size, box))
        if not labels:
            continue
        largest = max(label[2] for label in labels)
        labels = [label for label in labels if label[2] >= largest * .9]
        ordinals = [label[1] for label in labels]
        texts = [normalize(label[0]["payload"]["text"]) for label in labels]
        if (len(labels) < 3 or len(set(ordinals)) != len(labels) or ordinals != sorted(ordinals)
                or len(set(texts)) != len(labels)
                or any(not isinstance(box, Mapping)
                       or not all(isinstance(box.get(key), (int, float)) and math.isfinite(box[key])
                                  for key in ("x", "y", "cx", "cy"))
                       or box["cx"] <= 0 or box["cy"] <= 0 for _, _, _, box in labels)):
            continue
        boxes = [label[3] for label in labels]
        if (max(box["x"] for box in boxes) - min(box["x"] for box in boxes) >= height * .02
                or any(after["y"] < before["y"] + before["cy"] * .5
                       for before, after in zip(boxes, boxes[1:]))):
            continue
        entries, matched_pages, matched_entries = [], set(), 0
        for (block, _, _, _), text in zip(labels, texts):
            entry = _witness(unit, {"text": block["payload"]["text"],
                                   "source_block_ids": [block["sourceBlockId"]]})
            matches = [title for title in titles.get(text, ())
                       if title["source_unit_id"] != unit["source_unit_id"]]
            if matches:
                entry["matched_title_witnesses"] = matches
                matched_entries += 1
                matched_pages.update(title["source_unit_id"] for title in matches)
            entries.append(entry)
        if matched_entries >= 2 and len(matched_pages) >= 2:
            candidates.append((entries, {"orientation_only": True,
                "source_unit_id": unit["source_unit_id"], "source_entry_count": len(entries),
                "source_matched_entry_count": matched_entries,
                "source_matched_title_page_count": len(matched_pages)}))
    return candidates[0] if len(candidates) == 1 else None


def build_author_document_context(manifest, *, style_snapshot=None) -> dict:
    """Return complete source labels within a 24 KB UTF-8 JSON budget.

    Accepts the admitted manifest model or its camel/snake-case mapping. Frozen
    page evidence is checked against the manifest and exact text blocks; absent
    evidence uses the existing conservative classifier. Only titles, numbered
    contents entries and evidenced chapter labels enter the deck summary.
    When no contents role exists, dominant ordered aligned source labels may
    supply orientation only, with at least two independent page-title matches.
    Match coverage never asserts that unmatched entries have populated sections
    or authorizes changing page-local facts, retention or frame bindings.
    Customer names require explicit source semantics, never keyword guesses.

    Lists retain source order, up to 128 catalog pages and 64 labels per list.
    Labels over 400 characters and items beyond the budget are omitted whole
    and counted. Counts concern this optional context projection only: callers
    must still pass all local page facts and preservation obligations unchanged.
    """
    digest = _field(manifest, "manifestDigest", "manifest_digest")
    if not isinstance(digest, str) or not digest or len(digest) > 128:
        raise ValueError("author_document_context_manifest_invalid")
    units = _units(manifest)
    pages = _pages(units, manifest, style_snapshot, digest)
    result = {"version": "author-document-context/v1", "source_manifest_digest": digest,
              "page_count": len(units), "table_of_contents": [], "chapters": [], "page_catalog": [],
              "omitted": {key: 0 for key in ("document_title", "customer", "table_of_contents",
                                             "chapters", "page_catalog", "page_titles")}}

    def fits():
        # Reserve space for omission counters growing after the last addition.
        return len(json.dumps(result, ensure_ascii=False).encode("utf-8")) <= _MAX_BYTES - 256

    def add(key, item, limit=None):
        if (len(item.get("text", "")) > _MAX_TEXT
                or (limit is not None and len(result[key]) >= limit)):
            result["omitted"][key] += 1
            return
        if limit is None:
            result[key] = item
        else:
            result[key].append(item)
        if not fits():
            if limit is None:
                del result[key]
            else:
                result[key].pop()
            result["omitted"][key] += 1

    cover_titles, customers = [], []
    for unit, page in zip(units, pages):
        fields = page.get("source_fields") or {}
        if page.get("role") == "cover" and fields.get("title"):
            cover_titles.append(_witness(unit, fields["title"]))
        for block in unit["blocks"]:
            text = block["payload"].get("text")
            if (block["kind"] == "text" and block["semanticRole"] in {"customer", "client"}
                    and isinstance(text, str) and text.strip()):
                customers.append(_witness(unit, {"text": text,
                                               "source_block_ids": [block["sourceBlockId"]]}))
    if len(cover_titles) == 1:
        add("document_title", cover_titles[0])
    else:
        title = _field(manifest, "documentTitle", "document_title")
        if isinstance(title, str) and title.strip():
            add("document_title", {"text": title, "source_field": "documentTitle"})
    if len(customers) == 1:
        add("customer", customers[0])

    chapter_texts = set()
    # Give whole-deck navigation priority over the lower-priority page catalog.
    for unit, page in zip(units, pages):
        fields = page.get("source_fields") or {}
        if page.get("role") == "contents":
            from services.svg_templates.chapters import chapter_ordinal

            excluded = {source_id for key in ("title", "page_number")
                        for source_id in fields.get(key, {}).get("source_block_ids", ())}
            for block in unit["blocks"]:
                text = block["payload"].get("text")
                if block["kind"] != "text" or not isinstance(text, str) or block["sourceBlockId"] in excluded:
                    continue
                match = _CHAPTER_LABEL.fullmatch(text.strip())
                if ((match and chapter_ordinal(match[1]) is not None)
                        or (block["semanticRole"] in {"heading", "section"} and text.strip())):
                    add("table_of_contents", _witness(unit, {"text": text,
                        "source_block_ids": [block["sourceBlockId"]]}), _MAX_LABELS)
        source = fields.get("title") if page.get("role") == "section" else fields.get("section_label")
        if source and source["text"] not in chapter_texts:
            chapter_texts.add(source["text"])
            add("chapters", _witness(unit, source), _MAX_LABELS)

    if not any(page.get("role") == "contents" for page in pages):
        navigation = _source_navigation(units, pages, manifest)
        if navigation:
            entries, evidence = navigation
            result["navigation_evidence"] = evidence
            for entry in entries:
                add("table_of_contents", entry, _MAX_LABELS)

    for unit, page in zip(units, pages):
        item = {"source_unit_id": unit["source_unit_id"], "source_index": unit["source_index"]}
        if page.get("role") is not None:
            item["role"] = page["role"]
        source = (page.get("source_fields") or {}).get("title")
        if source:
            title = {"text": source["text"], "source_block_ids": list(source["source_block_ids"])}
            if len(source["text"]) <= _MAX_TEXT:
                item["title"] = title
            else:
                result["omitted"]["page_titles"] += 1
        add("page_catalog", item, _MAX_PAGES)
    return result


__all__ = ["build_author_document_context"]
