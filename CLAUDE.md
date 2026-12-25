# CLAUDE.md — working on the NGM Geological 3D Dashboard (v5, one click, live Drive, zero persistence)

## Non-negotiable rules
- **Zero persistent geological data.** No archive, versions, Parquet/CSV outputs, registry,
  backups, caches, temp files or commits of data. Processing is in memory (`engine.process`);
  results live only in a dashboard session. `tests/test_security.py` enforces this.
- **Never download, store or process real project data on a local computer.** Real-data modes
  (`oauth`, `service_account`, CLI `process`/`check-source`) are cloud-only (`cloud_guard`).
  Locally use `python -m ngm3d.cli demo` and the synthetic fixtures in `tests/fixtures/synthetic.py`.
- **Never hardcode a project.** No project names, hole prefixes, folder IDs in `src/`, `config/`,
  static files, workflows — and never name a real project anywhere in the repository, not even
  in tests (`tests/test_dashboard.py` checks fixture names, and real names supplied at run time via
  `NGM_CONFIDENTIAL_TERMS`, a CI secret). Session confirmations go through the schema mapping.
- Never fabricate data: no LOD→0, no unit guessing, no Z=0 or borrowed elevations, no invented
  EPSG, no "surveyed" label for assumed trajectories, no synthetic terrain. DEM-derived collar
  elevations only after the CRS and vertical checks (`DEM_DERIVED`, measured values never
  replaced). Unknown → schema-mapping item. Every discovered hole appears in the audit with a reason.
- Read-only Drive only. Never commit credentials; secrets come from env / secret manager.
- No names, links, IDs or values in logs (event codes and durations only).
- Test rasters are generated in memory inside tests only (`tests/test_terrain_audit.py`); never
  commit raster files.
- Memory (512 MB instance): read tables through `discovery.tables.iter_grids` / `TableLimits`
  (one sheet at a time, limits reported — never truncate valid measurements); never hold all
  workbooks or rasters at once. v4.8: a large allocation starts only through `ngm3d.memory.admit`
  with an ESTIMATE of its need (container cgroup budget 350/380/420 MB), never merely because
  current use is below the limit; keep value labels categorical and never hold two full sets of
  value tables (raw + normalised, restored + merged, model + repacked). Run tests in small groups
  (one or two files per command).
- Run `python -m pytest -q` before reporting anything as done; report failures honestly. Never
  report real-data tests as passed when only synthetic data ran.

## Layout
- `src/ngm3d/engine.py` — orchestration (`process` → `ModelResult`; progressive: drillhole model
  via `on_model` before terrain, terrain failure never removes it; per-table isolation; run
  diagnostics with a diagnostic ID and one structured log line), schema report, mapping
  sanitising, discovery checklist.
- `connectors/` (Drive read-only; `list_tree` lists ONE folder per request, sequentially, with
  explicit strategies user → drive → user_minimal → allDrives and a circuit breaker — never
  OR-combine parents, never default to `corpora=allDrives`, never treat a failed listing as empty;
  ranged `fetch_range`; `drive_errors.py` classifies every Drive error by HTTP status + Google
  reason — never treat a 403 as "access denied" by status alone — and describes requests for logs
  by parameter names only; `drive_check.py` = the dashboard's connection test; in-memory fixture) → `discovery/` (files → tables, classification;
  `scope.py` scan tiers: priority / neutral / other-acquisition) → `parsers/` → `normalization/` (collar,
  survey, pXRF, intervals, areas, CRS, session mapping) → `terrain/` (raster classification,
  read-only rasterio opener over Drive ranges, patches, DEM-derived elevations) → `validation/`
  (QA/QC, completeness, `audit.py` hole inclusion, report) → `trajectory/` → `visualization/`
  → `dashboard/` (`server.py` API, `sessions.py`, `auth.py` OAuth/IAP, `demo.py`, `static/` page).
- v4.4: `discovery/targeted.py` (plan from folder names: drilling first, terrain deferred, other
  topics not entered); `engine.StageClock` (stage budgets A–G, config `stages`) and
  `engine.terrain_update` (terrain retry from packed tables in the session — never pickle, never
  disk). A stage that stops reports what it did not do; never report an unlisted folder as empty.
- v4.5: `discovery/provenance.py` (dataset class per table file; default = actual field data of the
  latest year folder; planned / historical / derived / review listed, never silently dropped);
  `terrain/capability.py` (raster runtime probe + synthetic smoke, `/healthz` → `terrain`,
  `cli terrain-check`, CI job `docker`); `engine.continue_update` (Continue processing: unread files
  only, never twice); `terrain.build.memory_plan` (terrain grid fitted to measured memory). Never
  report terrain "not found" when raster support is missing or the search was incomplete.
- v4.6: `terrain/repository.py` (central DEM repositories from env `NGM_DEM_REPOSITORY_URLS` only;
  name match, footprint fallback only with collars inside in a confirmed CRS, ambiguity → user
  choice `dem`); collar CRS suggestions are never applied — confirmation via `/api/terrain
  {crs_epsg}` (session only); raster `layout` + COG hint; overview patch (`overview: true`);
  geological maps are derived products; completeness `depth_spacing` (spacing changes are irregular
  gaps, never missing data). Tests: `tests/test_dem_repository.py`.
- v4.7: `dashboard/sessions.py` (idle 120 min renewed only by user activity, 8 h from last sign-in,
  busy never expires, end reasons kept as hashes; `store.on_end` revokes tokens + releases the
  terrain context); `auth.GoogleOAuth.refresh` (offline access, refresh token in session memory
  only); `/auth/callback` keeps the session for the SAME account only (`sessions_of`), never for
  another; `/api/heartbeat` (never renews), `/api/activity`, `/api/crs`, `/api/resume`; engine
  `on_early` / `crs_provider` (collar tables + repository before pXRF); `terrain.build.dem_diagnosis`.
  Tests: `tests/test_session_recovery.py`.
- v4.8: `memory.py` (container memory from cgroup v2/v1, budget target/soft/hard scaled to the limit,
  `admit`/`require`, `Watch` thread: `memory state=` log lines, per-job peak, hard-limit stop →
  `MEMORY_BUDGET` 503 with the session kept); compact value tables (`normalization/pxrf.py`
  `_ValueBuilder`, `compact_labels`, `concat_compact`; QA/QC and statistics on codes; streamed payload
  gzip); packed session tables with categorical / mixed-numeric columns, packed before a rebuild and
  reused by a terrain retry; terrain row-sampled reads of striped DEMs (`_sampled_rows`). Benchmark:
  `tests/fixtures/workload.py` (synthetic, 15,300 readings × 56 elements), `tests/bench/` (served in the
  deployment image under `--memory=512m` by the CI job `memory`, driven in Chrome by
  `browser_workflow.py`; the 1.3 GB DEM is written to the runner's temp dir, never committed).
  Tests: `tests/test_memory_budget.py`, `tests/test_compact_tables.py`.
- v4.9: Google Maps in the BROWSER (`static/app.js` map module; key from env `NGM_GOOGLE_MAPS_API_KEY`,
  served by `/api/maps-config` to signed-in users only; nonce CSP + origin referrer only when a key is set);
  the server never calls Google Maps - `geo/wgs84.py` converts collars / trace projections to WGS84 with
  pyproj for `/api/map`. (v4.9 turned raster terrain off; v5.0 turned it back on - see below.) A late confirmed CRS is applied before the model is built (`engine._apply_late_crs`)
  or returned as `crs_pending` → job kind `crs` rebuilds from session memory (`_Offline` connector).
  Map rules: consent per project before any Google request; never hand hole names / pXRF values to Google
  objects; never store, cache or build terrain from Google content; never hide attribution; Google
  elevations = `GOOGLE_ELEVATION_ESTIMATED`, page memory only, never in the model; Google 3D = surface
  overlays only, 2D fallback. Page errors → `/api/client-error` (fixed tokens only). Tests:
  `tests/test_raster_free.py`, `tests/test_google_maps.py`, `tests/test_wgs84.py`; real browser with a
  stub Maps API: `python -m tests.bench.maps_browser --channel msedge`. Setup: `docs/google_maps_setup.md`.
- v5.0 one click: raster terrain ON by default (`config.raster_terrain()`, env `NGM_RASTER_TERRAIN`, legacy
  name `NGM_LEGACY_RASTER_TERRAIN`); Google Maps OFF unless `NGM_GOOGLE_MAPS_ENABLED=1` + key
  (`config.maps_settings`) - never required. `dashboard/server.Job` coordinates one Generate: after each step
  `_next_step` picks continue (files waiting) / terrain or crs (a confirmed CRS differing from the model's) /
  terrain retry, BOUNDED by `config.auto_settings()` (config `auto`: max_batches, run_minutes,
  terrain_retries, env `NGM_AUTO_CONTINUE`) and stopped on NO_PROGRESS (the waiting count must fall),
  memory refusal, expired sign-in, cancel or session end - never an endless loop; a failed follow-up never
  replaces the last good model. `continue_update` / `terrain_update` take `crs_provider`. Engine early
  precheck: `terrain.build.early_footprints` (DEM headers only: CRS + bounds) → `crs_candidates` offered with
  the one CRS question, never applied without the user. Terrain: automatic DEM choice from verified
  coverage (`NOT_SELECTED_AUTO`; a true tie stays a user choice), optimised copy preferred
  (`SUPERSEDED_BY_OPTIMISED`), `selection_reasons` in the terrain report, `NO_SURVEYED_COLLARS` vertical
  status (all collars `DEM_DERIVED`, labelled estimates). Project aliases only from env
  `NGM_PROJECT_ALIASES` (hints, never proof). Page: progress steps (`#runSteps`, v5.2: 8 server stages), manual actions under
  `#advOpts`, area selection loads its terrain (`autoAreaTerrain`). An area load never rebuilds the
  drillhole model: `engine.area_reuse` → collar table only, the session's model reused (`_with_terrain`),
  admitted with `memory.terrain_area_job_mb`; new DEM values at collars → an admitted rebuild. Tests:
  `tests/test_one_click.py`, `tests/test_v5_terrain.py`, `tests/test_area_reuse.py`; browser: `python -m tests.bench.serve_workload --cluster-m 1000` +
  `python -m tests.bench.browser_workflow <url> --channel msedge --areas 3 --expect-area-load`
  (both need `PYTHONPATH=src;.` outside pytest).
- v5.1 targeted DEM: raster priority tiers (`Builder.tier_of`; DEM candidates have own slots
  `terrain.max_dem_inspected`), content check at the collar cells first (`_sample_windows`, undeclared NoData
  detected, empty → `NO_VALID_SAMPLE`; never one central window), read budget pools (`drive_io.ReadBudget`
  pools, config `terrain.budgets`), ECW/MrSID never opened (`ORTHOPHOTO_/DEM_CONVERSION_REQUIRED`), collar
  sampling before terrain (`collar_elevations`), overview-only Generate (detail + orthophoto on area selection,
  `terrain.initial_detail`), `dem_candidates` (ordered checks, first failed check), separate `statuses`, run
  `PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE`, stages `BLOCKED` / `SKIPPED` with reasons. A
  rejected DEM stays in its category (`REJECTED`), never `NOT_FOUND`. Tests: `tests/test_v51_dem.py` with the
  synthetic `tests/fixtures/production_shape.py` (virtual 1.3 GB striped DEM, computed per range).
- v5.2: `coordinator.py` (`RunStages`: 8 stages discovery / collars / dem / ortho / geometry / pxrf / unified /
  validation, states PENDING..SKIPPED; `/api/progress` → `run_stages`; `Job._validate` closes stage 8 only
  after the last step - never a fixed page-side step mapping). Engine: known CRS → `_early_terrain` before pXRF,
  one model build; else deferred terrain. `COMPLETE_SUCCESS` needs drillholes + pXRF + DEM + ortho texture.
  ECW: `capability.ecw_capability()` (verified sample `NGM_ECW_VERIFY_SAMPLE` + `NGM_ECW_SERVER_LICENCE`;
  a registered driver name is never support), `ECW_DECODER_UNAVAILABLE` / `ECW_LICENCE_REQUIRED`, same-stem COG
  preferred (`SUPERSEDED_BY_COG`); never convert on Render (`docs/ecw_conversion.md`). Assay bars:
  `static/assay_bars.js` (pure, Node-tested), one batched 3D trace, 2D section tab with the DEM profile; element
  changes never request. Tests: `tests/test_v52.py`.
- v5.3 lithology: `normalization/lithology.py` (`select_lithology`: one log per hole - interval-log sheet per workbook,
  latest revision in the FILE name, then modification time; invalid intervals never drawn, gaps never filled, overlaps /
  beyond-EOH reported; `lithology_block` payload, `lithology_status`), alias `Lith_Code`, colours in
  `config/visualization.yaml` `lithology`; page `static/lithology.js` (pure, Node-tested): 3D intervals (one trace per
  code), 2D band, reading hover, Lithology tab (strip logs, pXRF by lithology, log report). Tests:
  `tests/test_v53_lithology.py`; bench `v53_checks`.
- v5.4 IP 3D inversion grids: `geophysics/ip_grid.py` (bounded scan of the geophysics folders noted by the plan -
  `Plan.geophysics`, never entered by the model run; two ranged reads per file; streamed masked load - lateral mask +
  DOI, every other row counted; position check against the collars, never a guessed CRS; capped page block),
  `dashboard/ip_service.py` (`/api/ip` scan / load / unload in the background with the session lock, a job slot and
  memory admission; `/api/ip_grid`), page `static/ip_grid.js` (pure, Node-tested), IP panel + IP tab. Config `ip` in
  `config/system.yaml`. Tests: `tests/test_v54_ip.py`; bench `v54_checks`.
- v5.4 shared reader: `NGM_DRIVE_ACCESS=service_account` in oauth mode (`AuthSettings.shared_reader`): sign-in asks
  `openid email` only and is the access control (allowlist required, any-account refused); `App.connector_for` reads
  through `GoogleDriveConnector.from_env` (GOOGLE_SERVICE_ACCOUNT_JSON, read-only, a new connector per run). Default
  `user` (own token) unchanged. Tests: `tests/test_server.py` (shared reader).
- v5.4.2: repository footprint candidates are re-ranked once the collar CRS is confirmed (`engine._ensure_repository`;
  `scan_repositories(crs_epsg=...)` puts DEMs whose name states that EPSG first - an order, never proof). Tests:
  `tests/test_dem_repository.py`.
- Config is data: `config/*.yaml` (aliases EN/MN, instrument profiles, QA/QC tokens, theme, server).

## Commands
```bash
.venv/Scripts/python -m pytest -q        # Windows venv; CI uses Python 3.12 on Linux
python -m ngm3d.cli demo                 # UI check with synthetic data
python -m ngm3d.cli scan-secrets
python -m ngm3d.cli check-repo
```

## Conventions
- New instrument format → `config/instrument_profiles.yaml` (adapter subclass only if parsing
  differs). New header spelling → `config/schema_aliases.yaml`.
- Dashboard text: add keys to both `mn` and `en` in `static/i18n.js` (tested, including keys built
  at runtime such as `st_<stage>`, `kind_<kind>`, `auth_<code>`).
- Data values in the UI are inserted with `textContent` / `esc()` only.
- API responses are `no-store`; the browser keeps only display preferences in `localStorage`.
