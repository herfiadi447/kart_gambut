"""Geometry repair, CRS checks, and required attribute column validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import geopandas as gpd
from shapely import make_valid
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon


@dataclass
class GeometryValidationReport:
    layer_name: str
    input_features: int
    null_or_empty_removed: int
    invalid_repaired: int
    non_polygon_removed: int
    output_features: int

    def to_dict(self) -> dict:
        return {
            "layer_name": self.layer_name,
            "input_features": self.input_features,
            "null_or_empty_removed": self.null_or_empty_removed,
            "invalid_repaired": self.invalid_repaired,
            "non_polygon_removed": self.non_polygon_removed,
            "output_features": self.output_features,
        }


def _extract_polygons(geom):
    """Extract only polygonal components from a GeometryCollection produced by make_valid."""
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, (Polygon, MultiPolygon)):
        return geom
    if isinstance(geom, GeometryCollection):
        polys = []
        for part in geom.geoms:
            if isinstance(part, Polygon) and not part.is_empty:
                polys.append(part)
            elif isinstance(part, MultiPolygon) and not part.is_empty:
                polys.extend([p for p in part.geoms if not p.is_empty])
        if not polys:
            return None
        return polys[0] if len(polys) == 1 else MultiPolygon(polys)
    return None


def validate_and_fix_geometries(
    gdf: gpd.GeoDataFrame,
    layer_name: str = "layer",
    polygons_only: bool = True,
) -> tuple[gpd.GeoDataFrame, GeometryValidationReport]:
    """Validate CRS, repair invalid geometries with make_valid, and report geometry QA."""
    if gdf.crs is None:
        raise ValueError(f"Layer '{layer_name}' tidak memiliki CRS yang terdefinisi.")

    work = gdf.copy()
    input_count = len(work)

    # Drop null / empty geometries first
    empty_mask = work.geometry.isna() | work.geometry.is_empty
    null_empty_count = int(empty_mask.sum())
    if null_empty_count > 0:
        work = work.loc[~empty_mask].copy()

    # Repair invalid geometries
    invalid_mask = ~work.geometry.is_valid
    invalid_count = int(invalid_mask.sum())
    if invalid_count > 0:
        work.loc[invalid_mask, "geometry"] = work.loc[invalid_mask, "geometry"].apply(make_valid)

    # Keep polygonal components if requested (avoids Shapefile mixed-geometry failures)
    non_poly_count = 0
    if polygons_only and not work.empty:
        work["geometry"] = work["geometry"].apply(_extract_polygons)
        dropped_mask = work.geometry.isna() | work.geometry.is_empty
        non_poly_count = int(dropped_mask.sum())
        if non_poly_count > 0:
            work = work.loc[~dropped_mask].copy()

    work = work.reset_index(drop=True)
    report = GeometryValidationReport(
        layer_name=layer_name,
        input_features=input_count,
        null_or_empty_removed=null_empty_count,
        invalid_repaired=invalid_count,
        non_polygon_removed=non_poly_count,
        output_features=len(work),
    )
    return work, report


def resolve_required_columns(
    gdf: gpd.GeoDataFrame,
    required_cols: Iterable[str],
    layer_name: str = "layer",
) -> dict[str, str]:
    """Check required columns (case-insensitive fallback) and return {expected: actual_col}."""
    actual_cols = [c for c in gdf.columns if c != gdf.geometry.name]
    lower_map = {c.lower(): c for c in actual_cols}
    resolved: dict[str, str] = {}
    missing: list[str] = []

    for col in required_cols:
        if col in actual_cols:
            resolved[col] = col
        elif col.lower() in lower_map:
            resolved[col] = lower_map[col.lower()]
        else:
            missing.append(col)

    if missing:
        raise ValueError(
            f"Layer '{layer_name}' kekurangan kolom wajib: {', '.join(missing)}. "
            f"Kolom tersedia: {', '.join(actual_cols)}"
        )
    return resolved
