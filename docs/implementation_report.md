# Implementation report — v3.0 live Google Drive 3D dashboard

Date: 2026-12-07 · Engine 3.0.0 · Template NGM-3D-v1

## Result in one paragraph

The system was re-architected from "import → archive versions in GitHub → static site" to
"Drive link → live read → in-memory processing → one dashboard session". The archive, versions,
Parquet outputs, registry, history/recovery, automatic commits and local data folders were
removed. Parsers, QA/QC, trajectory engine and visualization were reused unchanged in behaviour
(the synthetic acceptance numbers are identical to v2). A new web service provides Google sign-in,
per-user in-memory sessions, live processing with progress, refresh, clear, schema mapping and
strict security headers. Everything is tested on synthetic data. Real-data operation, the public
URL and the GitHub repository are **blocked by missing credentials and approvals** (below).

## Required report fields

| Field | Status |
|---|---|
| GitHub repository URL | https://github.com/SysMargad/NGM-Geological-3D-System (public by the owner's decision; code only — branch `main`, clean history) |
| Dashboard URL | **None yet** — not deployed; a deployment is reported only after `/healthz` and the page are verified. |
| Hosting provider | **Render** chosen by the owner (Blueprint `render.yaml`, free plan); **not yet deployed** — Cloud Run remains a documented alternative. |
| Google Drive authentication | Implemented: Google OAuth (user's own read-only token, allowlist) and read-only service account behind IAP. Verified with mocked Google endpoints. OAuth client created by the owner; **not yet configured in hosting**, so no real Drive connection was made. |
| First real dataset test | **NOT RUN** (no credentials / cloud environment). Ready: workflow *Real-data integration test*, hole filter supported. |
| Second real dataset test | **NOT RUN** (no second project link provided; no credentials). |
| Drillholes processed (real) | 0 — synthetic tests: dataset A 6 collars / 5 in 3D, dataset B 4 / 4 |
| pXRF measurements processed (real) | 0 — synthetic tests: dataset A 220 readings, dataset B 166 readings |
| Available elements (real) | n/a — synthetic A: Al, As, Ca, Cu, Fe, K, Mg, Mn, Mo, P, Pb, S, Si, Ti, Zn; B: Cu, Fe, Fe2O3, Mo, SiO2, W |
| QA/QC results | Synthetic A: 179 valid, 34 relative-only (no elevation), 3 QC samples, 4 excluded (depth > EOH, negative depth, unknown depth, incorrect hole ID); 82 export duplicates removed, 22 true repeats kept; 40 values with unknown unit held back for confirmation. B: 166 valid, 49 below LOD, 3 holes by minimum curvature, 1 `STRAIGHT_ASSUMED`. |
| Tests passed / failed | see "Tests" below |
| Persistent geological data files created | **0** |

## Acceptance criteria

| Criterion | Status |
|---|---|
| Browser access to the dashboard | Verified locally in demo mode (headless browser) — **not on a hosted URL** |
| Authorised URL accepted | Verified with synthetic sources and mocked OAuth; real Drive pending credentials |
| Actual source data read | **Pending** (blocked) |
| 3D model generated automatically | Verified (synthetic) |
| Element and drillhole filters | Verified (synthetic) |
| Different URL → different model, same UI | Verified (synthetic A and B) |
| Refresh reads current data | Verified (changed source → changed model, `source_unchanged` reported) |
| Session can be cleared | Verified |
| No real data persists anywhere | Verified by design and tests (no file writes; no-store; check-repo) |
| Real-data integration tests pass | **Not run** — skipped, not reported as passed |

## What changed

- **Removed:** `archive/` (versions, registry, diffs), `pipeline.py`, static-site builder,
  `datasets/`, commit script, import/refresh/build/deploy-to-Pages workflows, archive tests and docs.
- **Added:** `engine.py` (in-memory `process` → `ModelResult`, schema report, mapping sanitising),
  `dashboard/sessions.py`, `dashboard/auth.py` (OAuth + IAP), `dashboard/demo.py`, rewritten
  `dashboard/server.py` and page (single layout: URL bar, Load New Link / Refresh / Clear,
  filters, 3D viewport, bottom tabs, schema-mapping dialog, MN/EN), `Dockerfile`, workflows
  `ci.yml`, `real_data_test.yml` (private repo, counts only), `deploy_cloud_run.yml`
  (approval-gated, URL verification), docs `hosting.md`, `google_auth_setup.md`, `security.md`.
- **Schema mapping instead of dead ends:** unknown tables, tables with unidentified key columns
  (no reading placeable), unknown units, unclear XY order, mixed dip signs and unknown CRS are
  presented for confirmation; nothing is guessed.
- **Logs:** file and folder names removed from log messages (event codes only).

## Tests

Command: `python -m pytest -q` (Windows, Python 3.13 venv; CI uses Python 3.12 on Linux).

Result on 2026-12-07: **213 passed, 0 failed, 3 skipped** (with `NGM_CONFIDENTIAL_TERMS` supplied,
so the check that no real project name appears in the repository ran; without it that check is
skipped: 212 passed, 4 skipped). The 3 skipped tests are the real-Drive integration tests
(`tests/test_real_drive.py`), which need credentials and a cloud environment.
Also run: `scan-secrets` (no secrets found) and `check-repo` (no data files tracked).

## Remaining blockers and next steps

1. **Approve hosting** (Google Cloud project + billing) → follow `hosting.md` steps 1–6.
2. **Create the Google sign-in client** (`google_auth_setup.md`), store the client secret in
   Secret Manager, set the allowlist (company domain).
3. **Create the GitHub repository** (private recommended), push `main` only. Commit author e-mails
   become visible to anyone who can read the repository.
4. **Real-data test:** share the reference folder with the read-only service account (or sign in
   with an account that can read it), run *Real-data integration test* with the pilot hole filter,
   then with a second project's link. Confirm any units the schema mapping asks for (e.g. a
   Bruker export without units).
5. Report the dashboard URL only after `/healthz` and a real sign-in + model generation succeed.
