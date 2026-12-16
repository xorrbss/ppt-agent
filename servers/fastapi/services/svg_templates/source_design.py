"""Compile page guidance from frozen source and frame identities, without copying slide content."""
from services.source_content.design_content import project_content
from services.svg_templates.design_plan import build_design_plan
from services.svg_templates.design_system import design_system

REVISION = "registered-page-design/v1"
LEGACY_BODY_REVISION = "source-body-design/v1"
BODY_REVISION = "source-body-design/v2"
PREMIUM_BODY_REVISION = "source-body-design/v3"


def body_revision(snapshot):
    revision = snapshot.get("body_design_revision")
    if revision in (LEGACY_BODY_REVISION, BODY_REVISION):
        return revision
    if revision == PREMIUM_BODY_REVISION and snapshot.get("generation_quality") == "premium":
        return revision
    raise ValueError("svg_body_design_revision_invalid")


def author_document_context(snapshot, manifest, index):
    """Compact only the optional deck catalog, never the page's source facts."""
    from services.generation_core.authoring.author_document_context import build_author_document_context

    context = build_author_document_context(manifest, style_snapshot=snapshot)
    # The context builder has already validated the frozen page order, digest
    # and exact text witnesses. Link by source identity, never by matching a
    # numeral that could also denote a page, a quantity or a table cell.
    if snapshot.get("source_heading_policy") == "source-heading/v1":
        evidence = snapshot.get("source_template_page_evidence")
        if evidence is not None:
            fields = evidence["pages"][index]["source_fields"]
            number, title = fields.get("section_number"), fields.get("title")
            if number and title and number["source_block_ids"] != title["source_block_ids"]:
                context["current_heading"] = {
                    "section_number_source_id": number["source_block_ids"][0],
                    "title_source_id": title["source_block_ids"][0],
                    "placement": (
                        "Keep the section number beside its heading. If the frame already renders the "
                        "title, place any required section number in the upper body navigation. "
                        "Never use it as a footer or page number. Draw only required body facts, "
                        "without repeating frame-bound text."
                    ),
                }
    if snapshot.get("body_design_revision") == BODY_REVISION and snapshot.get("generation_quality") == "fast":
        nearby = {u.source_unit_id for u in manifest.units[max(0, index - 1):index + 2]}
        catalog = context["page_catalog"]
        kept = [page for page in catalog if page["source_unit_id"] in nearby]
        context["omitted"]["page_catalog"] += len(catalog) - len(kept)
        context["page_catalog"] = kept
    return context


def _fast_rule(layout):
    if layout == "complex_text_table":
        return "Align source text in rows and columns without converting independent lists to a table."
    if "table" in layout or "chart" in layout:
        return ("Reserve native data regions first. Keep each grid, series, label and unit intact. "
                "Align related notes alongside, never over data.")
    return {
        "comparison_lanes": "Align like measures in parallel lanes. Keep independent lists separate.",
        "timeline": "Place milestones on one date axis with labels beside their dates.",
        "hierarchy": "Align peers in tiers. Route only proven links outside labels.",
        "process_flow": "Use one ordered track. Connect only evidenced handoffs.",
        "decision_steps": "Align steps in order. Branch only at explicit decisions.",
        "grouped": "Stack related groups in reading order, separated by whitespace.",
        "dense_narrative": "Use full-width text bands with compact paragraph spacing.",
        "sparse_narrative": "Use one left-aligned text stack with generous margins.",
        "narrative": "Stack paragraphs on a shared left edge with consistent spacing.",
        "freeform": "Use the simplest fitting SVG arrangement for the actual relationships.",
    }.get(layout, "Align each visual with its own captions and preserve aspect ratios.")


def _mode_guidance(unit, content, plan, *, revision, body_ids=None):
    if plan["mode"] == "premium":
        from .premium_director import direct_plan
        detail = direct_plan(unit, content, plan, revision=revision, body_ids=body_ids)
        return {key: detail[key] for key in ("layout", "composition", "direction", "by_source_order")}
    return {
        "layout": plan["layout"], "composition": plan["strategy"],
        "direction": (_fast_rule(plan["layout"]) +
                      " Use simple SVG primitives. Preserve all body facts, required visuals, "
                      "order and font limits. Reserve assigned lead and closing zones first. "
                      "Relax geometry only for fit or fidelity. "
                      "Never repeat frame copy or infer links."),
    }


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
    revision = body_revision(snapshot)
    binding = snapshot["source_template_binding"]
    if (binding["manifestDigest"] != manifest.manifest_digest
            or binding["sourceDigest"] != manifest.source_digest
            or binding["selectionDigest"] != snapshot["svg_template"]["digest"]
            or binding["pageIds"] != [unit.source_unit_id for unit in manifest.units]):
        raise ValueError("svg_source_design_binding_mismatch")
    content = project_content(manifest.units[index], slide_size=manifest.slide_size)
    plan = build_design_plan(content, mode=snapshot["generation_quality"],
                             template_digest=binding["selectionDigest"])
    if revision == BODY_REVISION:
        return _mode_guidance(manifest.units[index], content, plan, revision=revision)
    # Non-preset Premium uses the original layout-specific brief. Astra receives
    # its structural plan and verified frame assignments through direct_body.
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
    revision = body_revision(snapshot) if "body_design_revision" in snapshot else None
    if revision in (BODY_REVISION, PREMIUM_BODY_REVISION):
        kinds = {b["kind"] for b in content["blocks"] if b["id"] in visible}
        return {
            **_mode_guidance(manifest.units[index], content, plan, revision=revision, body_ids=visible),
            "secondary_roles_by_source_order": groups,
            "emphasis_colors": system["colors"].get("accent", []),
            "message": "Reserve assigned lead and closing space first. Never repeat frame copy or invent text.",
            **({"tables": "Use uniform headers and emphasize key body values.",
                "table_colors": system["table"]["colors"]} if "table" in kinds or "table" in plan["layout"] else {}),
            **({"chart_colors": system["chart"]["series_colors"][:5]} if "chart" in kinds else {}),
            **({"diagram": system["diagram"]["rule"]} if "shape" in kinds else {}),
        }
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
           if snapshot.get("body_design_revision") == LEGACY_BODY_REVISION else {}),
    }
