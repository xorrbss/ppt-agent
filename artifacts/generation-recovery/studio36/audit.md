# Studio 36 recovery audit

Base d79032ee4. Paths below are relative to servers/fastapi. Evidence paths in baseline.json are relative to artifacts/generation-recovery. This is a historical offline comparison.

## Entry points and reuse

* V1 api/v1/ppt/endpoints/presentation_generate.py exposes generate_presentation_sync and generate_presentation_async. The generation_core authoring boundary in services/generation_core/authoring/author_slide_svg.py already supplies source_relationship_evidence, source_classification_coverage, svg_author_input_receipt, image preflight and author_slide_svg. Reuse these checks for source identity and authoring. V1 source_content/contracts.py and svg_templates/frame_selection.py under services provide source units and frame capacity logic.
* V2 api/v1/ppt/endpoints/studio_v2.py separates render_studio preview from start_document and render_source_studio. services/studio_v2/preview.py uses author.author_pages and composition.compose. The document path in operation.py reads source and calls director.direct_pages. premium_design leads to premium_request.py and premium_author.author_layer. local_page_review and request_page_review expose review separately from export_studio. A preview result cannot establish document persistence or export.
* Both paths interpret relationships, choose layouts, apply a frame and review output. Keep the V2 operation, ownership, edits and publication lifecycle. Reuse registered_frame.prepare_frame_set, bind_frame and compose_registered_svg for pinned frames and quality_review.local_review for initial checks. Keep V1 receipt checks at the boundary where IDs are available. Neither shared function names nor page numbers prove compatible source IDs.

## Missing contracts at this base

1. B, deterministic layout. Project SourceContentUnit through design-content/v1 with ordered source IDs, roles, groups, native objects and asset references. Adapt the V2 reader to this projection with explicit identity checks. Preserve originals outside the planning payload.
2. C, structured planning. Validate page-design/v1 against the projection and immutable template digest before composition. Reject invented, duplicate or missing assignments, unknown layouts and overflow. Use the same validator for fast and premium plans. Never dispatch by sample page number.
3. D, free SVG. Feed premium authoring a compact template-design/v1 projection from the registered snapshot and context. Preserve frame and editable object boundaries. Check the result against the same source obligations before publication. Keep paid generation explicit.
4. The three projections and end-to-end wiring remain to be demonstrated. Pilot scripts are comparison evidence only. No prototype content or page rules were copied into product code.

## Frozen evidence and limits

The seven-page input is a subset produced by hybrid/test7.py in original order 6, 12, 13, 15, 28, 35, 37. Its SHA-256 is local. The 37-page original digest and inventory are reported by pilot7/audit/audit.json and were not independently rehashed. A is a historical reference with unproven template revision. E is absent.

For each of B, C and D, review.py reports 455/455 required text records including 420/420 body records, 62/62 table cells and 55/55 required image occurrences. The field exact uses whitespace-stripped substring consumption in separate pools. Cells can include empty strings. Image matches count digest multiplicities. These measures cannot establish verbatim fidelity, native editability, chart values, object placement or legibility. Browser widths and JPGs are capture evidence only.

The sample-specific count is 14 page designs across 21 outputs. Count one explicit per-page plan in C/plans.json or authored start block in D/author.py per page, yielding C 7 and D 7. B/generate.py has 0 such designs. Exclude input selection, nested conditions within counted designs and generic geometry thresholds. This is a bounded count, not a repository-wide hardcoding scan.

hybrid/metrics7.json records 669.7 seconds, 14 requests, 1 retry, 650643 input and 116896 output tokens, and USD 9.880984 reported. review7.py and info7.py can write the same snapshot. No unique producer or variant attribution is established. Do not divide these totals into variant benchmarks. Null means unmeasured. Historical A and offline B/C/D lack comparable cost and timing evidence.

## Promotion gates

Require zero sample-specific routes, a verified source and template pin, ordered page identity, full record and occurrence accounting, verbatim readback including duplicates, native cell and chart data equality, and no unapproved additions. Require zero clipping, unintended overlaps or frame violations and a blinded comparison on unseen pages and another registered template. Measure time, retries, tokens and cost per bound run before claiming gains. Bind the export to the operation, hash downloaded bytes and verify all pages in read-only PowerPoint. These gates remain open.
