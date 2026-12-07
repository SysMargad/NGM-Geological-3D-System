"""URL parsing, folder discovery, schema detection (SYNTHETIC fixtures only)."""

from __future__ import annotations

import pytest

from ngm3d.connectors import InMemoryConnector
from ngm3d.connectors.base import SourceAccessError
from ngm3d.connectors.urls import InvalidSourceURL, parse_drive_url
from ngm3d.discovery import discover
from ngm3d.discovery.schema import SchemaMatcher, canonical_symbol, is_oxide
from tests.fixtures import synthetic as syn

FID = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"


# ------------------------------------------------------------------ URL parsing
@pytest.mark.parametrize("url,kind", [
    (f"https://drive.google.com/drive/folders/{FID}", "folder"),
    (f"https://drive.google.com/drive/folders/{FID}?usp=sharing", "folder"),
    (f"https://drive.google.com/drive/u/1/folders/{FID}", "folder"),
    (f"https://drive.google.com/drive/mobile/folders/{FID}", "folder"),
    (f"https://drive.google.com/folderview?id={FID}", "folder"),
    (f"drive.google.com/drive/folders/{FID}", "folder"),
    (f"https://drive.google.com/file/d/{FID}/view", "file"),
    (f"https://docs.google.com/spreadsheets/d/{FID}/edit#gid=0", "file"),
    (f"https://drive.google.com/open?id={FID}", "unknown"),
    (f"https://drive.google.com/uc?id={FID}&export=download", "unknown"),
    (FID, "unknown"),
])
def test_url_parsing_variants(url, kind):
    ref = parse_drive_url(url)
    assert ref.id == FID
    assert ref.kind == kind


def test_url_resource_key_kept():
    ref = parse_drive_url(f"https://drive.google.com/drive/folders/{FID}?resourcekey=0-abcDEF")
    assert ref.resource_key == "0-abcDEF"


@pytest.mark.parametrize("bad", ["", "   ", "https://example.com/drive/folders/" + FID,
                                 "https://drive.google.com/drive/my-drive", "not a link"])
def test_url_parsing_rejects_invalid(bad):
    with pytest.raises(InvalidSourceURL):
        parse_drive_url(bad)


def test_inaccessible_source_reported_not_read():
    con = InMemoryConnector(syn.ALPHA_FOLDER_ID, "x", syn.alpha_files(), accessible=False)
    with pytest.raises(SourceAccessError) as exc:
        con.resolve(syn.ALPHA_URL)
    assert exc.value.code == "ACCESS_DENIED"
    assert con.fetch_count == 0


# ------------------------------------------------------------------ discovery
def _discover(connector):
    root = connector.resolve(syn.ALPHA_URL if connector.folder_id == syn.ALPHA_FOLDER_ID else syn.BETA_URL)
    files = connector.list_files(root)
    return files, discover(files, connector.fetch)


def test_folder_discovery_recursive_and_typed(alpha_connector):
    files, disc = _discover(alpha_connector)
    paths = {f.full_path for f in files}
    assert any(p.startswith("1. Alpha North/FXDH2601/10. pXRF/") for p in paths)  # nested folders walked
    status = {r["path"]: r["status"] for r in disc.file_reports}
    assert status["FXDH2601/04. Geological Logging/FXDH2601_Geological_Log.pdf"] == "SKIPPED_NON_TABULAR"
    # native Google Sheet is exported and parsed like an xlsx
    gs = [r for r in disc.file_reports if r["mime_type"] == "application/vnd.google-apps.spreadsheet"]
    assert gs and all(r["status"] == "PARSED" for r in gs)
    kinds = disc.kinds_summary()
    assert kinds.get("collar") == 1 and kinds.get("collar_planned") == 1
    assert kinds.get("pxrf", 0) >= 8
    # the shift report has Hole ID/From/To but must not become a collar, survey or pXRF table
    shift = [t for t in disc.tables if "Shift Report" in t.source.name]
    assert shift and shift[0].kind not in ("collar", "survey", "pxrf")


def test_zip_members_discovered(beta_connector):
    _, disc = _discover(beta_connector)
    zip_rep = [r for r in disc.file_reports if r["path"].endswith("more_pxrf.zip")]
    assert zip_rep and zip_rep[0]["status"].startswith("ARCHIVE_EXPANDED")
    assert any(t.source.name == "BRC-004_pXRF.csv" and t.kind == "pxrf" for t in disc.tables)


def test_instrument_profiles_detected(alpha_connector):
    _, disc = _discover(alpha_connector)
    prof = {t.source.name: t.instrument_profile for t in disc.by_kind("pxrf")}
    assert prof["FXDH2601_Vanta_pXRF_(0-40m).xlsx"] == "vanta"
    assert prof["FXDH2601_Bruker_0-40m.xlsx"] == "bruker"
    assert prof["FXDH2605_extra_readings.csv"] == "generic"


# ------------------------------------------------------------------ schema detection
def test_schema_aliases_english_and_cyrillic():
    m = SchemaMatcher()
    assert m.match("Hole ID")[0] == "Hole_ID"
    assert m.match("Цооног №")[0] == "Hole_ID"
    assert m.match("Easting")[0] == "Easting"
    assert m.match("RL")[0] == "Elevation"
    assert m.match("Өндөр")[0] == "Elevation"
    assert m.match("Азимут")[0] == "Azimuth"
    assert m.match("Налуу")[0] == "Dip"
    assert m.match("EOH")[0] == "Total_Depth"
    assert m.match("Нийт гүн")[0] == "Total_Depth"
    assert m.match("Depth (m)")[0] == "Depth_m"
    assert m.match("Test Label") is not None


def test_schema_element_columns_and_roles():
    m = SchemaMatcher()
    fe = m.parse_element("Fe Concentration")
    assert (fe.analyte, fe.role, fe.analyte_type) == ("Fe", "value", "ELEMENT")
    err = m.parse_element("Fe +/- 3 Sigma")
    assert err.role == "error" and err.sigma == "3s"
    pct = m.parse_element("Fe (%)")
    assert pct.unit_hint == "percent"
    ox = m.parse_element("Fe2O3 (%)")
    assert ox.analyte == "Fe2O3" and ox.analyte_type == "OXIDE"
    assert m.parse_element("Cu ppm").unit_hint == "ppm"
    assert m.parse_element("Cal Check") is None  # not an element
    assert m.parse_element("Name") is None


def test_y_column_is_northing_when_x_present():
    m = SchemaMatcher()
    cmap, _, elements = m.map_columns(["Hole", "X", "Y", "Z"])
    assert "Northing" in cmap.values() and not any(e.analyte == "Y" for e in elements)
    # ... but yttrium in a pXRF export with its error column stays an element
    _, _, elements = m.map_columns(["Sample", "Y Concentration", "Y +/- 3 Sigma", "Zr Concentration"])
    assert any(e.analyte == "Y" and e.role == "value" for e in elements)


def test_canonical_symbols():
    assert canonical_symbol("FE") == "Fe"
    assert canonical_symbol("SIO2") == "SiO2"
    assert canonical_symbol("Xx") is None
    assert is_oxide("Fe2O3") and not is_oxide("Fe")
