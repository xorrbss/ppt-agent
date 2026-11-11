> Owner decision 2026-11-12: option A only; no A2 table drops, no rename.

# Master pin removal: design and options (2026-11-12)

Status: design only, no code changed. Base: `origin/main` a2132f5ce (alembic head
`e7b2d4f6a8c1`). Line numbers are for that commit.

Related: `docs/authored-removal-design-20261105.md` (sections 4.2, P3/P4),
`docs/authored-removal-execution-20261109.md` (P4 follow-up, lines 775-790,
which already records "the master pin is a live feature, not a leftover").

## 0. Headline finding

"Master pin" is **not** dead code left behind by the authored/vNext removal.
It is the **company-standard (회사 표준) feature**, default on in both servers,
and it is a **live svg generation input**:

- Backend flag `AUTHORED_VNEXT_MASTER_ENABLED` defaults to `True`
  (`servers/fastapi/utils/env_settings/authored_vnext.py:63-65`).
- Frontend flag `NEXT_PUBLIC_AUTHORED_VNEXT_MASTER_ENABLED` defaults to `"true"`
  (`servers/nextjs/lib/authored-vnext/master/contracts.ts:761-765`).
- The upload page and outline page show a company-standard picker/designer and
  send `masterPin` on every svg generation where one is selected
  (`outline/hooks/usePresentationGeneration.ts:317-318`).
- svg admission resolves the pin against the master tables, projects the master
  into palette/fonts/layout rules and brand furniture (logo, header, footer,
  divider, page number) and freezes them into the svg style snapshot
  (`services/svg_generation_admission.py:139-183, 264, 285`).

What *is* dead is the authored half of the feature (authored admission,
composition pins, page/batch remake guards, template application, the
vNext `/decks` endpoints, the frontend authored remake helpers). Removing that
half is a cleanup; removing the whole feature is a product removal of the only
default-on branding route for svg (SVG user templates are default **off**,
`services/svg_templates/availability.py:13-14`).

## 1. What "master pin" is today

A *master* is a `DeckMasterContract` (`models/authored_vnext/master/contract.py`):
canvas, tokens (colours, fonts), font manifest, layout slot geometry, furniture
(logo/header/footer/divider/page number) and brand assets. It is created in the
master designer (manual Konva canvas or AI import from a PPTX), saved as draft
revisions and published. A *master pin* is the immutable triple
`{masterId, revision, digest}` (`AuthoredMasterPinInput`,
`models/generate_presentation_request.py:46-57`) that a generation request
carries to say "use this published revision".

### 1.1 Data model

SQL (`models/sql/authored_vnext_repository.py`), created by
`alembic/versions/e4f8a2c6d0b3_add_authored_vnext_sql_repository.py`, hardened
(owner FK cascade, RLS/grants) by `a6b2c4d8e0f3_harden_authored_vnext_ownership.py`,
deliberately kept by `d1a5c7e9b3f2` (docstring 11-12) and `e7b2d4f6a8c1`
(docstring 17-21):

| Table | Model line | Used by |
|---|---|---|
| `authored_vnext_master_revisions` | 54 | master router, svg pin resolution |
| `authored_vnext_entity_heads` | 120 | head/published pointers for masters (and vNext decks) |
| `authored_vnext_publication_pointers` | 155 | published-revision pointer |
| `authored_vnext_candidates` | 140 | draft/candidate bookkeeping |
| `authored_vnext_deck_revisions` | 98 | only the vNext `/decks` endpoints (dead, see 1.4) |
| `authored_vnext_slide_revisions` | 75 | only `/decks/.../regenerate-body` (dead) |

Readers/writers: `services/authored_vnext/integration/sql_repository*.py`,
`services/authored_vnext/generation/sql_repository.py`.

Non-SQL storage under `APP_DATA_DIRECTORY`:

- `authored_vnext/master/<tenant>/<owner>/` when `AUTHORED_VNEXT_REPOSITORY_MODE=file`
  (dev only; router `router.py:105-131` refuses it in production).
- `authored_vnext/master-assets/users/<owner>/` logo/body-image PNGs
  (`services/authored_vnext/master/assets.py`, read by svg projection at
  `services/generation_core/style/master_projection.py:111-118`).
- `authored_vnext/ai-master-import/users/<owner>/` AI PPTX analyses
  (`router.py:151-159`).

Also: `migration_retired_revision.py:13-25` lists the six tables in its
retired-schema detector (`RETIRED_AUTHORED_VNEXT_TABLES`).

Settings: `AUTHORED_VNEXT_MASTER_ENABLED`, `AUTHORED_VNEXT_REPOSITORY_MODE`,
`AUTHORED_VNEXT_DEFAULT_COMPANY_STANDARD_ID`
(`utils/env_settings/authored_vnext.py:16,32,33`), plus
`is_authored_vnext_master_storage_required` in
`utils/env_settings/workspace_maintenance.py:174-178`, which reads the **same**
env var with default **False** (inconsistent with the True default above; only
affects account deletion when `APP_DATA_DIRECTORY` is missing). None of these is
in `constants/settings_registry.json`.

### 1.2 Write paths (live)

- Master router, mounted unconditionally as feature module
  `authored-vnext-master` (`api/v1/ppt/router.py:28-30, 74-78`), prefix
  `/api/v1/ppt/authored-vnext/master`, gated per request by the flag
  (`router.py:96-102, 183-188`): `GET /status`, `GET /company-standard/default`,
  `POST/GET/PATCH /ai-import/analyses[...]`, `.../validate`, `.../save`,
  `GET /masters`, `POST /masters/register`, `POST /drafts`,
  `GET /masters/{id}/revisions/{rev}`, `/head`, `/published`,
  `POST /drafts/{id}/validate`, `/publish`, `POST /preview`,
  assets `POST /assets/logo`, `POST /assets/body-image`, `GET /assets/{id}`
  (`asset_router.py:73-111`). Wire contract:
  `contracts/authored_vnext/master/v1/api-wire.json` (+ deckmaster and
  slide-draft schemas, generator `contracts/authored_vnext/master/generate.py`).
- Seed script `servers/fastapi/scripts/seed_authored_vnext_master_catalog.py`
  (+ `services/authored_vnext/master/catalog_seed.py`, also imported by
  `ai_import.py:45`) seeds the `master:ibiz-proposal-blue` catalog entry.

### 1.3 Read paths

Live (svg):

- `POST /presentation/generate[/async]` and the public v2 API accept
  `masterPin` (`models/generate_presentation_request.py:415-421`;
  `models/public_v2_contracts.py:197, 226`; bridged by
  `services/public_v2_request_bridge.py:84-87` and
  `services/public_v2_orchestrator.py:871-874`). The field description still
  says "Authored mode only", which is wrong today.
- `pin_svg_style` -> `_resolve_master_rules` (`svg_generation_admission.py:139-183`):
  flag check, owner check, `resolve_legacy_master_pin`
  (`services/authored_vnext/generation/legacy_pin.py:101-157`, which uses
  `master_pin.validate_master_pin` and the SQL repository), then
  `project_master_reference` + `enrich_master_reference`
  (`generation_core/style/master_projection.py:38, 75-140`).
  Resolution runs **only on fresh admission**; a frozen snapshot skips it
  (`pin_svg_style`, frozen branch).
- The projected rules flow through `adapt_svg_style`
  (`drivers/svg/svg_style_adapter.py:67-98`) -> `build_style_context`
  (`generation_core/style/build.py:141-202`, master tokens/fonts override the
  preset at 163-190) -> `project_style.py:108-110`, which writes
  `snapshot["master_template"]` and `snapshot["master_pin"]`.
- Conflict rules: `svg_creation_admission_violation` allows at most one of
  `svg_template_pin` / `svg_design_reference_snapshot_id` / `master_pin`
  (`svg_generation_admission.py:83-89`); `validate_svg_template_selection`
  (`generate_presentation_request.py:116`) and model validator (445) enforce
  the same at parse time; svg template redesign refuses a company master
  (`services/svg_templates/catalog.py:178`, fed by
  `svg_templates/generation.py:52`).
- Canvas routing treats a master as a fixed-geometry input:
  `services/document_canvas_capabilities.py:200-205`,
  `services/authored_canvas.py:190-195, 380-406`, and the capabilities endpoint
  `api/v1/ppt/endpoints/authored.py:82-100` (`has_company_standard`).
- Field-exclusion lists that name `master_pin` (no behaviour, just key sets):
  `art_direction.py:70`, `asset_slots.py:200`, `public_generation_slide_count.py:69`,
  `source_content/pipeline.py:40`, `svg_common_header_design_plan.py:345`,
  `scripts/svg_freeze_runtime_replay.py:138`,
  `scripts/canvas_admission_table.py:79-118`.

Live but **not** master-specific (must survive any option): the stored
snapshot readers. `services/svg_master_furniture.py:11-14` reads
`system_furniture` from `snapshot.master_template` **or** `source_template`
(source restyle) **or** the svg template frame (109-112); `art_direction.py:175`,
`asset_slots.py:205`, `drivers/svg/quality.py:232`, `native_declarations.py:275`
read `master_template` from stored snapshots. Despite the name,
`svg_master_furniture.py` is shared furniture machinery used by source restyle
and SVG user templates (`svg_templates/generation.py:708-717`,
`svg_templates/frame_native_text.py:173`).

Dead (authored-only; unreachable since authored admission is rejected and
the authored driver is gone, `models/presentation_profiles.py:208-225`):

- `_validate_authored_master_pin_admission`
  (`services/presentation_generation_pipeline.py:270-325`) returns at its first
  line for every svg request; its call sites 592, 944, 1568, 2337-2340,
  `presentation_generation_operation_handler.py:203, 314`,
  `public_v2_orchestrator.py:762-767`, and the import in
  `api/v1/ppt/endpoints/presentation_generate.py:50`.
- Private attrs `_authored_master_pin/_contract/_resolution/_composition_pin`
  (`generate_presentation_request.py:159-162`), the staging key
  `_internal_authored_resolved_master_pin`
  (`presentation_generation_staging.py:59, 193-196, 371, 435`).
- `scene_compiler.compatibility_composition_digest` (134-140),
  `document_canvas_scene_layout.py` (only used by `scene_compiler`).
- Workspace template application: `WorkspaceMasterIntent`
  (`models/workspace.py:280-306`) on an endpoint that always raises
  `authored_strategy_removed` (`api/v1/ppt/endpoints/workspace.py:558-584`);
  `resolved_master_pin` passthrough in
  `workspace_artifact_publication_service.py:2203-2206`.
- Remake guards on `presentation.theme.authored_vnext.masterPin`, which only
  pre-removal authored decks carry and no current code writes:
  `workspace_page_remake_operation_handler.py:51, 77-91`,
  `workspace_batch_remake_operation_handler.py:52, 158-166` and error code
  `authored_batch_remake_master_pinned_unsupported`
  (`workspace_additional_error_definitions.py:235`,
  `workspace_operation_observability.py:114`,
  `contracts/chat-first-workspace/v1/errors-and-runtime.json:742`).
- Master router `POST /decks` and `POST /decks/{deck}/slides/{slide}/regenerate-body`
  (`router.py:730-763`): the frontend client still has `createDeck`/
  `regenerateBody` (`lib/authored-vnext/master/client.ts`) but no UI calls them.

### 1.4 Export paths

None live. The OOXML vNext export that consumed master-pinned decks was deleted
in 89f5a5141 (#183). svg export never reads master tables: the logo is embedded
as a data URL in `master_template.system_furniture` at admission
(`master_projection.py:119-123`), and render/export use the per-slide
`system_furniture` receipt (`drivers/svg/render.py:743-760`,
`svg_asset_resolver.py:75, 154-169`, `svg_chart_paint_verification.py:85-86`).

### 1.5 UI surfaces (Next.js)

Live:

- Route `/authored-vnext/master-setup` (`app/(presentation-generator)/authored-vnext/master-setup/`,
  21 files incl. `page.tsx`, `MasterDesignerDialog`, `MasterCatalogDialog`,
  `MasterKonvaCanvas`, `PptAnalysisReviewPanel`, Cypress specs) and
  `lib/authored-vnext/master/*` (client, contracts, selection-storage,
  view-model, validation, style-controls, drift test against `api-wire.json`).
  Together ~11.2k lines.
- Upload page: `UploadPage.tsx:31, 111, 470`, `upload-page/useMasterCatalogController.ts`,
  `uploadGenerationHandlers.ts`, `useUploadPageState.ts`, `CanvasSelect.tsx:37-100`
  and `ConfigurationSelects.tsx:34-192` (`hasCompanyStandard` to the canvas
  capability call, `services/api/authored.ts:218`).
- Outline page: `OutlinePage.tsx:28, 55-199, 451-478`, `MasterSelectionSummary.tsx`,
  `TemplateSelection.tsx:27` (copy), `usePresentationGeneration.ts:31, 60, 317-318, 387, 413`,
  `generationStartErrors.ts:27`, `durableGenerationTask.ts:56`,
  `services/api/presentation-generation.ts:771, 823`.
- Store: `store/slices/presentationGenUpload.ts:6, 44, 62, 88, 105`
  (`companyStandard`), `GenerationWorkspaceProvider.tsx:29`.

Dead (authored-only): `presentation/utils/masterPresentation.ts`
(reads `theme.authored_vnext.masterPin`), its uses in `AuthoredPageRemake.tsx:35-36,185-190`,
`PageRemakeHistory.tsx:13-14,131-136`, `WorkspaceBatchRemakeDialog.tsx:14,65-68,141,312`,
`presentation/workspace/types.ts:219-234` (`WorkspaceDesignMasterPin`,
template-application intent).

### 1.6 Tests

Backend: 41 files under `servers/fastapi/tests` touch the feature. Pure master
feature: `integration/test_authored_vnext_master_api.py`,
`..._master_assets.py`, `..._master_catalog_api.py`,
`unit/test_authored_vnext_master_contract.py`,
`..._master_generated_contract.py`, `..._ai_master_import_focused.py`,
`..._ai_text_zones_focused.py`, `..._asset_integrity.py`,
`..._sql_repository.py`, `test_authored_master_style_composition_focused.py`,
`support/authored_vnext_*_memory_repository.py`. svg master-pin tests:
`test_svg_generation_admission.py:2056-2140` (6 tests),
`test_svg_style_adapter.py:41-81` (4 tests), `test_svg_canvas_brief.py`,
`test_generation_core_asset_offer.py`. Migration tests:
`test_drop_*_migration.py`, `test_migrations.py`, `test_sha256_expression_migration.py`.
Four master tests are in the CI list `tests/svg_unit_subset.txt`.

Frontend: the master-setup Cypress/node specs, `lib/authored-vnext/master/*.test.*`,
`usePresentationGeneration.master-pin.cy.tsx`, `OutlinePage.cy.tsx`,
`UploadPage.cy.tsx`, `PptAiMasterUploadFlow.cy.tsx`,
`presentationGenUpload.cy.ts`, `presentationGenUpload.no-authored-generation.test.mjs`,
`AuthoredPageRemake.cy.tsx`, `PageRemakeHistory.cy.tsx`,
`WorkspaceBatchRemakeDialog.cy.tsx`, `lib/document-canvas.test.mjs`,
`lib/render-service/production.test.ts`. None is in the Bitbucket
`dashboard-component-gate`; node tests run in `test:next-ci`.

## 2. Relation to SVG user templates (`svg_template_pin`)

They are separate features with separate storage, and must not be confused:

| | Master pin (company standard) | SVG user template |
|---|---|---|
| Request field | `masterPin` | `svgTemplatePin` + `svgTemplateMode` (+ frame map) |
| Storage | `authored_vnext_*` tables + `app_data/authored_vnext/*` | `services/svg_templates/` store, own endpoints `svg_templates.py` |
| Gate | `AUTHORED_VNEXT_MASTER_ENABLED`, default on | `SVG_USER_TEMPLATES_ENABLED`, default off |
| Snapshot key | `master_template`, `master_pin` | `svg_template`, `design_pack_template` |

Mutually exclusive in one request (section 1.3 conflict rules).

Shared code that svg templates **do** depend on and that must stay (renaming is
allowed only if stored snapshot digests stay byte-identical):

- The `master_rules` slot of `build_style_context`: `adapt_svg_style` passes
  `master_rules or design_reference_rules` (`svg_style_adapter.py:93`), so the
  master-token override logic in `build.py:163-190` also applies SVG template
  and uploaded-reference tokens.
- `services/svg_master_furniture.py` (furniture stamping/attestation for
  templates, source restyle and masters).

No svg template code imports `services/authored_vnext/master/*`,
`legacy_pin` or `master_projection`. The only svg template references to the
master pin are the conflict checks (`catalog.py:178`, `generation.py:52`).

Unrelated code that also lives under `authored_vnext` and must not be swept up
with a "remove authored_vnext master" change: `models/authored_vnext/master/base.py`
(`StrictCamelModel`, `Digest`, `MasterId`) and `contract.py` (`CanvasContract`,
`Rect`) are imported by `models/document_canvas.py:16-17`, `models/svg_canvas.py:6`,
`services/authored_canvas.py:15-16`, `models/generate_presentation_request.py:20`;
`services/authored_vnext/master/digests.canonical_digest` by
`source_content/coverage.py`, `public_quality_receipt_v3_projection.py` and
others; `semantic/typography.NativeFontByteRegistry` by svg fonts. Option B
must move these, not delete them.

## 3. Existing stored data

| Data | Effect of removing master code |
|---|---|
| svg decks admitted with a master (`snapshot.master_template` / `master_pin` in `presentation_generation_jobs.request_payload._internal_svg_style_snapshot`, slide `svgReceipt.system_furniture`) | **Unaffected** as long as the snapshot readers in 1.3 stay. They are svg-v1 decks; listing, opening, export, partial recovery and chart follow-ups replay the frozen snapshot and never re-resolve the master. They do **not** become unsupported. |
| Durable svg jobs still queued/retrying with `masterPin` in the payload | Restore re-parses the request; frozen snapshot means no re-resolution. If the field is removed, `GeneratePresentationRequest` (`model_config` at 149, extra = ignore) would silently drop it, which is fine for restore but must not apply to new requests (see 4.B). |
| Fresh requests carrying `masterPin` (old clients, MCP/OpenAPI, public v2) | Must fail with an explicit code (precedent: `registered_template_removed`, `generate_presentation_request.py:457`, `public_v2_contracts.py:237`), not be silently ignored. |
| Master rows (six tables), AI analyses, master asset PNGs | Lost on table drop / directory deletion. These are user-authored design assets (company logos, layouts). No deck depends on them after admission. |
| Pre-removal authored decks with `theme.authored_vnext.masterPin` | Already unsupported (no authored driver): listed as `UnsupportedPresentationListItem`, deletable only. Removing the remake guards changes nothing for them, since the remake path already refuses non-svg decks (`page_remake_core.py:145`). |

Comparison with Template V2 / authored: those removals left decks that could
not be opened. A master removal does not, because the master only shaped
admission; the output is ordinary svg. The loss is the **ability to create**
new company-standard decks and the master library itself.

Before choosing B, measure (read-only, on the managed stack, by the owner):

```sql
SELECT count(*), count(DISTINCT owner_id) FROM authored_vnext_master_revisions;
SELECT count(*) FROM authored_vnext_master_revisions WHERE status = 'published';
SELECT count(*) FROM presentation_generation_jobs
 WHERE request_payload -> '_internal_svg_style_snapshot' -> 'master_pin' IS NOT NULL;
```

(and the size of `app_data/authored_vnext/`).

## 4. Options

### A. Remove the dead authored half, keep the feature (recommended)

Scope: everything marked dead in 1.3 and 1.5, plus the `/decks` endpoints.

- Backend: delete `_validate_authored_master_pin_admission` and its 8 call
  sites/imports; the four `_authored_master_*`/composition private attrs and
  the staging key (keep the restore tolerant: pop and ignore
  `_internal_authored_resolved_master_pin` if present in an old payload);
  `scene_compiler.compatibility_composition_digest`,
  `document_canvas_scene_layout.py` and whatever of `generation/effective_style.py`
  becomes unreferenced; `WorkspaceMasterIntent` (only if the template
  application request model is otherwise removed, else leave it), the
  `resolved_master_pin` passthrough; the page/batch remake masterPin guards and
  the `authored_batch_remake_master_pinned_unsupported` code (contract JSON,
  error definitions, observability list; `scripts/required-ci-contract.test.mjs`
  if it pins codes); router `/decks` + `/regenerate-body`, `CreateDeckRequest`/
  `RegenerateBodyRequest` models and the service methods; regenerate
  `api-wire.json`.
- Frontend: delete `masterPresentation.ts` and its uses in the remake dialogs,
  `WorkspaceDesignMasterPin`, `client.createDeck/regenerateBody`.
- Fix the field description of `master_pin` ("Authored mode only") and the
  `is_authored_vnext_master_storage_required` default mismatch (decide: both
  True).
- Tables: unchanged. `authored_vnext_deck_revisions`/`slide_revisions` become
  writer-less; drop them only with the owner's say-so (sub-option A2, same
  migration pattern as `e7b2d4f6a8c1`).
- Blast radius: small; no stored svg data touched; no API field change for
  svg. Migration: none (A) or one drop of two tables (A2, downgrade recreates
  empty). Tests: drop the authored-only cases in
  `test_presentation_generation_operation_handler.py`,
  `test_workspace_batch_remake_handler.py`, `test_authored_page_remake.py`,
  `test_api_v2_orchestrator_integration.py`, the remake Cypress specs, and the
  router deck tests in `test_authored_vnext_master_api.py`.
- Risk: low. Main trap is the durable payload/fingerprint: verify staging
  digests of svg jobs do not include the private authored attrs (they are
  `None` for svg, so no byte change is expected; prove it with the existing
  staging tests).
- Optional A3 (cosmetic, separate PR): rename the package out of
  `authored_vnext` (e.g. `company_standard`) keeping URLs, snapshot keys,
  error codes and wire names. Not recommended now: large diff, no behaviour.

### B. Full removal of the company-standard feature

Everything in A plus:

- Backend: unmount and delete the master router and asset router; delete
  `services/authored_vnext/master/*`, `generation/{legacy_pin,master_pin,sql_repository,repository,errors}.py`,
  `integration/sql_repository*.py`, `generation_core/style/master_projection.py`,
  `_resolve_master_rules`, seed script, `models/sql/authored_vnext_repository.py`,
  most of `models/authored_vnext/master/*`; first **move** the shared pieces
  listed at the end of section 2 (`StrictCamelModel`, `Digest`, `MasterId`,
  `CanvasContract`, `Rect`, `canonical_digest`) to neutral modules.
- Request contract: remove `master_pin`/`AuthoredMasterPinInput` from
  `GeneratePresentationRequest` and public v2, replaced by an explicit refusal
  `master_pin_removed` (422) for new requests while durable restore tolerates
  and drops the key. Keep `master_pin` in the exclusion key lists
  (stored snapshots still carry it) or prove they are no longer reachable.
- Keep (stored-data readers): `snapshot.master_template` handling in
  `svg_master_furniture.py`, `art_direction.py`, `asset_slots.py`,
  `quality.py`, `project_style.py` read side; the `master_rules` slot in
  `build.py` (svg templates use it). The `project_style.py:108-110` writer can
  stay as unreachable-for-fresh code or be guarded; do not alter the dict shape
  for the non-master case (digest-pinned tests).
- Canvas: drop `has_fixed_master`/`has_company_standard` inputs
  (`document_canvas_capabilities.py`, `authored_canvas.py`, `authored.py:82-100`,
  frontend `hasCompanyStandard`). Check `canvas_admission_baseline.json` and
  `scripts/canvas_admission_table.py` regenerate cleanly.
- svg templates: drop the `has_company_master` argument
  (`catalog.py:140, 178, 224-231`, `generation.py:52`) and the
  `hasCompanyMaster` query param (frontend `svg-template-canvas.ts`).
- Frontend: delete `authored-vnext/master-setup/`, `lib/authored-vnext/master/`,
  `MasterSelectionSummary`, `useMasterCatalogController`, `companyStandard`
  in the store and generation hooks, `isCompanyStandardAdmissionError`, i18n
  keys (keep `npm run check:i18n` green).
- Settings: remove `AUTHORED_VNEXT_MASTER_ENABLED`, `NEXT_PUBLIC_...`,
  `AUTHORED_VNEXT_REPOSITORY_MODE`, `AUTHORED_VNEXT_DEFAULT_COMPANY_STANDARD_ID`
  readers; account deletion stops quarantining master assets (or keeps a
  one-shot cleanup of the directory).
- Migration: new head after `e7b2d4f6a8c1` dropping the six tables in FK
  order; `downgrade()` recreates the exact shape of `e4f8a2c6d0b3` +
  `a6b2c4d8e0f3` (owner FK cascade, indexes, PostgreSQL grant to
  `presenton_public_controller` and any RLS policy) **empty**, so the earlier
  downgrades still find their tables (same pattern and tests as
  `test_drop_unused_authored_tables_migration.py`). `migration_retired_revision.py`
  keeps its table list (it detects an old physical schema before upgrade).
  Round-trip on SQLite and throwaway PostgreSQL 15. Filesystem data under
  `app_data/authored_vnext/` is left for an operator to archive/delete.
- Blast radius: ~20 backend modules + ~7.2k lines of master service/model code,
  ~11.2k frontend lines, ~25 backend and ~15 frontend test files, one wire
  contract set, CI subset list (`svg_unit_subset.txt --write`), CLAUDE.md
  sections. Irreversible for user master data.
- Risks: (1) product loss of the default-on branding route while SVG user
  templates are still default off; (2) silent `masterPin` drop if the refusal
  is forgotten (old frontends, MCP clients); (3) breaking the svg template
  token path through the shared `master_rules` slot (digest tests catch it);
  (4) deleting shared base models used by canvas/svg code; (5) migration
  downgrade drift.

### C. Keep as is

No work. Cost: ~50 dead lines/branches remain spread across generation,
staging, remake and workspace code; the misleading "Authored mode only"
description and the flag-default mismatch stay; future readers keep mistaking
the feature for authored leftovers.

### Comparison

| | A | B | C |
|---|---|---|---|
| User-visible change | none | company standard disappears; `masterPin` 422 | none |
| Stored svg decks | unaffected | unaffected (snapshot readers kept) | unaffected |
| Master library | kept | destroyed | kept |
| Migration | none (A2: 2 tables) | 6-table drop + exact downgrade | none |
| Size | ~1 PR, small | 5 phases | 0 |
| Reversibility | full | data loss | n/a |

## 5. Phase plan

Each phase is one PR, independently green (ruff, `svg_unit_subset`, targeted
pytest, `test:next-ci`, the touched Cypress specs).

**Option A** (two agents in parallel, then one verifier):

1. A-backend: delete the dead authored master code listed in 4.A; keep
   restore tolerance for `_internal_authored_resolved_master_pin`; fix the
   field description and storage-required default; remove `/decks` and
   `/regenerate-body`; regenerate `api-wire.json`; update the error contract and
   its meta-test. Tests touched as listed.
2. A-frontend (parallel to 1): delete `masterPresentation.ts` and its three
   users' master branches, `WorkspaceDesignMasterPin`, `createDeck`/`regenerateBody`
   in the client and its tests; run the drift test against the regenerated
   `api-wire.json` after 1 lands.
3. Verify: offline replay of one stored master-pinned svg snapshot through
   `stamp_master_furniture`/render receipt (fixture, no LLM) and the
   existing `test_svg_style_adapter` digest tests unchanged.
4. (A2, only if approved) drop `authored_vnext_deck_revisions` and
   `authored_vnext_slide_revisions` with exact downgrade + round-trip test.

**Option B** (after A has landed):

1. B1 move shared base types (`StrictCamelModel`, `Digest`, `MasterId`,
   `CanvasContract`, `Rect`, `canonical_digest`) to neutral modules with
   re-export shims; no behaviour change. (1 agent)
2. B2 request contract: `masterPin` -> explicit `master_pin_removed` refusal for
   fresh admission (internal + public v2), restore tolerance, admission/canvas/
   svg-template conflict inputs removed; `_resolve_master_rules` and
   `master_projection.py` deleted; snapshot readers untouched. (1 agent)
3. B3 frontend removal of master-setup, picker, store field, i18n keys.
   (1 agent, parallel to B2)
4. B4 backend removal of router, services, settings readers, seed script,
   account-deletion quarantine, tests; `svg_unit_subset.txt --write`;
   CLAUDE.md update. (1 agent, after B2)
5. B5 Alembic drop of the six tables with exact downgrade, SQLite + PG15
   round trip. (1 agent, after B4)

## 6. Questions for the owner

1. Is the company standard (master designer + picker, default on) a feature to
   keep for svg, or is it to be retired in favour of SVG user templates? If
   retired, should `SVG_USER_TEMPLATES_ENABLED` default on first, so branding
   remains available?
2. If B: may the master library (rows in six tables, logo/body-image PNGs,
   AI-import analyses under `app_data/authored_vnext/`) be destroyed without a
   backup, as with authored decks (decision 2026-11-10), or should an export
   be kept?
3. If B: should a fresh request with `masterPin` fail with a new code
   (`master_pin_removed`, recommended) or be ignored?
4. For A: may `authored_vnext_deck_revisions` and `authored_vnext_slide_revisions`
   (writer-less after A) be dropped now (A2)?
5. Should the misleading `authored_vnext` naming be cleaned (A3) or left to
   avoid churn?
6. Run the three count queries in section 3 on the managed stack and share the
   result: zero published masters would make B much less costly.
