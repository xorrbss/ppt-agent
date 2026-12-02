"""Conservative, bounded normalization of native fixed-text DrawingML."""

from copy import deepcopy
from dataclasses import dataclass

from lxml import etree


_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_MAX_BODY_BYTES = 32768
_MAX_RUNS = 100
NORMALIZATION_RULE_CODE = "native_fixed_text_remove_empty_u_fill_tx_v1"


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
