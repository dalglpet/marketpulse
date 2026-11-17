// The live data boards at the top of each tab.
//
// These render instantly from verified data (no AI involved): index tiles,
// the sector heatmap, the mood gauge, the watchlist, and the Kalshi explorer.

import {
  h, clear, fmtLevel, fmtPct, fmtSigned, fmtCompact, dirOf, arrowOf,
  store, debounce, externalLink,
} from "./dom.js";
import { sparkline, gauge, heatColor } from "./charts.js";
import { attachTip, tipContent, toast } from "./ui.js";
import { getJSON } from "./api.js";

const lastPrices = new Map();   // symbol -> last price shown, for the flash

function flashClass(q) {
  const before = lastPrices.get(q.symbol);
  lastPrices.set(q.symbol, q.price);
  if (before == null || before === q.price) return "";
  return q.price > before ? " flash-up" : " flash-down";
}

function deltaPill(pct, { suffix = "" } = {}) {
  const dir = dirOf(pct);
  return h("span", { class: `delta ${dir}` },
    h("span", { class: "delta-arrow", "aria-hidden": "true", text: arrowOf(dir) }),
    fmtPct(pct), suffix,
  );
}

function card(title, { hint, controls, className = "" } = {}, ...body) {
  return h("section", { class: `card board-card ${className}` },
    h("header", { class: "card-head" },
      h("div", {},
        h("h3", { class: "card-title", text: title }),
        hint ? h("div", { class: "card-hint", text: hint }) : null,
      ),
      controls ? h("div", { class: "card-controls" }, controls) : null,
    ),
    ...body,
  );
}

/** A small set of toggle buttons where exactly one is on. */
function segmented(options, current, onChange, label) {
  const group = h("div", { class: "segmented", role: "group", "aria-label": label });
  for (const opt of options) {
    group.append(h("button", {
      type: "button",
      class: "seg" + (opt.id === current ? " on" : ""),
      "aria-pressed": String(opt.id === current),
      text: opt.label,
      onClick: () => { if (opt.id !== current) onChange(opt.id); },
    }));
  }
  return group;
}

// ---------------------------------------------------------------------
// Tiles
// ---------------------------------------------------------------------
function trendLine(q) {
  const crypto = q.kind === "crypto";
  const bits = [];
  if (q.change_week_pct != null) bits.push(`${crypto ? "7d" : "5d"} ${fmtPct(q.change_week_pct, 1)}`);
  if (q.change_month_pct != null) bits.push(`${crypto ? "30d" : "1m"} ${fmtPct(q.change_month_pct, 1)}`);
  if (q.change_ytd_pct != null) bits.push(`YTD ${fmtPct(q.change_ytd_pct, 1)}`);
  return bits.join("  ·  ");
}

function heroTile(q, ctx, { big = false } = {}) {
  const dir = dirOf(q.change_pct);
  const tile = h("button", {
    type: "button",
    class: `tile ${dir}${big ? " tile-big" : ""}${flashClass(q)}`,
    onClick: () => ctx.openDrawer(q.symbol),
    "aria-label": `${q.name}: ${fmtLevel(q.price, q.unit)}, ${fmtPct(q.change_pct)}. Open chart.`,
  },
    h("div", { class: "tile-top" },
      h("span", { class: "tile-name", text: q.short || q.name }),
      h("span", { class: "tile-symbol", text: q.symbol.replace("-USD", "") }),
    ),
    h("div", { class: "tile-price", text: fmtLevel(q.price, q.unit) }),
    h("div", { class: "tile-delta" },
      deltaPill(q.change_pct),
      h("span", { class: "tile-abs", text: fmtSigned(q.change, q.price >= 1 ? 2 : 4) }),
      h("span", { class: "tile-basis", text: q.change_basis === "24h" ? "24h" : "today" }),
    ),
    sparkline(q.spark, { width: 220, height: big ? 56 : 44, dir }),
    h("div", { class: "tile-trend", text: trendLine(q) }),
  );
  attachTip(tile, () => tipContent(q.name, q.blurb, "Click for the chart and details"));
  return tile;
}

function miniTile(q, ctx) {
  const isYield = q.unit === "percent";
  const dir = dirOf(q.change_pct);
  const tile = h("button", {
    type: "button", class: `mini ${dir}${flashClass(q)}`,
    onClick: () => ctx.openDrawer(q.symbol),
  },
    h("span", { class: "mini-name", text: q.short || q.name }),
    h("span", { class: "mini-price", text: fmtLevel(q.price, q.unit) }),
    isYield
      ? h("span", { class: `delta ${dir}` },
          h("span", { class: "delta-arrow", "aria-hidden": "true", text: arrowOf(dir) }),
          `${fmtSigned(q.change)} pts`)
      : deltaPill(q.change_pct),
  );
  attachTip(tile, () => tipContent(q.name, q.blurb, "Click for the chart"));
  return tile;
}

// ---------------------------------------------------------------------
// Heatmap / bars
// ---------------------------------------------------------------------
const PERIODS = {
  stocks: [
    { id: "day", label: "1D", field: "change_pct", full: 2.5 },
    { id: "week", label: "1W", field: "change_week_pct", full: 5 },
    { id: "month", label: "1M", field: "change_month_pct", full: 10 },
    { id: "ytd", label: "YTD", field: "change_ytd_pct", full: 25 },
  ],
  crypto: [
    { id: "day", label: "24H", field: "change_pct", full: 6 },
    { id: "week", label: "7D", field: "change_week_pct", full: 15 },
    { id: "month", label: "30D", field: "change_month_pct", full: 30 },
    { id: "ytd", label: "YTD", field: "change_ytd_pct", full: 60 },
  ],
};

function heatGrid(quotes, period, ctx, { showPrice = false } = {}) {
  const sorted = [...quotes].sort((a, b) => (b[period.field] ?? -1e9) - (a[period.field] ?? -1e9));
  const grid = h("div", { class: "heat" });
  for (const q of sorted) {
    const pct = q[period.field];
    const dir = dirOf(pct);
    const cell = h("button", {
      type: "button", class: "heat-cell",
      style: { "background-color": heatColor(pct, period.full) },
      onClick: () => ctx.openDrawer(q.symbol),
      "aria-label": `${q.name}: ${fmtPct(pct)} (${period.label}). Open chart.`,
    },
      h("span", { class: "heat-name", text: q.short || q.name }),
      showPrice ? h("span", { class: "heat-price", text: fmtLevel(q.price, q.unit) }) : null,
      h("span", { class: "heat-pct" },
        h("span", { "aria-hidden": "true", text: arrowOf(dir) + " " }), fmtPct(pct)),
    );
    attachTip(cell, () => tipContent(
      `${q.name} (${q.symbol.replace("-USD", "")})`, q.blurb,
      `${fmtLevel(q.price, q.unit)}  ·  ${period.label} ${fmtPct(pct)}`,
    ));
    grid.append(cell);
  }
  return grid;
}

function barList(quotes, period, ctx) {
  const sorted = [...quotes].sort((a, b) => (b[period.field] ?? -1e9) - (a[period.field] ?? -1e9));
  const maxAbs = Math.max(...sorted.map(q => Math.abs(q[period.field] ?? 0)), 0.01);
  const list = h("div", { class: "bars" });
  for (const q of sorted) {
    const pct = q[period.field] ?? 0;
    const dir = dirOf(pct);
    const width = `${(Math.abs(pct) / maxAbs) * 50}%`;
    const row = h("button", {
      type: "button", class: "bar-row", onClick: () => ctx.openDrawer(q.symbol),
      "aria-label": `${q.name}: ${fmtPct(pct)}. Open chart.`,
    },
      h("span", { class: "bar-label", text: q.short || q.name }),
      h("span", { class: "bar-track" },
        h("span", { class: `bar-fill ${dir}`, style: { width } }),
      ),
      h("span", { class: `bar-value ${dir}`, text: fmtPct(pct) }),
    );
    attachTip(row, () => tipContent(q.name, q.blurb));
    list.append(row);
  }
  return list;
}

// ---------------------------------------------------------------------
// Watchlist
// ---------------------------------------------------------------------
function watchlistCard(tab, data, ctx) {
  const symbols = ctx.getWatch(tab);
  const list = h("div", { class: "watch-list" });

  for (const symbol of symbols) {
    const q = data.quotes[symbol];
    if (!q) {
      list.append(h("div", { class: "watch-row missing" },
        h("span", { class: "watch-name", text: symbol }),
        h("span", { class: "watch-missing", text: "no data" }),
        removeButton(symbol),
      ));
      continue;
    }
    const dir = dirOf(q.change_pct);
    const open = h("button", {
      type: "button", class: `watch-open${flashClass(q)}`,
      onClick: () => ctx.openDrawer(symbol),
      "aria-label": `${q.name}: ${fmtLevel(q.price, q.unit)}, ${fmtPct(q.change_pct)}. Open chart.`,
    },
      h("span", { class: "watch-id" },
        h("span", { class: "watch-name", text: q.name }),
        h("span", { class: "watch-symbol", text: symbol.replace("-USD", "") }),
      ),
      sparkline(q.spark, { width: 64, height: 26, dir }),
      h("span", { class: "watch-num" },
        h("span", { class: "watch-price", text: fmtLevel(q.price, q.unit) }),
        deltaPill(q.change_pct),
      ),
    );
    if (q.blurb) attachTip(open, () => tipContent(q.name, q.blurb));
    list.append(h("div", { class: "watch-row" }, open, removeButton(symbol)));
  }
  if (!symbols.length) {
    list.append(h("div", { class: "empty-note", text: "Your watchlist is empty. Search below to add a ticker." }));
  }

  function removeButton(symbol) {
    return h("button", {
      type: "button", class: "watch-remove", title: `Remove ${symbol}`,
      "aria-label": `Remove ${symbol} from watchlist`, text: "×",
      onClick: () => ctx.setWatch(tab, symbols.filter(sym => sym !== symbol)),
    });
  }

  // --- add a ticker ---
  const results = h("div", { class: "search-results", hidden: true, role: "listbox" });
  const input = h("input", {
    type: "search", class: "search-input", autocomplete: "off", spellcheck: false,
    maxLength: 40, "aria-label": "Search for a company or ticker to add",
    placeholder: tab === "crypto" ? "Add a coin (e.g. litecoin)" : "Add a stock (e.g. tesla, KO)",
  });

  function add(symbol) {
    if (symbols.includes(symbol)) {
      toast(`${symbol} is already on your watchlist.`);
    } else if (symbols.length >= ctx.maxWatch) {
      toast(`A watchlist holds up to ${ctx.maxWatch} tickers.`, "warn");
    } else {
      ctx.setWatch(tab, [...symbols, symbol]);
    }
    input.value = "";
    results.hidden = true;
  }

  let searchSeq = 0;
  const runSearch = debounce(async () => {
    const text = input.value.trim();
    const seq = ++searchSeq;
    if (text.length < 1) { results.hidden = true; return; }
    try {
      const data = await getJSON(`/api/search?q=${encodeURIComponent(text)}`);
      if (seq !== searchSeq) return;
      clear(results);
      const found = (data.results || []).filter(r =>
        tab === "crypto" ? r.type === "Cryptocurrency" : r.type !== "Cryptocurrency");
      if (!found.length) {
        results.append(h("div", { class: "search-empty", text: "No matches." }));
      }
      for (const r of found) {
        results.append(h("button", {
          type: "button", class: "search-item", role: "option",
          onClick: () => add(r.symbol),
        },
          h("span", { class: "search-symbol", text: r.symbol }),
          h("span", { class: "search-name", text: r.name }),
          h("span", { class: "search-meta", text: [r.type, r.exchange].filter(Boolean).join(" · ") }),
        ));
      }
      results.hidden = false;
    } catch {
      if (seq === searchSeq) results.hidden = true;
    }
  }, 260);

  input.addEventListener("input", runSearch);
  input.addEventListener("keydown", event => {
    if (event.key === "Enter") {
      const first = results.querySelector(".search-item");
      if (first && !results.hidden) first.click();
    } else if (event.key === "Escape") {
      results.hidden = true;
      input.blur();
    }
  });
  input.addEventListener("blur", () => setTimeout(() => { results.hidden = true; }, 180));

  const isDefault = JSON.stringify(symbols) === JSON.stringify(ctx.defaultWatch(tab));
  return card("Your watchlist", {
    hint: "Saved in this browser. Click a row for its chart.",
    className: "watch-card",
    controls: isDefault ? null : h("button", {
      type: "button", class: "link-btn", text: "Reset",
      onClick: () => ctx.setWatch(tab, ctx.defaultWatch(tab)),
    }),
  }, list, h("div", { class: "search-box" }, input, results));
}

// ---------------------------------------------------------------------
// Stocks
// ---------------------------------------------------------------------
const VIX_ZONES = [
  { to: 15, label: "Calm", tone: "good",
    note: "Traders expect small day-to-day moves. Markets feel relaxed." },
  { to: 20, label: "Cautious", tone: "ok",
    note: "A normal, slightly watchful level. Daily swings should be ordinary in size." },
  { to: 30, label: "Uneasy", tone: "warn",
    note: "Traders are paying up for protection. Expect bigger, choppier daily moves." },
  { to: 40, label: "Fearful", tone: "bad",
    note: "High alarm. Large swings in both directions are likely." },
];

function pick(data, group) {
  return (data.groups[group] || []).map(sym => data.quotes[sym]).filter(Boolean);
}

function renderStocks(root, data, ctx) {
  const view = store.get("sectorView", "map");
  const periodId = store.get("sectorPeriod", "day");
  const period = PERIODS.stocks.find(p => p.id === periodId) || PERIODS.stocks[0];

  const tiles = h("div", { class: "tiles" }, pick(data, "indices").map(q => heroTile(q, ctx)));

  const sectors = pick(data, "sectors");
  const stats = data.sector_stats || {};
  const up = sectors.filter(q => (q[period.field] ?? 0) > 0).length;
  const sectorCard = card("Sectors", {
    hint: `${up} of ${sectors.length} rose (${period.label}). Green is up, red is down; stronger color means a bigger move.`,
    controls: [
      segmented(PERIODS.stocks, period.id, id => { store.set("sectorPeriod", id); ctx.rerender(); }, "Time period"),
      segmented([{ id: "map", label: "Map" }, { id: "bars", label: "Bars" }], view,
        id => { store.set("sectorView", id); ctx.rerender(); }, "Chart style"),
    ],
  },
    view === "bars" ? barList(sectors, period, ctx) : heatGrid(sectors, period, ctx),
    period.id === "day" && stats.pattern
      ? h("p", { class: "card-note" }, h("strong", { text: "Reading: " }), stats.pattern + ".")
      : null,
  );

  const vix = data.quotes["^VIX"];
  let moodCard = null;
  if (vix) {
    const dial = gauge({
      value: vix.price, min: 10, max: 40, zones: VIX_ZONES,
      readout: vix.price.toFixed(2), caption: "VIX, the “fear gauge”",
    });
    const dir = dirOf(vix.change_pct);
    moodCard = card("Investor mood", { hint: "How big a swing traders expect in the S&P 500", className: "mood-card" },
      h("button", {
        type: "button", class: "gauge-button", onClick: () => ctx.openDrawer("^VIX"),
        "aria-label": "Open the VIX chart",
      }, dial.node),
      h("div", { class: `mood-line tone-${dial.zone.tone}` },
        h("strong", { text: dial.zone.label }),
        h("span", { class: `delta ${dir === "up" ? "down" : dir === "down" ? "up" : "flat"}` },
          arrowOf(dir), " ", fmtPct(vix.change_pct), " today"),
      ),
      h("p", { class: "card-note", text: dial.zone.note }),
    );
  }

  const macroCard = card("Macro backdrop", { hint: "Forces that push on stock prices" },
    h("div", { class: "minis" }, pick(data, "macro").map(q => miniTile(q, ctx))),
  );

  root.replaceChildren(
    tiles,
    h("div", { class: "board-grid" },
      h("div", { class: "board-col" }, sectorCard, macroCard),
      h("div", { class: "board-col" }, moodCard, watchlistCard("stocks", data, ctx)),
    ),
  );
}

// ---------------------------------------------------------------------
// Crypto
// ---------------------------------------------------------------------
const FNG_ZONES = [
  { to: 25, label: "Extreme fear", tone: "bad",
    note: "Investors are very worried and many are selling. Prices are often depressed in this zone." },
  { to: 45, label: "Fear", tone: "warn",
    note: "The mood is nervous. Buyers are hesitant." },
  { to: 55, label: "Neutral", tone: "ok",
    note: "Neither fear nor greed is in control." },
  { to: 75, label: "Greed", tone: "good",
    note: "Confidence is high and money is flowing in." },
  { to: 100, label: "Extreme greed", tone: "hot",
    note: "Euphoria. Markets can be overheated when everyone is this confident." },
];

function renderCrypto(root, data, ctx) {
  const periodId = store.get("coinPeriod", "day");
  const period = PERIODS.crypto.find(p => p.id === periodId) || PERIODS.crypto[0];
  const majors = pick(data, "crypto_majors");
  const alts = pick(data, "crypto_alts");

  let fngCard = null;
  if (data.fng) {
    const dial = gauge({
      value: data.fng.value, min: 0, max: 100, zones: FNG_ZONES,
      readout: String(data.fng.value), caption: "Crypto Fear & Greed Index",
    });
    const change = data.fng.previous == null ? null : data.fng.value - data.fng.previous;
    fngCard = card("Market mood", { hint: "0 is extreme fear, 100 is extreme greed", className: "mood-card" },
      dial.node,
      h("div", { class: `mood-line tone-${dial.zone.tone}` },
        h("strong", { text: dial.zone.label }),
        change == null ? null : h("span", { class: "muted", text:
          change === 0 ? "unchanged from yesterday" : `${fmtSigned(change, 0)} from yesterday` }),
      ),
      h("p", { class: "card-note", text: dial.zone.note }),
    );
  }

  const stats = data.coin_stats || {};
  const up = [...majors, ...alts].filter(q => (q[period.field] ?? 0) > 0).length;
  const total = majors.length + alts.length;
  let reading = null;
  if (period.id === "day" && stats.alts_vs_btc != null) {
    reading = Math.abs(stats.alts_vs_btc) < 0.5
      ? "Smaller coins are moving roughly in line with Bitcoin."
      : stats.alts_vs_btc > 0
        ? "Smaller coins are beating Bitcoin, which usually means traders are taking more risk."
        : "Smaller coins are lagging Bitcoin, which usually means traders are being cautious.";
  }
  const coinCard = card("All tracked coins", {
    hint: `${up} of ${total} rose (${period.label}). Stronger color means a bigger move.`,
    controls: segmented(PERIODS.crypto, period.id,
      id => { store.set("coinPeriod", id); ctx.rerender(); }, "Time period"),
  },
    heatGrid([...majors, ...alts], period, ctx, { showPrice: true }),
    reading ? h("p", { class: "card-note" }, h("strong", { text: "Reading: " }), reading) : null,
  );

  root.replaceChildren(
    h("div", { class: "tiles tiles-crypto" },
      majors.map(q => heroTile(q, ctx, { big: true })), fngCard),
    h("div", { class: "board-grid" },
      h("div", { class: "board-col" }, coinCard),
      h("div", { class: "board-col" }, watchlistCard("crypto", data, ctx)),
    ),
  );
}

// ---------------------------------------------------------------------
// Kalshi
// ---------------------------------------------------------------------
function likelihood(pct) {
  if (pct <= 5) return "very unlikely";
  if (pct <= 20) return "unlikely";
  if (pct <= 40) return "less likely than not";
  if (pct <= 60) return "roughly a coin flip";
  if (pct <= 80) return "more likely than not";
  if (pct <= 95) return "likely";
  return "very likely";
}

function changeChip(change) {
  if (change == null || Math.abs(change) < 1) return null;
  const dir = dirOf(change);
  return h("span", { class: `delta ${dir}`, title: "Change in the last 24 hours" },
    h("span", { class: "delta-arrow", "aria-hidden": "true", text: arrowOf(dir) }),
    `${Math.abs(change).toFixed(0)} pts`);
}

function probRow(label, outcome, lead) {
  return h("div", { class: "prob-row" + (lead ? " lead" : "") },
    h("span", { class: "prob-label", text: label }),
    h("span", { class: "prob-track" },
      h("span", { class: "prob-fill", style: { width: `${Math.max(outcome.pct, 1)}%` } })),
    h("span", { class: "prob-value", text: `${outcome.pct.toFixed(0)}%` }),
    changeChip(outcome.change),
  );
}

function kalshiLink(series) {
  if (!/^[A-Za-z0-9]{2,40}$/.test(series || "")) return null;
  return externalLink(`https://kalshi.com/markets/${series.toLowerCase()}`,
    { class: "ext-link" }, "View on Kalshi ↗");
}

function eventCard(event) {
  const closes = event.close_ts
    ? new Date(event.close_ts * 1000).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })
    : null;
  const lead = event.outcomes[0];
  const body = event.binary
    ? [
        probRow("Yes", lead, true),
        h("p", { class: "event-read" },
          `Traders see this as ${likelihood(lead.pct)}: about a ${lead.pct.toFixed(0)}% chance.`),
      ]
    : [
        ...event.outcomes.map((o, i) => probRow(o.label || "Outcome", o, i === 0)),
        event.outcome_count > event.outcomes.length
          ? h("p", { class: "event-more", text: `+ ${event.outcome_count - event.outcomes.length} more outcomes` })
          : null,
      ];
  return h("article", { class: "event", id: `event-${event.id}`, dataset: { event: event.id } },
    h("div", { class: "event-top" },
      h("span", { class: "tag", text: event.category }),
      h("span", { class: "event-vol", title: "Contracts traded in the last 24 hours",
        text: `${fmtCompact(event.volume_24h)} traded` }),
    ),
    h("h4", { class: "event-title", text: event.title }),
    ...body,
    h("div", { class: "event-foot" },
      closes ? h("span", { class: "muted", text: `Closes ${closes}` }) : null,
      kalshiLink(event.series),
    ),
  );
}

function oddsExplainer() {
  const price = h("strong", { class: "odds-price" });
  const chance = h("strong", {});
  const win = h("strong", { class: "up" });
  const lose = h("strong", { class: "down" });
  const words = h("em", {});
  const slider = h("input", {
    type: "range", min: 1, max: 99, value: store.get("oddsDemo", 62), class: "odds-slider",
    "aria-label": "Contract price in cents",
  });
  function update() {
    const cents = Number(slider.value);
    price.textContent = `${cents}¢`;
    chance.textContent = `${cents}%`;
    win.textContent = `+${100 - cents}¢`;
    lose.textContent = `−${cents}¢`;
    words.textContent = likelihood(cents);
    slider.style.setProperty("--fill", `${cents}%`);
    store.set("oddsDemo", cents);
  }
  slider.addEventListener("input", update);
  update();
  return card("How to read these odds", {
    hint: "Each contract pays $1 if the answer is yes, and $0 if it is no.",
    className: "odds-card",
  },
    h("div", { class: "odds-demo" },
      slider,
      h("p", { class: "odds-text" },
        "A “yes” contract priced at ", price, " means traders put the chance at about ",
        chance, " (", words, "). Buy at that price and you make ", win,
        " per contract if it happens, or lose ", lose, " if it does not."),
    ),
    h("p", { class: "card-note", text:
      "Odds are opinions backed by money, not facts. Thinly traded markets can be badly wrong." }),
  );
}

const kalshiState = { category: "All", sort: "volume", query: "", shown: 10 };

const KALSHI_SORTS = [
  { id: "volume", label: "Most traded" },
  { id: "move", label: "Biggest move" },
  { id: "close", label: "Closest call" },
  { id: "soon", label: "Closing soonest" },
];

function sortEvents(events, sort) {
  const lead = e => e.outcomes[0];
  const list = [...events];
  if (sort === "move") {
    const move = e => Math.max(...e.outcomes.map(o => Math.abs(o.change ?? 0)));
    list.sort((a, b) => move(b) - move(a));
  } else if (sort === "close") {
    list.sort((a, b) => Math.abs(lead(a).pct - 50) - Math.abs(lead(b).pct - 50));
  } else if (sort === "soon") {
    list.sort((a, b) => (a.close_ts ?? 9e12) - (b.close_ts ?? 9e12));
  } else {
    list.sort((a, b) => b.volume_24h - a.volume_24h);
  }
  return list;
}

function renderKalshi(root, data, ctx) {
  const snap = data.snapshot;
  if (!snap) {
    root.replaceChildren(h("div", { class: "empty-state" },
      h("div", { class: "loader" }),
      h("div", { text: "Scanning Kalshi's open markets…" }),
      h("div", { class: "hint", text: "The first scan reads about 9,000 questions and takes around 15 seconds." }),
    ));
    return;
  }

  const categories = ["All", ...snap.categories.map(c => c.name)];
  if (!categories.includes(kalshiState.category)) kalshiState.category = "All";

  const listEl = h("div", { class: "events" });
  const countEl = h("span", { class: "muted" });
  const moreBtn = h("button", { type: "button", class: "btn ghost", text: "Show more",
    onClick: () => { kalshiState.shown += 10; fill(); } });

  function fill() {
    const q = kalshiState.query.toLowerCase();
    let events = snap.events.filter(e =>
      (kalshiState.category === "All" || e.category === kalshiState.category) &&
      (!q || e.title.toLowerCase().includes(q) ||
        e.outcomes.some(o => (o.label || "").toLowerCase().includes(q))));
    events = sortEvents(events, kalshiState.sort);
    clear(listEl);
    if (!events.length) {
      listEl.append(h("div", { class: "empty-note", text: "No questions match that filter." }));
    }
    for (const event of events.slice(0, kalshiState.shown)) listEl.append(eventCard(event));
    countEl.textContent = `${Math.min(kalshiState.shown, events.length)} of ${events.length} questions`;
    moreBtn.hidden = events.length <= kalshiState.shown;
  }

  const chips = h("div", { class: "chips-row", role: "group", "aria-label": "Filter by theme" },
    categories.map(name => h("button", {
      type: "button", class: "chip-btn" + (name === kalshiState.category ? " on" : ""),
      "aria-pressed": String(name === kalshiState.category), text: name,
      onClick: () => { kalshiState.category = name; kalshiState.shown = 10; ctx.rerender(); },
    })),
  );
  const sortSelect = h("select", { class: "select", "aria-label": "Sort questions",
    onChange: event => { kalshiState.sort = event.target.value; kalshiState.shown = 10; fill(); } },
    KALSHI_SORTS.map(opt => h("option", { value: opt.id, text: opt.label, selected: opt.id === kalshiState.sort })),
  );
  const searchInput = h("input", {
    type: "search", class: "search-input", placeholder: "Search questions or names",
    value: kalshiState.query, maxLength: 60, "aria-label": "Search prediction markets",
    onInput: debounce(event => { kalshiState.query = event.target.value.trim(); kalshiState.shown = 10; fill(); }, 160),
  });

  const filters = h("div", { class: "filters" }, chips,
    h("div", { class: "filters-right" }, searchInput, sortSelect));

  // Movers
  const movers = h("div", { class: "mover-list" });
  for (const mv of snap.movers.slice(0, 8)) {
    const dir = dirOf(mv.change);
    movers.append(h("button", {
      type: "button", class: "mover",
      onClick: () => {
        kalshiState.category = "All";
        kalshiState.query = (mv.label || mv.title).slice(0, 60);
        kalshiState.shown = 10;
        ctx.rerender();
        requestAnimationFrame(() => {
          document.querySelector(`[data-event="${CSS.escape(mv.event_id)}"]`)
            ?.scrollIntoView({ behavior: "smooth", block: "center" });
        });
      },
    },
      h("span", { class: "mover-text" },
        h("span", { class: "mover-label", text: mv.label || mv.title }),
        mv.label ? h("span", { class: "mover-title", text: mv.title }) : null,
      ),
      h("span", { class: "mover-nums" },
        h("span", { class: "mover-path", text: `${mv.prev_pct.toFixed(0)}% → ${mv.pct.toFixed(0)}%` }),
        h("span", { class: `delta ${dir}` },
          h("span", { class: "delta-arrow", "aria-hidden": "true", text: arrowOf(dir) }),
          `${Math.abs(mv.change).toFixed(0)} pts`),
      ),
    ));
  }
  if (!snap.movers.length) {
    movers.append(h("div", { class: "empty-note", text: "No actively traded market moved much in the last 24 hours." }));
  }

  // Themes
  const themes = h("div", { class: "bars themes" });
  const maxShare = Math.max(...snap.categories.map(c => c.share_pct), 1);
  for (const cat of snap.categories.slice(0, 8)) {
    themes.append(h("button", {
      type: "button", class: "bar-row",
      onClick: () => { kalshiState.category = cat.name; kalshiState.shown = 10; ctx.rerender(); },
      "aria-label": `${cat.name}: ${cat.share_pct}% of trading. Filter to this theme.`,
    },
      h("span", { class: "bar-label", text: cat.name }),
      h("span", { class: "bar-track left" },
        h("span", { class: "bar-fill accent", style: { width: `${(cat.share_pct / maxShare) * 100}%` } })),
      h("span", { class: "bar-value", text: `${cat.share_pct.toFixed(0)}%` }),
    ));
  }

  const totals = snap.totals || {};
  root.replaceChildren(
    h("div", { class: "kalshi-stats" },
      statBlock(fmtCompact(totals.volume_24h), "contracts traded in 24h"),
      statBlock(fmtCompact(totals.active_events), "questions with trading"),
      statBlock(fmtCompact(totals.markets_scanned), "outcomes scanned"),
    ),
    h("div", { class: "board-grid kalshi-grid" },
      h("div", { class: "board-col" },
        card("Explore the markets", { hint: "Every question below is live money on a yes-or-no outcome." },
          filters, listEl,
          h("div", { class: "events-foot" }, countEl, moreBtn)),
      ),
      h("div", { class: "board-col" },
        oddsExplainer(),
        card("Biggest shifts in odds", { hint: "Last 24 hours, actively traded outcomes only" }, movers),
        card("Where the trading is", { hint: "Share of contracts traded, by theme. Click to filter." }, themes),
      ),
    ),
  );
  fill();
}

function statBlock(value, label) {
  return h("div", { class: "stat" },
    h("div", { class: "stat-value", text: value }),
    h("div", { class: "stat-label", text: label }),
  );
}

// ---------------------------------------------------------------------
export function renderBoard(tab, root, data, ctx) {
  if (!data) return;
  try {
    if (tab === "stocks") renderStocks(root, data, ctx);
    else if (tab === "crypto") renderCrypto(root, data, ctx);
    else renderKalshi(root, data, ctx);
  } catch (err) {
    console.error("board render failed", err);
    root.replaceChildren(h("div", { class: "error-banner", text: "This panel could not be drawn. Try refreshing the page." }));
  }
}

export function boardSkeleton(root) {
  root.replaceChildren(
    h("div", { class: "tiles" }, [0, 1, 2, 3].map(() => h("div", { class: "tile skeleton" }))),
    h("div", { class: "board-grid" },
      h("div", { class: "board-col" }, h("div", { class: "card skeleton tall" })),
      h("div", { class: "board-col" }, h("div", { class: "card skeleton tall" })),
    ),
  );
}
