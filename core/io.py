"""Vector I/O for SHP (including zipped SHP), GPKG, and GeoJSON stored read-only in data_input/."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import zipfile

import geopandas as gpd
import pyogrio

from core.crs import to_wgs84
from core.paths import DATA_INPUT_DIR, ensure_project_dirs, resolve_input_path

SUPPORTED_EXTENSIONS = {".shp", ".gpkg", ".geojson", ".json"}
SHP_SIDECAR_EXTENSIONS = {".shp", ".dbf", ".shx", ".prj", ".cpg", ".sbn", ".sbx", ".qix"}


def _sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    return cleaned or "dataset"


def _unique_target(parent: Path, filename: str) -> Path:
    target = parent / filename
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    idx = 1
    while True:
        cand = parent / f"{stem}_{idx}{suffix}"
        if not cand.exists():
            return cand
        idx += 1


def list_input_datasets() -> list[dict]:
    """Scan data_input/ recursively and return metadata for all readable vector datasets."""
    ensure_project_dirs()
    datasets: list[dict] = []

    for path in sorted(DATA_INPUT_DIR.rglob("*")):
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            continue
        rel = path.relative_to(DATA_INPUT_DIR).as_posix()
        try:
            info = inspect_vector_metadata(rel)
            datasets.append(info)
        except Exception as exc:
            datasets.append(
                {
                    "path": rel,
                    "name": path.name,
                    "format": ext.lstrip(".").upper(),
                    "valid": False,
                    "error": str(exc),
                }
            )
    return datasets


def list_layers(relative_path: str) -> list[str]:
    """List layers available inside a dataset (especially useful for GeoPackage)."""
    full_path = resolve_input_path(relative_path)
    layers = pyogrio.list_layers(full_path)
    return [str(row[0]) for row in layers]


def inspect_vector_metadata(relative_path: str, layer: str | None = None) -> dict:
    """Inspect CRS, feature count, geometry type, columns, and role hints without modifying input."""
    full_path = resolve_input_path(relative_path)
    layers = list_layers(relative_path)
    selected_layer = layer or (layers[0] if layers else None)

    meta = pyogrio.read_info(full_path, layer=selected_layer)
    fields = list(meta.get("fields", []))
    fields_lower = {f.lower(): f for f in fields}

    # Suggest dataset role based on known KLHK & RBI/SNI fields
    role_hint = "lainnya"
    if "kba_250" in fields_lower and "vga_250" in fields_lower:
        role_hint = "ekoregion"
    elif "kba_250" in fields_lower:
        role_hint = "ekoregion"
    elif any(
        k in fields_lower
        for k in (
            "pl",
            "pl23",
            "pl24",
            "pl2023_id",
            "pl2024_id",
            "pl_23",
            "pl_24",
            "sni250k",
            "nama_unsur",
            "legenda",
            "tutupan",
            "remark",
        )
    ):
        role_hint = "penutupan_lahan"
    else:
        admin_fields = {"provinsi", "kabupaten", "kecamatan", "desa", "kelurahan", "wadmpr", "wadmkk", "wadmkc", "wadmkd"}
        admin_hits = admin_fields.intersection(fields_lower.keys())
        if len(admin_hits) >= 2 or any(k in fields_lower for k in ("wadmpr", "wadmkk", "wadmkc", "wadmkd")):
            role_hint = "batas_administrasi"

    suggested_pl_cols = [
        f
        for f in fields
        if re.match(
            r"^(pl|pl_?\d{2,4}(_id)?|penutup.*|tutupan.*|kelas_pl|nama_pl|sni250k|nama_unsur|legenda|remark|namobj)$",
            f,
            flags=re.IGNORECASE,
        )
    ]

    crs_val = meta.get("crs")
    return {
        "path": relative_path,
        "name": full_path.name,
        "format": full_path.suffix.lower().lstrip(".").upper(),
        "layers": layers,
        "selected_layer": selected_layer,
        "crs": str(crs_val) if crs_val else None,
        "has_crs": crs_val is not None,
        "feature_count": int(meta.get("features", 0)),
        "geometry_type": str(meta.get("geometry_type", "Unknown")),
        "columns": fields,
        "role_hint": role_hint,
        "suggested_pl_cols": suggested_pl_cols,
        "valid": crs_val is not None,
        "error": None if crs_val is not None else "CRS tidak ditemukan pada file spasial.",
    }


def read_vector(relative_path: str, layer: str | None = None) -> gpd.GeoDataFrame:
    """Read a vector dataset from data_input/ in read-only mode (returns a fresh GeoDataFrame)."""
    full_path = resolve_input_path(relative_path)
    kwargs = {"layer": layer} if layer else {}
    return gpd.read_file(full_path, engine="pyogrio", **kwargs)


def save_uploaded_files(file_storages: list) -> list[dict]:
    """Save uploaded SHP/ZIP/GPKG/GeoJSON files into data_input/ safely."""
    ensure_project_dirs()
    if not file_storages:
        raise ValueError("Tidak ada file yang diunggah.")

    saved_rel_paths: list[str] = []

    # Check if user uploaded multiple shapefile sidecar files at once
    filenames = [Path(fs.filename or "").name for fs in file_storages if fs.filename]
    exts = {Path(fn).suffix.lower() for fn in filenames}

    if len(filenames) > 1 and ".shp" in exts and exts.issubset(SHP_SIDECAR_EXTENSIONS):
        shp_name = next(fn for fn in filenames if Path(fn).suffix.lower() == ".shp")
        folder_stem = _sanitize_name(Path(shp_name).stem)
        dest_dir = _unique_target(DATA_INPUT_DIR, folder_stem)
        dest_dir.mkdir(parents=True, exist_ok=True)
        for fs in file_storages:
            if not fs.filename:
                continue
            safe_fn = _sanitize_name(Path(fs.filename).name)
            dest_file = dest_dir / safe_fn
            fs.save(dest_file)
            if dest_file.suffix.lower() == ".shp":
                saved_rel_paths.append(dest_file.relative_to(DATA_INPUT_DIR).as_posix())
    else:
        for fs in file_storages:
            if not fs.filename:
                continue
            orig_name = Path(fs.filename).name
            ext = Path(orig_name).suffix.lower()

            if ext == ".zip":
                folder_stem = _sanitize_name(Path(orig_name).stem)
                dest_dir = _unique_target(DATA_INPUT_DIR, folder_stem)
                dest_dir.mkdir(parents=True, exist_ok=True)
                tmp_zip = dest_dir / "__upload.zip"
                fs.save(tmp_zip)
                try:
                    _extract_zip_safely(tmp_zip, dest_dir)
                finally:
                    if tmp_zip.exists():
                        tmp_zip.unlink()

                found = [
                    p.relative_to(DATA_INPUT_DIR).as_posix()
                    for p in sorted(dest_dir.rglob("*"))
                    if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
                ]
                if not found:
                    shutil.rmtree(dest_dir, ignore_errors=True)
                    raise ValueError(f"Arsip ZIP '{orig_name}' tidak berisi file SHP/GPKG/GeoJSON.")
                saved_rel_paths.extend(found)
            elif ext in SUPPORTED_EXTENSIONS:
                safe_fn = _sanitize_name(orig_name)
                dest_file = _unique_target(DATA_INPUT_DIR, safe_fn)
                fs.save(dest_file)
                saved_rel_paths.append(dest_file.relative_to(DATA_INPUT_DIR).as_posix())
            else:
                raise ValueError(
                    f"Format file '{orig_name}' tidak didukung. Gunakan ZIP SHP, SHP (bersama .dbf/.shx/.prj), GPKG, atau GeoJSON."
                )

    return [inspect_vector_metadata(rel) for rel in saved_rel_paths]


def _extract_zip_safely(zip_path: Path, dest_dir: Path) -> None:
    """Extract ZIP archive preventing zip-slip path traversal."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            # Ignore macOS metadata junk
            if "__MACOSX" in member.filename or Path(member.filename).name.startswith("._"):
                continue
            target = (dest_resolved / member.filename).resolve()
            if dest_resolved not in target.parents:
                raise ValueError(f"Entri ZIP mencurigakan (path traversal): {member.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def build_preview_geojson(
    gdf: gpd.GeoDataFrame,
    max_features: int = 3000,
    simplify_tolerance_deg: float | None = None,
    keep_columns: list[str] | None = None,
) -> dict:
    """Convert GeoDataFrame to EPSG:4326 GeoJSON dict for Leaflet preview."""
    wgs = to_wgs84(gdf)
    truncated = False
    total = len(wgs)
    if total > max_features:
        wgs = wgs.iloc[:max_features].copy()
        truncated = True

    if keep_columns is not None:
        cols = [c for c in keep_columns if c in wgs.columns]
        wgs = wgs[cols + [wgs.geometry.name]].copy()

    if simplify_tolerance_deg and simplify_tolerance_deg > 0:
        wgs["geometry"] = wgs["geometry"].simplify(simplify_tolerance_deg, preserve_topology=True)

    payload = json.loads(wgs.to_json(na="null", drop_id=True))
    payload["_meta"] = {
        "total_features": total,
        "shown_features": len(wgs),
        "truncated": truncated,
    }
    return payload
