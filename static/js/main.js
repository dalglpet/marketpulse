// Market Pulse front end: entry point.
//
// Wires together the tabs, the live data boards, the written briefing, the
// detail drawer, and the status indicators.

import {
  h, $, clear, fmtLevel, fmtPct, dirOf, arrowOf, countdown, store,
} from "./dom.js";
import { configureApi, getJSON } from "./api.js";
import { mountUi, loadGlossary, attachTip, tipContent, toast } from "./ui.js";
import { renderBoard, boardSkeleton } from "./board.js";
import { Briefing, buildAsk } from "./briefing.js";
import { mountDrawer, openDrawer, isDrawerOpen } from "./drawer.js";

const config = JSON.parse($("#config").textContent);
const TABS = config.tabs.map(t => t.id);
const SYMBOL_RE = /^[A-Z0-9^][A-Z0-9.\-=^]{0,14}$/;
const REFRESH_MS = 120_000;

configureApi(config.csrfHeader);
loadGlossary(config.glossary);
mountUi();

const state = {
  tab: TABS[0],
  depth: config.depths.some(d => d.id === store.get("depth")) ? store.get("depth") : config.defaultDepth,
  model: null,            // null = let the server pick
  market: {},             // tab -> latest /api/market payload
  status: null,
  marketStatus: null,
};

// ---------------------------------------------------------------------
// Watchlists (saved in the browser, validated every time they are read)
// ---------------------------------------------------------------------
function getWatch(tab) {
  const saved = store.get(`watch:${tab}`, null);
  if (!Array.isArray(saved)) return [...(config.watchlists[tab] || [])];
  return [...new Set(saved.filter(sym => typeof sym === "string" && SYMBOL_RE.test(sym)))]
    .slice(0, config.maxWatch);
}

function setWatch(tab, list) {
  store.set(`watch:${tab}`, list.slice(0, config.maxWatch));
  loadMarket(tab);
}

const ctx = {
  openDrawer,
  getWatch,
  setWatch,
  defaultWatch: tab => [...(config.watchlists[tab] || [])],
  maxWatch: config.maxWatch,
  rerender: () => drawBoard(state.tab),
  depth: () => state.depth,
  model: () => state.model,
  outline: tab => config.outlines[tab] || [],
};
mountDrawer(ctx);

// ---------------------------------------------------------------------
// Boards
// ---------------------------------------------------------------------
function drawBoard(tab) {
  const root = $(`#board-${tab}`);
  if (root && state.market[tab]) renderBoard(tab, root, state.market[tab], ctx);
}

let kalshiRetry = null;

async function loadMarket(tab, { quiet = false } = {}) {
  const root = $(`#board-${tab}`);
  if (!state.market[tab] && !quiet) boardSkeleton(root);
  root.classList.add("refetching");
  try {
    let url = `/api/market/${tab}`;
    if (tab !== "kalshi") url += `?watch=${encodeURIComponent(getWatch(tab).join(","))}`;
    const data = await getJSON(url);
    state.market[tab] = data;
    if (data.status) setMarketStatus(data.status);
    drawBoard(tab);
    updateDataMeta(tab);
    if (tab === "stocks") setHeartbeat(data);
    clearTimeout(kalshiRetry);
    if (tab === "kalshi" && data.loading) {
      kalshiRetry = setTimeout(() => loadMarket("kalshi", { quiet: true }), 4000);
    }
  } catch (err) {
    if (!state.market[tab]) {
      root.replaceChildren(h("div", { class: "error-banner", role: "alert" },
        "Live data could not be loaded. ", err.message || "",
        " ", h("button", { type: "button", class: "link-btn", text: "Try again", onClick: () => loadMarket(tab) })));
    }
  } finally {
    root.classList.remove("refetching");
  }
}

function updateDataMeta(tab) {
  const el = $(`#data-meta-${tab}`);
  const data = state.market[tab];
  if (!el || !data) return;
  const time = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (tab === "kalshi") {
    const age = data.snapshot?.age_sec;
    el.textContent = data.snapshot
      ? `Kalshi data from ${age < 90 ? "just now" : Math.round(age / 60) + " min ago"}  ·  refreshes every 15 min`
      : "";
    return;
  }
  const stale = Object.values(data.quotes || {}).some(q => q.stale);
  el.textContent = `${data.session}  ·  updated ${time}  ·  refreshes every 2 min` +
    (stale ? "  ·  some prices are delayed" : "");
}

// ---------------------------------------------------------------------
// Heartbeat: the pulse line speeds up as the VIX (fear gauge) rises
// ---------------------------------------------------------------------
function setHeartbeat(data) {
  const vix = data.quotes?.["^VIX"];
  const track = $("#pulse-track");
  const label = $("#pulse-label");
  if (!vix || !track) return;
  const clamped = Math.max(10, Math.min(40, vix.price));
  const seconds = 14 - ((clamped - 10) / 30) * 10;      // 14s when calm, 4s when fearful
  track.style.setProperty("animation-duration", `${seconds.toFixed(1)}s`);
  const tone = vix.price >= 30 ? "bad" : vix.price >= 20 ? "warn" : vix.price >= 15 ? "ok" : "good";
  $("#pulse").dataset.tone = tone;
  if (label) label.textContent = `Pulse: VIX ${vix.price.toFixed(1)} · ${data.vix_mood || ""}`;
}

// ---------------------------------------------------------------------
// Ticker tape
// ---------------------------------------------------------------------
async function loadTape() {
  try {
    const data = await getJSON("/api/tape");
    const track = $("#tape-track");
    const makeItems = hidden => data.items.map(q => {
      const dir = dirOf(q.change_pct);
      const item = h("button", {
        type: "button", class: "tape-item", tabIndex: hidden ? -1 : 0,
        "aria-hidden": hidden ? "true" : null,
        onClick: () => openDrawer(q.symbol),
      },
        h("span", { class: "tape-name", text: q.short || q.name }),
        h("span", { class: "tape-price", text: fmtLevel(q.price, q.unit) }),
        h("span", { class: `delta ${dir}` },
          h("span", { class: "delta-arrow", "aria-hidden": "true", text: arrowOf(dir) }),
          fmtPct(q.change_pct)),
      );
      if (!hidden) attachTip(item, () => tipContent(q.name, q.blurb));
      return item;
    });
    // Two copies side by side make the scroll loop seamless.
    track.replaceChildren(...makeItems(false), ...makeItems(true));
    track.style.setProperty("animation-duration", `${Math.max(40, data.items.length * 3.4)}s`);
    if (data.status) setMarketStatus(data.status);
  } catch { /* the tape is decorative; the boards report errors */ }
}

// ---------------------------------------------------------------------
// Market open/closed chip
// ---------------------------------------------------------------------
function setMarketStatus(status) {
  state.marketStatus = status;
  renderMarketChip();
}

function renderMarketChip() {
  const chip = $("#market-chip");
  const status = state.marketStatus;
  if (!chip || !status) return;
  const left = status.next_change_ts - Date.now() / 1000;
  chip.dataset.state = status.state;
  clear(chip).append(
    h("span", { class: "dot", "aria-hidden": "true" }),
    h("span", { text: `US ${status.label.toLowerCase()}` }),
    h("span", { class: "chip-dim", text: `${status.next_change_kind} in ${countdown(left)}` }),
  );
  if (left <= 0) loadMarket(state.tab, { quiet: true });
}

// ---------------------------------------------------------------------
// Service status
// ---------------------------------------------------------------------
async function loadStatus(fresh = false) {
  try {
    state.status = await getJSON(`/api/status${fresh ? "?fresh=1" : ""}`);
  } catch {
    state.status = null;
  }
  renderStatus();
}

function renderStatus() {
  const chip = $("#status-chip");
  const list = $("#status-list");
  const status = state.status;
  if (!status) {
    chip.dataset.state = "bad";
    clear(chip).append(h("span", { class: "dot" }), "Server offline");
    return;
  }
  const services = Object.values(status.services);
  const down = services.filter(s => !s.ok);
  chip.dataset.state = down.length ? (status.services.ollama.ok ? "warn" : "bad") : "good";
  clear(chip).append(
    h("span", { class: "dot", "aria-hidden": "true" }),
    down.length ? `${down.length} service${down.length > 1 ? "s" : ""} need attention` : "All systems local & running",
  );
  clear(list);
  for (const svc of services) {
    list.append(h("li", { class: `status-row ${svc.ok ? "ok" : "down"}` },
      h("span", { class: "dot", "aria-hidden": "true" }),
      h("span", { class: "status-name", text: svc.label }),
      h("span", { class: "status-detail", text: svc.detail }),
    ));
  }
  renderModels(status.services.ollama);
}

function renderModels(ollama) {
  const select = $("#model-select");
  const models = ollama?.models || [];
  const saved = store.get("model", null);
  const names = models.map(m => m.name);
  state.model = names.includes(saved) ? saved : null;
  clear(select);
  if (!models.length) {
    select.append(h("option", { text: "No models found", value: "" }));
    select.disabled = true;
    return;
  }
  select.disabled = false;
  const active = state.model || ollama.model;
  for (const m of models) {
    const size = m.params ? ` (${m.params})` : "";
    select.append(h("option", { value: m.name, text: m.name + size, selected: m.name === active }));
  }
}

// ---------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------
const briefings = {};
const askBoxes = {};

function initPanels() {
  for (const tab of TABS) {
    const button = $(`[data-action="generate"][data-tab="${tab}"]`);
    briefings[tab] = new Briefing(tab, {
      sections: $(`#sections-${tab}`), meta: $(`#meta-${tab}`), button,
    }, ctx);
    button.addEventListener("click", () => briefings[tab].generate(briefings[tab].loaded));
    askBoxes[tab] = buildAsk(tab, $(`#ask-${tab}`), ctx);

    const depthHost = $(`[data-depth-for="${tab}"]`);
    depthHost.replaceChildren(...config.depths.map(d => h("button", {
      type: "button", class: "seg" + (d.id === state.depth ? " on" : ""),
      "aria-pressed": String(d.id === state.depth), text: d.label,
      dataset: { depth: d.id },
      onClick: () => setDepth(d.id),
    })));
  }
}

function setDepth(depth) {
  if (depth === state.depth) return;
  state.depth = depth;
  store.set("depth", depth);
  for (const btn of document.querySelectorAll("[data-depth]")) {
    const on = btn.dataset.depth === depth;
    btn.classList.toggle("on", on);
    btn.setAttribute("aria-pressed", String(on));
  }
  for (const tab of TABS) {
    briefings[tab].visited = tab === state.tab;
    if (tab === state.tab) briefings[tab].loadCached();
  }
}

function showTab(tab, { focus = false } = {}) {
  if (!TABS.includes(tab)) tab = TABS[0];
  const changed = tab !== state.tab;
  state.tab = tab;
  store.set("tab", tab);
  if (location.hash.slice(1) !== tab) history.replaceState(null, "", `#${tab}`);
  for (const btn of document.querySelectorAll(".tab")) {
    const on = btn.dataset.tab === tab;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", String(on));
    btn.tabIndex = on ? 0 : -1;
    if (on && focus) btn.focus();
  }
  for (const panel of document.querySelectorAll(".panel")) {
    panel.classList.toggle("active", panel.dataset.panel === tab);
  }
  if (changed && window.scrollY > 0) window.scrollTo({ top: 0 });
  loadMarket(tab, { quiet: Boolean(state.market[tab]) });
  if (!briefings[tab].visited) {
    briefings[tab].visited = true;
    briefings[tab].loadCached();
  }
}

function initTabs() {
  const buttons = [...document.querySelectorAll(".tab")];
  for (const btn of buttons) {
    btn.addEventListener("click", () => showTab(btn.dataset.tab));
    btn.addEventListener("keydown", event => {
      const i = TABS.indexOf(btn.dataset.tab);
      if (event.key === "ArrowRight") showTab(TABS[(i + 1) % TABS.length], { focus: true });
      else if (event.key === "ArrowLeft") showTab(TABS[(i + TABS.length - 1) % TABS.length], { focus: true });
    });
  }
  window.addEventListener("hashchange", () => {
    const tab = location.hash.slice(1);
    if (TABS.includes(tab) && tab !== state.tab) showTab(tab);
  });
}

// ---------------------------------------------------------------------
// Popovers, help, keyboard shortcuts
// ---------------------------------------------------------------------
function initChrome() {
  const popover = $("#status-popover");
  const chip = $("#status-chip");
  const toggle = open => {
    popover.hidden = !open;
    chip.setAttribute("aria-expanded", String(open));
  };
  chip.addEventListener("click", event => {
    event.stopPropagation();
    toggle(popover.hidden);
  });
  document.addEventListener("click", event => {
    if (!popover.hidden && !popover.contains(event.target)) toggle(false);
  });
  $("#status-recheck").addEventListener("click", async () => {
    const btn = $("#status-recheck");
    btn.disabled = true;
    btn.textContent = "Checking…";
    await loadStatus(true);
    btn.disabled = false;
    btn.textContent = "Check again";
  });

  $("#model-select").addEventListener("change", event => {
    state.model = event.target.value || null;
    store.set("model", state.model);
    toast(`Briefings will now be written by ${state.model}.`);
  });

  const help = $("#help-dialog");
  $("#help-btn").addEventListener("click", () => help.showModal());
  $("#help-close").addEventListener("click", () => help.close());
  help.addEventListener("click", event => { if (event.target === help) help.close(); });

  attachTip($("#pulse"), () => tipContent(
    "The market's pulse",
    "This heartbeat speeds up when the VIX (Wall Street's fear gauge) is higher, and slows down when markets are calm.",
  ));

  document.addEventListener("keydown", event => {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName) || event.target.isContentEditable;
    if (event.key === "Escape") {
      if (!popover.hidden) toggle(false);
      if (typing) event.target.blur();
      return;
    }
    if (typing || help.open || isDrawerOpen()) return;
    const key = event.key.toLowerCase();
    if (["1", "2", "3"].includes(key) && TABS[Number(key) - 1]) {
      showTab(TABS[Number(key) - 1]);
    } else if (key === "g") {
      briefings[state.tab].generate(false);
    } else if (key === "r") {
      briefings[state.tab].generate(true);
    } else if (key === "/") {
      event.preventDefault();
      askBoxes[state.tab].focus();
      $(`#ask-${state.tab}`).scrollIntoView({ behavior: "smooth", block: "center" });
    } else if (key === "?") {
      help.showModal();
    }
  });
}

// ---------------------------------------------------------------------
// Start
// ---------------------------------------------------------------------
initPanels();
initTabs();
initChrome();

const startTab = TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : store.get("tab", TABS[0]);
showTab(startTab);
loadTape();
loadStatus();

setInterval(() => {
  if (document.hidden) return;
  loadMarket(state.tab, { quiet: true });
  loadTape();
}, REFRESH_MS);
setInterval(() => { if (!document.hidden) loadStatus(); }, 60_000);
setInterval(renderMarketChip, 30_000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    loadMarket(state.tab, { quiet: true });
    loadTape();
  }
});
