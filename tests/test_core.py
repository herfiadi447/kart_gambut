"""Phase 1 unit tests for core utilities, lookup loading, export, and Data Manager API."""

from __future__ import annotations

import io
import json
from pathlib import Path

import geopandas as gpd
from openpyxl import load_workbook
import pandas as pd
import pytest
from shapely.geometry import Polygon

from app import create_app
from core.classify import classify_value
from core.crs import EQUAL_AREA_EPSG, choose_metric_crs, compute_area_ha
from core.export import export_excel_report, export_shapefile, make_shp_field_mapping
from core.lookup import load_lookup_snapshot
from core.normalize import detect_pl_mode, normalize_pl_series
from core.validation import resolve_required_columns, validate_and_fix_geometries


def test_choose_metric_crs_single_utm_south():
    # Yogyakarta area (~110.3E, -7.8S) -> UTM Zone 49S (EPSG:32749)
    poly = Polygon([(110.2, -7.9), (110.5, -7.9), (110.5, -7.7), (110.2, -7.7)])
    gdf = gpd.GeoDataFrame({"id": [1]}, geometry=[poly], crs="EPSG:4326")
    choice = choose_metric_crs(gdf)
    assert choice.epsg == 32749
    assert choice.utm_zones == [49]
    assert not choice.crosses_equator

    areas, _ = compute_area_ha(gdf, choice)
    assert areas.iloc[0] > 0


def test_choose_metric_crs_single_utm_north():
    # Aceh area (~95.5E, 5.5N) -> UTM Zone 46N (EPSG:32646)
    poly = Polygon([(95.3, 5.4), (95.7, 5.4), (95.7, 5.6), (95.3, 5.6)])
    gdf = gpd.GeoDataFrame({"id": [1]}, geometry=[poly], crs="EPSG:4326")
    choice = choose_metric_crs(gdf)
    assert choice.epsg == 32646


def test_choose_metric_crs_multi_zone_uses_6933():
    # Spans 107E (zone 48) to 115E (zone 50) -> must use EPSG:6933
    poly = Polygon([(107.0, -7.0), (115.0, -7.0), (115.0, -6.5), (107.0, -6.5)])
    gdf = gpd.GeoDataFrame({"id": [1]}, geometry=[poly], crs="EPSG:4326")
    choice = choose_metric_crs(gdf)
    assert choice.epsg == EQUAL_AREA_EPSG
    assert len(choice.utm_zones) >= 2


def test_require_crs_raises_when_missing():
    poly = Polygon([(110.0, -7.0), (110.1, -7.0), (110.1, -6.9), (110.0, -6.9)])
    gdf = gpd.GeoDataFrame({"id": [1]}, geometry=[poly])
    with pytest.raises(ValueError, match="CRS"):
        choose_metric_crs(gdf)


def test_validate_and_fix_bowtie_geometry():
    bowtie = Polygon([(110.0, -7.0), (110.2, -7.2), (110.2, -7.0), (110.0, -7.2)])
    assert not bowtie.is_valid
    gdf = gpd.GeoDataFrame({"KBA_250": ["Danau"]}, geometry=[bowtie], crs="EPSG:4326")
    fixed, report = validate_and_fix_geometries(gdf, "test")
    assert report.invalid_repaired == 1
    assert len(fixed) == 1
    assert fixed.geometry.iloc[0].is_valid

    cols = resolve_required_columns(fixed, ["kba_250"], "test")
    assert cols["kba_250"] == "KBA_250"


def test_lookup_snapshot_counts():
    snap = load_lookup_snapshot()
    assert len(snap.kba_df) == 83
    assert len(snap.kva_df) == 94
    assert len(snap.pl_jasa_df) == 22
    assert len(snap.pl_pgn_df) == 22
    assert len(snap.ikg_skor_df) == 22
    assert len(snap.default_karst_gambut_classes) == 5
    # Verify original PDF anomaly preserved (Permukiman Transmigrasi Jawa = 0)
    jawa_trans = snap.pl_pgn_df.loc[snap.pl_pgn_df["pl"] == "Permukiman Transmigrasi", "Jawa"].iloc[0]
    assert int(jawa_trans) == 0


def test_normalize_pl_names_aliases_and_codes():
    snap = load_lookup_snapshot()
    s_names = pd.Series(
        [
            "Pemukiman",
            "Belukar",
            "Tanah Terbuka",
            "Transmigrasi",
            "Badan Air",
            "Savanna",
            "Hutan Lahan Kering Primer",
            "Kelas Tidak Ada",
            None,
        ]
    )
    res = normalize_pl_series(s_names, snap.canonical_pl_set, snap.alias_map, snap.code_map)
    assert res.detected_mode == "name"
    assert res.normalized.tolist()[:7] == [
        "Permukiman",
        "Semak Belukar",
        "Lahan Terbuka",
        "Permukiman Transmigrasi",
        "Tubuh Air",
        "Savana/ Padang Rumput",
        "Hutan Lahan Kering Primer",
    ]
    assert res.normalized.iloc[7] is None
    assert res.normalized.iloc[8] is None
    assert res.unknown_names == {"Kelas Tidak Ada": 1}
    assert res.empty_count == 1

    # Numeric KLHK code detection (including float 2010.0 from DBF double fields)
    s_codes = pd.Series([2010.0, "2010", "9999"])
    assert detect_pl_mode(s_codes) == "code"
    res_c = normalize_pl_series(s_codes, snap.canonical_pl_set, snap.alias_map, snap.code_map)
    assert res_c.normalized.iloc[0] == "Perkebunan"
    assert res_c.normalized.iloc[1] == "Perkebunan"
    assert res_c.normalized.iloc[2] is None
    assert res_c.unknown_codes == {"9999": 1}


def test_bcpi_fixed_range_inclusive_upper_bounds():
    assert classify_value(1.0) == ("Sangat Rendah", 1)
    assert classify_value(1.8) == ("Sangat Rendah", 1)
    assert classify_value(1.805) == ("Rendah", 2)  # No gap between 1.8 and 1.81
    assert classify_value(2.6) == ("Rendah", 2)
    assert classify_value(2.601) == ("Sedang", 3)
    assert classify_value(3.4) == ("Sedang", 3)
    assert classify_value(4.2) == ("Tinggi", 4)
    assert classify_value(4.201) == ("Sangat Tinggi", 5)
    assert classify_value(None) == (None, None)


def test_export_shapefile_and_excel(tmp_path: Path):
    poly = Polygon([(110.2, -7.9), (110.3, -7.9), (110.3, -7.8), (110.2, -7.8)])
    gdf = gpd.GeoDataFrame(
        {
            "KONTRIBUSI": [3.5],
            "KLS_KONTRI": ["Tinggi"],
            "kolom_sangat_panjang_sekali": ["nilai_uji"],
        },
        geometry=[poly],
        crs="EPSG:4326",
    )
    fmap = make_shp_field_mapping(list(gdf.columns[:-1]))
    assert all(len(v) <= 10 for v in fmap.values())

    shp_path, used_map = export_shapefile(gdf, tmp_path, "KONTRIBUSI_KEHATI")
    for ext in (".shp", ".dbf", ".shx", ".prj", ".cpg"):
        assert shp_path.with_suffix(ext).exists()
    assert used_map["KONTRIBUSI"] == "KONTRIBUSI"
    assert used_map["KLS_KONTRI"] == "KLS_KONTRI"
    assert len(used_map["kolom_sangat_panjang_sekali"]) <= 10

    xlsx_path = tmp_path / "laporan.xlsx"
    rekap = pd.DataFrame([{"Kelas": "Tinggi", "Jumlah Poligon": 1, "Luas (ha)": 120.5, "Persen (%)": 100.0}])
    lookup_tbls = {"Contoh Lookup": pd.DataFrame([{"pl": "Sawah", "skor": 5}])}
    params = [{"parameter": "run_id", "nilai": "test_run"}]
    qa = [{"kategori": "Info", "tingkat": "INFO", "jumlah_fitur": 0, "deskripsi": "OK", "detail": ""}]
    export_excel_report(xlsx_path, rekap, lookup_tbls, params, qa)

    wb = load_workbook(xlsx_path)
    assert wb.sheetnames == ["Rekap Luas", "Lookup Dipakai", "Parameter Run", "QA"]


def test_flask_data_manager_endpoints(tmp_path: Path, monkeypatch):
    # Isolate data_input to tmp_path so workspace data_input/ stays clean
    monkeypatch.setattr("core.paths.DATA_INPUT_DIR", tmp_path)
    monkeypatch.setattr("core.io.DATA_INPUT_DIR", tmp_path)

    app = create_app()
    client = app.test_client()

    assert client.get("/").status_code == 200
    assert client.get("/api/lookup/list").status_code == 200
    resp_alias = client.get("/api/lookup/pl_aliases")
    assert resp_alias.status_code == 200
    assert resp_alias.get_json()["row_count"] >= 29

    geojson_bytes = json.dumps(
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"KBA_250": "Danau", "VGA_250": "Vegetasi hutan danau"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[110.2, -7.8], [110.3, -7.8], [110.3, -7.7], [110.2, -7.7], [110.2, -7.8]]],
                    },
                }
            ],
        }
    ).encode("utf-8")

    up = client.post(
        "/api/data/upload",
        data={"files": (io.BytesIO(geojson_bytes), "ekoregion_test.geojson")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 200
    body = up.get_json()
    assert body["uploaded"][0]["role_hint"] == "ekoregion"

    insp = client.get("/api/data/inspect?path=ekoregion_test.geojson")
    assert insp.status_code == 200
    assert insp.get_json()["metric_crs"]["epsg"] == 32749

    prev = client.get("/api/data/preview?path=ekoregion_test.geojson")
    assert prev.status_code == 200
    assert prev.get_json()["geojson"]["_meta"]["total_features"] == 1
