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
| **Google Cloud Run** | **Selected** | Container service with an HTTPS URL, Secret Manager, scale-to-zero, no disk attached by default (container filesystem is in memory and discarded). Same Google account system as Drive (OAuth consent screen, optional Identity-Aware Proxy). Needs a billing account → **owner approval required**; has a monthly free allowance, and `--max-instances 1` caps the cost. |
| Render (web service) | Viable alternative | Container/Python service with env secrets and HTTPS. Free instances sleep and have little memory (large workbooks may not fit); a paid instance is needed for reliable use. Do not attach a persistent disk. |
| Azure Container Apps / App Service | Viable alternative | Equivalent capabilities; sensible if the company standardises on Microsoft. More setup; Google sign-in still handled by the app. |
| Hugging Face Spaces (Docker) | Not recommended | Easy to run, but public Spaces expose the app, and data would be processed by a third party outside the company's Google/Microsoft agreements. |
| GitHub Pages | Unsuitable | Static files only: cannot hold secrets or call the Drive API server-side; anything published is public. |
| GitHub Actions | Unsuitable as a host | Batch jobs, not a server. Used only for CI and the counts-only real-data test. |
| GitHub Codespaces | Development only | Private port forwarding for one developer; stops when idle. `NGM_ACCESS_GATE=codespaces` exists for development, not for users. |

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
environment). Cloud Run is recognised by its `K_SERVICE` variable.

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

- Cloud Run request logs contain request paths and status codes (e.g. `POST /api/process 200`),
  not request or response bodies. The Drive link is sent in the POST body, so it is not logged.
  The `/auth/callback` URL carries a one-time OAuth code and state (single use, bound to the PKCE
  verifier held in server memory).
- The application log contains event codes and durations only (`process status=MODEL_READY
  code=None seconds=4.2`) — no names, IDs, links or values.
- Container images contain code only (`.dockerignore` excludes tests, docs and any data files).
