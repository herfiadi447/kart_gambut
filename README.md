# WebGIS Lokal D3TLH Nasional 2025 (BCPI & IKG)

Aplikasi WebGIS lokal berbasis Python/Flask + Leaflet untuk perhitungan spasial sesuai **Petunjuk Teknis Penyusunan D3TLH Nasional 2025** (KLHK):

1. **Modul BCPI** (*Indeks Kontribusi Keanekaragaman Hayati*, hal. cetak 22–25):
   - Menghitung 4 Indeks Jasa Lingkungan Hidup (IJLH):
     - **PGA** (Pengaturan Air): `0.28 × Sba + 0.12 × Sveg + 0.60 × Spl`
     - **PPK** (Penyerap & Penyimpan Karbon): `0.20 × Sba + 0.20 × Sveg + 0.60 × Spl`
     - **PGN** (Penyedia Pangan): `0.28 × Sba + 0.12 × Sveg + 0.60 × Spl_pulau` (7 pulau)
     - **PHK** (Pendukung Habitat & Kehati): `0.24 × Sba + 0.16 × Sveg + 0.60 × Spl` + evaluasi Kriteria Khusus `(a)`, `(b)`, `(c)` (override = `5.0`, dicatat di `KK_PHK`)
   - Komposit `KONTRIBUSI = (PGA + PPK + PGN + PHK) / 4` dan klasifikasi 5 kelas (`KLS_KONTRI`).
   - Output: `KONTRIBUSI_KEHATI.shp` (+ `.dbf/.shx/.prj/.cpg`), `intermediate.gpkg`, dan laporan Excel 4 sheet (`Laporan_BCPI_<run_id>.xlsx`).

2. **Modul IKG** (*Indikator Sebaran Karst dan Gambut*, hal. cetak 25–26):
   - **Tahap 1**: Ekstraksi sebaran karst & gambut dari `KBA_250` (5 kelas default, mendukung pemindaian otomatis & kustomisasi).
   - **Tahap 2**: Spatial `IDENTITY` dengan Penutupan Lahan untuk membentuk `Karst Gambut PL` beserta skor numerik `KLS_KG` (1–5) siap pakai untuk komposit BI (`BI = (KLS_KG + KLS_HAB + KLS_RTE + KLS_KONEK) / 4`).
   - **Opsi lanjutan**: Overlay Batas Administrasi (menghasilkan sheet Excel tambahan `Rekap per Wilayah`) dan opsi peta utuh (*non-karst/gambut* diberi label `Tidak Ada`).
   - Output: `Karst Gambut PL.shp` (+ `.dbf/.shx/.prj/.cpg`), `intermediate.gpkg`, dan laporan Excel (`Laporan_IKG_<run_id>.xlsx`).

---

## Cara Menjalankan

### Opsi 1 — Klik Ganda (Windows)
Jalankan [`run.bat`](run.bat). Skrip akan membuat `.venv` otomatis bila belum ada, memasang paket dari `requirements.txt`, membuka browser ke `http://127.0.0.1:5000`, dan menyalakan server lokal.

### Opsi 2 — Terminal / PowerShell
```powershell
.\.venv\Scripts\python.exe app.py
```
Buka browser ke `http://127.0.0.1:5000` (port dapat diubah via environment variable `PORT`).

---

## Struktur Direktori

```text
.
├── app.py                   # Entry point Flask WebGIS
├── run.bat                  # Launcher Windows sekali klik
├── requirements.txt         # Dependensi Python
├── core/                    # Utilitas inti bersama (CRS, I/O, normalisasi PL, ekspor, API data/lookup/runs)
├── modules/
│   ├── bcpi/                # Engine & route API khusus Modul BCPI (/api/bcpi/*)
│   └── ikg/                 # Engine & route API khusus Modul IKG (/api/ikg/*)
├── lookup/                  # Tabel skor CSV hasil ekstraksi Juknis (dapat diedit langsung di UI)
├── data_input/              # Dataset spasial input (read-only: SHP, GPKG, GeoJSON)
├── output/                  # Hasil terisolasi per modul & run: output/<bcpi|ikg>/<run_id>/
├── templates/index.html     # Antarmuka WebGIS 4 tab (Data, BCPI, Karst-Gambut, Hasil)
├── static/                  # Gaya CSS & skrip Leaflet/UI
├── scripts/extract_lookup.py# Utilitas ekstraksi tabel PDF -> lookup/*.csv
└── tests/                   # Pengujian otomatis pytest (core, BCPI, IKG, regresi E2E)
```

---

## Alur Kerja Singkat

1. **Tab Data**: Unggah (klik atau *drag & drop*) file `.zip` (SHP), `.shp` + sidecar, `.gpkg`, atau `.geojson` ke `data_input/`, inspeksi CRS/kolom, pratinjau di peta, atau sunting tabel skor/alias di `lookup/` lewat Editor Lookup.
2. **Tab BCPI / Karst-Gambut**: Pilih layer Ekoregion & Penutupan Lahan, sesuaikan parameter (kolom, pulau, preset skor, batas administrasi, opsi audit), lalu jalankan analisis.
3. **Tab Hasil**: Pantau ringkasan KPI, grafik & tabel rekap luas (ha), laporan QA, klik poligon di peta untuk melihat jejak perhitungan rinci, unduh paket **SHP + Excel (.zip)**, atau hapus run lama.

---

## Prinsip Kualitas & Transparansi Konflik Dokumen

- **Input Read-Only & Output Terisolasi**: File di `data_input/` tidak pernah dimodifikasi; setiap run menulis ke `output/<modul>/<run_id>/`.
- **CRS Metrik Otomatis**: Perhitungan luas otomatis memilih zona **UTM** tunggal jika wilayah berada dalam 1 zona, atau **EPSG:6933** (Equal-Area Global) bila melintasi batas zona UTM; pratinjau peta disajikan dalam `EPSG:4326`.
- **Kompatibilitas Shapefile**: Seluruh nama field DBF dijaga ≤ 10 karakter dengan file lengkap (`.shp`, `.dbf`, `.shx`, `.prj`, `.cpg`).
- **Normalisasi PL & QA**: Mendukung nama kelas, alias RBI/SNI (`lookup/pl_aliases.csv`), dan kode numerik KLHK (`lookup/pl_kode_mapping.csv`). Kelas tidak dikenal tidak pernah diisi `0` secara diam-diam dan selalu dicatat di tab/sheet **QA**.
- **Konflik Dokumen #1–#5**:
  - **#1 (IKG hal. 26)**: Perbedaan skor Tabel 2-3 vs Query ArcGIS pada *Lahan Terbuka*, *Savana/ Padang Rumput*, dan *Tubuh Air* disediakan sebagai preset eksplisit + mode manual.
  - **#2 (BCPI hal. 22 & 24)**: Typo `PYP`/`PPP_23` dibakukan menjadi `PGA/PPK/PGN/PHK`.
  - **#3 (Lampiran 3)**: Kolom `PYA` (Penyedia Air) diabaikan pada BCPI.
  - **#4 (BCPI hal. 24–25)**: Default klasifikasi memakai rentang tetap Tabel 2-2 (`<=`), dengan opsi *Natural Breaks (Fisher-Jenks)*.
  - **#5 (Lampiran 3 PGN Jawa)**: Anomali skor `0` pada *Permukiman Transmigrasi* (Jawa) dipertahankan sesuai PDF dan dilaporkan di QA.

---

## Menjalankan Pengujian Otomatis

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
