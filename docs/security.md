# Security and data handling

## Principle

Google Drive is the single source of truth. The dashboard reads it live, processes in memory,
shows the result to the person who asked, and keeps nothing. GitHub holds application source
code only.

## Where data exists, and for how long

| Place | What | Lifetime |
|---|---|---|
| Google Drive | Source files (owner-controlled) | Permanent (not ours) |
| Server memory, one session | Processed model, QA/QC report, source summary, drillhole audit, terrain patches (decimated grids), schema confirmations, raster role overrides, the user's Drive token |
| Server memory, one run | Raster byte ranges in a bounded LRU chunk cache (`terrain.cache_mb`) and GDAL's block cache — dropped when the run ends | Seconds–minutes | Until **Clear Session**, sign-out, a successful replacement, 120 min idle, 8 h after the last sign-in, or instance stop |
| Server memory, one session (v4.4) | Packed normalised drillhole tables of the loaded model, for *Retry terrain* / *Load terrain* (no file bytes) — at most `server.max_terrain_contexts` sessions per server, `terrain_context_max_mb` each | Dropped with the model, on Clear Session, sign-out, expiry, or when a newer session needs the slot |
| Server memory, one session (v4.5) | The packed context of an import whose read stage stopped before a model existed (`READ_INCOMPLETE`), for *Continue processing* — same limits as above | Replaced by the next import; dropped on Clear Session, sign-out or expiry |
| Browser memory, one tab | The model being viewed | Until the tab is closed, **Clear Session** or a new model |
| Browser memory, one tab (v4.9) | Google Maps imagery / 3D content shown by Google's library, and Google elevation estimates requested by the user — never sent to the server | Until the tab is closed or a new model |
| Server memory, one session (v4.9) | The user's map consent for the loaded project (a 16-character hash of its source) and the collars' WGS84 positions of the loaded model | With the model / session |
| Browser `localStorage` | Display preferences only (language, colour scale, point size) | — |
| Browser `sessionStorage` | The page address to return to after sign-in (removed on return) | Tab |
| Disk (server), database, bucket, cache, repository, CI artifacts | **Nothing** | — |

Persistent geological data files created by the system: **0** (enforced by tests and CI).

- v4.6: central DEM repository links are a deployment setting (`NGM_DEM_REPOSITORY_URLS`, Render
  env, `sync: false`), never in the repository; listed read-only with the signed-in user's token.
  A confirmed collar CRS is held in the session's mapping only (never written to Drive).

- v4.7: the Google **refresh token** (drive.readonly) is held in the session's server memory only -
  never sent to the browser or logged - and revoked when the session ends (sign-out, idle timeout,
  maximum lifetime, eviction). Recovery after a new sign-in is granted only to the account Google
  verified and the allowlist accepts, and only for that account's own session; the session ID is
  rotated. After a session ends the server keeps, for one day, a hash of its ID and the end reason
  (no user, no data) to tell the user why it ended. The keep-alive heartbeat never extends a
  session.

## Controls

**No persistence**
- Engine reads files into memory (`BytesIO`); no temporary files (`tests` prove that the system
  temp directory and working directory stay empty).
- No archive, registry, versions, Parquet, backups or automatic commits exist in the code
  (`test_no_storage_code_left_in_engine`).
- API responses carry `Cache-Control: no-store`; the page itself is `no-store`; static code is
  `private`. No service worker, IndexedDB or Cache API is used.
- `ngm3d.cli check-repo` (CI) fails if spreadsheets, CSV, Parquet, ZIP, gzip models, images,
  PDFs or HTML outputs are tracked; `.gitignore` and `.dockerignore` block them too.

**Session isolation**
- Random 256-bit session ID in an `HttpOnly`, `SameSite=Lax` cookie (`Secure` on https); rotated
  at sign-in; unknown IDs get a fresh empty session.
- Each session holds its own model; another cookie, another user or an IAP identity change never
  reaches it. Jobs started before Clear/sign-out cannot store their result (generation counter).
- A new dataset replaces the old one only after it validated; failures leave the previous model
  unchanged.
- Limits: 20 sessions (least recently used idle session evicted and wiped), 2 concurrent
  processing jobs, 256 KB request bodies.

**Authentication and authorisation**
- Google OAuth (PKCE S256, state, nonce, ID-token audience/issuer/nonce check, verified e-mail,
  domain/e-mail allowlist). Only `drive.readonly` is requested; tokens with any write scope are
  revoked and refused. Tokens stay in server memory, never in the browser; revoked at sign-out.
- Service-account mode only behind IAP (assertion verified on every request).
- Unsafe configurations are refused at start-up; real-data modes start only in an approved cloud
  environment (`K_SERVICE`, `RENDER`, `GITHUB_ACTIONS`, `CODESPACES`, `NGM_APPROVED_CLOUD_ENV`).

**Web hardening**
- CSP (`default-src 'self'`, no inline scripts, `frame-ancestors 'none'`), `X-Frame-Options: DENY`,
  `nosniff`, `no-referrer`, COOP/CORP, Permissions-Policy, HSTS on https.
- v4.9, only when a Google Maps key is configured: the page's CSP is Google's recommended strict policy —
  a new random nonce per page response on the page's own scripts, `'strict-dynamic'` so the Maps
  JavaScript API it loads can run, images / connections / fonts limited to the Google Maps hosts — and the
  page's `Referrer-Policy` is `strict-origin-when-cross-origin` so Google receives the site's origin (never
  a path) to check the key's website restriction. API responses stay `no-referrer`.
- POST requests need the `X-NGM-Request` header, a JSON content type and a same-origin
  `Origin` / `Sec-Fetch-Site`.
- Data values are inserted into the page with `textContent` / escaping only.
- Plotly is served from the server (no CDN).

**Secrets and logs**
- Secrets come from environment variables fed by the host's secret manager; `scan-secrets` (CI)
  fails on keys/tokens in the repository; the frontend contains no credentials.
- No access log; application logs hold event codes and durations only — no names, links, IDs or
  values. Error messages are scrubbed of tokens and keys.
- Failure diagnostics (v4.2): the log line of a run holds a random diagnostic ID, codes, counts,
  timing, memory and application code locations (file:line function) — never exception messages,
  file names, Drive IDs or values. The browser answer holds the same ID, stage and exception type;
  the exception message and the file being read are shown only to the signed-in user of that
  session; code locations never leave the server log.
- Google Drive request diagnostics (v4.3): a failed request is logged with the run's diagnostic
  ID, the API method, listing strategy, corpus, page size, parameter **names** (never values such
  as folder IDs or queries), query size, attempt, duration, HTTP status, Google reason, Google's
  request ID and a message with IDs, quoted names, e-mail addresses and links removed. The
  connection test logs the same shape per step. No access token or credential is ever logged.

**Google Maps (v4.9, optional — off unless `NGM_GOOGLE_MAPS_ENABLED=1` and a key; never required since v5.0)**
- The server never calls Google Maps; the browser loads the Maps JavaScript API with a browser key that
  is restricted to the dashboard's website and to the Maps JavaScript / Elevation APIs
  (`docs/google_maps_setup.md`). The key lives only in the Render environment; it is given to signed-in
  users (the page needs it) and never by `/healthz` or to a signed-out browser.
- Before anything is requested from Google, the signed-in user confirms that showing the project
  location on Google Maps is authorised (per project source and session; another project asks again).
- Given to Google: the map area viewed (project location), and — only when the user asks for elevation
  estimates — the positions of those collars. Never given: pXRF values, drillhole names, element names,
  sample data or Drive links. Markers, names and colours are drawn by the page itself; Google 3D markers
  carry no names (tested by inspecting every option handed to the API in a real browser).
- Nothing from Google is stored, cached or used to build terrain; Google attribution is never hidden.
- Page error reports (`POST /api/client-error`) are logged as fixed tokens only (step, kind, endpoint name,
  HTTP status, exception class, code); anything else is logged as `invalid`; 50 per session.

**Drive**
- Read-only scope; the connector uses only `files.get`, `files.list`, `export_media`, `get_media`
  and, in the connection test, `about.get` (tested). The connection test reads metadata and the
  first 64 KiB of one small file into memory and discards it; nothing is stored. Access errors explain that the folder must be shared; the system never asks to make
  a folder public.
- Drive access diagnostics (HTTP status, Google reason and message, item name/path/link) are
  returned only to the signed-in user of that session and live in that session's memory; logs
  receive the status and reason code only. Resource keys travel only in the
  `X-Goog-Drive-Resource-Keys` request header to Google; the OAuth token is never part of a
  diagnostic, a message or a log line.
- The master-project listing reads metadata only; it does not enter budget/finance/contract
  folders and drops photos, video and audio from the listing (metadata only, since v4.3 after the
  request rather than in the query), so unrelated content is not downloaded.
- v5.0: raster terrain is on by default again (`NGM_RASTER_TERRAIN=0` = the v4.9 raster-free mode).
  Rasters (DEM, orthophoto) are read with HTTP `Range` requests (`get_media`) through a
  read-only rasterio opener: no `/vsicurl` URL with a token, no file on disk. A write-mode open
  (e.g. GDAL trying to save a `.aux.xml`) is refused by the opener. Each run has a byte budget,
  a deadline and cancellation. Rasters are clipped to the drillhole areas and decimated; only
  the small grids reach the browser.

## Limits (stated honestly)

- Data shown in a browser is in that computer's memory while displayed; the operating system may
  page memory to disk, and users can take screenshots or copy values. These cannot be fully
  prevented by any web application.
- Python frees memory when references are dropped; it does not guarantee immediate overwriting.
- The hosting platform keeps request logs (paths, status codes, timing), not bodies.
- If the repository is public, the source code is public. It contains no data, credentials or
  confidential company information; access to the dashboard does not depend on repository
  visibility. Commit author e-mails are public in a public repository.
- pXRF results are field screening measurements, **not** laboratory assays or verified mineral
  resources; the dashboard labels them accordingly. Anomaly thresholds (P95) are not cut-off grades.
