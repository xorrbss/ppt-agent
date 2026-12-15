"""Compile page guidance from frozen source and frame identities, without copying slide content."""
from services.source_content.design_content import project_content
from services.svg_templates.design_plan import build_design_plan
from services.svg_templates.design_system import design_system

REVISION = "registered-page-design/v1"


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
    }
