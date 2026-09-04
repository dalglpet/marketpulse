const LOADING_MESSAGES = [
  "Searching the web with SearXNG...",
  "Reading the search results...",
  "Extracting the key facts...",
  "Filtering out the noise...",
  "Writing your educational summary...",
  "Polishing the explanation...",
  "Almost there...",
];

const WATCHLIST_TABS = new Set(["stocks", "crypto"]);

// ==================== Tab switching ====================
document.querySelectorAll(".tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
    tab.classList.add("active");
    document.querySelector(`.panel[data-panel="${tab.dataset.tab}"]`).classList.add("active");
    if (WATCHLIST_TABS.has(tab.dataset.tab)) {
      loadWatchlist(tab.dataset.tab);
    }
  });
});

// ==================== Initial empty state ====================
document.querySelectorAll(".sections").forEach(el => {
  el.innerHTML = `
    <div class="empty-state">
      <div>Click <strong>Generate Summary</strong> to fetch the latest market briefing.</div>
      <div class="hint">Running locally on your machine. Expect 30 to 90 seconds.</div>
    </div>
  `;
});

// ==================== Generate / refresh buttons ====================
document.querySelectorAll('[data-action="generate"], [data-action="refresh"]').forEach(btn => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.tab;
    const force = btn.dataset.action === "refresh";
    runGeneration(tab, force);
  });
});

// ==================== Watchlist sidebar ====================
function formatPrice(price, tab) {
  if (price == null) return "—";
  if (tab === "crypto" && price >= 1000) {
    return "$" + price.toLocaleString(undefined, { maximumFractionDigits: 0 });
  }
  if (tab === "crypto") {
    return "$" + price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 });
  }
  return "$" + price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatChange(pct) {
  if (pct == null) return "—";
  const sign = pct >= 0 ? "+" : "";
  return `${sign}${pct.toFixed(2)}%`;
}

function renderWatchlist(tab, items) {
  const el = document.getElementById(`watchlist-items-${tab}`);
  if (!el) return;

  if (!items || !items.length) {
    el.innerHTML = `<div class="watchlist-placeholder">No price data available</div>`;
    return;
  }

  el.innerHTML = items.map(item => {
    const dir = item.direction === "up" ? "up" : item.direction === "down" ? "down" : "flat";
    const arrow = dir === "up" ? "↑" : dir === "down" ? "↓" : "→";
    return `
      <div class="quote-row watchlist-row">
        <div class="quote-symbol watchlist-symbol">
          <span class="quote-name watchlist-name">${escapeHtml(item.label)}</span>
          <span class="quote-ticker watchlist-ticker">${escapeHtml(item.symbol)}</span>
        </div>
        <div class="quote-data watchlist-quote">
          <span class="quote-price watchlist-price">${formatPrice(item.price, tab)}</span>
          <span class="quote-change watchlist-change ${dir}">
            <span class="quote-arrow watchlist-arrow" aria-hidden="true">${arrow}</span>
            ${formatChange(item.change_pct)}
          </span>
        </div>
      </div>
    `;
  }).join("");
}

async function loadWatchlist(tab) {
  if (!WATCHLIST_TABS.has(tab)) return;
  const el = document.getElementById(`watchlist-items-${tab}`);
  if (!el) return;

  try {
    const resp = await fetch(`/api/watchlist/${tab}`);
    if (!resp.ok) throw new Error(`Watchlist ${resp.status}`);
    const data = await resp.json();
    renderWatchlist(tab, data.items);
  } catch (err) {
    el.innerHTML = `<div class="watchlist-placeholder">Could not load prices</div>`;
  }
}

// ==================== Generation ====================
async function runGeneration(tab, force) {
  const statusEl = document.getElementById(`status-${tab}`);
  const sectionsEl = document.getElementById(`sections-${tab}`);
  const metaEl = document.getElementById(`meta-${tab}`);
  const generateBtn = document.querySelector(`[data-action="generate"][data-tab="${tab}"]`);
  const refreshBtn = document.querySelector(`[data-action="refresh"][data-tab="${tab}"]`);

  generateBtn.disabled = true;
  refreshBtn.disabled = true;

  if (WATCHLIST_TABS.has(tab)) {
    const watchEl = document.getElementById(`watchlist-items-${tab}`);
    if (watchEl) {
      watchEl.innerHTML = `<div class="watchlist-placeholder">Loading prices…</div>`;
    }
  }

  let msgIdx = 0;
  statusEl.className = "status loading";
  statusEl.innerHTML = `<div class="spinner"></div><span>${LOADING_MESSAGES[0]}</span>`;
  const msgInterval = setInterval(() => {
    msgIdx = (msgIdx + 1) % LOADING_MESSAGES.length;
    const span = statusEl.querySelector("span");
    if (span) span.textContent = LOADING_MESSAGES[msgIdx];
  }, 4000);

  sectionsEl.innerHTML = "";

  try {
    const t0 = Date.now();
    const url = `/api/generate/${tab}` + (force ? "?force=1" : "");
    const resp = await fetch(url, { method: "POST" });
    if (!resp.ok) throw new Error(`Server returned ${resp.status}`);
    const data = await resp.json();
    const elapsed = ((Date.now() - t0) / 1000).toFixed(1);

    sectionsEl.innerHTML = data.sections.map(s => `
      <article class="section-card">
        <h3>
          <span>${escapeHtml(s.title)}${s.has_api_data ? '<span class="api-badge">API</span>' : ''}</span>
          <span class="section-time">${s.elapsed_sec}s</span>
        </h3>
        <div class="section-body">${s.html}</div>
      </article>
    `).join("");

    if (WATCHLIST_TABS.has(tab)) {
      renderWatchlist(tab, data.watchlist || []);
    }

    const generated = new Date(data.generated_at * 1000);
    const cacheNote = data.from_cache ? " (cached)" : "";
    metaEl.textContent = `Generated ${generated.toLocaleTimeString()} · ${elapsed}s${cacheNote}`;

    statusEl.className = "status";
    statusEl.innerHTML = "";

    generateBtn.hidden = true;
    refreshBtn.hidden = false;
  } catch (err) {
    statusEl.className = "status";
    statusEl.innerHTML = `<div class="error-banner">Something went wrong: ${escapeHtml(String(err))}. Check the Flask logs and make sure SearXNG and Ollama are running.</div>`;
    if (WATCHLIST_TABS.has(tab)) {
      loadWatchlist(tab);
    }
  } finally {
    clearInterval(msgInterval);
    generateBtn.disabled = false;
    refreshBtn.disabled = false;
  }
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// Load watchlist for the initially active tab
const activeTab = document.querySelector(".tab.active");
if (activeTab && WATCHLIST_TABS.has(activeTab.dataset.tab)) {
  loadWatchlist(activeTab.dataset.tab);
}
