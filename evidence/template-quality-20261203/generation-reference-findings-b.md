# Generation/reference delivery follow-up

Scope: generic template authoring and existing artifact inspection. Source PPTX files were not modified. No generation, browser, renderer, Office or server process was started. The implementation changes a prompt declaration; it does not establish improved visual quality or speed.

## Confirmed cause and change

The revision 4 source response in the supplied private quality-followup evidence contains an empty ordinary `references` mapping. Provider receipts for repaired pages 1, 2 and 5 each record one masked template render offered and sent, with zero missing. Their ordinary reference-image digest lists are empty. Those receipts establish recorded delivery, not an independently captured historical provider request.

`author_slide_svg.py` constructed the design-example availability declaration before appending masked template images. With no ordinary reference images it therefore said `style_prose_only_no_image_example`, even when a masked template image was subsequently attached to the same request. This is a concrete conflicting model instruction. It is not proof that this conflict caused every observed composition defect.

The declaration now distinguishes actual ordinary images, available masked template images, and prose-only guidance. Missing masked bytes still yield prose-only availability. The existing image order, owner-scoped selection/cache, mask creation, body-style vocabulary, source-image handling and free body composition remain unchanged. No normalization, verdict or runtime contract was edited.

The model receives ordinary style images first, then available masked body images with matching image indices, then any previous-render evidence and offered source images. The existing provider-wire test now checks the masked availability declaration, the absence of the contradictory prose-only declaration, missing-image behavior and exact decoded image bytes for both legacy and free-body paths.

## Bounded visual assessment

Terra high inspected five existing files read-only. Scores use 0 = unusable, 1 = major failure, 2 = clear defect, 3 = minor defect, 4 = no visible defect in the inspected evidence. Unknown is unscored, never a pass. Different pages were inspected in different output formats, so these observations do not establish same-page UI/PDF/Office fidelity.

| Page and artifact relative to supplied quality-followup directory | Layout | Readability | Spacing | Consistency | Content correctness | Observation |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| `snet-revision4-ui-current/slide-1.png` | 3 | 4 | 2 | 4 | Unknown | Small body cards and excessive lower whitespace. |
| `snet-revision4-ui-current/slide-2.png` | 3 | 2 | 3 | 3 | Unknown | Small body text; lower-card explanation separates from the sequence marker and interrupts reading order. |
| `snet-revision4-ui-current/slide-3.png` | 4 | 3 | 4 | 4 | Unknown | Dense, relatively small table text; no observed overlap or clipping. |
| `masked-revision4-office-resumed-203b3b75/4.png` | 4 | 4 | 4 | 4 | Unknown | Similar-height bar-like icons could be mistaken for quantitative encodings; semantic correctness needs source confirmation. |
| `masked-pdf-revision4/page-5.png` | 4 | 4 | 4 | 4 | Unknown | No obvious overlap or clipping observed. |

Fresh-content design dimensions:

- Layout: coherent hierarchy and reading order; related labels and explanations remain together.
- Readability: legible type, wrapping and contrast without clipping or overlap.
- Spacing: content-sized components, usable padding and deliberate whitespace, without requiring source density.
- Visual consistency: compatible type, color and component treatments across the deck.
- Content correctness: required statements, values, units and qualifications match the fixed input; arrows and chart geometry express only supplied relationships.

Separate fidelity dimensions: compare source template furniture against the generated page only where preservation is required; compare that exact generated page against its matching exported artifact for conversion fidelity. Neither dimension substitutes for fresh-content design quality. Source-template fidelity and content correctness were not scored in this bounded inspection because corresponding source evidence was not visually evaluated. The common empty upper band cannot be attributed to source or authoring solely from these images; normalization work owns that investigation.

## Frozen fresh-input comparison

`fresh-inputs-v1.json` was written and sent to the coordinator before the code change. Three exact new-content slides exercise a long title/brief body, a sequence with long explanations, and table/chart boundaries. The same input set is assigned to two template fixtures and an untemplated portrait control, nine pages per arm. Template names identify evaluation fixtures only; implementation has no customer, template or page-specific branches.

The fixture is an evaluation input manifest, not a directly executable API request. The coordinator/measurement worker must resolve the owner-scoped template pins and map the portrait canvas through the existing request interface before both runs. Its content, instructions and input-file hash must remain fixed between arms. The public generation request model has no seed field; reproducible inputs do not imply deterministic model output. Provider/model/reasoning settings, registration revisions, cache state, operation/artifact identities and timing must be recorded as specified in the manifest.

No fresh baseline or changed generation has run in this worker. No quality delta, performance gain or universal template acceptance is claimed. Heavy paired runs require coordinator scheduling.

## Validation and handoff

One narrow check completed: existing provider-wire delivery test selected from `tests/unit/test_svg_template_body_renders.py`, using the established environment Python from the integration worktree and this worktree's backend cwd. Result: **2 passed, 49 deselected, 20.74 seconds**. No additional test, build, lint or render checks were run.

The optional visual child finished. Local commit only; no push, merge or deployment. The compiled-spec-memory skill was unavailable in the active tools/catalog and checked local skill roots, so no spec record is claimed. The coordinator can record the confirmed delivery behavior with its available workflow.
