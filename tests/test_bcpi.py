"""Unit & hand-calculation tests for Modul BCPI (Indeks Kontribusi Keanekaragaman Hayati)."""

from __future__ import annotations

import geopandas as gpd
import openpyxl
import pyogrio
import pytest
from shapely.geometry import box

from core import io as core_io
from core import module_base as core_module_base
from core import paths as core_paths
from core.lookup import load_lookup_snapshot
from modules.bcpi.engine import (
    CLASS_MODE_FIXED,
    CLASS_MODE_NATURAL_BREAKS,
    run_bcpi,
)


@pytest.fixture()
def isolated_bcpi_env(tmp_path, monkeypatch):
    """Redirect data_input/ and output/ to tmp_path while using real PDF-extracted lookup/."""
    data_in = tmp_path / "data_input"
    out_dir = tmp_path / "output"
    data_in.mkdir()
    out_dir.mkdir()

    monkeypatch.setattr(core_paths, "DATA_INPUT_DIR", data_in)
    monkeypatch.setattr(core_paths, "OUTPUT_DIR", out_dir)
    monkeypatch.setattr(core_io, "DATA_INPUT_DIR", data_in)
    monkeypatch.setattr(core_module_base, "OUTPUT_DIR", out_dir)

    snap = load_lookup_snapshot()
    # Pick 1 real KBA and 1 real VGA from PDF lookup CSVs for exact hand-calculation verification
    kba_name = snap.kba_df.iloc[0]["kba_250"]
    vga_name = snap.kva_df.iloc[0]["vga_250"]

    # 4 polygons (each 100 ha) in UTM 48S (EPSG:32748)
    eko = gpd.GeoDataFrame(
        {
            "KBA_250": [kba_name, kba_name, kba_name, kba_name],
            "VGA_250": [vga_name, vga_name, vga_name, vga_name],
        },
        geometry=[
            box(500000, 9200000, 501000, 9201000),  # Poly 0: Hutan Lahan Kering Primer
            box(501000, 9200000, 502000, 9201000),  # Poly 1: Badan Air (alias -> Tubuh Air, PHK rule c=5)
            box(502000, 9200000, 503000, 9201000),  # Poly 2: Savanna (alias -> Savana/ Padang Rumput, PHK rule b on Papua/Bali_Nusra)
            box(503000, 9200000, 504000, 9201000),  # Poly 3: Transmigrasi (alias -> Permukiman Transmigrasi, PGN=0 on Jawa!)
        ],
        crs="EPSG:32748",
    )
    eko.to_file(data_in / "ekoregion.gpkg", driver="GPKG", engine="pyogrio")

    pl = gpd.GeoDataFrame(
        {
            "PL23": [
                "Hutan Lahan Kering Primer",
                "Badan Air",
                "Savanna",
                "Transmigrasi",
            ]
        },
        geometry=[
            box(500000, 9200000, 501000, 9201000),
            box(501000, 9200000, 502000, 9201000),
            box(502000, 9200000, 503000, 9201000),
            box(503000, 9200000, 504000, 9201000),
        ],
        crs="EPSG:32748",
    )
    pl.to_file(data_in / "pl23.gpkg", driver="GPKG", engine="pyogrio")

    return {
        "data_in": data_in,
        "out_dir": out_dir,
        "snap": snap,
        "kba_name": kba_name,
        "vga_name": vga_name,
    }


def test_bcpi_hand_calculation_jawa_and_rules_c_and_zero_qa(isolated_bcpi_env):
    snap = isolated_bcpi_env["snap"]
    kba_row = snap.kba_df.iloc[0]
    kva_row = snap.kva_df.iloc[0]
    pl_jasa = snap.pl_jasa_df.set_index("pl")
    pl_pgn = snap.pl_pgn_df.set_index("pl")

    res = run_bcpi(
        {
            "ekoregion_path": "ekoregion.gpkg",
            "pl_path": "pl23.gpkg",
            "pl_col": "PL23",
            "year_suffix": "23",
            "pulau": "Jawa",
            "save_service_layers": True,
        }
    )
    assert res.status == "success"
    shp = gpd.read_file(res.shapefile_path, engine="pyogrio")

    # Verify complete Shapefile + <=10 char fields + document field names
    for ext in (".shp", ".dbf", ".shx", ".prj", ".cpg"):
        assert (isolated_bcpi_env["out_dir"] / "bcpi" / res.run_id / ("KONTRIBUSI_KEHATI" + ext)).exists()
    for col in shp.columns:
        if col != "geometry":
            assert len(col) <= 10
    for expected in ("KBA_250", "VGA_250", "PL23", "PGA_23", "PPK_23", "PGN_23", "PHK_23", "KK_PHK", "KONTRIBUSI", "KLS_KONTRI"):
        assert expected in shp.columns

    # Hand-check Poly 0: Hutan Lahan Kering Primer on Jawa
    pl0 = "Hutan Lahan Kering Primer"
    exp_pga = round(0.28 * kba_row["PGA"] + 0.12 * kva_row["PGA"] + 0.60 * pl_jasa.loc[pl0, "PGA"], 6)
    exp_ppk = round(0.20 * kba_row["PPK"] + 0.20 * kva_row["PPK"] + 0.60 * pl_jasa.loc[pl0, "PPK"], 6)
    exp_pgn = round(0.28 * kba_row["PGN"] + 0.12 * kva_row["PGN"] + 0.60 * pl_pgn.loc[pl0, "Jawa"], 6)
    exp_phk = round(0.24 * kba_row["PHK"] + 0.16 * kva_row["PHK"] + 0.60 * pl_jasa.loc[pl0, "PHK"], 6)
    exp_bcpi = round((exp_pga + exp_ppk + exp_pgn + exp_phk) / 4.0, 6)

    r0 = shp.loc[shp["PL23"] == pl0].iloc[0]
    assert pytest.approx(r0["PGA_23"], abs=1e-5) == exp_pga
    assert pytest.approx(r0["PPK_23"], abs=1e-5) == exp_ppk
    assert pytest.approx(r0["PGN_23"], abs=1e-5) == exp_pgn
    assert pytest.approx(r0["PHK_23"], abs=1e-5) == exp_phk
    assert pytest.approx(r0["KONTRIBUSI"], abs=1e-5) == exp_bcpi
    assert "a:tidak dievaluasi" in r0["KK_PHK"]

    # Hand-check Poly 1: Tubuh Air -> PHK overridden to 5.0 by rule (c)
    r1 = shp.loc[shp["PL23"] == "Tubuh Air"].iloc[0]
    assert r1["PHK_23"] == 5.0
    assert "c:tubuh_air" in r1["KK_PHK"]

    # Hand-check Poly 2: Savana/ Padang Rumput on Jawa -> rule (b) MUST NOT trigger!
    r2 = shp.loc[shp["PL23"] == "Savana/ Padang Rumput"].iloc[0]
    assert "b:savana" not in r2["KK_PHK"]

    # Hand-check Poly 3: Permukiman Transmigrasi on Jawa -> Spl PGN = 0 preserved + QA warning!
    r3 = shp.loc[shp["PL23"] == "Permukiman Transmigrasi"].iloc[0]
    exp_pgn_zero = round(0.28 * kba_row["PGN"] + 0.12 * kva_row["PGN"] + 0.60 * 0.0, 6)
    assert pytest.approx(r3["PGN_23"], abs=1e-5) == exp_pgn_zero
    qa_cats = {q["kategori"] for q in res.qa_report}
    assert "Konflik Dokumen #5 (Anomali Skor 0 PGN)" in qa_cats
    assert "Kriteria Khusus PHK (a) Tidak Dievaluasi" in qa_cats

    # Verify intermediate service layers saved in intermediate.gpkg
    gpkg_layers = [row[0] for row in pyogrio.list_layers(isolated_bcpi_env["out_dir"] / "bcpi" / res.run_id / "intermediate.gpkg")]
    for lyr in ("IJLH_PGA", "IJLH_PPK", "IJLH_PGN", "IJLH_PHK"):
        assert lyr in gpkg_layers

    # Verify 4-sheet Excel report
    wb = openpyxl.load_workbook(res.excel_path)
    assert wb.sheetnames == ["Rekap Luas", "Lookup Dipakai", "Parameter Run", "QA"]


def test_bcpi_phk_rule_b_papua_and_rule_a_hutan_tanaman_toggle(isolated_bcpi_env):
    data_in = isolated_bcpi_env["data_in"]

    # Create optional PHK support layer (KBA) covering Poly 0 + new Hutan Tanaman polygon
    pl_ht = gpd.GeoDataFrame(
        {"PL24": ["Hutan Tanaman", "Savanna", "Permukiman"]},
        geometry=[
            box(500000, 9200000, 501000, 9201000),  # Hutan Tanaman inside KBA
            box(501000, 9200000, 502000, 9201000),  # Savana on Papua -> rule (b)
            box(502000, 9200000, 503000, 9201000),  # Permukiman inside KBA -> NOT forest/plantation, NO override
        ],
        crs="EPSG:32748",
    )
    pl_ht.to_file(data_in / "pl24.gpkg", driver="GPKG", engine="pyogrio")

    kba_support = gpd.GeoDataFrame(
        {"NAMA": ["KBA Test"]},
        geometry=[box(500000, 9200000, 503000, 9201000)],
        crs="EPSG:32748",
    )
    kba_support.to_file(data_in / "kba_support.gpkg", driver="GPKG", engine="pyogrio")

    # 1) Hutan Tanaman toggle OFF (default)
    res_off = run_bcpi(
        {
            "ekoregion_path": "ekoregion.gpkg",
            "pl_path": "pl24.gpkg",
            "pl_col": "PL24",
            "year_suffix": "24",
            "pulau": "Papua",
            "phk_support_paths": ["kba_support.gpkg"],
            "include_hutan_tanaman": False,
            "overlay_mode": "intersection",
        }
    )
    shp_off = gpd.read_file(res_off.shapefile_path, engine="pyogrio")
    assert "PHK_24" in shp_off.columns
    ht_off = shp_off.loc[shp_off["PL24"] == "Hutan Tanaman"].iloc[0]
    assert "a:homerange" not in ht_off["KK_PHK"]

    # Savana on Papua -> rule (b) MUST trigger PHK=5!
    sav_row = shp_off.loc[shp_off["PL24"] == "Savana/ Padang Rumput"].iloc[0]
    assert sav_row["PHK_24"] == 5.0
    assert "b:savana_Papua" in sav_row["KK_PHK"]

    # Permukiman inside KBA -> MUST NOT trigger rule (a)
    perm_row = shp_off.loc[shp_off["PL24"] == "Permukiman"].iloc[0]
    assert "a:homerange" not in perm_row["KK_PHK"]

    # 2) Hutan Tanaman toggle ON -> rule (a) MUST trigger PHK=5!
    res_on = run_bcpi(
        {
            "ekoregion_path": "ekoregion.gpkg",
            "pl_path": "pl24.gpkg",
            "pl_col": "PL24",
            "year_suffix": "24",
            "pulau": "Papua",
            "phk_support_paths": ["kba_support.gpkg"],
            "include_hutan_tanaman": True,
            "overlay_mode": "intersection",
            "classification_mode": CLASS_MODE_NATURAL_BREAKS,
        }
    )
    shp_on = gpd.read_file(res_on.shapefile_path, engine="pyogrio")
    ht_on = shp_on.loc[shp_on["PL24"] == "Hutan Tanaman"].iloc[0]
    assert ht_on["PHK_24"] == 5.0
    assert "a:homerange" in ht_on["KK_PHK"]
