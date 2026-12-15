"""Compile page guidance from frozen source and frame identities, without copying slide content."""
from services.source_content.design_content import project_content
from services.svg_templates.design_plan import build_design_plan
from services.svg_templates.design_system import design_system

REVISION = "registered-page-design/v1"
BODY_REVISION = "source-body-design/v1"


def body_direction(layout, mode):
    """Visual guidance only. No source identifiers, copy, or fixed template coordinates."""
    if "table" in layout or layout == "comparison_lanes":
        focus = ("Align related evidence and outcome on a common baseline. Keep independent lists "
                 "separate. Use one uniform header fill, quiet row bands, right-aligned numeric "
                 "columns and restrained emphasis on meaningful body values. Keep totals with units.")
    elif layout in {"hierarchy", "process_flow", "decision_steps", "timeline"}:
        focus = ("Show peers at the same level. Trace actual reporting lines and handoffs with "
                 "connectors routed outside labels. Align each stage with its deliverable. "
                 "Use distinct vector pictograms for distinct roles when space permits.")
    elif "chart" in layout:
        focus = ("Keep series, labels, values and units together. Prefer direct labels and a "
                 "single meaningful highlight. Preserve any required native chart placeholder.")
    else:
        focus = ("Identify the dominant relationship. For rows align measures; for parallel "
                 "groups use shared axes; for a real process show the path and handoffs.")
    freedom = ("Design a bespoke SVG focal graphic with paths and grouped shapes in the template "
               "palette; avoid repeated cards and decorative arrows." if mode == "premium" else
               "Prefer simple aligned geometry with a clear reading order.")
    return (f"{focus} {freedom} Respect source order and meaning over layout hints. Never invent "
            "links or totals. Place the existing governing message directly below the header and "
            "a distinct closing statement at the bottom only if assigned to the body. Never "
            "duplicate frame text. Reserve space for both before sizing the middle.")


def body_guidance(snapshot, manifest, index):
    if snapshot["body_design_revision"] != BODY_REVISION:
        raise ValueError("svg_body_design_revision_invalid")
    binding = snapshot["source_template_binding"]
    if (binding["manifestDigest"] != manifest.manifest_digest
            or binding["sourceDigest"] != manifest.source_digest
            or binding["selectionDigest"] != snapshot["svg_template"]["digest"]
            or binding["pageIds"] != [unit.source_unit_id for unit in manifest.units]):
        raise ValueError("svg_source_design_binding_mismatch")
    content = project_content(manifest.units[index], slide_size=manifest.slide_size)
    plan = build_design_plan(content, mode=snapshot["generation_quality"],
                             template_digest=binding["selectionDigest"])
    return {"layout": plan["layout"], "composition": plan["strategy"],
            "direction": body_direction(plan["layout"], plan["mode"])}


def compile_source_design(snapshot, manifest, index, context):
    binding = snapshot["source_template_binding"]
    selected = snapshot["svg_template"]
    if (snapshot.get("page_design_revision") != REVISION
            or binding["version"] != "svg-source-registered-template/v1"
            or binding["templatePin"] != selected["template_pin"]
            or binding["selectionDigest"] != selected["digest"]
            or binding["manifestDigest"] != manifest.manifest_digest
            or binding["sourceDigest"] != manifest.source_digest
            or binding["pageIds"] != [u.source_unit_id for u in manifest.units]
            or context["page_index"] != index or context["page_count"] != len(manifest.units)):
        raise ValueError("svg_source_design_binding_mismatch")
    content = project_content(manifest.units[index], slide_size=manifest.slide_size)
    system = design_system(snapshot, context, content=content)
    plan = build_design_plan(content, mode=snapshot["generation_quality"],
                             template_digest=system["template_digest"])
    return system, content, plan


def author_guidance(snapshot, manifest, index, context, facts):
    """Reference only facts still assigned to the body, using the existing compact fact order."""
    system, content, plan = compile_source_design(snapshot, manifest, index, context)
    orders = {block["id"]: block["order"] for block in content["blocks"]}
    visible = {fact["source_id"]: fact["order"] for fact in facts}
    if len(visible) != len(facts) or any(orders.get(k) != v for k, v in visible.items()):
        raise ValueError("svg_source_design_order_mismatch")
    groups = {}
    for region in plan["regions"]:
        members = [visible[k] for k in region["block_ids"] if k in visible]
        if members and region["role"] != "main":
            groups[region["role"]] = members
    # These are design cues only. Original facts and explicit frame exclusions remain authoritative.
    return {
        "layout": plan["layout"], "composition": plan["strategy"],
        "secondary_roles_by_source_order": groups,
        "emphasis_colors": system["colors"].get("accent", []),
        "direction": ("Compose freely using the source relationships; use custom vector graphics when useful."
                      if plan["mode"] == "premium" else
                      "Prefer a clear hierarchy, aligned comparisons and direct data labels."),
        "message": ("Use the existing lead and distinct conclusion according to their meaning "
                    "only when present in body facts. Never duplicate frame text or invent copy."),
        "tables": "Use consistent header fill across columns. Emphasize key values in the body.",
        "table_colors": system["table"]["colors"],
        "chart_colors": system["chart"]["series_colors"][:5],
        "diagram": system["diagram"]["rule"],
        "example": system["examples"][:1],
        **({"body_direction": body_direction(plan["layout"], plan["mode"])}
           if snapshot.get("body_design_revision") == BODY_REVISION else {}),
    }
