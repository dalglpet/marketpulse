// The slide-in detail panel: interactive chart, key stats, and an
// AI explanation of the move for any ticker on the page.

import {
  h, clear, fmtLevel, fmtPct, fmtSigned, fmtCompact, dirOf, arrowOf, store, debounce,
} from "./dom.js";
import { lineChart } from "./charts.js";
import { getJSON, streamPost } from "./api.js";
import { sectionCard } from "./briefing.js";
import { toast } from "./ui.js";

const RANGES = [
  { id: "1d", label: "1D" }, { id: "1w", label: "1W" }, { id: "1m", label: "1M" },
  { id: "6m", label: "6M" }, { id: "1y", label: "1Y" }, { id: "5y", label: "5Y" },
];
const KIND_LABEL = {
  index: "Index", volatility: "Volatility index", macro: "Macro indicator",
  sector: "Sector ETF", stock: "Stock", crypto: "Cryptocurrency",
};

let els = null;
let ctx = null;
let current = null;       // { symbol, range, history, quote }
let lastFocus = null;
let loadSeq = 0;

export function mountDrawer(context) {
  ctx = context;
  const panel = h("aside", {
    class: "drawer", id: "drawer", role: "dialog", "aria-modal": "true",
    "aria-label": "Price details", hidden: true, tabIndex: -1,
  });
  const scrim = h("div", { class: "scrim", hidden: true, onClick: closeDrawer });
  document.body.append(scrim, panel);
  els = { panel, scrim };

  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !panel.hidden) {
      event.stopPropagation();
      closeDrawer();
    }
  });
  window.addEventListener("resize", debounce(() => {
    if (current?.history && !panel.hidden) drawChart();
  }, 150));
}

export function isDrawerOpen() {
  return Boolean(els && !els.panel.hidden);
}

export function closeDrawer() {
  if (!els || els.panel.hidden) return;
  els.panel.classList.remove("open");
  els.scrim.classList.remove("open");
  setTimeout(() => { els.panel.hidden = true; els.scrim.hidden = true; }, 200);
  document.body.classList.remove("drawer-open");
  current = null;
  loadSeq += 1;
  lastFocus?.focus?.();
}

export function openDrawer(symbol) {
  if (!els) return;
  lastFocus = document.activeElement;
  current = { symbol, range: store.get("chartRange", "1d"), history: null, quote: null };
  if (!RANGES.some(r => r.id === current.range)) current.range = "1d";
  els.panel.hidden = false;
  els.scrim.hidden = false;
  document.body.classList.add("drawer-open");
  requestAnimationFrame(() => {
    els.panel.classList.add("open");
    els.scrim.classList.add("open");
  });
  renderShell();
  load();
  els.panel.focus();
}

// ---------------------------------------------------------------------
function renderShell() {
  const panel = els.panel;
  panel.replaceChildren(
    h("header", { class: "drawer-head" },
      h("div", { class: "drawer-id" },
        h("div", { class: "drawer-kind", id: "drawer-kind", text: "Loading…" }),
        h("h2", { class: "drawer-name", id: "drawer-name", text: current.symbol }),
      ),
      h("button", { type: "button", class: "icon-btn", "aria-label": "Close details",
        text: "×", onClick: closeDrawer }),
    ),
    h("div", { class: "drawer-body" },
      h("div", { class: "drawer-price", id: "drawer-price" }),
      h("div", { class: "drawer-ranges", id: "drawer-ranges" }),
      h("div", { class: "chart-host", id: "chart-host" }, h("div", { class: "chart-loading", text: "Loading chart…" })),
      h("div", { id: "drawer-table" }),
      h("div", { class: "drawer-blurb", id: "drawer-blurb" }),
      h("div", { class: "stat-grid", id: "drawer-stats" }),
      h("div", { class: "drawer-actions", id: "drawer-actions" }),
      h("div", { id: "drawer-explain" }),
    ),
  );
  renderRanges();
}

function renderRanges() {
  const host = els.panel.querySelector("#drawer-ranges");
  if (!host) return;
  host.replaceChildren(h("div", { class: "segmented", role: "group", "aria-label": "Chart range" },
    RANGES.map(r => h("button", {
      type: "button", class: "seg" + (r.id === current.range ? " on" : ""),
      "aria-pressed": String(r.id === current.range), text: r.label,
      onClick: () => {
        if (!current || r.id === current.range) return;
        current.range = r.id;
        store.set("chartRange", r.id);
        renderRanges();
        load();
      },
    })),
  ));
}

async function load() {
  const seq = ++loadSeq;
  const { symbol, range } = current;
  const host = els.panel.querySelector("#chart-host");
  host?.classList.add("refetching");   // keep the old chart visible while loading
  try {
    const data = await getJSON(`/api/history?symbol=${encodeURIComponent(symbol)}&range=${range}`);
    if (seq !== loadSeq || !current) return;
    current.history = data.history;
    current.quote = data.quote;
    renderDetails();
    drawChart();
  } catch (err) {
    if (seq !== loadSeq || !current) return;
    clear(host).append(h("div", { class: "chart-empty", text: err.message || "The chart could not be loaded." }));
  } finally {
    host?.classList.remove("refetching");
  }
}

function drawChart() {
  const host = els.panel.querySelector("#chart-host");
  if (!host || !current?.history) return;
  lineChart(host, current.history);
  renderTable();
}

function renderTable() {
  // A plain table of the same data, for anyone who prefers numbers to a chart.
  const host = els.panel.querySelector("#drawer-table");
  const { points, unit, range } = current.history;
  const step = Math.max(1, Math.floor(points.length / 10));
  const rows = [];
  for (let i = 0; i < points.length; i += step) rows.push(points[i]);
  if (rows[rows.length - 1] !== points[points.length - 1]) rows.push(points[points.length - 1]);
  const fmtTime = ms => {
    const d = new Date(ms);
    return range === "1d" || range === "1w" || range === "1m"
      ? d.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
      : d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  };
  host.replaceChildren(h("details", { class: "data-table" },
    h("summary", { text: "Show as table" }),
    h("table", {},
      h("thead", {}, h("tr", {}, h("th", { text: "Time" }), h("th", { text: "Price" }))),
      h("tbody", {}, rows.map(([ms, value]) => h("tr", {},
        h("td", { text: fmtTime(ms) }), h("td", { text: fmtLevel(value, unit) })))),
    ),
  ));
}

function rangeBar(low, high, value, unit, label) {
  if (low == null || high == null || value == null || high <= low) return null;
  const pos = Math.max(0, Math.min(100, ((value - low) / (high - low)) * 100));
  return h("div", { class: "range-bar" },
    h("div", { class: "range-label", text: label }),
    h("div", { class: "range-track" }, h("span", { class: "range-marker", style: { left: `${pos}%` } })),
    h("div", { class: "range-ends" },
      h("span", { text: fmtLevel(low, unit) }), h("span", { text: fmtLevel(high, unit) })),
  );
}

function stat(label, value, tone) {
  return h("div", { class: "stat-cell" },
    h("div", { class: "stat-cell-label", text: label }),
    h("div", { class: "stat-cell-value" + (tone ? ` ${tone}` : ""), text: value }),
  );
}

function renderDetails() {
  const { quote, history } = current;
  const panel = els.panel;
  const name = quote?.name || history.name;
  const unit = quote?.unit || history.unit;
  const rangeLabel = RANGES.find(r => r.id === history.range)?.label || "";

  panel.querySelector("#drawer-name").textContent = name;
  panel.querySelector("#drawer-kind").textContent =
    `${KIND_LABEL[quote?.kind] || "Asset"}  ·  ${current.symbol.replace("-USD", "")}`;

  const price = quote?.price ?? history.points[history.points.length - 1][1];
  const dir = dirOf(history.change_pct);
  panel.querySelector("#drawer-price").replaceChildren(
    h("div", { class: "drawer-price-value", text: fmtLevel(price, unit) }),
    h("div", { class: `delta big ${dir}` },
      h("span", { class: "delta-arrow", "aria-hidden": "true", text: arrowOf(dir) }),
      `${fmtSigned(history.change, price >= 1 ? 2 : 4)} (${fmtPct(history.change_pct)})`,
      h("span", { class: "delta-range", text: ` over ${rangeLabel}` }),
    ),
  );

  panel.querySelector("#drawer-blurb").replaceChildren(
    quote?.blurb ? h("p", {}, h("strong", { text: "What it is: " }), quote.blurb) : "",
  );

  const stats = panel.querySelector("#drawer-stats");
  clear(stats);
  if (quote) {
    const crypto = quote.kind === "crypto";
    stats.append(
      stat(crypto ? "24 hours" : "Today", fmtPct(quote.change_pct), dirOf(quote.change_pct)),
      stat(crypto ? "7 days" : "5 sessions", fmtPct(quote.change_week_pct), dirOf(quote.change_week_pct)),
      stat(crypto ? "30 days" : "1 month", fmtPct(quote.change_month_pct), dirOf(quote.change_month_pct)),
      stat("Year to date", fmtPct(quote.change_ytd_pct), dirOf(quote.change_ytd_pct)),
      stat("Previous close", fmtLevel(quote.prev_close, unit)),
      stat("Open", fmtLevel(quote.open, unit)),
    );
    if (quote.volume) {
      let volText = fmtCompact(quote.volume);
      if (quote.avg_volume) {
        const diff = ((quote.volume - quote.avg_volume) / quote.avg_volume) * 100;
        volText += ` (${fmtPct(diff, 0)} vs avg)`;
      }
      stats.append(stat("Volume", volText));
    }
    // Consecutive closes in one direction (worked out on the server).
    const run = Math.abs(quote.streak || 0);
    if (run >= 2) {
      const rising = quote.streak > 0;
      stats.append(stat(
        "Current run",
        `${run} ${crypto ? "days" : "sessions"} ${rising ? "up" : "down"}`,
        rising ? "up" : "down",
      ));
    }
    const dayRange = rangeBar(quote.day_low, quote.day_high, quote.price, unit, crypto ? "Today's range (UTC day)" : "Day range");
    const yearRange = rangeBar(quote.low_52w, quote.high_52w, quote.price, unit, "52-week range");
    if (dayRange) stats.append(dayRange);
    if (yearRange) stats.append(yearRange);
  }

  renderActions();
}

function renderActions() {
  const host = els.panel.querySelector("#drawer-actions");
  const { quote, symbol } = current;
  const kind = quote?.kind;
  const tab = kind === "crypto" ? "crypto" : "stocks";
  const watchable = kind === "stock" || kind === "crypto" || kind === "sector";
  const watching = ctx.getWatch(tab).includes(symbol);

  const explainBtn = h("button", {
    type: "button", class: "btn primary", text: "Explain this move",
    onClick: () => explain(explainBtn),
  });
  const watchBtn = watchable ? h("button", {
    type: "button", class: "btn ghost",
    text: watching ? "Remove from watchlist" : "Add to watchlist",
    onClick: () => {
      const list = ctx.getWatch(tab);
      if (watching) ctx.setWatch(tab, list.filter(s => s !== symbol));
      else if (list.length >= ctx.maxWatch) toast(`A watchlist holds up to ${ctx.maxWatch} tickers.`, "warn");
      else ctx.setWatch(tab, [...list, symbol]);
      renderActions();
    },
  }) : null;
  host.replaceChildren(explainBtn, watchBtn || "");
}

async function explain(button) {
  const host = els.panel.querySelector("#drawer-explain");
  const symbol = current.symbol;
  button.disabled = true;
  button.textContent = "Reading the news…";
  const preview = h("div", { class: "card section pending active typing" },
    h("div", { class: "kicker", text: "Explaining this move" }),
    h("h3", { class: "headline preview-headline", text: "Searching for the reason…" }),
    h("p", { class: "summary preview-summary" }),
  );
  host.replaceChildren(preview);
  preview.scrollIntoView({ behavior: "smooth", block: "nearest" });

  try {
    await streamPost("/api/explain", { symbol, model: ctx.model() }, event => {
      if (current?.symbol !== symbol) return;
      if (event.type === "stage") {
        button.textContent = event.stage === "writing" ? "Writing…"
          : event.stage === "checking" ? "Fact-checking…" : "Reading the news…";
      } else if (event.type === "preview") {
        if (event.headline) preview.querySelector(".preview-headline").textContent = event.headline;
        if (event.summary) preview.querySelector(".preview-summary").textContent = event.summary;
      } else if (event.type === "section") {
        host.replaceChildren(sectionCard(event.section, ctx));
      } else if (event.type === "error") {
        host.replaceChildren(h("div", { class: "error-banner", text: event.message }));
      }
    });
  } catch (err) {
    if (current?.symbol === symbol) {
      host.replaceChildren(h("div", { class: "error-banner", text: err.message || "Could not explain this move." }));
    }
  }
  if (current?.symbol === symbol) {
    button.disabled = false;
    button.textContent = "Explain again";
  }
}
