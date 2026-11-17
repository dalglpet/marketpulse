// Small DOM and formatting helpers.
//
// Everything on the page is built with these instead of innerHTML, so text
// from the model, the news, or Kalshi is always inserted as plain text and
// can never run as HTML or script.

const SVG_NS = "http://www.w3.org/2000/svg";

function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child == null || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

/** Create an HTML element: h("div", {class: "x", onClick: fn}, child, "text") */
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key === "text") el.textContent = value;
    else if (key === "dataset") Object.assign(el.dataset, value);
    else if (key === "style") {
      for (const [prop, v] of Object.entries(value)) el.style.setProperty(prop, v);
    } else if (key.startsWith("on") && typeof value === "function") {
      el.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key.includes("-") || key === "role" || key === "for") {
      el.setAttribute(key, value === true ? "" : value);
    } else {
      try { el[key] = value; } catch { el.setAttribute(key, value); }
    }
  }
  return append(el, children);
}

/** Create an SVG element. */
export function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value == null || value === false) continue;
    if (key === "text") el.textContent = value;
    else el.setAttribute(key, value);
  }
  return append(el, children);
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export function $(selector, root = document) {
  return root.querySelector(selector);
}

/** Only http(s) links are ever rendered. */
export function safeUrl(url) {
  return typeof url === "string" && /^https?:\/\//i.test(url) ? url : null;
}

export function externalLink(url, props, ...children) {
  const href = safeUrl(url);
  if (!href) return h("span", props, ...children);
  return h("a", { ...props, href, target: "_blank", rel: "noopener noreferrer" }, ...children);
}

// ---------- formatting ----------
const MINUS = "−";

export function fmtNumber(value, digits = 2) {
  if (value == null || Number.isNaN(value)) return "—";
  return value.toLocaleString("en-US", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
}

export function fmtMoney(value) {
  if (value == null || Number.isNaN(value)) return "—";
  const mag = Math.abs(value);
  if (mag >= 10000) return "$" + fmtNumber(value, 0);
  if (mag >= 1) return "$" + fmtNumber(value, 2);
  if (mag >= 0.01) return "$" + value.toFixed(4);
  return "$" + value.toFixed(6);
}

/** A price in the unit of its asset (dollars, index points, or a yield). */
export function fmtLevel(value, unit) {
  if (value == null || Number.isNaN(value)) return "—";
  if (unit === "percent") return value.toFixed(2) + "%";
  if (unit === "usd") return fmtMoney(value);
  return fmtNumber(value, 2);
}

export function fmtPct(pct, digits = 2) {
  if (pct == null || Number.isNaN(pct)) return "—";
  const sign = pct > 0 ? "+" : pct < 0 ? MINUS : "";
  return `${sign}${Math.abs(pct).toFixed(digits)}%`;
}

export function fmtSigned(value, digits = 2) {
  if (value == null || Number.isNaN(value)) return "—";
  const sign = value > 0 ? "+" : value < 0 ? MINUS : "";
  return sign + fmtNumber(Math.abs(value), digits);
}

export function fmtCompact(n) {
  if (n == null || Number.isNaN(n)) return "—";
  const abs = Math.abs(n);
  if (abs >= 1e12) return (n / 1e12).toFixed(2) + "T";
  if (abs >= 1e9) return (n / 1e9).toFixed(2) + "B";
  if (abs >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (abs >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return fmtNumber(n, 0);
}

export function dirOf(value) {
  if (value == null || Math.abs(value) < 0.005) return "flat";
  return value > 0 ? "up" : "down";
}

export function arrowOf(dir) {
  return dir === "up" ? "▲" : dir === "down" ? "▼" : "◆";
}

export function timeAgo(seconds) {
  if (seconds == null) return "";
  if (seconds < 50) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} hr ago`;
  return `${Math.round(seconds / 86400)} d ago`;
}

export function countdown(seconds) {
  if (seconds <= 0) return "now";
  const d = Math.floor(seconds / 86400);
  const hrs = Math.floor((seconds % 86400) / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  if (d > 0) return `${d}d ${hrs}h`;
  if (hrs > 0) return `${hrs}h ${String(mins).padStart(2, "0")}m`;
  return `${Math.max(mins, 1)}m`;
}

export function debounce(fn, ms) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

// ---------- local storage (never trusted: always validated on read) ----------
export const store = {
  get(key, fallback) {
    try {
      const raw = localStorage.getItem("mp:" + key);
      return raw == null ? fallback : JSON.parse(raw);
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try { localStorage.setItem("mp:" + key, JSON.stringify(value)); } catch { /* private mode */ }
  },
};
