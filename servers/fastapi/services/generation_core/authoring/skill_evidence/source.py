"""Aggregate source receipts without exposing slide content or granting admission."""

from collections import Counter
from collections.abc import Mapping, Sequence
import re
from xml.etree.ElementTree import ParseError

from services.source_content.contracts import SourceContentManifest, SourceContentUnit
from services.svg_source_layout import ValidatedSourcePages, _cells


def _inventory(unit: SourceContentUnit):
    """Count occurrences, not unique strings/assets or the number of SVG fragments."""
    counts = Counter()
    identities = []
    for block in unit.blocks:
        if block.kind == "source_note":
            continue
        counts[block.kind] += 1
        if block.kind == "table":
            for row, col, _, _, cell in _cells(block)[1]:
                cell_id = cell.get("sourceCellId", f"{block.source_block_id}:row:{row}:column:{col}")
                identities.append(("table_cell", cell_id))
                counts["table_cell"] += 1
        else:
            identities.append((block.kind, block.source_block_id))
            if block.kind == "chart":
                counts["chart_value"] += sum(len(s["values"]) for s in block.payload["series"])
    return counts, identities


def _missing_bindings(identities, receipt):
    # Hints for rejected pages only. A present ID never proves content or placement.
    bindings = receipt.get("bindings") if isinstance(receipt, dict) else None
    present = set()
    if isinstance(bindings, list):
        for item in bindings:
            if (isinstance(item, dict) and isinstance(item.get("kind"), str)
                    and isinstance(item.get("source_id"), str)):
                present.add((item["kind"], item["source_id"]))
    return dict(Counter(kind for kind, sid in identities if (kind, sid) not in present))


def _page_evidence(checker, unit, index, payload):
    svg = payload.get("svg_content") if isinstance(payload, Mapping) else None
    receipt = payload.get("source_preservation") if isinstance(payload, Mapping) else None
    page = {"page_index": index, "receipt_verified": False}
    try:
        counts, identities = _inventory(unit)
        page["expected"] = dict(counts)
        if payload is None:
            raise ValueError("svg_source_page_missing")
        if not isinstance(svg, str) or not svg:
            raise ValueError("svg_source_output_missing")
        if not isinstance(receipt, dict) or not receipt:
            raise ValueError("svg_source_receipt_missing")
        if checker.verify_receipt(svg, receipt, index) is not True:
            raise ValueError("svg_source_receipt_invalid")
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, ParseError) as exc:
        code = str(exc).partition(":")[0]
        page["error"] = (code if isinstance(exc, ValueError) and re.fullmatch(r"svg_[a-z0-9_]+", code)
                         else "svg_source_evidence_invalid")
        if "expected" in page:
            page["missing_bindings"] = _missing_bindings(identities, receipt)
        return page

    # The verifier already proved coverage against this exact manifest, page and SVG.
    # Composed headers contain another body receipt. Never count the body twice or
    # subtract matching frame text from source obligations.
    header = receipt.get("common_header_composition")
    body = header["body_receipt"] if header else receipt
    page.update(receipt_verified=True, page_digest=body["page_digest"], svg_digest=receipt["svg_digest"])
    page["witnesses"] = {
        "native_table_groups": len(body.get("native_tables") or ()),
        "native_chart_groups": len(body.get("source_native_charts") or ()),
        "whole_page_native_groups": len(body.get("whole_page_native_groups") or ()),
        "common_header_pages": int(bool(header)),
        "system_furniture_pages": int(bool((body.get("system_furniture") or {}).get("element_ids"))),
    }
    return page


def summarize_source_evidence(
    manifest: SourceContentManifest,
    payloads: Sequence[Mapping | None],
    *,
    page_indices: Sequence[int] | None = None,
) -> dict:
    """Compare ordered generation payloads to an admitted source manifest.

    Pass original zero-based indices for an ordered subset and None for a lost
    output. Never infer source order from untrusted receipts. Counts in verified
    include only entire pages accepted by the existing source verifier. Original
    PPTX group inventory is separate from SVG witnesses. Neither establishes
    visual grouping, rendered quality or export fidelity.
    """
    indices = tuple(range(len(manifest.units)) if page_indices is None else page_indices)
    if (not indices or any(type(i) is not int or not 0 <= i < len(manifest.units) for i in indices)
            or list(indices) != sorted(set(indices))):
        raise ValueError("svg_source_page_selection_invalid")

    checker = ValidatedSourcePages(manifest)
    groups = Counter(item.source_unit_id for item in manifest.inventory_objects
                     if item.object_type == "slide_object" and item.classification == "supported_group")
    pages = []
    expected, verified, witnesses = Counter(), Counter(), Counter()
    verified_pages = 0
    for position, index in enumerate(indices):
        unit = manifest.units[index]
        payload = payloads[position] if position < len(payloads) else None
        page = _page_evidence(checker, unit, index, payload)
        page["source_group_count"] = groups[unit.source_unit_id]
        pages.append(page)
        expected.update(page.get("expected", {}))
        if page["receipt_verified"]:
            verified_pages += 1
            verified.update(page["expected"])
            witnesses.update(page["witnesses"])

    return {
        "receipt_verified": verified_pages == len(indices) == len(payloads),
        "expected_pages": len(indices),
        "output_pages": sum(payload is not None for payload in payloads),
        "extra_pages": max(0, len(payloads) - len(indices)),
        "verified_pages": verified_pages,
        "expected": dict(expected),
        "verified": dict(verified),
        "witnesses": dict(witnesses),
        "source_group_count": sum(page["source_group_count"] for page in pages),
        "pages": pages,
    }
