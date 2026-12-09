# Google Maps setup (v4.9, optional — off since v5.0)

> **v5.0: not needed.** The dashboard's 3D scene is built from the project's own DEM and orthophoto. The
> Google map is off by default, even when a key is set, and no Google Maps key, billing account or Google
> service is required. It is shown only when the deployment sets **both** `NGM_GOOGLE_MAPS_ENABLED=1` and
> `NGM_GOOGLE_MAPS_API_KEY`. The geological view stays the default view; the map is offered as an extra
> view mode. Everything below applies only if the owner decides to turn it on.

This guide is for the administrator of the dashboard deployment. It covers the Google Cloud project, the
browser API key, billing safeguards and the Render setting. Without the map the dashboard works fully: the
geological 3D model, terrain, filters, charts and QA/QC are unaffected, and no map control is shown.

> **Approval first.** Google Maps Platform needs a billing account linked to the Cloud project, even when
> usage stays inside the free monthly caps. Creating or linking a billing account, enabling the APIs and
> raising quotas are decisions for the account owner. Nothing in this repository does them.

## What runs where

| Part | Where | Google service | Data sent to Google |
|---|---|---|---|
| Satellite / hybrid map | the user's browser | Maps JavaScript API | the map area being viewed (the project location), the browser's IP address and the browser details |
| Google 3D (optional view) | the user's browser | Maps JavaScript API, `maps3d` library | the same as the satellite map |
| Elevation estimates (on request only) | the user's browser | Elevation service (Elevation API) | the positions (latitude / longitude) of the collars the user asks about |
| Collar coordinates → WGS84 | the dashboard server | none (pyproj / PROJ, local) | nothing |

- The server never calls Google Maps. It needs no server key and no service credential for Maps.
- No pXRF value, drillhole name or other geological attribute is given to the Maps API. The page draws its
  own markers, names and colours on top of the map. In the Google 3D view the markers carry no names; the
  page's own card shows the selected hole.
- Nothing from Google is stored. Imagery, 3D content and elevation values stay in the browser page's memory
  and are gone when the page closes. They are never sent to the server, never written to disk and never
  used to build a terrain model.
- Each signed-in user must confirm, once per project and session, that they are authorised to show the
  project's location on Google Maps. Nothing is loaded from Google before that confirmation.

## 1. Google Cloud project and billing

1. In the [Google Cloud console](https://console.cloud.google.com/), choose the company project that will own the key, or create a dedicated one, for example `ngm-3d-dashboard-maps`.
2. Billing → link a billing account. This is the owner's approval step.

## 2. Enable the APIs

APIs & Services → Library:

| API | Needed for | Required? |
|---|---|---|
| **Maps JavaScript API** (`maps-backend.googleapis.com`) | satellite / hybrid map and Google 3D | yes |
| **Elevation API** | the "Estimate unknown collar elevations" button | optional. Google states it must be enabled "in the same project you set up for the Maps JavaScript API" |

Command-line equivalent:

```bash
gcloud services enable maps-backend.googleapis.com --project PROJECT_ID
gcloud services enable elevation-backend.googleapis.com --project PROJECT_ID   # optional
```

Google's 3D Maps setup page names no API beyond the Maps JavaScript API. It loads the `maps3d` library with
the same key.

## 3. Create the browser key and restrict it

APIs & Services → Credentials → Create credentials → API key, then **Edit API key**:

- **Name:** `ngm-3d-dashboard browser`.
- **Application restrictions:** Websites. Add the dashboard's address:
  - `https://ngm-3d-dashboard.onrender.com/*`
  - if a custom domain is used, add it too, for example `https://maps.example.org/*`
  - The page asks Google to check only the site's origin (`auth_referrer_policy=origin`) and sends no path,
    so a pattern with a path beyond `/*` will not match.
- **API restrictions:** Restrict key → select **Maps JavaScript API**, and **Elevation API** if it was
  enabled. Nothing else.

Google: "You are financially responsible for charges caused by abuse of unrestricted API keys." Never leave
the key unrestricted.

The key is a browser key. The page needs it to load the map, so it is served to signed-in users (never by
`/healthz`, never to a signed-out browser). The website restriction is what protects it. Never commit it to
GitHub; it lives only in the Render environment.

## 4. Free caps, quotas and budget alerts

Official list prices, global USD, read on 2026-12-09:

| SKU (billed when) | Category | Free per month | Then, per 1,000 (first tier) |
|---|---|---|---|
| Dynamic Maps: one successful map load in the browser (satellite / hybrid map) | Essentials | 10,000 | USD 7.00 |
| Immersive Maps: one successful map load of 3D Maps in the Maps JavaScript API (Google 3D view) | Pro | 5,000 | USD 7.00 |
| Elevation: one successful Elevation request (the page sends up to 256 collars per request) | Pro | 5,000 | USD 5.00 |

Since 1 March 2025 these per-SKU free monthly caps replace the former USD 200 monthly credit. Sources:
[pricing](https://developers.google.com/maps/billing-and-pricing/pricing),
[SKU details](https://developers.google.com/maps/billing-and-pricing/sku-details),
[March 2025 changes](https://developers.google.com/maps/billing-and-pricing/march-2025),
[Maps JavaScript API usage and billing](https://developers.google.com/maps/documentation/javascript/usage-and-billing),
[Elevation usage and billing](https://developers.google.com/maps/documentation/elevation/usage-and-billing).
Check these pages before relying on the figures: Google changes them.

### How the dashboard uses them

- **Dynamic Maps:** one map load when a page first shows the satellite map. Changing map type, zoom,
  camera, filters, element or the selected hole does not load the map again. Neither does loading another
  model in the same page.
- **Immersive Maps:** one load the first time a page opens the Google 3D view. The 3D element is then kept
  for the life of the page.
- **Elevation:** only when a user presses the elevation button. One request per 256 collars.

For a small team (a few dozen page loads a day) usage stays well inside the free caps.

### Hard limits

Budgets only alert; quotas stop usage.

1. APIs & Services → Maps JavaScript API → **Quotas & system limits**. Set a per-day cap on map loads below
   the free cap, for example 300 per day (about 9,000 a month).
2. Elevation API → Quotas: for example 150 requests per day.
3. Billing → **Budgets & alerts** → create a budget for the project (for example USD 5) with e-mail alerts at
   50 %, 90 % and 100 %.

When a quota is reached, Google refuses the request. The dashboard then shows a notice ("Google Maps refused
the key" or an elevation error such as `OVER_QUERY_LIMIT`) and keeps the geological model.

## 5. Set the key on Render

Render dashboard → the `ngm-3d-dashboard` service → Environment:

| Variable | Value |
|---|---|
| `NGM_GOOGLE_MAPS_API_KEY` | the browser key from step 3 |
| `NGM_GOOGLE_MAPS_MAP_ID` | optional: a Map ID (Google Cloud → Map Management). Not needed for satellite imagery |
| `NGM_GOOGLE_MAPS_VERSION` | optional: the Maps JavaScript API channel, default `weekly`. Google's 3D overview example used `beta`; try `beta` only if the Google 3D view reports "not available" and 3D is wanted |

Saving the variables redeploys the service. This does not change the hosting plan.

`NGM_DEM_REPOSITORY_URLS` and `NGM_LEGACY_RASTER_TERRAIN` are not needed. The v4.8 raster terrain workflow is
off by default and stays isolated.

## 6. Verify

1. `https://ngm-3d-dashboard.onrender.com/healthz` → `"maps": {"configured": true, ...}`,
   `"legacy_raster_terrain": false`. The key itself never appears there.
2. Sign in, paste the project's Drive link, Generate. Confirm the collar EPSG code if the source does not
   state it.
3. Choose **Split**, read the notice, tick the authorisation box and press **Agree and show the map**. The
   collars and hole traces appear on the satellite image. Clicking a collar selects the hole in the
   geological 3D view, and selecting a hole there highlights it on the map.
4. Choose **Google 3D** and note what the view does at the project location:
   - **3D loads:** imagery over terrain, with collar markers clamped to the ground.
   - **"Google 3D is not available here":** the 2D satellite map is shown instead.
   - **No response after 30 s.**

   Google states that where no photorealistic 3D mesh exists, the 3D map shows satellite imagery draped over
   terrain without 3D buildings. Native 3D at the project location counts as supported only after this test
   succeeds.

## Troubleshooting

The browser console shows Google's own error name when the map fails. The dashboard logs only a code, with a
diagnostic ID (`client error diag=...`).

| Dashboard notice | Google error (browser console) | Fix |
|---|---|---|
| Google Maps refused the key | `RefererNotAllowedMapError` | add the exact site address to the key's website restriction (step 3) |
| Google Maps refused the key | `ApiNotActivatedMapError` | enable the Maps JavaScript API (step 2) |
| Google Maps refused the key | `BillingNotEnabledMapError` | link a billing account (step 1, owner approval) |
| Google Maps refused the key | `InvalidKeyMapError` | the key in `NGM_GOOGLE_MAPS_API_KEY` is wrong or deleted |
| Google Maps did not load (LOAD_ERROR / LOAD_TIMEOUT) | none: a network block | a firewall, proxy or browser extension blocks `maps.googleapis.com`. The notice lists any content-security-policy block |
| Elevation request failed (`REQUEST_DENIED`) | | enable the Elevation API and add it to the key's API restrictions |
| Elevation request failed (`OVER_QUERY_LIMIT`) | | the daily quota was reached (step 4) |
| Google 3D is not available here | | the `maps3d` library did not load. The 2D map is used. See `NGM_GOOGLE_MAPS_VERSION` |

## Terms the dashboard follows

- Google attribution and logos are never hidden.
- Nothing is scraped, pre-fetched or bulk-downloaded: no imagery tiles, no elevation values. Google's
  Elevation policies: "don't pre-fetch, index, store, or redistribute Google Maps Content".
- No terrain or 3D model is built from Google content. Google: "Don't create content based on Google Maps
  Content... build 3D or terrain models".
- Google elevations are labelled `GOOGLE_ELEVATION_ESTIMATED`. They never replace a measured collar
  elevation, are not survey measurements, and their vertical datum is not assumed to be the project's
  (e.g. Baltic 1977). They are not used in the geological 3D model.
- The Google 3D view shows surface overlays only (collars and the surface projection of hole traces). It is
  not an underground geological model; the underground view is the geological 3D pane.
