"use strict";

// All dynamic content is inserted as text nodes, never as HTML.

const MAX_HISTORY = 6;
const EXAMPLES = [
  "Which companies have the highest ROE?",
  "Compare TCS, Infosys and Wipro",
  "Banks with P/E under 15",
  "Which companies make two-wheelers?",
  "Compare sectors by median P/E",
  "Biggest intraday movers",
];
const STAGES = {
  understanding: "Reading your question",
  looking_up: "Looking up the data",
  writing: "Writing the answer",
};

const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

const number = (value, digits) => value.toLocaleString("en-IN", {
  minimumFractionDigits: digits, maximumFractionDigits: digits,
});

function format(unit, value) {
  if (value === null || value === undefined || value === "") return "—";
  switch (unit) {
    case "inr": return `₹${number(value, 2)}`;
    case "crore": return `₹${number(value, 0)} Cr`;
    case "pct": return `${value.toFixed(2)}%`;
    case "ratio": return value.toFixed(2);
    case "score": return value.toFixed(1);
    default: return String(value);
  }
}

const day = (iso) => (iso ? new Date(iso).toLocaleDateString("en-IN",
  { day: "numeric", month: "short", year: "numeric" }) : "unknown date");

const companyLink = (symbol) => el("a", { href: `#/company/${encodeURIComponent(symbol)}` }, symbol);

async function getJSON(url, signal) {
  let response;
  try {
    response = await fetch(url, { signal, headers: { Accept: "application/json" } });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new Error("Cannot reach the server. Check your connection and try again.");
  }
  const body = await response.json().catch(() => null);
  if (!response.ok || body === null) throw new Error(errorText(body, response.status));
  return body;
}

function errorText(body, status) {
  if (body && typeof body.detail === "string") return body.detail;
  if (body && Array.isArray(body.detail)) return "The request was not valid. Please check your input.";
  return `The server returned an error (${status}). Please try again.`;
}

function loading(container, label) {
  container.replaceChildren(el("p", { class: "empty progress", role: "status" }, label));
}

function failure(container, message, retry) {
  container.replaceChildren(el("div", { class: "banner bad", role: "alert" }, message, " ",
    el("button", { type: "button", class: "button small", onclick: retry }, "Try again")));
}

/* ---------- sortable table ---------- */

// columns: [{label, text?, value(row), cell(row)}]. Missing values always sort last.
function sortableTable(caption, columns, rows, state, redraw) {
  const column = columns[state.column];
  const sorted = [...rows].sort((a, b) => {
    const x = column.value(a);
    const y = column.value(b);
    if (x === y) return 0;
    if (x === null || x === undefined) return 1;
    if (y === null || y === undefined) return -1;
    const order = typeof x === "string" ? x.localeCompare(y) : x - y;
    return state.ascending ? order : -order;
  });
  const head = columns.map((c, index) => el("th", {
    scope: "col", class: c.text ? "text" : null,
    "aria-sort": index === state.column ? (state.ascending ? "ascending" : "descending") : null,
  }, el("button", {
    type: "button",
    onclick: () => {
      state.ascending = state.column === index ? !state.ascending : Boolean(c.text || c.ascendingFirst);
      state.column = index;
      redraw(index);
    },
  }, c.label)));
  const body = sorted.map((row) => el("tr", {}, ...columns.map((c) =>
    el("td", { class: c.text ? "text" : null }, ...[c.cell(row)].flat()))));
  return el("div", { class: "table-wrap", tabindex: "0", role: "region", "aria-label": caption },
    el("table", {}, el("caption", { class: "sr-only" }, caption),
      el("thead", {}, el("tr", {}, ...head)), el("tbody", {}, ...body)));
}

function replaceTable(container, table, focusColumn) {
  const old = container.querySelector(".table-wrap");
  const scroll = old ? [old.scrollTop, old.scrollLeft] : [0, 0];
  container.replaceChildren(table);
  [table.scrollTop, table.scrollLeft] = scroll;
  if (focusColumn !== undefined) table.querySelectorAll("th button")[focusColumn].focus();
}

/* ---------- status ---------- */

let writtenAnswers = true;

async function refreshStatus() {
  const node = $("data-status");
  try {
    const status = await getJSON("/api/status");
    writtenAnswers = status.written_answers;
    $("ask-disabled").hidden = writtenAnswers;
    updateComposer();
    let text = `Company data updated ${day(status.newest_data)}`;
    let warn = false;
    if (status.snapshot_companies) {
      text = status.snapshot_companies === status.companies
        ? `Showing saved data from ${day(status.oldest_data)} (not live)`
        : `${status.snapshot_companies} of ${status.companies} companies show saved data (not live)`;
      warn = true;
    } else if (status.stale_companies) {
      text = `${status.stale_companies} of ${status.companies} companies have data over a day old`;
      warn = true;
    }
    if (status.running_jobs.includes("refresh")) text += " · refreshing now";
    node.textContent = text;
    node.classList.toggle("warn", warn);
  } catch {
    node.textContent = "Data status unavailable";
    node.classList.add("warn");
  }
}

/* ---------- ask ---------- */

const chat = { history: [], controller: null, generation: 0 };

function updateComposer() {
  const busy = chat.controller !== null;
  const input = $("question");
  const send = $("send");
  input.disabled = !writtenAnswers;
  send.textContent = busy ? "Stop" : "Ask";
  send.classList.toggle("primary", !busy);
  send.disabled = !busy && (!writtenAnswers || !input.value.trim());
  document.querySelectorAll("#examples button").forEach((b) => { b.disabled = busy || !writtenAnswers; });
}

function updateContext() {
  const symbols = chat.history.length ? chat.history[chat.history.length - 1].symbols : [];
  $("context").hidden = symbols.length === 0;
  $("context-text").textContent = `Follow-ups refer to: ${symbols.join(", ")}`;
}

function resetChat() {
  chat.generation += 1;
  if (chat.controller) chat.controller.abort();
  chat.controller = null;
  chat.history = [];
  $("conversation").replaceChildren();
  $("intro").hidden = false;
  $("new-chat").hidden = true;
  updateContext();
  updateComposer();
  $("question").focus();
}

// Renders the model's plain text: paragraphs, "- " bullets and **bold**.
function renderText(container, text) {
  const inline = (line) => line.split(/\*\*(.+?)\*\*/g).map((part, i) =>
    (i % 2 ? el("strong", {}, part) : document.createTextNode(part)));
  const nodes = [];
  let list = null;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const bullet = line.match(/^(?:[-*•]|\d+[.)])\s+(.*)$/);
    if (bullet) {
      if (!list) { list = el("ul"); nodes.push(list); }
      list.append(el("li", {}, ...inline(bullet[1])));
    } else {
      list = null;
      if (line) nodes.push(el("p", {}, ...inline(line)));
    }
  }
  container.replaceChildren(...nodes);
}

function resultView(result) {
  const parts = [];
  if (result.disclaimer) parts.push(el("p", { class: "banner warn" }, result.disclaimer));
  if (result.rows.length) {
    const columns = [{
      label: result.kind === "sector_summary" ? "Sector" : "Company", text: true,
      cell: (row) => (row.symbol
        ? [companyLink(row.symbol), el("span", { class: "company-name" }, row.name)]
        : row.name),
    }, ...result.columns.map((c) => ({
      label: c.label,
      cell: (row) => (row.display[c.key] === "not available" ? "—" : row.display[c.key]),
    }))];
    const head = el("tr", {}, ...columns.map((c) =>
      el("th", { scope: "col", class: c.text ? "text" : null }, c.label)));
    const body = result.rows.map((row) => el("tr", {}, ...columns.map((c) =>
      el("td", { class: c.text ? "text" : null }, ...[c.cell(row)].flat()))));
    const sources = [...new Set(result.columns.map((c) => c.source))].join(", ");
    parts.push(el("div", { class: "table-wrap", tabindex: "0", role: "region", "aria-label": result.title },
      el("table", {}, el("caption", {}, result.title),
        el("thead", {}, head), el("tbody", {}, ...body))));
    parts.push(el("p", { class: "hint" }, `Source: ${sources}.`));
  }
  if (result.descriptions.length) {
    parts.push(el("details", {}, el("summary", {}, "Business descriptions"),
      ...result.descriptions.map((d) => el("p", {}, el("strong", {}, `${d.symbol}: `), d.text))));
  }
  if (result.notes.length) {
    parts.push(el("ul", { class: "notes" }, ...result.notes.map((n) => el("li", {}, n))));
  }
  return parts;
}

function verificationView(check) {
  if (check.status === "verified") {
    return el("p", {
      class: "check ok",
      title: "Each number in the text appears in the source data. Check the table to confirm which company it belongs to.",
    }, `✓ ${check.checked} figure${check.checked === 1 ? "" : "s"} found in the source data`);
  }
  if (check.status === "unverified") {
    return el("p", { class: "check warn", role: "alert" },
      `⚠ Not found in the source data: ${check.unverified.join(", ")}. Rely on the table.`);
  }
  return null;
}

// Parses a server-sent event stream from a fetch response.
async function readEvents(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = blocks.pop();
    for (const block of blocks) {
      let event = "message";
      const data = [];
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (data.length) onEvent(event, JSON.parse(data.join("\n")));
    }
  }
}

async function ask(question, card) {
  if (chat.controller || !writtenAnswers) return;
  const generation = chat.generation;
  const controller = new AbortController();
  chat.controller = controller;
  $("intro").hidden = true;
  $("new-chat").hidden = false;

  if (!card) {
    card = el("li", { class: "answer" });
    $("conversation").append(el("li", { class: "question" }, question), card);
  }
  const progress = el("p", { class: "progress", role: "status" }, STAGES.understanding);
  const text = el("div", { class: "answer-text", "aria-live": "polite" });
  const footer = el("div");
  const data = el("div");
  card.replaceChildren(progress, text, footer, data);
  updateComposer();
  card.scrollIntoView({ block: "nearest" });

  let answer = "";
  let finished = false;
  const problem = (message, retryAfter) => {
    progress.remove();
    const retry = el("button", { type: "button", class: "button small" }, "Try again");
    retry.addEventListener("click", () => ask(question, card));
    if (retryAfter) {
      let left = retryAfter;
      retry.disabled = true;
      retry.textContent = `Try again in ${left}s`;
      const timer = setInterval(() => {
        left -= 1;
        retry.textContent = left > 0 ? `Try again in ${left}s` : "Try again";
        if (left <= 0) { retry.disabled = false; clearInterval(timer); }
      }, 1000);
    }
    footer.replaceChildren(el("div", { class: "banner bad", role: "alert" }, message, " ", retry));
  };

  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, history: chat.history.slice(-MAX_HISTORY) }),
      signal: controller.signal,
    });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      problem(errorText(body, response.status), response.status === 429 ? 60 : null);
      finished = true;
      return;
    }
    await readEvents(response, (event, payload) => {
      if (event === "status") {
        progress.textContent = STAGES[payload.stage] || "Working";
      } else if (event === "data") {
        data.replaceChildren(...resultView(payload));
      } else if (event === "token") {
        answer += payload.t;
        renderText(text, answer);
      } else if (event === "done") {
        finished = true;
        progress.remove();
        if (payload.discard_text) text.replaceChildren();
        const notices = [];
        if (payload.warning) {
          const retry = el("button", { type: "button", class: "button small" }, "Try again");
          retry.addEventListener("click", () => ask(question, card));
          notices.push(el("div", { class: "banner warn", role: "alert" }, payload.warning, " ", retry));
        }
        const check = verificationView(payload.verification);
        if (check) notices.push(check);
        footer.replaceChildren(...notices);
        chat.history.push(payload.context);
        chat.history = chat.history.slice(-MAX_HISTORY);
        updateContext();
      } else if (event === "error") {
        finished = true;
        text.replaceChildren();
        problem(payload.message, payload.retry_after);
      }
    });
    if (!finished) {
      text.replaceChildren();
      problem("The connection closed before the answer finished.");
    }
  } catch (error) {
    if (generation !== chat.generation) return;
    if (!finished) {
      problem(error.name === "AbortError"
        ? "Stopped."
        : "Cannot reach the server. Check your connection and try again.");
    }
  } finally {
    if (chat.controller === controller) {
      chat.controller = null;
      updateComposer();
    }
  }
}

function setUpAsk() {
  const input = $("question");
  const resize = () => { input.style.height = "auto"; input.style.height = `${input.scrollHeight + 2}px`; };
  $("examples").replaceChildren(...EXAMPLES.map((example) => el("li", {},
    el("button", { type: "button", class: "button small", onclick: () => ask(example) }, example))));
  $("composer").addEventListener("submit", (event) => {
    event.preventDefault();
    if (chat.controller) { chat.controller.abort(); return; }
    const question = input.value.trim();
    if (!question || !writtenAnswers) return;
    input.value = "";
    resize();
    ask(question);
  });
  input.addEventListener("keydown", (event) => {
    // isComposing: Enter is also used to confirm text in some input methods.
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      if (!chat.controller) $("composer").requestSubmit();
    }
  });
  input.addEventListener("input", () => { resize(); updateComposer(); });
  $("new-chat").addEventListener("click", resetChat);
  $("context-clear").addEventListener("click", () => { chat.history = []; updateContext(); input.focus(); });
  updateComposer();
}

/* ---------- screener ---------- */

const screener = { rows: null, sort: { column: 3, ascending: false } };
const SCREEN_METRICS = [
  ["price", "Price", "inr"], ["market_cap", "Market cap", "crore"], ["pe", "P/E", "ratio"],
  ["pb", "P/B", "ratio"], ["roe", "ROE", "pct"], ["roce", "ROCE", "pct"],
  ["revenue_growth", "Revenue growth", "pct"], ["dividend_yield", "Div. yield", "pct"],
  ["debt_to_equity", "Debt/equity", "ratio"],
];

function drawScreener(focusColumn) {
  const search = $("screener-search").value.trim().toLowerCase();
  const sector = $("screener-sector").value;
  const rows = screener.rows.filter((c) =>
    (!sector || c.sector === sector)
    && (!search || `${c.symbol} ${c.name}`.toLowerCase().includes(search)));
  $("screener-count").textContent = `${rows.length} of ${screener.rows.length} companies`;
  if (!rows.length) {
    $("screener-body").replaceChildren(el("p", { class: "empty" }, "No company matches these filters."));
    return;
  }
  const positive = new Set(["price", "market_cap", "pe", "pb"]);
  const columns = [
    {
      label: "Company", text: true, value: (c) => c.symbol,
      cell: (c) => [companyLink(c.symbol),
        c.stale ? el("span", { class: "tag", title: `Data from ${day(c.fetched_at)}` },
          c.source === "snapshot" ? "saved" : "old") : null,
        el("span", { class: "company-name", title: c.name }, c.name)].filter(Boolean),
    },
    { label: "Sector", text: true, value: (c) => c.sector, cell: (c) => c.sector || "—" },
    ...SCREEN_METRICS.map(([key, label, unit]) => ({
      label,
      // A negative P/E or P/B is not "cheaper", so it sorts with the missing values.
      value: (c) => (positive.has(key) && c[key] !== null && c[key] <= 0 ? null : c[key]),
      cell: (c) => format(unit, c[key]),
    })),
  ];
  replaceTable($("screener-body"),
    sortableTable("Company figures", columns, rows, screener.sort, drawScreener), focusColumn);
}

async function showScreener() {
  if (!screener.rows) loading($("screener-body"), "Loading companies");
  try {
    const { companies } = await getJSON("/api/companies");
    screener.rows = companies;
    const select = $("screener-sector");
    const chosen = select.value;
    const sectors = [...new Set(companies.map((c) => c.sector).filter(Boolean))].sort();
    select.replaceChildren(el("option", { value: "" }, "All sectors"),
      ...sectors.map((s) => el("option", { value: s }, s)));
    select.value = chosen;
    drawScreener();
  } catch (error) {
    failure($("screener-body"), error.message, showScreener);
  }
}

/* ---------- rankings ---------- */

const rankings = { data: null, sort: { column: 0, ascending: true } };

function drawRankings(focusColumn) {
  const search = $("rankings-search").value.trim().toUpperCase();
  const bias = $("rankings-bias").value;
  const rows = rankings.data.rows.filter((r) =>
    (!bias || r.mag_bias === bias) && (!search || r.symbol.includes(search)));
  $("rankings-count").textContent = `${rows.length} of ${rankings.data.rows.length} stocks`;
  if (!rows.length) {
    $("rankings-body").replaceChildren(el("p", { class: "empty" }, "No stock matches these filters."));
    return;
  }
  const numeric = (label, key, unit) => ({ label, value: (r) => r[key], cell: (r) => format(unit, r[key]) });
  const columns = [
    { ...numeric("Rank", "rank", "count"), ascendingFirst: true },
    { label: "Symbol", text: true, value: (r) => r.symbol,
      cell: (r) => (rankings.covered.has(r.symbol) ? companyLink(r.symbol) : r.symbol) },
    numeric("Combined", "combined_score", "score"),
    numeric("Movement", "mag_norm", "score"),
    numeric("Trend", "trend_norm", "score"),
    { label: "Days over 2%", value: (r) => r.mag_p_abs2,
      cell: (r) => format("pct", r.mag_p_abs2 === null ? null : r.mag_p_abs2 * 100) },
    { label: "Large-move bias", text: true, value: (r) => r.mag_bias, cell: (r) => r.mag_bias },
    { label: "Trend direction", text: true, value: (r) => r.trend_direction, cell: (r) => r.trend_direction },
    numeric("Avg R²", "avg_r2", "ratio"),
    numeric("Avg streak share", "avg_ha_score", "ratio"),
  ];
  replaceTable($("rankings-body"),
    sortableTable("Intraday ranking", columns, rows, rankings.sort, drawRankings), focusColumn);
}

async function showRankings() {
  if (!rankings.data) loading($("rankings-body"), "Loading ranking");
  try {
    const [{ ranking }, { companies }, status] = await Promise.all(
      [getJSON("/api/rankings"), getJSON("/api/companies"), getJSON("/api/status")]);
    rankings.covered = new Set(companies.map((c) => c.symbol));
    rankings.data = ranking;
    $("rankings-filters").hidden = !ranking; // nothing to filter until a ranking exists
    const meta = $("rankings-meta");
    if (!ranking) {
      meta.replaceChildren();
      const running = status.running_jobs.includes("rank");
      $("rankings-body").replaceChildren(el("div", { class: "empty" },
        el("p", {}, running
          ? "The first ranking is being calculated. This takes a few minutes."
          : "No ranking has been published yet. It is calculated in the background."),
        el("button", { type: "button", class: "button", onclick: showRankings }, "Check again")));
      return;
    }
    const items = [el("p", { class: "hint" },
      `Data as of ${day(ranking.as_of)} · ${ranking.result_count} of ${ranking.universe_size} stocks had enough data.`)];
    if (ranking.stale) {
      items.push(el("p", { class: "banner warn" },
        "A newer trading session may exist, so this ranking may be out of date."));
    }
    meta.replaceChildren(...items);
    drawRankings();
  } catch (error) {
    failure($("rankings-body"), error.message, showRankings);
  }
}

/* ---------- company ---------- */

const svg = (tag, attributes, text) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
};

function lineChart(history, readout) {
  const { dates, close } = history;
  const width = 720, height = 260, left = 70, right = 12, top = 12, bottom = 26;
  let low = Math.min(...close), high = Math.max(...close);
  if (low === high) { low -= 1; high += 1; }
  const x = (i) => left + (close.length === 1 ? 0 : (i / (close.length - 1)) * (width - left - right));
  const y = (v) => top + (1 - (v - low) / (high - low)) * (height - top - bottom);
  const change = ((close[close.length - 1] - close[0]) / close[0]) * 100;
  const summary = `${day(dates[0])} to ${day(dates[dates.length - 1])}: `
    + `${format("inr", close[0])} to ${format("inr", close[close.length - 1])} `
    + `(${change >= 0 ? "+" : ""}${change.toFixed(2)}%)`;
  const chart = svg("svg", { class: "chart", viewBox: `0 0 ${width} ${height}`, role: "img",
    "aria-label": `Daily closing price. ${summary}` });
  for (let step = 0; step <= 3; step += 1) {
    const value = low + ((high - low) * step) / 3;
    chart.append(svg("line", { class: "grid", x1: left, x2: width - right, y1: y(value), y2: y(value) }),
      svg("text", { class: "axis", x: left - 8, y: y(value) + 4, "text-anchor": "end" },
        `₹${number(value, 0)}`));
  }
  const labels = [[0, "start"], [Math.floor((dates.length - 1) / 2), "middle"], [dates.length - 1, "end"]];
  for (const [index, anchor] of labels) {
    chart.append(svg("text", { class: "axis", x: x(index), y: height - 8, "text-anchor": anchor },
      day(dates[index])));
  }
  chart.append(svg("path", { class: "line",
    d: close.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("") }));
  const cursor = svg("line", { class: "cursor", y1: top, y2: height - bottom, x1: 0, x2: 0, visibility: "hidden" });
  const dot = svg("circle", { class: "dot", r: 4, cx: 0, cy: 0, visibility: "hidden" });
  chart.append(cursor, dot);
  readout.textContent = summary;
  const move = (event) => {
    const box = chart.getBoundingClientRect();
    const position = ((event.clientX - box.left) / box.width) * width;
    const index = Math.max(0, Math.min(close.length - 1,
      Math.round(((position - left) / (width - left - right)) * (close.length - 1))));
    cursor.setAttribute("x1", x(index));
    cursor.setAttribute("x2", x(index));
    dot.setAttribute("cx", x(index));
    dot.setAttribute("cy", y(close[index]));
    cursor.setAttribute("visibility", "visible");
    dot.setAttribute("visibility", "visible");
    readout.textContent = `${day(dates[index])}: ${format("inr", close[index])}`;
  };
  chart.addEventListener("pointermove", move);
  chart.addEventListener("pointerdown", move);
  chart.addEventListener("pointerleave", () => {
    cursor.setAttribute("visibility", "hidden");
    dot.setAttribute("visibility", "hidden");
    readout.textContent = summary;
  });
  return chart;
}

let companyRequest = null;

async function showCompany(symbol) {
  const view = $("view-company");
  if (companyRequest) companyRequest.abort();
  const request = new AbortController();
  companyRequest = request;
  loading(view, `Loading ${symbol}`);
  let company;
  try {
    company = await getJSON(`/api/companies/${encodeURIComponent(symbol)}`, request.signal);
  } catch (error) {
    if (error.name !== "AbortError") failure(view, error.message, () => showCompany(symbol));
    return;
  }
  document.title = `${company.symbol} · StockSense`;

  const card = (label, key, unit, source) => el("div", { class: "card" },
    el("dt", {}, label), el("dd", {}, format(unit, company[key]), el("span", { class: "source" }, source)));
  const screenerSource = `Screener.in (${company.ratios_basis || "basis unknown"}), ${day(company.ratios_fetched_at)}`;
  const yahoo = `Yahoo Finance, ${day(company.fetched_at)}`;
  const cards = el("dl", { class: "cards" },
    card("Price", "price", "inr", yahoo), card("Market cap", "market_cap", "crore", yahoo),
    card("P/E", "pe", "ratio", yahoo), card("P/B", "pb", "ratio", yahoo),
    card("ROE", "roe", "pct", yahoo), card("ROCE", "roce", "pct", screenerSource),
    card("Revenue growth (YoY)", "revenue_growth", "pct", yahoo),
    card("Dividend yield", "dividend_yield", "pct", screenerSource),
    card("Debt to equity (times)", "debt_to_equity", "ratio", yahoo),
    card("52-week high", "week52_high", "inr", yahoo), card("52-week low", "week52_low", "inr", yahoo));

  const readout = el("p", { class: "chart-readout" });
  const plot = el("div");
  const periods = el("div", { class: "periods", role: "group", "aria-label": "Chart period" });
  let chartRequest = 0;
  const drawChart = async (period) => {
    chartRequest += 1;
    const current = chartRequest;
    periods.querySelectorAll("button").forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.period === period)));
    loading(plot, "Loading price history");
    readout.textContent = "";
    try {
      const history = await getJSON(
        `/api/companies/${encodeURIComponent(symbol)}/history?period=${period}`, request.signal);
      if (current === chartRequest) plot.replaceChildren(lineChart(history, readout));
    } catch (error) {
      if (current === chartRequest && error.name !== "AbortError") {
        failure(plot, error.message, () => drawChart(period));
      }
    }
  };
  periods.append(...[["1mo", "1 month"], ["3mo", "3 months"], ["6mo", "6 months"], ["1y", "1 year"]]
    .map(([value, label]) => el("button", {
      type: "button", class: "button small", "data-period": value, onclick: () => drawChart(value),
    }, label)));

  const askButton = el("button", { type: "button", class: "button primary", onclick: () => {
    location.hash = "#/ask";
    const input = $("question");
    input.value = `Tell me about ${company.symbol}`;
    input.dispatchEvent(new Event("input"));
    input.focus();
  } }, `Ask about ${company.symbol}`);

  view.replaceChildren(...[
    el("p", {}, el("a", { href: "#/screener" }, "← Screener")),
    el("h1", {}, `${company.name} (${company.symbol})`),
    el("p", { class: "lead" }, [company.sector, company.industry].filter(Boolean).join(" · ")),
    company.stale ? el("p", { class: "banner warn" }, company.source === "snapshot"
      ? `Saved data from ${day(company.fetched_at)}, not live. It updates when the next refresh succeeds.`
      : "Some of this data is more than a day old.") : null,
    askButton,
    cards,
    el("h2", {}, "Daily closing price"),
    el("div", { class: "chart-box" }, periods, plot, readout),
    el("h2", {}, "About the business"),
    el("p", {}, company.summary || "No description available."),
  ].filter(Boolean));
  drawChart("3mo");
}

/* ---------- routing ---------- */

const TITLES = { ask: "Ask", screener: "Screener", rankings: "Rankings" };

function route() {
  const [, name = "ask", argument] = location.hash.split("/");
  const view = name === "company" && argument ? "company" : (TITLES[name] ? name : "ask");
  for (const section of document.querySelectorAll(".view")) section.hidden = section.id !== `view-${view}`;
  for (const link of document.querySelectorAll("[data-nav]")) {
    if (link.dataset.nav === view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (view === "company") {
    showCompany(decodeURIComponent(argument).toUpperCase());
  } else {
    if (companyRequest) companyRequest.abort();
    document.title = `${TITLES[view]} · StockSense`;
    if (view === "screener") showScreener();
    if (view === "rankings") showRankings();
  }
}

setUpAsk();
$("screener-search").addEventListener("input", () => screener.rows && drawScreener());
$("screener-sector").addEventListener("change", () => screener.rows && drawScreener());
$("rankings-search").addEventListener("input", () => rankings.data && drawRankings());
$("rankings-bias").addEventListener("change", () => rankings.data && drawRankings());
document.querySelector(".skip-link").addEventListener("click", (event) => {
  event.preventDefault(); // the hash is used for routing
  $("main").focus();
});
window.addEventListener("hashchange", () => { route(); window.scrollTo(0, 0); });
route();
refreshStatus();
setInterval(refreshStatus, 60000);
