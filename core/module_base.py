"""Uniform module interface (`run(params) -> ModuleResult`) and isolated per-run output management."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
from pathlib import Path
from typing import Protocol
import uuid

from core.paths import OUTPUT_DIR, ensure_project_dirs


def generate_run_id() -> str:
    """Create a collision-free run_id (YYYYMMDD_HHMMSS_<6hex>)."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{ts}_{uuid.uuid4().hex[:6]}"


def create_run_dir(module_name: str, run_id: str | None = None) -> tuple[str, Path]:
    """Create isolated output/<module>/<run_id>/ directory that never overwrites prior runs."""
    ensure_project_dirs()
    rid = run_id or generate_run_id()
    run_dir = OUTPUT_DIR / module_name / rid
    run_dir.mkdir(parents=True, exist_ok=False)
    return rid, run_dir


@dataclass
class ModuleResult:
    module: str
    run_id: str
    status: str  # "success" | "error"
    created_at: str
    output_dir: str
    shapefile_path: str | None = None
    excel_path: str | None = None
    preview_geojson_path: str | None = None
    intermediate_files: dict[str, str] = field(default_factory=dict)
    summary_table: list[dict] = field(default_factory=list)
    qa_report: list[dict] = field(default_factory=list)
    crs_info: dict = field(default_factory=dict)
    field_mapping: dict[str, str] = field(default_factory=dict)
    lookup_version: str = ""
    params: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def save_metadata(self) -> Path:
        meta_path = Path(self.output_dir) / "run_meta.json"
        meta_path.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return meta_path


class AnalysisModule(Protocol):
    """Protocol for D3TLH analysis modules (bcpi, ikg, and future ith/isp/ikh/bi)."""

    name: str

    def run(self, params: dict) -> ModuleResult:
        ...


def list_module_runs(module_name: str | None = None) -> list[dict]:
    """Read saved run_meta.json files from output/<module>/<run_id>/ without any database."""
    ensure_project_dirs()
    runs: list[dict] = []
    search_root = (OUTPUT_DIR / module_name) if module_name else OUTPUT_DIR
    if not search_root.exists():
        return []

    for meta_file in search_root.rglob("run_meta.json"):
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
            runs.append(data)
        except Exception:
            continue

    runs.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    return runs
