"""Deterministic premium body direction. Keep source identities inside the planner."""

from collections import defaultdict

from services.source_content.design_content import project_content

from .design_plan import build_design_plan
from .source_design import BODY_REVISION, PREMIUM_BODY_REVISION, body_revision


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
    revision = body_revision(snapshot)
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
    return direct_plan(unit, content, plan, revision=revision)


def direct_plan(unit, content, plan, *, revision, body_ids=None):
    """Use the same evidence for supplied and ordinary registered pages."""
    layout = plan["layout"]
    visible = {b["id"]: b for b in content["blocks"]
               if b["metadata"]["layer"] == "slide" and b["kind"] != "source_note"
               and (body_ids is None or b["id"] in body_ids)}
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
    if revision == PREMIUM_BODY_REVISION:
        direction.append(
            "Reserve space first for an assigned body lead below the header and a distinct "
            "body conclusion at the bottom. Leave no empty bands for absent or frame-owned copy. "
            "Give the main evidence the most space. Use consistent heading weight and alignment "
            "for peers, keeping supporting labels and images beside the facts they explain."
        )
    elif revision == BODY_REVISION:
        direction.append(
            "Compose the body freely in SVG. Treat layout as a clue only. Keep the registered "
            "frame and typography, but never trace source geometry or clone an example grid."
        )
        if links:
            direction.append("Arrange connected subjects around shared endpoints. Attached pairs "
                             "show contact only, never direction by themselves.")
        elif groups:
            direction.append("Use whitespace to distinguish evidenced groups. Vary their area "
                             "with content density rather than making equal tiles.")
        if any(b["kind"] == "image" for b in visible.values()):
            direction.append("Keep each required image intact beside its own evidence. "
                             "Build the composition around meaningful imagery without redrawing it.")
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
    # Supplied profiles already give us the verified body-only fact set. On
    # ordinary v3 pages the frame has not been resolved at planning time.
    if revision == BODY_REVISION or (revision == PREMIUM_BODY_REVISION and body_ids is not None):
        images = [b["order"] for b in visible.values() if b["kind"] == "image"]
        if images:
            structure["images"] = images if len(images) <= 16 else {"count": len(images)}
    for name, orders in (("tables", tables), ("charts", charts), ("stage_candidates", list(steps.values())),
                         ("attached_pairs", links), ("same_group_pairs", groups)):
        if orders:
            structure[name] = orders if len(orders) <= 16 else {"count": len(orders)}
    return {
        "layout": layout, "composition": plan["strategy"], "direction": " ".join(direction),
        "effort": "medium" if reason == "standard" else "high", "effort_reason": reason,
        "by_source_order": structure,
    }
