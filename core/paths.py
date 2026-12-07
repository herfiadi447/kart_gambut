"""Project path conventions (100% local, file-based, no external database)."""

from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_INPUT_DIR = BASE_DIR / "data_input"
LOOKUP_DIR = BASE_DIR / "lookup"
OUTPUT_DIR = BASE_DIR / "output"


def ensure_project_dirs() -> None:
    """Create standard project directories if they do not exist."""
    DATA_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    LOOKUP_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def resolve_input_path(relative_path: str) -> Path:
    """Safely resolve a path inside data_input/ (read-only boundary)."""
    ensure_project_dirs()
    candidate = (DATA_INPUT_DIR / relative_path).resolve()
    root = DATA_INPUT_DIR.resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError(f"Path input tidak valid (di luar data_input/): {relative_path}")
    if not candidate.exists():
        raise FileNotFoundError(f"File input tidak ditemukan: {relative_path}")
    return candidate


def resolve_output_path(relative_path: str) -> Path:
    """Safely resolve a path inside output/."""
    ensure_project_dirs()
    candidate = (OUTPUT_DIR / relative_path).resolve()
    root = OUTPUT_DIR.resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError(f"Path output tidak valid (di luar output/): {relative_path}")
    return candidate
