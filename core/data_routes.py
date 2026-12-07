"""Flask Blueprint for Data Manager (/api/data/*) and Lookup Editor (/api/lookup/*)."""

from __future__ import annotations

import io
from pathlib import Path
import re
import shutil
import zipfile

from flask import Blueprint, jsonify, request, send_file

from core.crs import choose_metric_crs
from core.io import (
    build_preview_geojson,
    inspect_vector_metadata,
    list_input_datasets,
    read_vector,
    save_uploaded_files,
)
from core.lookup import (
    ALLOWED_LOOKUP_FILES,
    PULAU_LIST,
    compute_lookup_hash,
    read_lookup_rows,
    save_lookup_rows,
)
from core.module_base import list_module_runs
from core.normalize import detect_pl_mode
from core.paths import resolve_output_path

data_bp = Blueprint("data_manager", __name__)


@data_bp.get("/api/data/list")
def api_list_datasets():
    return jsonify({"datasets": list_input_datasets(), "pulau_options": PULAU_LIST})


@data_bp.post("/api/data/upload")
def api_upload_datasets():
    files = request.files.getlist("files")
    if not files and "file" in request.files:
        files = [request.files["file"]]
    try:
        saved = save_uploaded_files(files)
        return jsonify({"status": "ok", "uploaded": saved, "datasets": list_input_datasets()})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


@data_bp.get("/api/data/inspect")
def api_inspect_dataset():
    rel_path = request.args.get("path", "").strip()
    layer = request.args.get("layer") or None
    pl_col = request.args.get("pl_col") or None
    if not rel_path:
        return jsonify({"status": "error", "message": "Parameter 'path' wajib diisi."}), 400
    try:
        meta = inspect_vector_metadata(rel_path, layer=layer)
        gdf = read_vector(rel_path, layer=meta["selected_layer"])
        crs_choice = choose_metric_crs(gdf, rel_path).to_dict() if meta["has_crs"] else None

        pl_mode = None
        sample_values: dict[str, list[str]] = {}
        target_col = pl_col or (meta["suggested_pl_cols"][0] if meta["suggested_pl_cols"] else None)
        if target_col and target_col in gdf.columns:
            pl_mode = detect_pl_mode(gdf[target_col])
            sample_values[target_col] = [str(v) for v in gdf[target_col].dropna().unique()[:10]]
        for col in ("KBA_250", "VGA_250"):
            hit = next((c for c in gdf.columns if c.lower() == col.lower()), None)
            if hit:
                sample_values[hit] = [str(v) for v in gdf[hit].dropna().unique()[:10]]

        return jsonify(
            {
                "status": "ok",
                "metadata": meta,
                "metric_crs": crs_choice,
                "detected_pl_mode": pl_mode,
                "sample_values": sample_values,
            }
        )
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


@data_bp.get("/api/data/preview")
def api_preview_dataset():
    rel_path = request.args.get("path", "").strip()
    layer = request.args.get("layer") or None
    if not rel_path:
        return jsonify({"status": "error", "message": "Parameter 'path' wajib diisi."}), 400
    try:
        gdf = read_vector(rel_path, layer=layer)
        keep_cols = [c for c in gdf.columns if c != gdf.geometry.name][:8]
        geojson = build_preview_geojson(gdf, max_features=2000, keep_columns=keep_cols)
        return jsonify({"status": "ok", "geojson": geojson})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


@data_bp.get("/api/lookup/list")
def api_list_lookups():
    return jsonify(
        {
            "tables": sorted(ALLOWED_LOOKUP_FILES.keys()),
            "version_hash": compute_lookup_hash(),
        }
    )


@data_bp.get("/api/lookup/<table_name>")
def api_get_lookup(table_name: str):
    try:
        cols, rows = read_lookup_rows(table_name)
        return jsonify(
            {
                "status": "ok",
                "table": table_name,
                "columns": cols,
                "rows": rows,
                "row_count": len(rows),
                "version_hash": compute_lookup_hash(),
            }
        )
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


@data_bp.put("/api/lookup/<table_name>")
def api_save_lookup(table_name: str):
    payload = request.get_json(silent=True) or {}
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return jsonify({"status": "error", "message": "Body JSON harus berisi list 'rows'."}), 400
    try:
        new_hash = save_lookup_rows(table_name, rows)
        return jsonify({"status": "ok", "table": table_name, "version_hash": new_hash})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


@data_bp.get("/api/runs")
def api_list_runs():
    module = request.args.get("module") or None
    return jsonify({"runs": list_module_runs(module)})


@data_bp.get("/api/runs/<module_name>/<run_id>/download")
def api_download_run_bundle(module_name: str, run_id: str):
    """Download SHP (complete .shp/.dbf/.shx/.prj/.cpg) + Excel (.xlsx) bundle as ZIP."""
    try:
        run_dir = resolve_output_path(f"{module_name}/{run_id}")
        if not run_dir.exists() or not run_dir.is_dir():
            return jsonify({"status": "error", "message": "Folder run tidak ditemukan."}), 404

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(run_dir.rglob("*")):
                if path.is_file() and path.suffix.lower() in {
                    ".shp",
                    ".dbf",
                    ".shx",
                    ".prj",
                    ".cpg",
                    ".xlsx",
                    ".json",
                }:
                    zf.write(path, arcname=path.relative_to(run_dir).as_posix())
        buf.seek(0)
        return send_file(
            buf,
            mimetype="application/zip",
            as_attachment=True,
            download_name=f"{module_name}_{run_id}_SHP_Excel.zip",
        )
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


ALLOWED_RUN_MODULES = {"bcpi", "ikg"}
SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


@data_bp.delete("/api/runs/<module_name>/<run_id>")
def api_delete_run(module_name: str, run_id: str):
    """Safely delete a single run folder under output/<module>/<run_id>/."""
    if module_name not in ALLOWED_RUN_MODULES or not SAFE_RUN_ID_RE.match(run_id):
        return jsonify({"status": "error", "message": "Parameter modul atau run_id tidak valid."}), 400
    try:
        module_root = resolve_output_path(module_name)
        run_dir = resolve_output_path(f"{module_name}/{run_id}")
        if run_dir.parent != module_root:
            return jsonify({"status": "error", "message": "Path run tidak valid."}), 400
        if not run_dir.exists() or not run_dir.is_dir():
            return jsonify({"status": "error", "message": "Folder run tidak ditemukan."}), 404
        shutil.rmtree(run_dir)
        return jsonify({"status": "ok", "deleted": {"module": module_name, "run_id": run_id}})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
