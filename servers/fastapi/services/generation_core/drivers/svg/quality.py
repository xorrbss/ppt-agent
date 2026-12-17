"""The SVG driver's deck quality pass: per-page classification and advisory.

Runs once every page has an outcome and before publication. Each page is
reported as a :class:`PageOutcome`, classified by the shared rule
(``generation_core/quality/page_outcome.py``), and the classification is
written back into that page's checkpoint quality, so a resumed attempt and
the published receipt read the same verdict. The deck then gets one
contact-sheet vision advisory over the page renders when the runtime profile
asks for it. Frozen requests retain that optional behaviour; the fresh quality
policy requires complete, source-bound design evidence before publication.
"""
from __future__ import annotations
from copy import deepcopy

import base64
import asyncio
import struct
from collections.abc import Mapping

from services.generation_core.quality.advisory_record import advisory_record, content_digest, record_matches
from services.generation_core.quality.review_coverage import review_coverage
from services.generation_core.quality.vision_advisory_prompt import (
    DESIGN_AXES, DESIGN_LOCAL_AXES, DESIGN_PRINCIPLES_VERSION, is_design_review_version,
    baseline_review_active, baseline_design_principles_digest,
    axis_review_active, review_prompt_version,
)
from services.generation_core.quality.page_outcome import (
    PageOutcome, classify_page_outcomes, deck_quality_summary,
)
from utils.hashing import sha256_hex
from services.generation_core.drivers.svg.composition_observation import observe_svg_deck_composition


#: Payload key of the flag publication's design review puts on a page
#: (``terminal_slide_flag_only.flagged_entry`` shape). Only publication writes
#: it; the receipt keeps it as it keeps ``terminal``.
REVIEW_FLAG_KEY = "review_flag"
DESIGN_REASON_PREFIX = "design:"
DESIGN_UNREVIEWED_REASON = DESIGN_REASON_PREFIX + "unreviewed"


def _page_flag(payload):
    terminal, review = payload.get("terminal"), payload.get(REVIEW_FLAG_KEY)
    if isinstance(terminal, Mapping) and isinstance(review, Mapping):
        from services.generation_core.quality.flag_classification import merge_flag_reasons
        # The terminal entry stays the page's record; the review adds its reason.
        return merge_flag_reasons(terminal, *(review.get("reasons") or [review.get("reason")]))
    return terminal or review


def page_outcome(index: int, payload: dict) -> PageOutcome:
    quality = payload.get("quality") or {}
    return PageOutcome(
        index=index, source_format="svg", source=payload.get("svg_content") or "",
        png_path=payload.get("png_path"), quality=quality,
        attempts=sum(a.get("kind") != "local" for a in payload.get("attempts", [])),
        failures=tuple(item for item in quality.get("failures", []) if isinstance(item, dict)),
        verified=quality.get("verified") is True, flag=_page_flag(payload))


def _quality_policy(snapshot):
    from services.svg_authoring_profile import read_quality_recovery_policy
    return read_quality_recovery_policy(snapshot or {})


def _record_classification(pages, outcomes, composition=None):
    for outcome, (payload, _) in zip(outcomes, pages, strict=True):
        payload["quality"] = {**payload["quality"], "classification": outcome.classification,
                              "verified": outcome.verified,
                              **({"compositionObservation": composition["pages"][outcome.index]}
                                 if composition is not None else {})}
        if outcome.flag is not None:
            payload["flag"] = dict(outcome.flag)


def _render_review(payload):
    """Report only the selected render, never failed attempts or sparse-page heuristics."""
    from services.svg_contract import source_digest

    if _failure_placeholder(payload):
        return {"failurePlaceholder": 1}
    svg = payload.get("svg_content")
    quality = payload.get("quality") or {}
    if not svg or quality.get("source_digest") != source_digest(svg):
        return {}
    issues = {}
    for failure in quality.get("failures") or ():
        if not isinstance(failure, Mapping):
            continue
        kind = failure.get("kind")
        if kind in ("text_clipped", "text_off_canvas"):
            issues["textClipping"] = issues.get("textClipping", 0) + 1
        elif kind == "text_overlap":
            issues["textOverlap"] = len(failure.get("pairs") or ()) or 1
        elif kind == "text_hidden":
            issues["hiddenText"] = issues.get("hiddenText", 0) + 1
    paint = quality.get("source_paint_occlusion") or {}
    if paint.get("status") == "occluded" and paint.get("collisions"):
        issues["paintOcclusion"] = len(paint["collisions"])
    collapsed = (quality.get("body_contrast") or {}).get("collapsed")
    if collapsed:
        issues["collapsedContrast"] = len(collapsed)
    return issues


async def classify_pages(pages, *, job, checkpoint, snapshot=None) -> dict[str, object]:
    """Classify every page in place and persist it; return the deck summary."""

    outcomes = classify_page_outcomes([page_outcome(i, payload) for i, (payload, _) in enumerate(pages)])
    composition = observe_svg_deck_composition(
        pages, **({"quality_policy": True} if snapshot and _quality_policy(snapshot) else {}))
    if snapshot and snapshot.get("peer_layout_policy"):
        from services.generation_core.authoring.design_skill.peer_layout import (
            COMPONENT_POLICIES, DENSITY_POLICIES, POLICY, SUPPORTED, observe_peers,
        )
        from services.generation_core.authoring.design_skill.deck_rules import strip_outliers
        from services.generation_core.authoring.design_skill.peer_components import dense_pages
        if snapshot["peer_layout_policy"] in SUPPORTED:
            dense = dense_pages(pages) if snapshot["peer_layout_policy"] in COMPONENT_POLICIES else set()
            current = snapshot["peer_layout_policy"] == POLICY
            strips = strip_outliers(pages, snapshot.get("skill_fixed_header")) if current else set()
            for index, (payload, _) in enumerate(pages):
                receipt = payload.get("source_preservation") or {}
                bindings = receipt.get("bindings") if snapshot["peer_layout_policy"] in DENSITY_POLICIES else ()
                issues = observe_peers(payload.get("svg_content") or "", bindings=bindings,
                                       flat=current, receipt=receipt)
                if current:
                    issues.update(_render_review(payload))
                if index in strips:
                    issues["closingStrip"] = 1
                if index in dense:
                    issues["density"] = 1
                if issues:
                    composition["pages"][index]["peerLayoutReview"] = issues
    _record_classification(pages, outcomes, composition)
    for outcome, (payload, _) in zip(outcomes, pages, strict=True):
        await checkpoint(job, outcome.index, payload=payload)
    return {**deck_quality_summary(outcomes), "compositionObservation": composition}


def with_vision_review_receipt(summary, pages, advisory) -> dict[str, object]:
    """``summary`` with the deck's vision review instrumentation (calls, cost, axes, redesigns)."""

    from services.generation_core.drivers.svg.review_instrumentation import vision_review_receipt
    from services.provider_usage_instrumentation import active_provider_operation_usage

    return {**(summary or {}), "visionReview": vision_review_receipt(
        pages, advisory, operation_usage=active_provider_operation_usage())}


def with_chart_advisories(summary, pages) -> dict[str, object]:
    """``summary`` with the pages each advisory chart check named (never a flag)."""

    from services.generation_core.drivers.svg.bar_proportion import ADVISORY_KIND

    flagged = [index for index, (payload, _) in enumerate(pages)
               if any(isinstance(item, Mapping) and item.get("kind") == ADVISORY_KIND
                      for item in ((payload.get("quality") or {}).get("advisories") or []))]
    return {**(summary or {}), "chartAdvisories": {ADVISORY_KIND: flagged}}


def reclassify_pages(pages, *, summary=None) -> dict[str, object]:
    """``classify_pages`` again, in place, after publication added page flags.

    The flags publication adds are derived from evidence the checkpoint already
    holds, so nothing is persisted here; the composition observation the deck
    pass recorded is kept as it was.
    """

    outcomes = classify_page_outcomes([page_outcome(i, payload) for i, (payload, _) in enumerate(pages)])
    _record_classification(pages, outcomes)
    return {**(summary or {}), **deck_quality_summary(outcomes)}


async def deck_advisory(ctx, pages, *, job, read_png, run_advisory, round_ordinal: int | None = None,
                        final_selected=False, source_evidence=None):
    """One vision advisory over the deck's renders, bound to their digests."""

    profile = getattr(ctx, "runtime_profile", None)
    policy = _quality_policy(getattr(ctx, "snapshot", {}))
    if any(payload.get("cached_author_render") for payload, _ in pages):
        if not all(payload.get("cached_author_render") for payload, _ in pages):
            raise ValueError("svg_cached_author_render_mixed_deck")
        # The existing advisory is optional and never gates publication.
        # A zero-provider recovery cannot invoke it.
        digests = [sha256_hex((payload.get("svg_content") or "").encode())
                   for payload, _ in pages]
        return advisory_record({"skipped": "zero_provider_cached_author_recovery"}, digests)
    from services.svg_authoring_profile import in_generation_review_admitted
    if not in_generation_review_admitted(getattr(ctx, "snapshot", None)):
        # recover_deck publishes a v9 deck without calling here; no path may buy a review for it.
        raise ValueError("svg_in_generation_review_not_admitted")
    if not policy and not getattr(profile, "vision_advisory", False):
        return None
    if policy:
        return await _quality_first_deck_advisory(ctx, pages, job=job, read_png=read_png,
            run_advisory=run_advisory, phase=round_ordinal or 0,
            final_selected=final_selected, source_evidence=source_evidence)
    from services.provider_usage_instrumentation import provider_usage_scope

    renders = [png if png is not None else read_png(payload) for payload, png in pages]
    # Bound to the SVG bytes publication stores, which is what an export reads.
    digests = [sha256_hex((payload.get("svg_content") or "").encode()) for payload, _ in pages]
    if any(not png for png in renders):
        # The sheet numbers what it shows; a missing render would shift every
        # later slide's number, so no advisory is better than a misattributed one.
        return advisory_record({"skipped": "render_missing"}, digests)
    with provider_usage_scope(job_id=job.id if job else None, operation="authored_generation",
                              stage="vqa",
                              attempt_number=job.attempt_number if job else 0, round_ordinal=round_ordinal,
                              **({"workspace_operation_id": job.workspace_operation_id}
                                 if isinstance(getattr(job, "request_payload", None), dict)
                                 and job.request_payload.get("_svg_partial_recovery") else {})):
        vision = await run_advisory(renders, slide_count=len(pages))
    record = advisory_record(vision, digests)
    # Each independently sealed page remains reusable when a later review
    # updates a subset. Legacy v1 record matching ignores this additive field.
    from types import SimpleNamespace
    from services.svg_export_visual_review import split_page_advisories

    slides = [SimpleNamespace(svg_content=payload.get("svg_content") or "",
                              content={"svgReceipt": {**payload, "png_sha256": sha256_hex(png)}})
              for (payload, _), png in zip(pages, renders, strict=True)]
    record["pageAdvisories"] = split_page_advisories(vision, slides, range(len(pages)))
    return record


def _design_context(ctx, pages, *, job, read_png, review_principles_version=None, measurement_evidence=False):
    """Actual selected style/source evidence, without copying unrelated deck SVGs.

    ``measurement_evidence`` derives each page's mandatory evidence from its
    measurement alone (``_measurement_valid``), as a saved review must.
    """
    mandatory = _measurement_valid if measurement_evidence else _candidate_local_valid
    from utils.owner_context import get_current_owner_id, get_current_tenant_id
    from services.generation_core.drivers.svg.quality_recovery import _quality_json_value
    from services.generation_core.drivers.svg.native_requirements import requested_native_data, requirements_revision
    snapshot = _quality_json_value(ctx.snapshot)
    references = snapshot.get("references") or {}
    roles = getattr(ctx, "roles", [])
    examples, seen, examples_by_digest = [], set(), {}
    from services.generation_core.drivers.svg.reference_selection import select_reference_role
    contents = getattr(ctx, "quality_review_contents", [])
    review_roles = list(roles or ["content"])
    page_reference_roles = {}
    page_example_digests = {}
    for index, (payload, _) in enumerate(pages):
        receipt = next((attempt.get("receipt") for attempt in reversed(payload.get("attempts") or [])
                        if isinstance(attempt, Mapping) and isinstance(attempt.get("receipt"), Mapping)
                        and (attempt["receipt"].get("reference_selection")
                             or attempt["receipt"].get("design_example_inputs"))), {})
        selected = receipt.get("reference_selection")
        if selected is None and index < len(contents):
            selected = select_reference_role(snapshot, roles[index] if index < len(roles) else "content",
                                             contents[index], payload.get("visual_intent"))
        if selected:
            chosen = selected.get("reference_roles") or (
                [selected["selected_role"]] if selected.get("selected_role") else [])
            review_roles.extend(chosen)
            page_reference_roles[index] = chosen
        supplied = receipt.get("design_example_inputs")
        if isinstance(supplied, list):
            page_example_digests[index] = sorted({item["digest"].removeprefix("sha256:") for item in supplied
                if isinstance(item, Mapping) and isinstance(item.get("digest"), str)})
    for role in dict.fromkeys(review_roles):
        actual_role = role if references.get(role) else "content"
        for example in references.get(actual_role) or []:
            data_url = example.get("data_url")
            if not isinstance(data_url, str):
                continue
            # Digest the actual admitted image, never a model-provided hash.
            _, encoded = data_url.split(",", 1)
            digest = sha256_hex(base64.b64decode(encoded, validate=True))
            if digest not in seen:
                record = dict(role=actual_role, roles=[actual_role], data_url=data_url, digest=digest)
                examples.append(record)
                examples_by_digest[digest] = record
                seen.add(digest)
            elif actual_role not in examples_by_digest[digest]["roles"]:
                examples_by_digest[digest]["roles"].append(actual_role)
    def design_only(value):
        if isinstance(value, Mapping):
            return {key: design_only(item) for key, item in value.items()
                    if key not in {"data_url", "dataUrl", "svg_content", "svgContent", "references", "diagnostics"}}
        if isinstance(value, (list, tuple)):
            return [design_only(item) for item in value]
        return value
    style_fields = {"style_id", "canvas", "tokens", "common_guidance", "mapped_guidance", "overrides",
                    "art_direction", "composition_guidance", "master_template", "design_pack_template",
                    "composition_mode", "reference_semantics", "design_quality_guidance", "common_header"}
    style = design_only({key: value for key, value in snapshot.items() if key in style_fields
                        and (key != "common_header" or value is not None)})
    header_pages = getattr(ctx, "header_pages", None)
    if "common_header" in style and (not isinstance(header_pages, (list, tuple))
            or len(header_pages) != len(pages)
            or any(not isinstance(binding, Mapping) for binding in header_pages)):
        raise ValueError("svg_common_header_review_binding_missing")
    source_pages = []
    from services.svg_templates.review_context import template_review_page
    from services.svg_templates.chapters import page_chapter
    for index, (payload, _) in enumerate(pages):
        source_pages.append(dict(index=index, content=contents[index] if index < len(contents) else None,
            sourceNativeRequirements=requested_native_data(contents[index] if index < len(contents) else None,
                                                           requirements_revision(snapshot)),
            referenceRoles=page_reference_roles.get(index, [roles[index] if index < len(roles) else "content"]),
            authorExampleDigests=page_example_digests.get(index),
            preservation=payload.get("source_preservation"), visualIntent=payload.get("visual_intent"),
            inputDigest=payload.get("input_digest")))
        template_facts = template_review_page(snapshot, payload, index=index, count=len(pages),
            content=contents[index] if index < len(contents) else None, chapter=page_chapter(ctx, index))
        if template_facts is not None:
            source_pages[-1]["templateFrame"] = template_facts
        if "common_header" in style:
            # These are the bindings validated with the frozen style before
            # authoring. Keep their original title, page identity and evidence.
            source_pages[-1]["common_header"] = _quality_json_value(header_pages[index])
    prior_candidates = {}
    prior_pages = getattr(ctx, "quality_review_prior_pages", {}) or {}
    target_axes = getattr(ctx, "quality_review_target_axes", {}) or {}
    target_goals = getattr(ctx, "quality_review_target_goals", {}) or {}
    for index, (payload, png) in sorted(prior_pages.items()):
        if type(index) is not int or not 0 <= index < len(pages):
            raise ValueError("svg_quality_recovery_comparison_index_invalid")
        png = png if png is not None else read_png(payload)
        targets = target_axes.get(index) or []
        if not png or not targets or any(name not in DESIGN_AXES for name in targets):
            raise ValueError("svg_quality_recovery_comparison_input_invalid")
        prior_candidates[index] = dict(png=png, pageDigest=sha256_hex((payload.get("svg_content") or "").encode()),
            pngDigest=sha256_hex(png), inputDigest=payload.get("input_digest"), targetAxes=targets,
            mandatoryEvidenceValid=bool(_candidate_local_valid(payload, ctx=ctx, index=index)))
        if (_quality_policy(snapshot) or {}).get("version") == 2:
            prior_candidates[index]["targetGoals"] = target_goals.get(index, [])
    context = _quality_json_value(dict(policy=_quality_policy(snapshot), style=style, priorCandidates=prior_candidates,
        styleDigest=content_digest(style), snapshotDigest=content_digest(snapshot), examples=examples,
        runtimeBinding=getattr(ctx, "quality_recovery_runtime_binding", None),
        mandatoryEvidence=[bool(mandatory(payload, ctx=ctx, index=index))
                           for index, (payload, _) in enumerate(pages)],
        exampleDigests=sorted(seen), pages=source_pages,
        roles=list(roles), deckComplete=len(pages) == getattr(ctx, "count", len(pages)),
        composition=observe_svg_deck_composition(pages, quality_policy=True),
        binding=dict(jobId=str(job.id) if job else None,
            operationId=(str(job.workspace_operation_id)
                         if job and getattr(job, "workspace_operation_id", None) else None),
            presentationId=str(job.presentation_id) if job and getattr(job, "presentation_id", None) else None,
            ownerId=str(get_current_owner_id()) if get_current_owner_id() else None,
            tenantId=str(get_current_tenant_id()) if get_current_tenant_id() else None)))
    request = getattr(job, "request_payload", None)
    if isinstance(request, Mapping) and isinstance(request.get("instructions"), str):
        # Admitted user constraints, once per deck; never authored declarations.
        context["sourceDirectives"] = request["instructions"]
    if baseline_review_active(context):
        from services.svg_authoring_profile import read_quality_recovery_plan
        plan = read_quality_recovery_plan(snapshot) if "quality_recovery_plan" in snapshot else None
        if plan and plan.get("review_contract_version"):
            context["reviewContractVersion"] = plan["review_contract_version"]
        if review_principles_version is not None:
            baseline_design_principles_digest({"reviewPrinciplesVersion": review_principles_version})
            context["reviewPrinciplesVersion"] = review_principles_version
        # Stable anonymous positioning binds to the displayed bytes, never author order.
        vector = content_digest([sha256_hex(png if png is not None else read_png(payload)) for payload, png in pages])
        context["blindVariantLabel"] = "A" if int(vector[-1], 16) % 2 else "B"
    return context


def _global_wire_projection(snapshot):
    """The GLOBAL wire projection the sealed plan pins; v3 for every plan before v8."""
    from services.generation_core.quality.source_review_projection import GLOBAL_SOURCE_PROJECTION_REVISION
    from services.svg_authoring_profile import read_quality_recovery_plan
    plan = (read_quality_recovery_plan(snapshot)
            if isinstance(snapshot, Mapping) and "quality_recovery_plan" in snapshot else None)
    if (plan or {}).get("global_wire_projection") == GLOBAL_SOURCE_PROJECTION_REVISION:
        return GLOBAL_SOURCE_PROJECTION_REVISION
    return "source-relations/v3"


def _global_review_context(ctx, context, pages, local_pages, records):
    """Narrow only the global wire scope after the existing full local gates."""
    from xml.etree import ElementTree as ET
    from services.svg_recovery_witness import unknown_provider as _unknown_provider
    from services.source_content.contracts import SourceContentManifest

    representatives = sorted({group["representative"] for group in context["composition"]["groups"]})
    result = {**context, "reviewScope": "global", "representativeIndices": representatives,
              "examples": [], "exampleDigests": []}
    result.pop("globalScopeRevision", None)
    result.pop("globalWireProjectionRevision", None)
    result.pop("localReviewSummary", None)
    document = getattr(ctx, "source_document", None)
    units = getattr(ctx, "source_units", None)
    runtime = getattr(ctx, "quality_recovery_runtime_binding", None)
    count = len(pages)
    # _design_context already verified every full source receipt with this real
    # document/validated unit set. A marker-only or ctx-less path stays legacy.
    if (not getattr(ctx, "source_reflow", False) or not isinstance(document, SourceContentManifest)
            or not isinstance(units, (list, tuple)) or len(units) != count
            or tuple(units) != document.units
            or not getattr(document, "manifest_digest", None)
            or not getattr(document, "source_digest", None)
            or not runtime or runtime != getattr(ctx, "quality_recovery_input_binding", None)
            or context.get("runtimeBinding") != runtime
            or len(context.get("mandatoryEvidence", [])) != count
            or not all(context["mandatoryEvidence"])
            or len(local_pages) != count
            or any(index not in local_pages or local_pages[index].get("evaluated") is not True
                   or set(local_pages[index].get("axes", {})) != set(DESIGN_LOCAL_AXES)
                   for index in range(count))):
        return result
    for payload, _ in pages:
        preservation = payload.get("source_preservation") or {}
        if (payload.get("inflight") is not None or _unknown_provider(payload)
                or preservation.get("manifest_digest") != document.manifest_digest
                or preservation.get("source_digest") != document.source_digest):
            return result
    # request_group verified or wrote these seals against the current local
    # inputs; unchanged local pages only arrive through the existing bound-reuse
    # checks above this call. Preserve their actual verdicts, including failures.
    if any(record.get("digest") != content_digest({key: value for key, value in record.items() if key != "digest"})
           for record in records):
        raise ValueError("svg_quality_recovery_review_group_evidence_invalid")

    def svg_text(payload):
        try:
            root = ET.fromstring(payload["svg_content"])
        except (ET.ParseError, KeyError, TypeError) as error:
            raise ValueError("svg_global_review_text_unavailable") from error
        return ["".join(node.itertext()) for node in root.iter()
                if node.tag.rsplit("}", 1)[-1] == "text"]

    result["pages"] = []
    prior_pages = getattr(ctx, "quality_review_prior_pages", {}) or {}
    for index, (payload, _) in enumerate(pages):
        page = {**context["pages"][index], "renderedText": svg_text(payload),
                "renderedSvgDigest": sha256_hex(payload["svg_content"].encode()),
                "renderedPngDigest": payload["png_sha256"],
                "localReview": deepcopy(local_pages[index]),
                "localSourcePreservation": {"verified": True,
                    "manifestDigest": document.manifest_digest, "sourceDigest": document.source_digest}}
        if index in prior_pages:
            page["alternativeRenderedText"] = svg_text(prior_pages[index][0])
        result["pages"].append(page)
    result["globalScopeRevision"] = "rendered-source-deck-flow/v2"
    result["globalWireProjectionRevision"] = _global_wire_projection(getattr(ctx, "snapshot", None))
    result["localReviewSummary"] = {
        "coverageComplete": True, "pageCount": count,
        "evaluatedPageCount": sum(page.get("evaluated") is True for page in local_pages.values()),
        "failedAxisCount": sum(axis.get("verdict") == "failed" for page in local_pages.values()
                               for axis in page["axes"].values()),
        "designTargetCount": sum(len(page.get("designTargets", [])) for page in local_pages.values()),
        "sealedGroupDigests": [record["digest"] for record in records],
        "reusedPageIndices": [index for index, page in local_pages.items() if page.get("localEvidenceReused")],
    }
    return result


def _local_review_digest(context, payload, png, index):
    quality = {key: value for key, value in (payload.get("quality") or {}).items()
               if key not in {"compositionObservation"}}
    return content_digest(dict(pageDigest=sha256_hex((payload.get("svg_content") or "").encode()),
        pngDigest=sha256_hex(png), inputDigest=payload.get("input_digest"),
        source=context["pages"][index], preservation=payload.get("source_preservation"), quality=quality,
        snapshot=context["snapshotDigest"], runtime=context["runtimeBinding"], policy=context["policy"],
        binding=context["binding"],
        **({"reviewPrinciplesVersion": context["reviewPrinciplesVersion"]}
           if "reviewPrinciplesVersion" in context else {}),
        **({"sourceDirectives": context["sourceDirectives"]} if "sourceDirectives" in context else {})))


def _render_resolution(png, canvas):
    if not isinstance(png, bytes) or len(png) < 24 or png[:8] != b"\x89PNG\r\n\x1a\n" or png[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", png[16:24])
    return dict(width=width, height=height,
        sufficient=width >= (canvas.get("width") or 1) and height >= (canvas.get("height") or 1))


async def _quality_first_deck_advisory(ctx, pages, *, job, read_png, run_advisory, phase,
                                       final_selected=False, source_evidence=None):
    """Bound physical review calls to the pre-admitted plan, keeping legacy calls intact.

    A failed group remains unavailable. The versioned sealer determines which
    independent axes remain verified; request failures never fail the deck.
    """
    from services.svg_authoring_profile import read_quality_recovery_execution_plan, review_physical_ordinal
    from services.provider_usage_instrumentation import provider_usage_scope
    plan = read_quality_recovery_execution_plan(ctx.snapshot, manifest=getattr(ctx, "partial_recovery_manifest", None))
    if (plan is None or plan["slide_count"] != len(pages) or type(phase) is not int
            or not 0 <= phase < plan["review_round_limit"]):
        raise ValueError("svg_quality_recovery_review_plan_invalid")
    checkpoint = getattr(ctx, "quality_recovery_review_group_checkpoint", None)
    if checkpoint is None or job is None:
        raise ValueError("svg_quality_recovery_review_authority_missing")
    renders = [png if png is not None else read_png(payload) for payload, png in pages]
    if any(not isinstance(png, bytes) or not png for png in renders):
        return advisory_record({"skipped": "render_missing"},
            [sha256_hex((payload.get("svg_content") or "").encode()) for payload, _ in pages])
    context = _design_context(ctx, pages, job=job, read_png=read_png,
                              review_principles_version=getattr(
                                  ctx, "quality_review_principles_version", DESIGN_PRINCIPLES_VERSION))
    final_control = plan.get("final_selected_review") if final_selected else None
    if final_selected and final_control is None:
        raise ValueError("svg_final_selected_review_not_admitted")
    physical_offset = final_control["physical_offset"] if final_control else 0
    evidence = source_evidence or getattr(ctx, "quality_final_selected_source", None)
    from services.svg_final_selected_continuation import INITIAL_NAMESPACE, NAMESPACE
    review_namespace = NAMESPACE if final_selected else INITIAL_NAMESPACE if evidence and phase == 0 else None
    reused_groups, evidence_consumers = ({}, [])
    live_producers = evidence.get("liveReviewProducers") if isinstance(evidence, Mapping) else None
    if live_producers is not None and (not baseline_review_active(context) or not final_selected):
        raise ValueError("svg_live_final_selected_review_policy_invalid")
    if evidence is not None and phase == 0 and live_producers is None:
        if any(source.get("proof", {}).get("schema") == "svg-source-local-review-continuation/v1"
               for source in [evidence, *evidence.get("additional_producers", [])]):
            from services.svg_source_local_review_continuation import (
                reusable_continuation_groups as reusable_local_groups,
            )
        else:
            from services.svg_final_selected_continuation import reusable_local_groups
        context["priorCandidates"] = {}
        reused_groups, evidence_consumers = reusable_local_groups(context, pages, renders, evidence)
    page_digests = [sha256_hex((payload.get("svg_content") or "").encode()) for payload, _ in pages]
    png_digests = [sha256_hex(png) for png in renders]
    excluded = [index for index, ((payload, _), png_digest) in enumerate(zip(pages, png_digests, strict=True))
                if (not context["mandatoryEvidence"][index] or payload.get("png_sha256") != png_digest
                    or index in context["priorCandidates"]
                    and context["priorCandidates"][index]["mandatoryEvidenceValid"] is not True)]
    reviewable = [index for index in range(len(pages)) if index not in excluded]
    if excluded and (not axis_review_active(context) or not reviewable):
        return advisory_record({"skipped": "mandatory_evidence_invalid"}, page_digests)
    canvas = context["style"].get("canvas") or {}
    all_review_images = [renders[index] for index in reviewable] + [prior["png"]
        for index, prior in context["priorCandidates"].items() if index in reviewable]
    if any(not (resolution := _render_resolution(png, canvas)) or not resolution["sufficient"]
           for png in all_review_images):
        return advisory_record({"skipped": "render_resolution_insufficient"}, page_digests)
    if not context["runtimeBinding"] or not all(context["binding"].get(key)
            for key in ("jobId", "presentationId", "ownerId", "tenantId")):
        raise ValueError("svg_quality_recovery_review_binding_missing")
    per_phase = plan["phase_group_limit"]
    group_size = plan["review_group_size"]
    # A v5 plan reviews a deck of up to its page limit in one full call; an
    # earlier plan only when the deck fits one local group.
    full_review = len(pages) <= plan.get("full_review_page_limit", group_size)
    review_attempt_limit = 1 + plan.get("review_retry_limit", 0)
    global_retry_limit = plan["global_format_retry_limit"]
    if final_control and baseline_review_active(context):
        per_phase = final_control["review_call_limit"]
        group_size = final_control["local_group_size"]
        global_retry_limit = final_control["global_format_retry_limit"]
        full_review = False
    groups = ([list(range(len(pages)))] if full_review else
              [list(range(start, min(start + group_size, len(pages))))
               for start in range(0, len(pages), group_size)])
    if (len(groups) + (not full_review) + global_retry_limit) * review_attempt_limit != per_phase:
        raise ValueError("svg_quality_recovery_review_allocation_invalid")
    local_pages, local_comparisons, records = {}, {}, []
    if live_producers is not None:
        context["priorCandidates"] = {}
        local_pages, evidence_consumers = _reusable_live_local_pages(context, pages, renders, live_producers)
        local_pages = {index: page for index, page in local_pages.items() if index in reviewable}
    reservations_ready = asyncio.Event()
    reserved_ordinals = set()
    def local_reserved(ordinal):
        if ordinal < len(groups):
            reserved_ordinals.add(ordinal)
            if len(reserved_ordinals) == len(groups):
                reservations_ready.set()
    prior_gate = _gate_intact(getattr(ctx, "quality_recovery_first_advisory", None)) if phase else None
    changed = set(context["priorCandidates"])
    if phase and prior_gate is not None and not full_review:
        for index, (payload, _) in enumerate(pages):
            if index in excluded:
                continue
            old = next((page for page in prior_gate["pages"] if page["index"] == index), None)
            group_changed = baseline_review_active(context) and any(
                member in changed for member in groups[index // group_size])
            if (not group_changed and index not in changed and old and old.get("evaluated") is True
                    and old.get("localEvidenceDigest") == _local_review_digest(
                        context, payload, renders[index], index)):
                axes = {name: old["axes"][name] for name in DESIGN_AXES[:-1]}
                local_pages[index] = dict(index=index, evaluated=True, axes=axes, issues=old.get("issues", []),
                                         localEvidenceReused=True)
                if baseline_review_active(context):
                    local_pages[index]["designTargets"] = [target for target in old.get("designTargets", [])
                                                          if target["axis"] in DESIGN_AXES[:-1]]

    async def request_group(ordinal, indices, group_context, group_renders):
        """Dispatch a sealed read budget; retain each superseded physical attempt."""
        def retryable(vision):
            if (axis_review_active(group_context) and group_context["reviewScope"] == "global"
                    and vision.get("skipped") == "design_review_schema_or_coverage_invalid"):
                return False
            return _retryable_review_result(vision)
        input_digest = _group_review_input_digest(group_context, group_renders, phase, ordinal, indices)
        saved = await checkpoint(ordinal)
        if saved:
            if saved.get("status") != "completed":
                # A marker written before groups kept their input digest has
                # none; it still names no other input, and buys nothing.
                if saved.get("input_digest") not in {None, input_digest}:
                    raise ValueError("svg_quality_recovery_review_group_conflict")
                if review_attempt_limit == 1:
                    local_reserved(ordinal)
                    return _unreviewed_group(f"phase-{phase}/group-{ordinal}", indices, saved)
            elif saved.get("input_digest") != input_digest:
                raise ValueError("svg_quality_recovery_review_group_conflict")
            else:
                sealed = saved.get("advisory")
                if (not isinstance(sealed, Mapping) or sealed.get("inputDigest") != input_digest
                    or sealed.get("digest") != content_digest(
                        {key: value for key, value in sealed.items() if key != "digest"})):
                    raise ValueError("svg_quality_recovery_review_group_evidence_invalid")
                if review_attempt_limit == 1 or not retryable(sealed["vision"]):
                    local_reserved(ordinal)
                    return sealed
        def physical_ordinal(attempt):
            return review_physical_ordinal(ordinal, phase_group_limit=per_phase,
                review_retry_limit=review_attempt_limit - 1, review_attempt=attempt,
                phase=phase, physical_offset=physical_offset)

        marker = dict(status="review_not_dispatched" if review_attempt_limit > 1 else "review_inflight",
            input_digest=input_digest,
            group_id=f"phase-{phase}/group-{ordinal}", indices=indices, review_scope=group_context["reviewScope"],
            physical_ordinal=physical_ordinal(0))
        if review_namespace:
            marker.update(namespace=review_namespace,
                          physical_purpose="final-selected" if final_selected else "initial-continuation")
        if review_attempt_limit > 1:
            marker.update(review_attempt=0, superseded_attempts=[])
            if saved:
                _validate_review_attempts(saved, marker, review_attempt_limit)
        elif not saved:
            await checkpoint(ordinal, marker)
        dispatch_entered = False
        dispatch_observation = None
        async def dispatch():
            nonlocal dispatch_entered, dispatch_observation
            from services.provider_usage_instrumentation import observe_provider_dispatch
            if review_attempt_limit > 1:
                marker["status"] = "review_inflight"
                await checkpoint(ordinal, marker)
            dispatch_entered = True
            dispatch_context = group_context
            prior = saved
            if prior and prior.get("status") != "completed":
                prior = next((item for item in reversed(marker.get("superseded_attempts", []))
                              if item.get("status") == "completed"), None)
            rejected = (prior.get("advisory") or {}).get("vision", {}) if prior else {}
            if (review_attempt_limit > 1 and group_context["reviewScope"] == "global"
                    and _global_format_retryable(rejected)):
                dispatch_context = {**group_context, "formatRetry": {
                    "attempt": marker["review_attempt"],
                    "reason": rejected.get("schemaRejectionReason"),
                    "fields": rejected.get("schemaRejectionFields"),
                }}
            # Fresh generation inherits the public fence. Explicit workspace IDs
            # select the existing typed partial-recovery admission path.
            with observe_provider_dispatch() as observation, provider_usage_scope(
                    job_id=job.id, operation="authored_generation", stage="vqa",
                    attempt_number=job.attempt_number, round_ordinal=marker["physical_ordinal"],
                    **({"workspace_operation_id": job.workspace_operation_id}
                       if (isinstance(getattr(job, "request_payload", None), dict)
                           and job.request_payload.get("_svg_partial_recovery")) else {})):
                dispatch_observation = observation
                return await run_advisory(group_renders, slide_count=len(group_renders),
                                          required=True, design_context=dispatch_context)
        while True:
            if saved:
                not_dispatched = saved.get("status") == "review_not_dispatched"
                next_attempt = saved.get("review_attempt", 0) + (not not_dispatched)
                if review_attempt_limit == 1 or next_attempt >= review_attempt_limit:
                    local_reserved(ordinal)
                    return (saved["advisory"] if saved.get("status") == "completed" else
                            _unreviewed_group(marker["group_id"], indices, saved))
                history = deepcopy(saved["superseded_attempts"])
                if not not_dispatched:
                    history.append({key: deepcopy(value) for key, value in saved.items()
                                    if key != "superseded_attempts"})
                marker.update(review_attempt=next_attempt, superseded_attempts=history,
                              physical_ordinal=physical_ordinal(next_attempt))
            delay = saved.get("retry_delay_seconds", 0) if saved else 0
            if delay:
                await asyncio.sleep(delay)
            dispatch_entered = False
            dispatch_observation = None
            try:
                if review_attempt_limit > 1:
                    marker["status"] = "review_not_dispatched"
                    await checkpoint(ordinal, {**marker, "failureDiagnostics": {}})
                # Every local group is durably scheduled before any dispatch;
                # scheduling checkpoint I/O and this barrier hold no permit.
                local_reserved(ordinal)
                if ordinal < len(groups):
                    await reservations_ready.wait()
                # Backoff holds no provider permit; each dispatch uses the
                # same concurrency control as the original group call.
                permits = getattr(ctx, "provider_permits", None)
                semaphore = permits.slot(repair=False) if permits is not None else getattr(ctx, "semaphore", None)
                if semaphore is not None:
                    async with semaphore:
                        vision = await dispatch()
                else:
                    vision = await dispatch()
            except BaseException as exc:
                from services.generation_core.quality.page_failure_kind import absorbable_page_error
                from utils.provider_overload import safe_provider_diagnostics
                diagnostics = safe_provider_diagnostics(exc)
                if not absorbable_page_error(exc):
                    never_dispatched = (not dispatch_entered or dispatch_observation is not None
                        and dispatch_observation.admission_entered
                        and not dispatch_observation.ledger_reserved
                        and not dispatch_observation.sdk_may_have_started)
                    status = ("review_not_dispatched" if review_attempt_limit > 1 and never_dispatched
                              else "review_unknown")
                    await checkpoint(ordinal, {**marker, "status": status, "failureDiagnostics": diagnostics})
                    raise
                import logging
                logging.getLogger(__name__).warning("[svg] design review call failed group=%s pages=%s code=%s",
                    marker["group_id"], indices, getattr(exc, "code", type(exc).__name__))
                saved = {**marker, "status": "review_failed", "failureDiagnostics": diagnostics,
                         "failureCode": str(getattr(exc, "code", None) or type(exc).__name__)}
                if review_attempt_limit > 1:
                    saved["retry_delay_seconds"] = _review_retry_delay(exc)
                await checkpoint(ordinal, saved)
                continue
            sealed = dict(groupId=marker["group_id"], globalPageIndices=indices,
                          inputDigest=input_digest, reviewScope=group_context["reviewScope"], vision=vision)
            sealed["digest"] = content_digest(sealed)
            saved = {**marker, "status": "completed", "advisory": sealed}
            await checkpoint(ordinal, saved)
            if review_attempt_limit == 1 or not retryable(vision):
                return sealed

    async def local_group(ordinal, indices):
        if ordinal in reused_groups and not set(indices) & set(excluded):
            local_reserved(ordinal)
            return deepcopy(reused_groups[ordinal])
        to_review = [index for index in indices if index in reviewable
                     and (full_review or index not in local_pages)]
        if not to_review:
            local_reserved(ordinal)
            return None
        group_context = _local_group_context(context, to_review, full_review)
        if excluded:
            group_context = _reviewable_group_context(group_context, context, pages, to_review)
        return await request_group(ordinal, to_review, group_context, [renders[index] for index in to_review])

    tasks = [asyncio.create_task(local_group(ordinal, indices)) for ordinal, indices in enumerate(groups)]
    try:
        results = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    unreviewed_groups = []

    def seal_review(vision):
        if excluded:
            # Provider indices are local to the supplied subset; this envelope
            # and the gate describe the original deck without claiming full flow.
            vision = {**vision, "slideCount": len(pages), "reviewedPageIndices": reviewable,
                "reviewedPngDigests": [png_digests[index] for index in reviewable],
                "unreviewedPages": excluded, "reason": "mandatory_evidence_invalid"}
            review = review_coverage(vision).design_review
            vision["designReview"] = {**review, "pages": [*review.get("pages", []),
                *[dict(index=index, evaluated=False, axes={}, issues=[], reason="mandatory_evidence_invalid")
                  for index in excluded]],
                "deckFlow": {**(review.get("deckFlow") or {}), "evaluated": False,
                             "reason": "mandatory_evidence_invalid"}}
        vision["designGate"] = _seal_design_gate(context, pages, renders, vision)
        return advisory_record(vision, page_digests)

    def deck_flow(review):
        flow = review.get("deckFlow") or {"evaluated": False}
        if excluded:
            flow = {**flow, "repetitionGroups": [
                {**group, "pages": [reviewable[index] for index in group["pages"]],
                 **({"retainedPages": [reviewable[index] for index in group["retainedPages"]]}
                    if "retainedPages" in group else {})}
                for group in flow.get("repetitionGroups", [])]}
        return flow

    def incomplete_review(reason):
        # The sealer alone decides which verified axes survive an incomplete review.
        vision = dict(promptVersion=review_prompt_version(context), slideCount=len(pages),
            reviewedPageIndices=list(range(len(pages))), reviewedPngDigests=png_digests, slides=[],
            designReview=dict(pages=list(local_pages.values()),
                              candidateComparisons=(list(local_comparisons.values())
                                                    if axis_review_active(context) else []),
                              deckFlow={"evaluated": False}),
            skipped="review_call_unavailable" if unreviewed_groups else reason, reviewGroups=records)
        if unreviewed_groups:
            vision["unreviewedGroups"] = unreviewed_groups
        return seal_review(vision)

    for result in results:
        if result is None:
            continue
        if _UNREVIEWED_GROUP in result:
            unreviewed_groups.append(result[_UNREVIEWED_GROUP])
            continue
        records.append(result)
        mapping = result["globalPageIndices"]
        review = review_coverage(result["vision"]).design_review
        for page in review.get("pages", []):
            index = mapping[page["index"]]
            local_pages[index] = {**page, "index": index}
        for comparison in review.get("candidateComparisons", []):
            index = mapping[comparison["index"]]
            local_comparisons[index] = {**comparison, "index": index}
    if full_review:
        if unreviewed_groups:
            return incomplete_review("review_call_unavailable")
        vision = results[0]["vision"]
        if excluded:
            vision = {**vision, "designReview": {**(review_coverage(vision).design_review),
                "pages": list(local_pages.values()), "candidateComparisons": list(local_comparisons.values()),
                "deckFlow": deck_flow(review_coverage(vision).design_review)},
                "slides": [{**slide, "index": reviewable[slide["index"]]}
                           for slide in review_coverage(vision).findings()]}
        if axis_review_active(context):
            vision = {**vision, "promptVersion": review_prompt_version(context)}
    else:
        if (set(local_pages) != set(reviewable) or any(page.get("evaluated") is not True
                or set(page.get("axes", {})) != set(DESIGN_AXES[:-1]) for page in local_pages.values())):
            return incomplete_review("local_review_coverage_incomplete")
        # This call uses the entire contact sheet and observed family
        # representatives only for global flow; fine detail remains local.
        global_context = _global_review_context(ctx, context, pages, local_pages, records)
        if excluded:
            global_context = _reviewable_group_context(global_context, context, pages, reviewable)
        for format_attempt in range(global_retry_limit + 1):
            global_result = await request_group(
                len(groups) + format_attempt, reviewable, global_context, [renders[index] for index in reviewable])
            if _UNREVIEWED_GROUP in global_result:
                unreviewed_groups.append(global_result[_UNREVIEWED_GROUP])
                return incomplete_review("review_call_unavailable")
            records.append(global_result)
            rejected = global_result["vision"]
            if not _global_format_retryable(rejected):
                break
            if format_attempt < global_retry_limit:
                global_context = {**global_context, "formatRetry": {
                    "attempt": format_attempt + 1,
                    "reason": rejected.get("schemaRejectionReason"),
                    "fields": rejected.get("schemaRejectionFields"),
                }}
        global_review = review_coverage(global_result["vision"]).design_review
        global_pages = {reviewable[page["index"]]: page for page in global_review.get("pages", [])}
        combined = []
        for index in range(len(pages)):
            local, global_page = local_pages.get(index), global_pages.get(index)
            if not local or not global_page and not axis_review_active(context):
                continue
            if not global_page:
                combined.append(deepcopy(local))
                continue
            combined.append(dict(index=index, evaluated=local["evaluated"] and global_page["evaluated"],
                axes={**local["axes"], **global_page["axes"]}, issues=local.get("issues", []),
                localEvidenceReused=local.get("localEvidenceReused", False)))
            if axis_review_active(context):
                combined[-1]["localEvaluated"] = local["evaluated"]
            if baseline_review_active(context):
                combined[-1]["designTargets"] = local.get("designTargets", []) + global_page.get("designTargets", [])
        global_comparisons = {reviewable[item["index"]]: item
                              for item in global_review.get("candidateComparisons", [])}
        comparisons = []
        for index in sorted(changed):
            local, global_comparison = local_comparisons.get(index), global_comparisons.get(index)
            if (local and axis_review_active(context)
                    and (not global_comparison or global_comparison.get("evaluated") is not True)):
                comparisons.append(deepcopy(local))
                continue
            if local and global_comparison:
                comparisons.append(dict(index=index, evaluated=local["evaluated"] and global_comparison["evaluated"],
                    priorAxes={**local["priorAxes"], **global_comparison["priorAxes"]},
                    visibleEvidence=local["visibleEvidence"] + " " + global_comparison["visibleEvidence"]))
                if baseline_review_active(context):
                    if local.get("blindedPresentation") != global_comparison.get("blindedPresentation"):
                        comparisons[-1]["evaluated"] = False
                    comparisons[-1].update(axisChanges={**local.get("axisChanges", {}),
                        **global_comparison.get("axisChanges", {})},
                        blindedPresentation=local.get("blindedPresentation"))
        vision = dict(promptVersion=review_prompt_version(context), slideCount=len(pages),
            reviewedPageIndices=list(range(len(pages))), reviewedPngDigests=png_digests,
            model=";".join(sorted({str(record["vision"].get("model") or "") for record in records})),
            slides=[dict(index=page["index"], issues=page["issues"]) for page in combined if page["issues"]],
            designReview=dict(pages=combined, candidateComparisons=comparisons,
                              deckFlow=deck_flow(global_review)))
    vision = {**vision, "reviewGroups": records}
    if evidence_consumers:
        vision["localEvidenceConsumers"] = evidence_consumers
    if review_namespace:
        vision["reviewNamespace"] = review_namespace
    return seal_review(vision)


#: Key of the marker ``request_group`` returns for a group its review call left
#: unreviewed; never a key of a sealed group record.
_UNREVIEWED_GROUP = "unreviewedGroup"


def redispatchable_review_status(status):
    """An interrupted review can reopen; its marker still decides slot consumption."""
    return status in {"review_unknown", "review_not_dispatched"}


_GLOBAL_FORMAT_RETRY_REASONS = frozenset({
    "global_review_fields", "global_finding_fields", "global_group_fields",
    "axis_keys", "axis_semantics", "evidence_bounds", "index_coverage",
})


def _global_format_retryable(vision):
    return (vision.get("skipped") == "design_review_schema_or_coverage_invalid"
            and vision.get("schemaRejectionReason") in _GLOBAL_FORMAT_RETRY_REASONS)


def _retryable_review_result(vision):
    return vision.get("skipped") in {
        "design_review_schema_or_coverage_invalid", "review_schema_invalid",
        "review_coverage_incomplete", "unparseable_response", "provider_failed",
    }


def _review_retry_delay(error):
    from utils.provider_overload import is_provider_overload
    if not is_provider_overload(error):
        return 0
    from services.authored_batch_policy import OVERLOAD_COOLDOWN_BASE_SECONDS, OVERLOAD_COOLDOWN_MAX_SECONDS
    delay = getattr(error, "cooldown_seconds", None)
    return min(max(float(delay or OVERLOAD_COOLDOWN_BASE_SECONDS), OVERLOAD_COOLDOWN_BASE_SECONDS),
               OVERLOAD_COOLDOWN_MAX_SECONDS)


def _validate_review_attempts(saved, marker, limit):
    attempt, history = saved.get("review_attempt"), saved.get("superseded_attempts")
    if (type(attempt) is not int or not 0 <= attempt < limit
            or not isinstance(history, list) or len(history) != attempt):
        raise ValueError("svg_quality_recovery_review_group_evidence_invalid")
    for index, prior in enumerate([*history, saved]):
        if (not isinstance(prior, Mapping) or prior.get("review_attempt") != index
                or prior.get("physical_ordinal") != marker["physical_ordinal"] + index
                or prior.get("input_digest") != marker["input_digest"]
                or (prior.get("status") not in {"review_inflight", "review_failed", "completed"}
                    and not redispatchable_review_status(prior.get("status")))
                or (index != attempt and prior.get("status") == "review_not_dispatched")):
            raise ValueError("svg_quality_recovery_review_group_evidence_invalid")


def _unreviewed_group(group_id, indices, saved):
    return {_UNREVIEWED_GROUP: dict(groupId=group_id, globalPageIndices=list(indices),
        status=saved.get("status"), failureCode=saved.get("failureCode"))}


def _reusable_live_local_pages(context, pages, renders, producers):
    """Consume same-operation page proofs; their original verdicts remain unchanged."""
    from services.svg_final_selected_continuation import NAMESPACE
    reused, consumers = {}, []
    if len(pages) <= 5:
        return reused, consumers
    for producer in producers:
        gate = _gate_intact(producer)
        if gate is not None and gate.get("reviewPrinciplesVersion") != context.get("reviewPrinciplesVersion"):
            raise ValueError("svg_quality_recovery_review_principles_conflict")
        if gate is None or any(gate.get(key) != context.get(key) for key in
                ("policy", "binding", "runtimeBinding", "snapshotDigest", "styleDigest", "exampleDigests")):
            continue
        by_index = {page.get("index"): page for page in gate.get("pages", [])}
        reusable_indices = set()
        for start in range(0, len(pages), 5):
            indices = list(range(start, min(start + 5, len(pages))))
            if all(index in by_index and by_index[index].get("evaluated") is True
                   and by_index[index].get("localEvidenceDigest") == _local_review_digest(
                       context, pages[index][0], renders[index], index)
                   and index < len(gate["pageDigests"])
                   and gate["pageDigests"][index] == sha256_hex((pages[index][0].get("svg_content") or "").encode())
                   and gate["pngDigests"][index] == sha256_hex(renders[index]) for index in indices):
                reusable_indices.update(indices)
        for page in gate.get("pages", []):
            index = page.get("index")
            if (type(index) is not int or index in reused or index not in reusable_indices
                    or page.get("evaluated") is not True
                    or page.get("localEvidenceDigest") != _local_review_digest(
                        context, pages[index][0], renders[index], index)
                    or gate["pageDigests"][index] != sha256_hex((pages[index][0].get("svg_content") or "").encode())
                    or gate["pngDigests"][index] != sha256_hex(renders[index])):
                continue
            reused[index] = dict(index=index, evaluated=True,
                axes={name: deepcopy(page["axes"][name]) for name in DESIGN_AXES[:-1]},
                issues=deepcopy(page.get("issues", [])), localEvidenceReused=True,
                designTargets=[deepcopy(target) for target in page.get("designTargets", [])
                               if target["axis"] in DESIGN_AXES[:-1]])
            record = next((record for record in gate.get("reviewGroups", [])
                           if record.get("reviewScope") == "local"
                           and index in record.get("globalPageIndices", [])), None)
            group_indices = list(range((index // 5) * 5, min((index // 5 + 1) * 5, len(pages))))
            if (record is None or record.get("globalPageIndices") != group_indices
                    or record.get("digest") != content_digest(
                        {key: value for key, value in record.items() if key != "digest"})):
                # A projected page without its physical producer is insufficient.
                reused.pop(index)
                continue
            if not any(consumer["producer_group_id"] == record["groupId"]
                       and consumer["producer_record_digest"] == record["digest"] for consumer in consumers):
                consumers.append(dict(schema="svg-local-review-consumer/v1", namespace=NAMESPACE,
                    producer_operation_id=gate["binding"]["operationId"], producer_job_id=gate["binding"]["jobId"],
                    producer_group_id=record["groupId"], producer_record_digest=record["digest"],
                    producer_input_digest=record["inputDigest"], consumer_binding=deepcopy(context["binding"]),
                    indices=deepcopy(record["globalPageIndices"]), provider_response_reused=False,
                    original_verdict_preserved=True, producer_gate_digest=gate["digest"]))
    return reused, consumers


def _blocking_design_targets(page):
    """Retain explicit optional advice without turning it into a repair order."""
    targets = page.get("designTargets", [])
    axes = page.get("axes")
    if (not isinstance(targets, list) or page.get("evaluated") is not True
            or page.get("mandatoryEvidenceValid") is not True
            or page.get("status") != "passed" or page.get("failedAxes") != []
            or not isinstance(axes, Mapping) or set(axes) != set(DESIGN_AXES)
            or any(not isinstance(axis, Mapping) or (axis.get("verdict"), axis.get("severity"), axis.get("repairScope"))
                   not in (("passed", "none", "none"), ("advisory", "minor", "none"))
                   for axis in axes.values())):
        return targets
    if targets and all(isinstance(target, Mapping) and isinstance(target.get("axis"), str)
                       and target["axis"] in axes and axes[target["axis"]].get("verdict") == "advisory"
                       for target in targets):
        return []
    # An actionable/unknown target keeps the entire original decision contract.
    return targets


def _seal_design_gate(context, pages, renders, vision):
    independent_axes = axis_review_active(context)
    if baseline_review_active(context):
        baseline_design_principles_digest(context)
    page_digests = [sha256_hex((payload.get("svg_content") or "").encode()) for payload, _ in pages]
    png_digests = [sha256_hex(png) for png in renders]
    base = dict(schemaVersion="svg-quality-first-design-gate/v1", policy=context["policy"],
        binding=context["binding"], pageDigests=page_digests, pngDigests=png_digests,
        styleDigest=context["styleDigest"], snapshotDigest=context["snapshotDigest"],
        runtimeBinding=context["runtimeBinding"], exampleDigests=context["exampleDigests"],
        inputDigest=content_digest({key: value for key, value in context.items()
                                   if key not in {"examples", "priorCandidates"}}),
        deckContextDigest=content_digest(dict(pages=page_digests, renders=png_digests,
            sources=context["pages"], style=context["styleDigest"], examples=context["exampleDigests"],
            roles=context["roles"], policy=context["policy"], binding=context["binding"],
            **({"sourceDirectives": context["sourceDirectives"]} if "sourceDirectives" in context else {}))))
    if "reviewPrinciplesVersion" in context:
        base["reviewPrinciplesVersion"] = context["reviewPrinciplesVersion"]
    if independent_axes:
        base.update(schemaVersion="svg-quality-first-design-gate/v2",
                    reviewContractVersion=context["reviewContractVersion"])
    reviewed_coverage = review_coverage(vision)
    review = reviewed_coverage.design_review
    reviewed = reviewed_coverage.pages
    review_by_index = {page.get("index"): page for page in reviewed if isinstance(page, Mapping)
                       and type(page.get("index")) is int}
    coverage = (len(reviewed) == len(pages) == len(review_by_index)
                and set(review_by_index) == set(range(len(pages)))
                and is_design_review_version(vision.get("promptVersion"))
                and reviewed_coverage.matches(range(len(pages)), png_digests)
                and context["deckComplete"] and (review.get("deckFlow") or {}).get("evaluated") is True)
    if independent_axes:
        excluded = {page["index"] for page in reviewed if page.get("reason") == "mandatory_evidence_invalid"}
        reviewable = [index for index in range(len(pages)) if index not in excluded]
        coverage = (len(reviewed) == len(review_by_index)
                    and set(review_by_index) <= set(range(len(pages)))
                    and is_design_review_version(vision.get("promptVersion"))
                    and vision.get("promptVersion") == review_prompt_version(context)
                    and reviewed_coverage.matches(reviewable, [png_digests[index] for index in reviewable])
                    and context["deckComplete"])
    results, blocking, incomplete, advisories = [], [], [], []
    flow_unreviewed = []
    canvas = context["style"].get("canvas") or {}
    if pages:
        import json
        from hashlib import sha256
        from utils.hashing import SHA256_PREFIX
        comparison_fixed = dict(sources=context["pages"], style=context["styleDigest"],
            examples=context["exampleDigests"], policy=context["policy"], roles=context["roles"],
            binding=context["binding"],
            **({"sourceDirectives": context["sourceDirectives"]} if "sourceDirectives" in context else {}))
        json_options = dict(sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        # Exactly the original sorted object, split at its neighbours value.
        # Both sides are nonempty (binding/examples, then policy/roles/sources/style).
        # These immutable gate-local bytes encode the full sources only once.
        comparison_prefix = json.dumps({key: value for key, value in comparison_fixed.items()
            if key < "neighbours"}, **json_options).encode()[:-1] + b',"neighbours":'
        comparison_suffix = b',' + json.dumps({key: value for key, value in comparison_fixed.items()
            if key > "neighbours"}, **json_options).encode()[1:]
        comparison_prefix_hash = sha256(comparison_prefix)
    for index, ((payload, _), png) in enumerate(zip(pages, renders, strict=True)):
        page = review_by_index.get(index) or {}
        axes = page.get("axes") or {}
        resolution = _render_resolution(png, canvas)
        evaluated = (coverage and page.get("evaluated") is True and set(axes) == set(DESIGN_AXES)
                     and all(isinstance(axis, Mapping) and axis.get("verdict") in {"passed", "advisory", "failed"}
                             and isinstance(axis.get("visibleEvidence"), str) and axis["visibleEvidence"].strip()
                             for axis in axes.values())
                     and resolution is not None and resolution["sufficient"])
        if independent_axes:
            def verified_axis(name, axes=axes):
                axis = axes.get(name)
                return (isinstance(axis, Mapping) and axis.get("verdict") in {"passed", "advisory", "failed"}
                        and isinstance(axis.get("visibleEvidence"), str) and bool(axis["visibleEvidence"].strip()))
            evaluated = (coverage and page.get("localEvaluated", page.get("evaluated")) is True
                         and all(verified_axis(name) for name in DESIGN_LOCAL_AXES)
                         and resolution is not None and resolution["sufficient"])
            flow_evaluated = (coverage and verified_axis("repetition_deck_flow")
                              and resolution is not None and resolution["sufficient"])
            if not flow_evaluated:
                flow_unreviewed.append(index)
                axes = {**axes, "repetition_deck_flow": dict(verdict="unreviewed", severity="none",
                    visibleEvidence="Deck flow review unavailable.", repairScope="none")}
        failed_axes = [name for name, axis in axes.items() if isinstance(axis, Mapping)
                       and (axis.get("verdict") == "failed" or axis.get("severity") in {"major", "critical"})]
        minor = [name for name, axis in axes.items() if isinstance(axis, Mapping) and axis.get("verdict") == "advisory"]
        critical_issues = [issue for issue in page.get("issues", []) if issue in {"illegible", "broken_figure"}]
        mandatory_valid = (context["mandatoryEvidence"][index] and not critical_issues
                           and payload.get("png_sha256") == png_digests[index])
        if independent_axes and index in excluded:
            mandatory_valid = False
        status = "unreviewed" if not evaluated else "failed" if failed_axes or not mandatory_valid else "passed"
        if status == "unreviewed":
            incomplete.append(index)
        elif status == "failed":
            blocking.append(index)
        if minor:
            advisories.append(index)
        comparison_hash = comparison_prefix_hash.copy()
        comparison_hash.update(json.dumps([digest for i, digest in enumerate(page_digests) if i != index],
                                         **json_options).encode())
        comparison_hash.update(comparison_suffix)
        results.append(dict(index=index, evaluated=evaluated, status=status, axes=axes,
            failedAxes=failed_axes, issues=page.get("issues", []), resolution=resolution,
            mandatoryEvidenceValid=mandatory_valid,
            localEvidenceDigest=_local_review_digest(context, payload, png, index),
            deckContextDigest=base["deckContextDigest"],
            comparisonContextDigest=SHA256_PREFIX + comparison_hash.hexdigest()))
        if independent_axes:
            if index in excluded:
                results[-1]["reason"] = "mandatory_evidence_invalid"
            results[-1]["unreviewedAxes"] = ([*DESIGN_LOCAL_AXES] if not evaluated else []) + (
                ["repetition_deck_flow"] if not flow_evaluated else [])
        if baseline_review_active(context):
            results[-1]["designTargets"] = deepcopy(page.get("designTargets", []))
            results[-1]["designImprovementStatus"] = ("unjudged" if not evaluated else
                "needed" if _blocking_design_targets(results[-1]) else
                "advisory" if page.get("designTargets") else "no_grounded_target")
    comparisons = []
    comparison_cohort = content_digest(dict(context=base["deckContextDigest"],
        priors={index: {key: value for key, value in prior.items() if key != "png"}
                for index, prior in context["priorCandidates"].items()}))
    for comparison in review.get("candidateComparisons", []):
        prior = context["priorCandidates"].get(comparison["index"])
        if prior is None:
            continue
        body = dict(index=comparison["index"], evaluated=comparison["evaluated"],
            priorAxes=comparison["priorAxes"], visibleEvidence=comparison["visibleEvidence"],
            priorPageDigest=prior["pageDigest"], priorPngDigest=prior["pngDigest"],
            candidatePageDigest=page_digests[comparison["index"]], candidatePngDigest=png_digests[comparison["index"]],
            targetAxes=prior["targetAxes"], priorInputDigest=prior["inputDigest"],
            priorMandatoryEvidenceValid=prior["mandatoryEvidenceValid"], deckContextDigest=base["deckContextDigest"],
            comparisonCohortDigest=comparison_cohort, comparisonMode="joint-targets-current-source-context/v1")
        if independent_axes:
            body["reviewedAxes"] = [name for name in DESIGN_AXES if name in comparison["priorAxes"]]
        if baseline_review_active(context):
            body.update(axisChanges=deepcopy(comparison.get("axisChanges", {})),
                        blindedPresentation=deepcopy(comparison.get("blindedPresentation")),
                        targetGoals=deepcopy(prior.get("targetGoals", [])))
        comparisons.append({**body, "digest": content_digest(body)})
    base.update(status="unreviewed" if incomplete else "failed" if blocking else "passed",
        pageCoverageComplete=coverage and not incomplete, pages=results, blockingPages=blocking,
        unreviewedPages=incomplete, advisoryPages=advisories, deckFlow=review.get("deckFlow"),
        reason=vision.get("skipped") or vision.get("reason"), candidateComparisons=comparisons,
        reviewGroups=vision.get("reviewGroups", []))
    if independent_axes:
        base["flowUnreviewedPages"] = flow_unreviewed
        base["pageCoverageComplete"] = coverage and not incomplete and not flow_unreviewed
        if flow_unreviewed and not blocking:
            base["status"] = "unreviewed"
    if baseline_review_active(context):
        base["designImprovementStatus"] = ("unjudged" if incomplete else
            "needed" if any(_blocking_design_targets(page) for page in results) else "satisfied")
    if vision.get("localEvidenceConsumers"):
        base["localEvidenceConsumers"] = deepcopy(vision["localEvidenceConsumers"])
    if vision.get("reviewNamespace"):
        base["reviewNamespace"] = vision["reviewNamespace"]
    return {**base, "digest": content_digest(base)}


def _gate_intact(advisory):
    if not isinstance(advisory, Mapping):
        return None
    gate = review_coverage(advisory.get("vision")).gate
    if (not isinstance(gate, Mapping) or not isinstance(gate.get("pageDigests"), list)
            or not record_matches(advisory, gate["pageDigests"])
            or gate.get("schemaVersion") != (
                "svg-quality-first-design-gate/v2" if axis_review_active(gate) else "svg-quality-first-design-gate/v1")
            or len(gate.get("pngDigests", [])) != len(gate["pageDigests"])):
        return None
    body = {key: value for key, value in gate.items() if key != "digest"}
    if gate.get("digest") != content_digest(body):
        return None
    if baseline_review_active(gate):
        try:
            baseline_design_principles_digest(gate)
        except ValueError:
            return None
    from utils.owner_context import get_current_owner_id, get_current_tenant_id
    owner, tenant = get_current_owner_id(), get_current_tenant_id()
    binding = gate.get("binding") or {}
    if (binding.get("ownerId") != (str(owner) if owner else None)
            or binding.get("tenantId") != (str(tenant) if tenant else None)):
        return None
    return gate


def _current_gate(advisory, pages):
    if not isinstance(advisory, Mapping):
        return None
    digests = [sha256_hex((payload.get("svg_content") or "").encode()) for payload, _ in pages]
    if not record_matches(advisory, digests):
        return None
    gate = _gate_intact(advisory)
    if gate is None or gate.get("pageDigests") != digests:
        return None
    for index, (payload, png) in enumerate(pages):
        current_png_digest = sha256_hex(png) if png else payload.get("png_sha256")
        if (current_png_digest != gate["pngDigests"][index]
                or payload.get("png_sha256") != gate["pngDigests"][index]):
            return None
    return gate


#: Design axes a reviewer judges on taste. Under the objective rewrite trigger a
#: failed verdict on one of them alone stays advisory evidence.
_TASTE_AXES = frozenset({"hierarchy_emphasis", "brand_expression", "density_balance", "repetition_deck_flow"})
#: ``advisoryOnlyPages`` reason of a page whose reviewed shortfalls are all taste.
TASTE_ONLY_REVIEW_REASON = "taste_only_review"


def _objective_rewrite_trigger(snapshot):
    """Whether the sealed plan rewrites a reviewed page only for an objective defect."""
    from services.svg_authoring_profile import OBJECTIVE_REWRITE_TRIGGER, read_quality_recovery_plan
    plan = read_quality_recovery_plan(snapshot) if "quality_recovery_plan" in snapshot else None
    return (plan or {}).get("rewrite_trigger") == OBJECTIVE_REWRITE_TRIGGER


def _objective_review_defect(page):
    """Whether a reviewed gate page carries a defect that is not a matter of taste.

    Objective: mandatory evidence the gate did not accept, an ``illegible`` or
    ``broken_figure`` issue (``_CRITICAL_DESIGN_ISSUES``; the other issue words
    name taste), a failed ``information_structure`` (source relationships and
    reading order), or a failed verdict of critical severity on any axis.
    """
    if page.get("mandatoryEvidenceValid") is not True:
        return True
    if any(issue in _CRITICAL_DESIGN_ISSUES for issue in page.get("issues") or []):
        return True
    return any(isinstance(axis, Mapping) and axis.get("verdict") == "failed"
               and (name not in _TASTE_AXES or axis.get("severity") == "critical")
               for name, axis in page["axes"].items())


def quality_recovery_decisions(ctx, pages, advisory):
    """The pages the first review sends to a rewrite, with each page's repair order."""
    return _review_decisions(ctx, pages, advisory)[0]


def quality_recovery_advisory_pages(ctx, pages, advisory):
    """The reviewed shortfalls the objective rewrite trigger records without a rewrite."""
    return [dict(index=index, targetAxes=decision["target_axes"], reason=TASTE_ONLY_REVIEW_REASON)
            for index, decision in sorted(_review_decisions(ctx, pages, advisory)[1].items())]


def _review_decisions(ctx, pages, advisory):
    """Rewrite decisions, and the decisions a v7 plan's trigger leaves advisory.

    Without ``rewrite_trigger`` every failed axis or blocking design target is a
    rewrite, as admitted. With it only a page with an objective defect
    (``_objective_review_defect``) is, keeping the same repair order.
    """
    if not _quality_policy(getattr(ctx, "snapshot", {})):
        return {}, {}
    gate = _current_gate(advisory, pages)
    if (gate is None or gate.get("snapshotDigest") != content_digest(ctx.snapshot)
            or gate.get("runtimeBinding") != getattr(ctx, "quality_recovery_runtime_binding", None)):
        return {}, {}
    objective_only = _objective_rewrite_trigger(ctx.snapshot)
    decisions, advisory_only = {}, {}
    for page in gate["pages"]:
        if page.get("evaluated") is not True:
            continue
        failed = [axis for axis in page["axes"].values() if axis.get("verdict") == "failed"]
        targets = _blocking_design_targets(page) if (gate.get("policy") or {}).get("version") == 2 else []
        if not failed and not targets:
            continue
        scope = ("design_rewrite" if targets or any(axis["repairScope"] == "design_rewrite" for axis in failed)
                 else "local_repair")
        decision = dict(repair_scope=scope,
            target_axes=list(dict.fromkeys([*page["failedAxes"], *[target["axis"] for target in targets]])),
            issues=[dict(axis=name, **axis) for name, axis in page["axes"].items() if axis.get("verdict") == "failed"])
        if targets:
            decision["design_targets"] = deepcopy(targets)
        if objective_only and not _objective_review_defect(page):
            advisory_only[page["index"]] = decision
        else:
            decisions[page["index"]] = decision
    return decisions, advisory_only


def _candidate_local_valid(payload, *, ctx=None, index=None, snapshot=None):
    return ((payload.get("quality") or {}).get("verified") is True
            and _measurement_valid(payload, ctx=ctx, index=index, snapshot=snapshot))


def _measurement_valid(payload, *, ctx=None, index=None, snapshot=None):
    """The page's own measurement passed on exactly its current bytes and render.

    ``_candidate_local_valid`` without the classification: a saved review reads
    this, because ``verified`` carries the previous review's verdict and would
    keep a flagged page from ever being cleared by a new one.
    """
    from services.svg_contract import source_digest
    quality = payload.get("quality") or {}
    png_digest = payload.get("png_sha256")
    valid = (quality.get("passed") is True and not quality.get("failures")
            and quality.get("measurement_complete") is True and payload.get("svg_content")
            and isinstance(png_digest, str) and len(png_digest) == 64
            and quality.get("source_digest") == source_digest(payload["svg_content"])
            and quality.get("png_digest") == "sha256:" + png_digest)
    if not valid:
        return False
    return _source_preservation_intact(payload, ctx=ctx, index=index, snapshot=snapshot)


def _source_preservation_intact(payload, *, ctx=None, index=None, snapshot=None, require_rendering=True):
    """The page's source-preservation receipt binds its bytes to the source.

    ``require_rendering=False`` leaves out only the browser readback
    (``rendering_verified``): publication flags that page for review instead.
    """
    from services.svg_contract import source_digest
    preservation = payload.get("source_preservation") or {}
    if preservation.get("status") in {"failed", "unverified"}:
        return False
    expected_source = bool(getattr(ctx, "source_reflow", False) or (snapshot or {}).get("source_authoring_contract"))
    if expected_source or preservation.get("contract_version") == "svg-source-preservation/v1":
        if (preservation.get("contract_version") != "svg-source-preservation/v1"
                or not payload.get("svg_content")
                or (require_rendering and preservation.get("rendering_verified") is not True)
                or preservation.get("svg_digest") != source_digest(payload["svg_content"])
                or not preservation.get("source_digest") or not preservation.get("manifest_digest")
                or any(value is False for value in (preservation.get("checks") or {}).values())):
            return False
        document = getattr(ctx, "source_document", None)
        if document is not None:
            from services.svg_source_layout import verify_source_receipt
            try:
                verify_source_receipt(payload["svg_content"], preservation, document, index,
                                     _validated_pages=getattr(ctx, "source_units", None))
            except (ValueError, KeyError, TypeError):
                return False
    return True


def compare_quality_recovery_candidates(ctx, prior, new, prior_advisory, new_advisory, index):
    """Uncertain improvement keeps the prior bytes without certifying completion."""
    def reject(reason):
        return dict(selected="prior", reason=reason)
    if not _quality_policy(getattr(ctx, "snapshot", {})):
        return reject("quality_policy_inactive")
    if not _candidate_local_valid(new, ctx=ctx, index=index):
        return reject("candidate_mandatory_evidence_invalid")
    old_gate = _gate_intact(prior_advisory)
    new_gate = _gate_intact(new_advisory)
    if old_gate is None or new_gate is None:
        return reject("comparison_evidence_stale")
    if (old_gate.get("snapshotDigest") != content_digest(ctx.snapshot)
            or new_gate.get("snapshotDigest") != content_digest(ctx.snapshot)
            or new_gate.get("runtimeBinding") != getattr(ctx, "quality_recovery_runtime_binding", None)
            or old_gate.get("runtimeBinding") != new_gate.get("runtimeBinding")):
        return reject("comparison_runtime_or_style_changed")
    old_page = next((page for page in old_gate.get("pages", []) if page.get("index") == index), None)
    new_page = next((page for page in new_gate.get("pages", []) if page.get("index") == index), None)
    if not old_page or not new_page or not old_page.get("evaluated") or not new_page.get("evaluated"):
        return reject("comparison_review_incomplete")
    if new_page.get("mandatoryEvidenceValid") is not True:
        return reject("candidate_design_evidence_invalid")
    if (not 0 <= index < len(old_gate["pageDigests"]) or not index < len(new_gate["pageDigests"])
            or old_gate.get("pageDigests", [])[index] != sha256_hex((prior.get("svg_content") or "").encode())
            or new_gate.get("pageDigests", [])[index] != sha256_hex((new.get("svg_content") or "").encode())):
        return reject("comparison_source_stale")
    if (old_gate["pngDigests"][index] != prior.get("png_sha256")
            or new_gate["pngDigests"][index] != new.get("png_sha256")):
        return reject("comparison_render_stale")
    baseline_policy = (new_gate.get("policy") or {}).get("version") == 2
    goals = _blocking_design_targets(old_page) if baseline_policy else []
    target_axes = list(dict.fromkeys([*(old_page.get("failedAxes") or []), *[goal["axis"] for goal in goals]]))
    if not target_axes:
        return reject("no_targeted_defect")
    paired = next((item for item in new_gate.get("candidateComparisons", []) if item.get("index") == index), None)
    if paired is None or paired.get("evaluated") is not True:
        return reject("baseline_deck_context_review_required")
    paired_body = {key: value for key, value in paired.items() if key != "digest"}
    if (paired.get("digest") != content_digest(paired_body)
            or paired.get("priorPageDigest") != old_gate["pageDigests"][index]
            or paired.get("priorPngDigest") != old_gate["pngDigests"][index]
            or paired.get("candidatePageDigest") != new_gate["pageDigests"][index]
            or paired.get("candidatePngDigest") != new_gate["pngDigests"][index]
            or paired.get("deckContextDigest") != new_gate["deckContextDigest"]
            or paired.get("comparisonMode") != "joint-targets-current-source-context/v1"
            or not paired.get("comparisonCohortDigest")
            or set(paired.get("targetAxes", [])) != set(target_axes)
            or old_gate.get("binding") != new_gate.get("binding")
            or old_gate.get("styleDigest") != new_gate.get("styleDigest")
            or old_gate.get("exampleDigests") != new_gate.get("exampleDigests")
            or prior.get("input_digest") != new.get("input_digest")
            or paired.get("priorInputDigest") != prior.get("input_digest")):
        return reject("comparison_binding_invalid")
    baseline_axes = paired["priorAxes"]
    compared_axes = DESIGN_AXES
    if axis_review_active(new_gate):
        compared_axes = tuple(paired.get("reviewedAxes", []))
        if (not set(DESIGN_LOCAL_AXES) <= set(compared_axes) <= set(DESIGN_AXES)
                or not set(target_axes) <= set(compared_axes)):
            return reject("comparison_review_incomplete")
    ranks = {"passed": 0, "advisory": 1, "failed": 2, "unreviewed": 3}
    if baseline_policy:
        presentation = paired.get("blindedPresentation") or {}
        changes = paired.get("axisChanges") or {}
        if (presentation.get("candidateLabel") not in {"A", "B"}
                or presentation.get("priorLabel") not in {"A", "B"}
                or presentation["candidateLabel"] == presentation["priorLabel"]
                or presentation.get("displayOrder") != ["A", "B"]
                or presentation.get("chronologyExposed") is not False or presentation.get("versionExposed") is not False
                or set(changes) != set(compared_axes) or paired.get("targetGoals", []) != goals):
            return reject("blinded_comparison_evidence_invalid")
        if any(change.get("change") == "unjudged" for change in changes.values()):
            return reject("comparison_improvement_unjudged")
        if any(changes[name].get("change") != "improved" for name in target_axes):
            return reject("target_goal_not_improved")
        if any(new_page["axes"][name]["verdict"] in {"failed", "unreviewed"} for name in target_axes):
            return reject("target_defect_not_resolved")
        if any(changes[name].get("change") == "worsened"
               and new_page["axes"][name]["severity"] in {"major", "critical"} for name in compared_axes):
            return reject("candidate_major_regression")
    if any(new_page["axes"][name]["verdict"] in {"failed", "unreviewed"}
           or ranks[new_page["axes"][name]["verdict"]] >= ranks[baseline_axes[name]["verdict"]]
           for name in target_axes if not baseline_policy or name in (old_page.get("failedAxes") or [])):
        return reject("target_defect_not_resolved")
    if any(ranks[new_page["axes"][name]["verdict"]] > ranks[baseline_axes[name]["verdict"]]
           and new_page["axes"][name]["severity"] in {"major", "critical"} for name in compared_axes):
        return reject("candidate_major_regression")
    return dict(selected="candidate", reason="target_improved_without_major_regression", targetAxes=target_axes)


def reusable_final_deck_advisory(ctx, pages, advisory, *, job, read_png):
    """Reuse the actual producer evidence unchanged, including an original failed verdict."""
    if (_quality_policy(ctx.snapshot) or {}).get("version") != 2:
        return None
    gate = _current_gate(advisory, pages)
    if gate is None:
        return None
    renders = [png if png is not None else read_png(payload) for payload, png in pages]
    if any(not isinstance(png, bytes) or not png for png in renders):
        return None
    context = _design_context(ctx, pages, job=job, read_png=read_png,
                              review_principles_version=gate.get("reviewPrinciplesVersion"))
    candidate = _seal_design_gate(context, pages, renders, advisory.get("vision") or {})
    identities = ("policy", "binding", "pageDigests", "pngDigests", "styleDigest", "snapshotDigest",
                  "runtimeBinding", "exampleDigests", "inputDigest", "deckContextDigest")
    if (any(gate.get(key) != candidate.get(key) for key in identities)
            or len(gate.get("pages", [])) != len(candidate["pages"])
            or any(old.get("localEvidenceDigest") != current.get("localEvidenceDigest")
                   for old, current in zip(gate["pages"], candidate["pages"], strict=True))):
        return None
    return deepcopy(advisory)


def _publication_refused(code, index=None):
    from services.authored_checkpoint_errors import AuthoredStageError
    return AuthoredStageError(slide_index=index, stage="render", code=code, retryable=False)


def _failure_placeholder(payload):
    from services.generation_core.quality.flag_classification import FAILURE_PLACEHOLDER_OUTCOME
    terminal = payload.get("terminal")
    return isinstance(terminal, Mapping) and terminal.get("remakeOutcome") == FAILURE_PLACEHOLDER_OUTCOME


#: Page issues ``_seal_design_gate`` blocks on without a failed axis.
_CRITICAL_DESIGN_ISSUES = ("illegible", "broken_figure")


def _design_flag(index, payload, page, *, blocking):
    """The ``review_flag`` for one page the current gate did not pass, or None."""
    from services.generation_core.quality.terminal_slide_flag_only import flagged_entry
    recovery = (payload.get("quality_recovery") or {}).get("status")
    if page is None:
        return flagged_entry(index=index, reason=DESIGN_UNREVIEWED_REASON, attempted=False, outcome="not_attempted")
    needed = page.get("designImprovementStatus") == "needed"
    flow_unreviewed = "repetition_deck_flow" in page.get("unreviewedAxes", [])
    if not blocking and not needed and not flow_unreviewed:
        return None
    axes = {axis for axis in page.get("failedAxes") or [] if isinstance(axis, str)} if blocking else set()
    if needed:
        axes |= {target["axis"] for target in _blocking_design_targets(page)
                 if isinstance(target, Mapping) and isinstance(target.get("axis"), str)}
    if flow_unreviewed:
        axes.add("deck_flow_unreviewed")
    tokens = sorted(axes) or sorted({issue for issue in page.get("issues") or []
                                     if issue in _CRITICAL_DESIGN_ISSUES})
    if not tokens:
        # Blocking on mandatory evidence alone, or a target naming no axis.
        tokens = ["mandatory_evidence" if blocking else "design_target"]
    return flagged_entry(index=index, reason=DESIGN_REASON_PREFIX + ",".join(tokens),
                         attempted=recovery in {"retained", "selected"},
                         outcome="design_review_retained" if recovery == "retained" else "not_attempted")


def gate_design_verdicts(gate, payloads):
    """Each page's design verdict from a current, intact gate, or None.

    The one rule from a sealed gate to page flags (publication and a saved
    review both apply it): per page a ``review_flag`` entry (``_design_flag``)
    or None for a page the gate passed. None when the gate attributes no page
    verdict at all for a legacy gate, because every page is unreviewed: a review group or the
    global pass that did not complete leaves the deck-flow axis of every page
    unjudged (``_quality_first_deck_advisory``), so the deck is reported once as
    ``gate_design_review`` and no page carries ``design:unreviewed``.
    Versioned axis gates retain separate page-unreviewed and flow-unreviewed flags.
    """
    by_index = {page["index"]: page for page in gate.get("pages") or []
                if isinstance(page, Mapping) and type(page.get("index")) is int}
    blocking = {index for index in gate.get("blockingPages") or [] if type(index) is int}
    unreviewed = {index for index in gate.get("unreviewedPages") or [] if type(index) is int}
    if payloads and unreviewed >= set(range(len(payloads))) and not axis_review_active(gate):
        return None
    return [_design_flag(index, payload, None if index in unreviewed else by_index.get(index),
                         blocking=index in blocking)
            for index, payload in enumerate(payloads)]


def gate_design_review(gate, verdicts):
    """``theme.svg.designReview`` for a current gate and its ``gate_design_verdicts``."""
    if verdicts is None:
        return {"status": "unavailable", "reason": str(gate.get("reason") or "review_incomplete"),
                "gateDigest": gate["digest"]}
    return {"status": "reviewed", "gateStatus": gate.get("status"), "gateDigest": gate["digest"],
            **({"flowUnreviewedPages": gate["flowUnreviewedPages"],
                "unreviewedPages": gate["unreviewedPages"]} if axis_review_active(gate) else {}),
            "flaggedPages": [index for index, entry in enumerate(verdicts) if entry is not None]}


def apply_quality_recovery_publication(snapshot, pages, advisory, *, job=None):
    """Turn the deck's design review into page flags; refuse only on integrity.

    Raises only when evidence is not what it claims to be: an advisory that
    exists but is not intact (``svg_quality_recovery_review_unavailable``), or
    an intact gate that is not current or not bound to this snapshot, policy and
    job (``svg_quality_recovery_review_required``), or a page whose source
    preservation receipt no longer binds its bytes to the source. Every quality
    verdict instead becomes ``payload[REVIEW_FLAG_KEY]`` on that page: a blocking
    page, a page whose design improvement is still needed, and an unreviewed
    page (``gate_design_verdicts``; a gate that judged no page flags none and
    reports ``designReview.status == "unavailable"``). Returns
    ``theme.svg.designReview`` (None without the policy).
    """
    policy = _quality_policy(snapshot)
    if not policy:
        return None
    for index, (payload, _) in enumerate(pages):
        if not _failure_placeholder(payload) and not _source_preservation_intact(
                payload, snapshot=snapshot, require_rendering=False):
            raise _publication_refused("svg_quality_recovery_review_required", index)
    if advisory is None:
        # recover_deck holds no review that describes this mixed deck.
        return {"status": "unavailable"}
    digests = [sha256_hex((payload.get("svg_content") or "").encode()) for payload, _ in pages]
    vision = advisory.get("vision") if isinstance(advisory, Mapping) else None
    if not isinstance(vision, Mapping) or not record_matches(advisory, digests):
        raise _publication_refused("svg_quality_recovery_review_unavailable")
    if "designGate" not in vision:
        if "skipped" in vision:
            # A sealed record of a review that did not run on these pages.
            return {"status": "unavailable", "reason": str(vision["skipped"])}
        raise _publication_refused("svg_quality_recovery_review_unavailable")
    gate = _gate_intact(advisory)
    if gate is None:
        raise _publication_refused("svg_quality_recovery_review_unavailable")
    expected_binding = dict(jobId=str(job.id) if job else None,
        operationId=str(job.workspace_operation_id) if job and getattr(job, "workspace_operation_id", None) else None,
        presentationId=str(job.presentation_id) if job and getattr(job, "presentation_id", None) else None)
    if (_current_gate(advisory, pages) is None or gate.get("policy") != policy
            or gate.get("snapshotDigest") != content_digest(snapshot)
            or any((gate.get("binding") or {}).get(key) != value for key, value in expected_binding.items())):
        raise _publication_refused("svg_quality_recovery_review_required")
    verdicts = gate_design_verdicts(gate, [payload for payload, _ in pages])
    for (payload, _), entry in zip(pages, verdicts or [None] * len(pages), strict=True):
        if entry is not None:
            existing = payload.get(REVIEW_FLAG_KEY)
            if isinstance(existing, Mapping):
                # A staged deck's own stage review flagged the page already
                # (collect._flag_stage_review): both verdicts stand.
                from services.generation_core.quality.flag_classification import merge_flag_reasons
                entry = merge_flag_reasons(entry, *(existing.get("reasons") or [existing.get("reason")]))
            payload[REVIEW_FLAG_KEY] = entry
    return gate_design_review(gate, verdicts)


def flag_source_visibility(payload, index):
    """Flag a source page whose browser readback did not verify it."""
    from services.generation_core.quality.flag_classification import SOURCE_VISIBILITY_REASON, merge_flag_reasons
    from services.generation_core.quality.terminal_slide_flag_only import flagged_entry
    existing = payload.get(REVIEW_FLAG_KEY)
    payload[REVIEW_FLAG_KEY] = (merge_flag_reasons(existing, SOURCE_VISIBILITY_REASON) if isinstance(existing, Mapping)
                                else flagged_entry(index=index, reason=SOURCE_VISIBILITY_REASON,
                                                   attempted=False, outcome="not_attempted"))


__all__ = ["REVIEW_FLAG_KEY", "apply_quality_recovery_publication", "classify_pages", "deck_advisory",
           "flag_source_visibility", "page_outcome", "quality_recovery_decisions", "reclassify_pages",
           "compare_quality_recovery_candidates", "quality_recovery_advisory_pages"]


def _group_review_input_digest(group_context, group_renders, phase, ordinal, indices):
    public_context = {key: value for key, value in group_context.items() if key not in {'examples', 'priorCandidates'}}
    if baseline_review_active(group_context):
        public_context["reviewPrinciplesDigest"] = baseline_design_principles_digest(group_context)
    input_digest = content_digest(dict(context=public_context, examples=group_context['exampleDigests'],
        pngDigests=[sha256_hex(png) for png in group_renders],
        priorCandidates={index: {key: value for key, value in prior.items() if key != 'png'}
                         for index, prior in group_context['priorCandidates'].items()},
        groupId=f'phase-{phase}/group-{ordinal}', indices=indices))
    return input_digest

def _local_group_context(context, to_review, full_review=False):
    group_context = {**context, 'reviewScope': 'full' if full_review else 'local',
        'globalPageIndices': to_review, 'deckComplete': full_review,
        'pages': [{**context['pages'][index], 'index': local, 'deckIndex': index}
                  for local, index in enumerate(to_review)],
        'roles': [context['roles'][index] if index < len(context['roles']) else 'content' for index in to_review],
        'composition': context['composition'] if full_review else {},
        'priorCandidates': {local: context['priorCandidates'][index] for local, index in enumerate(to_review)
                            if index in context['priorCandidates']}}
    relevant_roles = {role for page in group_context['pages'] for role in page['referenceRoles']}
    actual_example_digests = {digest for page in group_context['pages']
                             for digest in page.get('authorExampleDigests') or []}
    group_context['examples'] = [example for example in context['examples']
        if (example['digest'] in actual_example_digests if actual_example_digests
            else bool(set(example.get('roles') or [example['role']]) & relevant_roles))]
    group_context['exampleDigests'] = sorted((example['digest'] for example in group_context['examples']))
    return group_context


def _reviewable_group_context(group_context, context, pages, indices):
    """Project a review request onto valid evidence, keeping durable deck IDs."""
    projected = _local_group_context(context, indices, group_context["reviewScope"] == "full")
    composition = (observe_svg_deck_composition([pages[index] for index in indices], quality_policy=True)
                   if group_context["reviewScope"] != "local" else {})
    result = {**group_context, "pages": projected["pages"], "roles": projected["roles"],
        "priorCandidates": projected["priorCandidates"], "composition": composition,
        "mandatoryEvidence": [context["mandatoryEvidence"][index] for index in indices],
        "globalPageIndices": indices,
        "flowUnreviewedPages": [index for index in range(len(pages)) if index not in indices]}
    if group_context["reviewScope"] == "global":
        result["representativeIndices"] = sorted({group["representative"] for group in composition["groups"]})
    return result

