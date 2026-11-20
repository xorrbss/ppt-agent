# Template pictures: required-use rule and measurement (2026-11-21)

Code (all under `servers/fastapi/`): `utils/get_env_concurrency.py::get_svg_template_pictures_env`,
`services/svg_templates/picture_policy.py`, `services/generation_core/assets/vector_offer.py::plan_jobs`,
`services/generation_core/drivers/svg/icon_use_policy.py`,
`scripts/svg_template_eval/metrics.py::receipt_asset_metrics`.
Knob `SVG_TEMPLATE_PICTURES`, **off by default**.

## Summary

With the knob on, a fresh template-redesign deck is offered model-drawn pictures on some pages, and every
picture a page was offered must be placed on it. While placement was optional the author placed none (0%
of the offered pictures in the measurement below). Required, 86% were placed, at a cost: more pages were
published with the `text_container_inset_tight` flag. A second revision of the rule (v2) meant to cut that
cost, and a fix for a deck-failure path, were written after the measurement and are **not measured**.

## What the knob does

* **Accepted values and default.** `get_svg_template_pictures_env` is true for `on`, `true` or `1`
  (case-insensitive, trimmed). Anything else, including unset, is off.
* **Frozen at admission** (`services/svg_templates/generation.py`). When on, the deck snapshot gets
  `template_pictures = true`, `template_pictures_revision = "svg-template-pictures/v1"` and
  `template_picture_use = "svg-template-picture-use/v2"` (`PICTURE_USE_KEY` / `PICTURE_USE_REVISION`).
  Authoring, resume and remake read the snapshot, not the process setting, so only decks admitted after a
  change are affected. A deck pinned to picture-use v1 keeps its v1 prompt and correction bytes.
* **Scope.** The policy applies only to a pinned template in mode `template-redesign` with strategy svg or
  omitted (`template_picture_policy`). It allows the parts `scene`, `spots`, `pairs` and `pictograph`, at
  most 12 drawing calls (also limited by the runtime profile's illustration budget), and excludes cover,
  section and closing pages (`COVER_ROLES`) from picture jobs.
* **Which pages get which picture** (`plan_jobs`, by the infographic plan's archetype for the page):
  `scene`, only if the page is in the deck's vector scene pages: one scene picture; `before_after`: a
  before/after pair (two pictures); `process`, `cycle`, `timeline`, `roadmap` with 3 to 6 nodes: one small
  step picture per node ("spots"). A pictograph (ten figures, some highlighted) is composed without a model
  call for gauge/kpi pages that state a percentage. Jobs are ordered scene, pair, spots and cut at the cap.
* **Required use** (`icon_use_policy`). A page of a deck with the rule pinned must place every offered
  model-drawn picture (`_required_pictures` selects entries of kind `spot` that have a vector). The author
  prompt gets a `required_icon_use` block with an `all_of` list and a `picture_rule`. A page that leaves any
  out fails with `asset_icon_required_unused` (a layout failure), and the static repair asks the author once
  to place the missing ones (`icon_use_repair_hint`). Step pictures, before/after pairs and pictographs are
  offered as slots of kind `spot` and are therefore required; a scene picture is offered as kind
  `illustration` (`vector_offer._run`, `pictograph_slots`) and stays optional.
* **v1 vs v2.** v1 asks for step pictures about 80-160px wide and larger comparison pictures. v2 asks for
  64-96px step pictures, at most 200px comparison pictures, no text within 8px of the edge of the box that
  holds it, and to copy every href exactly from an offered slot. v2 also turns the
  `svg_source_image_unknown_slot` error from the bare code into one naming up to three unknown hrefs and the
  offered slots left unplaced (bounded to 600 characters, the length the retry keeps), so the retry can tell
  what to correct.

## How it was measured (2026-11-20 and 21)

One user PPTX template, Korean, text-heavy verbosity, one structured-proposal source document. The prototype
v1 and v2 rules were measured. Page flags were read from checkpoints.

4-page input, 6 decks per arm, 24 pages per arm (5 decks, 20 pages for "optional"):

| arm | decks completed | offered pictures placed | pages clean | pages flagged (flag-only) | first-try pages of 4 | retried pages |
| --- | --- | --- | --- | --- | --- | --- |
| knob off | 6/6 | none offered | 23 | 1 | 1.7 | 2.3 |
| pictures optional (before the rule) | 5/6 measured | 0% | 18 | 2 | 1.4 | 2.6 |
| at least one required (prototype) | 6/6 | 38% | 21 | 3 | 1.2 | 2.8 |
| all required (picture-use v1) | 6/6 | 86% | 18 | 6 | 1.7 | 2.3 |

The flag on every flagged page was `text_container_inset_tight`: text closer than 6px to the edge of its
painted box, measured at 5-5.5px. On the all-required arm 5 of the 11 pages that carried pictures were
flagged, against 1 of 18 content pages with the knob off. Before/after pair pictures: 14 required, 14 placed.
`receipt_asset_metrics` reads the receipt fields that now measure this: slots offered and used, drawn
pictures offered, required and placed, and the plan's picture-job counts requested, accepted and rejected.

The same document squeezed into 3 pages: knob off completed 5 of 6 decks (one page published as a template
fallback page); all required completed 10 of 12. The three failed decks failed because the deterministic
template fallback page did not fit the template body region, not because of pictures; one of them also wrote
an unknown slot id.

After the follow-up changes (picture-use v2, `native_table_paint_verdict`, `svg_terminal_ladder` v2), 6 decks
per input, pages counted from checkpoints:

| input and rule | decks completed | pages clean | flag-only | fallback or placeholder | required pictures placed |
| --- | --- | --- | --- | --- | --- |
| 4 pages, knob off | 6/6 | 23 | 1 | 0 | none required |
| 4 pages, v1 | 6/6 | 18 | 6 | 0 | 86% of offered |
| 4 pages, v2 | 6/6 | 20 | 3 | 1 placeholder | 36/36 |
| 3 pages, knob off | 5/6 | 10 | 4 | 1 fallback | none required |
| 3 pages, v1 | 10/12 | 20 | 10 | 0 | all |
| 3 pages, v2 | 6/6 | 14 | 4 | 0 | 40/40 |

No deck of the 3-page input failed after the changes (2 of 12 before). One v2 deck wrote an unknown slot id
and recovered on the retry that names the valid ids. The placeholder page of the 4-page arm is a page whose
two attempts both failed static quality and whose template fallback did not fit: before the ladder change
that deck would have failed, now it is published with that page reduced to its title and flagged. Why the
flag-only rung did not keep it is not recorded: the second attempt's failures are overwritten by the
placeholder's measurement.

An earlier series on a "dense" 9-page input is **invalid**. Its instructions (one chapter per slide)
conflicted with the requested slide count, the outline model answered with a clarification question, and the
decks held that question instead of content. Its numbers are not used here. With the outline changes of
2026-11-21 (the slide count is stated as fixed; an outline whose pages repeat one text is asked for again)
two decks of that request held real content on all 9 pages, with 11 and 16 required pictures placed. Two
decks do not establish a rate.

Limits: one template, one source document, 5 to 12 decks per arm, no judge score (no reference anchors were
available), flags read at page level from checkpoints.

## How to turn it on

The knob is not in `constants/settings_registry.json`, so it is an unregistered setting: `get_setting_env`
(`utils/get_env.py`) falls back to the process environment (`os.getenv`) for such keys. The user-template
feature itself is gated by `SVG_USER_TEMPLATES_ENABLED` (registered, default false): it covers registering,
publishing and generating from templates, so it must be on as well.

* **Windows local stack.** `pwsh scripts\set-local-stack-knob.ps1 -Key SVG_TEMPLATE_PICTURES -Value on`
  writes it into the DPAPI environment store for the components `api`, `worker-generation` and
  `worker-export` (the script's default targets). It does not restart anything: restart the stack with
  `scripts\start-local-stack.ps1` so every process reads it. Then admit a new deck from a template.
* **Docker compose.** `docker-compose.yml` passes variables through the `x-presenton-env` anchor, which the
  `api`, `worker` and `export` services merge in. The anchor does not contain `SVG_TEMPLATE_PICTURES`, so a
  value only in `.env` does not reach the containers. The key has to be added to the environment of the
  services that admit and author decks (at least `api` and `worker`; whether `export` needs it was not
  verified), and those services recreated.
* **Per deck.** The value is read at admission and frozen. Existing decks, and their resumes, retries and
  remakes, keep what they were admitted with.

## Known limits and open questions

* **Flagged-page cost.** Required pictures raised flagged pages from 1 of 24 (knob off) to 6 of 24 under
  v1. Under v2 (smaller pictures, 8px inset) it was 4 of 24 on the 4-page input and 4 of 18 against 10 of 30
  on the 3-page input. The direction is down, but 6 decks per arm do not separate it from noise, and it is
  still above the knob-off level.
* **Dense-page rule, not merged.** A rule withholding pictures from dense pages (more than 900 non-space
  characters or more than 16 non-empty lines, the existing visual-intent density level) was implemented on a
  branch and deliberately not merged. Every content page of the measured text-heavy decks is dense by that
  rule, so it would switch the feature off for them, and the data cannot support a finer threshold.
* **Deck-failure path.** On the 3-page input three decks failed because the deterministic template fallback
  page did not fit the template body region. After the ladder change 6 of 6 decks completed; the placeholder
  rung drops the page's content (flagged), and the reason a page fell through to it is not recorded.
* **Invalid series.** The 9-page "dense" series is void (see above); beyond the two decks made after the
  outline changes, a valid dense-input measurement does not exist.
* **Evidence breadth.** One template and one document, and no judge score: the data say whether pictures are
  placed and what the validators flag, not whether the pictures make a deck better.
