# Hosting

The dashboard is a Python web service (stdlib HTTP server + Plotly in the browser). It must read
Google Drive **server-side** with secrets, process data **in memory**, keep every user's data in
that user's **session only**, and store **nothing**. This page records the hosting evaluation,
the selected platform and the exact deployment steps.

## Requirements → what the host must offer

| Requirement | Why |
|---|---|
| Runs a Python server process (container) | Drive API calls, parsing, QA/QC and trajectory maths run on the server |
| Secret storage outside the repository | OAuth client secret / service-account key |
| HTTPS URL | OAuth redirect, secure session cookie |
| No persistent disk, database or bucket needed | Drive is the single source of truth; zero persistent geological data |
| Memory for one dataset per session (≈ 0.2–1 GB peak for large workbooks) | Processing is in memory |
| Platform access control (optional) | Service-account mode must sit behind it (IAP) |
| Cost control / owner approval | Paid services are not activated without approval |

## Evaluation

| Option | Fit | Notes |
|---|---|---|
| **Render (web service)** | **Selected by the owner** — Blueprint `render.yaml` | Docker web service with an HTTPS `*.onrender.com` URL, secrets entered in the Render dashboard, no disk unless one is added (none is). Free plan: 512 MB, sleeps after ~15 min idle (in-memory sessions end with it) — enough for trials and small/medium workbooks. **Standard** (2 GB) for large workbooks is paid → owner approval. OAuth mode only (Render has no IAP for service-account mode). See [Render](#render). |
| Google Cloud Run | Viable alternative | Container service with an HTTPS URL, Secret Manager, scale-to-zero, in-memory container filesystem. Same Google account system as Drive and Identity-Aware Proxy (needed for service-account mode). Needs a billing account → owner approval; `--max-instances 1` caps the cost. |
| Azure Container Apps / App Service | Viable alternative | Equivalent capabilities; sensible if the company standardises on Microsoft. More setup; Google sign-in still handled by the app. |
| Hugging Face Spaces (Docker) | Not recommended | Easy to run, but public Spaces expose the app, and data would be processed by a third party outside the company's Google/Microsoft agreements. |
| GitHub Pages | Unsuitable | Static files only: cannot hold secrets or call the Drive API server-side; anything published is public. |
| GitHub Actions | Unsuitable as a host | Batch jobs, not a server. Used only for CI and the counts-only real-data test. |
| GitHub Codespaces | Development only | Private port forwarding for one developer; stops when idle. `NGM_ACCESS_GATE=codespaces` exists for development, not for users. |

## Render

`render.yaml` (Blueprint) defines one Docker web service built from `Dockerfile`:

| Setting | Value | Reason |
|---|---|---|
| `runtime` / `dockerfilePath` | `docker` / `./Dockerfile` | Image holds code + config only (`.dockerignore` excludes tests, docs, data, credentials) |
| `numInstances` | `1` | Sessions live in this instance's memory; a second instance would not see them. Do not scale out. |
| `healthCheckPath` | `/healthz` | Render routes traffic only after the app answers |
| `plan` | `free` | Change to `standard` only with the owner's approval (paid) |
| disk / database | none | Zero persistent data; never attach a Render Disk |
| `region` | `singapore` | Closest Render region |
| `autoDeploy` | `true` | Every push to `main` redeploys (tests run in GitHub CI) |

Environment (keys with `sync: false` are prompted for when the Blueprint is created; their values
exist only in Render, never in the repository):

| Variable | Value | Kind |
|---|---|---|
| `NGM_AUTH_MODE` | `oauth` (set by the Blueprint) | config |
| `GOOGLE_OAUTH_CLIENT_ID` | `client_id` from the downloaded client JSON | config |
| `GOOGLE_OAUTH_CLIENT_SECRET` | `client_secret` from the downloaded client JSON | **secret** |
| `NGM_ALLOWED_DOMAINS` | company e-mail domain(s), comma separated | config |
| `NGM_ALLOWED_EMAILS` | optional individual accounts, comma separated (may be left empty if domains are set) | config |
| `NGM_PUBLIC_URL` | **not needed** — Render's `RENDER_EXTERNAL_URL` is used; set only for a custom domain | config |
| `NGM_DRIVE_ACCESS` | v5.4 optional — `service_account`: signed-in users on the allowlist read Drive through the read-only service account (they need no Drive access of their own; sign-in asks for the e-mail only). Default `user` (each user's own access). See [google_auth_setup.md](google_auth_setup.md#shared-reader-v54) | config |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | with `NGM_DRIVE_ACCESS=service_account`: the service account key (JSON) | **secret** |
| `NGM_DEFAULT_SOURCE_URL` | v5.3 optional — a Google Drive folder link opened right after sign-in without typing it (signed-in users only) | config |
| `NGM_DEM_REPOSITORY_URLS` | **v5.0: needed for terrain** — the central DEM repository folder link(s), comma separated (read-only). `/healthz → dem_repositories_configured` shows how many are set | config |
| `NGM_PROJECT_ALIASES` | optional: other spellings of project names, `A = A2 \| A3; B = B2` (discovery hints only; coverage is still verified) | config |
| `NGM_GOOGLE_MAPS_API_KEY` + `NGM_GOOGLE_MAPS_ENABLED=1` | optional (v4.9 map, **off by default since v5.0** — never required): Google Maps **browser** key restricted to this site — see [google_maps_setup.md](google_maps_setup.md). The key alone does not show the map | browser key (restricted) |
| `NGM_GOOGLE_MAPS_MAP_ID`, `NGM_GOOGLE_MAPS_VERSION` | optional (Map ID; API channel, default `weekly`) | config |
| `NGM_RASTER_TERRAIN`, `NGM_AUTO_CONTINUE` | optional switches: `0` = the v4.9 raster-free mode / one batch per Generate. Not set = the v5.0 one-click workflow (`NGM_LEGACY_RASTER_TERRAIN` is still read as the old name) | config |

Render sets `RENDER=true` (the approved-cloud marker) and `RENDER_EXTERNAL_URL` itself.

**Steps**
1. Google Cloud (same project as the OAuth client): enable *Google Drive API*; configure the
   consent screen and client as in [google_auth_setup.md](google_auth_setup.md).
2. Render → **New → Blueprint** → connect the GitHub repository → Render reads `render.yaml`.
   Enter the prompted values (paste the client ID/secret from the JSON file; do not upload the
   file anywhere) → **Apply**. The service name decides the URL:
   `https://ngm-3d-dashboard.onrender.com` (Render appends a suffix if the name is taken — use the
   URL shown at the top of the service page).
3. Google Cloud → the OAuth client → **Authorized redirect URIs** → add exactly
   `https://<service URL>/auth/callback` (https, no trailing slash) → Save. Changes can take a few
   minutes to apply.
4. Verify:
   ```bash
   curl -fsS https://<service URL>/healthz      # {"ok": true, "template": "NGM-3D-v1"}
   ```
   `server.commit` is the short hash of the deployed commit (from Render's `RENDER_GIT_COMMIT`): compare
   it with `git log -1 --format=%h` to confirm that a push was deployed.
   Open the URL, **Sign in with Google** (allowed account), paste a Drive folder link that account
   can open, press **Generate 3D Model**.
5. Delete the downloaded client JSON from the local computer (or keep it only in a password
   manager). To rotate the secret: Google Cloud → client → *Add secret*, update the Render
   variable, then disable the old secret.

A misconfiguration stops the service at start-up with a clear message in the Render log (for
example a missing allowlist).

### Terrain (DEM / orthophoto) on Render
- GDAL comes with the `rasterio` wheel in the image (no system packages). That GDAL build reads
  GeoTIFF/COG, IMG (HFA), ASCII grids and most open formats; it does **not** include the
  proprietary ECW and MrSID decoders. v5.2: an ECW is listed as `ECW_DECODER_UNAVAILABLE` (or
  `ECW_LICENCE_REQUIRED`) and never opened; `/healthz` → `terrain.ecw` shows the decoder state. The fix is a
  one-time COG copy made in an authorised cloud environment and placed next to the ECW with the folder
  owner's approval - it is then used automatically (`SUPERSEDED_BY_COG`). Native decoding needs the
  licensed Hexagon SDK in a private image. Both paths: `docs/ecw_conversion.md`. Do not convert on Render.
- Rasters are read with ranged Drive requests, only the window around the drillholes and at the
  overview level matching the grid cell. v5.1: the reads are charged to separate pools (`terrain.budgets`:
  DEM inspection 48 MB, collar sampling 40 MB, DEM terrain 160 MB, orthophoto inspection 24 MB, orthophoto
  texture 78 MB), so no raster can use up the DEM's reads. Per run: `terrain.max_read_mb` (350 MB transferred),
  `terrain.max_seconds` (240 s), `cache_mb` (48 MB in memory), GDAL block cache 64 MB.
- Measured locally on synthetic stress rasters (a tiled 7000 × 7000 float32 DSM and a
  14 000 × 14 000 RGB orthophoto, no overviews): 24.5 MB read, < 1 s, about +100 MB peak memory
  above the idle process. That fits the free plan's 512 MB together with a medium workbook; Render
  reports `peak_rss_mb` for each real run in the *Discovery & Processing* tab.
- A large **untiled** (striped) GeoTIFF without overviews must be read in full-width strips; when
  the window would exceed the budget the raster is reported `WINDOW_TOO_LARGE` before it is read.
  Fix: a COG (tiled, with overviews) — not a bigger plan.
- Free instances sleep after ~15 min idle; the first request after that takes ~1 min.

## Cloud Run settings (why each one)

| Setting | Value | Reason |
|---|---|---|
| `--max-instances` | `1` | Sessions live in the memory of one instance; also caps cost. |
| `--min-instances` | `0` | Scale to zero when unused; sessions are dropped with the instance (no persistence by design). |
| `--memory` / `--cpu` | `2Gi` / `1` | Headroom for large workbooks processed in memory. |
| `--timeout` | `900` | Large folders are processed within one request. |
| `--concurrency` | `40` | Progress polling and several users at once; processing jobs are limited separately (`NGM_MAX_CONCURRENT_JOBS`, default 2). |
| `--allow-unauthenticated` | OAuth mode | Cloud Run lets requests reach the app, which itself requires Google sign-in + allowlist before any API use. For service-account mode use IAP instead (see `google_auth_setup.md`). |
| Volumes, Cloud SQL, buckets | none | Nothing is stored. |
| Secrets | Secret Manager → env | `GOOGLE_OAUTH_CLIENT_SECRET` (and `GOOGLE_SERVICE_ACCOUNT_JSON` in service-account mode). |

## One-time setup (administrator)

> Steps 1–2 activate a paid service. Do them only with the owner's approval.

1. **Project and billing.** Create or choose a Google Cloud project and attach a billing account.
   Choose a region allowed by company policy and close to the users (e.g. `asia-east2` Hong Kong
   or `asia-northeast1` Tokyo).
2. **Enable APIs:** Cloud Run, Cloud Build, Artifact Registry, Secret Manager, Google Drive API.
   ```bash
   gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
     secretmanager.googleapis.com drive.googleapis.com --project PROJECT_ID
   ```
3. **Google sign-in client** – follow [google_auth_setup.md](google_auth_setup.md) (consent screen,
   OAuth client, redirect URI).
4. **Store the client secret** (never in the repository):
   ```bash
   printf '%s' 'THE-CLIENT-SECRET' | gcloud secrets create ngm-oauth-client-secret --data-file=- --project PROJECT_ID
   gcloud secrets add-iam-policy-binding ngm-oauth-client-secret --project PROJECT_ID \
     --member serviceAccount:PROJECT_NUMBER-compute@developer.gserviceaccount.com --role roles/secretmanager.secretAccessor
   ```
5. **Deploy** from a checkout of this repository (Cloud Shell works):
   ```bash
   gcloud run deploy ngm-3d-dashboard --project PROJECT_ID --region REGION --source . \
     --max-instances 1 --min-instances 0 --concurrency 40 --memory 2Gi --cpu 1 --timeout 900 \
     --allow-unauthenticated \
     --set-env-vars "^|^NGM_AUTH_MODE=oauth|NGM_PUBLIC_URL=https://SERVICE-URL|GOOGLE_OAUTH_CLIENT_ID=CLIENT_ID.apps.googleusercontent.com|NGM_ALLOWED_DOMAINS=your-company-domain" \
     --set-secrets GOOGLE_OAUTH_CLIENT_SECRET=ngm-oauth-client-secret:latest
   ```
   The service URL has the form `https://ngm-3d-dashboard-PROJECT_NUMBER.REGION.run.app`. If you
   do not know it before the first deploy, deploy once, read it with
   `gcloud run services describe ngm-3d-dashboard --region REGION --format 'value(status.url)'`,
   then set `NGM_PUBLIC_URL` and the OAuth redirect URI (`<URL>/auth/callback`) and deploy again.
6. **Verify** (required before the deployment is reported as working):
   ```bash
   curl -fsS https://SERVICE-URL/healthz        # {"ok": true, "template": "NGM-3D-v1"}
   ```
   Then open the URL in a browser, sign in with an allowed account, paste an authorised Drive
   folder link and press **Generate 3D Model**.

The server refuses to start if the configuration is unsafe (missing allowlist, non-https public
URL, service account without an access gate, real-data mode outside an approved cloud
environment). Cloud Run is recognised by its `K_SERVICE` variable, Render by `RENDER=true`.

## Deploying from GitHub Actions (optional)

`.github/workflows/deploy_cloud_run.yml` runs the same deploy and then verifies `/healthz` and the
page. It does nothing unless the repository variable `NGM_CLOUD_RUN_APPROVED` is `true`. It
authenticates with Workload Identity Federation (no key in GitHub). Repository variables:

| Variable | Example |
|---|---|
| `NGM_CLOUD_RUN_APPROVED` | `true` (set only after the owner approved the hosting cost) |
| `GCP_PROJECT_ID`, `GCP_REGION` | `ngm-geo-3d`, `asia-east2` |
| `GCP_WIF_PROVIDER` | `projects/NUM/locations/global/workloadIdentityPools/github/providers/github` |
| `GCP_DEPLOY_SERVICE_ACCOUNT` | `ngm-deployer@PROJECT_ID.iam.gserviceaccount.com` (roles: Cloud Run Admin, Cloud Build Editor, Service Account User, Artifact Registry Writer) |
| `NGM_PUBLIC_URL`, `GOOGLE_OAUTH_CLIENT_ID` | service URL, OAuth client ID |
| `NGM_ALLOWED_DOMAINS`, `NGM_ALLOWED_EMAILS` | who may sign in |

## What the platform still records

- Render / Cloud Run request logs contain request paths and status codes (e.g. `POST /api/process 200`),
  not request or response bodies. The Drive link is sent in the POST body, so it is not logged.
  The `/auth/callback` URL carries a one-time OAuth code and state (single use, bound to the PKCE
  verifier held in server memory).
- The application log contains event codes and durations only (`process status=MODEL_READY
  code=None seconds=4.2`) — no names, IDs, links or values.
- Container images contain code only (`.dockerignore` excludes tests, docs and any data files).
