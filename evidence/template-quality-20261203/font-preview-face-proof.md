# Existing SNET UI font verification — 2026-12-03

The existing revision-1 document `d9f751b2-7e48-4501-bf38-7c2ab7a1e613` now renders all three actual UI slides with the verified template font faces. No source text, stored SVG, document revision or published pin was changed for this verification.

## Implementation and cause

- `f12ace706` integrates owner-scoped, exact-pin manifest font delivery and intrinsic face registration from source `b6a311e632d6c0fefec94b88248e2c4eafd6ecad`.
- `8a2549e15` integrates verified TTC selected-member delivery from source `b470b21cdc41c1193e453b4c8003aeffcb581178`; SNET uses static TTF faces, and API reload for this additional TTC behavior is coordinated separately from the active lifecycle operation.
- Before delivery, only uploaded Paperlogy Regular was available to preview while SVG requested 400/500/700/800 and Office selected real named faces.
- Delivery alone exposed a second problem on a newly mounted third iframe: its `srcDoc` attribute already contained four face rules, while the committed inner document retained the pre-font HTML with zero face rules. Waiting for font readiness did not update that old document. Its governing node requested Paperlogy 700 but actually rendered 34 glyphs with MalgunGothicBold.
- The local follow-up adds a stable iframe key for whether the loaded source/pin font state matches the current source/pin. Resolving fonts remounts the iframe with the complete document, avoiding the stale initial navigation. No synthesized face, CSS weight override, source rewrite or digest relaxation is involved.

## Actual verification

A fresh browser opened the real editor on port 5112 and scrolled to the third main slide. CDP inspected platform fonts within each actual sandboxed slide frame; the final proof contains five frames (two thumbnails and three main slides). Every frame has four registered face rules. The cover uses custom Paperlogy Regular/Bold/ExtraBold, contents uses Regular/Medium/Bold, and the common body uses Regular/Medium/Bold. No system-font fallback appears in the measured text nodes. The real template faces cover all required governing characters; a separate coordinator audit excludes missing cmap glyphs.

The final three UI screenshots were captured after each frame's font readiness. Visual inspection confirms the body governing, title and emphasized content now use the intended heavier face, agreeing with the earlier Office hierarchy. Browser/Office rasterization is not claimed pixel-identical. The old document still contains its frozen repeated breadcrumb; the independent optional-chapter correction applies to fresh admission and does not rewrite it.

Private evidence root: `C:/Users/ibiz/AppData/Local/Temp/cj-v10-template-20261202/integration-paired/snet/quality-followup/`.

- `font-after-mount-fix.proof.json`: full final per-node platform-face and frame-document evidence.
- `font-frame-race-proof.json`: bounded before/after summary; it explicitly records that the earlier raw probe file was overwritten by the final probe, with earlier observations retained in the tool/coordinator transcript.
- `generated-ui-slide-1.png`, `generated-ui-slide-2.png`, `generated-ui-slide-3.png`: actual after-change UI captures.

The delivery author's single combined narrow check passed 13 backend security cases and 9 frontend cases; the TTC author's narrow check passed 14 backend cases. These checks were not rerun by integration. The one-line iframe follow-up was verified by the actual mounted-frame glyph check above. No backend restart occurred for that follow-up, and no new full generation was used for font validation.
