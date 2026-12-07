"""SYNTHETIC test fixtures. NOT real exploration data.

All values are generated deterministically in memory (nothing is written to disk).
Hole IDs (FXDH..., BRC-...) and project names are fictitious. The *structure* mimics
real-world situations: per-hole folders, the same export saved as .xlsx/.csv/Google
Sheet, Bruker files without units, QC samples, typos in hole IDs, Cyrillic headers,
X=Northing survey convention, downhole surveys, ZIP archives.
"""

from __future__ import annotations

import io
import zipfile

import numpy as np
from openpyxl import Workbook

ALPHA_FOLDER_ID = "1FixtureAlphaFolder000000000000"
BETA_FOLDER_ID = "1FixtureBetaFolder0000000000000"
ALPHA_URL = f"https://drive.google.com/drive/folders/{ALPHA_FOLDER_ID}?usp=sharing"
BETA_URL = f"https://drive.google.com/drive/folders/{BETA_FOLDER_ID}"
ALPHA_NAME = "Fixture Alpha 2026"  # synthetic folder names (Drive folder titles)
BETA_NAME = "Beta Ridge Project"

# hole: (E, N, RL, azimuth, dip, EOH)
ALPHA_HOLES = {
    "FXDH2601": (600100.0, 5100200.0, 1250.0, 45.0, -60.0, 50.0),
    "FXDH2602": (600300.0, 5100150.0, 1248.5, 90.0, -70.0, 40.0),
    "FXDH2603": (600250.0, 5100400.0, 1255.0, 0.0, -90.0, 30.0),
    "FXDH2604": (600400.0, 5100600.0, None, 135.0, -60.0, 35.0),  # no RL -> relative only
    "FXDH2605": (600500.0, 5100300.0, 1260.0, 180.0, -55.0, 45.0),
    "FXDH2606": (600700.0, 5100500.0, 1262.0, 270.0, -65.0, 40.0),
}
ALPHA_AREA = {"FXDH2601": "1. Alpha North", "FXDH2602": "1. Alpha North", "FXDH2603": "1. Alpha North",
              "FXDH2605": "2. Alpha South", "FXDH2606": "2. Alpha South"}
VANTA_ELEMENTS = ["Mg", "Al", "Si", "P", "S", "K", "Ca", "Ti", "Mn", "Fe", "Cu", "Zn", "As", "Pb", "Mo"]
_BASE_PPM = {"Mg": 9000, "Al": 70000, "Si": 250000, "P": 800, "S": 1500, "K": 20000, "Ca": 30000, "Ti": 3000,
             "Mn": 900, "Fe": 50000, "Cu": 120, "Zn": 90, "As": 15, "Pb": 25, "Mo": 6}


_XLSX_CACHE: dict[str, bytes] = {}


def xlsx(sheets: dict[str, list[list]]) -> bytes:
    """Workbook bytes; identical content gives identical bytes (openpyxl embeds timestamps), like
    an unchanged file in Drive keeps its checksum."""
    key = repr(sheets)
    if key not in _XLSX_CACHE:
        _XLSX_CACHE[key] = _xlsx(sheets)
    return _XLSX_CACHE[key]


def _xlsx(sheets: dict[str, list[list]]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def csv_bytes(rows: list[list], sep: str = ",", encoding: str = "utf-8") -> bytes:
    def cell(v):
        return "" if v is None else str(v)
    return ("\n".join(sep.join(cell(v) for v in r) for r in rows) + "\n").encode(encoding)


def _value(rng: np.random.RandomState, el: str, depth: float, hole: str) -> object:
    base = _BASE_PPM[el]
    v = base * float(np.exp(rng.normal(0, 0.35)))
    if el == "Cu" and 18 <= depth <= 24 and hole in ("FXDH2601", "FXDH2602"):
        v *= 25  # synthetic anomaly
    if el in ("As", "Mo") and rng.rand() < 0.3:
        return "<LOD"
    if el == "Pb" and rng.rand() < 0.1:
        return "ND"
    return round(v, 2)


def vanta_rows(hole: str, depths, rng, start_index: int = 1, extra: list[tuple[str, float | None]] | None = None,
               serial: str = "840123", method: str = "GeoChem (3 beam)") -> list[list]:
    header = ["Instrument Serial Num", "Test Index", "Date", "Time", "Method Name", "Test Label", "Units"]
    for el in VANTA_ELEMENTS:
        header += [f"{el} Concentration", f"{el} +/- 3 Sigma"]
    rows = [header]
    idx = start_index
    labels = [(f"{hole}_{d:g}", d) for d in depths] + list(extra or [])
    for label, d in labels:
        row = [serial, idx, "2026-10-15", f"{8 + idx // 60:02d}:{idx % 60:02d}:00", method, label, "ppm"]
        for el in VANTA_ELEMENTS:
            v = _value(rng, el, d if d is not None else 0.0, hole)
            row += [v, None if isinstance(v, str) else round(float(v) * 0.05, 3)]
        rows.append(row)
        idx += 1
    return rows


def bruker_rows(hole: str, depths, rng) -> list[list]:
    """Bruker-style export WITHOUT units (Fe values are percent-sized, Cu/Zn ppm-sized)."""
    rows = [["File #", "DateTime", "Name", "Application", "Cal Check", "Fe", "Fe Err", "Ca", "Ca Err",
             "Cu", "Cu Err", "Zn", "Zn Err"]]
    for i, d in enumerate(depths, start=1):
        rows.append([i, f"2026-09-01 10:{i:02d}", f"{hole}_{d:g}", "GeoExploration", "PASS",
                     round(4.8 * float(np.exp(rng.normal(0, 0.2))), 3), 0.05,
                     round(3.1 * float(np.exp(rng.normal(0, 0.2))), 3), 0.04,
                     round(110 * float(np.exp(rng.normal(0, 0.3))), 1), 8.0,
                     round(85 * float(np.exp(rng.normal(0, 0.3))), 1), 6.0])
    return rows


def alpha_files(extra_refresh: bool = False, collar_update: bool = False) -> dict[str, bytes]:
    rng = np.random.RandomState(2601)
    files: dict[str, bytes] = {}
    collar = [["Coordinate system: WGS 84 / UTM zone 48N"], ["SYNTHETIC FIXTURE - not real data"], [],
              ["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"]]
    for h, (e, n, z, az, dp, eoh) in ALPHA_HOLES.items():
        if collar_update and h == "FXDH2605":
            e += 12.5
        collar.append([h, e, n, z, az, dp, eoh])
    planned = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"],
               ["FXDH2701", 601000, 5101000, 1270, 0, -60, 100]]
    files["FXA_COLLAR.xlsx"] = xlsx({"Collar": collar, "Planned 2027": planned})

    def hole_dir(h):
        return f"{ALPHA_AREA[h]}/{h}/10. pXRF" if h in ALPHA_AREA else f"{h}/10. pXRF"

    # FXDH2601: Vanta 1..40 + Bruker without units
    files[f"{hole_dir('FXDH2601')}/FXDH2601_Vanta_pXRF_(0-40m).xlsx"] = xlsx(
        {"Results": vanta_rows("FXDH2601", range(1, 41), rng)})
    files[f"{hole_dir('FXDH2601')}/FXDH2601_Bruker_0-40m.xlsx"] = xlsx(
        {"Sheet1": bruker_rows("FXDH2601", range(2, 40, 4), rng)})
    if extra_refresh:
        files[f"{hole_dir('FXDH2601')}/FXDH2601_Vanta_pXRF_(41-49m).xlsx"] = xlsx(
            {"Results": vanta_rows("FXDH2601", range(41, 50), np.random.RandomState(9), start_index=500)})

    # FXDH2602: same export as .xlsx, .csv and Google Sheet copy (export duplicates) + one depth > EOH
    rows2602 = vanta_rows("FXDH2602", range(1, 41), rng, start_index=100, extra=[("FXDH2602_45", 45.0)])
    files[f"{hole_dir('FXDH2602')}/FXDH2602_Core_pXRF_Vanta-(0-40m).xlsx"] = xlsx({"Results": rows2602})
    files[f"{hole_dir('FXDH2602')}/FXDH2602_Core_pXRF_Vanta-(0-40m).csv"] = csv_bytes(rows2602)
    files[f"{hole_dir('FXDH2602')}/FXDH2602_Core_pXRF_Vanta-(0-40m).gsheet"] = xlsx({"Results": rows2602})

    # FXDH2603: vertical; a true repeat at 10 m and a sample without depth
    rows2603 = vanta_rows("FXDH2603", range(1, 30), rng, start_index=200,
                          extra=[("FXDH2603_10", 10.0), ("FXDH2603", None)])
    files[f"{hole_dir('FXDH2603')}/FXDH2603_pXRF_0-30m.xlsx"] = xlsx({"Results": rows2603})

    # FXDH2604: collar without RL -> relative-only preview
    files[f"{hole_dir('FXDH2604')}/FXDH2604_pXRF_0-35m.xlsx"] = xlsx(
        {"Results": vanta_rows("FXDH2604", range(1, 35), rng, start_index=300)})

    # FXDH2605: QC samples and a typo hole ID; generic depth-column file with a negative depth
    rows2605 = vanta_rows("FXDH2605", range(1, 45), rng, start_index=400,
                          extra=[("OREAS 45e", None), ("BLANK SiO2", None), ("CAL CHECK 316", None),
                                 ("FXHD2605_12", 12.0)])
    files[f"{hole_dir('FXDH2605')}/FXDH2605_Vanta_pXRF_0-45m.xlsx"] = xlsx({"Results": rows2605})
    files[f"{hole_dir('FXDH2605')}/FXDH2605_extra_readings.csv"] = csv_bytes(
        [["Sample", "Depth (m)", "Fe ppm", "Cu ppm", "Zn ppm"],
         ["FXDH2605-A", -1.0, 51000, 130, 95],
         ["FXDH2605-B", 44.5, 49800, 118, 87]])

    # FXDH2606: integrated file with check readings of FXDH2601 (hole taken from sample IDs)
    rows2606 = vanta_rows("FXDH2606", [x + 0.5 for x in range(20, 30)], rng, start_index=600,
                          extra=[(f"FXDH2601_{d}", d) for d in (1.5, 2.5, 3.5, 4.5)])
    files[f"{hole_dir('FXDH2606')}/FXDH2606_pXRF_20-30m_CHECK_FXDH2601_1-5m.xlsx"] = xlsx({"Results": rows2606})

    # Non-data files and a shift report that must not be mistaken for collars/surveys
    files["FXDH2601/04. Geological Logging/FXDH2601_Geological_Log.pdf"] = b"%PDF-1.4 synthetic"
    files["02. Daily Drilling & Shift Reports/Drilling Shift Report Table.gsheet"] = xlsx(
        {"Shifts": [["Hole ID", "Date", "From", "To", "Driller"], ["FXDH2601", "2026-10-01", 0, 12, "Crew A"],
                    ["FXDH2601", "2026-10-02", 12, 30, "Crew B"]]})
    return files


BETA_COLLAR = {  # hole: (Northing-sized X, Easting-sized Y, Z, az, dip(+down), EOH)
    "BRC-001": (5012345.6, 412345.2, 980.4, 120.0, 60.0, 120.0),
    "BRC-002": (5012400.1, 412500.7, 985.0, 200.0, 75.0, 90.0),
    "BRC-003": (5012550.0, 412410.0, 990.2, 0.0, 90.0, 80.0),
    "BRC-004": (5012610.3, 412620.9, 978.8, 310.0, 50.0, 100.0),
}


def beta_files() -> dict[str, bytes]:
    rng = np.random.RandomState(77)
    files: dict[str, bytes] = {}
    rows = [["Цооног №", "Х", "У", "Өндөр", "Азимут", "Налуу", "Нийт гүн"]]
    for h, (x, y, z, az, dp, eoh) in BETA_COLLAR.items():
        rows.append([h, f"{x}".replace(".", ","), f"{y}".replace(".", ","), f"{z}".replace(".", ","),
                     f"{az:g}", f"{dp:g}", f"{eoh:g}"])
    files["Цооногийн координат (collar).csv"] = csv_bytes(rows, sep=";")
    survey = [["HoleID", "Depth", "Azimuth", "Dip"],
              ["BRC-001", 0, 120, 60], ["BRC-001", 50, 123, 58], ["BRC-001", 100, 127, 55],
              ["BRC-002", 0, 200, 75], ["BRC-002", 60, 198, 72],
              ["BRC-004", 30, 310, 50], ["BRC-004", 90, 315, 47]]
    files["Survey/Downhole_Survey_2026.xlsx"] = xlsx({"Survey": survey})
    px = [["Reading No", "Hole", "From", "To", "Sample", "Duration", "Fe (%)", "Cu (ppm)", "Mo (ppm)", "W (ppm)",
           "Fe2O3 (%)", "SiO2 (%)"]]
    n = 1
    for h, (_, _, _, _, _, eoh) in BETA_COLLAR.items():
        if h == "BRC-004":
            continue
        for a in range(0, int(eoh) - 2, 2):
            px.append([n, h, a, a + 1, f"S{n:05d}", 60, round(5.2 * float(np.exp(rng.normal(0, 0.3))), 3),
                       round(300 * float(np.exp(rng.normal(0, 0.6))), 1), "<5" if rng.rand() < 0.4 else 12.0,
                       round(40 * float(np.exp(rng.normal(0, 0.5))), 1), round(7.4 * float(np.exp(rng.normal(0, .3))), 3),
                       round(55 * float(np.exp(rng.normal(0, 0.1))), 2)])
            n += 1
    files["pXRF/BRC_pXRF_results.csv"] = csv_bytes(px)
    z4 = [px[0]] + [[1000 + i, "BRC-004", a, a + 1, f"S9{i:04d}", 60, 4.9, 280.0, 15.0, 33.0, 7.0, 56.0]
                    for i, a in enumerate(range(0, 96, 4))]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("BRC-004_pXRF.csv", csv_bytes(z4).decode())
    files["pXRF/more_pxrf.zip"] = buf.getvalue()
    files["Geology/BRC_Geology_Log.xlsx"] = xlsx({"Log": [["Hole", "From", "To", "Lithology"],
                                                         ["BRC-001", 0, 35, "Andesite"],
                                                         ["BRC-001", 35, 120, "Diorite"]]})
    return files
