# Architecture

```
Browser (one page, template NGM-3D-v1)
   │  paste Drive folder link → POST /api/process        ← session cookie, CSRF header
   ▼
Dashboard service (dashboard/server.py, one process, in-memory SessionStore)
   │  sign-in: Google OAuth (user's own read-only token)  |  or service account behind IAP
   ▼
engine.process(connector, request)            ── everything in memory ──
   validate_url → verify_access → discover_files → read_tables → normalise → terrain → qaqc_xyz → build_model
   ▼
ModelResult (payload gzip, model_config, QA/QC report, manifest, schema items, report,
             audit, discovery steps, terrain report, terrain patches gzip)
   │  stored in THIS session only; replaces the previous model only if MODEL_READY
   ▼
GET /api/model | model_config | qaqc | manifest | schema | report | audit | discovery
    | terrain | terrain_report   (no-store)          POST /api/cancel stops a running job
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
| `connectors/` | `GoogleDriveConnector` (read-only; OAuth user token or service account), `InMemoryConnector` (tests/demo); URL parsing; recursive listing, Google Sheets export, ZIP members; `drive_errors.py` (classification of Drive errors by HTTP status **and** Google reason, resolutions) |
| `discovery/` | Files → tables (XLSX, XLS, CSV, Google Sheets, ZIP); `tables.py` streams one sheet at a time (`iter_grids`: worksheet rows without padded cells, CSV as a text stream, lazy ZIP members, `TableLimits` cell / size / memory budgets reported, never truncated); header detection; per-sheet isolation; table-kind classification (collar, survey, pXRF, assay, geology, geotech); `scope.py` (scan priority tiers) |
| `parsers/` | Values, units, LOD tokens, sample-ID → hole/depth, instrument adapters (Vanta, Bruker, generic) |
| `normalization/` | Collars (XY checks), surveys, pXRF readings and values, intervals, areas, CRS, session mapping (`overrides.py`) |
| `validation/` | QA/QC (depth, hole, QC samples, duplicates vs repeats, units, LOD), completeness, drillhole inclusion audit (`audit.py`), Markdown report |
| `terrain/` | `classify.py` (raster/sidecar/vector/point-cloud recognition, name/folder roles, derived products such as FeOx/indices/magnetics, which folders the master listing enters); `drive_io.py` (GDAL reads through a read-only rasterio opener over ranged Drive requests: LRU chunk cache, read-ahead, byte budget, deadline, cancellation; nothing written); `build.py` (content classification, CRS alignment, collar sampling, vertical check, patches around collar clusters, windowed decimated reads using overviews, virtual mosaic, hillshade, DEM-derived collar elevations) |
| `trajectory/` | Minimum curvature from surveys; `STRAIGHT_ASSUMED` from collar azimuth/dip; relative mode without elevation; optional confirmed DTM |
| `visualization/` | Statistics, columnar payload, model config (P95 anomaly thresholds) |
| `engine.py` | Orchestration in progressive phases (`process(..., on_model=)`: tables → drillhole model → terrain → updated model), per-table isolation (`_per_table`), run diagnostics (diagnostic ID, stage, last completed stage, exception type, code location for the log, memory, timing; `_failed_discovery` keeps what a failed run reached), schema report, mapping sanitising, `ModelResult` |
| `dashboard/` | `server.py` (HTTP API, headers, CSRF, `Job`: synchronous or background with polling, cancellation, time limit, result expiry; JSON 500 with a diagnostic ID for any unexpected error), `sessions.py`, `auth.py` (OAuth/IAP), `demo.py`, `static/` (page, i18n MN/EN, app, styles) |
| `cloud_guard.py` | Approved-cloud detection; refuses real data locally |
| `cli.py` | `serve`, `demo`, `check-source`, `process` (counts only), `scan-secrets`, `check-repo` |

## Master project discovery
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
  `retries` per request, `retry_budget_s` per request and `run_retry_budget_s` per run; requests
  are paced (`min_request_interval_ms`), slower for the rest of the run after a rate limit.
- *Listing modes*: shared-drive folders are listed with `corpora=allDrives` first, then the
  default corpus, then `corpora=drive&driveId=…` (which can require shared-drive membership that a
  folder-level Viewer does not have); the first mode that works for the root is kept. Every request
  sets `supportsAllDrives` and `includeItemsFromAllDrives`; every page is read (`pageToken`);
  `incompleteSearch` is reported.
- *Shortcuts* are resolved after the real tree: the target's own metadata is read (access check,
  real type), a target already listed at its real place or an ancestor (loop) is not read again,
  the shortcut's ID is never listed, broken/inaccessible shortcuts are recorded.
- *Resource keys* (link `resourcekey`, `resourceKey`, `targetResourceKey`) are sent in the
  `X-Goog-Drive-Resource-Keys` header where Google requires them.
- *Partial success*: a sibling batch that fails with a permission-type error is re-listed one
  folder at a time to isolate the folder at fault; a rate-limited batch is retried once after the
  other folders; a folder, shortcut, file download or raster range that still fails is recorded
  with operation, HTTP status, Google reason and message, listing modes tried, retries, final status,
  whether it is in a priority folder ("essential") and a resolution — and skipped. Only the linked
  folder itself or an error that affects every request (`AUTH_EXPIRED`, `NOT_SIGNED_IN`,
  `OAUTH_SCOPE`, `DRIVE_API_DISABLED`, `DOMAIN_POLICY`) stops the run. Run status: `SUCCESS`,
  `PARTIAL_SUCCESS` (model built, some items unreadable) or `FAILED` (with the same diagnostics).
- File metadata fetched during a run is cached in the connector object for that run only.

## Terrain
Only real rasters found in the project are used; nothing is invented.
1. Inventory: rasters + sidecars (`.prj .tfw .aux.xml .ovr …`); ECW/MrSID are reported
   `DRIVER_UNAVAILABLE` (not in the open GDAL build) with a request for a GeoTIFF/COG export.
2. Inspection (metadata + a small central sample): content class (rgb, multispectral, elevation,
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
6. Clear / sign-out / 30 min idle / 8 h / eviction / restart → session data dropped.

## Statuses
`MODEL_READY` (placeable readings and valid values exist) · `NEEDS_MAPPING` (blocking schema
items) · `NO_MODEL` (nothing placeable, nothing to confirm) · `FAILED` (link, access, Drive or
internal error). The HTTP status follows the error code (400, 401, 403, 409, 422, 429, 500, 502, 503).
Run status `SUCCESS` / `PARTIAL_SUCCESS` (unreadable Drive items, tables not processed, tables
beyond the memory limits, terrain stopped) / `FAILED`.

## Deployment
Container (`Dockerfile`) on Render (`render.yaml`) or Google Cloud Run, one instance — see [hosting.md](hosting.md).
