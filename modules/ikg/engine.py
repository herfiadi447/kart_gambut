"""Spatial analysis engine for Modul IKG (Indikator Sebaran Karst dan Gambut).

Reference: Petunjuk Teknis Penyusunan D3TLH Nasional 2025, printed pp. 25-26 (PDF pp. 35-36).
Stage 1: Filter ekoregion polygons by selected KBA_250 karst/gambut classes -> 'Sebaran Karst Gambut'.
Stage 2: Spatial IDENTITY (input = Sebaran Karst Gambut, identity = penutupan lahan) -> 'Karst Gambut PL'
         with numeric field KLS_KG (1-5) ready for future BI = (KLS_KG + KLS_HAB + KLS_RTE + KLS_KONEK) / 4.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re

import geopandas as gpd
import pandas as pd

from core.classify import SCORE_TO_LABEL_5
from core.crs import choose_metric_crs, require_crs
from core.export import export_excel_report, export_geopackage, export_shapefile
from core.io import build_preview_geojson, read_vector
from core.lookup import LookupSnapshot, load_lookup_snapshot
from core.module_base import ModuleResult, create_run_dir
from core.normalize import clean_label, normalize_pl_series
from core.validation import resolve_required_columns, validate_and_fix_geometries

PRESET_TABEL_2_3 = "preset_a_tabel_2_3"
PRESET_QUERY_ARCGIS = "preset_b_query_arcgis"
PRESET_MANUAL = "manual"

PRESET_LABELS = {
    PRESET_TABEL_2_3: "Preset A — Tabel 2-3 (hal. cetak 26)",
    PRESET_QUERY_ARCGIS: "Preset B — Query ArcGIS (hal. cetak 26)",
    PRESET_MANUAL: "Manual — Kustomisasi Skor UI/CSV",
}

PRESET_SHORT_CODES = {
    PRESET_TABEL_2_3: "TABEL_2_3",
    PRESET_QUERY_ARCGIS: "QUERY_ARC",
    PRESET_MANUAL: "MANUAL",
}

KARST_GAMBUT_REGEX = re.compile(r"(karst|gambut)", flags=re.IGNORECASE)

# Standard Indonesian administrative attribute names (ordered from finest to coarsest)
ADMIN_COL_PRIORITY = [
    "DESA",
    "WADMKD",
    "KELURAHAN",
    "KECAMATAN",
    "WADMKC",
    "KABUPATEN",
    "WADMKK",
    "PROVINSI",
    "WADMPR",
    "NAMOBJ",
    "WILAYAH",
]


def _detect_admin_columns(columns: list[str]) -> list[str]:
    """Return recognized administrative columns present in a GeoDataFrame."""
    lower_map = {c.lower(): c for c in columns}
    found: list[str] = []
    for target in ("PROVINSI", "WADMPR", "KABUPATEN", "WADMKK", "KECAMATAN", "WADMKC", "DESA", "WADMKD", "KELURAHAN", "NAMOBJ", "WILAYAH"):
        if target.lower() in lower_map and lower_map[target.lower()] not in found:
            found.append(lower_map[target.lower()])
    return found


def _pick_primary_admin_col(admin_cols: list[str], preferred: str | None = None) -> str | None:
    if preferred:
        hit = next((c for c in admin_cols if c.lower() == preferred.lower()), None)
        if hit:
            return hit
    lower_map = {c.lower(): c for c in admin_cols}
    for cand in ADMIN_COL_PRIORITY:
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    return admin_cols[0] if admin_cols else None


def _build_admin_rekap_df(gdf: gpd.GeoDataFrame, admin_col: str) -> pd.DataFrame:
    """Build pivot summary table: Luas (ha) per administrative unit x KLS_KG class."""
    if gdf.empty or admin_col not in gdf.columns:
        return pd.DataFrame()
    work = gdf[[admin_col, "KLS_KG_LBL", "LUAS_HA"]].copy()
    work[admin_col] = work[admin_col].fillna("(Kosong)").astype(str)
    piv = (
        work.pivot_table(
            index=admin_col,
            columns="KLS_KG_LBL",
            values="LUAS_HA",
            aggfunc="sum",
            fill_value=0.0,
        )
        .reset_index()
    )
    desired_order = [
        "Sangat Rendah",
        "Rendah",
        "Sedang",
        "Tinggi",
        "Sangat Tinggi",
        "Tidak Ada",
        "Tidak Dievaluasi / Tanpa Skor",
    ]
    val_cols = [c for c in desired_order if c in piv.columns] + [
        c for c in piv.columns if c not in desired_order and c != admin_col
    ]
    piv = piv[[admin_col] + val_cols].copy()
    for c in val_cols:
        piv[c] = piv[c].round(4)
    piv["Total (ha)"] = piv[val_cols].sum(axis=1).round(4)

    # Append grand total row
    total_row = {admin_col: "TOTAL"}
    for c in val_cols + ["Total (ha)"]:
        total_row[c] = round(float(piv[c].sum()), 4)
    piv = pd.concat([piv, pd.DataFrame([total_row])], ignore_index=True)
    return piv


def discover_kba_classes(
    ekoregion_path: str,
    layer: str | None = None,
    kba_col: str = "KBA_250",
    lookup: LookupSnapshot | None = None,
) -> dict:
    """Inspect unique KBA_250 values in ekoregion dataset and auto-detect karst/gambut keywords."""
    snap = lookup or load_lookup_snapshot()
    gdf = read_vector(ekoregion_path, layer=layer)
    resolved = resolve_required_columns(gdf, [kba_col], layer_name=ekoregion_path)
    actual_kba = resolved[kba_col]

    defaults = snap.default_karst_gambut_classes
    default_lower = {clean_label(d).lower() for d in defaults}

    counts: dict[str, int] = {}
    for val in gdf[actual_kba].tolist():
        lbl = clean_label(val)
        if not lbl:
            continue
        counts[lbl] = counts.get(lbl, 0) + 1

    classes = []
    default_hits = []
    keyword_hits = []
    for lbl in sorted(counts.keys()):
        is_default = lbl.lower() in default_lower
        has_keyword = bool(KARST_GAMBUT_REGEX.search(lbl))
        if is_default:
            default_hits.append(lbl)
        if has_keyword:
            keyword_hits.append(lbl)
        classes.append(
            {
                "kba_250": lbl,
                "feature_count": counts[lbl],
                "is_default": is_default,
                "matches_karst_gambut_keyword": has_keyword,
            }
        )

    return {
        "ekoregion_path": ekoregion_path,
        "kba_col": actual_kba,
        "default_classes": defaults,
        "default_hits": default_hits,
        "keyword_hits": keyword_hits,
        "classes": classes,
    }


def _build_ikg_score_map(
    snap: LookupSnapshot,
    preset: str,
    custom_scores: dict | None = None,
) -> tuple[dict[str, float], pd.DataFrame, list[dict]]:
    """Build canonical PL -> KLS_KG score mapping and conflict metadata."""
    if preset not in PRESET_LABELS:
        raise ValueError(
            f"Preset IKG tidak valid: '{preset}'. Pilihan: {', '.join(PRESET_LABELS.keys())}"
        )

    base_col = PRESET_QUERY_ARCGIS if preset == PRESET_QUERY_ARCGIS else PRESET_TABEL_2_3
    overrides = custom_scores or {}
    overrides_norm = {clean_label(k).lower(): v for k, v in overrides.items() if str(v).strip() != ""}

    score_map: dict[str, float] = {}
    conflicts: list[dict] = []
    rows_for_export: list[dict] = []

    for _, row in snap.ikg_skor_df.iterrows():
        pl_name = clean_label(row["pl"])
        if not pl_name:
            continue
        score_a = float(row[PRESET_TABEL_2_3])
        score_b = float(row[PRESET_QUERY_ARCGIS])
        is_conflict = str(row.get("konflik", "")).strip().upper() == "YA" or (score_a != score_b)

        active_score = float(row[base_col])
        source_note = PRESET_LABELS[preset]
        if preset == PRESET_MANUAL and pl_name.lower() in overrides_norm:
            active_score = float(overrides_norm[pl_name.lower()])
            source_note = "Override Manual UI"

        score_map[pl_name] = active_score
        if is_conflict:
            conflicts.append(
                {
                    "pl": pl_name,
                    "preset_a": score_a,
                    "preset_b": score_b,
                    "dipakai": active_score,
                }
            )
        rows_for_export.append(
            {
                "pl": pl_name,
                "preset_a_tabel_2_3": score_a,
                "preset_b_query_arcgis": score_b,
                "konflik": "YA" if is_conflict else "TIDAK",
                "skor_dipakai": active_score,
                "sumber_skor": source_note,
            }
        )

    return score_map, pd.DataFrame(rows_for_export), conflicts


def _build_rekap_df(gdf: gpd.GeoDataFrame) -> tuple[pd.DataFrame, list[dict]]:
    """Aggregate area (ha), polygon count, and percentage per KLS_KG class."""
    total_area = float(gdf["LUAS_HA"].sum()) if not gdf.empty else 0.0
    total_count = int(len(gdf))

    ordered_groups: list[tuple[int | None, str]] = [
        (1, "Sangat Rendah"),
        (2, "Rendah"),
        (3, "Sedang"),
        (4, "Tinggi"),
        (5, "Sangat Tinggi"),
    ]

    rows: list[dict] = []
    for score_val, label in ordered_groups:
        sub = gdf.loc[gdf["KLS_KG"] == score_val] if not gdf.empty else gdf
        area_ha = float(sub["LUAS_HA"].sum()) if not sub.empty else 0.0
        cnt = int(len(sub))
        pct = (area_ha / total_area * 100.0) if total_area > 0 else 0.0
        rows.append(
            {
                "Skor KLS_KG": score_val,
                "Kelas": label,
                "Jumlah Poligon": cnt,
                "Luas (ha)": round(area_ha, 4),
                "Persen (%)": round(pct, 2),
            }
        )

    # Non-karst/gambut polygons (when user enables full-extent 'Tidak Ada' option)
    non_kg = gdf.loc[gdf["KLS_KG_LBL"] == "Tidak Ada"] if not gdf.empty else gdf
    if not non_kg.empty:
        n_area = float(non_kg["LUAS_HA"].sum())
        n_pct = (n_area / total_area * 100.0) if total_area > 0 else 0.0
        rows.append(
            {
                "Skor KLS_KG": None,
                "Kelas": "Tidak Ada",
                "Jumlah Poligon": int(len(non_kg)),
                "Luas (ha)": round(n_area, 4),
                "Persen (%)": round(n_pct, 2),
            }
        )

    # Check unscored karst/gambut polygons (unknown PL, unknown code, or non-overlapping IDENTITY)
    unscored = (
        gdf.loc[gdf["KLS_KG"].isna() & (gdf["KLS_KG_LBL"] != "Tidak Ada")]
        if not gdf.empty
        else gdf
    )
    if not unscored.empty:
        u_area = float(unscored["LUAS_HA"].sum())
        u_pct = (u_area / total_area * 100.0) if total_area > 0 else 0.0
        rows.append(
            {
                "Skor KLS_KG": None,
                "Kelas": "Tidak Dievaluasi / Tanpa Skor",
                "Jumlah Poligon": int(len(unscored)),
                "Luas (ha)": round(u_area, 4),
                "Persen (%)": round(u_pct, 2),
            }
        )

    rows.append(
        {
            "Skor KLS_KG": None,
            "Kelas": "TOTAL",
            "Jumlah Poligon": total_count,
            "Luas (ha)": round(total_area, 4),
            "Persen (%)": 100.0 if total_area > 0 else 0.0,
        }
    )

    df = pd.DataFrame(rows)
    return df, rows


def run_ikg(params: dict) -> ModuleResult:
    """Execute Modul IKG end-to-end and write isolated outputs to output/ikg/<run_id>/."""
    ekoregion_path = str(params.get("ekoregion_path", "")).strip()
    pl_path = str(params.get("pl_path", "")).strip()
    if not ekoregion_path or not pl_path:
        raise ValueError("Parameter 'ekoregion_path' dan 'pl_path' wajib diisi.")

    eko_layer = params.get("ekoregion_layer") or None
    pl_layer = params.get("pl_layer") or None
    kba_col_req = str(params.get("kba_col") or "KBA_250").strip()
    pl_col_req = str(params.get("pl_col") or "").strip()
    preset = str(params.get("preset") or PRESET_TABEL_2_3).strip()
    custom_scores = params.get("custom_scores") or {}
    save_stage1_shp = bool(params.get("save_stage1_shp", False))
    include_non_kg = bool(params.get("include_non_kg", False))
    admin_path = str(params.get("admin_path") or "").strip() or None
    admin_layer = params.get("admin_layer") or None
    admin_col_req = str(params.get("admin_col") or "").strip() or None

    snap = load_lookup_snapshot()
    selected_classes_raw = params.get("selected_kba_classes")
    if selected_classes_raw is None or len(selected_classes_raw) == 0:
        selected_classes = snap.default_karst_gambut_classes
    else:
        selected_classes = [clean_label(c) for c in selected_classes_raw if clean_label(c)]

    if not selected_classes:
        raise ValueError("Daftar kelas KBA_250 karst/gambut tidak boleh kosong.")

    score_map, active_lookup_df, conflict_rows = _build_ikg_score_map(snap, preset, custom_scores)

    # Read read-only inputs
    eko_raw = read_vector(ekoregion_path, layer=eko_layer)
    pl_raw = read_vector(pl_path, layer=pl_layer)
    require_crs(eko_raw, ekoregion_path)
    require_crs(pl_raw, pl_path)

    # Validate & fix geometries
    eko_gdf, eko_geom_qa = validate_and_fix_geometries(eko_raw, layer_name=ekoregion_path, polygons_only=True)
    pl_gdf, pl_geom_qa = validate_and_fix_geometries(pl_raw, layer_name=pl_path, polygons_only=True)

    # Resolve required columns
    eko_cols = resolve_required_columns(eko_gdf, [kba_col_req], layer_name=ekoregion_path)
    actual_kba_col = eko_cols[kba_col_req]

    if pl_col_req:
        pl_cols = resolve_required_columns(pl_gdf, [pl_col_req], layer_name=pl_path)
        actual_pl_col = pl_cols[pl_col_req]
    else:
        # Auto-pick common PL column names if caller omitted pl_col
        actual_pl_col = None
        for cand in ("PL", "PL23", "PL24", "PL_23", "PL_24", "PL2023_ID", "PL2024_ID"):
            hit = next((c for c in pl_gdf.columns if c.lower() == cand.lower()), None)
            if hit:
                actual_pl_col = hit
                break
        if not actual_pl_col:
            raise ValueError(
                f"Kolom penutupan lahan tidak ditentukan dan tidak ditemukan otomatis pada '{pl_path}'. "
                f"Kolom tersedia: {', '.join(c for c in pl_gdf.columns if c != pl_gdf.geometry.name)}"
            )

    # Metric CRS selection based on study area (ekoregion)
    metric_crs = choose_metric_crs(eko_gdf, layer_name=ekoregion_path)

    # Preserve existing administrative columns on ekoregion if no separate admin boundary layer is supplied
    carried_admin_cols: list[str] = []
    if not admin_path:
        carried_admin_cols = [
            c for c in _detect_admin_columns(list(eko_gdf.columns)) if c != actual_kba_col
        ]

    eko_keep_cols = [actual_kba_col] + carried_admin_cols + [eko_gdf.geometry.name]
    eko_metric = eko_gdf[eko_keep_cols].rename(columns={actual_kba_col: "KBA_250"}).to_crs(epsg=metric_crs.epsg)
    pl_metric = pl_gdf[[actual_pl_col, pl_gdf.geometry.name]].rename(columns={actual_pl_col: "PL_RAW"}).to_crs(epsg=metric_crs.epsg)

    # Optional separate administrative boundary layer
    admin_metric: gpd.GeoDataFrame | None = None
    admin_cols_active: list[str] = list(carried_admin_cols)
    primary_admin_col: str | None = _pick_primary_admin_col(carried_admin_cols, admin_col_req) if not admin_path else None
    admin_geom_qa = None
    if admin_path:
        admin_raw = read_vector(admin_path, layer=admin_layer)
        require_crs(admin_raw, admin_path)
        admin_gdf, admin_geom_qa = validate_and_fix_geometries(admin_raw, layer_name=admin_path, polygons_only=True)
        detected = _detect_admin_columns([c for c in admin_gdf.columns if c != admin_gdf.geometry.name])
        if admin_col_req:
            resolved_adm = resolve_required_columns(admin_gdf, [admin_col_req], layer_name=admin_path)[admin_col_req]
            if resolved_adm not in detected:
                detected.append(resolved_adm)
            primary_admin_col = resolved_adm
        else:
            primary_admin_col = _pick_primary_admin_col(detected)
        if not detected:
            # Fallback to first non-geometry attribute column if none matched standard names
            non_geom = [c for c in admin_gdf.columns if c != admin_gdf.geometry.name]
            if non_geom:
                detected = [non_geom[0]]
                primary_admin_col = non_geom[0]
        # Avoid colliding with core output column names
        reserved = {"KBA_250", "PL_RAW", "PL_NORM", "PL_SRC", "KLS_KG", "KLS_KG_LBL", "PRESET_KG", "LUAS_HA", "CATATAN_QA"}
        admin_cols_active = [c for c in detected if c.upper() not in reserved]
        admin_metric = admin_gdf[admin_cols_active + [admin_gdf.geometry.name]].to_crs(epsg=metric_crs.epsg)

    qa_items: list[dict] = []
    warnings: list[str] = []

    # Geometry QA
    for rep in (eko_geom_qa, pl_geom_qa, admin_geom_qa):
        if rep is None:
            continue
        if rep.invalid_repaired > 0 or rep.null_or_empty_removed > 0 or rep.non_polygon_removed > 0:
            qa_items.append(
                {
                    "kategori": "Perbaikan Geometri",
                    "tingkat": "INFO",
                    "jumlah_fitur": rep.invalid_repaired + rep.null_or_empty_removed + rep.non_polygon_removed,
                    "deskripsi": (
                        f"Layer '{rep.layer_name}': diperbaiki make_valid={rep.invalid_repaired}, "
                        f"kosong dihapus={rep.null_or_empty_removed}, non-poligon dihapus={rep.non_polygon_removed}."
                    ),
                    "detail": rep.layer_name,
                }
            )

    # Conflict #1 warning (always surfaced explicitly)
    conflict_summary = "; ".join(
        f"{c['pl']} (Tabel 2-3={int(c['preset_a'])} vs Query={int(c['preset_b'])}, dipakai={c['dipakai']:g})"
        for c in conflict_rows
    )
    conflict_msg = (
        f"Konflik Dokumen #1 (IKG hal. 26): perbedaan skor Tabel 2-3 vs Query ArcGIS pada "
        f"{len(conflict_rows)} kelas [{conflict_summary}]. Mode aktif: {PRESET_LABELS[preset]}."
    )
    warnings.append(conflict_msg)
    qa_items.append(
        {
            "kategori": "Konflik Dokumen #1 (Skor IKG)",
            "tingkat": "PERINGATAN",
            "jumlah_fitur": len(conflict_rows),
            "deskripsi": conflict_msg,
            "detail": preset,
        }
    )

    # Stage 1: Filter Sebaran Karst & Gambut
    selected_lower = {clean_label(c).lower() for c in selected_classes}
    eko_metric["_kba_clean"] = eko_metric["KBA_250"].apply(clean_label)
    kg_mask = eko_metric["_kba_clean"].str.lower().isin(selected_lower)

    # Detect unselected KBA classes containing "karst" or "gambut" for QA transparency
    unselected_kg_vals = sorted(
        {
            v
            for v in eko_metric.loc[~kg_mask, "_kba_clean"].tolist()
            if v and KARST_GAMBUT_REGEX.search(v)
        }
    )
    if unselected_kg_vals:
        msg = (
            "Ditemukan kelas KBA_250 mengandung kata 'karst'/'gambut' yang TIDAK dipilih: "
            + ", ".join(unselected_kg_vals)
        )
        warnings.append(msg)
        qa_items.append(
            {
                "kategori": "Kelas Karst/Gambut Tidak Dipilih",
                "tingkat": "INFO",
                "jumlah_fitur": int(eko_metric["_kba_clean"].isin(unselected_kg_vals).sum()),
                "deskripsi": msg,
                "detail": "; ".join(unselected_kg_vals),
            }
        )

    stage1_keep = ["KBA_250"] + carried_admin_cols + ["geometry"]
    stage1_gdf = eko_metric.loc[kg_mask, stage1_keep].copy().reset_index(drop=True)
    stage1_gdf["LUAS_HA"] = (stage1_gdf.geometry.area / 10_000.0).round(4)

    # Create isolated run folder output/ikg/<run_id>/
    run_id, run_dir = create_run_dir("ikg", run_id=params.get("run_id"))
    intermediate_files: dict[str, str] = {}
    gpkg_path = run_dir / "intermediate.gpkg"

    if stage1_gdf.empty:
        msg = "Tidak ada poligon ekoregion yang cocok dengan daftar kelas karst/gambut terpilih."
        warnings.append(msg)
        qa_items.append(
            {
                "kategori": "Sebaran Karst/Gambut Kosong",
                "tingkat": "PERINGATAN",
                "jumlah_fitur": 0,
                "deskripsi": msg,
                "detail": "; ".join(selected_classes),
            }
        )
        stage2_gdf = gpd.GeoDataFrame(
            columns=["KBA_250", "PL_RAW", "PL_NORM", "PL_SRC", "KLS_KG", "KLS_KG_LBL", "PRESET_KG", "LUAS_HA", "CATATAN_QA", "geometry"],
            geometry="geometry",
            crs=f"EPSG:{metric_crs.epsg}",
        )
        pl_mode = "empty"
    else:
        export_geopackage(stage1_gdf, gpkg_path, layer_name="Sebaran Karst Gambut")
        intermediate_files["Sebaran Karst Gambut (GPKG)"] = str(gpkg_path)
        if save_stage1_shp:
            s1_shp, _ = export_shapefile(stage1_gdf, run_dir / "stage1", "Sebaran Karst Gambut")
            intermediate_files["Sebaran Karst Gambut (SHP)"] = str(s1_shp)

        # Stage 2: Spatial IDENTITY (input = Sebaran Karst Gambut, identity = PL)
        # Keep 100% of karst/gambut area; areas outside karst/gambut are excluded.
        id_gdf = gpd.overlay(
            stage1_gdf[["KBA_250"] + carried_admin_cols + ["geometry"]],
            pl_metric[["PL_RAW", "geometry"]],
            how="identity",
            keep_geom_type=True,
        )
        id_gdf, id_geom_qa = validate_and_fix_geometries(id_gdf, layer_name="Karst Gambut PL (IDENTITY)", polygons_only=True)

        # Remove sub-1 m2 floating-point slivers produced by CRS reprojection during IDENTITY
        sliver_mask = id_gdf.geometry.area < 1.0
        sliver_count = int(sliver_mask.sum())
        if sliver_count > 0:
            sliver_ha = float(id_gdf.loc[sliver_mask, "geometry"].area.sum() / 10_000.0)
            id_gdf = id_gdf.loc[~sliver_mask].copy().reset_index(drop=True)
            qa_items.append(
                {
                    "kategori": "Pembersihan Micro-Sliver (<1 m2)",
                    "tingkat": "INFO",
                    "jumlah_fitur": sliver_count,
                    "deskripsi": (
                        f"Dibersihkan {sliver_count} micro-sliver topologi pasca-IDENTITY "
                        f"(luas total {sliver_ha:.6f} ha, artefak presisi proyeksi)."
                    ),
                    "detail": "area < 1 m2",
                }
            )

        if id_geom_qa.invalid_repaired > 0 or id_geom_qa.non_polygon_removed > 0:
            qa_items.append(
                {
                    "kategori": "Pembersihan Sliver IDENTITY",
                    "tingkat": "INFO",
                    "jumlah_fitur": id_geom_qa.invalid_repaired + id_geom_qa.non_polygon_removed,
                    "deskripsi": (
                        f"Pasca-IDENTITY: diperbaiki={id_geom_qa.invalid_repaired}, "
                        f"non-poligon dihapus={id_geom_qa.non_polygon_removed}."
                    ),
                    "detail": "Karst Gambut PL",
                }
            )

        # Normalize PL (auto-detect name vs numeric code + alias)
        norm_res = normalize_pl_series(
            id_gdf["PL_RAW"],
            canonical_pl_set=snap.canonical_pl_set,
            alias_map=snap.alias_map,
            code_map=snap.code_map,
        )
        pl_mode = norm_res.detected_mode
        qa_items.extend(norm_res.to_qa_items())

        if norm_res.alias_hits:
            qa_items.append(
                {
                    "kategori": "Normalisasi Alias PL",
                    "tingkat": "INFO",
                    "jumlah_fitur": sum(norm_res.alias_hits.values()),
                    "deskripsi": "Alias PL dinormalisasi: " + "; ".join(f"{k} ({v})" for k, v in sorted(norm_res.alias_hits.items())),
                    "detail": "lookup/pl_aliases.csv",
                }
            )
        if norm_res.code_hits:
            qa_items.append(
                {
                    "kategori": "Konversi Kode Numerik PL",
                    "tingkat": "INFO",
                    "jumlah_fitur": sum(norm_res.code_hits.values()),
                    "deskripsi": "Kode PL dipetakan: " + "; ".join(f"{k} ({v})" for k, v in sorted(norm_res.code_hits.items())),
                    "detail": "lookup/pl_kode_mapping.csv",
                }
            )

        # Assign KLS_KG scores (never fill unknown/missing with 0)
        scores: list[float | None] = []
        labels: list[str | None] = []
        notes: list[str] = []
        out_of_range_cnt = 0

        for canon_pl, src_kind, raw_pl in zip(
            norm_res.normalized.tolist(),
            norm_res.source_kind.tolist(),
            id_gdf["PL_RAW"].tolist(),
        ):
            if canon_pl is None:
                scores.append(None)
                labels.append("Tidak Dievaluasi / Tanpa Skor")
                if src_kind == "empty":
                    notes.append("PL kosong / di luar cakupan layer PL")
                elif src_kind == "unknown_code":
                    notes.append(f"Kode PL '{clean_label(raw_pl)}' tidak dikenal")
                else:
                    notes.append(f"Kelas PL '{clean_label(raw_pl)}' tidak dikenal")
                continue

            sc = score_map.get(canon_pl)
            if sc is None or pd.isna(sc):
                scores.append(None)
                labels.append("Tidak Dievaluasi / Tanpa Skor")
                notes.append(f"Skor IKG untuk '{canon_pl}' kosong di lookup")
                continue

            if sc < 1 or sc > 5:
                out_of_range_cnt += 1
            scores.append(sc)
            int_sc = int(round(sc))
            labels.append(SCORE_TO_LABEL_5.get(int_sc, f"Skor {sc:g}"))
            notes.append("OK" if src_kind == "exact" else f"OK ({src_kind})")

        if out_of_range_cnt > 0:
            qa_items.append(
                {
                    "kategori": "Skor IKG di Luar Rentang 1-5",
                    "tingkat": "PERINGATAN",
                    "jumlah_fitur": out_of_range_cnt,
                    "deskripsi": "Terdapat skor KLS_KG di luar rentang 1-5 akibat kustomisasi lookup.",
                    "detail": preset,
                }
            )

        stage2_gdf = id_gdf.copy()
        stage2_gdf["PL_RAW"] = stage2_gdf["PL_RAW"].apply(lambda v: clean_label(v) or None)
        stage2_gdf["PL_NORM"] = norm_res.normalized.values
        stage2_gdf["PL_SRC"] = norm_res.source_kind.values
        stage2_gdf["KLS_KG"] = pd.Series(scores, index=stage2_gdf.index, dtype="float64")
        stage2_gdf["KLS_KG_LBL"] = labels
        stage2_gdf["PRESET_KG"] = PRESET_SHORT_CODES[preset]
        stage2_gdf["LUAS_HA"] = (stage2_gdf.geometry.area / 10_000.0).round(4)
        stage2_gdf["CATATAN_QA"] = notes

        # Stage 3 (Optional): Overlay with separate Administrative Boundary layer, or full-extent 'Tidak Ada'
        if admin_metric is not None:
            if include_non_kg:
                # IDENTITY(admin_boundary, karst_gambut_pl): preserves 100% of administrative area (no holes)
                adm_ov = gpd.overlay(admin_metric, stage2_gdf, how="identity", keep_geom_type=True)
                adm_ov, _ = validate_and_fix_geometries(adm_ov, layer_name="Overlay Batas Administrasi", polygons_only=True)
                slv = adm_ov.geometry.area < 1.0
                if slv.any():
                    adm_ov = adm_ov.loc[~slv].copy().reset_index(drop=True)
                no_kg_mask = adm_ov["KLS_KG_LBL"].isna()
                if no_kg_mask.any():
                    adm_ov.loc[no_kg_mask, "KLS_KG_LBL"] = "Tidak Ada"
                    adm_ov.loc[no_kg_mask, "PL_SRC"] = "non_kg"
                    adm_ov.loc[no_kg_mask, "PRESET_KG"] = PRESET_SHORT_CODES[preset]
                    adm_ov.loc[no_kg_mask, "CATATAN_QA"] = "Tidak Ada (Non-Karst/Gambut)"
                adm_ov["LUAS_HA"] = (adm_ov.geometry.area / 10_000.0).round(4)
                stage2_gdf = adm_ov
                qa_items.append(
                    {
                        "kategori": "Overlay Batas Administrasi (Peta Utuh)",
                        "tingkat": "INFO",
                        "jumlah_fitur": int(no_kg_mask.sum()),
                        "deskripsi": (
                            f"Di-overlay dengan batas administrasi '{admin_path}' (kolom={primary_admin_col}): "
                            f"{int(no_kg_mask.sum())} poligon di luar karst/gambut diberi keterangan 'Tidak Ada'."
                        ),
                        "detail": admin_path,
                    }
                )
            else:
                adm_ov = gpd.overlay(stage2_gdf, admin_metric, how="intersection", keep_geom_type=True)
                adm_ov, _ = validate_and_fix_geometries(adm_ov, layer_name="Overlay Batas Administrasi", polygons_only=True)
                slv = adm_ov.geometry.area < 1.0
                if slv.any():
                    adm_ov = adm_ov.loc[~slv].copy().reset_index(drop=True)
                adm_ov["LUAS_HA"] = (adm_ov.geometry.area / 10_000.0).round(4)
                stage2_gdf = adm_ov
                qa_items.append(
                    {
                        "kategori": "Overlay Batas Administrasi",
                        "tingkat": "INFO",
                        "jumlah_fitur": len(stage2_gdf),
                        "deskripsi": f"Hasil Karst-Gambut dipotong dan diberi atribut batas administrasi dari '{admin_path}'.",
                        "detail": admin_path,
                    }
                )
        elif include_non_kg:
            non_kg_keep = ["KBA_250"] + carried_admin_cols + ["geometry"]
            non_kg_src = eko_metric.loc[~kg_mask, non_kg_keep].copy().reset_index(drop=True)
            if not non_kg_src.empty:
                non_kg_src["PL_RAW"] = None
                non_kg_src["PL_NORM"] = None
                non_kg_src["PL_SRC"] = "non_kg"
                non_kg_src["KLS_KG"] = pd.Series([None] * len(non_kg_src), dtype="float64")
                non_kg_src["KLS_KG_LBL"] = "Tidak Ada"
                non_kg_src["PRESET_KG"] = PRESET_SHORT_CODES[preset]
                non_kg_src["LUAS_HA"] = (non_kg_src.geometry.area / 10_000.0).round(4)
                non_kg_src["CATATAN_QA"] = "Tidak Ada (Non-Karst/Gambut)"
                non_kg_ha = float(non_kg_src["LUAS_HA"].sum())
                stage2_gdf = gpd.GeoDataFrame(
                    pd.concat([stage2_gdf, non_kg_src], ignore_index=True),
                    geometry="geometry",
                    crs=f"EPSG:{metric_crs.epsg}",
                )
                qa_items.append(
                    {
                        "kategori": "Area Non-Karst/Gambut Disertakan ('Tidak Ada')",
                        "tingkat": "INFO",
                        "jumlah_fitur": len(non_kg_src),
                        "deskripsi": (
                            f"Opsi peta utuh aktif: {len(non_kg_src)} poligon non-karst/gambut "
                            f"({non_kg_ha:.2f} ha) disertakan dengan KLS_KG_LBL='Tidak Ada' dan KLS_KG kosong."
                        ),
                        "detail": "include_non_kg=True",
                    }
                )

        # Save Stage 2 into GeoPackage as well
        export_geopackage(stage2_gdf, gpkg_path, layer_name="Karst Gambut PL")
        intermediate_files["Karst Gambut PL (GPKG)"] = str(gpkg_path)

    # Export final Shapefile ("Karst Gambut PL", <=10 char fields)
    admin_out_cols = [c for c in admin_cols_active if c in stage2_gdf.columns]
    shp_cols = admin_out_cols + ["KBA_250", "PL_RAW", "PL_NORM", "KLS_KG", "KLS_KG_LBL", "PRESET_KG", "LUAS_HA", "CATATAN_QA", "geometry"]
    shp_gdf = stage2_gdf[shp_cols].copy()
    explicit_map = {c: c[:10] for c in admin_out_cols}
    explicit_map.update(
        {
            "KBA_250": "KBA_250",
            "PL_RAW": "PL_RAW",
            "PL_NORM": "PL_NORM",
            "KLS_KG": "KLS_KG",
            "KLS_KG_LBL": "KLS_KG_LBL",
            "PRESET_KG": "PRESET_KG",
            "LUAS_HA": "LUAS_HA",
            "CATATAN_QA": "CATATAN_QA",
        }
    )
    shp_path, field_mapping = export_shapefile(shp_gdf, run_dir, "Karst Gambut PL", explicit_field_mapping=explicit_map)

    # Preview GeoJSON in EPSG:4326 with full calculation trace for map popups
    preview_path = run_dir / "preview.geojson"
    if stage2_gdf.empty:
        preview_geojson = {
            "type": "FeatureCollection",
            "features": [],
            "_meta": {"total_features": 0, "shown_features": 0, "truncated": False},
        }
    else:
        preview_geojson = build_preview_geojson(
            stage2_gdf,
            max_features=4000,
            keep_columns=admin_out_cols + ["KBA_250", "PL_RAW", "PL_NORM", "PL_SRC", "KLS_KG", "KLS_KG_LBL", "PRESET_KG", "LUAS_HA", "CATATAN_QA"],
        )
    preview_path.write_text(json.dumps(preview_geojson, ensure_ascii=False), encoding="utf-8")

    # Summary & Excel Report (4 sheets + optional 'Rekap per Wilayah' when admin column exists)
    rekap_df, summary_rows = _build_rekap_df(stage2_gdf)
    extra_sheets: dict[str, pd.DataFrame] | None = None
    if primary_admin_col and primary_admin_col in stage2_gdf.columns:
        admin_rekap_df = _build_admin_rekap_df(stage2_gdf, primary_admin_col)
        if not admin_rekap_df.empty:
            extra_sheets = {"Rekap per Wilayah": admin_rekap_df}
    excel_path = run_dir / f"Laporan_IKG_{run_id}.xlsx"

    params_rows = [
        {"parameter": "Modul", "nilai": "IKG (Indikator Sebaran Karst dan Gambut)"},
        {"parameter": "Run ID", "nilai": run_id},
        {"parameter": "Waktu Jalankan", "nilai": datetime.now().isoformat(timespec="seconds")},
        {"parameter": "Versi Lookup (SHA-256)", "nilai": snap.version_hash},
        {"parameter": "Input Ekoregion", "nilai": f"{ekoregion_path} (layer={eko_layer or 'default'}, kolom={actual_kba_col})"},
        {"parameter": "Input Penutupan Lahan", "nilai": f"{pl_path} (layer={pl_layer or 'default'}, kolom={actual_pl_col})"},
        {"parameter": "Mode PL Terdeteksi", "nilai": pl_mode},
        {"parameter": "CRS Perhitungan Luas", "nilai": f"{metric_crs.label} — {metric_crs.reason}"},
        {"parameter": "CRS Tampilan Peta", "nilai": "EPSG:4326"},
        {"parameter": "Jumlah Kelas Karst/Gambut Dipilih", "nilai": len(selected_classes)},
        {"parameter": "Daftar Kelas Karst/Gambut", "nilai": "; ".join(selected_classes)},
        {"parameter": "Jumlah Poligon Tahap 1 (Sebaran Karst Gambut)", "nilai": len(stage1_gdf)},
        {"parameter": "Jumlah Poligon Tahap 2 (Karst Gambut PL)", "nilai": len(stage2_gdf)},
        {"parameter": "Preset Skor KLS_KG", "nilai": PRESET_LABELS[preset]},
        {"parameter": "Layer Batas Administrasi", "nilai": admin_path or ("Atribut ekoregion: " + ", ".join(admin_out_cols) if admin_out_cols else "Tidak dipakai")},
        {"parameter": "Kolom Rekap Wilayah", "nilai": primary_admin_col or "-"},
        {"parameter": "Sertakan Area Non-Karst/Gambut ('Tidak Ada')", "nilai": "YA" if include_non_kg else "TIDAK (Standar Juknis)"},
        {"parameter": "Catatan Konflik Dokumen #1", "nilai": conflict_msg},
        {"parameter": "Output Shapefile", "nilai": shp_path.name},
        {"parameter": "Pemetaan Field Shapefile (<=10 char)", "nilai": json.dumps(field_mapping, ensure_ascii=False)},
    ]

    lookup_tables = {
        "Kelas Karst-Gambut Terpilih": pd.DataFrame({"kba_250": selected_classes}),
        "Skor KLS_KG per Penutupan Lahan": active_lookup_df,
        "Alias Penutupan Lahan": snap.pl_aliases_df,
        "Mapping Kode Numerik PL": snap.pl_kode_df,
    }
    export_excel_report(
        out_path=excel_path,
        rekap_df=rekap_df,
        lookup_tables=lookup_tables,
        params_rows=params_rows,
        qa_items=qa_items,
        extra_sheets=extra_sheets,
    )

    result = ModuleResult(
        module="ikg",
        run_id=run_id,
        status="success",
        created_at=datetime.now().isoformat(timespec="seconds"),
        output_dir=str(run_dir),
        shapefile_path=str(shp_path),
        excel_path=str(excel_path),
        preview_geojson_path=str(preview_path),
        intermediate_files=intermediate_files,
        summary_table=summary_rows,
        qa_report=qa_items,
        crs_info=metric_crs.to_dict(),
        field_mapping=field_mapping,
        lookup_version=snap.version_hash,
        params={
            "ekoregion_path": ekoregion_path,
            "ekoregion_layer": eko_layer,
            "kba_col": actual_kba_col,
            "pl_path": pl_path,
            "pl_layer": pl_layer,
            "pl_col": actual_pl_col,
            "detected_pl_mode": pl_mode,
            "preset": preset,
            "selected_kba_classes": selected_classes,
            "custom_scores": custom_scores,
            "save_stage1_shp": save_stage1_shp,
            "include_non_kg": include_non_kg,
            "admin_path": admin_path,
            "admin_col": primary_admin_col,
        },
        warnings=warnings,
    )
    result.save_metadata()
    return result


class IKGModule:
    """Uniform AnalysisModule implementation for Modul IKG."""

    name = "ikg"

    def run(self, params: dict) -> ModuleResult:
        return run_ikg(params)
