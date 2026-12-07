"""Unit & hand-calculation tests for Modul IKG (Sebaran Karst & Gambut)."""

from __future__ import annotations

import geopandas as gpd
import openpyxl
import pytest
from shapely.geometry import box

from core import paths as core_paths
from core import io as core_io
from core import module_base as core_module_base
from modules.ikg.engine import (
    PRESET_MANUAL,
    PRESET_QUERY_ARCGIS,
    PRESET_TABEL_2_3,
    discover_kba_classes,
    run_ikg,
)


@pytest.fixture()
def isolated_ikg_env(tmp_path, monkeypatch):
    """Redirect data_input/ and output/ to tmp_path while keeping real lookup/ read-only."""
    data_in = tmp_path / "data_input"
    out_dir = tmp_path / "output"
    data_in.mkdir()
    out_dir.mkdir()

    monkeypatch.setattr(core_paths, "DATA_INPUT_DIR", data_in)
    monkeypatch.setattr(core_paths, "OUTPUT_DIR", out_dir)
    monkeypatch.setattr(core_io, "DATA_INPUT_DIR", data_in)
    monkeypatch.setattr(core_module_base, "OUTPUT_DIR", out_dir)

    # Create synthetic ekoregion in UTM 48S (EPSG:32748) so areas are exact:
    # Poly 1 (Gambut): 0..1000 x 0..1000 = 100 ha
    # Poly 2 (Karst): 1000..2000 x 0..1000 = 100 ha
    # Poly 3 (Non-karst/gambut): 2000..3000 x 0..1000 = 100 ha -> MUST be excluded!
    eko = gpd.GeoDataFrame(
        {
            "KBA_250": [
                "Dataran organik bermaterial gambut",
                "Perbukitan solusional karst bermaterial batuan sedimen karbonat",
                "Dataran aluvial",
            ],
            "VGA_250": [
                "Vegetasi hutan rawa gambut",
                "Vegetasi hutan batugamping",
                "Vegetasi hutan pamah",
            ],
        },
        geometry=[
            box(500000, 9200000, 501000, 9201000),  # 100 ha Gambut
            box(501000, 9200000, 502000, 9201000),  # 100 ha Karst
            box(502000, 9200000, 503000, 9201000),  # 100 ha Non-KG
        ],
        crs="EPSG:32748",
    )
    eko.to_file(data_in / "ekoregion.gpkg", driver="GPKG", engine="pyogrio")

    # Create synthetic PL covering parts of Gambut & Karst, plus area outside KG:
    # 1) 50 ha of Gambut = "Tanah Terbuka" (alias -> "Lahan Terbuka": Preset A=2, Preset B=1)
    # 2) 50 ha of Gambut = UNCOVERED by PL -> IDENTITY must keep 50 ha with KLS_KG=None (QA!)
    # 3) 40 ha of Karst = "Badan Air" (alias -> "Tubuh Air": Preset A=3, Preset B=5)
    # 4) 30 ha of Karst = "Savanna" (alias -> "Savana/ Padang Rumput": Preset A=4, Preset B=5)
    # 5) 30 ha of Karst = "Kelas Aneh" (unknown -> KLS_KG=None, reported in QA)
    # 6) 100 ha over Non-KG = "Hutan Lahan Kering Primer" -> MUST NOT appear in output!
    pl = gpd.GeoDataFrame(
        {
            "PL23": [
                "Tanah Terbuka",
                "Badan Air",
                "Savanna",
                "Kelas Aneh",
                "Hutan Lahan Kering Primer",
            ]
        },
        geometry=[
            box(500000, 9200000, 500500, 9201000),  # 50 ha over Gambut
            box(501000, 9200000, 501400, 9201000),  # 40 ha over Karst
            box(501400, 9200000, 501700, 9201000),  # 30 ha over Karst
            box(501700, 9200000, 502000, 9201000),  # 30 ha over Karst
            box(502000, 9200000, 503000, 9201000),  # 100 ha over Non-KG
        ],
        crs="EPSG:32748",
    )
    pl.to_file(data_in / "pl23.gpkg", driver="GPKG", engine="pyogrio")

    return {"data_in": data_in, "out_dir": out_dir}


def test_discover_kba_classes(isolated_ikg_env):
    info = discover_kba_classes("ekoregion.gpkg")
    assert len(info["classes"]) == 3
    assert len(info["default_hits"]) == 2
    assert len(info["keyword_hits"]) == 2
    assert "Dataran aluvial" not in info["keyword_hits"]


def test_ikg_preset_a_vs_preset_b_and_identity_qa(isolated_ikg_env):
    # Run Preset A (Tabel 2-3)
    res_a = run_ikg(
        {
            "ekoregion_path": "ekoregion.gpkg",
            "pl_path": "pl23.gpkg",
            "pl_col": "PL23",
            "preset": PRESET_TABEL_2_3,
        }
    )
    assert res_a.status == "success"
    shp_a = gpd.read_file(res_a.shapefile_path, engine="pyogrio")

    # Total karst/gambut area MUST be exactly 200 ha (100 ha Gambut + 100 ha Karst; Non-KG 100 ha excluded)
    assert pytest.approx(shp_a["LUAS_HA"].sum(), abs=0.05) == 200.0
    assert "Dataran aluvial" not in set(shp_a["KBA_250"])

    # Verify all 5 complete SHP files exist and field names <= 10 chars
    shp_base = res_a.shapefile_path[:-4]
    for ext in (".shp", ".dbf", ".shx", ".prj", ".cpg"):
        assert (isolated_ikg_env["out_dir"] / "ikg" / res_a.run_id / ("Karst Gambut PL" + ext)).exists()
    for col in shp_a.columns:
        if col != "geometry":
            assert len(col) <= 10

    # Hand-check Preset A scores:
    # Lahan Terbuka (50 ha) -> 2; Tubuh Air (40 ha) -> 3; Savana/ Padang Rumput (30 ha) -> 4
    # Uncovered Gambut (50 ha) + Unknown PL (30 ha) = 80 ha with KLS_KG = NaN (never 0!)
    by_norm_a = shp_a.set_index("PL_NORM")["KLS_KG"].to_dict()
    assert by_norm_a["Lahan Terbuka"] == 2.0
    assert by_norm_a["Tubuh Air"] == 3.0
    assert by_norm_a["Savana/ Padang Rumput"] == 4.0
    assert shp_a["KLS_KG"].isna().sum() == 2
    assert pytest.approx(shp_a.loc[shp_a["KLS_KG"].isna(), "LUAS_HA"].sum(), abs=0.05) == 80.0

    # Verify QA items include Conflict #1, PL Kosong (IDENTITY non-overlap), and Kelas PL Tidak Dikenal
    qa_cats = {q["kategori"] for q in res_a.qa_report}
    assert "Konflik Dokumen #1 (Skor IKG)" in qa_cats
    assert "PL Kosong" in qa_cats
    assert "Kelas PL Tidak Dikenal" in qa_cats

    # Verify Excel 4 sheets
    wb = openpyxl.load_workbook(res_a.excel_path)
    assert wb.sheetnames == ["Rekap Luas", "Lookup Dipakai", "Parameter Run", "QA"]

    # Run Preset B (Query ArcGIS)
    res_b = run_ikg(
        {
            "ekoregion_path": "ekoregion.gpkg",
            "pl_path": "pl23.gpkg",
            "pl_col": "PL23",
            "preset": PRESET_QUERY_ARCGIS,
        }
    )
    shp_b = gpd.read_file(res_b.shapefile_path, engine="pyogrio")
    by_norm_b = shp_b.set_index("PL_NORM")["KLS_KG"].to_dict()
    assert by_norm_b["Lahan Terbuka"] == 1.0
    assert by_norm_b["Tubuh Air"] == 5.0
    assert by_norm_b["Savana/ Padang Rumput"] == 5.0
    assert res_a.run_id != res_b.run_id  # isolated run directories


def test_ikg_manual_override_and_numeric_code(isolated_ikg_env):
    # Create PL using KLHK numeric codes: 2010 (known -> Perkebunan) and 9999 (unknown -> QA)
    pl_code = gpd.GeoDataFrame(
        {"PL": [2010, 9999]},
        geometry=[
            box(500000, 9200000, 500500, 9201000),  # 50 ha Gambut
            box(500500, 9200000, 501000, 9201000),  # 50 ha Gambut
        ],
        crs="EPSG:32748",
    )
    pl_code.to_file(isolated_ikg_env["data_in"] / "pl_code.gpkg", driver="GPKG", engine="pyogrio")

    res = run_ikg(
        {
            "ekoregion_path": "ekoregion.gpkg",
            "pl_path": "pl_code.gpkg",
            "pl_col": "PL",
            "preset": PRESET_MANUAL,
            "selected_kba_classes": ["Dataran organik bermaterial gambut"],
            "custom_scores": {"Perkebunan": 4},
        }
    )
    assert res.params["detected_pl_mode"] == "code"
    shp = gpd.read_file(res.shapefile_path, engine="pyogrio")
    assert pytest.approx(shp["LUAS_HA"].sum(), abs=0.05) == 100.0
    assert shp.loc[shp["PL_NORM"] == "Perkebunan", "KLS_KG"].iloc[0] == 4.0
    assert shp["KLS_KG"].isna().sum() == 1
    qa_cats = {q["kategori"] for q in res.qa_report}
    assert "Kode PL Tidak Dikenal" in qa_cats


def test_ikg_include_non_kg_full_extent(isolated_ikg_env):
    """When include_non_kg=True, non-karst/gambut polygons are retained with KLS_KG_LBL='Tidak Ada'."""
    res = run_ikg(
        {
            "ekoregion_path": "ekoregion.gpkg",
            "pl_path": "pl23.gpkg",
            "pl_col": "PL23",
            "include_non_kg": True,
        }
    )
    shp = gpd.read_file(res.shapefile_path, engine="pyogrio")
    # Full study area: 200 ha karst/gambut + 100 ha non-karst/gambut ('Tidak Ada') = 300 ha
    assert pytest.approx(shp["LUAS_HA"].sum(), abs=0.05) == 300.0
    non_kg_rows = shp.loc[shp["KLS_KG_LBL"] == "Tidak Ada"]
    assert len(non_kg_rows) == 1
    assert pytest.approx(non_kg_rows["LUAS_HA"].sum(), abs=0.05) == 100.0
    assert non_kg_rows["KLS_KG"].isna().all()
    assert any(r["Kelas"] == "Tidak Ada" for r in res.summary_table)


def test_ikg_overlay_with_admin_boundary_and_per_wilayah_excel(isolated_ikg_env):
    """Overlaying with a separate Batas Administrasi layer splits polygons and creates 'Rekap per Wilayah'."""
    admin = gpd.GeoDataFrame(
        {"KECAMATAN": ["Kec A", "Kec B"]},
        geometry=[
            box(500000, 9200000, 501500, 9201000),  # 150 ha (all Gambut + half Karst)
            box(501500, 9200000, 503000, 9201000),  # 150 ha (half Karst + all Non-KG)
        ],
        crs="EPSG:32748",
    )
    admin.to_file(isolated_ikg_env["data_in"] / "admin_kec.gpkg", driver="GPKG", engine="pyogrio")

    res = run_ikg(
        {
            "ekoregion_path": "ekoregion.gpkg",
            "pl_path": "pl23.gpkg",
            "pl_col": "PL23",
            "admin_path": "admin_kec.gpkg",
            "admin_col": "KECAMATAN",
            "include_non_kg": True,
        }
    )
    shp = gpd.read_file(res.shapefile_path, engine="pyogrio")
    assert "KECAMATAN" in shp.columns
    assert set(shp["KECAMATAN"]) == {"Kec A", "Kec B"}
    assert pytest.approx(shp["LUAS_HA"].sum(), abs=0.05) == 300.0
    assert pytest.approx(shp.loc[shp["KLS_KG_LBL"] == "Tidak Ada", "LUAS_HA"].sum(), abs=0.05) == 100.0

    wb = openpyxl.load_workbook(res.excel_path)
    assert "Rekap per Wilayah" in wb.sheetnames
