# SVG source-reflow runtime defaults

For source-content restyle SVG decks, `SVG_AUTHOR_CONCURRENCY_SOURCE_REFLOW`
defaults to six, `SVG_RENDER_CONCURRENCY_SOURCE_REFLOW` defaults to two, and
unset `SVG_SOURCE_OUTPUT_VIEW` defaults to `v1`. Explicit positive concurrency
environment values override the configured defaults. The author permit count
is capped by the process-wide authored slide executor; the pinned runtime
profile records the effective count and whether it came from the environment,
the default, or that executor cap. Set `SVG_SOURCE_OUTPUT_VIEW=off` to disable
the output view explicitly.

Unset `SVG_AUTHOR_INPUT_DEDUP_VERSION` defaults to `v2`: a fresh source-restyle
admission pins `author_input_dedup: svg-author-input-dedup/v2` in its style
snapshot, and its author requests then omit exact duplicate copies (top-level
runs and runStyles that repeat the paragraphs', one-run paragraph runs,
geometry `sourceBlockId` and per-axis `sources`, visual-intent evidence text
at its own `source_path`, design-example advice copies). The author's rules
state how each copy is rebuilt, so no information is dropped. On the
35-page source-restyle deck of 2026-11-18 this cut the user part of the
authoring requests by 21.7% (2.68M to 2.10M characters; 13.5% of all request
text). Set it to `v1` or `off` to pin nothing; snapshots without the pin keep
their request bytes (`services/generation_core/authoring/author_input_dedup.py`).

The author and render concurrency values are part of the page-render
environment fingerprint. A deck resumed after this change will therefore
re-render its completed pages once under the new fingerprint; these rerenders
reuse the pinned page inputs and incur no LLM cost.
