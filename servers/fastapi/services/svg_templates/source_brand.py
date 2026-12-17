"""Server-owned placement of recurring inherited pictures in source footer corners."""
from collections import defaultdict

POLICY = "source_footer_policy"
RECEIPT = "source_footer_images"
VERSION = "svg-source-footer/v1"
IMAGE = "{http://www.w3.org/2000/svg}image"


def _document_policy(manifest):
    size = manifest.slide_size
    if not size or len(manifest.units) < 2:
        return None
    from services.generation_core.authoring.author_source_svg_layout import _whole_page_element_id

    candidates = defaultdict(list)
    for page in manifest.units:
        for block in page.blocks:
            if block.kind != "image":
                continue
            data = block.payload
            digest = data.get("contentDigest")
            if (data.get("inherited") is not True or data.get("sourceLayer") not in {"layout", "master"}
                    or data.get("inheritanceAmbiguity") or not isinstance(digest, str) or not digest):
                continue
            geometry = data.get("geometry") or {}
            box = [geometry.get(k) for k in ("x", "y", "cx", "cy")]
            if not all(type(n) is int for n in box):
                continue
            x, y, w, h = box
            # Require a compact picture entirely in a lower corner. Repetition
            # of the same bytes elsewhere (body, header, background) is not evidence.
            if not (0 < w <= .2 * size.cx and 0 < h <= .1 * size.cy
                    and 0 <= x <= size.cx - w and .88 * size.cy <= y <= size.cy - h
                    and y + h >= .94 * size.cy and min(x, size.cx - x - w) <= .08 * size.cx):
                continue
            candidates[digest].append((page.source_index, block.source_block_id, box))
    pages = {}
    for digest, occurrences in candidates.items():
        if len({index for index, _, _ in occurrences}) < 2:
            continue
        for index, sid, box in occurrences:
            pages.setdefault(str(index), {})[sid] = dict(element_id=_whole_page_element_id(sid),
                                                         asset_digest=digest, emu=box)
    if pages:
        return dict(version=VERSION, manifest_digest=manifest.manifest_digest,
                    size=[size.cx, size.cy], pages=pages)


def _bound_digest(snapshot):
    binding = snapshot.get("source_template_binding")
    if binding is not None:
        return binding.get("manifestDigest")
    if (snapshot.get("skill_fixed_header") and snapshot.get("source_design_base")
            and not snapshot.get("svg_template")):
        return snapshot.get("skill_footer_manifest_digest")
    return None


def freeze_footer_policy(snapshot, manifest):
    policy = _document_policy(manifest)
    if policy:
        if _bound_digest(snapshot) != manifest.manifest_digest:
            raise ValueError("svg_source_footer_manifest_mismatch")
        snapshot[POLICY] = policy
    else:
        snapshot.pop(POLICY, None)


def _placements(policy, page_index, width, height):
    if policy is None:
        return {}
    if policy.get("version") != VERSION:
        raise ValueError("svg_source_footer_policy_invalid")
    cx, cy = policy["size"]
    result = {}
    for sid, item in policy["pages"].get(str(page_index), {}).items():
        x, y, w, h = item["emu"]
        left, top = round(x * width / cx), round(y * height / cy)
        box = dict(x=left, y=top, width=round((x+w) * width / cx) - left,
                   height=round((y+h) * height / cy) - top)
        if min(box["width"], box["height"]) < 1:
            raise ValueError("svg_source_footer_size_invalid")
        result[sid] = dict(element_id=item["element_id"], asset_digest=item["asset_digest"], box=box)
    return result


def footer_boxes(manifest, page_index: int, *, width: int, height: int) -> dict[str, dict[str, int]]:
    placements = _placements(_document_policy(manifest), page_index, width, height)
    return {sid: value["box"] for sid, value in placements.items()}


def frozen_footer_boxes(snapshot, page_index, *, width, height):
    placements = _placements(snapshot.get(POLICY), page_index, width, height)
    return {sid: value["box"] for sid, value in placements.items()}


def check_footer_pin(snapshot, page_index, receipt):
    """Require the snapshot's proof at composition and export, including on replay."""
    policy = snapshot.get(POLICY)
    expected = None
    if policy is not None:
        if policy["manifest_digest"] != (snapshot.get("source_template_binding") or {}).get("manifestDigest"):
            raise ValueError("svg_source_footer_manifest_mismatch")
        canvas = receipt.get("canvas") or {}
        if not all(isinstance(canvas.get(key), (int, float)) for key in ("width", "height")):
            raise ValueError("svg_source_footer_canvas_invalid")
        expected = _placements(policy, page_index, canvas["width"], canvas["height"]) or None
    if receipt.get(RECEIPT) != expected:
        raise ValueError("svg_source_footer_pin_mismatch")


def _attributes(item, slot):
    return dict(id=item["element_id"], href=slot, preserveAspectRatio="xMidYMid meet",
                **{key: str(value) for key, value in item["box"].items()})


def _footer_dividers(root, placements):
    """Only remove a bare separator when both adjacent logos leave the group."""
    pinned = {item["element_id"] for item in placements.values()}
    for group in root.iter("{http://www.w3.org/2000/svg}g"):
        if len(group) != 3 or group.attrib or (group.text or "").strip():
            continue
        left, line, right = group
        if (line.tag != "{http://www.w3.org/2000/svg}line" or len(line)
                or set(line.attrib) - {"x1", "x2", "y1", "y2", "stroke", "stroke-width", "fill"}
                or any((child.tail or "").strip() for child in group)
                or any(im.tag != IMAGE or im.get("id") not in pinned or "transform" in im
                       for im in (left, right))):
            continue
        try:
            x, x2, y, y2 = (float(line.attrib[k]) for k in ("x1", "x2", "y1", "y2"))
            lx, ly, lw, lh = (float(left.attrib[k]) for k in ("x", "y", "width", "height"))
            rx, ry, rw, rh = (float(right.attrib[k]) for k in ("x", "y", "width", "height"))
        except (KeyError, ValueError, TypeError):
            continue
        if (x == x2 and lx + lw < x < rx and rx - lx - lw < min(lw, rw)
                and max(ly, ry) <= min(y, y2) < max(y, y2) <= min(ly + lh, ry + rh)):
            yield group, line


def pin_footer_images(root, snapshot, manifest, page_index, bindings, width, height):
    if POLICY not in snapshot:
        return None
    policy = snapshot[POLICY]
    if (not policy or policy != _document_policy(manifest)
            or _bound_digest(snapshot) != manifest.manifest_digest):
        raise ValueError("svg_source_footer_policy_invalid")
    placements = _placements(policy, page_index, width, height)
    if not placements:
        return None
    parents = {child: parent for parent in root.iter() for child in parent}
    images = {b["source_id"]: b for b in bindings if b["kind"] == "image"}
    dividers = (list(_footer_dividers(root, placements))
                if snapshot.get("source_footer_dividers") == "paired-logos/v1" else [])
    for sid, item in placements.items():
        binding = images.get(sid)
        if not binding or binding["element_id"] != item["element_id"]:
            raise ValueError("svg_source_footer_binding_invalid")
        slot = binding["slot_id"]
        matches = [node for node in parents if node.get("id") == item["element_id"]
                   or node.tag == IMAGE and node.get("href") == slot]
        if (len(matches) != 1 or matches[0].tag != IMAGE or matches[0].get("href") != slot
                or matches[0].get("id") != item["element_id"] or len(matches[0])):
            raise ValueError("svg_source_footer_occurrence_invalid")
        # Move the actual occurrence out of authored transforms, clips and
        # opacity groups. Never create a second image or retarget its slot.
        node = matches[0]
        parents[node].remove(node)
        node.attrib = _attributes(item, slot)
        root.append(node)
    for group, line in dividers:
        group.remove(line)
    return placements


def verify_footer_images(root, receipt, manifest, page_index):
    if RECEIPT not in receipt:
        return
    expected = _placements(_document_policy(manifest), page_index, **receipt["canvas"])
    if (not expected or expected != receipt[RECEIPT] or root.get("transform")
            or float(root.get("opacity", "1")) != 1):
        raise ValueError("svg_source_footer_receipt_invalid")
    images = {b["source_id"]: b for b in receipt["bindings"] if b["kind"] == "image"}
    for sid, item in expected.items():
        binding = images.get(sid)
        if not binding or binding["element_id"] != item["element_id"]:
            raise ValueError("svg_source_footer_binding_invalid")
        slot = binding["slot_id"]
        nodes = [n for n in root.iter(IMAGE) if n.get("href") == slot]
        if len(nodes) != 1 or nodes[0] not in root or nodes[0].attrib != _attributes(item, slot):
            raise ValueError("svg_source_footer_position_invalid")
    _verify_image_clearance(root, expected)


def _verify_image_clearance(root, placements):
    from models.svg_template_frame import FrameRect
    from services.svg_contract import _numbers
    from services.svg_templates.frame_composition import _intersects

    pinned = {item["element_id"]: FrameRect(**item["box"]) for item in placements.values()}

    def visit(node, x, y):
        transform = node.get("transform")
        if transform:
            values = _numbers(transform.removeprefix("translate(").removesuffix(")"))
            x += values[0]
            y += values[1] if len(values) > 1 else 0
        if node.tag == IMAGE:
            box = FrameRect(x=x + float(node.get("x")), y=y + float(node.get("y")),
                            width=float(node.get("width")), height=float(node.get("height")))
            if any(_intersects(box, other) for key, other in pinned.items() if key != node.get("id")):
                raise ValueError("svg_source_footer_overlap")
        for child in node:
            visit(child, x, y)

    visit(root, 0, 0)


def verify_footer_frame(receipt, frame):
    placements = receipt.get(RECEIPT)
    if not placements:
        return
    from models.svg_template_frame import FrameRect
    from services.svg_templates.frame_composition import _intersects, trusted_frame_images

    assets = set(trusted_frame_images(frame).values())
    for item in placements.values():
        if item["asset_digest"] in assets:
            raise ValueError("svg_source_footer_duplicate_frame_image")
        box = FrameRect(**item["box"])
        if any(_intersects(box, element.bounds) for element in frame.elements if element.layer == "foreground"):
            raise ValueError("svg_source_footer_frame_overlap")


def partition_footer_paint(snapshot, context, frame, bounds, owners, failures):
    """Partition only measured, pinned images. All other paint stays under body rules."""
    if POLICY not in snapshot:
        return bounds, owners
    from services.svg_templates.frame_composition import _intersects

    canvas = frame.source_canvas
    placements = _placements(snapshot[POLICY], context["page_index"], canvas.width_px, canvas.height_px)
    pending = {item["element_id"]: item["box"] for item in placements.values()}
    body_bounds, body_owners, footer = [], [], []
    for box, node in zip(bounds, owners, strict=True):
        target = pending.pop(node.get("id"), None) if node.tag == IMAGE else None
        if target is None:
            body_bounds.append(box)
            body_owners.append(node)
            continue
        if any(node.get(k) != str(v) or abs(getattr(box, k) - v) > .5 for k, v in target.items()):
            failures.append({"kind": "svg_source_footer_position_invalid"})
        footer.append(box)
    if pending:
        failures.append({"kind": "svg_source_footer_measurement_missing"})
    occupied = body_bounds + [item.bounds for item in frame.elements if item.layer == "foreground"]
    for box in footer:
        if any(_intersects(box, other) for other in occupied):
            failures.append({"kind": "svg_source_footer_overlap"})
        occupied.append(box)
    return body_bounds, body_owners
