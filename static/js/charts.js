// Charts, drawn as plain SVG with no library.
//
//   sparkline()   tiny 30-point trend used in tiles and the watchlist
//   lineChart()   the interactive price chart in the detail drawer
//   gauge()       the VIX / Fear & Greed dial
//
// Colors come from CSS classes (see "Charts" in style.css) so the theme
// lives in one place.

import { h, s, clear, fmtLevel, fmtPct, dirOf } from "./dom.js";

let uid = 0;

// ---------------------------------------------------------------------
// Sparkline
// ---------------------------------------------------------------------
export function sparkline(values, { width = 120, height = 36, dir = "flat" } = {}) {
  const pts = (values || []).filter(v => v != null);
  const svg = s("svg", {
    class: "spark", viewBox: `0 0 ${width} ${height}`, width, height,
    "aria-hidden": "true", preserveAspectRatio: "none",
  });
  if (pts.length < 2) return svg;

  const pad = 4;
  const min = Math.min(...pts);
  const max = Math.max(...pts);
  const span = max - min || 1;
  const x = i => pad + (i / (pts.length - 1)) * (width - pad * 2);
  const y = v => pad + (1 - (v - min) / span) * (height - pad * 2);

  const line = pts.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  const area = `${line}L${x(pts.length - 1).toFixed(1)},${height}L${x(0).toFixed(1)},${height}Z`;
  const gradId = `spark-grad-${++uid}`;

  svg.append(
    s("defs", {},
      s("linearGradient", { id: gradId, x1: 0, y1: 0, x2: 0, y2: 1 },
        s("stop", { offset: "0%", class: "spark-stop-top" }),
        s("stop", { offset: "100%", class: "spark-stop-bottom" }),
      ),
    ),
    s("path", { d: area, fill: `url(#${gradId})`, stroke: "none" }),
    s("path", { d: line, class: "spark-line", fill: "none" }),
    s("circle", {
      cx: x(pts.length - 1).toFixed(1), cy: y(pts[pts.length - 1]).toFixed(1),
      r: 3, class: `spark-dot ${dir}`,
    }),
  );
  return svg;
}

// ---------------------------------------------------------------------
// Interactive line chart
// ---------------------------------------------------------------------
function niceTicks(min, max, count = 4) {
  const span = max - min;
  if (span <= 0) return [min];
  const rough = span / count;
  const mag = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(st => span / st <= count + 1) || rough;
  const ticks = [];
  for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-6; v += step) ticks.push(v);
  return ticks;
}

function axisValue(value, unit) {
  if (unit === "percent") return value.toFixed(2) + "%";
  const abs = Math.abs(value);
  const prefix = unit === "usd" ? "$" : "";
  if (abs >= 10000) return prefix + (value / 1000).toFixed(abs >= 100000 ? 0 : 1) + "K";
  if (abs >= 100) return prefix + value.toFixed(0);
  if (abs >= 1) return prefix + value.toFixed(2);
  return prefix + value.toPrecision(3);
}

function timeLabel(ms, range, long = false) {
  const d = new Date(ms);
  const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const day = d.toLocaleDateString([], { month: "short", day: "numeric" });
  if (range === "1d") return long ? `${day}, ${time}` : time;
  if (range === "1w") {
    return long ? `${d.toLocaleDateString([], { weekday: "short" })} ${day}, ${time}`
      : d.toLocaleDateString([], { weekday: "short" });
  }
  if (range === "1m") return long ? `${day}, ${time}` : day;
  if (range === "5y") {
    return long ? d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })
      : String(d.getFullYear());
  }
  return long ? d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })
    : d.toLocaleDateString([], { month: "short" });
}

/**
 * Render an interactive price chart into `container`.
 * data: { points: [[ms, value]...], baseline, unit, range, name }
 */
export function lineChart(container, data) {
  clear(container);
  const points = data.points || [];
  if (points.length < 2) {
    container.append(h("div", { class: "chart-empty", text: "No chart data for this range." }));
    return;
  }

  const width = Math.max(container.clientWidth || 0, 300);
  const height = 250;
  const m = { top: 14, right: 58, bottom: 26, left: 6 };
  const innerW = width - m.left - m.right;
  const innerH = height - m.top - m.bottom;

  const values = points.map(p => p[1]);
  const baseline = data.baseline;
  let min = Math.min(...values);
  let max = Math.max(...values);
  const showBaseline = data.range === "1d" && baseline != null;
  if (showBaseline) {
    min = Math.min(min, baseline);
    max = Math.max(max, baseline);
  }
  const padY = (max - min || Math.abs(max) * 0.01 || 1) * 0.08;
  min -= padY;
  max += padY;

  const x = i => m.left + (i / (points.length - 1)) * innerW;
  const y = v => m.top + (1 - (v - min) / (max - min)) * innerH;

  const last = values[values.length - 1];
  const dir = dirOf(last - (baseline ?? values[0]));
  const gradId = `chart-grad-${++uid}`;

  const svg = s("svg", {
    class: `chart-svg ${dir}`, viewBox: `0 0 ${width} ${height}`, width, height,
    role: "img",
    "aria-label": `${data.name} price chart. ${fmtLevel(values[0], data.unit)} to ` +
      `${fmtLevel(last, data.unit)}, ${fmtPct(data.change_pct)} over this range.`,
  });

  svg.append(s("defs", {},
    s("linearGradient", { id: gradId, x1: 0, y1: 0, x2: 0, y2: 1 },
      s("stop", { offset: "0%", class: "chart-stop-top" }),
      s("stop", { offset: "100%", class: "chart-stop-bottom" }),
    ),
  ));

  // Horizontal gridlines with value labels on the right.
  for (const tick of niceTicks(min + padY, max - padY, 4)) {
    svg.append(
      s("line", { x1: m.left, x2: m.left + innerW, y1: y(tick), y2: y(tick), class: "chart-grid" }),
      s("text", { x: width - m.right + 8, y: y(tick) + 4, class: "chart-axis", text: axisValue(tick, data.unit) }),
    );
  }

  // Time labels along the bottom, skipping repeats.
  const xTickCount = Math.min(5, points.length);
  let previousLabel = "";
  for (let k = 0; k < xTickCount; k++) {
    const i = Math.round((k / (xTickCount - 1)) * (points.length - 1));
    const label = timeLabel(points[i][0], data.range);
    if (label === previousLabel) continue;
    previousLabel = label;
    svg.append(s("text", {
      x: x(i), y: height - 6, class: "chart-axis",
      "text-anchor": k === 0 ? "start" : k === xTickCount - 1 ? "end" : "middle",
      text: label,
    }));
  }

  if (showBaseline) {
    svg.append(
      s("line", { x1: m.left, x2: m.left + innerW, y1: y(baseline), y2: y(baseline), class: "chart-baseline" }),
      s("text", { x: m.left + 4, y: y(baseline) - 5, class: "chart-axis chart-baseline-label", text: "Previous close" }),
    );
  }

  const line = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p[1]).toFixed(1)}`).join("");
  const floor = m.top + innerH;
  svg.append(
    s("path", { d: `${line}L${x(points.length - 1).toFixed(1)},${floor}L${x(0).toFixed(1)},${floor}Z`, fill: `url(#${gradId})` }),
    s("path", { d: line, class: "chart-line", fill: "none" }),
    s("circle", { cx: x(points.length - 1), cy: y(last), r: 4, class: "chart-dot" }),
  );

  // Hover layer: a crosshair that snaps to the nearest point.
  const crossLine = s("line", { y1: m.top, y2: floor, class: "chart-cross", visibility: "hidden" });
  const crossDot = s("circle", { r: 4.5, class: "chart-dot chart-cross-dot", visibility: "hidden" });
  const hit = s("rect", { x: m.left, y: m.top, width: innerW, height: innerH, fill: "transparent" });
  svg.append(crossLine, crossDot, hit);

  const tipValue = h("div", { class: "chart-tip-value" });
  const tipDelta = h("div", { class: "chart-tip-delta" });
  const tipTime = h("div", { class: "chart-tip-time" });
  const tip = h("div", { class: "chart-tip", hidden: true }, tipValue, tipDelta, tipTime);

  let active = -1;
  function show(i) {
    i = Math.max(0, Math.min(points.length - 1, i));
    active = i;
    const [ms, value] = points[i];
    const px = x(i);
    crossLine.setAttribute("x1", px);
    crossLine.setAttribute("x2", px);
    crossLine.setAttribute("visibility", "visible");
    crossDot.setAttribute("cx", px);
    crossDot.setAttribute("cy", y(value));
    crossDot.setAttribute("visibility", "visible");

    const base = baseline ?? values[0];
    const pct = base ? ((value - base) / base) * 100 : 0;
    tipValue.textContent = fmtLevel(value, data.unit);
    tipDelta.textContent = `${fmtPct(pct)} vs ${showBaseline ? "prev close" : "start"}`;
    tipDelta.className = `chart-tip-delta ${dirOf(pct)}`;
    tipTime.textContent = timeLabel(ms, data.range, true);
    tip.hidden = false;
    const tipW = tip.offsetWidth || 130;
    const left = Math.max(4, Math.min(width - tipW - 4, px - tipW / 2));
    tip.style.setProperty("left", `${left}px`);
  }
  function hide() {
    active = -1;
    crossLine.setAttribute("visibility", "hidden");
    crossDot.setAttribute("visibility", "hidden");
    tip.hidden = true;
  }
  function fromPointer(event) {
    const box = svg.getBoundingClientRect();
    const scale = width / (box.width || width);
    const px = (event.clientX - box.left) * scale;
    show(Math.round(((px - m.left) / innerW) * (points.length - 1)));
  }
  hit.addEventListener("pointermove", fromPointer);
  hit.addEventListener("pointerdown", fromPointer);
  hit.addEventListener("pointerleave", hide);

  const wrap = h("div", {
    class: "chart-wrap", tabIndex: 0,
    "aria-label": "Price chart. Use the left and right arrow keys to read values.",
    onKeydown: event => {
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        const step = Math.max(1, Math.round(points.length / 60));
        const start = active < 0 ? points.length - 1 : active;
        show(start + (event.key === "ArrowRight" ? step : -step));
      } else if (event.key === "Escape") {
        hide();
      }
    },
    onBlur: hide,
  }, svg, tip);
  container.append(wrap);
}

// ---------------------------------------------------------------------
// Gauge (half-circle dial with a needle)
// ---------------------------------------------------------------------
function polar(cx, cy, r, deg) {
  const rad = (deg * Math.PI) / 180;
  return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)];
}

function arcPath(cx, cy, r, startDeg, endDeg) {
  const [x1, y1] = polar(cx, cy, r, startDeg);
  const [x2, y2] = polar(cx, cy, r, endDeg);
  const large = Math.abs(endDeg - startDeg) > 180 ? 1 : 0;
  return `M${x1.toFixed(2)},${y1.toFixed(2)}A${r},${r} 0 ${large} 1 ${x2.toFixed(2)},${y2.toFixed(2)}`;
}

/**
 * zones: [{ to: number, label: string, tone: "good"|"ok"|"warn"|"bad" }]
 * in ascending order of `to`; the last zone's `to` should equal `max`.
 */
export function gauge({ value, min, max, zones, readout, caption }) {
  const W = 220, H = 128, cx = 110, cy = 112, r = 88;
  const clamp = Math.max(min, Math.min(max, value));
  const toDeg = v => 180 + ((v - min) / (max - min)) * 180;

  const svg = s("svg", { class: "gauge-svg", viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": `${caption}: ${readout}` });

  let from = min;
  let activeZone = zones[zones.length - 1];
  for (const zone of zones) {
    if (clamp <= zone.to && clamp >= from) activeZone = zone;
    from = zone.to;
  }
  from = min;
  for (const zone of zones) {
    const gap = 1.6;
    const a0 = toDeg(from) + (from === min ? 0 : gap);
    const a1 = toDeg(zone.to) - (zone.to === max ? 0 : gap);
    svg.append(s("path", {
      d: arcPath(cx, cy, r, a0, a1),
      class: `gauge-zone tone-${zone.tone}${zone === activeZone ? " active" : ""}`,
      fill: "none",
    }));
    from = zone.to;
  }

  const needle = s("g", { class: "gauge-needle" },
    s("line", { x1: cx, y1: cy, x2: cx + r - 16, y2: cy, class: "gauge-needle-line" }),
    s("circle", { cx, cy, r: 6, class: "gauge-hub" }),
  );
  // Start at the left edge, then swing to the value (animated in CSS).
  needle.style.setProperty("transform-origin", `${cx}px ${cy}px`);
  needle.style.setProperty("transform", "rotate(180deg)");
  svg.append(needle);
  requestAnimationFrame(() => requestAnimationFrame(() => {
    needle.style.setProperty("transform", `rotate(${toDeg(clamp)}deg)`);
  }));

  const legend = h("div", { class: "gauge-legend" },
    zones.map(zone => h("span", {
      class: `gauge-legend-item tone-${zone.tone}${zone === activeZone ? " active" : ""}`,
      text: zone.label,
    })),
  );

  return {
    node: h("div", { class: "gauge" },
      svg,
      h("div", { class: "gauge-readout" },
        h("div", { class: `gauge-value tone-${activeZone.tone}`, text: readout }),
        h("div", { class: "gauge-caption", text: caption }),
      ),
      legend,
    ),
    zone: activeZone,
  };
}

// ---------------------------------------------------------------------
// Heat color (diverging: red <- neutral -> green)
// ---------------------------------------------------------------------
const HEAT_NEUTRAL = [30, 34, 43];
const HEAT_UP = [15, 138, 104];
const HEAT_DOWN = [190, 58, 62];

/** Background color for a % change; `full` is the move that saturates it. */
export function heatColor(pct, full = 2.5) {
  if (pct == null) return `rgb(${HEAT_NEUTRAL.join(",")})`;
  const t = Math.min(Math.abs(pct) / full, 1) ** 0.75;
  const pole = pct >= 0 ? HEAT_UP : HEAT_DOWN;
  const mix = HEAT_NEUTRAL.map((c, i) => Math.round(c + (pole[i] - c) * t));
  return `rgb(${mix.join(",")})`;
}
