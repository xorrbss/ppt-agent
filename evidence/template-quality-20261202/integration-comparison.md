# Generic SVG template integration comparison — 2026-12-02

Integration and the controlled local comparison are complete within the three-page scope; this is **not full-product acceptance**. Both arms published three pages and exported actual PPTX artifacts containing native text. A real UI font failure was found and repaired, then verified on the existing candidate without regeneration. Direct internal source review found no required-content omission or unsupported factual addition in the supplied three-page source. Independent follow-up reviews and provider-wire capture remain unverified.

## Integrated source

Baseline: `a2b44ade05dda766782926e5230d7c53709422a3`. Candidate: `74760350041c8320fa6a63b05c707718454e4d41`.

| Requested commit | Integrated commit | Scope |
| --- | --- | --- |
| `904683d9f` | `ef2200e31` | Generation composition guidance |
| `f59cffa42` | `822b8e74e` | Reviewed extraction regions |
| `4671625bd` | `d4be5f3fc` | Registration options and uploaded preview fonts |
| `135cf2f99` | `747603500` | Comparison plan |

After the pair, `32d2e89786752cb7a07d4e8498be8c01396876c8` was integrated separately as `fddaa3e7b` (blocked rich-text review UI), followed by font repair `83c8530b3`. Neither later commit is represented as the pair-generation HEAD. No integration conflicts occurred. Author checks were not rerun; the explicitly authorized real-document comparison is the integration validation. No push or external deployment occurred.

## Controlled pair and runtime

The coordinator authorized a new controlled three-page pair instead of restoring the historical database. The historical eight-page run is reference-only and is not this pair's baseline. Source pages 3, 6 and 8 map to output pages 1, 2 and 3. The same CJ v1.0 source was registered and reviewed once to published template `3213df71-dcd3-4634-920f-6e5159665d8c`, revision `1`, digest `sha256:5ae485a3f6e958724f05807d978a5ea436b484074e908d7282afb7dca0834edc`.

The request file, content, instructions, frame map, model request and options were identical. Durable request payloads differ only in presentation identity and the newly frozen style snapshot. Each arm has six authoring attempt receipts bound to its own frozen style digest. Both request OpenAI `gpt-6.2-sol`; effective-model verification is false in the receipts. Frozen composition guidance increased from five to ten entries. Read-only reconstruction from digest-verified stored template material shows the candidate creates `template_content_composition` for all three pages, while the old snapshot does not; both include their frozen composition guidance in author rules. The source path merges those facts into the author prompt. Existing attempt receipts bind the same frozen snapshot and store author/prefix hashes. Assembled provider messages were not retained, so direct provider-wire delivery cannot be certified from these records.

A dedicated PostgreSQL cluster on 21112 and app ports 8112 / 3112 / 5112 serve only the isolated worktrees. The repository managed launcher was used, with restricted PostgreSQL API and controller roles. Only one pair controller set ran at a time. Existing ports 8000 / 3000 / 5000 / 21000 and their original listener processes were preserved. The dirty root checkout was not switched, reset, cleaned or overwritten.

The baseline's first chained export failed because the private runtime capability key path was unavailable. After restoring that required private file and correcting isolated export-command paths, one export-only retry succeeded; generation was not repeated. Candidate generation and its chained export succeeded. No shared server or user PowerPoint process was terminated; Office render receipts prove closure of only the newly owned PowerPoint processes.

## Observed results

| Measure | Baseline | Candidate |
| --- | --- | --- |
| Published pages | 3/3 | 3/3 |
| Renderer quality gate | 3 passed, 0 flagged | 3 passed, 0 flagged |
| Repaired pages | 3 | 3 |
| Reported fallback pages | 0 | 0 |
| Native PPTX text runs by page | 22 / 28 / 33 | 19 / 28 / 32 |
| Embedded PPTX font parts | 4 | 4 |
| Actual UI glyph family | Malgun Gothic | Malgun Gothic |
| Uploaded-font metadata fetch | Absent | HTTP 200 |
| Uploaded font binary fetch / custom glyphs | 0 / 0 | 0 / 0 |

All SVG text nodes occur in the corresponding PPTX native text. Citation page numbers agree with the request on all three pages in both arms. Enlarged Office footer inspection confirms the citations and caveats are visible; an earlier small-image omission suspicion was withdrawn. The integration lead additionally compared the supplied markdown and instructions internally against both artifacts: all four source3 content groups, all four source6 table rows and both contract caveat clauses, and all five source8 document groups are preserved through paraphrasing. No missing required fact, material factual change or unsupported concrete budget/schedule/statistic/performance figure was found in this bounded review. This is not a fresh audit of every claim against the entire original PDF; the harness separately reports structured data-integrity evidence unavailable.

The SVG canvas, template background, and foreground geometry/style match across the pair on all three pages, excluding the deliberately dynamic header text. Direct Office and actual UI inspection found no fixed-brand chrome displacement. Geometry and publication success are not a visual quality verdict.

| Source page | Direct comparison observation | Assessment |
| --- | --- | --- |
| 3 | Purpose banner plus three rows retained; candidate uses more consistent key-sentence emphasis. | Comparable, small hierarchy improvement |
| 6 | Four-row table retained; candidate banner is more compact and the closing caution panel is stronger. | Clearer hierarchy, subject to font parity |
| 8 | Candidate uses a shaded label column with five structured rows; baseline introductory summary band is absent. The source does not require that added baseline preface. | Better row grouping, different visual hierarchy; no content omission |

At the pair HEAD, the actual candidate UI requested uploaded-font metadata but created no embedded font faces and rendered zero custom-font glyphs. The confirmed cause was a legacy family name (`Paperlogy 4 Regular`) versus its declared typographic family (`Paperlogy`, OpenType name ID16). Repair `83c8530b3` adds exact family aliases from IDs16/1/21 without changing existing id/name/URL fields or inventing aliases by stripping suffixes. The preview uses the matching declared alias. This is generic font metadata handling, with no brand-specific code.

After only the owned API restart and Next HMR, the existing candidate UI fetched the font binary with HTTP200 and rendered 404 / 543 / 525 custom-font glyphs on pages1/2/3. Chrome reported the uploaded face on all three pages, one embedded face each, and no Malgun fallback. The pre-fix pair captures remain unchanged; `candidate-font-fixed/ui` and its receipts hold the later proof. Both PPTX hashes remain unchanged. The API still has no weight/style metadata, so a single400 face and synthesized weight rendering do not certify exact multiweight/style parity with Office. A standalone helper was not substituted for the actual app UI.

Single-run wall times were recorded (167 s baseline and 126 s candidate), but no controlled speed claim is made. The runs include different repair work and no repeated sample establishes a performance improvement. No full eight-page rerun was undertaken after the three-page acceptance issues.

## Local artifacts and remaining gates

Private evidence root: `C:/Users/ibiz/AppData/Local/Temp/cj-v10-template-20261202/integration-paired`.

- Actual PPTX: `baseline/baseline-NIA-CJ-three-pages.pptx` and `candidate/candidate-NIA-CJ-three-pages.pptx`.
- Actual UI: each arm's `ui/slide-1.png` through `slide-3.png`, full screen captures, and `font-and-ui-proof.private.json`.
- Actual Office: each arm's `office-render/nia-guide` and `office-render/render-receipt.json`.
- Matched comparison sheets: `comparison/source-3-ui-office.png`, `source-6-ui-office.png`, `source-8-ui-office.png`.
- Post-repair UI: `candidate-font-fixed/ui`, `candidate-font-fixed/ui-font-verification.json`, and `candidate-font-fixed/repair-receipt.json`.
- Consumption/source review: `composition-consumption-audit.json` and `source-audit/integration-lead-semantic-review.json`.
- Source-free receipts: `paired-runtime-identity.json`, `paired-artifacts-summary.json`, `chrome-invariants.json`, `ui-font-comparison.json`, `source-audit/citation-and-caveat.json`, and `source-audit/pptx-text-preservation.json`.

The three-page request retains the original eight-page role/design instructions identically in both arms; `n_slides=3`, selected source markdown and the explicit frame map define this bounded probe. The new template was registered under the baseline runtime to establish a shared pin; candidate extraction-region behavior and the later blocked-rich-text review UI were not separately re-exercised by this same-pin consumption comparison.

Candidate presentation: `4ad9ac02-742d-41ee-8040-0ffe8ec49d3b`; baseline presentation: `bb17a4d0-444f-4f1d-9d52-017129fc2cc1`.

Remaining: direct provider-wire evidence (not retained in this run), exact multiweight/style font parity, independent follow-up Sol/Terra review delivery, and broader full-deck/source-reference acceptance. The integration lead performed the direct visual and semantic review described above; independent Terra completion is not claimed. The initial Sol audit completed, but its later review remains unsettled because delivery is uncertain. No publication gate was weakened. SNET is a separate design reference; this CJ comparison makes no SNET matching claim. Markdown importing, dynamic governing-field support and SNET registration/extraction blockers remain separate work. No compiled-spec-memory recording is claimed.

The candidate remains locally reachable at `http://localhost:5112/presentation?id=4ad9ac02-742d-41ee-8040-0ffe8ec49d3b` for coordinator review. Runtime ownership and the managed stop command are recorded in `runtime-ownership.json`; stop only the isolated app stack and its own PostgreSQL21112. Existing project services remain on their original ports.

## Final handoff and review assignment settlement

The coordinator explicitly authorized intentional fencing of the unfinished Terra visual review (`ctx_e93260b34921`) and Sol follow-up audit (`ctx_96017ae5949c`). Both `worker-abandon` receipts confirmed `abandoned`, `processAction: none`, and retention of possibly live resources. This settles their assignments only: neither independent review completion nor process termination is claimed. The direct integration-lead comparison above remains the available visual and semantic evidence. No artifacts, terminals, processes, or worktrees were deleted or reused.

At final handoff, the isolated candidate stack is still listening on Next.js 3112 (PID 39760), API 8112 (PID 39232), proxy 5112 (PID 65356), and PostgreSQL 21112 (PID 31592). The original stack remains on 3000 (PID 47672), 8000 (PID 12360), 5000 (PID 1076), and PostgreSQL 21000 (PID 21456). The candidate review URL is http://localhost:5112/presentation?id=4ad9ac02-742d-41ee-8040-0ffe8ec49d3b . Owned runtime details and private environment configuration remain in the paired evidence directory's runtime-ownership.json and setup-runtime.ps1.

To stop only the owned application services while retaining PostgreSQL and all evidence, run the repository-managed script from this integrated checkout: `./scripts/start-local-stack.ps1 -Stop -KeepDatabase -ApiPort 8112 -NextPort 3112 -ProxyPort 5112 -DatabasePort 21112`. The dedicated PostgreSQL cluster is `C:/Users/ibiz/AppData/Local/Temp/cj-v10-template-20261202/integration-paired/app_data/public-v2-local/postgres-data`; any later database shutdown must target that exact owned cluster, never the original service on 21000. No new generation remains in flight. Next.js generated `servers/nextjs/next-env.d.ts` remains an uncommitted runtime rewrite, excluded from all integration commits.

This is a bounded integration and comparison handoff, not completion of the whole product or broader objective. Remaining work includes independent reviews, the full eight-page comparison if required, exact provider-wire/effective-model verification, weight/style font metadata and parity, and the separately owned SNET extraction, Markdown importer, and dynamic governing-field work.
