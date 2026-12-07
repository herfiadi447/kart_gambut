"""Regression & Flask end-to-end tests: anti-collision, read-only inputs, and ZIP export."""

from __future__ import annotations

import hashlib
import io
import zipfile

import geopandas as gpd
import pytest
from shapely.geometry import box

from app import create_app
from core import io as core_io
from core import module_base as core_module_base
from core import paths as core_paths
from core.lookup import load_lookup_snapshot
from modules.bcpi.engine import run_bcpi
from modules.ikg.engine import run_ikg


def _sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture()
def e2e_env(tmp_path, monkeypatch):
    data_in = tmp_path / "data_input"
    out_dir = tmp_path / "output"
    data_in.mkdir()
    out_dir.mkdir()

    monkeypatch.setattr(core_paths, "DATA_INPUT_DIR", data_in)
    monkeypatch.setattr(core_paths, "OUTPUT_DIR", out_dir)
    monkeypatch.setattr(core_io, "DATA_INPUT_DIR", data_in)
    monkeypatch.setattr(core_module_base, "OUTPUT_DIR", out_dir)

    snap = load_lookup_snapshot()
    vga_vals = snap.kva_df["vga_250"].iloc[:3].tolist()
    non_kg_kba = next(
        k for k in snap.kba_df["kba_250"].tolist() if "karst" not in k.lower() and "gambut" not in k.lower()
    )

    eko = gpd.GeoDataFrame(
        {
            "KBA_250": [
                "Dataran organik bermaterial gambut",
                "Perbukitan solusional karst bermaterial batuan sedimen karbonat",
                non_kg_kba,
            ],
            "VGA_250": vga_vals,
        },
        geometry=[
            box(500000, 9200000, 501000, 9201000),
            box(501000, 9200000, 502000, 9201000),
            box(502000, 9200000, 503000, 9201000),
        ],
        crs="EPSG:32748",
    )
    eko_path = data_in / "eko.gpkg"
    eko.to_file(eko_path, driver="GPKG", engine="pyogrio")

    pl = gpd.GeoDataFrame(
        {"PL23": ["Hutan Lahan Kering Primer", "Badan Air", "Permukiman"]},
        geometry=[
            box(500000, 9200000, 501000, 9201000),
            box(501000, 9200000, 502000, 9201000),
            box(502000, 9200000, 503000, 9201000),
        ],
        crs="EPSG:32748",
    )
    pl_path = data_in / "pl23.gpkg"
    pl.to_file(pl_path, driver="GPKG", engine="pyogrio")

    return {"data_in": data_in, "out_dir": out_dir, "eko_path": eko_path, "pl_path": pl_path}


def test_order_independence_and_readonly_inputs(e2e_env):
    """Running IKG->BCPI vs BCPI->IKG must yield identical outputs and never modify inputs."""
    eko_hash_before = _sha256(e2e_env["eko_path"])
    pl_hash_before = _sha256(e2e_env["pl_path"])

    ikg_params = {"ekoregion_path": "eko.gpkg", "pl_path": "pl23.gpkg", "pl_col": "PL23"}
    bcpi_params = {"ekoregion_path": "eko.gpkg", "pl_path": "pl23.gpkg", "pl_col": "PL23", "pulau": "Kalimantan"}

    # Order 1: IKG -> BCPI
    ikg_1 = run_ikg(ikg_params)
    bcpi_1 = run_bcpi(bcpi_params)

    # Order 2: BCPI -> IKG
    bcpi_2 = run_bcpi(bcpi_params)
    ikg_2 = run_ikg(ikg_params)

    # Verify identical summaries & Shapefile numeric outputs
    assert ikg_1.summary_table == ikg_2.summary_table
    assert bcpi_1.summary_table == bcpi_2.summary_table

    g_ikg_1 = gpd.read_file(ikg_1.shapefile_path, engine="pyogrio")
    g_ikg_2 = gpd.read_file(ikg_2.shapefile_path, engine="pyogrio")
    assert g_ikg_1["KLS_KG"].tolist() == g_ikg_2["KLS_KG"].tolist()
    assert g_ikg_1["LUAS_HA"].tolist() == g_ikg_2["LUAS_HA"].tolist()

    g_bcpi_1 = gpd.read_file(bcpi_1.shapefile_path, engine="pyogrio")
    g_bcpi_2 = gpd.read_file(bcpi_2.shapefile_path, engine="pyogrio")
    assert g_bcpi_1["KONTRIBUSI"].tolist() == g_bcpi_2["KONTRIBUSI"].tolist()
    assert g_bcpi_1["KLS_KONTRI"].tolist() == g_bcpi_2["KLS_KONTRI"].tolist()

    # Verify all scores are non-null and strictly within [1, 5]
    assert g_ikg_1["KLS_KG"].notna().all()
    assert g_ikg_1["KLS_KG"].between(1.0, 5.0).all()
    assert g_bcpi_1["KONTRIBUSI"].notna().all()
    assert g_bcpi_1["KONTRIBUSI"].between(1.0, 5.0).all()

    # Verify input files remain byte-for-byte untouched
    assert _sha256(e2e_env["eko_path"]) == eko_hash_before
    assert _sha256(e2e_env["pl_path"]) == pl_hash_before


def test_flask_api_end_to_end_and_zip_downloads(e2e_env):
    app = create_app()
    client = app.test_client()

    # Main UI page loads
    resp_home = client.get("/")
    assert resp_home.status_code == 200
    assert b"D3TLH Nasional 2025" in resp_home.data

    # Config endpoints
    assert client.get("/api/ikg/config").status_code == 200
    assert client.get("/api/bcpi/config").status_code == 200
    disc = client.get("/api/ikg/discover-kba?ekoregion_path=eko.gpkg")
    assert disc.status_code == 200
    assert len(disc.get_json()["keyword_hits"]) == 2

    # Run IKG via HTTP
    r_ikg = client.post("/api/ikg/run", json={"ekoregion_path": "eko.gpkg", "pl_path": "pl23.gpkg", "pl_col": "PL23"})
    assert r_ikg.status_code == 200
    ikg_id = r_ikg.get_json()["result"]["run_id"]
    prev_ikg = client.get(f"/api/ikg/runs/{ikg_id}/preview")
    assert prev_ikg.status_code == 200
    assert len(prev_ikg.get_json()["geojson"]["features"]) == 2

    # Run BCPI via HTTP
    r_bcpi = client.post(
        "/api/bcpi/run",
        json={"ekoregion_path": "eko.gpkg", "pl_path": "pl23.gpkg", "pl_col": "PL23", "pulau": "Sumatera"},
    )
    assert r_bcpi.status_code == 200
    bcpi_id = r_bcpi.get_json()["result"]["run_id"]
    prev_bcpi = client.get(f"/api/bcpi/runs/{bcpi_id}/preview")
    assert prev_bcpi.status_code == 200
    feats = prev_bcpi.get_json()["geojson"]["features"]
    assert len(feats) == 3
    # Verify full calculation trace exists in GeoJSON properties for map popup
    props = feats[0]["properties"]
    for trace_col in ("SBA_PGA", "SVEG_PGA", "SPL_PGA", "PGA_23", "PPK_23", "PGN_23", "PHK_23", "KK_PHK", "KONTRIBUSI", "KLS_KONTRI"):
        assert trace_col in props

    # Verify /api/runs lists both
    runs_resp = client.get("/api/runs").get_json()["runs"]
    assert len(runs_resp) == 2

    # Verify ZIP downloads contain complete SHP (.shp/.dbf/.shx/.prj/.cpg) + Excel (.xlsx)
    for mod, rid, expected_shp in (
        ("ikg", ikg_id, "Karst Gambut PL"),
        ("bcpi", bcpi_id, "KONTRIBUSI_KEHATI"),
    ):
        dl = client.get(f"/api/runs/{mod}/{rid}/download")
        assert dl.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dl.data), "r") as zf:
            names = set(zf.namelist())
        for ext in (".shp", ".dbf", ".shx", ".prj", ".cpg"):
            assert f"{expected_shp}{ext}" in names
        assert any(n.endswith(".xlsx") for n in names)

    # Verify DELETE /api/runs/<module>/<run_id> works safely and rejects invalid module/run_id
    bad_mod = client.delete(f"/api/runs/other/{ikg_id}")
    assert bad_mod.status_code == 400
    bad_id = client.delete("/api/runs/ikg/..%2Fbcpi")
    assert bad_id.status_code in (400, 404)

    del_resp = client.delete(f"/api/runs/ikg/{ikg_id}")
    assert del_resp.status_code == 200
    assert not (e2e_env["out_dir"] / "ikg" / ikg_id).exists()
    remaining_runs = client.get("/api/runs").get_json()["runs"]
    assert len(remaining_runs) == 1
    assert remaining_runs[0]["run_id"] == bcpi_id


def test_admin_boundary_role_hint(e2e_env):
    """Administrative polygon layers should receive role_hint='batas_administrasi'."""
    adm = gpd.GeoDataFrame(
        {"PROVINSI": ["Maluku Utara"], "KABUPATEN": ["Kepulauan Sula"], "KECAMATAN": ["Sanana"]},
        geometry=[box(500000, 9200000, 501000, 9201000)],
        crs="EPSG:32751",
    )
    adm.to_file(e2e_env["data_in"] / "admin_sula.gpkg", driver="GPKG", engine="pyogrio")
    meta = core_io.inspect_vector_metadata("admin_sula.gpkg")
    assert meta["role_hint"] == "batas_administrasi"
