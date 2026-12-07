"""Flask Blueprint for Modul BCPI (/api/bcpi/*) — isolated from IKG and Data Manager."""

from __future__ import annotations

import json
from pathlib import Path

from flask import Blueprint, jsonify, request

from core.lookup import PULAU_LIST, load_lookup_snapshot
from core.module_base import list_module_runs
from core.paths import resolve_output_path
from modules.bcpi.engine import (
    CLASS_MODE_FIXED,
    CLASS_MODE_LABELS,
    OVERLAY_MODES,
    WEIGHTS,
    run_bcpi,
)

bcpi_bp = Blueprint("bcpi_module", __name__, url_prefix="/api/bcpi")


@bcpi_bp.get("/config")
def api_bcpi_config():
    """Return BCPI configuration options, weights, pulau choices, and conflict presets."""
    snap = load_lookup_snapshot()
    return jsonify(
        {
            "status": "ok",
            "pulau_options": PULAU_LIST,
            "weights": WEIGHTS,
            "classification_modes": [
                {"id": k, "label": v, "default": k == CLASS_MODE_FIXED}
                for k, v in CLASS_MODE_LABELS.items()
            ],
            "overlay_modes": [
                {"id": k, "label": v, "default": k == "union"}
                for k, v in OVERLAY_MODES.items()
            ],
            "lookup_version": snap.version_hash,
        }
    )


@bcpi_bp.post("/run")
def api_bcpi_run():
    """Run Modul BCPI analysis and return summary, QA, warnings, and run metadata."""
    payload = request.get_json(silent=True) or {}
    try:
        result = run_bcpi(payload)
        return jsonify({"status": "ok", "result": result.to_dict()})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400


@bcpi_bp.get("/runs")
def api_bcpi_runs():
    return jsonify({"status": "ok", "runs": list_module_runs("bcpi")})


@bcpi_bp.get("/runs/<run_id>/preview")
def api_bcpi_preview(run_id: str):
    """Serve EPSG:4326 GeoJSON preview (with full calculation trace) for a BCPI run."""
    try:
        preview_path = resolve_output_path(f"bcpi/{run_id}/preview.geojson")
        if not preview_path.exists():
            return jsonify({"status": "error", "message": "File pratinjau BCPI tidak ditemukan."}), 404
        geojson = json.loads(Path(preview_path).read_text(encoding="utf-8"))
        return jsonify({"status": "ok", "geojson": geojson})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
