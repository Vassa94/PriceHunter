/* PriceHunter Frontend SPA */
let historyChart = null;
let cachedAdapters = [];
let radarActiveChip = "all";
let radarComparisons = [];
let cachedKits = [];
let watchlistActiveChip = "all";
let cachedStores = [];
let storesActiveChip = "all";
let cachedSettings = null;
let cachedRuns = [];
let showAllRunsMobile = false;
let cachedHistoryContext = null;

// --- Table Sorting ---
const tableSortState = {
  radar: { key: "verdict", dir: "asc" },
  watchlist: { key: null, dir: "asc" },
  market: { key: null, dir: "asc" },
  runs: { key: "id", dir: "desc" },
  history: { key: "landed", dir: "asc" },
};

const BOX_TIER_ORDER = { small: 1, medium: 2, large: 3, xl: 4 };
const GRADE_ORDER = { EG: 1, SD: 2, HG: 3, RG: 4, FM: 5, MG: 6, PG: 7, "30MM": 8, OTHER: 9 };
const RADAR_VERDICT_ORDER = {
  local_conviene: 0,
  importar_jp: 1,
  solo_ar: 2,
  solo_jp: 3,
  sin_stock: 4,
};

function isEmptySortVal(v) {
  return v === null || v === undefined || v === "" || (typeof v === "number" && Number.isNaN(v));
}

function compareSortVals(a, b, dir) {
  const aEmpty = isEmptySortVal(a);
  const bEmpty = isEmptySortVal(b);
  if (aEmpty && bEmpty) return 0;
  if (aEmpty) return 1; // null/empty always at bottom
  if (bEmpty) return -1;
  const mult = dir === "desc" ? -1 : 1;
  if (typeof a === "number" && typeof b === "number") {
    return (a - b) * mult;
  }
  if (typeof a === "boolean" && typeof b === "boolean") {
    return ((a ? 1 : 0) - (b ? 1 : 0)) * mult;
  }
  return String(a).localeCompare(String(b), "es", { sensitivity: "base", numeric: true }) * mult;
}

function sortArrayBy(items, dir, getValue, tieBreaker) {
  return [...items].sort((a, b) => {
    const cmp = compareSortVals(getValue(a), getValue(b), dir);
    if (cmp !== 0) return cmp;
    return tieBreaker ? tieBreaker(a, b) : 0;
  });
}

function syncSortHeaders(tableName) {
  const st = tableSortState[tableName];
  if (!st) return;
  document.querySelectorAll(`th.sortable[data-sort-table="${tableName}"]`).forEach((th) => {
    const active = st.key && th.dataset.sortKey === st.key;
    th.classList.toggle("sort-asc", Boolean(active && st.dir === "asc"));
    th.classList.toggle("sort-desc", Boolean(active && st.dir === "desc"));
    th.setAttribute("aria-sort", active ? (st.dir === "asc" ? "ascending" : "descending") : "none");
  });
}

function triggerTableSort(tableName, key, defaultDir) {
  const st = tableSortState[tableName];
  if (!st) return;
  if (st.key === key) {
    st.dir = st.dir === "asc" ? "desc" : "asc";
  } else {
    st.key = key;
    st.dir = defaultDir || "asc";
  }
  syncSortHeaders(tableName);
  if (tableName === "radar") renderRadarRows();
  else if (tableName === "watchlist") renderWatchlistViews();
  else if (tableName === "market") renderMarketRows();
  else if (tableName === "runs") renderRunsViews();
  else if (tableName === "history") renderHistoryListingsTable();
}

function initSortableTables() {
  document.querySelectorAll("th.sortable[data-sort-table]").forEach((th) => {
    const activate = () => {
      triggerTableSort(th.dataset.sortTable, th.dataset.sortKey, th.dataset.sortDefault || "asc");
    };
    th.addEventListener("click", activate);
    th.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        activate();
      }
    });
  });
  Object.keys(tableSortState).forEach(syncSortHeaders);
}

const fmtARS = (n) => (n == null ? "—" : "$" + Math.round(n).toLocaleString("es-AR") + " ARS");
const fmtARSCompact = (n) => (n == null ? "—" : "$" + Math.round(n).toLocaleString("es-AR"));
const fmtJPY = (n) => (n == null ? "—" : "¥" + Math.round(n).toLocaleString("es-AR"));
const fmtOrig = (n, cur) => (cur === "JPY" ? fmtJPY(n) : cur === "USD" ? `US$${Number(n).toFixed(2)}` : fmtARSCompact(n));

const fmtLocalTime = (iso) => {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString("es-AR", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
};

const fmtRelativeTime = (iso) => {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const diffMin = Math.max(0, Math.round((Date.now() - d.getTime()) / 60000));
  if (diffMin < 2) return "Recién";
  if (diffMin < 60) return `Hace ${diffMin}m`;
  const diffHrs = Math.round(diffMin / 60);
  if (diffHrs < 48) return `Hace ${diffHrs}h`;
  return fmtLocalTime(iso).slice(0, 10);
};

const fmtDuration = (startIso, endIso) => {
  if (!startIso || !endIso) return "—";
  const a = new Date(startIso).getTime();
  const b = new Date(endIso).getTime();
  if (Number.isNaN(a) || Number.isNaN(b) || b < a) return "—";
  const sec = Math.round((b - a) / 1000);
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}m ${s}s`;
};

const shortStoreName = (name) => {
  if (!name) return "";
  return String(name)
    .replace(/\s*\(Directo[^)]*\)/gi, "")
    .replace(/\s*\(Compra Ya[^)]*\)/gi, "")
    .replace(/\s*\(Proxy[^)]*\)/gi, "")
    .replace(/\s*\(Tiendanube[^)]*\)/gi, "")
    .replace(/\s*\(WooCommerce[^)]*\)/gi, "")
    .replace(/\s*\(gunpla\.com\.ar\)/gi, "")
    .replace(/\s*\(HLJ[^)]*\)/gi, "")
    .replace(/Yahoo!\s*Auctions\s*\/\s*JDirect\s*JP/gi, "Yahoo! Auctions JP")
    .replace(/Mandarake Japan/gi, "Mandarake JP")
    .replace(/Amazon Japan/gi, "Amazon JP")
    .replace(/Solaris Japan/gi, "Solaris JP")
    .replace(/HobbyLink Japan/gi, "HLJ")
    .replace(/Gundam Store Argentina/gi, "Gundam Store AR")
    .replace(/Mercado Libre Argentina/gi, "Mercado Libre AR")
    .replace(/Shibuya Comic Store/gi, "Shibuya Comic")
    .trim();
};

const shortDomain = (url) => {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url || "";
  }
};

const boxTierLabel = (tier) =>
  ({ small: "Chica", medium: "Mediana", large: "Grande", xl: "XL" }[tier] || tier || "Mediana");

const adapterLabel = (adapter) =>
  ({
    amazon_jp: "Amazon JP",
    hlj: "HobbyLink Japan",
    mandarake: "Mandarake JP",
    mercari_jp: "Mercari JP",
    surugaya_jp: "Suruga-ya JP",
    surugaya_en: "Suruga-ya EN",
    jdirect_shopping: "Yahoo! Shopping JP",
    shopify: "Shopify",
    tiendanube: "Tiendanube",
    woocommerce: "WooCommerce",
    mercadolibre_ar: "Mercado Libre AR",
    generic_jsonld: "Web genérica",
  }[adapter] || adapter);

const humanStoreError = (err) => {
  const txt = String(err || "").trim();
  if (!txt) return { short: "", detail: "" };
  if (/503/.test(txt) || /anti-bot|captcha|rate-limit/i.test(txt)) {
    return { short: "Bloqueo anti-bot (HTTP 503)", detail: txt };
  }
  if (/403/.test(txt)) {
    return { short: "Acceso bloqueado (HTTP 403)", detail: txt };
  }
  if (/500/.test(txt)) {
    return { short: "Error del servidor (HTTP 500)", detail: txt };
  }
  if (/account-verification|login/i.test(txt)) {
    return { short: "Requiere verificación o API", detail: txt };
  }
  if (/timeout|timed out/i.test(txt)) {
    return { short: "Tiempo de espera agotado", detail: txt };
  }
  const clean = txt.length > 70 ? txt.slice(0, 68) + "…" : txt;
  return { short: clean, detail: txt };
};

const runStatusMeta = (status) => {
  if (status === "completed") return { label: "Completado", cls: "badge-import" };
  if (status === "running") return { label: "En curso", cls: "badge-warn" };
  if (status === "interrupted") return { label: "Interrumpido", cls: "badge-err" };
  return { label: "Fallido", cls: "badge-err" };
};

const runTriggerMeta = (trigger) => {
  if (trigger === "scheduled") return { label: "Programado", cls: "badge-local" };
  return { label: "Manual", cls: "badge-muted" };
};

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 3600);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(txt || `HTTP ${res.status}`);
  }
  return res.json();
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function refreshIcons() {
  if (window.lucide) window.lucide.createIcons();
}

function setFormDirty(formId, isDirty) {
  const f = document.getElementById(formId);
  if (!f || !f.dataset.dirtyBadge) return;
  const badge = document.getElementById(f.dataset.dirtyBadge);
  if (badge) badge.classList.toggle("hidden", !isDirty);
}

// --- Tabs ---
function switchTab(tabName) {
  document.querySelectorAll(".tab").forEach((b) => {
    const isAct = b.dataset.tab === tabName;
    b.classList.toggle("active", isAct);
    b.setAttribute("aria-selected", isAct ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
  if (tabName === "radar") loadOverview();
  if (tabName === "watchlist") loadKits();
  if (tabName === "market") loadMarket();
  if (tabName === "stores") loadStores();
  if (tabName === "calculator") {
    loadSettingsForms();
    populateSimulatorSources();
  }
  if (tabName === "settings") {
    loadSettingsTab();
  }
}

function initTabs() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
}

window.openKitInCalculator = async (kitId) => {
  switchTab("calculator");
  await populateSimulatorSources();
  const sel = document.getElementById("sim-kit-select");
  if (sel) {
    sel.value = String(kitId);
    sel.dispatchEvent(new Event("change"));
  }
};

// --- Radar ---
function renderRadarChips(comparisons) {
  const wrap = document.getElementById("radar-chips");
  if (!wrap) return;
  const total = comparisons.length;
  const localCnt = comparisons.filter((c) => c.verdict === "local_conviene").length;
  const importCnt = comparisons.filter((c) => c.verdict === "importar_jp").length;
  const grades = [...new Set(comparisons.map((c) => c.kit.grade).filter(Boolean))];
  const defs = [
    { id: "all", label: `Todos (${total})`, count: total },
    { id: "local_conviene", label: `Local AR (${localCnt})`, count: localCnt },
    { id: "importar_jp", label: `Importar JP (${importCnt})`, count: importCnt },
    ...grades.map((g) => ({ id: `grade:${g}`, label: g, count: 1 })),
  ];
  if (!defs.some((d) => d.id === radarActiveChip)) radarActiveChip = "all";

  wrap.innerHTML = defs
    .map((d) => {
      const zeroCls = d.count === 0 && d.id !== "all" ? " muted-zero" : "";
      const actCls = d.id === radarActiveChip ? " active" : "";
      return `<button type="button" class="chip${actCls}${zeroCls}" data-filter="${escapeHtml(d.id)}" aria-pressed="${d.id === radarActiveChip ? "true" : "false"}">${escapeHtml(d.label)}</button>`;
    })
    .join("");

  wrap.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      radarActiveChip = chip.dataset.filter;
      wrap.querySelectorAll(".chip").forEach((c) => {
        const on = c.dataset.filter === radarActiveChip;
        c.classList.toggle("active", on);
        c.setAttribute("aria-pressed", on ? "true" : "false");
      });
      renderRadarRows();
    });
  });
}

function buildJpProxySearchUrl(kit) {
  const q = (kit.query_jp || kit.name || "").trim();
  const enc = encodeURIComponent(q);
  const proxy = String(window.__lastOverview?.proxy_name || cachedSettings?.landed_cost?.proxy_name || "JPFans").toLowerCase();
  if (proxy === "zenmarket") return `https://zenmarket.jp/en/mercari.aspx?q=${enc}`;
  if (proxy === "buyee") return `https://buyee.jp/mercari/search?keyword=${enc}`;
  return `https://www.jpfans.com/search?keyword=${enc}`;
}

function buildRadarPrimaryAction(c, isMobile = false) {
  const mlSlug = encodeURIComponent(c.kit.name.replace(/[()]/g, "").trim().replace(/\s+/g, "-"));
  const sz = isMobile ? "" : " btn-sm";
  if (c.verdict === "local_conviene" && c.best_ar?.url) {
    return `<a class="btn btn-primary${sz}" href="${escapeHtml(c.best_ar.url)}" target="_blank" rel="noopener" title="Abrir mejor publicación en ${escapeHtml(c.best_ar.store_name)}">Ver mejor ↗</a>`;
  }
  if (c.verdict === "importar_jp" && c.best_jp) {
    const targetUrl = c.best_jp.proxy_url || c.best_jp.url;
    return `<a class="btn btn-primary${sz}" href="${escapeHtml(targetUrl)}" target="_blank" rel="noopener" title="Abrir mejor publicación en ${escapeHtml(c.best_jp.store_name)}">Ver mejor ↗</a>`;
  }
  if (c.best_jp) {
    const targetUrl = c.best_jp.proxy_url || c.best_jp.url;
    return `<a class="btn btn-ghost${sz}" href="${escapeHtml(targetUrl)}" target="_blank" rel="noopener" title="Abrir publicación en ${escapeHtml(c.best_jp.store_name)}">Ver JP ↗</a>`;
  }
  if (c.best_ar?.url) {
    return `<a class="btn btn-ghost${sz}" href="${escapeHtml(c.best_ar.url)}" target="_blank" rel="noopener" title="Abrir publicación en ${escapeHtml(c.best_ar.store_name)}">Ver AR ↗</a>`;
  }
  return `<button type="button" class="btn btn-ghost${sz}" onclick="scanSingleKit(${c.kit.id})" title="Escanear este kit ahora">Escanear</button>
          <a class="btn btn-ghost${sz}" href="https://listado.mercadolibre.com.ar/${mlSlug}" target="_blank" rel="noopener" title="Buscar manualmente en Mercado Libre AR">Buscar ML ↗</a>`;
}

function renderRadarRows() {
  const tbody = document.getElementById("radar-tbody");
  const mobileWrap = document.getElementById("radar-mobile-cards");
  const emptyBox = document.getElementById("empty-filter-state");
  const emptyMsg = document.getElementById("empty-filter-msg");
  const countEl = document.getElementById("radar-visible-count");
  const q = (document.getElementById("table-search")?.value || "").trim().toLowerCase();

  const filteredRows = radarComparisons.filter((c) => {
    const matchChip =
      radarActiveChip === "all" ||
      c.verdict === radarActiveChip ||
      (radarActiveChip.startsWith("grade:") && c.kit.grade === radarActiveChip.slice(6));
    const matchQ =
      !q ||
      c.kit.name.toLowerCase().includes(q) ||
      (c.kit.grade || "").toLowerCase().includes(q) ||
      (c.best_jp?.store_name || "").toLowerCase().includes(q) ||
      (c.best_ar?.store_name || "").toLowerCase().includes(q);
    return matchChip && matchQ;
  });

  const rSort = tableSortState.radar;
  const rows = rSort.key
    ? sortArrayBy(
        filteredRows,
        rSort.dir,
        (c) => {
          if (rSort.key === "name") return c.kit.name || "";
          if (rSort.key === "msrp") return c.kit.msrp_jpy > 0 ? Number(c.kit.msrp_jpy) : null;
          if (rSort.key === "jp") return c.best_jp ? Number(c.best_jp.price_ars_landed) : null;
          if (rSort.key === "ar") return c.best_ar ? Number(c.best_ar.price_ars_landed || c.best_ar.price_ars_base) : null;
          if (rSort.key === "verdict") return RADAR_VERDICT_ORDER[c.verdict] ?? 9;
          return null;
        },
        (a, b) => {
          if (rSort.key === "verdict") {
            const sa = a.savings_pct ?? -999;
            const sb = b.savings_pct ?? -999;
            if (sa !== sb) return sb - sa;
          }
          return (a.kit.name || "").localeCompare(b.kit.name || "", "es", { sensitivity: "base", numeric: true });
        }
      )
    : filteredRows;

  if (countEl) {
    countEl.textContent = rows.length === radarComparisons.length
      ? `${rows.length} kits`
      : `${rows.length} de ${radarComparisons.length} kits`;
  }

  if (!rows.length) {
    tbody.innerHTML = "";
    if (mobileWrap) mobileWrap.innerHTML = "";
    if (emptyBox) {
      emptyBox.classList.remove("hidden");
      if (emptyMsg) {
        if (radarActiveChip === "importar_jp") {
          emptyMsg.textContent = "Ningún kit conviene importar desde Japón hoy con el envío y aduana actuales.";
        } else if (radarActiveChip === "local_conviene") {
          emptyMsg.textContent = "Ningún kit muestra ventaja local en Argentina con los filtros actuales.";
        } else {
          emptyMsg.textContent = "Ningún kit coincide con el filtro o búsqueda actual.";
        }
      }
    }
    return;
  }

  if (emptyBox) emptyBox.classList.add("hidden");

  tbody.innerHTML = rows
    .map((c) => {
      const jpExtra = c.best_jp ? Math.max(0, c.best_jp.price_ars_landed - c.best_jp.price_ars_base) : 0;
      let msrpTag = "";
      if (c.jp_vs_msrp_pct != null) {
        const cls = c.jp_vs_msrp_pct <= 18 ? "good" : c.jp_vs_msrp_pct >= 50 ? "warn" : "";
        const sign = c.jp_vs_msrp_pct > 0 ? "+" : "";
        msrpTag = ` <span class="delta-tag ${cls}">${sign}${c.jp_vs_msrp_pct}% MSRP</span>`;
      }

      const jpStoreShort = c.best_jp ? shortStoreName(c.best_jp.store_name) : "";
      const jpHtml = c.best_jp
        ? `<div class="price-primary">
             <button type="button" class="price-btn" onclick="openKitInCalculator(${c.kit.id})" title="Incluye envío + aduana (+${fmtARSCompact(jpExtra)}). Clic para abrir en Calculadora Landed">${fmtARSCompact(c.best_jp.price_ars_landed)}</button>
           </div>
           <div class="price-sub">Base ${fmtOrig(c.best_jp.price_original, c.best_jp.currency)}${msrpTag} · <span class="store-nowrap" title="${escapeHtml(c.best_jp.store_name)}">${escapeHtml(jpStoreShort)}</span>${c.best_jp.seller_type === "official_shop" ? ' <span class="badge badge-shop">Oficial</span>' : ""}</div>`
        : `<span class="kit-meta">Sin stock JP</span>`;

      const arStoreShort = c.best_ar ? shortStoreName(c.best_ar.store_name) : "";
      const arEff = c.best_ar ? (c.best_ar.price_ars_landed || c.best_ar.price_ars_base) : 0;
      const arShipExtra = c.best_ar ? Math.max(0, arEff - c.best_ar.price_ars_base) : 0;
      const medDiff = c.ar_median && c.best_ar && Math.abs(c.ar_median - arEff) > 500;
      const arHtml = c.best_ar
        ? `<div class="price-primary" title="${arShipExtra > 0 ? `Base ${fmtARSCompact(c.best_ar.price_ars_base)} + envío local ${fmtARSCompact(arShipExtra)}` : ""}">${fmtARSCompact(arEff)}</div>
           <div class="price-sub"><span class="store-nowrap" title="${escapeHtml(c.best_ar.store_name)}">${escapeHtml(arStoreShort)}</span>${arShipExtra > 0 ? ` · +envío ${fmtARSCompact(arShipExtra)}` : ""}${medDiff ? ` · Med. ${fmtARSCompact(c.ar_median)}` : ""}</div>`
        : `<span class="kit-meta">Sin stock AR</span>`;

      let badgeCls = "badge-muted";
      if (c.verdict === "local_conviene") badgeCls = "badge-local";
      else if (c.verdict === "importar_jp") badgeCls = "badge-import";
      else if (c.verdict === "solo_jp") badgeCls = "badge-shop";

      const savText = c.savings_pct != null ? ` (${c.savings_pct > 0 ? "-" : "+"}${Math.abs(c.savings_pct)}%)` : "";

      return `<tr>
        <td>
          <div class="kit-title">${escapeHtml(c.kit.name)}</div>
          <div class="kit-meta">${c.kit.mold_year ? c.kit.mold_year + " · " : ""}${escapeHtml(boxTierLabel(c.kit.box_tier))}</div>
        </td>
        <td class="r msrp-cell">${fmtJPY(c.kit.msrp_jpy)}</td>
        <td class="r">${jpHtml}</td>
        <td class="r">${arHtml}</td>
        <td><span class="badge ${badgeCls}">${escapeHtml(c.verdict_label)}${savText}</span></td>
        <td class="r">
          <div class="row-actions">
            ${buildRadarPrimaryAction(c, false)}
            <a class="btn btn-ghost btn-sm" href="${escapeHtml(buildJpProxySearchUrl(c.kit))}" target="_blank" rel="noopener" title="Buscar en japonés en ${escapeHtml(window.__lastOverview?.proxy_name || "JPFans")} (${escapeHtml(c.kit.query_jp || c.kit.name)})">JP ↗</a>
            <button type="button" class="btn btn-ghost btn-sm" onclick="openKitHistory(${c.kit.id})">Historial</button>
          </div>
        </td>
      </tr>`;
    })
    .join("");

  // Mobile 390px Stacked Cards
  if (mobileWrap) {
    mobileWrap.innerHTML = rows
      .map((c) => {
        let badgeCls = "badge-muted";
        let shortVerdict = c.verdict_label;
        if (c.verdict === "local_conviene") {
          badgeCls = "badge-local";
          shortVerdict = `Local AR ${c.savings_pct != null ? `-${Math.abs(c.savings_pct)}%` : ""}`.trim();
        } else if (c.verdict === "importar_jp") {
          badgeCls = "badge-import";
          shortVerdict = `Importar ${c.savings_pct != null ? `-${Math.abs(c.savings_pct)}%` : ""}`.trim();
        } else if (c.verdict === "solo_jp") {
          badgeCls = "badge-shop";
        }

        let msrpDelta = "";
        if (c.jp_vs_msrp_pct != null) {
          const cls = c.jp_vs_msrp_pct <= 18 ? "good" : c.jp_vs_msrp_pct >= 50 ? "warn" : "";
          const sign = c.jp_vs_msrp_pct > 0 ? "+" : "";
          msrpDelta = ` <span class="delta-tag ${cls}">${sign}${c.jp_vs_msrp_pct}%</span>`;
        }

        const jpBox = c.best_jp
          ? `<div class="price-box ${c.verdict === "importar_jp" ? "winner-jp" : ""}">
               <div class="price-box-label">Japón Landed</div>
               <div class="price-primary"><button type="button" class="price-btn" onclick="openKitInCalculator(${c.kit.id})">${fmtARSCompact(c.best_jp.price_ars_landed)}</button></div>
               <div class="price-sub">Base ${fmtOrig(c.best_jp.price_original, c.best_jp.currency)}${msrpDelta}</div>
               <div class="store-line">${escapeHtml(shortStoreName(c.best_jp.store_name))}</div>
             </div>`
          : `<div class="price-box"><div class="price-box-label">Japón Landed</div><div class="kit-meta" style="margin-top:8px;">Sin stock JP</div></div>`;

        const arMobEff = c.best_ar ? (c.best_ar.price_ars_landed || c.best_ar.price_ars_base) : 0;
        const arMobShip = c.best_ar ? Math.max(0, arMobEff - c.best_ar.price_ars_base) : 0;
        const arBox = c.best_ar
          ? `<div class="price-box ${c.verdict === "local_conviene" ? "winner" : ""}">
               <div class="price-box-label">Local AR</div>
               <div class="price-primary">${fmtARSCompact(arMobEff)}</div>
               <div class="price-sub">${arMobShip > 0 ? `Base ${fmtARSCompact(c.best_ar.price_ars_base)} + envío` : (c.ar_median ? `Med. ${fmtARSCompact(c.ar_median)}` : "Mejor precio local")}</div>
               <div class="store-line">${escapeHtml(shortStoreName(c.best_ar.store_name))}</div>
             </div>`
          : `<div class="price-box"><div class="price-box-label">Local AR</div><div class="kit-meta" style="margin-top:8px;">Sin stock AR</div></div>`;

        const metaParts = [
          c.kit.mold_year || null,
          boxTierLabel(c.kit.box_tier),
          c.kit.msrp_jpy ? `MSRP ${fmtJPY(c.kit.msrp_jpy)}` : null,
        ].filter(Boolean);

        return `<article class="kit-card">
          <div class="kit-card-top">
            <div class="kit-card-title-wrap">
              <div class="kit-title">${escapeHtml(c.kit.name)}</div>
              <div class="kit-meta">${escapeHtml(metaParts.join(" · "))}</div>
            </div>
            <span class="badge ${badgeCls}">${escapeHtml(shortVerdict)}</span>
          </div>
          <div class="price-compare">${jpBox}${arBox}</div>
          <div class="card-actions">
            ${buildRadarPrimaryAction(c, true)}
            <a class="btn btn-ghost" href="${escapeHtml(buildJpProxySearchUrl(c.kit))}" target="_blank" rel="noopener" title="Buscar en japonés en ${escapeHtml(window.__lastOverview?.proxy_name || "JPFans")}">JP ↗</a>
            <button type="button" class="btn btn-ghost" onclick="openKitHistory(${c.kit.id})">Historial</button>
          </div>
        </article>`;
      })
      .join("");
  }
}

async function loadOverview() {
  const officialOnly = document.getElementById("filter-official-only").checked;
  const data = await api(`/api/overview?official_only=${officialOnly}`);
  radarComparisons = data.comparisons || [];
  window.__lastOverview = data;

  const fx = data.fx;
  const fxText = `¥1 ≈ $${Number(fx.ars_per_jpy_mep).toFixed(2)} ARS · MEP $${Math.round(fx.ars_per_usd_mep).toLocaleString("es-AR")} · ¥${Math.round(fx.jpy_per_usd)}/USD`;
  document.getElementById("fx-ticker").textContent = fxText;
  const fxMob = document.getElementById("fx-ticker-mobile");
  if (fxMob) fxMob.textContent = fxText;

  const sp = document.getElementById("sched-pill");
  const spMob = document.getElementById("sched-pill-mobile");
  if (data.schedule.is_scanning) {
    window.__wasScanning = true;
    const p = data.schedule.progress || {};
    const scanTxt = p.total_kits
      ? `Escaneando ${p.done_kits}/${p.total_kits} (${p.listings_found || 0} list.)`
      : "Escaneando...";
    sp.textContent = scanTxt;
    sp.classList.add("scanning");
    if (spMob) {
      spMob.textContent = p.total_kits ? `${p.done_kits}/${p.total_kits}` : "Escaneando...";
      spMob.classList.add("scanning");
    }
    if (!window.__scanPoll) {
      window.__scanPoll = setInterval(() => loadOverview(), 2000);
    }
  } else {
    if (window.__scanPoll) {
      clearInterval(window.__scanPoll);
      window.__scanPoll = null;
    }
    if (window.__wasScanning) {
      window.__wasScanning = false;
      toast("Escaneo completado · Radar actualizado");
    }
    const hrs = (data.schedule.hours || []).join(" · ");
    const hrsShort = (data.schedule.hours || []).map((h) => h.split(":")[0]).join("·") + (data.schedule.hours?.length ? "h" : "");
    sp.innerHTML = data.schedule.enabled
      ? `<i data-lucide="clock" class="ic" aria-hidden="true"></i><span>Diario: ${escapeHtml(hrs)}</span>`
      : `<i data-lucide="pause-circle" class="ic" aria-hidden="true"></i><span>Scheduler pausado</span>`;
    sp.classList.remove("scanning");
    if (spMob) {
      spMob.innerHTML = data.schedule.enabled
        ? `<i data-lucide="clock" class="ic" aria-hidden="true"></i><span>${escapeHtml(hrsShort)}</span>`
        : `<span>Pausado</span>`;
      spMob.classList.remove("scanning");
    }
    refreshIcons();
  }

  const k = data.kpis;
  const aiLimit = Math.max(1, Number(k.ai_daily_limit || 200));
  const aiCalls = Number(k.ai_calls_today || 0);
  const aiPct = Math.min(100, (aiCalls / aiLimit) * 100);
  const aiBarCls = aiPct >= 85 ? "danger" : aiPct >= 60 ? "warn" : "";
  const aiTileHtml = k.ai_configured
    ? `<div class="kpi-tile">
         <div class="kpi-tile-main">
           <div class="kpi-label">IA &amp; Escaneo</div>
           <div class="kpi-value">${aiPct.toFixed(1)}% <span class="kit-meta">(${aiCalls}/${aiLimit})</span></div>
           <div class="quota-bar"><div class="quota-fill ${aiBarCls}" style="width:${aiPct.toFixed(1)}%"></div></div>
         </div>
         <a class="kpi-link" href="https://aistudio.google.com/rate-limit" target="_blank" rel="noopener" title="Ver cuota real en Google AI Studio">Cuota ↗</a>
       </div>`
    : `<div class="kpi-tile">
         <div class="kpi-tile-main">
           <div class="kpi-label">IA &amp; Escaneo</div>
           <div class="kpi-value">Heurístico</div>
           <div class="kpi-sub">Cargá tu API Key en Configuración</div>
         </div>
       </div>`;

  const bestDeal = k.best_deal;
  const bestDealValue = bestDeal ? `-${fmtARSCompact(bestDeal.savings_ars)}` : "—";
  const bestDealSub = bestDeal
    ? `${bestDeal.kit_name} (-${Math.abs(bestDeal.savings_pct)}% ${bestDeal.verdict === "local_conviene" ? "Local" : "JP"})`
    : `${k.active_listings} listados activos en ${k.stores_enabled} tiendas`;

  document.getElementById("kpi-grid").innerHTML = `
    <div class="kpi-tile">
      <div class="kpi-tile-main">
        <div class="kpi-label">Ofertas Local AR</div>
        <div class="kpi-value accent">${k.deals_local ?? 0} kits</div>
        <div class="kpi-sub">${(k.deals_local ?? 0) > 0 ? "Conviene comprar en AR hoy" : `${k.solo_ar ?? 0} disponibles solo en AR`}</div>
      </div>
    </div>
    <div class="kpi-tile">
      <div class="kpi-tile-main">
        <div class="kpi-label">Importar JP</div>
        <div class="kpi-value ${(k.deals_import ?? 0) > 0 ? "green" : ""}">${k.deals_import ?? 0} kits</div>
        <div class="kpi-sub">${k.solo_jp ?? 0} disponibles solo en Japón</div>
      </div>
    </div>
    <div class="kpi-tile">
      <div class="kpi-tile-main">
        <div class="kpi-label">Mayor Ahorro Hoy</div>
        <div class="kpi-value ${bestDeal ? "green" : ""}">${escapeHtml(bestDealValue)}</div>
        <div class="kpi-sub" title="${escapeHtml(bestDealSub)}">${escapeHtml(bestDealSub)}</div>
      </div>
    </div>
    ${aiTileHtml}
  `;

  renderRadarChips(radarComparisons);
  renderRadarRows();

  const lr = data.last_run;
  document.getElementById("last-run-label").textContent = lr
    ? `Última corrida: ${fmtRelativeTime(lr.started_at)} · ${lr.listings_found} listados (${k.stores_enabled}/${k.stores_total} tiendas)`
    : "Aún no se ejecutó ningún escaneo.";

  const feed = document.getElementById("alerts-feed");
  if (!data.recent_alerts.length) {
    feed.innerHTML = `<div class="empty-state" style="grid-column:1/-1;"><p>Todavía no hay alertas disparadas. Tocá <strong>Escanear ahora</strong> para relevar precios.</p></div>`;
  } else {
    feed.innerHTML = data.recent_alerts
      .map((a) => {
        const savPct = a.savings_pct != null ? `-${Math.abs(Number(a.savings_pct)).toFixed(1)}%` : "";
        let diffLine = escapeHtml(a.summary);
        let badgeCls = "badge-local";
        let diffTag = savPct;

        if (a.alert_type === "local_beats_import" && a.price_ars_base && a.reference_ars) {
          const savArs = Math.max(0, a.reference_ars - a.price_ars_base);
          diffLine = `Local <strong>${fmtARSCompact(a.price_ars_base)}</strong> vs. JP ${fmtARSCompact(a.reference_ars)}`;
          diffTag = [savPct, savArs > 0 ? `-${fmtARSCompact(savArs)}` : ""].filter(Boolean).join(" · ");
          badgeCls = "badge-local";
        } else if (a.alert_type === "deal_vs_ar" && a.price_ars_landed && a.reference_ars) {
          const savArs = Math.max(0, a.reference_ars - a.price_ars_landed);
          diffLine = `JP Landed <strong>${fmtARSCompact(a.price_ars_landed)}</strong> vs. AR ${fmtARSCompact(a.reference_ars)}`;
          diffTag = [savPct, savArs > 0 ? `-${fmtARSCompact(savArs)}` : ""].filter(Boolean).join(" · ");
          badgeCls = "badge-import";
        } else if (a.alert_type === "msrp_drop" && a.price_original) {
          diffLine = `Oferta <strong>${fmtOrig(a.price_original, a.currency)}</strong> · Landed ${fmtARSCompact(a.price_ars_landed)}`;
          badgeCls = "badge-warn";
        } else if (a.alert_type === "jp_arbitrage" && a.price_original) {
          diffLine = `JP <strong>${fmtOrig(a.price_original, a.currency)}</strong> · Base ${fmtARSCompact(a.price_ars_base)}`;
          badgeCls = "badge-shop";
        }

        return `<article class="alert-card ${escapeHtml(a.alert_type)}">
          <div class="alert-top">
            <h3 class="alert-title">${escapeHtml(a.kit_name || a.title)}</h3>
            <span class="alert-time" title="${escapeHtml(fmtLocalTime(a.created_at))}">${escapeHtml(fmtRelativeTime(a.created_at))}</span>
          </div>
          <div class="alert-diff">
            <span>${diffLine}</span>
            ${diffTag ? `<span class="badge ${badgeCls}">${escapeHtml(diffTag)}</span>` : ""}
          </div>
          <div class="alert-foot">
            <span class="kit-meta">${escapeHtml(shortStoreName(a.store_name))}</span>
            <div class="alert-links">
              <a href="${escapeHtml(a.listing_url)}" target="_blank" rel="noopener">Ver publicación ↗</a>
              ${a.proxy_url && a.proxy_url !== a.listing_url ? `<a href="${escapeHtml(a.proxy_url)}" target="_blank" rel="noopener">Proxy ↗</a>` : ""}
            </div>
          </div>
        </article>`;
      })
      .join("");
  }
}

// --- Watchlist ---
function renderWatchlistChips(kits) {
  const wrap = document.getElementById("watchlist-chips");
  if (!wrap) return;
  const activeCnt = kits.filter((k) => k.enabled).length;
  const pausedCnt = kits.length - activeCnt;
  const grades = [...new Set(kits.map((k) => k.grade).filter(Boolean))];
  const defs = [
    { id: "all", label: `Todos (${kits.length})`, count: kits.length },
    { id: "active", label: `Activos (${activeCnt})`, count: activeCnt },
    { id: "paused", label: `Pausados (${pausedCnt})`, count: pausedCnt },
    ...grades.map((g) => ({ id: `grade:${g}`, label: g, count: 1 })),
  ];
  if (!defs.some((d) => d.id === watchlistActiveChip)) watchlistActiveChip = "all";

  wrap.innerHTML = defs
    .map((d) => {
      const zeroCls = d.count === 0 && d.id !== "all" ? " muted-zero" : "";
      const actCls = d.id === watchlistActiveChip ? " active" : "";
      return `<button type="button" class="chip${actCls}${zeroCls}" data-filter="${escapeHtml(d.id)}" aria-pressed="${d.id === watchlistActiveChip ? "true" : "false"}">${escapeHtml(d.label)}</button>`;
    })
    .join("");

  wrap.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      watchlistActiveChip = chip.dataset.filter;
      wrap.querySelectorAll(".chip").forEach((c) => {
        const on = c.dataset.filter === watchlistActiveChip;
        c.classList.toggle("active", on);
        c.setAttribute("aria-pressed", on ? "true" : "false");
      });
      renderWatchlistViews();
    });
  });
}

function renderWatchlistViews() {
  const tbody = document.getElementById("kits-tbody");
  const mobWrap = document.getElementById("watchlist-mobile-cards");
  const emptyBox = document.getElementById("watchlist-empty");
  const q = (document.getElementById("watchlist-search")?.value || "").trim().toLowerCase();

  const filteredRaw = cachedKits.filter((k) => {
    const matchChip =
      watchlistActiveChip === "all" ||
      (watchlistActiveChip === "active" && k.enabled) ||
      (watchlistActiveChip === "paused" && !k.enabled) ||
      (watchlistActiveChip.startsWith("grade:") && k.grade === watchlistActiveChip.slice(6));
    const matchQ =
      !q ||
      k.name.toLowerCase().includes(q) ||
      (k.grade || "").toLowerCase().includes(q) ||
      (k.notes || "").toLowerCase().includes(q);
    return matchChip && matchQ;
  });

  const wlSort = tableSortState.watchlist;
  const filtered = wlSort.key
    ? sortArrayBy(
        filteredRaw,
        wlSort.dir,
        (k) => {
          if (wlSort.key === "enabled") return Boolean(k.enabled);
          if (wlSort.key === "name") return k.name || "";
          if (wlSort.key === "grade") return GRADE_ORDER[k.grade] ?? 99;
          if (wlSort.key === "msrp") return k.msrp_jpy > 0 ? Number(k.msrp_jpy) : null;
          if (wlSort.key === "box") return BOX_TIER_ORDER[k.box_tier] ?? 99;
          return null;
        },
        (a, b) => {
          if (wlSort.key === "grade") {
            const ya = Number(a.mold_year || 0);
            const yb = Number(b.mold_year || 0);
            if (ya !== yb) return yb - ya;
          }
          return (a.name || "").localeCompare(b.name || "", "es", { sensitivity: "base", numeric: true });
        }
      )
    : filteredRaw;

  if (!filtered.length) {
    tbody.innerHTML = "";
    if (mobWrap) mobWrap.innerHTML = "";
    if (emptyBox) emptyBox.classList.remove("hidden");
    return;
  }
  if (emptyBox) emptyBox.classList.add("hidden");

  const querySummaryHtml = (k) => {
    const jp = (k.queries_jp || []).join(", ");
    const en = (k.queries_en || []).join(", ");
    const ar = (k.queries_ar || []).join(", ");
    const sources = [jp ? "JP" : null, en ? "EN" : null, ar ? "AR" : null].filter(Boolean);
    return `<details class="query-details">
      <summary>
        <span>${sources.length || 0} fuentes (${escapeHtml(sources.join(" · ") || "auto")})</span>
        <span class="details-hint">Ver ▾</span>
      </summary>
      <div class="query-body">
        ${jp ? `<div><strong>JP:</strong> ${escapeHtml(jp)}</div>` : ""}
        ${en ? `<div><strong>EN:</strong> ${escapeHtml(en)}</div>` : ""}
        ${ar ? `<div><strong>AR:</strong> ${escapeHtml(ar)}</div>` : ""}
      </div>
    </details>`;
  };

  tbody.innerHTML = filtered
    .map(
      (k) => `<tr class="${k.enabled ? "" : "is-paused"}">
        <td>
          <label class="switch-wrap" aria-label="${k.enabled ? "Pausar" : "Activar"} ${escapeHtml(k.name)}">
            <input type="checkbox" class="sr-only" ${k.enabled ? "checked" : ""} onchange="toggleKit(${k.id}, this.checked)" />
            <span class="switch-track"><span class="switch-thumb"></span></span>
          </label>
        </td>
        <td>
          <div class="kit-title">${escapeHtml(k.name)}</div>
          ${k.target_ars_local ? `<div class="kit-meta"><span class="badge badge-local">🎯 Obj AR: ${fmtARSCompact(k.target_ars_local)}</span></div>` : ""}
          ${k.notes ? `<div class="kit-meta">${escapeHtml(k.notes)}</div>` : ""}
        </td>
        <td>${escapeHtml(k.grade)} ${escapeHtml(k.scale)} ${k.mold_year ? "(" + k.mold_year + ")" : ""}</td>
        <td class="r msrp-cell">${fmtJPY(k.msrp_jpy)}</td>
        <td><span class="badge badge-muted">${escapeHtml(boxTierLabel(k.box_tier))}</span></td>
        <td style="min-width:190px; max-width:260px;">${querySummaryHtml(k)}</td>
        <td class="r">
          <div class="row-actions">
            <button type="button" class="btn btn-edit btn-sm" onclick="openEditKit(${k.id})" aria-label="Editar ${escapeHtml(k.name)}" title="Editar kit"><i data-lucide="pencil" class="ic" aria-hidden="true"></i><span>Editar</span></button>
            <button type="button" class="btn btn-ghost btn-sm" onclick="openKitHistory(${k.id})" aria-label="Ver historial de ${escapeHtml(k.name)}" title="Historial de precios"><i data-lucide="line-chart" class="ic" aria-hidden="true"></i></button>
            <button type="button" class="btn btn-ghost btn-sm" onclick="scanSingleKit(${k.id})" aria-label="Escanear ${escapeHtml(k.name)}" title="Escanear solo este kit"><i data-lucide="zap" class="ic" aria-hidden="true"></i></button>
            <button type="button" class="btn btn-danger-ghost btn-sm" onclick="deleteKit(${k.id})" aria-label="Eliminar ${escapeHtml(k.name)}" title="Eliminar kit"><i data-lucide="trash-2" class="ic" aria-hidden="true"></i></button>
          </div>
        </td>
      </tr>`
    )
    .join("");

  if (mobWrap) {
    mobWrap.innerHTML = filtered
      .map(
        (k) => `<article class="wl-card ${k.enabled ? "" : "is-paused"}">
          <div class="wl-top">
            <div class="wl-title-block">
              <div class="kit-title">${escapeHtml(k.name)}</div>
              <div class="kit-meta">${escapeHtml(k.grade)} ${escapeHtml(k.scale)} ${k.mold_year ? "· " + k.mold_year : ""} · <strong>${fmtJPY(k.msrp_jpy)}</strong> · <span class="badge badge-muted">${escapeHtml(boxTierLabel(k.box_tier))}</span>${k.target_ars_local ? ` · <span class="badge badge-local">🎯 ${fmtARSCompact(k.target_ars_local)}</span>` : ""}</div>
            </div>
            <label class="switch-wrap" aria-label="${k.enabled ? "Pausar" : "Activar"} ${escapeHtml(k.name)}">
              <input type="checkbox" class="sr-only" ${k.enabled ? "checked" : ""} onchange="toggleKit(${k.id}, this.checked)" />
              <span class="switch-track"><span class="switch-thumb"></span></span>
            </label>
          </div>
          ${querySummaryHtml(k)}
          <div class="wl-actions">
            <button type="button" class="btn btn-edit" onclick="openEditKit(${k.id})"><i data-lucide="pencil" class="ic" aria-hidden="true"></i><span>Editar</span></button>
            <button type="button" class="btn" onclick="openKitHistory(${k.id})"><i data-lucide="line-chart" class="ic" aria-hidden="true"></i><span>Historial</span></button>
            <button type="button" class="btn btn-icon" onclick="scanSingleKit(${k.id})" aria-label="Escanear ${escapeHtml(k.name)}" title="Escanear ahora"><i data-lucide="zap" class="ic" aria-hidden="true"></i></button>
            <button type="button" class="btn btn-icon btn-danger-ghost" onclick="deleteKit(${k.id})" aria-label="Eliminar ${escapeHtml(k.name)}" title="Eliminar kit"><i data-lucide="trash-2" class="ic" aria-hidden="true"></i></button>
          </div>
        </article>`
      )
      .join("");
  }
  refreshIcons();
}

async function loadKits() {
  try {
    cachedKits = await api("/api/kits");
    const activeCnt = cachedKits.filter((k) => k.enabled).length;
    const pausedCnt = cachedKits.length - activeCnt;
    const sumEl = document.getElementById("watchlist-summary");
    if (sumEl) sumEl.textContent = `${activeCnt} activos · ${pausedCnt} pausados · ${cachedKits.length} total`;
    renderWatchlistChips(cachedKits);
    renderWatchlistViews();
  } catch (err) {
    toast(`No se pudo cargar la Watchlist: ${err.message}`);
  }
}

window.openEditKit = (id) => {
  const kit = cachedKits.find((x) => x.id === id);
  if (!kit) return;
  const f = document.getElementById("form-kit");
  f.reset();
  document.getElementById("modal-kit-title").textContent = "Editar Model Kit";
  document.getElementById("btn-save-kit").textContent = "Guardar cambios";
  f.elements.namedItem("id").value = String(kit.id);
  f.elements.namedItem("name").value = kit.name || "";
  f.elements.namedItem("grade").value = kit.grade || "RG";
  f.elements.namedItem("scale").value = kit.scale || "1/144";
  f.elements.namedItem("mold_year").value = kit.mold_year ?? "";
  f.elements.namedItem("msrp_jpy").value = kit.msrp_jpy ?? 0;
  f.elements.namedItem("box_tier").value = kit.box_tier || "medium";
  if (f.elements.namedItem("target_ars_local")) {
    f.elements.namedItem("target_ars_local").value = kit.target_ars_local ?? "";
  }
  if (f.elements.namedItem("jan_code")) {
    f.elements.namedItem("jan_code").value = kit.jan_code || "";
  }
  f.elements.namedItem("queries_jp").value = (kit.queries_jp || []).join(", ");
  f.elements.namedItem("queries_en").value = (kit.queries_en || []).join(", ");
  f.elements.namedItem("queries_ar").value = (kit.queries_ar || []).join(", ");
  f.elements.namedItem("required_keywords").value = (kit.required_keywords || []).join(", ");
  f.elements.namedItem("excluded_keywords").value = (kit.excluded_keywords || []).join(", ");
  f.elements.namedItem("notes").value = kit.notes || "";
  document.getElementById("modal-kit").showModal();
};

window.toggleKit = async (id, enabled) => {
  const kit = cachedKits.find((x) => x.id === id);
  if (!kit) return;
  kit.enabled = enabled;
  await api(`/api/kits/${id}`, { method: "PUT", body: JSON.stringify(kit) });
  toast(enabled ? "Kit activado" : "Kit pausado");
  loadKits();
};

window.deleteKit = async (id) => {
  if (!confirm("¿Eliminar este kit y su historial?")) return;
  await api(`/api/kits/${id}`, { method: "DELETE" });
  toast("Kit eliminado");
  loadKits();
};

window.scanSingleKit = async (id) => {
  const res = await api(`/api/scan?kit_id=${id}`, { method: "POST" });
  if (res.status === "already_running") {
    toast("Ya hay un escaneo corriendo en segundo plano...");
  } else {
    toast("Escaneo lanzado para este kit...");
  }
  window.__wasScanning = true;
  setTimeout(() => loadOverview(), 700);
  setTimeout(() => loadOverview(), 2500);
};

function renderHistoryListingsTable() {
  const tbody = document.getElementById("kit-listings-tbody");
  if (!tbody || !cachedHistoryContext) return;

  const hSort = tableSortState.history;
  const sortListingItems = (arr, isMarket) => {
    if (!hSort.key) return arr;
    return sortArrayBy(
      arr,
      hSort.dir,
      (x) => {
        if (hSort.key === "store") return shortStoreName(x.store_name || "");
        if (hSort.key === "title") return x.title || "";
        if (hSort.key === "origin") return x.price_original != null ? Number(x.price_original) : null;
        if (hSort.key === "base") return x.price_ars_base != null ? Number(x.price_ars_base) : null;
        if (hSort.key === "landed") {
          const val = isMarket ? x.prev_price_ars : x.price_ars_landed;
          return val != null ? Number(val) : null;
        }
        if (hSort.key === "status") {
          return isMarket ? (x.in_stock ? 0 : 1) : (x.is_valid_match ? 0 : 1);
        }
        return null;
      },
      (a, b) => Number(a.price_ars_landed ?? a.price_ars_base ?? 0) - Number(b.price_ars_landed ?? b.price_ars_base ?? 0)
    );
  };

  if (cachedHistoryContext.mode === "market") {
    const offers = sortListingItems(cachedHistoryContext.offers || [], true);
    tbody.innerHTML = offers.length
      ? offers
          .map(
            (o) => `<tr data-listing-id="${o.id}" data-store-name="${escapeHtml(o.store_name)}" data-region="${escapeHtml(o.store_region || "")}">
              <td><strong>${escapeHtml(shortStoreName(o.store_name))}</strong><div class="muted">${escapeHtml(o.seller_name || o.store_region)}</div></td>
              <td>${escapeHtml(o.title)}</td>
              <td class="r num">${fmtOrig(o.price_original, o.currency)}</td>
              <td class="r num"><strong>${fmtARSCompact(o.price_ars_base)}</strong></td>
              <td class="r num">${o.prev_price_ars ? `<span class="muted">Ant: ${fmtARSCompact(o.prev_price_ars)}</span>` : "—"}</td>
              <td><span class="badge ${o.in_stock ? "badge-import" : "badge-err"}">${o.in_stock ? "En stock" : "Sin stock"}</span><div class="muted">${escapeHtml(fmtRelativeTime(o.last_seen_at))}</div></td>
              <td class="r">
                <a class="link" href="${escapeHtml(o.url)}" target="_blank" rel="noopener">Original ↗</a>
                ${o.proxy_url && o.proxy_url !== o.url ? ` · <a class="link" href="${escapeHtml(o.proxy_url)}" target="_blank" rel="noopener">Proxy ↗</a>` : ""}
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="7" class="muted">Sin ofertas registradas todavía.</td></tr>`;
    return;
  }

  const renderListingRow = (l, extraCls = "") => `<tr class="${extraCls}" data-listing-id="${l.id}" data-store-name="${escapeHtml(l.store_name)}" data-region="${escapeHtml(l.store_region || "")}">
    <td><strong>${escapeHtml(shortStoreName(l.store_name))}</strong><div class="muted">${escapeHtml(l.seller_name)} ${l.seller_type === "official_shop" ? '<span class="badge badge-shop">Oficial</span>' : ""}</div></td>
    <td>${escapeHtml(l.title)}</td>
    <td class="r num">${fmtOrig(l.price_original, l.currency)}</td>
    <td class="r num">${fmtARSCompact(l.price_ars_base)}</td>
    <td class="r num"><strong>${fmtARSCompact(l.price_ars_landed)}</strong></td>
    <td><span class="badge ${l.is_valid_match ? "badge-import" : "badge-err"}">${l.is_valid_match ? "Válido" : "Descartado"}</span><div class="muted">${escapeHtml(l.ai_reason)}</div></td>
    <td class="r">
      <a class="link" href="${escapeHtml(l.url)}" target="_blank" rel="noopener">Ver ↗</a>
      ${l.proxy_url && l.proxy_url !== l.url ? `<br/><a class="link" href="${escapeHtml(l.proxy_url)}" target="_blank" rel="noopener">Proxy ↗</a>` : ""}
    </td>
  </tr>`;

  const validList = sortListingItems(cachedHistoryContext.validList || [], false);
  const discardedList = sortListingItems(cachedHistoryContext.discardedList || [], false);

  if (!validList.length && !discardedList.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center; padding:1.25rem;">Sin publicaciones registradas aún para este kit.</td></tr>`;
    return;
  }

  let html = validList.length
    ? validList.map((l) => renderListingRow(l)).join("")
    : `<tr><td colspan="7" class="muted" style="text-align:center; padding:0.9rem;">Sin publicaciones válidas en stock actualmente para este kit.</td></tr>`;
  if (discardedList.length) {
    const exp = Boolean(cachedHistoryContext.discardedExpanded);
    html += `<tr class="discarded-toggle-row"><td colspan="7" style="text-align:center; padding:0.55rem;">
      <button type="button" class="btn btn-ghost btn-sm" id="btn-toggle-discarded" data-expanded="${exp ? "1" : "0"}">
        ${
          exp
            ? `Ocultar publicaciones descartadas (${discardedList.length})`
            : `Mostrar ${discardedList.length} ${discardedList.length === 1 ? "publicación descartada" : "publicaciones descartadas"}`
        }
      </button>
    </td></tr>`;
    html += discardedList.map((l) => renderListingRow(l, exp ? "discarded-listing-row" : "discarded-listing-row hidden")).join("");
  }
  tbody.innerHTML = html;
  const togBtn = document.getElementById("btn-toggle-discarded");
  if (togBtn) {
    togBtn.addEventListener("click", () => {
      cachedHistoryContext.discardedExpanded = !cachedHistoryContext.discardedExpanded;
      renderHistoryListingsTable();
    });
  }
}

function setHistoryModalHeaders(mode) {
  const thLanded = document.querySelector('th[data-sort-table="history"][data-sort-key="landed"]');
  const thStatus = document.querySelector('th[data-sort-table="history"][data-sort-key="status"]');
  if (thLanded) thLanded.textContent = mode === "market" ? "Precio Ant." : "Landed (ARS)";
  if (thStatus) thStatus.textContent = mode === "market" ? "Estado" : "Validación IA";
}

function focusHistoryListingRow(snap) {
  if (!snap) return;
  const tbody = document.getElementById("kit-listings-tbody");
  if (!tbody) return;
  const targetId = snap.listing_id ?? snap.offer_id;
  let row = targetId ? tbody.querySelector(`tr[data-listing-id="${targetId}"]`) : null;
  if (!row && snap.store_name) {
    row = Array.from(tbody.querySelectorAll("tr[data-store-name]")).find(
      (tr) => tr.dataset.storeName === snap.store_name
    );
  }
  if (!row && snap.store_region) {
    row = tbody.querySelector(`tr[data-region="${snap.store_region}"]`);
  }
  if (row) {
    if (row.classList.contains("hidden") && cachedHistoryContext?.mode === "kit") {
      cachedHistoryContext.discardedExpanded = true;
      renderHistoryListingsTable();
      row = targetId ? tbody.querySelector(`tr[data-listing-id="${targetId}"]`) : row;
    }
    if (!row) return;
    tbody.querySelectorAll("tr.row-highlight").forEach((r) => r.classList.remove("row-highlight"));
    row.scrollIntoView({ behavior: "smooth", block: "center" });
    void row.offsetWidth;
    row.classList.add("row-highlight");
    setTimeout(() => row.classList.remove("row-highlight"), 2400);
    if (targetId && Number(row.dataset.listingId) !== Number(targetId)) {
      toast(`Registro histórico de ${shortStoreName(snap.store_name)} (${fmtOrig(snap.price_original, snap.currency)}). Mostrando publicación vigente.`);
    }
  } else {
    toast(`Histórico (ya sin stock): ${shortStoreName(snap.store_name)} · ${fmtOrig(snap.price_original, snap.currency)}`);
  }
}

function clusterSnapshotsByWindow(snaps, windowMs = 300000) {
  const ordered = [...snaps]
    .map((s) => ({ snap: s, ts: Date.parse(s.captured_at || "") }))
    .filter((x) => !Number.isNaN(x.ts))
    .sort((a, b) => a.ts - b.ts);
  const buckets = [];
  for (const item of ordered) {
    const last = buckets[buckets.length - 1];
    if (!last || item.ts - last.endTs > windowMs) {
      buckets.push({ startTs: item.ts, endTs: item.ts, lastCapturedAt: item.snap.captured_at, items: [item.snap] });
    } else {
      last.endTs = item.ts;
      last.lastCapturedAt = item.snap.captured_at;
      last.items.push(item.snap);
    }
  }
  return buckets;
}

window.openKitHistory = async (kitId) => {
  const data = await api(`/api/kits/${kitId}/history`);
  const modal = document.getElementById("modal-history");
  const qJpList = JSON.parse(data.kit.queries_jp || "[]");
  const qJp = encodeURIComponent(qJpList[0] || data.kit.name);
  const mlSlug = encodeURIComponent(data.kit.name.replace(/[()]/g, "").trim().replace(/\s+/g, "-"));
  document.getElementById("kit-detail-title").innerHTML = `${escapeHtml(data.kit.name)}
    <span style="display:inline-flex; flex-wrap:wrap; gap:6px; margin-left:0.5rem; font-weight:normal;">
      <a class="btn btn-sm" href="https://www.jpfans.com/search?keyword=${qJp}" target="_blank" rel="noopener">JPFans ↗</a>
      <a class="btn btn-sm" href="https://www.suruga-ya.jp/search?category=5&search_word=${qJp}" target="_blank" rel="noopener">Suruga-ya ↗</a>
      <a class="btn btn-sm" href="https://listado.mercadolibre.com.ar/${mlSlug}" target="_blank" rel="noopener">ML AR ↗</a>
    </span>`;

  const validList = (data.listings || []).filter((l) => l.is_valid_match && l.is_authentic_bandai !== 0);
  const discardedList = (data.listings || []).filter((l) => !l.is_valid_match || l.is_authentic_bandai === 0);
  cachedHistoryContext = { mode: "kit", validList, discardedList, discardedExpanded: false };
  setHistoryModalHeaders("kit");
  tableSortState.history = { key: "landed", dir: "asc" };
  syncSortHeaders("history");
  renderHistoryListingsTable();

  if (!modal.open) modal.showModal();

  if (typeof Chart !== "undefined") {
    const ctx = document.getElementById("kit-history-chart").getContext("2d");
    if (historyChart) historyChart.destroy();
    const buckets = clusterSnapshotsByWindow(data.snapshots || [], 300000);
    const labels = buckets.map((b) => fmtLocalTime(b.lastCapturedAt).slice(0, 17));
    const mapSeriesWithMeta = (region, field) => {
      const values = [];
      const meta = [];
      for (const b of buckets) {
        const match = b.items.filter((p) => p.store_region === region && (p.in_stock === undefined || p.in_stock));
        if (!match.length) {
          values.push(null);
          meta.push(null);
          continue;
        }
        const winner = match.reduce((best, cur) => (cur[field] < best[field] ? cur : best), match[0]);
        values.push(winner[field]);
        meta.push(winner);
      }
      return { values, meta };
    };

    const jpLanded = mapSeriesWithMeta("JP", "price_ars_landed");
    const jpBase = mapSeriesWithMeta("JP", "price_ars_base");
    const arLocal = mapSeriesWithMeta("AR", "price_ars_base");

    historyChart = new Chart(ctx, {
      type: "line",
      data: {
        labels,
        datasets: [
          { label: "Mejor JP Landed (ARS)", data: jpLanded.values, _meta: jpLanded.meta, borderColor: "#22c55e", pointRadius: 4, pointHoverRadius: 7, tension: 0.25, spanGaps: true },
          { label: "Mejor JP Base (ARS)", data: jpBase.values, _meta: jpBase.meta, borderColor: "#a855f7", borderDash: [4, 4], pointRadius: 4, pointHoverRadius: 7, tension: 0.25, spanGaps: true },
          { label: "Mejor Local AR (ARS)", data: arLocal.values, _meta: arLocal.meta, borderColor: "#38bdf8", pointRadius: 5, pointHoverRadius: 8, tension: 0.25, spanGaps: true },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "nearest", intersect: false, axis: "xy" },
        onHover: (event, elements) => {
          const canvas = event?.native?.target;
          if (canvas) canvas.style.cursor = elements.length ? "pointer" : "default";
        },
        onClick: (_event, elements, chart) => {
          if (!elements.length) return;
          const { datasetIndex, index } = elements[0];
          const snap = chart.data.datasets[datasetIndex]?._meta?.[index];
          focusHistoryListingRow(snap);
        },
        plugins: {
          legend: { labels: { color: getComputedStyle(document.documentElement).getPropertyValue("--text").trim() || "#e6edf7" } },
          tooltip: {
            callbacks: {
              afterLabel: (ctxItem) => {
                const snap = ctxItem.dataset?._meta?.[ctxItem.dataIndex];
                if (!snap) return "";
                const store = shortStoreName(snap.store_name || "");
                const orig = fmtOrig(snap.price_original, snap.currency);
                return `${store} (${orig}) · Clic para ver abajo`;
              },
            },
          },
        },
        scales: {
          x: {
            ticks: { color: getComputedStyle(document.documentElement).getPropertyValue("--muted").trim() || "#93a4be" },
            grid: { color: getComputedStyle(document.documentElement).getPropertyValue("--border-subtle").trim() || "#263450" },
          },
          y: {
            ticks: { color: getComputedStyle(document.documentElement).getPropertyValue("--muted").trim() || "#93a4be" },
            grid: { color: getComputedStyle(document.documentElement).getPropertyValue("--border-subtle").trim() || "#263450" },
          },
        },
      },
    });
  }
};

// --- Mercado Global (BD Histórica Unificada) ---
let marketActiveChip = "all";
let cachedMarketItems = [];

function renderMarketRows() {
  const tbody = document.getElementById("market-tbody");
  const emptyBox = document.getElementById("market-empty");
  if (!tbody) return;

  if (!cachedMarketItems.length) {
    tbody.innerHTML = "";
    if (emptyBox) emptyBox.classList.remove("hidden");
    return;
  }
  if (emptyBox) emptyBox.classList.add("hidden");

  const mSort = tableSortState.market;
  const rows = mSort.key
    ? sortArrayBy(
        cachedMarketItems,
        mSort.dir,
        (m) => {
          if (mSort.key === "name") return m.name || "";
          if (mSort.key === "grade") return GRADE_ORDER[m.grade] ?? 99;
          if (mSort.key === "ar") return m.best_ar ? Number(m.best_ar.price_ars_base) : null;
          if (mSort.key === "jp") return m.best_jp ? Number(m.best_jp.price_ars_base) : null;
          if (mSort.key === "stores") return Number(m.stores_count || 0);
          return null;
        },
        (a, b) => {
          if (mSort.key === "stores") {
            const diff = Number(b.in_stock_count || 0) - Number(a.in_stock_count || 0);
            if (diff !== 0) return diff;
          }
          return (a.name || "").localeCompare(b.name || "", "es", { sensitivity: "base", numeric: true });
        }
      )
    : cachedMarketItems;

  tbody.innerHTML = rows
    .map((m) => {
      const arCell = m.best_ar
        ? `<div class="num"><strong>${fmtARSCompact(m.best_ar.price_ars_base)}</strong>${m.best_ar.drop_pct ? ` <span class="badge badge-import">-${m.best_ar.drop_pct}%</span>` : ""}</div>
           <div class="kit-meta">${escapeHtml(shortStoreName(m.best_ar.store_name))}</div>`
        : `<span class="muted">—</span>`;
      const jpCell = m.best_jp
        ? `<div class="num"><strong>${fmtARSCompact(m.best_jp.price_ars_base)}</strong></div>
           <div class="kit-meta">${fmtOrig(m.best_jp.price_original, m.best_jp.currency)} · ${escapeHtml(shortStoreName(m.best_jp.store_name))}</div>`
        : `<span class="muted">—</span>`;
      const wlTag = m.watchlist_kit_id
        ? `<span class="badge badge-local" style="margin-left:6px;">En Watchlist</span>`
        : "";
      const safeKey = escapeHtml(m.canonical_key);
      const encKey = encodeURIComponent(m.canonical_key);
      const janPart = m.jan_code ? ` · JAN <code>${escapeHtml(m.jan_code)}</code>` : "";
      return `<tr>
        <td>
          <div class="kit-title">${escapeHtml(m.name)}${wlTag}</div>
          <div class="kit-meta">Clave: <code>${safeKey}</code>${janPart} · ${escapeHtml(fmtRelativeTime(m.last_seen_at))}</div>
        </td>
        <td class="market-cov-cell"><span class="badge badge-muted">${escapeHtml(m.grade)}${m.scale && m.scale !== "N/A" ? " " + escapeHtml(m.scale) : ""}</span></td>
        <td class="r market-price-cell">${arCell}</td>
        <td class="r market-price-cell">${jpCell}</td>
        <td class="market-cov-cell">
          <span class="badge badge-muted">${m.stores_count} ${m.stores_count === 1 ? "tienda" : "tiendas"}</span>
          <div class="kit-meta">${m.in_stock_count} en stock</div>
        </td>
        <td class="r">
          <div class="row-actions">
            <button type="button" class="btn btn-sm" onclick="openMarketHistory(decodeURIComponent('${encKey}'))"><i data-lucide="line-chart" class="ic" aria-hidden="true"></i><span>Historial</span></button>
            ${
              m.watchlist_kit_id
                ? `<button type="button" class="btn btn-ghost btn-sm" onclick="openKitHistory(${m.watchlist_kit_id})">Ver kit</button>`
                : `<button type="button" class="btn btn-primary btn-sm" onclick="addMarketModelToWatchlist(decodeURIComponent('${encKey}'))">+ Watchlist</button>`
            }
          </div>
        </td>
      </tr>`;
    })
    .join("");
  refreshIcons();
}

async function loadMarket() {
  const tbody = document.getElementById("market-tbody");
  const sumEl = document.getElementById("market-summary");
  if (!tbody) return;

  const q = (document.getElementById("market-search")?.value || "").trim();
  const onlyStock = document.getElementById("market-only-stock")?.checked !== false;
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  params.set("only_in_stock", onlyStock ? "true" : "false");
  if (marketActiveChip === "drops") params.set("only_drops", "true");
  else if (marketActiveChip === "AR" || marketActiveChip === "JP") params.set("region", marketActiveChip);
  else if (marketActiveChip.startsWith("grade:")) params.set("grade", marketActiveChip.slice(6));

  try {
    const data = await api(`/api/market?${params.toString()}`);
    cachedMarketItems = data.items || [];
    if (sumEl) {
      sumEl.textContent = `${data.total_models} modelos únicos · ${data.total_offers} publicaciones · ${data.drops_count} bajadas detectadas`;
    }
    renderMarketRows();
  } catch (err) {
    toast(`Error cargando mercado global: ${err.message}`);
  }
}

window.openMarketHistory = async (canonicalKey) => {
  const data = await api(`/api/market/history?key=${encodeURIComponent(canonicalKey)}`);
  const modal = document.getElementById("modal-history");
  document.getElementById("kit-detail-title").innerHTML = `${escapeHtml(data.name)} <span class="badge badge-muted" style="margin-left:6px;">${escapeHtml(data.grade)} · BD Global</span>`;

  cachedHistoryContext = { mode: "market", offers: data.offers || [] };
  setHistoryModalHeaders("market");
  tableSortState.history = { key: "base", dir: "asc" };
  syncSortHeaders("history");
  renderHistoryListingsTable();

  if (!modal.open) modal.showModal();

  const ctx = document.getElementById("kit-history-chart");
  if (historyChart) historyChart.destroy();
  const hist = data.history || [];
  if (window.Chart && hist.length) {
    // market_price_history guarda deltas (solo cuando cambia una tienda); arrastrar el último estado conocido
    // de cada offer_id para calcular el verdadero mínimo de mercado AR/JP en cada instante.
    const buckets = clusterSnapshotsByWindow(hist, 300000);
    const labels = [];
    const arValues = [];
    const arMeta = [];
    const jpValues = [];
    const jpMeta = [];
    const stateByOffer = new Map();

    for (const b of buckets) {
      for (const ev of b.items) {
        const key = ev.offer_id != null ? `id:${ev.offer_id}` : `st:${ev.store_region}:${ev.store_name}`;
        stateByOffer.set(key, ev);
      }
      const bestForRegion = (reg) => {
        let winner = null;
        for (const st of stateByOffer.values()) {
          if (st.store_region !== reg) continue;
          if (st.in_stock === 0 || st.in_stock === false) continue;
          if (!winner || Number(st.price_ars_base) < Number(winner.price_ars_base)) {
            winner = st;
          }
        }
        return winner;
      };
      const bestAr = bestForRegion("AR");
      const bestJp = bestForRegion("JP");
      labels.push(fmtLocalTime(b.lastCapturedAt).slice(0, 17));
      arValues.push(bestAr ? Number(bestAr.price_ars_base) : null);
      arMeta.push(bestAr);
      jpValues.push(bestJp ? Number(bestJp.price_ars_base) : null);
      jpMeta.push(bestJp);
    }

    const cs = getComputedStyle(document.documentElement);
    const txt = cs.getPropertyValue("--text").trim() || "#e6edf7";
    const mut = cs.getPropertyValue("--muted").trim() || "#93a4be";
    const grd = cs.getPropertyValue("--border-subtle").trim() || "#263450";
    historyChart = new Chart(ctx, {
      type: "line",
      data: {
        labels,
        datasets: [
          { label: "Mejor Local AR (Base ARS)", data: arValues, _meta: arMeta, borderColor: "#38bdf8", pointRadius: 5, pointHoverRadius: 8, tension: 0.2, spanGaps: true },
          { label: "Mejor Japón (Base ARS)", data: jpValues, _meta: jpMeta, borderColor: "#22c55e", borderDash: [4, 4], pointRadius: 4, pointHoverRadius: 7, tension: 0.2, spanGaps: true },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "nearest", intersect: false, axis: "xy" },
        onHover: (event, elements) => {
          const canvas = event?.native?.target;
          if (canvas) canvas.style.cursor = elements.length ? "pointer" : "default";
        },
        onClick: (_event, elements, chart) => {
          if (!elements.length) return;
          const { datasetIndex, index } = elements[0];
          const snap = chart.data.datasets[datasetIndex]?._meta?.[index];
          focusHistoryListingRow(snap);
        },
        plugins: {
          legend: { labels: { color: txt } },
          tooltip: {
            callbacks: {
              afterLabel: (ctxItem) => {
                const snap = ctxItem.dataset?._meta?.[ctxItem.dataIndex];
                if (!snap) return "";
                const store = shortStoreName(snap.store_name || "");
                const orig = fmtOrig(snap.price_original, snap.currency);
                return `${store} (${orig}) · Clic para ver abajo`;
              },
            },
          },
        },
        scales: {
          x: { ticks: { color: mut }, grid: { color: grd } },
          y: { ticks: { color: mut }, grid: { color: grd } },
        },
      },
    });
  }
};

window.addMarketModelToWatchlist = async (canonicalKey) => {
  const m = cachedMarketItems.find((x) => x.canonical_key === canonicalKey);
  if (!m) return;
  toast(`Preparando "${m.name}" para tu Watchlist...`);
  try {
    const opt = await api("/api/ai/optimize-query", { method: "POST", body: JSON.stringify({ query: m.name }) });
    const p = opt.plan || {};
    const res = await api("/api/kits", {
      method: "POST",
      body: JSON.stringify({
        name: p.official_name || m.name,
        grade: p.grade || (["HG", "RG", "MG", "PG", "SD", "FM", "EG", "30MM"].includes(m.grade) ? m.grade : "OTHER"),
        scale: p.scale || m.scale || "1/144",
        mold_year: m.mold_year || p.mold_year || opt.official_msrp?.mold_year || null,
        msrp_jpy: m.msrp_jpy || opt.official_msrp?.msrp_jpy || 0,
        box_tier: p.box_tier || "medium",
        jan_code: m.jan_code || p.jan_code || opt.official_msrp?.jan_code || "",
        queries_jp: p.query_jp ? [p.query_jp] : (m.name_jp ? [m.name_jp] : []),
        queries_en: p.query_en ? [p.query_en] : [m.name],
        queries_ar: p.query_ar ? [p.query_ar] : [m.name],
        required_keywords: p.required_keywords || [],
        excluded_keywords: p.excluded_keywords || [],
        enabled: true,
      }),
    });
    if (res && res.id) {
      await api(`/api/scan?kit_id=${res.id}`, { method: "POST" });
      toast(`"${p.official_name || m.name}" sumado a tu Watchlist y cruzado con caché.`);
      loadMarket();
    }
  } catch (err) {
    toast(`No se pudo sumar a Watchlist: ${err.message}`);
  }
};

// --- Stores ---
function renderStoresChips(stores) {
  const wrap = document.getElementById("stores-chips");
  if (!wrap) return;
  const activeCnt = stores.filter((s) => s.enabled).length;
  const errCnt = stores.filter((s) => s.last_status === "blocked" || s.last_status === "error").length;
  const disCnt = stores.length - activeCnt;
  const jpCnt = stores.filter((s) => s.region === "JP").length;
  const arCnt = stores.filter((s) => s.region === "AR").length;
  const defs = [
    { id: "all", label: `Todas (${stores.length})`, count: stores.length },
    { id: "active", label: `Activas (${activeCnt})`, count: activeCnt },
    { id: "error", label: `Con error (${errCnt})`, count: errCnt },
    { id: "disabled", label: `Pausadas (${disCnt})`, count: disCnt },
    { id: "JP", label: `Japón (${jpCnt})`, count: jpCnt },
    { id: "AR", label: `Argentina (${arCnt})`, count: arCnt },
  ];
  if (!defs.some((d) => d.id === storesActiveChip)) storesActiveChip = "all";

  wrap.innerHTML = defs
    .map((d) => {
      const zeroCls = d.count === 0 && d.id !== "all" ? " muted-zero" : "";
      const actCls = d.id === storesActiveChip ? " active" : "";
      return `<button type="button" class="chip${actCls}${zeroCls}" data-filter="${escapeHtml(d.id)}" aria-pressed="${d.id === storesActiveChip ? "true" : "false"}">${escapeHtml(d.label)}</button>`;
    })
    .join("");

  wrap.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      storesActiveChip = chip.dataset.filter;
      wrap.querySelectorAll(".chip").forEach((c) => {
        const on = c.dataset.filter === storesActiveChip;
        c.classList.toggle("active", on);
        c.setAttribute("aria-pressed", on ? "true" : "false");
      });
      renderStoresLists();
    });
  });
}

function renderStoresLists() {
  const q = (document.getElementById("stores-search")?.value || "").trim().toLowerCase();
  const isErr = (s) => s.last_status === "blocked" || s.last_status === "error";

  const matches = (s) => {
    const matchChip =
      storesActiveChip === "all" ||
      (storesActiveChip === "active" && s.enabled) ||
      (storesActiveChip === "disabled" && !s.enabled) ||
      (storesActiveChip === "error" && isErr(s)) ||
      s.region === storesActiveChip;
    const matchQ =
      !q ||
      s.name.toLowerCase().includes(q) ||
      (s.base_url || "").toLowerCase().includes(q) ||
      adapterLabel(s.adapter).toLowerCase().includes(q);
    return matchChip && matchQ;
  };

  // Sort: Active healthy -> Active error -> Disabled
  const sortStores = (arr) =>
    [...arr].sort((a, b) => {
      const rank = (s) => (s.enabled ? (isErr(s) ? 1 : 0) : 2);
      const r = rank(a) - rank(b);
      return r !== 0 ? r : a.name.localeCompare(b.name);
    });

  const renderCard = (s) => {
    const err = isErr(s);
    const statusCls = !s.enabled
      ? "badge-muted"
      : s.last_status === "ok"
      ? "badge-import"
      : err
      ? "badge-err"
      : "badge-muted";
    const statusLabel = !s.enabled ? "pausada" : s.last_status || "sin probar";
    const hErr = humanStoreError(s.last_error);
    const cardCls = `store-card${err ? " has-error" : ""}${!s.enabled ? " is-disabled" : ""}`;

    return `<article class="${cardCls}">
      <div class="store-card-top">
        <div class="store-card-info">
          <div class="store-title-row">
            <strong>${escapeHtml(s.name)}</strong>
            <span class="badge ${statusCls}">${escapeHtml(statusLabel)}</span>
          </div>
          <div class="store-meta">
            <span>${escapeHtml(adapterLabel(s.adapter))}</span> · <a class="link" href="${escapeHtml(s.base_url)}" target="_blank" rel="noopener">${escapeHtml(shortDomain(s.base_url))}</a>
          </div>
        </div>
        <label class="switch-wrap" aria-label="${s.enabled ? "Pausar" : "Activar"} ${escapeHtml(s.name)}">
          <input type="checkbox" class="sr-only" ${s.enabled ? "checked" : ""} onchange="patchStore(${s.id}, {enabled: this.checked})" />
          <span class="switch-track"><span class="switch-thumb"></span></span>
        </label>
      </div>
      ${
        hErr.short
          ? `<details class="error-summary">
               <summary><span>${escapeHtml(hErr.short)}</span><span class="kit-meta">Detalle ▾</span></summary>
               <div class="error-detail">${escapeHtml(hErr.detail)}</div>
             </details>`
          : ""
      }
      ${
        s.slug === "mercari_jp"
          ? `<label class="sub-toggle-row">
               <span>Solo Shops oficiales (excluir particulares)</span>
               <input type="checkbox" ${s.official_sellers_only ? "checked" : ""} onchange="patchStore(${s.id}, {official_sellers_only: this.checked})" />
             </label>`
          : ""
      }
      ${
        s.slug === "mercadolibre_ar" && s.ml_sweep_status
          ? `<div class="store-meta" style="color:var(--accent);">Barrido general (${escapeHtml(s.ml_sweep_status.provider || "api")}): <strong>${s.ml_sweep_status.items_count}</strong> listados en caché · ${escapeHtml(fmtRelativeTime(s.ml_sweep_status.fetched_at))}</div>`
          : ""
      }
      ${
        s.slug !== "mercadolibre_ar" && s.catalog_status && s.catalog_status.blocked_until && new Date(s.catalog_status.blocked_until) > new Date()
          ? `<div class="store-meta" style="color:var(--orange-text);">Enfriamiento anti-bot hasta ${escapeHtml(fmtLocalTime(s.catalog_status.blocked_until))}${s.catalog_status.items_count ? ` · usando ${s.catalog_status.items_count} en caché` : ""}</div>`
          : s.slug !== "mercadolibre_ar" && s.catalog_status && s.catalog_status.fetched_at
          ? `<div class="store-meta" style="color:var(--green-text);">Caché global (${s.catalog_status.mode === "catalog_url" ? "catálogo" : s.catalog_status.mode === "woocommerce_api" ? "Store API" : "barrido"}): <strong>${s.catalog_status.items_count}</strong> kits (${s.catalog_status.in_stock_count} stock · ${s.catalog_status.pages} req.) · ${escapeHtml(fmtRelativeTime(s.catalog_status.fetched_at))}</div>`
          : s.slug !== "mercadolibre_ar" && s.global_sweep_active
          ? `<div class="store-meta">Barrido global activo · caché pendiente de primera carga</div>`
          : ""
      }
      <div class="store-actions">
        ${
          s.slug === "mercadolibre_ar"
            ? `<button type="button" class="btn btn-sm" onclick="configMercadoLibre(${s.id})"><i data-lucide="key-round" class="ic" aria-hidden="true"></i><span>API ML</span></button>`
            : `<button type="button" class="btn btn-sm" onclick="configStoreCatalog(${s.id})"><i data-lucide="layers" class="ic" aria-hidden="true"></i><span>${s.config_json?.catalog_url ? "Catálogo ✓" : s.global_sweep_active ? "Caché ✓" : "Caché"}</span></button>`
        }
        <button type="button" class="btn btn-sm" onclick="testStore(${s.id})">${err ? "Reintentar" : "Probar"}</button>
        <button type="button" class="btn btn-sm btn-icon btn-danger-ghost" onclick="deleteStore(${s.id})" aria-label="Eliminar ${escapeHtml(s.name)}" title="Eliminar tienda"><i data-lucide="trash-2" class="ic" aria-hidden="true"></i></button>
      </div>
    </article>`;
  };

  const jpFiltered = sortStores(cachedStores.filter((s) => s.region === "JP" && matches(s)));
  const arFiltered = sortStores(cachedStores.filter((s) => s.region === "AR" && matches(s)));

  document.getElementById("stores-jp-col").classList.toggle("hidden", storesActiveChip === "AR");
  document.getElementById("stores-ar-col").classList.toggle("hidden", storesActiveChip === "JP");

  document.getElementById("stores-jp-count").textContent = `${jpFiltered.length} tiendas`;
  document.getElementById("stores-ar-count").textContent = `${arFiltered.length} tiendas`;

  document.getElementById("stores-jp-list").innerHTML = jpFiltered.length
    ? jpFiltered.map(renderCard).join("")
    : `<div class="empty-state"><p>Sin tiendas de Japón para este filtro.</p></div>`;
  document.getElementById("stores-ar-list").innerHTML = arFiltered.length
    ? arFiltered.map(renderCard).join("")
    : `<div class="empty-state"><p>Sin tiendas de Argentina para este filtro.</p></div>`;
  refreshIcons();
}

async function loadStores() {
  cachedStores = await api("/api/stores");
  const activeCnt = cachedStores.filter((s) => s.enabled).length;
  const errCnt = cachedStores.filter((s) => s.last_status === "blocked" || s.last_status === "error").length;
  const sumEl = document.getElementById("stores-summary");
  if (sumEl) sumEl.textContent = `${activeCnt} activas · ${errCnt} con error · ${cachedStores.length} total`;
  renderStoresChips(cachedStores);
  renderStoresLists();
}

window.patchStore = async (id, body) => {
  await api(`/api/stores/${id}`, { method: "PATCH", body: JSON.stringify(body) });
  toast("Tienda actualizada");
  loadStores();
};

function updateMlModalEstimate() {
  const f = document.getElementById("form-ml-api");
  if (!f) return;
  const prov = f.elements.namedItem("provider").value;
  document.getElementById("ml-serpapi-field").classList.toggle("hidden", prov !== "serpapi");
  document.getElementById("ml-apify-field").classList.toggle("hidden", prov !== "apify");

  const est = document.getElementById("ml-quota-estimate");
  const sweepOn = f.elements.namedItem("sweep_mode").checked;
  const qCount = Math.max(
    1,
    String(f.elements.namedItem("sweep_queries").value || "")
      .split(",")
      .map((x) => x.trim())
      .filter(Boolean).length
  );
  const pages = prov === "serpapi" ? Math.max(1, Math.min(5, Number(f.elements.namedItem("sweep_pages")?.value || 1))) : 1;
  const intervalH = Math.max(1, Number(f.elements.namedItem("sweep_interval_hours").value || 12));
  const sweepsPerDay = Math.min(3, Math.max(0.2, 24 / intervalH));
  const creditsPerSweep = qCount * pages;
  const monthly = Math.round(creditsPerSweep * sweepsPerDay * 30);

  if (prov === "none") {
    est.textContent = "Mercado Libre quedará pausado hasta que elijas un proveedor.";
  } else if (!sweepOn) {
    est.textContent = `Sin barrido general: consultará 1 vez por cada kit activo de tu Watchlist en cada escaneo.`;
  } else if (prov === "serpapi") {
    const ok = monthly <= 250;
    const maxItems = creditsPerSweep * 48;
    est.innerHTML = `Consumo estimado: <strong>${qCount} búsq. × ${pages} pág. (hasta ${maxItems} ítems) × ${sweepsPerDay.toFixed(1)}/día ≈ ${monthly}/250 consultas/mes</strong> — <span style="color:${ok ? "var(--green-text)" : "var(--orange-text)"};">${ok ? "entra 100% gratis en SerpApi" : "supera 250/mes (subí el intervalo o bajá páginas/queries)"}</span>.`;
  } else {
    est.innerHTML = `Consumo estimado con Barrido General: <strong>${qCount} corridas × ${sweepsPerDay.toFixed(1)}/día ≈ ${monthly} corridas/mes</strong> en Apify.`;
  }
}

window.configMercadoLibre = (id) => {
  const store = cachedStores.find((s) => s.id === id);
  const cfg = store?.config_json || {};
  const f = document.getElementById("form-ml-api");
  f.reset();
  f.elements.namedItem("store_id").value = String(id);

  const defaultProv = cfg.provider || (cfg.has_serpapi_key ? "serpapi" : cfg.has_apify_token ? "apify" : "serpapi");
  f.elements.namedItem("provider").value = defaultProv;
  f.elements.namedItem("sweep_mode").checked = cfg.sweep_mode !== false;
  const sq = Array.isArray(cfg.sweep_queries) && cfg.sweep_queries.length
    ? cfg.sweep_queries.join(", ")
    : "bandai gunpla, gundam model kit, bandai rg hg";
  f.elements.namedItem("sweep_queries").value = sq;
  if (f.elements.namedItem("sweep_pages")) f.elements.namedItem("sweep_pages").value = cfg.sweep_pages ?? 1;
  if (f.elements.namedItem("serpapi_filters")) f.elements.namedItem("serpapi_filters").value = cfg.serpapi_filters || "";
  f.elements.namedItem("sweep_interval_hours").value = cfg.sweep_interval_hours ?? 12;
  f.elements.namedItem("serpapi_sort").value = cfg.serpapi_sort || "";
  const urlInp = document.getElementById("ml-filter-url-input");
  if (urlInp) urlInp.value = "";

  const badge = document.getElementById("ml-key-badge");
  if (cfg.has_serpapi_key) {
    badge.textContent = "SerpApi lista";
    badge.className = "badge badge-import";
  } else if (cfg.has_apify_token) {
    badge.textContent = "Apify listo";
    badge.className = "badge badge-local";
  } else {
    badge.textContent = "Sin API Key";
    badge.className = "badge badge-muted";
  }

  const cacheEl = document.getElementById("ml-sweep-cache-info");
  const st = store?.ml_sweep_status;
  cacheEl.textContent = st
    ? `Último barrido: ${fmtRelativeTime(st.fetched_at)} · ${st.items_count} publicaciones cacheadas (${st.provider})`
    : "Todavía no se ejecutó ningún barrido general de Mercado Libre.";

  updateMlModalEstimate();
  document.getElementById("modal-ml-api").showModal();
};

window.configStoreCatalog = (id) => {
  const s = cachedStores.find((x) => x.id === id);
  if (!s) return;
  const f = document.getElementById("form-store-catalog");
  const cfg = s.config_json || {};
  f.reset();
  f.elements.namedItem("store_id").value = String(id);
  const gsCb = f.elements.namedItem("global_sweep");
  if (gsCb) gsCb.checked = cfg.global_sweep !== false;
  const sqInp = f.elements.namedItem("sweep_queries");
  if (sqInp) {
    const curSq = Array.isArray(cfg.sweep_queries) ? cfg.sweep_queries.join(", ") : (cfg.sweep_queries || "");
    sqInp.value = curSq;
    sqInp.placeholder = `Preset: ${(s.default_sweep_queries || ["gundam"]).join(", ")}`;
  }
  f.elements.namedItem("catalog_url").value = cfg.catalog_url || "";
  f.elements.namedItem("catalog_max_pages").value = cfg.catalog_max_pages || 6;
  f.elements.namedItem("catalog_cache_hours").value = cfg.catalog_cache_hours || s.default_cache_hours || 6;
  document.getElementById("modal-store-catalog-title").textContent = `Caché global · ${s.name}`;
  const badge = document.getElementById("store-catalog-badge");
  if (cfg.catalog_url) {
    badge.textContent = "Catálogo completo";
    badge.className = "badge badge-import";
  } else if (cfg.global_sweep !== false) {
    badge.textContent = "Barrido global";
    badge.className = "badge badge-local";
  } else {
    badge.textContent = "Consulta por kit";
    badge.className = "badge badge-muted";
  }
  const info = document.getElementById("store-catalog-cache-info");
  if (s.catalog_status && s.catalog_status.fetched_at) {
    const modeLbl = s.catalog_status.mode === "catalog_url" ? "Catálogo" : s.catalog_status.mode === "woocommerce_api" ? "WooCommerce API" : "Barrido global";
    info.textContent = `Última carga (${modeLbl}): ${s.catalog_status.items_count} productos (${s.catalog_status.in_stock_count} en stock, ${s.catalog_status.pages} req.) · ${fmtRelativeTime(s.catalog_status.fetched_at)}.`;
  } else {
    info.textContent = "Sin caché todavía. Se poblará automáticamente en el próximo escaneo o tocando Refrescar caché.";
  }
  document.getElementById("modal-store-catalog").showModal();
};

window.deleteStore = async (id) => {
  if (!confirm("¿Eliminar esta tienda?")) return;
  await api(`/api/stores/${id}`, { method: "DELETE" });
  toast("Tienda eliminada");
  loadStores();
};

window.testStore = async (id) => {
  toast("Probando búsqueda en vivo (Gundam)...");
  const res = await api(`/api/stores/${id}/test?query=Gundam`, { method: "POST" });
  if (res.ok) {
    toast(`OK: ${res.count} resultados encontrados`);
  } else {
    toast(`Error/Bloqueo: ${res.error}`);
  }
  loadStores();
};

// --- Channels & Settings ---
const ALERT_TYPE_META = {
  local_all_time_low: { short: "🇦🇷📉 Mínimo AR", cls: "badge-local" },
  local_beats_import: { short: "🇦🇷 Conviene Local", cls: "badge-local" },
  local_arbitrage: { short: "🏷️ Oferta AR", cls: "badge-import" },
  all_time_low: { short: "✈️ Mínimo JP", cls: "badge-err" },
  msrp_drop: { short: "🔥 Liquidación MSRP", cls: "badge-warn" },
  jp_arbitrage: { short: "⚡ Arbitraje JP", cls: "badge-shop" },
  deal_vs_ar: { short: "💎 JP vs AR", cls: "badge-muted" },
};
const ALL_ALERT_TYPE_KEYS = Object.keys(ALERT_TYPE_META);
const AR_DEFAULT_ALERT_TYPES = ["local_all_time_low", "local_beats_import", "local_arbitrage"];

function renderChannelFilterBadges(types) {
  const list = Array.isArray(types) ? types : ALL_ALERT_TYPE_KEYS;
  if (!list.length) return `<span class="badge badge-muted">Sin avisos seleccionados (silenciado)</span>`;
  if (list.length === ALL_ALERT_TYPE_KEYS.length) return `<span class="badge badge-muted">Todos los avisos</span>`;
  return list
    .map((t) => {
      const m = ALERT_TYPE_META[t] || { short: t, cls: "badge-muted" };
      return `<span class="badge ${m.cls}">${escapeHtml(m.short)}</span>`;
    })
    .join("");
}

async function loadChannels() {
  const list = await api("/api/channels");
  window.__cachedChannels = list;
  const container = document.getElementById("channels-list");
  if (!list.length) {
    container.innerHTML = `<div class="empty-state"><p>No hay canales configurados todavía. Sumá tu Webhook de Discord o bot de Telegram.</p></div>`;
    return list;
  }
  container.innerHTML = list
    .map(
      (c) => `<article class="store-card ${c.enabled ? "" : "is-disabled"}">
        <div class="store-card-top">
          <div class="store-card-info">
            <div class="store-title-row">
              <strong>${escapeHtml(c.name)}</strong>
              <span class="badge badge-local">${escapeHtml(c.channel_type)}</span>
            </div>
            <div class="store-meta">Mín: ${escapeHtml(c.min_severity)} ${c.last_sent_at ? "· Último: " + escapeHtml(fmtLocalTime(c.last_sent_at)) : ""}</div>
            <div class="channel-filters-row">${renderChannelFilterBadges(c.alert_types)}</div>
            ${c.last_error ? `<div class="store-meta" style="color:var(--red-text);">${escapeHtml(c.last_error)}</div>` : ""}
          </div>
          <label class="switch-wrap" aria-label="${c.enabled ? "Pausar" : "Activar"} canal ${escapeHtml(c.name)}">
            <input type="checkbox" class="sr-only" ${c.enabled ? "checked" : ""} onchange="toggleChannel(${c.id}, this.checked)" />
            <span class="switch-track"><span class="switch-thumb"></span></span>
          </label>
        </div>
        <div class="store-actions">
          <button type="button" class="btn btn-sm" onclick="editChannel(${c.id})"><i data-lucide="sliders-horizontal" class="ic" aria-hidden="true"></i><span>Filtros / Editar</span></button>
          <button type="button" class="btn btn-sm" onclick="testChannel(${c.id})">Probar envío</button>
          <button type="button" class="btn btn-sm btn-icon btn-danger-ghost" onclick="deleteChannel(${c.id})" aria-label="Eliminar canal ${escapeHtml(c.name)}" title="Eliminar canal"><i data-lucide="trash-2" class="ic" aria-hidden="true"></i></button>
        </div>
      </article>`
    )
    .join("");
  refreshIcons();
  return list;
}

window.editChannel = (id) => {
  const ch = (window.__cachedChannels || []).find((x) => x.id === id);
  if (!ch) return;
  const f = document.getElementById("form-channel");
  f.reset();
  f.elements.namedItem("id").value = String(ch.id);
  f.elements.namedItem("name").value = ch.name || "";
  const typeSel = document.getElementById("channel-type-select");
  typeSel.value = ch.channel_type || "discord";
  typeSel.disabled = true;
  f.elements.namedItem("min_severity").value = ch.min_severity || "deal";
  renderChannelFields(ch.channel_type, ch.config_json || {}, true);

  const selected = new Set(Array.isArray(ch.alert_types) ? ch.alert_types : ALL_ALERT_TYPE_KEYS);
  f.querySelectorAll('input[name="alert_types"]').forEach((cb) => {
    cb.checked = selected.has(cb.value);
  });

  document.getElementById("modal-channel-title").textContent = `Editar Canal · ${ch.name}`;
  document.getElementById("btn-save-channel").textContent = "Guardar cambios";
  document.getElementById("modal-channel").showModal();
};

window.toggleChannel = async (id, enabled) => {
  await api(`/api/channels/${id}?enabled=${enabled}`, { method: "PATCH" });
  toast(enabled ? "Canal habilitado" : "Canal pausado");
  loadSettingsTab();
};
window.deleteChannel = async (id) => {
  if (!confirm("¿Eliminar este canal de notificaciones?")) return;
  await api(`/api/channels/${id}`, { method: "DELETE" });
  toast("Canal eliminado");
  loadSettingsTab();
};
window.testChannel = async (id) => {
  const res = await api(`/api/channels/${id}/test`, { method: "POST" });
  toast(res.ok ? "Alerta de prueba enviada" : `Falló envío: ${res.message}`);
  loadSettingsTab();
};

function renderChannelFields(type, cfg = {}, isEdit = false) {
  const el = document.getElementById("channel-dynamic-fields");
  const reqIfNew = isEdit ? "" : "required";
  if (type === "discord") {
    const ph = isEdit && cfg.has_webhook_url ? "Webhook guardado (dejá vacío para conservar)" : "https://discord.com/api/webhooks/...";
    el.innerHTML = `<label>Discord Webhook URL <input type="url" name="cfg_webhook_url" ${reqIfNew} placeholder="${escapeHtml(ph)}" /></label>`;
  } else if (type === "telegram") {
    const ph = isEdit && cfg.has_bot_token ? "Token guardado (dejá vacío para conservar)" : "123456:ABC-DEF...";
    el.innerHTML = `
      <label>Bot Token (@BotFather) <input type="text" name="cfg_bot_token" ${reqIfNew} placeholder="${escapeHtml(ph)}" /></label>
      <label>Chat ID <input type="text" name="cfg_chat_id" required value="${escapeHtml(cfg.chat_id || "")}" placeholder="Ej: 123456789" /></label>`;
  } else if (type === "ntfy") {
    el.innerHTML = `
      <label>Servidor ntfy <input type="url" name="cfg_server_url" value="${escapeHtml(cfg.server_url || "https://ntfy.sh")}" /></label>
      <label>Topic secreto <input type="text" name="cfg_topic" required value="${escapeHtml(cfg.topic || "")}" placeholder="pricehunter-gunpla-mi-id" /></label>`;
  } else if (type === "webhook") {
    el.innerHTML = `<label>URL destino (POST JSON) <input type="url" name="cfg_url" required value="${escapeHtml(cfg.url || "")}" placeholder="https://..." /></label>`;
  } else if (type === "email") {
    const ph = isEdit && cfg.has_smtp_password ? "Contraseña guardada (dejá vacío para conservar)" : "";
    el.innerHTML = `
      <div class="inline-pair">
        <label>SMTP Host <input type="text" name="cfg_smtp_host" required value="${escapeHtml(cfg.smtp_host || "")}" placeholder="smtp.gmail.com" /></label>
        <label>Puerto <input type="number" name="cfg_smtp_port" value="${escapeHtml(cfg.smtp_port || 587)}" /></label>
      </div>
      <div class="inline-pair">
        <label>Usuario SMTP <input type="text" name="cfg_smtp_user" value="${escapeHtml(cfg.smtp_user || "")}" /></label>
        <label>Contraseña / App Password <input type="password" name="cfg_smtp_password" placeholder="${escapeHtml(ph)}" /></label>
      </div>
      <label>Email destino <input type="text" name="cfg_to_email" required value="${escapeHtml(cfg.to_email || "")}" placeholder="tu@correo.com" /></label>`;
  }
}

async function loadSettingsForms() {
  const s = await api("/api/settings");
  cachedSettings = s;
  const fillForm = (formId, obj) => {
    const f = document.getElementById(formId);
    if (!f) return;
    Object.entries(obj).forEach(([k, v]) => {
      const inp = f.elements.namedItem(k);
      if (!inp) return;
      if (inp.type === "checkbox") inp.checked = Boolean(v);
      else if (Array.isArray(v)) inp.value = v.join(", ");
      else inp.value = v ?? "";
    });
    setFormDirty(formId, false);
  };
  fillForm("landed-settings-form", s.landed_cost);
  const lf = document.getElementById("landed-settings-form");
  if (lf && s.landed_cost.intl_shipping_usd_consolidated) {
    const sc = s.landed_cost.intl_shipping_usd_consolidated;
    if (lf.elements.namedItem("ship_cons_small")) lf.elements.namedItem("ship_cons_small").value = sc.small ?? 23;
    if (lf.elements.namedItem("ship_cons_medium")) lf.elements.namedItem("ship_cons_medium").value = sc.medium ?? 30;
    if (lf.elements.namedItem("ship_cons_large")) lf.elements.namedItem("ship_cons_large").value = sc.large ?? 42;
    if (lf.elements.namedItem("ship_cons_xl")) lf.elements.namedItem("ship_cons_xl").value = sc.xl ?? 60;
  }
  const customDet = document.getElementById("custom-customs-details");
  if (customDet) customDet.open = s.landed_cost.customs_regime === "custom";

  fillForm("ai-settings-form", s.ai);
  fillForm("schedule-form", s.schedule);
  fillForm("rules-form", s.alert_rules);

  const keyBadge = document.getElementById("ai-key-status");
  if (keyBadge) {
    keyBadge.textContent = s.ai.has_api_key ? "API Key lista" : "Sin API Key";
    keyBadge.className = `badge ${s.ai.has_api_key ? "badge-import" : "badge-muted"}`;
  }
  const antiPill = document.getElementById("antispam-summary-pill");
  if (antiPill) {
    antiPill.textContent = `${s.alert_rules.cooldown_hours ?? 24}h · ${s.alert_rules.min_drop_retrigger_pct ?? 10}%`;
  }
  return s;
}

async function loadSettingsTab() {
  const [channels, s, runs] = await Promise.all([loadChannels(), loadSettingsForms(), loadRuns()]);
  const strip = document.getElementById("settings-summary-strip");
  if (!strip) return;

  const activeCh = channels.filter((c) => c.enabled);
  const chSub = activeCh.length ? activeCh.map((c) => c.name).slice(0, 2).join(", ") : "Sin canales activos";
  const aiLim = Math.max(1, Number(s.ai.daily_call_limit || 200));
  const aiCalls = Number(s.ai.calls_today || 0);
  const aiPct = Math.min(100, (aiCalls / aiLim) * 100);
  const hrsShort = (s.schedule.hours || []).map((h) => h.split(":")[0]).join("·") + (s.schedule.hours?.length ? "h" : "");
  const lastRun = runs[0];
  const lrMeta = lastRun ? runStatusMeta(lastRun.status) : null;

  strip.innerHTML = `
    <div class="kpi-tile">
      <div class="kpi-tile-main">
        <div class="kpi-label">Canales</div>
        <div class="kpi-value ${activeCh.length ? "green" : ""}">${activeCh.length} ${activeCh.length === 1 ? "activo" : "activos"}</div>
        <div class="kpi-sub">${escapeHtml(chSub)}</div>
      </div>
    </div>
    <div class="kpi-tile">
      <div class="kpi-tile-main">
        <div class="kpi-label">IA Gemini</div>
        <div class="kpi-value accent">${s.ai.has_api_key ? `${aiPct.toFixed(1)}%` : "Heurístico"}</div>
        <div class="kpi-sub">${s.ai.has_api_key ? `${aiCalls}/${aiLim} llamadas hoy` : "Sin API Key"}</div>
      </div>
    </div>
    <div class="kpi-tile">
      <div class="kpi-tile-main">
        <div class="kpi-label">Escaneo Auto</div>
        <div class="kpi-value">${s.schedule.enabled ? escapeHtml(hrsShort || "Activo") : "Pausado"}</div>
        <div class="kpi-sub">${escapeHtml((s.schedule.timezone || "").split("/").pop().replace(/_/g, " "))}</div>
      </div>
    </div>
    <div class="kpi-tile">
      <div class="kpi-tile-main">
        <div class="kpi-label">Última Corrida</div>
        <div class="kpi-value ${lastRun?.status === "completed" ? "green" : ""}">${lastRun ? `#${lastRun.id} ${lrMeta.label}` : "—"}</div>
        <div class="kpi-sub">${lastRun ? `${lastRun.listings_found} list. · ${lastRun.new_alerts} alertas` : "Sin corridas aún"}</div>
      </div>
    </div>
  `;
}

// --- Simulator ---
async function populateSimulatorSources() {
  const [over, stores] = await Promise.all([api("/api/overview"), api("/api/stores")]);
  window.__simComparisons = over.comparisons || [];
  window.__simJpStores = stores.filter((s) => s.region === "JP");

  const kitSel = document.getElementById("sim-kit-select");
  if (kitSel) {
    const prev = kitSel.value;
    kitSel.innerHTML =
      `<option value="">— Ingreso manual —</option>` +
      window.__simComparisons
        .map((c) => {
          const jpTag = c.best_jp ? ` · JP ${fmtOrig(c.best_jp.price_original, c.best_jp.currency)}` : "";
          const arTag = c.best_ar ? ` · AR ${fmtARSCompact(c.best_ar.price_ars_base)}` : "";
          return `<option value="${c.kit.id}">${escapeHtml(c.kit.name)}${jpTag}${arTag}</option>`;
        })
        .join("");
    kitSel.value = prev;
  }

  const storeSel = document.getElementById("sim-store-select");
  if (storeSel) {
    const prevS = storeSel.value;
    storeSel.innerHTML =
      window.__simJpStores
        .map(
          (s) =>
            `<option value="${escapeHtml(s.adapter)}" data-slug="${escapeHtml(s.slug)}" data-free="${s.supports_free_shipping ? "1" : "0"}">${escapeHtml(s.name)}</option>`
        )
        .join("") + `<option value="mercari_jp" data-slug="proxy" data-free="0">Compra vía Proxy (genérico)</option>`;
    if (prevS) storeSel.value = prevS;
  }
}

async function runSimulation(e) {
  if (e) e.preventDefault();
  const priceVal = Number(document.getElementById("sim-price").value);
  if (!priceVal || priceVal <= 0) return;

  const storeSel = document.getElementById("sim-store-select");
  const opt = storeSel.options[storeSel.selectedIndex];
  const adapter = storeSel.value || "mercari_jp";
  const freeShip = opt ? opt.dataset.free === "1" : false;
  const customShipRaw = document.getElementById("sim-custom-ship").value;
  const localAr = Number(document.getElementById("sim-local").value) || null;
  const payload = {
    price_original: priceVal,
    currency: document.getElementById("sim-currency").value,
    box_tier: document.getElementById("sim-box").value,
    store_adapter: adapter,
    supports_free_shipping: freeShip,
    shipping_mode: document.getElementById("sim-mode").value,
    custom_shipping_amount: customShipRaw !== "" ? Number(customShipRaw) : null,
    custom_shipping_currency: document.getElementById("sim-custom-ship-cur").value,
    local_ar_price: localAr,
  };
  const r = await api("/api/landed/simulate", { method: "POST", body: JSON.stringify(payload) });

  const total = Math.max(1, r.price_ars_landed || 1);
  const basePart = Math.max(0, r.price_ars_base || 0);
  const shipPart = Math.max(0, (r.proxy_fee_ars || 0) + (r.jp_domestic_ars || 0) + (r.handling_jp_ars || 0) + (r.intl_shipping_ars || 0));
  const taxPart = Math.max(0, (r.customs_tax_ars || 0) + (r.customs_handling_ars || 0) + (r.safety_buffer_ars || 0));
  const pctBase = ((basePart / total) * 100).toFixed(1);
  const pctShip = ((shipPart / total) * 100).toFixed(1);
  const pctTax = Math.max(0, 100 - Number(pctBase) - Number(pctShip)).toFixed(1);
  const modeLabel =
    r.shipping_mode === "individual"
      ? "Individual"
      : `Consolidado (${r.kits_per_parcel || 1} ${(r.kits_per_parcel || 1) === 1 ? "caja" : "cajas"}/paq.)`;

  let bannerHtml = "";
  if (localAr && localAr > 0) {
    const diff = r.price_ars_landed - localAr;
    const marginPct = Number(r.local_margin_pct ?? cachedSettings?.alert_rules?.local_beats_import_margin_pct ?? 10);
    const localWins = localAr <= r.price_ars_landed * (1 + marginPct / 100);
    const savAbs = Math.abs(diff);
    const savPct = localWins
      ? ((1 - localAr / r.price_ars_landed) * 100).toFixed(1)
      : ((1 - r.price_ars_landed / localAr) * 100).toFixed(1);
    const title = localWins ? "Conviene comprar LOCAL en AR" : "Conviene IMPORTAR desde Japón";
    const deltaTxt = diff >= 0 ? `-${fmtARSCompact(savAbs)} (-${Math.abs(Number(savPct))}%)` : `${fmtARSCompact(savAbs)} (${savPct}%)`;
    const deltaDisplay = localWins ? deltaTxt : `-${fmtARSCompact(savAbs)} (-${Math.abs(Number(savPct))}%)`;
    bannerHtml = `<div class="verdict-banner ${localWins ? "" : "is-import"}">
      <div class="verdict-top">
        <span class="verdict-title">${escapeHtml(title)}</span>
        <span class="verdict-delta">${escapeHtml(deltaDisplay)}</span>
      </div>
      <div class="verdict-sub">Importar ${fmtARSCompact(r.price_ars_landed)} vs. Local ${fmtARSCompact(localAr)}</div>
    </div>`;
  }

  const lc = cachedSettings?.landed_cost || {};
  const fxLbl = { mep: "Dólar MEP", card: "Dólar Tarjeta", official: "Dólar Oficial" }[lc.fx_mode || "mep"] || "MEP";
  const regLbl = { puerta_a_puerta: "Puerta a Puerta", courier_privado: "Courier Privado", custom: "Régimen personalizado" }[lc.customs_regime || "puerta_a_puerta"] || "";
  const spreadTxt = lc.payment_spread_pct ? ` +${lc.payment_spread_pct}%` : "";
  const exemptNote = r.annual_quota_exhausted
    ? "cupo anual agotado · sin franquicia"
    : r.effective_exempt_usd > 0
      ? `franquicia US$${r.effective_exempt_usd}`
      : "sin franquicia";
  const customsFxNote = r.customs_ars_per_usd ? ` · TC aduana $${Math.round(r.customs_ars_per_usd).toLocaleString("es-AR")}` : "";
  const handlingJpRow =
    r.handling_jp_ars > 0
      ? `<div class="sim-row"><span>Handling tienda JP (Mandarake &lt;¥5.000)</span><span>${fmtARS(r.handling_jp_ars)}</span></div>`
      : "";
  const bufferRow =
    r.safety_buffer_ars > 0
      ? `<div class="sim-row"><span>Colchón conservador + redondeo arriba</span><span>${fmtARS(r.safety_buffer_ars)}</span></div>`
      : "";

  document.getElementById("sim-result").innerHTML = `
    ${bannerHtml}
    <div class="cost-bar-wrap">
      <div class="cost-bar" aria-label="Proporción de costos">
        <span class="seg-base" style="width:${pctBase}%"></span>
        <span class="seg-ship" style="width:${pctShip}%"></span>
        <span class="seg-tax" style="width:${pctTax}%"></span>
      </div>
      <div class="cost-legend">
        <span><i class="dot" style="background:var(--accent);"></i>Base ${pctBase}%</span>
        <span><i class="dot" style="background:var(--accent-2);"></i>Envío/Proxy ${pctShip}%</span>
        <span><i class="dot" style="background:var(--orange);"></i>Aduana/Colchón ${pctTax}%</span>
      </div>
    </div>
    <div class="sim-rows">
      <div class="sim-row"><span>Base (${fmtOrig(r.price_original, r.currency)} · TC $${Math.round(r.ars_per_usd).toLocaleString("es-AR")}/USD)</span><strong>${fmtARS(r.price_ars_base)}</strong></div>
      <div class="sim-row"><span>Comisión Proxy + Envío doméstico JP</span><span>${fmtARS(r.proxy_fee_ars + r.jp_domestic_ars)}</span></div>
      ${handlingJpRow}
      <div class="sim-row"><span>Envío Internacional (US$${r.intl_shipping_usd} · ${modeLabel})</span><span>${fmtARS(r.intl_shipping_ars)}</span></div>
      <div class="sim-row"><span>Aduana + gestión (${escapeHtml(exemptNote)}${escapeHtml(customsFxNote)})</span><span>${fmtARS(r.customs_tax_ars + r.customs_handling_ars)}</span></div>
      ${bufferRow}
      <div class="sim-row sim-total"><span>Total Landed Estimado</span><span>${fmtARS(r.price_ars_landed)}</span></div>
    </div>
    <div class="sim-foot">Calculado con: ${escapeHtml(fxLbl + spreadTxt)} · ${escapeHtml(regLbl)}${r.annual_quota_exhausted ? " · Cupo anual agotado" : ""}</div>
  `;
}

// --- Run History ---
function renderRunsViews() {
  const tbody = document.getElementById("runs-tbody");
  const mobWrap = document.getElementById("runs-mobile-cards");
  const countBadge = document.getElementById("runs-count-badge");
  if (countBadge) countBadge.textContent = `${cachedRuns.length} ${cachedRuns.length === 1 ? "corrida" : "corridas"}`;

  if (!cachedRuns.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="muted" style="text-align:center; padding:1.25rem;">Todavía no hay corridas registradas.</td></tr>`;
    if (mobWrap) mobWrap.innerHTML = `<div class="empty-state"><p>Todavía no hay corridas registradas.</p></div>`;
    return;
  }

  const runDurMs = (r) => {
    if (!r.started_at || !r.finished_at) return null;
    const a = Date.parse(r.started_at);
    const b = Date.parse(r.finished_at);
    return Number.isNaN(a) || Number.isNaN(b) || b < a ? null : b - a;
  };
  const runSort = tableSortState.runs;
  const sortedRuns = runSort.key
    ? sortArrayBy(
        cachedRuns,
        runSort.dir,
        (r) => {
          if (runSort.key === "id") return Number(r.id || 0);
          if (runSort.key === "trigger") return runTriggerMeta(r.trigger).label;
          if (runSort.key === "status") return runStatusMeta(r.status).label;
          if (runSort.key === "kits") return Number(r.kits_scanned || 0);
          if (runSort.key === "listings") return Number(r.listings_found || 0);
          if (runSort.key === "alerts") return Number(r.new_alerts || 0);
          if (runSort.key === "ai") return Number(r.ai_calls || 0);
          if (runSort.key === "duration") return runDurMs(r);
          if (runSort.key === "started") {
            const ts = Date.parse(r.started_at || "");
            return Number.isNaN(ts) ? null : ts;
          }
          return null;
        },
        (a, b) => Number(b.id || 0) - Number(a.id || 0)
      )
    : cachedRuns;

  tbody.innerHTML = sortedRuns
    .map((r) => {
      const st = runStatusMeta(r.status);
      const tr = runTriggerMeta(r.trigger);
      const dur = fmtDuration(r.started_at, r.finished_at);
      return `<tr>
        <td class="num">#${r.id}</td>
        <td><span class="badge ${tr.cls}">${escapeHtml(tr.label)}</span></td>
        <td><span class="badge ${st.cls}">${escapeHtml(st.label)}</span></td>
        <td class="r num">${r.kits_scanned} / ${r.stores_queried}</td>
        <td class="r num">${r.listings_found}</td>
        <td class="r num">${r.new_alerts}</td>
        <td class="r num">${r.ai_calls}</td>
        <td class="r num muted">${escapeHtml(dur)}</td>
        <td class="muted">${escapeHtml(fmtLocalTime(r.started_at))}</td>
      </tr>`;
    })
    .join("");

  if (mobWrap) {
    const visibleRuns = showAllRunsMobile ? sortedRuns : sortedRuns.slice(0, 5);
    const cardsHtml = visibleRuns
      .map((r) => {
        const st = runStatusMeta(r.status);
        const tr = runTriggerMeta(r.trigger);
        const isErr = r.status === "failed" || r.status === "interrupted";
        return `<article class="run-card${isErr ? " err" : ""}">
          <div class="run-top">
            <div style="display:flex; align-items:center; gap:6px;">
              <strong class="num">#${r.id}</strong>
              <span class="badge ${tr.cls}">${escapeHtml(tr.label)}</span>
            </div>
            <span class="badge ${st.cls}">${escapeHtml(st.label)}</span>
          </div>
          <div class="run-metrics">
            <div class="run-metric"><span class="run-metric-lbl">Kits/Cons.</span><span class="run-metric-val">${r.kits_scanned}/${r.stores_queried}</span></div>
            <div class="run-metric"><span class="run-metric-lbl">Listados</span><span class="run-metric-val">${r.listings_found}</span></div>
            <div class="run-metric"><span class="run-metric-lbl">Alertas</span><span class="run-metric-val">${r.new_alerts}</span></div>
            <div class="run-metric"><span class="run-metric-lbl">IA</span><span class="run-metric-val">${r.ai_calls}</span></div>
          </div>
          <div class="kit-meta">Inicio: ${escapeHtml(fmtLocalTime(r.started_at))} · Duración: ${escapeHtml(fmtDuration(r.started_at, r.finished_at))}</div>
        </article>`;
      })
      .join("");
    const toggleBtn =
      cachedRuns.length > 5
        ? `<button type="button" class="btn btn-ghost" onclick="toggleAllRunsMobile()">${showAllRunsMobile ? "Mostrar menos" : `Ver todas las corridas (${cachedRuns.length})`}</button>`
        : "";
    mobWrap.innerHTML = cardsHtml + toggleBtn;
  }
}

window.toggleAllRunsMobile = () => {
  showAllRunsMobile = !showAllRunsMobile;
  renderRunsViews();
};

async function loadRuns() {
  cachedRuns = await api("/api/runs");
  renderRunsViews();
  return cachedRuns;
}

// --- Theme Toggle (Dark Hangar / Light RX-78 Ver.Ka) ---
function applyTheme(theme) {
  const next = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try {
    localStorage.setItem("pricehunter_theme", next);
  } catch (_) {}
  const btn = document.getElementById("btn-theme-toggle");
  if (btn) {
    btn.innerHTML = `<i data-lucide="${next === "dark" ? "sun" : "moon"}" class="ic" aria-hidden="true"></i>`;
    btn.title = next === "dark" ? "Cambiar a modo Claro (RX-78 Ver.Ka)" : "Cambiar a modo Oscuro (Hangar HUD)";
    refreshIcons();
  }
  if (historyChart) {
    const cs = getComputedStyle(document.documentElement);
    const txt = cs.getPropertyValue("--text").trim() || "#e6edf7";
    const mut = cs.getPropertyValue("--muted").trim() || "#93a4be";
    const grd = cs.getPropertyValue("--border-subtle").trim() || "#263450";
    historyChart.options.plugins.legend.labels.color = txt;
    historyChart.options.scales.x.ticks.color = mut;
    historyChart.options.scales.x.grid.color = grd;
    historyChart.options.scales.y.ticks.color = mut;
    historyChart.options.scales.y.grid.color = grd;
    historyChart.update();
  }
}

// --- Bootstrap ---
document.addEventListener("DOMContentLoaded", async () => {
  applyTheme(document.documentElement.dataset.theme || "dark");
  const themeBtn = document.getElementById("btn-theme-toggle");
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const cur = document.documentElement.dataset.theme === "light" ? "light" : "dark";
      applyTheme(cur === "light" ? "dark" : "light");
    });
  }
  refreshIcons();
  initTabs();
  initSortableTables();
  cachedAdapters = await api("/api/adapters");
  document.getElementById("store-adapter-select").innerHTML = cachedAdapters
    .map((a) => `<option value="${escapeHtml(a.id)}">${escapeHtml(a.label)}</option>`)
    .join("");
  renderChannelFields("discord");

  // Dirty-state listeners on settings forms
  ["landed-settings-form", "ai-settings-form", "schedule-form", "rules-form"].forEach((id) => {
    const f = document.getElementById(id);
    if (!f) return;
    f.addEventListener("input", () => setFormDirty(id, true));
    f.addEventListener("change", () => setFormDirty(id, true));
  });

  const customsSel = document.querySelector('#landed-settings-form select[name="customs_regime"]');
  if (customsSel) {
    customsSel.addEventListener("change", (e) => {
      const det = document.getElementById("custom-customs-details");
      if (det && e.target.value === "custom") det.open = true;
    });
  }

  document.getElementById("channel-type-select").addEventListener("change", (e) => renderChannelFields(e.target.value));
  document.getElementById("filter-official-only").addEventListener("change", loadOverview);
  document.getElementById("table-search").addEventListener("input", renderRadarRows);
  document.getElementById("btn-reset-filters").addEventListener("click", () => {
    radarActiveChip = "all";
    document.getElementById("table-search").value = "";
    renderRadarChips(radarComparisons);
    renderRadarRows();
  });

  document.getElementById("watchlist-search").addEventListener("input", renderWatchlistViews);
  document.getElementById("btn-reset-watchlist").addEventListener("click", () => {
    watchlistActiveChip = "all";
    document.getElementById("watchlist-search").value = "";
    renderWatchlistChips(cachedKits);
    renderWatchlistViews();
  });

  document.getElementById("stores-search").addEventListener("input", renderStoresLists);

  const mktChips = document.getElementById("market-chips");
  if (mktChips) {
    mktChips.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        marketActiveChip = chip.dataset.filter;
        mktChips.querySelectorAll(".chip").forEach((c) => {
          const on = c.dataset.filter === marketActiveChip;
          c.classList.toggle("active", on);
          c.setAttribute("aria-pressed", on ? "true" : "false");
        });
        loadMarket();
      });
    });
  }
  const mktSearch = document.getElementById("market-search");
  if (mktSearch) {
    let mktTimer = null;
    mktSearch.addEventListener("input", () => {
      clearTimeout(mktTimer);
      mktTimer = setTimeout(loadMarket, 220);
    });
  }
  const mktStock = document.getElementById("market-only-stock");
  if (mktStock) mktStock.addEventListener("change", loadMarket);
  const mktBackfill = document.getElementById("btn-market-backfill");
  if (mktBackfill) {
    mktBackfill.addEventListener("click", async () => {
      mktBackfill.disabled = true;
      try {
        const res = await api("/api/market/backfill", { method: "POST" });
        toast(`Sincronizado desde caché: ${res.upserted} ofertas (${res.snapshots} registros nuevos)`);
        await loadMarket();
      } finally {
        mktBackfill.disabled = false;
      }
    });
  }

  const historyModal = document.getElementById("modal-history");
  document.getElementById("btn-close-detail").addEventListener("click", () => historyModal.close());
  historyModal.addEventListener("click", (e) => {
    if (e.target === historyModal) historyModal.close();
  });

  document.getElementById("btn-refresh-fx").addEventListener("click", async () => {
    const btn = document.getElementById("btn-refresh-fx");
    btn.disabled = true;
    try {
      await api("/api/fx/refresh", { method: "POST" });
      toast("Cotizaciones FX actualizadas y precios Landed recalculados");
      await loadOverview();
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("btn-scan-now").addEventListener("click", async () => {
    const res = await api("/api/scan", { method: "POST" });
    toast(res.status === "started" ? "Escaneo iniciado en segundo plano..." : "Ya hay un escaneo corriendo.");
    window.__wasScanning = true;
    setTimeout(() => loadOverview(), 700);
    setTimeout(() => loadOverview(), 2500);
  });

  document.getElementById("btn-clear-alerts").addEventListener("click", async () => {
    await api("/api/alerts", { method: "DELETE" });
    toast("Alertas limpiadas");
    loadOverview();
  });

  async function runDiscover(q, punctualFallback = false) {
    const btn = document.getElementById("btn-discover");
    const out = document.getElementById("discover-results");
    btn.disabled = true;
    btn.textContent = punctualFallback ? "Buscando en vivo..." : "Buscando...";
    out.classList.remove("hidden");
    out.innerHTML = `<p class="muted">${punctualFallback ? "Consultando en vivo solo las tiendas con caché parcial que no tenían coincidencia para" : "Consultando MSRP oficial Bandai y cruzando caché global de todas las tiendas activas para"} <strong>${escapeHtml(q)}</strong>...</p>`;
    try {
      const data = await api("/api/discover", {
        method: "POST",
        body: JSON.stringify({ query: q, punctual_fallback: punctualFallback }),
      });
      window.__lastDiscover = data;
      const msrpHtml = data.official_msrp
        ? `<span class="badge badge-shop">MSRP Oficial: ${fmtJPY(data.official_msrp.msrp_jpy)}</span>`
        : `<span class="badge badge-muted">MSRP oficial no encontrado</span>`;
      const cacheBadge = `<span class="badge badge-local">Caché: ${data.cache_stores_used ?? 0} tiendas · Puntuales: ${data.punctual_queries_made ?? 0}</span>`;
      const qp = data.query_plan;
      const planHtml = qp
        ? `<div style="margin-top:0.45rem;"><strong>${escapeHtml(qp.official_name || data.query)}</strong> ${qp.mold_year ? `<span class="badge badge-muted">${qp.mold_year}</span>` : ""} ${qp.selection_reason ? `<span class="muted">— ${escapeHtml(qp.selection_reason)}</span>` : ""}</div>
           <div class="muted" style="margin-top:0.25rem;">Caja estimada: <strong>${escapeHtml(boxTierLabel(qp.box_tier))}</strong> (${escapeHtml(qp.grade)} ${escapeHtml(qp.scale)}) · Búsquedas (${escapeHtml(data.query_plan_source)}): JP ${escapeHtml(qp.query_jp)} · EN ${escapeHtml(qp.query_en)} · AR ${escapeHtml(qp.query_ar)} · IA: ${data.ai_calls} llam. (${data.ai_tokens} tok)</div>`
        : "";
      const rowsHtml = data.results.length
        ? `<div class="table-wrap" style="margin-top:0.75rem;"><table class="data-table"><thead><tr><th>Tienda</th><th>Publicación</th><th class="r">Origen</th><th class="r">Base (ARS)</th><th class="r">Landed (ARS)</th><th>vs MSRP</th><th class="r">Link</th></tr></thead><tbody>` +
          data.results
            .map(
              (r) => `<tr>
                <td><strong>${escapeHtml(shortStoreName(r.store_name))}</strong> <span class="badge badge-muted">${escapeHtml(r.region)}</span></td>
                <td>${escapeHtml(r.title)}<div class="muted">${escapeHtml(r.seller_name)}</div></td>
                <td class="r num">${fmtOrig(r.price_original, r.currency)}</td>
                <td class="r num">${fmtARSCompact(r.price_ars_base)}</td>
                <td class="r num"><strong>${fmtARSCompact(r.price_ars_landed)}</strong></td>
                <td>${r.vs_msrp_pct != null ? (r.vs_msrp_pct <= 0 ? `<span class="badge badge-import">${r.vs_msrp_pct}%</span>` : `<span class="badge badge-warn">+${r.vs_msrp_pct}%</span>`) : "—"}</td>
                <td class="r"><a class="link" href="${escapeHtml(r.url)}" target="_blank" rel="noopener">Ver ↗</a>${r.proxy_url && r.proxy_url !== r.url ? ` · <a class="link" href="${escapeHtml(r.proxy_url)}" target="_blank" rel="noopener">Proxy ↗</a>` : ""}</td>
              </tr>`
            )
            .join("") +
          `</tbody></table></div>`
        : `<p class="muted" style="margin-top:0.75rem;">No se encontraron coincidencias válidas en stock en la caché global para "${escapeHtml(q)}"${data.can_punctual_disambiguate ? ". Si querés consultar en vivo las tiendas grandes con caché parcial, tocá <strong>Buscar en vivo</strong>." : "."}</p>`;
      const missingNames = Array.isArray(data.missing_store_names) ? data.missing_store_names.map(shortStoreName) : [];
      const missingListTxt = missingNames.length ? missingNames.join(", ") : `${data.missing_stores_count} tiendas parciales`;
      const disambBtn = data.can_punctual_disambiguate
        ? `<button type="button" class="btn btn-sm" onclick="runDiscoverPunctual()" title="Consultar en vivo solo en tiendas con barrido parcial: ${escapeHtml(missingListTxt)}">Buscar en vivo (${data.missing_stores_count} parciales)</button>`
        : "";
      const partialNote =
        data.can_punctual_disambiguate && missingNames.length
          ? `<div class="kit-meta" style="margin-top:0.35rem;">Tiendas con caché parcial sin coincidencia: <strong>${escapeHtml(missingListTxt)}</strong> (las demás ya tienen catálogo completo en caché).</div>`
          : "";
      const errs = Array.isArray(data.errors) ? data.errors.filter(Boolean) : [];
      const errNote = errs.length
        ? `<div class="kit-meta" style="margin-top:0.35rem; color:var(--orange-text);">Avisos de tiendas: ${escapeHtml(errs.slice(0, 3).join(" · "))}</div>`
        : "";
      out.innerHTML = `<div class="panel-head"><div>${msrpHtml} ${cacheBadge} <span class="muted">(${data.results.length} resultados válidos · ${escapeHtml(data.ai_status)})</span>${planHtml}${partialNote}${errNote}</div><div class="row-actions">${disambBtn}<button type="button" class="btn btn-sm btn-primary" onclick="addLastDiscoverToWatchlist()">+ Sumar a Watchlist</button><button type="button" class="btn btn-sm btn-ghost" onclick="document.getElementById('discover-results').classList.add('hidden')" aria-label="Cerrar resultados">✕</button></div></div>${rowsHtml}`;
    } catch (err) {
      out.innerHTML = `<p style="color:var(--red-text);">Error buscando: ${escapeHtml(err.message)}</p>`;
    } finally {
      btn.disabled = false;
      btn.textContent = "Buscar precios";
    }
  }

  window.runDiscoverPunctual = () => {
    const q = document.getElementById("discover-query").value.trim() || window.__lastDiscover?.query || "";
    if (q) runDiscover(q, true);
  };

  document.getElementById("discover-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = document.getElementById("discover-query").value.trim();
    if (!q) return;
    await runDiscover(q, false);
  });

  window.addLastDiscoverToWatchlist = async () => {
    const d = window.__lastDiscover;
    if (!d || !d.query_plan) return;
    const p = d.query_plan;
    const officialName = (p.official_name || p.query_en || d.query).trim();
    const initialListings = Array.isArray(d.results) ? d.results : [];
    const res = await api("/api/kits", {
      method: "POST",
      body: JSON.stringify({
        name: officialName,
        grade: p.grade,
        scale: p.scale,
        mold_year: p.mold_year || (d.official_msrp ? d.official_msrp.mold_year : null),
        msrp_jpy: d.official_msrp ? d.official_msrp.msrp_jpy : 0,
        box_tier: p.box_tier,
        queries_jp: [p.query_jp],
        queries_en: [p.query_en],
        queries_ar: [p.query_ar],
        required_keywords: p.required_keywords,
        excluded_keywords: p.excluded_keywords,
        jan_code: p.jan_code || "",
        initial_listings: initialListings,
        enabled: true,
      }),
    });
    const seeded = Number(res?.seeded_listings || 0);
    if (seeded > 0) {
      toast(`"${officialName}" sumado con ${seeded} ${seeded === 1 ? "precio guardado" : "precios guardados"} al instante.`);
    } else if (res && res.id) {
      toast(`"${officialName}" sumado a tu Watchlist. Escaneando precios...`);
      await api(`/api/scan?kit_id=${res.id}`, { method: "POST" });
    }
    await loadOverview();
  };

  document.getElementById("btn-ai-optimize-kit").addEventListener("click", async () => {
    const f = document.getElementById("form-kit");
    const kitName = f.elements.namedItem("name").value.trim();
    if (!kitName) {
      toast("Primero escribí el nombre del kit");
      return;
    }
    toast("Armando nombre oficial, búsquedas por plataforma y MSRP Bandai...");
    const res = await api("/api/ai/optimize-query", { method: "POST", body: JSON.stringify({ query: kitName }) });
    const p = res.plan;
    if (p.official_name) f.elements.namedItem("name").value = p.official_name;
    if (p.mold_year) f.elements.namedItem("mold_year").value = p.mold_year;
    f.elements.namedItem("grade").value = p.grade;
    f.elements.namedItem("scale").value = p.scale;
    f.elements.namedItem("box_tier").value = p.box_tier;
    f.elements.namedItem("queries_jp").value = p.query_jp;
    f.elements.namedItem("queries_en").value = p.query_en;
    f.elements.namedItem("queries_ar").value = p.query_ar;
    f.elements.namedItem("required_keywords").value = (p.required_keywords || []).join(", ");
    f.elements.namedItem("excluded_keywords").value = (p.excluded_keywords || []).join(", ");
    const janField = f.elements.namedItem("jan_code");
    const foundJan = p.jan_code || res.official_msrp?.jan_code || "";
    if (janField && !janField.value.trim() && foundJan) {
      janField.value = foundJan;
    }
    const msrpInput = document.getElementById("kit-msrp-input");
    const curMsrp = Number(msrpInput?.value || 0);
    if (msrpInput && curMsrp <= 0 && res.official_msrp && res.official_msrp.msrp_jpy) {
      msrpInput.value = res.official_msrp.msrp_jpy;
    }
    toast(`Listo (${res.source}${res.tokens_used ? " · " + res.tokens_used + " tok" : " · 0 tok"})`);
  });

  // Autocompletado instantáneo sobre el catálogo maestro Bandai (gunpla_catalog)
  const kitNameInput = document.getElementById("kit-name-input");
  const catAcBox = document.getElementById("kit-catalog-suggestions");
  if (kitNameInput && catAcBox) {
    let acTimer = null;
    let acItems = [];
    const hideAc = () => {
      catAcBox.classList.add("hidden");
      catAcBox.innerHTML = "";
    };
    const applyCatalogChoice = async (item) => {
      const f = document.getElementById("form-kit");
      hideAc();
      f.elements.namedItem("name").value = item.name_en;
      if (["HG", "RG", "MG", "PG", "FM", "SD", "30MM", "OTHER"].includes(item.grade)) {
        f.elements.namedItem("grade").value = item.grade;
      }
      if (item.scale && item.scale !== "N/A") f.elements.namedItem("scale").value = item.scale;
      if (item.mold_year) f.elements.namedItem("mold_year").value = item.mold_year;
      if (item.box_tier) f.elements.namedItem("box_tier").value = item.box_tier;
      if (item.name_jp) f.elements.namedItem("queries_jp").value = item.name_jp;
      f.elements.namedItem("queries_en").value = item.name_en;
      if (item.query_ar) f.elements.namedItem("queries_ar").value = item.query_ar;
      const janField = f.elements.namedItem("jan_code");
      if (janField && item.jan_code) janField.value = item.jan_code;
      const msrpInput = document.getElementById("kit-msrp-input");
      if (msrpInput && item.msrp_jpy > 0) msrpInput.value = item.msrp_jpy;

      // Completar MSRP y JAN desde HLJ/Bandai en segundo plano si aún faltan
      if ((!item.msrp_jpy || !item.jan_code) && item.name_en) {
        try {
          const r = await api("/api/msrp/lookup", { method: "POST", body: JSON.stringify({ query: item.name_en }) });
          if (r && r.found) {
            if (msrpInput && Number(msrpInput.value || 0) <= 0 && r.msrp_jpy) msrpInput.value = r.msrp_jpy;
            if (janField && !janField.value.trim() && r.jan_code) janField.value = r.jan_code;
          }
        } catch (_) {}
      }
    };

    kitNameInput.addEventListener("input", () => {
      clearTimeout(acTimer);
      const q = kitNameInput.value.trim();
      if (q.length < 3) {
        hideAc();
        return;
      }
      acTimer = setTimeout(async () => {
        try {
          const res = await api(`/api/catalog/search?q=${encodeURIComponent(q)}&limit=8`);
          acItems = res.items || [];
          if (!acItems.length) {
            hideAc();
            return;
          }
          catAcBox.innerHTML = acItems
            .map(
              (it, idx) => `<button type="button" class="catalog-ac-item" data-ac-idx="${idx}" role="option">
                <span class="catalog-ac-main">
                  <span class="catalog-ac-title">${escapeHtml(it.name_en)}</span>
                  <span class="catalog-ac-sub">${escapeHtml(it.name_jp || "")}${it.part_no ? ` · #${escapeHtml(it.part_no)}` : ""}${it.jan_code ? ` · JAN ${escapeHtml(it.jan_code)}` : ""}</span>
                </span>
                <span class="badge badge-muted">${escapeHtml(it.grade)}${it.mold_year ? " · " + it.mold_year : ""}</span>
              </button>`
            )
            .join("");
          catAcBox.classList.remove("hidden");
          catAcBox.querySelectorAll(".catalog-ac-item").forEach((btn) => {
            btn.addEventListener("click", () => {
              const item = acItems[Number(btn.dataset.acIdx)];
              if (item) applyCatalogChoice(item);
            });
          });
        } catch (_) {
          hideAc();
        }
      }, 180);
    });
    document.getElementById("modal-kit")?.addEventListener("close", hideAc);
  }

  document.getElementById("btn-lookup-msrp").addEventListener("click", async () => {
    const f = document.getElementById("form-kit");
    const bandaiUrl = document.getElementById("kit-bandai-url").value.trim();
    const kitName = f.elements.namedItem("name").value.trim();
    const query = bandaiUrl || kitName;
    if (!query) {
      toast("Ingresá el nombre del kit o la URL de bandai-hobby.net");
      return;
    }
    toast("Consultando MSRP oficial Bandai...");
    const res = await api("/api/msrp/lookup", { method: "POST", body: JSON.stringify({ query }) });
    if (res.found) {
      document.getElementById("kit-msrp-input").value = res.msrp_jpy;
      if (res.mold_year && !f.elements.namedItem("mold_year").value) {
        f.elements.namedItem("mold_year").value = res.mold_year;
      }
      const janField = f.elements.namedItem("jan_code");
      if (janField && !janField.value.trim() && res.jan_code) {
        janField.value = res.jan_code;
      }
      toast(`MSRP oficial encontrado: ${fmtJPY(res.msrp_jpy)}${res.jan_code ? " · JAN " + res.jan_code : ""} (${res.source})`);
    } else {
      toast("No se encontró MSRP automático; podés cargarlo manual o pegar el link de bandai-hobby.net");
    }
  });

  document.getElementById("btn-open-kit-modal").addEventListener("click", () => {
    const f = document.getElementById("form-kit");
    f.reset();
    f.elements.namedItem("id").value = "";
    document.getElementById("modal-kit-title").textContent = "Agregar Model Kit";
    document.getElementById("btn-save-kit").textContent = "Guardar Kit";
    document.getElementById("modal-kit").showModal();
  });
  document.getElementById("btn-open-store-modal").addEventListener("click", () => {
    document.getElementById("form-store").reset();
    const resBox = document.getElementById("store-probe-result");
    if (resBox) {
      resBox.className = "hidden";
      resBox.innerHTML = "";
    }
    document.getElementById("modal-store").showModal();
  });

  document.getElementById("btn-probe-store").addEventListener("click", async () => {
    const f = document.getElementById("form-store");
    const urlInput = document.getElementById("store-base-url-input");
    const btn = document.getElementById("btn-probe-store");
    const resBox = document.getElementById("store-probe-result");
    const rawUrl = String(urlInput.value || "").trim();
    if (!rawUrl) {
      toast("Primero pegá la URL de la tienda (ej: https://hadouken.com.ar)");
      urlInput.focus();
      return;
    }
    btn.disabled = true;
    btn.textContent = "Analizando...";
    resBox.className = "alert-types-box";
    resBox.innerHTML = `<div class="kit-meta">Conectando con <strong>${escapeHtml(rawUrl)}</strong>, detectando plataforma y probando búsqueda en vivo...</div>`;
    try {
      const r = await api("/api/stores/probe", { method: "POST", body: JSON.stringify({ url: rawUrl }) });
      if (r.base_url) f.elements.namedItem("base_url").value = r.base_url;
      if (r.name) f.elements.namedItem("name").value = r.name;
      if (r.slug) f.elements.namedItem("slug").value = r.slug;
      if (r.region) f.elements.namedItem("region").value = r.region;
      if (r.currency) f.elements.namedItem("currency").value = r.currency;
      if (r.adapter) f.elements.namedItem("adapter").value = r.adapter;
      if (r.search_url_template) f.elements.namedItem("search_url_template").value = r.search_url_template;

      if (r.compatible) {
        const sampleHtml = (r.sample || []).length
          ? `<div style="margin-top:0.35rem; display:flex; flex-direction:column; gap:3px;">` +
            r.sample
              .map(
                (it) =>
                  `<div class="kit-meta" style="display:flex; justify-content:space-between; gap:8px;">
                    <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">• ${escapeHtml(it.title)}</span>
                    <strong class="num" style="color:var(--text); flex-shrink:0;">${fmtOrig(it.price_original, it.currency)}</strong>
                  </div>`
              )
              .join("") +
            `</div>`
          : "";
        resBox.innerHTML = `
          <div style="display:flex; align-items:center; justify-content:space-between; gap:6px; flex-wrap:wrap;">
            <span class="badge badge-import">✅ Compatible · ${escapeHtml(r.platform || r.adapter)}</span>
            <span class="kit-meta">${r.count} resultados para "${escapeHtml(r.test_query || "gundam")}"</span>
          </div>
          <div class="kit-meta" style="color:var(--text);">${escapeHtml(r.message || "Configuración completada automáticamente.")}</div>
          ${sampleHtml}`;
      } else {
        resBox.innerHTML = `
          <div><span class="badge badge-err">❌ No compatible automáticamente</span></div>
          <div class="kit-meta" style="color:var(--red-text);">${escapeHtml(r.error || "No se pudo validar el buscador de esta web.")}</div>`;
      }
    } catch (err) {
      resBox.innerHTML = `<div class="kit-meta" style="color:var(--red-text);">Error validando URL: ${escapeHtml(err.message)}</div>`;
    } finally {
      btn.disabled = false;
      btn.textContent = "🔍 Detectar y probar";
    }
  });
  const setAlertTypePreset = (keys) => {
    const allowed = new Set(keys);
    document.querySelectorAll('#form-channel input[name="alert_types"]').forEach((cb) => {
      cb.checked = allowed.has(cb.value);
    });
  };

  document.getElementById("btn-open-channel-modal").addEventListener("click", () => {
    const f = document.getElementById("form-channel");
    f.reset();
    f.elements.namedItem("id").value = "";
    const typeSel = document.getElementById("channel-type-select");
    typeSel.disabled = false;
    typeSel.value = "discord";
    setAlertTypePreset(AR_DEFAULT_ALERT_TYPES);
    document.getElementById("modal-channel-title").textContent = "Nuevo Canal de Alertas";
    document.getElementById("btn-save-channel").textContent = "Crear Canal";
    renderChannelFields("discord", {}, false);
    document.getElementById("modal-channel").showModal();
  });

  document.getElementById("btn-preset-ar-min").addEventListener("click", () => setAlertTypePreset(["local_all_time_low"]));
  document.getElementById("btn-preset-ar").addEventListener("click", () => setAlertTypePreset(AR_DEFAULT_ALERT_TYPES));
  document.getElementById("btn-preset-ar-jp").addEventListener("click", () =>
    setAlertTypePreset([...AR_DEFAULT_ALERT_TYPES, "all_time_low", "msrp_drop"])
  );
  document.getElementById("btn-preset-all").addEventListener("click", () => setAlertTypePreset(ALL_ALERT_TYPE_KEYS));

  document.getElementById("form-kit").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const splitCsv = (v) => String(v || "").split(",").map((x) => x.trim()).filter(Boolean);
    const existingId = String(fd.get("id") || "").trim();
    const prevKit = existingId ? cachedKits.find((x) => String(x.id) === existingId) : null;
    const body = {
      name: fd.get("name"),
      grade: fd.get("grade"),
      scale: fd.get("scale"),
      mold_year: fd.get("mold_year") ? Number(fd.get("mold_year")) : null,
      msrp_jpy: Number(fd.get("msrp_jpy") || 3000),
      box_tier: fd.get("box_tier"),
      queries_jp: splitCsv(fd.get("queries_jp")),
      queries_en: splitCsv(fd.get("queries_en")),
      queries_ar: splitCsv(fd.get("queries_ar")),
      required_keywords: splitCsv(fd.get("required_keywords")),
      excluded_keywords: splitCsv(fd.get("excluded_keywords")),
      jan_code: String(fd.get("jan_code") || "").replace(/[^0-9]/g, "").slice(0, 13),
      target_ars_local: fd.get("target_ars_local") ? Number(fd.get("target_ars_local")) : null,
      notes: fd.get("notes") || "",
      enabled: prevKit ? Boolean(prevKit.enabled) : true,
    };
    if (existingId) {
      await api(`/api/kits/${existingId}`, { method: "PUT", body: JSON.stringify(body) });
      toast("Kit actualizado");
    } else {
      await api("/api/kits", { method: "POST", body: JSON.stringify(body) });
      toast("Kit agregado a la watchlist");
    }
    document.getElementById("modal-kit").close();
    loadKits();
  });

  document.getElementById("form-store").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const catUrl = String(fd.get("catalog_url") || "").trim();
    const body = {
      name: fd.get("name"),
      slug: fd.get("slug"),
      region: fd.get("region"),
      currency: fd.get("currency"),
      adapter: fd.get("adapter"),
      base_url: fd.get("base_url"),
      search_url_template: fd.get("search_url_template") || "",
      supports_free_shipping: fd.get("supports_free_shipping") === "on",
      config_json: catUrl ? { catalog_url: catUrl, catalog_max_pages: 8, catalog_cache_hours: 4 } : {},
      enabled: true,
    };
    await api("/api/stores", { method: "POST", body: JSON.stringify(body) });
    document.getElementById("modal-store").close();
    toast("Tienda agregada");
    loadStores();
  });

  async function saveStoreCatalogModal(formEl) {
    const fd = new FormData(formEl);
    const storeId = Number(fd.get("store_id"));
    const catalogUrl = String(fd.get("catalog_url") || "").trim();
    const globalSweep = fd.get("global_sweep") === "on";
    const sweepQueries = String(fd.get("sweep_queries") || "")
      .split(",")
      .map((x) => x.trim())
      .filter(Boolean);
    const cfg = {
      global_sweep: globalSweep,
      sweep_queries: sweepQueries,
      catalog_url: catalogUrl,
      catalog_max_pages: Math.max(1, Math.min(25, Number(fd.get("catalog_max_pages") || 6))),
      catalog_cache_hours: Math.max(1, Math.min(168, Number(fd.get("catalog_cache_hours") || 6))),
    };
    await api(`/api/stores/${storeId}`, {
      method: "PATCH",
      body: JSON.stringify({ config_json: cfg }),
    });
    return { storeId, catalogUrl, globalSweep };
  }

  document.getElementById("form-store-catalog").addEventListener("submit", async (e) => {
    e.preventDefault();
    const { catalogUrl, globalSweep } = await saveStoreCatalogModal(e.target);
    document.getElementById("modal-store-catalog").close();
    toast(catalogUrl ? "Catálogo completo guardado" : globalSweep ? "Barrido global + caché guardado" : "Modo consulta por kit activado");
    loadStores();
  });

  document.getElementById("btn-store-catalog-refresh").addEventListener("click", async () => {
    const form = document.getElementById("form-store-catalog");
    const btn = document.getElementById("btn-store-catalog-refresh");
    btn.disabled = true;
    btn.textContent = "Refrescando caché...";
    try {
      const { storeId, catalogUrl, globalSweep } = await saveStoreCatalogModal(form);
      if (!catalogUrl && !globalSweep) {
        toast("Activá el Barrido Global o pegá una URL de catálogo antes de refrescar.");
        return;
      }
      const r = await api(`/api/stores/${storeId}/catalog/refresh`, { method: "POST" });
      if (r.ok) {
        await api(`/api/scan?store_id=${storeId}`, { method: "POST" });
        toast(`Caché cargada: ${r.items_count} productos (${r.in_stock_count} stock, ${r.pages} req.). Cruzando Watchlist...`);
        document.getElementById("modal-store-catalog").close();
        loadStores();
        setTimeout(loadOverview, 2500);
      } else {
        toast(`Error cargando caché: ${r.error}`);
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "Refrescar caché y cruzar ahora";
    }
  });

  ["ml-provider-select", "ml-sweep-mode", "ml-sweep-queries", "ml-sweep-pages", "ml-sweep-interval"].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", updateMlModalEstimate);
    el.addEventListener("change", updateMlModalEstimate);
  });

  document.getElementById("btn-ml-preset-gunpla").addEventListener("click", () => {
    const f = document.getElementById("form-ml-api");
    f.elements.namedItem("provider").value = "serpapi";
    f.elements.namedItem("sweep_mode").checked = true;
    f.elements.namedItem("sweep_queries").value = "gundam";
    f.elements.namedItem("sweep_pages").value = "3";
    f.elements.namedItem("serpapi_sort").value = "price_asc";
    f.elements.namedItem("serpapi_filters").value =
      "category:MLA1132,ITEM_CONDITION:2230284,SHIPPING_ORIGIN:10215068,PriceRange:40000ARS-0ARS";
    f.elements.namedItem("sweep_interval_hours").value = "12";
    updateMlModalEstimate();
    toast("Preset Gunpla AR ≥ $40k aplicado (3 páginas = hasta 144 resultados por 3 créditos)");
  });

  document.getElementById("btn-ml-parse-url").addEventListener("click", async () => {
    const f = document.getElementById("form-ml-api");
    const rawUrl = String(document.getElementById("ml-filter-url-input").value || "").trim();
    if (!rawUrl) {
      toast("Pegá primero una URL de listado.mercadolibre.com.ar");
      return;
    }
    const parsed = await api("/api/stores/ml-parse-url", { method: "POST", body: JSON.stringify({ url: rawUrl }) });
    if (parsed.query) f.elements.namedItem("sweep_queries").value = parsed.query;
    if (parsed.serpapi_sort) f.elements.namedItem("serpapi_sort").value = parsed.serpapi_sort;
    if (parsed.serpapi_filters) f.elements.namedItem("serpapi_filters").value = parsed.serpapi_filters;
    updateMlModalEstimate();
    toast("Filtros y orden importados desde la URL de Mercado Libre");
  });

  async function saveMlModalConfig(formEl) {
    const fd = new FormData(formEl);
    const storeId = Number(fd.get("store_id"));
    const provider = String(fd.get("provider") || "serpapi");
    const queries = String(fd.get("sweep_queries") || "")
      .split(",")
      .map((x) => x.trim())
      .filter(Boolean);
    const cfg = {
      provider,
      sweep_mode: fd.get("sweep_mode") === "on",
      sweep_queries: queries.length ? queries : ["bandai gunpla", "gundam model kit", "bandai rg hg"],
      sweep_pages: Math.max(1, Math.min(5, Number(fd.get("sweep_pages") || 1))),
      sweep_interval_hours: Math.max(1, Number(fd.get("sweep_interval_hours") || 12)),
      serpapi_sort: String(fd.get("serpapi_sort") || ""),
      serpapi_filters: String(fd.get("serpapi_filters") || "").trim(),
    };
    const serpKey = String(fd.get("serpapi_key") || "").trim();
    const apifyTok = String(fd.get("apify_token") || "").trim();
    if (serpKey) cfg.serpapi_key = serpKey;
    if (apifyTok) {
      cfg.apify_token = apifyTok;
      cfg.apify_actor = "karamelo~mercadolibre-scraper-espanol-castellano";
    }
    const enableStore = provider !== "none";
    await api(`/api/stores/${storeId}`, {
      method: "PATCH",
      body: JSON.stringify({ config_json: cfg, enabled: enableStore }),
    });
    return { storeId, provider, enableStore };
  }

  document.getElementById("form-ml-api").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await saveMlModalConfig(e.target);
    document.getElementById("modal-ml-api").close();
    toast(
      res.enableStore
        ? `Mercado Libre AR configurado (${res.provider}) con Barrido General.`
        : "Mercado Libre AR desactivado."
    );
    loadStores();
  });

  document.getElementById("btn-ml-run-sweep").addEventListener("click", async () => {
    const form = document.getElementById("form-ml-api");
    const btn = document.getElementById("btn-ml-run-sweep");
    btn.disabled = true;
    btn.textContent = "Barriendo ML...";
    try {
      const { storeId, enableStore } = await saveMlModalConfig(form);
      if (!enableStore) {
        toast("Elegí SerpApi o Apify antes de correr el barrido.");
        return;
      }
      const r = await api(`/api/stores/${storeId}/test?sweep=true`, { method: "POST" });
      if (r.ok) {
        await api(`/api/scan?store_id=${storeId}`, { method: "POST" });
        toast(`Barrido completado (${r.count} listados). Cruzando contra tu Watchlist...`);
        document.getElementById("modal-ml-api").close();
        loadStores();
        setTimeout(loadOverview, 2500);
      } else {
        toast(`Error en barrido ML: ${r.error}`);
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "Ejecutar barrido ahora";
    }
  });

  document.getElementById("form-channel").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    const fd = new FormData(form);
    const existingId = String(fd.get("id") || "").trim();
    const cfg = {};
    for (const [k, v] of fd.entries()) {
      if (k.startsWith("cfg_")) {
        const val = String(v || "").trim();
        if (val || !existingId) cfg[k.slice(4)] = val;
      }
    }
    cfg.alert_types = Array.from(form.querySelectorAll('input[name="alert_types"]:checked')).map((cb) => cb.value);

    if (existingId) {
      await api(`/api/channels/${existingId}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: fd.get("name"),
          min_severity: fd.get("min_severity"),
          config_json: cfg,
        }),
      });
      toast("Filtros y configuración del canal actualizados");
    } else {
      await api("/api/channels", {
        method: "POST",
        body: JSON.stringify({
          name: fd.get("name"),
          channel_type: document.getElementById("channel-type-select").value,
          min_severity: fd.get("min_severity"),
          config_json: cfg,
          enabled: true,
        }),
      });
      toast("Canal de alertas creado");
    }
    document.getElementById("modal-channel").close();
    loadSettingsTab();
  });

  document.getElementById("sim-form").addEventListener("submit", runSimulation);
  document.getElementById("sim-kit-select").addEventListener("change", (e) => {
    const id = Number(e.target.value);
    if (!id || !window.__simComparisons) return;
    const item = window.__simComparisons.find((c) => c.kit.id === id);
    if (!item) return;
    document.getElementById("sim-box").value = item.kit.box_tier || "medium";
    if (item.best_jp) {
      document.getElementById("sim-price").value = item.best_jp.price_original;
      document.getElementById("sim-currency").value = item.best_jp.currency === "USD" ? "USD" : "JPY";
      const storeSel = document.getElementById("sim-store-select");
      const matchOpt = Array.from(storeSel.options).find((o) => o.dataset.slug === item.best_jp.store_slug);
      if (matchOpt) storeSel.value = matchOpt.value;
    } else if (item.kit.msrp_jpy) {
      document.getElementById("sim-price").value = item.kit.msrp_jpy;
      document.getElementById("sim-currency").value = "JPY";
    }
    document.getElementById("sim-local").value = item.best_ar ? Math.round(item.best_ar.price_ars_base) : "";
    document.getElementById("sim-custom-ship").value = "";
    runSimulation();
  });

  const consPresetBtn = document.getElementById("btn-landed-preset-cons");
  if (consPresetBtn) {
    consPresetBtn.addEventListener("click", () => {
      const f = document.getElementById("landed-settings-form");
      if (!f) return;
      f.elements.namedItem("fx_mode").value = "mep";
      f.elements.namedItem("payment_spread_pct").value = "4";
      f.elements.namedItem("shipping_mode").value = "consolidated";
      if (f.elements.namedItem("consolidated_kits_per_parcel")) f.elements.namedItem("consolidated_kits_per_parcel").value = "2";
      f.elements.namedItem("ship_cons_small").value = "16";
      f.elements.namedItem("ship_cons_medium").value = "22";
      f.elements.namedItem("ship_cons_large").value = "32";
      f.elements.namedItem("ship_cons_xl").value = "48";
      f.elements.namedItem("customs_regime").value = "puerta_a_puerta";
      f.elements.namedItem("customs_handling_ars").value = "9500";
      if (f.elements.namedItem("use_official_fx_for_customs")) f.elements.namedItem("use_official_fx_for_customs").checked = true;
      if (f.elements.namedItem("safety_buffer_pct")) f.elements.namedItem("safety_buffer_pct").value = "5";
      if (f.elements.namedItem("round_up_ars_step")) f.elements.namedItem("round_up_ars_step").value = "1000";
      setFormDirty("landed-settings-form", true);
      toast("Preset EMS Consolidado (MEP + 4% · 2 cajas/paq · +5% colchón) cargado. Tocá 'Guardar parámetros' para recalcular.");
    });
  }

  const upsPresetBtn = document.getElementById("btn-landed-preset-ups");
  if (upsPresetBtn) {
    upsPresetBtn.addEventListener("click", () => {
      const f = document.getElementById("landed-settings-form");
      if (!f) return;
      f.elements.namedItem("fx_mode").value = "mep";
      f.elements.namedItem("payment_spread_pct").value = "4";
      f.elements.namedItem("shipping_mode").value = "consolidated";
      if (f.elements.namedItem("consolidated_kits_per_parcel")) f.elements.namedItem("consolidated_kits_per_parcel").value = "2";
      f.elements.namedItem("ship_cons_small").value = "18";
      f.elements.namedItem("ship_cons_medium").value = "25";
      f.elements.namedItem("ship_cons_large").value = "36";
      f.elements.namedItem("ship_cons_xl").value = "52";
      f.elements.namedItem("customs_regime").value = "courier_privado";
      f.elements.namedItem("customs_handling_ars").value = "18000";
      if (f.elements.namedItem("use_official_fx_for_customs")) f.elements.namedItem("use_official_fx_for_customs").checked = true;
      if (f.elements.namedItem("safety_buffer_pct")) f.elements.namedItem("safety_buffer_pct").value = "5";
      if (f.elements.namedItem("round_up_ars_step")) f.elements.namedItem("round_up_ars_step").value = "1000";
      setFormDirty("landed-settings-form", true);
      toast("Preset UPS-D Courier Privado (MEP + 4% · 2 cajas/paq · +5% colchón) cargado. Tocá 'Guardar parámetros' para recalcular.");
    });
  }

  document.getElementById("landed-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    const btn = form.querySelector('button[type="submit"]');
    const fd = new FormData(form);
    if (btn) btn.disabled = true;
    try {
      await api("/api/settings/landed_cost", {
        method: "PUT",
        body: JSON.stringify({
          fx_mode: fd.get("fx_mode"),
          payment_spread_pct: Number(fd.get("payment_spread_pct") || 0),
          proxy_name: fd.get("proxy_name"),
          proxy_fee_jpy: Number(fd.get("proxy_fee_jpy") || 0),
          jp_domestic_shipping_jpy: Number(fd.get("jp_domestic_shipping_jpy") || 0),
          shipping_mode: fd.get("shipping_mode"),
          consolidated_kits_per_parcel: Math.max(1, Math.round(Number(fd.get("consolidated_kits_per_parcel") || 2))),
          mandarake_small_order_fee_jpy: Math.max(0, Number(fd.get("mandarake_small_order_fee_jpy") || 0)),
          intl_shipping_usd_consolidated: {
            small: Number(fd.get("ship_cons_small") || 18),
            medium: Number(fd.get("ship_cons_medium") || 25),
            large: Number(fd.get("ship_cons_large") || 36),
            xl: Number(fd.get("ship_cons_xl") || 52),
          },
          customs_regime: fd.get("customs_regime"),
          annual_quota_exhausted: fd.get("annual_quota_exhausted") === "on",
          use_official_fx_for_customs: fd.get("use_official_fx_for_customs") === "on",
          customs_handling_ars: Number(fd.get("customs_handling_ars") || 0),
          customs_tax_pct: Number(fd.get("customs_tax_pct") || 0),
          customs_exempt_usd: Number(fd.get("customs_exempt_usd") || 0),
          safety_buffer_pct: Math.max(0, Number(fd.get("safety_buffer_pct") || 0)),
          round_up_ars_step: Math.max(0, Number(fd.get("round_up_ars_step") || 0)),
          ar_local_shipping_ars: Math.max(0, Number(fd.get("ar_local_shipping_ars") || 0)),
          manual_fx_override: fd.get("manual_fx_override") === "on",
          manual_jpy_per_usd: Number(fd.get("manual_jpy_per_usd") || 152),
          manual_ars_per_usd: Number(fd.get("manual_ars_per_usd") || 1875),
        }),
      });
      setFormDirty("landed-settings-form", false);
      toast("Parámetros guardados y precios Landed recalculados en todo el Radar");
      await loadSettingsForms();
      runSimulation();
      loadOverview();
    } catch (err) {
      toast(`Error al guardar parámetros: ${err.message || err}`);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  document.getElementById("ai-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api("/api/settings/ai", {
      method: "PUT",
      body: JSON.stringify({
        enabled: fd.get("enabled") === "on",
        only_ambiguous_to_ai: fd.get("only_ambiguous_to_ai") === "on",
        model: fd.get("model"),
        api_key: fd.get("api_key") || "",
        batch_size: Number(fd.get("batch_size")),
        daily_call_limit: Number(fd.get("daily_call_limit")),
      }),
    });
    setFormDirty("ai-settings-form", false);
    toast("Configuración de Google AI Studio guardada");
    loadSettingsTab();
  });

  document.getElementById("schedule-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const hours = String(fd.get("hours") || "08:00, 14:00, 20:00")
      .split(",")
      .map((x) => x.trim())
      .filter(Boolean);
    await api("/api/settings/schedule", {
      method: "PUT",
      body: JSON.stringify({
        enabled: fd.get("enabled") === "on",
        hours,
        timezone: fd.get("timezone"),
      }),
    });
    setFormDirty("schedule-form", false);
    toast("Horarios actualizados");
    loadOverview();
    loadSettingsTab();
  });

  document.getElementById("rules-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api("/api/settings/alert_rules", {
      method: "PUT",
      body: JSON.stringify({
        local_beats_import_margin_pct: Number(fd.get("local_beats_import_margin_pct")),
        ar_arbitrage_discount_pct: Number(fd.get("ar_arbitrage_discount_pct")),
        msrp_max_ratio: Number(fd.get("msrp_max_ratio")),
        jp_arbitrage_discount_pct: Number(fd.get("jp_arbitrage_discount_pct")),
        deal_vs_ar_discount_pct: Number(fd.get("deal_vs_ar_discount_pct")),
        cooldown_hours: Number(fd.get("cooldown_hours")),
        min_drop_retrigger_pct: Number(fd.get("min_drop_retrigger_pct")),
      }),
    });
    setFormDirty("rules-form", false);
    toast("Umbrales de arbitraje guardados");
    loadSettingsForms();
  });

  await loadOverview();
  await loadSettingsForms();
  await populateSimulatorSources();

  // Auto-refresco liviano del Radar y Alertas recientes (cada 60s y al volver a la pestaña) sin recargar la página
  let lastOverviewRefreshAt = Date.now();
  const maybeRefreshOverview = () => {
    if (document.visibilityState !== "visible") return;
    if (window.__scanPoll) return; // ya está haciendo polling cada 2s durante un escaneo
    if (document.querySelector("dialog[open]")) return;
    const radarTab = document.getElementById("tab-radar");
    if (!radarTab || !radarTab.classList.contains("active")) return;
    lastOverviewRefreshAt = Date.now();
    loadOverview().catch(() => {});
  };
  setInterval(maybeRefreshOverview, 60000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && Date.now() - lastOverviewRefreshAt > 30000) {
      maybeRefreshOverview();
    }
  });
});
