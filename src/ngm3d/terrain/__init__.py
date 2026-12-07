"""Real terrain (DEM/DTM/DSM + RGB orthophoto) from the project's own rasters - see build.py."""

from .build import TerrainResult, build_terrain

__all__ = ["TerrainResult", "build_terrain"]
