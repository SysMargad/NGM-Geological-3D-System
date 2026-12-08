# Data model (in memory only)

Nothing below is written to disk. A processing run builds these tables as pandas DataFrames,
derives the browser payload from them, and then drops the tables (`ModelResult.release_tables`);
the session keeps only the gzip payload, the model config, the QA/QC report, the manifest, the
schema items, the Markdown report, the drillhole audit, the discovery steps, the terrain report
and the terrain patches (gzip).

## Tables of one run (`ModelResult.table(name)`, available until released)

| Name | Content |
|---|---|
| `collar` | Hole_ID, Easting, Northing, Elevation, `Elevation_Source` (`SURVEY_MEASURED` / `DEM_DERIVED` / empty), Azimuth, Dip, Total_Depth, Area, XY_Check, provenance (file, sheet, row) |
| `survey` | Hole_ID, Depth_m, Azimuth, Dip, provenance |
| `pxrf_3d_coordinates` | One row per reading: hole, sample, depth/interval, instrument, method, beam, QC flag, status, exclusion reason, repeat flag, E/N/Z, relative Z, trajectory method, coordinate mode, provenance |
| `pxrf_values` | One row per reading × analyte: original value and unit, normalised ppm, error, LOD, status |
| `pxrf` | Long format (readings joined with values), standard column order |
| `pxrf_duplicates` | Export duplicates removed, with `Duplicate_Of` |
| `pxrf_excluded` | Excluded readings and unusable values |
| `qaqc` | QA/QC rows (QC samples, exclusions) |
| `traces` | Hole traces for the 3D view |
| `pxrf_statistics` | Per analyte (ALL / instrument / method): counts, min, max, mean, median, SD, P90, P95, P99 of valid ppm |
| `completeness` | Per hole: collar fields, survey stations, readings, valid, excluded, trajectory method, coordinate mode, issues |
| `geology`, `geotech`, `assay_readings`, `assay_values` | When present in the source (shown in the source summary; assays are never mixed with pXRF) |

## Browser payload (`GET /api/model`, gzip JSON, template `NGM-3D-v1`)
Columnar arrays: `readings` (hole index, depth, from/to, E/N/Z, relative Z, status, reason,
instrument, method, beam, sample, measurement ID, source file/sheet/row, repeat flag), `values`
and `lod` per analyte, `holes` (id, area, collar, mode, method, counts), `traces`, `elements`
(id, type ELEMENT/OXIDE, counts, min/max/percentiles), `areas`, `instruments`, `methods`,
`statuses`, `reasons`, `completeness`, `dataset` (project name, source name, processed at, CRS,
dip convention, hole filter, `synthetic`). `GET /api/model_config` adds the default element and
P95 anomaly thresholds (not cut-off grades).

## Drillhole inclusion audit (`GET /api/audit`)
One row per discovered hole — from collar tables (drilled and planned), surveys, pXRF readings and
hole IDs in folder/file names. Nothing is dropped silently.

| Field | Meaning |
|---|---|
| `Hole_ID`, `Area`, `Discovered_From` | ID, area, where it was found (`collar`, `collar_planned`, `survey`, `pxrf`, `geology`, `geotech`, `assay`, `file_name`) |
| `Hole_Status` | `DRILLED_WITH_PXRF`, `DRILLED_NO_PXRF`, `PXRF_ONLY_NO_COLLAR`, `PLANNED_NOT_DRILLED`, `MENTIONED_ONLY` |
| `Possible_Typo_Of` | Only for an ID with no collar row that is not planned and is one edit from a collar ID — a hint, never merged |
| `Easting`, `Northing`, `Elevation`, `Elevation_Source` | Collar position; elevation used and its source |
| `pXRF_File_Found`, `Collar_Easting_Found`, `Collar_Northing_Found`, `Collar_Elevation_Found`, `Azimuth_Found`, `Dip_Found`, `EOH_Found`, `Downhole_Survey_Found`, `pXRF_Readings`, `Valid_Readings` | What was found for the hole |
| `Trajectory_Method`, `Coordinate_Mode` | As for readings (below) |
| `Measured_Elevation`, `DEM_Elevation`, `DEM_Discrepancy_m`, `DEM_File`, `DEM_Vertical_Status` | Measured value, DEM value at the collar, measured − DEM, DEM used, result of the vertical check |
| `Included_Absolute_3D`, `Relative_Preview_Only` | Where the hole is drawn |
| `Exclusion_Reason` | `filtered_out_by_ui`, `planned_hole_only`, `missing_collar_coordinates`, `missing_elevation`, `missing_azimuth`, `missing_dip`, `missing_eoh`, `invalid_depths_only`, `no_valid_pxrf_measurements` (`;`-separated) |
| `Notes` | `eoh_unknown_trace_to_deepest_reading`, `straight_trajectory_assumed`, `elevation_dem_derived`, `dem_vertical_not_verified`, `id_not_in_collar_table` |

The summary counts `holes_discovered = holes_absolute_3d + holes_relative_only + holes_excluded`
and `holes_filtered_out`.

## Discovery and Drive access (`GET /api/discovery`; failed runs: `discovery_steps` in the response)
- `steps` (key, state `done`/`warning`/`missing`, count, detail, files), `run_status`
  (`SUCCESS` / `PARTIAL_SUCCESS` / `FAILED`), `listing` (folders, items, kept, skipped folders,
  shortcuts, `not_relevant` + `other_skipped` paths, `duplicates` + `duplicate_paths`,
  `folders_by_tier` [priority, neutral, other], `listing_mode`, `mode_fallbacks`,
  `incomplete_search`, `requests` {requests, retries, rate_limited}).
- `access_issues`: one entry per unreadable item — `kind` (folder / shortcut / file), `id`, `name`,
  `path`, `link`, `operation` (resolve, resolve_shortcut, list_folder, get_metadata, download,
  read_range), `http_status`, `reason` (Google's), `category` (permission, rate_limit, oauth,
  shortcut, shared_drive, not_found, download, api_disabled, backend, other), `code`,
  `google_message`, `modes_tried`, `retries`, `final_status` (SKIPPED / FAILED), `essential`,
  `resolution`, `message`.
- Summary adds `run_status`, `access_issues`, `access_issues_essential`,
  `access_issues_by_category`, `listing_mode`, `folders_by_tier`, `files_not_relevant`,
  `duplicate_files_skipped`, `drive_requests`, `drive_retries`, `drive_rate_limited`. A raster whose
  ranged read Google refused has status `ACCESS_ERROR` with the Drive code and reason.

- v4.2: step states add `pending` (terrain still being read); steps `limits` (table files beyond
  this server's limits, with files), and for a failed run `read_tables` and `failed_stage`. A failed
  run's report also has `diagnostic` and `file_reports` (path, status, tables, limit messages,
  sheet errors); `table_failures` lists tables a normaliser could not process (file, sheet, kind,
  exception type). Summary adds `tables_not_processed`, `files_over_limits`.
- File report statuses add `PARSED_PARTLY`, `LIMIT_EXCEEDED`, `SKIPPED_TABLE_LIMIT`,
  `SKIPPED_SESSION_BUDGET`, `SKIPPED_MEMORY_BUDGET` with `limit` / `limits[]` messages and
  `sheet_errors[]`.
- v4.3: an access issue adds `request` (the failed Drive request: `method`, `strategy`, `corpus`,
  `page_size`, `params` — names only, `q_parents`, `q_terms`, `field_count`, `operation`,
  `http_status`, `reason`, `category`, `message` (sanitized), `attempt`, `max_attempts`, `ms`,
  `request_id`, `next`, `fallback`, `diag`) and `circuit_open`; `modes_tried` holds the listing
  strategies (`user`, `drive`, `user_minimal`, `allDrives`). Listing adds `strategies_disabled`,
  `circuit_open`, `folders_not_listed`, `media_skipped`, `failed_requests[]` (last 50) and request
  counters `backend_errors`, `fallbacks`. Summary adds `drive_backend_errors`, `drive_fallbacks`,
  `drive_strategies_disabled`, `drive_circuit_open`, `folders_not_listed`, `media_skipped`.

## Diagnostic (`ModelResult.diagnostic`; `diagnostic` in API answers)
`id` (8 hex characters, also in the server log line), `category` (ok, internal, memory, timeout,
cancelled, input, drive), `stage`, `last_ok`, `exception_type`, `code`, `item` (file being read —
signed-in user only), `files_listed`, `files_read`, `seconds`, `rss_mb`, `peak_rss_mb`,
`resolution`, `message` (signed-in user only, never logged), `terrain` (a terrain-stage failure that
left the drillhole model in place). `location` (application code frames) exists only in the
server log, never in a browser answer. v4.3 adds `drive_requests`, `drive_backend_errors`,
`drive_strategy`, `drive_circuit_open` and, for a Drive failure, `drive_request` (as above) and
`drive_strategies_tried`.

## Connection test (`POST /api/drive-test`)
`diagnostic_id`, `ok`, `failed_step`, `seconds`, `conclusion` {`code`, `message`}, `steps[]`:
`key` (token, about, folder, children, subfolder, read_file), `status` (OK, WARNING, FAILED,
SKIPPED), `detail` (may name the folder/file — signed-in user only), `ms`, `attempts`, `request`
(shape as above), `error` {`http_status`, `reason`, `category`, `code`, `message`, `request_id`};
`children` adds `variants[]` (minimal, standard_fields, shared_drive, all_drives, v42_request) with
`items`, `folders`, `more_pages`, `incomplete_search`. No Drive IDs, no file content.

## Terrain (`GET /api/terrain_report`, `GET /api/terrain`)
- Report (no grids): `status` (`READY`, `PARTIAL`, `FLAT_ONLY`, `NO_TERRAIN`, `NOT_ALIGNED`,
  `FAILED`, `DISABLED`), message, collar CRS, every raster (name, path, Drive ID, size, driver,
  bands, data type, resolution, bounds, CRS and its source, vertical datum, content class, role
  and its basis, alignment, collars inside / valid, status, note, used for), other geospatial
  files (vectors, point clouds), vertical checks (reference collars, median and max |ΔZ|,
  status), hints, MB read, requests, seconds.
- Patches (gzip JSON, only when a patch exists): `id`, `label`, `holes`, grid (`x0`/`y0` = west /
  north cell centres, `cell`, `nx`, `ny`), `flat` / `flat_z` (orthophoto without DEM, a labelled
  flat preview at the median measured collar elevation), `z` (row-major north→south, `null` =
  no data), `rgb` / `a` / `hs` (base64 RGB texture, alpha, hillshade), `dem`, `dem_role`, `ortho`,
  `texture`, coverage, notes, `z_min`, `z_max`.

## Values and units
- `Original_Value` / `Original_Unit` are always kept. `Normalized_Value_ppm` is filled only for
  numeric values with a known unit (`ppm` ×1, `percent` ×10,000, `ppb` ×0.001).
- Unknown unit → `UNIT_UNKNOWN`: excluded from statistics and colour until a person confirms the
  unit (magnitude comparisons are offered as hints only).
- Below LOD stays `BELOW_LOD` (never 0). Oxides (e.g. `Fe2O3`, `SiO2`) stay separate analytes.

## Reading status
| Status | Meaning |
|---|---|
| `VALID` | In the absolute 3D model. |
| `RELATIVE_ONLY` | Collar elevation missing: shown only in the relative-depth preview. |
| `QC` | CRM / blank / calibration / QC duplicate — separate, not in statistics. |
| `EXCLUDED` | Not placeable: `HOLE_AMBIGUOUS`, `INCORRECT_HOLE_ID`, `NO_HOLE_ID`, `NO_COLLAR`, `UNKNOWN_DEPTH`, `NEGATIVE_DEPTH`, `DEPTH_GT_EOH`, `INVALID_COORDINATES`, `NO_TRAJECTORY`. |

Value-level statuses: `VALID`, `BELOW_LOD`, `MISSING`, `NEGATIVE_VALUE`, `NON_NUMERIC`,
`ABOVE_RANGE`, `UNIT_UNKNOWN`, `QC_*`.

## Coordinates
- `Trajectory_Method`: `SURVEY_MINIMUM_CURVATURE` | `STRAIGHT_ASSUMED` | `NO_TRAJECTORY`. A hole
  without downhole survey is always labelled `STRAIGHT_ASSUMED`, never "surveyed".
- `Coordinate_Mode`: `ABSOLUTE` (E, N, Z) | `RELATIVE` (no elevation → relative Z only) | `NONE`.
- Straight: `E = E0 + d·cos(dip)·sin(az)`, `N = N0 + d·cos(dip)·cos(az)`, `Z = Z0 − d·sin(dip)`.
- Survey: minimum curvature; readings between stations lie exactly on the circular arc.
- CRS: an EPSG code only when stated in the source or confirmed by the user; otherwise
  `UNKNOWN` and coordinates are shown in source units without reprojection (and no raster is
  overlaid).
- Collar elevation: `SURVEY_MEASURED` values are never changed. A missing value becomes
  `DEM_DERIVED` only when the collar CRS is stated/confirmed, the DEM transform is valid, the
  collar lies in valid (non-NoData) DEM coverage, and the DEM agrees with the measured collars
  (median |ΔZ| within `terrain.collar_dz_tolerance_m`, at least `min_reference_collars`) or states a
  compatible vertical datum. Never Z = 0, never a neighbour's elevation.

## Measurement identity
`Measurement_Key` = hash of hole, sample ID, measurement number/time, instrument serial, method,
beam and depth (+ a value signature when no ID/time exists) and an occurrence index. The same
measurement exported twice (xlsx + csv + Google Sheet) is removed as an export duplicate; true
repeat measurements are kept and flagged `REPEAT` / `REPEAT_MULTI_INSTRUMENT`.

## Manifest and schema (`GET /api/manifest`, `GET /api/schema`)
- Manifest: source (type, ID, name), listing time, a fingerprint of file IDs + checksums/revisions
  + hole filter + confirmations (used to report "source unchanged" on refresh), every file with
  path, MIME type, size, modified time, checksum, and the discovery result per file.
- Schema items: `table` (unknown type, missing columns, or no reading placeable), `unit`,
  `xy_order`, `dip_convention`, `crs`, `missing` (no collar / no pXRF table). Blocking items keep
  the affected data out of the model until confirmed.
