"""Conservative source-object cleanup and native fixed-text normalization."""

from copy import deepcopy
from dataclasses import dataclass

from lxml import etree


_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_MAX_BODY_BYTES = 32768
_MAX_RUNS = 100
NORMALIZATION_RULE_CODE = "native_fixed_text_remove_empty_u_fill_tx_v1"


def template_cleanup_receipts(context, ancestry, *, source_digest, protected_refs=(), selections=(), candidates=None):
    """Classify top-level shapes before extraction, without editing source XML.

    No SVG is pruned: definitions, inherited paint, clips and raster groups stay
    owned by the existing compiler. A visible band/box needs an exact reviewed
    selection. An absent fill, an empty-band warning or an empty text slot is
    never deletion authority. Groups are deliberately retained as a unit.
    """
    from models.svg_template_frame import (SvgTemplateCleanupCandidate, SvgTemplateCleanupSelection,
                                           SvgTemplateCleanupReceipt)
    from services.source_content.pptx_extraction_constants import NS, R_NS
    from services.source_content.pptx_typography import placeholder_of
    from services.svg_templates.frame_ooxml import shape_bounds, shape_id, xml_digest

    requested = {}
    for value in selections:
        selection = SvgTemplateCleanupSelection.model_validate(value)
        ref = selection.source_part + "#" + selection.shape_id
        if ref in requested or selection.source_digest != source_digest:
            raise ValueError("svg_template_cleanup_selection_stale")
        requested[ref] = selection
    protected = set(protected_refs)
    receipts = {}
    for part in ancestry:
        root = context.root(part)
        slide_root = context.root(ancestry[0])
        layout_part = next((value for value in ancestry if "/slideLayouts/" in value), None)
        if (part != ancestry[0] and slide_root.get("showMasterSp", "1") in {"0", "false"}
                or "/slideMasters/" in part and layout_part
                and context.root(layout_part).get("showMasterSp", "1") in {"0", "false"}):
            continue
        tree = root.find("p:cSld/p:spTree", NS)
        if tree is None:
            continue
        # Connectors, animations and other shape references must keep their
        # targets. IDs in cNvPr are declarations, not references.
        referenced = {value for node in root.iter() if isinstance(node.tag, str)
                      for key, value in node.attrib.items()
                      if etree.QName(key).localname in {"spid", "spId", "id"}
                      and node.tag != _P + "cNvPr"}
        for shape in tree:
            if shape.tag != _P + "sp":
                continue
            identity = shape_id(shape)
            ref = part + "#" + identity
            selection = requested.get(ref)
            # Placeholders may inherit text or acquire it during generation.
            # Even a currently blank header or a referenced invisible object
            # must keep its identity and geometry.
            safe = (ref not in protected and identity not in referenced
                    and placeholder_of(shape) is None
                    and not any(node.text for node in shape.findall(".//a:t", NS))
                    and not shape.findall(".//a:fld", NS)
                    and not shape.findall(".//a:blip", NS)
                    and not shape.findall(".//a:buChar", NS)
                    and not shape.findall(".//a:buAutoNum", NS)
                    and not any(key.startswith("{" + R_NS + "}") for node in shape.iter() for key in node.attrib)
                    and all(child.tag in {_P + name for name in ("nvSpPr", "spPr", "style", "txBody")}
                            for child in shape)
                    and not shape.findall(".//a:hlinkClick", NS)
                    and not shape.findall(".//a:hlinkMouseOver", NS))
            properties = shape.find("p:spPr", NS)
            if not safe or properties is None:
                if selection is not None:
                    raise ValueError("svg_template_cleanup_protected_shape")
                continue
            try:
                bounds = shape_bounds(shape, context.typography, part, context.scale)
            except ValueError:
                bounds = None
            geometry = properties.find("a:prstGeom", NS)
            eligible = (geometry is not None and geometry.get("prst") in {"rect", "roundRect"}
                        and bounds is not None and bounds.width > 0 and bounds.height > 0
                        and not (bounds.width >= context.canvas.width_px - 1
                                 and bounds.height >= context.canvas.height_px - 1))
            if eligible and candidates is not None and len(candidates) < 2000:
                candidates.append(SvgTemplateCleanupCandidate(source_digest=source_digest,
                    source_part=part, shape_id=identity, shape_digest=xml_digest(shape),
                    bounds=bounds, geometry=geometry.get("prst")))
            if selection is not None:
                if selection.shape_digest != xml_digest(shape):
                    raise ValueError("svg_template_cleanup_selection_stale")
                # Keep page backgrounds and actual text/image objects. The
                # reviewed removable object can underlay an independent header
                # slot; omitting its paint does not move or delete that slot.
                if not eligible:
                    raise ValueError("svg_template_cleanup_role_invalid")
                reason = selection.role
            else:
                # Explicit noFill on both local paint channels proves absence;
                # missing values could inherit paint. Effects and extension
                # rendering remain outside this small automatic contract.
                effect = shape.find("p:style/a:effectRef", NS)
                allowed = {_A + name for name in ("xfrm", "prstGeom", "custGeom", "noFill", "ln")}
                if (properties.find("a:noFill", NS) is None
                        or properties.find("a:ln/a:noFill", NS) is None
                        or any(child.tag not in allowed for child in properties)
                        or (effect is not None and effect.get("idx") != "0")
                        or shape.findall(".//a:extLst", NS)
                        or shape.findall(".//p:extLst", NS)
                        or any(child.tag not in {_A + "noFill", _A + "prstDash", _A + "headEnd", _A + "tailEnd"}
                               for child in properties.find("a:ln", NS))):
                    continue
                reason = "proven_nonrendering"
            receipts[ref] = SvgTemplateCleanupReceipt(source_digest=source_digest,
                source_part=part, shape_id=identity, shape_digest=xml_digest(shape),
                reason=reason, bounds=bounds)
    if not requested.keys() <= receipts.keys():
        raise ValueError("svg_template_cleanup_shape_unknown")
    return receipts


@dataclass(frozen=True, slots=True)
class NativeFixedTextNormalizationReceipt:
    """Text-free evidence of the single normalization rule applied."""

    rule_code: str
    removal_count: int


def _check_bounds(tx_body: etree._Element) -> None:
    if not isinstance(tx_body, etree._Element) or tx_body.tag != _P + "txBody":
        raise ValueError("Expected a native text body")

    # Bound traversal and string sizes before serialization or copying. Namespace
    # events count declarations once, rather than repeatedly counting inherited maps.
    characters = 0
    events = 0
    children = 0
    runs = 0
    for event, item in etree.iterwalk(
        tx_body, events=("start", "end", "start-ns", "comment", "pi")
    ):
        events += 1
        if events > _MAX_BODY_BYTES:
            raise ValueError("Native text body exceeds normalization bounds")
        if event == "end":
            continue
        if event == "start-ns":
            values = item
        else:
            if event == "start" and item.tag == _A + "r":
                runs += 1
                if runs > _MAX_RUNS:
                    raise ValueError("Native text body exceeds normalization bounds")
            values = (item.text, item.tail)
        for value in values:
            characters += len(value or "")
            if characters > _MAX_BODY_BYTES:
                raise ValueError("Native text body exceeds normalization bounds")
        if event == "start":
            children += len(item)
            if (
                children > _MAX_BODY_BYTES
                or len(item.tag) > _MAX_BODY_BYTES
                or len(item.attrib) > _MAX_BODY_BYTES
            ):
                raise ValueError("Native text body exceeds normalization bounds")
            characters += len(item.tag.rsplit("}", 1)[-1])
            for name, value in item.attrib.items():
                if len(name) > _MAX_BODY_BYTES:
                    raise ValueError("Native text body exceeds normalization bounds")
                characters += len(name.rsplit("}", 1)[-1]) + len(value)
                if characters > _MAX_BODY_BYTES:
                    raise ValueError("Native text body exceeds normalization bounds")

    if len(etree.tostring(tx_body, encoding="utf-8", with_tail=False)) > _MAX_BODY_BYTES:
        raise ValueError("Native text body exceeds normalization bounds")


def normalize_native_fixed_text_body(
    tx_body: etree._Element,
) -> tuple[etree._Element, NativeFixedTextNormalizationReceipt]:
    """Copy a body and remove only redundant empty run underline-fill markers.

    The caller validates the original native record and the normalized output.
    Inputs outside the bounded native contract fail before any copy is modified.
    """
    _check_bounds(tx_body)
    body = deepcopy(tx_body)
    removal_count = 0
    for paragraph in body:
        if paragraph.tag != _A + "p":
            continue
        for run in paragraph:
            if run.tag != _A + "r" or len(run) != 2:
                continue
            properties, text = run
            if (
                properties.tag != _A + "rPr"
                or text.tag != _A + "t"
                or len(text) != 0
                or properties.get("u") != "none"
            ):
                continue
            candidates = [child for child in properties if child.tag == _A + "uFillTx"]
            if len(candidates) != 1:
                continue
            candidate = candidates[0]
            if (
                candidate.attrib
                or len(candidate)
                or (candidate.text or "").strip()
                or (candidate.tail or "").strip()
            ):
                continue
            # lxml removal discards the tail; retain it at its original text boundary.
            tail = candidate.tail
            previous = candidate.getprevious()
            if tail:
                if previous is None:
                    properties.text = (properties.text or "") + tail
                else:
                    previous.tail = (previous.tail or "") + tail
            properties.remove(candidate)
            removal_count += 1

    return body, NativeFixedTextNormalizationReceipt(
        rule_code=NORMALIZATION_RULE_CODE, removal_count=removal_count
    )
