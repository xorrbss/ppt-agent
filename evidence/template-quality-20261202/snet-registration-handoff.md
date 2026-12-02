# SNET registration handoff — 2026-12-02

> Historical registration investigation. Current publication, generation and export status is in [snet-recovery-export-handoff.md](snet-recovery-export-handoff.md).

SNET is an unpublished, blocked draft. Registration and representative source/frame review were performed through the supported local UI/API flow; publication and new-content generation are not complete. This result is independent of the earlier CJ comparison.

## Identity and scope

- Template: `598a8650-03c2-4d0c-97c6-5ead22dad9c1`, head revision `0`, published pin **none**.
- Original: `C:/Users/ibiz/Downloads/AX_SNET_134p_compatible.pptx`, 134 slides, SHA-256 `6ed654153df5a1790525fe107970d426333d1878bf709a46c831002715c480fa`; hash remained unchanged.
- Selected original pages: **1 / 9 / 10**, respectively cover / contents / common body. Only these three were admitted for registration. Office source inspection additionally rendered pages 2 and 3 for selection, for five source renders total; no 134-slide generation occurred.
- Evidence root: `C:/Users/ibiz/AppData/Local/Temp/cj-v10-template-20261202/integration-paired/snet` (abbreviated `SNET` below).
- Actual isolated UI: `http://localhost:5112/upload`; API 8112, Next 3112, PostgreSQL 21112. Root checkout and original services were preserved.
- Governing source commit `9c8639c344efee0cd4f90af93537456409957a1c` integrated as `98d9c6d4c`. API OpenAPI confirms the governing enum. Managed API and generation controller were restarted; export controller still requires reload before a future generated export. No author checks were rerun.

## Registration and visual findings

The standard UI registration options (`nativeFixedTextLayout=true`, `fixedGlyphPreview=false`) produced a successful analysis. The earlier optional fixed-glyph capture attempt failed capability preconditions with `svg_template_fixed_glyph_unsupported`, before any Office export call. Exact glyph capture is therefore not claimed.

Successful corrected review operation: `2f7120dc-3565-471d-8ac6-ce8ac7c8b319`. Its preserved evidence is `SNET/draft-corrected-pre-governing.private.json`; it is a historical successful analysis, not the current failed draft state.

| Frame | Comparison against original Office render | Remaining condition |
| --- | --- | --- |
| Cover, source 1 | Restored background/overlay, footer strip, logo, and selected main title. Customer header, proposal subtitle, and date are visibly missing. | Three native fixed-text blockers; fidelity fails. |
| Contents, source 9 | Recovered the rich-text title, retained background, rules and page number; original body content was intentionally removed for free composition. | No blocking frame issue in this review, but raster/source/classification review gates remain. |
| Body, source 10 | Header image, blue header, title/breadcrumb, cyan governing band and page number remain. The source-specific bottom conclusion pill was removed from fixed chrome. | Breadcrumb run-template requirement existed; governing text was absent. Corrected binding request was submitted but analysis failed, so these changes are not validated. |

Original Office PNGs: `SNET/source-office/SNET-original/page-1.png`, `page-9.png`, `page-10.png`. Corrected frame PNGs: `SNET/corrected-previews/frame-frame-1.png`, `frame-frame-9.png`, `frame-frame-10.png`. These are source/template-frame previews, not generated slides or generated PPTX evidence. New body composition, dynamic title replacement, governing fit, generated glyph fidelity and final Office export remain unverified.

## Rich-text recovery UI

Actual served UI bundle evidence is `SNET/served-ui-bundle-proof.json`. The contents recovery candidate is source `ppt/slides/slide9.xml#355`, appended as element 26. `SNET/rich-text-recovery-correct-control-ui.png` shows its warning and title selector.

The bounded control verification used the actual application with the saved registered draft GET response; its PATCH was intercepted without mutation and correctly selected source 355. See `SNET/rich-text-control-proof.json`. This is UI control evidence, not a live backend save. Independently, the supported corrected API review above bound source 355 and cleared its blocker. An earlier live UI attempt accidentally selected source 356; it was superseded by that corrected review and is not counted as successful candidate recovery.

## Exact blockers and recovery boundary

1. Cover shapes `ppt/slides/slide1.xml#160`, `#161`, `#163` each emit `svg_template_native_fixed_text_unsupported`. Structural evidence is `SNET/native-fixed-source-properties.json` and `SNET/source-header-shapes.json`. All have style references `lnRef=0`, `fillRef=0`, `effectRef=0`, `fontRef=minor`. The typography owner subsequently reproduced the first rejection in `frame_native_text._validate_neutral_shape_style` through `_children`: the empty index-zero references lack the expected color child. `fontRef=minor` was not the observed first failure. Additional strict XML boundaries include explicit `u=none`, empty `effectLst`/`uFillTx`, and absent `lstStyle`; safe semantic equivalence is under owner review. No gate was disabled and no raster substitution was represented as native success.
2. Governing/breadcrumb PATCH operation `406190df-3ea0-4ac3-83d9-3a2f9e43610a` failed with `svg_template_analysis_failed`. The generation controller had not yet reloaded the governing integration; it was then restarted through the managed script. That temporal sequence does not independently prove the internal exception cause. `SNET/operation-governing.private.json` preserves the returned failure.
3. Retrying PATCH after the restart returned `svg_template_draft_conflict`: the supported `revise_draft` path requires a succeeded prior analysis. The current draft is failed, not publishable. No database/state bypass was used.

`SNET/recovery-register-same-three-pages.request.json` prepares the supported same-template registration recovery, restricted to pages 1/9/10. `SNET/recovery-review-after-success.template.json` prepares the corrected review; its operationId must be replaced by the next successful analysis operation before use. Both are **prepared, not executed**, avoiding repeated registration before the native fix is proven. `SNET/handoff-status.json` records the precise continuation sequence.

## Governing and new content

The integrated contract accepts one exact standalone lead paragraph between the current page's `##` title and first `###` section. It supplies no model summary, title fallback or copied template prose. Missing/ambiguous input and overflow remain explicit failures.

Three new synthetic source pages are prepared in `SNET/package-and-content-intent.json`, with input digest `sha256:778882687ba44c1f75240c18cc66ccad3f96fe237ab61a412f8fa564e5266744`. No source-document body was copied into the new content, and no customer-specific implementation was introduced. The governing request binds source 502, with one governing placeholder and empty remaining run templates; breadcrumb 504 has three explicit run templates. Runtime acceptance of that frame review is unverified because analysis failed.

There is **no published SNET pin, no submitted new-content generation, and no generated SNET PPTX**. Remaining work is a proven narrow native-typography fix, supported three-frame recovery/review, publication after all gates, then one fresh three-page generation and actual UI/Office comparison. No completion time is promised.

## Runtime ownership and verification scope

Only the owned managed API and generation controller were restarted. PostgreSQL environment and ports were preserved. The root checkout was not switched, reset or cleaned; unrelated generated `servers/nextjs/next-env.d.ts` remains excluded. No push, external deployment, user PowerPoint termination or new full test suite occurred. Both newly scoped read-only audit helpers finished; an old-port runtime inference from one helper was corrected using the actual 5112 served bundle and managed routing evidence.

The owned stack remains available for continuation. Its supported stop command from this checkout is `scripts/start-local-stack.ps1 -Stop -KeepDatabase -ApiPort 8112 -NextPort 3112 -ProxyPort 5112 -DatabasePort 21112`; this was documented, not executed.

## Resumed investigation — active dispatch `ctx_e56bb14bf455`

A read-only PostgreSQL transaction retrieved the exact persisted failed operation. It confirms the request contained governing field 502, but its stored error detail retains only the generic `NonRetryableWorkspaceOperationError`, without the original stack. Private evidence: `SNET/failed-operation-db.private.json`.

A pure-model replay of that exact persisted field against the historical `cdf44f34e` schema fails with `ValidationError`, `literal_error` at `key`; the integrated `98d9c6d4c` schema accepts it. Evidence: `SNET/governing-schema-replay-proof.json`. This proves old-schema incompatibility, while the stripped runtime exception prevents identifying a unique exact failing runtime line or excluding an additional failure. No server mutation or registration was used for this diagnostic.

The newly scoped Sol recovery auditor completed read-only review. Same-template registration is supported with the prepared fields, matching head 0, scoped ownership, valid source admission and a terminal previous operation. It does not inherit frame reviews. The original snapshot expiry is 2026-12-03 13:09:00.574606 UTC; expiry/liveness must be checked before later reuse. Review must bind the newly succeeded registration operation, and publication must bind the newly succeeded review operation. Failed-head-0 recovery cannot use PATCH or lifecycle editing of a published version.

`SNET/recover-three-frames.py` prepares guarded register/review stages and rejects reuse of the failed operation. `SNET/three-page-generation-unpinned.template.json` contains the prepared three-page input with no CJ pin. Neither recovery nor generation has been submitted during this resumed investigation while the native fix is pending.
