"""Offline V1 instruction projection. Run with python -I -B, no provider or catalog."""
import argparse
import json
import sys
import traceback
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "servers" / "fastapi"
sys.path.insert(0, str(BACKEND))

from pydantic import ValidationError

from models.generate_presentation_request import GeneratePresentationRequest, uses_registered_source_template
from services.generation_core.authoring.design_skill.prompt import build_design_skill_prompt
from services.svg_design_skill_policy import SKILL_MODE, freeze_skill_policy, validate_skill_selection
from services.svg_templates.body_composition import estimate_tokens
from services.svg_templates.design_instructions import freeze_design_instructions, registration_design_instructions
from utils.hashing import canonical_json_digest, sha256_prefixed


def page_input(path):
    """Accept author page JSON or project archived evidence into signals, without asset reads."""
    model = json.loads(path.read_bytes())
    if "source_content" in model:
        return model
    facts = [
        {"kind": kind, "semantic_role": item.get("source_role"), "data": item}
        for key, kind in (("text_records", "text"), ("tables", "table"),
                          ("charts", "chart"), ("image_occurrences", "image"))
        for item in model[key]
    ]
    if not facts:
        raise ValueError("empty evidence")
    return {"source_content": {"source_authoring_contract": {"version": "svg-source-whole-page/v1"},
                               "source_facts": facts}}


def request_summary(path):
    data = path.read_bytes()
    payload = json.loads(data)
    result = {"request": sha256_prefixed(data), "skill_field": any(
        key in payload for key in ("svgDesignSkillPin", "svg_design_skill_pin"))}
    try:
        req = GeneratePresentationRequest.model_validate_json(data)
    except ValidationError as exc:
        result["invalid"] = [e["type"] for e in exc.errors(include_input=False)]
        return result
    result.update(registered=uses_registered_source_template(req),
                  fast=req.generation_quality == "fast", skill=req.svg_design_skill_pin is not None)
    if not result["skill"]:
        # Only the skill-policy slice, not a reconstruction of the saved template.
        validate_skill_selection({}, req)
        result["no_policy_returns_none"] = build_design_skill_prompt(style_snapshot={}, page={}) is None
    return result


def compare(path, pages):
    data = path.read_bytes()
    text = data.decode("utf-8")
    user = registration_design_instructions({"source": "user", "text": text})
    profile = freeze_design_instructions({}, user)
    raw = profile["design_instructions"]
    if raw["text"] != text:
        raise ValueError("registration drift")
    # Local identity only. Never associate supplied prose with a real published revision.
    pin = {"templateId": "offline-probe", "revision": 1, "digest": profile["digest"]}
    snapshot = {}
    freeze_skill_policy(snapshot, SKILL_MODE, pin=pin, raw=raw)
    rows = []
    for page in pages:
        prompt = build_design_skill_prompt(style_snapshot=snapshot, page=page)
        projected = json.loads(prompt.request_text)
        selected = projected["design_instructions"]
        receipt = prompt.receipt
        if (receipt["input_digest"] != sha256_prefixed(data)
                or receipt["instructions_digest"] != canonical_json_digest(raw)
                or receipt["selected_digest"] != sha256_prefixed(selected.encode())
                or projected["source_content"] != page["source_content"]):
            raise ValueError("projection drift")
        rows.append(dict(selected=receipt["selected_digest"], omitted_chars=len(text)-len(selected),
                         decisions=Counter(x.split(":")[-1] for x in receipt["reasons"]),
                         request_bytes=len(prompt.request_text.encode()), estimate=estimate_tokens(prompt.request_text),
                         forms=projected["design_guidance"]["content_forms"]))
    conflicts = []
    for key in ("design_instructions", "template_design_instructions"):
        try:
            build_design_skill_prompt(style_snapshot=snapshot, page={**pages[0], key: text})
        except ValueError as exc:
            if str(exc) != "svg_design_skill_instructions_conflict":
                raise
            conflicts.append(key)
    return dict(full=sha256_prefixed(data), instructions=canonical_json_digest(raw), chars=len(text),
                size=len(data), estimate=estimate_tokens(text), rejected=conflicts, pages=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--page", type=Path, action="append", required=True)
    parser.add_argument("brief", type=Path, nargs="+")
    args = parser.parse_args()
    pages = [page_input(p) for p in args.page]
    result = {"pages": canonical_json_digest(pages), "briefs": [compare(p, pages) for p in args.brief]}
    if args.request:
        result["history"] = request_summary(args.request)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        frame = traceback.extract_tb(error.__traceback__)[-1]
        sys.exit(f"Probe stopped: {type(error).__name__} in {Path(frame.filename).name}:{frame.lineno}")
