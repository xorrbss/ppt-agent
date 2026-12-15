"""Request-local approved template design, independent of Studio's body layout strategy.

Only metadata() belongs in a document. Re-admit the pinned revision and compare
its fingerprint on replay. The server keeps hydrated frames out of the wire data.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field, replace
import json

from models.document_canvas import DocumentCanvasMetadata
from models.svg_template_frame import SvgTemplateFrameAdaptation
from models.svg_template_pin import TemplatePin
from services.document_canvas import canvas_digest
from services.svg_templates.catalog import admitted_template_version, principal
from services.svg_templates.frame_composition import trusted_frame_images
from services.svg_templates.frame_fonts import bytes_digest, font_validation_scope, matched_font_asset
from services.svg_templates.frame_review import validate_frame_review
from services.svg_templates.storage import load_material
from utils.hashing import canonical_json_bytes, canonical_json_digest, canonical_json_sha256

from .registered_frame import (
    FrameSet, _body_font, _body_region, _lookup_role, body_frame_set, dynamic_plan, optional_field,
    preferred_body_font, validated_package, verified_adaptation,
)
from .registered_roles import NATIVE_ROLES

SCHEMA = "studio-registered-design/v1"
_ROLES = ("cover", "contents", "section", "body", "ending")


@dataclass(frozen=True)
class DesignPackage:
    fingerprint: str
    _description: bytes = field(repr=False)
    _frames: tuple[SvgTemplateFrameAdaptation, ...] = field(repr=False)
    _body: FrameSet | None = field(repr=False)
    _legacy: bool = False

    def describe(self) -> dict:
        """Private, byte-free evidence and constraints. Return a fresh projection."""
        return json.loads(self._description)

    def metadata(self) -> dict:
        data = self.describe()
        return {"schema_version": SCHEMA, "fingerprint": self.fingerprint, **data["identity"]}

    def summary(self) -> dict:
        """Public capability inventory, without source references or template payloads."""
        data = self.describe()
        return {"schema_version": SCHEMA, "fingerprint": self.fingerprint,
                "roles": data["roles"], "body_rules": data["body_rules"]["status"],
                "unavailable_font_count": len(data["unavailable_fonts"])}

    def body_frames(self) -> FrameSet:
        """Reuse the verified original candidates before binding a document and layout policy."""
        if self._body is None:
            raise ValueError("studio_body_frame_missing")
        if self._legacy:
            return self._body
        # Keep the original body sequence intact. Role-aware binding is a
        # separate opt-in by the document's frozen layout policy.
        return replace(self._body, roles=tuple(a for a in self._frames if a.frame.role != "body"))

    def lookup(self, role: str, *, frame_id: str | None = None,
               canvas: DocumentCanvasMetadata | dict | None = None) -> SvgTemplateFrameAdaptation:
        """Approved native frame only. The caller must still bind fields and measure the page."""
        shared = self._body.shared_body_frame_id if self._body else None
        adaptation = _lookup_role(self._frames, role, frame_id=frame_id, shared_body_frame_id=shared)
        if canvas is not None and DocumentCanvasMetadata.model_validate(canvas) != adaptation.target_canvas:
            raise ValueError("studio_frame_canvas_mismatch")
        return adaptation


def _constraints(adaptation, preferred):
    frame = adaptation.frame
    slots = [{"element_id": element.element_id, "key": element.dynamic_key,
              "dependencies": sorted(dependencies),
              "optional": optional_field(element),
              "region": (element.text_region or element.bounds).model_dump(mode="json")}
             for element, dependencies in dynamic_plan(frame)]
    available = {asset.asset_id for asset in frame.font_manifest.assets}
    if any(not set(element.font_asset_ids) <= available for element in frame.elements):
        raise ValueError("studio_frame_font_reference_missing")
    # Native inventory is independent of page-level field and layout checks.
    reason = None
    region = family = None
    faces = {}
    try:
        region = _body_region(frame).model_dump(mode="json")
        family = _body_font(frame, preferred)
        for weight in ("400", "700"):
            face = matched_font_asset(frame.font_manifest, family, weight)
            if face is None:
                raise ValueError("studio_frame_body_font_missing")
            faces[weight] = face.asset_id
    except ValueError as error:
        if str(error) not in {"studio_frame_body_unavailable", "studio_frame_body_font_missing"}:
            raise
        reason = str(error)
    if sum(slot["key"] == "governing" for slot in slots) > 1:
        reason = "studio_frame_governing_ambiguous"
    if any(not s["optional"] and "requirement_id" in s["dependencies"] for s in slots):
        reason = "studio_frame_required_value_unsupported"
    return {
        "frame_id": frame.frame_id, "role": frame.role, "source_page": frame.source_page,
        "source_frame_digest": adaptation.source_frame_digest,
        "adaptation_id": adaptation.adaptation_id, "adaptation_digest": adaptation.digest,
        "frame_digest": frame.digest, "font_manifest_digest": frame.font_manifest.digest,
        "body_region": frame.body_region.model_dump(mode="json"), "usable_region": region,
        "forbidden_regions": [box.model_dump(mode="json") for box in frame.forbidden_regions],
        "font_asset_ids": sorted(available), "body_font": family, "body_face_ids": faces,
        "slots": slots,
        "unavailable_reason": reason,
        "images": trusted_frame_images(frame),
    }


def _images(package, frames):
    # A partially approved package can retain an analysis-wide asset table.
    # Only image bytes occurring in selected frame layers can become identities.
    required = {digest for frame in frames for digest in frame["images"].values()}
    result = {}
    for asset in package.assets:
        if asset.digest not in required:
            continue
        if (asset.digest in result or bytes_digest(base64.b64decode(asset.data_base64, validate=True))
                != asset.digest):
            raise ValueError("studio_design_asset_mismatch")
        result[asset.digest] = asset.model_dump(mode="json", exclude={"data_base64"})
    if required != result.keys() or len({a["asset_id"] for a in result.values()}) != len(required):
        raise ValueError("studio_design_asset_missing")
    return [result[key] for key in sorted(result)]


def _body_observations(package, frames):
    # Aggregate styles may predate partial review. Keep references to approved
    # page evidence only, never promote the whole analysis to an approved rule.
    selected = {frame["source_page"] for frame in frames}
    evidence = {}
    for item in package.body_evidence:
        if item.source_page not in selected:
            continue
        if item.source_page in evidence:
            raise ValueError("studio_design_body_evidence_ambiguous")
        evidence[item.source_page] = {
            "digest": canonical_json_digest(item.model_dump(mode="json")),
            "object_count": len(item.body_shape_ids), "usage": item.usage,
        }
    for frame in frames:
        frame["body_evidence"] = evidence.get(frame["source_page"])


def _body_rules(design, frames):
    """Only selected, replayed cases can supply hints. Never infer replacement rights."""
    if design is None:
        return {"status": "analysis_missing", "cases": []}
    cases = {item["source_page"]: item for item in design["cases"]}
    if len(cases) != len(frames) or len(design["cases"]) != len(frames):
        raise ValueError("studio_design_case_mismatch")
    rules = []
    for frame in frames:
        case = cases.get(frame["source_page"])
        if not case or case["role"] != frame["role"]:
            raise ValueError("studio_design_case_mismatch")
        replay = case.get("fidelity", {}).get("replay", "unverified")
        guidance = {k: case[k] for k in ("structure", "layout_profile", "local_style") if case.get(k)}
        eligible = (frame["role"] == "body" and not frame["unavailable_reason"]
                    and replay == "passed" and bool(case["families"]) and bool(guidance))
        entry = {"frame_id": frame["frame_id"], "role": frame["role"],
                 "case_digest": canonical_json_digest(case), "replay": replay,
                 "families": case["families"], "observed_density": case["density"],
                 "eligible_for_guidance": eligible}
        if eligible:
            # These are normalized observations, not absolute coordinates or mandatory style.
            entry["guidance"] = guidance
        rules.append(entry)
    return {"schema_version": design["schema_version"], "analysis_sha256": design["artifact_sha256"],
            "status": "guidance" if any(r["eligible_for_guidance"] for r in rules) else "no_eligible_cases",
            "cases": rules}


def _roles(frames, shared, *, native=True):
    result = {}
    for role in _ROLES:
        candidates = [item for item in frames if item["role"] == role]
        active = ([item for item in candidates if item["frame_id"] == shared]
                  if role == "body" and shared else candidates)
        if not candidates:
            reason = "approval_missing"
        elif role != "body" and (not native or role not in NATIVE_ROLES):
            reason = "studio_role_not_enabled"
        elif role in NATIVE_ROLES and len(active) != 1:
            reason = "explicit_frame_required"
        elif not any(item["unavailable_reason"] is None for item in active):
            reason = "no_usable_body"
        else:
            reason = None
        result[role] = {"approved_frames": len(candidates),
                        "explicit_frame_required": len(active) > 1,
                        "studio_candidate": reason is None, "reason": reason}
    return result


@font_validation_scope()
def _compile(material, identity, evidence, design, *, guided=False) -> DesignPackage:
    package = validated_package(material)
    ids = tuple(frame.frame_id for frame in package.frames)
    validate_frame_review(package, evidence, selected_frame_ids=ids)
    representative = evidence.get("representative_frame_id")
    if representative is not None and representative not in ids:
        raise ValueError("svg_template_representative_frame_unselected")
    if len({frame.source_page for frame in package.frames}) != len(ids):
        raise ValueError("studio_design_source_page_ambiguous")
    preferred = preferred_body_font(material)
    adaptations = tuple(verified_adaptation(package, frame) for frame in package.frames)
    frames = [_constraints(adaptation, preferred) for adaptation in adaptations]
    _body_observations(package, frames)
    rules = _body_rules(design, frames)
    identity.update(source_digest=package.source_digest, package_digest=package.digest,
                    canvas_digest=canvas_digest(package.source_canvas), body_rules_digest=canonical_json_digest(rules),
                    analysis_package_digest=evidence.get("analysis_package_digest"),
                    review_digest=evidence["digest"], font_manifest_digest=package.font_manifest.digest)
    manifest = package.font_manifest
    description = {
        "schema_version": SCHEMA, "identity": identity, "compiler_version": package.compiler_version,
        "canvas": package.source_canvas.model_dump(mode="json", by_alias=True),
        "shared_body_frame_id": package.shared_body_frame_id, "representative_frame_id": representative,
        "roles": _roles(frames, package.shared_body_frame_id), "frames": frames,
        "fonts": [a.model_dump(mode="json", exclude={"data_base64"}) for a in manifest.assets],
        "unavailable_fonts": [a.model_dump(mode="json", include={"source_family", "source_weight"})
                              for a in package.unavailable_fonts],
        "substitutions": [a.model_dump(mode="json") for a in package.font_substitutions],
        "images": _images(package, frames), "body_rules": rules,
    }
    body = (body_frame_set(package, adaptations, preferred)
            if any(frame.role == "body" for frame in package.frames) else None)
    if guided and body is not None:
        from dataclasses import asdict
        from .body_guidance import approved_guides

        guides = approved_guides(frames, rules, package, material["style_projection"])
        description["body_guidance_v1"] = [asdict(guide) for guide in guides]
        body = replace(body, guides=guides)
    encoded = canonical_json_bytes(description)
    return DesignPackage(bytes_digest(encoded), encoded, adaptations, body)


async def build_design_package(session, pin: dict, version, material: dict, *,
                               expected_fingerprint: str | None = None, guided=False) -> DesignPackage:
    """Reuse server-owned admitted_template_version and load_material results in the same scope."""
    pin = TemplatePin.model_validate(pin, strict=True).model_dump(mode="json", by_alias=True)
    if (version.kind != "framed" or (version.owner_id, version.tenant_id) != principal()
            or pin["templateId"] != str(version.template_id) or version.revision != pin["revision"]
            or version.digest != pin["digest"]):
        raise ValueError("studio_design_pin_mismatch")
    evidence = version.review_evidence
    if not isinstance(evidence, dict) or not evidence.get("frames"):
        raise ValueError("studio_design_approval_missing")
    material_sha256 = version.package["artifact_ref"]["sha256"]
    if await asyncio.to_thread(canonical_json_sha256, material) != material_sha256:
        raise ValueError("studio_frame_material_changed")
    identity = {"template_pin": pin, "material_sha256": material_sha256,
                "version_id": str(version.id), "source_snapshot_id": str(version.source_snapshot_id)}
    design = None
    if "design_extraction" in evidence:
        from services.svg_templates.extraction.admission import admit_design

        # The admission service checks artifact scope, operation, selected pages and replay.
        selection = {**identity, "mode": "template-redesign", "package": material["package"],
                     "style_projection": material["style_projection"]}
        design = await admit_design(session, selection, allow_archived=expected_fingerprint is not None,
                                    layout_profile=True)
        if design is None:
            raise ValueError("studio_design_analysis_missing")
    result = await asyncio.to_thread(_compile, material, identity, evidence, design, guided=guided)
    if expected_fingerprint is not None and result.fingerprint != expected_fingerprint:
        # Earlier packages described opening roles as inventory only. Admit
        # that exact projection for replay, never an arbitrary changed package.
        previous = result.describe()
        previous["roles"] = _roles(previous["frames"], previous["shared_body_frame_id"], native=False)
        encoded = canonical_json_bytes(previous)
        if bytes_digest(encoded) != expected_fingerprint:
            raise ValueError("studio_design_fingerprint_mismatch")
        return replace(result, fingerprint=expected_fingerprint, _description=encoded, _legacy=True)
    return result


async def load_design_package(session, pin: dict, *,
                              expected_fingerprint: str | None = None, guided=False) -> DesignPackage:
    """Rebuild from the exact scoped revision. Only a saved fingerprint permits archived replay."""
    pin = TemplatePin.model_validate(pin, strict=True).model_dump(mode="json", by_alias=True)
    version = await admitted_template_version(session, pin, allow_archived=expected_fingerprint is not None)
    if version.kind != "framed":
        raise ValueError("studio_design_frame_approval_missing")
    material = await load_material(session, version)
    return await build_design_package(session, pin, version, material,
                                      expected_fingerprint=expected_fingerprint, guided=guided)
