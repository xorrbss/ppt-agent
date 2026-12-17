"""Exact source title blocks for the registered-template outline projection.

Source geometry establishes hierarchy only; it never supplies output geometry.
No body excerpt, first-in-extraction-order fallback, or generated text is used.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from statistics import median


def _legacy_source_template_title_block(unit, *, page_height=None):
    """Return one evidenced title block ID, or None for absent/ambiguous titles."""
    from utils.outline_utils import explicit_outline_title

    blocks = [block for block in unit["blocks"] if block["kind"] == "text"
              and str(block["payload"].get("text") or "").strip()]

    def usable(block):
        text = str(block["payload"].get("text") or "").strip()
        return (len(text) <= 200 and "\n" not in text and "\r" not in text
                and explicit_outline_title("# " + text) == text)

    # Explicit source semantics take precedence over visual inference. Multiple
    # title objects are not arbitrarily reduced to the first one.
    for roles, placeholders in (({"title"}, {"title", "ctrTitle"}),
                                ({"heading", "section"}, set())):
        selected = [block for block in blocks if block.get("semanticRole") in roles
                    or block["payload"].get("placeholderType") in placeholders]
        if selected:
            return selected[0]["sourceBlockId"] if len(selected) == 1 and usable(selected[0]) else None

    def size(block):
        value = block["payload"].get("dominantSizePt")
        return float(value) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else 0

    def geometry(block):
        box = block["payload"].get("geometry") or {}
        if (all(isinstance(box.get(key), (int, float)) and math.isfinite(box[key])
                for key in ("x", "y", "cx", "cy")) and box["cx"] > 0 and box["cy"] > 0):
            return box
        return None

    sized = [block for block in blocks if size(block) > 0]
    typical = median(size(block) for block in sized) if sized else 0
    ranked = sorted(sized, key=size, reverse=True)
    prominent = (ranked[0] if len(ranked) >= 2 and usable(ranked[0])
                 and size(ranked[0]) >= size(ranked[1]) * 1.4 else None)
    # A separated top header must dominate the other text in its header band.
    # Exclude page-number-only strings without discarding competing prose.
    if isinstance(page_height, (int, float)) and math.isfinite(page_height) and page_height > 0:
        band = [block for block in blocks if geometry(block) is not None
                and 0 <= geometry(block)["y"] < page_height * .15
                and any(char.isalpha() for char in block["payload"]["text"])]
        if band:
            first = min(band, key=lambda block: geometry(block)["y"])
            peers = [block for block in band if block is not first]
            box = geometry(first)
            if (usable(first) and size(first) >= typical * 1.15 and size(first) > 0
                    and all(
                    geometry(peer)["y"] >= box["y"] + box["cy"]
                    and size(first) >= size(peer) * 1.2 for peer in peers)):
                if prominent is not None and prominent is not first:
                    return None  # Two independent title signals disagree.
                return first["sourceBlockId"]
            if size(first) >= typical * 1.15:
                return None

    # Cover/section pages can place their unique, clearly prominent title below
    # the header band. Equal-size alternatives remain ambiguous.
    return prominent["sourceBlockId"] if prominent is not None else None


def _upper_heading_title_navigation(unit, *, page_height):
    """Evidence for a larger heading below one smaller, separated navigation line."""
    from utils.outline_utils import explicit_outline_title

    if not isinstance(page_height, (int, float)) or not math.isfinite(page_height) or page_height <= 0:
        return None
    blocks = [block for block in unit["blocks"] if block["kind"] == "text"
              and str(block["payload"].get("text") or "").strip()]
    # Explicit but ambiguous source semantics must not become a visual guess.
    if any(block.get("semanticRole") in {"title", "heading", "section"}
           or block["payload"].get("placeholderType") in {"title", "ctrTitle"} for block in blocks):
        return None

    def size(block):
        value = block["payload"].get("dominantSizePt")
        return float(value) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else 0

    def box(block):
        value = block["payload"].get("geometry") or {}
        return value if (all(isinstance(value.get(key), (int, float)) and math.isfinite(value[key])
                             for key in ("x", "y", "cx", "cy"))
                         and value["cx"] > 0 and value["cy"] > 0) else None

    def label(block):
        value = str(block["payload"].get("text") or "").strip()
        return (len(value) <= 200 and "\n" not in value and "\r" not in value
                and any(char.isalpha() for char in value)
                and explicit_outline_title("# " + value) == value)

    band = [block for block in blocks if box(block) is not None
            and 0 <= box(block)["y"] < page_height * .15]
    if len(band) < 2:
        return None
    ranked = sorted(band, key=size, reverse=True)
    title = ranked[0]
    sizes = [size(block) for block in blocks if size(block) > 0]
    typical = median(sizes) if sizes else 0
    if (not label(title) or size(title) <= 0 or size(title) < typical * 1.15
            or any(size(peer) <= 0 or size(title) < size(peer) * 1.2 for peer in ranked[1:])):
        return None
    title_box = box(title)
    preceding = [block for block in band if block is not title and label(block)
                 and box(block)["y"] + box(block)["cy"] <= title_box["y"]
                 and abs(box(block)["x"] - title_box["x"]) <= page_height * .02
                 and size(block) >= typical * 1.15]
    if len(preceding) != 1:
        return None
    return title, preceding[0]


def source_template_title_block(unit, *, page_height=None):
    selected = _legacy_source_template_title_block(unit, page_height=page_height)
    if selected is not None:
        return selected
    evidence = _upper_heading_title_navigation(unit, page_height=page_height)
    return evidence[0]["sourceBlockId"] if evidence is not None else None


def _explicit_navigation_path(value):
    # Reuse source path separators, not slash-delimited prose or invented levels.
    parts = re.split(r"\s*(?:\||›)\s*", value)
    return len(parts) >= 2 and all(part and any(char.isalnum() for char in part) for part in parts)


def source_navigation_block(manifest, index):
    """Recognize a unique numbered breadcrumb from the top of the source slide."""
    size = manifest.slide_size
    if not size or not size.cx or not size.cy:
        return None
    found = []
    for block in manifest.units[index].blocks:
        if block.kind != "text":
            continue
        value = (block.payload.get("text") or "").strip()
        if not re.match(r"^\d+(?:\.\d+)+\s+", value) or not _explicit_navigation_path(value):
            continue
        box = block.payload.get("geometry") or {}
        if not all(isinstance(box.get(key), (int, float)) for key in ("x", "y", "cx", "cy")):
            continue
        if (0 <= box["y"] < size.cy * .25 and 0 < box["cy"] < size.cy * .1
                and 0 <= box["x"] < size.cx * .25 and box["cx"] >= size.cx * .4):
            found.append(block)
    return found[0] if len(found) == 1 else None


def source_template_page_evidence(units, *, page_height, page_width=None):
    """Read hierarchy from source evidence, without prescribing body positions.

    The historical title projection above remains unchanged for saved jobs.
    New admissions can distinguish a repeated running section from the numbered
    page heading below it, and retain original covers and chapter dividers.
    """
    from services.svg_templates.chapters import chapter_ordinal
    from utils.outline_utils import explicit_outline_title

    def text(block):
        return str(block["payload"].get("text") or "").strip()

    def box(block):
        value = block["payload"].get("geometry") or {}
        return value if all(isinstance(value.get(key), (int, float))
                            and math.isfinite(value[key]) for key in ("x", "y", "cx", "cy")) else None

    def size(block):
        value = block["payload"].get("dominantSizePt")
        return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else 0

    def label(block):
        value = text(block)
        return len(value) <= 200 and "\n" not in value and "\r" not in value and explicit_outline_title("# " + value) == value

    def chapter(value):
        match = re.fullmatch(r"(?:(?:PART|CHAPTER)\s+)?([ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]+|[IVX]+|\d+)[.)]\s*(.+)",
                             value, re.IGNORECASE)
        if match and chapter_ordinal(match[1]) is not None:
            return {"number": match[1], "title": match[2]}
        return None

    def structured_content(unit):
        for block in unit["blocks"]:
            if block["kind"] in {"table", "chart", "image"}:
                return True
            if block["kind"] != "shape" or block.get("semanticRole") in {"background", "decoration"}:
                continue
            payload = block["payload"]
            geometry = box(block)
            if payload.get("visible") is False:
                continue
            # Plain horizontal rules provide no diagram relationships. Unknown
            # shapes and connectors keep the conservative body classification.
            if (payload.get("preset") == "line" and geometry is not None and usable_height
                    and geometry["cy"] <= page_height * .002
                    and not any(payload.get(key) for key in ("connections", "startConnection", "endConnection"))):
                continue
            return True
        return False

    usable_height = isinstance(page_height, (int, float)) and math.isfinite(page_height) and page_height > 0
    for unit in units:
        ids = [block["sourceBlockId"] for block in unit["blocks"]]
        if len(ids) != len(set(ids)):
            raise ValueError("source_template_page_source_ambiguous")
    text_units = [[block for block in unit["blocks"] if block["kind"] == "text" and text(block)] for unit in units]
    repeated = Counter(value for blocks in text_units for value in {text(block) for block in blocks})
    result = []
    for index, (unit, blocks) in enumerate(zip(units, text_units)):
        selected = source_template_title_block(unit, page_height=page_height)
        title = next((block for block in blocks if block["sourceBlockId"] == selected), None)
        item = {"role": None, "title": text(title) if title else "",
                "title_block_ids": [selected] if selected else [], "chapter": None,
                "section_number": "", "source_fields": {}}
        if usable_height and isinstance(page_width, (int, float)) and math.isfinite(page_width) and page_width > 0:
            # PPTX reading order is not paragraph order. Only a unique, wide
            # closing callout can occupy a reviewed bottom message slot.
            item["footer_revision"] = "source-callout/v1"
            candidates = []
            for block in blocks:
                rect = box(block)
                if (not rect or block is title or not label(block) or repeated[text(block)] != 1
                        or block["payload"].get("visible") is False
                        or block.get("semanticRole") not in {"body", "summary", "governing"}
                        or not 0.84 <= rect["y"] / page_height <= 0.96
                        or not 0 < rect["cy"] <= 0.1 * page_height
                        or rect["cx"] < 0.6 * page_width
                        or abs(rect["x"] + rect["cx"] / 2 - page_width / 2) > 0.08 * page_width):
                    continue
                backgrounds = [bounds for shape in unit["blocks"]
                               if shape["kind"] == "shape" and shape["payload"].get("visible") is not False
                               and (bounds := box(shape)) and rect["cx"] <= bounds["cx"] <= page_width
                               and 0 < bounds["cy"] <= 0.12 * page_height
                               and bounds["x"] <= rect["x"]
                               and bounds["x"] + bounds["cx"] >= rect["x"] + rect["cx"]
                               and abs(bounds["y"] - rect["y"]) < rect["cy"] / 3
                               and abs(bounds["cy"] - rect["cy"]) < rect["cy"] / 2]
                if len(backgrounds) == 1:
                    candidates.append(block)
            if len(candidates) == 1:
                item["source_fields"]["governing"] = {
                    "source_block_ids": [candidates[0]["sourceBlockId"]], "text": text(candidates[0])}
        if title is not None:
            item["source_fields"]["title"] = {"source_block_ids": [selected], "text": text(title)}
            if _legacy_source_template_title_block(unit, page_height=page_height) is None:
                navigation = _upper_heading_title_navigation(unit, page_height=page_height)
                if (navigation is not None and navigation[0]["sourceBlockId"] == selected
                        and _explicit_navigation_path(text(navigation[1]))):
                    item["source_fields"]["section_label"] = {
                        "source_block_ids": [navigation[1]["sourceBlockId"]], "text": text(navigation[1])}
        footers = [block for block in blocks if text(block) == str(index + 1) and (
            block["payload"].get("placeholderType") == "sldNum" or block.get("semanticRole") == "page_number")]
        if len(footers) == 1:
            item["source_fields"]["page_number"] = {"source_block_ids": [footers[0]["sourceBlockId"]],
                                                     "text": text(footers[0])}
        # Repetition can disappear when a document is sampled. An explicit chapter or short uppercase
        # section marker can also yield to a uniquely numbered heading below it.
        if (title is not None and usable_height and box(title) is not None
                and (repeated[text(title)] >= 2
                     or (re.match(r"^(?:PART|CHAPTER)\s+", text(title), re.I) and chapter(text(title)))
                     or (
                    page_width and re.fullmatch(r"[A-Z]{3,12}", text(title))
                    and box(title)["x"] < .15 * page_width and box(title)["y"] < .08 * page_height))):
            header_box = box(title)
            candidates = []
            if 0 <= header_box["y"] < page_height * .15:
                band = [block for block in blocks if box(block) is not None
                        and header_box["y"] + header_box["cy"] <= box(block)["y"] < page_height * .15]
                for heading in band:
                    if not label(heading):
                        continue
                    heading_box = box(heading)
                    numbers = [block for block in band if re.fullmatch(r"\d+(?:\.\d+)*[.)]?", text(block))
                               and box(block)["x"] + box(block)["cx"] <= heading_box["x"] + page_height * .002
                               and 0 <= heading_box["x"] - box(block)["x"] - box(block)["cx"] < page_height * .1
                               and abs(box(block)["y"] - heading_box["y"]) < max(box(block)["cy"], heading_box["cy"]) * .5]
                    if len(numbers) == 1 and size(heading) > 0:
                        candidates.append((heading, numbers[0]))
                if len(candidates) == 1:
                    heading, number = candidates[0]
                    item.update(title=text(heading), title_block_ids=[heading["sourceBlockId"]],
                                chapter=chapter(text(title)) or {"number": "", "title": text(title)},
                                section_number=text(number).rstrip(".)"))
                    item["source_fields"].update({
                        "title": {"source_block_ids": [heading["sourceBlockId"]], "text": text(heading)},
                        "section_label": {"source_block_ids": [title["sourceBlockId"]], "text": text(title)},
                        "section_number": {"source_block_ids": [number["sourceBlockId"]], "text": text(number)}})
        # A title floating in the middle is evidence only when it is uniquely
        # prominent and the page has no source table/chart/image to misclassify.
        structured = structured_content(unit)
        if title is not None and usable_height and box(title) is not None and not structured:
            peers = [block for block in blocks if block is not title]
            prominent = bool(peers) and size(title) >= max(size(block) for block in peers) * 1.4
            centered = .2 <= box(title)["y"] / page_height <= .65
            if prominent and centered:
                parsed = chapter(text(title))
                if parsed:
                    item.update(role="section", chapter=parsed)
                elif index == 0:
                    item["role"] = "cover"
        result.append(item)

    # A numbered list alone is not a contents page. It must name at least two
    # actual divider headings elsewhere in the same source document.
    normalize = lambda value: re.sub(r"\s+", "", value)
    divider_titles = {normalize(item["title"]) for item in result if item["role"] == "section"}
    for item, unit, blocks in zip(result, units, text_units):
        entries = [block for block in blocks if label(block) and chapter(text(block))]
        if entries:
            largest = max(size(block) for block in entries)
            entries = [block for block in entries if size(block) >= largest * .9]
        ordinals = [chapter_ordinal(chapter(text(block))["number"]) for block in entries]
        aligned = bool(entries) and all(box(block) is not None for block in entries) and (
            max(box(block)["x"] for block in entries) - min(box(block)["x"] for block in entries) < page_height * .02
            if usable_height else False)
        if (item["role"] is None and len(entries) >= 3 and len(set(ordinals)) == len(ordinals)
                and ordinals == sorted(ordinals) and aligned
                and len({normalize(text(block)) for block in entries} & divider_titles) >= 2
                and not structured_content(unit)):
            item["role"] = "contents"
        # A slot consumes one explicit source fact. Never infer it from position,
        # neighboring lines, or a label already serving another header.
        subtitles = [block for block in blocks if block["payload"].get("visible") is not False
                     and (block["payload"].get("placeholderType") == "subTitle"
                          or block.get("semanticRole") == "subtitle")]
        if len(subtitles) == 1:
            block = subtitles[0]
            key = block["sourceBlockId"]
            value = block["payload"].get("text")
            if (isinstance(key, str) and key.strip() and isinstance(value, str)
                    and not any(char in value for char in "\n\r\t")
                    and not any(key in field["source_block_ids"] for field in item["source_fields"].values())):
                item["source_fields"]["subtitle"] = {"source_block_ids": [key], "text": value}
        # Classification may inspect stripped labels; source witnesses may not.
        # Resolve each selected ID against this exact page and freeze the complete
        # canonical fact, including whitespace. Never reconstruct source text from
        # a normalized label or silently choose between duplicate source IDs.
        for source in item["source_fields"].values():
            ids = source["source_block_ids"]
            matches = [block for block in unit["blocks"] if block["sourceBlockId"] in ids]
            if (len(ids) != 1 or len(matches) != 1 or matches[0]["kind"] != "text"
                    or not isinstance(matches[0]["payload"].get("text"), str)):
                raise ValueError("source_template_page_source_ambiguous")
            source["text"] = matches[0]["payload"]["text"]
        if "title" in item["source_fields"]:
            item["title"] = item["source_fields"]["title"]["text"]
    return result
