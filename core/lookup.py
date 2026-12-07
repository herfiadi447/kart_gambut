"""File-based lookup loader and editor for CSV tables inside lookup/."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
from pathlib import Path

import pandas as pd

from core.paths import LOOKUP_DIR

ALLOWED_LOOKUP_FILES: dict[str, list[str]] = {
    "lampiran1_kba": ["kba_250", "PGA", "PHK", "PPK", "PYA", "PGN", "PKU"],
    "lampiran2_kva": ["vga_250", "PGA", "PHK", "PPK", "PYA", "PGN", "PKU"],
    "lampiran3_pl_jasa": ["pl", "PGA", "PHK", "PPK", "PYA"],
    "lampiran3_pl_pgn_pulau": [
        "pl",
        "Sumatera",
        "Jawa",
        "Kalimantan",
        "Bali_Nusra",
        "Maluku",
        "Sulawesi",
        "Papua",
    ],
    "ikg_skor_pl": ["pl", "preset_a_tabel_2_3", "preset_b_query_arcgis", "konflik"],
    "ikg_karst_gambut_default": ["kba_250", "sumber"],
    "bcpi_klasifikasi": ["skor", "kelas", "min_exclusive", "max_inclusive", "sumber"],
    "pl_aliases": ["alias", "canonical_pl"],
    "pl_kode_mapping": ["kode_pl", "canonical_pl", "sumber_pdf"],
}

PULAU_LIST = ["Sumatera", "Jawa", "Kalimantan", "Bali_Nusra", "Maluku", "Sulawesi", "Papua"]


@dataclass(frozen=True)
class LookupSnapshot:
    """Immutable per-run snapshot of all lookup CSV tables (avoids shared mutable state)."""

    version_hash: str
    kba_df: pd.DataFrame
    kva_df: pd.DataFrame
    pl_jasa_df: pd.DataFrame
    pl_pgn_df: pd.DataFrame
    ikg_skor_df: pd.DataFrame
    ikg_default_kg_df: pd.DataFrame
    bcpi_class_df: pd.DataFrame
    pl_aliases_df: pd.DataFrame
    pl_kode_df: pd.DataFrame

    @property
    def canonical_pl_set(self) -> set[str]:
        return set(self.pl_jasa_df["pl"].astype(str).str.strip().tolist())

    @property
    def alias_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for _, row in self.pl_aliases_df.iterrows():
            alias = str(row["alias"]).strip()
            canon = str(row["canonical_pl"]).strip()
            if alias and canon:
                out[alias.lower()] = canon
        return out

    @property
    def code_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for _, row in self.pl_kode_df.iterrows():
            kode = str(row["kode_pl"]).strip()
            canon = str(row["canonical_pl"]).strip()
            if kode and canon:
                out[kode] = canon
        return out

    @property
    def default_karst_gambut_classes(self) -> list[str]:
        return [str(v).strip() for v in self.ikg_default_kg_df["kba_250"].tolist() if str(v).strip()]


def _lookup_path(table_name: str, lookup_dir: Path = LOOKUP_DIR) -> Path:
    if table_name not in ALLOWED_LOOKUP_FILES:
        raise ValueError(
            f"Nama tabel lookup tidak dikenal: '{table_name}'. "
            f"Pilihan valid: {', '.join(sorted(ALLOWED_LOOKUP_FILES))}"
        )
    return lookup_dir / f"{table_name}.csv"


def compute_lookup_hash(lookup_dir: Path = LOOKUP_DIR) -> str:
    """Compute deterministic SHA-256 hash across all lookup CSV files for run auditability."""
    h = hashlib.sha256()
    for name in sorted(ALLOWED_LOOKUP_FILES):
        p = lookup_dir / f"{name}.csv"
        h.update(name.encode("utf-8"))
        if p.exists():
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def load_lookup_snapshot(lookup_dir: Path = LOOKUP_DIR) -> LookupSnapshot:
    """Load fresh copies of all CSV lookup tables from lookup/."""
    def read_tbl(name: str, force_str: bool = False) -> pd.DataFrame:
        p = _lookup_path(name, lookup_dir)
        if not p.exists():
            raise FileNotFoundError(f"File lookup tidak ditemukan: {p}")
        kwargs = {"dtype": str, "keep_default_na": False} if force_str else {}
        return pd.read_csv(p, encoding="utf-8", **kwargs)

    return LookupSnapshot(
        version_hash=compute_lookup_hash(lookup_dir),
        kba_df=read_tbl("lampiran1_kba"),
        kva_df=read_tbl("lampiran2_kva"),
        pl_jasa_df=read_tbl("lampiran3_pl_jasa"),
        pl_pgn_df=read_tbl("lampiran3_pl_pgn_pulau"),
        ikg_skor_df=read_tbl("ikg_skor_pl"),
        ikg_default_kg_df=read_tbl("ikg_karst_gambut_default", force_str=True),
        bcpi_class_df=read_tbl("bcpi_klasifikasi", force_str=True),
        pl_aliases_df=read_tbl("pl_aliases", force_str=True),
        pl_kode_df=read_tbl("pl_kode_mapping", force_str=True),
    )


def read_lookup_rows(table_name: str, lookup_dir: Path = LOOKUP_DIR) -> tuple[list[str], list[dict]]:
    """Read a single lookup CSV as (columns, list_of_row_dicts) for API/UI editing."""
    p = _lookup_path(table_name, lookup_dir)
    if not p.exists():
        raise FileNotFoundError(f"File lookup tidak ditemukan: {p}")
    with p.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        cols = list(reader.fieldnames or ALLOWED_LOOKUP_FILES[table_name])
        rows = [dict(r) for r in reader]
    return cols, rows


def save_lookup_rows(table_name: str, rows: list[dict], lookup_dir: Path = LOOKUP_DIR) -> str:
    """Validate columns and overwrite a whitelisted lookup CSV safely; returns new version hash."""
    p = _lookup_path(table_name, lookup_dir)
    expected_cols = ALLOWED_LOOKUP_FILES[table_name]

    cleaned_rows: list[dict] = []
    for idx, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"Baris ke-{idx} tidak valid.")
        cleaned = {col: str(row.get(col, "")).strip() for col in expected_cols}
        # Skip completely empty rows
        if any(cleaned.values()):
            cleaned_rows.append(cleaned)

    tmp_path = p.with_suffix(".csv.tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=expected_cols)
        writer.writeheader()
        writer.writerows(cleaned_rows)
    tmp_path.replace(p)
    return compute_lookup_hash(lookup_dir)
