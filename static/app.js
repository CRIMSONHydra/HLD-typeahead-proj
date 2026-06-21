// Search Typeahead frontend.
// M2: debounced suggestions, keyboard navigation, loading + error states.
// (Search submission and trending are wired in later milestones.)

const DEBOUNCE_MS = 180;

const input = document.getElementById("search-input");
const list = document.getElementById("suggestions");
const spinner = document.getElementById("spinner");
const errorBox = document.getElementById("error");
const searchBtn = document.getElementById("search-btn");
const result = document.getElementById("result");
const trendingList = document.getElementById("trending-list");
const modeButtons = document.querySelectorAll(".mode-btn");

let trendingMode = "count";

let items = [];        // current suggestion objects {query, count}
let activeIndex = -1;  // highlighted suggestion (-1 = none)
let debounceTimer = null;
let inFlight = null;   // AbortController for the latest /suggest request

// --- helpers ---------------------------------------------------------------
function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function show(el) { el.classList.remove("hidden"); }
function hide(el) { el.classList.add("hidden"); }

function setLoading(on) {
  spinner.classList.toggle("hidden", !on);
}

function showError(msg) {
  errorBox.textContent = msg;
  show(errorBox);
}
function clearError() {
  errorBox.textContent = "";
  hide(errorBox);
}

// --- rendering -------------------------------------------------------------
function renderSuggestions(prefix) {
  list.innerHTML = "";
  if (items.length === 0) {
    hideDropdown();
    return;
  }
  const p = prefix.toLowerCase();
  items.forEach((it, idx) => {
    const li = document.createElement("li");
    li.setAttribute("role", "option");
    li.dataset.index = idx;

    const q = document.createElement("span");
    q.className = "q";
    // Bold the matched prefix.
    const lower = it.query.toLowerCase();
    if (lower.startsWith(p) && p.length > 0) {
      q.innerHTML = "<b>" + escapeHtml(it.query.slice(0, p.length)) + "</b>" +
        escapeHtml(it.query.slice(p.length));
    } else {
      q.textContent = it.query;
    }

    const c = document.createElement("span");
    c.className = "count";
    c.textContent = it.count.toLocaleString();

    li.appendChild(q);
    li.appendChild(c);
    li.addEventListener("mousedown", (e) => {
      e.preventDefault(); // keep input focus
      acceptSuggestion(idx);
    });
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
    const resp = await fetch("/suggest?q=" + encodeURIComponent(q), {
      signal: inFlight.signal,
    });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    items = data.suggestions || [];
    renderSuggestions(q);
  } catch (err) {
    if (err.name === "AbortError") return; // superseded by a newer keystroke
    items = [];
    hideDropdown();
    showError("Could not load suggestions. Is the server running?");
  } finally {
    setLoading(false);
  }
}

function onInput() {
  const q = input.value.trim();
  clearError();
  if (debounceTimer) clearTimeout(debounceTimer);
  if (!q) {
    items = [];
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
  hideDropdown();
  submitSearch(); // selecting a suggestion submits it
}

// Submit the current query to the dummy search API and render the response.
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
    const data = await resp.json();
    renderResult(data);
    loadTrending(); // a submission can change the rankings
  } catch (err) {
    showError("Search failed. Is the server running?");
  } finally {
    setLoading(false);
  }
}

function renderResult(data) {
  result.innerHTML =
    '<div class="label">Search response</div>' +
    '<div class="msg"><b>' + escapeHtml(data.message) + '</b> &middot; "' +
    escapeHtml(data.query) + '" (count: ' + Number(data.count).toLocaleString() + ")</div>";
  show(result);
}

// --- trending --------------------------------------------------------------
async function loadTrending() {
  try {
    const resp = await fetch("/trending?mode=" + encodeURIComponent(trendingMode));
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    renderTrending(data.items || []);
  } catch (err) {
    trendingList.innerHTML =
      '<li><span class="q">Trending unavailable.</span></li>';
  }
}

function renderTrending(items) {
  trendingList.innerHTML = "";
  items.forEach((it, idx) => {
    const li = document.createElement("li");
    const meta =
      trendingMode === "recent"
        ? "score " + Number(it.score).toLocaleString()
        : Number(it.count).toLocaleString() + " searches";
    li.innerHTML =
      '<span class="rank">' + (idx + 1) + "</span>" +
      '<span class="q">' + escapeHtml(it.query) + "</span>" +
      '<span class="meta">' + meta + "</span>";
    li.addEventListener("click", () => {
      input.value = it.query;
      submitSearch();
    });
    trendingList.appendChild(li);
  });
}

// --- keyboard --------------------------------------------------------------
function onKeyDown(e) {
  const open = !list.classList.contains("hidden");
  switch (e.key) {
    case "ArrowDown":
      if (open && items.length) {
        e.preventDefault();
        highlight((activeIndex + 1) % items.length);
      }
      break;
    case "ArrowUp":
      if (open && items.length) {
        e.preventDefault();
        highlight((activeIndex - 1 + items.length) % items.length);
      }
      break;
    case "Enter":
      e.preventDefault();
      if (open && activeIndex >= 0) {
        acceptSuggestion(activeIndex);
      } else {
        submitSearch();
      }
      break;
    case "Escape":
      hideDropdown();
      break;
  }
}

// --- wire up ---------------------------------------------------------------
input.addEventListener("input", onInput);
input.addEventListener("keydown", onKeyDown);
input.addEventListener("focus", () => {
  if (items.length) show(list);
});
document.addEventListener("click", (e) => {
  if (!e.target.closest(".searchbar")) hideDropdown();
});
searchBtn.addEventListener("click", submitSearch);

modeButtons.forEach((btn) => {
  btn.addEventListener("click", () => {
    modeButtons.forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    trendingMode = btn.dataset.mode;
    loadTrending();
  });
});

// Initial trending load.
loadTrending();
