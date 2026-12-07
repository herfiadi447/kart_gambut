"""Extract lookup tables from 'Petunjuk Teknis Penyusunan D3TLH Nasional 2025' using pdfplumber."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pdfplumber

WORKSPACE = Path(__file__).resolve().parent.parent
PDF_PATH = WORKSPACE / "Petunjuk Teknis Penyusunan D3TLH Nasional 2025 (2).pdf"
OUT_DIR = WORKSPACE / "lookup"


def clean_text(val: str | None) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", val).strip()


def parse_int_score(val: str) -> int | None:
    s = clean_text(val)
    if re.fullmatch(r"\d+", s):
        return int(s)
    return None


def extract_all() -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (WORKSPACE / "data_input").mkdir(parents=True, exist_ok=True)
    (WORKSPACE / "output").mkdir(parents=True, exist_ok=True)

    kba_rows: list[dict] = []
    kva_rows: list[dict] = []
    pl_general_rows: list[dict] = []
    pl_pgn_rows: list[dict] = []
    bcpi_class_rows: list[dict] = []
    ikg_table23_raw: list[dict] = []

    with pdfplumber.open(PDF_PATH) as pdf:
        # 1. Tabel 2-2 (BCPI classification) - PDF page 34 (index 33)
        for tbl in pdf.pages[33].extract_tables():
            for row in tbl:
                cells = [clean_text(c) for c in row]
                if not any(cells) or cells[0].lower() == "klasifikasi":
                    continue
                bcpi_class_rows.append(
                    {
                        "klasifikasi": cells[0],
                        "nilai_indeks_teks": cells[1],
                        "skor": parse_int_score(cells[2]),
                    }
                )

        # 2. Tabel 2-3 (IKG classification) - PDF page 36 (index 35)
        for tbl in pdf.pages[35].extract_tables():
            for row in tbl:
                cells = [clean_text(c) for c in row]
                if not any(cells) or cells[0].lower() == "klasifikasi":
                    continue
                ikg_table23_raw.append(
                    {
                        "klasifikasi": cells[0],
                        "nilai_indeks": parse_int_score(cells[1]),
                        "hasil_analisis": cells[2],
                    }
                )

        # 3. Lampiran 1: KBA - PDF pages 122-125 (indices 121..124)
        for p_idx in range(121, 125):
            for tbl in pdf.pages[p_idx].extract_tables():
                for row in tbl:
                    cells = [clean_text(c) for c in row]
                    if not any(cells) or "karakteristik bentang alam" in cells[0].lower():
                        continue
                    if len(cells) < 7 or not cells[0]:
                        continue
                    kba_rows.append(
                        {
                            "kba_250": cells[0],
                            "PGA": parse_int_score(cells[1]),
                            "PHK": parse_int_score(cells[2]),
                            "PPK": parse_int_score(cells[3]),
                            "PYA": parse_int_score(cells[4]),
                            "PGN": parse_int_score(cells[5]),
                            "PKU": parse_int_score(cells[6]),
                        }
                    )

        # 4. Lampiran 2: KVA - PDF pages 126-129 (indices 125..128)
        for p_idx in range(125, 129):
            for tbl_idx, tbl in enumerate(pdf.pages[p_idx].extract_tables()):
                # On PDF page 129 (index 128), table 0 is Lampiran 2 continuation, table 1 is Lampiran 3A start
                if p_idx == 128 and tbl_idx > 0:
                    continue
                for row in tbl:
                    cells = [clean_text(c) for c in row]
                    if not any(cells) or "karakteristik vegetasi alami" in cells[0].lower():
                        continue
                    if len(cells) < 7 or not cells[0]:
                        continue
                    kva_rows.append(
                        {
                            "vga_250": cells[0],
                            "PGA": parse_int_score(cells[1]),
                            "PHK": parse_int_score(cells[2]),
                            "PPK": parse_int_score(cells[3]),
                            "PYA": parse_int_score(cells[4]),
                            "PGN": parse_int_score(cells[5]),
                            "PKU": parse_int_score(cells[6]),
                        }
                    )

        # 5. Lampiran 3A: PL general (PGA, PHK, PPK, PYA) - PDF page 129 table 1 & page 130 table 0
        pl_gen_tables = [
            pdf.pages[128].extract_tables()[1],
            pdf.pages[129].extract_tables()[0],
        ]
        for tbl in pl_gen_tables:
            for row in tbl:
                cells = [clean_text(c) for c in row]
                if not any(cells):
                    continue
                if "karakteristik" in cells[0].lower() or "penutupan lahan" in cells[0].lower():
                    continue
                if len(cells) < 5 or not cells[0]:
                    continue
                pl_general_rows.append(
                    {
                        "pl": cells[0],
                        "PGA": parse_int_score(cells[1]),
                        "PHK": parse_int_score(cells[2]),
                        "PPK": parse_int_score(cells[3]),
                        "PYA": parse_int_score(cells[4]),
                    }
                )

        # 6. Lampiran 3B: PL PGN per pulau - PDF page 130 table 1 & page 131 table 0
        pl_pgn_tables = [
            pdf.pages[129].extract_tables()[1],
            pdf.pages[130].extract_tables()[0],
        ]
        for tbl in pl_pgn_tables:
            pending_label = ""
            for row in tbl:
                raw_col0 = row[0] or ""
                cells = [clean_text(c) for c in row]
                if not any(cells):
                    continue
                if "penutupan lahan" in cells[0].lower():
                    # Handle missing border between header "Penutupan Lahan" and first data row ("Lahan Terbuka")
                    lines = [ln.strip() for ln in raw_col0.splitlines() if ln.strip()]
                    if len(lines) > 1:
                        pending_label = " ".join(lines[1:])
                    continue
                if len(cells) < 8:
                    continue
                label = cells[0]
                scores = [parse_int_score(cells[i]) for i in range(1, 8)]
                if not label and pending_label and all(s is not None for s in scores):
                    label = pending_label
                    pending_label = ""
                if not label or any(s is None for s in scores):
                    continue
                pl_pgn_rows.append(
                    {
                        "pl": label,
                        "Sumatera": scores[0],
                        "Jawa": scores[1],
                        "Kalimantan": scores[2],
                        "Bali_Nusra": scores[3],
                        "Maluku": scores[4],
                        "Sulawesi": scores[5],
                        "Papua": scores[6],
                    }
                )

        # 7. Extract default 5 Karst & Gambut KBA_250 classes directly from query text on PDF p.35 (printed p.25)
        p35_text = pdf.pages[34].extract_text() or ""
        karst_gambut_classes = [
            clean_text(m)
            for m in re.findall(r'"KBA_250"\s*=\s*\'([^\']+)\'', p35_text, flags=re.DOTALL)
        ]

    def write_csv(filename: str, rows: list[dict], fieldnames: list[str]) -> None:
        with (OUT_DIR / filename).open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    write_csv("lampiran1_kba.csv", kba_rows, ["kba_250", "PGA", "PHK", "PPK", "PYA", "PGN", "PKU"])
    write_csv("lampiran2_kva.csv", kva_rows, ["vga_250", "PGA", "PHK", "PPK", "PYA", "PGN", "PKU"])
    write_csv("lampiran3_pl_jasa.csv", pl_general_rows, ["pl", "PGA", "PHK", "PPK", "PYA"])
    write_csv(
        "lampiran3_pl_pgn_pulau.csv",
        pl_pgn_rows,
        ["pl", "Sumatera", "Jawa", "Kalimantan", "Bali_Nusra", "Maluku", "Sulawesi", "Papua"],
    )

    # BCPI classification (Tabel 2-2 + inclusive upper bounds from query on printed pp. 24-25)
    bcpi_lookup = [
        {"skor": 1, "kelas": "Sangat Rendah", "min_exclusive": "", "max_inclusive": "1.8", "sumber": "Tabel 2-2 & Query hal. 24"},
        {"skor": 2, "kelas": "Rendah", "min_exclusive": "1.8", "max_inclusive": "2.6", "sumber": "Tabel 2-2 & Query hal. 24"},
        {"skor": 3, "kelas": "Sedang", "min_exclusive": "2.6", "max_inclusive": "3.4", "sumber": "Tabel 2-2 & Query hal. 24"},
        {"skor": 4, "kelas": "Tinggi", "min_exclusive": "3.4", "max_inclusive": "4.2", "sumber": "Tabel 2-2 & Query hal. 25"},
        {"skor": 5, "kelas": "Sangat Tinggi", "min_exclusive": "4.2", "max_inclusive": "", "sumber": "Tabel 2-2 & Query hal. 25"},
    ]
    write_csv(
        "bcpi_klasifikasi.csv",
        bcpi_lookup,
        ["skor", "kelas", "min_exclusive", "max_inclusive", "sumber"],
    )

    # IKG default karst & gambut classes (from query on printed p. 25)
    write_csv(
        "ikg_karst_gambut_default.csv",
        [{"kba_250": c, "sumber": "Query hal. cetak 25 (PDF hal. 35)"} for c in karst_gambut_classes],
        ["kba_250", "sumber"],
    )

    # IKG KLS_KG lookup (Preset A = Tabel 2-3, Preset B = Query ArcGIS hal. 26)
    ikg_preset_a = {
        "Permukiman": 1,
        "Permukiman Transmigrasi": 1,
        "Bandara/ Pelabuhan": 1,
        "Pertambangan": 1,
        "Pertanian Lahan Kering": 2,
        "Pertanian Lahan Kering Campur": 2,
        "Perkebunan": 2,
        "Sawah": 2,
        "Tambak": 2,
        "Lahan Terbuka": 2,
        "Hutan Tanaman": 3,
        "Rawa": 3,
        "Semak Belukar": 3,
        "Semak Belukar Rawa": 3,
        "Tubuh Air": 3,
        "Hutan Rawa Primer": 4,
        "Hutan Rawa Sekunder": 4,
        "Savana/ Padang Rumput": 4,
        "Hutan Lahan Kering Primer": 5,
        "Hutan Lahan Kering Sekunder": 5,
        "Hutan Mangrove Primer": 5,
        "Hutan Mangrove Sekunder": 5,
    }
    ikg_preset_b = {
        **ikg_preset_a,
        "Lahan Terbuka": 1,
        "Tubuh Air": 5,
        "Savana/ Padang Rumput": 5,
    }
    ikg_rows = [
        {
            "pl": r["pl"],
            "preset_a_tabel_2_3": ikg_preset_a.get(r["pl"]),
            "preset_b_query_arcgis": ikg_preset_b.get(r["pl"]),
            "konflik": "YA" if ikg_preset_a.get(r["pl"]) != ikg_preset_b.get(r["pl"]) else "TIDAK",
        }
        for r in pl_general_rows
    ]
    write_csv("ikg_skor_pl.csv", ikg_rows, ["pl", "preset_a_tabel_2_3", "preset_b_query_arcgis", "konflik"])

    # Default PL aliases (from prompt + PDF query vs Lampiran 3 variations)
    pl_aliases = [
        {"alias": "Pemukiman", "canonical_pl": "Permukiman"},
        {"alias": "Belukar", "canonical_pl": "Semak Belukar"},
        {"alias": "Belukar Rawa", "canonical_pl": "Semak Belukar Rawa"},
        {"alias": "Tanah Terbuka", "canonical_pl": "Lahan Terbuka"},
        {"alias": "Transmigrasi", "canonical_pl": "Permukiman Transmigrasi"},
        {"alias": "Badan Air", "canonical_pl": "Tubuh Air"},
        {"alias": "Savanna", "canonical_pl": "Savana/ Padang Rumput"},
        {"alias": "Savana", "canonical_pl": "Savana/ Padang Rumput"},
        {"alias": "Savanna/ Padang Rumput", "canonical_pl": "Savana/ Padang Rumput"},
        {"alias": "Savanna/Padang Rumput", "canonical_pl": "Savana/ Padang Rumput"},
        {"alias": "Savana/Padang Rumput", "canonical_pl": "Savana/ Padang Rumput"},
        {"alias": "Padang Rumput", "canonical_pl": "Savana/ Padang Rumput"},
        {"alias": "Pertanian Lahan Kering Campuran", "canonical_pl": "Pertanian Lahan Kering Campur"},
        {"alias": "Bandara/Pelabuhan", "canonical_pl": "Bandara/ Pelabuhan"},
    ]
    write_csv("pl_aliases.csv", pl_aliases, ["alias", "canonical_pl"])

    # PL numeric code mapping: ONLY entries explicitly named in the PDF (no fabricated codes)
    # Note: PDF does not contain a complete KLHK numeric code table; user can edit/extend this CSV.
    pl_kode_rows = [
        {"kode_pl": "2010", "canonical_pl": "Perkebunan", "sumber_pdf": "Hal. cetak 56 (PDF hal. 66): Kebun (2010)"},
    ]
    write_csv("pl_kode_mapping.csv", pl_kode_rows, ["kode_pl", "canonical_pl", "sumber_pdf"])

    def validate_table(name: str, rows: list[dict], key_col: str, score_cols: list[str]) -> dict:
        keys = [r[key_col] for r in rows]
        dups = sorted({k for k in keys if keys.count(k) > 1})
        out_of_range = []
        nulls = []
        for idx, r in enumerate(rows, 1):
            for col in score_cols:
                v = r[col]
                if v is None:
                    nulls.append((idx, r[key_col], col))
                elif not (1 <= v <= 5):
                    out_of_range.append((idx, r[key_col], col, v))
        return {
            "table": name,
            "row_count": len(rows),
            "duplicates": dups,
            "null_scores": nulls,
            "out_of_range_1_5": out_of_range,
        }

    kba_set = {r["kba_250"] for r in kba_rows}
    return {
        "lampiran1_kba": validate_table("lampiran1_kba", kba_rows, "kba_250", ["PGA", "PHK", "PPK", "PYA", "PGN", "PKU"]),
        "lampiran2_kva": validate_table("lampiran2_kva", kva_rows, "vga_250", ["PGA", "PHK", "PPK", "PYA", "PGN", "PKU"]),
        "lampiran3_pl_jasa": validate_table("lampiran3_pl_jasa", pl_general_rows, "pl", ["PGA", "PHK", "PPK", "PYA"]),
        "lampiran3_pl_pgn_pulau": validate_table(
            "lampiran3_pl_pgn_pulau",
            pl_pgn_rows,
            "pl",
            ["Sumatera", "Jawa", "Kalimantan", "Bali_Nusra", "Maluku", "Sulawesi", "Papua"],
        ),
        "ikg_skor_pl": validate_table("ikg_skor_pl", ikg_rows, "pl", ["preset_a_tabel_2_3", "preset_b_query_arcgis"]),
        "pl_keys_match": [r["pl"] for r in pl_general_rows] == [r["pl"] for r in pl_pgn_rows],
        "karst_gambut_extracted_count": len(karst_gambut_classes),
        "karst_gambut_all_in_lampiran1": all(c in kba_set for c in karst_gambut_classes),
        "karst_gambut_classes": karst_gambut_classes,
        "pl_kode_mapping_count": len(pl_kode_rows),
    }


if __name__ == "__main__":
    summary = extract_all()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
