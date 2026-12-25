# Operations

## Хэрэглэгчийн товч заавар (MN)

1. Самбарын хаягийг нээж **Google-ээр нэвтэрнэ** (компанийн бүртгэлээр).
2. Төслийн **мастер Google Drive фолдерийн линкийг** (төслийн дээд фолдер) **эсвэл** түүний
   «Геологийн өгөгдөл цуглуулалт» (Geological Data Acquisition) фолдерын линкийг оруулна — аль
   алинд нь ажиллана. Коллар, pXRF, хэмжилт (survey) файлуудыг систем өөрөө хайж олно — тусад нь
   оруулах шаардлагагүй. v5.0: төслийн DEM болон ортофотог (төслийн фолдер, төв DEM сан) мөн
   өөрөө олно — DEM-ийг CRS, хүрээ, доторх амсрын тоо, нарийвчлал, өндрийн шалгалтаар сонгож,
   шалтгааныг харуулна. Фолдер таны бүртгэлтэй хуваалцагдсан (Viewer) байх ёстой. Public болгож
   болохгүй.
   - Хайлтын дараалал: **Өрөмдлөг** (коллар, survey, pXRF), **Дрон/UAV** (DEM, DTM, DSM,
     ортофото), **Raw data** фолдерыг эхэлж уншина. Бусад цуглуулгын фолдер (зураглал, канава,
     геохими, геофизик, тайлан, фото...) зөвхөн цооног/гадаргатай холбоотой нэртэй файлыг уншина;
     бусад нь «хамааралгүй» гэж тоологдоно. Захиргаа, төсөв, санхүү, гэрээ, борлуулалтын фолдерт
     огт орохгүй.
   - Нэг дэд фолдер эсвэл файлыг Google уншуулахгүй бол ажил зогсохгүй: тэр зүйл алгасагдаж,
     **Илрүүлэлт ба боловсруулалт → Google Drive хандалтын оношилгоо** хүснэгтэд Google-ийн бодит
     HTTP төлөв, шалтгаан (reason), үйлдэл, давталтын тоо, шийдвэрлэх аргын хамт харагдана; ажлын
     төлөв «Хэсэгчлэн амжилттай» болно. 403 бүрийг «хандах эрхгүй» гэж үзэхгүй: хурдны хязгаар
     (`userRateLimitExceeded`, `rateLimitExceeded`, 429) бол систем хүлээгээд дахин оролддог.
   - **Google Drive холболт шалгах** товч: линкийг оруулаад дарна. Систем зургаан жижиг алхмыг
     тус тусад нь ажиллуулна (токен ба зөвхөн унших эрх, Drive API, фолдерын мэдээлэл, шууд дэд
     зүйлсийн жагсаалт — хэд хэдэн хүсэлтийн хувилбараар, нэг дэд фолдер, нэг жижиг файлын эхний
     64 KB) ба аль Google хүсэлт унаж байгааг HTTP төлөв, шалтгаан, Google хүсэлтийн ID-тай
     харуулна. Юу ч хадгалахгүй. Импорт Google-ийн серверийн алдаа (HTTP 500 `internalError`) өгвөл
     эхлээд үүнийг ажиллуулж, оношилгооны ID-г илгээнэ үү.
3. **3D загвар үүсгэх** товчийг **нэг удаа** дарна (v5.0). Систем фолдерыг шууд уншиж, санах ойд
   боловсруулж, хүснэгт → загвар → газрын гадарга → ортофото гэсэн бүх шатыг өөрөө үргэлжлүүлнэ:
   шатны хугацаа дуусвал уншсан өгөгдлөө хадгалж, санах ойг чөлөөлөөд, үлдсэн файлуудаас л
   үргэлжилнэ (нэг файлыг хоёр удаа уншихгүй). v5.2: явц серверийн бодит гүйцэтгэлээр 8 шатаар
   харагдана: 1 Төслийн өгөгдөл илрүүлэх, 2 Координат ба амсар шалгах, 3 Газрын гадарга боловсруулах,
   4 Ортофото боловсруулах, 5 Цооногийн 3D загвар үүсгэх, 6 pXRF өгөгдөл боловсруулах, 7 Нэгдсэн 3D
   загвар үүсгэх, 8 Эцсийн баталгаажуулалт. Шат бүр Хүлээгдэж буй / Явагдаж байна / Дууссан /
   Хэсэгчилсэн / Хаагдсан / Амжилтгүй / Алгассан төлөвтэй, хугацаа, файл, багцын хамт; DEM ба ортофото
   зэрэг явагдана. «Шалтгаан» товч дуусаагүй шатны шалтгааныг дэлгэнэ. Эцсийн төлөв бүх алхам
   дууссаны дараа л гарна. Амсрын EPSG код эх файлд заагаагүй бол
   эхэнд **нэг удаа** асууна: DEM-ийн хүрээнд амсар орж буй кодыг санал болгоно — энэ нь тоон
   шалгалт, нотолгоо биш тул судалгааны баримттай тулгаад батална; ажил өөрөө үргэлжилнэ.
   Үргэлжлүүлэлт хязгаартай (багцын тоо, нийт хугацаа, ахиц гараагүй бол зогсоно); зогсвол шалтгаан
   ба үлдсэн ажлыг харуулж, **Нэмэлт тохиргоо → Боловсруулалтыг үргэлжлүүлэх** товч гарна.
   Удаан бол **Зогсоох** товчоор зогсооно.
4. Систем багана, нэгж эсвэл хүснэгтийн төрлийг итгэлтэй тодорхойлж чадаагүй бол **Схем
   баталгаажуулах** цонх гарна. Таамаглахгүй — та баталгаажуулна. Баталгаажуулалт зөвхөн энэ
   сессэд хүчинтэй.
5. Шүүлтүүр: талбай, цооног, элемент, багаж, аргачлал, гүн, агуулга, шугаман/лог шкал,
   аномалийн босго, QA/QC төлөв. Доод табууд: Статистик, Гүний профиль, **Агуулгын баганан
   график**, QA/QC тайлан, Эх өгөгдлийн хураангуй, Илрүүлэлт ба боловсруулалт, **Өгөгдлийн бүрдэл**.
   - v5.2 **Агуулгын багана** (3D-ийн анхдагч горим): хэмжилт бүрийн байрлалаас хэвтээ багана,
     урт нь агуулга. Хажуулын самбарт: тал (баруун/зүүн), 3D чиглэл (азимут), шугаман/лог шкал,
     бүтэн урт = ppm (хоосон бол автомат), бүтэн урт (м), зузаан, өнгө (агуулгаар/тогтмол), бүх
     цооногт нэг шкал, аномалийг тодруулах, суурь шугам; тоон шкал ба тоо (багана, LOD-оос доош,
     утгагүй) доор нь. LOD-оос доош болон утгагүй хэмжилт хэзээ ч тэг багана болохгүй, интерполяц
     хийхгүй.
   - **Агуулгын баганан график** таб: нэг цооног (амсрын азимутын дагуух хавтгай) эсвэл сонгосон
     цооногууд (азимут оруулаагүй бол сонгосон амсруудыг дайрсан шугам; хавтгайд төсөөлсөн, хамгийн их зайг бичнэ) — бодит DEM-ийн профиль, амсар, замнал, гүний
     тэмдэг, баганууд. Баганыг дарахад 3D дээр мөн сонгогдоно. Элемент, тохиргоо солиход Drive-аас
     дахин уншихгүй.
   - v5.3 **Линкгүй нээх**: Render-ийн тохиргоонд `NGM_DEFAULT_SOURCE_URL` (төслийн Drive фолдерын
     линк) өгсөн бол нэвтэрмэгц 3D загвар шууд үүснэ — линк оруулах шаардлагагүй. Тохиргоогүй үед
     `https://<самбар>/#source=<фолдерын линк>` хаягийг хадгалж (bookmark) нээхэд мөн адил.
   - v5.3 **Литологи (геологийн баримтжуулалт)**: цооног бүрийн геологийн баримтжуулалтын
     (Geological Log) Excel файлаас From / To / код / чулуулаг / тодорхойлолтыг уншиж, 3D замналын
     дагуу чулуулгийн өнгөт интервалаар харуулна (легендэд код бүр нэг удаа; «Литологи» сонголтоор
     асааж/унтраана). Цооног бүрд нэг файл: шинэ хувилбар (Rev2 > Rev1), дараа нь сүүлд өөрчлөгдсөн
     файл; файл дотроо интервалын хуудсыг (Interval log) хураангуй / нэгж / бүтэц / RQD хуудаснаас
     илүүд үзнэ. Буруу интервал (To ≤ From) зурагдахгүй, завсрыг нөхөхгүй, давхцал болон EOH-оос
     гүн интервалыг тайлагнана. Агуулгын баганан графикт замналын дагуу литологийн тууз, хэмжилтийн
     тайлбарт тухайн гүний чулуулаг харагдана. **Литологи** таб: цооногийн литологийн багана,
     легенд, сонгосон элементийн pXRF статистик чулуулгаар (LOD-оос доош болон утгагүйг тусад нь
     тоолно), цооног бүрд ашигласан файл, хуудас, завсар, давхцал, орлуулсан файлын тайлан.
   - v5.4 **IP 3D инверсийн тор**: загвар бэлэн болмогц самбар төслийн геофизикийн фолдерыг
     (Geophysics / IP / Resistivity) хайж, нэрэндээ «3D … grid» гэсэн CSV торуудыг жагсаана (raw,
     зураг, GIS, 2D огтлолын фолдерт орохгүй). Цооногуудын дэргэд байгаа торыг (≤ 3 км) өөрөө ачаална
     (хамгийн ихдээ 2); холын торыг жагсааж, «зурагдахгүй» гэж шалтгаантай нь харуулна — координатын
     системийг таамаглахгүй. Зөвхөн хажуугийн маск ба DOI доторх нүдийг авна. Зүүн талын **IP 3D
     инверсийн тор** хэсэгт: цэнэглэгдэх чанар η (босгоос дээш, анхдагч P90) эсвэл цахилгаан
     эсэргүүцэл ρ (босгоос доош — дамжуулах хэсэг), босго, тунгалаг бус байдал, тор бүрийг
     ачаалах/хасах. Нүднүүд газрын доор байдаг тул анх зурагдахад газрын гадарга хагас тунгалаг
     болно. **IP тор** таб: уншсан мөр, авсан нүд, маскаас гадна / DOI-оос доош / утгагүй нүд, нүдний
     хэмжээ, η ба ρ-ийн статистик. Файлыг Drive-аас хэсэгчлэн уншина; юу ч хадгалахгүй.
6. **Өгөгдлийн бүрдэл** таб: илэрсэн цооног бүр, юу олдсон (координат, өндөр, азимут, налуу, EOH,
   survey, pXRF), 3D-д орсон эсэх, ороогүй бол шалтгаан. «Илэрсэн бүх цооногийг харуулах» нь
   шүүлтүүрийг үл харгалзан бүгдийг харуулна. Амсрын өндөргүй цооног үнэмлэхүй 3D-д тасархай
   «Z?» шугамаар, харьцангуй горимд гүнээр харагдана.
7. **Google газрын зураг (v4.9, сонголттой — v5.0-оос анхдагчаар унтраалттай;** зөвхөн
   `NGM_GOOGLE_MAPS_ENABLED=1` ба түлхүүр тохируулсан үед): дээд талын товчоор «Геологийн 3D», «Хиймэл дагуул», «Хуваасан»,
   «Google 3D» харагдацыг сонгоно. Эхний удаа төслийн байршлыг Google Maps-д харуулах зөвшөөрөл
   танд байгааг баталгаажуулна (Google зөвхөн харж буй газрын хүрээг авна; pXRF утга, цооногийн
   нэр илгээгдэхгүй). Амсрын координатын EPSG код эх файлд заагаагүй бол «Google газрын зураг»
   хэсэгт кодыг оруулж батална — загвар Drive-аас дахин уншилгүй шинэчлэгдэнэ. Газрын зураг дээрх
   амсар дээр дарахад тухайн цооног 3D-д тодорно, эсрэгээр ч мөн. Амсрын өндөр: хэмжсэн
   (MEASURED) эсвэл тодорхойгүй (UNKNOWN); хүсвэл Google-ийн ойролцоо өндрийг
   (GOOGLE_ELEVATION_ESTIMATED) харж болно — хадгалагдахгүй, 3D загварт орохгүй, геодезийн хэмжилт
   биш. Google 3D дээр зөвхөн гадаргын тэмдэг харагдана, газар доорх загвар нь «Геологийн 3D»
   цонхонд. Google Maps ажиллахгүй үед геологийн загвар хэвээр ажиллана.
8. **Нэмэлт тохиргоо** (v5.0: гар ажиллагаа бүгд энд): **Одоогийн өгөгдлийг шинэчлэх** — Drive дахь хамгийн сүүлийн өгөгдлийг дахин уншина.
   **Шинэ линк ачаалах** — өөр төсөл. Шинэ өгөгдөл баталгаажих хүртэл одоогийн загвар хэвээр.
   **Сессийг цэвэрлэх** — бүх өгөгдлийг серверээс устгана. Гарах эсвэл 120 минут идэвхгүй байхад
   мөн устна. Юу ч хадгалагдахгүй.

pXRF нь хээрийн скрининг хэмжилт — лабораторийн шинжилгээ эсвэл баталгаажсан нөөц биш.

## User guide (EN)

| Control | Effect |
|---|---|
| Master Project Google Drive URL + **Generate 3D Model** (click once) | Lists the project tree live, discovers collar / pXRF / survey files and the project's DEM / orthophoto (project folder + central DEM repository), and continues by itself — tables, model, terrain, orthophoto — in bounded batches until the model is complete (v5.0). v5.2 progress: the eight stages as the server runs them (project discovery · coordinate and collar validation · DEM · orthophoto · drillhole geometry · pXRF · unified 3D model · final validation), each with its state (pending / running / completed / partial / blocked / failed / skipped), current operation, files, batch and duration; DEM and orthophoto run together; the final state appears only when every scheduled step has ended |
| **Assay bars** (v5.2, default display mode) | One horizontal bar per reading, starting at its measured position, length = concentration. Side, 3D direction (azimuth), linear / log, full length in ppm and metres (auto or manual), thickness, colour by concentration or fixed, one scale for all holes or per hole, anomaly markers, baseline; numeric scale and counts (bars, below LOD, no value). Below-LOD and missing values are never zero-length bars and nothing is interpolated |
| **Lithology** (v5.3) | Lithology intervals of the geological logs drawn along the 3D trajectories in the rock colours (one legend entry per code; the **Lithology** switch turns the layer on / off). One log per drillhole: the latest revision (Rev2 over Rev1), then the most recently modified file; inside the workbook the interval-log sheet is preferred over summary / unit / structure / RQD sheets. Invalid intervals (To ≤ From) are not drawn, gaps are never filled, overlaps and depths beyond EOH are reported. The 2D assay section shows a lithology band along the trajectory and every reading's hover names the lithology at its depth |
| **IP 3D inversion grid** (v5.4) | After the model is ready the page lists the project's geophysics folders (Geophysics / IP / Resistivity; raw, figure, GIS and 2D-section folders are not entered) and the CSV files named like a 3D grid. A grid whose extent lies at the drillholes (within 3 km of the collars) loads by itself (at most 2); a grid elsewhere is listed as not drawn with the distance - no coordinate system is assumed. Only cells inside the lateral mask and the depth of investigation are kept. Sidebar: chargeability η (cells at or above a threshold, default P90) or resistivity ρ (at or below - the conductive end), threshold, opacity, load / remove per grid. The cells lie underground: the first time they are drawn an opaque terrain becomes semi-transparent (said so) |
| **IP grid** tab (v5.4) | Per grid: state and position check, rows read, cells kept, outside the lateral mask, below the DOI, without a value, off the plan grid, cell size, η and ρ statistics, masks used, seconds; the folders listed and not entered |
| **Lithology** tab (v5.3) | Strip logs of the shown holes, legend, pXRF of the selected element by lithology (logged thickness, holes, readings, median / mean / P90 / max of valid values; below-LOD and missing counted separately) and the log report: the file and sheet used for each hole, why, the intervals, gaps, overlaps, invalid intervals, superseded files and other sheets |
| **Assay bar graph** tab (v5.2) | 2D section: one hole along its collar azimuth, or the selected holes on a chosen azimuth - by default the line through their collars (projected; the largest distance from the plane is stated); actual DEM profile (cell size shown; none when no DEM covers the line), collar, projected trajectory, depth ticks and bars. A bar picked here is selected in 3D and back. Element or setting changes never re-read Google Drive |
| Early collar CRS question (only when the source does not state it) | Asked once at the start. The DEM headers say inside which DEM the collars fall in its CRS: that EPSG is offered and pre-filled as evidence (a numeric check, not proof - confirm it against the survey documentation). The confirmed code is applied by the same run |
| Area filter | Selecting an area loads its finer terrain automatically when it is not loaded yet |
| View: **Geological 3D · Satellite · Split · Google 3D** (v4.9, optional) | Shown only when the deployment enables the map (`NGM_GOOGLE_MAPS_ENABLED=1` + key); off by default since v5.0. Google Maps imagery in the browser after the user confirms the project location may be shown; Google 3D = surface overlays only |
| **Cancel** | Stops the running job; nothing is stored, the previous model stays |
| **Advanced options** (v5.0) | Every manual action: Continue processing, Refresh Current Data, Load New Link, Clear Session, Test Google Drive connection, Load / Retry terrain, hole filter, project label, datasets |
| Advanced → Hole filter | IDs or patterns (`ABDH2601,ABDH2602`, `ABDH26*`) |
| Advanced → Project label | Overrides the detected project name (display only) |
| **Refresh Current Data** | Re-reads the same link and filter; reports whether the source changed |
| **Load New Link** | Prepares a new link; the current model stays until the new one validates |
| **Clear Session** | Drops the model and confirmations from the server and the page |
| Confirmation needed (n) | Opens the schema mapping for blocking items |
| Viewport | Drag rotate · right-drag pan · scroll zoom · Reset / Top / Side N / Side E / Iso / Fullscreen |
| Display modes | Assay bars, points, coloured traces, scaled spheres, anomaly points, cross-section, collars. The camera fits the drawn drillholes; **Whole terrain** shows the full loaded DEM extent |
| Coordinate mode | **Absolute 3D** (E, N, elevation) or **Relative preview** (depth below collar) — never mixed |
| Show all discovered drillholes | Ignores the filters and shows every hole that can be placed; holes without elevation appear as dashed "Z?" lines in absolute mode |
| Terrain views | Realistic · Transparent · Drillholes only · Cutaway (N–S or E–W plane) · Top view (orthographic); terrain / orthophoto / hillshade on-off, opacity 0–100 %, resolution, vertical exaggeration 1/2/3/5×, labels, reset camera |
| **Test Google Drive connection** | Six independent minimal steps for the link (token and read-only scope, Drive API, folder metadata, immediate children as several request variants, one child folder, the first 64 KiB of one small data file) — shows which Google request fails with HTTP status, reason and Google request ID. Nothing is stored. Signed-in users only |
| Discovery & Processing tab | Each step with real counts, the files used (Drive links), CRS, terrain status, MB read, peak memory; run status (Success / Partial success / Failed); **Google Drive access diagnostics** — every folder, shortcut or file Google did not let the run read, with link, path, operation, HTTP status, Google reason, Google message, listing modes tried, retries, final status and the recommended resolution; scan scope counts (priority / neutral / other folders, folders not entered, files not relevant, identical copies, Drive requests, retries, rate-limited) |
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

Google Drive errors are classified by the **actual HTTP status and Google reason**
(`connectors/drive_errors.py`), never by the status alone. A subfolder, shortcut or file that
fails is recorded and skipped (run status *Partial success*); only a failure of the linked folder
itself or an error that affects every request (expired sign-in, missing scope, API disabled,
Workspace policy) stops the run.

| Code | HTTP · Google reason | Meaning / action |
|---|---|---|
| `ACCESS_DENIED` | 403 `insufficientFilePermissions`, `forbidden` | Google refused this item for the signed-in account — check it opens in Drive with that account; the owner may have restricted a subfolder |
| `SHARED_DRIVE_ACCESS` | 403 `teamDriveMembershipRequired` … | The request needed shared-drive membership; the app already tried every listing strategy (`user` → `drive` → `user_minimal` → `allDrives`) |
| `RATE_LIMITED` | 403 `userRateLimitExceeded` / `rateLimitExceeded`, 429 | **Not a permission problem.** Retried with exponential backoff + jitter (Retry-After honoured); if still limited, wait 1–2 min and Refresh |
| `QUOTA_EXCEEDED` | 403 `dailyLimitExceeded`, `quotaExceeded` | Cloud project's daily Drive API quota — retry later / raise the quota |
| `OAUTH_SCOPE` | 403 `insufficientPermissions` | Read-only Drive permission not granted at sign-in — sign in again and allow it |
| `AUTH_EXPIRED` | 401 `authError` / `invalidCredentials` | Sign in again; stops the run |
| `APP_NOT_AUTHORIZED`, `DOMAIN_POLICY` | 403 `appNotAuthorizedToFile`, `domainPolicy` | Sign in again / a Workspace administrator must allow the app |
| `DOWNLOAD_RESTRICTED`, `DOWNLOAD_QUOTA_EXCEEDED` | 403 `cannotDownloadFile`, `downloadQuotaExceeded` | The owner disabled download for viewers / the file's 24 h download limit — the file is skipped |
| `SHORTCUT_BROKEN` | — | A shortcut without target, or whose target cannot be opened — recorded, never followed by its own ID |
| `NOT_FOUND` | 404 | The item does not exist or the account cannot see it (Google answers 404 in both cases) |
| `DRIVE_ERROR` | 5xx `internalError` / `backendError`, no response: **Google server error** — retried twice per request, then the next listing strategy; the message says *server error on Google's side, not a permission problem*. Any **other** status/reason (not retried) | Reported with the actual status, reason and the failed request (method, parameter names, corpus, page size, attempt, duration, Google request ID). Run *Test Google Drive connection*. An unknown 403 is never relabelled "access denied" |
| `DRIVE_BACKEND_UNAVAILABLE` (502) | — (circuit breaker) | Every listing strategy kept failing with server errors, so the remaining folders were **not listed** (reported, never treated as empty) instead of repeating identical failing requests. Retry later / run the connection test |

| Other code | Meaning / action |
|---|---|
| `INVALID_URL`, `INVALID_INPUT`, `NOT_A_FOLDER` | Paste a Google Drive **folder** link; check the hole filter |
| `NOT_SIGNED_IN` | Sign in; the loaded model stays visible |
| `EMPTY_SOURCE`, `NO_HOLES_MATCH_FILTER` | Wrong folder or filter |
| `NEEDS_MAPPING` | Confirm the schema items, then the model is built |
| `NO_MODEL` | Nothing placeable; *View findings* explains why |
| `READ_INCOMPLETE` | The read stage stopped at its time budget before any model existed — **Continue processing** reads the remaining files (nothing twice) |
| `NOTHING_TO_CONTINUE`, `NO_SESSION_CONTEXT` | Every selected file was already read / the session context is gone (restart or limit) — generate the model again |
| `BUSY`, `SERVER_BUSY`, `SESSION_LIMIT` | Wait for the running job / retry in a minute |
| `TOO_MANY_FILES`, `FILE_TOO_LARGE` | Limits in `config/system.yaml` (`discovery`, `google_drive`); a table over `max_file_mb` is skipped and reported (`SKIPPED_TOO_LARGE`), not fatal |
| `CANCELLED` | The user stopped the job; nothing stored, previous model kept. Cancelled while terrain is read: the drillhole model is kept, terrain `CANCELLED` |
| `DRIVE_API_DISABLED` | The Google Drive API is not enabled in the Cloud project of the sign-in client — an administrator enables it (APIs & Services → Library) |
| `LEGACY_TERRAIN_DISABLED` (409) | v4.9: project DEM / orthophoto files are not read; the geographical view is Google Maps in the browser. The model is unchanged. (Administrators: `NGM_LEGACY_RASTER_TERRAIN=1` restores the v4.8 terrain stage) |
| `NOTHING_LOADED` (409, map consent) | No model is loaded yet — generate it, then confirm the map consent |
| `INTERNAL_ERROR` (HTTP 500) | A software defect at one processing stage. The answer names the **stage, exception type and diagnostic ID**; the Discovery panel keeps what was listed and read; the server log has the code location under the same ID. Nothing stored, previous model unchanged |
| `OUT_OF_MEMORY` (503) | The instance ran out of memory at the named stage — see *Memory limits* below. A larger instance is a paid option and needs approval |
| `TIME_LIMIT` (503) | The run exceeded `server.max_job_minutes` (20) — use the hole filter or a narrower folder |
| `JOB_LOST` (page only) | The page lost contact with its background job: the server restarted (e.g. killed for memory) or the session was cleared. Nothing stored |
| Sign-in: `NOT_ALLOWED`, `DRIVE_SCOPE_NOT_GRANTED`, `SCOPE_TOO_BROAD`, `OAUTH_*` | Account not on the allowlist, read-only Drive permission not granted, or sign-in could not be verified |

## Progressive processing and background jobs (v4.2)

The page starts a run as a background job (`POST /api/process {"async": true}` → 202 + job ID) and
polls `GET /api/progress`. As soon as the drillhole + pXRF model exists it is stored in the session
and drawn (status line: *Drillholes and pXRF are shown; terrain is being read*); terrain (DEM,
orthophoto, DEM-derived collar elevations) is added in a second phase. **A terrain failure, a
terrain time-out or a cancellation during terrain never removes the drillhole model** — the run
ends as *Partial success* with terrain `FAILED` / `CANCELLED` and a diagnostic. The final answer is
read from `GET /api/job` (kept 15 min). One job per session; `NGM_MAX_CONCURRENT_JOBS` (default 1 on
512 MB) per server; a job is stopped at `max_job_minutes`.

## Memory limits (table reading)

Tables are read one file and one sheet at a time, worksheet rows without padded empty cells (an
inflated used range such as `A1:XFD1048576` costs nothing), CSV decoded as a stream, ZIP members
decompressed one at a time (photos never). Limits (`config/system.yaml` → `discovery.limits`) are
**reported, never silently applied** — a table beyond a limit is not used at all (never truncated):

| File status | Meaning / action |
|---|---|
| `SKIPPED_TABLE_LIMIT` | Workbook / CSV larger than `max_file_mb` (100) — export the needed sheet / columns or split it |
| `LIMIT_EXCEEDED`, `PARSED_PARTLY` | A sheet has more than `max_sheet_cells` (3 000 000) stored cells, or the run's `max_total_cells` (8 000 000) would be exceeded; other sheets are used. The exact message is under *Source files* |
| `SKIPPED_MEMORY_BUDGET` | Server memory above `rss_soft_limit_mb` (400 of 512 MB) before or while reading — fewer files at a time (hole filter) |
| `ERROR: <type>` on a sheet | One malformed sheet; the other sheets and files are still read |

Such files are listed in Discovery (*Tables beyond this server's limits*) and make the run *Partial
success*. A table normaliser that fails on one table drops only that table (`TABLE_NOT_PROCESSED`).

## Google Drive listing and the connection test (v4.3)

The import lists **one folder per `files.list` request, sequentially**, with the simplest request
that works: `'<folder>' in parents and trashed = false`, `corpora=user`, `spaces=drive`,
`supportsAllDrives`, `includeItemsFromAllDrives`, `pageSize=100`, a field mask of only what the
pipeline needs — no `orderBy`, no media clauses (photos/video/audio are dropped after listing), no
OR-combined parents. (v4.1/v4.2 combined up to 40 parents per query, put 13 media clauses in the
query, asked for `capabilities` and `parents`, used `pageSize=1000` and started shared-drive folders
with `corpora=allDrives`; a server error there was retried 6 times, twice, without changing the
request.)

| Strategy (order) | Request |
|---|---|
| `user` | the request above |
| `drive` (shared drives only) | `corpora=drive` + the `driveId` read from the folder's own metadata |
| `user_minimal` | `corpora=user`, `files(id,name,mimeType)`; each data file's metadata then read with `files.get` |
| `allDrives` (last) | `corpora=allDrives` |

* A strategy is left after a Google server error (2 retries with backoff, `backend_retries`) or a
  permission-type refusal; a rate limit is retried longer (`retries`: 6) and never changes strategy.
* The first strategy that works for the linked folder is used for the rest of the run.
* **Circuit breaker:** a strategy whose requests fail with server errors for
  `circuit_breaker_failures` (2) folders in a row is switched off for the run; when all are off,
  remaining folders are reported `DRIVE_BACKEND_UNAVAILABLE` without sending requests.
* Pacing: one request at a time, ≥ 100 ms apart (250 ms after a server error, more after a rate
  limit). Run-wide retry waiting is capped (`run_retry_budget_s`).
* A subfolder that cannot be listed is reported (Partial success) — never treated as empty; only
  the linked folder itself is fatal.

**Test Google Drive connection** (`POST /api/drive-test`, signed-in users only, ≤ 40 s): steps
1 token/scope, 2 `about.get(fields=kind)`, 3 `files.get` of the folder, 4 `files.list` of its
children as variants — *minimal* (`corpora=user`, `spaces=drive`, `pageSize=100`,
`files(id,name,mimeType)`), *import field mask*, *shared drive* (`corpora=drive` + verified
`driveId`), *allDrives*, and the **exact v4.1/v4.2 request** for comparison — 5 one child folder,
6 the first 64 KiB of one small supported data file (in memory, discarded). Each step runs even if an
earlier one failed. Conclusions:

| Conclusion | Meaning |
|---|---|
| `ALL_OK` | Minimal requests work — run the import |
| `REQUEST_SHAPE` | The minimal request works but the v4.1/v4.2 request fails with a Google server error → that request shape was the likely cause of the failed import |
| `LIST_BACKEND_ERROR` | Even the minimal listing gets a Google server error → Google side or this folder; retry later, report the request ID to Google Workspace support |
| `VARIANT_FAILED`, `SUBFOLDER_FAILED`, `READ_FAILED`, `FOLDER_UNREADABLE`, `API_UNREACHABLE`, `TOKEN_INVALID`, `TIME_BUDGET` | The named step failed — HTTP status, reason and request ID are in the table |

Use the drilling folder link first (it worked with the first deployment), then the larger
acquisition / master folder.

## Diagnosing a failed run (Render logs)

Every run writes **one** structured log line — no names, links, Drive IDs or values:

```
run diag=9b73db3d status=FAILED code=INTERNAL_ERROR run_status=FAILED category=internal stage=qaqc_xyz
    last_ok=normalise exception=ValueError seconds=0.5 rss_mb=231.4 peak_mb=298.0 files_listed=14
    files_read=14 drive_issues={} drive_requests=15 drive_backend_errors=0 drive_strategy=user
    drive_circuit_open=False drive_failed=- location=engine.py:... _process <- ...
process status=FAILED code=INTERNAL_ERROR http=500 diag=9b73db3d job=... phase=- seconds=0.6 background=True
```

Google Drive requests that fail write one line each under the run's diagnostic ID (request shape
only — parameter **names**, never folder IDs, names or tokens):

```
drive request failed diag=0ba9c397 op=list_folder method=files.list strategy=user corpus=user page_size=100
    params=corpora,fields,includeItemsFromAllDrives,pageSize,q,spaces,supportsAllDrives q_parents=1 q_terms=2
    fields=16 attempt=3/3 http=500 reason=internalError ms=812 request_id=- next=give_up message=Internal Error
drive listing fallback diag=0ba9c397 from=user to=user_minimal http=500 reason=internalError
drive strategy disabled diag=0ba9c397 strategy=user consecutive_server_errors=2
drive test diag=d6e64965 step=children variant=minimal method=files.list ... status=FAILED http=500 reason=internalError
drive test diag=d6e64965 result=FAILED failed_step=children conclusion=LIST_BACKEND_ERROR seconds=0.7
```

`request_id` is Google's request/trace identifier when Google sends one (`-` otherwise).

The user sees the same **diagnostic ID** in the error message and in *Diagnostic report*. To find
the cause of a production failure:

1. Render Dashboard → service **ngm-3d-dashboard** → **Logs**; search for the diagnostic ID (or
   `run diag=`, `request failed diag=`, `job failed diag=`, `terrain stage failed`,
   `drive request failed`, `drive test diag=`). Copy the whole lines — `stage`, `exception`,
   `location`, `rss_mb` / `peak_mb`, and for Google Drive `method`, `strategy`, `http`, `reason`,
   `request_id` are the root-cause evidence.
2. No `run diag=` line for the attempt and the page says *contact lost* → the process was killed:
   Render → **Events** shows *"Instance failed: out of memory"* (or a deploy/restart), and
   **Metrics → Memory** shows the peak at that time. That is an OOM kill (proxy answers 502), not
   an application HTTP 500.
3. `category=memory` / `OUT_OF_MEMORY` → see *Memory limits*; `category=internal` → a defect: send
   the line (it holds no data) to the maintainer.

## Targeted discovery and stage budgets (v4.4)

One link (master project, acquisition or drilling folder). The *Discovery plan* in *Discovery &
Processing* shows how it was read: **targeted** (drilling folder found and read first), **drilling
folder** (the link itself), or **full scan** (no drilling folder found). Terrain folders are listed
after the model; other-topic folders are named but not entered.

Stages and budgets (`stages` in `config/system.yaml`; seconds, within the 20-minute job limit):

| Stage | Steps | Budget / reserve for later stages |
|---|---|---|
| A Drillhole discovery | locate + list drilling folder(s) | 420 / 300 |
| B Collar and pXRF | read tables (collar, survey first) | 480 / 120 |
| C Model publication | build + publish the drillhole model | — |
| D Terrain discovery | list terrain folders, raster metadata | 150 + 90 |
| E DEM / F Orthophoto | windows for the selected area | 120 / 90 |
| G Collar elevations | DEM sampling, model update | — |

A stage at its budget stops and the run is *Partial success* with the stage named (*Discovery &
Processing → Performance by stage*). Terrain that did not finish: **Retry terrain**; another
area: choose it in *Area* and **Load terrain** — the drillhole files are not read again. If the
button says the context is gone (server restart or limit), generate the model again.

Log lines (counts only) for each run:

```
stage diag=1a2b3c4d run=import key=A name=drillhole_discovery status=DONE seconds=41.2 requests=118
    retries=0 rate_limited=0 backend_errors=0 retry_wait_s=0.0 throttle_wait_s=11.8 api_s=27.3
    compute_s=2.1 folders=96 files=208 downloads=0 mb=0.0 peak_mb=180.5
```

For a slow or stopped import send the `stage diag=<ID>` and `run diag=<ID>` lines: `api_s` /
`throttle_wait_s` / `retry_wait_s` (Google latency, pacing, retries) against `compute_s`
(parsing, rasters, serialisation) show where the time goes.

## Source selection, Continue processing, raster support (v4.5)

**Datasets.** Each table file is classified from its folder path and name before download
(`discovery.provenance` keywords): *actual* field data of the **latest field year** (from year
folders that hold actual tables — never configured) is the default model; *earlier years*,
*planned*, *historical*, *processing / QA-QC* and files marked *delete / obsolete / old / backup*
(`REVIEW_FLAGGED`, never imported) are listed with their reason in *Discovery & Processing →
Datasets* and can be ticked under *Datasets* before Generate. Planned collars give hole IDs only.
Equivalent exports (same name as .xlsx / Google Sheet / .csv in one folder) are read once.
Integrated pXRF tables replace the original per-hole files only after validation (see the
implementation report); option *raw files* reads every original.

**Continue processing.** When stage B stops at its budget the files not read are listed
(`NOT_READ_TIME_BUDGET`) and **Continue processing** reads only those and merges them into the
model (the button shows how many are waiting). It does not raise any limit.

**Raster support.** `GET /healthz` → `terrain`: `rasterio_available`, `rasterio_version`,
`gdal_version`, `GTiff_driver`, `COG_read_support`, `ECW_read_support`, `terrain_enabled`,
`import_error`. Inside the image: `python -m ngm3d.cli terrain-check` (synthetic rasters only).
`import_error` naming a shared library (e.g. `libexpat.so.1`) means a system package is missing in
the image, not that rasterio is absent.

**Memory.** Terrain grids are sized from the measured process memory (`terrain.memory_limit_mb`,
env `NGM_TERRAIN_MEMORY_LIMIT_MB`); the report's `memory` block gives RSS, limit, headroom and
grid size. Table reading keeps its own guard (`discovery.limits.rss_soft_limit_mb`).

## Central DEM repository, collar CRS, large DEMs, depth completeness (v4.6)

**Repository.** Set env `NGM_DEM_REPOSITORY_URLS` (Render dashboard → Environment; one or more Drive
folder links, comma separated; read-only access for the signed-in users is enough). Users still
enter one project link. *Terrain report → Central DEM repository* shows per repository: `SEARCHED`,
`SEARCH_INCOMPLETE` (folders not listed in time - Retry terrain), `NOT_ACCESSIBLE` (code + reason:
the account cannot open it), the rasters matched by name, the footprint candidates and the project
names used. "No DEM in the central repository matches" appears only after every repository was
searched completely.

Without a name match only `terrain.repository_spatial_candidates` DEMs are header-checked by footprint. v5.4.2:
once the collar CRS is confirmed, DEMs whose name states that EPSG are checked first (an order, never proof -
the collars must fall inside the DEM). With `NGM_DRIVE_ACCESS=service_account`, share the project's top folder
(the one named after the project) with the service account so the project name can be read from the parent
folders and the DEM is matched by name.

| Raster status (v4.6) | Meaning / action |
|---|---|
| `AMBIGUOUS_PROJECT_MATCH` | DEMs named for different projects all match - choose one with *Use this DEM* |
| `NOT_SELECTED_BY_USER` | Another DEM was chosen for this project |

`name_check` compares the EPSG / pixel size / vertical datum in a raster's name with its metadata
(a mismatch is shown, never corrected). `layout` gives the internal structure; `cog_required` +
`cog_hint` means the file is too large to read in parts - the owner runs the shown
`gdal_translate -of COG …` command and puts the COG next to the original (no server upgrade).

**Collar CRS.** If the collar CRS is not stated, *Terrain → Confirm the collar coordinate system*
lists suggestions (collars inside a raster's footprint in its CRS; agreement with source text such
as *UTM zone 49*) - they are never applied automatically. Confirm a suggestion or type the EPSG code
from the survey documentation; the confirmation is recorded with the signed-in user and applies to
this session only.

**Depth completeness.** *Data QA/QC → Completeness by hole*: `Candidate_Missing_Depths` only for a
gap that is a whole multiple of the regular spacing with regular steps on both sides;
`Irregular_Gaps` for any other unusual step (e.g. a spacing change) - not confirmed missing data.
`Data_Gap` separates "no pXRF" from "pXRF measured; hole not placed / relative only".

## Memory budget and instance restarts (v4.8)

| Setting (env) | Default (512 MB instance) | Meaning |
|---|---|---|
| `NGM_MEMORY_TARGET_MB` | 350 | Normal operation stays below it (reported only) |
| `NGM_MEMORY_SOFT_MB` | 380 | Above it no new job, table file or terrain read starts |
| `NGM_MEMORY_HARD_MB` | 420 | No allocation starts if its estimate would end above it; a running job stops at its next step when the container reaches it |

The figures are the container's (cgroup working set), scaled automatically on a larger instance.
`GET /healthz` → `memory` (state, used, container peak, limit, OOM kills). The page header shows the
server boot ID and the memory state.

- **"Memory budget" (HTTP 503 `MEMORY_BUDGET`)** - the step was not started (or was stopped) to
  keep the server alive; the loaded model is unchanged. Wait a minute and retry, or use a hole
  filter / fewer files; unread files are read later with *Continue processing*.
- **"The server restarted"** (boot ID changed) - every session's model is lost (memory only).
  Check Render → the service → *Events* at that time: "Out of memory" = the budget did not hold
  (report the `memory state=` lines before it); "health check failed", a deploy, or the free
  instance's sleep are the other causes. The `server start … oom_kills=` line after a restart
  shows the container's OOM-kill count.
- Render log lines: `memory state=OK|ABOVE_TARGET|SOFT_LIMIT|HARD_LIMIT used_mb=… container_mb=…
  jobs=… stages=…`, `job refused code=MEMORY_BUDGET`, `job stopped code=MEMORY_BUDGET`,
  `table file skipped: memory budget`, `run diag=… container_mb=… container_peak_mb=…`.
- **Large DEMs.** Tiled GeoTIFF / COG with overviews: windows and overviews only. A striped DEM
  without overviews: read row-sampled (only the strips the coarse terrain grid needs). If even that
  does not fit, the terrain report gives `WINDOW_TOO_LARGE` with the exact `gdal_translate -of COG`
  command - convert the DEM and place the COG next to it.

## Sessions, sign-in renewal and recovery (v4.7)

| Setting (env) | Default | Meaning |
|---|---|---|
| `NGM_SESSION_IDLE_MINUTES` | 120 | Ends a session without user activity (heartbeats do not count; a running job never expires) |
| `NGM_SESSION_MAX_HOURS` | 8 | Maximum lifetime, counted from the last Google sign-in (signing in again with the same account renews it) |
| `NGM_SESSION_WARN_MINUTES` | 10 | Warning shown before either limit |

- The header shows the remaining time. *Stay signed in* renews the idle timeout; near the
  maximum lifetime *Sign in again* keeps the model (same account).
- Google access tokens (1 h) are renewed automatically with the refresh token held in server
  memory. If renewal is impossible, Drive steps answer **Sign in again with the same account** -
  the model stays, and an interrupted terrain / Continue step resumes after sign-in.
- Another Google account never sees the previous user's model.
- **Server restart / free-instance sleep / out-of-memory restart: the model is lost** (memory
  only; no disk, database or browser copy). The page says so with the server start time; import
  again. The page's heartbeat keeps the instance awake while it is open with a live session.
- Render log lines: `server start boot=…`, `session ended reason=IDLE_TIMEOUT|MAX_LIFETIME|SIGNED_OUT|
  EVICTED_SESSION_LIMIT`, `sign-in ok recovered=none|same_session|earlier_session`,
  `token renewed`, `token renewal failed`, `precheck crs=… dem_candidates=…`.

**DEM-first CRS.** During an import an *Early check* box shows the collar CRS, the repository DEM
candidates and, if needed, an EPSG input - confirm it while pXRF is still being read. *Terrain
report → DEM check* lists every step and the reason a DEM is not used (e.g. *NGM_DEM_REPOSITORY_URLS
is not set on the server*). `GET /healthz` → `dem_repositories_configured` shows the number of
repository links the server has (count only).

## Terrain statuses (Discovery / Data Completeness tabs)

| Raster status | Meaning / action |
|---|---|
| `PENDING` (terrain) | Still being read — the drillhole model is already shown |
| `CANCELLED` / `FAILED` (terrain) | Terrain stopped; the drillhole model is complete without it (see the diagnostic) |
| `OK` | Used (geometry, texture or hillshade) |
| `DERIVED_PRODUCT` | Index, FeOx, magnetics, classification, interpreted geological map … — never used as elevation or orthophoto |
| `ELEVATION_UNCONFIRMED` | Elevation-like values but no DEM/DSM name or folder — set the role to DEM if correct |
| `RGB_RENDERING_NOT_ORTHO`, `GRAYSCALE_UNUSED`, `MULTISPECTRAL_NOT_RGB` | Not used as orthophoto; override the role if it is one |
| `CONTENT_MISMATCH`, `OVERRIDE_REJECTED_CONTENT` | Name or override says DEM/ortho but the content does not |
| `DRIVER_UNAVAILABLE` | ECW / MrSID: export GeoTIFF/COG with overviews (e.g. `gdal_translate -of COG`) and put it in the project |
| `NOT_GEOREFERENCED`, `UNREADABLE` | No transform / file could not be opened |
| `READ_BUDGET_EXCEEDED`, `TIME_LIMIT`, `WINDOW_TOO_LARGE` | The area window is too large to read without overviews — add internal overviews (COG) |
| `NOT_INSPECTED_LIMIT` | More rasters than `terrain.max_rasters_inspected`; DEM/ortho names are inspected first. v5.1: DEM candidates have their own limit (`terrain.max_dem_inspected`), so other rasters never push a DEM out |
| `NO_VALID_SAMPLE` (v5.1) | The raster opened but every sampled window (collar cells, centre, quadrants) was NoData - the DEM does not cover the collars with values |
| `ORTHOPHOTO_CONVERSION_REQUIRED` / `DEM_CONVERSION_REQUIRED` (v5.1) | ECW / MrSID: not opened (0 bytes read). The note gives a `gdal_translate -of COG` command; the conversion runs in an authorised cloud environment and the result is added to Drive only with your approval |
| `REJECTED` (v5.1 outcome) | A DEM / orthophoto candidate was opened but failed a check - see *Primary DEM* (first failed check) |
| `RUNTIME_UNSUPPORTED` (raster) / `UNSUPPORTED_RUNTIME` (terrain, stages E–G) | Raster support could not be loaded on the server — the rasters are listed by name, never reported as *not found*. Check `GET /healthz` → `terrain` |
| `MEMORY_LIMIT` note / `RESOURCE_LIMIT` (terrain, stages E–F) | Not enough memory headroom for a terrain grid on this instance — the report gives RSS, limit and headroom; the drillhole model is complete. Retry terrain later; a larger instance needs approval |

Each DEM / orthophoto step in *Discovery & Processing* also shows one outcome: `NOT_SEARCHED`,
`SEARCH_INCOMPLETE`, `NOT_FOUND` (only after a complete search with raster support), `FOUND`,
`UNSUPPORTED`, `INCOMPATIBLE_CRS`, `OUTSIDE_COVERAGE`, `RESOURCE_LIMIT`, `UNREADABLE`, `LOADED`.

| Alignment | Meaning |
|---|---|
| `SAME_CRS`, `REPROJECTED` | Overlaid on the collars |
| `RASTER_CRS_MISSING` | No CRS in the raster or sidecars — not overlaid |
| `COLLAR_CRS_UNKNOWN` | Collar CRS not stated — confirm it (*Terrain → Confirm the collar CRS* or schema item `crs`); suggestions are shown, never applied |
| `NO_OVERLAP` | The raster does not cover the drillholes |

## Google Maps, collar CRS and load diagnostics (v4.9)

- **Setup**: `docs/google_maps_setup.md` (APIs, key restrictions, quotas, budget alerts, Render variable
  `NGM_GOOGLE_MAPS_API_KEY`). `/healthz` → `maps.configured` (never the key) and `legacy_raster_terrain`.
- **Raster-free by default**: no DEM repository is listed, no raster is read, terrain status `DISABLED`;
  the discovery checklist shows *Map (Google)* — done when the collar EPSG is known, warning otherwise.
- **Collar CRS**: a CRS stated in the source or confirmed by the user — never guessed. Confirmed while an
  import runs, it is applied before the model is built; confirmed while the model was being built, the
  run's answer carries `crs_pending` and the page rebuilds the model from session memory (job `crs`, no
  Drive request). Log lines: `crs confirmed during job`, `crs pending after run kind=… rebuild=…`.
- **Page load diagnostics**: when the page cannot load or draw a model it shows the step, endpoint, HTTP
  status, error code and a diagnostic ID; the server logs `client error diag=<id> stage=… kind=…
  endpoint=… http=… exception=… code=… model_version=… boot=…` (fixed tokens only; free text is logged
  as `invalid`). A drawing error in one panel is reported as such and the model stays loaded.
- **Map statuses** (sidebar *Google map*): not configured · consent required · CRS required · no collars ·
  loading · ready · key refused · load error · timed out · collars outside the CRS area. Google 3D:
  loading · loaded · no response (30 s) · unavailable (2D map shown).
- **Map errors never affect the model**: refused key (website restriction, API not enabled, billing),
  load errors and 3D failures are shown in the map pane only; the page's map errors are logged with
  `kind=google_maps` and a code (e.g. `AUTH_FAILURE`, `IMPORT_FAILED`, `OVER_QUERY_LIMIT`).
- **Browser checks**: `python -m tests.bench.maps_browser --channel msedge` (local, synthetic, Google Maps
  replaced by a stub — no key, nothing sent to Google).

## IP 3D inversion grids (v5.4)

- **Where they are found.** The discovery plan notes geophysics folders (`config/system.yaml` → `ip.folder_keywords`)
  among the other-acquisition topics without entering them; with a drilling folder as the link its geophysics
  sub-folders are noted too. Linking only a drilling folder that has no geophysics sibling means IP is not
  searched (the IP tab says so) - link the project / acquisition folder.
- **Scan** (`geophysics/ip_grid.py` `scan`, after the model, `POST /api/ip {action: scan}`): breadth-first, at most
  `max_folders` folders and `max_depth` levels, folders named like model / 3D / inversion first, `skip_folder_keywords`
  (raw, figures, GIS, VTK, scripts, sections, 2D) not entered; files matching `grid_file_pattern` (3D + grid, CSV).
  Each file is inspected with two ranged reads (64 KB head + tail): columns (aliases for E / N / elevation /
  depth / eta / rho / log10 rho / lateral and DOI masks), the spacing in the file name, an approximate extent.
- **Position check.** A grid is drawn only when its plan extent lies within `near_km` of the collars of the holes in
  absolute 3D (`AT_DRILLHOLES`); farther → `AWAY_FROM_DRILLHOLES` (listed, distance stated, not drawn); no collars →
  `POSITION_UNKNOWN`. The check is repeated with the exact extent after loading. A grid with depth but no elevation
  (`NO_ELEVATION`) is never placed on a guessed surface.
- **Load** (`POST /api/ip {action: load, key}`): the session lock and a job slot are held, memory is admitted from an
  estimate (30 MB + 0.4 x file MB), the file is streamed in `chunk_mb` ranges (never fetched whole) and cells inside the
  lateral mask and the DOI with a position and a value are kept: plan indices uint16, elevation / eta / log10 rho /
  depth float32 (a 57 MB grid keeps a few MB). Every other row is counted (outside lateral, below DOI, no value,
  off the plan grid). A surface-following mesh is fine: elevation is kept per cell, never resampled. Cancel stops it.
- **Drawing** (`GET /api/ip_grid?key=&prop=eta|rho&vmin=&below=1`): one property above (eta) or below (rho) the
  threshold, at most `max_points` cells (the most extreme kept, the rest counted); the page draws square markers with
  their own colour bar in the absolute frame only. At most `max_loaded` grids per session; released with the session.
- **Never**: written anywhere, IDs sent to the page (entries are `g1`, `g2`...), names in logs (counts and seconds only).

## Lithology from the geological logs (v5.3)

- **Source tables.** A sheet with From / To and a lithology code or rock name is a geology table
  (`discovery/classify.py`; header spellings in `config/schema_aliases.yaml` → `Lith_Code`, `Lithology`,
  `Comment`). Intensity columns named like element symbols (Cl, Mo, Li...) never make a log a pXRF table.
  Logs inside drillhole folders are read with the other drilling tables (folder keyword `logging`).
- **One log per hole** (`normalization/lithology.py` `select_lithology`): per workbook the interval-log
  sheet (sheet name and code / description columns; summary, unit, structure, run / RQD and code-list sheets
  rank lower); per hole the latest revision in the file name (`_Rev2`, `_v3`; folder names are ignored), then
  the most recently modified file, then the most intervals. The model summary (`summary.lithology`,
  `statuses.lithology`) and the page's log report state the choice and the superseded files.
- **Validation.** `To ≤ From` → `LITHOLOGY_INVALID_INTERVAL` (not drawn); overlaps → `LITHOLOGY_OVERLAP`;
  intervals deeper than the collar EOH → `LITHOLOGY_BEYOND_EOH`; gaps are counted with their length and stay
  gaps. Traces are drawn to the deepest logged interval when no EOH is given.
- **Statuses.** `LITHOLOGY_READY` (every drawn log is clean), `LITHOLOGY_PARTIAL` (log issues), `NOT_DRAWN`
  (logs name no hole of the model), `NOT_FOUND` (no log table read). Holes without a log and logs without a
  hole in the model are counted in the reason.
- **Colours** (`config/visualization.yaml` → `lithology`): ordered rules on the rock name, then the code;
  unmatched codes take the fallback colours in a fixed order (by logged thickness). Descriptions longer than
  `max_description_chars` are shortened with a visible "…".

## Eight stages, ECW and assay bars (v5.2)

- **Stages** come from `ngm3d.coordinator.RunStages` (`/api/progress` → `run_stages`; the job result and the
  model summary carry the final snapshot). With a collar CRS stated in the source, the DEM and orthophoto are
  read right after the collars and before pXRF, and the model is built once. When the CRS must be confirmed,
  the drillhole model is shown first and the DEM follows; the stage list shows the real order (`order`).
- **Run status:** `COMPLETE_SUCCESS` only with drillholes, pXRF, DEM terrain and the orthophoto texture;
  otherwise `PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE`, `PARTIAL_SUCCESS — TERRAIN_READY,
  ORTHOPHOTO_UNAVAILABLE` (with the reason) or `FAILED`. A stage stopped by an earlier one is `BLOCKED`, never
  `NOT_NEEDED`.
- **ECW:** never opened without a verified decoder and a declared server licence (`/healthz` → `terrain.ecw`).
  The orthophoto stage then says `ECW_DECODER_UNAVAILABLE` or `ECW_LICENCE_REQUIRED` with the COG command; a
  COG copy with the same name stem is used automatically (`SUPERSEDED_BY_COG`). See `docs/ecw_conversion.md`.
- **Orthophoto at Generate:** the overview terrain is draped with the RGB orthophoto when one is readable
  (`ortho_texture` budget); `terrain_report.alignment` lists the CRS / extent / pixel size / bands / NoData /
  overlap / orientation checks.

## Targeted DEM discovery (v5.1)

- **Primary DEM panel** (under the terrain status): the best DEM candidate, its decision (`SELECTED` /
  `REJECTED` / `NOT_USED`), the first failed check, bytes read and the budget left. *Data Completeness* lists
  up to 8 DEM candidates with every check, the read budgets per purpose and the collar elevation table.
- **Checks, in order:** listed → format → inspected → access → read budget → opened → georeferenced → CRS →
  collar coverage → content → valid at collars → selection → vertical datum → range reads → terrain read.
- **Generate** draws the coarse DEM overview (about 20 m cells, shaded relief and elevation colours) around
  every collar group. Selecting an area loads its detailed terrain and the orthophoto.
- **Statuses** are separate: drillholes, DEM, orthophoto, collar elevation, terrain, unified. When terrain was
  expected but none could be shown, the run is `PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE` with
  the reason. Stages E–G show `BLOCKED` (an earlier check stopped them), `FAILED` or `SKIPPED` with a reason.
- **Read budgets** (`terrain.budgets`, inside `terrain.max_read_mb` 350 MB): DEM inspection 48 MB, collar
  sampling 40 MB, DEM terrain 160 MB, orthophoto inspection 24 MB, orthophoto texture 78 MB. A stop names its
  budget.

## One click, automatic continuation and terrain sources (v5.0)

- **One run per Generate.** The server coordinates one job and builds the model progressively:
  - import;
  - *continue* steps while table files are still waiting, reading only those files, never one twice;
  - a *terrain* step when a confirmed collar CRS differs from the model's (*crs* in raster-free mode);
  - one *terrain* retry when terrain did not finish.

  Between steps the job keeps the session's packed tables, frees memory and publishes the model
  (page phase `partial`). It also renews the Google token before each Drive step. The log shows one
  line per step (`auto step job=… kind=… step=n batches=n files_waiting=n`) and one at the end
  (`auto run done …`). Neither contains a name, link or value.
- **Bounded.** Config `auto` sets the limits:
  - `max_batches` (12);
  - `terrain_retries` (1);
  - `run_minutes` (60, the whole run);
  - a minimum time per step.

  `NGM_AUTO_CONTINUE=0` turns automatic continuation off. The job stops with a reason and keeps the last
  good model:

  | Reason | Meaning |
  |---|---|
  | `NO_PROGRESS` | A batch read no file. |
  | `MAX_BATCHES` | The batch limit was reached. |
  | `RUN_TIME_LIMIT` | The overall run time was used up. |
  | `MEMORY_BUDGET` | The next step's estimate does not fit (the session is kept for *Continue*). |
  | `AUTH_EXPIRED` | Sign in again; the run resumes. |
  | `CANCELLED` | The user cancelled the run. |
  | `SESSION_CLEARED` | The session was cleared. |

  The page shows the reason, how many files are still waiting, and *Advanced options → Continue
  processing*.
- **Collar CRS.** A CRS stated in the collar table is used. Otherwise the early precheck runs after the
  collar tables are read and before pXRF:
  - it reads only the header of up to three candidate DEMs (CRS and bounds, a few KB to a few MB in
    range requests, at most 16 MB and 20 s);
  - it reports how many collars fall inside each DEM when read in that DEM's CRS;
  - that EPSG is offered and pre-filled. It is evidence for the user, never applied alone, and the DEM's
    file name is never evidence. A confirmed code is applied by the same run.
- **DEM choice.** A candidate is found:
  - by name (project folder name, its parents and the env `NGM_PROJECT_ALIASES` hints);
  - or by footprint.

  It is then verified by its metadata: CRS alignment, collars inside its bounds and on valid cells,
  resolution, the vertical check against measured collars, and layout (tiled / striped, overviews).
  - When several projects match by name, the DEM with the most valid collars is chosen automatically
    (`NOT_SELECTED_AUTO` for the others). A true tie stays a user choice (*Use this DEM*).
  - The reasons are listed in *Data Completeness → Selected rasters and why*.
  - An optimised copy beside the original (same name plus `_COG`, `cog`, `optimised` or `cloud optimised`,
    tiled with overviews) is used instead of a striped original (`SUPERSEDED_BY_OPTIMISED`).
- **Orthophoto.** An orthophoto must be a real RGB / RGBA image. FeOx, index, geophysics, geological or
  classification maps are derived products and never drape the terrain.
  - ECW and MrSID cannot be decoded by the image's GDAL. They are reported `DRIVER_UNAVAILABLE` with the
    GeoTIFF/COG needed, and a GeoTIFF/COG equivalent in the folder is used.
  - Without one, the DEM is shown without an image. No image is ever invented, and Google imagery is never
    used.
- **Collar elevations.** A missing RL is sampled from the DEM only after the CRS and vertical checks:
  `DEM_DERIVED`, an estimate, never survey-grade. Measured elevations are never replaced. When the collar
  table has no measured elevation at all (`NO_SURVEYED_COLLARS`), every collar takes the DEM's vertical
  reference, so no datum is mixed. The report says so.
- **Resolution.**
  - Overview: about 20 m (`terrain.overview_cell_m`).
  - Selected area: 2–5 m (`terrain.target_cell_m`), never finer than the DEM.
  - Collars: sampled at native resolution.
  - Selecting an area in the filter loads its terrain automatically.
- **Preparing a large DEM once (recommended for striped / overview-less files such as a 1.3 GB LiDAR
  export).** A Cloud-Optimised GeoTIFF is read in small windows and overviews instead of row samples.
  The conversion must run in an **authorised cloud environment**, never on a personal computer. The
  result is added to Drive only with the data owner's approval; the dashboard never writes to Drive.
  ```bash
  gdal_translate -of COG -co COMPRESS=DEFLATE -co PREDICTOR=3 -co BLOCKSIZE=512 -co OVERVIEWS=AUTO \
    -co BIGTIFF=IF_SAFER  <DEM>.tif  <DEM>_COG.tif          # float elevation grid
  gdal_translate -of COG -co COMPRESS=JPEG -co QUALITY=90 -co OVERVIEWS=AUTO \
    <ortho>.ecw  <ortho>_COG.tif                          # needs a GDAL build with the ECW driver
  ```
  Put the `_COG.tif` file next to the original. It is found and preferred automatically, with no
  setting.
- **Deployment settings.**
  - `NGM_DEM_REPOSITORY_URLS`: the central DEM repository folder link(s). On Render it is entered in the
    dashboard (Environment). `/healthz → dem_repositories_configured` shows how many are set.
  - `NGM_DRIVE_ACCESS=service_account` + `GOOGLE_SERVICE_ACCOUNT_JSON` (v5.4, optional): signed-in users on the
    allowlist read Drive through one read-only service account, so a colleague without access to the Drive
    folders still sees the model, terrain and IP grids; the sign-in asks for the e-mail only. Share the project
    and DEM repository folders with the service account (Viewer). Setup: `docs/google_auth_setup.md` (Shared reader).
  - `NGM_DEFAULT_SOURCE_URL` (v5.3, optional): a Google Drive folder link that the page opens right after
    sign-in, without typing it (generated once per session; a model already in the session, or a link in the
    address `#source=...`, takes precedence). Served to signed-in users only. Without the setting, a bookmark
    `https://<dashboard>/#source=<folder link>` does the same for one person.
  - `NGM_RASTER_TERRAIN=0`: the v4.9 raster-free mode.
  - `NGM_GOOGLE_MAPS_ENABLED=1` + `NGM_GOOGLE_MAPS_API_KEY`: the optional map.
- **Browser checks (synthetic):**
  ```bash
  python -m tests.bench.serve_workload --port 8080 --read-budget 8 --cluster-m 1000
  python -m tests.bench.browser_workflow http://127.0.0.1:8080 --channel msedge --areas 3 --expect-area-load
  ```
  Set `PYTHONPATH=src;.` (Windows) or `src:.` (Linux) outside pytest.

## Administration

| Task | How |
|---|---|
| Deploy / update | [hosting.md](hosting.md) (Render Blueprint or Cloud Run, one instance) |
| Who may sign in | `NGM_ALLOWED_DOMAINS`, `NGM_ALLOWED_EMAILS` |
| Session limits | `NGM_SESSION_IDLE_MINUTES` (30), `NGM_SESSION_MAX_HOURS` (8), `NGM_MAX_SESSIONS` (20), `NGM_MAX_CONCURRENT_JOBS` (1), `NGM_MAX_JOB_MINUTES` (20) |
| Table-reading memory guard | `NGM_RSS_SOFT_LIMIT_MB` (default 400 = `discovery.limits.rss_soft_limit_mb`; `0` turns it off) |
| Health check | `GET /healthz` |
| Real-data integration test | Actions → *Real-data integration test* (private repository, read-only service account; counts only) |
| New instrument format / header spelling | `config/instrument_profiles.yaml`, `config/schema_aliases.yaml` |
| Local UI check (synthetic data only) | `python -m ngm3d.cli demo` → http://127.0.0.1:8050 |
