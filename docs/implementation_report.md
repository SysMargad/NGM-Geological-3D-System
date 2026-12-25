# Implementation report

## v5.4.2 — footprint candidates ordered by the confirmed collar EPSG (2026-12-25, engine 5.4.2)

- *Observed.* With the shared reader the colleague's run showed TERRAIN_UNAVAILABLE. The service account could
  read the linked folder but not its parent folders, so the project name (held two levels up) was not found and
  no repository DEM matched by name. The footprint fallback then checked the smallest DEMs first (other survey
  areas in other UTM zones, all correctly rejected) and never reached the project's own, much larger DEM.
- *Change.* The precheck repository search runs before the collar CRS is known. When it found no name match and
  left footprint candidates unchecked, the search is repeated once the collar CRS is CONFIRMED, and candidates
  whose name states that EPSG are checked first (then shared words, then size). An order only: a candidate is
  still used only when the collars fall inside it; the name never proves the CRS or the coverage, and nothing
  happens without a confirmed collar CRS. The earlier candidates are replaced, not added.
- *Operational fix used first.* Sharing the project's top folder with the service account makes the parent
  names readable again (name match). The ordering change covers deployments where that is not possible.
- Test: `tests/test_dem_repository.py::test_confirmed_collar_epsg_orders_footprint_candidates` (fails without
  the change). **Not verified** on the real repository until the colleague's next signed-in run.

## v5.4.1 — IP search depth and the shared reader (2026-12-25, engine 5.4.1)

- *IP search depth.* A colleague's first signed-in run listed the geophysics folder but offered no grid. In the real
  delivery the model folder sits nine levels below the geophysics folder (deliverables / results / a nested results
  copy / areas / area / 3D / sub-area / model), and the scan stopped at eight. `ip.max_depth` is now 14; the fixture
  nests its grids as deep; the panel says when the search stopped at a limit or a folder could not be opened.
- *Shared reader* (`NGM_DRIVE_ACCESS=service_account`, oauth mode): the user asked that a signed-in colleague without
  access to the Drive folders still sees the terrain and all data. Sign-in (allowlist) stays the access control and
  asks for the e-mail only; Drive is read with the read-only service account (`GOOGLE_SERVICE_ACCOUNT_JSON`). Off by
  default. Setup in `docs/google_auth_setup.md`; the service account, its key and the Drive sharing are the owner's
  steps. Not verified on Render (no key configured).

## v5.4 — IP 3D inversion grids (2026-12-25, engine 5.4.0)

**Request.** Show the IP 3D inversion grids (CSV) in the 3D dashboard.

**What the grids look like (read-only inspection of names and headers, nothing copied).** The geophysics folder holds
an IP & resistivity tree with raw data, planning, figures, GIS, reports, 2D sections and, under a results folder, one
3D model folder per survey area with a cell table named like `<area>_3D_<run>_grid_25x25x5m.csv` (15–57 MB each).
Columns: easting, northing, depth, elevation, log10 resistivity, chargeability (mV/V), a lateral mask, depth of
investigation for IP / DC and inside-DOI flags, body flags. The fixture (`tests/fixtures/workload.py` `ip_grid_csv`)
mirrors this shape with a surface-following mesh, masks and one invented chargeable body, plus a far grid and a 2D
section as decoys.

**Changes.**
- *Discovery.* `Plan.geophysics` (folders matched by `ip.folder_keywords`, still not entered by the model run).
- *Reader* (`geophysics/ip_grid.py`): bounded scan, ranged inspection, streamed masked load (counts for every row
  not kept), position check against the drillhole collars, page block with threshold and cap.
- *Server* (`dashboard/ip_service.py`, `GET/POST /api/ip`, `GET /api/ip_grid`): background scan / load holding the
  session lock and a job slot after memory admission; cancel; nothing written; no IDs sent.
- *Page.* `static/ip_grid.js`; sidebar IP panel (η / ρ, threshold, opacity, load / remove), square-marker cells with
  their own colour bar, the terrain made semi-transparent the first time cells appear (said so), **IP grid** tab.
  Grids at the drillholes load by themselves after the model (at most 2, one at a time).

**Verified (synthetic data only).** `tests/test_v54_ip.py` (15 tests: planning, bounded scan, 2D folders skipped,
ranged inspection, streamed load counts equal to the fixture's independent computation, masks absent, rho in ohm m,
cancel, position check, threshold / cap / below, the model run reads no IP file, server scan → load → grid → unload
→ clear, page module in Node, page wiring and i18n). Local Edge bench (`v54_checks`): the near grid loaded by itself
(21,738 cells kept, 2,269 drawn at P90), the far grid listed as not drawn, the 2D section not offered, η / ρ switch,
layer switch, relative frame hides the cells, IP tab rows.

**Not verified.** No signed-in run on the real Drive folders: the real grids' sizes, load times on Render and their
position against the real collars are not confirmed. Real-data success is not claimed.

## v5.3 — Lithology from the geological logs (2026-12-25, engine 5.3.0)

**Request.** Show the lithologies of the drillholes' geological logs in the 3D dashboard.

**What the logs look like (read-only inspection, nothing copied).** Each drillhole folder has a geological
logging sub-folder with one or more Excel logs per hole (some with revisions such as `_Rev1` / `_Rev2`, some
with a second copy), PDF scans and text versions. The workbooks hold a title block above the header, an
interval sheet (From / To / length / core box / code / rock / unit / intensity columns named like element
symbols / description / remarks) and side sheets (summary, units, structures with a lithology-code column,
runs with RQD and the rock at mid-run, a rock list). Two layouts were seen; the synthetic fixture
(`tests/fixtures/workload.py` `geology_log`) mirrors both with fictitious holes and invented geology.

**Changes.**
- *Discovery.* `Lith_Code` alias (code, lith code, rock code, чулуулгийн код...) kept apart from `Lithology`;
  `Comment` takes description columns. A table with From / To / code is a geology table; logs are never pXRF
  tables (checked with the element-like intensity columns).
- *Selection and validation* (`normalization/lithology.py`). The side sheets above are also geology-shaped
  (From / To + rock), so the engine keeps one table per workbook (the interval log) and one workbook per hole
  (revision in the file name, then modification time, then most intervals) and reports every choice, the
  superseded files and the other sheets. Invalid intervals are not drawn; gaps, overlaps and depths beyond EOH
  are reported (issues `LITHOLOGY_INVALID_INTERVAL` / `LITHOLOGY_OVERLAP` / `LITHOLOGY_BEYOND_EOH`).
- *Engine.* `_finish` selects the logs, extends a trace to the deepest logged interval when EOH is unknown, adds
  `summary.lithology` / `statuses.lithology` and the geometry stage's lithology counts; the payload carries
  `lithology` (legend, intervals, report).
- *Page.* `static/lithology.js` (pure, Node-tested). **Lithology** layer switch; 3D intervals along the traces,
  one trace per code with a legend entry and hover (hole, from–to, code, rock, description); a lithology band in
  the 2D assay section; the lithology at each reading's depth in its hover; **Lithology** tab with strip logs,
  legend, pXRF of the selected element by lithology and the log report. Text goes through `esc()`; colours are
  checked as hex. mn + en texts.
- *Config.* `config/visualization.yaml` `lithology` (colour rules for generic rock names and codes, fallback
  colours, description length).

**Tests.** `tests/test_v53_lithology.py`: both layouts classified, sheet choice (interval log over units / runs
/ structures), revision choice (Rev2 over Rev1, "revision" not "most rows"), modification-time choice, revision
parsing ignoring folder names, gap / overlap / invalid / beyond-EOH reports, statuses, colours, payload block,
page lookup / one group per code / statistics with LOD and missing counted separately, i18n keys, engine end to
end (pXRF counts unchanged, one log per logged hole, traces reach the deepest interval). The browser bench
checks the 3D intervals, the layer switch, the hover, the 2D band, the lithology tab and that none of it
requests data (`v53_checks`).

**Not verified.** No signed-in run on the real project has been made with v5.3: whether every real log
workbook is read within the run's time budget, and how the real codes are coloured, is still to be checked.
Real logs whose interval sheet has a header the aliases do not know appear as an unknown table in the schema
mapping, not as lithology.

## v5.2 — Eight processing stages, ECW status, orthophoto at Generate, downhole assay bars (2026-12-09, engine 5.2.0)

**Request.** One Drive URL and one *Generate* should give the complete model: DEM terrain with the RGB
orthophoto, collars and trajectories, pXRF readings drawn as downhole bars, sections and statistics. The
progress must follow what the server actually does. The ECW orthophoto must be reported for what it is (no
decoder on the server), and a usable copy must be taken automatically. v5.1 behaviour is kept.

**Root cause of the "Step 2 → Step 5" jump.** The page *guessed* its seven steps from the engine's internal
step name (`STAGE_STEP` in `static/app.js`): `read_tables` meant "pXRF" as soon as the early collar
information had arrived, and the terrain ran only after the drillhole model. So the list went from
"coordinates" straight to "pXRF" while "terrain" and "drillholes" still showed pending. Nothing on the server
reported stages, so the page could not do better.

**Changes.**
- *Coordinator (§4–§6).* `ngm3d/coordinator.py`: the eight stages (discovery, collars, DEM, orthophoto,
  geometry, pXRF, unified, validation), each `PENDING` / `RUNNING` / `COMPLETED` / `PARTIAL` / `BLOCKED` /
  `FAILED` / `SKIPPED` with:
  - reason, current operation and durations;
  - files processed / remaining, batch number and the order the stages started in;
  - concurrent stages and memory.

  The engine marks every outcome. The server's `Job` owns one tracker per Generate and closes stage 8
  (`_validate`) only after the last scheduled step, so a final state never appears early. A stage that was
  still waiting at the end becomes `BLOCKED`, with what it waited for. The tracker is served in
  `/api/progress` → `run_stages`; the job result and the model summary carry the final snapshot.
- *Engine order.* With the collar CRS stated in the source, the DEM and orthophoto are read right after the
  collar tables (`_collar_tables`, `_early_terrain`), the trajectories follow and the model is built once.
  When the CRS must be confirmed, or new collars from pXRF workbooks need a DEM elevation, the drillhole
  model is published first and terrain follows (`_terrain_stages`), as before. `_refresh_collars_geometry`
  brings the collar and geometry stages up to date from the final model.
- *Run status (§18).* `COMPLETE_SUCCESS` only with drillholes, pXRF, DEM terrain and the orthophoto texture.
  Otherwise the run is `PARTIAL_SUCCESS`, with `run_label` naming what is missing, or `FAILED`.
- *ECW (§7–§8).* `terrain/capability.py` `ecw_capability()` (`/healthz` → `terrain.ecw`):
  - A registered driver name is not enough. Decoding is verified by reading a small non-project sample
    (`NGM_ECW_VERIFY_SAMPLE`).
  - Server use also needs the operator's licence declaration (`NGM_ECW_SERVER_LICENCE=declared`).
  - Statuses: `ECW_DECODER_UNAVAILABLE` / `ECW_LICENCE_REQUIRED` / `ECW_NATIVE_AVAILABLE`.

  An ECW is never opened without the last of these. The orthophoto stage then reports the status, the reason
  and the one-time COG command, and the other stages continue. A Cloud Optimized GeoTIFF with the same name
  stem (`_prefer_cog_equivalent`, RGB content and layout checked) is used automatically
  (`SUPERSEDED_BY_COG`), so the same ECW is never converted again. Conversion paths and approvals:
  `docs/ecw_conversion.md`. No other imagery is substituted.
- *Orthophoto at Generate (§11).* The overview terrain is draped with a readable RGB orthophoto under its
  own budget (`ortho_texture`). `terrain_report.alignment` lists the CRS, extent, pixel size, dimensions,
  bands, NoData, overlap and orientation checks. RGB is never read as elevation.
- *Downhole assay bars (§12–§15).*
  - `static/assay_bars.js` (bar scale and counts, tested with Node). Below-LOD and missing values are never
    drawn as zero-length bars and nothing is interpolated.
  - 3D: one batched trace, bars in a horizontal direction set by the user, anomaly tip markers, a numeric
    scale and counts. This is the default display mode.
  - The *Assay bar graph* tab draws a 2D section: one hole along its collar azimuth, or selected holes
    projected onto a chosen azimuth (by default the line through their collars, `sectionAzimuth`; the
    largest projection distance is stated). It shows the actual DEM profile, the collar, the projected trajectory,
    depth ticks and bars; linked selection works in both directions.
  - The payload carries every element and its units, so element and setting changes make no request.
- *Camera (§16).* The 3D view fits the drawn drillholes (axis ranges, which also clip the terrain).
  *Whole terrain* shows the full loaded DEM.
- *Audit (§17).* The hole table adds first / last depth, candidate missing depths, invalid readings and the
  render state.

**Tests.**
- `tests/test_v52.py` (33): coordinator, late-CRS refresh, the ECW capability and `/healthz` block,
  COG-equivalent matching, payload units / LOD, no requests on element change, batched traces, bar scale
  (Node).
- The existing suites were updated to the new stage and status names.
- The ECW "verified" and "licence" cases use a test double for the decoder. **Native ECW decoding has not
  been verified anywhere**: Render's GDAL has no ECW driver.
- Browser (`tests/bench/browser_workflow.py`, synthetic workload, Edge). It records the stages seen and
  checks:
  - the 3D bars (trace count) and that an element switch makes no data request;
  - the assay tab in single and multi mode, and linked selection;
  - the ECW / COG statuses and `COMPLETE_SUCCESS`.
- Local results (2026-12-09):
  - Suite: 595 passed, 4 skipped (v5.1: 557), run in small groups.
  - Browser bench (Edge, synthetic workload; memory is not measurable on Windows):
    - all eight stages `COMPLETED`, `COMPLETE_SUCCESS`, 75/75 holes in absolute 3D, 15,300 readings, 12
      collar elevations `DEM_DERIVED`;
    - the orthophoto was draped at Generate; the fixture ECW was `SUPERSEDED_BY_COG` with 0 bytes read;
    - 13,581 3D bars in one trace and no data request while switching elements;
    - the 2D section: one hole 186 bars, three neighbouring holes 550 bars on the fitted plane, DEM profile
      present, 2D → 3D selection linked.
  - The CI job `memory` repeats the bench in the deployment image under 512 MB.
- CI run 48324021843 (commit 11a0194): `test` and `docker` green; `memory` **failed** with "the orthophoto is not
  the terrain texture at Generate".
  - In the 512 MB container with the 1.3 GB striped DEM, Generate drew the overview terrain without the
    orthophoto. The run was `PARTIAL_SUCCESS — TERRAIN_READY, ORTHOPHOTO_UNAVAILABLE`.
  - The `ortho_texture` budget read 0 bytes. The only exit before that read is the memory headroom check, so
    that check stopped the drape. It measured container memory right after the DEM overview read (Generate
    peak 364 MB in use, 335 MB container), before the freed heap of that read was handed back.
  - The stop was also reported wrongly: as `AREA_NOT_SELECTED`, not as a memory stop.
  - Area loads afterwards were `COMPLETE_SUCCESS` with the texture; no OOM and no restart.
  - Locally the check never runs (memory is not measurable on Windows), so the local bench passed.
  - Fix:
    - the freed heap is handed back (`util.release_memory`) before the check;
    - a stopped drape is reported as `MEMORY_LIMIT` with the figures, and a failed read as `UNREADABLE` with
      the reason; `AREA_NOT_SELECTED` is used only when nothing stopped it;
    - the bench report carries the orthophoto status and note at Generate.
- CI run 48326641677 (commit c09ba1f): `test`, `docker` and `memory` green. The memory job ran the deployment
  image under `--memory=512m` with the 1.3 GB striped DEM:
  - Generate `COMPLETE_SUCCESS` in 62 s. All eight stages `COMPLETED`; the orthophoto was `LOADED` as the
    overview texture (0.8 MB read) and the ECW was `SUPERSEDED_BY_COG` (0 bytes).
  - 13,581 3D bars in one trace; no data request on element switch. 2D section: 186 bars (one hole), 550
    (three holes); DEM profile present; linked selection works.
  - Memory: Generate peak 377 MB in use (cgroup), below the 380 MB soft limit with little margin; 3 area loads
    320–349 MB, each `COMPLETE_SUCCESS`. No OOM kill, 0 restarts, same boot. Google Maps cases 15/15.
- Render serves commit c09ba1f: `/healthz` engine 5.2.0, `terrain.ecw.status` `ECW_DECODER_UNAVAILABLE`
  (driver not in this GDAL build, licence not declared), raster terrain and auto-continue on,
  `dem_repositories_configured` 1, Maps off, 87 MB in use at idle.

**Limitations.**
- A server restart still loses every session (RAM only).
- Native ECW needs the licensed SDK in a private image. A COG copy needs a conversion in an authorised cloud
  environment and an upload approved by the folder owner. Neither is done.
- Generate peaks at 377 MB on the synthetic workload, just under the 380 MB soft limit. A larger real project
  may cross it. Above the soft limit no new table file, job or terrain read starts: it is deferred and
  reported. At the 420 MB hard limit work stops with `MEMORY_BUDGET` and the session is kept. Either way the
  instance does not run out of memory.
- No real-data success is claimed until a signed-in production run is checked.

## v5.1 — Targeted DEM discovery and terrain loading fix (2026-12-09, engine 5.1.0)

**Request.** A signed-in production run on v5.0 (commit 5e0ae69) found no DEM. The terrain message was "No
terrain raster both passed the content check and covers a collar in a known CRS", stages E/F showed
`NOT_NEEDED`, the run was `SUCCESS` and no collar elevation came from a DEM. This happened although the collar
CRS was confirmed (EPSG:32649) and the central repository holds the project's 0.5 m LiDAR DEM (1.288 GB,
striped). The ECW orthophoto was reported as a resource-budget stop. v5.1 finds where the DEM was lost and
fixes the path without redesigning the dashboard or the engine.

**Root cause (from the code, reproduced with a synthetic production-shaped project).**
1. *The content check looked only at the centre of the raster.* `_content` read one central window (a few
   central row bands for a striped file).
   - A survey DEM has values only over the flown footprints. Its bounding box is larger, and its centre can
     lie between the footprints, so that window was all NoData.
   - With NoData declared, the sample was empty. With an undeclared fill value such as -9999, the values were
     out of the elevation range. Either way the content was "unrecognised" and the row got no role.
2. *A rejected DEM disappeared from its category.* `raster_role` returned "" for that row, so the DEM step
   counted 0 files and showed `NOT_FOUND` although the DEM had been listed, opened and read. That is the
   reported "DEM: 0, not found".
3. *Nothing usable gave a generic message and a false success.*
   - With no usable raster the terrain became `NOT_ALIGNED` with the generic message.
   - Stages E/F only knew "ran / did not run", so they showed `NOT_NEEDED`.
   - The run status ignored the terrain, so the run was `SUCCESS` with 0 DEM-derived elevations (12 collars
     without RL stayed without one).
4. *The ECW was cut off and its stop looked like a resource stop.* It was ranked after every other raster,
   so the 16-raster inspection limit (`NOT_INSPECTED_LIMIT`) cut it off. That limit was reported in the same
   wording as a read-budget stop. All rasters also shared one byte budget, so low-priority rasters could use
   up the reads before the DEM. The ECW cannot be decoded by this GDAL build in any case.

The synthetic reproduction (`tests/test_v51_dem.py::test_the_old_single_central_window_finds_no_data_in_this_dem`)
shows mechanisms 1 to 3 with the old single-window check. **Not yet confirmed:** which sub-case applies to the real file (declared or undeclared
NoData, footprint shape, vertical datum). The new diagnostics show it on the next signed-in run: *Primary DEM*
panel, first failed check.

**Changes.**
- *DEM-first priority (§4).* Every raster gets a tier:

  | Tier | Rasters |
  |---|---|
  | 0 | Project-matched repository DEM |
  | 1 | Other project DEM/DTM |
  | 2 | DSM |
  | 3 | RGB orthophoto |
  | 4 / 5 | Other rasters / other repository rasters |
  | 6 | Not opened: derived products by name (FeOx, indices, geology, classification) and unsupported formats |

  - The inventory is sorted by tier. DEM candidates have their own slots (`terrain.max_dem_inspected` 8),
    separate from `max_rasters_inspected` (16), so 65 unrelated rasters cannot push the DEM out.
  - A name match gives priority, never validity: the CRS, collar coverage, content and vertical checks still
    decide. No project, folder or file ID is in the code.
- *Content check at the collars (§3, §6).*
  - `_sample_windows` reads small windows at the collar cells first, then the centre and four quadrants.
    The number of windows fits the sample budget, and striped files are read in row bands of at most 1024
    columns.
  - Undeclared NoData (huge magnitudes, common fill values, an isolated repeated value) is detected and
    masked.
  - An empty sample is `NO_VALID_SAMPLE`, never "unrecognised".
  - Elevation-range values are not called thematic when the raster is expected to be a DEM.
- *Separate bounded read budgets (§5).* `ReadBudget` pools, within the overall `max_read_mb` 350:

  | Pool | Budget |
  |---|---|
  | `dem_inspect` | 48 MB / 90 s |
  | `collar_sampling` | 40 MB / 60 s |
  | `dem_terrain` | 160 MB |
  | `ortho_inspect` | 24 MB / 45 s |
  | `ortho_texture` | 78 MB |

  - A stop names its pool, e.g. "stopped by the DEM inspection budget (48 MB): READ_BUDGET_EXCEEDED".
  - Unsupported formats (`terrain.unsupported_formats`: ECW, MrSID) are rejected before they are opened: 0 bytes
    read, `ORTHOPHOTO_CONVERSION_REQUIRED` / `DEM_CONVERSION_REQUIRED` with a `gdal_translate -of COG`
    command. The conversion would run in an authorised cloud environment and is added to Drive only with
    the user's approval.
  - The 512 MB plan and the 350/380/420 MB memory thresholds are unchanged.
- *Collar sampling first (§6).* DEM/DSM values at the collars are read right after inspection, under their
  own budget, before any terrain grid.
  - The terrain report has `collar_elevations`, one row per hole: coordinates, coverage (`VALID` / `NODATA` /
    `OUTSIDE` / `NO_XY` / `NOT_CHECKED`), measured and sampled elevation, vertical compatibility, final source
    (`SURVEY_MEASURED` / `DEM_DERIVED` / `NONE`) and the exclusion reason.
  - Measured values are never replaced, and no elevation is invented.
- *Lightweight terrain first (§7).*
  - *Generate* reads the coarse DEM overview (`overview_cell_m`, about 20 m; shaded relief + elevation
    colours) around every collar group with bounded range reads. NoData is masked, and a NoData-declared DEM
    is resampled with nearest neighbour.
  - The detailed terrain and the orthophoto of a group are read when its area is selected
    (`terrain.initial_detail: false`).
  - The 1.288 GB DEM is never downloaded. A striped layout gives the COG conversion reason.
- *Orthophoto optional (§8).*
  - The ECW never blocks the DEM. The DEM is shown with hillshade and elevation colours when there is no
    orthophoto. The orthophoto status is `AREA_NOT_SELECTED`, `ORTHOPHOTO_CONVERSION_REQUIRED` or `LOADED`.
  - Geological / FeOx / thematic maps are never used as an orthophoto. No Google Maps.
- *Separate statuses (§9).* `summary.statuses` has drillholes, DEM, orthophoto, collar elevation
  (`NOT_NEEDED` / `RECOVERED` / `PARTIAL` / `NOT_RECOVERED`), terrain and unified.
  - When terrain was expected (rasters or repositories exist) but none is shown, the run is
    `PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE` with the reason. A flat orthophoto preview with
    a failed DEM counts as unavailable.
  - Stages E–G report `BLOCKED` (an earlier check stopped them), `FAILED` (a valid DEM could not be read) or
    `SKIPPED` (not needed / area not selected), each with its reason, instead of `NOT_NEEDED`.
  - The progress steps show done / failed / skipped.
- *DEM diagnostics (§10).* `dem_candidates` gives, for each high-priority candidate (up to 8):
  - rank, tier, source and name match;
  - size, driver, dimensions, bands, dtype, layout, block, overviews and compression;
  - CRS, bounds, resolution and vertical evidence;
  - bytes read, budget and remaining budget;
  - collars inside / valid and the content sample;
  - the decision (`SELECTED` / `REJECTED` / `NOT_USED`), the first failed check and the ordered check list:
    listed → format → inspected → access → read budget → opened → georeferenced → CRS → collar coverage →
    content → valid at collars → selection → vertical datum → range reads → terrain read.

  The page shows a compact *Primary DEM* panel under the terrain status, plus the candidate table, the
  budgets table and the per-collar table in *Data Completeness*.
- *One click preserved (§11).* No new prompt. The confirmed CRS applies to every batch, and the CRS question
  is asked once (unchanged v5.0 coordinator).

**Tests.** `tests/test_v51_dem.py` (17) uses `tests/fixtures/production_shape.py`. That fixture is synthetic:
a virtual 1.3 GB striped DEM served in ranges and computed per range (never held in memory), with values only
over the survey footprints and the centre between them. It also has an ECW that must never be read, 65
unrelated project rasters, two other-site DEMs, 72 holes with 12 RLs missing and limited budgets.
- Production shape:
  - 67 candidates; the DEM is first (tier 0);
  - ECW and derived rasters read 0 bytes;
  - 72/72 collars sampled; 12 `DEM_DERIVED`;
  - overview only at Generate; budgets and statuses reported.
- The old single-window root cause; declared and undeclared NoData.
- Low-priority rasters cannot starve the DEM.
- Exhausted DEM / collar-sampling / total budgets each give the reported blocking reason.
- Tight memory makes the overview coarser instead of dropping it. With no memory headroom the terrain is
  `RESOURCE_LIMIT` with the memory figures, and the collars are still sampled (2/2 recovered).
- Partial coverage, incompatible CRS, missing vertical datum, compound Baltic 1977 vertical evidence, constant
  vertical offset, unsupported DEM format, and detailed terrain on area selection.

Existing tests were adapted to the overview-first Generate (detail with `area_holes`). The results are under
*Verification* below.

**Benchmark (CI job `memory`).**
- `make_dem` now writes the production shape by default: values only over the survey footprints, NoData at
  the centre; `--full-cover` gives the v5.0 DEM.
- `serve_workload` adds the 65 unrelated rasters.
- `browser_workflow` checks:
  - the project DEM is the `SELECTED` primary candidate;
  - the ECW has `ORTHOPHOTO_CONVERSION_REQUIRED` with 0 MB read;
  - the unified status is `MODEL_READY_WITH_TERRAIN`;
  - the orthophoto texture is present after the area loads.

**Verification (synthetic data only).**
- Full suite, one file per command (Windows venv), after the follow-up fix below: 557 passed, 4 skipped. The skipped tests are the
  confidential-terms check (needs `NGM_CONFIDENTIAL_TERMS`) and 3 real-data tests (need a cloud environment
  with credentials).
- Browser bench, run locally in Edge: `serve_workload --dem-shape --dem-side 1500 --cluster-m 1000`, with the
  shaped in-memory DEM and the 65 extra rasters, then `browser_workflow --areas 3 --expect-area-load`.
  - One Generate and no further click: 75/75 holes in absolute 3D, 15,300 readings, 12 collar elevations
    `DEM_DERIVED`.
  - The project DEM is the `SELECTED` primary candidate. The ECW reads 0 MB and carries
    `ORTHOPHOTO_CONVERSION_REQUIRED`.
  - The overview is drawn at Generate. Each of 3 area selections loaded its terrain with the orthophoto
    texture. Unified status `MODEL_READY_WITH_TERRAIN`.
  - Memory is not measurable on Windows (no cgroup). The CI job `memory` measures it in the 512 MB container
    with the 1.3 GB striped DEM.
- CI run 48268919413 (commit 0c2313c): `test`, `docker` and `memory` green. The memory job used the
  production-shaped 1.296 GB striped DEM (18000 × 18000, values only over the survey footprints) in the
  deployment image under `--memory=512m`.
  - The project DEM is the `SELECTED` primary DEM; the ECW reads 0 MB with `ORTHOPHOTO_CONVERSION_REQUIRED`.
  - Budgets used at Generate: DEM inspection 7.6 MB, collar sampling 12.6 MB, DEM terrain 51.1 MB,
    orthophoto inspection 1 MB.
  - 75/75 holes in absolute 3D, 15,300 readings, 12 collar elevations `DEM_DERIVED`.
  - Memory: Generate peak 365 MB working set (cgroup peak 374 MB); area loads 275–329 MB. No OOM kill, no
    restart.
  - Each of 3 area selections loaded its terrain with the orthophoto texture. Google Maps cases 15/15.
- Render serves commit 0c2313c: `/healthz` engine 5.1.0, raster terrain and auto-continue on,
  `dem_repositories_configured` 1, Maps off, 83 MB at idle, 0 OOM kills.
- CI run 48270068759 (commit 5ed0770, docs only; same code) **failed** in `memory`: "the terrain is not drawn
  in the 3D view".
  - Generate skipped the overview. Its memory check asked for twice a full 400 × 400 grid, 51 MB of
    headroom; headroom is 420 − used − 32 (GDAL cache) − 24 (reserve). With about 313 MB or more in use, that
    failed, although the real grid (about 400 × 262 cells) needed about 17 MB. The green run had been just
    under that line.
  - The run reported `PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE`, but its reason was only
    "DEM COLLARS_ONLY".
  - Fix:
    - the overview's memory need is its actual grid, and with too little headroom its cells are made coarser;
    - a memory stop is `RESOURCE_LIMIT` with the figures;
    - explicit terrain stage statuses (`RESOURCE_LIMIT`, `UNSUPPORTED_RUNTIME`, `FAILED`) carry the terrain
      message as their reason;
    - a valid DEM whose terrain was not read names that reason.

- CI run 48272895809 (commit 17206ab, the fix): `test`, `docker` and `memory` green; Render serves 17206ab
  (engine 5.1.0).

**Not verified.** The fix has not been checked against the real project: that needs a signed-in production
run. Production terrain success is **not** claimed. On that run, check the *Primary DEM* panel (decision and
first failed check), the collar elevation table and the budgets.

## v5.0 — One click: the project's own DEM + orthophoto, automatic continuation, Google Maps optional (2026-12-09, engine 5.0.0)

**Request.** Return to the project's DEM and orthophoto instead of Google Maps. One link and one *Generate*
should produce the complete geological 3D model, shown progressively, with no Continue / EPSG / terrain
clicks in a normal valid import. The v4.8/v4.9 protections stay: memory budget, compact tables, Drive
stability, OAuth renewal, session recovery, early CRS, confirmed-CRS application, per-panel errors,
completeness, QA/QC and diagnostics.

**Defaults changed.**

| Setting | v4.9 | v5.0 |
|---|---|---|
| Raster terrain (`config.raster_terrain()`, env `NGM_RASTER_TERRAIN`; old name `NGM_LEGACY_RASTER_TERRAIN` still read) | off | **on** |
| Automatic continuation (config `auto`, env `NGM_AUTO_CONTINUE`) | — | **on** |
| Google Maps (`NGM_GOOGLE_MAPS_ENABLED=1` + key) | on with a key | **off**, even with a key; never required |

`/healthz` adds `raster_terrain`, `auto_continue` and `maps.enabled`. `render.yaml` declares
`NGM_DEM_REPOSITORY_URLS` and `NGM_PROJECT_ALIASES` again (`sync: false`, values only in Render).

**One coordinated job (`dashboard/server.Job`).**
- After each engine step the job publishes the model (progress phase `partial`), frees memory and picks the
  next step (`_next_step`):
  - *continue* while table files are waiting. Only those files are read, never one twice (tested by
    counting fetches per file).
  - *terrain* (or *crs* when rasters are off) when a confirmed collar CRS differs from the model's. The same
    run applies it.
  - one *terrain* retry when terrain did not finish.
- Each step gets memory admission, a renewed Google token and its own deadline within the overall run time.
- Bounds:
  - `max_batches` 12, `terrain_retries` 1, `run_minutes` 60;
  - `NO_PROGRESS` when a batch reads no file;
  - memory refusal, expired sign-in, cancel and session end each stop the run with a reason.
- A failed follow-up never replaces the last good model.
- `continue_update` / `terrain_update` take a `crs_provider`, so a CRS confirmed during a batch is applied
  before that batch builds its model.
- Manual *Continue* / *Retry terrain* moved to *Advanced options*. The page shows 7 progress steps (MN/EN)
  and, when a run stops, the reason, the files still waiting and a Continue link.

**Coordinates, early and with evidence.**
- When the collar table states no CRS, the precheck runs after the collar tables are read and before pXRF.
  It reads the header only (CRS + bounds, range requests, ≤ 16 MB / 20 s) of up to three candidate DEMs:
  repository name matches first, then project DEM / DSM, then the orthophoto.
- It counts the collars inside each footprint when read in that DEM's CRS. The page offers and pre-fills
  that EPSG with the basis stated ("a numeric check, not evidence of the collar survey's CRS"). It is never
  applied without the user, and never taken from a file name.
- A stated or confirmed CRS skips the precheck. A raster-free deployment reads no header.

**Terrain (`terrain/build.py`).**
- *DEM choice.* When several projects match by name, the DEM with the most collars on valid cells in a known
  collar CRS is chosen automatically (`NOT_SELECTED_AUTO` for the others). A true tie stays a user choice.
- *Selection reasons.* The terrain report lists for each raster used: name / footprint / folder basis,
  content role, CRS alignment, collars inside and valid, resolution, vertical check and layout (with
  `cog_required`). The page shows them in *Selected rasters and why*.
- *Optimised copy.* A tiled-with-overviews copy beside a striped original (same stem + `_COG` / `cog` /
  `optimised`) is read instead (`SUPERSEDED_BY_OPTIMISED`). An approved COG prepared in the cloud is
  therefore picked up with no setting.
- *Collar elevations.* When the collar table has no measured elevation at all, the vertical status is
  `NO_SURVEYED_COLLARS`: every collar takes the DEM's vertical reference (`DEM_DERIVED`, labelled an
  estimate, not survey-grade), so no datum is mixed. With measured collars the v4.6 vertical check still
  applies: an offset DEM fills nothing.
- *Orthophoto.* It must be RGB/RGBA content. FeOx / index / thematic / geological rasters are derived
  products. An ECW is `DRIVER_UNAVAILABLE` with the GeoTIFF/COG it needs; a GeoTIFF equivalent is used, and
  otherwise the DEM is shown without an image. No image is invented and Google imagery is never used.
- *Aliases.* Project aliases come only from env `NGM_PROJECT_ALIASES`: hints that still need verified
  coverage, never written in the repository. Name matching handles Mongolian vowel variants (ө/ү → u) and
  Cyrillic ↔ Latin.
- *Area terrain.* Selecting an area in the filter loads its finer terrain when that area's collar group is
  not loaded yet.
- *Striped DEM, per-area windows (defect found by the first v5.0 CI run).* The CI benchmark uses a 1.3 GB
  striped DEM without overviews and three separate areas, and gave `FLAT_ONLY`: the orthophoto lay flat,
  with no DEM geometry.
  - Cause: an area window's full-width read was estimated at 245 MB, which fit the remaining read budget,
    so it was read whole. GDAL's read-ahead fetched 314 MB and exhausted the budget midway. The error
    surfaced as a generic `RasterioIOError`.
  - v4.8 never met this: its one project-wide window was always over budget and therefore row-sampled.
    Real projects with separate areas would have hit it.
  - Fix:
    - a striped window above `terrain.striped_full_read_max_mb` (64 MB) is row-sampled even when it fits
      the budget;
    - the estimate gets a margin for read-ahead (`read_estimate_margin` 1.35);
    - a limit hit inside a GDAL read is reported by its own code (e.g. `READ_BUDGET_EXCEEDED`).
  - The same scenario run locally: terrain `READY` at Generate and for all three areas. The DEM was
    row-sampled (265 of 12,074 window rows), reading 66 MB instead of 314 MB.
- *Area loads within 512 MB (defect found by the second v5.0 CI run).* After a successful Generate, every
  area selection was refused with `MEMORY_BUDGET`. The server log showed `need_mb=158.5 used_mb=262.4
  hard_mb=420`.
  - Cause: an area load rebuilt the whole drillhole model from the packed value tables (856,800 values),
    next to the model already loaded. Loading another area's terrain does not change that model: the
    collars, collar CRS and DEM elevations stay the same, because the first terrain run samples every collar.
  - Fix (`engine.area_reuse`, `_with_terrain`):
    - an area load unpacks the collar table only, reads that area's terrain and reuses the loaded model;
    - the summary, discovery checklist and report sections 1 and 7 are refreshed;
    - the server admits it with `memory.terrain_area_job_mb` (80 MB) on the same `area_reuse` answer.
  - Edge cases:
    - DEM values at collars that the model does not have yet → full rebuild, admitted like any rebuild. If
      that is refused, the model keeps its elevations and the terrain report says so.
    - A collar CRS confirmed during the load → full admitted rebuild.
    - A failed area load leaves the loaded model and its terrain unchanged.

**Tests (all synthetic).**
- New `tests/test_one_click.py` (12):
  - every batch read once, and the result equals the unbatched result;
  - `NO_PROGRESS`, `MAX_BATCHES` (then manual Continue), `RUN_TIME_LIMIT`, and switched off;
  - CRS confirmed between steps and during a batch; an equal CRS is not rebuilt;
  - terrain retried once and bounded.
- New `tests/test_v5_terrain.py` (18):
  - automatic DEM choice, true tie, optimised copy;
  - no surveyed collars, offset DEM;
  - ECW + GeoTIFF, ECW only, FeOx;
  - name variants, Mongolian vowels, env aliases;
  - early footprint evidence: offered, not applied, skipped with a stated CRS, off without rasters;
  - striped per-area windows row-sampled, and a budget hit inside a GDAL read reported by its code. Both fail
    on the first v5.0 commit.
- New `tests/test_area_reuse.py` (8):
  - an area load unpacks the collar table only, never calls the model build, and returns the same model
    bytes with more terrain;
  - a second load chains from it; a full retry, a CRS or a DEM choice still rebuild;
  - new DEM elevations → admitted rebuild, or refused → elevations kept with a hint;
  - a CRS confirmed during the load; a failure keeps the model; the report refresh is exact;
  - the server's estimate follows `area_reuse`.
- Updated for the new defaults: `test_google_maps`, `test_raster_free`, `test_server`, `test_security`
  (Blueprint keys).
- `/healthz` → `server.commit`: the short hash of the deployed commit from Render's `RENDER_GIT_COMMIT`
  (a hex hash only, otherwise `null`). A deployment can then be verified rather than inferred from a
  restart time.
- Local regression, Windows, Python 3.12, two test files per run: **540 passed, 4 skipped** (544 collected). The skipped
  tests are real-Drive / platform-only.
- Real browser (Edge, local, synthetic workload: 75 holes, ~160 table files, 15,300 readings × 56 elements,
  every 6th collar without RL, no stated CRS, in-memory DEM, RGB orthophoto GeoTIFF + ECW). Read budget
  forced to 6 s so the import must continue in batches:
  - **One Generate, no further click.**
    - The early prompt appeared at 5.6 s, pre-filled with EPSG:32649 from the DEM footprint. Once
      confirmed, the model carries `CONFIRMED_BY_USER`.
    - The import continued by itself: 1–6 batches depending on read speed, 0 files waiting.
    - 15,300 / 15,300 readings, 75 / 75 holes.
    - Terrain `READY` and drawn, orthophoto applied as texture, ECW reported as needing a GeoTIFF/COG,
      DEM-derived elevations for the collars without RL.
  - **Area selection.** With the three areas as separate terrain groups (`--cluster-m 1000`), selecting
    the two areas not loaded yet loaded their terrain automatically; the third was already loaded by the
    Generate.
  - **Optional map.** `tests/bench/maps_browser.py` passed 15 / 15. A new case checks that with a key but
    without `NGM_GOOGLE_MAPS_ENABLED` the page has no map control and makes no Google request.
- Timing (local laptop). Each batch costs its read budget plus 20–35 s to rebuild and publish the model:
  6 batches took 218 s, 1 batch 43 s. The 6 s read budget exists only to force batching; production keeps
  `read_tables.budget_s` 240 s, so a normal project needs one or two batches.
- Memory is measured only in the container: the CI `memory` job runs the same one-click workflow under
  `--memory=512m` with the 1.3 GB striped DEM. Results of CI run 48250045521 (commit 6c940ec, Chrome, all
  jobs green):

  | Step | Result | Seconds (page) | Peak used MB (RSS / cgroup) |
  |---|---|---|---|
  | Generate once (no further click) | `SUCCESS`, terrain `READY`, 15,300 / 15,300 readings, 75 / 75 holes, 12 DEM-derived collars | 34.3 | 370.3 / 329.3 |
  | Area 0 selected (not loaded yet) | terrain loaded by the selection; server job 0.7 s | 7.3 | 302.6 / 265.4 |
  | Area 1 selected (loaded by Generate) | nothing to load | 5.0 | 280.6 / 232.9 |
  | Area 2 selected (not loaded yet) | terrain loaded by the selection; server job 0.9 s | 7.5 | 280.6 / 235.0 |

  - Baseline 177.5 MB; whole-run cgroup peak 375.1 MB (soft 380 / hard 420 / limit 512).
  - OOM kills 0, restarts 0, boot ID unchanged.
  - Orthophoto applied as texture; ECW `DRIVER_UNAVAILABLE`; early CRS confirmed (`CONFIRMED_BY_USER`).
  - The 20 s read budget was enough on the runner, so the import finished in one batch there. Batching was
    exercised locally with a 6 s budget (above).
  - `maps_browser`: 15 / 15 cases.
  - The previous run (48246214567, commit c56d856) refused all area loads (the defect above); the run before
    it (48241683424) gave `FLAT_ONLY` (striped windows).

**Source requirements for the real project.**
- **DEM repository link.** During the v5.0 work `/healthz` on Render showed `dem_repositories_configured: 0`.
  After the v5.0 deploy it shows `1`, so the link is set in Render → Environment → `NGM_DEM_REPOSITORY_URLS`.
  The Blueprint declares the key again (`sync: false`), so the value stays in Render. The project folder's
  own DEM / orthophoto are found without it.
- **Large striped DEM (e.g. 1.3 GB LiDAR export).** It is read row-sampled within memory. A Cloud-Optimised
  GeoTIFF copy (`gdal_translate -of COG … <DEM>_COG.tif`, `docs/operations.md`) gives windowed,
  overview-based reads. The conversion must run in an authorised cloud environment, and adding the file to
  Drive needs the data owner's approval. The dashboard never writes to Drive.
- **Orthophoto.** An RGB GeoTIFF/COG. ECW needs an ECW-enabled GDAL for the conversion, under the same
  approval.

**Not verified (real data).**
- The signed-in production run on the real project: DEM metadata (layout, overviews, vertical datum), the
  orthophoto format, the early CRS evidence and the one-click run. Production success is not claimed until
  it is done.
- The discrepancy between the 76 and 19 hole IDs. The completeness audit lists every discovered ID with its
  category (verified / planned / historical / duplicate / unverified / no pXRF / no elevation). The
  explanation needs that run, and no count is hardcoded.
- The CI secret `NGM_CONFIDENTIAL_TERMS` is still missing.

## v4.9 — Google Maps in the browser, no Drive DEM / orthophoto, confirmed CRS fix (2026-12-09, engine 4.9.0)

**Reported in production (v4.8).** The collar CRS EPSG:32649 was confirmed early and accepted, but the
loaded model showed `CRS UNKNOWN` and the page said the model could not be loaded (memory 231 / 512 MB, so
not a memory refusal).

**Root cause (two defects, both reproduced).**
1. *Server: the confirmed CRS never reached the model.* The engine reads a CRS confirmed during the import
   in two places. The first is just before normalisation. The second (v4.7/v4.8) was only inside the
   terrain stage, and that stage runs only when terrain candidates exist. A CRS confirmed while the tables
   were normalised or the model was built therefore stayed in the session as "accepted" while the model
   kept `UNKNOWN`. Without terrain candidates (always the case from v4.9) it was never applied.
   `tests/test_raster_free.py::test_crs_confirmed_after_the_early_check_reaches_the_model[normalise]`
   fails on the v4.8 logic and passes now.
2. *Page: one failing drawing step made the whole model "not loaded".* `loadModel` treated every exception
   as a load failure, including drawing errors in a single panel. Example: `Math.min(...array)` raises
   `RangeError` on a large array, such as a terrain mesh. The pending-CRS follow-up after a run was then
   skipped as well.

The server log cannot show which of the two the production user hit: v4.8 logged no step of the page's
load. That is now logged (below).

**Fix.**
- The engine applies a CRS confirmed at any point before the model is built (`engine._apply_late_crs`).
- A CRS confirmed later, while the model is being built, is returned with the run (`crs_pending`). The page
  then rebuilds the model from session memory with it: new job kind `crs`, no Google Drive request, no file
  re-read. The confirmed CRS stays in the session mapping for every later operation (Continue, refresh,
  rebuild). A CRS corrected by the user replaces the previous one and is never mixed with it.
- The page loads the model step by step. Each panel draws inside its own guard, so a failed panel is
  reported and the model stays. `Math.min/max(...array)` spreads are removed.
- A load failure names the step, the endpoint, the HTTP status, the server's error code and a diagnostic
  ID, with an action. `POST /api/client-error` logs one line of fixed tokens only: step, kind, endpoint
  name, HTTP status, exception class and code. Free text is rejected, the log has no message text, and
  reports are limited to 50 per session.

**Raster terrain removed from the normal workflow.**
- `terrain.legacy_raster_enabled: false`, overridable with env `NGM_LEGACY_RASTER_TERRAIN=1`.
- By default the import lists no DEM repository and reads no DEM, orthophoto, ECW or GeoTIFF (not even its
  metadata). It builds no raster mesh and runs no GDAL start-up probe. `NGM_DEM_REPOSITORY_URLS` is ignored.
- Terrain status is `DISABLED`. The discovery checklist shows a "Map (Google)" step instead of DEM /
  orthophoto / terrain, so they are never reported as "missing".
- `POST /api/terrain` answers `409 LEGACY_TERRAIN_DISABLED` without touching the model. With a CRS it
  runs the `crs` rebuild.
- The legacy code is unchanged and isolated; the existing tests run it (`tests/conftest.py` sets the
  switch on for them).

**Google Maps (browser only).**
- *Server:* `src/ngm3d/geo/wgs84.py` converts collar coordinates and the surface projection of each hole
  trace to WGS84 with pyproj (PROJ). It accepts any horizontal EPSG code: tested 32646–32649 and 4326, none
  hardcoded. A position outside the CRS's area of use (0.5° margin) is reported (`OUTSIDE_CRS_AREA`) and
  never moved. Without a stated or confirmed EPSG nothing is placed (`CRS_REQUIRED`, form in the map pane).
  `GET /api/map` serves only positions, Z, Z status and trajectory mode per hole; no pXRF value.
- *Page:* Maps JavaScript API loaded on demand with env `NGM_GOOGLE_MAPS_API_KEY` (browser key, served to
  signed-in users only).
  - View modes: geological 3D, satellite (default) / hybrid map, split, Google 3D.
  - Collars are drawn by the page as its own markers, coloured by the selected element's hole maximum under
    the current filters, with names and an open marker where Z is unknown. Hole traces, area bounds
    (click = area filter) and legend.
  - Selection is synchronised both ways (map click ↔ geological focus) and the map pans to a hole selected
    in the 3D viewer.
  - Map type, zoom, camera, element and filter changes restyle the map only: no request, no rebuild.
  - Errors are shown in the map pane only and never touch the model: missing key, refused key
    (`gm_authFailure`), load error, timeout, CSP block (listed), Google 3D unavailable.
- *Privacy:*
  - The user confirms once per project and session that showing the project location on Google Maps is
    authorised. Nothing is requested from Google before that.
  - No drillhole name or geological value is given to the Maps API objects; Google 3D markers carry no
    names.
  - The page's referrer policy sends Google the origin only. The CSP is nonce-based (`strict-dynamic`) when
    a key is configured, and unchanged otherwise.
- *Elevation (`MEASURED` / `GOOGLE_ELEVATION_ESTIMATED` / `UNKNOWN`):*
  - Estimates only on the user's request, in batches of 256 positions; only the unknown collars are sent
    unless the user asks for a comparison.
  - Kept in the page's memory only: never posted to the server, never stored, never used in the 3D model.
    Measured values are never replaced.
  - Labelled not survey-grade. The vertical datum is not assumed (no Baltic 1977 assumption), so the
    absolute 3D model never mixes it with project elevations. The optional comparison with measured collars
    shows an indicative median offset only.
- *Google 3D, investigated:*
  - Google's billing documentation lists it as "3D Maps in Maps JavaScript API" (SKU Immersive Maps).
  - Google states that where no photorealistic 3D mesh exists it shows satellite imagery draped over
    terrain. Its 3D overview example loads the `beta` channel; the dashboard uses `weekly` by default and
    `NGM_GOOGLE_MAPS_VERSION` can change it.
  - When the 3D library or element is missing, fails or never becomes steady (30 s), the page falls back to
    the 2D satellite map automatically.
  - Overlays are clamped to the ground surface (collars and trace projections). Underground geometry is
    never drawn there: Google's absolute altitude is EGM96 / mean sea level while the collars use the
    project datum. The geological 3D pane stays the underground model.
  - **Not verified at the project location**: that needs the real key and a signed-in run.
- *Setup and cost:* `docs/google_maps_setup.md`. Official prices read on 2026-12-09:
  - Dynamic Maps: 10,000 free map loads / month, then USD 7.00 / 1,000.
  - Immersive Maps (3D): 5,000 free, then USD 7.00 / 1,000.
  - Elevation: 5,000 free, then USD 5.00 / 1,000.
  - These free caps replaced the USD 200 credit on 1 March 2025.
  - The guide also covers quotas, budget alerts and key restrictions. No paid service was activated and
    the hosting plan is unchanged.

**Tests.**
- New: `tests/test_raster_free.py` (10), `tests/test_google_maps.py` (11), `tests/test_wgs84.py` (12).
- Every existing test file passes unchanged, apart from `/healthz` gaining two keys.
- `tests/bench/maps_browser.py` runs the page in a real browser. The Maps JavaScript API is replaced by a
  local stub (`tests/bench/google_maps_stub.js`), so nothing reaches Google and no key is needed. 15 cases
  passed locally in Edge: missing key, consent before any Google request, privacy of what is handed to the
  API, synchronised selection, missing elevation, elevation estimate and quota/denied errors, map type /
  element changes without a rebuild, Google 3D surface overlays, 3D missing / rejected / silent → 2D
  fallback, refused key, load error + retry, and session continuity after a reload.
- CI job `memory` now runs raster-free under `--memory=512m`:
  - Import of the synthetic workload with EPSG:32649 confirmed during the import (the production case),
    Continue, consent, then map type / element changes.
  - It fails on a model without the confirmed CRS, a map not drawn, a rebuild on a map change, an OOM kill,
    a restart or a peak ≥ 480 MB.
  - The same workflow passed locally in Edge: the model carries `CONFIRMED_BY_USER` EPSG:32649, terrain
    `DISABLED`, 75 / 75 collars on the map, 15,300 / 15,300 readings and no external request. The memory
    figures are measured only in the container.
  - CI run 48225821705 (commit fbd78c0), deployment image under `--memory=512m` in Chrome, synthetic
    workload (container working set):

| Step | Start, MB | Peak, MB |
|---|---|---|
| Server idle (with the benchmark's own fixture files) | 127 | — |
| Import: ends PARTIAL at the 8 s read budget (11,730 readings); EPSG:32649 confirmed during it | 127 | 288 |
| Continue processing → 15,300 / 15,300 readings; model CRS `CONFIRMED_BY_USER` EPSG:32649 | 265 | 308 |
| Split view, consent, 75 / 75 collars and 75 traces on the map, map type and element changes (no rebuild) | 244 | 244 |

  - Container `memory.peak` for the whole workflow: **308.8 MB** of 512 MB (v4.8 with terrain: 332.8 MB).
    `oom_kill` 0, 0 restarts, boot ID unchanged, no request left the runner.
- The same CI run caught two layout defects that the local runs had missed: the 3D pane's info box
  covered the consent button in split view, and the `docker` job still expected raster capability by
  default. Both are fixed. The info box and the navigation hint now stay inside the 3D half, and the map
  notice scrolls. The `docker` job checks the raster-free default, pyproj / PROJ inside the image, and
  the legacy raster runtime with the switch on.
- CI run 48228707390 (commit 1f13627) passed all three jobs:
  - `test` and `docker` passed.
  - `memory` repeated the workflow: container peak 299 MB of 512 MB, `oom_kill` 0, 0 restarts.
  - The browser suite then passed 15 / 15 cases in Chrome with no external request.
- Render serves engine 4.9.0 with raster terrain off and the map not configured (no key set yet). The
  instance idles at 83 MB, `oom_kills` 0.

**Not verified.**
- The authenticated production run on the real project. The real project's success is not claimed until
  it is done.
- Google 3D at the project location (needs the key).
- The CI secret `NGM_CONFIDENTIAL_TERMS` (still missing).

## v4.8 — Instance restart diagnosis, container memory budget, memory-safe terrain (2026-12-08, engine 4.8.0)

**Reported in production (v4.7, diagnostic 07079448).** A signed-in run: sign-in, early check
(collar CRS unknown, 2 DEM candidates), drillhole model, `PARTIAL_SUCCESS` (stage B stopped at
its time budget) - then, three minutes later, Render restarted the instance and the server started
with a new boot ID; the session and model were gone. The run's diagnostic reported RSS 389.5 MB,
peak 495.9 MB on the 512 MB instance. Stage B: 678.6 s (165 downloads; sheet rows 144.7 s,
download 204.2 s, normalisation 71.1 s, QA/QC + dedup 65.4 s, header 51.8 s, open workbook 38.3 s,
serialisation 27.0 s).

**Restart cause - what is and is not established.** An out-of-memory kill is the leading
hypothesis, **not confirmed**: Render's *Events* / *Metrics* (which state "Out of memory" for an
OOM restart) were not available to this work, and v4.7 logged no memory between runs. What the
code shows: a production-scale synthetic workload (`tests/fixtures/workload.py`: 75 holes, ~160
table files, 15,300 readings × 56 elements = 857k values) made **v4.7's** drillhole pipeline peak at
about **400 MB of Python allocations** (tracemalloc), on top of the interpreter and libraries - so a
489 MB-class peak is reproducible from the pipeline alone. The main consumers were an all-object
long value table (a Python float per cell, a `DataFrame(dtype=object)` copy and filter copies),
QA/QC merging the whole value table and building a signature for every reading, statistics merging
the whole table, and a terrain / CRS / Continue step that unpacked the session tables and built the
model twice. The restart came three minutes after the run, i.e. while the user was looking at the
model or confirming the CRS / loading terrain - exactly the rebuild path. A sleeping free instance
does not fit (it sleeps after ~15 min without requests). A failed health check is less likely but not
excluded: `/healthz` is answered on its own request thread and never waits for a job, but a CPU-bound
job slows every thread of the process. **To confirm**: Render dashboard →
the service → *Events* at the restart time ("Out of memory (used over 512Mi)" or a health-check
failure) and *Metrics → Memory*; from v4.8 the log also has `memory state=…` lines before a restart
and `server start … oom_kills=…` after it.

**Changes.**
- *Container memory budget* (`ngm3d/memory.py`, config `memory`, env `NGM_MEMORY_{TARGET,SOFT,HARD}_MB`):
  the container's own cgroup (v2, else v1: working set = usage − inactive file cache, the figure an
  OOM kill is decided on; limit, `memory.peak`, `oom_kill` events) - not only Python allocations or
  RSS. Target 350 / soft 380 / hard 420 MB for 512 MB, scaled to a larger instance. A job, a table
  file and a terrain read start only when the **estimate** of what they need fits under the hard
  limit and the container is below soft - never merely because current use is below the limit
  (`admit`). A refused job answers `503 MEMORY_BUDGET`; the session and model stay. A background
  *memory watch* samples every 2 s, logs `memory state=…` on every change and every 30 s during a
  job, and stops a running job at its next step when the hard limit is reached (the drillhole model
  already shown is kept). `/healthz` → `memory`; the page header shows the boot ID and memory state.
- *Compact tables*: value labels (element, unit, flags, status) are categoricals (1–2 bytes per
  value), numbers float64, the original cell kept as its own object; values are built from integer
  codes per sheet; the raw table cells of normalised files are released; QA/QC builds signatures only
  for candidate duplicates and computes statuses as codes; statistics work on codes and positions;
  the JSON payload is streamed into gzip (same text). Session-packed tables keep categoricals as
  codes and mostly-numeric object columns as float arrays (8.6 MB instead of 13.3 MB for the workload).
- *Rebuilds*: a terrain retry builds the model once (v4.7: twice) and reuses the session's packed
  tables; Continue releases the restored tables after merging; packing happens before the model is
  built, never on top of it.
- *Memory-safe terrain*: GDAL block cache 32 MB, range cache 24 MB, terrain memory limit = the hard
  budget. A striped DEM without overviews whose window does not fit the read budget is now read
  **row-sampled** - only the strips the coarse grid needs, in 64 KB ranges, admitted only when that
  estimate fits (the 1.3 GB benchmark DEM: 195 of 9,612 window rows). Otherwise `WINDOW_TOO_LARGE`
  with the exact COG command. The whole DEM is never downloaded; collar elevations are sampled
  first; nothing is fabricated.
- *Container*: `MALLOC_ARENA_MAX=2` (glibc otherwise keeps one arena per thread and freed memory
  stays charged to the container).
- *Restart reporting*: the page distinguishes server restart (boot ID changed; RAM-only data
  cannot survive it), session expiry, Google re-authentication and memory budget refusals. The
  session timeout was not increased.

**Measured (synthetic workload, local, Python allocations by tracemalloc).**

| | v4.7 | v4.8 |
|---|---|---|
| Full import, peak | ~402 MB | ~150–165 MB |
| Continue after a partial import, peak above the loaded model | — | ~150 MB |
| Terrain retry, peak above the loaded model | — (model built twice) | ~125 MB |
| QA/QC / serialisation time | 3.4 s / 3.8 s | 1.5 s / 2.6 s |
| Packed session tables | 13.3 MB | 8.6 MB |

The model, statistics, QA/QC and audit output are identical to v4.7 for the synthetic fixtures
(compared field by field; timings differ). The browser workflow (`tests/bench/browser_workflow.py`)
passed locally in Edge on the 1.3 GB striped DEM: partial import → EPSG confirmed during the
import → Continue → 15,300 / 15,300 readings → terrain READY → two more area loads → same boot ID.

**Container benchmark (CI job `memory`).** The deployment image runs with `--memory=512m
--memory-swap=512m` through the same workflow in Chrome; the job fails on an OOM kill, a restart,
a lost reading, terrain not READY or a working-set peak ≥ 480 MB, and prints per-step peaks,
`memory.peak` and `memory.events`. CI run 48061565700 (commit 82f9d6a), synthetic workload, 1.3 GB
striped DEM read row-sampled:

| Step (in Chrome) | Start, MB | Peak, MB (process RSS) | Peak, MB (container working set) |
|---|---|---|---|
| Server idle (with the benchmark's own fixture files) | — | 128 | 104 |
| Import - ends PARTIAL at the 8 s read budget (8,976 readings); EPSG confirmed during it | 129 | 282 | 227 |
| Continue processing → 15,300 / 15,300 readings, terrain READY (12 collars DEM-derived) | 285 | 352 | 299 |
| Terrain of area 1 / 2 / 3 (rebuilt from session memory) | 301–313 | 335–352 | 293–303 |

Container `memory.peak` over the whole workflow **332.8 MB** of 512 MB (below the 350 MB target);
`oom_kill` 0, OOMKilled false, 0 restarts, boot ID unchanged, every job admitted by its estimate.
(The first CI run, without a partial import, peaked at 375 MB.) The production instance after the
deploy: idle container working set 63 MB, `oom_kills` 0.

**Hosting options (no change made - a plan change needs the owner's approval).**
- *A - stay on Render Free (512 MB) with the v4.8 budgets.* No cost. The budget refuses or stops
  work before the instance is killed, so the worst case is a "memory budget" message instead of a
  restart. Limits: the instance still sleeps after ~15 min without requests (the model is lost);
  very large seasons may need more *Continue* steps or a hole filter; one job at a time.
- *B - a larger paid instance (e.g. Render Standard, 2 GB).* The budgets scale with the container
  limit automatically (no code change); larger imports and terrain grids fit in one run and the
  instance does not sleep. Limits: monthly cost; sessions still live only in memory, so a deploy or
  restart still loses them (zero persistence by design).

**Not verified.** The restart cause in production (Render Events), and a signed-in production run
of v4.8 on the real data - the real-data issue is not resolved until that run succeeds.

## v4.7 — Session stability, sign-in recovery, DEM-first CRS (2026-12-08, engine 4.7.0)

**Reported in production (v4.6).** After an import and *Continue processing*, confirming EPSG
and loading terrain asked for Google sign-in again; after signing in, the model was gone and the
15–20 minute import had to be repeated.

**Root cause - what the code shows (v4.6), and what is not confirmed.** Every one of these three
paths produces exactly that sequence:
1. *Google access token lifetime.* Sign-in requested `access_type=online` (no refresh token).
   Google's access token lives 1 hour; `connector_for` then answered `AUTH_EXPIRED` (401) to any
   Drive step - here, the terrain step after EPSG confirmation. An import + Continue + review
   easily exceeds one hour after sign-in.
2. *Re-sign-in wiped the session.* `/auth/callback` always called `clear_data()` ("never carry a
   previous user's data across a sign-in") - also when the **same** account signed in again.
   Whatever expired, signing in again deleted the model. This is certain from the code.
3. *Process memory lost.* Sessions live only in the server process. The free Render instance
   sleeps after about 15 minutes without requests (looking at the 3D model sends none), and an
   out-of-memory kill restarts it; either drops every session. The 30-minute idle timeout was a
   fourth, smaller window.
Which of 1 or 3 triggered the production prompt is **not confirmed**: v4.6 logged neither the
reason a session ended nor process starts. v4.7 logs `session ended reason=…`, `server start
boot=…`, `sign-in ok recovered=…` and `token renewed` / `token renewal failed` (no identities),
and the page states the reason (`session_lost`).

**Changes.**
- *Session policy* (`dashboard/sessions.py`): idle timeout 120 min, maximum lifetime 8 h from the
  last Google sign-in, warning 10 min before the end - env `NGM_SESSION_IDLE_MINUTES`,
  `NGM_SESSION_MAX_HOURS`, `NGM_SESSION_WARN_MINUTES`. Only the user's own requests and page
  interactions (`POST /api/activity`, throttled to one per minute) renew the idle timeout; a
  running job never expires and its end counts as activity. Remaining time is shown in the
  header; the warning offers *Stay signed in* (idle) or *Sign in again* (lifetime).
- *Keep-alive* - while the page is open with a live session it calls `GET /api/heartbeat` every
  4 minutes. The heartbeat never renews the idle timeout (an inactive session still ends), but it
  keeps the free instance from sleeping while a model is being viewed. No plan change.
- *Google token renewal* (`dashboard/auth.py`): sign-in asks for offline access, so Google issues
  a refresh token (Google shows its consent screen at each sign-in). The refresh token stays in
  the session's server memory, is never sent to the browser or logged, and is revoked when the
  session ends (sign-out, idle, lifetime, eviction). Access tokens are renewed 5 minutes before
  expiry - also inside a running import (google-auth `refresh_handler`), so a long run does not
  stop at the 1-hour mark. A failed renewal is reported as `AUTH_EXPIRED`, never retried as a
  Drive error.
- *Same-account recovery* - an expired token no longer deletes anything (the model stays; Drive
  steps answer 401 with "Sign in again with the same account"). After Google verifies the account
  and the allowlist accepts it again, the **same** account keeps its session (also from a new
  browser session whose cookie was lost); the session ID is rotated, so an old cookie stops
  working. Another account never receives it: its sign-in clears the browser's session.
  A terrain / Continue step refused by the expired sign-in is resumed automatically after the
  same account signs in (`POST /api/resume`).
- *Server restart* - `/healthz` and `/api/session` report the process start (`server.boot_id`,
  `started_at`, `uptime_s`). A cookie the process never saw is reported as
  `UNKNOWN_TO_THIS_SERVER` with the start time; the page says that the model cannot be recovered
  because data lives only in temporary server memory. Ended sessions are remembered for a day as
  hash → reason only (no user, no data).
- *DEM-first CRS* - after listing, the central DEM repository is searched (listing only) and the
  collar / survey tables are read **before** the pXRF files; the page shows the collar CRS status,
  the repository DEM candidates and, when the CRS is not stated, the EPSG input. A CRS confirmed
  while the import runs (`POST /api/crs`) is applied before normalisation or, at the latest,
  before terrain; afterwards it re-runs terrain from session memory. It is kept in the session's
  request (never in Drive) and never taken from a DEM name.
- *Terrain-only steps* - EPSG confirmation, Load / Retry terrain and resumed steps use the packed
  session context: no drilling file is read again (tested).
- *DEM diagnostics* - the terrain report has `dem_diagnosis`: repository configured (env count;
  also `dem_repositories_configured` in `/healthz`), repository access, project names used, name
  match, raster metadata, collar CRS, coverage, partial reads / COG, used - and the first failing
  check as the reason, shown next to *DEM* in the terrain panel. Name matching also uses the
  project name entered under Options, folds accents (ö → o) and treats romanisation variants of
  the project name (same consonants, e.g. *Urguu* / *Orgoo*) as candidates that are used only when
  the collars fall inside them in a confirmed CRS. Footprint candidates are ranked by name
  similarity, not by file size (a large DEM is no longer the first one dropped).

**Tests.** `tests/test_session_recovery.py` (18): policy defaults and env overrides, a job longer
than the idle timeout, heartbeat vs activity, idle and lifetime warnings and ends, token renewal
during processing, connector renewal inside a run and AUTH_EXPIRED on failure, same-account
recovery with automatic terrain resume (no table re-read), recovery after a lost cookie (old
cookie rejected), cross-account rejection (other browser and same browser), sign-out releasing
session, context and tokens, idle expiry revoking tokens with its reason, server restart report,
CRS confirmed during the import applied before terrain (collar tables read before pXRF), CRS and
terrain retry without re-import, CRS posted while an import runs, unconfigured repository as the
stated reason, entered project name + romanisation variant, Cyrillic parent folder. Updated:
`/healthz` key set, `access_type=offline`.

**Not verified.** No signed-in production run of v4.7 yet. Whether the production prompt came from
the token (1) or a process restart (3) is shown by the v4.7 log lines / page message on the next
occurrence. RAM-only sessions cannot survive a restart - by design (zero persistence).

## v4.6 — Central DEM repository, collar CRS confirmation, large DEMs, depth completeness (2026-12-08, engine 4.6.0)

**Status of real data.** Nothing in this version was run on project data (cloud-only rule: real
data is read only by a signed-in user on Render). The properties of the project's LiDAR DEM
(EPSG, pixel size, vertical datum, size, internal tiling / overviews), the collar CRS evidence and
the investigation of the 76 discovered IDs are reported by the app in the signed-in run - they are
**not verified** until that run is made and its terrain report / audit is reviewed.

**Changes.**
- *Central DEM repositories* (`terrain/repository.py`) - deployment setting
  `NGM_DEM_REPOSITORY_URLS` (Render env, comma separated; `terrain.repositories` stays empty in the
  public config). The user still enters one link. Stage D lists each repository read-only (rasters
  and sidecars only, one folder per request, never treated as empty when a listing fails) and keeps
  the project's rasters: **by name** (the linked folder, up to 3 parent folders, the leading part
  of the drilling table names; normalised for case, separators, CamelCase and Cyrillic) or, only
  when no name matches, **by footprint** (at most 4 DEM-named rasters; one is used only if collars
  fall inside it in a confirmed collar CRS). Rasters named for different matching projects are
  `AMBIGUOUS_PROJECT_MATCH`: none is used until the user picks one (*Use this DEM*); the others
  become `NOT_SELECTED_BY_USER`. The repository report (searched / not accessible / incomplete,
  matched, footprint candidates, project names used) is in the terrain report.
- *Name claims verified* - EPSG, pixel size and vertical datum stated in a raster name are compared
  with the raster metadata (`name_check`: MATCH / MISMATCH / NO_CRS_IN_METADATA / NOT_IN_METADATA);
  a mismatch is reported, never corrected.
- *Collar CRS* - CRS evidence now also comes from collar / survey sheet headers and preambles,
  notes or metadata sheets (`crs_text`) and file paths / names (`EPSG32649`, `UTM49N`, `UTM zone 49`).
  A DEM's CRS is never applied to the collars because names match. When the collar CRS is unknown
  the report lists `crs_suggestions` (collars inside the raster footprint when read in its CRS,
  agreement with partial source text such as *UTM zone 49*) and the dashboard offers *Confirm this
  CRS* / *Confirm EPSG code*; the confirmation (signed-in user recorded) applies to this session's
  model only and re-runs terrain and DEM-derived elevations from session memory.
- *DEM-derived collar elevations* unchanged in principle: only after CRS + vertical checks,
  `Elevation_Source = DEM_DERIVED`, measured values kept and compared, holes outside coverage stay
  relative. Nothing is written to Drive.
- *Large DEMs* - every raster reports its layout (`COG_OR_TILED_WITH_OVERVIEWS`, `TILED_NO_OVERVIEWS`,
  `STRIPED_WITH_OVERVIEWS`, `STRIPED`, block size, overviews). A raster over `cog_hint_mb` (200 MB)
  without tiles + overviews gets `cog_required` and the exact `gdal_translate -of COG` command; a
  window that would need most of the file stops with `WINDOW_TOO_LARGE` before reading. Collar
  sampling reads single pixels at full resolution. Area terrain uses `target_cell_m` (3 m, never
  finer than the DEM); a coarse **overview** surface (~20 m, from raster overviews, masked under the
  detailed patches) shows the whole project. The whole raster is never downloaded or decoded.
- *Geological maps* - interpreted geological / lithological / structural maps
  (`terrain.geological_map_keywords`, file name or its own folder) are derived products: never
  orthophoto texture, never elevation.
- *Depth completeness* (Data QA/QC → Completeness by hole) - per hole: EOH, first / last measured
  depth, unique depths, expected spacing (only when >= 60 % of steps share one spacing), candidate
  missing depths (a gap that is a whole multiple of the spacing with regular steps on both sides),
  irregular gaps (any other unusual step - e.g. a change of spacing, never called missing data),
  invalid readings, readings beyond EOH, collar elevation and its source, placement
  (`ABSOLUTE_3D` / `RELATIVE_ONLY` / `NOT_PLACED`) and the data gap (no pXRF vs pXRF without collar
  coordinates / elevation).
- *Dashboard* - overview toggle, DEM choice, CRS confirmation, repository / layout / name-check
  report; MN + EN text.

**Tests.** `tests/test_dem_repository.py` (synthetic, in memory): name normalisation and matching,
name claims, configuration from env only, matching vs unrelated repository DEM, name-claim mismatch,
footprint fallback, unrelated DEM never used, inaccessible repository reported (and no "no match"
claim), ambiguity and user choice, CRS suggestion never applied then confirmed (DEM_DERIVED after
confirmation), CRS text in headers / notes / names, striped raster COG hint, area / overview cell
sizes, geological map not used as texture, spacing analysis, completeness columns, `/api/terrain`
input validation. Full suite: 431 passed, 4 skipped (confidential-terms check without the env value;
real-Drive tests without credentials).

**Open (needs the signed-in production run).** Set `NGM_DEM_REPOSITORY_URLS` in the Render
dashboard; run the import; review the terrain report (repository status, `name_check`, `layout` /
`cog_hint`, `crs_suggestions`) and the audit / completeness tables. If the DEM is reported
`cog_required`, the owner exports the COG next to it (command in the report). Render plan unchanged
(free, 512 MB) - an upgrade needs approval.

## v4.5 — Raster support on the server, drilling source selection, Stage B and memory (2026-12-08, engine 4.5.0)

**Production evidence (v4.4, signed-in import of the acquisition folder on Render).** Stage A
199.5 s; Stage B 676.4 s (427.1 s processing) and stopped at its budget with 257 table files not
read; C 16.5 s; D 17.2 s and G 22.4 s failed; peak memory 440.1 MB; 0 Drive errors. Terrain
reported *Raster support (rasterio/GDAL) is not installed on the server*.

**Root cause of the terrain error (confirmed on the live service).** rasterio *was* installed:
`/healthz` on Render returned `ImportError: libexpat.so.1: cannot open shared object file`. The
rasterio 1.5.2 manylinux wheel bundles GDAL 3.12.2, which links the system Expat library; the
current `python:3.12-slim` image no longer ships it. The engine turned every ImportError into
"not installed", which hid the cause.

**Changes.**
- *Raster runtime* — `Dockerfile` installs `libexpat1` and the image build fails unless
  `import rasterio` works. `terrain/capability.py` probes raster support in a child process at
  start-up (GDAL is not loaded into the server before a job) and reports `rasterio_available`,
  `rasterio_version`, `gdal_version`, `GTiff_driver`, `COG_read_support`, `ECW_read_support`,
  `terrain_enabled` and the exact import error (paths removed) in `GET /healthz`. A failed import
  is now reported as *installed but could not be loaded: <error>*, never as *not installed*.
  `python -m ngm3d.cli terrain-check` runs a smoke test on synthetic in-memory rasters: GeoTIFF and
  COG metadata, CRS, window read, NoData, overviews, RGB, and a DEM read through the Drive
  range-reader path with a DEM-derived collar elevation. CI job **docker** builds the Render image,
  runs `terrain-check` inside it with `--memory=512m`, starts the server in the container and
  checks `/healthz`.
- *Terrain outcomes* — every raster and the DEM / orthophoto categories carry one outcome:
  `NOT_SEARCHED`, `SEARCH_INCOMPLETE`, `NOT_FOUND` (only after a complete search with raster support),
  `FOUND`, `UNSUPPORTED`, `INCOMPATIBLE_CRS`, `OUTSIDE_COVERAGE`, `RESOURCE_LIMIT`, `UNREADABLE`,
  `LOADED`. Without raster support the rasters are listed by name (`RUNTIME_UNSUPPORTED`), and stages
  E–G report `UNSUPPORTED_RUNTIME`.
- *Drilling source selection* (`discovery/provenance.py`, keywords in `discovery.provenance`):
  before download each table file gets a dataset class from its folder path and name: `actual`,
  `actual_earlier` (an earlier field year than the latest year folder that has actual table files —
  derived from the folders, never configured), `planned`, `historical`, `derived` (processing /
  QA-QC / interpretation), `review` (delete / obsolete / superseded / old / backup — flagged, never
  imported). The default model reads `actual`; other datasets are listed with their reason
  (`NOT_SELECTED_DATASET`, `REVIEW_FLAGGED`) and can be selected per run. Planned collar tables are
  read for hole IDs only (`collar_planned`); a planned survey is `survey_planned`, never a downhole
  measurement. Equivalent exports (same folder and name as .xlsx / Google Sheet / .xls / .csv) are
  read once (`EQUIVALENT_EXPORT`); option *equivalent exports* reads them all (reading-level dedupe
  keeps one copy; repeats are kept).
- *Collar priority* — collar register (one table for several holes, outside hole folders) before a
  measured collar survey (hole or collar-survey folder) before other collar tables; conflicts are
  reported (`COLLAR_CONFLICT`, audit `Duplicate_ID`).
- *Hole audit* — `Hole_Class`: `VERIFIED_DRILLED` / `PLANNED` / `HISTORICAL` / `UNVERIFIED`, plus
  `Duplicate_ID` and the reason `other_dataset_only`. Source files are never changed or deleted.
- *pXRF classification* — element columns are not enough: a pXRF table needs measured values
  (≥ 2 numeric element values in a row) and a hole / sample / depth reference, and is not a geology
  log or sampling sheet without instrument evidence (pXRF name, instrument profile, instrument
  columns, error / LOD columns). The reason is shown per sheet (`not_pxrf`). Measured values
  without a recognised reference column stay a schema-mapping question (missing Hole_ID / Depth_m).
- *Integrated pXRF tables* (names like integrated / consolidated / compiled / master) are read first.
  They replace the original per-hole files only when **validated**: one original file per covered
  hole (up to `integrated_sample_files`) is read and every reading must be in the integrated table
  (hole, depth, element values ±1 %). Then the other originals of covered holes are listed as
  `COVERED_BY_INTEGRATED`, not read. If any sampled reading is missing, every original is read.
  Holes the integrated table does not cover are always read. Option *raw files* disables this.
- *Stage B* — time is measured per part (download, open workbook, sheet rows, header detection,
  classification, normalisation, QA/QC + dedupe, coordinates, serialisation) and shown in
  *Performance by stage* and a `stage … key=B breakdown` log line. Chart / pivot / lookup /
  instruction sheets and sheets without drillhole columns are skipped and listed. A time-budget stop
  inside a file drops that file's partial tables (the file is `NOT_READ_TIME_BUDGET`, read whole
  later). Raw table grids are released right after normalisation (before terrain).
- *Continue processing* (`POST /api/continue`, button in the page) reads only the selected files a
  run did not reach (time or memory budget) and merges them into the session's model; files already
  read are never read again; the session's packed tables are used (memory only). It also works when
  the read stage stopped before any model existed (`READ_INCOMPLETE`, no misleading "confirm the
  schema").
- *Terrain memory budget* (`terrain.memory_limit_mb` 470, GDAL cache 64 MB and a 24 MB reserve
  counted): before terrain grids are allocated the process memory is measured; the grid is reduced
  to fit the headroom, or terrain is not read and the exact numbers are reported (`RESOURCE_LIMIT`)
  instead of an out-of-memory kill that would also lose the drillhole model.
- Unchanged: Drive connector request shape, OAuth read-only scope, zero persistence, renderer,
  single URL, job limit 20 min, Render plan (no upgrade).

**Verified.** Local test suite (synthetic data only, small batches) — see *Tests* below; CI and the
Render deployment are listed in the delivery report of this version. **Not verified:** a signed-in
production import with real terrain on the server. The real terrain model is not claimed complete
until that import displays it.

**Remaining real-data blockers.** (1) A signed-in import of the acquisition folder must be run on the
deployed 4.5.0 service to confirm that DEM / orthophoto are found, read and displayed, how many of
the files Stage B previously did not read are now excluded by selection, and the peak memory with
terrain. (2) The `NGM_CONFIDENTIAL_TERMS` CI secret is still missing, so the confidential-term check
is skipped in CI.

## v4.4 — Targeted discovery, progressive loading, stage budgets (2026-12-08, engine 4.4.0)

**Production evidence.** v4.3 imported the drilling folder signed in on Render (295 folders,
1,812 items, 208 files, 24 holes, 15,045 readings, no Drive errors). The acquisition folder
stopped at the 20-minute job limit (diagnostic ID `709828cd`) without a model. The Render log
lines for that ID (`run diag=709828cd`, `process … diag=709828cd`) were **not available to this
work** (Render logs need the owner's dashboard), so the stage it stopped in is inferred from the
code, not read from the log: v4.3 listed the **whole** acquisition hierarchy (priority, neutral
and other-topic folders, every drone photo folder page by page — 100 items per request, media
filtered after listing) and read Raw_Data tables **before** the drillhole model existed. A job
that ends in TIME_LIMIT without a model ran out of time in listing/reading, before `build_model`.

**Changes.**
- *Targeted discovery* (`discovery/targeted.py`): the linked folder is planned from folder names.
  A drilling folder (by name, or by content: collar/pXRF tables, pXRF/Collar sub-folders,
  hole-named sub-folders) is read as a whole; otherwise container folders are listed level by level
  (≤ 4 levels, ≤ 60 folders) to find *9. Drilling* (and equivalents: Drillholes, Өрөмдлөг…),
  terrain folders (*6. Drone*, DEM, Ortho, LiDAR…) and *0. Raw_Data*; other topics (Mapping &
  Sampling, Geophysics, Geochemistry, Laboratory, Trenching, reports) are named in the report and
  not entered; administration is never entered. No drilling folder → full scan (v4.3) with terrain
  folders deferred. Keywords are configuration (`discovery.targeted`); no project is named.
- *Progressive stages* A–G with **independent time budgets** (`stages` in `config/system.yaml`,
  `StageClock`): A drillhole discovery, B collar/pXRF (collar and survey tables first), C model
  publication, D terrain discovery (rasters only; a photo folder's further pages are not listed),
  E DEM, F orthophoto, G DEM-derived collar elevations. Each stage stops safely at its deadline and
  reports what it did not do (folders not listed, files `NOT_READ_TIME_BUDGET`) — never as empty;
  the result is *Partial success* with the incomplete stages named. Terrain starts only with enough
  time left (`min_terrain_s`); the job's hard stop is the limit plus a grace period, so a stage
  budget ends the run first with its partial result.
- *Area-based terrain*: every raster's metadata is inspected and the DEM sampled at every collar
  (project-wide DEM-derived elevations, after the CRS/vertical checks), but DEM and orthophoto
  windows are read only for the selected exploration area's collar group (default: the largest).
  *Load terrain* / *Retry terrain* (`POST /api/terrain`) loads another area or retries failed /
  skipped terrain **without reading the drillhole files again**: the normalised tables of the
  loaded model are kept packed in session memory (numeric columns zlib, text columns factorised;
  at most `server.max_terrain_contexts` sessions and `terrain_context_max_mb` each).
  Thematic rasters (FeOx…) are classified by name and not opened.
- *Performance report*: per stage — time, Drive requests, retries, rate limits, backend errors,
  API time, retry/throttle wait, processing time, folders, files, downloads, bytes, peak memory,
  status — in the *Discovery & Processing* tab, the diagnostic report and one `stage diag=` log
  line per stage (counts only).
- *UI*: progress names the eight stages (MN/EN); the drillhole model is usable while terrain is
  searched and loaded; terrain failure never clears it. **Untranslated *drive_test* button**: the
  page was fresh but `i18n.js`/`app.js` came from the browser cache (max-age 1 h) without the new
  key — static asset URLs now carry a content hash (`?v=…`, immutable), unversioned requests are
  `no-cache`.
- Unchanged: Drive connector request shape (one folder per request, no batched parents), pXRF
  parsers, QA/QC, renderer, OAuth read-only scope, zero persistence, job time limit (20 min).

**Measured (synthetic, fake Drive service, `tests/test_targeted.py`).** Master folder with an
acquisition folder, 900 drone photos in one flight folder and 300 other-topic files:

| Before the first 3D model | v4.3 scope (whole hierarchy) | v4.4 targeted |
|---|---|---|
| `files.list` requests | 104 | 21 (3 to locate + 18 in *9. Drilling*) |
| Files downloaded | 13 (incl. Raw_Data table) | 12 (drilling tables only) |
| Raster reads | — | 0 (terrain after publication) |
| Terrain listing, whole run | — | 5 requests (photo folder: 1 page instead of 9) |

Same model as linking the drilling folder directly (holes, readings, DEM-derived elevation).
Real-world timings are **not** measured here — they depend on Google's latency for the real
folder sizes and are reported per stage by the next signed-in run.

**Tests.** 36 new (`tests/test_targeted.py`): folder roles; plans for acquisition / master /
drilling folders and the full-scan fallback; large acquisition folder (only *9. Drilling*
downloaded, same model as the direct link, model published before any raster read); terrain after
publication; request counts v4.3 scope vs v4.4; photo-folder paging cut-off; unavailable terrain
folder (stage D issue, model kept); stage A budget (unlisted folders reported, `TIME_LIMIT`, not
"empty"); area-based raster selection (two areas); slow DEM stage (E partial, model kept); read
stage budget (files not read listed); collar tables first; no time for terrain (D–G skipped, DEM
and ortho shown as pending, not "not found"); terrain retry without re-reading files (READY,
DEM-derived elevation); exact packing round trip; `/api/terrain` flow incl. `NO_TERRAIN_CONTEXT`;
per-server context limit; oversize context not kept; nothing written. Existing tests: 345 passed
(stage names, cache headers, hard-stop grace and the runtime i18n keys adjusted in 5 tests).

**Not verified.** The real acquisition-folder import has not run (cloud-only, needs the user signed
in). The production timeout is **not claimed fixed** until it succeeds; its `stage diag=` lines
will show which stage takes the time.

## v4.3 — Google Drive API backend errors: connector diagnosis (2026-12-08, engine 4.3.0)

**Production evidence.** Render runtime log, 2026-12-08: `sign-in ok`, then
`ngm3d.connectors.gdrive: Drive request retry 1/6 (HTTP 500 internalError)` … `6/6`, in repeated
cycles. So the failure is a **Google Drive API HTTP 500 `internalError`** answered to one of this
app's Drive requests — not this server's own HTTP 500 (the app maps a Drive failure to 502 and
quotes Google's status in the message, which is where "HTTP 500" was read). The v4.2 hypotheses
(NaN trace, memory) are not what this log shows. The failing method and parameters were not
logged by v4.2, so they are **not yet known**; v4.3 logs them and adds a test that names them.

**Connector changes since the working deployment** (`git diff 8241b87..e6ce8bb -- connectors/`):

| | 8241b87 (worked) | v4.0 f0f351c | v4.1 82689a6 / v4.2 e6ce8bb |
|---|---|---|---|
| Folders per `files.list` | 1 | up to 40, OR-combined | up to 40, OR-combined |
| Corpus, shared-drive folder | `drive` + driveId | `drive` + driveId | **`allDrives` first**, then user, then drive |
| Query extras | — | — | 2 `contains` + 11 `!=` mimeType clauses |
| Field mask | id, name, mimeType, size, md5, modifiedTime, version, parents, driveId, shortcutDetails, `capabilities(canDownload)` | same | + resourceKey, targetResourceKey, `canListChildren` |
| `pageSize` | 1000 | 1000 | 1000 |
| Server error (5xx) | 5 retries | 5 retries | 6 retries, the same request; batch re-queued once → 14 identical requests; **no change of request** (fallback only for permission errors) |

The likeliest trigger is the v4.1/v4.2 request shape (allDrives corpus, long negated query,
wide field mask, 1000-item pages, combined parents) — **a hypothesis until the connection test
runs signed in on Render**; the test replays that exact request next to minimal variants.

**Changes.**
- *Simple, sequential listing*: one folder per request; `corpora=user`, `spaces=drive`,
  `pageSize=100`, only needed fields (no capabilities, no parents), no sorting, no media clauses
  (media filtered after listing).
- *Explicit strategies*: `user` → `drive` (verified driveId) → `user_minimal`
  (`files(id,name,mimeType)` + `files.get` per data file) → `allDrives` (last, never default).
  A Google server error after 2 retries moves to the next strategy; the working strategy is kept
  for the run.
- *Bounded retries / throttling / circuit breaker*: server errors 2 retries (rate limits still 6);
  pacing 100 ms, 250 ms after a server error; a strategy failing with server errors for 2 folders
  in a row is switched off; with all off, remaining folders are reported
  `DRIVE_BACKEND_UNAVAILABLE` without requests — never as empty folders. An isolated subfolder
  failure stays *Partial success*.
- *Diagnostics*: one log line per failed request — diagnostic ID, operation, API method, strategy,
  corpus, page size, parameter **names**, query parents/terms, field count, attempt, duration,
  HTTP status, Google reason, sanitized message, Google request ID, next step; fallback and
  breaker events. No tokens, IDs, names or values. The failed request is in the Discovery report,
  the access diagnostics and the diagnostic report (signed-in user only); `run diag=` adds Drive
  request counts, server errors, strategy, circuit state and the failed request.
- *Google Drive connection test* (button; `POST /api/drive-test`): token/scope, `about.get`,
  folder `files.get`, children `files.list` (minimal, import field mask, shared drive, allDrives,
  exact v4.1/v4.2 request), one child folder, first 64 KiB of one small data file — independent
  steps, ≤ 2 attempts each, ≤ 40 s, nothing stored, conclusion (`REQUEST_SHAPE`,
  `LIST_BACKEND_ERROR`, …) and diagnostic ID.
- Unchanged: pXRF parsing, terrain, renderer, OAuth read-only scope, zero persistence.

**Tests.** 16 new (`tests/test_drive_backend.py`): persistent 500 `internalError` → bounded
retries and fallback to the minimal listing with nothing lost; a folder failing on every strategy
reported, not empty; circuit breaker stops identical requests; root failure fatal with request
details; retry bounds; log lines carry the request shape and no identifiers; engine run and
`run diag=` line; helpers; connection test (all OK, minimal-listing 500, v4.2-shape-only 500,
independent steps, time budget); endpoint (demo not available, signed-in OAuth flow, CSRF); MN/EN
texts. 8 existing tests that asserted the v4.1/v4.2 request shape (allDrives first, OR-combined
parents, media clauses in the query, batch splitting) now assert the v4.3 shape. Browser check on a
local server with the real connector over a fake Drive service (synthetic names): connection test
modal (MN/EN) and the failed-import diagnostics.

**Not verified.** No signed-in Google Drive request was made by this work (real data is
cloud-only; it needs the user signed in on Render). The production import is **not claimed fixed**
until the signed-in connection test and a real-data import succeed — drilling folder first, then
the acquisition folder.

## v4.2 — Production HTTP 500: diagnosis, progressive processing, bounded memory (2026-12-07, engine 4.2.0)

**Reported failure.** v4.1 on Render answered HTTP 500 when processing the master project folder.
The service's own code answers 500 only for `INTERNAL_ERROR`: an unexpected exception inside
`engine.process` (an out-of-memory kill or a proxy time-out shows as 502 / 524, not 500). The
Render logs were not available to this work, so the production root cause is **not confirmed**.

**Findings.**
- *Confirmed, reproducible INTERNAL_ERROR path (fixed).* `trace_polylines` computed the trace end
  as NaN for a hole with no end-of-hole depth whose readings all lack a depth (`not nan` is
  false), and `numpy.arange(0, nan)` raised `ValueError` → HTTP 500. Real master folders contain
  such holes (pXRF files of holes not yet surveyed); this is a plausible cause, not proven to be
  the production one. Also hardened: implausible EOH values (bounded number of trace points),
  non-text hole IDs in sorting and area lookups.
- *Not isolated before v4.2:* any exception in table location / classification, any normaliser
  failure on one table, a terrain failure and report rendering all turned the whole run into
  HTTP 500 and discarded what had been read.
- *Memory exhaustion — hypothesis, not confirmed.* A workbook whose stored used range is inflated
  (e.g. `A1:XFD1048576` from formatting) was expanded by openpyxl into every padded row and
  column; CSV files were decoded whole; ZIP members were all decompressed at once; two jobs could
  run together on the 512 MB instance. These are removed (below); whether one of them caused the
  production failure needs the Render log / memory metrics of that run.

**Changes.**
- *Diagnostics.* Every run has a diagnostic ID; the answer and *Diagnostic report* name the
  category (internal, memory, timeout, cancelled, input, drive), stage, last completed stage,
  exception type, file being read, files read / listed, duration, memory and the resolution. One
  structured log line per run (`run diag=…`) adds the application code location — no names, links,
  Drive IDs or values. A failed run keeps its Discovery report (project, listing, tables read,
  stopped-at stage, Drive access issues, file statuses). Any unexpected error while answering a
  request is a JSON 500 with a diagnostic ID (`request failed diag=…` in the log).
- *Progressive stages.* Tables → drillhole + pXRF model (handed out at once) → terrain → updated
  model. A terrain failure, time-out or cancellation keeps the drillhole model (*Partial
  success*, terrain `FAILED` / `CANCELLED`). One table a normaliser cannot process is left out and
  reported (`TABLE_NOT_PROCESSED`); one malformed sheet does not stop its file.
- *Bounded memory.* One file and one sheet at a time; worksheet dimensions reset, trailing empty
  cells dropped; sheets without a table header in the first rows are not read further; CSV
  decoded as a stream (encoding checked in 1 MB chunks); ZIP members decompressed one at a time
  and only if tabular; per-file size, per-sheet cell, per-run cell and process-memory budgets
  (`discovery.limits`) — a table beyond a limit is **not used and reported with the exact
  limitation, never truncated**; freed memory released between large files; one concurrent job
  by default.
- *Background jobs.* `POST /api/process {"async": true}` → 202 + job ID; `GET /api/progress`
  (stage, phase, model version, job state); `GET /api/job` (final answer, expires after 15 min);
  cancellation, session-clear isolation, time limit (`TIME_LIMIT`). The page draws the drillholes
  while terrain is read and reports a lost job (e.g. a restart after an out-of-memory kill) as such.
- *UI (MN/EN).* Diagnostic report, pending terrain state, tables-beyond-limits step, failed-run
  Discovery steps, limit messages per file.

**Tests.** 36 new (bounded reading, padded / inflated workbooks, CSV encodings, limits and memory
guard, lazy ZIP, sheet isolation, NaN-trace regression; progressive delivery, terrain failure /
cancel, per-table isolation, failure diagnostics and log content; background jobs: polling,
busy, cancel, clear, time limit, expiry, JSON 500). All on SYNTHETIC data; browser check of the
drillholes-first flow and the diagnostic report on a local synthetic server.

**Not verified.** No authenticated real-data import was run (cloud-only; it needs the user signed
in on Render). The production HTTP 500 is **not claimed resolved** until such a run succeeds; if it
fails again, the answer now carries a diagnostic ID whose log line gives the stage, exception type
and code location (operations.md → *Diagnosing a failed run*).

## v4.1 — Drive access diagnosis, partial success, source scope (2026-12-07, engine 4.1.0)

**Reported failure.** "Listing '<project>': access denied for your Google account" although the
account has Viewer access. Code review found two causes; the first is the **most likely** one,
but it is **not confirmed against the real Drive** (that needs a signed-in run on Render — the
new diagnostics panel will show Google's actual reason):
1. *Listing mode.* For a folder inside a shared drive, v4.0 listed children with
   `corpora=drive&driveId=…` only. That corpus can require shared-drive **membership**; a user with
   folder-level Viewer access (not a member) can be refused although `files.get` on the folder
   (the link check) succeeds — exactly the observed pattern.
2. *Error handling.* v4.0 turned every non-rate-limit 403 into `ACCESS_DENIED`, dropped Google's
   reason, named the root folder for any failed batch, and stopped the whole run on any single
   folder or file error.

**Changes.**
- `connectors/drive_errors.py`: classification by HTTP status **and** Google reason
  (`errors[].reason`, ErrorInfo `details[].reason`), Retry-After parsing; categories permission /
  rate_limit / oauth / shortcut / shared_drive / not_found / download / api_disabled / backend /
  other; an unknown 403 stays `DRIVE_ERROR` with its reason.
- Listing modes `allDrives` → `user` → `drive` (shared drives) and `user` → `allDrives` (My Drive),
  fallback on permission / membership / not-found errors, working mode kept for the run, modes tried
  reported; `supportsAllDrives`, `includeItemsFromAllDrives`, every `pageToken` page,
  `incompleteSearch` reported.
- Shortcuts resolved after the real tree through the target's own metadata (never the shortcut ID;
  no loops; broken/inaccessible shortcuts recorded); resource keys from the link, `resourceKey`
  and `targetResourceKey` sent in `X-Goog-Drive-Resource-Keys`.
- Bounded exponential backoff with jitter, Retry-After honoured, per-request and per-run retry
  budgets, request pacing slowed after a rate limit; MD5+size duplicate files read once; metadata
  cached per run in memory only.
- Partial success: batch isolation for permission errors, one deferred retry for rate-limited
  batches, per-folder / shortcut / file / raster-range issues recorded and skipped; only the
  linked folder or account-wide errors stop the run. Run status SUCCESS / PARTIAL_SUCCESS / FAILED.
- Source scope (`discovery/scope.py`): the master link or the geological data acquisition folder
  link (not hardcoded); drilling, drone/UAV and raw-data folders first; other acquisition folders
  only for drillhole/terrain-relevant files; administration/budget/commercial folders never
  entered.
- Dashboard: run status badge and *Google Drive access diagnostics* table (folder/file, path, Drive
  link, operation, HTTP status, Google reason and message, listing modes, category, retries, final
  status, essential, resolution) in MN/EN; also shown for failed runs. HTTP codes: rate limit 429,
  permission/membership 403, scope 401.

**Tests (synthetic only):** 293 passed, 3 skipped (real-data tests need the cloud environment and
credentials — **not run**, not reported as passed). New: error classification table (15 cases +
ErrorInfo/Retry-After/bare 403), 403 rate limit retried (never access denied), persistent rate
limit reported as rate limit, 429 + Retry-After, backoff bounds, run retry budget, wrong folder ID
404, viewer listing in My Drive, shared-drive mode fallback and `corpora=drive` last resort,
resource keys (link + shortcut target), subfolder 403 isolated with the rest read, root refusal
fatal with detail, expired sign-in stops without retries, rate-limited folder deferred then read,
broken / inaccessible shortcuts, identical copies, scope tiers, GDA link vs master link, and
end-to-end PARTIAL_SUCCESS / SUCCESS / FAILED through the real `GoogleDriveConnector` over a fake
Drive service built from the synthetic fixture, plus the server's failure diagnostics.

**Real-data results:** none recorded here. Whether the real DEM, orthophoto and all drillholes are
processed is known only after a signed-in run on Render (*Discovery & Processing* and *Data
Completeness* tabs).

## v4.0 — master project link, drillhole inclusion audit, real terrain (2026-12-07, engine 4.0.0)

- **One master project link.** `list_tree` lists the whole project tree (batched folders per Drive
  query, pagination, shortcuts followed once, file shortcuts resolved, de-duplication, budget/admin
  folders and photo/video/audio skipped in the query) and keeps tables, rasters + sidecars, vectors
  and point clouds. Collar, pXRF, survey, DEM/DSM and orthophoto files are found without separate
  inputs. Cancel button; progress per stage including *terrain*.
- **Drillhole inclusion audit.** Every hole found in collar (drilled/planned), survey, pXRF,
  geology/geotech/assay tables or in folder/file names is listed with what was found, whether it is
  drawn in absolute 3D or the relative preview, the exclusion reasons, planned vs drilled, and a
  typo hint for unexpected IDs. Show-all switch; absolute/relative switch; dashed "Z?" markers.
- **Real terrain.** GeoTIFF/COG/IMG/ASC DEM and orthophoto read with ranged Drive requests through a
  read-only rasterio opener (no files), content-classified (FeOx/indices/magnetics never
  elevation), aligned by CRS (reprojection when needed, never a guessed CRS), clipped to collar
  clusters, decimated with overviews, mosaicked, hillshaded, and drawn as a textured Plotly mesh.
  ECW/MrSID: `DRIVER_UNAVAILABLE` + request for GeoTIFF/COG. Views: realistic, transparent,
  drillholes only, cutaway, top; VE 1/2/3/5×. DEM + ortho → textured; DEM only → shaded relief;
  ortho only → labelled flat preview; neither → drillholes only. No synthetic relief.
- **DEM-derived collar elevations** only with a stated/confirmed CRS, valid coverage and a DEM that
  agrees with the measured collars (`CONSISTENT_WITH_MEASURED_COLLARS`); marked `DEM_DERIVED`,
  measured values never replaced, discrepancies reported per hole. No manual confirmation step.
- **Tests:** 240 passed, 3 skipped (real-data tests: need the cloud environment and credentials —
  **not run**, not reported as passed). Terrain tests use rasters generated in memory inside the
  tests (synthetic), never committed.
- **Measured (synthetic stress rasters, local):** tiled 7000² float32 DSM + 14 000² RGB ortho
  without overviews → 24.5 MB read, < 1 s, ≈ +100 MB peak memory.
- **Real-data results** (counts of folders, files, holes, DEM/ortho used) exist only in the
  dashboard's *Discovery & Processing* and *Data Completeness* tabs after a signed-in run in the
  cloud; they are not recorded here.

---

## v3.0 live Google Drive 3D dashboard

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
