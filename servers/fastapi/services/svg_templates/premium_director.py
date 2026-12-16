"""Deterministic premium body direction. Keep source identities inside the planner."""

from collections import defaultdict

from services.source_content.design_content import project_content

from .design_plan import build_design_plan
from .source_design import BODY_REVISION


def _connections(content, visible):
    """Only paired attachments prove contact. Endpoint order does not prove causality."""
    attachments = defaultdict(dict)
    for edge in content["relations"]:
        source, target = edge["source_id"], edge["target_id"]
        if (edge.get("provenance") == "evidence" and source in visible and target in visible
                and edge["kind"] in {"connector_start", "connector_end"}):
            attachments[source][edge["kind"]] = visible[target]["order"]

    links = []
    for key in visible:
        pair = attachments.get(key)
        if pair and len(set(pair.values())) == 2:
            links.append([pair["connector_start"], pair["connector_end"]])
    return links


def _complex_network(links):
    # Ignore duplicate strokes and isolated pairs when counting independent networks.
    adjacent = defaultdict(set)
    for a, b in links:
        adjacent[a].add(b)
        adjacent[b].add(a)
    seen = set()
    networks = 0
    for root in adjacent:
        if root in seen:
            continue
        pending = [root]
        size = junctions = 0
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            size += 1
            junctions += len(adjacent[node]) >= 3
            pending.extend(adjacent[node] - seen)
        if junctions >= 2:
            return True
        networks += size >= 3
    return networks >= 2


def plan_body(snapshot, manifest, index) -> dict:
    """Plan once against the same frozen binding as source_design.body_guidance."""
    if snapshot.get("body_design_revision") != BODY_REVISION:
        raise ValueError("svg_body_design_revision_invalid")
    if snapshot.get("generation_quality") != "premium":
        raise ValueError("invalid_design_context")
    binding = snapshot["source_template_binding"]
    selected = snapshot["svg_template"]
    if (type(index) is not int or not 0 <= index < len(manifest.units)
            or binding["manifestDigest"] != manifest.manifest_digest
            or binding["sourceDigest"] != manifest.source_digest
            or binding["selectionDigest"] != selected["digest"]
            or binding["pageIds"] != [unit.source_unit_id for unit in manifest.units]):
        raise ValueError("svg_source_design_binding_mismatch")

    unit = manifest.units[index]
    content = project_content(unit, slide_size=manifest.slide_size)
    plan = build_design_plan(content, mode="premium", template_digest=binding["selectionDigest"])
    layout = plan["layout"]
    visible = {b["id"]: b for b in content["blocks"]
               if b["metadata"]["layer"] == "slide" and b["kind"] != "source_note"}
    links = _connections(content, visible)
    groups = [[visible[e["source_id"]]["order"], visible[e["target_id"]]["order"]]
              for e in content["relations"] if e["kind"] == "same_group"
              and e.get("provenance") == "evidence"
              and e["source_id"] in visible and e["target_id"] in visible]
    tables = [b["order"] for b in visible.values() if b["kind"] == "table"]
    charts = [b["order"] for b in visible.values() if b["kind"] == "chart"]
    process = layout in {"process_flow", "decision_steps"}
    steps = {key: b["order"] for key, b in visible.items() if process and b["kind"] == "text"
             and "step" in b["metadata"]["markers"] and "bounds" in b["metadata"]}
    # Numbered copies of one label do not require distinct illustrations.
    subjects = {"".join(c for c in b.payload["text"] if c.isalpha()).casefold()
                for b in unit.blocks if b.source_block_id in steps}
    scenes = len(subjects - {""}) >= 3 and not (tables or charts)
    diagram = bool(links) or process or layout == "hierarchy"
    grid = bool(tables) or layout in {"complex_text_table", "comparison_lanes"}
    reason = ("complex_network" if _complex_network(links) else
              "multiple_stage_scenes" if scenes else "standard")

    direction = [
        "Choose one focal relationship within the template body. Keep body facts in source order "
        "with their labels, units, images and legends. Exclude frame-owned material. "
        "Alignment, color and grouping alone never imply links, approval or sequence."
    ]
    if diagram:
        direction.append(
            "Draw bespoke vector scenes in the template palette. Depict each distinct role or "
            "stage through its actual object, action and result, avoiding repeated icon cards. "
            "Separate reporting, support, shared scope and handoffs. Route proven connections "
            "clear of labels and preserve arrowheads only as evidenced."
        )
    if grid:
        direction.append(
            "Keep each supported row intact, preserve merges and separate independent lists. "
            "Use uniform headers, aligned numeric columns and emphasis only on evidenced body values."
        )
    if charts:
        direction.append(
            "Keep categories, series, values and units together. Preserve scales and proportions. "
            "Use direct labels and retain required native charts."
        )
    if layout == "timeline":
        direction.append("Anchor milestones to their actual dates without inferring dependencies.")
    if layout == "dense_narrative" or grid or charts:
        direction.append("Give evidence space before decoration. Use aligned bands and concise "
                         "visual hierarchy without shortening text or shrinking below type limits.")
    elif not diagram:
        direction.append("Use a custom vector focal scene only where the facts support one. "
                         "Otherwise lead with typography and whitespace. Keep independent groups separate.")

    # These are original source orders, never positions in a filtered model list.
    structure = {}
    for name, orders in (("tables", tables), ("charts", charts), ("stage_candidates", list(steps.values())),
                         ("attached_pairs", links), ("same_group_pairs", groups)):
        if orders:
            structure[name] = orders if len(orders) <= 16 else {"count": len(orders)}
    return {
        "layout": layout, "composition": plan["strategy"], "direction": " ".join(direction),
        "effort": "medium" if reason == "standard" else "high", "effort_reason": reason,
        "by_source_order": structure,
    }
