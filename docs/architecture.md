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

## Modules (`src/ngm3d/`)

| Module | Role |
|---|---|
| `connectors/` | `GoogleDriveConnector` (read-only; OAuth user token or service account), `InMemoryConnector` (tests/demo); URL parsing; recursive listing, Google Sheets export, ZIP members |
| `discovery/` | Files → tables (XLSX, XLS, CSV, Google Sheets, ZIP); header detection; table-kind classification (collar, survey, pXRF, assay, geology, geotech) |
| `parsers/` | Values, units, LOD tokens, sample-ID → hole/depth, instrument adapters (Vanta, Bruker, generic) |
| `normalization/` | Collars (XY checks), surveys, pXRF readings and values, intervals, areas, CRS, session mapping (`overrides.py`) |
| `validation/` | QA/QC (depth, hole, QC samples, duplicates vs repeats, units, LOD), completeness, drillhole inclusion audit (`audit.py`), Markdown report |
| `terrain/` | `classify.py` (raster/sidecar/vector/point-cloud recognition, name/folder roles, derived products such as FeOx/indices/magnetics, which folders the master listing enters); `drive_io.py` (GDAL reads through a read-only rasterio opener over ranged Drive requests: LRU chunk cache, read-ahead, byte budget, deadline, cancellation; nothing written); `build.py` (content classification, CRS alignment, collar sampling, vertical check, patches around collar clusters, windowed decimated reads using overviews, virtual mosaic, hillshade, DEM-derived collar elevations) |
| `trajectory/` | Minimum curvature from surveys; `STRAIGHT_ASSUMED` from collar azimuth/dip; relative mode without elevation; optional confirmed DTM |
| `visualization/` | Statistics, columnar payload, model config (P95 anomaly thresholds) |
| `engine.py` | Orchestration, schema report, mapping sanitising, `ModelResult` |
| `dashboard/` | `server.py` (HTTP API, headers, CSRF, jobs), `sessions.py`, `auth.py` (OAuth/IAP), `demo.py`, `static/` (page, i18n MN/EN, app, styles) |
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
3. Generate → job (per-session lock, global limit). Progress via `GET /api/progress`.
4. Success → previous model dropped, new model stored. Failure → previous model kept; the
   response explains why (and offers the schema mapping when confirmation is needed).
5. Refresh → the same request re-read from Drive (`source_unchanged` reported).
6. Clear / sign-out / 30 min idle / 8 h / eviction / restart → session data dropped.

## Statuses
`MODEL_READY` (placeable readings and valid values exist) · `NEEDS_MAPPING` (blocking schema
items) · `NO_MODEL` (nothing placeable, nothing to confirm) · `FAILED` (link, access, Drive or
internal error). The HTTP status follows the error code (400, 401, 403, 409, 422, 429, 502, 503).

## Deployment
Container (`Dockerfile`) on Render (`render.yaml`) or Google Cloud Run, one instance — see [hosting.md](hosting.md).
