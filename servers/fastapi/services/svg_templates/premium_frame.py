"""Prompt-only ownership guidance for registered, source-preserving pages."""

from services.source_content.template_composition import source_frame_content
from services.svg_templates.generation import context_frame
from utils.hashing import canonical_json_digest


def premium_frame_brief(snapshot, manifest, index, context) -> dict:
    """Project a resolved template_page_context without replaying copy or artwork."""
    if (not 0 <= index < len(manifest.units) or context.get("page_index") != index
            or context.get("page_count") != len(manifest.units)
            or context.get("digest") != canonical_json_digest(
                {key: value for key, value in context.items() if key != "digest"})):
        raise ValueError("svg_source_frame_page_mismatch")

    # This constructor already verifies every binding against the rendered frame.
    # An empty proof means no exclusions, even when dynamic values are populated.
    proof = source_frame_content(manifest, index, snapshot, context)
    if proof is not None:
        frame = proof["frame"]
        bindings = proof["page_context"]["source_header_bindings"]
    else:
        frame = context_frame(snapshot, context).model_dump(mode="json", include={
            "frame_id": True, "digest": True, "body_region": True,
            "elements": {"__all__": {"dynamic_key", "bounds"}},
        })
        bindings = []
    if frame["frame_id"] != context["frame_id"] or frame["digest"] != context["frame_digest"]:
        raise ValueError("svg_source_frame_page_mismatch")
    represented = {source_id for item in bindings for source_id in item["source_block_ids"]}
    unit = manifest.units[index]
    closing = []
    evidence = snapshot.get("source_template_page_evidence")
    if evidence is not None:
        page = evidence["pages"][index]
        if (evidence["manifest_digest"] != manifest.manifest_digest
                or page["source_unit_id"] != unit.source_unit_id
                or context.get("source_page_evidence_digest") != canonical_json_digest(page)
                or page["content_digest"] != context["content_digest"]):
            raise ValueError("svg_source_frame_page_mismatch")
        # A registered PPTX callout is a conclusion even though the template
        # field is named governing. Never promote it to a second opening lead.
        if page.get("footer_revision") == "source-callout/v1":
            callout = page["source_fields"].get("governing")
            if callout:
                closing = callout["source_block_ids"]
                matches = [block for block in unit.blocks if block.source_block_id in closing]
                if (len(closing) != 1 or len(matches) != 1 or matches[0].kind != "text"
                        or matches[0].payload.get("text") != callout["text"]):
                    raise ValueError("svg_source_frame_source_mismatch")

    body = frame["body_region"]
    slots = []
    for element in frame["elements"]:
        if element.get("dynamic_key") != "governing":
            continue
        bounds = element["bounds"]
        position = ("bottom" if bounds["y"] >= body["y"] + body["height"] else
                    "top" if bounds["y"] + bounds["height"] <= body["y"] else "other")
        slots.append({"position": position, "has_value": bool(context["dynamic_values"].get("governing"))})

    return {
        "frame_represented_source_ids": sorted(represented),
        "governing_slots": slots,
        "body_lead_source_ids": [
            block.source_block_id for block in unit.blocks
            if block.kind == "text" and block.semantic_role in {"governing", "summary"}
            and block.source_block_id not in represented and block.source_block_id not in closing
        ],
        "body_closing_source_ids": [key for key in closing if key not in represented],
        "direction": (
            "Draw only body facts inside the allowed body, clear of forbidden regions. "
            "Skip only verified frame source IDs. Never recreate template branding, headers, "
            "logos or page numbers. Preserve each "
            "remaining source occurrence once by ID, including distinct document identities "
            "and repeated wording. Place an existing body lead at the top and a distinct "
            "source conclusion at the bottom. Identify untagged messages by meaning only. "
            "Never invent copy, fill empty frame slots, cover decoration or add an empty band."
        ),
    }
