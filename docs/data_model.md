# Data model (in memory only)

Nothing below is written to disk. A processing run builds these tables as pandas DataFrames,
derives the browser payload from them, and then drops the tables (`ModelResult.release_tables`);
the session keeps only the gzip payload, the model config, the QA/QC report, the manifest, the
schema items and the Markdown report.

## Tables of one run (`ModelResult.table(name)`, available until released)

| Name | Content |
|---|---|
| `collar` | Hole_ID, Easting, Northing, Elevation, Azimuth, Dip, Total_Depth, Area, XY_Check, provenance (file, sheet, row) |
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
  `UNKNOWN` and coordinates are shown in source units without reprojection.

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
