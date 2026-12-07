"""Spatial analysis engine for Modul BCPI (Indeks Kontribusi Keanekaragaman Hayati).

Reference: Petunjuk Teknis Penyusunan D3TLH Nasional 2025, printed pp. 22-25 (PDF pp. 32-35).
Computes 4 ecosystem services:
  - PGA (Pengaturan Air):                0.28 * Sba + 0.12 * Sveg + 0.60 * Spl
  - PPK (Penyerap & Penyimpan Karbon):   0.20 * Sba + 0.20 * Sveg + 0.60 * Spl
  - PGN (Penyedia Pangan):               0.28 * Sba + 0.12 * Sveg + 0.60 * Spl_pulau
  - PHK (Pendukung Habitat & Kehati):    0.24 * Sba + 0.16 * Sveg + 0.60 * Spl
    with special criteria override to 5.0 recorded in KK_PHK:
      (a) inside homerange / KBA / IBA / areal preservasi AND PL is forest or plantation
          (Hutan Tanaman toggle default OFF)
      (b) Savana/ Padang Rumput on Bali_Nusra or Papua
      (c) Tubuh Air (Badan Air)
Composite:
  KONTRIBUSI = (PGA + PPK + PGN + PHK) / 4
  KLS_KONTRI = 5 classes (Tabel 2-2 fixed ranges with inclusive upper bounds <=, default)
Output shapefile: KONTRIBUSI_KEHATI (.shp/.dbf/.shx/.prj/.cpg) + 4-sheet Excel report.
"""

from __future__ import annotations

from datetime import datetime
import json
import re

import geopandas as gpd
import pandas as pd

from core.classify import BCPI_CLASS_RULES, classify_value
from core.crs import choose_metric_crs, require_crs
from core.export import export_excel_report, export_geopackage, export_shapefile
from core.io import build_preview_geojson, read_vector
from core.lookup import PULAU_LIST, LookupSnapshot, load_lookup_snapshot
from core.module_base import ModuleResult, create_run_dir
from core.normalize import clean_label, match_text_lookup, normalize_pl_series
from core.validation import resolve_required_columns, validate_and_fix_geometries

# Service weights (Wba, Wveg, Wpl) per D3TLH 2025 printed pp. 22-23
WEIGHTS: dict[str, tuple[float, float, float]] = {
    "PGA": (0.28, 0.12, 0.60),
    "PPK": (0.20, 0.20, 0.60),
    "PGN": (0.28, 0.12, 0.60),
    "PHK": (0.24, 0.16, 0.60),
}

# Natural forest + plantation classes eligible for PHK special rule (a)
PHK_RULE_A_BASE_PL: set[str] = {
    "Hutan Lahan Kering Primer",
    "Hutan Lahan Kering Sekunder",
    "Hutan Mangrove Primer",
    "Hutan Mangrove Sekunder",
    "Hutan Rawa Primer",
    "Hutan Rawa Sekunder",
    "Perkebunan",
}

CLASS_MODE_FIXED = "fixed_tabel_2_2"
CLASS_MODE_NATURAL_BREAKS = "natural_breaks_jenks"
CLASS_MODE_LABELS = {
    CLASS_MODE_FIXED: "Rentang Tetap Tabel 2-2 & Query ArcGIS (<=1.8, <=2.6, <=3.4, <=4.2, >4.2) [Default]",
    CLASS_MODE_NATURAL_BREAKS: "Natural Breaks (Fisher-Jenks 5 Kelas dari Distribusi Data)",
}

OVERLAY_MODES = {
    "union": "Union (sesuai dokumen; area tak bertampalan dipertahankan untuk QA)",
    "intersection": "Intersection (hanya area bertampalan Ekoregion x PL)",
}

PULAU_ALIASES: dict[str, str] = {
    "sumatera": "Sumatera",
    "sumatra": "Sumatera",
    "jawa": "Jawa",
    "java": "Jawa",
    "kalimantan": "Kalimantan",
    "bali_nusra": "Bali_Nusra",
    "bali nusra": "Bali_Nusra",
    "bali-nusra": "Bali_Nusra",
    "bali-nusa tenggara": "Bali_Nusra",
    "bali nusa tenggara": "Bali_Nusra",
    "bali dan nusa tenggara": "Bali_Nusra",
    "nusa tenggara": "Bali_Nusra",
    "bali": "Bali_Nusra",
    "maluku": "Maluku",
    "sulawesi": "Sulawesi",
    "papua": "Papua",
}


def _normalize_pulau_name(value) -> str | None:
    text = clean_label(value)
    if not text:
        return None
    if text in PULAU_LIST:
        return text
    key = re.sub(r"\s+", " ", text.lower())
    return PULAU_ALIASES.get(key)


def _jenks_5_rules(values: list[float]) -> tuple[list[tuple[float | None, float | None, str, int]], str | None]:
    """Compute exact 1D Fisher-Jenks 5-class breaks with inclusive upper bounds (<=).

    Falls back to fixed Tabel 2-2 rules if fewer than 5 unique values exist.
    """
    unique_vals = sorted({round(float(v), 6) for v in values if v is not None and not pd.isna(v)})
    k = 5
    if len(unique_vals) < k:
        return (
            BCPI_CLASS_RULES,
            f"Nilai BCPI unik hanya {len(unique_vals)} (<5), sehingga Natural Breaks fallback ke rentang tetap Tabel 2-2.",
        )

    # Exact Fisher-Jenks DP on sorted data (capped at unique values if very large)
    data = sorted(round(float(v), 6) for v in values if v is not None and not pd.isna(v))
    if len(data) > 600:
        data = unique_vals
    n = len(data)

    # Prefix sums for O(1) within-class variance computation
    pref = [0.0] * (n + 1)
    pref2 = [0.0] * (n + 1)
    for i, x in enumerate(data):
        pref[i + 1] = pref[i] + x
        pref2[i + 1] = pref2[i] + x * x

    def ssd(a: int, b: int) -> float:
        cnt = b - a
        s = pref[b] - pref[a]
        s2 = pref2[b] - pref2[a]
        return max(0.0, s2 - (s * s) / cnt)

    inf = float("inf")
    dp = [[inf] * (n + 1) for _ in range(k + 1)]
    back = [[0] * (n + 1) for _ in range(k + 1)]
    for j in range(1, n + 1):
        dp[1][j] = ssd(0, j)

    for c in range(2, k + 1):
        for j in range(c, n + 1):
            best_val = inf
            best_idx = c - 1
            for i in range(c - 1, j):
                cand = dp[c - 1][i] + ssd(i, j)
                if cand < best_val:
                    best_val = cand
                    best_idx = i
            dp[c][j] = best_val
            back[c][j] = best_idx

    # Reconstruct 4 upper boundaries
    cuts: list[int] = []
    idx = n
    for c in range(k, 1, -1):
        idx = back[c][idx]
        cuts.append(idx)
    cuts.reverse()
    bounds = [data[c - 1] for c in cuts]

    labels = ["Sangat Rendah", "Rendah", "Sedang", "Tinggi", "Sangat Tinggi"]
    rules: list[tuple[float | None, float | None, str, int]] = [
        (None, bounds[0], labels[0], 1),
        (bounds[0], bounds[1], labels[1], 2),
        (bounds[1], bounds[2], labels[2], 3),
        (bounds[2], bounds[3], labels[3], 4),
        (bounds[3], None, labels[4], 5),
    ]
    return rules, None


def _build_score_dicts(snap: LookupSnapshot) -> tuple[dict, dict, dict, dict]:
    """Convert lookup DataFrames into fast nested dicts keyed by canonical label."""
    kba_scores: dict[str, dict[str, float]] = {}
    for _, row in snap.kba_df.iterrows():
        key = clean_label(row["kba_250"])
        if key:
            kba_scores[key] = {s: float(row[s]) for s in ("PGA", "PPK", "PGN", "PHK")}

    kva_scores: dict[str, dict[str, float]] = {}
    for _, row in snap.kva_df.iterrows():
        key = clean_label(row["vga_250"])
        if key:
            kva_scores[key] = {s: float(row[s]) for s in ("PGA", "PPK", "PGN", "PHK")}

    pl_jasa_scores: dict[str, dict[str, float]] = {}
    for _, row in snap.pl_jasa_df.iterrows():
        key = clean_label(row["pl"])
        if key:
            # PYA (Penyedia Air) is deliberately ignored per Konflik #3
            pl_jasa_scores[key] = {s: float(row[s]) for s in ("PGA", "PPK", "PHK")}

    pl_pgn_scores: dict[str, dict[str, float]] = {}
    for _, row in snap.pl_pgn_df.iterrows():
        key = clean_label(row["pl"])
        if key:
            pl_pgn_scores[key] = {pulau: float(row[pulau]) for pulau in PULAU_LIST}

    return kba_scores, kva_scores, pl_jasa_scores, pl_pgn_scores


def _build_rekap_df(gdf: gpd.GeoDataFrame) -> tuple[pd.DataFrame, list[dict]]:
    """Aggregate area (ha), polygon count, and percentage per KLS_KONTRI class."""
    total_area = float(gdf["LUAS_HA"].sum()) if not gdf.empty else 0.0
    total_count = int(len(gdf))

    ordered_classes = [
        (1, "Sangat Rendah"),
        (2, "Rendah"),
        (3, "Sedang"),
        (4, "Tinggi"),
        (5, "Sangat Tinggi"),
    ]
    rows: list[dict] = []
    for score_num, label in ordered_classes:
        sub = gdf.loc[gdf["KLS_KONTRI"] == label] if not gdf.empty else gdf
        area_ha = float(sub["LUAS_HA"].sum()) if not sub.empty else 0.0
        cnt = int(len(sub))
        pct = (area_ha / total_area * 100.0) if total_area > 0 else 0.0
        rows.append(
            {
                "Skor Kelas": score_num,
                "Kelas BCPI (KLS_KONTRI)": label,
                "Jumlah Poligon": cnt,
                "Luas (ha)": round(area_ha, 4),
                "Persen (%)": round(pct, 2),
            }
        )

    unscored = gdf.loc[gdf["KONTRIBUSI"].isna()] if not gdf.empty else gdf
    if not unscored.empty:
        u_area = float(unscored["LUAS_HA"].sum())
        u_pct = (u_area / total_area * 100.0) if total_area > 0 else 0.0
        rows.append(
            {
                "Skor Kelas": None,
                "Kelas BCPI (KLS_KONTRI)": "Tidak Dievaluasi / Tanpa Skor",
                "Jumlah Poligon": int(len(unscored)),
                "Luas (ha)": round(u_area, 4),
                "Persen (%)": round(u_pct, 2),
            }
        )

    rows.append(
        {
            "Skor Kelas": None,
            "Kelas BCPI (KLS_KONTRI)": "TOTAL",
            "Jumlah Poligon": total_count,
            "Luas (ha)": round(total_area, 4),
            "Persen (%)": 100.0 if total_area > 0 else 0.0,
        }
    )
    return pd.DataFrame(rows), rows


def run_bcpi(params: dict) -> ModuleResult:
    """Execute Modul BCPI end-to-end and write isolated outputs to output/bcpi/<run_id>/."""
    ekoregion_path = str(params.get("ekoregion_path", "")).strip()
    pl_path = str(params.get("pl_path", "")).strip()
    if not ekoregion_path or not pl_path:
        raise ValueError("Parameter 'ekoregion_path' dan 'pl_path' wajib diisi.")

    eko_layer = params.get("ekoregion_layer") or None
    pl_layer = params.get("pl_layer") or None
    kba_col_req = str(params.get("kba_col") or "KBA_250").strip()
    vga_col_req = str(params.get("vga_col") or "VGA_250").strip()
    pl_col_req = str(params.get("pl_col") or "").strip()

    year_raw = re.sub(r"[^0-9]", "", str(params.get("year_suffix") or "23"))
    year_suffix = year_raw[-2:] if len(year_raw) >= 2 else (year_raw or "23")

    pulau_path = str(params.get("pulau_path") or "").strip() or None
    pulau_layer = params.get("pulau_layer") or None
    pulau_col_req = str(params.get("pulau_col") or "").strip() or None
    manual_pulau_raw = str(params.get("pulau") or "").strip()
    manual_pulau = _normalize_pulau_name(manual_pulau_raw) if manual_pulau_raw else None

    if not pulau_path and not manual_pulau:
        raise ValueError(
            "Pilihan pulau (parameter 'pulau') wajib diisi jika layer pulau opsional tidak digunakan. "
            f"Pilihan valid: {', '.join(PULAU_LIST)}"
        )
    if manual_pulau_raw and not manual_pulau:
        raise ValueError(
            f"Nama pulau '{manual_pulau_raw}' tidak dikenal. Pilihan valid: {', '.join(PULAU_LIST)}"
        )

    phk_support_paths = [str(p).strip() for p in (params.get("phk_support_paths") or []) if str(p).strip()]
    include_hutan_tanaman = bool(params.get("include_hutan_tanaman", False))
    classification_mode = str(params.get("classification_mode") or CLASS_MODE_FIXED).strip()
    if classification_mode not in CLASS_MODE_LABELS:
        raise ValueError(f"Mode klasifikasi tidak valid: '{classification_mode}'.")

    overlay_mode = str(params.get("overlay_mode") or "union").strip().lower()
    if overlay_mode not in OVERLAY_MODES:
        raise ValueError(f"Mode overlay tidak valid: '{overlay_mode}'. Pilih 'union' atau 'intersection'.")

    save_service_layers = bool(params.get("save_service_layers", False))

    snap = load_lookup_snapshot()
    kba_scores, kva_scores, pl_jasa_scores, pl_pgn_scores = _build_score_dicts(snap)

    # Read read-only inputs
    eko_raw = read_vector(ekoregion_path, layer=eko_layer)
    pl_raw = read_vector(pl_path, layer=pl_layer)
    require_crs(eko_raw, ekoregion_path)
    require_crs(pl_raw, pl_path)

    eko_gdf, eko_geom_qa = validate_and_fix_geometries(eko_raw, layer_name=ekoregion_path, polygons_only=True)
    pl_gdf, pl_geom_qa = validate_and_fix_geometries(pl_raw, layer_name=pl_path, polygons_only=True)

    eko_cols = resolve_required_columns(eko_gdf, [kba_col_req, vga_col_req], layer_name=ekoregion_path)
    actual_kba_col = eko_cols[kba_col_req]
    actual_vga_col = eko_cols[vga_col_req]

    if pl_col_req:
        pl_cols = resolve_required_columns(pl_gdf, [pl_col_req], layer_name=pl_path)
        actual_pl_col = pl_cols[pl_col_req]
    else:
        actual_pl_col = None
        for cand in (f"PL{year_suffix}", "PL", "PL23", "PL24", "PL_23", "PL_24", "PL2023_ID", "PL2024_ID"):
            hit = next((c for c in pl_gdf.columns if c.lower() == cand.lower()), None)
            if hit:
                actual_pl_col = hit
                break
        if not actual_pl_col:
            raise ValueError(
                f"Kolom penutupan lahan tidak ditentukan dan tidak ditemukan otomatis pada '{pl_path}'. "
                f"Kolom tersedia: {', '.join(c for c in pl_gdf.columns if c != pl_gdf.geometry.name)}"
            )

    # Select automatic metric CRS (UTM or EPSG:6933)
    metric_crs = choose_metric_crs(eko_gdf, layer_name=ekoregion_path)
    eko_metric = (
        eko_gdf[[actual_kba_col, actual_vga_col, eko_gdf.geometry.name]]
        .rename(columns={actual_kba_col: "KBA_250", actual_vga_col: "VGA_250"})
        .to_crs(epsg=metric_crs.epsg)
    )
    pl_metric = (
        pl_gdf[[actual_pl_col, pl_gdf.geometry.name]]
        .rename(columns={actual_pl_col: "PL_RAW"})
        .to_crs(epsg=metric_crs.epsg)
    )

    qa_items: list[dict] = []
    warnings: list[str] = []

    for rep in (eko_geom_qa, pl_geom_qa):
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

    # Document conflict notices (#2, #3, #4)
    c2_msg = (
        f"Konflik Dokumen #2 (Typo Rumus hal. 22 & 24): 'PYP'/'PPP_23' pada dokumen dibakukan menjadi "
        f"PGA_{year_suffix}, PPK_{year_suffix}, PGN_{year_suffix}, dan PHK_{year_suffix}."
    )
    c3_msg = (
        "Konflik Dokumen #3 (Lampiran 3 PYA): kolom 'PYA' (Penyedia Air) tidak dipakai dalam BCPI dan diabaikan; "
        "skor PL untuk PGN diambil dari tabel 7 pulau (lookup/lampiran3_pl_pgn_pulau.csv)."
    )
    c4_msg = (
        f"Konflik Dokumen #4 (Klasifikasi BCPI hal. 24-25): dokumen menyebut natural breaks namun Tabel 2-2 & query ArcGIS "
        f"memakai rentang tetap (batas atas inklusif <=). Mode aktif: {CLASS_MODE_LABELS[classification_mode]}."
    )
    warnings.extend([c2_msg, c3_msg, c4_msg])
    qa_items.append(
        {
            "kategori": "Konflik Dokumen #2-#4 (BCPI)",
            "tingkat": "INFO",
            "jumlah_fitur": 0,
            "deskripsi": f"{c2_msg} | {c3_msg} | {c4_msg}",
            "detail": classification_mode,
        }
    )

    # Step 1: Single overlay Ekoregion x PL (mathematically identical to union of 4 service layers)
    combined = gpd.overlay(eko_metric, pl_metric, how=overlay_mode, keep_geom_type=True)
    combined, ov_geom_qa = validate_and_fix_geometries(combined, layer_name="Overlay Ekoregion x PL", polygons_only=True)

    # Remove sub-1 m2 floating-point slivers produced by CRS reprojection during overlay
    sliver_mask = combined.geometry.area < 1.0
    sliver_count = int(sliver_mask.sum())
    if sliver_count > 0:
        sliver_ha = float(combined.loc[sliver_mask, "geometry"].area.sum() / 10_000.0)
        combined = combined.loc[~sliver_mask].copy().reset_index(drop=True)
        qa_items.append(
            {
                "kategori": "Pembersihan Micro-Sliver (<1 m2)",
                "tingkat": "INFO",
                "jumlah_fitur": sliver_count,
                "deskripsi": (
                    f"Dibersihkan {sliver_count} micro-sliver topologi pasca-overlay "
                    f"(luas total {sliver_ha:.6f} ha, artefak presisi proyeksi)."
                ),
                "detail": "area < 1 m2",
            }
        )

    if ov_geom_qa.invalid_repaired > 0 or ov_geom_qa.non_polygon_removed > 0:
        qa_items.append(
            {
                "kategori": "Pembersihan Sliver Overlay",
                "tingkat": "INFO",
                "jumlah_fitur": ov_geom_qa.invalid_repaired + ov_geom_qa.non_polygon_removed,
                "deskripsi": (
                    f"Pasca-overlay ({overlay_mode}): diperbaiki={ov_geom_qa.invalid_repaired}, "
                    f"non-poligon dihapus={ov_geom_qa.non_polygon_removed}."
                ),
                "detail": overlay_mode,
            }
        )

    # Step 2: Optional island polygon layer overlay (if provided)
    if pulau_path:
        pulau_raw = read_vector(pulau_path, layer=pulau_layer)
        require_crs(pulau_raw, pulau_path)
        pulau_gdf, p_qa = validate_and_fix_geometries(pulau_raw, layer_name=pulau_path, polygons_only=True)
        if p_qa.invalid_repaired > 0:
            qa_items.append(
                {
                    "kategori": "Perbaikan Geometri",
                    "tingkat": "INFO",
                    "jumlah_fitur": p_qa.invalid_repaired,
                    "deskripsi": f"Layer pulau '{pulau_path}': make_valid={p_qa.invalid_repaired}.",
                    "detail": pulau_path,
                }
            )
        if pulau_col_req:
            p_col = resolve_required_columns(pulau_gdf, [pulau_col_req], layer_name=pulau_path)[pulau_col_req]
        else:
            p_col = next(
                (c for c in pulau_gdf.columns if c.lower() in ("pulau", "island", "region", "wilayah", "nama_pulau")),
                None,
            )
            if not p_col:
                raise ValueError(f"Kolom pulau pada '{pulau_path}' tidak ditemukan. Harap tentukan 'pulau_col'.")
        pulau_metric = (
            pulau_gdf[[p_col, pulau_gdf.geometry.name]]
            .rename(columns={p_col: "PULAU_RAW"})
            .to_crs(epsg=metric_crs.epsg)
        )
        combined = gpd.overlay(combined, pulau_metric, how="identity", keep_geom_type=True)
        combined, _ = validate_and_fix_geometries(combined, layer_name="Overlay + Pulau", polygons_only=True)
        combined["PULAU"] = combined["PULAU_RAW"].apply(_normalize_pulau_name)
        if manual_pulau:
            missing_p_mask = combined["PULAU"].isna()
            if missing_p_mask.any():
                qa_items.append(
                    {
                        "kategori": "Pulau Fallback Manual",
                        "tingkat": "INFO",
                        "jumlah_fitur": int(missing_p_mask.sum()),
                        "deskripsi": (
                            f"Sebanyak {int(missing_p_mask.sum())} poligon berada di luar layer pulau / nama pulau tak dikenal; "
                            f"menggunakan fallback manual '{manual_pulau}'."
                        ),
                        "detail": manual_pulau,
                    }
                )
                combined.loc[missing_p_mask, "PULAU"] = manual_pulau
        else:
            unmatched_p = int(combined["PULAU"].isna().sum())
            if unmatched_p > 0:
                qa_items.append(
                    {
                        "kategori": "Pulau Tidak Teridentifikasi",
                        "tingkat": "PERINGATAN",
                        "jumlah_fitur": unmatched_p,
                        "deskripsi": "Poligon tidak cocok dengan 7 pulau Lampiran 3 sehingga skor PGN kosong.",
                        "detail": pulau_path,
                    }
                )
    else:
        combined["PULAU"] = manual_pulau

    # Step 3: Optional PHK support layer(s) for Kriteria Khusus PHK (a)
    has_phk_support = len(phk_support_paths) > 0
    if has_phk_support:
        support_frames: list[gpd.GeoDataFrame] = []
        for sp in phk_support_paths:
            sgdf = read_vector(sp)
            require_crs(sgdf, sp)
            sgdf, sqa = validate_and_fix_geometries(sgdf, layer_name=sp, polygons_only=True)
            if sqa.invalid_repaired > 0:
                qa_items.append(
                    {
                        "kategori": "Perbaikan Geometri",
                        "tingkat": "INFO",
                        "jumlah_fitur": sqa.invalid_repaired,
                        "deskripsi": f"Layer pendukung PHK '{sp}': make_valid={sqa.invalid_repaired}.",
                        "detail": sp,
                    }
                )
            support_frames.append(sgdf[[sgdf.geometry.name]].to_crs(epsg=metric_crs.epsg))

        merged_support = gpd.GeoDataFrame(
            pd.concat(support_frames, ignore_index=True),
            geometry="geometry",
            crs=f"EPSG:{metric_crs.epsg}",
        )
        dissolved_geom = merged_support.geometry.union_all()
        support_mask_gdf = gpd.GeoDataFrame({"_IN_PHK_SUP": [1]}, geometry=[dissolved_geom], crs=f"EPSG:{metric_crs.epsg}")
        combined = gpd.overlay(combined, support_mask_gdf, how="identity", keep_geom_type=True)
        combined, _ = validate_and_fix_geometries(combined, layer_name="Overlay + PHK Support", polygons_only=True)
        combined["_IN_PHK_SUP"] = combined["_IN_PHK_SUP"].fillna(0).astype(int) == 1
    else:
        combined["_IN_PHK_SUP"] = False
        phk_a_warn = (
            "Kriteria Khusus PHK (a) — homerange satwa dilindungi/KBA/IBA/areal preservasi: "
            "TIDAK DIEVALUASI karena layer pendukung belum diunggah/dipilih (ditandai pada field KK_PHK)."
        )
        warnings.append(phk_a_warn)
        qa_items.append(
            {
                "kategori": "Kriteria Khusus PHK (a) Tidak Dievaluasi",
                "tingkat": "PERINGATAN",
                "jumlah_fitur": len(combined),
                "deskripsi": phk_a_warn,
                "detail": "KK_PHK",
            }
        )

    # Step 4: Match KBA_250, VGA_250, and normalize PL (auto-detect name vs code + alias)
    kba_matched, kba_unknown, kba_empty = match_text_lookup(combined["KBA_250"], set(kba_scores.keys()))
    kva_matched, kva_unknown, kva_empty = match_text_lookup(combined["VGA_250"], set(kva_scores.keys()))
    pl_norm_res = normalize_pl_series(
        combined["PL_RAW"],
        canonical_pl_set=snap.canonical_pl_set,
        alias_map=snap.alias_map,
        code_map=snap.code_map,
    )

    if kba_empty > 0:
        qa_items.append(
            {
                "kategori": "KBA_250 Kosong",
                "tingkat": "PERINGATAN",
                "jumlah_fitur": kba_empty,
                "deskripsi": "Terdapat poligon dengan nilai KBA_250 kosong/di luar cakupan ekoregion (skor tidak diisi nol).",
                "detail": "KBA_250",
            }
        )
    for unk, cnt in sorted(kba_unknown.items()):
        qa_items.append(
            {
                "kategori": "Kelas KBA_250 Tidak Dikenal",
                "tingkat": "PERINGATAN",
                "jumlah_fitur": cnt,
                "deskripsi": f"KBA_250 '{unk}' tidak ditemukan di lookup/lampiran1_kba.csv. Poligon dipertahankan dengan skor kosong.",
                "detail": unk,
            }
        )
    if kva_empty > 0:
        qa_items.append(
            {
                "kategori": "VGA_250 Kosong",
                "tingkat": "PERINGATAN",
                "jumlah_fitur": kva_empty,
                "deskripsi": "Terdapat poligon dengan nilai VGA_250 kosong/di luar cakupan ekoregion (skor tidak diisi nol).",
                "detail": "VGA_250",
            }
        )
    for unk, cnt in sorted(kva_unknown.items()):
        qa_items.append(
            {
                "kategori": "Kelas VGA_250 Tidak Dikenal",
                "tingkat": "PERINGATAN",
                "jumlah_fitur": cnt,
                "deskripsi": f"VGA_250 '{unk}' tidak ditemukan di lookup/lampiran2_kva.csv. Poligon dipertahankan dengan skor kosong.",
                "detail": unk,
            }
        )

    qa_items.extend(pl_norm_res.to_qa_items())
    if pl_norm_res.alias_hits:
        qa_items.append(
            {
                "kategori": "Normalisasi Alias PL",
                "tingkat": "INFO",
                "jumlah_fitur": sum(pl_norm_res.alias_hits.values()),
                "deskripsi": "Alias PL dinormalisasi: " + "; ".join(f"{k} ({v})" for k, v in sorted(pl_norm_res.alias_hits.items())),
                "detail": "lookup/pl_aliases.csv",
            }
        )
    if pl_norm_res.code_hits:
        qa_items.append(
            {
                "kategori": "Konversi Kode Numerik PL",
                "tingkat": "INFO",
                "jumlah_fitur": sum(pl_norm_res.code_hits.values()),
                "deskripsi": "Kode PL dipetakan: " + "; ".join(f"{k} ({v})" for k, v in sorted(pl_norm_res.code_hits.items())),
                "detail": "lookup/pl_kode_mapping.csv",
            }
        )

    # Step 5: Compute 4 ecosystem services + PHK special rules + full calculation trace
    eligible_rule_a_pl = set(PHK_RULE_A_BASE_PL)
    if include_hutan_tanaman:
        eligible_rule_a_pl.add("Hutan Tanaman")

    pga_col = f"PGA_{year_suffix}"
    ppk_col = f"PPK_{year_suffix}"
    pgn_col = f"PGN_{year_suffix}"
    phk_col = f"PHK_{year_suffix}"
    pl_out_col = f"PL{year_suffix}"

    # Trace columns
    sba_pga_l, sveg_pga_l, spl_pga_l, pga_l = [], [], [], []
    sba_ppk_l, sveg_ppk_l, spl_ppk_l, ppk_l = [], [], [], []
    sba_pgn_l, sveg_pgn_l, spl_pgn_l, pgn_l = [], [], [], []
    sba_phk_l, sveg_phk_l, spl_phk_l, phk_base_l, phk_l = [], [], [], [], []
    kk_phk_l, bcpi_l, qa_note_l = [], [], []

    zero_score_pgn_hits = 0
    rule_a_hits = 0
    rule_b_hits = 0
    rule_c_hits = 0

    for kba_k, kva_k, pl_k, pulau_k, in_sup, pl_src, raw_pl in zip(
        kba_matched.tolist(),
        kva_matched.tolist(),
        pl_norm_res.normalized.tolist(),
        combined["PULAU"].tolist(),
        combined["_IN_PHK_SUP"].tolist(),
        pl_norm_res.source_kind.tolist(),
        combined["PL_RAW"].tolist(),
    ):
        kba_d = kba_scores.get(kba_k) if kba_k else None
        kva_d = kva_scores.get(kva_k) if kva_k else None
        pl_d = pl_jasa_scores.get(pl_k) if pl_k else None
        pgn_pl_d = pl_pgn_scores.get(pl_k) if pl_k else None

        # Lookup component scores
        sba_pga = kba_d["PGA"] if kba_d else None
        sveg_pga = kva_d["PGA"] if kva_d else None
        spl_pga = pl_d["PGA"] if pl_d else None

        sba_ppk = kba_d["PPK"] if kba_d else None
        sveg_ppk = kva_d["PPK"] if kva_d else None
        spl_ppk = pl_d["PPK"] if pl_d else None

        sba_pgn = kba_d["PGN"] if kba_d else None
        sveg_pgn = kva_d["PGN"] if kva_d else None
        spl_pgn = pgn_pl_d.get(pulau_k) if (pgn_pl_d and pulau_k) else None

        if spl_pgn is not None and spl_pgn == 0.0:
            zero_score_pgn_hits += 1

        sba_phk = kba_d["PHK"] if kba_d else None
        sveg_phk = kva_d["PHK"] if kva_d else None
        spl_phk = pl_d["PHK"] if pl_d else None

        def _weighted(w_ba: float, w_veg: float, w_pl: float, a, b, c) -> float | None:
            if a is None or b is None or c is None:
                return None
            return round(w_ba * a + w_veg * b + w_pl * c, 6)

        pga_v = _weighted(*WEIGHTS["PGA"], sba_pga, sveg_pga, spl_pga)
        ppk_v = _weighted(*WEIGHTS["PPK"], sba_ppk, sveg_ppk, spl_ppk)
        pgn_v = _weighted(*WEIGHTS["PGN"], sba_pgn, sveg_pgn, spl_pgn)
        phk_base = _weighted(*WEIGHTS["PHK"], sba_phk, sveg_phk, spl_phk)

        # Evaluate PHK Special Rules (a, b, c)
        applied_rules: list[str] = []
        override_to_5 = False

        if not has_phk_support:
            applied_rules.append("a:tidak dievaluasi")
        elif in_sup and pl_k in eligible_rule_a_pl:
            applied_rules.append("a:homerange/KBA/IBA/preservasi")
            override_to_5 = True
            rule_a_hits += 1

        if pl_k == "Savana/ Padang Rumput" and pulau_k in {"Bali_Nusra", "Papua"}:
            applied_rules.append(f"b:savana_{pulau_k}")
            override_to_5 = True
            rule_b_hits += 1

        if pl_k == "Tubuh Air":
            applied_rules.append("c:tubuh_air")
            override_to_5 = True
            rule_c_hits += 1

        phk_v = 5.0 if override_to_5 else phk_base
        kk_label = "; ".join(applied_rules) if applied_rules else "Tidak berlaku"

        # Composite BCPI = (PGA + PPK + PGN + PHK) / 4 (only when all 4 services exist)
        if None in (pga_v, ppk_v, pgn_v, phk_v):
            bcpi_v = None
        else:
            bcpi_v = round((pga_v + ppk_v + pgn_v + phk_v) / 4.0, 6)

        # Feature-level QA note
        f_notes: list[str] = []
        if kba_k is None:
            f_notes.append("KBA_250 tak dikenal/kosong")
        if kva_k is None:
            f_notes.append("VGA_250 tak dikenal/kosong")
        if pl_k is None:
            f_notes.append(f"PL '{clean_label(raw_pl)}' ({pl_src})")
        if pulau_k is None:
            f_notes.append("Pulau kosong")
        if spl_pgn == 0.0:
            f_notes.append("Anomali PDF: Spl PGN=0 (Transmigrasi Jawa)")
        qa_note = "; ".join(f_notes) if f_notes else "OK"

        sba_pga_l.append(sba_pga)
        sveg_pga_l.append(sveg_pga)
        spl_pga_l.append(spl_pga)
        pga_l.append(pga_v)

        sba_ppk_l.append(sba_ppk)
        sveg_ppk_l.append(sveg_ppk)
        spl_ppk_l.append(spl_ppk)
        ppk_l.append(ppk_v)

        sba_pgn_l.append(sba_pgn)
        sveg_pgn_l.append(sveg_pgn)
        spl_pgn_l.append(spl_pgn)
        pgn_l.append(pgn_v)

        sba_phk_l.append(sba_phk)
        sveg_phk_l.append(sveg_phk)
        spl_phk_l.append(spl_phk)
        phk_base_l.append(phk_base)
        phk_l.append(phk_v)

        kk_phk_l.append(kk_label)
        bcpi_l.append(bcpi_v)
        qa_note_l.append(qa_note)

    # Report Konflik #5 (Score 0 anomaly on Permukiman Transmigrasi Jawa)
    if zero_score_pgn_hits > 0:
        z_msg = (
            f"Konflik Dokumen #5 (Anomali Skor 0): terdapat {zero_score_pgn_hits} poligon "
            "'Permukiman Transmigrasi' di Pulau Jawa dengan skor PGN = 0 pada Lampiran 3 PDF. "
            "Nilai 0 dipertahankan sesuai dokumen tanpa diubah diam-diam."
        )
        warnings.append(z_msg)
        qa_items.append(
            {
                "kategori": "Konflik Dokumen #5 (Anomali Skor 0 PGN)",
                "tingkat": "PERINGATAN",
                "jumlah_fitur": zero_score_pgn_hits,
                "deskripsi": z_msg,
                "detail": "Permukiman Transmigrasi (Jawa) = 0",
            }
        )

    # Report PHK override summary
    if rule_a_hits or rule_b_hits or rule_c_hits:
        qa_items.append(
            {
                "kategori": "Override Kriteria Khusus PHK (=5)",
                "tingkat": "INFO",
                "jumlah_fitur": rule_a_hits + rule_b_hits + rule_c_hits,
                "deskripsi": (
                    f"Override PHK=5 diterapkan: aturan (a)={rule_a_hits} fitur, "
                    f"aturan (b) Savana Bali-Nusra/Papua={rule_b_hits} fitur, "
                    f"aturan (c) Tubuh Air={rule_c_hits} fitur."
                ),
                "detail": f"include_hutan_tanaman={include_hutan_tanaman}",
            }
        )

    # Step 6: Classify KONTRIBUSI -> KLS_KONTRI
    active_rules = BCPI_CLASS_RULES
    if classification_mode == CLASS_MODE_NATURAL_BREAKS:
        active_rules, fb_warn = _jenks_5_rules(bcpi_l)
        if fb_warn:
            warnings.append(fb_warn)
            qa_items.append(
                {
                    "kategori": "Fallback Klasifikasi Natural Breaks",
                    "tingkat": "INFO",
                    "jumlah_fitur": 0,
                    "deskripsi": fb_warn,
                    "detail": CLASS_MODE_NATURAL_BREAKS,
                }
            )

    kls_kontri_l: list[str] = []
    for val in bcpi_l:
        if val is None:
            kls_kontri_l.append("Tidak Dievaluasi / Tanpa Skor")
        else:
            lbl, _ = classify_value(round(val, 10), rules=active_rules)
            kls_kontri_l.append(lbl or "Tidak Dievaluasi / Tanpa Skor")

    # Assemble full-attribute result GeoDataFrame
    res_gdf = combined[["KBA_250", "VGA_250", "PULAU", "geometry"]].copy()
    res_gdf["PL_RAW"] = combined["PL_RAW"].apply(lambda v: clean_label(v) or None)
    res_gdf[pl_out_col] = pl_norm_res.normalized.values
    res_gdf["PL_SRC"] = pl_norm_res.source_kind.values

    res_gdf["SBA_PGA"] = sba_pga_l
    res_gdf["SVEG_PGA"] = sveg_pga_l
    res_gdf["SPL_PGA"] = spl_pga_l
    res_gdf[pga_col] = pd.Series(pga_l, index=res_gdf.index, dtype="float64")

    res_gdf["SBA_PPK"] = sba_ppk_l
    res_gdf["SVEG_PPK"] = sveg_ppk_l
    res_gdf["SPL_PPK"] = spl_ppk_l
    res_gdf[ppk_col] = pd.Series(ppk_l, index=res_gdf.index, dtype="float64")

    res_gdf["SBA_PGN"] = sba_pgn_l
    res_gdf["SVEG_PGN"] = sveg_pgn_l
    res_gdf["SPL_PGN"] = spl_pgn_l
    res_gdf[pgn_col] = pd.Series(pgn_l, index=res_gdf.index, dtype="float64")

    res_gdf["SBA_PHK"] = sba_phk_l
    res_gdf["SVEG_PHK"] = sveg_phk_l
    res_gdf["SPL_PHK"] = spl_phk_l
    res_gdf["PHK_BASE"] = pd.Series(phk_base_l, index=res_gdf.index, dtype="float64")
    res_gdf[phk_col] = pd.Series(phk_l, index=res_gdf.index, dtype="float64")
    res_gdf["KK_PHK"] = kk_phk_l

    res_gdf["KONTRIBUSI"] = pd.Series(bcpi_l, index=res_gdf.index, dtype="float64")
    res_gdf["KLS_KONTRI"] = kls_kontri_l
    res_gdf["LUAS_HA"] = (res_gdf.geometry.area / 10_000.0).round(4)
    res_gdf["CATATAN_QA"] = qa_note_l

    # Create isolated output/bcpi/<run_id>/ directory
    run_id, run_dir = create_run_dir("bcpi", run_id=params.get("run_id"))
    intermediate_files: dict[str, str] = {}
    gpkg_path = run_dir / "intermediate.gpkg"

    export_geopackage(res_gdf, gpkg_path, layer_name="KONTRIBUSI_KEHATI_FULL")
    intermediate_files["KONTRIBUSI_KEHATI Full Trace (GPKG)"] = str(gpkg_path)

    # Optional: save 4 intermediate ecosystem service layers for audit
    if save_service_layers:
        service_specs = [
            ("IJLH_PGA", ["KBA_250", "VGA_250", pl_out_col, "SBA_PGA", "SVEG_PGA", "SPL_PGA", pga_col, "LUAS_HA"]),
            ("IJLH_PPK", ["KBA_250", "VGA_250", pl_out_col, "SBA_PPK", "SVEG_PPK", "SPL_PPK", ppk_col, "LUAS_HA"]),
            ("IJLH_PGN", ["KBA_250", "VGA_250", pl_out_col, "PULAU", "SBA_PGN", "SVEG_PGN", "SPL_PGN", pgn_col, "LUAS_HA"]),
            ("IJLH_PHK", ["KBA_250", "VGA_250", pl_out_col, "PULAU", "SBA_PHK", "SVEG_PHK", "SPL_PHK", "PHK_BASE", phk_col, "KK_PHK", "LUAS_HA"]),
        ]
        for layer_name, cols in service_specs:
            export_geopackage(res_gdf[cols + ["geometry"]], gpkg_path, layer_name=layer_name)
            intermediate_files[f"{layer_name} (GPKG)"] = str(gpkg_path)

    # Export final Shapefile ("KONTRIBUSI_KEHATI", all DBF fields <= 10 chars)
    shp_cols = [
        "KBA_250",
        "VGA_250",
        pl_out_col,
        "PL_RAW",
        "PULAU",
        pga_col,
        ppk_col,
        pgn_col,
        phk_col,
        "KK_PHK",
        "KONTRIBUSI",
        "KLS_KONTRI",
        "LUAS_HA",
        "CATATAN_QA",
        "geometry",
    ]
    explicit_map = {c: c for c in shp_cols if c != "geometry"}
    shp_path, field_mapping = export_shapefile(
        res_gdf[shp_cols].copy(),
        run_dir,
        "KONTRIBUSI_KEHATI",
        explicit_field_mapping=explicit_map,
    )

    # Preview GeoJSON (EPSG:4326) with full calculation trace for Leaflet popups
    preview_cols = [c for c in res_gdf.columns if c != "geometry"]
    preview_geojson = build_preview_geojson(res_gdf, max_features=4000, keep_columns=preview_cols)
    preview_path = run_dir / "preview.geojson"
    preview_path.write_text(json.dumps(preview_geojson, ensure_ascii=False), encoding="utf-8")

    # Summary & 4-sheet Excel report
    rekap_df, summary_rows = _build_rekap_df(res_gdf)
    excel_path = run_dir / f"Laporan_BCPI_{run_id}.xlsx"

    active_rules_df = pd.DataFrame(
        [
            {
                "skor": sc,
                "kelas": lbl,
                "batas_bawah_eksklusif": "" if lo is None else lo,
                "batas_atas_inklusif": "" if hi is None else hi,
                "mode": classification_mode,
            }
            for lo, hi, lbl, sc in active_rules
        ]
    )

    params_rows = [
        {"parameter": "Modul", "nilai": "BCPI (Indeks Kontribusi Keanekaragaman Hayati)"},
        {"parameter": "Run ID", "nilai": run_id},
        {"parameter": "Waktu Jalankan", "nilai": datetime.now().isoformat(timespec="seconds")},
        {"parameter": "Versi Lookup (SHA-256)", "nilai": snap.version_hash},
        {"parameter": "Input Ekoregion", "nilai": f"{ekoregion_path} (layer={eko_layer or 'default'}, KBA={actual_kba_col}, VGA={actual_vga_col})"},
        {"parameter": "Input Penutupan Lahan", "nilai": f"{pl_path} (layer={pl_layer or 'default'}, kolom={actual_pl_col}, tahun=20{year_suffix})"},
        {"parameter": "Mode PL Terdeteksi", "nilai": pl_norm_res.detected_mode},
        {"parameter": "Pilihan Pulau (PGN)", "nilai": pulau_path or manual_pulau},
        {"parameter": "Layer Pendukung PHK (a)", "nilai": ", ".join(phk_support_paths) if phk_support_paths else "Tidak ada (tidak dievaluasi)"},
        {"parameter": "Hutan Tanaman Masuk PHK (a)", "nilai": "YA" if include_hutan_tanaman else "TIDAK (Default)"},
        {"parameter": "Mode Overlay", "nilai": OVERLAY_MODES[overlay_mode]},
        {"parameter": "Simpan Layer Antara per Jasa Lingkungan", "nilai": "YA" if save_service_layers else "TIDAK"},
        {"parameter": "Mode Klasifikasi BCPI", "nilai": CLASS_MODE_LABELS[classification_mode]},
        {"parameter": "CRS Perhitungan Luas", "nilai": f"{metric_crs.label} — {metric_crs.reason}"},
        {"parameter": "CRS Tampilan Peta", "nilai": "EPSG:4326"},
        {"parameter": "Jumlah Poligon Output", "nilai": len(res_gdf)},
        {"parameter": "Output Shapefile", "nilai": shp_path.name},
        {"parameter": "Pemetaan Field Shapefile (<=10 char)", "nilai": json.dumps(field_mapping, ensure_ascii=False)},
    ]

    lookup_tables = {
        "Klasifikasi BCPI Dipakai": active_rules_df,
        "Lampiran 1 — KBA_250": snap.kba_df,
        "Lampiran 2 — VGA_250": snap.kva_df,
        "Lampiran 3A — PL (PGA, PHK, PPK)": snap.pl_jasa_df,
        "Lampiran 3B — PL PGN per Pulau": snap.pl_pgn_df,
        "Alias Penutupan Lahan": snap.pl_aliases_df,
        "Mapping Kode Numerik PL": snap.pl_kode_df,
    }
    export_excel_report(
        out_path=excel_path,
        rekap_df=rekap_df,
        lookup_tables=lookup_tables,
        params_rows=params_rows,
        qa_items=qa_items,
    )

    result = ModuleResult(
        module="bcpi",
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
            "vga_col": actual_vga_col,
            "pl_path": pl_path,
            "pl_layer": pl_layer,
            "pl_col": actual_pl_col,
            "year_suffix": year_suffix,
            "detected_pl_mode": pl_norm_res.detected_mode,
            "pulau": manual_pulau,
            "pulau_path": pulau_path,
            "phk_support_paths": phk_support_paths,
            "include_hutan_tanaman": include_hutan_tanaman,
            "classification_mode": classification_mode,
            "overlay_mode": overlay_mode,
            "save_service_layers": save_service_layers,
        },
        warnings=warnings,
    )
    result.save_metadata()
    return result


class BCPIModule:
    """Uniform AnalysisModule implementation for Modul BCPI."""

    name = "bcpi"

    def run(self, params: dict) -> ModuleResult:
        return run_bcpi(params)
