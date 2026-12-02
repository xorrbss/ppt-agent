# Export font binding repair — 2026-12-02

## Cause and scope

The retained three-slide bundle sealed a deck-wide font manifest but kept two frames bound to their original, smaller manifests. The native worker correctly rejected those digest mismatches. The original source font assets were present unchanged in the deck manifest; this is a sealing-authority mismatch, not missing fonts.

Production ownership is limited to `services/svg_export_operation.py` and `services/svg_templates/frame_attestation.py`. The worker digest equality check remains unchanged. There is no registration, stored-page mutation, raster fallback, gate change, or typography expansion.

## Contract

The seal path first reconstructs the authoritative original template receipt and requires exact equality with the stored receipt. The rebind helper resolves its original frame, validates both manifest payloads and unique asset identities, requires the entire original asset set unchanged in the export manifest, disallows new alias/weight ambiguity, and validates native mappings against both manifests. It deep-copies the receipt and changes only the binding font-manifest digest and its binding digest.

The duplicate `assets.systemFurniture` receipt must equal the original authoritative receipt before receiving the same checked rebound copy. Existing source/placement/lineage manifests and CAS artifacts are untouched. Missing/None legacy asset bindings remain unchanged.

## Actual evidence

The retained bundle SHA-256 is `df9b615b59a3d6705ef60ae271f0e4dcecb30ce047639ba2be10cdfdbcf606b8`. Source authority came from the matching `draft-native-review.private.json` package; all three source frame digests and deterministic adaptation IDs/digests exactly matched the retained page contexts. Input artifacts were read by verified SHA-256 from the integration cache, without writes.

The read-only retained replay confirmed original pages 0 and 1 fail the unchanged native constructor and page 2 succeeds. Checked rebind then passes that constructor for all three pages. Original frame font asset sets of 3, 3, and 4 assets are exactly preserved; only the two binding digests change; both sealed receipt copies agree; page 2 is a no-op and retained inputs are unchanged. Bounded machine-readable evidence is in `svg-template-export-font-rebinding-proof-20261202.json`.

Astra approved the two-file authority contract and implementation by read-only review. The one focused selector `tests/unit/test_svg_template_native_fixed_text.py::test_native_export_font_rebinding_preserves_original_authority` passed (1 passed in 6.32 seconds). It covers unchanged originals, both receipt copies, constructor before/after behavior, missing/changed assets, duplicate IDs, alias/weight ambiguity, stale bindings and mappings, dynamic-only frames, and legacy handling. Two earlier attempts failed on test fixture prerequisites (review-only layer structure, then missing visible body text); only the fixture was corrected before rerunning this same selector. No broader suite, build, or lint was run.

## Integration boundary

The integration target inspected was `80a0b08b242bdddd8c90141a35ed205cf9d61336`; the two production files matched this worker base before editing. Integration owns runtime mutation. After cherry-picking the separate owned commit, it must reseal/retry export through the normal operation path. A constructor replay is not proof of successful full PPTX conversion, rendering, publication, or font fidelity.
