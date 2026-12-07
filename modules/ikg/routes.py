"""Flask Blueprint for Modul IKG (/api/ikg/*) — isolated from BCPI and Data Manager."""

from __future__ import annotations

import json
from pathlib import Path

from flask import Blueprint, jsonify, request

from core.lookup import load_lookup_snapshot
from core.module_base import list_module_runs
from core.paths import resolve_output_path
from modules.ikg.engine import (
    PRESET_LABELS,
    PRESET_TABEL_2_3,
    discover_kba_classes,
    run_ikg,
)

ikg_bp = Blueprint("ikg_module", __name__, url_prefix="/api/ikg")


@ikg_bp.get("/config")
def api_ikg_config():
    """Return default karst/gambut classes, presets, and active IKG score table."""
    snap = load_lookup_snapshot()
    scores = snap.ikg_skor_df.to_dict(orient="records")
    return jsonify(
        {
            "status": "ok",
            "default_kba_classes": snap.default_karst_gambut_classes,
            "presets": [
                {"id": k, "label": v, "default": k == PRESET_TABEL_2_3}
                for k, v in PRESET_LABELS.items()
            ],
            "scores": scores,
            "lookup_version": snap.version_hash,
        }
    )


@ikg_bp.get("/discover-kba")
def api_ikg_discover_kba():
    """List unique KBA_250 values in ekoregion dataset + auto-detect karst/gambut keywords."""
    ekoregion_path = request.args.get("ekoregion_path", "").strip()
    layer = request.args.get("layer") or None
    kba_col = request.args.get("kba_col") or "KBA_250"
    if not ekoregion_path:
        return jsonify({"status": "error", "message": "Parameter 'ekoregion_path' wajib diisi."}), 400
    try:
        info = discover_kba_classes(ekoregion_path, layer=layer, kba_col=kba_col)
        return jsonify({"status": "ok", **info})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


@ikg_bp.post("/run")
def api_ikg_run():
    """Run Modul IKG analysis and return summary, QA, warnings, and run metadata."""
    payload = request.get_json(silent=True) or {}
    try:
        result = run_ikg(payload)
        return jsonify({"status": "ok", "result": result.to_dict()})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


@ikg_bp.get("/runs")
def api_ikg_runs():
    return jsonify({"status": "ok", "runs": list_module_runs("ikg")})


@ikg_bp.get("/runs/<run_id>/preview")
def api_ikg_preview(run_id: str):
    """Serve EPSG:4326 GeoJSON preview for a specific IKG run."""
    try:
        preview_path = resolve_output_path(f"ikg/{run_id}/preview.geojson")
        if not preview_path.exists():
            return jsonify({"status": "error", "message": "File pratinjau IKG tidak ditemukan."}), 404
        geojson = json.loads(Path(preview_path).read_text(encoding="utf-8"))
        return jsonify({"status": "ok", "geojson": geojson})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
