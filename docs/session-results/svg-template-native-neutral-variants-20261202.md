# Native fixed text: strict neutral OOXML variants

## Confirmed source diagnosis

The three blocked fixed text shapes on source slide 1 (IDs 160, 161 and 163) independently fail `_validate_neutral_shape_style` at its neutral-reference child validation. The shared `lnRef`, `fillRef` and `effectRef` have `idx=0` and no child, whereas the prior supported subset requires one exact zero-valued `scrgbClr` child. The empty `fontRef` with `idx=minor` is already supported and is not the first failing condition.

Each is one paragraph with one text run. Their run and paragraph-end properties also explicitly contain `u=none`, an empty `effectLst`, and an empty `uFillTx`; the prior XML allowlist and semantic child sequence reject these forms. Their text body omits `lstStyle`. These are unsupported-structure findings, not measured render mismatches, font-missing findings, or evidence of file corruption.

## Implemented support boundary

Only the existing native validator is changed: allow empty zero-index neutral references alongside the current exact zero-color form; allow the inactive underline value; admit ordered, unique, empty and attribute-free effect/underline-fill markers; permit the already-supported empty list-style node to be omitted. An underline-fill marker requires explicit `u=none`, because effective style comparison alone does not model underline state. Active underline, effect contents, child attributes, duplicates, out-of-order markers and nonzero style references remain rejected.

Original shape-property and text-body XML are retained. The existing source-versus-standalone run/paragraph-mark style checks, resolved paragraph defaults, font assets, bounds, text digests, stored record digests and native export contract remain in force. Real slide/layout/master context is used for source comparisons. Omitted list-style metadata is not assumed neutral without these checks.

## Scope and evidence

The native validator and its existing focused test module are the only intended code files. Their committed versions are identical to integration HEAD `1e65d4447`, so this follow-up is independent of the completed governing commit. Astra reviews the contract; Sol implements the bounded support. No live registration, generation, server reload, raster fallback or gate override is performed.

Focused validation passed: the single test_native_fixed_text_preserves_only_explicit_neutral_ooxml_forms case passed in 3.98 seconds, covering source-preserving positive forms and bounded rejection cases. Real-source OoxmlFrameContext.emit checks for shapes 160, 161 and 163 each produced a native record with spPr and txBody serialization exactly equal to the original source and a record digest. These calls used the source ZIP relationship resolver and the registered draft canvas/font manifest; no full-deck registration or export was performed.

The first evidence-report script accessed a nonexistent context.issues property after the source checks; the reporting harness was corrected and only the three source emissions were repeated. The unit test was not repeated. Bounded results are stored alongside this report in svg-template-native-neutral-source-check-20261202.json.

Astra approved the static contract review. Runtime recovery, publication, source-versus-generated visual comparison, and remaining paint/rich-text/raster review remain integration responsibilities. Passing this structural contract does not establish visual fidelity.
