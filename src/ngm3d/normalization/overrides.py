"""User confirmations for one processing run (the dashboard's schema mapping dialog).

Anything the engine cannot verify on its own (unrecognised tables or columns, unknown
units, ambiguous X/Y order, dip convention, CRS, DTM use) stays flagged until a person
confirms it. Confirmations are held only in the user's dashboard session and are sent
with each processing request; they are never written to disk or to the repository.

Example (as a dict / JSON):
    xy_confirmed: true
    dip_convention: negative_down        # negative_down | positive_down
    crs: {text: "WGS 84 / UTM zone 48N", epsg: 32648, confirmed_by: "a.geologist@example.com"}
    areas: {ABDH: "Alpha Hills"}
    units:
      - {file: "*ABDH2601*Bruker*", unit: percent, elements: [Fe, Ca], confirmed_by: "..."}
    columns:
      - {file: "*COLLAR*", map: {"X": "Northing", "Y": "Easting"}}
    kinds:
      - {file: "holes/location list.xlsx", sheet: "Sheet1", kind: collar}
    exclude_files: ["*_old/*"]
    depth_from_sample_id: true
    dtm: {file: "*DTM*.asc", confirmed_by: "..."}
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..models import SourceFile

TABLE_KINDS = ("collar", "survey", "pxrf", "assay", "geology", "geotech", "ignore")


@dataclass
class Overrides:
    xy_confirmed: bool = False
    dip_convention: str | None = None
    crs: dict[str, Any] | None = None
    areas: dict[str, str] = field(default_factory=dict)
    units: list[dict[str, Any]] = field(default_factory=list)
    columns: list[dict[str, Any]] = field(default_factory=list)
    kinds: list[dict[str, Any]] = field(default_factory=list)
    exclude_files: list[str] = field(default_factory=list)
    depth_from_sample_id: bool = True
    dtm: dict[str, Any] | None = None
    terrain_roles: dict[str, str] = field(default_factory=dict)  # raster file_id -> dem | dsm | ortho | ignore
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict | None) -> "Overrides":
        data = data or {}
        return cls(
            xy_confirmed=bool(data.get("xy_confirmed", False)),
            dip_convention=data.get("dip_convention"),
            crs=data.get("crs"),
            areas={str(k).upper(): str(v) for k, v in (data.get("areas") or {}).items()},
            units=list(data.get("units") or []),
            columns=list(data.get("columns") or []),
            kinds=list(data.get("kinds") or []),
            exclude_files=list(data.get("exclude_files") or []),
            depth_from_sample_id=bool(data.get("depth_from_sample_id", True)),
            dtm=data.get("dtm"),
            terrain_roles={str(k): str(v) for k, v in (data.get("terrain_roles") or {}).items()},
            raw=data,
        )

    @classmethod
    def load(cls, path: Path) -> "Overrides":
        """Read confirmations from a YAML file (command line use only)."""
        if not path.exists():
            return cls()
        with open(path, encoding="utf-8") as fh:
            return cls.from_dict(yaml.safe_load(fh))

    # -------------------------------------------------------------- lookups
    def unit_for(self, sf: SourceFile, element: str, instrument_profile: str | None) -> tuple[str, str] | None:
        from ..discovery import file_matches

        for rule in self.units:
            if rule.get("file") and not file_matches(sf, rule["file"]):
                continue
            if rule.get("instrument") and rule["instrument"] != instrument_profile:
                continue
            if rule.get("elements") and element not in rule["elements"]:
                continue
            unit = rule.get("unit")
            if unit in ("ppm", "percent", "ppb"):
                return unit, f"override:{rule.get('confirmed_by', 'unspecified')}"
        return None

    def column_map_for(self, sf: SourceFile) -> dict[str, str]:
        from ..discovery import file_matches

        out: dict[str, str] = {}
        for rule in self.columns:
            if not rule.get("file") or file_matches(sf, rule["file"]):
                out.update(rule.get("map") or {})
        return out

    def kind_for(self, sf: SourceFile, sheet: str | None) -> str | None:
        from ..discovery import file_matches

        for rule in self.kinds:
            if rule.get("file") and not file_matches(sf, rule["file"]):
                continue
            if rule.get("sheet") not in (None, "") and str(rule["sheet"]) != str(sheet or ""):
                continue
            if rule.get("kind") in TABLE_KINDS:
                return rule["kind"]
        return None

    def is_excluded(self, sf: SourceFile) -> bool:
        from ..discovery import file_matches

        return any(file_matches(sf, p) for p in self.exclude_files)
