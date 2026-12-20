// MoniCard clip picker. Reads work/library.json (written by `uv run mcvid.py prepare`).
const MAX_LEN = 30, TESTED_LEN = 15, ZOOM_SPAN = 30, CARD_FPS = 20;
const GIF_RATIO = 2.6, MARGIN = 50 * 1024, MB = 1024 * 1024;
const COLORS = ["#4fc3f7", "#ba68c8", "#81c784", "#ff8a65", "#f06292", "#9575cd"];
const STORE = "uwu-monicard-picker";
const $ = (id) => document.getElementById(id);
const video = $("video"), canvas = $("card"), ctx = canvas.getContext("2d");
const state = JSON.parse(localStorage.getItem(STORE) || "null") || { mv: 0, per: {}, picks: [] };
state.freeMB ??= 8;
let MVS = [], SIZES = {}, mv, cur;

function save() { localStorage.setItem(STORE, JSON.stringify(state)); }
function fmtT(t) { const m = Math.floor(t / 60), s = t - m * 60; return `${m}:${s.toFixed(1).padStart(4, "0")}`; }
function round1(v) { return Math.round(v * 10) / 10; }
function known() { return Number.isFinite(video.duration) && video.duration > 0; }
function dur() { return known() ? video.duration : (mv?.duration || 300); }
function esc(s) { return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]); }
function shq(s) { return /^[\w@%+=:,./-]+$/.test(s) ? s : `'${s.replace(/'/g, `'\\''`)}'`; }
function bySlug(slug) { return MVS.find((v) => v.slug === slug); }

function loadSizes(slug) {
  if (SIZES[slug] !== undefined) return;
  SIZES[slug] = null;
  fetch(`../work/${slug}/sizes.json`).then((r) => r.json())
    .then((j) => { SIZES[slug] = j; refresh(); renderPicks(); })
    .catch(() => {});
}

// ---- videos
function buildTabs() {
  $("tabs").innerHTML = "";
  MVS.forEach((m, i) => {
    const b = document.createElement("button");
    b.textContent = m.title; b.setAttribute("role", "tab"); b.title = m.source;
    b.onclick = () => loadMV(i);
    $("tabs").appendChild(b);
  });
}

function loadMV(i) {
  state.mv = i; mv = MVS[i];
  cur = state.per[mv.slug] ||= { start: 0, len: 8, x: 0.5, fit: "cover", fmt: "mp4", q: 4 };
  [...$("tabs").children].forEach((b, j) => b.setAttribute("aria-selected", String(j === i)));
  loadSizes(mv.slug);
  video.src = `../work/${mv.slug}/proxy.mp4`;
  video.muted = true; updateMute();
  $("strip").innerHTML = ""; $("zstrip").innerHTML = "";
  for (let k = 0; k < mv.thumbs; k++) {
    const img = document.createElement("img");
    img.src = `../work/${mv.slug}/t_${String(k).padStart(3, "0")}.jpg`; img.alt = "";
    $("strip").appendChild(img);
    const zimg = img.cloneNode(); zimg.dataset.t = k * mv.thumb_step; $("zstrip").appendChild(zimg);
  }
  $("start").value = cur.start; $("len").value = cur.len; $("x").value = cur.x; $("fit").value = cur.fit; $("fmt").value = cur.fmt; $("q").value = cur.q; $("free").value = state.freeMB;
  video.addEventListener("loadedmetadata", () => { video.currentTime = cur.start; layout(); refresh(); }, { once: true });
  layout(); save(); refresh();
}

// ---- layout & overlays
function layout() {
  const d = dur();
  [...$("strip").children].forEach((img) => { img.style.width = `${mv.thumb_step / d * 100}%`; });
}
// The card's 3:4 window inside the source frame, as fractions of its width and height.
function cropRect() {
  const vw = video.videoWidth || mv?.width || 16, vh = video.videoHeight || mv?.height || 9;
  if (vw / vh >= 0.75) { const fw = (vh * 0.75) / vw; return { left: cur.x * (1 - fw), top: 0, w: fw, h: 1 }; }
  const fh = (vw / 0.75) / vh; return { left: 0, top: (1 - fh) / 2, w: 1, h: fh };
}
function refresh() {
  if (!mv) return;
  const r = cropRect(), box = $("cropbox").style;
  box.left = `${r.left * 100}%`; box.width = `${r.w * 100}%`; box.top = `${r.top * 100}%`; box.height = `${r.h * 100}%`;
  $("stage").classList.toggle("contain", cur.fit === "contain");
  if (known() && cur.start + +cur.len > dur()) cur.start = round1(Math.max(0, dur() - cur.len));
  $("lenOut").textContent = `${(+cur.len).toFixed(1)} s`;
  $("xOut").textContent = (+cur.x).toFixed(2);
  $("x").disabled = cur.fit === "contain" || r.w === 1;
  const d = dur();
  $("sel").style.left = `${cur.start / d * 100}%`; $("sel").style.width = `${cur.len / d * 100}%`;
  const z0 = zoomStart(), step = mv.thumb_step;
  [...$("zstrip").children].forEach((im) => {
    const t = +im.dataset.t;
    im.style.display = t + step < z0 || t > z0 + ZOOM_SPAN ? "none" : "";
    im.style.left = `${(t - z0) / ZOOM_SPAN * 100}%`; im.style.width = `${step / ZOOM_SPAN * 100}%`;
  });
  $("zsel").style.left = `${(cur.start - z0) / ZOOM_SPAN * 100}%`; $("zsel").style.width = `${cur.len / ZOOM_SPAN * 100}%`;
  $("cmd").textContent = makeCommand(cur, mv);
  const est = estimateBytes({ ...cur, slug: mv.slug });
  $("est").textContent = est == null ? "measuring…" : `${mbs(est)}${cur.fmt === "gif" ? " (rough)" : ""}`;
  const lw = $("lenWarn");
  lw.hidden = +cur.len <= TESTED_LEN;
  lw.textContent = `Longer than the ${TESTED_LEN} s known to play on the card.`;
  renderBudget();
  save();
}
// Size of a clip from the measured per-frame MJPEG sizes (centre crop; other crops are within ~5%).
function estimateBytes(p) {
  const table = SIZES[p.slug]?.[String(p.q)];
  if (!table) return null;
  const a = Math.floor(p.start * CARD_FPS), n = Math.round(p.len * CARD_FPS);
  let sum = 0;
  for (let i = a; i < Math.min(table.length, a + n); i++) sum += table[i];
  const mp4 = sum + 1200 + 8 * n + 8;        // frames + moov tables + alignment/CRC
  return p.fmt === "gif" ? mp4 * GIF_RATIO : mp4;
}
function mbs(b) { return b == null ? "…" : `${(b / MB).toFixed(2)} MB`; }

function renderBudget() {
  const free = state.freeMB * MB;
  const items = state.picks.map((p, i) => ({ b: estimateBytes(p), color: COLORS[i % COLORS.length], label: pickLabel(p) }));
  const curB = estimateBytes({ ...cur, slug: mv.slug });
  const used = items.reduce((t, it) => t + (it.b || 0) + MARGIN, 0);
  const total = used + (curB || 0) + MARGIN;
  const scale = Math.max(free, total);
  const bar = $("budget"); bar.innerHTML = "";
  items.forEach((it) => { const d = document.createElement("div"); d.className = "seg"; d.style.background = it.color; d.style.width = `${((it.b || 0) + MARGIN) / scale * 100}%`; d.title = it.label; bar.appendChild(d); });
  const c = document.createElement("div"); c.className = "seg cur"; c.style.width = `${((curB || 0) + MARGIN) / scale * 100}%`; c.title = "this selection"; bar.appendChild(c);
  bar.classList.toggle("over", total > free);
  const left = free - total;
  $("legend").innerHTML =
    items.map((it) => `<div><span class="swatch" style="background:${it.color}"></span>${esc(it.label)}: <b>${mbs(it.b)}</b></div>`).join("") +
    `<div><span class="swatch" style="background:var(--accent)"></span>this selection: <b>${mbs(curB)}</b></div>` +
    `<div>${left >= 0 ? `left after this: <b>${mbs(left)}</b>` : `<span class="warn">over by ${mbs(-left)}: shorten, lower quality, or drop a pick</span>`}</div>`;
}
function fitToSpace() {
  const free = state.freeMB * MB;
  const used = state.picks.reduce((t, p) => t + (estimateBytes(p) || 0) + MARGIN, 0);
  let best = 1;
  for (let len = 1; len <= MAX_LEN; len += 0.5) {
    const b = estimateBytes({ ...cur, slug: mv.slug, len });
    if (b == null || used + b + MARGIN > free * 0.97) break;   // keep ~3% headroom for the estimate
    best = len;
  }
  cur.len = best; $("len").value = best; refresh();
  toast(`Length set to ${best} s`);
}

function zoomStart() { return Math.max(0, Math.min(dur() - ZOOM_SPAN, cur.start + cur.len / 2 - ZOOM_SPAN / 2)); }

function outPath(p) { return `clips/${p.slug}_${round1(p.start)}s_${p.len}s_q${p.q}.${p.fmt === "gif" ? "gif" : "mp4"}`; }
function makeCommand(p, m) {
  let c = `uv run mcvid.py make ${shq(m.source)} --start ${round1(p.start)} --duration ${p.len}`;
  if (+p.len > 10) c += " --allow-long";
  if (p.fit === "contain") c += " --fit contain"; else if (+p.x !== 0.5) c += ` --x ${(+p.x).toFixed(2)}`;
  if (p.fmt === "gif") c += " --format gif";
  if (+p.q !== 4) c += ` --quality ${p.q}`;
  return c + ` -o ${outPath({ ...p, slug: m.slug })}`;
}

// ---- card preview, sampled at the card's 20 fps
let lastDraw = 0;
function draw(now) {
  requestAnimationFrame(draw);
  if (!mv || now - lastDraw < 1000 / CARD_FPS) return;
  lastDraw = now;
  const vw = video.videoWidth, vh = video.videoHeight;
  if (!vw) return;
  ctx.fillStyle = "#000"; ctx.fillRect(0, 0, 240, 320);
  if (cur.fit === "cover") {
    const r = cropRect();
    ctx.drawImage(video, r.left * vw, r.top * vh, r.w * vw, r.h * vh, 0, 0, 240, 320);
  } else if (vw / vh >= 0.75) {
    const h = 240 * vh / vw;
    ctx.drawImage(video, 0, 0, vw, vh, 0, (320 - h) / 2, 240, h);
  } else {
    const w = 320 * vw / vh;
    ctx.drawImage(video, 0, 0, vw, vh, (240 - w) / 2, 0, w, 320);
  }
}
requestAnimationFrame(draw);

// ---- playback: loop inside the selection
function tick() {
  requestAnimationFrame(tick);
  if (!mv) return;
  const t = video.currentTime, d = dur();
  if ($("loop").checked && !video.paused && (t >= cur.start + cur.len || t < cur.start - 0.25)) video.currentTime = cur.start;
  $("ph").style.left = `${t / d * 100}%`;
  $("zph").style.left = `${(t - zoomStart()) / ZOOM_SPAN * 100}%`;
  $("time").textContent = `${fmtT(t)} / ${fmtT(d)}  ·  selection ${fmtT(cur.start)}–${fmtT(cur.start + +cur.len)}`;
}
requestAnimationFrame(tick);

function setStart(s) {
  cur.start = round1(Math.max(0, known() ? Math.min(dur() - 1, s) : s));
  $("start").value = cur.start;
  if (video.paused) video.currentTime = cur.start;
  refresh();
}
function togglePlay() {
  if (video.paused) {
    if (video.currentTime < cur.start || video.currentTime >= cur.start + cur.len) video.currentTime = cur.start;
    video.play();
  } else video.pause();
}
video.addEventListener("play", () => $("play").textContent = "❚❚ Pause");
video.addEventListener("pause", () => $("play").textContent = "▶ Play selection");
function updateMute() { $("mute").textContent = video.muted ? "🔇 Muted" : "🔊 Sound on"; }

$("play").onclick = togglePlay;
$("mute").onclick = () => { video.muted = !video.muted; updateMute(); };
$("here").onclick = () => setStart(video.currentTime);
$("start").onchange = () => setStart(+$("start").value);
$("len").oninput = () => { cur.len = +$("len").value; refresh(); };
$("x").oninput = () => { cur.x = +$("x").value; refresh(); };
$("fit").onchange = () => { cur.fit = $("fit").value; refresh(); };
$("fmt").onchange = () => { cur.fmt = $("fmt").value; refresh(); };
$("q").onchange = () => { cur.q = +$("q").value; refresh(); };
$("free").onchange = () => { state.freeMB = Math.max(0.1, +$("free").value || 8); refresh(); };
$("fit2").onclick = fitToSpace;

// ---- drag the crop box
(() => {
  const box = $("cropbox"); let dragging = false, x0, cx0;
  box.addEventListener("pointerdown", (e) => { dragging = true; x0 = e.clientX; cx0 = +cur.x; box.setPointerCapture(e.pointerId); });
  box.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const w = $("stage").clientWidth * (1 - cropRect().w);
    if (w <= 0) return;
    cur.x = Math.max(0, Math.min(1, cx0 + (e.clientX - x0) / w));
    $("x").value = cur.x; refresh();
  });
  box.addEventListener("pointerup", () => dragging = false);
})();

// ---- timelines: click to seek + set start, drag selection to move it
function bindTimeline(el, selEl, toTime, span) {
  let mode = null, x0, s0;
  el.addEventListener("pointerdown", (e) => {
    el.setPointerCapture(e.pointerId);
    if (e.target === selEl) { mode = "move"; x0 = e.clientX; s0 = cur.start; }
    else { mode = "seek"; const t = toTime(e); video.currentTime = t; setStart(t); }
  });
  el.addEventListener("pointermove", (e) => {
    if (mode !== "move") return;
    setStart(s0 + (e.clientX - x0) / el.clientWidth * span());
    video.currentTime = cur.start;
  });
  el.addEventListener("pointerup", () => mode = null);
}
bindTimeline($("timeline"), $("sel"), (e) => (e.offsetX / $("timeline").clientWidth) * dur(), dur);
bindTimeline($("zoomrow"), $("zsel"), (e) => zoomStart() + (e.offsetX / $("zoomrow").clientWidth) * ZOOM_SPAN, () => ZOOM_SPAN);

// ---- picks
function pickLabel(p) { return `${bySlug(p.slug)?.title ?? p.slug} ${fmtT(p.start)} + ${p.len}s`; }
function renderPicks() {
  const ul = $("picks"); ul.innerHTML = "";
  if (mv) renderBudget();
  if (!state.picks.length) { ul.innerHTML = '<li class="empty">No picks yet. Find a section you like and press A.</li>'; return; }
  state.picks.forEach((p, i) => {
    const li = document.createElement("li");
    li.innerHTML = `<span class="swatch" style="background:${COLORS[i % COLORS.length]}"></span><span>${esc(pickLabel(p))} · ${p.fit === "contain" ? "letterbox" : "crop " + (+p.x).toFixed(2)} · ${p.fmt} q${p.q} · <span class="size">${mbs(estimateBytes(p))}</span></span>`;
    const go = document.createElement("button"); go.textContent = "load";
    go.onclick = () => { const k = MVS.findIndex((v) => v.slug === p.slug); const { slug, ...sel } = p; state.per[slug] = sel; loadMV(k); };
    const rm = document.createElement("button"); rm.textContent = "✕";
    rm.onclick = () => { state.picks.splice(i, 1); save(); renderPicks(); refresh(); };
    li.append(go, rm); ul.appendChild(li);
  });
}
function addPick() { state.picks.push({ slug: mv.slug, ...cur }); save(); renderPicks(); refresh(); toast("Added pick"); }
$("add").onclick = addPick;
$("copy").onclick = () => copy($("cmd").textContent);
$("copyAll").onclick = () => {
  if (!state.picks.length) return toast("No picks yet");
  const make = state.picks.map((p) => makeCommand(p, bySlug(p.slug)));
  const send = state.picks.map((p) => `uv run mcvid.py send ${outPath(p)}`);
  copy(["# make the clips", ...make, "", "# upload (from a terminal with Bluetooth access)", "uv run mcvid.py storage", ...send].join("\n"));
};
$("clear").onclick = () => { if (confirm("Clear all picks?")) { state.picks = []; save(); renderPicks(); refresh(); } };

async function copy(text) {
  if (!text) return toast("Nothing to copy");
  try { await navigator.clipboard.writeText(text); toast("Copied"); }
  catch { toast("Copy failed: select the text instead"); }
}
function toast(msg) { const t = $("toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 1800); }

// ---- keyboard
document.addEventListener("keydown", (e) => {
  if (!mv || e.target.matches("input[type=number], select")) return;
  if (e.code === "Space") { e.preventDefault(); togglePlay(); }
  else if (e.key === "[") setStart(video.currentTime);
  else if (e.key === "ArrowLeft") { e.preventDefault(); setStart(cur.start - (e.shiftKey ? 1 : 0.1)); }
  else if (e.key === "ArrowRight") { e.preventDefault(); setStart(cur.start + (e.shiftKey ? 1 : 0.1)); }
  else if (e.key === "a" || e.key === "A") addPick();
});
window.addEventListener("resize", refresh);

// ---- start
fetch("../work/library.json", { cache: "no-store" })
  .then((r) => (r.ok ? r.json() : []))
  .catch(() => [])
  .then((lib) => {
    MVS = lib;
    state.picks = state.picks.filter((p) => bySlug(p.slug));   // drop picks for videos that are gone
    if (!MVS.length) {
      $("empty").hidden = false; $("main").hidden = true; $("out").hidden = true;
      return;
    }
    buildTabs();
    MVS.forEach((m) => loadSizes(m.slug));
    loadMV(Math.min(state.mv || 0, MVS.length - 1));
    renderPicks();
  });
