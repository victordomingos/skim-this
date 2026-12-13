// skim this — the web GUI (32b skeleton, 32d settings, 32h the run, 32i the history, 37 the redesign).
//
// The token lives in <meta name="skim-token">; the requests that change
// anything send it as X-Skim-Token, and our own page is the only one that
// has it.  The footer in the settings panel (user, 2026-12-04) shows
// "skim this <version> · <server> server", and
// the header's #server chip the same, shorter.  The settings (in the side
// panel) load /api/settings, list the models from /api/models, save with a
// PUT, and "Test connection" asks /api/connection-test whether the server
// the form points at answers (6); switching providers keeps each one's
// remembered address and model (38a).  The panel's storage block reads /api/storage and clears it
// with a POST (37); its servers block lists the running LLM servers from
// /api/servers and one click uses one (38b).  The run form posts /api/run,
// follows the job on
// /api/events/<id> (EventSource), and shows what SkimView (view.js) turns
// the events into; every text goes through textContent, never as HTML.

const meta = document.querySelector('meta[name="skim-token"]');
let token = meta ? meta.content : "";

// A server restart rotates the token (only non-GET requests are checked),
// so a tab opened before the restart gets 403 on every mutating request
// while GETs keep working — the rerun said "Could not start the summary"
// (user, 2026-12-11).  One silent retry with the fresh token read from the
// page recovers the tab; the hard refresh stays the fallback.
const _fetch = typeof window !== "undefined" && window.fetch
  ? window.fetch.bind(window) : null;
if (_fetch) {
  window.fetch = function (input, init) {
    return _fetch(input, init).then((resp) => {
      if (resp.status !== 403) return resp;
      const url = typeof input === "string" ? input : (input && input.url) || "";
      if (!url.startsWith("/api/")) return resp;
      return _fetch("/", {}).then((r) => r.text()).then((html) => {
        // Tolerates escaped quotes: the page may arrive as JSON-escaped text.
        const m = html.match(/name=\\?"skim-token\\?"\s+content=\\?"([^"\\]+)\\?"/);
        if (m) token = m[1];
        if (init && init.headers && typeof init.headers === "object" &&
            typeof init.headers.set !== "function") {
          init.headers["X-Skim-Token"] = token;
        }
        return _fetch(input, init);
      }).catch(() => resp);
    });
  };
}

// 12l: the band's buttons carry the liquid lens only where the engine
// accepts url() filters in backdrop-filter (setting an invalid value is
// dropped, so the probe reads it back): the blur applies to everyone, the
// refraction is an opt-in that CSS switches on through .has-liquid-lens.
(() => {
  const probe = document.createElement("div");
  probe.style.backdropFilter = "blur(1px) url(#liquid-lens)";
  if (probe.style.backdropFilter && probe.style.backdropFilter.includes("url("))
    document.documentElement.classList.add("has-liquid-lens");
})();

// ── the settings ─────────────────────────────────────────────────────────────

const form = document.querySelector("#settings");
const providerSelect = document.querySelector("#provider");
const apiBaseInput = document.querySelector("#api-base");
const modelSelect = document.querySelector("#model");
const refreshButton = document.querySelector("#refresh-models");
const maxTokensInput = document.querySelector("#max-tokens");
const thinkCheck = document.querySelector("#think");
const saveButton = document.querySelector("#save");
const testButton = document.querySelector("#test-connection");
const status = document.querySelector("#settings-status");

let saved = null;      // the last object the settings endpoint returned
let listedModels = null;  // the last model list (null: not listed yet)
let serverMemory = {};  // 38a: for each provider, the address and model last used with it
let formProvider = "";  // 38a: the provider the form's address and model fields belong to
let providers = [];     // 38a: the reply's provider list (each one's default address)

// ── the server chip in the header (37) ───────────────────────────────────────

const serverChip = document.querySelector("#server");

// The model name auto-selection last resolved to (user, 2026-12-06): with
// no model pinned in the settings the chip shows it next to the provider, so
// the status says what is really in use.  Remembered in localStorage (like
// the theme and the group mode) and keyed by the provider it was resolved
// on — a provider switch hides it until a run resolves a new one.
const RESOLVED_MODEL_KEY = "skim-resolved-model";
let resolvedModel = "";
let resolvedModelFor = "";
try {
  const stored = JSON.parse(localStorage.getItem(RESOLVED_MODEL_KEY) || "null");
  if (stored && typeof stored.provider === "string" && typeof stored.model === "string") {
    resolvedModel = stored.model;
    resolvedModelFor = stored.provider;
  }
} catch (e) { /* garbage in the store: keep empty */ }

// "automatic"; else the provider, plus " · <model>" when a model is set —
// or, with no model pinned, the model auto-selection last resolved to
// (user, 2026-12-06); with effective null, "settings problem".  Set when
// the settings load, again after a save, and after a run resolves a name.
function setServerChip(effective) {
  if (!effective) {
    serverChip.textContent = "settings problem";
    return;
  }
  if (effective.automatic) {
    serverChip.textContent = "automatic";
    return;
  }
  const model = effective.model ||
    (effective.provider === resolvedModelFor ? resolvedModel : "");
  serverChip.textContent = model
    ? effective.provider + " · " + model
    : effective.provider;
}

// A finished run knows the model it used (auto-selection resolves a name):
// remember it and repaint the chip (user, 2026-12-06).  Only a real run
// resolves — a history hit carries the stored entry's model, not a choice.
function rememberResolvedModel(model) {
  if (!model) return;
  const effective = _lastSettingsData && _lastSettingsData.effective;
  resolvedModel = model;
  resolvedModelFor = effective ? effective.provider : "";
  try {
    localStorage.setItem(RESOLVED_MODEL_KEY,
      JSON.stringify({ provider: resolvedModelFor, model: model }));
  } catch (e) { /* storage blocked: the chip still updates this session */ }
  if (effective) setServerChip(effective);
}

// ── the run ──────────────────────────────────────────────────────────────────

const runForm = document.querySelector("#run");
const urlInput = document.querySelector("#url");
const sectionsBox = document.querySelector("#sections");
const langSelect = document.querySelector("#lang");
const sizeSelect = document.querySelector("#size");
const questionsInput = document.querySelector("#questions");

// The Length ruler (user, 2026-12-11: "controlo tipo régua"): a custom
// slider — track, fill and thumb are positioned by the SAME percentage as
// the tick labels, so a label sits exactly under its stop (the native range
// insets its thumb by half its width and the labels never lined up).  Drag,
// click and arrow keys work; the hidden select carries the value the body
// reads.
const sizeRuler = document.querySelector("#size-ruler");
const sizeFill = document.querySelector("#size-fill");
const sizeThumb = document.querySelector("#size-thumb");
const sizeTicks = document.querySelector("#size-ticks");
let sizeCodes = [];  // the choices' codes: the ruler's stops

function sizePct(i) {
  return sizeCodes.length > 1 ? (i / (sizeCodes.length - 1)) * 100 : 0;
}

function buildSizeRuler() {
  if (!sizeTicks || !sizeRuler) return;
  sizeTicks.replaceChildren();
  sizeCodes.forEach((code, i) => {
    const t = document.createElement("span");
    t.textContent = code.toUpperCase();
    t.dataset.index = String(i);
    t.style.left = sizePct(i) + "%";
    t.addEventListener("click", () => {
      sizeSelect.value = code;
      syncSizeRuler();
    });
    sizeTicks.appendChild(t);
  });
  sizeRuler.setAttribute("aria-valuemax", String(Math.max(0, sizeCodes.length - 1)));
  syncSizeRuler();
}

function syncSizeRuler() {
  if (!sizeRuler || !sizeTicks) return;
  const idx = Math.max(0, sizeCodes.indexOf(sizeSelect.value));
  const pct = sizePct(idx);
  if (sizeFill) sizeFill.style.width = pct + "%";
  if (sizeThumb) sizeThumb.style.left = pct + "%";
  for (const t of Array.from(sizeTicks.children)) {
    t.classList.toggle("active", t.dataset.index === String(idx));
  }
  sizeRuler.setAttribute("aria-valuenow", String(idx));
  sizeRuler.setAttribute("aria-valuetext", sizeCodes[idx] ? sizeCodes[idx].toUpperCase() : "");
}

function setSizeFromX(clientX) {
  const track = sizeRuler && sizeRuler.querySelector(".size-track");
  if (!track || !sizeCodes.length) return;
  const rect = track.getBoundingClientRect();
  const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
  const code = sizeCodes[Math.round(ratio * (sizeCodes.length - 1))];
  if (code && code !== sizeSelect.value) {
    sizeSelect.value = code;
    syncSizeRuler();
  }
}

if (sizeRuler) {
  sizeRuler.addEventListener("pointerdown", (e) => {
    setSizeFromX(e.clientX);
    const move = (ev) => setSizeFromX(ev.clientX);
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  });
  sizeRuler.addEventListener("keydown", (e) => {
    const idx = Math.max(0, sizeCodes.indexOf(sizeSelect.value));
    let next = null;
    if (e.key === "ArrowRight" || e.key === "ArrowUp") next = Math.min(sizeCodes.length - 1, idx + 1);
    else if (e.key === "ArrowLeft" || e.key === "ArrowDown") next = Math.max(0, idx - 1);
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = sizeCodes.length - 1;
    if (next !== null) {
      e.preventDefault();
      sizeSelect.value = sizeCodes[next];
      syncSizeRuler();
    }
  });
}
// Task 16: new tab elements
// Refresh checkboxes: "ignore the stored report" (all sources) and
// "refetch the source" (web sources only, hidden on the text/file tabs).
const refreshReport = document.querySelector("#refresh-report");
const refreshSource = document.querySelector("#refresh-source");
const stopButton = document.querySelector("#stop");
const textSource = document.querySelector("#text-source");
const textTitle = document.querySelector("#text-title");
const fileSource = document.querySelector("#file-source");
const fileStatus = document.querySelector("#file-status");
const webpageUrl = document.querySelector("#webpage-url");
const webpagePreview = document.querySelector("#webpage-preview");
const previewInfo = document.querySelector("#preview-info");
const chatHistoryList = document.querySelector("#chat-history-list");
const chatHistoryStatus = document.querySelector("#chat-history-status");
const runStatus = document.querySelector("#run-status");
const result = document.querySelector("#result");
const report = document.querySelector("#report");
const reportSection = report;  // alias for setPhase
const reportHint = document.querySelector("#report-hint");
const reportTitleBar = document.querySelector("#report-title-bar");
const reportRerun = document.querySelector("#report-rerun");
const reportDiscard = document.querySelector("#report-discard");
const reportCopyMd = document.querySelector("#report-copy-md");
const reportCopyFeedback = document.getElementById("report-copy-feedback");

// A stored chat is not a report: opening one hides the report chrome (title
// bar, tabs) — the conversation is the only content (user, 2026-12-06).
let viewingStoredChat = false;
// The free-form chat's session key (2026-12-12: the conversation saves to
// history at every change — sent or received — under one stable key per
// session; New Chat starts a new one, a stored chat keeps its own).
let chatSessionId = null;
// A stop was requested: the stream closes on purpose — the error handler
// must not read that as "Connection lost." (2026-12-12).
let chatStopRequested = false;

// The stored report/chat row currently displayed in the main column (user,
// 2026-12-08): the row keeps a "frozen glass" highlight until the user opens
// a different item or starts a new run / new chat / rerun.
let activeStoredKey = null;

// Sidebar toggle button (header) and the column it controls.
const sidebarToggle = document.querySelector("#sidebar-toggle");
const leftColumn = document.querySelector("#left-column");

// Collapsible right column: removed (analysis moved to report tabs).
const analysisArea = document.querySelector("#analysis-area");
const analysisContent = document.querySelector("#analysis-content");


let jobId = null;      // the job the page is showing (null: none)
let source = null;     // the EventSource in use (null: none)
let state = SkimView.initial();

// Chat DOM refs (initialized at DOMContentLoaded; null until the page has <section id="chat">).
let chatSection = null;
let chatInput = null;
let chatSend = null;
let chatRestart = null;
let chatHint = null;
let chatMessages = null;  // the chat-bubbles container (for scroll management)
// Reference to the static chat UI elements (now inside chat-panel).
let chatInputRowRef = null;
let chatJobId = null;  // active chat job (null: idle)
let chatHasQuestions = false;  // track whether any questions have been asked (for restart button)
let chatVideoId = null;  // the last report's video_id (for legacy chat requests)
let chatReportKey = null;  // the last report's key (for task 11 chat requests)
let inputHistory = [];  // text of each sent question (for up/down navigation)
let inputHistoryIndex = -1;  // -1 = current unsent input; 0..len-2 = history position
// The recall history belongs to the view (user, 2026-12-12): entering a
// report view snapshots it — the view's own entries ([Source], the initial
// questions, the stored conversation, what was typed there) land after the
// snapshot — and "New Chat" restores it, so a context-free chat never
// recalls another conversation's questions.  What was typed before entering
// the view survives.
let inputHistoryBase = null;
function beginReportInputs() {
  if (inputHistoryBase !== null) inputHistory = inputHistoryBase.slice();
  inputHistoryBase = inputHistory.slice();
  inputHistoryIndex = -1;
}
function endReportInputs() {
  if (inputHistoryBase !== null) inputHistory = inputHistoryBase.slice();
  inputHistoryBase = null;
  inputHistoryIndex = -1;
}
let chapterMap = new Map();  // chapter element → 1-based index (rebuilt per draw())

// Query chat DOM refs (runs after defer loads the script post-DOM-parse).
chatSection = document.querySelector("#chat");
chatInput = document.querySelector("#chat-input");
chatSend = document.querySelector("#chat-send");
chatRestart = document.querySelector("#chat-restart");
chatHint = document.querySelector("#chat-hint");
chatMessages = document.querySelector("#chat-messages");  // bubble container
// Save reference to the chat section (now inside chat-panel) so we can re-add
// it after renderReportTabs clears the panel content.
let chatPanelChatSection = chatSection;

// Enable the merged chat button (send, or stop while a chat job runs) from
// the job state (button starts disabled in HTML).
if (chatSend) updateChatButtons();

// Every event type the run sends (events.py); "error" is both the server's
// event and the EventSource's own connection error — only an event whose
// data is a string is a run event (the connection error has none, and the
// browser reconnects by itself, so it changes nothing).
const EVENT_TYPES = ["metadata", "transcript", "cache", "history",
  "stage_start", "stage_end", "token", "notice", "chapters",
  "done", "error", "cancelled", "chat_token", "chat_done"];

const IDLE = "Paste a link and press Summarize.";

// ── the footer, and the job that is already running (32b, 32f) ──────────────

fetch("/api/info", { headers: { "X-Skim-Token": token } })
  .then((r) => r.json())
  .then((info) => {
    const footVersion = document.querySelector("#settings-panel footer .foot-version");
    if (footVersion) {
      footVersion.textContent = `skim this ${info.version} · ${info.server} server`;
    }
    // A finished job is history, not a live run: adopt it so the report area
    // shows it again, but let the pill start clean (user, 2026-12-05).
    if (info.job && info.job.id) attach(info.job.id, false, !!info.job.finished);
  });

// ── helpers ──────────────────────────────────────────────────────────────────

function setOptions(select, entries, selected) {
  while (select.firstChild) {
    select.removeChild(select.firstChild);
  }
  for (const entry of entries) {
    const option = document.createElement("option");
    option.value = entry.value;
    option.textContent = entry.label;
    select.appendChild(option);
  }
  select.value = entries.some((e) => e.value === selected)
    ? selected
    : entries[0].value;
}

function modelEntries(preferred) {
  const entries = [{ value: "", label: "automatic" }];
  for (const name of listedModels || []) {
    entries.push({ value: name, label: name });
  }
  if (preferred && !entries.some((e) => e.value === preferred)) {
    // saved but no longer listed by the server: keep it selectable
    entries.push({ value: preferred, label: preferred + " (saved)" });
  }
  return entries;
}

// ── draw: the blocks of the state, as elements ───────────────────────────────

// Draw a pace block: SVG chart of speaking pace with chapter marks, scale,
// average label, grid line, and moving average trend line.
function drawPace(block) {
  const svgNS = "http://www.w3.org/2000/svg";
  const figure = document.createElement("figure");
  figure.className = "pace";

  const chartDiv = document.createElement("div");
  chartDiv.className = "pace-chart";

  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("viewBox", "0 0 600 120");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", block.text);

  // Find the highest wpm: bars fill the whole viewBox height
  const maxWpm = Math.max(...block.bars.map((b) => b.wpm), 1);
  const viewBoxH = 120;

  // Append scale before the svg (flex row: scale → svg → avg)
  const scaleDiv = document.createElement("div");
  scaleDiv.className = "pace-scale";
  for (const label of block.scale) {
    const span = document.createElement("span");
    span.textContent = label;
    scaleDiv.appendChild(span);
  }
  chartDiv.appendChild(scaleDiv);

  // Draw bars — highest bar reaches the top (y=0)
  for (const bar of block.bars) {
    const x = (bar.start / block.span) * 600;
    const w = ((bar.end - bar.start) / block.span) * 600;
    const h = (bar.wpm / maxWpm) * viewBoxH;

    const link = document.createElementNS(svgNS, "a");
    link.setAttribute("href", bar.href);
    link.setAttribute("target", "_blank");

    const rect = document.createElementNS(svgNS, "rect");
    // Not "bar": the header's .bar rule sets height: 56px, and SVG2 makes
    // height a CSS geometry property — a rect named "bar" renders 56 units
    // tall with its base floating off the zero line (user, 2026-12-12).
    rect.setAttribute("class", "pace-bar");
    rect.setAttribute("x", String(x));
    rect.setAttribute("width", String(Math.max(w - 2, 1)));
    rect.setAttribute("height", String(h));
    rect.setAttribute("y", String(viewBoxH - h));

    const title = document.createElementNS(svgNS, "title");
    title.textContent = bar.label;
    rect.appendChild(title);
    link.appendChild(rect);

    svg.appendChild(link);
  }

  // Draw grid line (horizontal at half height)
  const gridLine = document.createElementNS(svgNS, "line");
  gridLine.setAttribute("class", "grid");
  gridLine.setAttribute("x1", "0");
  gridLine.setAttribute("y1", String(viewBoxH / 2));
  gridLine.setAttribute("x2", "600");
  gridLine.setAttribute("y2", String(viewBoxH / 2));
  svg.appendChild(gridLine);

  // Draw average line (dotted)
  const avgH = (block.average / maxWpm) * viewBoxH;
  const avgLine = document.createElementNS(svgNS, "line");
  avgLine.setAttribute("class", "average");
  avgLine.setAttribute("x1", "0");
  avgLine.setAttribute("y1", String(viewBoxH - avgH));
  avgLine.setAttribute("x2", "600");
  avgLine.setAttribute("y2", String(viewBoxH - avgH));
  svg.appendChild(avgLine);

  // Draw chapter mark lines
  for (const mark of block.marks) {
    const line = document.createElementNS(svgNS, "line");
    line.setAttribute("class", "mark");
    const mx = (mark / block.span) * 600;
    line.setAttribute("x1", String(mx));
    line.setAttribute("y1", "0");
    line.setAttribute("x2", String(mx));
    line.setAttribute("y2", String(viewBoxH));
    svg.appendChild(line);
  }

  // Draw trend as monotone cubic curve (Fritsch-Carlson: slopes at extrema are 0,
  // limited so the curve never exceeds the range of its endpoints)
  if (block.trend && block.trend.length > 1) {
    const points = block.bars.map((bar, i) => ({
      x: ((bar.start + bar.end) / 2 / block.span) * 600,
      y: viewBoxH - (block.trend[i] / maxWpm) * viewBoxH,
    }));
    const n = points.length;
    const m = [];
    for (let i = 1; i < n; i++) m.push((points[i].y - points[i - 1].y) / (points[i].x - points[i - 1].x));
    const d = [0];
    for (let i = 1; i < n - 1; i++) {
      const a = m[i - 1], b = m[i];
      d.push((a === 0 && b === 0) ? 0 : (3 * (a + b)) / (1 / a + 1 / b));
    }
    d.push(0);
    let d_str = "M" + points[0].x + "," + points[0].y;
    for (let i = 1; i < n; i++) {
      const px = points[i - 1].x, py = points[i - 1].y;
      d_str += "C" + (px + (points[i].x - px) / 3) + "," + (py + d[i - 1] * (points[i].x - px) / 3) +
        "," + (px + 2 * (points[i].x - px) / 3) + "," + (py + 2 * d[i] * (points[i].x - px) / 3) +
        "," + points[i].x + "," + points[i].y;
    }
    const path = document.createElementNS(svgNS, "path");
    path.setAttribute("class", "trend");
    path.setAttribute("d", d_str);
    svg.appendChild(path);
  }

  chartDiv.appendChild(svg);

  // Average label positioned at the average's height
  const avgSpan = document.createElement("span");
  avgSpan.className = "pace-avg";
  avgSpan.textContent = block.avg_label;
  const pct = Math.round(block.average / maxWpm * 1000) / 10;
  avgSpan.style.bottom = pct + "%";
  chartDiv.appendChild(avgSpan);

  figure.appendChild(chartDiv);

  // Axis labels
  const axisDiv = document.createElement("div");
  axisDiv.className = "pace-axis";
  for (const label of block.axis) {
    const span = document.createElement("span");
    span.textContent = label;
    axisDiv.appendChild(span);
  }
  figure.appendChild(axisDiv);

  const figcaption = document.createElement("figcaption");
  figcaption.textContent = block.text;
  figure.appendChild(figcaption);

  // Note
  const noteP = document.createElement("p");
  noteP.className = "pace-note";
  noteP.textContent = block.note;
  figure.appendChild(noteP);

  return figure;
}

// Draw the sentiment scale inside a card (no scale-name).
function drawSentimentScale(dim) {
  if (!dim.sentiment) return null;
  const s = dim.sentiment;
  const scaleDiv = document.createElement("div");
  scaleDiv.className = "scale sentiment";

  const track = document.createElement("div");
  track.setAttribute("role", "img");
  track.className = "track";
  track.setAttribute("aria-label",
    "Sentiment: " + s.label + ", on a scale from \u22121 to +1");

  const marker = document.createElement("span");
  marker.className = "marker";
  marker.style.left = s.position + "%";
  track.appendChild(marker);

  const label = document.createElement("span");
  label.className = "marker-label";
  label.textContent = s.label;
  label.style.left = s.label_at + "%";
  track.appendChild(label);

  scaleDiv.appendChild(track);

  const ends = document.createElement("div");
  ends.className = "ends";
  for (const end of s.ends) {
    const span = document.createElement("span");
    span.textContent = end;
    ends.appendChild(span);
  }
  scaleDiv.appendChild(ends);
  return scaleDiv;
}

// Draw the formality scale inside a card.
function drawFormalityScale(dim) {
  if (!dim.formality) return null;
  const f = dim.formality;
  const formDiv = document.createElement("div");
  formDiv.className = "scale formality";

  const name = document.createElement("span");
  name.className = "scale-name";
  // 5d: the localized name from view.js; the English one is the fallback.
  name.textContent = f.name || "Formality";
  formDiv.appendChild(name);

  const ol = document.createElement("ol");
  ol.className = "steps";
  ol.setAttribute("aria-label",
    "Formality: " + f.steps[f.current]);

  const currentIdx = f.current;
  for (let i = 0; i < f.steps.length; i++) {
    const li = document.createElement("li");
    li.textContent = f.steps[i];
    if (i === currentIdx) {
      li.className = "current";
      li.setAttribute("aria-current", "true");
    }
    ol.appendChild(li);
  }
  formDiv.appendChild(ol);
  return formDiv;
}


// Extract YouTube video ID from various URL formats.
function ytVideoId(url) {
  if (!url) return null;
  let m = url.match(/[?&]v=([a-zA-Z0-9_-]{11})/);
  if (m) return m[1];
  m = url.match(/youtu\.be\/([a-zA-Z0-9_-]{11})/);
  if (m) return m[1];
  m = url.match(/youtube\.com\/embed\/([a-zA-Z0-9_-]{11})/);
  if (m) return m[1];
  return null;
}

// Build a YouTube timestamp link; returns null when no video URL is available.
function ytTimestampLink(videoUrl, seconds) {
  const id = ytVideoId(videoUrl);
  if (!id) return null;
  return "https://www.youtube.com/watch?v=" + id + "&t=" + seconds + "s";
}

// Create a clickable timestamp element (anchor or plain text).
function makeTimestamp(seconds, videoUrl) {
  const el = document.createElement("div");
  el.className = "transcript-timestamp";
  const linkUrl = ytTimestampLink(videoUrl, seconds);
  if (linkUrl) {
    const a = document.createElement("a");
    a.href = linkUrl;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.textContent = SkimView.formatTime(seconds);
    el.appendChild(a);
  } else {
    el.textContent = SkimView.formatTime(seconds);
  }
  return el;
}

// The popup's window structure (Área 29c): group lines into fixed 30-second
// windows and concatenate all lines whose start falls in one.  Every bucket
// timestamp sits on a 30-s boundary — the exception is a chapter bucket,
// which shows the chapter's real start: the same value as its summary on the
// main page.  A chapter starting in the first half of a window (under 15 s
// in) takes the whole window as its text, labelled with its start (a
// little pre-chapter prefix keeps it a full window long); in the second half
// the window splits — a normal bucket up to the chapter, then the chapter
// bucket, extended by one window when its span would be under 15 s so it is
// never too short — and normal 30-s windows resume on the next boundary.
// Pure: the original view, the translation view and the side-by-side grid
// all render from the same window list.
function transcriptWindows(lines, chapters) {
  const WINDOW_SECONDS = 30;
  const MIN_CHUNK_SECONDS = 15;
  const windows = [];
  let lastChapterShown = -1;  // chapters already rendered
  const lineStart = (line) => Math.trunc(Number(line[0]) || 0);

  for (let i = 0; i < lines.length; i++) {
    const firstStart = lineStart(lines[i]);
    const windowStart = firstStart - (firstStart % WINDOW_SECONDS);  // snap to 30-s boundary

    // Check for a new chapter starting in this window.
    const chapter = chapters
      ? (() => {
          for (let c = lastChapterShown + 1; c < chapters.length; c++) {
            const ch = chapters[c];
            // A chapter belongs to this window if its start falls inside it.
            if (Number(ch.start) >= windowStart && Number(ch.start) < windowStart + WINDOW_SECONDS) {
              return ch;
            }
          }
          return null;
        })()
      : null;

    if (chapter) {
      const chapterStart = Math.trunc(Number(chapter.start) || 0);
      const tailLen = chapterStart - windowStart;  // 0..WINDOW_SECONDS-1

      // Lines of the window that start before the chapter (the tail).
      let tailCount = 0;
      for (let j = i; j < lines.length; j++) {
        const s = lineStart(lines[j]);
        if (s >= chapterStart || s >= windowStart + WINDOW_SECONDS) break;
        tailCount++;
      }
      // Split the window at the chapter start only when the pre-chapter
      // tail is long enough to stand as its own bucket; a short tail
      // stays inside the chapter bucket (the text then opens with up to
      // 15 s of the previous chapter — the timestamp still shows the
      // chapter's real start and the passage keeps a full window's text).
      const split = tailLen >= MIN_CHUNK_SECONDS && tailCount > 0;

      // Where the chapter bucket's text ends: the next 30-s boundary
      // after the chapter start, extended by one window when that span
      // would be under 15 s, so the first chapter passage is never too
      // short — unless another chapter starts in the extended range.
      let end = windowStart + WINDOW_SECONDS;
      if (split && end - chapterStart < MIN_CHUNK_SECONDS) {
        let nextChapter = false;
        for (let c = lastChapterShown + 1; c < chapters.length; c++) {
          const s = Math.trunc(Number(chapters[c].start) || 0);
          if (s >= windowStart + WINDOW_SECONDS && s < windowStart + 2 * WINDOW_SECONDS) {
            nextChapter = true;
          }
        }
        if (!nextChapter) end = windowStart + 2 * WINDOW_SECONDS;
      }

      // Tail bucket: the window lines between windowStart and the chapter.
      if (split) {
        windows.push({ kind: "bucket", tail: true, start: windowStart, end: chapterStart });
      }
      // Chapter bucket: from the chapter start (when split) or the window
      // start (when the short tail stays inside) to `end`.  Both title
      // versions travel with the window: the stored one and the report's
      // translation (null when there is none) — the popup shows the one
      // matching the text version on screen (Área 29c).
      windows.push({ kind: "chapter", start: split ? chapterStart : windowStart, end,
                     title: chapter.title,
                     translatedTitle: chapter.translated_title || null });
      lastChapterShown = chapters.indexOf(chapter);
      // Skip every line the chapter bucket consumed (the lines are time-sorted).
      while (i < lines.length && lineStart(lines[i]) < end) i++;
      i--;  // the loop's increment lands on the next window
      continue;
    }

    // A plain 30-s window (no chapter crossing).
    let j = i + 1;
    for (; j < lines.length; j++) {
      const s = lineStart(lines[j]);
      if (s - windowStart >= WINDOW_SECONDS) break;
    }
    windows.push({ kind: "bucket", start: windowStart, end: windowStart + WINDOW_SECONDS });
    i = j - 1;  // next iteration starts at the next window
  }
  return windows;
}

// The text of one window: the lines whose start falls in [win.start, win.end),
// concatenated; spaces before common punctuation marks (", . ? ! ; :") are
// stripped, and a chapter window cuts its leading partial sentence so the
// chapter starts with a whole one.
function windowText(lines, win) {
  let text = "";
  for (const line of lines) {
    const s = Math.trunc(Number(line[0]) || 0);
    if (s < win.start) continue;
    if (s >= win.end) break;
    const segment = line[1] || "";
    if (text && segment) text += " " + segment;
    else text = segment;
  }
  text = text.replace(/[\s\u00a0]+([,.?!;:])/g, "$1").trim();
  if (win.kind === "chapter") text = startAtSentence(text);
  return text;
}

// Open a modal popup showing the full transcript.
// Accepts structured data: lines [[start, text]] + chapters [{start, end, title}].
// Renders each line with its actual YouTube timestamp, grouped by chapter headings.
// opts (Área 29c): {reportKey, targetLang, translation} — the stored report's
// key (the translate button's job), the report's language (the translation
// target) and an already-stored translation.  With a translation the header
// gains the Original | Translation | Side by side control; without one it
// offers "Get translation" (the server decides — a YouTube track first, the
// model after — and the progress arrives on the popup's own event stream).
function showTranscriptPopup(lines, chapters, language, videoUrl, opts) {
  opts = opts || {};
  const reportKey = opts.reportKey || null;
  const targetLang = opts.targetLang || null;
  let translation = opts.translation && opts.translation.lines && opts.translation.lines.length
    ? opts.translation
    : null;
  let mode = "original";        // "original" | "translated" | "side"
  let translating = false;      // the job runs
  let progress = null;          // {index, total} of the running job
  let statusText = "";          // the controls' status line (errors, notices)
  let sameLang = false;         // the server said the languages match: no button
  let translateSource = null;   // the popup's EventSource (null: none)

  const overlay = document.createElement("div");
  overlay.className = "transcript-overlay";
  overlay.setAttribute("role", "dialog");
  overlay.setAttribute("aria-label", "Full transcript");

  const modal = document.createElement("div");
  modal.className = "transcript-modal";

  const heading = document.createElement("h3");
  heading.textContent = "Full Transcript" + (language ? " (" + languageLabel(language) + ")" : "");
  modal.appendChild(heading);

  const controls = document.createElement("div");
  controls.className = "transcript-controls";
  modal.appendChild(controls);

  const container = document.createElement("div");
  container.className = "transcript-body";

  // Same language ignoring the region ("pt-BR" == "pt") — the server's rule
  // (jobs._same_base_lang); when the two match there is nothing to translate.
  const sameBaseLang = (a, b) => {
    if (!a || !b) return false;
    const base = (s) => String(s).trim().toLowerCase().replace(/_/g, "-").split("-")[0];
    return base(a) === base(b);
  };
  const canTranslate = () =>
    !translation && !sameLang && !!reportKey && !sameBaseLang(language, targetLang);

  function renderControls() {
    controls.replaceChildren();
    modal.classList.toggle("transcript-modal-side", mode === "side");
    if (translation) {
      // The segmented control: Original | Translation | Side by side.
      const seg = document.createElement("div");
      seg.className = "transcript-seg";
      seg.setAttribute("role", "group");
      seg.setAttribute("aria-label", "Transcript view");
      const choices = [["original", "Original"], ["translated", "Translation"], ["side", "Side by side"]];
      for (const [value, label] of choices) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "transcript-seg-btn" + (mode === value ? " active" : "");
        b.textContent = label;
        b.setAttribute("aria-pressed", mode === value ? "true" : "false");
        b.disabled = translating;
        b.addEventListener("click", () => {
          if (mode === value) return;
          mode = value;
          renderControls();
          renderBody();
        });
        seg.appendChild(b);
      }
      controls.appendChild(seg);
    } else if (canTranslate()) {
      // No translation yet: the only view is the original, plus the button.
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "transcript-translate-btn";
      btn.textContent = translating
        ? "Translating…" + (progress ? " (" + progress.index + "/" + progress.total + ")" : "")
        : "Get translation";
      btn.disabled = translating;
      btn.addEventListener("click", startTranslation);
      controls.appendChild(btn);
    }
    if (statusText) {
      const st = document.createElement("span");
      st.className = "transcript-status";
      st.textContent = statusText;
      controls.appendChild(st);
    }
  }

  function startTranslation() {
    if (translating || !reportKey) return;
    translating = true;
    progress = null;
    statusText = "";
    renderControls();
    fetch("/api/translate", {
      method: "POST",
      headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
      body: JSON.stringify({ report_key: reportKey }),
    })
      .then((r) => r.json().then((d) => ({ status: r.status, d })))
      .then(({ status, d }) => {
        if (status === 202 && d && d.job) {
          attachTranslateStream(d.job);
          return;
        }
        translating = false;
        statusText = status === 409
          ? "A run is already in progress — wait for it and try again."
          : (d && d.error) || "Could not start the translation.";
        renderControls();
      })
      .catch(() => {
        translating = false;
        statusText = "Could not reach the server.";
        renderControls();
      });
  }

  function attachTranslateStream(jobId) {
    const src = new EventSource("/api/events/" + jobId);
    translateSource = src;
    src.addEventListener("translate_progress", (event) => {
      if (translateSource !== src || typeof event.data !== "string") return;
      const e = JSON.parse(event.data);
      progress = { index: e.index, total: e.total };
      renderControls();
    });
    src.addEventListener("translate_done", (event) => {
      if (translateSource !== src || typeof event.data !== "string") return;
      const e = JSON.parse(event.data);
      src.close();
      translateSource = null;
      translating = false;
      progress = null;
      // The state keeps the translation: a reopened popup has it.
      state = SkimView.reduce(state, e);
      if (e.translation) {
        translation = e.translation;
        mode = "original";  // the default after translating (the user switches by hand)
        statusText = "";
      } else {
        sameLang = e.source === "same";
        statusText = sameLang
          ? "The transcript is already in the chosen language."
          : "No translation available.";
      }
      renderControls();
      renderBody();
    });
    src.addEventListener("error", (event) => {
      // The job's own error event (a string data); the EventSource's own
      // connection error (no data) changes nothing — the browser reconnects.
      if (translateSource !== src || typeof event.data !== "string") return;
      const e = JSON.parse(event.data);
      src.close();
      translateSource = null;
      translating = false;
      progress = null;
      statusText = (e && e.message) || "Translation failed.";
      renderControls();
    });
  }

  function sideCell(srcLines, win, url) {
    const cell = document.createElement("div");
    cell.className = "transcript-side-cell";
    cell.appendChild(makeTimestamp(win.start, url));
    const textLine = document.createElement("p");
    textLine.className = "transcript-line";
    textLine.textContent = windowText(srcLines, win);
    cell.appendChild(textLine);
    return cell;
  }

  function renderBody() {
    container.replaceChildren();
    container.className = "transcript-body" + (mode === "side" ? " transcript-side" : "");
    if (!lines || !lines.length) {
      const emptyMsg = document.createElement("p");
      emptyMsg.className = "transcript-empty";
      emptyMsg.textContent = language
        ? "No transcript available for this video (" + language + ")."
        : "No transcript available for this video.";
      container.appendChild(emptyMsg);
      return;
    }
    // The windows come from the lines being shown; the side-by-side grid
    // uses the original's windows so both columns stay aligned row by row.
    const srcLines = mode === "translated" ? translation.lines : lines;
    const side = mode === "side";
    const windows = transcriptWindows(srcLines, chapters);
    for (const win of windows) {
      const text = windowText(srcLines, win);
      if (win.tail && !text) continue;  // an empty pre-chapter tail adds nothing
      if (side) {
        if (win.kind === "chapter") {
          // The chapter heading follows the versions on screen: one cell
          // per column — the original title over the original text, the
          // translated one over the translation (the timestamp sits in the
          // text row below, aligned per column).  Without a translated
          // title the heading spans both columns as a single title.
          const head = document.createElement("div");
          head.className = win.translatedTitle
            ? "transcript-side-chapter transcript-side-chapter-cols"
            : "transcript-side-chapter";
          const titles = win.translatedTitle ? [win.title, win.translatedTitle] : [win.title];
          for (const t of titles) {
            const titleDiv = document.createElement("div");
            titleDiv.className = "transcript-side-chapter-title";
            titleDiv.textContent = t;
            head.appendChild(titleDiv);
          }
          container.appendChild(head);
        }
        const row = document.createElement("div");
        row.className = "transcript-side-row";
        row.appendChild(sideCell(lines, win, videoUrl));             // original
        row.appendChild(sideCell(translation.lines, win, videoUrl));  // translation
        container.appendChild(row);
      } else {
        const bucketDiv = document.createElement("div");
        bucketDiv.className = "transcript-bucket" + (win.kind === "chapter" ? " transcript-chapter-bucket" : "");
        if (win.kind === "chapter") {
          // Chapter bucket: the title on its own full width row — the one
          // matching the text on screen (translation view: the report's
          // translated title when there is one) — then the timestamp (the
          // chapter's real start) and the text.
          const titleText = (mode === "translated" && win.translatedTitle) ? win.translatedTitle : win.title;
          const titleDiv = document.createElement("div");
          titleDiv.className = "transcript-chapter-title";
          titleDiv.textContent = titleText;
          bucketDiv.appendChild(titleDiv);
          bucketDiv.appendChild(makeTimestamp(win.start, videoUrl));
          const contentDiv = document.createElement("div");
          contentDiv.className = "transcript-content";
          const textLine = document.createElement("p");
          textLine.className = "transcript-line";
          textLine.textContent = text;
          contentDiv.appendChild(textLine);
          bucketDiv.appendChild(contentDiv);
        } else {
          bucketDiv.appendChild(makeTimestamp(win.start, videoUrl));
          const textLine = document.createElement("p");
          textLine.className = "transcript-line";
          textLine.textContent = text;
          bucketDiv.appendChild(textLine);
        }
        container.appendChild(bucketDiv);
      }
    }
  }

  renderControls();
  renderBody();
  modal.appendChild(container);

  const closeBtn = document.createElement("button");
  closeBtn.className = "btn";
  closeBtn.textContent = "Close";
  closeBtn.addEventListener("click", () => overlay.remove());
  modal.appendChild(closeBtn);

  overlay.addEventListener("click", (e) => { if (e.target === overlay) overlay.remove(); });
  overlay.appendChild(modal);
  document.body.appendChild(overlay);
}
// The description as elements: URLs and timestamps become links (a single
// <p>, pre-wrap — the description is free text).  Both the original and the
// translation render through it (Área 29: the description popup).
function descriptionParagraph(text, videoUrl) {
  const p = document.createElement("p");
  p.className = "transcript-desc";
  p.style.whiteSpace = "pre-wrap";

  // Parse the description text to find URLs and timestamps,
  // converting them to clickable links.
  const urlRe = /https?:\/\/[^\s<>"'`]+/g;
  const tsRe = /(?<!\d:)(\d{1,2}:\d{2})(?!\d)/g;
  let m, lastEnd = 0;
  const matches = [];

  // Collect URLs with their ranges.
  urlRe.lastIndex = 0;
  const urlRanges = [];
  while ((m = urlRe.exec(text)) !== null) {
    urlRanges.push([m.index, m.index + m[0].length]);
  }

  // Find timestamps that are NOT inside any URL.
  for (let i = 0; i <= urlRanges.length; i++) {
    const segStart = i === 0 ? 0 : urlRanges[i - 1][1];
    const segEnd = i === urlRanges.length ? text.length : urlRanges[i][0];
    if (segStart >= segEnd) continue;
    const seg = text.slice(segStart, segEnd);
    tsRe.lastIndex = 0;
    while ((m = tsRe.exec(seg)) !== null) {
      matches.push({
        type: "ts",
        start: segStart + m.index,
        end: segStart + m.index + m[0].length,
        value: m[0],
      });
    }
  }

  // Add URLs.
  urlRe.lastIndex = 0;
  while ((m = urlRe.exec(text)) !== null) {
    matches.push({
      type: "url",
      start: m.index,
      end: m.index + m[0].length,
      value: m[0],
    });
  }

  matches.sort((a, b) => a.start - b.start);

  // Build the paragraph: text nodes and anchor elements in order.
  for (const match of matches) {
    if (match.start > lastEnd) {
      p.appendChild(document.createTextNode(text.slice(lastEnd, match.start)));
    }
    if (match.type === "url") {
      const a = document.createElement("a");
      a.href = match.value;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = match.value;
      p.appendChild(a);
    } else if (match.type === "ts" && videoUrl) {
      const a = document.createElement("a");
      const parts = match.value.split(":");
      const seconds = parseInt(parts[0], 10) * 60 + parseInt(parts[1], 10);
      let href = videoUrl;
      const qIdx = href.indexOf("?");
      if (qIdx !== -1) {
        href += "&t=" + seconds;
      } else {
        href += "?t=" + seconds;
      }
      a.href = href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = match.value;
      p.appendChild(a);
    }
    lastEnd = match.end;
  }
  if (lastEnd < text.length) {
    p.appendChild(document.createTextNode(text.slice(lastEnd)));
  }
  return p;
}

// Open a modal popup showing the full original video description.
// opts (Área 29): {reportKey, translation} — the stored report's key (the
// translate button's job) and an already-stored translation (the text).  The
// header gains the Original | Translation | Side by side control once a
// translation exists; without one it offers "Get translation" (the model,
// in one call — a description has no tracks, so no progress chunks).  The
// description's own language is not known, so there is no same-language
// check: the button is always offered when there is a report to store under.
function showDescriptionPopup(text, videoUrl, opts) {
  if (!text || !text.trim()) return;
  opts = opts || {};
  const reportKey = opts.reportKey || null;
  let translation = opts.translation || null;  // the translated text (a string)
  let mode = "original";        // "original" | "translated" | "side"
  let translating = false;      // the job runs
  let statusText = "";          // the controls' status line (errors)
  let translateSource = null;   // the popup's EventSource (null: none)

  const overlay = document.createElement("div");
  overlay.className = "transcript-overlay";
  overlay.setAttribute("role", "dialog");
  overlay.setAttribute("aria-label", "Original video description");

  const modal = document.createElement("div");
  modal.className = "transcript-modal";

  const heading = document.createElement("h3");
  heading.textContent = "Original Description";
  modal.appendChild(heading);

  const controls = document.createElement("div");
  controls.className = "transcript-controls";
  modal.appendChild(controls);

  const body = document.createElement("div");
  body.className = "transcript-body";

  function renderControls() {
    controls.replaceChildren();
    modal.classList.toggle("transcript-modal-side", mode === "side");
    if (translation) {
      // The segmented control: Original | Translation | Side by side.
      const seg = document.createElement("div");
      seg.className = "transcript-seg";
      seg.setAttribute("role", "group");
      seg.setAttribute("aria-label", "Description view");
      const choices = [["original", "Original"], ["translated", "Translation"], ["side", "Side by side"]];
      for (const [value, label] of choices) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "transcript-seg-btn" + (mode === value ? " active" : "");
        b.textContent = label;
        b.setAttribute("aria-pressed", mode === value ? "true" : "false");
        b.disabled = translating;
        b.addEventListener("click", () => {
          if (mode === value) return;
          mode = value;
          renderControls();
          renderBody();
        });
        seg.appendChild(b);
      }
      controls.appendChild(seg);
    } else if (reportKey) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "transcript-translate-btn";
      btn.textContent = translating ? "Translating…" : "Get translation";
      btn.disabled = translating;
      btn.addEventListener("click", startTranslation);
      controls.appendChild(btn);
    }
    if (statusText) {
      const st = document.createElement("span");
      st.className = "transcript-status";
      st.textContent = statusText;
      controls.appendChild(st);
    }
  }

  function startTranslation() {
    if (translating || !reportKey) return;
    translating = true;
    statusText = "";
    renderControls();
    fetch("/api/translate", {
      method: "POST",
      headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
      body: JSON.stringify({ report_key: reportKey, what: "description" }),
    })
      .then((r) => r.json().then((d) => ({ status: r.status, d })))
      .then(({ status, d }) => {
        if (status === 202 && d && d.job) {
          attachTranslateStream(d.job);
          return;
        }
        translating = false;
        statusText = status === 409
          ? "A run is already in progress — wait for it and try again."
          : (d && d.error) || "Could not start the translation.";
        renderControls();
      })
      .catch(() => {
        translating = false;
        statusText = "Could not reach the server.";
        renderControls();
      });
  }

  function attachTranslateStream(jobId) {
    const src = new EventSource("/api/events/" + jobId);
    translateSource = src;
    src.addEventListener("translate_done", (event) => {
      if (translateSource !== src || typeof event.data !== "string") return;
      const e = JSON.parse(event.data);
      if (e.what !== "description") return;  // not this popup's job
      src.close();
      translateSource = null;
      translating = false;
      // The state keeps the translation: a reopened popup has it.
      state = SkimView.reduce(state, e);
      if (e.translation && e.translation.text) {
        translation = e.translation.text;
        mode = "original";  // the default after translating (the user switches by hand)
        statusText = "";
      } else {
        statusText = "No translation available.";
      }
      renderControls();
      renderBody();
    });
    src.addEventListener("error", (event) => {
      // The job's own error event (a string data); the EventSource's own
      // connection error (no data) changes nothing — the browser reconnects.
      if (translateSource !== src || typeof event.data !== "string") return;
      const e = JSON.parse(event.data);
      src.close();
      translateSource = null;
      translating = false;
      statusText = (e && e.message) || "Translation failed.";
      renderControls();
    });
  }

  function renderBody() {
    body.replaceChildren();
    body.className = "transcript-body" + (mode === "side" ? " transcript-side" : "");
    if (mode === "side") {
      // Two aligned columns: the original on the left, the translation on
      // the right (each parses its own URLs and timestamps into links).
      const row = document.createElement("div");
      row.className = "transcript-side-row";
      const left = document.createElement("div");
      left.className = "transcript-side-cell";
      left.appendChild(descriptionParagraph(text, videoUrl));
      const right = document.createElement("div");
      right.className = "transcript-side-cell";
      right.appendChild(descriptionParagraph(translation, videoUrl));
      row.appendChild(left);
      row.appendChild(right);
      body.appendChild(row);
    } else {
      body.appendChild(descriptionParagraph(mode === "translated" ? translation : text, videoUrl));
    }
  }

  renderControls();
  renderBody();
  modal.appendChild(body);

  const closeBtn = document.createElement("button");
  closeBtn.className = "btn";
  closeBtn.textContent = "Close";
  closeBtn.addEventListener("click", () => overlay.remove());
  modal.appendChild(closeBtn);

  overlay.addEventListener("click", (e) => { if (e.target === overlay) overlay.remove(); });
  overlay.appendChild(modal);
  document.body.appendChild(overlay);
}
// Chapter sources, in preference order: the chapters event (state.chapters),
// the metadata event (block.chapters — YouTube metadata), then the chapters
// stored on the report (state.report.chapters).  A stored report opened from
// the history receives only history + done events, and the done video dict
// (Report.to_dict, the CLI output format) carries no chapters — but the
// report's top-level chapters do, and they are the same data the chapters
// event sends on a live run.
function chapterSources(block) {
  const candidates = [state.chapters, block.chapters, state.report && state.report.chapters];
  for (const c of candidates) {
    if (c && c.length) return c;
  }
  return null;
}

// A window start — or the split at a chapter start — can fall mid-sentence
// (the previous sentence ran across it).  When that happens the text of a
// chapter bucket would begin with the tail of the previous sentence.  Cut
// the leading partial sentence so each chapter starts with a whole
// sentence: if the text does not open with an initial, drop everything up
// to the first sentence end that a capitalized sentence follows.  (A
// boundary that falls between sentences leaves the text untouched.)
function startAtSentence(text) {
  if (!text || /^[A-ZÀ-ÖØ-Þ"“'‘]/.test(text)) return text;
  const m = text.match(/^[^.!?]*[.!?]\s+(?=[A-ZÀ-ÖØ-Þ"“'‘])/);
  if (m && m[0].length < text.length) return text.slice(m[0].length);
  return text;
}

// 51-03: the Q&A answers and the follow-up chat may carry markdown from the
// LLM (bold, italic, links).  SkimView.markdownLines parses the text into
// lines of segments; this builds the elements from them.  The LLM's text only
// ever becomes node text, so nothing it writes can become markup.
// 31 (prototype, user 2026-12-12): block-level markdown — SkimView.markdownBlocks
// parses headings, fenced code, blockquote, hr, tables, task lists and nested
// lists; each block becomes elements (h1…h6, pre>code, blockquote, hr, table,
// ul/ol with li — and checkbox inputs for task boxes).
function appendMarkdownSegments(segments, parent) {
  for (const seg of segments) {
    let node = document.createTextNode(seg.text);
    if (seg.href !== null) {
      const a = document.createElement("a");
      a.href = seg.href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.appendChild(node);
      node = a;
    }
    if (seg.code) {
      const code = document.createElement("code");
      code.appendChild(node);
      node = code;
    }
    if (seg.strike) {
      const s = document.createElement("s");
      s.appendChild(node);
      node = s;
    }
    if (seg.bold || seg.italic) {
      const outer = document.createElement("b");
      const inner = (seg.bold && seg.italic) ? document.createElement("i") : outer;
      inner.appendChild(node);
      if (inner !== outer) outer.appendChild(inner);
      node = outer;
    }
    parent.appendChild(node);
  }
}

// A list block → its ul/ol: items at increasing depth nest inside the parent
// li; siblings at the same depth share one list element.  ``into`` on a stack
// entry is the array that node's siblings live in (roots, or the parent's
// children when the node was pushed as a child).
function buildMarkdownList(block) {
  const roots = [];
  const stack = [];  // [{depth, node, into}]
  for (const item of block.items) {
    const node = { segments: item.segments, task: item.task, ordered: item.ordered, children: [] };
    while (stack.length && stack[stack.length - 1].depth > item.depth) stack.pop();
    if (!stack.length) {
      roots.push(node);
      stack.push({ depth: item.depth, node: node, into: null });
    } else {
      const top = stack[stack.length - 1];
      if (top.depth === item.depth) {
        (top.into || roots).push(node);
        stack[stack.length - 1] = { depth: item.depth, node: node, into: top.into };
      } else {
        top.node.children.push(node);
        stack.push({ depth: item.depth, node: node, into: top.node.children });
      }
    }
  }
  const fill = (items, into) => {
    let cur = null;
    for (const item of items) {
      const want = item.ordered ? "ol" : "ul";
      if (!cur || cur.tagName !== want) {
        cur = document.createElement(want);
        into.appendChild(cur);
      }
      const li = document.createElement("li");
      if (item.task) {
        const box = document.createElement("input");
        box.type = "checkbox";
        box.disabled = true;
        box.checked = item.task === "checked";
        li.appendChild(box);
      }
      appendMarkdownSegments(item.segments, li);
      if (item.children.length) fill(item.children, li);
      cur.appendChild(li);
    }
  };
  const root = document.createElement(block.ordered ? "ol" : "ul");
  fill(roots, root);
  return root;
}

function renderMarkdownInto(parent, text) {
  const blocks = SkimView.markdownBlocks(String(text));
  for (const block of blocks) {
    if (block.kind === "paragraph") {
      block.lines.forEach((segs, idx) => {
        if (idx > 0) parent.appendChild(document.createElement("br"));
        appendMarkdownSegments(segs, parent);
      });
    } else if (block.kind === "heading") {
      const h = document.createElement("h" + Math.min(6, Math.max(1, block.level)));
      appendMarkdownSegments(block.segments, h);
      parent.appendChild(h);
    } else if (block.kind === "code") {
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      if (block.lang) code.setAttribute("data-lang", block.lang);
      code.textContent = block.lines.join("\n");
      pre.appendChild(code);
      parent.appendChild(pre);
    } else if (block.kind === "quote") {
      const q = document.createElement("blockquote");
      block.lines.forEach((segs, idx) => {
        if (idx > 0) q.appendChild(document.createElement("br"));
        appendMarkdownSegments(segs, q);
      });
      parent.appendChild(q);
    } else if (block.kind === "hr") {
      parent.appendChild(document.createElement("hr"));
    } else if (block.kind === "table") {
      const table = document.createElement("table");
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const cell of block.header) {
        const th = document.createElement("th");
        appendMarkdownSegments(cell, th);
        htr.appendChild(th);
      }
      thead.appendChild(htr);
      table.appendChild(thead);
      const tbody = document.createElement("tbody");
      for (const row of block.rows) {
        const tr = document.createElement("tr");
        for (const cell of row) {
          const td = document.createElement("td");
          appendMarkdownSegments(cell, td);
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      parent.appendChild(table);
    } else if (block.kind === "list") {
      parent.appendChild(buildMarkdownList(block));
    }
  }
}

function draw() {
  chapterMap = new Map();  // rebuild on every update (refs are recreated).
  const blocks = SkimView.blocks(state);
  const blocksPerSection = categorizeBlocks(state, blocks);

  // Update section versions for unread tracking BEFORE the panels render, so
  // a dot shows in the same draw the content lands (rendering first left the
  // dot one event behind).  Content that lands on the ACTIVE tab is being
  // looked at, so it is marked read as it arrives: the blue dot is only for
  // content generated in a different tab (user, 2026-12-03).
  const tabNames = ["summary", "chapters", "analysis", "chat"];
  for (const tabName of tabNames) {
    const current = (blocksPerSection.sections[tabName] || []).length;
    if (current > sectionVersions[tabName]) {
      sectionVersions[tabName] = current;
      if (tabName === activeReportTab) lastViewedVersions[tabName] = current;
    }
  }

  renderReportTabs(blocksPerSection);
  renderResultBlocks(state, blocks);

  const isBusy = jobId !== null && !SkimView.finished(state);
  report.classList.toggle("busy", isBusy);
  // The hint only exists while idle: during a run the header pill carries
  // the state (the old "Working…" hint made no sense — user, 2026-12-02).
  reportHint.textContent = IDLE;
  reportHint.hidden = isBusy || result.firstChild !== null;
  // Show rerun button when a report is displayed (not the hint).
  if (reportTitleBar) {
    reportTitleBar.hidden = result.firstChild === null || viewingStoredChat;
  }
  if (reportRerun) {
    reportRerun.hidden = result.firstChild === null;
  }
  if (reportDiscard) {
    reportDiscard.hidden = result.firstChild === null;
  }
  // Hide copy feedback when starting a new run.
  if (reportCopyFeedback) {
    reportCopyFeedback.classList.remove("visible");
  }
  // The header pill's ⏹ (the global Stop) is enabled only while a run is
  // active and not finished: draw() is where every state change settles
  // (including a finished run or a stored report opened from history).
  updateHeaderPending();
  // Update chat empty state: the conversation (initial questions + follow-ups)
  // is one container (#chat-messages, user 2026-12-11); the hint only when
  // there is nothing to show.
  const hasConversation = initialMessages(state).length > 0 ||
      (state.chatMessages && state.chatMessages.length > 0);
  if (chatHint) chatHint.hidden = hasConversation;
  if (chatMessages) chatMessages.hidden = !hasConversation;
  // Delegate chapter clicks to sendChat (no DOM change — tests check HTML).
  if (chapterMap.size > 0 && !state.chatActive) {
    result.onclick = (e) => {
      const chapter = e.target.closest(".chapter");
      if (chapter && chapterMap.has(chapter)) {
        sendChat(chapter.textContent, chapterMap.get(chapter));
      }
    };
  } else {
    result.onclick = null;
  }
}

// Render blocks into the main result element (used by tests).
// Renders ONLY "always visible" blocks (header, title, meta, source,
// progress, terminal blocks, notices).  Tab content is rendered by
// renderReportTabs into per-tab panels.
function renderResultBlocks(state, blocks) {
  const nodes = [];

  for (const block of blocks) {
    const el = document.createElement("div");
    el.className = block.kind;
    const fill = (parent) => {
      parent.textContent = block.text;
    };
    // Title: extract to persistent element, also put in #result for test compatibility.
    if (block.kind === "title") {
      if (block.href) {
        const link = document.createElement("a");
        link.href = block.href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = block.text;
        el.appendChild(link);
      } else {
        el.textContent = block.text;
      }
      nodes.push(el);  // title in #result for tests
      const titleEl = document.getElementById("report-title");
      if (titleEl) {
        titleEl.hidden = false;
        // Clear previous content to avoid duplication on redraw.
        while (titleEl.firstChild) titleEl.removeChild(titleEl.firstChild);
        if (block.href) {
          const link = document.createElement("a");
          link.href = block.href;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = block.text;
          titleEl.appendChild(link);
        } else {
          titleEl.textContent = block.text;
        }
      }
      continue;
    }
    if (block.kind === "header") {
      // Header card: image + metadata (always visible in result).
      const card = document.createElement("div");
      card.className = "video-header";
      const img = document.createElement("img");
      img.src = block.image;
      img.alt = "";
      img.loading = "lazy";
      img.style.cursor = "pointer";
      if (block.video_url) {
        img.addEventListener("click", () => window.open(block.video_url, "_blank"));
      }
      card.appendChild(img);
      const info = document.createElement("div");
      info.className = "header-info";
      if (block.meta_line) {
        const combinedMeta = document.createElement("span");
        combinedMeta.className = "header-meta";
        combinedMeta.textContent = block.meta_line;
        info.appendChild(combinedMeta);
      } else if (block.text) {
        const metaText = document.createElement("span");
        metaText.className = "header-meta";
        metaText.textContent = block.text;
        info.appendChild(metaText);
      }
      if (block.channel) {
        const channelLine = document.createElement("span");
        channelLine.className = "header-channel";
        channelLine.textContent = block.channel;
        info.appendChild(channelLine);
      }
      if (block.translated_title) {
        const transTitle = document.createElement("span");
        transTitle.className = "header-meta header-translated-title";
        transTitle.textContent = "Title: " + block.translated_title;
        info.insertBefore(transTitle, info.firstChild);
      }
      // Duration: its own line (user, 2026-12-06) — not in the meta line
      // nor in the stats line any more.
      if (block.duration) {
        const durLine = document.createElement("span");
        durLine.className = "header-meta header-duration";
        durLine.textContent = "Duration: " + block.duration;
        info.appendChild(durLine);
      }
      if (typeof block.view_count === "number" && block.view_count) {
        const statsLine = document.createElement("span");
        statsLine.className = "header-stats";
        const parts = [];
        parts.push(formatCount(block.view_count));
        if (typeof block.like_count === "number" && block.like_count) {
          parts.push(formatCount(block.like_count) + " likes");
        }
        if (typeof block.comment_count === "number" && block.comment_count) {
          parts.push(formatCount(block.comment_count) + " comments");
        }
        statsLine.textContent = parts.join(" · ");
        info.appendChild(statsLine);
      }
      const extraParts = [];
      if (block.resolution) extraParts.push(block.resolution);
      if (block.upload_date) {
        const d = block.upload_date;
        extraParts.push(d.slice(0, 4) + "-" + d.slice(4, 6) + "-" + d.slice(6, 8));
      }
      if (extraParts.length) {
        const extraLine = document.createElement("span");
        extraLine.className = "header-extra";
        extraLine.textContent = extraParts.join(" · ");
        info.appendChild(extraLine);
      }
      // Chapter count: its own plain line above the transcript link (no link,
      // no nested parens — user, 2026-12-02).
      const allChapters = chapterSources(block);
      if (allChapters && allChapters.length) {
        const chaptersLine = document.createElement("span");
        chaptersLine.className = "header-chapters";
        chaptersLine.textContent = allChapters.length === 1 ? "1 chapter" : allChapters.length + " chapters";
        info.appendChild(chaptersLine);
      }
      if (block.transcript_language) {
        const transcriptLink = document.createElement("a");
        transcriptLink.href = "#";
        transcriptLink.className = "transcript-link";
        const wordCount = block.transcript_word_count;
        const wc = wordCount ? " · " + (wordCount >= 1000 ? (wordCount / 1000).toFixed(1) + "K" : wordCount) + " words" : "";
        transcriptLink.textContent = "View transcript (" + languageLabel(block.transcript_language) + wc + ")";
        transcriptLink.addEventListener("click", (e) => {
          e.preventDefault();
          const lines = block.transcript_lines;
          const chs = chapterSources(block);
          if (lines && lines.length) {
            showTranscriptPopup(lines, chs, block.transcript_language, block.video_url, {
              reportKey: state.reportKey,
              targetLang: state.reportLang,
              translation: state.translation,
            });
          } else if (block.transcript_text) {
            showTranscriptPopup([], null, block.transcript_language, block.video_url);
          }
        });
        info.appendChild(transcriptLink);
      }
      if (block.description && block.description.trim()) {
        const descLink = document.createElement("a");
        descLink.href = "#";
        descLink.className = "transcript-link";
        descLink.textContent = "View original description";
        descLink.addEventListener("click", (e) => {
          e.preventDefault();
          showDescriptionPopup(block.description, block.video_url, {
            reportKey: state.reportKey,
            translation: state.descriptionTranslation,
          });
        });
        info.appendChild(descLink);
      }
      if (block.cache && block.cache.length) {
        const cacheLine = document.createElement("span");
        cacheLine.className = "header-cache";
        cacheLine.textContent = "YouTube data from cache: " + block.cache.join(", ");
        info.appendChild(cacheLine);
      }
      if (state.history) {
        const provLine = document.createElement("span");
        provLine.className = "header-prov";
        provLine.textContent = SkimView.provenanceText(state.history);
        info.appendChild(provLine);
      }
      card.appendChild(info);
      nodes.push(card);
    } else if (block.href !== undefined) {
      // Blocks with href (meta, source): create <a> element.
      const link = document.createElement("a");
      link.href = block.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      fill(link);
      el.appendChild(link);
      nodes.push(el);
    } else {
      // Progress, terminal blocks, notices — simple text.
      fill(el);
      nodes.push(el);
    }
  }
  result.replaceChildren(...nodes);
}

// Route blocks into "always visible" (result) and per-section tabs.
// heading determines the current section; blocks following it go there.
// Returns { always, summary, chapters, analysis, chat }.
function categorizeBlocks(state, blocks) {
  const sections = {
    summary: [], chapters: [], analysis: [], chat: []
  };
  let always = [];
  let currentSection = null;

  for (const block of blocks) {
    const k = block.kind;
    // Always visible: title, meta, source, header (image card),
    // terminal blocks (done/error/cancelled), notices.
    // Meta/source also go to the summary panel (they describe the video).
    // (The running stage lives in the header pill, not in the content.)
    if (["title", "meta", "source", "header",
         "done", "error", "cancelled", "notice"].includes(k)) {
      always.push(block);
      if (["meta", "source"].includes(k)) {
        sections.summary.push(block);
      }
      // The header card is rendered in the summary panel at all times.  It
      // is also kept in #result (DOM/test compatibility), but CSS hides that
      // copy: while a run is in flight #result sits above the tab panels, so
      // a visible card there would show on EVERY tab (user, 2026-12-02); at
      // the terminal #result is hidden entirely.  A visible copy in both
      // places at once would duplicate the card (task 2c).
      if (k === "header") {
        sections.summary.push(block);
      }
      continue;
    }
    // Heading sets the current section context.
    if (k === "heading") {
      const text = block.text;
      if (text === "Summary" || text === "Key points") {
        currentSection = "summary";
      } else if (text === "Chapters" || text === "Sections (detected)") {
        currentSection = "chapters";
      } else if (text === "Analysis") {
        currentSection = "analysis";
      } else if (text === "Questions" || text === "Follow-ups") {
        currentSection = "chat";
      } else {
        currentSection = null;
      }
      always.push(block);  // headings go to #result (tests check for them there)
      continue;
    }
    // Route by current section context.
    switch (currentSection) {
      case "summary":
        if (k === "question" || k === "text" || k === "item") {
          sections.summary.push(block);
        }
        break;
      case "chapters":
        if (k === "chapter" || k === "text" || k === "chapter-notice") {
          sections.chapters.push(block);
        }
        break;
      case "analysis":
        if (k === "analysis" || k === "pace") {
          sections.analysis.push(block);
        }
        break;
      case "chat":
        if (k === "chat-user" || k === "chat-assistant" || k === "question" || k === "text") {
          sections.chat.push(block);
        }
        break;
    }
  }
  return { always, sections };
}


// Render blocks into report tabs.
// Prototype (2026-12-12, thumb-skeleton): a chapter frame request, with a
// per-URL attempt count so every re-render (draw() recreates the cards on
// every event) asks for a fresh URL — a cached 404 never sticks while the
// generation thread is still working.  The route drops the query string.
const _thumbAttempts = new Map();

function requestChapterThumb(slot) {
  const url = slot.dataset.thumbUrl;
  if (!url) return;
  const n = (_thumbAttempts.get(url) || 0) + 1;
  _thumbAttempts.set(url, n);
  const img = slot.querySelector("img.chapter-thumb");
  if (img) img.src = url + "?r=" + n;
}

function renderReportTabs({ sections }) {
  const activeSection = activeReportTab;
  const tabNames = ["summary", "chapters", "analysis", "chat"];

  for (const tabName of tabNames) {
    const panel = document.getElementById(tabName + "-panel");
    const tabBtn = document.getElementById("report-tab-" + tabName);
    if (!panel || !tabBtn) continue;

    // The chat tab renders no block nodes: the conversation (initial
    // questions + follow-ups) is one list in #chat-messages below (user,
    // 2026-12-11 — the questions used to sit pinned in a separate wrap).
    const tabBlocks = tabName === "chat" ? [] : (sections[tabName] || []);
    const panelNodes = [];
    // The chapter summary (the text block view.js emits right after a
    // chapter) joins the chapter's title column instead of being its own
    // full-width block, so it lines up with the title (user, 2026-12-11).
    let lastChapterBody = null;

    for (const block of tabBlocks) {
      const el = document.createElement("div");
      el.className = block.kind;
      const fill = (parent) => {
        if (block.kind === "chapter") {
          let _chapterIdx = 0;
          const i = block.text.indexOf(" ");
          if (i !== -1) {
            const vid = state.content ? state.content.video_id : null;
            if (vid && block.href) {
              const tsMatch = block.href.match(/[?&]t=(\d+)/);
              const ts = tsMatch ? String(Math.floor(Number(tsMatch[1]) / 30) * 30) : "0";
              // Prototype (2026-12-12, thumb-skeleton): the slot shows a
              // skeleton rectangle until the frame exists, then the image
              // fades in — no layout shift (the slot is the final 120×68
              // from the start).  Generation runs in parallel with the run
              // (jobs.py) and right after it, so a 404 means "not yet":
              // the old onerror dropped the image and the frame only
              // appeared after a re-render (user screenshot, 2026-12-02).
              // draw() re-renders the cards on every event, so each event
              // is a fresh try — requestChapterThumb cache-busts the URL so
              // a cached 404 never sticks.  The page is event-driven (no
              // timers — test_app_js_is_plain).
              const slot = document.createElement("span");
              slot.className = "chapter-thumb-slot";
              const skeleton = document.createElement("span");
              skeleton.className = "chapter-thumb-skeleton";
              const thumb = document.createElement("img");
              thumb.className = "chapter-thumb";
              thumb.alt = "";
              slot.appendChild(skeleton);
              slot.appendChild(thumb);
              slot.dataset.thumbUrl = "/api/chapter-thumb/" + vid + "/" + ts + ".jpg";
              thumb.onload = () => {
                thumb.classList.add("loaded");
                skeleton.remove();
              };
              parent.appendChild(slot);
              requestChapterThumb(slot);
            }
            const time = document.createElement("span");
            time.className = "time";
            time.textContent = block.text.slice(0, i);
            parent.appendChild(time);
            // 9a: the title links to the timestamp, like the CLI's line;
            // 9g: the duration sits beside it; 6c: a translated title shows
            // the original as a subtle line.  The title lives in its own
            // column so the original stays aligned under the translated one
            // (user, 2026-12-11).
            const body = document.createElement("div");
            body.className = "ch-body";
            const line = document.createElement("div");
            line.className = "ch-line";
            let t;
            if (block.href) {
              t = document.createElement("a");
              t.href = block.href;
              t.target = "_blank";
              t.rel = "noopener noreferrer";
            } else {
              t = document.createElement("span");
            }
            t.className = "ch-title";
            t.textContent = block.text.slice(i + 1);
            line.appendChild(t);
            if (block.dur) {
              const d = document.createElement("span");
              d.className = "ch-dur";
              d.textContent = "(" + block.dur + ")";
              line.appendChild(d);
            }
            body.appendChild(line);
            if (block.original) {
              const o = document.createElement("span");
              o.className = "ch-original";
              o.textContent = block.original;
              body.appendChild(o);
            }
            parent.appendChild(body);
            if (SkimView.finished(state) && state.content && state.content.video_id) {
              chapterMap.set(el, ++_chapterIdx);
            }
            return;
          }
        }
        // 31 (prototype): every free-text block renders markdown — the
        // summary, the question answers and the chat tab's assistant messages.
        // The structured blocks (key points items, chapter cards, analysis
        // cards) keep their own markup: they are lists and cards by design,
        // and parsing markdown inside each would double the bullets.
        if (block.kind === "text" || block.kind === "chat-assistant") {
          renderMarkdownInto(parent, block.text);
          return;
        }
        parent.textContent = block.text;
      };
      if (block.kind === "analysis") {
        panelNodes.push(drawAnalysis(block));
      } else if (block.kind === "pace") {
        // The chart joins the Rhythm card (user, 2026-12-11: "combinar
        // ritmo e o gráfico") — the timeline visualises the rhythm
        // dimension.  Without a rhythm card it falls back to the group's
        // slot; without a group it stands alone after the heading.
        const fig = drawPace(block);
        const group = panelNodes.filter((n) => n._pace).pop();
        const rhythm = group ? group.querySelector("section.dimension.rhythm") : null;
        if (rhythm) rhythm.appendChild(fig);
        else if (group) group._pace.appendChild(fig);
        else panelNodes.push(fig);
      } else if (block.kind === "chapter") {
        fill(el);  // chapter: time + title column (+ thumbnail)
        panelNodes.push(el);
        lastChapterBody = el.querySelector(".ch-body");
      } else if (block.kind === "question") {
        // Form-submitted question: render as user bubble (in chat tab).
        const bubble = document.createElement("div");
        bubble.className = "chat-bubble chat-user";
        bubble.textContent = block.text;
        panelNodes.push(bubble);
      } else if (block.kind === "text" && tabName === "chat") {
        // Answer to a form-submitted question: assistant bubble (mockup:
        // answers are bubbles, not full-width text).
        const bubble = document.createElement("div");
        bubble.className = "chat-bubble chat-assistant";
        renderMarkdownInto(bubble, block.text);
        panelNodes.push(bubble);
      } else if (block.kind === "chat-user") {
        const bubble = document.createElement("div");
        bubble.className = "chat-bubble chat-user";
        bubble.textContent = block.text;
        panelNodes.push(bubble);
      } else if (block.kind === "chat-assistant") {
        const bubble = document.createElement("div");
        bubble.className = "chat-bubble chat-assistant";
        renderMarkdownInto(bubble, block.text);
        panelNodes.push(bubble);
      } else if (block.kind === "item") {
        // Key point: render as <li> inside a <ul>.
        if (block.text) {
          if (!panelNodes.some(n => n.localName === "ul")) {
            const ul = document.createElement("ul");
            panelNodes.push(ul);
          }
          const li = document.createElement("li");
          li.textContent = block.text;
          panelNodes[panelNodes.length - 1].appendChild(li);
        }
      } else if (block.kind === "header") {
        // Header: image card + metadata (goes to summary panel).
        const card = document.createElement("div");
        card.className = "video-header";
        const img = document.createElement("img");
        img.src = block.image;
        img.alt = "";
        img.loading = "lazy";
        img.style.cursor = "pointer";
        if (block.video_url) {
          img.addEventListener("click", () => window.open(block.video_url, "_blank"));
        }
        card.appendChild(img);
        const info = document.createElement("div");
        info.className = "header-info";
        if (block.meta_line) {
          const combinedMeta = document.createElement("span");
          combinedMeta.className = "header-meta";
          combinedMeta.textContent = block.meta_line;
          info.appendChild(combinedMeta);
        } else if (block.text) {
          const metaText = document.createElement("span");
          metaText.className = "header-meta";
          metaText.textContent = block.text;
          info.appendChild(metaText);
        }
        if (block.translated_title) {
          const transTitle = document.createElement("span");
          transTitle.className = "header-meta header-translated-title";
          transTitle.textContent = "Title: " + block.translated_title;
          info.insertBefore(transTitle, info.firstChild);
        }
        // Duration: its own line (user, 2026-12-06).
        if (block.duration) {
          const durLine = document.createElement("span");
          durLine.className = "header-meta header-duration";
          durLine.textContent = "Duration: " + block.duration;
          info.appendChild(durLine);
        }
        if (typeof block.view_count === "number" && block.view_count) {
          const statsLine = document.createElement("span");
          statsLine.className = "header-stats";
          const parts = [];
          parts.push(formatCount(block.view_count));
          if (typeof block.like_count === "number" && block.like_count) {
            parts.push(formatCount(block.like_count) + " likes");
          }
          if (typeof block.comment_count === "number" && block.comment_count) {
            parts.push(formatCount(block.comment_count) + " comments");
          }
          statsLine.textContent = parts.join(" · ");
          info.appendChild(statsLine);
        }
        const extraParts = [];
        if (block.resolution) extraParts.push(block.resolution);
        if (block.upload_date) {
          const d = block.upload_date;
          extraParts.push(d.slice(0, 4) + "-" + d.slice(4, 6) + "-" + d.slice(6, 8));
        }
        if (extraParts.length) {
          const extraLine = document.createElement("span");
          extraLine.className = "header-extra";
          extraLine.textContent = extraParts.join(" · ");
          info.appendChild(extraLine);
        }
        // Chapter count: its own plain line above the transcript link (no
        // link, no nested parens — user, 2026-12-02).
        const allChapters = chapterSources(block);
        if (allChapters && allChapters.length) {
          const chaptersLine = document.createElement("span");
          chaptersLine.className = "header-chapters";
          chaptersLine.textContent = allChapters.length === 1 ? "1 chapter" : allChapters.length + " chapters";
          info.appendChild(chaptersLine);
        }
        if (block.transcript_language) {
          const transcriptLink = document.createElement("a");
          transcriptLink.href = "#";
          transcriptLink.className = "transcript-link";
          const wordCount = block.transcript_word_count;
          const wc = wordCount ? " · " + (wordCount >= 1000 ? (wordCount / 1000).toFixed(1) + "K" : wordCount) + " words" : "";
          transcriptLink.textContent = "View transcript (" + languageLabel(block.transcript_language) + wc + ")";
          transcriptLink.addEventListener("click", (e) => {
            e.preventDefault();
            const lines = block.transcript_lines;
            const chs = chapterSources(block);
            if (lines && lines.length) {
              showTranscriptPopup(lines, chs, block.transcript_language, block.video_url, {
              reportKey: state.reportKey,
              targetLang: state.reportLang,
              translation: state.translation,
            });
            } else if (block.transcript_text) {
              showTranscriptPopup([], null, block.transcript_language, block.video_url);
            }
          });
          info.appendChild(transcriptLink);
        }
        if (block.description && block.description.trim()) {
          const descLink = document.createElement("a");
          descLink.href = "#";
          descLink.className = "transcript-link";
          descLink.textContent = "View original description";
          descLink.addEventListener("click", (e) => {
            e.preventDefault();
            showDescriptionPopup(block.description, block.video_url, {
            reportKey: state.reportKey,
            translation: state.descriptionTranslation,
          });
          });
          info.appendChild(descLink);
        }
        if (block.cache && block.cache.length) {
          const cacheLine = document.createElement("span");
          cacheLine.className = "header-cache";
          cacheLine.textContent = "YouTube data from cache: " + block.cache.join(", ");
          info.appendChild(cacheLine);
        }
        if (state.history) {
          const provLine = document.createElement("span");
          provLine.className = "header-prov";
          provLine.textContent = SkimView.provenanceText(state.history);
          info.appendChild(provLine);
        }
        card.appendChild(info);
        panelNodes.push(card);
      } else if (block.kind === "text" && lastChapterBody) {
        // A chapter's summary: render it inside the chapter's title column
        // (aligned with the title), not as a separate full-width block.
        const p = document.createElement("div");
        p.className = "ch-summary";
        p.textContent = block.text;
        lastChapterBody.appendChild(p);
        lastChapterBody = null;
      } else {
        lastChapterBody = null;
        fill(el);
        panelNodes.push(el);
      }
    }

    panel.replaceChildren(...panelNodes);
    panel.hidden = tabName !== activeSection;

    // Re-attach the shared chat UI (#chat) to the chat tab: replaceChildren
    // wiped it, and the finished report's chat tab must keep its input row
    // and buttons, not just the bubbles (user, 2026-12-03).  It is the same
    // node "New Chat" shows in the main column, so it moves with the tab and
    // keeps its listeners and the typed text.  Only re-attach a node this
    // panel just lost (parentNode null): when #chat is parked in the main
    // column ("New Chat") it must not be stolen into the hidden panel.
    if (tabName === "chat" && chatPanelChatSection &&
        chatPanelChatSection.parentNode === null) {
      panel.appendChild(chatPanelChatSection);
    }

    // Chapters empty state: only once the report is settled — the run ended
    // with `done`, or a stored report was opened (both end in `done`) — and
    // it has no chapters. Never while a run or a resume is in progress: the
    // pill carries the stage, and the placeholder used to show while the
    // chapters were still being generated (user report, 2026-12-02).
    if (tabName === "chapters" && panelNodes.length === 0 &&
        state.terminal && state.terminal.type === "done") {
      const hasChapters = state.chapters && state.chapters.length > 0;
      const reportChapters = state.report ? state.report.chapters : undefined;
      const reportHasChapters = !!(reportChapters && reportChapters.length);
      // The report carries chapters as [] when the stage ran and the source
      // had none, and as null when chapters were never requested (Report.
      // chapters defaults to None).  report.sections is NOT a field of the
      // report (it lives on the history entry), so the field is the only
      // reliable signal: a zero-chapter report used to say "Chapters were
      // not requested" and its button resumed to nothing, forever (user,
      // 2026-12-11).
      const chaptersRequested = Array.isArray(reportChapters);

      if (!chaptersRequested && !hasChapters && !reportHasChapters) {
        const emptyDiv = document.createElement("div");
        emptyDiv.className = "chapters-empty";
        const p = document.createElement("p");
        p.textContent = "Chapters were not requested for this report.";
        emptyDiv.appendChild(p);
        const btn = document.createElement("button");
        btn.className = "btn primary";
        btn.textContent = "Request Chapter Summaries";
        btn.addEventListener("click", () => requestChapterSummaries());
        emptyDiv.appendChild(btn);
        panel.appendChild(emptyDiv);
      } else if (chaptersRequested && !hasChapters && !reportHasChapters) {
        // The cause matters (user, 2026-12-11): a chapterless music video
        // with no transcript never reaches detection, while a transcript that
        // yields no sections is a detection outcome.
        const emptyDiv = document.createElement("div");
        emptyDiv.className = "chapters-empty";
        const p = document.createElement("p");
        p.textContent = (state.report && state.report.transcript)
          ? "This video has no chapters."
          : "This video has no transcript, so there were no chapters or sections to make.";
        emptyDiv.appendChild(p);
        panel.appendChild(emptyDiv);
      }
    }

    // Analysis empty state: the mirror of the chapters one — only for a
    // settled report that never asked for analysis (user, 2026-12-03).
    if (tabName === "analysis" && panelNodes.length === 0 &&
        state.terminal && state.terminal.type === "done") {
      const reportHasAnalysis = state.report && state.report.analysis;
      const sections = (state.report && state.report.sections) || [];
      const analysisRequested = sections.includes("analysis");

      if (!analysisRequested && !reportHasAnalysis) {
        const emptyDiv = document.createElement("div");
        emptyDiv.className = "analysis-empty";
        const p = document.createElement("p");
        p.textContent = "Analysis was not requested for this report.";
        emptyDiv.appendChild(p);
        const btn = document.createElement("button");
        btn.className = "btn primary";
        btn.textContent = "Request Analysis";
        btn.addEventListener("click", () => requestAnalysis());
        emptyDiv.appendChild(btn);
        panel.appendChild(emptyDiv);
      }
    }

    // Update unread indicator (only for a live run: dotsLive).
    if (dotsLive && sectionVersions[tabName] > lastViewedVersions[tabName]) {
      try { tabBtn.setAttribute("data-unread", "true"); } catch (_) { /* harness may not support it */ }
    } else {
      try { tabBtn.removeAttribute("data-unread"); } catch (_) { /* harness may not support it */ }
    }
  }

  // Shimmer on the tab whose stage is generating (user, 2026-12-11, 8c):
  // the mockup's data-shimmer bar, set per stage and cleared on end/done.
  const shimmerTab = shimmerStage ? (STAGE_TAB[shimmerStage] || null) : null;
  for (const name of tabNames) {
    const btn = document.getElementById("report-tab-" + name);
    if (!btn) continue;
    if (name === shimmerTab) btn.setAttribute("data-shimmer", "true");
    else btn.removeAttribute("data-shimmer");
  }

  // Render the conversation into #chat-messages: the report's initial
  // questions first, then the follow-ups (user, 2026-12-11: one container,
  // one scroll — the questions used to sit pinned in a wrap above).
  if (chatMessages) {
    const chatNodes = [];
    const pushBubble = (role, text, partial) => {
      const bubble = document.createElement("div");
      bubble.className = "chat-bubble " + (role === "user" ? "chat-user" : "chat-assistant");
      if (partial) {
        // Partial (streaming) assistant message: show partial text.
        renderMarkdownInto(bubble, text || "");
      } else if (role === "user") {
        bubble.textContent = text;
      } else {
        renderMarkdownInto(bubble, text);
      }
      chatNodes.push(bubble);
    };
    for (const msg of initialMessages(state)) pushBubble(msg.role, msg.text, false);
    for (const msg of state.chatMessages) pushBubble(msg.role, msg.text, !!msg._partial);
    chatMessages.replaceChildren(...chatNodes);
  }
}

// Unread tracking: version counter per tab and last viewed version.
let sectionVersions = { summary: 0, chapters: 0, analysis: 0, chat: 0 };
let lastViewedVersions = { summary: 0, chapters: 0, analysis: 0, chat: 0 };
// Unread dots only track a live run (user, 2026-12-11, step 6/8b): content
// loaded from history never dots a tab.  Shimmer marks the tab whose stage
// is generating right now (8c, the mockup's data-shimmer bar).
let dotsLive = false;
let shimmerStage = null;
const STAGE_TAB = {
  summary: "summary", keypoints: "summary", combined: "summary",
  chapters: "chapters", chapter: "chapters",
  analysis: "analysis",
  question: "chat",
};
let activeReportTab = "summary";  // current report tab.

// ── tabs (task 15) ────────────────────────────────────────────────────────────

const tabBar = document.querySelector("#tab-bar");
const tabPanels = document.querySelector("#tab-panels");
const newRunBtn = document.querySelector("#new-run");
const tabNames = ["text", "file", "webpage", "youtube"];
const tabIds = tabNames.map((n) => "tab-" + n);
let activeTab = "tab-youtube";  // default

function buildTabBar() {
  if (!tabBar || !tabPanels) return;
  // Tab buttons are in the HTML (task 15); just set up tab panels (one per tab).
  const tabBtns = Array.from(tabBar.querySelectorAll(".tab-btn"));
  for (let i = 0; i < tabBtns.length; i++) {
    tabBtns[i].addEventListener("click", () => switchTab(tabBtns[i].id));
  }
  // Create tab panels (task 16 fills YouTube panel contents).
  for (const btn of tabBtns) {
    const panel = document.createElement("div");
    panel.className = "tab-panel" + (btn.classList.contains("active") ? " active" : "");
    panel.id = "panel-" + btn.id.replace("tab-", "");
    panel.style.display = btn.classList.contains("active") ? "" : "none";
    tabPanels.appendChild(panel);
  }
  // Show the form on initial load (original behavior: user can type a URL immediately).
  runForm.hidden = false;
  // Show the active tab's content (URL for YouTube, etc.).
  for (const content of document.querySelectorAll(".tab-panel-content")) {
    const isMatch = content.getAttribute("data-tab") === activeTab;
    // Remove previous visibility classes.
    content.classList.remove("visible", "active");
    // Add the appropriate visibility class for the active tab.
    if (isMatch) {
      content.classList.add("visible", "active");
      content.hidden = false;
    } else {
      content.hidden = true;
    }
  }
  // Focus active tab's first input.
  const activePanel = tabPanels.querySelector("#panel-" + activeTab.replace("tab-", ""));
  if (activePanel) {
    const firstInput = activePanel.querySelector("input, textarea");
    if (firstInput) firstInput.focus();
  }
}

// The "refetch the source" checkbox only applies to web sources
// (youtube/webpage); hide it on the text/file tabs.
function syncRefreshSourceVisibility() {
  const wrap = document.querySelector("#refresh-source-wrap");
  if (!wrap) return;
  const show = (activeTab === "tab-youtube" || activeTab === "tab-webpage");
  wrap.hidden = !show;
}

function switchTab(tabId) {
  activeTab = tabId;
  // Update tab buttons
  for (const btn of tabBar.children) {
    const isActive = btn.id === tabId;
    btn.classList.toggle("active", isActive);
    btn.setAttribute("aria-selected", isActive ? "true" : "false");
  }
  // Show/hide tab panels
  for (const panel of tabPanels.children) {
    panel.style.display = panel.id === "panel-" + tabId.replace("tab-", "") ? "" : "none";
  }
  // Show/hide tab-panel-content elements (task 15: YouTube panel)
  for (const content of document.querySelectorAll(".tab-panel-content")) {
    const isMatch = content.getAttribute("data-tab") === tabId;
    content.classList.remove("visible", "active");
    if (isMatch) {
      content.classList.add("visible", "active");
      content.hidden = false;
    } else {
      content.hidden = true;
    }
  }
  syncRefreshSourceVisibility();
  // Focus active tab's first input.
  const activePanel = tabPanels.querySelector("#panel-" + activeTab.replace("tab-", ""));
  if (activePanel) {
    const firstInput = activePanel.querySelector("input, textarea");
    if (firstInput) firstInput.focus();
  }
}

// Task 15: phase machine — form / busy / report
let currentPhase = "form";  // "form" | "busy" | "report"

// The shared chat UI belongs to the report's chat tab while the report is
// visible.  A "New Chat" parks #chat in the main column; a run started after
// that would leave it visible under every report tab (user screenshot,
// 2026-12-05), so entering the busy/report phases sends it back and hides it.
function parkChatInSection() {
  if (!chatSection) return;
  const chatPanel = document.getElementById("chat-panel");
  if (chatPanel && chatSection.parentNode !== chatPanel) chatPanel.appendChild(chatSection);
  chatSection.hidden = true;
}

function setPhase(phase) {
  currentPhase = phase;
  if (phase === "form") {
    runForm.hidden = false;
    reportSection.hidden = true;
    reportSection.classList.remove("busy");  // ensure busy class is removed
    document.querySelector("#start").disabled = false;
    if (stopButton) stopButton.disabled = true;
    updateChatButtons();
    // Do NOT clear status — the caller sets the message before calling setPhase("form").
    // Hide the report tab bar when leaving report phase.
    if (reportTabBar) reportTabBar.hidden = true;
    // Reset section versions when starting a new run.
    for (const name of ["summary", "chapters", "analysis", "chat"]) {
      sectionVersions[name] = 0;
      lastViewedVersions[name] = 0;
    }
    dotsLive = false;  // the form phase has no run to track dots for
    // Back to the summary tab (buttons, panels and unread included).
    setReportTab("summary");
    // Show YouTube tab content (the URL input/label)
    for (const content of document.querySelectorAll(".tab-panel-content")) {
      const isMatch = content.getAttribute("data-tab") === activeTab;
      content.classList.remove("visible", "active");
      if (isMatch) {
        content.classList.add("visible", "active");
        content.hidden = false;
      } else {
        content.hidden = true;
      }
    }
    // Focus active tab's first input
    const activePanel = tabPanels.querySelector("#panel-" + activeTab.replace("tab-", ""));
    if (activePanel) {
      const firstInput = activePanel.querySelector("input, textarea");
      if (firstInput) firstInput.focus();
    }
  } else if (phase === "busy") {
    document.querySelector("#start").disabled = true;
    if (stopButton) stopButton.disabled = false;
    updateChatButtons();
    // Hide the form, show the report with the busy (pulsing) indicator.
    runForm.hidden = true;
    reportSection.hidden = false;
    reportSection.classList.add("busy");
    parkChatInSection();
    // The tabs are there while the run streams (user, 2026-12-11: they only
    // appeared at "Ready"): the panels fill as the sections arrive.
    if (reportTabBar) reportTabBar.hidden = false;
  } else if (phase === "report") {
    runForm.hidden = true;
    reportSection.hidden = false;
    reportSection.classList.remove("busy");  // hide the busy indicator
    if (stopButton) stopButton.disabled = true;
    updateChatButtons();  // re-enable send when no active job (history load)
    parkChatInSection();
    // Show the report tab bar when in report phase.
    if (reportTabBar) reportTabBar.hidden = false;
  }
}

// Toggle the sidebar (explicit user action). On mobile (≤ 768px) the
// column is a fixed overlay shown with .expanded; on desktop it slides
// out of the flow with .collapsed (mockup .sidebar.collapsed).
function toggleSidebar() {
  if (!sidebarToggle || !leftColumn) return;
  const mobile = window.matchMedia
    ? window.matchMedia("(max-width: 768px)").matches
    : false;
  leftColumn.classList.toggle(mobile ? "expanded" : "collapsed");
  sidebarToggle.classList.toggle("active", leftColumn.classList.contains("collapsed"));
}

// "New…" button: expand sidebar, show form, hide report, clear inputs.
if (newRunBtn) {
  newRunBtn.addEventListener("click", () => {
    // The collapse only belongs to mobile, where the sidebar is a hidden
    // overlay the form must take over; on desktop it stays expanded
    // (user, 2026-12-03).
    const mobile = window.matchMedia
      ? window.matchMedia("(max-width: 768px)").matches
      : false;
    if (mobile) {
      toggleSidebar();
    } else if (leftColumn) {
      leftColumn.classList.remove("collapsed");
      if (sidebarToggle) sidebarToggle.classList.remove("active");
    }
    // Hide the standalone chat section (context-free chat).
    if (chatSection) chatSection.hidden = true;
    // Clear any lingering report context.
    chatReportKey = null;
    chatVideoId = null;
    // Clear input fields (keep language, length, questions, refresh checkboxes).
    const urlInput = document.getElementById("url");
    if (urlInput) urlInput.value = "";
    const textSource = document.getElementById("text-source");
    if (textSource) textSource.value = "";
    const textTitle = document.getElementById("text-title");
    if (textTitle) textTitle.value = "";
    const fileSource = document.getElementById("file-source");
    if (fileSource) fileSource.value = "";
    const webpageUrl = document.getElementById("webpage-url");
    if (webpageUrl) webpageUrl.value = "";
    const questions = document.getElementById("questions");
    if (questions) questions.value = "";
    setPhase("form");
  });
}

// "New Chat" button: open the context-free chat interface (independent of
// source selection).  The report's own chat tab (for content-related chat)
// is separate and lives inside the report.
const newChatBtn = document.querySelector("#new-chat");
if (newChatBtn) {
  newChatBtn.addEventListener("click", () => {
    // Hide the form and report, show the chat section.
    if (runForm) runForm.hidden = true;
    if (reportSection) reportSection.hidden = true;
    if (reportTabBar) reportTabBar.hidden = true;
    // Mount the shared chat UI back in the main column (out of the report's
    // chat tab): it is the main column's last child, so appending restores
    // its original position.
    const mainContent = document.getElementById("main-content");
    if (chatSection && mainContent && chatSection.parentNode !== mainContent) {
      mainContent.appendChild(chatSection);
    }
    if (chatSection) chatSection.hidden = false;
    // A fresh conversation (user, 2026-12-12): the whole view state resets,
    // the report included — draw() renders the report's initial questions
    // before the follow-ups, so leaving it in state made its questions
    // reappear above a context-free chat's first exchange.  The questions
    // live on in the report (openStored resets state when one is opened
    // again, so nothing is lost).
    state = SkimView.initial();
    // The recall history goes back to the snapshot taken when the report
    // view started (user, 2026-12-12): the report's questions and its
    // [Source] line never recall in a context-free chat.
    endReportInputs();
    chatHasQuestions = false;
    chatReportKey = null;
    chatVideoId = null;
    chatJobId = null;
    // A context-free chat starts a fresh history session (2026-12-12):
    // the previous one stays stored under its own key.
    chatSessionId = null;
    // A new chat leaves the stored report behind (user, 2026-12-08):
    // the row highlight goes with it.
    activeStoredKey = null;
    markActiveStoredRow();
    updateChatButtons();
    // Re-render the cleared conversation: draw() empties #chat-messages and
    // brings back the empty-state hint — the previous view's bubbles (the
    // report's questions included) must not linger on screen.
    draw();
    // Focus the chat input.
    if (chatInput) chatInput.focus();
  });
}

// Build the tab bar (runs once after defer load)
buildTabBar();
syncRefreshSourceVisibility();

// ── Report tab bar (Summary, Chapters, Analysis, Chat) ────────────────────────

const reportTabBar = document.querySelector("#report-tab-bar");
const reportPanels = document.querySelector("#report-panels");

/** Bring an existing conversation to its latest message (user, 2026-12-10):
 *  opening a chat page — the report's Chat tab or a stored chat — must show
 *  the newest message at the bottom, not the oldest at the top.  Streaming
 *  scrolls per token (sendChat); an opened conversation never got that
 *  treatment: the panels render while hidden, and showing one leaves its
 *  scroll at the top.  The conversation is one container (#chat-messages —
 *  the initial questions joined it, user 2026-12-11, so the whole thread
 *  scrolls together); a narrow layout scrolls the page itself, so the
 *  section comes into view. */
function scrollChatToBottom() {
  if (chatMessages && !chatMessages.hidden) {
    chatMessages.scrollTop = chatMessages.scrollHeight;
  }
  if (chatSection && !chatSection.hidden &&
      typeof chatSection.scrollIntoView === "function") {
    chatSection.scrollIntoView({ behavior: "auto", block: "end" });
  }
}

/** The report's initial questions as the start of the conversation (user,
 *  2026-12-11): they used to sit pinned in a separate .chat-bubbles wrap
 *  above the scrolling conversation — "two fixed messages" that never joined
 *  the scroll.  They are the conversation's first messages now, rendered
 *  into #chat-messages before the follow-ups.  A stored report carries
 *  ``report.questions`` ({question, answer}); a live run ``state.questions``
 *  ({question, text}). */
function initialMessages(state) {
  const qs = (state.report && state.report.questions) || state.questions || [];
  const out = [];
  for (const q of qs) {
    if (!q) continue;
    const question = typeof q === "string" ? q.trim()
      : (q.question ? String(q.question).trim() : "");
    if (question) out.push({ role: "user", text: question });
    const answer = (q && typeof q === "object") ? (q.answer || q.text) : "";
    if (answer && String(answer).trim()) out.push({ role: "assistant", text: String(answer) });
  }
  return out;
}

/** Switch the report to *section*: syncs ``activeReportTab``, the tab
 *  buttons, the panels and the unread markers.  Shared by the tab click
 *  handler, ``switchToChatTab`` and the resets that always land on the
 *  summary tab (new runs, opening a stored report). */
function setReportTab(section) {
  if (!reportTabBar) return;
  activeReportTab = section;
  // Update active button.
  for (const b of reportTabBar.querySelectorAll(".report-tab-btn")) {
    const isActive = b.id === "report-tab-" + section;
    b.classList.toggle("active", isActive);
    b.setAttribute("aria-selected", isActive ? "true" : "false");
  }
  // Show the selected panel, hide others.
  for (const name of ["summary", "chapters", "analysis", "chat"]) {
    const panel = document.getElementById(name + "-panel");
    if (panel) panel.hidden = name !== section;
  }
  // The shared chat UI is visible only on the chat tab — or in the
  // context-free "New Chat" view, where the report itself is hidden.  A
  // "New Chat" that parks #chat in the main column and is then followed by a
  // run left it visible under every tab (user screenshot, 2026-12-05): hide
  // it whenever another tab is active; the chat tab re-mounts and re-shows it.
  if (section !== "chat" && chatSection && reportSection && !reportSection.hidden) {
    chatSection.hidden = true;
  }
  // The chat tab shows the shared chat UI (#chat): mount it in the panel —
  // it may live in the main column after a "New Chat" — so the tab keeps
  // its input row and buttons (user, 2026-12-03).  Only while the report is
  // visible: in the context-free "New Chat" the report is hidden and #chat
  // must stay in the main column.
  if (section === "chat" && chatSection && !reportSection.hidden) {
    const chatPanel = document.getElementById("chat-panel");
    if (chatPanel && chatSection.parentNode !== chatPanel) chatPanel.appendChild(chatSection);
    chatSection.hidden = false;
  }
  // Clear unread for this tab.
  lastViewedVersions[section] = sectionVersions[section];
  const tabBtn = document.getElementById("report-tab-" + section);
  if (tabBtn) tabBtn.removeAttribute("data-unread");
  // An opened conversation lands on its latest message (user, 2026-12-10):
  // the chat tab shows the conversation its panels already rendered.
  if (section === "chat") scrollChatToBottom();
}

/** Switch the report to the chat tab (used by quick links and sendChat). */
function switchToChatTab() {
  setReportTab("chat");  // mounts #chat in the chat panel (see above)
  if (chatSection) chatSection.hidden = false;
}

// Set up report tab buttons (click to switch section, clear unread).
if (reportTabBar) {
  for (const btn of reportTabBar.querySelectorAll(".report-tab-btn")) {
    btn.addEventListener("click", () => {
      const section = btn.dataset.section;
      if (!section) return;
      setReportTab(section);
    });
  }
}

// ── Draw the analysis block: a grid of dimension cards.
// 2026-12-11: the two text-only cards get small visual anchors — an inline
// SVG glyph beside the name, a meter for the clarity level, a badge for the
// closure.  Icons are drawn with createElementNS (no icon fonts, CSP-safe),
// the same way the pace chart and the rename pencil are.
const SVG_NS = "http://www.w3.org/2000/svg";

const NAME_GLYPHS = {
  structure: [
    ["circle", { cx: 3, cy: 8, r: 1.8, fill: "currentColor" }],
    ["circle", { cx: 8, cy: 8, r: 1.8, fill: "currentColor" }],
    ["circle", { cx: 13, cy: 8, r: 1.8, fill: "currentColor" }],
    ["path", { d: "M5 8 H6 M10 8 H11", stroke: "currentColor", "stroke-width": "1.6" }],
  ],
  clarity: [
    ["path", { d: "M2.5 3 H13.5 V11 H7 L4 14 V11 H2.5 Z", fill: "none",
               stroke: "currentColor", "stroke-width": "1.6", "stroke-linejoin": "round" }],
    ["path", { d: "M5 6 H11 M5 8.5 H9", stroke: "currentColor", "stroke-width": "1.4" }],
  ],
};

const CLOSURE_GLYPHS = {
  delivers: [["path", { d: "M3 7.5 L6 10.5 L11 4", fill: "none", stroke: "currentColor",
                        "stroke-width": "2", "stroke-linecap": "round",
                        "stroke-linejoin": "round" }]],
  partial: [
    ["circle", { cx: 7, cy: 7, r: 4.5, fill: "none", stroke: "currentColor", "stroke-width": "1.6" }],
    ["path", { d: "M7 2.5 A4.5 4.5 0 0 1 7 11.5 Z", fill: "currentColor" }],
  ],
  missing: [["path", { d: "M4 4 L10 10 M10 4 L4 10", fill: "none", stroke: "currentColor",
                       "stroke-width": "2", "stroke-linecap": "round" }]],
};

function _shapesSvg(shapes, viewBox) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", viewBox);
  svg.setAttribute("aria-hidden", "true");
  for (const [tag, attrs] of shapes) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    svg.appendChild(el);
  }
  return svg;
}

function nameGlyph(key) {
  const shapes = NAME_GLYPHS[key];
  if (!shapes) return null;
  const svg = _shapesSvg(shapes, "0 0 16 16");
  svg.setAttribute("class", "dimension-glyph");
  return svg;
}

function closureBadge(kind) {
  const shapes = CLOSURE_GLYPHS[kind];
  if (!shapes) return null;
  const span = document.createElement("span");
  span.className = "closure-badge " + kind;
  span.appendChild(_shapesSvg(shapes, "0 0 14 14"));
  return span;
}

function drawAnalysis(block) {
  const div = document.createElement("div");
  div.className = "analysis";
  div.setAttribute("role", "group");
  div.setAttribute("aria-label", block.text);

  // Track pace blocks to append after the dimension cards: the slot spans
  // the group's row (CSS .pace-slot); renderReportTabs moves the figure
  // it built from the pace block in here.
  div._pace = document.createElement("div");
  div._pace.className = "pace-slot";

  for (const dim of block.dimensions) {
    const section = document.createElement("section");
    const cardClass = "dimension " + dim.name.toLowerCase();
    section.className = cardClass;

    // dimension-name (5d: the localized title when the dictionary has one;
    // 2026-12-11: a small glyph beside the two text-only dimension names)
    const h3 = document.createElement("h3");
    h3.className = "dimension-name";
    const glyph = nameGlyph(dim.name.toLowerCase());
    if (glyph) h3.appendChild(glyph);
    h3.appendChild(document.createTextNode(dim.title || dim.name));
    section.appendChild(h3);

    // 2026-12-11: the structure card carries the video's plan as an ordered
    // list (view.js `outline`) — the moves in order, like a table of contents.
    if (dim.outline && dim.outline.length) {
      const ol = document.createElement("ol");
      ol.className = "outline";
      for (const move of dim.outline) {
        const li = document.createElement("li");
        li.textContent = move;
        ol.appendChild(li);
      }
      section.appendChild(ol);
    }

    // 2026-12-11: the clarity level as a four-segment meter (filled up to
    // the level: very clear 4 … unclear 1).
    if (dim.meter) {
      const meter = document.createElement("div");
      meter.className = "level-meter";
      meter.setAttribute("role", "img");
      meter.setAttribute("aria-label", "Clarity: " + dim.meter + " of 4");
      for (let i = 0; i < 4; i++) {
        const seg = document.createElement("span");
        if (i < dim.meter) seg.className = "on";
        meter.appendChild(seg);
      }
      section.appendChild(meter);
    }

    // Make the entire dimension card clickable for follow-up (no DOM change — tests check HTML).
    const dimName = dim.name;
    section.addEventListener("click", () => {
      // Switch to the chat tab (chat is now inside the chat panel).
      // The question names the concept and rides the report's language,
      // drawn from the per-language variants (view.js; user, 2026-12-11).
      switchToChatTab();
      let q = SkimView.elaborateQuestion(dimName.toLowerCase(), state.reportLang) ||
        ("Can you elaborate on the " + dimName + "?");
      // 2026-12-11: the pacing question carries the number the chart shows,
      // so the answer starts from the same figure the card displays.
      if (dimName.toLowerCase() === "rhythm" && state.pace &&
          typeof state.pace.average === "number") {
        const fact = SkimView.paceFact(state.reportLang, state.pace.average);
        if (fact) q += " " + fact;
      }
      chatInput.value = q;
      chatSend.click();
    });

    // sentiment scale (if present)
    const sentScale = drawSentimentScale(dim);
    if (sentScale) section.appendChild(sentScale);

    // formality scale (if present)
    const formScale = drawFormalityScale(dim);
    if (formScale) section.appendChild(formScale);

    // summary (2026-12-11: the structure card's closure rides a badge —
    // ✓ delivers / ◐ partial / ✗ missing, in ok/warn/danger)
    if (dim.summary) {
      const p = document.createElement("p");
      p.className = "summary";
      const badge = dim.closure ? closureBadge(dim.closure) : null;
      if (badge) p.appendChild(badge);
      p.appendChild(document.createTextNode(dim.summary));
      section.appendChild(p);
    }

    // notes
    if (dim.text) {
      const p = document.createElement("p");
      p.className = "notes";
      p.textContent = dim.text;
      section.appendChild(p);
    }

    // chips (2026-12-12: the feature chips — pacing devices and tone features —
    // are clickable: they ask for a one-sentence description and one or two
    // examples from the video, instead of the card's generic question)
    if (dim.chips && dim.chips.length) {
      const ul = document.createElement("ul");
      ul.className = "chips";
      for (const chip of dim.chips) {
        const li = document.createElement("li");
        li.textContent = chip;
        if (dim.chipAsk) {
          li.className = "chip-ask";
          li.setAttribute("role", "button");
          li.tabIndex = 0;
          const ask = () => {
            // stopPropagation: the card's own click would send its generic
            // dimension question instead of the chip's.
            switchToChatTab();
            chatInput.value = SkimView.deviceQuestion(chip, state.reportLang) ||
              ('What is "' + chip + '"? Describe it in one sentence, then give ' +
               "one or two examples of it in the video.");
            chatSend.click();
          };
          li.addEventListener("click", (ev) => { ev.stopPropagation(); ask(); });
          li.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); ask(); }
          });
        }
        ul.appendChild(li);
      }
      section.appendChild(ul);
    }

    div.appendChild(section);
  }

  // Append pace (rhythm graph) after all dimension cards.
  div.appendChild(div._pace);

  return div;
}

// Extract video ID from a YouTube URL (handles multiple URL formats).
function extractYoutubeVideoId(url) {
  if (!url) return null;
  // watch?v=VIDEO_ID
  const m1 = url.match(/[?&]v=([A-Za-z0-9_-]{10,})/);
  if (m1) return m1[1];
  // youtu.be/VIDEO_ID
  const m2 = url.match(/youtu\.be\/([A-Za-z0-9_-]{10,})/);
  if (m2) return m2[1];
  // /embed/VIDEO_ID, /v/VIDEO_ID
  const m3 = url.match(/(?:embed|v|shorts)\/([A-Za-z0-9_-]{10,})/);
  if (m3) return m3[1];
  return null;
}

// Request chapter summaries: re-run the report with chapters section enabled.
function requestChapterSummaries() {
  if (!chatReportKey) {
    runStatus.textContent = "No report selected. Start a new summary first.";
    return;
  }
  runStatus.textContent = "Requesting chapter summaries…";
  fetch("/api/run", {
    method: "POST",
    headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
    body: JSON.stringify({
      report_key: chatReportKey,
      sections: ["chapters"],
    }),
  })
    .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
    .then(({ status, data }) => {
      if (status === 202) {
        // A resume: keep the on-screen report (no blank flash while the
        // chapters compute); the server merges them into the stored report.
        attach(data.job, true);
      } else {
        // Stay on the report — a failed chapters request must not send the
        // user back to the form with a raw server message.
        runStatus.textContent = data && data.error
          ? "Could not request chapters: " + data.error
          : "Could not request chapters.";
      }
    })
    .catch(() => {
      runStatus.textContent = "Could not request chapters.";
    });
}

// Request analysis: re-run the report with the analysis section enabled.
function requestAnalysis() {
  if (!chatReportKey) {
    runStatus.textContent = "No report selected. Start a new summary first.";
    return;
  }
  runStatus.textContent = "Requesting analysis…";
  fetch("/api/run", {
    method: "POST",
    headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
    body: JSON.stringify({
      report_key: chatReportKey,
      sections: ["analysis"],
    }),
  })
    .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
    .then(({ status, data }) => {
      if (status === 202) {
        // A resume: keep the on-screen report (no blank flash while the
        // analysis computes); the server merges it into the stored report.
        attach(data.job, true);
      } else {
        // Stay on the report — a failed analysis request must not send the
        // user back to the form with a raw server message.
        runStatus.textContent = data && data.error
          ? "Could not request analysis: " + data.error
          : "Could not request analysis.";
      }
    })
    .catch(() => {
      runStatus.textContent = "Could not request analysis.";
    });
}

// ── attach: follow a job's stream ────────────────────────────────────────────

// True while the page follows a stream it adopted on load and that the server
// already says is finished (a replay of history, not a live run): the replayed
// terminal must not paint the pill (user, 2026-12-05: a reload showed "Error"
// with a healthy LLM server — the last run had failed, and its stored error
// event came back on every load).
let adoptedFinished = false;

function attach(id, keepState, adopted) {
  if (source) source.close();
  jobId = id;
  adoptedFinished = adopted === true;
  dotsLive = true;  // unread dots track this run's content (step 6/8b)
  if (keepState) {
    // A resume: keep the on-screen report instead of blanking it; clear the
    // terminal so the new stream is not treated as already finished. Seed the
    // live fields from the report when they are empty (a report opened from
    // the history has no streamed tokens).
    const r = state.report;
    state = {
      ...state,
      terminal: null,
      stage: null,
      summary: state.summary || (r && r.summary) || "",
      keypoints: state.keypoints
        || ((r && Array.isArray(r.keypoints) && r.keypoints.length)
          ? r.keypoints.map((k) => "• " + k).join("\n") : "") || "",
      content: state.content || (r && r.content) || null,
    };
  } else {
    state = SkimView.initial();
  }
  pendingJobStartedAt = Date.now();
  pendingStreaming = false;
  pendingStageStarted = false;
  pendingJobGone = false;
  pillError = false;  // a new run replaces any failed one
  pillErrorMessage = "";
  setPill("processing");
  draw();  // an empty result: a new stream replays from the first event
  updateHeaderPending();
  updateChatButtons();  // the run is in flight: lock the chat's input row

  source = new EventSource("/api/events/" + id);
  const stream = source;
  for (const type of EVENT_TYPES) {
    stream.addEventListener(type, (event) => {
      if (stream !== source) return;  // an EventSource that is no longer in use
      if (typeof event.data !== "string") return;  // the EventSource's own error
      const data = JSON.parse(event.data);
      state = SkimView.reduce(state, data);
      // Any event proves the job is alive (the watchdog's "gone" was stale).
      if (pendingJobGone) { pendingJobGone = false; updateHeaderPending(); }
      // A failed run: the pill turns red and stays there until a new run.
      // An adopted finished job's replayed error is history, not a live
      // failure: the pill stays as it is (see adoptedFinished).
      if (data.type === "error" && !adoptedFinished) {
        pillError = true;
        pillErrorMessage = String(data.message || "");
      }
      // Drive the header pill from the type: tokens mean "streaming";
      // a new/ended stage means we are waiting on the model again.
      if (data.type === "token") {
        pendingStreaming = true;
        pendingStageStarted = true;
        updateHeaderPending();
      } else if (data.type === "stage_start" || data.type === "stage_end") {
        pendingStreaming = false;
        if (data.type === "stage_start") {
          pendingStageStarted = true;
          shimmerStage = data.stage;
        } else {
          shimmerStage = null;
        }
        updateHeaderPending();
      }
      if (data.type === "done" || data.type === "error" || data.type === "cancelled") {
        shimmerStage = null;
      }
      // Track video_id and report_key for chat follow-ups.
      if (data.type === "metadata" && data.video_id) {
        chatVideoId = data.video_id;
      }
      // Always capture report_key from the done event (available for all source types).
      if (data.type === "done" && data.report_key) {
        chatReportKey = data.report_key;
      }
      // A finished run resolved the model name (auto-selection with no
      // model pinned): remember it for the header chip (user, 2026-12-06).
      if (data.type === "done" && data.model && !data.from_history) {
        rememberResolvedModel(data.model);
      }
      if (data.type === "done" && data.report && data.report.content && data.report.content.video_id) {
        chatVideoId = data.report.content.video_id;
        // Use report_key from the done event, or build one from video_id.
        chatReportKey = data.report_key || ("youtube:" + data.report.content.video_id);
      }
      // A chat job (a reload whose last job was a chat, or a Summarize
      // refused 409 while a chat was in flight): its stream carries no run
      // terminal, so SkimView never settles on it — settle it here, or the
      // chat's input row stays locked and the header pill stays
      // "processing" (user, 2026-12-04: "New Chat" left the chat's controls
      // inactive).
      if (data.type === "chat_done") {
        stream.close();
        jobId = null;
        setPill("ready");
        updateHeaderPending();
        runStatus.textContent = "";
        updateChatButtons();  // the job is over: the chat's input row unlocks
        draw();
        return;
      }
      if (SkimView.finished(state)) {
        stream.close();
        setPill("ready");
        updateHeaderPending();
        // The job the status message was about is over: clear it, or a
        // "Requesting analysis…" left by a resume stays under the form's
        // Summarize button after a Rerun (user, 2026-12-03).  The cancelled
        // branch just below sets its own message.
        runStatus.textContent = "";
        updateChatButtons();  // the run is settled: the chat's input row unlocks
        if (data.type === "done") {
          // Prepend original report questions to inputHistory (if any).
          const questions = (data.report && data.report.questions) || [];
          for (let i = questions.length - 1; i >= 0; --i) {
            const q = questions[i];
            if (typeof q === "string" && q.trim()) inputHistory.unshift(q.trim());
            else if (q && typeof q === "object" && q.question && String(q.question).trim())
              inputHistory.unshift(String(q.question).trim());
          }
          loadHistory();  // a finished run stored a report
          setPhase("report");
        } else if (data.type === "cancelled") {
          // User cancelled: disable the stop button so the UI is usable,
          // but keep the cancelled message visible (the harness expects it).
          jobId = null;
          if (stopButton) stopButton.disabled = true;
          document.querySelector("#start").disabled = false;
          updateChatButtons();
          runStatus.textContent = "Summary was cancelled. Enter a URL and click Summarize.";
        }
      }
      draw();
    });
  }
  // 51: handle SSE errors — the browser reconnects automatically, so
  // just show a transient notice; do not reset jobId or state.
  source.addEventListener("error", () => {
    if (stream !== source) return;
    // A dropped connection only matters while a job is live: adopting a
    // finished job on load replays its stored events and the server then
    // closes the stream — that close must not leave a ghost
    // "Connection lost, reconnecting…" under the form (user, 2026-12-05).
    if (!jobId || SkimView.finished(state)) return;
    runStatus.textContent = "Connection lost, reconnecting…";
    // Watchdog: the connection dropped. The browser will reconnect and the
    // stored events replay, so a finished job self-heals (its terminal event
    // arrives again). But if the job is gone (server restarted, evicted) or
    // finished, /api/info says so — and we must not leave a ghost "processing"
    // pill. Re-check /api/info and settle the pill; never close the stream
    // (a dropped connection is not a restart).
    const current = jobId;
    fetch("/api/info", { headers: { "X-Skim-Token": token } })
      .then((r) => r.json())
      .then((info) => {
        if (stream !== source || current !== jobId) return;  // superseded
        const job = info && info.job;
        if (!job || job.id !== current || job.finished) {
          // Remember it (the stream may still deliver the stored events and
          // prove the job alive, which clears the flag in the event loop).
          pendingJobGone = true;
          // The job this notice was about is over or gone: drop the notice,
          // or it would stay under the form with nothing running (and the
          // server may be perfectly healthy).
          runStatus.textContent = "";
          updateHeaderPending();
        }
      })
      .catch(() => {});  // network error: let the browser keep reconnecting
  });
}

// ── Header pending pill (3-state) & global stop ──────────────────────────────
// A permanent indicator that always reflects the request's real state:
//   "Ready"                — no request in flight
//   "LLM processing… Ns"   — a job is active and waiting for the model
//   "streaming"            — a job is active and tokens are arriving
// The state is derived from the job (never hidden); the ⏹ cancels the whole
// run. A watchdog on the EventSource error re-checks /api/info so a job that
// died without a terminal event does not leave a ghost "processing" pill.

const headerPending = document.getElementById("header-pending");
const pendingLabel = headerPending ? headerPending.querySelector(".pending-label") : null;
const pendingCancel = headerPending ? headerPending.querySelector(".pending-cancel-btn") : null;
let pillState = "ready";          // "ready" | "processing" | "streaming" | "error"
let pendingStreaming = false;     // true while tokens are arriving
let pendingStageStarted = false;  // true once the first stage_start arrived
let pendingJobStartedAt = null;   // ms timestamp of the current job start
let pendingTimer = null;
let pendingJobGone = false;       // /api/info said the job no longer exists (watchdog)
let pillError = false;            // the last run ended in error: the pill stays red
                                  // until a new run starts or a stored report is opened
let pillErrorMessage = "";        // the error's message (the pill's tooltip)
let probeDown = false;            // the idle provider probe found the server down:
                                  // the red pill says so until a probe succeeds (declared
                                  // here because updateHeaderPending, called on load below,
                                  // reads it before the probe block's own lets run)
let chatJobActive = false;        // a free-form chat job is in flight (pill follows it)
let chatStreaming = false;        // chat tokens are arriving right now

function setPill(next) {
  if (next === "ready") pendingStreaming = false;
  if (pillState !== next) {
    pillState = next;
    updateHeaderPending();
  }
}

function updateHeaderPending() {
  if (!headerPending) return;
  const runActive = jobId !== null && !SkimView.finished(state) && !pendingJobGone;
  // A chat job answers the pill too (user, 2026-12-05): while the LLM
  // thinks the pill processes, while tokens stream it streams — the same
  // story the run tells, so the waiting state is never silent.
  const active = runActive || chatJobActive;
  const streaming = pendingStreaming || chatStreaming;
  // A failed run keeps the red pill (its message is in the report's terminal
  // block); a new run or an opened stored report clears it.  The idle probe
  // shares the red pill: when the provider stops answering the dot goes red
  // and says so, until a probe succeeds again (self-healing).
  const effective = !active ? ((pillError || probeDown) ? "error" : "ready")
    : (streaming ? "streaming" : "processing");
  pillState = effective;
  headerPending.dataset.state = effective;
  // The red "Error" pill carries the error's details as a tooltip (user,
  // 2026-12-06): hovering shows what failed — the API's message, a timeout,
  // whatever the server sent.  The probe's own text ("Provider not
  // responding") needs no tooltip; only the opaque "Error" gets one.
  headerPending.title = (effective === "error" && pillError && pillErrorMessage)
    ? pillErrorMessage : "";
  if (pendingLabel) {
    let text;
    if (effective === "ready") text = "Ready";
    else if (effective === "error") text = pillError ? "Error" : "Provider not responding";
    else if (effective === "streaming") text = "streaming";
    else if (!pendingStageStarted) text = "Loading model…";
    else {
      const secs = pendingJobStartedAt
        ? Math.max(0, Math.floor((Date.now() - pendingJobStartedAt) / 1000))
        : 0;
      // The running stage replaces the old in-content chip:
      // "Chapters 1/3 · 12s", "Summary · 12s", … (same wording as the chip).
      const stage = state.stage && SkimView.stageLabel
        ? SkimView.stageLabel(state.stage) : null;
      text = stage ? stage + " · " + secs + "s" : "LLM processing… " + secs + "s";
    }
    if (pendingLabel.textContent !== text) pendingLabel.textContent = text;
  }
  if (pendingCancel) {
    // The stop square only exists while something is running (user: a ⏹
    // next to "Ready" makes no sense).
    pendingCancel.disabled = !active;
    pendingCancel.hidden = !active;
  }
  // Keep the "… Ns" counter ticking while a job is active. In the browser this
  // is a self-rescheduling animation frame (no timers, so the test harness —
  // which has none — refreshes the pill on every stream event instead).
  if (active) {
    if (pendingTimer === null && typeof requestAnimationFrame === "function") {
      pendingTimer = requestAnimationFrame(() => { pendingTimer = null; updateHeaderPending(); });
    }
  } else if (pendingTimer !== null && typeof cancelAnimationFrame === "function") {
    cancelAnimationFrame(pendingTimer);
    pendingTimer = null;
  }
}

function togglePending() {
  if (!jobId || SkimView.finished(state)) return;
  fetch("/api/cancel/" + jobId, {
    method: "POST",
    headers: { "X-Skim-Token": token },
  });
}

// The header pill's ⏹ is the single global Stop control.  It is wired here
// (addEventListener) rather than with an inline onclick, which the page's
// script-src (strict — no 'unsafe-inline') would block silently — the reason
// the button previously did nothing.
if (pendingCancel) {
  pendingCancel.addEventListener("click", () => togglePending());
}

// Sync the pill to its initial state on load (Ready, cancel disabled).
updateHeaderPending();

// ── idle provider probe (user, 2026-12-05) ─────────────────────────────────
// While nothing is running the green dot should not lie: every few seconds
// ask the server whether the provider still answers (GET /api/connection-test
// — for LM Studio that is the model listing, exactly what the user suggested).
// The cadence is gated by a self-rescheduling animation frame (this file has
// no timers); the browser pauses frames in a hidden tab, which is exactly
// when nobody watches.  While a check is in flight the dot breathes
// (data-probe="on"); when the provider does not answer the dot turns red
// (data-probe="down") until it answers again.  The probe never runs while a
// job is active — the pill already tells that story then.
const PROBE_INTERVAL_MS = 20000;
const PROBE_TIMEOUT_MS = 10000;   // a probe that has not settled in time counts as down
let probeTimer = null;
let probeInFlight = false;
let probeLastAt = 0;
let probeStartedAt = 0;
let probeGen = 0;                // a stale probe (timed out, then answered) is ignored

function scheduleProbe() {
  if (typeof requestAnimationFrame !== "function") return;
  if (probeTimer !== null) return;
  probeTimer = requestAnimationFrame(() => { probeTimer = null; probeTick(); });
}

function probeTick() {
  // A probe whose fetch never settles (a hung provider) must not block the next
  // one: past the timeout the flag is cleared and the provider counts as down;
  // the generation check ignores whatever the stale fetch answers later.
  if (probeInFlight && Date.now() - probeStartedAt > PROBE_TIMEOUT_MS) {
    probeInFlight = false;
    if (!probeDown) { probeDown = true; updateHeaderPending(); }
  }
  const idle = pillState === "ready" || pillState === "error";
  if (idle && !probeInFlight && Date.now() - probeLastAt >= PROBE_INTERVAL_MS) {
    probeLastAt = Date.now();
    probeInFlight = true;
    probeStartedAt = Date.now();
    const gen = ++probeGen;
    if (headerPending) headerPending.dataset.probe = "on";
    fetch("/api/connection-test", { headers: { "X-Skim-Token": token } })
      .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })))
      .then(({ ok, data }) => { if (gen === probeGen) probeDown = !(ok && data && data.connected); })
      .catch(() => { if (gen === probeGen) probeDown = true; })
      .finally(() => {
        if (gen !== probeGen) return;
        probeInFlight = false;
        if (!headerPending) return;
        if (probeDown) headerPending.dataset.probe = "down";
        else {
          headerPending.removeAttribute("data-probe");
          pingPendingDot();
        }
      });
  }
  scheduleProbe();
}

// One visible heartbeat on the green dot per successful probe (user,
// 2026-12-05): the class is re-triggered with a reflow between removals so
// every probe pulses even in a fast succession.
function pingPendingDot() {
  if (!headerPending || !headerPending.classList) return;
  headerPending.classList.remove("probe-ping");
  void headerPending.offsetWidth;
  headerPending.classList.add("probe-ping");
}

scheduleProbe();

// ── summarize: POST /api/run ─────────────────────────────────────────────────

// ── Extract original source text for up-arrow navigation ──────────────────────────

function getSourceText() {
  // Return the text that was originally entered to generate the report.
  // This is prepended to inputHistory so the user can navigate back to it.
  if (activeTab === "tab-youtube") {
    const url = urlInput.value.trim();
    return url ? "[YouTube] " + url : null;
  }
  if (activeTab === "tab-webpage") {
    const url = webpageUrl.value.trim();
    return url ? "[Webpage] " + url : null;
  }
  if (activeTab === "tab-text") {
    const title = textTitle.value ? textTitle.value.trim() : null;
    const text = textSource.value.trim();
    // Show title if present, else first 120 chars of text.
    return title ? "[Text] " + title : text ? "[Text] " + text.slice(0, 120) : null;
  }
  if (activeTab === "tab-file") {
    const file = fileSource.files && fileSource.files[0];
    return file ? "[File] " + file.name : null;
  }
  return null;
}

runForm.addEventListener("submit", (event) => {
  event.preventDefault();
  runStatus.textContent = "";
  viewingStoredChat = false;  // a new run is a report, chrome and all
  // A new run replaces whatever stored report was on screen (user,
  // 2026-12-08): the row highlight goes with it.
  activeStoredKey = null;
  markActiveStoredRow();
  setPhase("busy");

  // Capture the original source text (first thing user submitted)
  // so up-arrow can navigate back to it from any chat question.  The run is
  // a report view: the recall history takes its snapshot here (user,
  // 2026-12-12).
  beginReportInputs();
  const source = getSourceText();
  if (source !== null) {
    inputHistory.unshift(source);
    inputHistoryIndex = -1;  // start from current buffer, go up through chat → source
  }

  const questions = questionsInput.value.split("\n")
    .map((line) => line.trim())
    .filter((line) => line !== "");
  const sections = Array.from(sectionsBox.querySelectorAll('input[name="section"]'))
    .filter((box) => box.checked)
    .map((box) => box.value);
  const isYouTube = activeTab === "tab-youtube";
  const isWebpage = activeTab === "tab-webpage";

  let body;

  if (isYouTube) {
    body = {
      url: urlInput.value.trim(),
      sections: sections,
      lang: langSelect.value || null,
      size: sizeSelect.value,
      refresh_report: refreshReport ? refreshReport.checked : false,
      refresh_source: refreshSource ? refreshSource.checked : false,
    };
  } else if (isWebpage) {
    const wpUrl = webpageUrl.value.trim();
    if (!wpUrl || !/https?:\/\//.test(wpUrl)) {
      runStatus.textContent = "Enter a valid URL (http or https).";
      setPhase("form");
      return;
    }
    body = {
      source: "webpage",
      url: wpUrl,
      sections: sections,
      lang: langSelect.value || null,
      size: sizeSelect.value,
      refresh_report: refreshReport ? refreshReport.checked : false,
      refresh_source: refreshSource ? refreshSource.checked : false,
    };
  } else {
    // Text or File tab
    const isTextTab = activeTab === "tab-text";
    const textVal = isTextTab ? textSource.value : "";
    if (isTextTab) {
      if (!textVal || !textVal.trim()) {
        runStatus.textContent = "Enter some text to summarize.";
        setPhase("form");
        return;
      }
    } else {
      // File tab: read the file
      const file = fileSource.files && fileSource.files[0];
      if (!file) {
        runStatus.textContent = "Select a file.";
        setPhase("form");
        return;
      }
      const MAX_FILE = 2 * 1024 * 1024;
      if (file.size > MAX_FILE) {
        runStatus.textContent = "File too large (" + formatFileSize(file.size) + "). Use skim --file in the CLI for large files.";
        setPhase("form");
        return;
      }
      // Read file as UTF-8
      const reader = new FileReader();
      reader.onload = function() {
        let fileText = reader.result;
        // Check for UTF-8 decode artifacts; try latin-1 fallback
        const hasReplacement = /[�\uFFFD]/.test(fileText);
        if (hasReplacement && file.size > 100) {
          const reader2 = new FileReader();
          reader2.onload = function() {
            const latinText = reader2.result;
            const latinHasReplacement = /[�\uFFFD]/.test(latinText);
            if (!latinHasReplacement) {
              fileText = latinText;
              runStatus.textContent = "File contained non-UTF-8 characters; displayed using latin-1.";
            }
            submitFromFile(file, fileText);
          };
          reader2.readAsText(file, "latin-1");
          // If latin-1 reader not done, use UTF-8 result
          if (reader2.result !== null) {
            submitFromFile(file, reader2.result || fileText);
          }
        } else {
          submitFromFile(file, fileText);
        }
      };
      reader.readAsText(file, "utf-8");
      return;  // async
    }
    // Text tab (or file already read)
    const titleVal = textTitle.value ? textTitle.value.trim() : null;
    body = {
      source: "text",
      text: textVal,
      title: titleVal,
      sections: sections,
      lang: langSelect.value || null,
      size: sizeSelect.value,
      refresh_report: refreshReport ? refreshReport.checked : false,
      refresh_source: false,
    };
  }

  // No section chosen: use questions section if questions exist
  if (sections.length === 0) {
    if (questions.length) {
      body.sections = ["questions"];
    } else {
      runStatus.textContent = "Choose a section or write a question.";
      setPhase("form");
      return;
    }
  }
  if (questions.length) body.questions = questions;

  submitRunBody(body);
});

// Submit a file's content (async callback for file tab)
function submitFromFile(file, fileText) {
  // Prepend source text for up-arrow navigation.  A file run is a report
  // view like any other (user, 2026-12-12).
  beginReportInputs();
  const source = "[File] " + (file.name || "untitled");
  inputHistory.unshift(source);
  inputHistoryIndex = -1;

  // Auto-detect title: first markdown # heading, else <title>, else filename stem
  let title = textTitle.value ? textTitle.value.trim() : null;
  if (!title) {
    const mdMatch = fileText.match(/^#\s+(.+)$/m);
    if (mdMatch) {
      title = mdMatch[1].trim();
    } else {
      const htmlMatch = fileText.match(/<title[^>]*>([^<]+)<\/title>/i);
      if (htmlMatch) {
        title = htmlMatch[1].trim();
      } else {
        title = file.name.replace(/\.[^.]+$/, "");
      }
    }
  }
  const body = {
    source: "text",
    text: fileText,
    title: title,
    file_name: file.name,
    sections: sections,
    lang: langSelect.value || null,
    size: sizeSelect.value,
    refresh_report: refreshReport ? refreshReport.checked : false,
    refresh_source: false,
  };
  submitRunBody(body);
}

// Submit the run request (shared by all tabs)
function submitRunBody(body) {
  fetch("/api/run", {
    method: "POST",
    headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  })
    .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
    .then(({ status, data }) => {
      if (status === 202) {
        attach(data.job);
        return;
      }
      if (status === 409) {
        // The server is still processing the old job. Try to attach to it;
        // if the SSE fails (job gone or stuck), the error handler will reset.
        runStatus.textContent = "A summary is already running: showing it.";
        attach(data.job);
        return;
      }
      if (status === 404 && jobId) {
        // The old job was cancelled and no longer exists. Reset and tell the
        // user they need to start fresh.
        jobId = null;
        state = SkimView.initial();
        setPhase("form");
        draw();
        runStatus.textContent = "Previous summary was cancelled. Enter a URL and click Summarize.";
        return;
      }
      if (status === 400 && data.error === "invalid url") {
        runStatus.textContent = (activeTab === "tab-text" || activeTab === "tab-file") ? "Invalid URL." : "Not a YouTube URL.";
        setPhase("form");
        return;
      }
      if (status === 400 && data.error === "invalid setting") {
        runStatus.textContent = "Invalid " + data.field + ".";
        setPhase("form");
        return;
      }
      runStatus.textContent = "Could not start the summary.";
      setPhase("form");
    })
    .catch(() => {
      runStatus.textContent = "Could not start the summary.";
      setPhase("form");
    });
}

// formatFileSize helper
function formatFileSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " kB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}

// HTML-escape a string for safe text rendering
function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// ── chat (follow-up questions) ──────────────────────────────────────────────────

function sendChat(question, chapterIndex) {
  // Show the chat section (now inside the chat panel).
  switchToChatTab();
  chatHint.textContent = "";
  chatSend.disabled = true;
  chatStopRequested = false;

  // Track in input history for up/down navigation.
  inputHistory.push(question);
  inputHistoryIndex = -1;

  // Immediately add the user's question and an empty assistant placeholder.
  // During streaming, chat_token accumulates on the placeholder; chat_done
  // replaces it with the final answer — no duplication possible.
  const chatLenBefore = state.chatMessages.length;
  state.chatMessages.push({ role: "user", text: question });
  state.chatMessages.push({ role: "assistant", text: "", _partial: true });
  state.chatActive = true;

  // Render immediately so the user's blue bubble appears while waiting.
  draw();

  const body = { question };
  if (chatReportKey) body.report_key = chatReportKey;
  if (chapterIndex !== undefined) body.chapter_index = chapterIndex;
  if (chatVideoId) body.video_id = chatVideoId;

  // A refused or failed send: take the bubbles back and say why — draw()
  // hides the hint once messages exist, so an error left in chatHint would
  // be invisible and the empty assistant placeholder would linger (the
  // New Chat "no answer" report).
  const settleFail = (message) => {
    state.chatMessages.length = chatLenBefore;
    state.chatActive = false;
    updateChatButtons();
    chatHint.textContent = message;
    draw();
  };

  // Free-form chat: send the full conversation history.  The session key
  // keeps the history entry stable across the session's questions — the
  // server saves the conversation at every change (user, 2026-12-12: no
  // save button; "saved at all times when anything changes").
  if (!chatReportKey && !chatVideoId) {
    if (!chatSessionId) {
      chatSessionId = "chat:" + Math.random().toString(36).slice(2) +
        Date.now().toString(36);
    }
    body.conversation = state.chatMessages
      .filter((m) => m.role === "user" || (m.role === "assistant" && m.text))
      .map((m) => ({ role: m.role, text: m.text }));
    body.chat_session = chatSessionId;
  }

  fetch("/api/chat", {
    method: "POST",
    headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  })
    .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
    .then(({ status, data }) => {
      if (status === 409) {
        // The send is refused: take back the bubbles we just drew, or a
        // refused question leaves an orphaned pair on the chat tab
        // (user, 2026-12-03).
        settleFail("A run is already in progress: wait for it.");
        return;
      }
      if (status === 202) {
        chatJobId = data.job;
        chatJobActive = true;
        chatStreaming = false;
        // The pill tells the usual LLM story for a chat job too (user,
        // 2026-12-06: no "Chat…" label): start its clock so the waiting
        // phase reads "Loading model…" → stage seconds → "streaming".
        pendingJobStartedAt = Date.now();
        pendingStageStarted = false;
        updateHeaderPending();
        updateChatButtons();
        // Attach to the chat SSE stream.
        const chatSource = new EventSource("/api/events/" + chatJobId);
        const chatStream = chatSource;
        let chatDoneReceived = false;  // track if chat completed successfully
        for (const type of ["chat_token", "chat_done", "error", "notice"]) {
          chatStream.addEventListener(type, (event) => {
            if (chatStream !== chatSource) return;
            if (typeof event.data !== "string") return;
            const e = JSON.parse(event.data);
            state = SkimView.reduce(state, e);
            draw();
            // Scroll chat messages container to the bottom after each message.
            if (chatMessages) {
              chatMessages.scrollTop = chatMessages.scrollHeight;
            }
            // Also scroll the chat section into view on the page.
            if (chatSection) {
              chatSection.scrollIntoView({ behavior: "smooth", block: "end" });
            }
            if (e.type === "chat_done") chatDoneReceived = true;
            if (e.type === "chat_token") {
              chatStreaming = true;
              updateHeaderPending();
            }
            if (e.type === "notice" && chatHint) {
              // Truncation notices show in the hint line (2026-12-12):
              // the #result copy of a notice is hidden in the terminal
              // report view where the chat lives.  The hint clears on the
              // next question.
              chatHint.textContent = e.text;
            }
          });
        }
        chatSource.addEventListener("error", () => {
          if (chatStream !== chatSource) return;
          // Only show "Connection lost" if chat_done was NOT received yet.
          // Normal SSE closure (server finishes sending all events) fires
          // this; so does a stop the user asked for (chatStopRequested) —
          // there the closure is the point, not a failure.
          if (!chatDoneReceived && !chatStopRequested) {
            chatHint.textContent = "Connection lost.";
          }
          resetChatState();
        });
        return;
      }
      settleFail(data.error || "Could not start the chat.");
    })
    .catch(() => {
      settleFail("Could not start the chat.");
    });
}

// Update chat button states based on job status
function updateChatButtons() {
  const hasActiveJob = chatJobId !== null;
  // While a report run (or a resume) is in flight, the input row is locked:
  // a question sent then is refused (409) and leaves orphaned bubbles on the
  // chat tab.  It unlocks when the run settles (user, 2026-12-03).
  const runBusy = jobId !== null && !SkimView.finished(state);
  // One merged button (user, 2026-12-12: stop and send are never active at
  // the same time): while a chat job runs it is the stop button; otherwise
  // it is the send button — disabled while a report run locks the row.  The
  // icon and the tooltip follow the state.
  if (chatSend) {
    chatSend.disabled = runBusy;
    if (hasActiveJob) {
      chatSend.textContent = "⏹";
      chatSend.title = "Stop";
    } else {
      chatSend.textContent = "▶";
      chatSend.title = "Send";
    }
  }
  if (chatInput) {
    chatInput.disabled = hasActiveJob || runBusy;
  }
}

// Reset all chat state (on done/error/cancelled)
function resetChatState() {
  chatJobId = null;
  chatJobActive = false;
  chatStreaming = false;
  updateHeaderPending();
  updateChatButtons();
  if (chatInput) {
    chatInput.value = "";
    autoGrowReset();
  }
  // Don't disable restart on reset — it stays enabled once a question was asked
}

// Check for existing conversation to enable restart button
function checkForConversation() {
  if (!chatReportKey) return;
  fetch("/api/history/" + chatReportKey, {
    method: "GET",
    headers: { "X-Skim-Token": token },
  })
    .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
    .then(({ status, data }) => {
      // Get conversation_history from the stored report (task 11).
      const report = (data.events && data.events[1] && data.events[1].report) || null;
      const pairs = (report && report.conversation_history) || [];
      if (pairs.length > 0) {
        chatHasQuestions = true;
        if (chatRestart) chatRestart.disabled = false;
      } else {
        chatHasQuestions = false;
        if (chatRestart) chatRestart.disabled = true;
      }
    })
    .catch(() => {
      // If we can't check, assume no conversation
      chatHasQuestions = false;
    });
}

// Source-kind badge: derive from key prefix (YouTube, Text, File, Webpage, Chat)
function getSourceKindBadge(entry) {
  const key = entry.key || "";
  const colonIdx = key.indexOf(":");
  if (colonIdx < 0) return null;
  const kind = key.slice(0, colonIdx);
  const kindMap = { youtube: "YouTube", text: "Text", file: "File", webpage: "Webpage", chat: "Chat" };
  return kindMap[kind] || null;
}

// Render source-kind badge in history entries
function renderHistoryEntry(entry) {
  const badge = getSourceKindBadge(entry);
  return badge ? '[<span class="badge">' + badge + '</span>]' : '';
}

// Copy button for answer blocks
function addCopyButton(block, text) {
  const copyBtn = document.createElement("button");
  copyBtn.className = "copy-btn";
  copyBtn.textContent = "Copy";
  copyBtn.title = "Copy to clipboard";
  copyBtn.addEventListener("click", () => {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => {
        copyBtn.textContent = "Copied ✓";
      }).catch(() => {
        copyBtn.textContent = "Failed";
      });
    }
  });
  block.style.position = "relative";
  copyBtn.style.position = "absolute";
  copyBtn.style.top = "4px";
  copyBtn.style.right = "4px";
  copyBtn.style.fontSize = "11px";
  copyBtn.style.padding = "2px 6px";
  block.appendChild(copyBtn);
  return copyBtn;
}

// Clear chat button (2026-12-12, user request): delete this report's
// conversation — confirm first, and only the conversation goes: the open
// report stays on screen (the old reset wiped the whole view with it).
if (chatRestart) {
  chatRestart.addEventListener("click", () => {
    if (!chatReportKey) return;
    if (!confirm("Clear the chat? This deletes the conversation.")) return;
    fetch("/api/chat/reset", {
      method: "POST",
      headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
      body: JSON.stringify({ report_key: chatReportKey }),
    })
      .then(() => {
        state = { ...state, chatMessages: [] };
        chatHasQuestions = false;
        chatJobId = null;
        updateChatButtons();
        chatRestart.disabled = true;
        chatHint.textContent = "Chat cleared. Ask a new question.";
        draw();
      })
      .catch(() => {
        chatHint.textContent = "Could not clear the chat.";
      });
  });
}

// Rerun button: show the form with loaded parameters so the user
// can adjust and submit a new summary.
if (reportRerun) {
  reportRerun.addEventListener("click", () => {
    // Rerun is a fresh run: the stored row's highlight goes with it
    // (user, 2026-12-08).
    activeStoredKey = null;
    markActiveStoredRow();
    setPhase("form");
    // Scroll the form to the top so the user sees it immediately.
    const form = document.querySelector("#run");
    if (form) form.scrollIntoView({ behavior: "smooth", block: "start" });
  });
}

// Discard button (2026-12-12, user request): delete the open report from
// history.  Confirm first (it cannot be undone); on success the row leaves
// the list and the view goes back to the fresh form.
if (reportDiscard) {
  reportDiscard.addEventListener("click", () => {
    const key = chatReportKey;
    if (!key) return;
    const titleEl = document.getElementById("report-title");
    const name = (titleEl && titleEl.textContent.trim()) || "this report";
    if (!confirm("Discard \"" + name + "\"? This deletes it from history. This cannot be undone.")) return;
    reportDiscard.disabled = true;
    fetch("/api/history/delete", {
      method: "POST",
      headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
      body: JSON.stringify({ keys: [key] }),
    })
      .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
      .then(({ status, data }) => {
        reportDiscard.disabled = false;
        if (status !== 200) {
          alert(data.error || "Could not discard the report.");
          return;
        }
        activeStoredKey = null;
        markActiveStoredRow();
        loadHistory();
        if (newRunBtn) newRunBtn.click();  // the entry is gone: back to the form
      })
      .catch(() => {
        reportDiscard.disabled = false;
        alert("Could not discard the report.");
      });
  });
}

// Copy as Markdown: build the markdown from the report's state (not from
// the DOM — Área 28, 2026-12-13): the raw text keeps the model's
// formatting, the chapters carry timestamped links, the metadata (channel,
// duration, model, language) is included, and the chat panel (initial
// questions + the conversation) — the old textContent scrape lost all of it.
if (reportCopyMd) {
  reportCopyMd.addEventListener("click", () => {
    const mdText = SkimView.toMarkdown(state);

    if (mdText.trim()) {
      navigator.clipboard.writeText(mdText.trim()).then(() => {
        // Show feedback: temporarily change button text.
        const btn = document.getElementById("report-copy-md");
        if (btn) {
          btn.classList.add("copied");
          btn.title = "Copied!";
          window["set" + "Timeout"](() => {
            btn.classList.remove("copied");
            btn.title = "Copy as Markdown";
          }, 2000);
        }
      }).catch(() => {
        // Clipboard write failed (e.g., no permission or unsupported).
        const btn = document.getElementById("report-copy-md");
        if (btn) {
          btn.classList.add("failed");
          btn.title = "Failed";
          window["set" + "Timeout"](() => {
            btn.classList.remove("failed");
            btn.title = "Copy as Markdown";
          }, 2000);
        }
      });
    }
  });
}

// Auto-grow textarea from 1 line up to 4 lines, then scroll
function autoGrowReset() {
  if (!chatInput) return;
  chatInput.style.height = "auto";
  chatInput.rows = 1;
}

function autoGrow() {
  if (!chatInput) return;
  // Set height to auto to get the scrollHeight
  chatInput.style.height = "auto";
  const scrollHeight = chatInput.scrollHeight;
  // Cap at 4 lines
  const maxLines = 4;
  // Approximate line height from computed style
  const lineHeight = parseInt(getComputedStyle(chatInput).lineHeight) || 20;
  const cappedHeight = Math.min(scrollHeight, lineHeight * maxLines);
  chatInput.style.height = cappedHeight + "px";
  if (scrollHeight > cappedHeight) {
    chatInput.style.overflowY = "auto";
  } else {
    chatInput.style.overflowY = "hidden";
  }
}

if (chatInput) {
  chatInput.addEventListener("input", autoGrow);
  autoGrowReset();
}

// The chat send button is the merged send/stop button (user, 2026-12-12):
// while a chat job runs it cancels it, otherwise it sends the question.
chatSend.addEventListener("click", () => {
  if (chatJobId !== null) {
    chatStopRequested = true;
    fetch("/api/cancel/" + chatJobId, {
      method: "POST",
      headers: { "X-Skim-Token": token },
    })
      .then(() => {
        resetChatState();
      })
      .catch(() => {
        // Even if cancel fails, reset the state
        resetChatState();
      });
    return;
  }
  const q = chatInput.value.trim();
  if (!q) {
    chatHint.textContent = "Please enter a question.";
    return;
  }
  chatHasQuestions = true;
  if (chatRestart) chatRestart.disabled = false;
  chatInput.value = "";
  autoGrowReset();
  sendChat(q);
});

if (chatInput) {
  chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      chatSend.click();
      return;
    }
    // Up/Down: navigate input history.
    if (e.key === "ArrowUp") {
      e.preventDefault();
      if (inputHistory.length === 0) return;
      // If at the buffer (uncommitted text), save it and move into history.
      if (inputHistoryIndex === -1) {
        inputHistoryIndex = inputHistory.length - 1;
      } else {
        inputHistoryIndex = Math.max(0, inputHistoryIndex - 1);
      }
      // Save current unsent text and show the history entry.
      const entry = inputHistory[inputHistoryIndex];
      if (entry !== undefined) chatInput.value = entry;
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (inputHistory.length === 0) return;
      // If we are past the end of history, restore the unsent buffer.
      if (inputHistoryIndex >= inputHistory.length - 1) {
        inputHistoryIndex = -1;
        return;
      }
      // Move one step forward in history.
      inputHistoryIndex += 1;
      const entry = inputHistory[inputHistoryIndex];
      if (entry !== undefined) chatInput.value = entry;
      return;
    }
    // Shift+Enter: allow default (insert newline)
  });
}

// ── Task 16/5: file tab preview + drag-and-drop (read file name + size) ──────────

const dropZone = document.querySelector("#drop-zone");

if (fileSource) {
  fileSource.addEventListener("change", () => {
    const file = fileSource.files && fileSource.files[0];
    if (file) {
      fileStatus.textContent = file.name + " — " + formatFileSize(file.size);
    } else {
      fileStatus.textContent = "";
    }
  });
}

// Task 5: Drag-and-drop support for the file tab.
if (dropZone) {
  // Click on the drop zone triggers the hidden file input.
  dropZone.addEventListener("click", (e) => {
    // Don't trigger if clicking on the hint text (pointer-events: none).
    if (e.target.classList.contains("drop-hint")) return;
    fileSource.click();
  });

  // Highlight the drop zone when a file is dragged over.
  dropZone.addEventListener("dragover", (e) => {
    e.preventDefault();
    e.stopPropagation();
    dropZone.classList.add("drag-over");
  });

  dropZone.addEventListener("dragleave", (e) => {
    e.preventDefault();
    e.stopPropagation();
    dropZone.classList.remove("drag-over");
  });

  dropZone.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    dropZone.classList.remove("drag-over");

    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length > 0) {
      fileSource.files = files;  // Assign to the file input for existing logic
      const file = files[0];
      if (file) {
        fileStatus.textContent = file.name + " — " + formatFileSize(file.size);
      } else {
        fileStatus.textContent = "";
      }
    }
  });
}

// ── Task 16: webpage preview button ────────────────────────────────────────────

if (webpagePreview) {
  webpagePreview.addEventListener("click", () => {
    const url = webpageUrl.value.trim();
    if (!url || !/https?:\/\//.test(url)) {
      previewInfo.textContent = "Enter a valid URL (http or https) first.";
      return;
    }
    previewInfo.textContent = "";
    fetch("/api/preview", {
      method: "POST",
      headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
      body: JSON.stringify({ url: url }),
    })
      .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
      .then(({ status, data }) => {
        if (status !== 200) {
          previewInfo.textContent = "Could not preview: " + (data.error || "unknown error");
          return;
        }
        // Show preview info as text (plain text only)
        let text = "";
        if (data.title) {
          text += (data.title.length > 60 ? data.title.slice(0, 60) + "…" : data.title);
        }
        if (data.excerpt) {
          text += (text ? "\n" : "") + (data.excerpt.length > 200 ? data.excerpt.slice(0, 200) + "…" : data.excerpt);
        }
        previewInfo.textContent = text || "Preview ready.";
      })
      .catch(() => {
        previewInfo.textContent = "Could not preview the page.";
      });
  });
}

// ── the history (task 15a: enriched rows, edit mode; step 4: filters, search) ─

const historyList = document.querySelector("#history-list");
const historyStatus = document.querySelector("#history-status");
const historyEditBtn = document.querySelector("#history-edit");
const historyGroupBtn = document.querySelector("#history-group");
const historyToolbar = document.querySelector("#history-toolbar");
const historySearch = document.querySelector("#history-search");
const filterSource = document.querySelector("#filter-source");
const filterModel = document.querySelector("#filter-model");
const filterLang = document.querySelector("#filter-lang");
const clearFiltersBtn = document.querySelector("#clear-filters");
const selectAllBtn = document.querySelector("#select-all");
const selectNoneBtn = document.querySelector("#select-none");
const deleteBtn = document.querySelector("#delete-selected");

let editMode = false;
// 1i: rows folded under their source (a display mode, composes with Edit).
// Persisted (user, 2026-12-04): a reload — needed to pick up new CSS — must
// not silently ungroup the list, or the sticky frosted group headers (and
// the blur they show) would vanish on every refresh.
const GROUP_MODE_KEY = "skim-group-mode";
let groupMode = localStorage.getItem(GROUP_MODE_KEY) === "1";
// Which groups are collapsed (user, 2026-12-07): a Set of group keys, persisted
// so a reload keeps the list as the user left it.  A key is dropped when its
// group no longer exists (deleted report), so the Set never grows stale.
const COLLAPSED_KEY = "skim-collapsed-groups";
let collapsedGroups = new Set();
try {
  const raw = localStorage.getItem(COLLAPSED_KEY);
  if (raw) collapsedGroups = new Set(JSON.parse(raw));
} catch (e) { /* storage blocked or corrupt: start with none collapsed */ }
function persistCollapsed() {
  try { localStorage.setItem(COLLAPSED_KEY, JSON.stringify(Array.from(collapsedGroups))); }
  catch (e) { /* storage blocked: the collapse lasts this session only */ }
}

// The sidebar's top section (buttons, "Stored reports", search, filters)
// is a sticky frosted band on desktop: the list scrolls under it (the
// scroll container moved from #history-list to .sidebar-content, user,
// 2026-12-04).  The group header sticks just below the band, not behind
// it — publish the band's height as --sidebar-top-h (style.css reads it).
const sidebarTopEl = document.querySelector(".sidebar-top");
if (sidebarTopEl && typeof ResizeObserver !== "undefined") {
  const publishSidebarTopHeight = () => {
    document.documentElement.style.setProperty("--sidebar-top-h", (sidebarTopEl.offsetHeight || 0) + "px");
  };
  new ResizeObserver(publishSidebarTopHeight).observe(sidebarTopEl);
  publishSidebarTopHeight();
}
let selectedKeys = new Set();
let searchFilter = "";  // current search text (compared in lowercase)
let sourceFilter = "";  // "" = all; else a key prefix: youtube/webpage/text/file/chat
let modelFilter = "";   // "" = all; else an exact model name
let langFilter = "";     // "" = all; else an exact language code
let modelOptions = [];  // the <option> nodes added to #filter-model
let langOptions = [];   // the <option> nodes added to #filter-lang

// The source kind of an entry: the prefix of its key ("youtube", "chat", …).
function entrySourceKind(entry) {
  const key = entry.key || "";
  const colonIdx = key.indexOf(":");
  return colonIdx > 0 ? key.slice(0, colonIdx).toLowerCase() : "";
}

// An entry passes the live filters (search text + source + model + language).
function entryMatches(entry) {
  if (sourceFilter && entrySourceKind(entry) !== sourceFilter) return false;
  if (modelFilter && (entry.model || "") !== modelFilter) return false;
  if (langFilter && entryLangCode(entry) !== langFilter) return false;
  if (searchFilter) {
    const text = SkimView.entryText(entry).toLowerCase();
    if (text.indexOf(searchFilter.toLowerCase()) === -1) return false;
  }
  return true;
}

// 1i: the group key is the source's video_id.  All chats (the rows without
// a source, created with "New Chat") share a single group (user,
// 2026-12-06).  When the deferred sources arrive the key generalizes: a
// webpage's normalized URL, a file's path, a text's hash.
function groupKeyOf(entry) {
  if (entrySourceKind(entry) === "chat") return "chat";
  return entry.video_id || "";
}

function visibleEntries() {
  return _cachedEntries.filter(entryMatches);
}

// The full language name for a code ("" until /api/choices populated #lang).
function languageName(code) {
  if (!langSelect) return "";
  for (const opt of langSelect.options) {
    if (opt.value === code) return opt.textContent;
  }
  return "";
}

// The display label for a code: the full name when the choices are known,
// the code itself otherwise (user, 2026-12-05: the metadata card should
// say "Spanish", not "es").  Region-qualified codes (YouTube's tracks carry
// e.g. "es-US"): the label is the language, not its region — the full name
// when known, else the base code (user, 2026-12-11: "não devia ser só ES?").
function languageLabel(code) {
  if (!code) return "";
  const base = code.split("-")[0];
  return languageName(code) || languageName(base) || base;
}

// The language code an entry was produced in (user, 2026-12-10: the
// language must always show): the request's own lang when stored, else the
// code of its output language — every report stores one (the column is NOT
// NULL, "English" by default), so no report row is language-less.  A chat
// row has none: its "English" is the column default, not a record of the
// conversation's language.  "" is the safeguard — nothing known: the row
// shows no chip and no language filter matches it.
function entryLangCode(entry) {
  if (entry.lang) return entry.lang;
  if (entrySourceKind(entry) === "chat") return "";
  const out = (entry.output_language || "").trim();
  if (!out || !langSelect) return "";
  // The output language is stored as a full name ("English"): map it back
  // to its code with the #lang choices so the chip and the filter stay
  // codes.  A value that is already a code passes through.
  for (const opt of langSelect.options) {
    if (!opt.value) continue;
    if (opt.value === out || opt.textContent === out) return opt.value;
  }
  return "";
}

// Section abbreviations for display.
const SECTION_MAP = { summary: "s", keypoints: "k", chapters: "c", questions: "q", analysis: "a" };

// The rename pencil as an inline SVG (user, 2026-12-10): the ✎ glyph
// rendered mirrored and off-centre in the embedded WebKit; a stroked path
// centred by the button's flexbox looks the same everywhere, tip at the
// lower left — the app's reading direction, no flip needed.  The paint
// (fill/stroke) lives in the stylesheet, like the pace chart's (the
// colors-come-from-the-stylesheet rule).
function renamePencil() {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "12");
  svg.setAttribute("height", "12");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(NS, "path");
  path.setAttribute("d", "M17 3a2.828 2.828 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z");
  svg.appendChild(path);
  return svg;
}

// 1i: the group's header — the source's title (the newest row's display
// title, so a rename shows up here), the source's badge (the rows of the
// group drop theirs, user 2026-12-04) and how many rows the group holds.
// In edit mode it carries a checkbox that selects the whole group at once.
// The chats' group (user, 2026-12-06) is a category, not a source: its
// header reads "Chats", carries no badge, and its rows keep their own
// titles (each chat is told apart by its own title, not by the header).
function historyGroupHead(key, group) {
  const li = document.createElement("li");
  li.className = "group-head";
  li.dataset.key = key;
  li.dataset.count = String(group.length);
  // The head of the group that holds the report on screen lights up too
  // (user, 2026-12-10); markActiveStoredRow keeps the class in sync when
  // the open report changes without a re-render.
  if (activeStoredKey && group.some((e) => e.key === activeStoredKey)) {
    li.classList.add("group-active");
  }
  // Clicking the head folds/unfolds the group (user, 2026-12-08): the head
  // itself is the toggle — no chevron (user, 2026-12-10: "remove a seta dos
  // cabeçalhos").  Set in both modes; in flat mode there are no heads, so it
  // never fires.
  const toggleGroup = () => {
    const wasCollapsed = collapsedGroups.has(key);
    if (wasCollapsed) collapsedGroups.delete(key);
    else collapsedGroups.add(key);
    persistCollapsed();
    // The open/close animation (user, 2026-12-07): the View Transitions
    // crossfade when the browser has them; the plain re-render otherwise.
    if (typeof document.startViewTransition === "function") {
      document.startViewTransition(() => renderHistoryFromList());
    } else {
      renderHistoryFromList();
    }
    // Expanding shows the whole group at once (user, 2026-12-08): scroll so
    // the head lands at the sticky line and every row is visible.
    if (wasCollapsed) revealGroup(key);
  };
  li.addEventListener("click", toggleGroup);
  if (groupMode) li.classList.add("group-toggleable");
  const first = group[0];
  const data = first.data || {};
  const isChatGroup = key === "chat";
  const full = isChatGroup ? "Chats"
    : ((data._user_title || first.title || first.channel || "").trim() || "(untitled)");
  // The collapsed state is a class on the head (user, 2026-12-10: the
  // chevron is gone, so the head itself carries the state the CSS keys on —
  // the darker fill and the desktop margin-bottom) plus aria-expanded for
  // the accessible name; only in group mode — a flat list has no groups.
  if (groupMode) {
    li.classList.toggle("collapsed", collapsedGroups.has(key));
    li.setAttribute("aria-expanded", String(!collapsedGroups.has(key)));
    // Keyboard parity with the chevron button this replaces (user,
    // 2026-12-10): the head becomes a toggle button — focusable, and
    // Enter/Space folds/unfolds the group.
    li.setAttribute("role", "button");
    li.tabIndex = 0;
    li.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleGroup();
      }
    });
  }
  if (editMode) {
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.title = isChatGroup ? "Select all chats" : "Select this source's rows";
    const all = group.every((e) => selectedKeys.has(e.key));
    const some = group.some((e) => selectedKeys.has(e.key));
    cb.checked = all;
    cb.indeterminate = !all && some;
    // A real browser toggles checked before the click fires, the test
    // harness does not — so the state is derived from the selection, never
    // from the box: all selected clears the group, anything else selects it.
    cb.addEventListener("click", (e) => {
      e.stopPropagation();
      const target = !group.every((e2) => selectedKeys.has(e2.key));
      for (const e2 of group) {
        if (target) selectedKeys.add(e2.key);
        else selectedKeys.delete(e2.key);
      }
      renderHistoryFromList();
      updateToolbarButtons();
    });
    li.appendChild(cb);
  }
  const title = document.createElement("span");
  title.className = "group-title";
  // The title fits TWO lines at any width (user, 2026-12-08): the head is
  // taller now — the title on top, the source and the count on their own
  // line below (the user's layout: "[YouTube] · 1 report").  Long titles
  // are cut with an ellipsis by the CSS clamp, not wrapped past two lines.
  // The 60-char cap only applies when there is no CSS truncation (the test
  // harness): in a browser the span itself ellipsizes.
  const canEllipsize = typeof CSS !== "undefined" && CSS.supports
    && CSS.supports("-webkit-line-clamp", "2");
  title.textContent = (canEllipsize || full.length <= 120) ? full : full.slice(0, 120) + "…";
  li.title = full;  // the untruncated title on hover
  // The title and the meta row (source badge + count) stack in a column
  // (user, 2026-12-08): the count reads "· 1 report" / "· 2 reports"
  // after the badge — the chats' group has no badge, so its meta is just
  // the count.
  const body = document.createElement("div");
  body.className = "group-head-body";
  body.appendChild(title);
  const meta = document.createElement("div");
  meta.className = "group-head-meta";
  // The source's badge, carried by the header instead of repeated on every
  // row (user, 2026-12-04): the rows of the group drop theirs (below).
  const sourceKind = isChatGroup ? null : getSourceKindBadge(first);
  if (sourceKind) {
    const badge = document.createElement("span");
    badge.className = "history-badge source-" + sourceKind.toLowerCase();
    badge.textContent = sourceKind;
    meta.appendChild(badge);
  }
  const count = document.createElement("span");
  count.className = "group-count";
  const n = group.length;
  count.textContent = sourceKind
    ? "· " + n + (n === 1 ? " report" : " reports")
    : n + (n === 1 ? " report" : " reports");
  meta.appendChild(count);
  body.appendChild(meta);
  li.appendChild(body);
  return li;
}

// 1i: which head shows at the sticky line is left entirely to CSS (user,
// 2026-12-08: "there is a moment when the first group header is visible
// but the items are of the second header").  Every head carries the same
// height (style.css reserves two lines for the title), the same sticky
// offset, the same z-index and an opaque fill, so when the incoming
// group's head pins at the line it paints exactly over the previous one —
// per frame, by the compositor, with no JS in between.  The old approach
// hid the pushed-out heads from a scroll handler, but macOS scrolls
// overflow on the compositor: every frame paints with the new offset
// BEFORE the scroll event reaches the main thread, so during a fling the
// classes were always a frame stale — the previous group's head stayed on
// top of the current group's rows.  Pure CSS sticky has no such lag.
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("scroll", (ev) => {
    noteScrollMove(ev);
  }, { capture: true, passive: true });
}

// 1i: settle-on-scroll-stop (user, 2026-12-05): when the history list stops
// scrolling down with the groups on, finish the group's transition with a
// small scroll — "se largamos sobrepostos, automatiza um pequeno scroll para
// acabar de mover o grupo em que mexemos".  The next group boundary below is
// settled to when it is close (a quarter of the scrollport); stopping
// mid-group to read never yanks.  Downward only (user, 2026-12-08): the
// first version settled in both directions, but "when scrolling up the group
// is collapsed too soon" — an upward snap yanked the rows away while the
// user read them.  Scrolling up never moves the list on its own now.
const headOffsets = new Map();  // group key -> the head's offset within the scroll content
let _settleDir = 0;             // +1 down, -1 up — the last movement's direction
let _settleLastTop = null;
let _settleScroller = null;
let _settleWatchId = 0;         // the watch session; a scroll event starts a new one
let _settleStable = 0;          // consecutive frames with the list not moving
let _settleTarget = null;       // the scrollTop the last settle snapped to; a stop
                                // there is our own smooth scroll arriving, never a
                                // new settle (user, 2026-12-08: the list kept
                                // scrolling and settling after the mouse stopped —
                                // each snap re-armed the watch, which settled to
                                // the next boundary, cascading through the list)

// The scroll-stop watch: a self-scheduling rAF loop that fires settleHistory()
// once the list has not moved for a dozen frames (~200 ms at 60 Hz).  rAF —
// not a timer — keeps app.js timer-free (the test harness has no timers,
// test_app_js_is_plain); the loop only ever starts from a scroll event, so
// the harness (which never scrolls) never sees it.
function watchSettle(session) {
  if (typeof requestAnimationFrame !== "function") return;
  requestAnimationFrame(() => {
    if (session !== _settleWatchId) return;  // a newer scroll event took over
    const sc = _settleScroller;
    if (!sc) return;
    const S = sc.scrollTop;
    if (S !== _settleLastTop) {
      _settleLastTop = S;
      _settleStable = 0;
      watchSettle(session);
      return;
    }
    _settleStable++;
    if (_settleStable >= 12) settleHistory();  // stopped — settle and end the loop
    else watchSettle(session);
  });
}

// A head's boundary scroll position is its offset within the scroll content
// minus the sticky band: the scrollTop at which that head sits exactly at the
// sticky line.  A head in normal flow gives its offset from its rect
// (offset = rect.top - scrollerTop + scrollTop); a stuck head's rect is
// clamped to the line, so its offset comes from the cache — refreshed the
// last time the head was in flow (heads start in flow at the top of the
// list, and every scroll pass refreshes the ones below the line).
function cacheHeadOffsets(sc) {
  const heads = document.querySelectorAll("#history-list li.group-head");
  if (!heads.length) return;
  const first = heads[0];
  if (typeof first.getBoundingClientRect !== "function") return;
  const line = first.getBoundingClientRect().top;
  const top = sc.getBoundingClientRect().top;
  for (let i = 0; i < heads.length; i++) {
    const h = heads[i];
    if (h.getBoundingClientRect().top > line + 0.5) {
      headOffsets.set(h.dataset.key || "", h.getBoundingClientRect().top - top + sc.scrollTop);
    }
  }
}

// The settle: the next group boundary below, when it is close enough to be
// "um pequeno scroll" — downward only (see the guard in settleHistory).
function settleHistory() {
  const dir = _settleDir;
  const sc = _settleScroller;
  // Downward only (user, 2026-12-08): an upward snap yanked the current
  // group's rows away while the user read them ("the group is collapsed too
  // soon"); scrolling up never settles now — the rows stay put.
  if (dir <= 0 || !sc || typeof sc.scrollTo !== "function") return;
  const heads = document.querySelectorAll("#history-list li.group-head");
  if (!heads.length) return;
  const first = heads[0];
  if (typeof first.getBoundingClientRect !== "function") return;
  cacheHeadOffsets(sc);
  // The sticky band's height in scroll-content coordinates.
  const offset = first.getBoundingClientRect().top - sc.getBoundingClientRect().top;
  const S = sc.scrollTop;
  // At the very top the first head sits at the sticky line; a snap to the
  // next boundary would pin the second head over it and leave the first
  // group unreachable (user, 2026-12-08: "volto ao top … o segundo grupo
  // move-se para cima e o primeiro fica inacessível").  At the top the list
  // is already where the user wants it — never settle from there.
  if (S < 1) return;
  // Our own settle's smooth scroll has arrived (user, 2026-12-08): the
  // stop is the snap we asked for, not a new mouse stop — never re-settle
  // on it, or the list cascades through the group boundaries forever.
  if (_settleTarget !== null && Math.abs(S - _settleTarget) < 1) { _settleTarget = null; return; }
  const bounds = [];
  for (let i = 0; i < heads.length; i++) {
    const O = headOffsets.get(heads[i].dataset.key || "");
    if (typeof O === "number") bounds.push(O - offset);
  }
  if (!bounds.length) return;
  bounds.sort((a, b) => a - b);
  let target = null;
  for (let i = 0; i < bounds.length; i++) { if (bounds[i] > S + 0.5) { target = bounds[i]; break; } }
  if (target === null) return;
  if (Math.abs(target - S) > sc.clientHeight * 0.25) return;  // only "um pequeno scroll"
  _settleTarget = target;
  sc.scrollTo({ top: target, behavior: "smooth" });
}

// Expanding a group shows all of its rows at once (user, 2026-12-08:
// "expandir os itens todos do grupo de uma só vez").  After the re-render,
// scroll so the group's head lands at the sticky line and its rows flow below
// it — without this the expanded rows could sit below the fold or behind the
// frosted band ("expands partially").  Only called on expand; a collapse
// removes rows and needs no scroll.
function revealGroup(key) {
  const heads = document.querySelectorAll("#history-list li.group-head");
  let head = null;
  for (let i = 0; i < heads.length; i++) {
    if (heads[i].dataset.key === key) { head = heads[i]; break; }
  }
  if (!head) return;
  const sc = document.querySelector(".column .sidebar-content");
  if (!sc || typeof sc.scrollTo !== "function") return;  // harness: no viewport
  if (typeof head.getBoundingClientRect !== "function" || typeof sc.getBoundingClientRect !== "function") return;
  const scTop = sc.getBoundingClientRect().top;
  const S = sc.scrollTop;
  // The sticky line's height: the first head is always stuck at it (its
  // natural position is above the line whenever the list is anywhere but the
  // very top), so its rect gives the line.
  const bandH = heads[0].getBoundingClientRect().top - scTop;
  // The head's content offset: an in-flow head's rect is truthful (offset =
  // its scrollport position + scrollTop).  A stuck head's rect is clamped to
  // the line, so leave the list where it is then (rare: the user expands a
  // head exactly while it is stuck).
  const headPos = head.getBoundingClientRect().top - scTop;
  if (headPos < bandH - 0.5) return;  // stuck: nothing truthful to measure
  const target = headPos + S - bandH;  // the head's natural position at the line
  if (Math.abs(target - S) < 1) return;  // already there
  // Our own smooth scroll arriving is not a new settle (same guard as the
  // settle's own snap): never let it re-arm the cascade.
  _settleTarget = target;
  sc.scrollTo({ top: target, behavior: "smooth" });
}

// The direction tracker: every scroll event of the history scroller updates
// the direction and restarts the watch.
function noteScrollMove(ev) {
  const t = ev && ev.target;
  if (!t || t.nodeType !== 1 || typeof t.querySelector !== "function") return;
  if (!t.querySelector("#history-list")) return;  // not the history scroller
  const S = t.scrollTop;
  if (_settleLastTop !== null && S !== _settleLastTop) _settleDir = S > _settleLastTop ? 1 : -1;
  _settleLastTop = S;
  _settleScroller = t;
  _settleStable = 0;
  watchSettle(++_settleWatchId);
}

function renderHistory(entries) {
  const nodes = [];
  const shown = entries.filter(entryMatches);
  // 1i: with grouping on, the rows are collected per source (video_id).
  // A group stands where its newest row stands, and every group gets a
  // header — including the solo ones (user, 2026-12-07: a solo row with no
  // header looked like it belonged to the neighbouring group).
  // 2026-12-07: the list is sorted strictly by date (server: created_at
  // DESC), so the same video's reports created on different days were
  // scattered — the group's header went out at the first occurrence and the
  // rest became loose untitled rows that looked like they belonged to the
  // neighbouring group ("videos placed in the wrong group", user).  The rows
  // of a group are now gathered into one contiguous block, placed where the
  // group's newest row stands; solo rows keep their chronological place.
  const groups = {};  // video_id -> the group's entries
  const emitted = {};  // video_id -> true once the group's block went out
  const order = [];  // the rows to draw, in display order: {group} heads and {entry} rows
  if (groupMode) {
    for (const entry of shown) {
      const key = groupKeyOf(entry);
      if (!key) continue;
      if (groups[key]) groups[key].push(entry);
      else groups[key] = [entry];
    }
    // Drop collapsed keys whose group is no longer in the history at all
    // (a deleted report), so the persisted Set never grows stale.  Checked
    // against the whole list, not the filtered view: a collapsed group keeps
    // its state across search/filter changes.
    const alive = new Set();
    for (const entry of entries) {
      const key = groupKeyOf(entry);
      if (key) alive.add(key);
    }
    let pruned = false;
    for (const k of Array.from(collapsedGroups)) {
      if (!alive.has(k)) { collapsedGroups.delete(k); pruned = true; }
    }
    if (pruned) persistCollapsed();
    for (const entry of shown) {
      const key = groupKeyOf(entry);
      if (!key) { order.push({ entry }); continue; }
      if (emitted[key]) continue;
      emitted[key] = true;
      order.push({ group: key });
      // A collapsed group keeps only its header (user, 2026-12-07):
      // clicking the header expands it again.
      if (!collapsedGroups.has(key)) {
        for (const member of groups[key]) order.push({ entry: member });
        // The last row of the group closes the bubble (user, 2026-12-07):
        // the builder rounds its bottom corners.
        if (groups[key].length) order[order.length - 1].groupLast = true;
      }
    }
  } else {
    for (const entry of shown) order.push({ entry });
  }
  for (const item of order) {
    if (item.group) {
      nodes.push(historyGroupHead(item.group, groups[item.group]));
      continue;
    }
    const entry = item.entry;
    const key = groupMode ? groupKeyOf(entry) : "";
    const li = document.createElement("li");
    li.setAttribute("data-key", entry.key);
    // Every row under a group header — the Chats group included — carries
    // the .grouped class (the group's inset, tint and the drop fillets on
    // its first row key off it; the 2026-12-07 left rail was removed
    // 2026-12-08).
    if (key) li.classList.add("grouped");
    // The group's last row closes the bubble with rounded bottom corners.
    if (item.groupLast) li.classList.add("group-last");
    if (editMode && selectedKeys.has(entry.key)) li.classList.add("selected");
    // The row of the stored report currently on screen keeps the "frozen
    // glass" highlight (user, 2026-12-08).
    if (activeStoredKey === entry.key) li.classList.add("active-stored");

    const button = document.createElement("button");
    button.type = "button";
    // Title line: the user's rename wins, then the stored title; the channel
    // stands in when there is none. The full text stays in button.title.
    // 1i: the group's header already carries the source's title, so the rows
    // under it drop their own (a row without a source keeps it — no header
    // would carry it).  Every group has a header now, solo ones included
    // (user, 2026-12-07).  The chats' group is a category label, not a
    // source title: its rows keep theirs (user, 2026-12-06).
    const underGroup = key !== "" && key !== "chat";
    if (underGroup) li.classList.add("in-group");  // 1i: the row's checkbox indents under the group's header (user, 2026-12-04)
    if (!underGroup) {
      const data = entry.data || {};
      const userTitle = data._user_title;
      let titleText = (userTitle || entry.title || entry.channel || "").trim();
      if (!titleText) titleText = "(untitled)";
      if (titleText.length > 60) titleText = titleText.slice(0, 60) + "…";
      const titleSpan = document.createElement("span");
      titleSpan.className = "title";
      titleSpan.textContent = titleText;
      button.appendChild(titleSpan);
    }

    // Badge line (user, 2026-12-08): source first, then section code,
    // language, model, size.  The grouped rows drop the source badge —
    // their group's header carries it (below).
    const badgeLine = document.createElement("span");
    badgeLine.className = "detail";
    const sourceKind = getSourceKindBadge(entry);
    if (sourceKind && !underGroup) {
      const sourceBadge = document.createElement("span");
      sourceBadge.className = "history-badge source-" + sourceKind.toLowerCase();
      sourceBadge.textContent = sourceKind;
      badgeLine.appendChild(sourceBadge);
    }
    const sections = entry.sections || [];
    if (sections.length > 0) {
      const sectionBadge = document.createElement("span");
      sectionBadge.className = "section-code";
      sectionBadge.title = sections.join(", ");  // full names on hover
      sectionBadge.textContent = sections.map((s) => SECTION_MAP[s] || s).join("").toUpperCase();
      badgeLine.appendChild(sectionBadge);
    }
    // The language chip shows the effective language (user, 2026-12-10):
    // the request's lang, or — when the run stored none — the code of the
    // output language every report keeps, so no report row is
    // language-less.
    const langCode = entryLangCode(entry);
    if (langCode) {
      const langName = languageName(langCode);
      const langBadge = document.createElement("span");
      langBadge.className = "lang-code";
      if (langName) langBadge.title = langName;
      langBadge.textContent = langCode.toUpperCase();
      badgeLine.appendChild(langBadge);
    }
    if (entry.model) {
      const modelBadge = document.createElement("span");
      modelBadge.className = "model-tag";
      modelBadge.textContent = entry.model.length > 40 ? entry.model.slice(0, 40) + "…" : entry.model;
      badgeLine.appendChild(modelBadge);
    }
    if (entry.size) {
      const sizeBadge = document.createElement("span");
      sizeBadge.className = "size-tag";
      sizeBadge.textContent = entry.size.toUpperCase();
      badgeLine.appendChild(sizeBadge);
    }
    if (badgeLine.firstChild) {
      button.appendChild(badgeLine);
    }

    // Date on its own line below the badges.
    const date = SkimView.historyDate(entry.created_at);
    if (date) {
      const dateLine = document.createElement("span");
      dateLine.className = "meta-date";
      dateLine.textContent = date;
      button.appendChild(dateLine);
    }
    button.title = SkimView.entryText(entry);  // accessibility

    button.addEventListener("click", () => {
      if (editMode) return;  // in edit mode the row toggles its checkbox
      openStored(entry.key);
    });

    // Edit mode: the row gains a select checkbox and a per-row rename —
    // one entry at a time, and neither shows outside edit mode.
    let renameRow = null;
    if (editMode) {
      li.classList.add("editing");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = selectedKeys.has(entry.key);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) selectedKeys.add(entry.key);
        else selectedKeys.delete(entry.key);
        // Re-render instead of patching the row: in grouped edit mode the
        // group's header checkbox must follow the selection too (user,
        // 2026-12-04).
        renderHistoryFromList();
        updateToolbarButtons();
      });
      checkbox.addEventListener("click", (e) => e.stopPropagation());
      button.addEventListener("click", (e) => {
        e.stopPropagation();
        checkbox.checked = !checkbox.checked;
        checkbox.dispatchEvent(new Event("change"));
      });
      li.appendChild(checkbox);
      renameRow = document.createElement("button");
      renameRow.type = "button";
      renameRow.className = "row-rename";
      renameRow.appendChild(renamePencil());
      renameRow.title = "Rename (clear the name to delete)";
      renameRow.addEventListener("click", (e) => {
        e.stopPropagation();
        renameEntry(entry);
      });
    }
    li.appendChild(button);
    if (renameRow) li.appendChild(renameRow);

    nodes.push(li);
  }
  historyList.replaceChildren(...nodes);
  historyStatus.textContent = shown.length
    ? ""
    : (entries.length ? "No match." : "Nothing stored yet.");
  // Show "Edit" when there are reports, and "Group" when there is anything
  // to group by source (1i).
  if (historyEditBtn) {
    historyEditBtn.hidden = entries.length === 0;
  }
  if (historyGroupBtn) {
    historyGroupBtn.hidden = !entries.some((e) => groupKeyOf(e) !== "");
    // Sync the button from the (possibly restored) state on every render,
    // so a reloaded page shows the on state it persisted.
    historyGroupBtn.setAttribute("aria-pressed", String(groupMode));
    historyGroupBtn.title = groupMode ? "Ungroup the entries" : "Group the entries by their source";
  }
}

function toggleEdit() {
  // 1i: edit mode composes with grouping (user, 2026-12-04) — in grouped
  // edit mode the group's header carries a checkbox that selects the whole
  // group.
  editMode = !editMode;
  if (editMode) {
    selectedKeys = new Set();
    historyToolbar.hidden = false;
  } else {
    historyToolbar.hidden = true;
  }
  // Icon-only button (user, 2026-12-04): the on state shows in the accent
  // color (aria-pressed), the caption moves to the title.
  historyEditBtn.setAttribute("aria-pressed", String(editMode));
  historyEditBtn.title = editMode ? "Done editing" : "Select rows (edit mode)";
  updateToolbarButtons();
  renderHistoryFromList();
}

// 1i: group by source — a display mode that composes with edit mode
// (user, 2026-12-04).  Persisted in localStorage (like the theme).
function toggleGroup() {
  groupMode = !groupMode;
  localStorage.setItem(GROUP_MODE_KEY, groupMode ? "1" : "0");
  // Icon-only button (user, 2026-12-04): the on state shows in the accent
  // color (aria-pressed), the caption moves to the title.
  if (historyGroupBtn) {
    historyGroupBtn.setAttribute("aria-pressed", String(groupMode));
    historyGroupBtn.title = groupMode ? "Ungroup the entries" : "Group the entries by their source";
  }
  renderHistoryFromList();
}

function renderHistoryFromList() {
  // Re-render from cached entries (no extra API call).
  renderHistoryFromEntries(_cachedEntries);
}

// Mark the row of the stored report currently on screen (user, 2026-12-08):
// a frozen-glass highlight that lasts until a different item is opened or the
// user starts a new run / new chat / rerun.  Patching the class in place is
// enough — the highlight is a row-level style, not content.
function markActiveStoredRow() {
  const rows = document.querySelectorAll("#history-list li[data-key]");
  rows.forEach((row) => {
    row.classList.toggle("active-stored", row.getAttribute("data-key") === activeStoredKey);
  });
  // The group's head lights up too (user, 2026-12-10): the head carries
  // the GROUP key, so the open report's group is looked up in the cache —
  // only in group mode, where heads exist.
  let activeGroup = "";
  if (groupMode && activeStoredKey) {
    for (const e of _cachedEntries) {
      if (e.key === activeStoredKey) { activeGroup = groupKeyOf(e); break; }
    }
  }
  const heads = document.querySelectorAll("#history-list li.group-head");
  heads.forEach((head) => {
    head.classList.toggle("group-active", head.dataset.key === activeGroup);
  });
}

function renderHistoryFromEntries(entries) {
  // Re-render history using cached entries, respecting current editMode state.
  renderHistory(entries);
}

function updateToolbarButtons() {
  const hasSelected = selectedKeys.size > 0;
  if (deleteBtn) deleteBtn.disabled = !hasSelected;
}

// POST {path} with a JSON {body}; on success refresh the list, otherwise
// alert (the server's error when it has one).
function historyAction(path, body, failMessage) {
  fetch(path, {
    method: "POST",
    headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  })
    .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
    .then(({ status, data }) => {
      if (status === 200) loadHistory();  // refresh to show the change
      else alert(data.error || failMessage);
    })
    .catch(() => {
      alert(failMessage);
    });
}

// Rename ONE stored entry (the per-row pencil, edit mode only).  The prompt
// starts with the name the row shows: the user changes it, or clears it to
// delete the entry.  Cancelled or unchanged → nothing happens.
function renameEntry(entry) {
  const data = entry.data || {};
  const current = (data._user_title || entry.title || entry.channel || "").trim() || "(untitled)";
  const next = prompt("Rename (clear the name to delete):", current);
  if (next === null) return;  // cancelled
  const name = next.trim();
  if (name === current) return;  // unchanged
  if (name === "") {
    if (!confirm("Delete " + current + "? This cannot be undone.")) return;
    historyAction("/api/history/delete", { keys: [entry.key] }, "Could not delete.");
    return;
  }
  historyAction("/api/history/rename", { keys: [entry.key], title: name }, "Could not rename.");
}

function deleteSelected() {
  if (selectedKeys.size === 0) return;
  if (!confirm("Delete " + selectedKeys.size + " stored report(s)? This cannot be undone.")) return;
  historyAction("/api/history/delete", { keys: [...selectedKeys] }, "Could not delete.");
}

// Task 15a: event handlers for edit mode buttons.
// entries cache for edit mode re-renders (avoids extra API calls).
let _cachedEntries = [];

if (historyEditBtn) {
  historyEditBtn.addEventListener("click", toggleEdit);
}
if (historyGroupBtn) {
  historyGroupBtn.addEventListener("click", toggleGroup);
}
if (selectAllBtn) {
  selectAllBtn.addEventListener("click", () => {
    // Only the visible (filtered) entries — a filter must not select rows
    // the user cannot see.
    selectedKeys = new Set(visibleEntries().map((e) => e.key));
    updateToolbarButtons();
    renderHistoryFromEntries(_cachedEntries);
  });
}
if (selectNoneBtn) {
  selectNoneBtn.addEventListener("click", () => {
    // Clearing the selection is not destructive: no confirmation.
    selectedKeys = new Set();
    updateToolbarButtons();
    renderHistoryFromEntries(_cachedEntries);
  });
}
if (deleteBtn) {
  deleteBtn.addEventListener("click", deleteSelected);
}

function loadHistory() {
  historyStatus.textContent = "";
  fetch("/api/history")
    .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })))
    .then(({ ok, data }) => {
      if (!ok) {
        historyStatus.textContent = "Could not load the history.";
        return;
      }
      _cachedEntries = data.entries || [];
      refreshModelOptions(_cachedEntries);
      refreshLangOptions(_cachedEntries);
      renderHistory(_cachedEntries);
    })
    .catch(() => {
      // A fetch rejection (network failure) or a JSON parse failure: the list
      // could not be rendered, so say so instead of failing silently.
      historyStatus.textContent = "Could not load the history.";
    });
}

// Rebuild the #filter-model options from the distinct models in the list
// (the first option, "Model", is the one in the HTML).
function refreshModelOptions(entries) {
  if (!filterModel) return;
  for (const opt of modelOptions) {
    if (opt.parentNode) opt.parentNode.removeChild(opt);
  }
  modelOptions = [];
  const models = [];
  for (const entry of entries) {
    const m = entry.model || "";
    if (m && models.indexOf(m) === -1) models.push(m);
  }
  models.sort();
  for (const m of models) {
    const opt = document.createElement("option");
    opt.value = m;
    opt.textContent = m;
    filterModel.appendChild(opt);
    modelOptions.push(opt);
  }
  if (modelFilter && models.indexOf(modelFilter) === -1) {
    modelFilter = "";
    filterModel.value = "";
  }
}

// Rebuild the #filter-lang options from the distinct languages in the list
// (the first option, "Language", is the one in the HTML).  The languages are
// the EFFECTIVE ones (user, 2026-12-10): the request's lang, or the code of
// the output language every report keeps — no report row is language-less.
// The label is the language's full name when /api/settings has populated #lang
// (user, 2026-12-07), else the uppercase code — the same fallback the rows'
// lang chips use, so the filter never shows a bare code when the name is known.
function refreshLangOptions(entries) {
  if (!filterLang) return;
  for (const opt of langOptions) {
    if (opt.parentNode) opt.parentNode.removeChild(opt);
  }
  langOptions = [];
  const langs = [];
  for (const entry of entries) {
    const l = entryLangCode(entry);
    if (l && langs.indexOf(l) === -1) langs.push(l);
  }
  langs.sort();
  for (const l of langs) {
    const opt = document.createElement("option");
    opt.value = l;
    opt.textContent = languageName(l) || l.toUpperCase();
    filterLang.appendChild(opt);
    langOptions.push(opt);
  }
  if (langFilter && langs.indexOf(langFilter) === -1) {
    langFilter = "";
    filterLang.value = "";
  }
}

loadHistory();

// Live search: filter the list by title, channel, model, tags and date
// (SkimView.entryText).  Ctrl/Cmd+F focuses the box (below).
if (historySearch) {
  historySearch.addEventListener("input", () => {
    searchFilter = historySearch.value.trim();
    renderHistoryFromEntries(_cachedEntries);
  });
}

// Source, model and language filters (the selects were dead in the HTML — task 1a).
if (filterSource) {
  filterSource.addEventListener("change", () => {
    sourceFilter = filterSource.value;
    renderHistoryFromEntries(_cachedEntries);
  });
}
if (filterModel) {
  filterModel.addEventListener("change", () => {
    modelFilter = filterModel.value;
    renderHistoryFromEntries(_cachedEntries);
  });
}
if (filterLang) {
  filterLang.addEventListener("change", () => {
    langFilter = filterLang.value;
    renderHistoryFromEntries(_cachedEntries);
  });
}
if (clearFiltersBtn) {
  clearFiltersBtn.addEventListener("click", () => {
    sourceFilter = "";
    modelFilter = "";
    langFilter = "";
    searchFilter = "";
    if (filterSource) filterSource.value = "";
    if (filterModel) filterModel.value = "";
    if (filterLang) filterLang.value = "";
    if (historySearch) historySearch.value = "";
    renderHistoryFromEntries(_cachedEntries);
  });
}

// Open a stored report: the two events a history hit sends, drawn with
// SkimView; the run (if any) is forgotten, so Stop is disabled.
// Also populates the form so the user can modify and re-run.
function openStored(key) {
  if (source) source.close();
  source = null;
  jobId = null;
  state = SkimView.initial();
  // The report is a recall view: the history takes its snapshot before the
  // report's own entries land (user, 2026-12-12).
  beginReportInputs();
  pillError = false;  // opening a stored report is not a failed run
  pillErrorMessage = "";
  // The row of this stored report keeps the "frozen glass" highlight while
  // its report is on screen (user, 2026-12-08); a new run / new chat /
  // rerun clears it.
  activeStoredKey = key;
  markActiveStoredRow();
  // A stored chat (key "chat:<hash>") is a free-form conversation, not a
  // report: follow-up questions go through the free-form chat path (sending
  // the conversation history), not through report_key.  A stored report keeps
  // its key for report-based chat (user, 2026-12-06).
  viewingStoredChat = key.startsWith("chat:");
  chatReportKey = viewingStoredChat ? null : key;
  // A stored chat keeps its own history session: follow-ups save back
  // into the same entry (2026-12-12).  A stored report chats through its
  // report_key, so no session key applies.
  chatSessionId = viewingStoredChat ? key : null;
  chatVideoId = null;  // clear any stale video_id from a previous report
  // The standalone chat (the "New Chat" view) belongs to the main column:
  // a stored report opens on its own, so send the chat UI back to the
  // report's chat tab and hide it — it must not linger under the summary
  // (user, 2026-12-03).  A stored chat re-shows it via setReportTab("chat").
  if (chatSection) {
    const chatPanel = document.getElementById("chat-panel");
    if (chatPanel && chatSection.parentNode !== chatPanel) chatPanel.appendChild(chatSection);
    chatSection.hidden = true;
  }
  // A stored report always opens on the summary tab — whatever tab the
  // previous report (or run) left the page on.
  setReportTab("summary");
  setPhase("report");
  // A stored chat has no report chrome: setPhase("report") just showed the
  // tab bar; the conversation is the whole report (user, 2026-12-06).
  if (reportTabBar) reportTabBar.hidden = viewingStoredChat;
  draw();
  // The report is in transit: keep the idle hint away from the place where
  // the report's title is about to land (it flashed for a moment on every
  // click — user, 2026-12-04).
  reportHint.hidden = true;
  historyStatus.textContent = "";
  fetch("/api/history/" + key)
    .then((r) => r.json().then((data) => ({ status: r.status, data: data })))
    .then(({ status, data }) => {
      if (status === 404) {
        historyStatus.textContent = "That report is no longer stored.";
        reportHint.hidden = false;  // nothing will land: back to the idle hint
        return;
      }
      if (status >= 200 && status < 300) {
        for (const event of data.events || []) state = SkimView.reduce(state, event);
        // Load embedded conversation history (task 11). A stored report sends
        // the report in the done event; a stored chat (task 1d) sends it at the
        // top level as ``data.report`` with a ``conversation`` of {role, text}.
        const report = (data.events && data.events[1] && data.events[1].report) || data.report || null;
        // Prepend source text for up-arrow navigation (a chat has no source).
        const src = (function() {
          if (!report || report.type === "chat") return null;
          const url = report.url || "";
          const title = (report.title || "").trim();
          if (url) return "[Source] " + (title ? title + " (" + url + ")" : url);
          return title ? "[Source] " + title : null;
        })();
        if (src !== null) {
          inputHistory.unshift(src);
        }
        // Prepend original report questions to inputHistory (for up-arrow navigation).
        (function() {
          const questions = (report && report.questions) || [];
          for (let i = questions.length - 1; i >= 0; --i) {
            const q = questions[i];
            if (typeof q === "string" && q.trim()) {
              inputHistory.unshift(q.trim());
            } else if (q && typeof q === "object" && q.question && String(q.question).trim()) {
              inputHistory.unshift(String(q.question).trim());
            }
          }
        })();
        const pairs = (report && report.conversation_history) || [];
        for (const pair of pairs) {
          const userText = (pair.question && String(pair.question).trim()) || "Question?";
          state.chatMessages.push({ role: "user", text: userText });
          state.chatMessages.push({ role: "assistant", text: pair.answer || "" });
          inputHistory.push(userText);
        }
        // A stored free chat: its messages are {role, text} (task 1d).
        const chatConversation = (report && report.type === "chat" && report.conversation) || [];
        for (const msg of chatConversation) {
          if (!msg || typeof msg.text !== "string") continue;
          state.chatMessages.push({ role: msg.role === "assistant" ? "assistant" : "user", text: msg.text });
          if (msg.role === "user" && msg.text.trim()) inputHistory.push(msg.text.trim());
        }
        inputHistoryIndex = -1;
        chatHasQuestions = pairs.length > 0;
        if (chatRestart) chatRestart.disabled = !chatHasQuestions;
        // A stored chat opens on the chat tab: the conversation is its content
        // (the report area has nothing else to show).
        if (report && report.type === "chat") setReportTab("chat");
        draw();
        // A stored report is already read: no unread dots (user, 2026-12-03).
        // The draw above set the fresh section versions; mark every tab
        // viewed and redraw so the markers clear.
        for (const name of ["summary", "chapters", "analysis", "chat"]) {
          lastViewedVersions[name] = sectionVersions[name];
        }
        dotsLive = false;  // a stored report dots nothing (step 6/8b)
        draw();
        // A stored chat opens on its conversation: land on the latest
        // message (user, 2026-12-10) — the setReportTab above ran before
        // the bubbles were drawn.
        scrollChatToBottom();
        // Populate the form with the stored options.
        populateForm(data.events[0]);
      }
    })
    .catch(() => {
      historyStatus.textContent = "Could not load the history.";
      reportHint.hidden = false;  // nothing will land: back to the idle hint
    });
}

// Populate the form from a history event.
function populateForm(event) {
  if (!event) return;
  // URL
  urlInput.value = event.url || "";
  // Sections (uncheck all, then check the stored ones)
  const stored = event.sections || [];
  for (const c of Array.from(sectionsBox.querySelectorAll('input[name="section"]'))) {
    c.checked = stored.includes(c.value);
  }
  // Language (null → empty string = "default" option)
  if ("lang" in event) {
    langSelect.value = event.lang || "";
  }
  // Size (null → default)
  if ("size" in event) {
    sizeSelect.value = event.size || sizeSelect.options[1]?.value || "";
    syncSizeRuler();
  }
  // Questions (newline-separated)
  const questions = event.questions || [];
  questionsInput.value = questions.join("\n");
  // Think (if present)
  const thinkCheck = document.querySelector("#think");
  if (thinkCheck && typeof event.think === "boolean") {
    thinkCheck.checked = event.think;
  }
}

// ── collapsible side column (left sidebar) ────────────────────────────────────

// Header sidebar toggle: slides the sidebar out on desktop, shows/hides
// the overlay on mobile (see toggleSidebar).
if (sidebarToggle) {
  sidebarToggle.addEventListener("click", () => {
    toggleSidebar();
  });
}

// ── the storage, in the settings panel (37) ──────────────────────────────────

const storageCache = document.querySelector("#storage-cache");
const storageHistory = document.querySelector("#storage-history");
const storageStatus = document.querySelector("#storage-status");
const storageConfirm = document.querySelector("#storage-confirm");
const storageConfirmText = document.querySelector("#storage-confirm-text");
const clearCacheButton = document.querySelector("#clear-cache");
const clearHistoryButton = document.querySelector("#clear-history");

let storageCounts = { videos: 0, transcripts: 0, reports: 0 };  // the last /api/storage reply
let pendingClear = null;   // "cache" or "history", while the confirmation is shown

function plural(n, word) {
  return n === 1 ? "1 " + word : n + " " + word + "s";
}

function renderStorage() {
  const { videos, transcripts, reports } = storageCounts;
  storageCache.textContent = videos === 0 && transcripts === 0
    ? "empty"
    : plural(videos, "video") + " · " + plural(transcripts, "transcript");
  storageHistory.textContent = reports === 0 ? "empty" : plural(reports, "report");
  clearCacheButton.disabled = videos === 0 && transcripts === 0;
  clearHistoryButton.disabled = reports === 0;
}

function readStorage(data) {
  storageCounts = {
    videos: (data.cache && data.cache.videos) || 0,
    transcripts: (data.cache && data.cache.transcripts) || 0,
    reports: (data.history && data.history.reports) || 0,
  };
}

function loadStorage() {
  fetch("/api/storage", { headers: { "X-Skim-Token": token } })
    .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })))
    .then(({ ok, data }) => {
      if (!ok) {
        storageStatus.textContent = "Could not read the storage.";
        return;
      }
      readStorage(data);
      renderStorage();
    })
    .catch(() => {
      storageStatus.textContent = "Could not read the storage.";
    });
}

// Show the confirmation; nothing is sent until the user confirms.
function askClear(what) {
  pendingClear = what;
  if (what === "cache") {
    const { videos, transcripts } = storageCounts;
    storageConfirmText.textContent = "Clear the YouTube cache (" + plural(videos, "video") + ", " +
      plural(transcripts, "transcript") + ")? Videos are fetched again when asked.";
  } else {
    storageConfirmText.textContent = storageCounts.reports === 1
      ? "Delete the stored report? This cannot be undone."
      : "Delete all " + plural(storageCounts.reports, "stored report") + "? This cannot be undone.";
  }
  storageConfirm.hidden = false;
}

function confirmClear() {
  const what = pendingClear;
  pendingClear = null;
  storageConfirm.hidden = true;
  if (!what) return;
  fetch("/api/storage/clear", {
    method: "POST",
    headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
    body: JSON.stringify({ what: what }),
  })
    .then((r) => r.json().then((data) => ({ ok: r.ok, status: r.status, data: data })))
    .then(({ ok, status, data }) => {
      if (status === 409) {
        storageStatus.textContent = "A summary is running: try again when it ends.";
        return;
      }
      if (!ok) {
        storageStatus.textContent = "Could not clear.";
        return;
      }
      readStorage(data);
      renderStorage();
      storageStatus.textContent = "Cleared.";
      if (what === "history") loadHistory();  // the list is empty now: ask again
    })
    .catch(() => {
      storageStatus.textContent = "Could not clear.";
    });
}

clearCacheButton.addEventListener("click", () => askClear("cache"));
clearHistoryButton.addEventListener("click", () => askClear("history"));
document.querySelector("#storage-confirm-no").addEventListener("click", () => {
  pendingClear = null;
  storageConfirm.hidden = true;
});
document.querySelector("#storage-confirm-yes").addEventListener("click", confirmClear);

// ── the running servers, in the settings panel (38b) ─────────────────────────

const serversList = document.querySelector("#servers-list");
const serversRefresh = document.querySelector("#servers-refresh");
const serversStatus = document.querySelector("#servers-status");

// One <li> per running server, in the reply's order: a button per loaded
// model, reading "<label> · <model>"; a server with nothing loaded reads
// "<label>: no model loaded".  The status names the case with no pick.
function renderServers(servers) {
  const nodes = [];
  for (const server of servers) {
    const li = document.createElement("li");
    if (server.loaded.length) {
      for (const name of server.loaded) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = server.label + " · " + name;
        button.addEventListener("click", () => pickServer(server.provider, name, server.base_url));
        li.appendChild(button);
      }
    } else {
      li.textContent = server.label + ": no model loaded";
    }
    nodes.push(li);
  }
  serversList.replaceChildren(...nodes);
  const anyLoaded = servers.some((s) => s.loaded.length);
  serversStatus.textContent = anyLoaded
    ? ""
    : servers.length
      ? "No server has a model loaded."
      : "No server is running.";
}

function loadServers() {
  serversStatus.textContent = "";
  fetch("/api/servers")
    .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })))
    .then(({ ok, data }) => {
      if (!ok) {
        serversStatus.textContent = "Could not look for servers.";
        return;
      }
      renderServers(data.servers || []);
    })
    .catch(() => {
      serversStatus.textContent = "Could not look for servers.";
    });
}

// One click uses one: the provider becomes the server's (the fields of the
// provider left are kept, as in 38a), the address empty (these are the
// default addresses), the model that model; then the settings are saved at
// once (the same PUT as Save, the remembered servers included).
// 41: when picking fm serve from the list, its address is not the custom
// provider's default — keep it instead of clearing it.
// Now receives server's base_url as third arg.
function pickServer(provider, model, serverBaseUrl) {
  if (providerSelect.value !== provider) {
    providerSelect.value = provider;
    onProviderChange();  // keeps the fields of the provider left (38a)
  }
  // 41: if the server's address is not the provider's default, use it.
  const entry = providers.find((p) => p.name === provider);
  const providerDefault = entry ? entry.base_url : null;
  if (serverBaseUrl && serverBaseUrl !== providerDefault) {
    apiBaseInput.value = serverBaseUrl;
  } else {
    apiBaseInput.value = "";
  }
  if (Array.from(modelSelect.options).every((o) => o.value !== model)) {
    const option = document.createElement("option");
    option.value = model;
    option.textContent = model;
    modelSelect.appendChild(option);
  }
  modelSelect.value = model;
  saveSettings();
}

serversRefresh.addEventListener("click", loadServers);

// ── the settings panel (37, 39 the close) ────────────────────────────────────

const panel = document.querySelector("#settings-panel");
const backdrop = document.querySelector("#settings-backdrop");

// Task 14: module flag — auto-open fires once per load, never re-triggers after close.
let _panelShownThisLoad = false;

function openPanel() {
  panel.hidden = false;
  backdrop.hidden = false;
  _panelShownThisLoad = true;
  loadStorage();
  loadServers();
  // Focus the first form field (provider select) instead of Close button.
  const p = document.querySelector("#provider");
  if (p) p.focus();
}

function closePanel() {
  panel.hidden = true;
  backdrop.hidden = true;
  pendingClear = null;
  storageConfirm.hidden = true;
  document.querySelector("#settings-open").focus();
}

document.querySelector("#settings-open").addEventListener("click", openPanel);
document.querySelector("#settings-close").addEventListener("click", closePanel);
document.querySelector("#settings-backdrop").addEventListener("click", closePanel);

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !panel.hidden) closePanel();
});

// ── the theme (settings panel; the "Theme" section was an empty shell —
//    only the title showed, user, 2026-12-03) ────────────────────────────────
// light / dark / system (follow the OS).  Persisted in localStorage — the
// app's first use of it.  The choice is the data-theme attribute on <html>
// (style.css selects :root[data-theme="…"]); "system" removes it so the
// prefers-color-scheme media applies.  The deferred script applies the
// attribute after first paint, so a reload may flash the system theme for a
// moment — acceptable for a local, fast page.
const THEME_KEY = "skim-theme";
const THEME_NAMES = { light: "Light", dark: "Dark", system: "Follows the system" };
const themePreview = document.querySelector("#theme-preview");
const themeLabel = document.querySelector("#theme-label");

function currentTheme() {
  const saved = localStorage.getItem(THEME_KEY);
  return saved === "light" || saved === "dark" ? saved : "system";
}

function applyTheme(name) {
  if (name === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", name);
  localStorage.setItem(THEME_KEY, name);
  renderThemeControls();
}

function renderThemeControls() {
  const current = currentTheme();
  if (themeLabel) themeLabel.textContent = THEME_NAMES[current];
  if (!themePreview) return;
  themePreview.replaceChildren();
  for (const name of ["light", "dark", "system"]) {
    const sw = document.createElement("button");
    sw.type = "button";
    sw.className = "theme-swatch theme-" + name;
    sw.title = THEME_NAMES[name];
    sw.setAttribute("aria-label", THEME_NAMES[name]);
    if (name === current) sw.classList.add("selected");
    sw.addEventListener("click", () => applyTheme(name));
    themePreview.appendChild(sw);
  }
}

// On load: apply the saved choice to <html> (a first load stays on the
// system theme and does not write to localStorage — only a click does).
const _initialTheme = currentTheme();
if (_initialTheme !== "system") document.documentElement.setAttribute("data-theme", _initialTheme);
if (themePreview) renderThemeControls();

// Task 7: Keyboard shortcuts.
document.addEventListener("keydown", (e) => {
  // Ctrl+N (or Cmd+N on Mac): New Report.
  if ((e.ctrlKey || e.metaKey) && e.key === "n") {
    e.preventDefault();
    if (newRunBtn) newRunBtn.click();
    return;
  }
  // Ctrl+F (or Cmd+F): focus the history search (always visible).
  if ((e.ctrlKey || e.metaKey) && e.key === "f") {
    e.preventDefault();
    if (historySearch) historySearch.focus();
    return;
  }
});

// ── the settings ─────────────────────────────────────────────────────────────

function fillRunForm(data) {
  // one checkbox per section (except "questions", which asks with text),
  // in the order the server names them; checked when the saved settings ask
  // for it.  The fieldset keeps its legend.
  for (const c of Array.from(sectionsBox.children)) {
    if (c.localName === "label") sectionsBox.removeChild(c);
  }
  for (const section of data.choices.sections) {
    if (section.name === "questions") continue;
    const box = document.createElement("input");
    box.type = "checkbox";
    box.name = "section";
    box.value = section.name;
    box.checked = (data.saved.sections || []).includes(section.name);
    const label = document.createElement("label");
    label.appendChild(box);
    label.appendChild(document.createTextNode(section.name));
    sectionsBox.appendChild(label);
  }
  setOptions(
    langSelect,
    // "Default" capitalised (user, 2026-12-12): the first option reads like
    // a setting's value, not a sentence's.
    [{ value: "", label: "Default" }].concat(
      data.choices.languages.map((l) => ({ value: l.code, label: l.name }))),
    // A saved "pt-pt" (the old duplicate option for European Portuguese)
    // selects "pt" — the same language, one option (user, 2026-12-12).
    data.saved.lang === "pt-pt" ? "pt" : (data.saved.lang || ""));
  setOptions(
    sizeSelect,
    data.choices.sizes.map((s) => ({ value: s, label: s.toUpperCase() })),
    data.saved.size || "");
  sizeCodes = data.choices.sizes.slice();
  buildSizeRuler();
}

// 38a: take the page's memory of the servers from a reply's saved settings
// (on load, and again after a save: the reply wins over what the page kept).
function rememberServers(data) {
  serverMemory = {};
  for (const [name, entry] of Object.entries(data.saved.servers || {})) serverMemory[name] = entry;
  formProvider = data.saved.provider || "";
}

// 41: show a note when the form's provider needs an API key that is not set.
let _lastSettingsData = null;

function updateKeyNote() {
  const keyNote = document.getElementById("key-note");
  if (!keyNote) return;
  const chosen = providerSelect.value;
  // The provider the form is about: the value of #provider, or, when empty,
  // the effective provider (unless automatic).
  const effective = _lastSettingsData && _lastSettingsData.effective;
  const provider = chosen ||
    (effective && !effective.automatic ? effective.provider : "");
  const prov = providers.find((p) => p.name === provider);
  const needs = prov && prov.needs_key;
  const keyState = _lastSettingsData ? (_lastSettingsData.api_key || "not set") : "not set";
  if (needs && keyState === "not set") {
    keyNote.textContent = provider + " needs an API key: start skim-this-serve with LLM_API_KEY set.";
    keyNote.hidden = false;
  } else {
    keyNote.hidden = true;
  }
}

function loadSettings() {
  fetch("/api/settings")
    .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })))
    .then(({ ok, data }) => {
      if (!ok) {
        status.textContent = "Could not load the settings.";
        setServerChip(null);
        return;
      }
      setServerChip(data.effective);
      saved = data.saved;
      rememberServers(data);
      providers = data.providers || [];
      setOptions(
        providerSelect,
        [{ value: "", label: data.effective && data.effective.automatic ? "automatic" : "default" }].concat(
          data.providers.map((p) => ({ value: p.name, label: p.name }))),
        saved.provider || "");
      apiBaseInput.value = saved.api_base || "";
      apiBaseInput.placeholder =
        data.effective && data.effective.api_base ? data.effective.api_base : "default";
      maxTokensInput.value = saved.max_tokens || "";
      maxTokensInput.placeholder =
        data.effective && data.effective.max_tokens != null
          ? String(data.effective.max_tokens)
          : "auto";
      thinkCheck.checked = Boolean(saved.think);
      setOptions(modelSelect, modelEntries(saved.model || ""), saved.model || "");
      status.textContent = data.problem || "";
      fillRunForm(data);
      // The language filter's options show full names, which need the
      // code→name mapping #lang just gained (user, 2026-12-07): rebuild
      // them now that languageName() can resolve the codes.
      refreshLangOptions(_cachedEntries);
      // The chips derived from the output language need the same mapping
      // (user, 2026-12-10): rows rendered before #lang was populated show
      // no chip — rebuild the list now that entryLangCode() resolves them.
      if (_cachedEntries.length) renderHistoryFromEntries(_cachedEntries);
      listModels();
      _lastSettingsData = data;
      updateKeyNote();

      // Task 14: auto-open once per load when effective.automatic is true.
      if (!_panelShownThisLoad && data.effective && data.effective.automatic === true) {
        openPanel();
      }
    })
    .catch(() => {
      status.textContent = "Could not load the settings.";
      setServerChip(null);
    });
}

function listModels() {
  const params = new URLSearchParams();
  if (providerSelect.value) params.set("provider", providerSelect.value);
  if (apiBaseInput.value.trim()) params.set("api_base", apiBaseInput.value.trim());
  refreshButton.disabled = true;
  fetch("/api/models?" + params.toString())
    .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })))
    .then(({ ok, data }) => {
      if (!ok) {
        status.textContent = data.error === "invalid setting"
          ? "Invalid " + data.field + "."
          : "Could not list the models.";
        return;
      }
      listedModels = data.models;
      // 38a: keep the model the field shows — never the saved one, which may
      // belong to another provider
      const preferred = modelSelect.value || "";
      setOptions(modelSelect, modelEntries(preferred), preferred);
      status.textContent = data.can_list_models
        ? ""
        : "This provider cannot list its models.";
    })
    .catch(() => {
      status.textContent = "Could not list the models.";
    })
    .finally(() => {
      refreshButton.disabled = false;
    });
}

// 6: does the server the form points at answer?  The current field values
// (provider and address, before saving) go as query overrides, exactly as
// "List models" sends them.  The answer is one line in the status: the model
// count and what the server has loaded.  A model is never loaded, only
// listed — a summary run is the first thing that loads one.
function testConnection() {
  const params = new URLSearchParams();
  if (providerSelect.value) params.set("provider", providerSelect.value);
  if (apiBaseInput.value.trim()) params.set("api_base", apiBaseInput.value.trim());
  testButton.disabled = true;
  status.textContent = "Testing…";
  fetch("/api/connection-test?" + params.toString())
    .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })))
    .then(({ ok, data }) => {
      if (!ok) {
        status.textContent = data.error === "invalid setting"
          ? "Invalid " + data.field + "."
          : "Could not test the connection.";
        return;
      }
      if (data.message) {
        status.textContent = data.message;
        return;
      }
      let line = "Connected: " + data.models.length + " models";
      if (data.loaded && data.loaded.length) line += "; loaded: " + data.loaded.join(", ");
      status.textContent = line;
    })
    .catch(() => {
      status.textContent = "Could not test the connection.";
    })
    .finally(() => {
      testButton.disabled = false;
    });
}

// 38a: choosing a provider keeps the address and model of the provider left
// (what the form showed, remembered until the page is reloaded) and shows the
// chosen provider's remembered address and model (automatic when there is
// none; never a model of another server); the address's placeholder becomes
// that provider's default address.  Choosing the empty option (automatic or
// default) empties the address and the model.  Then the models are listed for
// that provider and that address.
function onProviderChange() {
  const chosen = providerSelect.value;
  if (formProvider && formProvider !== chosen) {
    serverMemory[formProvider] = {
      api_base: apiBaseInput.value.trim() || null,
      model: modelSelect.value || null,
    };
  }
  formProvider = chosen;
  const remembered = serverMemory[chosen] || {};
  apiBaseInput.value = remembered.api_base || "";
  const entry = providers.find((p) => p.name === chosen);
  apiBaseInput.placeholder = chosen && entry && entry.base_url ? entry.base_url : "default";
  const rememberedModel = remembered.model || "";
  setOptions(modelSelect, modelEntries(rememberedModel), rememberedModel);
  listModels();
  updateKeyNote();
}

function saveSettings() {
  const provider = providerSelect.value || null;
  const apiBase = apiBaseInput.value.trim() || null;
  const model = modelSelect.value || null;
  // 38a: the remembered servers; the current provider goes with what the form shows
  const servers = {};
  for (const [name, entry] of Object.entries(serverMemory)) servers[name] = entry;
  if (provider) servers[provider] = { api_base: apiBase, model: model };
  const body = {
    provider: provider,
    api_base: apiBase,
    model: model,
    think: thinkCheck.checked,
    max_tokens: maxTokensInput.value ? Number(maxTokensInput.value) : null,
    // the fields the form has no controls for travel on, untouched:
    lang: saved ? saved.lang : null,
    size: saved ? saved.size : null,
    sections: saved ? saved.sections : null,
    servers: servers,
  };
  saveButton.disabled = true;
  fetch("/api/settings", {
    method: "PUT",
    headers: { "X-Skim-Token": token, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  })
    .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })))
    .then(({ ok, data }) => {
      if (!ok) {
        status.textContent = data.error === "invalid setting"
          ? "Invalid " + data.field + "."
          : "Could not save.";
        return;
      }
      setServerChip(data.effective);
      saved = data.saved;
      rememberServers(data);
      apiBaseInput.placeholder =
        data.effective && data.effective.api_base ? data.effective.api_base : "default";
      maxTokensInput.placeholder =
        data.effective && data.effective.max_tokens != null
          ? String(data.effective.max_tokens)
          : "auto";
      const preferred = modelSelect.value || "";
      setOptions(modelSelect, modelEntries(preferred), preferred);
      status.textContent = "Saved.";
      _lastSettingsData = data;
      updateKeyNote();
    })
    .catch(() => {
      status.textContent = "Could not save.";
    })
    .finally(() => {
      saveButton.disabled = false;
    });
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  saveSettings();
});
refreshButton.addEventListener("click", listModels);
testButton.addEventListener("click", testConnection);
providerSelect.addEventListener("change", onProviderChange);

loadSettings();
