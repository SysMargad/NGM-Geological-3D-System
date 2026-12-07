# Operations

## Хэрэглэгчийн товч заавар (MN)

1. Самбарын хаягийг нээж **Google-ээр нэвтэрнэ** (компанийн бүртгэлээр).
2. Төслийн **мастер Google Drive фолдерийн линкийг** (төслийн дээд фолдер) оруулна. Коллар,
   pXRF, хэмжилт (survey), DEM/DSM, ортофото файлуудыг систем өөрөө хайж олно — тусад нь оруулах
   шаардлагагүй. Фолдер таны бүртгэлтэй хуваалцагдсан (Viewer) байх ёстой. Public болгож болохгүй.
3. **3D загвар үүсгэх** товчийг дарна. Систем фолдерыг шууд уншиж, санах ойд боловсруулна.
   Явцыг **Илрүүлэлт ба боловсруулалт** таб дээр харна (олдсон файл, тоо, Drive линк).
   Удаан бол **Зогсоох** товчоор зогсооно.
4. Систем багана, нэгж эсвэл хүснэгтийн төрлийг итгэлтэй тодорхойлж чадаагүй бол **Схем
   баталгаажуулах** цонх гарна. Таамаглахгүй — та баталгаажуулна. Баталгаажуулалт зөвхөн энэ
   сессэд хүчинтэй.
5. Шүүлтүүр: талбай, цооног, элемент, багаж, аргачлал, гүн, агуулга, шугаман/лог шкал,
   аномалийн босго, QA/QC төлөв. Доод табууд: Статистик, Гүний профиль, QA/QC тайлан,
   Эх өгөгдлийн хураангуй, Илрүүлэлт ба боловсруулалт, **Өгөгдлийн бүрдэл**.
6. **Өгөгдлийн бүрдэл** таб: илэрсэн цооног бүр, юу олдсон (координат, өндөр, азимут, налуу, EOH,
   survey, pXRF), 3D-д орсон эсэх, ороогүй бол шалтгаан. «Илэрсэн бүх цооногийг харуулах» нь
   шүүлтүүрийг үл харгалзан бүгдийг харуулна. Амсрын өндөргүй цооног үнэмлэхүй 3D-д тасархай
   «Z?» шугамаар, харьцангуй горимд гүнээр харагдана.
7. Газрын гадарга: DEM + ортофото олдвол бодит гадарга; зөвхөн DEM бол сүүдэрлэсэн рельеф;
   зөвхөн ортофото бол «ХАВТГАЙ» гэж тэмдэглэсэн хавтгай зураг; аль нь ч үгүй бол зөвхөн цооног.
   Зохиомол уул, рельеф хэзээ ч зурахгүй. Амсрын өндөр байхгүй цооногт DEM-ийн өндрийг зөвхөн
   CRS баталгаажсан, DEM хэмжсэн амсруудтай таарсан үед автоматаар авна (`DEM_DERIVED` гэж
   тэмдэглэнэ); хэмжсэн өндрийг хэзээ ч солихгүй. ECW файлыг энэ сервер уншиж чадахгүй —
   GeoTIFF/COG (overview-тэй) хэлбэрээр экспортлохыг хүснэ. Растерын үүргийг (DEM/DSM/ортофото/
   ашиглахгүй) «Өгөгдлийн бүрдэл» таб дээр засаж дахин боловсруулж болно.
8. **Одоогийн өгөгдлийг шинэчлэх** — Drive дахь хамгийн сүүлийн өгөгдлийг дахин уншина.
   **Шинэ линк ачаалах** — өөр төсөл. Шинэ өгөгдөл баталгаажих хүртэл одоогийн загвар хэвээр.
   **Сессийг цэвэрлэх** — бүх өгөгдлийг серверээс устгана. Гарах эсвэл 30 минут идэвхгүй байхад
   мөн устна. Юу ч хадгалагдахгүй.

pXRF нь хээрийн скрининг хэмжилт — лабораторийн шинжилгээ эсвэл баталгаажсан нөөц биш.

## User guide (EN)

| Control | Effect |
|---|---|
| Master Project Google Drive URL + **Generate 3D Model** | Lists the whole project tree live, discovers collar/pXRF/survey/DEM/orthophoto files and builds the model in this session |
| **Cancel** | Stops the running job; nothing is stored, the previous model stays |
| Advanced (Options) | Hole filter, project label; raster roles are corrected in *Data Completeness* |
| Options → Hole filter | IDs or patterns (`ABDH2601,ABDH2602`, `ABDH26*`) |
| Options → Project label | Overrides the detected project name (display only) |
| **Refresh Current Data** | Re-reads the same link and filter; reports whether the source changed |
| **Load New Link** | Prepares a new link; the current model stays until the new one validates |
| **Clear Session** | Drops the model and confirmations from the server and the page |
| Confirmation needed (n) | Opens the schema mapping for blocking items |
| Viewport | Drag rotate · right-drag pan · scroll zoom · Reset / Top / Side N / Side E / Iso / Fullscreen |
| Display modes | Points, coloured traces, scaled spheres, anomaly points, cross-section, collars |
| Coordinate mode | **Absolute 3D** (E, N, elevation) or **Relative preview** (depth below collar) — never mixed |
| Show all discovered drillholes | Ignores the filters and shows every hole that can be placed; holes without elevation appear as dashed "Z?" lines in absolute mode |
| Terrain views | Realistic · Transparent · Drillholes only · Cutaway (N–S or E–W plane) · Top view (orthographic); terrain / orthophoto / hillshade on-off, opacity 0–100 %, resolution, vertical exaggeration 1/2/3/5×, labels, reset camera |
| Discovery & Processing tab | Each step with real counts, the files used (Drive links), CRS, terrain status, MB read, peak memory |
| Data Completeness tab | Hole counts, the inclusion table (why each hole is or is not drawn), terrain source report with role overrides (*Apply roles and reprocess*) |

Links can carry view parameters in the address fragment (never sent to the server):
`#source=<Drive link>&holes=ABDH26*&tab=qaqc&lang=en` opens the page and generates directly.

## Schema mapping (what can be confirmed)

| Item | Confirmation |
|---|---|
| `table` | Table type (collar, survey, pXRF, assay, geology, geotech, ignore) and column roles (Hole_ID, Depth_m, From_m/To_m, Easting, …) |
| `unit` | Unit of an instrument export's values (ppm, percent, ppb); magnitude hints are shown but never applied |
| `xy_order` | X = Easting, Y = Northing |
| `dip_convention` | Negative = down or positive = down when signs are mixed |
| `crs` | EPSG code (optional; without it coordinates are shown in source units) |
| `missing` | No collar / no pXRF table found — mark the right table |

Confirmations are recorded with the signed-in user's name, live in the session only, and are
re-applied by **Refresh**. For the CLI (`process --mapping-file`), the same structure can be
given as YAML, which additionally accepts `areas` (hole prefix → area), `dtm` (a confirmed DTM
file to fill missing collar elevations) and `exclude_files`.

## Error codes

| Code | Meaning / action |
|---|---|
| `INVALID_URL`, `INVALID_INPUT`, `NOT_A_FOLDER` | Paste a Google Drive **folder** link; check the hole filter |
| `NOT_SIGNED_IN`, `AUTH_EXPIRED` | Sign in (again); the loaded model stays visible |
| `NOT_FOUND`, `ACCESS_DENIED` | The folder is not shared with this account — ask the owner to share it (Viewer) |
| `EMPTY_SOURCE`, `NO_HOLES_MATCH_FILTER` | Wrong folder or filter |
| `NEEDS_MAPPING` | Confirm the schema items, then the model is built |
| `NO_MODEL` | Nothing placeable; *View findings* explains why |
| `BUSY`, `SERVER_BUSY`, `SESSION_LIMIT` | Wait for the running job / retry in a minute |
| `TOO_MANY_FILES`, `FILE_TOO_LARGE` | Limits in `config/system.yaml` (`discovery`, `google_drive`); a table over `max_file_mb` is skipped and reported (`SKIPPED_TOO_LARGE`), not fatal |
| `CANCELLED` | The user stopped the job; nothing stored, previous model kept |
| `DRIVE_API_DISABLED` | The Google Drive API is not enabled in the Cloud project of the sign-in client — an administrator enables it (APIs & Services → Library) |
| `DRIVE_ERROR` | Google Drive failed after retries — retry later |
| `INTERNAL_ERROR` | Nothing was stored; the previous model is unchanged |
| Sign-in: `NOT_ALLOWED`, `DRIVE_SCOPE_NOT_GRANTED`, `SCOPE_TOO_BROAD`, `OAUTH_*` | Account not on the allowlist, read-only Drive permission not granted, or sign-in could not be verified |

## Terrain statuses (Discovery / Data Completeness tabs)

| Raster status | Meaning / action |
|---|---|
| `OK` | Used (geometry, texture or hillshade) |
| `DERIVED_PRODUCT` | Index, FeOx, magnetics, classification … — never used as elevation |
| `ELEVATION_UNCONFIRMED` | Elevation-like values but no DEM/DSM name or folder — set the role to DEM if correct |
| `RGB_RENDERING_NOT_ORTHO`, `GRAYSCALE_UNUSED`, `MULTISPECTRAL_NOT_RGB` | Not used as orthophoto; override the role if it is one |
| `CONTENT_MISMATCH`, `OVERRIDE_REJECTED_CONTENT` | Name or override says DEM/ortho but the content does not |
| `DRIVER_UNAVAILABLE` | ECW / MrSID: export GeoTIFF/COG with overviews (e.g. `gdal_translate -of COG`) and put it in the project |
| `NOT_GEOREFERENCED`, `UNREADABLE` | No transform / file could not be opened |
| `READ_BUDGET_EXCEEDED`, `TIME_LIMIT`, `WINDOW_TOO_LARGE` | The area window is too large to read without overviews — add internal overviews (COG) |
| `NOT_INSPECTED_LIMIT` | More rasters than `terrain.max_rasters_inspected`; DEM/ortho names are inspected first |

| Alignment | Meaning |
|---|---|
| `SAME_CRS`, `REPROJECTED` | Overlaid on the collars |
| `RASTER_CRS_MISSING` | No CRS in the raster or sidecars — not overlaid |
| `COLLAR_CRS_UNKNOWN` | Collar CRS not stated — confirm it (schema item `crs`); a hint may be shown, never applied |
| `NO_OVERLAP` | The raster does not cover the drillholes |

## Administration

| Task | How |
|---|---|
| Deploy / update | [hosting.md](hosting.md) (Render Blueprint or Cloud Run, one instance) |
| Who may sign in | `NGM_ALLOWED_DOMAINS`, `NGM_ALLOWED_EMAILS` |
| Session limits | `NGM_SESSION_IDLE_MINUTES` (30), `NGM_SESSION_MAX_HOURS` (8), `NGM_MAX_SESSIONS` (20), `NGM_MAX_CONCURRENT_JOBS` (2) |
| Health check | `GET /healthz` |
| Real-data integration test | Actions → *Real-data integration test* (private repository, read-only service account; counts only) |
| New instrument format / header spelling | `config/instrument_profiles.yaml`, `config/schema_aliases.yaml` |
| Local UI check (synthetic data only) | `python -m ngm3d.cli demo` → http://127.0.0.1:8050 |
