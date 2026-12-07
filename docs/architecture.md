# Architecture

```
Browser (one page, template NGM-3D-v1)
   │  paste Drive folder link → POST /api/process        ← session cookie, CSRF header
   ▼
Dashboard service (dashboard/server.py, one process, in-memory SessionStore)
   │  sign-in: Google OAuth (user's own read-only token)  |  or service account behind IAP
   ▼
engine.process(connector, request)            ── everything in memory ──
   validate_url → verify_access → discover_files → read_tables → normalise → qaqc_xyz → build_model
   ▼
ModelResult (payload gzip, model_config, QA/QC report, manifest, schema items, report)
   │  stored in THIS session only; replaces the previous model only if MODEL_READY
   ▼
GET /api/model | model_config | qaqc | manifest | schema | report   (no-store)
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
| `validation/` | QA/QC (depth, hole, QC samples, duplicates vs repeats, units, LOD), completeness, Markdown report |
| `trajectory/` | Minimum curvature from surveys; `STRAIGHT_ASSUMED` from collar azimuth/dip; relative mode without elevation; optional confirmed DTM |
| `visualization/` | Statistics, columnar payload, model config (P95 anomaly thresholds) |
| `engine.py` | Orchestration, schema report, mapping sanitising, `ModelResult` |
| `dashboard/` | `server.py` (HTTP API, headers, CSRF, jobs), `sessions.py`, `auth.py` (OAuth/IAP), `demo.py`, `static/` (page, i18n MN/EN, app, styles) |
| `cloud_guard.py` | Approved-cloud detection; refuses real data locally |
| `cli.py` | `serve`, `demo`, `check-source`, `process` (counts only), `scan-secrets`, `check-repo` |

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
