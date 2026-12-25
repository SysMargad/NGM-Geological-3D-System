# Architecture

```
Browser (one page, template NGM-3D-v1)
   │  paste Drive folder link → POST /api/process        ← session cookie, CSRF header
   ▼
Dashboard service (dashboard/server.py, one process, in-memory SessionStore)
   │  sign-in: Google OAuth (user's own read-only token)  |  or service account behind IAP
   ▼
engine.process(connector, request)            ── everything in memory ──
   validate_url → verify_access → discover_files → read_tables → normalise → (late CRS) → qaqc_xyz → build_model
   │  (terrain stage only with the legacy switch NGM_LEGACY_RASTER_TERRAIN=1 - off by default since v4.9)
   ▼
ModelResult (payload gzip, model_config, QA/QC report, manifest, schema items, report,
             audit, discovery steps, terrain report, terrain patches gzip)
   │  stored in THIS session only; replaces the previous model only if MODEL_READY
   ▼
GET /api/model | model_config | qaqc | manifest | schema | report | audit | discovery
    | terrain | terrain_report | map | maps-config   (no-store)     POST /api/cancel stops a running job
   ▼
Browser: geological 3D viewer (Plotly) + Google Maps JavaScript API (satellite / hybrid / Google 3D),
loaded by the browser with a website-restricted key after the user's consent; the server never calls Google
Maps (it converts collars to WGS84 with pyproj for GET /api/map)
```

## Principles
- **Drive is the source of truth.** Every Generate/Refresh reads the folder as it is now.
- **Zero persistence.** No archive, versions, database, cache, temp files or commits.
- **One template.** Every dataset is rendered by the same page, controls and charts;
  elements, holes, instruments and areas are detected from the data.
- **Never guess.** Unknown table types, columns, units, XY order or dip convention are shown in
  the schema-mapping dialog; until a person confirms them, the affected data stays out of the
  model. Confirmations apply to the current session only.
- **Real data only in the cloud.** Real-data modes refuse to start on a local computer.
- **Progressive and bounded (v4.2).** Drillholes + pXRF are built and shown before terrain;
  terrain is optional and its failure never removes the drillhole model. Tables are read one
  file / one sheet at a time within reported memory limits (`discovery.limits`); every run has a
  diagnostic ID that links the user's report to one structured log line.

## Modules (`src/ngm3d/`)

| Module | Role |
|---|---|
| `connectors/` | `GoogleDriveConnector` (read-only; OAuth user token or service account), `InMemoryConnector` (tests/demo); URL parsing; recursive listing (one folder per request, explicit listing strategies, circuit breaker), Google Sheets export, ZIP members; `drive_errors.py` (classification of Drive errors by HTTP status **and** Google reason, resolutions, log-safe request descriptions); `drive_check.py` (the dashboard's Google Drive connection test) |
| `discovery/` | Files → tables (XLSX, XLS, CSV, Google Sheets, ZIP); `tables.py` streams one sheet at a time (`iter_grids`: worksheet rows without padded cells, CSV as a text stream, lazy ZIP members, `TableLimits` cell / size / memory budgets reported, never truncated); header detection; per-sheet isolation; table-kind classification (collar, survey, pXRF, assay, geology, geotech); `scope.py` (scan priority tiers) |
| `discovery/provenance.py` | v4.5 drilling source selection: dataset class per table file (actual / earlier year / planned / historical / derived / review) from path and name, latest field year, equivalent exports read once |
| `terrain/repository.py` | v4.6 central DEM repositories (env `NGM_DEM_REPOSITORY_URLS`): read-only listing, project names (linked folder, parents, table names), name matching, name claims; footprint candidates checked in `terrain/build.py` |
| `terrain/capability.py` | v4.5 raster runtime probe (child process at start-up, in-process before a run) and the synthetic smoke test used by `cli terrain-check` and CI |
| `parsers/` | Values, units, LOD tokens, sample-ID → hole/depth, instrument adapters (Vanta, Bruker, generic) |
| `normalization/` | Collars (XY checks), surveys, pXRF readings and values, intervals, areas, CRS, session mapping (`overrides.py`) |
| `validation/` | QA/QC (depth, hole, QC samples, duplicates vs repeats, units, LOD), completeness, drillhole inclusion audit (`audit.py`), Markdown report |
| `terrain/` | `classify.py` (raster/sidecar/vector/point-cloud recognition, name/folder roles, derived products such as FeOx/indices/magnetics, which folders the master listing enters); `drive_io.py` (GDAL reads through a read-only rasterio opener over ranged Drive requests: LRU chunk cache, read-ahead, byte budget, deadline, cancellation; nothing written); `build.py` (content classification, CRS alignment, collar sampling, vertical check, patches around collar clusters, windowed decimated reads using overviews, virtual mosaic, hillshade, DEM-derived collar elevations) |
| `geo/` | v4.9 `wgs84.py`: collar positions and trace surface projections → WGS84 with pyproj (PROJ) from a stated / confirmed EPSG (never guessed), area-of-use check (reported, never moved), elevation status, the `/api/map` payload |
| `trajectory/` | Minimum curvature from surveys; `STRAIGHT_ASSUMED` from collar azimuth/dip; relative mode without elevation; optional confirmed DTM |
| `visualization/` | Statistics, columnar payload, model config (P95 anomaly thresholds) |
| `engine.py` | Orchestration in progressive phases (`process(..., on_model=)`: tables → drillhole model → terrain → updated model), per-table isolation (`_per_table`), run diagnostics (diagnostic ID, stage, last completed stage, exception type, code location for the log, memory, timing; `_failed_discovery` keeps what a failed run reached), schema report, mapping sanitising, `ModelResult` |
| `dashboard/` | `server.py` (HTTP API, headers, CSRF, `Job`: synchronous or background with polling, cancellation, time limit, result expiry; JSON 500 with a diagnostic ID for any unexpected error), `sessions.py`, `auth.py` (OAuth/IAP), `demo.py`, `static/` (page, i18n MN/EN, app, styles) |
| `cloud_guard.py` | Approved-cloud detection; refuses real data locally |
| `cli.py` | `serve`, `demo`, `check-source`, `process` (counts only), `scan-secrets`, `check-repo` |

## Master project discovery
**v4.4 — targeted.** `discovery/targeted.py` plans the scan from folder names before anything is
read: the drilling folder(s) are listed and read first (stage A/B), the drillhole model is
published (C), then terrain folders (drone, DEM, ortho, raw data) are listed for rasters only (D)
and read for the selected area (E/F), and DEM-derived collar elevations update the model (G).
`engine.StageClock` gives each stage its own deadline inside the job limit; a stopped stage
reports what it did not do. `engine.terrain_update` re-runs D–G from the packed normalised tables
kept in the session (`process(..., retain=True)`). The v4.0 description below applies to the
full-scan fallback (no drilling folder found); since v4.3 one folder is listed per request.

One link to the project's top folder. `list_tree` lists many folders per Drive request
(`'a' in parents or 'b' in parents …`), excludes photos/video/audio in the query itself, does not
enter budget/finance/contract folders (`discovery.skip_folder_keywords`), follows folder shortcuts
(once — no loops), resolves file shortcuts, de-duplicates, and keeps only tables, rasters and their
sidecars, vectors and point clouds (`discovery.keep_extensions`). Names of everything else are
kept in memory only to find hole IDs that appear in folder/file names (audit `MENTIONED_ONLY`).
The *Discovery & Processing* tab lists each step with real counts and the files used.

**Scan scope (v4.1, `discovery/scope.py`).** The link may be the master project folder or one of
its parts (e.g. the geological data acquisition folder); nothing is hardcoded per project, the
keywords are configuration (`discovery.*_keywords`). Each folder gets a tier from its own name
and its parent's tier: **0 priority** (drilling / collar / survey / pXRF, drone / UAV / DEM / DTM /
DSM / orthophoto, raw data) — listed first, everything kept as usual; **1 neutral** — listed and
kept as usual; **2 other acquisition** (mapping, trenching, geochemistry, geophysics, remote
sensing, photos, reports, …) — listed (metadata) but only files whose name or folders say
drillhole or terrain (`relevant_file_keywords`) are kept, the rest is counted and named in the
discovery report and never downloaded; administration / budget / finance / contracts / sales
folders are never entered. "Other" wins over "priority" in a folder name (a *Drilling/Reports*
folder is tier 2, its hole tables are still relevant through the *Drilling* folder name).

**Google Drive access and partial success (v4.1).**
- *Errors* are classified by status and reason (`connectors/drive_errors.py`): rate limits
  (`userRateLimitExceeded`, `rateLimitExceeded`, 429) and backend errors are retried; quota,
  permission, OAuth scope, shared-drive membership, download restrictions, not-found and unknown
  reasons are reported as they are — a 403 is never assumed to be "access denied".
- *Retries*: bounded exponential backoff with jitter (`backoff_base_s` · 2^n, capped at
  `backoff_max_s`; half fixed, half random), never shorter than Retry-After (capped at 120 s),
  `retries` (6) per request for rate limits but only `backend_retries` (2) for Google server
  errors (v4.3), `retry_budget_s` per request and `run_retry_budget_s` per run; requests are paced
  (`min_request_interval_ms`, 100), slower after a server error or a rate limit.
- *Listing strategies (v4.3)*: one folder per `files.list` request, sequentially:
  `'<id>' in parents and trashed = false`, `corpora=user`, `spaces=drive`, `pageSize=100`, the
  pipeline's field mask only, no `orderBy`, no media clauses (media dropped after listing). After a
  server error or a permission-type refusal the next strategy is tried explicitly: `user` →
  `drive` (shared drives; `driveId` from the root's own metadata) → `user_minimal`
  (`files(id,name,mimeType)`, metadata per data file via `files.get`) → `allDrives` (last). The
  first strategy that works for the root is kept for the run. A strategy with server errors for
  `circuit_breaker_failures` folders in a row is switched off; with every strategy off, remaining
  folders are reported `DRIVE_BACKEND_UNAVAILABLE` without requests (never as empty). Every request
  sets `supportsAllDrives` and `includeItemsFromAllDrives`; every page is read (`pageToken`);
  `incompleteSearch` is reported. (v4.0–v4.2 OR-combined up to 40 parents per query and v4.1/v4.2
  put shared-drive folders on `corpora=allDrives` first, with media clauses in the query.)
- *Request diagnostics (v4.3)*: every failed request is recorded and logged under the run's
  diagnostic ID with method, parameter names, corpus, page size, query shape, attempt, duration,
  Google request ID and the next step (retry / fallback strategy / give up) — never IDs, names,
  values or tokens. The Discovery report and the diagnostic report show the failed request.
- *Connection test (v4.3)*: `POST /api/drive-test` runs six independent minimal steps
  (`connectors/drive_check.py`), including the exact v4.1/v4.2 listing request for comparison, and
  names the request that fails.
- *Shortcuts* are resolved after the real tree: the target's own metadata is read (access check,
  real type), a target already listed at its real place or an ancestor (loop) is not read again,
  the shortcut's ID is never listed, broken/inaccessible shortcuts are recorded.
- *Resource keys* (link `resourcekey`, `resourceKey`, `targetResourceKey`) are sent in the
  `X-Goog-Drive-Resource-Keys` header where Google requires them.
- *Partial success*: a rate-limited folder is retried once after the other folders; a folder
  (after every listing strategy), shortcut, file download or raster range that still fails is recorded
  with operation, HTTP status, Google reason and message, listing modes tried, retries, final status,
  whether it is in a priority folder ("essential") and a resolution — and skipped. Only the linked
  folder itself or an error that affects every request (`AUTH_EXPIRED`, `NOT_SIGNED_IN`,
  `OAUTH_SCOPE`, `DRIVE_API_DISABLED`, `DOMAIN_POLICY`) stops the run. Run status: `SUCCESS`,
  `PARTIAL_SUCCESS` (model built, some items unreadable) or `FAILED` (with the same diagnostics).
- File metadata fetched during a run is cached in the connector object for that run only.

## Google Maps (v4.9, optional - off by default since v5.0)
- Shown only with `NGM_GOOGLE_MAPS_ENABLED=1` and a key (`config.maps_settings`); otherwise
  `/api/maps-config` serves no key and the page shows no map control.
- The geographical view runs in the browser: `static/app.js` loads the Maps JavaScript API with
  `NGM_GOOGLE_MAPS_API_KEY` (`/api/maps-config`, signed-in users only), `loading=async`,
  `auth_referrer_policy=origin`, and draws collars (its own DOM markers in an `OverlayView`), trace
  projections (`Polyline`) and area bounds (`Rectangle`). Google 3D: `Map3DElement` with markers and
  polylines clamped to the ground - never underground geometry (Google altitude is EGM96 / MSL; the
  collars use the project datum). Missing / failed 3D → the 2D satellite map.
- The page's CSP is nonce-based (`strict-dynamic`) when a key is configured; the referrer policy sends
  Google the origin only. Consent (per model source, session memory) gates every Google request.
- Elevation estimates: `ElevationService` in the browser, on request only, kept in page memory, never
  sent to the server or used in the model (`GOOGLE_ELEVATION_ESTIMATED`).
- A map change (type, zoom, camera, element, filters, selection) restyles the map only - no request,
  no model rebuild. A map failure never touches the model.

## One-click coordinator (v5.0)
`dashboard/server.Job` runs one Generate as a sequence of engine steps in one background thread. Each step
publishes its model (progress phase `partial`) and frees memory. `_next_step` decides what follows:
- table files still waiting → `continue_update` (only those files, never one twice);
- a confirmed collar CRS that differs from the model's → `terrain_update(crs=…)` (`crs` rebuild when raster
  terrain is off);
- terrain not finished → one `terrain_update` retry.

Bounds (`config.auto_settings()`, config `auto`, env `NGM_AUTO_CONTINUE`):
- batches, terrain retries and the overall run time are limited;
- a batch that reads no file stops the run (`NO_PROGRESS`);
- memory admission, an expired sign-in, cancel and session end stop it with a reason.

A failed follow-up never replaces the last good model. `crs_provider` lets a CRS confirmed during a step be
applied before that step builds its model. Early precheck: after the collar tables,
`terrain.build.early_footprints` reads only DEM headers (CRS + bounds). The page offers the EPSG of DEMs
whose footprint contains the collars (`crs_candidates`), never applies it alone.

## Processing coordinator (v5.2)
`ngm3d/coordinator.py` holds the eight user-visible stages of one Generate (`STAGES8`: discovery, collars, dem,
ortho, geometry, pxrf, unified, validation) and their states (`PENDING`, `RUNNING`, `COMPLETED`, `PARTIAL`,
`BLOCKED`, `FAILED`, `SKIPPED`). Every engine step maps to exactly one stage (`STEP_STAGE`); the engine reports
steps through `_Progress` and marks each stage's outcome with a reason. DEM and orthophoto are held together
(`hold`) while the terrain builder works on both. The server's `Job` owns one tracker per Generate (follow-up
steps reuse it) and marks `validation` only after the last scheduled step (`Job._validate`); a stage still
waiting then ends `BLOCKED` with what it waited for. The tracker holds counts, codes and durations only.

Engine order with a known collar CRS: discovery → collar tables (`_collar_tables`) → DEM + orthophoto
(`_early_terrain`) → trajectories → pXRF → one model build. Without it, or when the pXRF workbooks bring new
collars that need a DEM elevation, the drillhole model is published first and terrain follows
(`_terrain_stages`). The collar and geometry stages are brought up to date from the final model
(`_refresh_collars_geometry`).

The page draws downhole assay bars from the model already in the browser (`static/assay_bars.js` holds the bar
scale; one batched trace in 3D, one bar trace in the 2D section): changing the element or a bar setting
makes no request.

## IP 3D inversion grids (v5.4)
`discovery/targeted.locate` records geophysics folders (`Plan.geophysics`) without entering them; the engine hands
them, the source root and any listed grid files to the session as `ModelResult.ip_seed` (memory only, never sent).
`dashboard/ip_service.py` keeps a per-session `IpState` (reset when the source changes, cleared with the session):
`scan` (bounded listing + two ranged reads per file), `load` (streamed ranges, masks, compact arrays; session lock,
job slot, memory admission, background thread) and `grid_gz` (one property above / below a threshold, capped).
`geophysics/ip_grid.py` is the reader; `static/ip_grid.js` (pure, Node-tested) decodes the cells for `app.js`
(`ip3D`, IP panel, IP tab). The model run itself never reads an IP file.

## Lithology (v5.3)
Geology tables (From / To + lithology code or rock name) are normalised with the other interval tables
(`normalization/intervals.py`). `normalization/lithology.py` keeps one log per hole in `engine._finish`
(`select_lithology`: interval-log sheet per workbook, latest revision / modification per hole; gaps, overlaps,
invalid intervals and depths beyond EOH reported) and builds the payload block (`lithology_block`: legend
entries sorted by logged thickness with configured colours, compact interval arrays of the modelled holes, the
per-hole report). The lithology is recomputed from the session's packed geology rows on every rebuild (terrain,
Continue, CRS), never stored. The page draws it from the model already in the browser (`static/lithology.js`:
lookup by depth, one line group per code, pXRF statistics by lithology): 3D intervals along the traces, a band
in the 2D section, the lithology in each reading's hover and the lithology tab - no request.

## Terrain (project DEM + orthophoto; on by default again in v5.0)
`NGM_RASTER_TERRAIN=0` gives the v4.9 raster-free mode (no raster listed or read, status `DISABLED`).
Only real rasters found in the project or the central DEM repository are used; nothing is invented.
v5.0 additions:
- automatic DEM choice among name-matched projects by verified coverage (most valid collars; a tie stays a
  user choice);
- an optimised `_COG` copy is preferred to a striped original (`SUPERSEDED_BY_OPTIMISED`);
- `selection_reasons` (codes + verified metadata) in the terrain report;
- vertical status `NO_SURVEYED_COLLARS` when no collar elevation is measured (every collar `DEM_DERIVED`,
  labelled an estimate);
- `NGM_PROJECT_ALIASES` (env) as name hints;
- the page loads an area's terrain when the area is selected.

v5.1 additions (targeted DEM discovery):
- every raster gets a priority tier: 0 project-matched repository DEM, 1 other project DEM/DTM, 2 DSM,
  3 orthophoto, 4/5 other rasters, 6 not opened (derived by name, unsupported format). DEM candidates have
  their own inspection slots (`max_dem_inspected`). A name match gives priority, never validity;
- the content check samples windows at the collar cells first, then the centre and quadrants, and detects
  undeclared NoData. A survey DEM with NoData at its centre is no longer rejected; an empty sample is
  `NO_VALID_SAMPLE`;
- reads are charged to separate budget pools (`terrain.budgets`: `dem_inspect`, `collar_sampling`,
  `dem_terrain`, `ortho_inspect`, `ortho_texture`) inside `max_read_mb`; ECW / MrSID read 0 bytes and get a
  conversion code (`ORTHOPHOTO_CONVERSION_REQUIRED` / `DEM_CONVERSION_REQUIRED`);
- DEM values at the collars are sampled before any terrain grid (`collar_elevations`, one row per hole);
- *Generate* reads only the coarse overview (shaded relief + elevation colours); detail and orthophoto load
  when an area is selected (`terrain.initial_detail`);
- the terrain report adds `dem_candidates` (ordered checks, first failed check, decision), `budgets`,
  `collar_elevations` and `statuses`. A rejected DEM stays in the DEM category (`REJECTED`), never
  `NOT_FOUND`.
1. Inventory: rasters + sidecars (`.prj .tfw .aux.xml .ovr …`); ECW/MrSID are reported
   `DRIVER_UNAVAILABLE` (not in the open GDAL build) with a request for a GeoTIFF/COG export.
2. Inspection (metadata + small samples - v5.1: at the collar cells first, then centre and quadrants): content class (rgb, multispectral, elevation,
   spectral index, thematic, grayscale). The role comes from content + name/folder; a FeOx/index/
   magnetics raster is never elevation, an RGB image never a DEM, an unnamed elevation raster is
   `ELEVATION_UNCONFIRMED` until a role override.
3. Alignment: the collar CRS must be stated or confirmed; rasters are reprojected to it
   (`REPROJECTED`) or rejected (`RASTER_CRS_MISSING`, `NO_OVERLAP`). An unknown collar CRS gives
   a hint only (`COLLAR_CRS_UNKNOWN`).
4. Vertical check: DEM values at collars with measured elevations. Only
   `CONSISTENT_WITH_MEASURED_COLLARS` (or a stated compatible vertical datum) allows DEM-derived
   collar elevations; a constant offset or inconsistency is reported and nothing is filled.
5. Patches: one per collar cluster (default 3 km), AOI = collars + margin, grid ≤ 320 cells a side;
   windowed decimated reads (overview level chosen from the cell size), a byte budget that stops
   before an oversized window (striped rasters count full rows) and asks for overviews/COG.
5a. v4.6: rasters from the central DEM repository join the inventory (name match first, footprint
   fallback only with collars inside in a confirmed CRS; different matching projects → user
   choice). Name claims are checked against metadata; the layout (tiled / overviews) is reported
   with a COG hint for large striped files. Area cell = `target_cell_m` (never finer than the DEM);
   a coarse overview patch (`overview_cell_m`) covers the project.
6. Output: elevation grid, RGB texture or hillshade, coverage; DEM + ortho → textured terrain;
   DEM only → shaded relief; ortho only → flat, labelled preview; neither → drillholes only.

The page renders terrain with Plotly `mesh3d` and per-vertex colours in a local origin
(true coordinates on the axis ticks). Texture detail is therefore limited to the grid
(≤ 320 × 320 vertices per patch); this was preferred to adding Three.js/vtk.js, which would need a
second rendering stack for the same view.

## Session lifecycle
1. First request → random session (OAuth mode: only after sign-in starts).
2. Sign-in → session ID rotated, user + token stored in the session object.
3. Generate → background job (`{"async": true}` → 202; per-session lock, global limit, time
   limit). Progress via `GET /api/progress` (stage, phase, model version, job state); the final
   answer via `GET /api/job` (kept 15 min, then dropped).
4. The drillhole model replaces the previous model as soon as it exists (phase `drillholes`);
   terrain then updates it (phase `complete`). Failure before the drillhole model → previous model
   kept; the response explains why (diagnostic report, Discovery of what was reached, schema
   mapping when confirmation is needed).
5. Refresh → the same request re-read from Drive (`source_unchanged` reported).
6. Clear / sign-out / 120 min idle (user activity only) / 8 h after the last sign-in / eviction / restart → session data dropped; tokens revoked (v4.7). The same account signing in again keeps its session; another account never does.
7. Memory (v4.8, `ngm3d/memory.py`): every job is admitted by its estimated need against the
   container's memory budget (cgroup working set; 350 / 380 / 420 MB on 512 MB, scaled on larger
   instances) - refused → `503 MEMORY_BUDGET`, session and model unchanged. A watch thread samples
   the container every 2 s (log `memory state=`), and a job is stopped at its next step when the hard
   limit is reached. A process restart (new boot ID) loses every session: RAM only, by design.
   v5.0 area loads: selecting another area reads that area's terrain only. The drillhole model is
   unchanged (same collars, CRS and DEM elevations; every collar was sampled by the first terrain run),
   so the job unpacks the collar table alone and reuses the loaded model (`engine.area_reuse`,
   `_with_terrain`; summary, checklist and report sections 1 and 7 refreshed) and is admitted with
   `memory.terrain_area_job_mb` instead of a full rebuild estimate. If the area's rasters give DEM values at
   collars that the model does not yet have, the model is rebuilt, admitted like any rebuild; if that is
   refused, the model keeps its elevations and the terrain report says so. A failed area load leaves the
   loaded model and its terrain unchanged.

## Statuses
`MODEL_READY` (placeable readings and valid values exist) · `NEEDS_MAPPING` (blocking schema
items) · `NO_MODEL` (nothing placeable, nothing to confirm) · `FAILED` (link, access, Drive or
internal error). The HTTP status follows the error code (400, 401, 403, 409, 422, 429, 500, 502, 503).
Run status (v5.2) `COMPLETE_SUCCESS` (drillholes, pXRF, DEM terrain and orthophoto texture) / `PARTIAL_SUCCESS`
(unreadable Drive items, tables not processed, tables beyond the memory limits, terrain or orthophoto
unavailable - `summary.run_label` names what is missing) / `FAILED`.

## Deployment
Container (`Dockerfile`) on Render (`render.yaml`) or Google Cloud Run, one instance — see [hosting.md](hosting.md).
