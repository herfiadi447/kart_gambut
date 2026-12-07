"""CRS validation, automatic metric CRS selection (UTM / EPSG:6933), and area calculation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math

import geopandas as gpd
import pandas as pd

WGS84_EPSG = 4326
EQUAL_AREA_EPSG = 6933


@dataclass(frozen=True)
class MetricCRSChoice:
    epsg: int
    label: str
    reason: str
    utm_zones: list[int]
    crosses_equator: bool
    centroid_lon: float
    centroid_lat: float

    def to_dict(self) -> dict:
        return asdict(self)


def _utm_zone(lon: float) -> int:
    # Clamp longitude to [-180, 179.999999]
    clamped = max(-180.0, min(179.999999, lon))
    return int(math.floor((clamped + 180.0) / 6.0)) + 1


def require_crs(gdf: gpd.GeoDataFrame, layer_name: str = "layer") -> None:
    """Raise ValueError if a GeoDataFrame has no CRS defined."""
    if gdf.crs is None:
        raise ValueError(
            f"Layer '{layer_name}' tidak memiliki informasi CRS (.prj/SRS). "
            "Harap pastikan file spasial memiliki proyeksi/CRS yang valid."
        )


def to_wgs84(gdf: gpd.GeoDataFrame, layer_name: str = "layer") -> gpd.GeoDataFrame:
    """Reproject a GeoDataFrame to EPSG:4326 for Leaflet display."""
    require_crs(gdf, layer_name)
    if gdf.crs.to_epsg() == WGS84_EPSG:
        return gdf.copy()
    return gdf.to_crs(epsg=WGS84_EPSG)


def choose_metric_crs(gdf: gpd.GeoDataFrame, layer_name: str = "layer") -> MetricCRSChoice:
    """Choose automatic UTM EPSG from centroid, or EPSG:6933 if spanning multiple UTM zones."""
    require_crs(gdf, layer_name)
    if gdf.empty:
        return MetricCRSChoice(
            epsg=EQUAL_AREA_EPSG,
            label="EPSG:6933 (WGS 84 / NSIDC EASE-Grid 2.0 Global)",
            reason="Layer kosong; menggunakan fallback equal-area EPSG:6933.",
            utm_zones=[],
            crosses_equator=False,
            centroid_lon=0.0,
            centroid_lat=0.0,
        )

    wgs = to_wgs84(gdf, layer_name)
    minx, miny, maxx, maxy = wgs.total_bounds
    cx = float((minx + maxx) / 2.0)
    cy = float((miny + maxy) / 2.0)

    z_min = _utm_zone(float(minx))
    z_max = _utm_zone(float(maxx))
    zones = list(range(min(z_min, z_max), max(z_min, z_max) + 1))
    crosses_equator = bool(miny < 0.0 < maxy)

    if len(zones) > 1 or crosses_equator:
        reasons = []
        if len(zones) > 1:
            reasons.append(f"lintas zona UTM ({zones[0]}–{zones[-1]})")
        if crosses_equator:
            reasons.append("melintasi garis khatulistiwa (Utara & Selatan)")
        return MetricCRSChoice(
            epsg=EQUAL_AREA_EPSG,
            label="EPSG:6933 (Equal-Area Global)",
            reason=f"Wilayah kajian {' dan '.join(reasons)}; menggunakan EPSG:6933 (equal-area).",
            utm_zones=zones,
            crosses_equator=crosses_equator,
            centroid_lon=round(cx, 6),
            centroid_lat=round(cy, 6),
        )

    zone = zones[0]
    hemisphere = "N" if cy >= 0.0 else "S"
    epsg = (32600 if cy >= 0.0 else 32700) + zone
    return MetricCRSChoice(
        epsg=epsg,
        label=f"EPSG:{epsg} (WGS 84 / UTM Zone {zone}{hemisphere})",
        reason=f"Seluruh wilayah berada di satu zona UTM ({zone}{hemisphere}) berdasarkan centroid.",
        utm_zones=zones,
        crosses_equator=False,
        centroid_lon=round(cx, 6),
        centroid_lat=round(cy, 6),
    )


def compute_area_ha(
    gdf: gpd.GeoDataFrame,
    metric_crs: MetricCRSChoice | None = None,
    layer_name: str = "layer",
) -> tuple[pd.Series, MetricCRSChoice]:
    """Compute polygon area in hectares using automatic UTM or EPSG:6933."""
    require_crs(gdf, layer_name)
    choice = metric_crs or choose_metric_crs(gdf, layer_name)
    projected = gdf.to_crs(epsg=choice.epsg)
    area_ha = projected.geometry.area / 10_000.0
    return area_ha, choice
