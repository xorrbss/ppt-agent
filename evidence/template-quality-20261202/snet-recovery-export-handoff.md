# SNET recovery and export handoff — 2026-12-02

Status: SNET registration, review, publication, one three-page generation, actual PPTX export and three-slide Office rendering completed. Manual visual comparison is complete with typography differences recorded. The automated release-readiness gate remains blocked because its visual advisory is unavailable; no release-ready claim is made. This is a separate SNET run, not a CJ before/after comparison.

## Published identity and generated document

- Integrated export-sealing commit: `3643c4ae0` (source `d4a7bec7a`); the author's focused negative-case test passed 1/1 and was not repeated.
- Integrated native-typography commit: `80a0b08b242bdddd8c90141a35ed205cf9d61336` (source `6a440c516e396e5484c7d0972960bc205d858027`).
- Template: `598a8650-03c2-4d0c-97c6-5ead22dad9c1`, revision **1**.
- Pin: `sha256:77374005e36daf184885216ff4c1b1d2f1cc3b0fec5054f2390230f02e956012`.
- Original source: `AX_SNET_134p_compatible.pptx`, SHA-256 `6ed654153df5a1790525fe107970d426333d1878bf709a46c831002715c480fa`.
- Selected source pages: 1 / 9 / 10 (cover / contents / common body). The 134-page original was not regenerated.
- Recovery registration: `30ad1819-b281-46f2-aed3-86c4f9084566`, succeeded.
- Corrected review: `0abfc50a-17bd-48e4-8323-4583f862b778`, succeeded; zero blocked issues on the three selected frames. Review-required source/raster/classification findings were reviewed before publication.
- New document: `d9f751b2-7e48-4501-bf38-7c2ab7a1e613`, revision 1.
- Generation: `382d4139-de4e-4322-81bf-3b2d1bf85c2f`, completed; automatic quality result 3 passed / 0 flagged.
- Actual editor: http://localhost:5112/presentation?id=d9f751b2-7e48-4501-bf38-7c2ab7a1e613

## Recovery diagnosis and preserved contracts

The earlier failed analysis `406190df-3ea0-4ac3-83d9-3a2f9e43610a` contains a persisted governing field rejected by the older schema and accepted by the integrated governing schema. This proves an old-schema incompatibility, not a unique runtime stack location: the stored error omitted the original stack. Failed-draft PATCH is correctly refused; supported recovery used a fresh same-template registration and bound review/publication to the new successful operations.

The native fix accepts semantic no-op OOXML variants without deleting original XML or weakening publication gates. Source shape IDs 160 / 161 / 163 retain structurally equivalent original shape/text XML and matching source digests. This is source-preserving parsing support, not a normalization implementation. Actual recovered previews restore previously missing cover fixed text. Original header, glyphs, images, background and footer remain template furniture; the content region is newly composed.

The real review UI showed the governing option selected and the rich-text run mapping retained. New content is synthetic verification content; it does not copy the source customer body or invent customer facts. The body frame governing value equals its standalone input lead paragraph exactly, with source-span/content/value digest evidence. Cover and contents do not select governing. Frozen generation input contains both composition-guidance locations and the exact published pin; this is not a separate model-prompt checkpoint audit.

One admission was refused because a prepared request retained the previous CJ canvas. After setting the published SNET canvas (10799763 × 7559675 EMU; 1280 × 896 logical units), one actual generation ran. No second generation has been attempted.

## Actual UI visual review

| Criterion | Observed result | Remaining limit |
| --- | --- | --- |
| Cover furniture | Original background, logo, fixed branding and date retained; new title visible | New lower-left body is small relative to the hero title; Office fixed cover text matches the source appearance, while new title/body is heavier than browser UI |
| Contents | New three-row panel is balanced and legible on the source background | Not a literal source-body reproduction; Office panel positions agree, with heavier text |
| Common body | Blue header, server image, cyan governing band and page furniture retained; new table and principles block fit | Breadcrumb repeats the page title; Office governing is bold and single-color, browser governing is visibly lighter |
| Clipping and overlap | None obvious in the three captured actual UI frames | All three actual Office slides were also inspected, with no obvious clipping or overlap |
| Uploaded fonts | Eight successful font fetches and computed Paperlogy family observed | Subsequent CDP probe confirmed custom Paperlogy 4 Regular glyph use in the two visible slide frames (duplicate editor/thumbnail frames); API exposes no weight/style metadata, and all weights were not proven |
| Source fidelity | Native cover XML/source digests match the original; source/frame previews inspected | Office comparison confirms cover furniture and common header/image positions; browser/Office weight differences remain visible |

Actual Office rendering extends the evidence beyond geometry, but visible typography differences prevent a strict browser/Office visual-match claim. No speed improvement is claimed.

## Export diagnosis and resolved execution blocker

1. Automatic export `878cff7a-a073-4ed8-bd8b-6103ae4c1ab5` failed `svg_export_version_mismatch`. A retained-input import probe proved the isolated child imported the dirty root checkout through the shared virtual-environment path instead of this integrated checkout. Both document revisions were 1; this was a converter provenance mismatch.
2. Only the owned export-controller launch configuration was corrected to prepend the integrated FastAPI module root. The managed export controller was restarted; a second probe confirmed the sealed bundle and child converter digest matched. No source files, other services, database contents or strict checks were changed for this runtime correction.
3. Export-only retry `dcc2bcf2-1d26-4880-9dab-55e0ba3dd94f` reached native frame context construction and failed `svg_template_native_fixed_text_unsupported`, surfaced as `svg_export_valueerror`. Read-only replay of retained sealed inputs identifies the strict font-manifest equality check in `frame_native_text.py`.
4. The first two frame bindings retain their page-local font-manifest digests while the export bundle supplies a single deck manifest. Frame 3 matches the deck digest. Thus source-preserving native parsing is fixed, but trusted export sealing must reconcile verified per-frame assets with the deck manifest. The strict worker check remains enabled. The separately owned sealing fix was then integrated; strict worker validation remained unchanged.

5. The trusted sealing fix verifies the original receipt and exact original font assets before constructing the deck-manifest binding. After managed API/export-controller reload, export-only operation `50b05cd6-6758-4967-a2ec-43b6dd96a7b2` succeeded on the existing revision-1 document. No regeneration occurred.

Actual artifact: `68a5a8ad-1cf1-48ea-846d-6c4a83165dfc`, 910876 bytes, SHA-256 `28327a26240942b12f99f6ceb90a6390ee129f4d129ff3fba535858796a50bbf`. Downloaded file: `SNET-three-page-generated.pptx` in the private evidence root. Its package contains 3 slides, 8 media files and 44 native text runs. PowerPoint rendered all three pages into `generated-office/slide-1.png` through `slide-3.png`; only the owned presentation was closed, and PowerPoint itself was not quit.

Authoring, geometry/font and native OOXML coverage checks passed. Native coverage reports zero unbound shapes, primitives or relationships and zero geometry mismatches. Nevertheless, the persisted quality report has `visualReview=failed`, reason `svg_visual_advisory_unavailable`, and `releaseReadiness=blocked`. The manual Office comparison above does not overwrite that system gate. Performance remains not assessed. This distinction is an explicit unfinished release gate, not an export failure.

## Evidence and runtime handoff

Private evidence root: `C:/Users/ibiz/AppData/Local/Temp/cj-v10-template-20261202/integration-paired/snet/`.

- Source/frame preview evidence: `native-recovered-previews/`, `recovered-review-proof.json`.
- Actual review UI: `native-recovery-governing-ui.png`, `native-recovery-ui-proof.json`.
- Actual generated UI: `generated-ui-slide-1.png`, `generated-ui-slide-2.png`, `generated-ui-slide-3.png`, `generated-actual-ui.png`, `generated-ui-proof.json`.
- Actual artifact/Office proof: `SNET-three-page-generated.pptx`, `generated-office/`, `final-export-office-proof.json`, `generated-slide-platform-font-proof.json`.
- Generation fidelity: `generated-source-fidelity-proof.json`, `generated-svg/`, `generation-operation-db.private.json`.
- Export diagnosis: `export-child-import-proof.json`, `export-child-fixed-import-proof.json`, `export-replay-proof.json`, `export-font-binding-mismatch-proof.json`, `diagnose-export-bundle.py`.
- Retained export inputs: sibling `app_data/public-worker-artifact-cache/v1/`; private request/response records are retained, not committed.

Owned stack ports remain API 8112 / Next 3112 / proxy 5112 / PostgreSQL 21112. The encrypted worker-export launch configuration contains the integrated-module path override; its pre-change backup is `pre-export-module-path-env.dpapi.xml`. Preserve this override when restarting the affected controller via `scripts/start-local-stack.ps1`. A fresh setup that reconstructs launch configuration may replace it. Root checkout services and user PowerPoint are outside this worker's ownership.

Remaining work: restore/obtain the automated visual-advisory evidence before a release-ready claim; resolve the recorded browser/Office font-weight differences if strict visual matching is required; review duplicated breadcrumb and small cover-body typography as quality improvements. General normalization work is separately owned and was not implemented or claimed here. Source admission, publication gates, font digest checks and original source XML were preserved. No push or deployment occurred.
