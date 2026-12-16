"""Opt-in registered-source authoring. Existing driver owns dispatch and preservation."""
from fastapi import HTTPException

from utils.llm_calls.author_prompt_split import BLOCK_SEPARATOR, author_messages

REVISION = "premium-source-body/v1"
SUPPLIED_REVISION = "premium-source-body/v2"
MODEL = "gpt-6.3-astra"
ART_DIRECTION = """Design the slide BODY as an original editorial graphic. Use the page_design brief.
First choose one focal relationship and reserve space for every required fact, then draw the SVG.
Do not output the plan or reasoning. Obey the existing output, source and frame contracts.
For a process, illustrate the specific object and action of each step with original SVG paths,
silhouettes and depth, not identical badges on a rail. Keep actual source icons as secondary details.
For an architecture, make shared scope, boundaries and request flow visible with routed paths.
For evidence rows, prioritize aligned measures, consistent headings and clear reading order.
Use available body area and strong contrast. Reserve the lead zone for assigned governing text only.
Do not import the source slide's visual layout, metadata bars or decorative background.
No new facts, decorative placeholder strips, repeated headings, or spurious connections."""


def _supports_supplied(snapshot) -> bool:
    from .source_design import BODY_REVISION, PREMIUM_BODY_REVISION
    from .supplied_authoring import read_policy

    return (snapshot.get("body_design_revision") in (BODY_REVISION, PREMIUM_BODY_REVISION)
            and bool(read_policy(snapshot)))


def admit_premium(snapshot):
    from services.svg_templates.supplied_authoring import KEY
    from services.svg_design_skill_policy import read_skill_policy, approved_design_author_pin

    if (snapshot["generation_quality"] != "premium"
            or not snapshot.get("source_template_binding")
            or not snapshot.get("source_content_retention")
            or snapshot.get("source_authoring_contract") != {"version": "svg-source-whole-page/v1"}
            or read_skill_policy(snapshot) is not None):
        raise HTTPException(status_code=422, detail="premium_source_scope_unsupported")
    pin = approved_design_author_pin(snapshot)
    if pin is not None and pin[0] != MODEL:
        raise HTTPException(status_code=422, detail="premium_source_model_conflict")
    revision = REVISION
    if KEY in snapshot:
        if not _supports_supplied(snapshot):
            raise HTTPException(status_code=422, detail="premium_source_scope_unsupported")
        revision = SUPPLIED_REVISION
    elif snapshot.get("source_template_page_evidence"):
        snapshot["source_heading_policy"] = "numbered-title-v1"
        snapshot["source_navigation_policy"] = "source-path/v1"
    snapshot["premium_body"] = {"revision": revision, "model": MODEL,
                                "effort_policy": "structural-medium-high/v1"}


def resolve_premium(snapshot, retention, index):
    from services.svg_templates.premium_director import plan_body
    from .supplied_authoring import KEY
    supplied = KEY in snapshot
    revision = SUPPLIED_REVISION if supplied else REVISION
    if supplied and not _supports_supplied(snapshot):
        raise ValueError("premium_body_binding_invalid")
    if (snapshot["premium_body"] != {"revision": revision, "model": MODEL,
                                    "effort_policy": "structural-medium-high/v1"}
            or snapshot.get("generation_quality") != "premium" or not retention or retention[1] != index):
        raise ValueError("premium_body_binding_invalid")
    plan = plan_body(snapshot, retention[0], index)
    if plan["effort"] not in ("medium", "high"):
        raise ValueError("premium_body_effort_invalid")
    return {**snapshot["premium_body"], "effort": plan["effort"], "plan": plan}


def direct_body(page, snapshot, manifest, index, context):
    from services.svg_templates.premium_frame import premium_frame_brief
    frame = premium_frame_brief(snapshot, manifest, index, context)
    # Keep canonical source IDs server-side, including under aliased output views.
    orders = {b.source_block_id: b.order for b in manifest.units[index].blocks}
    for key in ("body_lead", "body_closing"):
        frame[key + "_orders"] = [orders[k] for k in frame.pop(key + "_source_ids")]
    if snapshot.get("source_heading_policy") == "numbered-title-v1":
        fields = snapshot["source_template_page_evidence"]["pages"][index]["source_fields"]
        represented = set(frame["frame_represented_source_ids"])
        if snapshot.get("source_navigation_policy") == "source-path/v1":
            from services.source_content.template_titles import source_navigation_block
            nav = source_navigation_block(manifest, index)
            if nav is not None and nav.source_block_id not in represented:
                frame["body_navigation_order"] = nav.order
                frame["direction"] += (
                    " Place body_navigation_order once as the first compact breadcrumb directly "
                    "below the header, before the lead and evidence. Preserve the full path. "
                    "Never move it to the footer even when its source order is last."
                )
        number = fields.get("section_number", {}).get("source_block_ids", [])
        if number and not represented.intersection(number):
            heading = fields["title"]["source_block_ids"]
            frame["body_heading_orders"] = [orders[k] for k in number + heading if k not in represented]
            frame["direction"] += (
                " Keep the listed heading facts together in order at the top of the body. "
                "If the heading is already in the frame, align its remaining number immediately "
                "below it within the body. Never detach a heading number as a metric or page number."
            )
        originals = [block.order for block in manifest.units[index].blocks
                     if block.kind == "text" and block.source_block_id not in represented
                     and (block.payload.get("placeholderType") == "sldNum" or block.semantic_role == "page_number")]
        if originals:
            frame["original_page_reference_orders"] = originals
            frame["direction"] += (
                " Keep these original page references once as source facts inside the body, "
                "separate from the generated frame pagination. Do not renumber them."
            )
    frame["frame_fact_count"] = len(frame.pop("frame_represented_source_ids"))
    page["unfilled_frame_slots"] = [v["position"] for v in frame["governing_slots"]
                                    if not v["has_value"]]
    return {**page["plan"], "frame": frame}


def premium_messages(rules, call_rules, design, prompt, images, cacheable, document):
    if "page_design" not in document:
        raise ValueError("premium_body_context_missing")
    rules += BLOCK_SEPARATOR + ART_DIRECTION
    if cacheable:
        dynamic = "".join(call_rules).strip("\n")
        if dynamic:
            request = prompt.removeprefix(design + BLOCK_SEPARATOR)
            prompt = BLOCK_SEPARATOR.join((design, "RULES FOR THIS REQUEST:\n" + dynamic, request))
        return author_messages(rules, prompt, design, image_parts=images, enabled=True)
    return author_messages(rules, prompt, design, image_parts=images)
