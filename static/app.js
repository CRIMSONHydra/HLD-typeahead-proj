// Search Typeahead frontend.
// Debounced suggestions, keyboard navigation, loading/error states, trending
// (popularity + recency), cache-source chip, and a configurable minimum prefix.

const DEBOUNCE_MS = 180;

const input = document.getElementById("search-input");
const list = document.getElementById("suggestions");
const spinner = document.getElementById("spinner");
const errorBox = document.getElementById("error");
const searchBtn = document.getElementById("search-btn");
const clearBtn = document.getElementById("clear-btn");
const sourceChip = document.getElementById("source-chip");
const hintBox = document.getElementById("hint");
const result = document.getElementById("result");
const trendingList = document.getElementById("trending-list");
const modeButtons = document.querySelectorAll(".mode-btn");
const indexStat = document.getElementById("index-stat");

let items = [];
let activeIndex = -1;
let debounceTimer = null;
let inFlight = null;
let trendingMode = "count";
let minChars = 1;          // overridden by /config
let maxSuggestions = 10;   // overridden by /config

// --- helpers ---------------------------------------------------------------
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}
function show(el) { el.classList.remove("hidden"); }
function hide(el) { el.classList.add("hidden"); }
function setLoading(on) { spinner.classList.toggle("hidden", !on); }
function showError(msg) { errorBox.textContent = msg; show(errorBox); }
function clearError() { errorBox.textContent = ""; hide(errorBox); }

function setSource(source) {
  if (!source) { hide(sourceChip); return; }
  sourceChip.textContent = source === "cache" ? "cache hit" : "computed";
  sourceChip.className = "chip " + (source === "cache" ? "cache" : "trie");
  show(sourceChip);
}

function setHint() {
  const q = input.value.trim();
  if (q.length > 0 && q.length < minChars) {
    hintBox.textContent = `Type at least ${minChars} character${minChars > 1 ? "s" : ""} to see suggestions…`;
  } else {
    hintBox.textContent = "";
  }
}

// --- rendering -------------------------------------------------------------
function renderSuggestions(prefix) {
  list.innerHTML = "";
  if (items.length === 0) { hideDropdown(); return; }
  const p = prefix.toLowerCase();
  items.forEach((it, idx) => {
    const li = document.createElement("li");
    li.setAttribute("role", "option");
    li.dataset.index = idx;

    const dot = document.createElement("span");
    dot.className = "dot";

    const q = document.createElement("span");
    q.className = "q";
    const lower = it.query.toLowerCase();
    if (p.length > 0 && lower.startsWith(p)) {
      q.innerHTML = "<b>" + escapeHtml(it.query.slice(0, p.length)) + "</b>" +
        escapeHtml(it.query.slice(p.length));
    } else {
      q.textContent = it.query;
    }

    const c = document.createElement("span");
    c.className = "count";
    c.textContent = it.count.toLocaleString();

    li.append(dot, q, c);
    li.addEventListener("mousedown", (e) => { e.preventDefault(); acceptSuggestion(idx); });
    list.appendChild(li);
  });
  activeIndex = -1;
  show(list);
  input.setAttribute("aria-expanded", "true");
}

function hideDropdown() {
  hide(list);
  input.setAttribute("aria-expanded", "false");
  activeIndex = -1;
}

function highlight(idx) {
  const lis = list.querySelectorAll("li");
  lis.forEach((li) => li.classList.remove("active"));
  if (idx >= 0 && idx < lis.length) {
    lis[idx].classList.add("active");
    lis[idx].scrollIntoView({ block: "nearest" });
  }
  activeIndex = idx;
}

// --- data ------------------------------------------------------------------
async function fetchSuggestions(q) {
  if (inFlight) inFlight.abort();
  inFlight = new AbortController();
  setLoading(true);
  clearError();
  try {
    const resp = await fetch("/suggest?q=" + encodeURIComponent(q), { signal: inFlight.signal });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    items = data.suggestions || [];
    setSource(items.length ? data.source : null);
    renderSuggestions(q);
  } catch (err) {
    if (err.name === "AbortError") return;
    items = [];
    setSource(null);
    hideDropdown();
    showError("Could not load suggestions. Is the server running?");
  } finally {
    setLoading(false);
  }
}

function onInput() {
  const q = input.value.trim();
  clearError();
  setHint();
  clearBtn.classList.toggle("hidden", q.length === 0);
  if (debounceTimer) clearTimeout(debounceTimer);
  if (q.length < minChars) {
    items = [];
    setSource(null);
    hideDropdown();
    setLoading(false);
    return;
  }
  debounceTimer = setTimeout(() => fetchSuggestions(q), DEBOUNCE_MS);
}

// --- actions ---------------------------------------------------------------
function acceptSuggestion(idx) {
  if (idx < 0 || idx >= items.length) return;
  input.value = items[idx].query;
  clearBtn.classList.remove("hidden");
  hideDropdown();
  submitSearch();
}

async function submitSearch() {
  const q = input.value.trim();
  if (!q) return;
  hideDropdown();
  clearError();
  setLoading(true);
  try {
    const resp = await fetch("/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q }),
    });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    renderResult(await resp.json());
    loadTrending();
  } catch (err) {
    showError("Search failed. Is the server running?");
  } finally {
    setLoading(false);
  }
}

function renderResult(data) {
  result.innerHTML =
    '<div class="label">Search response</div>' +
    '<div class="msg"><span class="ok">' + escapeHtml(data.message) + "</span>" +
    '"' + escapeHtml(data.query) + '" &middot; count ' +
    Number(data.count).toLocaleString() + "</div>";
  show(result);
}

function clearAll() {
  input.value = "";
  items = [];
  setSource(null);
  hideDropdown();
  hide(result);
  hide(clearBtn);
  setHint();
  input.focus();
}

// --- trending --------------------------------------------------------------
async function loadTrending() {
  try {
    const resp = await fetch("/trending?mode=" + encodeURIComponent(trendingMode));
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    renderTrending(data.items || []);
  } catch (err) {
    trendingList.innerHTML = '<li><span class="body">Trending unavailable.</span></li>';
  }
}

function renderTrending(items) {
  trendingList.innerHTML = "";
  const metricOf = (it) => (trendingMode === "recent" ? it.score : it.count);
  const max = items.reduce((m, it) => Math.max(m, metricOf(it)), 0) || 1;
  items.forEach((it, idx) => {
    const li = document.createElement("li");
    if (idx < 3) li.classList.add("top" + (idx + 1));
    li.style.animationDelay = (idx * 35) + "ms";
    const meta = trendingMode === "recent"
      ? "trend score " + Number(it.score).toLocaleString()
      : Number(it.count).toLocaleString() + " searches";
    const pct = Math.max(4, Math.round((metricOf(it) / max) * 100));
    li.innerHTML =
      '<span class="rank">' + (idx + 1) + "</span>" +
      '<div class="body">' +
        '<div class="q">' + escapeHtml(it.query) + "</div>" +
        '<div class="meta">' + meta + "</div>" +
        '<div class="bar" style="width:' + pct + '%"></div>' +
      "</div>";
    li.addEventListener("click", () => { input.value = it.query; clearBtn.classList.remove("hidden"); submitSearch(); });
    trendingList.appendChild(li);
  });
}

// --- keyboard --------------------------------------------------------------
function onKeyDown(e) {
  const open = !list.classList.contains("hidden");
  switch (e.key) {
    case "ArrowDown":
      if (open && items.length) { e.preventDefault(); highlight((activeIndex + 1) % items.length); }
      break;
    case "ArrowUp":
      if (open && items.length) { e.preventDefault(); highlight((activeIndex - 1 + items.length) % items.length); }
      break;
    case "Enter":
      e.preventDefault();
      if (open && activeIndex >= 0) acceptSuggestion(activeIndex);
      else submitSearch();
      break;
    case "Escape":
      hideDropdown();
      break;
  }
}

// --- init ------------------------------------------------------------------
async function loadConfig() {
  try {
    const cfg = await fetch("/config").then((r) => r.json());
    minChars = cfg.min_prefix_chars || 1;
    maxSuggestions = cfg.max_suggestions || 10;
    if (cfg.indexed_queries) {
      indexStat.innerHTML = "Indexing <b>" + Number(cfg.indexed_queries).toLocaleString() +
        "</b> queries &middot; up to " + maxSuggestions + " suggestions" +
        (minChars > 1 ? " &middot; min " + minChars + " chars" : "");
    }
  } catch (err) { /* keep defaults */ }
}

input.addEventListener("input", onInput);
input.addEventListener("keydown", onKeyDown);
input.addEventListener("focus", () => { if (items.length) show(list); });
document.addEventListener("click", (e) => { if (!e.target.closest(".searchbar")) hideDropdown(); });
searchBtn.addEventListener("click", submitSearch);
clearBtn.addEventListener("click", clearAll);

modeButtons.forEach((btn) => {
  btn.addEventListener("click", () => {
    modeButtons.forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    trendingMode = btn.dataset.mode;
    loadTrending();
  });
});

loadConfig();
loadTrending();
