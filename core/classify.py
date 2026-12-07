"""Fixed-range classification helpers (inclusive upper bounds per D3TLH 2025 queries)."""

from __future__ import annotations

import pandas as pd

# Fixed ranges from Tabel 2-2 & ArcGIS query (printed pp. 24-25)
# Uses inclusive upper bounds (<=) so no gaps exist (e.g. 1.805 falls into Rendah).
BCPI_CLASS_RULES: list[tuple[float | None, float | None, str, int]] = [
    (None, 1.8, "Sangat Rendah", 1),
    (1.8, 2.6, "Rendah", 2),
    (2.6, 3.4, "Sedang", 3),
    (3.4, 4.2, "Tinggi", 4),
    (4.2, None, "Sangat Tinggi", 5),
]

SCORE_TO_LABEL_5: dict[int, str] = {
    1: "Sangat Rendah",
    2: "Rendah",
    3: "Sedang",
    4: "Tinggi",
    5: "Sangat Tinggi",
}

CLASS_COLORS_5: dict[str, str] = {
    "Sangat Rendah": "#d73027",
    "Rendah": "#fc8d59",
    "Sedang": "#fee08b",
    "Tinggi": "#91cf60",
    "Sangat Tinggi": "#1a9850",
    "Tidak Dievaluasi / Tanpa Skor": "#9e9e9e",
}


def classify_value(
    val: float | None,
    rules: list[tuple[float | None, float | None, str, int]] = BCPI_CLASS_RULES,
) -> tuple[str | None, int | None]:
    """Classify a single numeric score using inclusive upper bounds (min_excl < v <= max_incl)."""
    if val is None or pd.isna(val):
        return None, None
    v = float(val)
    for lo_excl, hi_incl, label, score in rules:
        lo_ok = True if lo_excl is None else (v > lo_excl)
        hi_ok = True if hi_incl is None else (v <= hi_incl)
        if lo_ok and hi_ok:
            return label, score
    return None, None


def classify_series(
    series: pd.Series,
    rules: list[tuple[float | None, float | None, str, int]] = BCPI_CLASS_RULES,
) -> tuple[pd.Series, pd.Series]:
    """Classify a pandas Series into (label_series, integer_score_series)."""
    labels: list[str | None] = []
    scores: list[int | None] = []
    for val in series.tolist():
        lbl, sc = classify_value(val, rules=rules)
        labels.append(lbl)
        scores.append(sc)
    return (
        pd.Series(labels, index=series.index, dtype="object"),
        pd.Series(scores, index=series.index, dtype="Int64"),
    )
