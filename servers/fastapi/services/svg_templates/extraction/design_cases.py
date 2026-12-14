"""Select a layout from one already admitted, immutable template projection."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from math import isfinite

from services.generation_core.drivers.svg.visual_intent import source_content_evidence

_MEDIA = {"table", "chart", "image"}
_FLOW = {"flow", "timeline", "architecture"}
_TEXT_FIELDS = ("kicker", "title", "subtitle", "description", "lead", "takeaway", "caption", "date")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def _valid_media(page, kind):
    if kind == "table":
        columns, rows = page.get("columns"), page.get("rows")
        return (isinstance(columns, list) and bool(columns)
                and isinstance(rows, list) and bool(rows)
                and all(isinstance(row, list) and len(row) == len(columns) for row in rows))
    if kind == "chart":
        series = page.get("series")
        return (isinstance(series, list) and bool(series)
                and all(isinstance(item, dict) and isinstance(item.get("label"), str)
                        and type(item.get("value")) in (int, float) for item in series))
    return kind == "image" and isinstance(page.get("imageKey"), str) and bool(page["imageKey"])


def _demand(content, cues):
    """Separate narrative demand from data marks and JSON transport overhead."""
    evidence = source_content_evidence(content)
    basis = evidence["basis"]
    blocks = [b["text"] for b in evidence["blocks"] if b.get("source_kind") not in _MEDIA]
    media = []
    flow = False
    units = 0
    if basis == "source_lines" and content.lstrip().startswith(("{", "[")):
        basis = "unclassified_json"
        blocks = []
    elif basis == "source_lines":
        text = evidence["text"]
        hints = {name for name, pattern in cues.items() if re.search(pattern, text, re.I)}
        flow = "flow" in hints
        media = sorted(hints & _MEDIA)
        # Keyword matches influence ranking but never authorize geometry.
        grid = [line for line in blocks if line.count("|") >= 2]
        if len(grid) >= 3 and all(re.fullmatch(r":?-{2,}:?", cell.strip())
                                  for cell in grid[1].strip().strip("|").split("|")):
            units = len(grid) - 2
            blocks = [line for line in blocks if line.count("|") < 2]
            media = ["table"]
    else:
        try:
            page = json.loads(content, object_pairs_hook=_unique)
        except ValueError:
            page = None
        if basis == "original_source_facts" and isinstance(page, dict):
            facts = page["source_facts"]
            if all(isinstance(f, dict) and f.get("kind") in (*_MEDIA, "text", "shape", "source_note")
                   and isinstance(f.get("data"), dict) for f in facts):
                media = [f["kind"] for f in facts if f["kind"] in _MEDIA]
                units = len(media)
            else:
                basis = "unclassified_json"
        elif isinstance(page, dict) and page.get("type") in (*_MEDIA, *_FLOW, "cards", "cover"):
            kind = page["type"]
            basis = kind
            media = [kind] if kind in _MEDIA else []
            flow = kind in _FLOW
            blocks = [page[k] for k in _TEXT_FIELDS if isinstance(page.get(k), str)]
            items = page.get({"table": "rows", "chart": "series"}.get(kind, "items"))
            if isinstance(items, list):
                units = len(items)
                if kind not in ("table", "chart"):
                    blocks.extend(v for item in items if isinstance(item, dict)
                                  for k, v in item.items() if k in ("title", "body", "detail", "metric")
                                  and isinstance(v, str))
            if kind in _MEDIA and not _valid_media(page, kind):
                basis = "unclassified_json"
        else:
            basis = "unclassified_json"
    return {
        "basis": basis, "families": sorted(set(media)), "media_count": len(media),
        "flow": flow, "units": units, "text_chars": sum(len(b.strip()) for b in blocks),
        "text_blocks": sum(bool(b.strip()) for b in blocks),
    }


def _observed_box(case, demand):
    # Admission samples at most five areas. A unique sampled slot does not
    # prove uniqueness if other non-text objects were omitted.
    if (demand["basis"] in ("source_lines", "unclassified_json")
            or demand["media_count"] != 1 or case.get("fidelity", {}).get("replay") != "passed"):
        return None
    density = case["density"]
    if density["objects"] - density["text_objects"] != 1:
        return None
    areas = [a for a in case["areas"] if a["family"] != "text"]
    if len(areas) != 1 or areas[0]["family"] not in demand["families"]:
        return None
    box = areas[0].get("box")
    if (not isinstance(box, list) or len(box) != 4
            or not all(type(n) in (int, float) and isfinite(n) and 0 <= n <= 1 for n in box)):
        return None
    x, y, w, h = box
    if w > 0 and h > 0 and x + w <= 1 and y + h <= 1:
        return box.copy()
    return None


def select_case(candidates, active, role, content, cues):
    demand = _demand(content, cues)
    wanted = set(demand["families"])
    if demand["text_chars"] or not wanted:
        wanted.add("text")

    def score(case):
        families = set(case["families"])
        observed = case["density"]
        chars = observed["text_chars"]
        blocks = observed["text_objects"]
        flow = any(case["structure"].get(k) for k in ("connector", "row", "column"))
        return {
            "missing_media": len((wanted & _MEDIA) - families),
            "missing_text": int("text" in wanted and "text" not in families),
            "missing_flow": int(demand["flow"] and not flow),
            "empty": int(not case["areas"]),
            "extra_media": len((families & _MEDIA) - wanted),
            "density_delta_bp": round(10000 * abs(chars - demand["text_chars"])
                                      / max(1, chars, demand["text_chars"])),
            "block_delta": abs(blocks - demand["text_blocks"]),
            "different_frame": int(case is not active),
            "page": case["source_page"],
        }

    ranked = [(score(case), case) for case in candidates]
    rank, chosen = min(ranked, key=lambda pair: tuple(pair[0].values()))
    contract = {
        "version": "layout/v1", "source_page": chosen["source_page"],
        "active_page": active["source_page"] if active else None,
        "role_match": chosen["role"] == role, "candidate_count": len(ranked),
        "demand": demand, "observed": deepcopy(chosen["density"]), "rank": rank,
        "matched_families": sorted(wanted.intersection(chosen["families"])),
        "capacity_basis": "observed_only",
    }
    if (chosen is active and chosen["role"] == role
            and not rank["missing_media"] and not rank["extra_media"]):
        box = _observed_box(chosen, demand)
        if box is not None:
            contract["body_box"] = box
    # Never expose the library or copy arbitrary analysis fields to the prompt.
    result = {key: deepcopy(chosen[key]) for key in (
        "role", "source_page", "families", "structure", "density", "fidelity",
        "local_style", "layout_profile",
    ) if key in chosen}
    result["areas"] = ([{"family": demand["families"][0], "box": contract["body_box"].copy()}]
                       if "body_box" in contract else [])
    result["layout_contract"] = contract
    return result
