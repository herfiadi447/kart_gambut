"""Export utilities: complete Shapefile (<=10-char DBF fields), 4-sheet Excel (.xlsx), and GPKG."""

from __future__ import annotations

from pathlib import Path
import re

import geopandas as gpd
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def make_shp_field_mapping(
    columns: list[str],
    explicit_mapping: dict[str, str] | None = None,
) -> dict[str, str]:
    """Map full column names to unique Shapefile DBF names (max 10 ASCII characters)."""
    explicit = explicit_mapping or {}
    used: set[str] = set()
    mapping: dict[str, str] = {}

    for col in columns:
        preferred = explicit.get(col, col)
        # Keep only safe ASCII identifier chars
        clean = re.sub(r"[^A-Za-z0-9_]", "_", str(preferred))
        if not clean:
            clean = "FLD"
        base = clean[:10]
        candidate = base
        suffix_num = 1
        while candidate.upper() in used:
            suf = str(suffix_num)
            candidate = f"{base[: 10 - len(suf)]}{suf}"
            suffix_num += 1
        used.add(candidate.upper())
        mapping[col] = candidate
    return mapping


def export_shapefile(
    gdf: gpd.GeoDataFrame,
    out_dir: Path,
    basename: str,
    explicit_field_mapping: dict[str, str] | None = None,
) -> tuple[Path, dict[str, str]]:
    """Write complete Shapefile (.shp/.dbf/.shx/.prj/.cpg) with <=10-char field names."""
    out_dir.mkdir(parents=True, exist_ok=True)
    geom_col = gdf.geometry.name
    attr_cols = [c for c in gdf.columns if c != geom_col]
    field_map = make_shp_field_mapping(attr_cols, explicit_field_mapping)

    work = gdf.copy()
    # Convert pandas nullable Int64 to float/object-safe values for DBF compatibility
    for col in attr_cols:
        if str(work[col].dtype) == "Int64":
            work[col] = work[col].astype("float64")
    work = work.rename(columns=field_map)

    shp_path = out_dir / f"{basename}.shp"
    work.to_file(shp_path, driver="ESRI Shapefile", engine="pyogrio", encoding="UTF-8")

    # Ensure .cpg explicitly declares UTF-8
    cpg_path = out_dir / f"{basename}.cpg"
    if not cpg_path.exists():
        cpg_path.write_text("UTF-8", encoding="ascii")

    return shp_path, field_map


def export_geopackage(gdf: gpd.GeoDataFrame, out_path: Path, layer_name: str) -> Path:
    """Save intermediate or full-attribute geospatial output as GeoPackage in output/."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    work = gdf.copy()
    geom_col = work.geometry.name
    for col in work.columns:
        if col != geom_col and str(work[col].dtype) == "Int64":
            work[col] = work[col].astype("float64")
    work.to_file(out_path, driver="GPKG", layer=layer_name, engine="pyogrio")
    return out_path


def _style_header_row(ws, row_idx: int, col_count: int) -> None:
    fill = PatternFill(start_color="1B5E20", end_color="1B5E20", fill_type="solid")
    font = Font(bold=True, color="FFFFFF")
    for c in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _auto_fit_columns(ws, max_width: int = 48) -> None:
    for col_cells in ws.columns:
        col_letter = get_column_letter(col_cells[0].column)
        max_len = 0
        for cell in col_cells:
            val = "" if cell.value is None else str(cell.value)
            max_len = max(max_len, len(val))
        ws.column_dimensions[col_letter].width = min(max_width, max(12, max_len + 3))


def export_excel_report(
    out_path: Path,
    rekap_df: pd.DataFrame,
    lookup_tables: dict[str, pd.DataFrame],
    params_rows: list[dict],
    qa_items: list[dict],
    extra_sheets: dict[str, pd.DataFrame] | None = None,
) -> Path:
    """Export Excel report: Rekap Luas, Lookup Dipakai, Parameter Run, QA (+ optional extra sheets)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()

    # Sheet 1: Rekap Luas
    ws_rekap = wb.active
    ws_rekap.title = "Rekap Luas"
    rekap_cols = list(rekap_df.columns) if not rekap_df.empty else ["Kelas", "Jumlah Poligon", "Luas (ha)", "Persen (%)"]
    ws_rekap.append(rekap_cols)
    _style_header_row(ws_rekap, 1, len(rekap_cols))
    for _, row in rekap_df.iterrows():
        ws_rekap.append([None if pd.isna(v) else v for v in row.tolist()])
    _auto_fit_columns(ws_rekap)

    # Sheet 2: Lookup Dipakai
    ws_lookup = wb.create_sheet("Lookup Dipakai")
    cur_row = 1
    for title, df in lookup_tables.items():
        ws_lookup.cell(row=cur_row, column=1, value=title).font = Font(bold=True, size=11)
        cur_row += 1
        cols = list(df.columns)
        for ci, cname in enumerate(cols, 1):
            ws_lookup.cell(row=cur_row, column=ci, value=cname)
        _style_header_row(ws_lookup, cur_row, len(cols))
        cur_row += 1
        for _, row in df.iterrows():
            for ci, val in enumerate(row.tolist(), 1):
                ws_lookup.cell(row=cur_row, column=ci, value=None if pd.isna(val) else val)
            cur_row += 1
        cur_row += 1
    _auto_fit_columns(ws_lookup)

    # Sheet 3: Parameter Run
    ws_params = wb.create_sheet("Parameter Run")
    p_cols = ["Parameter", "Nilai"]
    ws_params.append(p_cols)
    _style_header_row(ws_params, 1, len(p_cols))
    for item in params_rows:
        ws_params.append([item.get("parameter", ""), str(item.get("nilai", ""))])
    _auto_fit_columns(ws_params, max_width=70)

    # Sheet 4: QA
    ws_qa = wb.create_sheet("QA")
    qa_cols = ["Kategori", "Tingkat", "Jumlah Fitur", "Deskripsi", "Detail"]
    ws_qa.append(qa_cols)
    _style_header_row(ws_qa, 1, len(qa_cols))
    if not qa_items:
        ws_qa.append(["OK", "INFO", 0, "Tidak ditemukan anomali atau kelas tak dikenal.", ""])
    else:
        for item in qa_items:
            ws_qa.append(
                [
                    item.get("kategori", ""),
                    item.get("tingkat", "INFO"),
                    item.get("jumlah_fitur", 0),
                    item.get("deskripsi", ""),
                    item.get("detail", ""),
                ]
            )
    _auto_fit_columns(ws_qa, max_width=70)

    if extra_sheets:
        for sheet_name, df in extra_sheets.items():
            ws_extra = wb.create_sheet(sheet_name[:31])
            cols = list(df.columns) if not df.empty else ["Info"]
            ws_extra.append(cols)
            _style_header_row(ws_extra, 1, len(cols))
            for _, row in df.iterrows():
                ws_extra.append([None if pd.isna(v) else v for v in row.tolist()])
            _auto_fit_columns(ws_extra)

    wb.save(out_path)
    return out_path
