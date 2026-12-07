"""Land-cover (PL) normalization: auto-detect KLHK numeric code vs class name, apply aliases, report QA."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re

import pandas as pd


_NUMERIC_CODE_RE = re.compile(r"^\d+(?:\.0+)?$")


@dataclass
class PLNormalizationResult:
    detected_mode: str  # "code" | "name" | "mixed" | "empty"
    normalized: pd.Series
    source_kind: pd.Series  # "exact" | "alias" | "code" | "unknown_code" | "unknown_name" | "empty"
    unknown_codes: dict[str, int]
    unknown_names: dict[str, int]
    empty_count: int
    alias_hits: dict[str, int]
    code_hits: dict[str, int]

    def to_qa_items(self) -> list[dict]:
        items: list[dict] = []
        if self.empty_count > 0:
            items.append(
                {
                    "kategori": "PL Kosong",
                    "tingkat": "PERINGATAN",
                    "jumlah_fitur": self.empty_count,
                    "deskripsi": "Terdapat poligon dengan nilai penutupan lahan kosong/null (tidak diisi nol).",
                    "detail": "",
                }
            )
        for code, cnt in sorted(self.unknown_codes.items()):
            items.append(
                {
                    "kategori": "Kode PL Tidak Dikenal",
                    "tingkat": "PERINGATAN",
                    "jumlah_fitur": cnt,
                    "deskripsi": (
                        f"Kode numerik PL '{code}' belum ada di lookup/pl_kode_mapping.csv. "
                        "Poligon dipertahankan dengan skor kosong."
                    ),
                    "detail": code,
                }
            )
        for name, cnt in sorted(self.unknown_names.items()):
            items.append(
                {
                    "kategori": "Kelas PL Tidak Dikenal",
                    "tingkat": "PERINGATAN",
                    "jumlah_fitur": cnt,
                    "deskripsi": (
                        f"Kelas PL '{name}' tidak cocok dengan 22 kelas kanonik Lampiran 3 "
                        "maupun lookup/pl_aliases.csv. Poligon dipertahankan dengan skor kosong."
                    ),
                    "detail": name,
                }
            )
        return items


def clean_label(value) -> str:
    """Normalize whitespace without losing original meaning."""
    if value is None or pd.isna(value):
        return ""
    s = re.sub(r"\s+", " ", str(value)).strip()
    return s


def _normalize_slash_key(text: str) -> str:
    """Produce slash-spacing-insensitive lowercase key for matching (e.g., 'Bandara/Pelabuhan')."""
    s = re.sub(r"\s*/\s*", "/", text.lower())
    return re.sub(r"\s+", " ", s).strip()


def _as_clean_code(text: str) -> str | None:
    if _NUMERIC_CODE_RE.fullmatch(text):
        return text.split(".", 1)[0]
    return None


def detect_pl_mode(series: pd.Series) -> str:
    """Auto-detect whether PL column contains KLHK numeric codes, class names, or mixed values."""
    non_empty = [clean_label(v) for v in series.tolist()]
    non_empty = [v for v in non_empty if v != ""]
    if not non_empty:
        return "empty"
    code_count = sum(1 for v in non_empty if _as_clean_code(v) is not None)
    if code_count == len(non_empty):
        return "code"
    if code_count == 0:
        return "name"
    return "mixed"


def normalize_pl_series(
    series: pd.Series,
    canonical_pl_set: set[str],
    alias_map: dict[str, str],
    code_map: dict[str, str],
) -> PLNormalizationResult:
    """Normalize a PL Series (names or KLHK codes) into canonical Lampiran 3 class names."""
    mode = detect_pl_mode(series)

    # Case-insensitive & slash-insensitive lookup maps
    canon_by_key = {_normalize_slash_key(c): c for c in canonical_pl_set}
    alias_by_key = {_normalize_slash_key(k): v for k, v in alias_map.items()}
    clean_code_map = {str(k).strip().split(".", 1)[0]: v for k, v in code_map.items()}

    normalized_vals: list[str | None] = []
    source_kinds: list[str] = []
    unknown_codes: Counter[str] = Counter()
    unknown_names: Counter[str] = Counter()
    alias_hits: Counter[str] = Counter()
    code_hits: Counter[str] = Counter()
    empty_count = 0

    for raw in series.tolist():
        text = clean_label(raw)
        if not text:
            normalized_vals.append(None)
            source_kinds.append("empty")
            empty_count += 1
            continue

        code = _as_clean_code(text)
        if code is not None:
            mapped = clean_code_map.get(code)
            if mapped:
                # Re-canonicalize mapped target just in case user edited alias/casing
                canon = canon_by_key.get(_normalize_slash_key(mapped), mapped)
                normalized_vals.append(canon)
                source_kinds.append("code")
                code_hits[f"{code} -> {canon}"] += 1
            else:
                normalized_vals.append(None)
                source_kinds.append("unknown_code")
                unknown_codes[code] += 1
            continue

        key = _normalize_slash_key(text)
        if key in canon_by_key:
            normalized_vals.append(canon_by_key[key])
            source_kinds.append("exact")
        elif key in alias_by_key:
            target = alias_by_key[key]
            canon = canon_by_key.get(_normalize_slash_key(target), target)
            normalized_vals.append(canon)
            source_kinds.append("alias")
            alias_hits[f"{text} -> {canon}"] += 1
        else:
            normalized_vals.append(None)
            source_kinds.append("unknown_name")
            unknown_names[text] += 1

    return PLNormalizationResult(
        detected_mode=mode,
        normalized=pd.Series(normalized_vals, index=series.index, dtype="object"),
        source_kind=pd.Series(source_kinds, index=series.index, dtype="object"),
        unknown_codes=dict(unknown_codes),
        unknown_names=dict(unknown_names),
        empty_count=empty_count,
        alias_hits=dict(alias_hits),
        code_hits=dict(code_hits),
    )


def match_text_lookup(
    series: pd.Series,
    valid_keys: set[str],
) -> tuple[pd.Series, dict[str, int], int]:
    """Case- & whitespace-normalized exact match for KBA_250 or VGA_250 against lookup keys."""
    key_map = {clean_label(k).lower(): k for k in valid_keys}
    matched: list[str | None] = []
    unknown: Counter[str] = Counter()
    empty_count = 0

    for raw in series.tolist():
        text = clean_label(raw)
        if not text:
            matched.append(None)
            empty_count += 1
            continue
        hit = key_map.get(text.lower())
        if hit is not None:
            matched.append(hit)
        else:
            matched.append(None)
            unknown[text] += 1

    return pd.Series(matched, index=series.index, dtype="object"), dict(unknown), empty_count
