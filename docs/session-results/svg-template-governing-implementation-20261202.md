# Optional governing exact-source lead binding

Status: implementation and focused contract verification complete; runtime integration remains outstanding. Based on integrated HEAD `cdf44f34e`; this is a separate owned follow-up and does not register templates or mutate runtime.

## Contract

`governing` is an explicitly selected optional header-field role. Existing template storage and registration serialize it through the existing typed header field. No selection means existing generation contexts and headers remain unchanged. The feature binds an exact lead from current page content; it is not automatic summarization of arbitrary documents.

Supported source structure is an explicit level-two page title, one standalone single-line plain-text paragraph, then the first level-three section heading. The paragraph is the supplied lead; page title, reference-template text, and another page's saved value are never substitutes. Lists, tables, code, images, headings, Markdown/HTML markup or escapes, multiple paragraphs and soft-wrapped lines do not provide a valid lead. The source content is retained intact.

After selection, missing and ambiguous sources fail preflight with stable svg_template_governing_source_missing and svg_template_governing_source_ambiguous codes through existing error handling. More than 500 Unicode codepoints or governing-specific geometry overflow produces svg_template_governing_overflow; rendering may use the existing reviewed wrapping/shrinking rules but never truncates the lead. A source that does not fit the selected geometry remains a failure. Low-level empty optional rendering can hide a field; successful production generation requires valid source when this role is selected.

The role allows its default placeholder or exactly one `{governing}` placeholder, with empty remaining rich-text runs. It rejects literal prefixes or suffixes, alternate dynamic fields, duplicate placeholders, and references to governing from other roles. The selector clears incompatible formatting when changing into or out of this role.

Server-derived source offsets and digests are sealed into the existing page context only for selected governing. Initial generation, retries, repair, edit/remake, template apply and rebind reuse the existing centralized context construction. Publication compares the canonical reconstructed context, rather than trusting saved dynamic values.

## Integration

Use the existing header role selector to opt in. Supply the supported exact-lead outline structure before generation. No UI warning subsystem, new outline model field, new provider call, parallel template storage, source-template body copying, or brand-specific branch is introduced.

Paint, rich-text preservation and raster review from the original reference remain independent review gates. This patch does not mark them passed. Runtime registration, generation and visual verification belong to the integration session.

The existing generation pipeline error allowlist preserves the three selected-role codes. Workspace operation projection carries the structured code separately from sanitized human text and clears stale failure codes on retry; the existing generation card gives only these three exact diagnostics priority over generic failure classification. No arbitrary exception detail is exposed.

## Verification

The existing header-slot module was run first: 68 passed and 9 failed. Corrections were limited to test fixture prerequisites, async execution without an unavailable plugin, exact reconstructed SVG text assertions, and the separately reviewed governing-only geometry error translation. Failed-only reruns passed 4 of 9 and then 4 of 5. The corrected unknown-code fallback passed separately (1 case), and the three allowed-code cases passed again after strengthening their structured-stage assertions. All 77 cases in this narrow module now have passing evidence across these incremental runs; this is not a final full-module rerun claim.

Frontend: the three selector/API TypeScript files and two locale JSON files passed the targeted syntax/label check (an initial check-script hint-key typo was corrected). The two existing workspace tests selected by governing passed: actual snapshot/event projection, exact error-message precedence, retry/replacement clearing and unknown-code fallback. Astra completed a read-only contract review. No full suite, build, lint, E2E, browser comparison or live server operation was performed.

The compiled-spec-memory skill was not available in the current catalog or checked local skill roots; no automatic spec-memory record is claimed. The coordinator can record the accepted additive contract with that skill when available.
