// The written briefing: streaming generation, section cards, and the Ask box.

import { h, clear, externalLink, timeAgo, dirOf, arrowOf } from "./dom.js";
import { annotate, toast } from "./ui.js";
import { getJSON, streamPost } from "./api.js";

const STAGES = [
  { id: "searching", label: "Searching the news" },
  { id: "reading", label: "Reading articles" },
  { id: "writing", label: "Writing" },
  { id: "checking", label: "Fact-checking" },
];

// ---------------------------------------------------------------------
// Section card
// ---------------------------------------------------------------------
function chip(c, ctx) {
  const dir = c.dir || "flat";
  const inner = [
    h("span", { class: "chip-label", text: c.label }),
    h("span", { class: "chip-value", text: c.value }),
    c.delta ? h("span", { class: `chip-delta ${dir}` },
      c.symbol ? h("span", { "aria-hidden": "true", text: arrowOf(dir) + " " }) : null, c.delta) : null,
  ];
  if (c.symbol) {
    return h("button", {
      type: "button", class: "data-chip", title: "Open chart",
      onClick: () => ctx.openDrawer(c.symbol),
    }, inner);
  }
  if (c.event) {
    return h("button", {
      type: "button", class: "data-chip", title: "Jump to this question",
      onClick: () => document.querySelector(`[data-event="${CSS.escape(c.event)}"]`)
        ?.scrollIntoView({ behavior: "smooth", block: "center" }),
    }, inner);
  }
  return h("span", { class: "data-chip static" }, inner);
}

function sourceLink(src) {
  return externalLink(src.url, { class: "source-pill", title: src.title },
    src.source || "source", " ↗");
}

export function sectionCard(section, ctx) {
  const seen = new Set();   // glossary terms already underlined in this card
  const fromData = section.origin === "data";

  const badges = h("div", { class: "card-badges" });
  if (fromData) {
    badges.append(h("span", { class: "badge warn", title: section.note || "", text: "Data only" }));
  } else {
    badges.append(h("span", {
      class: "badge good",
      title: "Every number in this card was checked against the verified data and the cited news.",
      text: "✓ Fact-checked",
    }));
    if (section.removed) {
      badges.append(h("span", {
        class: "badge", text: `${section.removed} removed`,
        title: `${section.removed} sentence(s) the model wrote were removed because a number or direction could not be verified.`,
      }));
    }
  }
  if (section.seconds != null) {
    badges.append(h("span", { class: "badge quiet", text: `${section.seconds}s` }));
  }

  const points = (section.points || []).map(point => h("li", { class: "point" },
    h("div", { class: "point-label", text: point.label }),
    h("p", { class: "point-detail" }, annotate(point.detail, seen),
      point.source ? [" ", sourceLink(point.source)] : null),
    point.why ? h("p", { class: "point-why" },
      h("span", { class: "why-tag", text: "Why it matters" }), annotate(point.why, seen)) : null,
  ));

  const sources = section.sources || [];
  const sourcesBlock = sources.length ? h("details", { class: "sources" },
    h("summary", { text: `News read for this section (${sources.length})` }),
    h("ol", { class: "source-list" }, sources.map(src => h("li", {},
      externalLink(src.url, { class: "source-title" }, src.title),
      h("span", { class: "source-meta", text: [src.source, src.published].filter(Boolean).join(" · ") }),
    ))),
  ) : null;

  return h("article", { class: "card section" + (fromData ? " from-data" : ""), dataset: { section: section.id } },
    h("header", { class: "section-head" },
      h("div", { class: "kicker", text: section.title }),
      badges,
    ),
    h("h3", { class: "headline", text: section.headline }),
    section.chips?.length ? h("div", { class: "data-chips" }, section.chips.map(c => chip(c, ctx))) : null,
    h("p", { class: "summary" }, annotate(section.summary, seen)),
    fromData && section.note ? h("p", { class: "card-note warn", text: section.note }) : null,
    points.length ? h("ul", { class: "points" }, points) : null,
    section.takeaway ? h("div", { class: "takeaway" },
      h("span", { class: "takeaway-tag", text: "Bottom line" }),
      h("p", {}, annotate(section.takeaway, seen))) : null,
    sourcesBlock,
  );
}

function pendingCard(outline) {
  const steps = h("ol", { class: "steps" }, STAGES.map(stage =>
    h("li", { class: "step", dataset: { stage: stage.id }, text: stage.label })));
  return h("article", { class: "card section pending", dataset: { section: outline.id } },
    h("header", { class: "section-head" },
      h("div", { class: "kicker", text: outline.title }),
      h("div", { class: "card-badges" }, h("span", { class: "badge quiet stage-text", text: "Waiting" })),
    ),
    h("h3", { class: "headline preview-headline", text: outline.kicker }),
    steps,
    h("p", { class: "summary preview-summary" }),
    h("div", { class: "skeleton-lines" }, h("span"), h("span"), h("span")),
  );
}

function setStage(cardEl, stage, detail) {
  if (!cardEl) return;
  const order = STAGES.map(st => st.id);
  const index = order.indexOf(stage);
  cardEl.classList.toggle("active", stage === "writing" || stage === "checking");
  for (const step of cardEl.querySelectorAll(".step")) {
    const i = order.indexOf(step.dataset.stage);
    step.classList.toggle("done", index >= 0 && i < index);
    step.classList.toggle("now", i === index);
  }
  const label = cardEl.querySelector(".stage-text");
  if (label) {
    const found = STAGES.find(st => st.id === stage);
    const text = stage === "queued" ? "Waiting for the model" : found ? found.label : "Waiting";
    label.textContent = text + (detail ? ` · ${detail}` : "");
  }
}

// ---------------------------------------------------------------------
// Briefing controller (one per tab)
// ---------------------------------------------------------------------
export class Briefing {
  constructor(tab, els, ctx) {
    this.tab = tab;
    this.els = els;       // { sections, meta, button, session }
    this.ctx = ctx;
    this.running = false;
    this.loaded = false;
    this.generatedAt = null;
  }

  /** Show the last saved briefing (if any) so the page is never empty. */
  async loadCached() {
    if (this.running) return;
    try {
      const data = await getJSON(`/api/briefing/${this.tab}?depth=${this.ctx.depth()}`);
      if (this.running) return;
      if (data.briefing) {
        this.show(data.briefing.sections);
        this.generatedAt = data.briefing.generated_at;
        this.setMeta({
          model: data.briefing.model, age: data.briefing.age_sec,
          stale: !data.briefing.fresh, session: data.briefing.session,
        });
        this.loaded = true;
      } else {
        this.showEmpty();
      }
      this.updateButton();
    } catch {
      this.showEmpty();
    }
  }

  showEmpty() {
    this.loaded = false;
    const outline = this.ctx.outline(this.tab);
    this.els.sections.replaceChildren(h("div", { class: "empty-state" },
      h("div", { class: "empty-title", text: "No briefing yet for this view" }),
      h("p", { text: "The numbers above are live. Generate a briefing and your local AI model will explain them in plain English:" }),
      h("ul", { class: "empty-list" }, outline.map(o => h("li", {},
        h("strong", { text: o.title }), " — ", o.kicker))),
      h("button", { type: "button", class: "btn primary", text: "Generate briefing",
        onClick: () => this.generate(false) }),
      h("div", { class: "hint", text: "Runs entirely on your machine. Cards appear one at a time as they are written." }),
    ));
    this.els.meta.textContent = "";
  }

  show(sections) {
    this.els.sections.replaceChildren(...sections.map(sec => sectionCard(sec, this.ctx)));
  }

  setMeta({ model, age, stale, session, elapsed }) {
    const bits = [];
    if (session) bits.push(`Data: ${session}`);
    if (age != null) bits.push(`Written ${timeAgo(age)}`);
    if (elapsed != null) bits.push(`in ${elapsed}s`);
    if (model) bits.push(`by ${model}`);
    clear(this.els.meta).append(bits.join("  ·  "));
    if (stale) {
      this.els.meta.append(h("span", { class: "stale-flag", text: "Out of date — refresh for the latest" }));
    }
  }

  updateButton() {
    const btn = this.els.button;
    btn.disabled = this.running;
    btn.textContent = this.running ? "Writing…" : this.loaded ? "Refresh briefing" : "Generate briefing";
  }

  async generate(force) {
    if (this.running) return;
    this.running = true;
    this.updateButton();
    const started = Date.now();
    const outline = this.ctx.outline(this.tab);
    const cards = new Map();
    this.els.sections.replaceChildren(...outline.map(o => {
      const el = pendingCard(o);
      cards.set(o.id, el);
      return el;
    }));
    this.els.meta.textContent = "Starting…";
    let finished = 0;
    let sawError = null;
    let session = "";
    let model = "";

    try {
      await streamPost(`/api/briefing/${this.tab}`,
        { depth: this.ctx.depth(), model: this.ctx.model(), force }, event => {
          if (event.type === "start") {
            model = event.model;
            this.els.meta.textContent = `Writing with ${event.model}…`;
          } else if (event.type === "context") {
            session = event.session;
          } else if (event.type === "stage") {
            setStage(cards.get(event.id), event.stage, event.detail);
          } else if (event.type === "preview") {
            const el = cards.get(event.id);
            if (!el) return;
            if (event.headline) el.querySelector(".preview-headline").textContent = event.headline;
            if (event.summary) {
              el.classList.add("typing");
              el.querySelector(".preview-summary").textContent = event.summary;
            }
          } else if (event.type === "section") {
            const fresh = sectionCard(event.section, this.ctx);
            const old = cards.get(event.section.id);
            if (old) old.replaceWith(fresh);
            else this.els.sections.append(fresh);
            cards.set(event.section.id, fresh);
            finished += 1;
            this.els.meta.textContent =
              `Writing with ${model}… ${finished} of ${outline.length} sections done`;
          } else if (event.type === "done") {
            this.loaded = true;
            this.generatedAt = event.generated_at;
            const age = event.from_cache ? Date.now() / 1000 - event.generated_at : 0;
            this.setMeta({
              model: event.model, age, session,
              elapsed: event.from_cache ? null : Math.round((Date.now() - started) / 1000),
            });
          } else if (event.type === "error") {
            sawError = event.message;
          }
        });
    } catch (err) {
      sawError = err.status === 409
        ? "A briefing for this tab is already being written. It will appear here when it is ready."
        : err.message || "The briefing could not be generated.";
      if (err.status === 409) setTimeout(() => this.loadCached(), 15000);
    }

    this.running = false;
    if (sawError) {
      // Remove cards that never got written and explain what happened.
      for (const el of this.els.sections.querySelectorAll(".pending")) el.remove();
      this.els.sections.prepend(h("div", { class: "error-banner", role: "alert", text: sawError }));
      if (!finished) this.els.meta.textContent = "";
      toast(sawError, "warn");
    }
    this.updateButton();
  }
}

// ---------------------------------------------------------------------
// Ask box
// ---------------------------------------------------------------------
const SUGGESTED = {
  stocks: [
    "Why did the market move the way it did?",
    "What is the VIX telling me?",
    "Is this a big move or a normal day?",
    "What does a rising Treasury yield mean for stocks?",
  ],
  crypto: [
    "Why is Bitcoin where it is right now?",
    "What does the Fear & Greed reading mean?",
    "Why do altcoins move more than Bitcoin?",
    "How is crypto connected to the stock market?",
  ],
  kalshi: [
    "How do I read these percentages?",
    "What is the most traded question about?",
    "Why would odds shift so quickly?",
    "How accurate are prediction markets?",
  ],
};

export function buildAsk(tab, root, ctx) {
  const log = h("div", { class: "ask-log", "aria-live": "polite" });
  const input = h("input", {
    type: "text", class: "ask-input", maxLength: 300, autocomplete: "off",
    placeholder: "Ask a question about what you see…", "aria-label": "Ask a question",
  });
  const send = h("button", { type: "submit", class: "btn primary", text: "Ask" });
  let busy = false;

  async function ask(question) {
    question = question.trim();
    if (busy || question.length < 3) return;
    busy = true;
    send.disabled = true;
    input.value = "";

    const answerEl = h("div", { class: "ask-answer typing" });
    const noteEl = h("div", { class: "ask-note" });
    const entry = h("div", { class: "ask-entry" },
      h("div", { class: "ask-question", text: question }), answerEl, noteEl);
    log.prepend(entry);
    let text = "";

    try {
      await streamPost("/api/ask", { tab, question, model: ctx.model() }, event => {
        if (event.type === "token") {
          text += event.text;
          answerEl.textContent = text;
        } else if (event.type === "answer") {
          clear(answerEl);
          const seen = new Set();
          for (const para of event.answer.split(/\n\n+/)) {
            if (para.trim()) answerEl.append(h("p", {}, annotate(para.trim(), seen)));
          }
          const notes = [`Answered by ${event.model} from the data on this page`];
          if (event.unverified?.length) {
            noteEl.classList.add("warn");
            notes.push(`could not verify: ${event.unverified.join(", ")}`);
          }
          noteEl.textContent = notes.join("  ·  ");
        } else if (event.type === "error") {
          answerEl.textContent = event.message;
          entry.classList.add("failed");
        }
      });
    } catch (err) {
      answerEl.textContent = err.message || "The question could not be answered.";
      entry.classList.add("failed");
    }
    answerEl.classList.remove("typing");
    busy = false;
    send.disabled = false;
  }

  const form = h("form", { class: "ask-form",
    onSubmit: event => { event.preventDefault(); ask(input.value); } }, input, send);
  const suggestions = h("div", { class: "chips-row" },
    (SUGGESTED[tab] || []).map(q => h("button", {
      type: "button", class: "chip-btn", text: q, onClick: () => ask(q) })));

  root.replaceChildren(
    h("div", { class: "card ask-card" },
      h("header", { class: "card-head" }, h("div", {},
        h("h3", { class: "card-title", text: "Ask Market Pulse" }),
        h("div", { class: "card-hint", text:
          "Your local model answers using the verified data on this page. Education only, not investment advice." }),
      )),
      form, suggestions, log,
    ),
  );
  return { focus: () => input.focus() };
}
