# Source-bound template object cleanup

Cleanup runs inside the existing OOXML frame extractor for new registrations,
draft revisions, and retained-source template updates. It excludes approved
objects before fixed/body classification and raster preservation. It does not
rewrite the uploaded PPTX, prune rendered SVG, or alter previously published
versions. Header text coordinates and bindings are retained.

## Existing-template update recipe

1. Read the current template head, its retained source snapshot, and its existing
   frame reviews. Inspect the original object and the affected output. An
   `empty_band` warning alone does not authorize a removal classification.
2. For a redundant visible band or box, compute the source file digest with
   `frame_fonts.bytes_digest` and the exact source shape digest with
   `frame_ooxml.xml_digest`, parsing the retained package part with `secure_xml`.
   Supply the existing frame review with `cleanupRemovals`, a list containing:
   `source_digest`, `source_part`, `shape_id`, `shape_digest`, and `role`.
   The role is `redundant_empty_band` or `redundant_empty_box`; digest values use
   the `sha256:` prefix. Keep the existing `fixedShapeIds`, `bodyRegion`, header
   fields, role and shared-header selection unless separately reviewed.
3. Send the review through the existing
   `PATCH /api/v1/ppt/svg-templates/v1/{template_id}` route with the current
   `expectedHeadRevision`. The analysis creates a draft using the same retained
   source snapshot. The draft-review endpoint accepts the same field for a new
   registration. No new endpoint or production-data repair is required.
4. Inspect the resulting frame's `cleanup_receipts`, source/frame digests,
   rendered frame, header positions, and publication review evidence. Reuse the
   existing masked source/reference pipeline for generation acceptance.
5. Publish the reviewed draft using the existing publish route. This creates
   the next immutable template version. Earlier version pins and source bytes
   remain available for the existing template replacement/rollback flow.

The agent can supply these evidence-backed classifications under the user's
cleanup authorization. There is no additional per-object user approval prompt.
Omitted/null `cleanupRemovals` preserves prior selections when another frame
review is submitted; an explicit empty list clears them for a new draft.

## Conservative automatic rule and evidence

Automatic removal currently covers only empty top-level native shapes with
explicit local `noFill` on both fill and line, without effects or rendering
extensions. Missing paint is not proof: it can inherit. Groups, placeholders,
dynamic/reviewed header holders, referenced shapes, text, fields, bullets,
images, hyperlinks, and relationship-bearing objects are retained. Visible
removal accepts only explicitly classified empty rectangles/rounded boxes,
rejects full-page backgrounds, and fails on stale source/shape digests.

Each removed source object gets a server-derived receipt with its original
source and shape digest, source part/shape ID, rule, reason and bounds. The
frame's identity supplies its source page; count receipts by reason for removal
counts. Receipts participate in the new frame/package digest, while empty
receipts are omitted from serialization to preserve historical digests.
Removed shapes contribute no fixed/body bounds or body-composition evidence.

An explicit reviewed body region remains authoritative. Removing a band does
not silently move a header or replace an explicit body-region selection.
Final acceptance must compare the new rendered version and same-input output
against the prior version, verify source hashes, and distinguish structural
removal from export fidelity. No performance claim follows from this rule.
