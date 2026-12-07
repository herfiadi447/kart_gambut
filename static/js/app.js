(() => {
  // 5-class color palette shared with core/classify.py
  const CLASS_COLORS = {
    "Sangat Rendah": "#d73027",
    "Rendah": "#fc8d59",
    "Sedang": "#fee08b",
    "Tinggi": "#91cf60",
    "Sangat Tinggi": "#1a9850",
    "Tidak Ada": "#e5e7eb",
    "Tidak Dievaluasi / Tanpa Skor": "#9e9e9e",
  };

  const ROLE_META = {
    ekoregion: { label: "Ekoregion", cls: "role-eko" },
    penutupan_lahan: { label: "Penutupan Lahan", cls: "role-pl" },
    batas_administrasi: { label: "Batas Administrasi", cls: "role-adm" },
    lainnya: { label: "Lainnya", cls: "" },
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtNum(v, digits = 3) {
    if (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) return "-";
    return Number(v).toFixed(digits);
  }

  function fmtIdNum(v, maxDigits = 2) {
    if (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) return "-";
    return Number(v).toLocaleString("id-ID", { maximumFractionDigits: maxDigits });
  }

  function showToast(message, type = "ok") {
    const box = document.getElementById("toast-container");
    if (!box) return;
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    box.appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  // Leaflet map with multiple basemaps and isolated layer groups per module
  const map = L.map("map").setView([-2.5, 118.0], 5);
  const osm = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap contributors",
  }).addTo(map);
  const cartoLight = L.tileLayer("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png", {
    attribution: "&copy; OpenStreetMap &copy; CARTO",
  });
  const esriSat = L.tileLayer(
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    { attribution: "Tiles &copy; Esri" }
  );

  const inputLayerGroup = L.layerGroup().addTo(map);
  const bcpiLayerGroup = L.layerGroup().addTo(map);
  const ikgLayerGroup = L.layerGroup().addTo(map);

  L.control
    .layers(
      {
        OpenStreetMap: osm,
        "Positron (Terang)": cartoLight,
        "Citra Satelit (Esri)": esriSat,
      },
      {
        "Input — Pratinjau": inputLayerGroup,
        "BCPI — KONTRIBUSI_KEHATI": bcpiLayerGroup,
        "IKG — Karst Gambut PL": ikgLayerGroup,
      }
    )
    .addTo(map);

  // Isolated state per tab/module
  const dataState = { datasets: [], activePath: null };
  const bcpiState = { config: null };
  const ikgState = { config: null, kbaOptions: [], selectedKba: new Set() };
  const resultState = { runs: [], activeRun: null };
  let activeOpacity = 0.72;

  // Map UI controls: Sidebar toggle, Legend toggle, Opacity slider, Clear Map
  const sidebarEl = document.getElementById("sidebar");
  const toggleSidebarBtn = document.getElementById("btn-toggle-sidebar");
  toggleSidebarBtn.addEventListener("click", () => {
    const collapsed = sidebarEl.classList.toggle("collapsed");
    toggleSidebarBtn.innerHTML = collapsed ? "&rsaquo;" : "&lsaquo;";
    setTimeout(() => map.invalidateSize(), 230);
  });

  const legendBody = document.getElementById("legend-body");
  const toggleLegendBtn = document.getElementById("btn-toggle-legend");
  toggleLegendBtn.addEventListener("click", () => {
    const collapsed = legendBody.classList.toggle("collapsed");
    toggleLegendBtn.innerHTML = collapsed ? "+" : "&minus;";
  });

  const opacitySlider = document.getElementById("map-opacity-slider");
  const opacityVal = document.getElementById("map-opacity-val");
  function applyLayerOpacity(group, op) {
    group.eachLayer((geoLayer) => {
      if (typeof geoLayer.setStyle === "function") {
        geoLayer.setStyle((feat) => {
          const props = (feat && feat.properties) || {};
          const label = props.KLS_KONTRI ?? props.KLS_KG_LBL;
          const isTidakAda = label === "Tidak Ada";
          return { fillOpacity: isTidakAda ? Math.min(op, 0.48) : op };
        });
      }
    });
  }
  opacitySlider.addEventListener("input", () => {
    const pct = Number(opacitySlider.value);
    activeOpacity = pct / 100;
    opacityVal.textContent = `${pct}%`;
    applyLayerOpacity(bcpiLayerGroup, activeOpacity);
    applyLayerOpacity(ikgLayerGroup, activeOpacity);
  });

  document.getElementById("btn-clear-map").addEventListener("click", () => {
    inputLayerGroup.clearLayers();
    bcpiLayerGroup.clearLayers();
    ikgLayerGroup.clearLayers();
    showToast("Layer peta dibersihkan.");
  });

  // Tab navigation
  function activateTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const isAct = b.dataset.tab === tabName;
      b.classList.toggle("active", isAct);
      b.setAttribute("aria-selected", String(isAct));
    });
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  }
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => activateTab(btn.dataset.tab));
  });

  // =========================================================================
  // 1. DATA MANAGER & LOOKUP EDITOR
  // =========================================================================
  const fileInput = document.getElementById("file-upload");
  const dropzone = document.getElementById("dropzone");
  const uploadFileList = document.getElementById("upload-file-list");
  let droppedFiles = null;

  function renderSelectedFiles(files) {
    if (!files || !files.length) {
      uploadFileList.textContent = "Belum ada file dipilih";
      return;
    }
    const names = Array.from(files).map((f) => f.name);
    uploadFileList.textContent =
      names.length <= 3 ? names.join(", ") : `${names.slice(0, 2).join(", ")} (+${names.length - 2} file)`;
  }

  fileInput.addEventListener("change", () => {
    droppedFiles = null;
    renderSelectedFiles(fileInput.files);
  });

  ["dragenter", "dragover"].forEach((ev) => {
    dropzone.addEventListener(ev, (e) => {
      e.preventDefault();
      dropzone.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach((ev) => {
    dropzone.addEventListener(ev, (e) => {
      e.preventDefault();
      dropzone.classList.remove("drag-over");
    });
  });
  dropzone.addEventListener("drop", (e) => {
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      droppedFiles = e.dataTransfer.files;
      renderSelectedFiles(droppedFiles);
    }
  });

  async function loadDatasets() {
    const listEl = document.getElementById("dataset-list");
    const res = await fetch("/api/data/list");
    const data = await res.json();
    dataState.datasets = data.datasets || [];

    const countEl = document.getElementById("tab-count-data");
    const labelEl = document.getElementById("dataset-count-label");
    if (countEl) countEl.textContent = String(dataState.datasets.length);
    if (labelEl) labelEl.textContent = `${dataState.datasets.length} file`;

    if (dataState.datasets.length === 0) {
      listEl.innerHTML = `<div class="hint">Belum ada file di <code>data_input/</code>. Unggah file atau salin langsung ke folder tersebut lalu klik Muat Ulang.</div>`;
    } else {
      listEl.innerHTML = dataState.datasets
        .map((ds) => {
          const isAct = dataState.activePath === ds.path;
          const badge = ds.valid
            ? `<span class="badge ok">${esc(ds.format)} &bull; ${fmtIdNum(ds.feature_count, 0)} fitur</span>`
            : `<span class="badge err">Error: ${esc(ds.error || "Invalid")}</span>`;
          const role = ROLE_META[ds.role_hint] || ROLE_META.lainnya;
          const roleBadge = `<span class="badge ${role.cls}">${esc(role.label)}</span>`;
          return `
            <div class="dataset-item ${isAct ? "active" : ""}" data-path="${esc(ds.path)}">
              <div class="item-title"><strong>${esc(ds.path)}</strong> ${badge} ${roleBadge}</div>
              <div class="meta">CRS: ${esc(ds.crs || "-")} | Geometri: ${esc(ds.geometry_type || "-")}</div>
              <div class="row-actions">
                <button class="btn compact" onclick="window.inspectDataset('${encodeURIComponent(ds.path)}')">Inspeksi</button>
                <button class="btn compact" onclick="window.previewDataset('${encodeURIComponent(ds.path)}')">Tampilkan di Peta</button>
              </div>
            </div>`;
        })
        .join("");
    }
    populateDatasetDropdowns();
  }

  function highlightActiveDataset(path) {
    dataState.activePath = path;
    document.querySelectorAll(".dataset-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.path === path);
    });
  }

  function findDataset(path) {
    return dataState.datasets.find((d) => d.path === path) || null;
  }

  function populateColumnSelect(selectEl, columns, preferredNames) {
    if (!columns || !columns.length) {
      selectEl.innerHTML = `<option value="">-- Tidak ada kolom --</option>`;
      return;
    }
    selectEl.innerHTML = columns.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    const lowerMap = new Map(columns.map((c) => [c.toLowerCase(), c]));
    for (const pref of preferredNames) {
      if (lowerMap.has(pref.toLowerCase())) {
        selectEl.value = lowerMap.get(pref.toLowerCase());
        return;
      }
    }
  }

  function populateDatasetDropdowns() {
    const validDs = dataState.datasets.filter((d) => d.valid);
    const ekoHint = validDs.find((d) => d.role_hint === "ekoregion");
    const plHint = validDs.find((d) => d.role_hint === "penutupan_lahan");

    const optsHtml = validDs.length
      ? validDs.map((d) => `<option value="${esc(d.path)}">${esc(d.path)} (${d.feature_count} fitur)</option>`).join("")
      : `<option value="">-- Unggah data di tab Data dulu --</option>`;

    // BCPI dropdowns
    const bcpiEko = document.getElementById("bcpi-eko-select");
    const bcpiPl = document.getElementById("bcpi-pl-select");
    const bcpiPulauLayer = document.getElementById("bcpi-pulau-layer-select");
    const prevBcpiEko = bcpiEko.value;
    const prevBcpiPl = bcpiPl.value;

    bcpiEko.innerHTML = optsHtml;
    bcpiPl.innerHTML = optsHtml;
    bcpiPulauLayer.innerHTML =
      `<option value="">-- Tidak pakai (gunakan pilihan manual) --</option>` +
      validDs.map((d) => `<option value="${esc(d.path)}">${esc(d.path)}</option>`).join("");

    if (prevBcpiEko && findDataset(prevBcpiEko)) bcpiEko.value = prevBcpiEko;
    else if (ekoHint) bcpiEko.value = ekoHint.path;

    if (prevBcpiPl && findDataset(prevBcpiPl)) bcpiPl.value = prevBcpiPl;
    else if (plHint) bcpiPl.value = plHint.path;

    // Optional PHK support checkboxes
    const phkSupportEl = document.getElementById("bcpi-phk-support-list");
    if (!validDs.length) {
      phkSupportEl.innerHTML = `<div class="hint">Belum ada layer opsional di <code>data_input/</code>.</div>`;
    } else {
      phkSupportEl.innerHTML = validDs
        .map(
          (d) => `
          <label class="check-row">
            <input type="checkbox" class="bcpi-phk-sup-cb" value="${esc(d.path)}" />
            <span>${esc(d.path)}</span>
          </label>`
        )
        .join("");
      phkSupportEl.querySelectorAll(".bcpi-phk-sup-cb").forEach((cb) => {
        cb.addEventListener("change", updatePhkWarningVisibility);
      });
    }
    updatePhkWarningVisibility();

    // IKG dropdowns
    const ikgEko = document.getElementById("ikg-eko-select");
    const ikgPl = document.getElementById("ikg-pl-select");
    const ikgAdmin = document.getElementById("ikg-admin-select");
    const prevIkgEko = ikgEko.value;
    const prevIkgPl = ikgPl.value;
    const prevIkgAdmin = ikgAdmin.value;

    ikgEko.innerHTML = optsHtml;
    ikgPl.innerHTML = optsHtml;
    ikgAdmin.innerHTML =
      `<option value="">-- Otomatis pakai kolom wilayah di Ekoregion (jika ada) --</option>` +
      validDs.map((d) => `<option value="${esc(d.path)}">${esc(d.path)} (${d.feature_count} fitur)</option>`).join("");

    if (prevIkgEko && findDataset(prevIkgEko)) ikgEko.value = prevIkgEko;
    else if (ekoHint) ikgEko.value = ekoHint.path;

    if (prevIkgPl && findDataset(prevIkgPl)) ikgPl.value = prevIkgPl;
    else if (plHint) ikgPl.value = plHint.path;

    if (prevIkgAdmin && findDataset(prevIkgAdmin)) ikgAdmin.value = prevIkgAdmin;

    syncBcpiColumns();
    syncIkgColumns();
  }

  function syncBcpiColumns() {
    const eko = findDataset(document.getElementById("bcpi-eko-select").value);
    const pl = findDataset(document.getElementById("bcpi-pl-select").value);
    populateColumnSelect(document.getElementById("bcpi-kba-col"), eko ? eko.columns : [], ["KBA_250", "kba"]);
    populateColumnSelect(document.getElementById("bcpi-vga-col"), eko ? eko.columns : [], ["VGA_250", "vga"]);
    populateColumnSelect(
      document.getElementById("bcpi-pl-col"),
      pl ? pl.columns : [],
      pl && pl.suggested_pl_cols && pl.suggested_pl_cols.length ? pl.suggested_pl_cols : ["PL23", "PL24", "PL"]
    );
  }

  function syncIkgColumns() {
    const eko = findDataset(document.getElementById("ikg-eko-select").value);
    const pl = findDataset(document.getElementById("ikg-pl-select").value);
    const admPath = document.getElementById("ikg-admin-select").value;
    const adm = findDataset(admPath);
    populateColumnSelect(document.getElementById("ikg-kba-col"), eko ? eko.columns : [], ["KBA_250", "kba"]);
    populateColumnSelect(
      document.getElementById("ikg-pl-col"),
      pl ? pl.columns : [],
      pl && pl.suggested_pl_cols && pl.suggested_pl_cols.length ? pl.suggested_pl_cols : ["PL23", "PL24", "PL"]
    );
    document.getElementById("ikg-admin-col-wrap").classList.toggle("hidden", !adm);
    if (adm) {
      populateColumnSelect(
        document.getElementById("ikg-admin-col"),
        adm.columns,
        ["KECAMATAN", "WADMKC", "DESA", "WADMKD", "KABUPATEN", "WADMKK", "NAMOBJ", "PROVINSI"]
      );
    }
  }

  function updatePhkWarningVisibility() {
    const checked = document.querySelectorAll(".bcpi-phk-sup-cb:checked").length;
    document.getElementById("bcpi-phk-a-warning").classList.toggle("hidden", checked > 0);
  }

  document.getElementById("bcpi-eko-select").addEventListener("change", syncBcpiColumns);
  document.getElementById("bcpi-pl-select").addEventListener("change", syncBcpiColumns);
  document.getElementById("ikg-eko-select").addEventListener("change", syncIkgColumns);
  document.getElementById("ikg-pl-select").addEventListener("change", syncIkgColumns);
  document.getElementById("ikg-admin-select").addEventListener("change", syncIkgColumns);

  window.inspectDataset = async (encodedPath) => {
    const path = decodeURIComponent(encodedPath);
    highlightActiveDataset(path);
    const box = document.getElementById("dataset-detail");
    box.classList.remove("empty-hint");
    box.textContent = "Memeriksa dataset...";
    const res = await fetch(`/api/data/inspect?path=${encodeURIComponent(path)}`);
    const data = await res.json();
    if (data.status !== "ok") {
      box.innerHTML = `<span class="status-msg err">${esc(data.message)}</span>`;
      return;
    }
    const m = data.metadata;
    const mc = data.metric_crs;
    box.innerHTML = `
      <div><strong>File:</strong> ${esc(m.path)}</div>
      <div><strong>CRS Asli:</strong> ${esc(m.crs || "Tidak ada")}</div>
      <div><strong>CRS Luas Otomatis:</strong> ${mc ? `${esc(mc.label)} — ${esc(mc.reason)}` : "-"}</div>
      <div><strong>Jumlah Fitur:</strong> ${fmtIdNum(m.feature_count, 0)} (${esc(m.geometry_type)})</div>
      <div><strong>Mode PL Terdeteksi:</strong> ${esc(data.detected_pl_mode || "-")}</div>
      <div><strong>Kolom (${m.columns.length}):</strong> <code>${esc(m.columns.join(", "))}</code></div>
    `;
  };

  window.previewDataset = async (encodedPath) => {
    const path = decodeURIComponent(encodedPath);
    highlightActiveDataset(path);
    const res = await fetch(`/api/data/preview?path=${encodeURIComponent(path)}`);
    const data = await res.json();
    if (data.status !== "ok") return showToast(data.message || "Gagal memuat pratinjau.", "err");
    inputLayerGroup.clearLayers();
    const geo = L.geoJSON(data.geojson, {
      style: { color: "#1d4ed8", weight: 1.1, fillOpacity: 0.22 },
      onEachFeature: (feat, layer) => {
        const rows = Object.entries(feat.properties || {})
          .map(([k, v]) => `<tr><td><strong>${esc(k)}</strong></td><td>${esc(v ?? "-")}</td></tr>`)
          .join("");
        layer.bindPopup(`<div class="popup-trace"><h4>Pratinjau Input</h4><table>${rows}</table></div>`);
      },
    }).addTo(inputLayerGroup);
    if (geo.getBounds().isValid()) map.fitBounds(geo.getBounds(), { padding: [20, 20] });
    showToast(`Menampilkan ${path} di peta.`);
  };

  document.getElementById("btn-upload").addEventListener("click", async () => {
    const filesToSend = droppedFiles && droppedFiles.length ? droppedFiles : fileInput.files;
    const status = document.getElementById("upload-status");
    if (!filesToSend || !filesToSend.length) {
      status.className = "status-msg err";
      status.textContent = "Pilih atau seret file terlebih dahulu.";
      return;
    }
    const fd = new FormData();
    for (const f of filesToSend) fd.append("files", f);
    status.className = "status-msg";
    status.textContent = "Mengunggah...";
    const res = await fetch("/api/data/upload", { method: "POST", body: fd });
    const data = await res.json();
    if (data.status !== "ok") {
      status.className = "status-msg err";
      status.textContent = data.message || "Gagal unggah.";
      return;
    }
    status.className = "status-msg";
    status.textContent = `Berhasil unggah ${data.uploaded.length} dataset.`;
    showToast(`Berhasil mengunggah ${data.uploaded.length} dataset.`);
    fileInput.value = "";
    droppedFiles = null;
    renderSelectedFiles(null);
    await loadDatasets();
  });

  document.getElementById("btn-refresh-data").addEventListener("click", async () => {
    await loadDatasets();
    showToast("Daftar dataset dimuat ulang.");
  });

  // Lookup CSV Editor Modal
  let activeLookup = { table: null, columns: [] };
  const lookupModal = document.getElementById("lookup-modal");
  const lookupSearch = document.getElementById("lookup-search");

  async function loadLookupList() {
    const res = await fetch("/api/lookup/list");
    const data = await res.json();
    const sel = document.getElementById("lookup-select");
    sel.innerHTML = data.tables.map((t) => `<option value="${esc(t)}">${esc(t)}.csv</option>`).join("");
  }

  function renderLookupTable(columns, rows) {
    const wrap = document.getElementById("lookup-table-wrap");
    const header = `<tr>${columns.map((c) => `<th>${esc(c)}</th>`).join("")}<th>Aksi</th></tr>`;
    const body = rows
      .map(
        (r) =>
          `<tr>${columns
            .map((c) => `<td><input type="text" data-col="${esc(c)}" value="${esc(r[c] ?? "")}" /></td>`)
            .join("")}<td><button class="btn compact" onclick="this.closest('tr').remove()">Hapus</button></td></tr>`
      )
      .join("");
    wrap.innerHTML = `<table class="lookup-table"><thead>${header}</thead><tbody id="lookup-tbody">${body}</tbody></table>`;
  }

  lookupSearch.addEventListener("input", () => {
    const q = lookupSearch.value.trim().toLowerCase();
    document.querySelectorAll("#lookup-tbody tr").forEach((tr) => {
      if (!q) {
        tr.classList.remove("hidden");
        return;
      }
      const match = Array.from(tr.querySelectorAll("input")).some((inp) =>
        inp.value.toLowerCase().includes(q)
      );
      tr.classList.toggle("hidden", !match);
    });
  });

  function closeLookupModal() {
    lookupModal.classList.add("hidden");
  }

  document.getElementById("btn-open-lookup").addEventListener("click", async () => {
    const table = document.getElementById("lookup-select").value;
    const res = await fetch(`/api/lookup/${table}`);
    const data = await res.json();
    if (data.status !== "ok") return showToast(data.message || "Gagal membuka lookup.", "err");
    activeLookup = { table: data.table, columns: data.columns };
    document.getElementById("lookup-modal-title").textContent = `lookup/${data.table}.csv (${data.row_count} baris)`;
    document.getElementById("lookup-save-status").textContent = "";
    lookupSearch.value = "";
    renderLookupTable(data.columns, data.rows);
    lookupModal.classList.remove("hidden");
  });

  document.getElementById("btn-close-lookup").addEventListener("click", closeLookupModal);
  lookupModal.addEventListener("click", (e) => {
    if (e.target === lookupModal) closeLookupModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !lookupModal.classList.contains("hidden")) closeLookupModal();
  });

  document.getElementById("btn-add-lookup-row").addEventListener("click", () => {
    const tbody = document.getElementById("lookup-tbody");
    const tr = document.createElement("tr");
    tr.innerHTML =
      activeLookup.columns.map((c) => `<td><input type="text" data-col="${esc(c)}" value="" /></td>`).join("") +
      `<td><button class="btn compact" onclick="this.closest('tr').remove()">Hapus</button></td>`;
    tbody.appendChild(tr);
    tr.querySelector("input")?.focus();
  });

  document.getElementById("btn-save-lookup").addEventListener("click", async () => {
    const status = document.getElementById("lookup-save-status");
    const rows = Array.from(document.querySelectorAll("#lookup-tbody tr")).map((tr) => {
      const obj = {};
      tr.querySelectorAll("input").forEach((inp) => {
        obj[inp.dataset.col] = inp.value.trim();
      });
      return obj;
    });
    const res = await fetch(`/api/lookup/${activeLookup.table}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rows }),
    });
    const data = await res.json();
    if (data.status !== "ok") {
      status.className = "status-msg err";
      status.textContent = data.message;
      return;
    }
    status.className = "status-msg";
    status.textContent = `Tersimpan! Versi lookup: ${data.version_hash}`;
    showToast(`lookup/${activeLookup.table}.csv tersimpan.`);
    await loadIkgConfig();
  });

  // =========================================================================
  // 2. MODUL BCPI
  // =========================================================================
  async function loadBcpiConfig() {
    const res = await fetch("/api/bcpi/config");
    if (!res.ok) return;
    const data = await res.json();
    bcpiState.config = data;

    document.getElementById("bcpi-pulau-select").innerHTML = (data.pulau_options || [])
      .map((p) => `<option value="${esc(p)}">${esc(p)}</option>`)
      .join("");
    document.getElementById("bcpi-class-mode").innerHTML = (data.classification_modes || [])
      .map((m) => `<option value="${esc(m.id)}" ${m.default ? "selected" : ""}>${esc(m.label)}</option>`)
      .join("");
    document.getElementById("bcpi-overlay-mode").innerHTML = (data.overlay_modes || [])
      .map((m) => `<option value="${esc(m.id)}" ${m.default ? "selected" : ""}>${esc(m.label)}</option>`)
      .join("");
  }

  document.getElementById("btn-run-bcpi").addEventListener("click", async () => {
    const btn = document.getElementById("btn-run-bcpi");
    const prog = document.getElementById("bcpi-progress");
    const status = document.getElementById("bcpi-status");
    const ekoPath = document.getElementById("bcpi-eko-select").value;
    const plPath = document.getElementById("bcpi-pl-select").value;
    if (!ekoPath || !plPath) {
      status.className = "status-msg err";
      status.textContent = "Pilih layer Ekoregion dan Penutupan Lahan terlebih dahulu.";
      return;
    }

    const supportPaths = Array.from(document.querySelectorAll(".bcpi-phk-sup-cb:checked")).map((cb) => cb.value);
    const payload = {
      ekoregion_path: ekoPath,
      kba_col: document.getElementById("bcpi-kba-col").value,
      vga_col: document.getElementById("bcpi-vga-col").value,
      pl_path: plPath,
      pl_col: document.getElementById("bcpi-pl-col").value,
      year_suffix: document.getElementById("bcpi-year-suffix").value.trim() || "23",
      pulau: document.getElementById("bcpi-pulau-select").value,
      pulau_path: document.getElementById("bcpi-pulau-layer-select").value || null,
      phk_support_paths: supportPaths,
      include_hutan_tanaman: document.getElementById("bcpi-include-ht").checked,
      classification_mode: document.getElementById("bcpi-class-mode").value,
      overlay_mode: document.getElementById("bcpi-overlay-mode").value,
      save_service_layers: document.getElementById("bcpi-save-services").checked,
    };

    btn.disabled = true;
    prog.classList.remove("hidden");
    status.textContent = "";
    try {
      const res = await fetch("/api/bcpi/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.status !== "ok") {
        status.className = "status-msg err";
        status.textContent = data.message || "Gagal menjalankan BCPI.";
        return;
      }
      status.className = "status-msg";
      status.textContent = `BCPI selesai! Run ID: ${data.result.run_id}`;
      showToast(`Analisis BCPI selesai (${data.result.run_id}).`);
      await loadRuns();
      showRunDetail(data.result, true);
      activateTab("hasil");
    } catch (err) {
      status.className = "status-msg err";
      status.textContent = `Kesalahan jaringan: ${err}`;
    } finally {
      btn.disabled = false;
      prog.classList.add("hidden");
    }
  });

  // =========================================================================
  // 3. MODUL IKG (KARST & GAMBUT)
  // =========================================================================
  async function loadIkgConfig() {
    const res = await fetch("/api/ikg/config");
    if (!res.ok) return;
    const data = await res.json();
    ikgState.config = data;

    if (ikgState.kbaOptions.length === 0) {
      ikgState.kbaOptions = (data.default_kba_classes || []).map((k) => ({
        kba_250: k,
        feature_count: null,
        is_default: true,
        matches_karst_gambut_keyword: true,
      }));
      ikgState.selectedKba = new Set(data.default_kba_classes || []);
      renderIkgKbaList();
    }

    const presetSel = document.getElementById("ikg-preset-select");
    const prevPreset = presetSel.value;
    presetSel.innerHTML = (data.presets || [])
      .map((p) => `<option value="${esc(p.id)}" ${p.default ? "selected" : ""}>${esc(p.label)}</option>`)
      .join("");
    if (prevPreset) presetSel.value = prevPreset;

    renderIkgManualScoresTable(data.scores || []);
    toggleIkgManualTable();
  }

  function renderIkgKbaList() {
    const el = document.getElementById("ikg-kba-list");
    if (!ikgState.kbaOptions.length) {
      el.innerHTML = `<div class="hint">Belum ada daftar kelas KBA_250.</div>`;
      return;
    }
    el.innerHTML = ikgState.kbaOptions
      .map((item) => {
        const checked = ikgState.selectedKba.has(item.kba_250) ? "checked" : "";
        const countBadge =
          item.feature_count !== null && item.feature_count !== undefined
            ? ` <span class="badge">${item.feature_count}</span>`
            : "";
        const defBadge = item.is_default ? ` <span class="badge ok">default</span>` : "";
        return `
          <label class="check-row">
            <input type="checkbox" class="ikg-kba-cb" value="${esc(item.kba_250)}" ${checked} />
            <span>${esc(item.kba_250)}${countBadge}${defBadge}</span>
          </label>`;
      })
      .join("");

    el.querySelectorAll(".ikg-kba-cb").forEach((cb) => {
      cb.addEventListener("change", () => {
        if (cb.checked) ikgState.selectedKba.add(cb.value);
        else ikgState.selectedKba.delete(cb.value);
      });
    });
  }

  function renderIkgManualScoresTable(scores) {
    const wrap = document.getElementById("ikg-manual-scores-table");
    const rows = scores
      .map((r) => {
        const isConflict = String(r.konflik || "").toUpperCase() === "YA";
        return `
          <tr class="${isConflict ? "conflict-row" : ""}">
            <td>${esc(r.pl)}</td>
            <td class="num-cell">${esc(r.preset_a_tabel_2_3)}</td>
            <td class="num-cell">${esc(r.preset_b_query_arcgis)}</td>
            <td><input type="number" min="1" max="5" step="1" class="ikg-manual-inp" data-pl="${esc(r.pl)}" value="${esc(r.preset_a_tabel_2_3)}" /></td>
          </tr>`;
      })
      .join("");
    wrap.innerHTML = `
      <table class="mini-table">
        <thead><tr><th>Penutupan Lahan</th><th class="num-cell">T2-3</th><th class="num-cell">Query</th><th>Manual</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`;
  }

  function toggleIkgManualTable() {
    const isManual = document.getElementById("ikg-preset-select").value === "manual";
    document.getElementById("ikg-manual-scores-wrap").classList.toggle("hidden", !isManual);
  }
  document.getElementById("ikg-preset-select").addEventListener("change", toggleIkgManualTable);

  async function discoverIkgKba(autoSelectKeyword) {
    const ekoPath = document.getElementById("ikg-eko-select").value;
    const kbaCol = document.getElementById("ikg-kba-col").value || "KBA_250";
    const status = document.getElementById("ikg-status");
    if (!ekoPath) {
      status.className = "status-msg err";
      status.textContent = "Pilih layer Ekoregion terlebih dahulu.";
      return;
    }
    status.className = "status-msg";
    status.textContent = "Memindai kelas KBA_250...";
    const res = await fetch(
      `/api/ikg/discover-kba?ekoregion_path=${encodeURIComponent(ekoPath)}&kba_col=${encodeURIComponent(kbaCol)}`
    );
    const data = await res.json();
    if (data.status !== "ok") {
      status.className = "status-msg err";
      status.textContent = data.message || "Gagal memindai kelas KBA_250.";
      return;
    }
    ikgState.kbaOptions = data.classes || [];
    if (autoSelectKeyword) {
      ikgState.selectedKba = new Set(data.keyword_hits || []);
      status.textContent = `Ditemukan ${data.keyword_hits.length} kelas mengandung kata 'karst'/'gambut'.`;
    } else {
      const defHits = data.default_hits || [];
      ikgState.selectedKba = new Set(defHits.length ? defHits : data.default_classes || []);
      status.textContent = `Memuat ${ikgState.kbaOptions.length} kelas unik KBA_250 (${defHits.length} cocok default).`;
    }
    renderIkgKbaList();
  }

  document.getElementById("btn-ikg-discover").addEventListener("click", () => discoverIkgKba(false));
  document.getElementById("btn-ikg-autodetect").addEventListener("click", () => discoverIkgKba(true));
  document.getElementById("btn-ikg-reset-default").addEventListener("click", () => {
    const defs = (ikgState.config && ikgState.config.default_kba_classes) || [];
    ikgState.kbaOptions = defs.map((k) => ({
      kba_250: k,
      feature_count: null,
      is_default: true,
      matches_karst_gambut_keyword: true,
    }));
    ikgState.selectedKba = new Set(defs);
    renderIkgKbaList();
  });

  document.getElementById("btn-ikg-add-kba").addEventListener("click", () => {
    const inp = document.getElementById("ikg-custom-kba");
    const val = inp.value.trim();
    if (!val) return;
    if (!ikgState.kbaOptions.some((o) => o.kba_250 === val)) {
      ikgState.kbaOptions.unshift({ kba_250: val, feature_count: null, is_default: false, matches_karst_gambut_keyword: false });
    }
    ikgState.selectedKba.add(val);
    inp.value = "";
    renderIkgKbaList();
  });

  document.getElementById("btn-run-ikg").addEventListener("click", async () => {
    const btn = document.getElementById("btn-run-ikg");
    const prog = document.getElementById("ikg-progress");
    const status = document.getElementById("ikg-status");
    const ekoPath = document.getElementById("ikg-eko-select").value;
    const plPath = document.getElementById("ikg-pl-select").value;
    if (!ekoPath || !plPath) {
      status.className = "status-msg err";
      status.textContent = "Pilih layer Ekoregion dan Penutupan Lahan terlebih dahulu.";
      return;
    }
    const selected = Array.from(ikgState.selectedKba);
    if (!selected.length) {
      status.className = "status-msg err";
      status.textContent = "Pilih minimal satu kelas KBA_250 karst/gambut.";
      return;
    }

    const preset = document.getElementById("ikg-preset-select").value;
    const customScores = {};
    if (preset === "manual") {
      document.querySelectorAll(".ikg-manual-inp").forEach((inp) => {
        if (inp.value.trim() !== "") customScores[inp.dataset.pl] = Number(inp.value);
      });
    }

    const payload = {
      ekoregion_path: ekoPath,
      kba_col: document.getElementById("ikg-kba-col").value,
      pl_path: plPath,
      pl_col: document.getElementById("ikg-pl-col").value,
      selected_kba_classes: selected,
      preset,
      custom_scores: customScores,
      save_stage1_shp: document.getElementById("ikg-save-stage1-shp").checked,
      include_non_kg: document.getElementById("ikg-include-non-kg").checked,
      admin_path: document.getElementById("ikg-admin-select").value || null,
      admin_col: document.getElementById("ikg-admin-select").value ? document.getElementById("ikg-admin-col").value : null,
    };

    btn.disabled = true;
    prog.classList.remove("hidden");
    status.textContent = "";
    try {
      const res = await fetch("/api/ikg/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.status !== "ok") {
        status.className = "status-msg err";
        status.textContent = data.message || "Gagal menjalankan IKG.";
        return;
      }
      status.className = "status-msg";
      status.textContent = `IKG selesai! Run ID: ${data.result.run_id}`;
      showToast(`Analisis IKG selesai (${data.result.run_id}).`);
      await loadRuns();
      showRunDetail(data.result, true);
      activateTab("hasil");
    } catch (err) {
      status.className = "status-msg err";
      status.textContent = `Kesalahan jaringan: ${err}`;
    } finally {
      btn.disabled = false;
      prog.classList.add("hidden");
    }
  });

  // =========================================================================
  // 4. HASIL, KPI, GRAFIK LUAS, QA, EKSPOR, HAPUS RUN & POPUP JEJAK
  // =========================================================================
  async function loadRuns() {
    const modFilter = document.getElementById("runs-filter").value;
    const url = modFilter ? `/api/runs?module=${encodeURIComponent(modFilter)}` : "/api/runs";
    const res = await fetch(url);
    const data = await res.json();
    resultState.runs = data.runs || [];

    const countEl = document.getElementById("tab-count-hasil");
    if (countEl && !modFilter) countEl.textContent = String(resultState.runs.length);

    const listEl = document.getElementById("runs-list");
    if (!resultState.runs.length) {
      listEl.innerHTML = `<div class="hint">Belum ada riwayat run tersimpan di <code>output/</code>.</div>`;
      return;
    }
    listEl.innerHTML = resultState.runs
      .map((r, idx) => {
        const isActive = resultState.activeRun && resultState.activeRun.run_id === r.run_id && resultState.activeRun.module === r.module;
        const modBadge = r.module === "bcpi" ? "mod-bcpi" : "mod-ikg";
        const qaWarnCount = (r.qa_report || []).filter((q) => q.tingkat === "PERINGATAN").length;
        const warnBadge = qaWarnCount > 0 ? `<span class="badge warn">${qaWarnCount} QA</span>` : `<span class="badge ok">QA OK</span>`;
        const extraTag = r.params && r.params.include_non_kg ? ` <span class="badge">Peta Utuh</span>` : "";
        return `
          <div class="run-item ${isActive ? "active" : ""}" data-run-idx="${idx}">
            <div class="item-title">
              <span class="badge ${modBadge}">${esc(r.module.toUpperCase())}</span>
              <strong>${esc(r.run_id)}</strong> ${warnBadge}${extraTag}
            </div>
            <div class="meta">${esc(r.created_at || "-")} | CRS: ${esc((r.crs_info && r.crs_info.label) || "-")}</div>
          </div>`;
      })
      .join("");

    listEl.querySelectorAll(".run-item").forEach((el) => {
      el.addEventListener("click", () => {
        const run = resultState.runs[Number(el.dataset.runIdx)];
        if (run) showRunDetail(run, true);
      });
    });
  }

  document.getElementById("runs-filter").addEventListener("change", loadRuns);
  document.getElementById("btn-refresh-runs").addEventListener("click", async () => {
    await loadRuns();
    showToast("Riwayat run dimuat ulang.");
  });

  document.getElementById("btn-delete-run").addEventListener("click", async () => {
    const run = resultState.activeRun;
    if (!run) return;
    const ok = window.confirm(
      `Hapus hasil run ${run.module.toUpperCase()} (${run.run_id}) beserta file SHP, GPKG, dan Excel di folder output/${run.module}/${run.run_id}/?`
    );
    if (!ok) return;

    const res = await fetch(`/api/runs/${encodeURIComponent(run.module)}/${encodeURIComponent(run.run_id)}`, {
      method: "DELETE",
    });
    const data = await res.json();
    if (data.status !== "ok") {
      showToast(data.message || "Gagal menghapus run.", "err");
      return;
    }

    if (run.module === "bcpi") bcpiLayerGroup.clearLayers();
    else ikgLayerGroup.clearLayers();
    resultState.activeRun = null;
    document.getElementById("active-result-panel").classList.add("hidden");
    showToast(`Run ${run.run_id} berhasil dihapus.`);
    await loadRuns();
  });

  function showRunDetail(run, alsoLoadMap) {
    resultState.activeRun = run;
    document.getElementById("active-result-panel").classList.remove("hidden");

    document.querySelectorAll(".run-item").forEach((el) => {
      const r = resultState.runs[Number(el.dataset.runIdx)];
      el.classList.toggle("active", r && r.run_id === run.run_id && r.module === run.module);
    });

    const isBcpi = run.module === "bcpi";
    document.getElementById("res-title").textContent = isBcpi
      ? `BCPI — ${run.run_id}`
      : `IKG (Karst-Gambut) — ${run.run_id}`;

    // KPI summary strip
    const labelKey = isBcpi ? "Kelas BCPI (KLS_KONTRI)" : "Kelas";
    const totalRow = (run.summary_table || []).find((r) => r[labelKey] === "TOTAL") || {};
    const totalArea = Number(totalRow["Luas (ha)"] || 0);
    const totalPoly = Number(totalRow["Jumlah Poligon"] || 0);
    const qaWarnCount = (run.qa_report || []).filter((q) => q.tingkat === "PERINGATAN").length;

    document.getElementById("res-kpi-strip").innerHTML = `
      <div class="kpi-box">
        <div class="kpi-label">Total Luas</div>
        <div class="kpi-val">${fmtIdNum(totalArea, 2)} ha</div>
      </div>
      <div class="kpi-box">
        <div class="kpi-label">Poligon</div>
        <div class="kpi-val">${fmtIdNum(totalPoly, 0)}</div>
      </div>
      <div class="kpi-box">
        <div class="kpi-label">Peringatan QA</div>
        <div class="kpi-val ${qaWarnCount > 0 ? "warn" : ""}">${qaWarnCount}</div>
      </div>
    `;

    const p = run.params || {};
    const crs = run.crs_info || {};
    document.getElementById("res-meta").innerHTML = `
      <div><strong>Waktu:</strong> ${esc(run.created_at || "-")}</div>
      <div><strong>CRS Luas:</strong> ${esc(crs.label || "-")}</div>
      <div><strong>Mode PL:</strong> ${esc(p.detected_pl_mode || "-")} | <strong>Versi Lookup:</strong> <code>${esc(run.lookup_version || "-")}</code></div>
      ${
        isBcpi
          ? `<div><strong>Pulau:</strong> ${esc(p.pulau_path || p.pulau || "-")} | <strong>Klasifikasi:</strong> ${esc(p.classification_mode || "-")}</div>`
          : `<div><strong>Preset IKG:</strong> ${esc(p.preset || "-")} | <strong>Batas Admin:</strong> ${esc(p.admin_path || "Atribut Ekoregion")}</div>`
      }
    `;

    const dlBtn = document.getElementById("btn-download-bundle");
    dlBtn.href = `/api/runs/${encodeURIComponent(run.module)}/${encodeURIComponent(run.run_id)}/download`;
    document.getElementById("btn-show-on-map").onclick = () => loadRunPreviewOnMap(run);

    renderSummaryChartAndTable(run);
    renderQaList(run);

    if (alsoLoadMap) loadRunPreviewOnMap(run);
  }

  function renderSummaryChartAndTable(run) {
    const rows = run.summary_table || [];
    const labelKey = run.module === "bcpi" ? "Kelas BCPI (KLS_KONTRI)" : "Kelas";
    const chartRows = rows.filter((r) => r[labelKey] !== "TOTAL");
    const maxArea = Math.max(0.0001, ...chartRows.map((r) => Number(r["Luas (ha)"] || 0)));

    document.getElementById("res-chart").innerHTML = chartRows
      .map((r) => {
        const lbl = r[labelKey];
        const area = Number(r["Luas (ha)"] || 0);
        const pct = Number(r["Persen (%)"] || 0);
        const widthPct = (area / maxArea) * 100;
        const color = CLASS_COLORS[lbl] || "#6b7280";
        return `
          <div class="bar-row">
            <div class="bar-label">
              <span>${esc(lbl)}</span>
              <span><strong>${fmtIdNum(area, 2)} ha</strong> (${pct}%)</span>
            </div>
            <div class="bar-track"><div class="bar-fill" style="width:${widthPct}%; background:${color}"></div></div>
          </div>`;
      })
      .join("");

    if (!rows.length) {
      document.getElementById("res-table-wrap").innerHTML = `<div class="hint">Tidak ada data rekap.</div>`;
      return;
    }
    const cols = Object.keys(rows[0]);
    const numericCols = new Set(["Skor Kelas", "Skor KLS_KG", "Jumlah Poligon", "Luas (ha)", "Persen (%)"]);
    const head = `<tr>${cols.map((c) => `<th class="${numericCols.has(c) ? "num-cell" : ""}">${esc(c)}</th>`).join("")}</tr>`;
    const body = rows
      .map((r) => {
        const isTot = r[labelKey] === "TOTAL";
        return `<tr class="${isTot ? "total-row" : ""}">${cols
          .map((c) => {
            const isNum = numericCols.has(c);
            const val = isNum && r[c] !== null && r[c] !== undefined ? fmtIdNum(r[c], c === "Luas (ha)" ? 2 : 2) : (r[c] ?? "-");
            return `<td class="${isNum ? "num-cell" : ""}">${esc(val)}</td>`;
          })
          .join("")}</tr>`;
      })
      .join("");
    document.getElementById("res-table-wrap").innerHTML = `<table class="mini-table"><thead>${head}</thead><tbody>${body}</tbody></table>`;
  }

  function renderQaList(run) {
    const qa = run.qa_report || [];
    const el = document.getElementById("res-qa-list");
    if (!qa.length) {
      el.innerHTML = `<div class="qa-item INFO">Tidak ditemukan peringatan QA.</div>`;
      return;
    }
    el.innerHTML = qa
      .map(
        (item) => `
        <div class="qa-item ${esc(item.tingkat || "INFO")}">
          <div><strong>[${esc(item.tingkat || "INFO")}] ${esc(item.kategori)}</strong> (${fmtIdNum(item.jumlah_fitur ?? 0, 0)} fitur)</div>
          <div>${esc(item.deskripsi)}</div>
        </div>`
      )
      .join("");
  }

  function buildBcpiPopup(props, yearSuffix) {
    const yy = yearSuffix || "23";
    const plVal = props[`PL${yy}`] ?? props.PL_RAW ?? "-";
    return `
      <div class="popup-trace">
        <h4>Jejak Perhitungan BCPI</h4>
        <div><strong>KLS_KONTRI:</strong> ${esc(props.KLS_KONTRI)} (<strong>${fmtNum(props.KONTRIBUSI, 4)}</strong>)</div>
        <div><strong>Luas:</strong> ${fmtNum(props.LUAS_HA, 4)} ha | <strong>Pulau:</strong> ${esc(props.PULAU)}</div>
        <div><strong>KBA_250:</strong> ${esc(props.KBA_250)}</div>
        <div><strong>VGA_250:</strong> ${esc(props.VGA_250)}</div>
        <div><strong>PL (${esc(props.PL_SRC || "-")}):</strong> ${esc(plVal)} <small>(asal: ${esc(props.PL_RAW)})</small></div>
        <table>
          <thead><tr><th>Jasa</th><th>Bobot</th><th>Sba</th><th>Sveg</th><th>Spl</th><th>Skor</th></tr></thead>
          <tbody>
            <tr><td>PGA</td><td>28/12/60</td><td>${fmtNum(props.SBA_PGA, 0)}</td><td>${fmtNum(props.SVEG_PGA, 0)}</td><td>${fmtNum(props.SPL_PGA, 0)}</td><td><strong>${fmtNum(props[`PGA_${yy}`], 3)}</strong></td></tr>
            <tr><td>PPK</td><td>20/20/60</td><td>${fmtNum(props.SBA_PPK, 0)}</td><td>${fmtNum(props.SVEG_PPK, 0)}</td><td>${fmtNum(props.SPL_PPK, 0)}</td><td><strong>${fmtNum(props[`PPK_${yy}`], 3)}</strong></td></tr>
            <tr><td>PGN</td><td>28/12/60</td><td>${fmtNum(props.SBA_PGN, 0)}</td><td>${fmtNum(props.SVEG_PGN, 0)}</td><td>${fmtNum(props.SPL_PGN, 0)}</td><td><strong>${fmtNum(props[`PGN_${yy}`], 3)}</strong></td></tr>
            <tr><td>PHK</td><td>24/16/60</td><td>${fmtNum(props.SBA_PHK, 0)}</td><td>${fmtNum(props.SVEG_PHK, 0)}</td><td>${fmtNum(props.SPL_PHK, 0)}</td><td><strong>${fmtNum(props[`PHK_${yy}`], 3)}</strong></td></tr>
          </tbody>
        </table>
        <div style="margin-top:4px"><strong>PHK Dasar:</strong> ${fmtNum(props.PHK_BASE, 3)} | <strong>KK_PHK:</strong> ${esc(props.KK_PHK)}</div>
        <div><strong>QA:</strong> ${esc(props.CATATAN_QA)}</div>
      </div>`;
  }

  function buildIkgPopup(props) {
    const admParts = ["PROVINSI", "KABUPATEN", "KECAMATAN", "DESA", "WADMKC", "WADMKK", "NAMOBJ"]
      .filter((k) => props[k])
      .map((k) => `<strong>${k}:</strong> ${esc(props[k])}`);
    const admHtml = admParts.length ? `<div>${admParts.join(" | ")}</div>` : "";
    return `
      <div class="popup-trace">
        <h4>Jejak Perhitungan IKG (Karst-Gambut)</h4>
        ${admHtml}
        <div><strong>KLS_KG:</strong> ${props.KLS_KG ?? "-"} (<strong>${esc(props.KLS_KG_LBL)}</strong>)</div>
        <div><strong>Preset:</strong> ${esc(props.PRESET_KG)} | <strong>Luas:</strong> ${fmtNum(props.LUAS_HA, 4)} ha</div>
        <div><strong>KBA_250:</strong> ${esc(props.KBA_250)}</div>
        <div><strong>PL Asal:</strong> ${esc(props.PL_RAW ?? "-")}</div>
        <div><strong>PL Kanonik (${esc(props.PL_SRC || "-")}):</strong> ${esc(props.PL_NORM ?? "-")}</div>
        <div><strong>QA:</strong> ${esc(props.CATATAN_QA)}</div>
      </div>`;
  }

  async function loadRunPreviewOnMap(run) {
    const url = `/api/${encodeURIComponent(run.module)}/runs/${encodeURIComponent(run.run_id)}/preview`;
    const res = await fetch(url);
    const data = await res.json();
    if (data.status !== "ok") return showToast(data.message || "Gagal memuat pratinjau peta.", "err");

    const isBcpi = run.module === "bcpi";
    const targetGroup = isBcpi ? bcpiLayerGroup : ikgLayerGroup;
    targetGroup.clearLayers();

    const yy = (run.params && run.params.year_suffix) || "23";
    const geo = L.geoJSON(data.geojson, {
      style: (feat) => {
        const props = feat.properties || {};
        const label = isBcpi ? props.KLS_KONTRI : props.KLS_KG_LBL;
        const fillColor = CLASS_COLORS[label] || "#9e9e9e";
        const isTidakAda = label === "Tidak Ada";
        return {
          color: isTidakAda ? "#9ca3af" : "#1f2937",
          weight: isTidakAda ? 0.5 : 0.8,
          fillColor,
          fillOpacity: isTidakAda ? Math.min(activeOpacity, 0.48) : activeOpacity,
        };
      },
      onEachFeature: (feat, layer) => {
        const props = feat.properties || {};
        layer.bindPopup(isBcpi ? buildBcpiPopup(props, yy) : buildIkgPopup(props), { maxWidth: 360 });
      },
    }).addTo(targetGroup);

    if (geo.getBounds().isValid()) {
      map.fitBounds(geo.getBounds(), { padding: [24, 24] });
    }
  }

  // Initial load
  loadDatasets();
  loadLookupList();
  loadBcpiConfig();
  loadIkgConfig();
  loadRuns();
})();
