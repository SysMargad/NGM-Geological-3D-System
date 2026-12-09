# ECW orthophotos: native decoding or a one-time COG copy (v5.2)

Written for the people who run the dashboard and manage project imagery (GIS / IT). It explains why an ECW
orthophoto shows as *Found — cannot read*, and the two supported ways to show it on the terrain.

## What the dashboard does today

ECW is a proprietary format. The open-source GDAL build in the dashboard image has **no ECW driver**, and
decoding ECW on a server needs a licence from Hexagon (ERDAS ECW/JP2 SDK). The dashboard therefore:

- never opens, downloads or converts an ECW file (0 bytes read);
- reports it in the terrain report and the run's stage list as one of:

| Status | Meaning |
|---|---|
| `ECW_DECODER_UNAVAILABLE` | no verified ECW decoder in this server (the default) |
| `ECW_LICENCE_REQUIRED` | a decoder decodes the verification sample, but the server licence is not declared |
| `SUPERSEDED_BY_COG` | a Cloud Optimized GeoTIFF copy of this ECW was found and is used instead |

- keeps going with the DEM, drillholes, pXRF and assay graphs. The run ends as
  `PARTIAL_SUCCESS — TERRAIN_READY, ORTHOPHOTO_UNAVAILABLE`, and the terrain is coloured by elevation (shaded
  relief). The dashboard never substitutes a geological map, a classification raster or any generated image
  for the orthophoto.

`/healthz` → `terrain.ecw` shows the decoder state: `driver_registered`, `decode_verified`, `licence`,
`access_modes`, `cache_max_mb` and `status`. A registered driver **name** alone is never reported as support.

## Path B (recommended): convert once to a Cloud Optimized GeoTIFF

The dashboard reads COGs efficiently in byte ranges, with overviews, inside the 512 MB plan. Convert each
ECW **once**; afterwards every Generate finds the copy and uses it automatically (`SUPERSEDED_BY_COG`). The
ECW is never converted again.

**Where:** only in an authorised **cloud** environment approved for project data (for example an approved
cloud VM or managed GIS service). Never on a personal or local computer — project source and processed data
must not be stored there — and not on the Render instance (its memory, disk and licence are not sized or
cleared for this). A cloud VM, a paid licence or extra compute needs approval first.

**Tool:** GDAL 3.6 or later *with* the ECW driver in that environment, used under licence terms that cover
this use (check with Hexagon). The terrain report shows the exact command for each ECW it found.

1. Inspect the source and note its CRS, size, bands and any alpha band:

   ```bash
   gdalinfo <Project>_Orthophoto.ecw
   ```

2. Convert (RGB, tiled, compressed, with internal overviews; the original stays unchanged):

   ```bash
   gdal_translate -of COG \
     -co COMPRESS=JPEG -co QUALITY=90 -co BLOCKSIZE=512 \
     -co OVERVIEWS=AUTO -co OVERVIEW_RESAMPLING=AVERAGE \
     -co BIGTIFF=YES -co NUM_THREADS=ALL_CPUS \
     -b 1 -b 2 -b 3 \
     <Project>_Orthophoto.ecw <Project>_Orthophoto_RGB_COG.tif
   ```

   - If the ECW has an alpha band (`gdalinfo` lists band 4 as Alpha), add `-mask 4` so transparent edges stay
     transparent (an internal mask).
   - If empty areas are black without an alpha band and must stay transparent, use a lossless
     compression instead of JPEG (`-co COMPRESS=DEFLATE -co PREDICTOR=2`) with `-a_nodata 0`, or build a mask
     first (`nearblack -setmask`). JPEG changes pixel values slightly, so a NoData *value* does not survive it.

3. Validate before sharing:

   ```bash
   gdalinfo <Project>_Orthophoto_RGB_COG.tif        # LAYOUT=COG, 3 bands Byte, overviews, same CRS
   python -m osgeo_utils.samples.validate_cloud_optimized_geotiff <Project>_Orthophoto_RGB_COG.tif
   ```

   Compare with the ECW: the same CRS (`gdalsrsinfo`), the same corner coordinates and pixel size, three RGB
   bands, and the image looks right (colours, no shift against the DEM).

4. Upload the COG **next to the ECW** in the project's Google Drive folder (by a person with write access;
   the dashboard itself only reads Drive and its permissions are not widened for this). Keep the name stem:
   `<Project>_Orthophoto.ecw` → `<Project>_Orthophoto_RGB_COG.tif` (words such as `RGB`, `COG`, `ortho`,
   `mosaic` and the extension are ignored when the two are matched).

5. Press **Generate** again. The terrain report lists the ECW as `SUPERSEDED_BY_COG`, the COG with
   `equivalent_of`, and the orthophoto as the terrain texture; the run can then be `COMPLETE_SUCCESS`.

## Path A: native ECW decoding on the server

Only with the authorised Hexagon ERDAS ECW/JP2 SDK and a licence that covers **server** decoding (the free
desktop read-only terms do not cover a web server — confirm the current terms with Hexagon). Nothing
proprietary is committed to this repository.

1. Build a private image that adds the SDK and GDAL's ECW plugin from a private, licensed source at build
   time (never from GitHub, never an unofficial binary).
2. Put a small **non-project** ECW sample in that image and set `NGM_ECW_VERIFY_SAMPLE=/path/to/sample.ecw`.
   At start-up the dashboard decodes a 16 × 16 window of it; only a successful RGB read sets
   `decode_verified: true`.
3. After the licence is confirmed, the operator sets `NGM_ECW_SERVER_LICENCE=declared` (a statement that is
   reported as such: `licence: DECLARED_BY_OPERATOR`).
4. `/healthz` must then show `ecw.status: ECW_NATIVE_AVAILABLE`. ECW reads are windowed and overview-based
   only (the whole file is never decoded into memory); the SDK cache is capped by `terrain.ecw_cache_mb`
   (config/system.yaml, default 32 MB).

Even with Path A, a COG equivalent is preferred when one exists. Check memory on the 512 MB plan before
enabling Path A; do not upgrade the plan without approval.

## Approvals checklist

- [ ] Cloud environment for the conversion approved (no personal or local computers, no Render instance)
- [ ] Any paid licence, cloud VM or extra compute approved
- [ ] Upload of the COG to the project's Drive folder approved by the folder owner
- [ ] COG validated (step 3) before the upload
