"""Read-only design analysis for a registration draft, outside the signed material."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import re
import unicodedata

from lxml import etree

from services.svg_templates.frame_review import review_image_pair_digest


_FRAME_ROLES = {"cover": "cover", "contents": "agenda", "section": "section",
                "body": "content", "ending": "closing"}
_PAGE_ROLES = ("cover", "agenda", "section", "content", "summary", "closing", "appendix")
_TITLE_ROLES = {
    "agenda": {"목차", "차례", "agenda", "contents", "table of contents"},
    "summary": {"요약", "핵심 요약", "요약 및 결론", "summary", "executive summary", "key takeaways"},
    "closing": {"감사합니다", "맺음말", "thank you", "closing"},
    "appendix": {"부록", "첨부 자료", "appendix", "appendices"},
}


def _page_role(frame: dict) -> tuple[str, str]:
    """Only refine a generic body frame with one explicit slide title."""
    role = _FRAME_ROLES[frame["role"]]
    if role == "content":
        titles = [item for item in frame["elements"] if item.get("dynamic_key") == "title"
                  and "/slides/" in item["source_part"]]
        if len(titles) == 1:
            try:
                root = etree.fromstring(titles[0]["svg"].encode(),
                                        parser=etree.XMLParser(resolve_entities=False, no_network=True))
            except etree.XMLSyntaxError:
                return role, "frame-role"
            text = " ".join("".join(node.itertext()) for node in root.iter("{*}text"))
            label = " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip(".!")
            for name, labels in _TITLE_ROLES.items():
                if label in labels:
                    return name, "title"
            if re.fullmatch(r"(?:appendix|부록)\s+(?:[a-z]|[0-9]+)", label):
                return "appendix", "title"
            if re.fullmatch(r"(?:(?:section|chapter)\s+[0-9]+|제\s*[0-9]+\s*장)", label):
                return "section", "title"
    return role, "frame-role"


def _design_system(package: dict, profile: dict) -> dict:
    identity = profile.get("identity", {})
    manifest = package["font_manifest"]
    families = {family: set() for family in (*manifest.get("required_families", ()),
                                             *identity.get("observed_fonts", ()))}
    for asset in manifest.get("assets", ()):
        families.setdefault(asset["family"], set()).add(asset["weight"])
    return {
        "palette": list(profile.get("tokens", {}).get("palette", [])),
        "fonts": [{"family": family, "weights": sorted(weights)} for family, weights in families.items()],
        "textHierarchy": [{"role": item["role"], "sizePt": item["size_pt"], "count": item["count"]}
                          for item in identity.get("text_hierarchy", ())],
    }


def _repeat_key(element: dict) -> bytes | None:
    # Compare the actual fixed paint (including resolved picture bytes). Source
    # shape IDs and relationship IDs alone are local to the slide.
    if element.get("dynamic_key") or not element.get("svg"):
        return None
    paint = re.sub(r' id="[^"]*"', "", element["svg"])
    return hashlib.sha256(paint.encode()).digest()


def _fixed_frames(frames: list[dict]) -> list[dict]:
    occurrences = defaultdict(set)
    records = []
    for frame in frames:
        elements = [e for e in frame["elements"] if e["source_shape_id"] != "implicit-background"]
        keys = [key for e in elements if (key := _repeat_key(e)) is not None]
        for key in keys:
            occurrences[key].add(frame["source_page"])
        records.append(({
            "frameId": frame["frame_id"], "sourcePage": frame["source_page"], "frameRole": frame["role"],
            "elementCount": len(elements), "kindCounts": dict(Counter(e["kind"] for e in elements)),
            "masterCount": sum("/slideMasters/" in e["source_part"] for e in elements),
            "layoutCount": sum("/slideLayouts/" in e["source_part"] for e in elements),
            "fields": list(frame.get("dynamic_fields", ())), "bodyRegion": dict(frame["body_region"]),
        }, keys))
    return [{**record, "repeatedCount": sum(len(occurrences[key]) > 1 for key in keys)}
            for record, keys in records]


def _body_pattern(page: dict, body: dict, exemplar: dict) -> dict:
    # An OOXML graphicFrame alone does not identify a table or chart. The
    # composition extractor identifies these separately, for exemplars only.
    items = exemplar.get("items", ())
    return {**page, "kindCounts": dict(Counter(body["body_kinds"])), "boundsCount": len(body["body_bounds"]),
            "kinds": list(exemplar.get("kinds", ())), "itemCounts": dict(Counter(i["kind"] for i in items)),
            "chartTypes": sorted({i["chart"] for i in items if i.get("chart")}),
            "sections": exemplar.get("sections"), "textItems": exemplar.get("text_items")}


def _components(styles: dict, patterns: list[dict]) -> list[dict]:
    # Style variants are measured across the deck. Their page IDs are not
    # retained, so never attribute those counts to individual exemplars.
    result = []
    for item in styles.get("components", ()):
        result.append({"kind": item["kind"], "count": item["count"], "sourcePages": [],
                       "pageCount": item["pages"], "basis": "component-style",
                       "shape": item["shape"], "fill": item["fill"], "stroke": item["stroke"]})
    for item in styles.get("tables", ()):
        result.append({"kind": "table", "count": item["count"], "sourcePages": [],
                       "pageCount": item["pages"], "basis": "component-style",
                       "headerFill": item["header_fill"], "bodyFill": item["body_fill"]})
    measured = {item["kind"] for item in result}
    counts = defaultdict(Counter)
    for pattern in patterns:
        page = pattern["sourcePage"]
        pictures = pattern["kindCounts"].get("pic", 0)
        if pictures:
            counts["image"][page] = pictures
        for kind, count in pattern["itemCounts"].items():
            if kind == "picture" and pictures:
                continue
            if kind not in measured:
                counts["image" if kind == "picture" else kind][page] = count
    for kind, by_page in sorted(counts.items()):
        result.append({"kind": kind, "count": sum(by_page.values()), "sourcePages": sorted(by_page),
                       "pageCount": len(by_page), "basis": "body"})
    return result


def _review_status(evidence: dict, entry: dict) -> str | None:
    if entry.get("status") == "blocked":
        return "blocked"
    review = entry.get("review")
    if not review:
        return None
    approved = (review.get("method") == "human-source-frame-comparison" and review.get("decision_id")
                and review.get("classification_approved") is True and review.get("preservation_approved") is True
                and entry.get("source_image_digest") and entry.get("frame_image_digest")
                and review.get("reviewed_image_pair_digest") == review_image_pair_digest(evidence, entry))
    return "approved" if approved else "review-required"


def registration_analysis(result: dict) -> dict | None:
    """Project the draft's analyzed frames only. Source page indices stay zero-based."""
    package = result.get("package")
    if not package or not package.get("frames") or any(f.get("role") not in _FRAME_ROLES for f in package["frames"]):
        return None
    frames = package["frames"]
    profile = result.get("style_projection") or {}
    evidence = result.get("review_evidence") or {}
    previews = result.get("source_previews") or {}
    warnings = [{"code": issue["reason_code"]} for issue in package.get("issues", ())]
    source_digest = package.get("source_digest")
    if profile.get("provenance", {}).get("source_digest", source_digest) != source_digest:
        warnings.append({"code": "svg_template_design_source_mismatch"})
        profile = {}
    if (("package_digest" in evidence and evidence["package_digest"] != package.get("digest"))
            or evidence.get("source_digest", source_digest) != source_digest):
        warnings.append({"code": "svg_template_review_source_mismatch"})
        evidence = {}
        previews = {}
    if evidence.get("reason"):
        warnings.append({"code": evidence["reason"]})
    if evidence.get("renderer", {}).get("approximate"):
        warnings.append({"code": "svg_template_approximate_preview"})
    reviews = {item["frame_id"]: item for item in evidence.get("frames", ())}
    bodies = {item["source_page"]: item for item in package.get("body_evidence", ())}
    composition = package.get("body_composition") or {}
    examples = {item["source_page"]: item for item in composition.get("exemplars", ())}
    pages, patterns, references = [], [], []
    distribution = dict.fromkeys(_PAGE_ROLES, 0)
    for frame in frames:
        frame_id, page = frame["frame_id"], frame["source_page"]
        ref = {"frameId": frame_id, "sourcePage": page}
        role, basis = _page_role(frame)
        pages.append({**ref, "frameRole": frame["role"], "role": role, "basis": basis})
        distribution[role] += 1
        if page in bodies:
            patterns.append(_body_pattern(ref, bodies[page], examples.get(page, {})))
        else:
            warnings.append({"code": "svg_template_body_evidence_missing", "frameId": frame_id})
        entry = reviews.get(frame_id, {})
        preview_keys = previews
        if entry and (entry.get("frame_digest") != frame.get("digest") or entry.get("source_page", page) != page):
            warnings.append({"code": "svg_template_review_source_mismatch", "frameId": frame_id})
            entry = {}
            preview_keys = {}
        references.append({**ref, "reviewStatus": _review_status(evidence, entry),
                           "sourcePreviewKey": str(page) if str(page) in preview_keys else None,
                           "framePreviewKey": "frame:" + frame_id if "frame:" + frame_id in preview_keys else None})
        reasons = {issue["reason_code"] for issue in frame.get("issues", ())}
        if entry.get("reason"):
            reasons.add(entry["reason"])
        warnings.extend({"code": code, "frameId": frame_id} for code in sorted(reasons))
    extraction = evidence.get("design_extraction") or {}
    design = extraction.get("summary") if (
        extraction.get("source_digest") == source_digest and extraction.get("package_digest") == package.get("digest")
    ) else None
    selection = evidence.get("design_selection")
    decision = None
    if selection and selection.get("mode") in ("source", "compare", "ai"):
        # Derive counts after publication filtering, not from the original draft.
        improved = sum(1 for page in (design or {}).get("pages", ())
                       if (page.get("qualitySelection") or {}).get("selected") in ("tidy", "enhance"))
        decision = {key: selection[key] for key in ("mode", "skillExtraction", "level") if key in selection}
        decision.update(improvedPages=improved, sourcePages=len(frames) - improved)
    return {
        **({"designSelection": decision} if decision else {}),
        **({"designExtraction": design} if design else {}),
        "designSystem": _design_system(package, profile),
        "fixedFrames": _fixed_frames(frames),
        "pageRoles": {"pages": pages, "distribution": distribution,
                      "missing": [role for role, count in distribution.items() if count == 0],
                      "duplicates": [role for role, count in distribution.items() if count > 1]},
        "bodyPatterns": patterns,
        "components": _components(package.get("component_style") or {}, patterns),
        "references": references,
        "warnings": warnings,
    }
