# NGM | Geological 3D Dashboard

One dashboard + one authorised **master project** Google Drive link + **one click** → a live
interactive 3D model of the project's own terrain (DEM + RGB orthophoto), drillholes and pXRF
measurements — with **zero persistent geological data storage**.

A geologist signs in with Google, pastes the master project folder link — or the project's
geological data acquisition folder — and presses **Generate 3D Model** once. The service lists the
project tree live (read-only, metadata first), discovers collar, survey and pXRF files and the
project's DEM / orthophoto (project folder and the central DEM repository) on its own, asks at most
one question at the start (the collar EPSG code, when the source does not state it — pre-filled from
the DEM footprint as evidence), and continues by itself in bounded batches until the model is
complete. QA/QC, trajectories and terrain run in memory; the model is shown progressively in the same
standard template for every project. Google Maps is optional and off (`docs/google_maps_setup.md`).
Nothing is archived, versioned, cached or committed: Google Drive stays the single source of truth;
this repository holds source code only.

## Guarantees / Баталгаа
- **One click, bounded (v5.0).** One *Generate* runs the whole job: tables → model → terrain →
  orthophoto. When a stage reaches its time budget, the server keeps what was read, frees the
  memory and continues with exactly the files still waiting (never one twice); a confirmed collar
  CRS is applied by the same job. Every continuation is bounded (batch count, terrain retries, an
  overall run time, and "no progress" stops it); the reason is shown with the remaining work, and
  *Continue* / *Retry terrain* stay under *Advanced options*. / Нэг товшилтоор бүх ажлыг дуусгана;
  давталт хязгаартай, шалтгааныг харуулна.
- **The project's own terrain (v5.0).** The DEM is chosen from verified metadata (CRS, bounds,
  collars inside, resolution, vertical check, layout) and the reasons are listed; an optimised copy
  (`…_COG.tif`, tiled + overviews) is preferred to its original; the orthophoto must be a real RGB
  image (FeOx, geological or classified maps never are); an unsupported ECW is reported with the
  GeoTIFF/COG it needs and the DEM is used without an image — no image is ever invented. Collars
  without an elevation get `DEM_DERIVED` values (marked as estimates, never survey-grade).
- **Google Maps is optional and off (v5.0).** No key, billing or Google service is needed. With
  `NGM_GOOGLE_MAPS_ENABLED=1` and a key, the v4.9 map can be shown beside the model: loaded by the
  browser only after consent, never given hole names or pXRF values, never stored or used for terrain.
- **Nothing stored.** Data lives in the user's server session (memory) and browser tab only, and
  is removed on *Clear Session*, sign-out, replacement or 120 min inactivity. No files, database,
  cache, backups or commits. / Өгөгдөл хаана ч хадгалагдахгүй.
- **Read-only Drive access** with the user's own Google account (or an approved read-only
  service account behind IAP). A link alone grants no access; folders are never made public.
- **Never guesses.** Unknown columns, units, XY order or dip convention → schema-mapping dialog;
  LOD is never 0; holes without survey are `STRAIGHT_ASSUMED`. A missing collar elevation is
  taken from a DEM only when the CRS is confirmed, the collar is inside valid DEM coverage and the
  DEM agrees with the measured collars (marked `DEM_DERIVED`); measured elevations are never
  replaced. No terrain is drawn without a real DEM — never synthetic relief.
- **Partial success, never a silent gap.** A subfolder, shortcut or file Google does not let the
  run read is skipped and listed in *Discovery & Processing → Google Drive access diagnostics* with
  the actual HTTP status, Google reason, operation, retries and a resolution; rate limits are
  retried with backoff and are never reported as "access denied". / Нэг дэд фолдер уншигдахгүй
  байсан ч бусдыг уншина; шалтгааныг Google-ийн бодит алдаагаар харуулна.
- **Drillholes first, terrain second (v4.2).** The drillhole + pXRF model is shown as soon as it
  exists; DEM / orthophoto are added afterwards and a terrain failure never removes the model.
  Tables are read within reported memory limits (a table beyond them is listed, never truncated);
  a failed run shows a *Diagnostic report* (stage, error type, diagnostic ID) and what it reached.
  / Цооног эхэлж харагдана; газрын гадарга дараа нь нэмэгдэнэ.
- **Drillholes first, terrain by area (v4.4).** One link to a master, acquisition or drilling
  folder: the drilling folder is found from folder names and read first, the 3D model appears,
  then terrain is searched and loaded for the selected area (*Load terrain* / *Retry terrain*,
  without re-reading drillhole files). Every stage has its own time budget and reports what it
  did not finish. / Өрөмдлөгийн фолдерыг эхэлж уншиж 3D загварыг харуулаад, газрын гадаргыг
  сонгосон талбайгаар дараа нь ачаална.
- **Measured field data by default (v4.5).** The model is built from actual field acquisition of
  the latest field year; planned holes, earlier years, historical compilations, processing / QA-QC
  products and files marked for deletion are listed with their reason and can be selected
  separately — never mixed in silently. Stage B can be resumed with *Continue processing* (files
  already read are not read again). Raster support on the server is checked at start-up
  (`/healthz`) and terrain is never reported "not found" when it could not be searched or read.
- **Memory budget (v4.8).** The server measures its container's memory (not only Python) and
  starts an import, file, Continue or terrain step only when its estimated need fits a budget below
  the 512 MB instance limit (350 / 380 / 420 MB); otherwise it answers *memory budget* and keeps the
  model, instead of being restarted. Tables are compact; a striped DEM without overviews is read
  row-sampled. `/healthz` and the page header show the memory state and the server boot ID.
- **Session stability (v4.7).** Sessions last 120 min idle / 8 h, Google tokens are renewed
  automatically, and signing in again with the same account keeps the model (another account
  never gets it). A server restart still loses the model — memory only, by design — and the page
  says so. The collar CRS can be confirmed early, while pXRF is still being read.
- **Central DEM repository (v4.6).** The server can also search shared DEM folders
  (`NGM_DEM_REPOSITORY_URLS`, a deployment setting) for the project's DEM by name or, failing that,
  by footprint; ambiguous matches wait for the user's choice. A collar CRS is never taken from a
  DEM by name: suggestions are shown and the user confirms one. Large DEMs are read in windows and
  overviews only (a COG conversion is requested when a file cannot be read in parts), and the
  per-hole completeness report shows measured depth coverage without calling a spacing change
  missing data.
  / Бодит хээрийн хамгийн сүүлийн оны өгөгдлийг үндсэн загварт ашиглана; төлөвлөсөн, түүхэн,
  боловсруулсан, устгах гэж тэмдэглэсэн файлыг тусад нь жагсаана.
- **Google Drive connection test (v4.3).** *Test Google Drive connection* runs six minimal,
  independent requests for the link and names the one that fails (HTTP status, Google reason,
  request ID). Folders are listed one per request with explicit fallbacks and a circuit breaker;
  a Google server error is reported as such, never as an empty folder. / *Google Drive холболт
  шалгах* товч аль хүсэлт унаж байгааг харуулна.
- **No hole is dropped silently.** Every discovered hole is listed in the *Data Completeness*
  tab with what was found for it and why it is (not) drawn in absolute 3D.
- **pXRF ≠ assay.** Results are labelled as field screening, not laboratory assays or resources.
- **Real data only in the cloud**: real-data modes refuse to run on a local computer.

## How it works
```
Master link ─▶ validate ─▶ verify access ─▶ list the project tree (batched, paginated, shortcuts,
  drilling/drone/raw-data folders first, other acquisition folders only for relevant files,
  budget/admin folders and photos skipped; per-item Drive errors recorded, not fatal) ─▶ read tables (XLSX/XLS/CSV/Google Sheets/ZIP)
  ─▶ select sources (actual field data of the latest year; planned / historical / processing /
  marked-for-deletion listed, not read; equivalent exports once; validated integrated tables)
  ─▶ normalise (collar, survey, pXRF, units, LOD, QC, duplicates) ─▶ CRS (stated or confirmed by
  the user, never guessed; DEM header footprints offered as evidence at the start) ─▶ QA/QC + XYZ
  ─▶ drillhole audit ─▶ model (template NGM-3D-v1) ─▶ terrain: DEM + RGB orthophoto, windowed
  range reads of GeoTIFF/COG (~20 m overview, 2–5 m for the selected area, native at the collars)
  ─▶ this user's session ─▶ browser: one geological 3D scene (terrain + drillholes + pXRF)
  [automatic continuation: unread files → next batch; confirmed CRS → applied; terrain → retried once]
```
(`NGM_RASTER_TERRAIN=0` restores the v4.9 raster-free mode; `NGM_AUTO_CONTINUE=0` stops after each
batch.)
Layout: top bar (URL + Generate, sign-in), actions (Load New Link · Refresh Current Data · Clear
Session), left filters (area, drillhole, element, instrument, method, depth, concentration,
linear/log, anomaly threshold, QA/QC status, absolute/relative mode, show all discovered holes,
terrain: realistic / transparent / drillholes only / cutaway / top view, ortho, hillshade, opacity,
resolution, vertical exaggeration 1/2/3/5×), 3D viewport, bottom tabs (Statistics, Depth Profile,
QA/QC Report, Source Data Summary, Correlation, Plan View, Discovery & Processing, Data
Completeness). Mongolian and English UI.

## Quick start (local, synthetic demo data only)
```bash
python -m venv .venv                                    # Linux/macOS: use .venv/bin/python below
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m pip install --no-deps -e .
.venv/Scripts/python -m ngm3d.cli demo                  # http://127.0.0.1:8050 — two synthetic demo projects
```

## Deploy
Render (Blueprint `render.yaml`: one Docker instance, no disk, secrets entered in the Render
dashboard) or Google Cloud Run: see [docs/hosting.md](docs/hosting.md) and
[docs/google_auth_setup.md](docs/google_auth_setup.md). OAuth redirect URI:
`https://<service URL>/auth/callback`. Paid plans need the owner's approval.

## Commands
```bash
python -m ngm3d.cli serve            # NGM_AUTH_MODE=oauth|service_account (cloud only) | demo
python -m ngm3d.cli demo             # synthetic data, any computer
python -m ngm3d.cli check-source --source-url <DRIVE_URL>       # cloud only, read-only check
python -m ngm3d.cli process --source-url <DRIVE_URL> [--holes "ABDH26*"]   # cloud only, prints counts only
python -m ngm3d.cli scan-secrets     # fail on credentials in the repository
python -m ngm3d.cli check-repo       # fail on data files (spreadsheets, CSV, models, images) in the repository
```

## Tests
```bash
python -m pytest -q
```
Unit, acceptance (A initial dataset, B different dataset same template, C refresh reads current
data), drillhole audit and terrain (synthetic test rasters generated in memory: DEM + ortho,
vertical offset, ortho only, FeOx/index/magnetics never elevation, reprojection, unknown CRS,
no overlap, ECW, read budget, striped rasters, overrides, mosaics), master-tree listing, Google
Drive error classification (rate limit vs permission vs OAuth scope vs shared drive vs unknown 403),
retries/backoff/Retry-After, listing-mode fallback, shortcuts and resource keys, partial success
through the real connector over a fake Drive service, scan scope, v4.5 source selection (actual vs planned / earlier year / historical / processing / marked for deletion, pXRF false positives, collar priority, integrated vs original pXRF files, Continue processing without re-reading, Stage B breakdown), raster runtime (import-error diagnosis, GeoTIFF/COG smoke test, terrain outcomes, terrain memory budget; the CI `docker` job runs the smoke test inside the Render image at 512 MB), service (sessions, isolation, clear, expiry, CSRF, headers, OAuth and IAP with mocked
Google), security and no-persistence tests run on **synthetic** in-memory fixtures.
`tests/test_real_drive.py` reads real Drive folders and runs only in the cloud with credentials
(workflow *Real-data integration test*); otherwise it is skipped, never reported as passed.

## Repository layout
```
src/ngm3d/            engine.py, connectors/, discovery/, parsers/, normalization/, validation/,
                      terrain/ (classify, Drive ranged raster I/O, build), trajectory/,
                      visualization/, dashboard/ (server, sessions, auth, static page)
config/               aliases (EN/MN), instrument profiles, QA/QC rules, visualization, system
tests/                synthetic fixtures + tests;  test_real_drive.py (cloud only)
docs/                 architecture, data model, operations, hosting, Google auth, security, report
Dockerfile            container for Render / Cloud Run (code only)
render.yaml           Render Blueprint (no secrets, no disk)
.github/workflows/    ci.yml, real_data_test.yml, deploy_cloud_run.yml (approval-gated)
```

## Documentation
[Architecture](docs/architecture.md) · [Data model](docs/data_model.md) ·
[Operations / user guide](docs/operations.md) · [Hosting](docs/hosting.md) ·
[Google Drive access](docs/google_auth_setup.md) · [Security](docs/security.md) ·
[Implementation report](docs/implementation_report.md)
