"""Rescue one SVG page that ran out of attempts instead of failing its deck.

The page attempt loop (``collect._page``) raises ``AuthoredStageError`` when a
page exhausts its budget. :func:`rescue_terminal_page` is the one place the SVG
driver decides what publishes in its place. A page's quality never fails the
deck; only a deck class that may not publish a flagged page does
(``ctx.runtime_profile.terminal_policy`` is ``fail``: an exact raster
reconstruction, or a rollout switch turned off). Every other deck walks the
same ladder and publishes the first page that renders, flagged:

a. **keep** the page the payload last rendered and measured, when all of its
   failures are layout failures (``quality/page_failure_kind.py``) and, for a
   source-reflow deck, it is still the verbatim source page -- ``svg:<code>``,
   ``verbatim_flag_only``;
b. **complete-content fallback**: an ordinary deck renders
   :func:`fallback.fallback_page_svg` from the slide's whole outline
   (``author:attempts_exhausted``, ``svg_fallback_page``); a source-reflow deck
   renders :func:`source_fallback.source_fallback_page`, a plain verbatim layout
   of the page's source units that must pass ``verify_source_receipt``
   (``author:source_verbatim_fallback``, ``svg_source_fallback_page``);
c. **failure placeholder**: the slide's title on a plain page
   (``author:placeholder``, ``svg_failure_placeholder``) -- the deck fails only
   when even this cannot render.

A template-redesign deck takes its own complete-content fallback instead of
b/c: a deterministic body composed into the page's frame
(``svg_template_fallback_page``). A frame with a fixed glyph preview
(``svg-template-frame/v3``) binds its published PNG to a glyph capture, so its
fallback runs through the page render step itself (``render.attempt_render``):
the same frame composition, screen placement, glyph materializer and marker
as an authored page, and the same publication check.

A deck admitted with the terminal-ladder pin (``LADDER_SNAPSHOT_KEY``,
``svg-terminal-ladder/v2``) changes two rungs; a deck without it walks the
ladder above exactly as before:

* when the page's last attempt failed validation, the previous valid render
  (``last_valid_svg``) is measured again with the attempt state it was first
  measured with (``record_last_valid_render``) and offered to rung a;
* a template-redesign deck whose template fallback is refused publishes a
  **template placeholder**: the frame with the slide's title alone as its body,
  proven like any template page (``author:placeholder``,
  ``svg_failure_placeholder``). A fixed-glyph (v3) frame's fallback and
  placeholder keep a page the render step measured below a quality gate when
  it passes the deck's publication check, as every other template page does.

A deck under a quality-recovery policy reserves its validated adaptation first
(``collect._page`` returns ``ScreenRecoveryPending``); a page that reaches this
module under that policy records why adaptation did not rescue it and then
takes the ladder like any other page.

Only a page-quality error of the page itself is rescued
(``quality/page_failure_kind.page_error_class``): a lost lease, broken evidence,
an uncertain provider purchase or a provider outage keep failing the deck,
because a substitute page cannot answer them.
"""

from __future__ import annotations

from copy import deepcopy
import logging

from services.svg_templates.selection_material import template_package
from services.svg_templates.glyph_fallback import effective_template_font_manifest
from services.authored_checkpoint_errors import AuthoredStageError
from services.generation_core.quality.flag_classification import FAILURE_PLACEHOLDER_OUTCOME
from services.generation_core.quality.page_failure_kind import (
    PAGE_QUALITY, page_error_class, quality_keeps_content,
)
from services.generation_core.quality.terminal_policy import TerminalPolicy
from services.generation_core.quality.terminal_slide_flag_only import flagged_entry
from services.svg_page_publication import set_svg_page
from utils.hashing import sha256_hex

LOGGER = logging.getLogger(__name__)

#: The authored author-stage placeholder's reason; ``author:`` marks a substitute.
FALLBACK_REASON = "author:attempts_exhausted"
FALLBACK_OUTCOME = "svg_fallback_page"
TEMPLATE_FALLBACK_OUTCOME = "svg_template_fallback_page"
#: The local attempt a fixed-glyph (v3) frame fallback records; its body bytes
#: are deterministic, so the receipt names the builder and the body digest.
TEMPLATE_GLYPH_FALLBACK_VERSION = "svg-template-frame-fallback/v1"
FLAG_ONLY_OUTCOME = "verbatim_flag_only"
SOURCE_FALLBACK_REASON = "author:source_verbatim_fallback"
SOURCE_FALLBACK_OUTCOME = "svg_source_fallback_page"
PLACEHOLDER_REASON = "author:placeholder"
PLACEHOLDER_OUTCOME = FAILURE_PLACEHOLDER_OUTCOME
#: The local attempt a fixed-glyph (v3) frame placeholder records.
TEMPLATE_GLYPH_PLACEHOLDER_VERSION = "svg-template-frame-placeholder/v1"
#: The terminal-ladder revision a deck freezes at admission (``svg_generation_admission``).
LADDER_SNAPSHOT_KEY = "svg_terminal_ladder"
LADDER_REVISION = "svg-terminal-ladder/v2"
#: The previous valid render's attempt state (``record_last_valid_render``).
LAST_VALID_RENDER_KEY = "last_valid_render"
#: The local attempt that measures the previous valid render again.
LAST_VALID_REMEASURE_VERSION = "svg-terminal-last-valid-remeasure/v1"

#: Payload keys a rescued page keeps from the attempt it replaces: identity for
#: resume, the attempt history the receipt already reports, and why a
#: quality-recovery adaptation did not rescue it.
_IDENTITY_KEYS = ("schema_version", "source_format", "input_digest", "source_manifest_ref",
                  "source_manifest_digest", "attempts", "model_attempt_count", "provider_failures",
                  "initial_quality", "quality_recovery_fallback")


def terminal_ladder_v2(snapshot) -> bool:
    """Whether a deck was admitted with the v2 terminal ladder (frozen at admission)."""
    return isinstance(snapshot, dict) and snapshot.get(LADDER_SNAPSHOT_KEY) == LADDER_REVISION


def _last_valid_state_keys():
    """Payload keys the render step reads for one drawing besides its SVG.

    An author attempt replaces each of them (``author.py``), so a later attempt
    leaves values that describe its own drawing, not the previous one.
    """
    from services.generation_core.drivers.svg.native_declarations import PAYLOAD_KEY
    return (PAYLOAD_KEY, "assetOffer", "svgAssetManifest", "fontAdvisories")


def record_last_valid_render(snapshot, payload, svg) -> None:
    """Keep the attempt state ``svg`` (the new ``last_valid_svg``) is measured with.

    Called by the render step where it sets ``last_valid_svg``; a no-op for a deck
    without the v2 ladder pin, whose payload keeps today's keys.
    """
    if not terminal_ladder_v2(snapshot):
        return
    payload[LAST_VALID_RENDER_KEY] = {
        "svg_sha256": sha256_hex(svg.encode()),
        "state": {key: deepcopy(payload[key]) for key in _last_valid_state_keys() if key in payload}}


def terminal_policy_of(ctx) -> TerminalPolicy:
    profile = getattr(ctx, "runtime_profile", None)
    return getattr(profile, "terminal_policy", TerminalPolicy.FAIL)


def is_exhausted_page(error: BaseException, index: int) -> bool:
    """Whether ``error`` ends this page on its quality: a final, page-level
    ``AuthoredStageError`` whose code is ``PAGE_QUALITY``."""

    return (isinstance(error, AuthoredStageError) and not error.retryable
            and error.slide_index == index and page_error_class(error.code) == PAGE_QUALITY)


async def rescue_terminal_page(*, ctx, request, index, content, payload, error, job, checkpoint, write_png,
                               read_png=None, presentation_id=None, async_session_maker=None):
    """``(payload, png)`` for a rescued page, or ``None`` to keep failing.

    ``png`` is ``None`` for a source-reflow page, as for every page of such a
    deck: publication reads its image from the checkpoint store.
    """

    policy = terminal_policy_of(ctx)
    if policy is TerminalPolicy.FAIL or not is_exhausted_page(error, index):
        return None
    from services.svg_templates.generation import template_selection, validate_template_publication_page
    selection = template_selection(getattr(ctx, "snapshot", {}) or {})
    template_redesign = bool(selection and selection["mode"] == "template-redesign")
    ladder_v2 = terminal_ladder_v2(getattr(ctx, "snapshot", None))
    template_rescue = _template_rescue if ladder_v2 else _template_fallback
    if ladder_v2:
        await _remeasure_last_valid(ctx=ctx, request=request, index=index, content=content, payload=payload,
                                    job=job, checkpoint=checkpoint, write_png=write_png,
                                    presentation_id=presentation_id, async_session_maker=async_session_maker)
    if template_redesign:
        # Keep the last render only when it carries the template's own
        # preservation proof; otherwise (no valid render, or a body outside
        # the frame) the template fallback below replaces it.
        svg = _last_rendered_svg(payload)
        intact = svg is not None
        if intact:
            try:
                from services.svg_templates.chapters import page_chapter
                validate_template_publication_page(ctx.snapshot, {**payload, "svg_content": svg},
                                                   index=index, count=ctx.count, content=content,
                                                   role=ctx.roles[index],
                                                   chapter=page_chapter(ctx, index))
            except (ValueError, TypeError, KeyError, IndexError):
                intact = False
        if not intact:
            # Outline bullets and title-only placeholders cannot preserve source objects.
            if getattr(ctx, "source_reflow", False):
                return None
            return await template_rescue(ctx=ctx, request=request, index=index, content=content,
                                            payload=payload, error=error, job=job, checkpoint=checkpoint,
                                            write_png=write_png, presentation_id=presentation_id,
                                            async_session_maker=async_session_maker)
    from services.svg_authoring_profile import read_quality_recovery_policy
    if read_quality_recovery_policy(getattr(ctx, "snapshot", {}) or {}):
        # Evidence only: the validated adaptation (reserved by collect in page
        # order) did not rescue this page, so the ladder below does.
        from services.generation_core.drivers.svg.quality_recovery import actual_provider_attempt_count
        prior = payload.get("quality_recovery_fallback") or {}
        payload["quality_recovery_fallback"] = {"status": "blocked",
            "reason": "validated_adaptation_exhausted" if actual_provider_attempt_count(payload) >= 3
                else "validated_candidate_unavailable",
            # Only a spent reservation is evidence worth keeping; an earlier
            # "blocked" marker is the one this replaces.
            "prior_reservation": prior if prior.get("status") == "reserved" else None}
        await checkpoint(job, index, payload=payload)
    kept = await _flag_only(ctx=ctx, index=index, payload=payload, error=error, job=job,
                            checkpoint=checkpoint, read_png=read_png)
    if kept is not None:
        return kept
    if template_redesign:
        if getattr(ctx, "source_reflow", False):
            return None  # No measured render with both frame and source proofs.
        # A generic substitute has no framed body/furniture preservation proof;
        # the template fallback earns one through the same template checks.
        return await template_rescue(ctx=ctx, request=request, index=index, content=content,
                                        payload=payload, error=error, job=job, checkpoint=checkpoint,
                                        write_png=write_png, presentation_id=presentation_id,
                                        async_session_maker=async_session_maker)
    if ctx.source_reflow:
        rescued = await _source_fallback(ctx=ctx, request=request, presentation_id=presentation_id,
            index=index, content=content, payload=payload, error=error, job=job, checkpoint=checkpoint,
            write_png=write_png, async_session_maker=async_session_maker)
    else:
        rescued = await _fallback(ctx=ctx, request=request, index=index, content=content, payload=payload,
                                  error=error, job=job, checkpoint=checkpoint, write_png=write_png)
    if rescued is not None:
        return rescued
    return await _placeholder(ctx=ctx, request=request, index=index, content=content, payload=payload,
                              error=error, job=job, checkpoint=checkpoint, write_png=write_png)


def _last_rendered_svg(payload):
    """The SVG the payload's ``quality``/``png_sha256`` measured, or ``None``.

    A validation failure clears ``svg_content`` while ``last_valid_svg`` still
    holds the page that was rendered; the render's ``source_digest`` is what
    binds either one to the measurement.
    """

    for svg in (payload.get("svg_content"), payload.get("last_valid_svg")):
        if svg and payload.get("source_digest") == sha256_hex(svg.encode()):
            return svg
    return None


def _failed_validation(payload) -> bool:
    attempts = payload.get("attempts")
    last = attempts[-1] if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict) else {}
    return bool(last.get("validation_error") or (last.get("receipt") or {}).get("validation_error"))


async def _remeasure_last_valid(*, ctx, request, index, content, payload, job, checkpoint, write_png,
                                presentation_id, async_session_maker) -> None:
    """Offer the previous valid render to the ladder when the last attempt failed validation.

    A page whose first drawing rendered and failed a quality gate goes back to
    the author; when that answer fails validation, the payload keeps no
    measurement (``quality``/``source_digest``/PNG) of any page, so rung a had
    nothing to keep. The previous drawing (``last_valid_svg``) is measured again
    by the page render step, as one local attempt, with exactly the attempt
    state it was measured with the first time (``record_last_valid_render``,
    bound to its digest). A render the step completed -- passed or measured
    below a gate -- becomes the payload the ladder reads; otherwise the payload
    and its checkpoint stay as they were. As in :func:`_glyph_frame_fallback`,
    an error of the render step that is neither a page-quality refusal nor one
    of the failure kinds it measured on this page (a lost fence, a store
    failure) propagates as itself.

    Composed pages only: a verbatim source page and a reconstructed raster page
    keep their own evidence, and a validated adaptation's ``last_valid_svg`` is
    another page's drawing (no recorded state binds it).
    """
    if ctx.source_reflow or ctx.raster_reconstruction or _last_rendered_svg(payload) is not None:
        return
    svg, recorded = payload.get("last_valid_svg"), payload.get(LAST_VALID_RENDER_KEY)
    if (not _failed_validation(payload) or not isinstance(svg, str) or not svg or not isinstance(recorded, dict)
            or recorded.get("svg_sha256") != sha256_hex(svg.encode())
            or not isinstance(recorded.get("state"), dict)):
        return
    from services.generation_core.drivers.svg import render

    candidate = deepcopy(payload)
    # Only this render's own measurement may stand: no earlier one is carried over.
    for key in (*_last_valid_state_keys(), "svg_content", "source_digest", "quality", "png_sha256", "png_path",
                "fixedGlyphPreview"):
        candidate.pop(key, None)
    candidate.update(deepcopy(recorded["state"]))
    candidate["attempts"].append({"kind": "local", "receipt": {
        "terminal_remeasure": LAST_VALID_REMEASURE_VERSION, "svg_digest": sha256_hex(svg.encode()),
        "validation_error": None}})
    try:
        # The drawing is already composed (frame, header, page number): the step
        # checks the server layers are exactly the ones it would add.
        await render.attempt_render(ctx=ctx, request=request, presentation_id=presentation_id, index=index,
            content=content, payload=candidate, svg=svg, ordinal=1, job=job, checkpoint=checkpoint,
            async_session_maker=async_session_maker, write_png=write_png, allow_existing_common_header=True)
    except AuthoredStageError as measured:
        measured_kinds = {failure.get("kind") for failure in (candidate.get("quality") or {}).get("failures", [])
                          if isinstance(failure, dict)}
        if page_error_class(measured.code) != PAGE_QUALITY and measured.code not in measured_kinds:
            raise
        # A measured gate failure after the page rendered keeps the rendered
        # page (checked below); anything earlier left no page to offer.
        LOGGER.warning("[svg] previous valid render measured %s slide=%d", measured.code, index + 1)
    except (ValueError, TypeError, KeyError, IndexError):
        LOGGER.warning("[svg] previous valid render not remeasured slide=%d", index + 1, exc_info=True)
    final = candidate.get("svg_content")
    if (not final or candidate.get("source_digest") != sha256_hex(final.encode())
            or not isinstance(candidate.get("quality"), dict) or not candidate.get("png_sha256")):
        await checkpoint(job, index, payload=payload)
        return
    payload.clear()
    payload.update(candidate)
    await checkpoint(job, index, payload=payload)
    LOGGER.warning("[svg] previous valid render remeasured slide=%d passed=%s", index + 1,
                   payload["quality"].get("passed"))


async def _flag_only(*, ctx, index, payload, error, job, checkpoint, read_png):
    svg, quality = _last_rendered_svg(payload), payload.get("quality")
    if svg is None or not isinstance(quality, dict) or not payload.get("png_sha256"):
        return None  # no rendered page to keep
    if not quality_keeps_content(quality):
        return None  # the kept page would lose content: the fallback holds all of it
    header_pages = getattr(ctx, "header_pages", None)
    header_page = header_pages[index] if header_pages else None
    if (isinstance(header_page, dict) and header_page.get("applied")
            and (quality.get("common_header") or {}).get("passed") is not True):
        # Publication requires a passed header measurement on every applied
        # page (refresh_svg_page_numbers), so keeping this page would fail the
        # whole deck later; the fallback page renders the header itself.
        return None
    png = None
    if ctx.source_reflow:
        from services.svg_source_layout import verify_source_receipt
        try:
            verify_source_receipt(svg, payload.get("source_preservation"), ctx.source_document, index)
        except (ValueError, TypeError, KeyError):
            return None  # the kept page must still be the verbatim source page
    else:
        png = read_png(payload) if read_png is not None else None
        if png is None or sha256_hex(png) != payload["png_sha256"]:
            return None
    payload["svg_content"] = svg
    payload["terminal"] = flagged_entry(index=index, reason=f"svg:{error.code}", attempted=False,
                                        outcome=FLAG_ONLY_OUTCOME)
    _bind_recovery_evidence(ctx, payload)
    await checkpoint(job, index, payload=payload)
    LOGGER.warning("[svg] terminal page kept flag-only slide=%d code=%s", index + 1, error.code)
    return payload, png


def _rescued_identity(payload):
    return {key: deepcopy(payload[key]) for key in _IDENTITY_KEYS if key in payload}


def _bind_recovery_evidence(ctx, payload):
    """Bind a rescued page like any rendered page of a quality-recovery deck,
    so a resume reuses it (``collect._page``) instead of calling it stale."""

    binding = getattr(ctx, "quality_recovery_input_binding", None)
    if binding:
        from services.generation_core.drivers.svg.quality_recovery import local_evidence_binding
        payload["quality_recovery_local_evidence"] = local_evidence_binding(binding, payload)


async def _fallback(*, ctx, request, index, content, payload, error, job, checkpoint, write_png):
    from services.generation_core.drivers.svg.fallback import fallback_page_svg
    from services.svg_presentation_checkpoint import _required_numeric_claims
    from services.svg_renderer import render_svg_with_metrics

    try:
        header_pages = getattr(ctx, "header_pages", None)
        svg = fallback_page_svg(content=content, role=ctx.roles[index], index=index, count=ctx.count,
                                width=ctx.canvas.width_px, height=ctx.canvas.height_px,
                                style_snapshot=ctx.snapshot,
                                header_page=header_pages[index] if header_pages else None,
                                minimum_font_px=_page_font_floor(ctx, request))
        async with ctx.render_semaphore:
            rendered = await render_svg_with_metrics(
                svg, width=ctx.canvas.width_px, height=ctx.canvas.height_px,
                instructions=request.instructions, required_text=_required_numeric_claims(content),
                **ctx.physical_kwargs)
    except (ValueError, TypeError, KeyError, IndexError):
        LOGGER.warning("[svg] fallback page render failed slide=%d", index + 1, exc_info=True)
        return None
    return await _publish_substitute(ctx=ctx, svg=svg, rendered=rendered, index=index, payload=payload, error=error,
        job=job, checkpoint=checkpoint, write_png=write_png, reason=FALLBACK_REASON,
        outcome=FALLBACK_OUTCOME, png_returned=True)


def _apply_substitute_header_quality(ctx, index, svg, quality):
    """Measure the server header on a substitute page as the page loop does.

    Publication requires a passed header measurement on every applied page;
    substitute pages rendered without one could never be published.
    """

    header_pages = getattr(ctx, "header_pages", None)
    header_page = header_pages[index] if header_pages else None
    contract = (getattr(ctx, "snapshot", None) or {}).get("common_header")
    if not (isinstance(header_page, dict) and header_page.get("applied") and isinstance(contract, dict)):
        return
    from services.generation_core.drivers.svg.render import _apply_common_header_quality
    from services.svg_master_furniture import master_furniture_receipt

    furniture = master_furniture_receipt(svg, ctx.snapshot, width=ctx.canvas.width_px,
                                         height=ctx.canvas.height_px, index=index, n=ctx.count,
                                         header_page=header_page)
    _apply_common_header_quality(quality, svg, contract, header_page, furniture)


#: Share of the body region a background picture must cover to count as lying under the text.
_BODY_PICTURE_SHARE = 0.15


def _picture_under_body(frame) -> bool:
    """Whether the template frame paints a picture (not only a flat colour) under the body region."""
    region = frame.body_region
    area = max(1e-9, region.width * region.height)
    for element in frame.elements:
        if element.layer != "background" or element.kind != "image":
            continue
        box = element.bounds
        overlap = (max(0.0, min(box.x + box.width, region.x + region.width) - max(box.x, region.x))
                   * max(0.0, min(box.y + box.height, region.y + region.height) - max(box.y, region.y)))
        if overlap / area >= _BODY_PICTURE_SHARE:
            return True
    return False


async def _template_fallback(*, ctx, request, index, content, payload, error, job, checkpoint, write_png,
                             presentation_id=None, async_session_maker=None):
    """Rescue a template-redesign page with a deterministic body inside the frame.

    The body keeps every outline line (``fallback.template_fallback_body_svg``)
    within the frame's body region and uses the frame's own faces; it is then
    composed, measured and proven with exactly the checks an authored template
    page passes (``compose_template_page``, ``master_furniture_receipt``,
    ``apply_template_body_quality``), so publication accepts it like any other
    page. A fixed-glyph (v3) frame's body goes through the page render step
    (:func:`_glyph_frame_fallback`). ``None`` -- the deck keeps failing -- when
    that proof does not hold.
    """

    from services.generation_core.drivers.svg.fallback import template_fallback_body_svg
    from services.svg_presentation_checkpoint import _required_numeric_claims

    try:
        context, frame, title_face, body_face = _template_page_inputs(ctx, index, content, payload)
        body = template_fallback_body_svg(content=content, width=ctx.canvas.width_px, height=ctx.canvas.height_px,
            body_region=context["body_region"], title_in_frame="title" in context["dynamic_fields"],
            title_face=title_face, body_face=body_face, style_snapshot=ctx.snapshot,
            body_background=context.get("body_background"), role=ctx.roles[index],
            body_photo=_picture_under_body(frame), minimum_font_px=_page_font_floor(ctx, request))
    except (ValueError, TypeError, KeyError, IndexError):
        LOGGER.warning("[svg] template fallback page failed slide=%d", index + 1, exc_info=True)
        return None
    if frame.schema_version == "svg-template-frame/v3":
        return await _glyph_frame_fallback(ctx=ctx, request=request, index=index, content=content, body=body,
            payload=payload, error=error, job=job, checkpoint=checkpoint, write_png=write_png,
            presentation_id=presentation_id, async_session_maker=async_session_maker)
    return await _publish_template_body(ctx=ctx, request=request, index=index, body=body, context=context,
        payload=payload, error=error, job=job, checkpoint=checkpoint, write_png=write_png,
        required_text=_required_numeric_claims(content), reason=FALLBACK_REASON,
        outcome=TEMPLATE_FALLBACK_OUTCOME, label="template fallback page")


def _template_page_inputs(ctx, index, content, payload):
    """``(context, frame, title_face, body_face)`` of a template substitute page.

    The page context is computed from the slide's own content, as publication
    computes it (``validate_template_publication_page``), whatever body the
    substitute draws.
    """
    from services.svg_templates.chapters import page_chapter
    from services.svg_templates.generation import context_frame, template_page_context

    context = template_page_context(ctx.snapshot, index, ctx.count, content, role=ctx.roles[index],
                                    chapter=page_chapter(ctx, index),
                                    saved_context=payload.get("svg_template_page"))
    frame = context_frame(ctx.snapshot, context)
    faces = sorted(context["font_faces"], key=lambda face: face["weight"])
    body_face = min(faces, key=lambda face: abs(face["weight"] - 400))
    title_face = min(faces, key=lambda face: abs(face["weight"] - 700))
    return context, frame, title_face, body_face


async def _publish_template_body(*, ctx, request, index, body, context, payload, error, job, checkpoint, write_png,
                                 required_text, reason, outcome, label):
    """Compose ``body`` into the page's frame, measure it and publish it once proven.

    The checks an authored template page passes (``compose_template_page``,
    ``master_furniture_receipt``, ``apply_template_body_quality``); ``None``
    when the body's paint is not proven inside the frame's body region.
    """
    from services.svg_master_furniture import master_furniture_receipt
    from services.svg_renderer import render_svg_with_metrics
    from services.svg_templates.generation import apply_template_body_quality, compose_template_page

    try:
        svg = compose_template_page(ctx.snapshot, body, context)
        furniture = master_furniture_receipt(svg, ctx.snapshot, index=index, n=ctx.count,
            width=ctx.canvas.width_px, height=ctx.canvas.height_px, template_page_context=context)
        async with ctx.render_semaphore:
            rendered = await render_svg_with_metrics(
                svg, width=ctx.canvas.width_px, height=ctx.canvas.height_px,
                instructions=request.instructions, required_text=required_text,
                font_manifest=effective_template_font_manifest(ctx.snapshot),
                **({"system_furniture": furniture} if furniture is not None else {}), **ctx.physical_kwargs)
        apply_template_body_quality(rendered.quality, svg, ctx.snapshot, context)
    except (ValueError, TypeError, KeyError, IndexError):
        LOGGER.warning("[svg] %s failed slide=%d", label, index + 1, exc_info=True)
        return None
    proof = rendered.quality.get("template_preservation") or {}
    if proof.get("body_paint_measured") is not True or rendered.quality.get("measurement_complete") is not True:
        LOGGER.warning("[svg] %s unproven slide=%d", label, index + 1)
        return None
    return await _publish_substitute(ctx=ctx, svg=svg, rendered=rendered, index=index, payload=payload,
        error=error, job=job, checkpoint=checkpoint, write_png=write_png, reason=reason,
        outcome=outcome, png_returned=True,
        extra={"svg_template_page": context, **({"system_furniture": furniture} if furniture is not None else {})})


async def _template_rescue(**kwargs):
    """The v2 ladder's template rungs: the complete-content fallback, then the placeholder."""
    rescued = await _template_fallback(**kwargs)
    if rescued is None:
        rescued = await _template_placeholder(**kwargs)
    return rescued


async def _template_placeholder(*, ctx, request, index, content, payload, error, job, checkpoint, write_png,
                                presentation_id=None, async_session_maker=None):
    """The template deck's last rung: the frame with the slide's title alone as its body.

    The template counterpart of :func:`_placeholder`, for a page whose complete
    content does not fit the frame's body region (or otherwise failed its
    proof). The body (``fallback.template_placeholder_body_svg``) is composed
    and proven exactly like the template fallback; the page context is the
    slide's own (:func:`_template_page_inputs`), so publication accepts it. It
    publishes flagged as ``svg_failure_placeholder``. ``None`` -- the deck keeps
    failing -- only when even this cannot be proven.
    """
    from services.generation_core.drivers.svg.fallback import template_placeholder_body_svg

    try:
        context, frame, title_face, body_face = _template_page_inputs(ctx, index, content, payload)
        body = template_placeholder_body_svg(title=str(content or ""), width=ctx.canvas.width_px,
            height=ctx.canvas.height_px, body_region=context["body_region"], title_face=title_face,
            body_face=body_face, style_snapshot=ctx.snapshot, body_background=context.get("body_background"),
            body_photo=_picture_under_body(frame), minimum_font_px=_page_font_floor(ctx, request))
    except (ValueError, TypeError, KeyError, IndexError):
        LOGGER.error("[svg] template placeholder failed slide=%d", index + 1, exc_info=True)
        return None
    if frame.schema_version == "svg-template-frame/v3":
        return await _glyph_frame_fallback(ctx=ctx, request=request, index=index, content=content, body=body,
            payload=payload, error=error, job=job, checkpoint=checkpoint, write_png=write_png,
            presentation_id=presentation_id, async_session_maker=async_session_maker,
            reason=PLACEHOLDER_REASON, outcome=PLACEHOLDER_OUTCOME,
            receipt={"template_placeholder": TEMPLATE_GLYPH_PLACEHOLDER_VERSION})
    # The placeholder carries no claim of the slide's numbers: it says what is missing by its flag.
    return await _publish_template_body(ctx=ctx, request=request, index=index, body=body, context=context,
        payload=payload, error=error, job=job, checkpoint=checkpoint, write_png=write_png, required_text=None,
        reason=PLACEHOLDER_REASON, outcome=PLACEHOLDER_OUTCOME, label="template placeholder")


async def _glyph_frame_fallback(*, ctx, request, index, content, body, payload, error, job, checkpoint,
                                write_png, presentation_id, async_session_maker, reason=FALLBACK_REASON,
                                outcome=TEMPLATE_FALLBACK_OUTCOME, receipt=None):
    """Rescue a page of a fixed-glyph (``svg-template-frame/v3``) frame.

    A v3 page publishes only with a ``fixedGlyphPreview`` marker: the frame's
    source-PDF glyph authority, the materializer that projected the frame's
    fixed text into the capture, the screen placement and the PNG, all bound to
    the composed SVG. The render step that measures an authored page is the
    only producer of that binding, so the fallback ``body`` is handed to it
    (``render.attempt_render``) as one local attempt: the same frame
    composition, screen placement, glyph capture and marker. The result must
    then pass the deck's own publication check for this page
    (``validate_template_publication_page`` and the PNG digest). Otherwise the
    page's checkpoint is put back as it was and ``None`` keeps the deck failing.

    Only a page-quality refusal declines the rescue; an integrity error (a lost
    fence, a store failure) raised by the render step propagates as itself.

    Under the v2 ladder (:func:`terminal_ladder_v2`) a page the render step
    completed and then measured below one of its quality gates is not refused
    for that alone: like every other template page it publishes flagged when it
    passes the publication check. ``reason``/``outcome`` name the substitute
    (the fallback, or the placeholder with its own ``receipt``).
    """
    from services.generation_core.drivers.svg import render
    from services.svg_templates.chapters import page_chapter
    from services.svg_templates.frame_fonts import bytes_digest
    from services.svg_templates.generation import validate_template_publication_page

    rescued = _rescued_identity(payload)
    rescued.setdefault("attempts", []).append({"kind": "local", "receipt": {
        **(receipt or {"template_fallback": TEMPLATE_GLYPH_FALLBACK_VERSION}), "body_digest": sha256_hex(body.encode()),
        "validation_error": None}})
    # Every checkpoint the render step writes already names the substitute, so
    # a resume never takes this page for an authored one.
    rescued.update(terminal=flagged_entry(index=index, reason=reason, attempted=False,
                                          outcome=outcome), terminal_error=error.code)
    if payload.get("author_body_svg") and payload.get("header_author_attempt_identity"):
        # As in _publish_substitute: the header choice promotes the author's body.
        rescued.update(author_body_svg=payload["author_body_svg"],
                       header_author_attempt_identity=deepcopy(payload["header_author_attempt_identity"]))
    keep_measured = terminal_ladder_v2(ctx.snapshot)
    written = {}

    def write_and_keep_png(png):
        written["png"] = png
        return write_png(png)
    try:
        try:
            result = await render.attempt_render(ctx=ctx, request=request, presentation_id=presentation_id,
                index=index, content=content, payload=rescued, svg=body, ordinal=1, job=job, checkpoint=checkpoint,
                async_session_maker=async_session_maker, write_png=write_and_keep_png if keep_measured else write_png)
        except AuthoredStageError as measured:
            final = rescued.get("svg_content")
            if (not keep_measured or page_error_class(measured.code) != PAGE_QUALITY or not final
                    or rescued.get("source_digest") != sha256_hex(final.encode())
                    or not isinstance(written.get("png"), bytes)
                    or sha256_hex(written["png"]) != rescued.get("png_sha256")):
                raise
            # The page rendered and was measured below a gate: the publication
            # check below decides, as for any template page.
            LOGGER.warning("[svg] glyph frame substitute measured %s slide=%d", measured.code, index + 1)
            result = rescued, written["png"]
        if result is render.RETRY:
            raise ValueError("svg_template_glyph_fallback_unrendered")
        _measured, png = result
        validate_template_publication_page(ctx.snapshot, rescued, index=index, count=ctx.count, content=content,
                                           role=ctx.roles[index],
                                           chapter=page_chapter(ctx, index))
        if not isinstance(png, bytes) or bytes_digest(png) != rescued["fixedGlyphPreview"]["pngDigest"]:
            raise ValueError("svg_template_glyph_publication_png_mismatch")
    except AuthoredStageError as declined:
        if page_error_class(declined.code) != PAGE_QUALITY:
            raise
        LOGGER.warning("[svg] glyph frame fallback page refused slide=%d code=%s", index + 1, declined.code)
        await checkpoint(job, index, payload=payload)
        return None
    except (ValueError, TypeError, KeyError, IndexError):
        LOGGER.warning("[svg] glyph frame fallback page unproven slide=%d", index + 1, exc_info=True)
        await checkpoint(job, index, payload=payload)
        return None
    _bind_recovery_evidence(ctx, rescued)
    await checkpoint(job, index, payload=rescued)
    LOGGER.warning("[svg] terminal page replaced slide=%d outcome=%s code=%s", index + 1, outcome, error.code)
    return rescued, png


async def _publish_substitute(*, ctx, svg, rendered, index, payload, error, job, checkpoint, write_png,
                              reason, outcome, png_returned, extra=None):
    if not getattr(ctx, "source_reflow", False):
        try:
            _apply_substitute_header_quality(ctx, index, svg, rendered.quality)
        except (ValueError, TypeError, KeyError):
            LOGGER.warning("[svg] substitute page header measurement failed slide=%d", index + 1, exc_info=True)
            return None
    try:
        fields = {}
        set_svg_page(fields, svg_content=svg, content={"svgReceipt": _rescued_identity(payload)},
                     quality=rendered.quality)
    except ValueError:
        LOGGER.warning("[svg] substitute page measurement unbound slide=%d", index + 1, exc_info=True)
        return None
    rescued = fields["content"]["svgReceipt"]
    if payload.get("author_body_svg") and payload.get("header_author_attempt_identity"):
        # A common-header candidate's representative page: the header choice
        # promotes the author's body, not this substitute, and the regular
        # page loop then measures and rescues that body like any other page.
        rescued.update(author_body_svg=payload["author_body_svg"],
                       header_author_attempt_identity=deepcopy(payload["header_author_attempt_identity"]))
    rescued.update(svg_content=fields["svg_content"], source_digest=sha256_hex(fields["svg_content"].encode()),
                   **write_png(rendered.png),
                   terminal=flagged_entry(index=index, reason=reason, attempted=False, outcome=outcome),
                   terminal_error=error.code, **(extra or {}))
    _bind_recovery_evidence(ctx, rescued)
    await checkpoint(job, index, payload=rescued)
    LOGGER.warning("[svg] terminal page replaced slide=%d outcome=%s code=%s", index + 1, outcome, error.code)
    return rescued, (rendered.png if png_returned else None)


def _page_font_floor(ctx, request):
    """The readability floor an authored page of this deck is held to (CSS px)."""
    from services.document_canvas_generation import generation_font_floor

    floor = generation_font_floor(request.instructions, getattr(request, "_document_canvas", None))
    if ctx.snapshot.get("readability_policy") is not None:
        from services.document_canvas_generation import svg_quality_font_floor

        floor = max(floor, svg_quality_font_floor(ctx.snapshot["readability_policy"]))
    return floor


def _source_fallback_floor(ctx, request):
    from services.document_canvas_generation import source_restyle_font_floor

    floor = source_restyle_font_floor(request.instructions, getattr(request, "_document_canvas", None))
    if ctx.snapshot.get("readability_policy") is not None:
        from services.document_canvas_generation import svg_quality_font_floor

        floor = max(floor, svg_quality_font_floor(ctx.snapshot["readability_policy"]))
    return floor


async def _source_fallback(*, ctx, request, presentation_id, index, content, payload, error, job,
                           checkpoint, write_png, async_session_maker):
    from services.generation_core.drivers.svg import render
    from services.generation_core.drivers.svg.source_fallback import SOURCE_FALLBACK_VERSION, source_fallback_page
    from services.svg_contract import source_digest
    from services.svg_source_layout import verify_source_receipt

    header_pages = getattr(ctx, "header_pages", None)
    try:
        svg, preservation = source_fallback_page(
            ctx.source_document, index, ctx.snapshot,
            image_slots={candidate.occurrence_id: slot for slot, candidate in ctx.planned[index].items()},
            width=ctx.canvas.width_px, height=ctx.canvas.height_px,
            minimum_font_px=_source_fallback_floor(ctx, request), validated_pages=ctx.source_units,
            header_page=header_pages[index] if header_pages else None)
    except (ValueError, TypeError, KeyError):
        LOGGER.warning("[svg] source fallback page unavailable slide=%d", index + 1, exc_info=True)
        return None
    rescued = _rescued_identity(payload)
    # One local attempt records the deterministic page; the provider attempts
    # before it stay as they were. The ordinary source render measures it.
    rescued.setdefault("attempts", []).append({"kind": "local", "receipt": {
        "source_fallback": SOURCE_FALLBACK_VERSION, "source_preservation": preservation,
        "source_digest": source_digest(svg), "validation_error": None}})
    rescued.update(svg_content=svg, source_preservation={**preservation, "font_profile": ctx.source_font_profile})
    try:
        await render.attempt_render(ctx=ctx, request=request, presentation_id=presentation_id, index=index,
            content=content, payload=rescued, svg=svg, ordinal=1, job=job, checkpoint=checkpoint,
            async_session_maker=async_session_maker, write_png=write_png)
    except AuthoredStageError as rendered_error:
        # A measured failure after the page rendered keeps the rendered page
        # (checked below); anything earlier left no page to publish.
        LOGGER.warning("[svg] source fallback page measured %s slide=%d", rendered_error.code, index + 1)
    except (ValueError, TypeError, KeyError):
        LOGGER.warning("[svg] source fallback page render failed slide=%d", index + 1, exc_info=True)
        return None
    final = rescued.get("svg_content")
    if (not final or rescued.get("source_digest") != sha256_hex(final.encode())
            or not rescued.get("png_sha256") or not isinstance(rescued.get("quality"), dict)):
        return None
    try:
        verify_source_receipt(final, rescued.get("source_preservation"), ctx.source_document, index)
        if rescued["source_preservation"].get("native_tables"):
            # Publication projects these into native tables; prove it here,
            # where a refusal still has the placeholder to fall back to.
            from services.authored_canvas import request_canvas_metadata
            from services.generation_core.drivers.svg.native_publish import canvas_point_per_px
            from services.svg_source_native_tables import source_table_native_objects
            source_table_native_objects(final, rescued["source_preservation"], ctx.source_document, index,
                                        pt_per_px=canvas_point_per_px(request_canvas_metadata(request)))
    except (ValueError, TypeError, KeyError):
        LOGGER.warning("[svg] source fallback page does not bind slide=%d", index + 1, exc_info=True)
        return None
    rescued.update(terminal=flagged_entry(index=index, reason=SOURCE_FALLBACK_REASON, attempted=False,
                                          outcome=SOURCE_FALLBACK_OUTCOME), terminal_error=error.code)
    _bind_recovery_evidence(ctx, rescued)
    await checkpoint(job, index, payload=rescued)
    LOGGER.warning("[svg] terminal page replaced slide=%d outcome=%s code=%s", index + 1,
                   SOURCE_FALLBACK_OUTCOME, error.code)
    return rescued, None


async def _placeholder(*, ctx, request, index, content, payload, error, job, checkpoint, write_png):
    from services.generation_core.drivers.svg.fallback import placeholder_page_svg
    from services.svg_renderer import render_svg_with_metrics

    width, height = ctx.canvas.width_px, ctx.canvas.height_px
    try:
        if ctx.source_reflow:
            from services.generation_core.drivers.svg.source_fallback import source_page_title
            from utils.svg_template_fonts import FONT_FAMILY, trusted_font_marker

            title = source_page_title(ctx.source_units[index]) or str(content or "")
            svg = placeholder_page_svg(title=title, width=width, height=height, font_family=FONT_FAMILY)
            # The same hard minimum every source page renders under.
            render_kwargs = {"instructions": None, "minimum_font_px": _source_fallback_floor(ctx, request),
                             "source_font_profile": trusted_font_marker()}
        else:
            from services.svg_trusted_fonts import DEFAULT_FONT_FAMILY

            header_pages = getattr(ctx, "header_pages", None)
            svg = placeholder_page_svg(title=str(content or ""), width=width, height=height,
                font_family=DEFAULT_FONT_FAMILY, index=index, count=ctx.count, style_snapshot=ctx.snapshot,
                header_page=header_pages[index] if header_pages else None,
                minimum_font_px=_page_font_floor(ctx, request))
            render_kwargs = {"instructions": request.instructions}
        async with ctx.render_semaphore:
            rendered = await render_svg_with_metrics(svg, width=width, height=height, **render_kwargs,
                                                     **ctx.physical_kwargs)
    except (ValueError, TypeError, KeyError, IndexError):
        LOGGER.error("[svg] failure placeholder render failed slide=%d", index + 1, exc_info=True)
        return None
    return await _publish_substitute(ctx=ctx, svg=svg, rendered=rendered, index=index, payload=payload, error=error,
        job=job, checkpoint=checkpoint, write_png=write_png, reason=PLACEHOLDER_REASON,
        outcome=PLACEHOLDER_OUTCOME, png_returned=not ctx.source_reflow)


__all__ = [
    "FALLBACK_OUTCOME", "FALLBACK_REASON", "FLAG_ONLY_OUTCOME", "TEMPLATE_FALLBACK_OUTCOME",
    "TEMPLATE_GLYPH_FALLBACK_VERSION", "TEMPLATE_GLYPH_PLACEHOLDER_VERSION",
    "LADDER_REVISION", "LADDER_SNAPSHOT_KEY", "LAST_VALID_REMEASURE_VERSION", "LAST_VALID_RENDER_KEY",
    "PLACEHOLDER_OUTCOME", "PLACEHOLDER_REASON", "SOURCE_FALLBACK_OUTCOME", "SOURCE_FALLBACK_REASON",
    "is_exhausted_page", "record_last_valid_render", "rescue_terminal_page", "terminal_ladder_v2",
    "terminal_policy_of",
]
