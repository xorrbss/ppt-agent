# Independent cleanup acceptance checklist

Scope: generic review of template cleanup and final PPTX conversion. Samples are reproduction inputs, never selection or deletion rules. This checklist is a pending acceptance plan, not a passed visual-quality or performance receipt.

## Independently observed baseline

- The existing five-page paired proof reports zero conversion issues and five source-design `empty_band` warnings. Faithful conversion does not establish acceptable source design or actual object removal.
- Its companion visual-proof receipt explicitly records `new_visual_review_performed=false`. Reading the receipts in this audit did not perform a new visual comparison.
- Current runtime acceptance explicitly retains those five source-design warnings and excludes a universal template/layout-quality claim. Historical failed review evidence must remain available.

## Classification cases

| Case | Reviewer expectation | Removal evidence |
| --- | --- | --- |
| Whitespace supporting grouping, emphasis or breathing room | No defect from occupancy alone | Preserve unless separately proven unnecessary |
| Background, decoration or a container with a meaningful relationship | No defect merely because it has no text | Preserve its visual/semantic role |
| Unexplained dead area or a semantically unused visible band/box materially weakening reading flow | Retain a source-design finding when established by visible/source evidence | Source-bound classification, precise element identity, reason and actual removal receipt |
| Hidden, transparent, fully occluded or otherwise nonrendering object | Do not infer a visible defect or successful deletion from raster images | Structural/source evidence; distinguish nonrendering from animation, grouping, relationships or a meaningful latent role |
| Visible content lost/displaced in Office | Conversion issue with bounded SOURCE/OFFICE evidence | Final artifact requires repair even when source design is acceptable |
| Same source-design defect in both images | Source finding remains separate from conversion fidelity | A conversion pass does not close the source finding |
| Source defect worsened in Office | Source finding plus conversion issue | Both causes need independent resolution |
| Ambiguous purpose, stale binding or missing page/evidence | No deletion authorization or unsupported pass | Retain uncertainty and existing fail-closed rejection |

## Required before/after acceptance evidence

1. Preserve the original user PPTX bytes and verify the source-file hash invariant. Use the existing normalization/masking/generation paths and a derived artifact only.
2. Bind cleanup provenance to the exact input/package/frame identity, source slide index, element identity, semantic role, classification reason and actual removal count. An `empty_band` label alone never authorizes deletion. Retained purposeful objects need an explicit reason when disputed. Do not claim nonrendering objects were removed from render similarity alone.
3. Establish actual structural removal in derived material, and in the final PPTX when claiming export cleanup. Check retained meaningful backgrounds, decoration, containers, content, headers and relationships. Distinguish intended cleanup from conversion loss.
4. With the coordinator reserving rendering resources, render the exact before/after artifacts and inspect every changed region at readable scale, plus page composition and adjacent-page continuity. Record that a new visual review actually occurred, reviewer, source revision, page mapping, artifact IDs/digests and render/renderer bindings. Blankness or thumbnail occupancy alone cannot prove semantics.
5. Compare the post-cleanup SOURCE baseline with its own final OFFICE artifact for conversion fidelity; do not compare a cleaned artifact to an unrelated historical source. Keep source-design findings, conversion differences, current bindings and historical receipts separate. No missing pages/images or mismatched digests may establish a pass.
6. Re-evaluate prior findings against the newly bound images. Resolve each warning only with current evidence; retain unresolved or uncertain findings and all prior operation/receipt history. Do not suppress warnings to make examples pass.
7. If performance is claimed, reserve resources with the coordinator and measure paired runs using the same input, configuration and comparable environment. Report stage timings and cleanup counts separately from quality; no speed claim follows from implementation or a single run.

## Current scope and remaining evidence

The reviewer change only adds semantic classification guidance to existing required source and paired visual requests. It does not perform cleanup, grant deletion permission, alter the response schema, relax a gate, rewrite prior findings or prove model behavior on actual rendered pages. Normalization/deletion implementation, fresh bound visual comparison, final artifact structural inspection, service acceptance and paired performance evidence remain integration work owned by the coordinator and respective workers.

The existing protocol versions remain compatible because response schemas and evidence requirements are unchanged; historical reviews remain historical evidence. The added prompt guidance does not establish equivalent old/new model verdicts or retroactively re-review an artifact.
