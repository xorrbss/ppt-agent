"""Bounded, copy-free references from the registered template's design cases."""

from collections import Counter

from .component_style import _ladder_roles


def _pick(item, keys):
    return {key: item[key] for key in keys if item.get(key) is not None}


def _type(style):
    return _pick(style, ("size_px", "weight", "colors"))


def component_guidance(package, table):
    style = package.get("component_style") or {}
    typography = [{"role": role, **_type(level)}
                  for role, level in _ladder_roles(style.get("type_ladder", []), 0)]
    for role in ("header", "body"):
        if text := table.get(role + "_text"):
            typography.append({"role": "table_" + role, **_type(text)})

    components = {}
    for item in sorted(style.get("components", ()), key=lambda c: (-c["pages"], -c["count"], c["kind"])):
        if item["kind"] in components:
            continue
        cue = _pick(item, ("shape", "fill", "stroke", "stroke_width_px", "radius_px"))
        if item.get("text"):
            cue["text"] = _type(item["text"])
        components[item["kind"]] = cue
        if len(components) == 4:
            break
    samples = (package.get("body_composition") or {}).get("exemplars", ())
    charts = sorted({item["chart"] for sample in samples for item in sample["items"] if item.get("chart")})
    return typography, components, charts


def representative_examples(design, role, active_page, content=None, *, samples=()):
    """Match projected block metadata, falling back to the active case for legacy callers."""
    cases = (design or {}).get("cases", ())
    if not cases:
        return []
    active = next(case for case in cases if case["source_page"] == active_page)
    blocks = (content or {}).get("blocks", ())
    if blocks:
        wanted = {b["kind"] for b in blocks} & {"text", "table", "chart", "image"}
        chars = sum(b["metadata"].get("character_count", 0) for b in blocks if b["kind"] == "text")
        objects = len(blocks)
        flow = any(r["kind"] in ("connector_start", "connector_end", "parent_of")
                   for r in content.get("relations", ()))
    else:
        wanted = set(active["families"])
        chars = active["density"]["text_chars"]
        objects = active["density"]["objects"]
        flow = _flow(active)

    def rank(case):
        families = set(case["families"])
        density = case["density"]
        outline = case.get("registration", {}).get("basis") == "reviewed_frame"
        return (case["role"] != role, len(wanted - families), flow != _flow(case), outline,
                len(families - wanted), abs(chars - density["text_chars"]),
                abs(objects - density["objects"]), case["source_page"] != active_page,
                case["source_page"])

    by_page = {sample["source_page"]: sample for sample in samples}
    result = []
    for case in sorted(cases, key=rank):
        registration = case.get("registration", {})
        if not case["families"] and not case["structure"]:
            continue
        example = {
            "source_page": case["source_page"], "role": case["role"],
            "basis": registration.get("basis", "approved_design"),
            "families": sorted(case["families"]),
            "structure": _pick(case["structure"], ("sections", "flow", "row", "column",
                                                   "container", "connector", "icon_label", "source_group")),
            "density": _pick(case["density"], ("objects", "text_objects", "text_chars")),
        }
        if sample := by_page.get(case["source_page"]):
            counts = Counter(item["kind"] for item in sample["items"])
            example["shapes"] = dict(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:5])
        if registration.get("basis") == "reviewed_frame":
            # A frame outline measures objects only. Zero text here is not measured capacity.
            example["density"] = _pick(case["density"], ("objects",))
        if registration.get("body_aspect"):
            example["body_aspect"] = registration["body_aspect"]
        if repeated := case.get("layout_profile", {}).get("repeated_wh"):
            example["repeated_wh"] = repeated
        if case.get("areas"):
            example["areas"] = [_pick(a, ("family", "box")) for a in case["areas"][:3]]
        result.append(example)
        if len(result) == 3:
            break
    return result


def _flow(case):
    structure = case["structure"]
    return bool(structure.get("flow") or structure.get("connector"))
