// Shared UI pieces: tooltip, toasts, and glossary-term highlighting.

import { h, clear } from "./dom.js";

// ---------------------------------------------------------------------
// Tooltip (one floating element reused everywhere)
// ---------------------------------------------------------------------
const tipEl = h("div", { class: "tooltip", id: "tooltip", role: "tooltip", hidden: true });
let tipTarget = null;

export function mountUi() {
  document.body.append(tipEl, toastStack);
  document.addEventListener("scroll", hideTip, { passive: true, capture: true });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") hideTip();
  });
}

export function showTip(target, content) {
  tipTarget = target;
  clear(tipEl);
  tipEl.append(...(Array.isArray(content) ? content : [content]));
  tipEl.hidden = false;

  const box = target.getBoundingClientRect();
  const tipBox = tipEl.getBoundingClientRect();
  const margin = 10;
  let left = box.left + box.width / 2 - tipBox.width / 2;
  left = Math.max(margin, Math.min(window.innerWidth - tipBox.width - margin, left));
  let top = box.top - tipBox.height - 10;
  let below = false;
  if (top < margin) {
    top = box.bottom + 10;
    below = true;
  }
  tipEl.classList.toggle("below", below);
  tipEl.style.setProperty("left", `${left}px`);
  tipEl.style.setProperty("top", `${top}px`);
}

export function hideTip() {
  tipEl.hidden = true;
  tipTarget = null;
}

/** Give any element a tooltip on hover, focus and tap. */
export function attachTip(el, build) {
  const open = () => showTip(el, build());
  el.addEventListener("pointerenter", open);
  el.addEventListener("pointerleave", () => { if (tipTarget === el) hideTip(); });
  el.addEventListener("focus", open);
  el.addEventListener("blur", () => { if (tipTarget === el) hideTip(); });
  return el;
}

export function tipContent(title, body, footer) {
  return [
    title ? h("div", { class: "tooltip-title", text: title }) : null,
    body ? h("div", { class: "tooltip-body", text: body }) : null,
    footer ? h("div", { class: "tooltip-foot", text: footer }) : null,
  ].filter(Boolean);
}

// ---------------------------------------------------------------------
// Toasts
// ---------------------------------------------------------------------
const toastStack = h("div", { class: "toast-stack", "aria-live": "polite" });

export function toast(message, tone = "info") {
  const el = h("div", { class: `toast ${tone}`, text: message });
  toastStack.append(el);
  setTimeout(() => el.classList.add("leaving"), 4200);
  setTimeout(() => el.remove(), 4700);
}

// ---------------------------------------------------------------------
// Glossary
// ---------------------------------------------------------------------
let glossaryPattern = null;
const glossaryLookup = new Map();   // matched text (lower-case) -> entry

function escapeRegExp(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function loadGlossary(entries) {
  const forms = [];
  for (const entry of entries || []) {
    for (const form of [entry.term, ...(entry.aliases || [])]) {
      glossaryLookup.set(form.toLowerCase(), entry);
      forms.push(form);
    }
  }
  forms.sort((a, b) => b.length - a.length);
  // Short or all-caps forms ("Fed", "ETH", "Dow") must match exactly, so an
  // ordinary word like "fed" is not underlined. Longer terms ignore case.
  const exact = forms.filter(f => f.length <= 4 || f === f.toUpperCase());
  const loose = forms.filter(f => !exact.includes(f));
  const looseSource = loose
    .map(f => escapeRegExp(f).replace(/[a-z]/gi, ch => `[${ch.toLowerCase()}${ch.toUpperCase()}]`))
    .join("|");
  const exactSource = exact.map(escapeRegExp).join("|");
  const source = [looseSource, exactSource].filter(Boolean).join("|");
  if (source) glossaryPattern = new RegExp(`(?<![A-Za-z0-9])(?:${source})(?![A-Za-z0-9])`, "g");
}

/**
 * Turn plain text into nodes, underlining glossary terms. Each term is only
 * marked the first time it appears within `seen` (pass one Set per card).
 */
export function annotate(text, seen = new Set()) {
  const frag = document.createDocumentFragment();
  if (!text) return frag;
  if (!glossaryPattern) {
    frag.append(text);
    return frag;
  }
  let cursor = 0;
  glossaryPattern.lastIndex = 0;
  for (const match of text.matchAll(glossaryPattern)) {
    const entry = glossaryLookup.get(match[0].toLowerCase());
    if (!entry || seen.has(entry.term)) continue;
    seen.add(entry.term);
    frag.append(text.slice(cursor, match.index));
    const term = h("button", { type: "button", class: "term", text: match[0] });
    attachTip(term, () => tipContent(entry.term, entry.definition));
    term.addEventListener("click", () => showTip(term, tipContent(entry.term, entry.definition)));
    frag.append(term);
    cursor = match.index + match[0].length;
  }
  frag.append(text.slice(cursor));
  return frag;
}
