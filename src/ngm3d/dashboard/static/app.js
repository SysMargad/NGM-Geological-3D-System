/* NGM | Geological 3D Dashboard - standard visualization template NGM-3D-v1.
 * One page and one template for every dataset: only the data loaded from the user's Google
 * Drive link changes. Data is held in this page's memory only (never localStorage/IndexedDB;
 * only display preferences are saved). Every data value is inserted with textContent / esc().
 */
(() => {
  "use strict";
  const TEMPLATE = "NGM-3D-v1";
  // Single-hue sequential ramp (amber), validated on the navy surface (monotone L, single hue).
  const RAMP = ["#6e4c00", "#966b00", "#be8b00", "#e2ab17", "#fbcf5c", "#fff0c2"];
  const COLORSCALE = RAMP.map((c, i) => [i / (RAMP.length - 1), c]);
  // Categorical slots (dark steps), fixed order, validated on the navy panel. Max 8, never cycled.
  const SLOTS = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"];
  const DIVERGING = [[0, "#338ced"], [0.5, "#383838"], [1, "#eb6263"]];
  const C = { navy: "#0B1A2E", panel: "#12263F", ink: "#F4F6F8", ink2: "#9AA6B2", grid: "#2B3B52",
    trace: "#5b6675", lod: "#7d8794", accent: "#F2B705", good: "#0aac23", warning: "#fbb315",
    serious: "#f18a59", critical: "#dc3c3d" };
  const CHARTS = ["viewport", "chHist", "chBox", "chProfile", "chCorr", "chPlan"];
  const TABS = ["stats", "profile", "qaqc", "source", "corr", "plan"];

  // ------------------------------------------------------------------ state (memory only)
  const prefs = Object.assign({ lang: "mn", scale: "log", size: 4 },
    JSON.parse(localStorage.getItem("ngm3d.prefs") || "{}")); // display preferences only - never data
  const S = { session: null, cfg: null, P: null, qa: null, manifest: null, schema: null,
    area: "", holes: new Set(), focus: [], slotMap: new Map(), element: null, inst: "", method: "",
    dmin: null, dmax: null, gmin: null, gmax: null, scale: prefs.scale, thr: null, size: prefs.size, ve: 1,
    mode: "points", show: { valid: true, lod: false, qc: false, excl: false }, relative: false, secAz: 0, secHalf: 50,
    point: null, tab: "stats", plotKind: null, busy: false, poll: null, candidate: null, lastFailure: null };
  let I18N = window.NGM_I18N[prefs.lang] || window.NGM_I18N.mn;

  // ------------------------------------------------------------------ utils
  const $ = (id) => document.getElementById(id);
  const t = (k) => I18N[k] || k;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (v) => {
    if (v == null || Number.isNaN(v)) return "—";
    const a = Math.abs(v);
    if (a >= 1000) return Math.round(v).toLocaleString("en-US");
    if (a >= 10) return v.toFixed(1);
    if (a >= 1) return v.toFixed(2);
    return v.toPrecision(3);
  };
  const num = (el) => { const v = parseFloat($(el).value); return Number.isFinite(v) ? v : null; };
  const debounce = (fn, ms) => { let h; return (...a) => { clearTimeout(h); h = setTimeout(() => fn(...a), ms); }; };
  const savePrefs = () => localStorage.setItem("ngm3d.prefs", JSON.stringify(prefs));

  async function getJSON(url) {
    const r = await fetch(url, { cache: "no-store", credentials: "same-origin" });
    if (!r.ok) throw new Error(`${r.status}`);
    return r.json();
  }
  async function getText(url) {
    const r = await fetch(url, { cache: "no-store", credentials: "same-origin" });
    if (!r.ok) throw new Error(`${r.status}`);
    return r.text();
  }
  async function getGzJSON(url) {
    const r = await fetch(url, { cache: "no-store", credentials: "same-origin" });
    if (!r.ok) throw new Error(`${r.status}`);
    const buf = await r.arrayBuffer();
    const bytes = new Uint8Array(buf);
    if (bytes[0] === 0x1f && bytes[1] === 0x8b) {
      const stream = new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"));
      return JSON.parse(await new Response(stream).text());
    }
    return JSON.parse(new TextDecoder().decode(bytes)); // a proxy already decoded it
  }
  async function apiPost(path, body) {
    const r = await fetch(path, { method: "POST", cache: "no-store", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-NGM-Request": "1" }, body: JSON.stringify(body || {}) });
    const data = await r.json().catch(() => ({}));
    return { status: r.status, data };
  }
  function percentile(sorted, p) {
    if (!sorted.length) return null;
    const idx = (sorted.length - 1) * p / 100, lo = Math.floor(idx), hi = Math.ceil(idx);
    return sorted[lo] + (sorted[hi] - sorted[lo]) * (idx - lo);
  }
  function niceStep(span) {
    const raw = span / 5, mag = Math.pow(10, Math.floor(Math.log10(raw || 1)));
    for (const m of [1, 2, 5, 10]) if (m * mag >= raw) return m * mag;
    return 10 * mag;
  }

  // ------------------------------------------------------------------ i18n
  function applyI18n() {
    document.documentElement.lang = prefs.lang;
    document.querySelectorAll("[data-i18n]").forEach((n) => { n.textContent = t(n.dataset.i18n); });
    document.querySelectorAll("[data-i18n-ph]").forEach((n) => { n.placeholder = t(n.dataset.i18nPh); });
    document.querySelectorAll(".lang button").forEach((b) => b.classList.toggle("active", b.dataset.lang === prefs.lang));
  }
  function setLang(l) {
    prefs.lang = l; savePrefs(); I18N = window.NGM_I18N[l] || I18N; applyI18n();
    renderAuth(); renderMappingButton(); if (S.P) { renderInfo(); renderAll(); } else renderEmpty();
  }

  // ------------------------------------------------------------------ status line + progress
  function setStatus(kind, text, extraNode) {
    const box = $("statusLine");
    box.className = `status ${kind || ""}`;
    box.textContent = text || "";
    if (extraNode) box.appendChild(extraNode);
  }
  function linkButton(label, fn) {
    const b = document.createElement("button"); b.type = "button"; b.className = "link"; b.textContent = label; b.onclick = fn; return b;
  }
  function showProgress(on) {
    $("vpLoading").hidden = !on;
    if (!on) { $("progressBar").style.width = "0%"; $("vpLoadingText").textContent = t("loading"); }
  }
  async function pollProgress() {
    try {
      const p = await getJSON("api/progress");
      if (!p.running) return;
      const stages = p.stages || [];
      const k = Math.max(0, stages.indexOf(p.stage));
      $("progressBar").style.width = `${Math.round(((k + 0.5) / Math.max(1, stages.length)) * 100)}%`;
      const label = `${t("st_" + p.stage)}${p.detail ? ` (${p.detail})` : ""}`;
      $("vpLoadingText").textContent = label;
      setStatus("busy", `${t("processing")}: ${label}`);
    } catch (e) { /* transient */ }
  }
  function setBusy(on) {
    S.busy = on;
    ["btnGenerate", "btnRefresh", "btnClear", "btnNew", "mapApply"].forEach((id) => { $(id).disabled = on; });
    showProgress(on);
    if (on) { S.poll = setInterval(pollProgress, 700); pollProgress(); }
    else if (S.poll) { clearInterval(S.poll); S.poll = null; }
  }

  // ------------------------------------------------------------------ session / auth
  async function loadSession() {
    try { S.session = await getJSON("api/session"); }
    catch (e) { S.session = null; setStatus("error", t("server_unreachable")); }
    renderAuth();
    return S.session;
  }
  function canProcess() { return !!(S.session && S.session.authenticated); }
  function renderAuth() {
    const s = S.session || {};
    const oauth = s.auth_mode === "oauth";
    $("btnSignIn").hidden = !(oauth && !s.authenticated);
    $("btnSignOut").hidden = !(oauth && s.authenticated);
    $("userBox").textContent = s.demo ? t("demo_user") : (s.authenticated ? s.user || "" : (oauth ? t("not_signed_in") : ""));
    $("demoBanner").hidden = !s.demo;
    $("stepSignIn").hidden = !oauth;
    const req = s.request;
    $("btnRefresh").disabled = S.busy || !(s.model && req);
    if (req && !$("fUrl").value) {
      $("fUrl").value = req.source_url || "";
      $("fHoles").value = (req.holes || []).join(",");
      $("fProject").value = req.project_name || "";
    }
    renderDemoList();
  }
  function renderDemoList() {
    const box = $("demoList"); box.innerHTML = "";
    const src = (S.session && S.session.demo_sources) || [];
    if (!src.length) return;
    const h = document.createElement("div"); h.className = "muted"; h.textContent = t("demo_sources"); box.appendChild(h);
    src.forEach((d) => box.appendChild(linkButton(d.name, () => { $("fUrl").value = d.url; generate(); })));
  }
  function signIn() {
    try { sessionStorage.setItem("ngm3d.return", location.hash || ""); } catch (e) { /* ignore */ }
    location.href = "auth/login";
  }
  async function signOut() {
    await apiPost("api/logout", {});
    resetView(); $("fUrl").value = "";
    await loadSession(); setStatus("ok", t("signed_out"));
  }

  // ------------------------------------------------------------------ actions
  function currentInputs() {
    return { source_url: $("fUrl").value.trim(), holes: $("fHoles").value.trim(), project_name: $("fProject").value.trim() };
  }
  async function generate(mapping) {
    const inp = currentInputs();
    if (!inp.source_url) { setStatus("error", t("enter_url")); $("fUrl").focus(); return; }
    if (!canProcess()) { setStatus("error", t("sign_in_first"), S.session && S.session.auth_mode === "oauth" ? linkButton(t("sign_in"), signIn) : null); return; }
    if (mapping === undefined && S.session && S.session.request && S.session.request.source_url === inp.source_url) mapping = S.session.mapping;
    await run("api/process", Object.assign(inp, { mapping: mapping || null }), false);
  }
  async function refresh() {
    if (!(S.session && S.session.request)) { setStatus("error", t("nothing_loaded")); return; }
    await run("api/refresh", {}, true);
  }
  async function run(path, body, isRefresh) {
    if (S.busy) return;
    setBusy(true);
    setStatus("busy", t("processing"));
    let res;
    try { res = await apiPost(path, body); }
    catch (e) { res = { status: 0, data: { message: t("server_unreachable") } }; }
    setBusy(false);
    const d = res.data || {};
    if (d.ok) {
      await loadSession();
      try { await loadModel(); }
      catch (e) { setStatus("error", t("model_load_failed")); return; }
      const note = isRefresh ? (d.source_unchanged ? t("refreshed_unchanged") : t("refreshed")) : t("generated");
      setStatus("ok", `${note} ${d.message || ""}`);
      S.candidate = null;
      if ((S.schema && S.schema.needs_confirmation)) renderMappingButton();
      return;
    }
    await loadSession();
    handleFailure(res.status, d);
  }
  function handleFailure(status, d) {
    const kept = S.P ? ` ${t("previous_kept")}` : "";
    const code = d.error_code || "";
    if (status === 401) {
      setStatus("error", `${d.message || t("sign_in_first")}${kept}`, S.session && S.session.auth_mode === "oauth" ? linkButton(t("sign_in"), signIn) : null);
    } else if (code === "ACCESS_DENIED" || code === "NOT_FOUND") {
      setStatus("error", `${d.message}${kept}`, linkButton(t("access_help_btn"), () => showText(t("access_help_title"), t("access_help"))));
    } else if (code === "NEEDS_MAPPING") {
      S.candidate = d;
      setStatus("warn", `${d.message}${kept}`, linkButton(t("open_mapping"), () => openMapping(d.schema, d.candidate.request, d.discovery)));
      openMapping(d.schema, d.candidate.request, d.discovery);
    } else if (code === "NO_MODEL" || code === "NO_HOLES_MATCH_FILTER" || code === "EMPTY_SOURCE") {
      S.lastFailure = d;
      setStatus("error", `${d.message}${kept}`, d.report ? linkButton(t("view_findings"), () => showText(t("validation_report"), d.report)) : null);
    } else {
      setStatus(status === 409 || status === 429 ? "warn" : "error", `${d.message || d.error || t("failed")}${kept}`);
    }
  }
  async function clearSession() {
    const r = await apiPost("api/clear", {});
    if (r.status === 200) { resetView(); await loadSession(); setStatus("ok", t("cleared")); }
    else setStatus("error", (r.data && (r.data.message || r.data.error)) || t("failed"));
  }
  function loadNew() {
    $("fUrl").value = ""; $("fHoles").value = ""; $("fProject").value = "";
    $("fUrl").focus();
    setStatus("info", S.P ? t("new_link_hint_kept") : t("new_link_hint"));
  }
  function showText(title, text) {
    $("modalTitle").textContent = title; $("modalBody").textContent = text; $("modal").classList.add("open");
  }

  // ------------------------------------------------------------------ model load / reset
  async function loadModel() {
    showProgress(true);
    $("vpLoadingText").textContent = t("loading_model");
    try {
      const [cfg, P] = await Promise.all([getJSON("api/model_config"), getGzJSON("api/model")]);
      if (cfg.template_id !== TEMPLATE) console.warn("Model built for template", cfg.template_id);
      const [qa, manifest, schema] = await Promise.all([getJSON("api/qaqc").catch(() => null),
        getJSON("api/manifest").catch(() => null), getJSON("api/schema").catch(() => null)]);
      Object.assign(S, { cfg, P, qa, manifest, schema, point: null, focus: [], slotMap: new Map(), _traceIdx: null });
      initControls();
      renderInfo();
      renderMappingButton();
      $("emptyState").hidden = true;
      renderAll();
    } finally { showProgress(false); }
  }
  function resetView() {
    Object.assign(S, { cfg: null, P: null, qa: null, manifest: null, schema: null, point: null, focus: [], slotMap: new Map(),
      candidate: null, lastFailure: null, _traceIdx: null, plotKind: null });
    CHARTS.forEach((id) => { try { Plotly.purge(id); } catch (e) { /* not plotted */ } $(id).innerHTML = ""; });
    ["statTable", "qaqcBody", "sourceBody", "cHoles", "dsInfo", "vpInfo", "vpTitle"].forEach((id) => { $(id).innerHTML = ""; });
    ["cArea", "cElement", "cInst", "cMethod"].forEach((id) => { $(id).innerHTML = ""; });
    $("emptyState").hidden = false;
    renderMappingButton();
    renderEmpty();
  }
  function renderEmpty() {
    if (S.P) return;
    $("dsInfo").innerHTML = `<div class="muted">${esc(t("no_dataset"))}</div>`;
  }

  function fillSelect(sel, items, value) {
    sel.innerHTML = items.map(([v, label]) => `<option value="${esc(v)}">${esc(label)}</option>`).join("");
    if (value != null) sel.value = value;
  }
  function initControls() {
    const { P, cfg } = S;
    const d = cfg.defaults || {};
    fillSelect($("cArea"), [["", t("all")], ...P.areas.map((a, i) => [String(i), a])], "");
    fillSelect($("cElement"), P.elements.map((e) => [e.id, `${e.id}${e.type === "OXIDE" ? " (oxide)" : ""} · n=${e.valid}`]), cfg.default_element);
    fillSelect($("cInst"), [["", t("all")], ...P.instruments.map((x, i) => [String(i), x])], "");
    fillSelect($("cMethod"), [["", t("all")], ...P.methods.map((x, i) => [String(i), x])], "");
    S.area = ""; S.inst = ""; S.method = ""; S.element = cfg.default_element;
    S.holes = new Set(P.holes.map((_, i) => i));
    S.scale = prefs.scale || d.color_scale || "log"; $("cScale").value = S.scale;
    S.size = prefs.size || d.point_size || 4; $("cSize").value = S.size;
    S.ve = d.vertical_exaggeration || 1; $("cVe").value = S.ve;
    S.mode = d.display_mode || "points";
    ["cDmin", "cDmax", "cGmin", "cGmax"].forEach((id) => { $(id).value = ""; });
    S.dmin = S.dmax = S.gmin = S.gmax = null;
    setThresholdDefault();
    renderHoleList();
  }
  function setThresholdDefault() {
    const thr = (S.cfg.anomaly_thresholds_ppm || {})[S.element];
    S.thr = thr == null ? null : thr; $("cThr").value = thr == null ? "" : thr;
  }
  function renderInfo() {
    const m = (S.session && S.session.model) || {};
    const sm = m.summary || {};
    const d = S.P.dataset || {};
    const crs = d.crs || {};
    const rows = [
      [t("project"), m.project_name], [t("source_folder"), (m.source || {}).name], [t("processed_at"), m.processed_at],
      [t("files"), sm.source_files], [t("holes_3d"), `${sm.holes_in_3d ?? "—"} / ${sm.holes_collar ?? "—"}`],
      [t("readings"), `${(sm.readings_valid ?? 0).toLocaleString("en-US")} ${t("valid_of")} ${(sm.readings_total ?? 0).toLocaleString("en-US")}`],
      [t("elements"), (sm.elements || []).length], ["CRS", crs.epsg ? `EPSG:${crs.epsg}` : t("crs_unknown_short")],
    ];
    if (d.hole_filter) rows.push([t("holes_filter"), d.hole_filter]);
    $("dsInfo").innerHTML = `${m.synthetic ? `<div class="badge serious">${esc(t("demo_banner"))}</div>` : ""}
      <dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v ?? "—")}</dd>`).join("")}</dl>
      <div class="muted small">${esc(t("pxrf_disclaimer"))}</div>`;
  }
  function renderMappingButton() {
    const items = (S.schema && S.schema.items) || [];
    const n = items.filter((i) => i.blocking).length;
    const b = $("btnMapping");
    b.hidden = !(S.P && n);
    b.textContent = `${t("map_pending")} (${n})`;
  }
  function renderHoleList() {
    const { P } = S;
    const box = $("cHoles");
    box.innerHTML = "";
    P.holes.forEach((h, i) => {
      if (S.area !== "" && String(h.area) !== S.area) return;
      const row = document.createElement("label");
      const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = S.holes.has(i);
      cb.onchange = () => { cb.checked ? S.holes.add(i) : S.holes.delete(i); update(); };
      const name = document.createElement("span"); name.textContent = h.id; name.style.cursor = "pointer";
      if (S.focus.includes(i)) { name.style.color = C.accent; name.style.fontWeight = "700"; }
      name.title = t("focus_hint");
      name.onclick = (e) => { e.preventDefault(); toggleFocus(i); };
      const hint = document.createElement("span"); hint.className = "hint";
      hint.textContent = h.mode === "ABSOLUTE" ? `${h.n_valid}` : h.mode === "RELATIVE" ? "rel" : "—";
      row.append(cb, name, hint);
      box.appendChild(row);
    });
  }
  function toggleFocus(h) {
    const k = S.focus.indexOf(h);
    if (k >= 0) { S.focus.splice(k, 1); S.slotMap.delete(h); }
    else {
      if (S.focus.length >= 8) { const old = S.focus.shift(); S.slotMap.delete(old); }
      S.focus.push(h);
      const used = new Set(S.slotMap.values());
      S.slotMap.set(h, SLOTS.findIndex((_, s) => !used.has(s)));
    }
    renderHoleList(); renderAll();
  }

  // ------------------------------------------------------------------ filtering
  function holeVisible(h) {
    const hole = S.P.holes[h];
    if (!S.holes.has(h)) return false;
    if (S.area !== "" && String(hole.area) !== S.area) return false;
    if (S.relative) return hole.mode === "ABSOLUTE" || hole.mode === "RELATIVE";
    return hole.mode === "ABSOLUTE";
  }
  function filtered() {
    const R = S.P.readings, n = R.hole.length;
    const statusName = S.P.statuses;
    const vals = S.P.values[S.element] || [];
    const lodSet = new Set(S.P.lod[S.element] || []);
    const out = { valid: [], lod: [], qc: [], excl: [], all: [] };
    for (let i = 0; i < n; i++) {
      const h = R.hole[i];
      if (h < 0 || !holeVisible(h)) continue;
      if (S.inst !== "" && R.inst[i] !== +S.inst) continue;
      if (S.method !== "" && R.method[i] !== +S.method) continue;
      const d = R.depth[i];
      if (S.dmin != null && (d == null || d < S.dmin)) continue;
      if (S.dmax != null && (d == null || d > S.dmax)) continue;
      const st = statusName[R.status[i]];
      const z = S.relative ? R.rz[i] : R.z[i];
      if (z == null) continue;
      if (st === "VALID" || (st === "RELATIVE_ONLY" && S.relative)) {
        out.all.push(i);
        const v = vals[i];
        if (v != null) {
          if (S.gmin != null && v < S.gmin) continue;
          if (S.gmax != null && v > S.gmax) continue;
          if (S.show.valid) out.valid.push(i);
        } else if (lodSet.has(i) && S.show.lod) out.lod.push(i);
      } else if (st === "QC" && S.show.qc) out.qc.push(i);
      else if (st === "EXCLUDED" && S.show.excl) out.excl.push(i);
    }
    return out;
  }
  function colorRange() {
    const meta = S.P.elements.find((e) => e.id === S.element) || {};
    let lo = S.gmin != null ? S.gmin : meta.min, hi = S.gmax != null ? S.gmax : (meta.p99 || meta.max);
    if (lo == null || hi == null) return null;
    if (S.scale === "log") { lo = Math.log10(Math.max(lo, 1e-3)); hi = Math.log10(Math.max(hi, 1e-3)); }
    if (hi <= lo) hi = lo + 1e-6;
    return [lo, hi];
  }
  const cval = (v) => (S.scale === "log" ? Math.log10(Math.max(v, 1e-3)) : v);
  const fmtTick = (v) => (v >= 1 ? Math.round(v).toLocaleString("en-US") : String(Number(v.toPrecision(2))));
  // 1-2-5 ticks between two log10 positions (powers of ten only when the range is wide)
  function logTicks(lo, hi) {
    const out = [];
    for (let e = Math.floor(lo); e <= Math.ceil(hi); e++)
      for (const m of [1, 2, 5]) { const lv = Math.log10(m) + e; if (lv >= lo - 1e-9 && lv <= hi + 1e-9) out.push(lv); }
    const decades = out.filter((v) => Math.abs(v - Math.round(v)) < 1e-9);
    return out.length > 7 && decades.length >= 2 ? decades : out;
  }
  function colorbar(range) {
    const title = `${S.element} (ppm)${S.scale === "log" ? " · log" : ""}`;
    const cb = { title: { text: title, font: { color: C.ink, size: 12 } }, tickfont: { color: C.ink2, size: 11 },
      outlinewidth: 0, thickness: 12, len: 0.6, x: 1.0, bgcolor: "rgba(0,0,0,0)" };
    if (S.scale === "log" && range) {
      const vals = logTicks(range[0], range[1]);
      cb.tickvals = vals; cb.ticktext = vals.map((lv) => fmtTick(Math.pow(10, lv)));
    }
    return cb;
  }
  function holeTraces() {
    if (S._traceIdx && S._traceIdx.P === S.P) return S._traceIdx.map;
    const T = S.P.traces, map = new Map();
    for (let k = 0; k < T.hole.length; k++) {
      const h = T.hole[k];
      if (!map.has(h)) map.set(h, { depth: [], e: [], n: [], z: [], rz: [] });
      const m = map.get(h);
      m.depth.push(T.depth[k]); m.e.push(T.e[k]); m.n.push(T.n[k]); m.z.push(T.z[k]); m.rz.push(T.rz[k]);
    }
    S._traceIdx = { P: S.P, map };
    return map;
  }
  function posAt(tr, d) {
    const D = tr.depth; const zz = S.relative ? tr.rz : tr.z;
    if (!D.length) return null;
    let i = 0;
    while (i < D.length - 2 && D[i + 1] < d) i++;
    const f = D[i + 1] === D[i] ? 0 : Math.max(0, Math.min(1, (d - D[i]) / (D[i + 1] - D[i])));
    const lerp = (a) => (a[i] == null || a[i + 1] == null ? null : a[i] + (a[i + 1] - a[i]) * f);
    return [lerp(tr.e), lerp(tr.n), lerp(zz)];
  }

  // ------------------------------------------------------------------ 3D viewport
  function pointCustom(i) {
    const R = S.P.readings, H = S.P.holes;
    const v = (S.P.values[S.element] || [])[i];
    return [i, H[R.hole[i]].id, R.depth[i], v == null ? "<LOD / n.a." : fmt(v),
      `${S.P.instruments[R.inst[i]] || ""} · ${S.P.methods[R.method[i]] || ""}`];
  }
  const HOVER = "<b>%{customdata[1]}</b> @ %{customdata[2]} m<br>" + "%{customdata[3]} ppm<br>%{customdata[4]}<extra></extra>";

  function build3D() {
    const { P } = S;
    const F = filtered();
    const range = colorRange();
    const R = P.readings;
    const traces = [];
    const tmap = holeTraces();
    const zKey = S.relative ? "rz" : "z";
    const tx = [], ty = [], tz = [], tc = [];
    for (const [h, tr] of tmap) {
      if (!holeVisible(h)) continue;
      for (let k = 0; k < tr.depth.length; k++) { tx.push(tr.e[k]); ty.push(tr.n[k]); tz.push(tr[zKey][k]); tc.push(h); }
      tx.push(null); ty.push(null); tz.push(null); tc.push(null);
    }
    traces.push({ type: "scatter3d", mode: "lines", x: tx, y: ty, z: tz, customdata: tc, name: t("drillholes"),
      line: { color: C.trace, width: 3 }, hoverinfo: "skip", showlegend: false });
    const cx = [], cy = [], cz = [], ct = [], cc = [], ccol = [];
    P.holes.forEach((h, i) => {
      if (!holeVisible(i)) return;
      cx.push(h.e); cy.push(h.n); cz.push(S.relative ? 0 : h.z); ct.push(h.id); cc.push([i, h.id, h.method, h.mode]);
      ccol.push(S.focus.includes(i) ? C.accent : C.ink);
    });
    traces.push({ type: "scatter3d", mode: "markers+text", x: cx, y: cy, z: cz, text: ct, customdata: cc, name: t("collars"),
      textposition: "top center", textfont: { color: ccol, size: 11 }, marker: { size: 4, color: ccol, symbol: "diamond" },
      hovertemplate: "<b>%{customdata[1]}</b><br>%{customdata[2]}<br>%{customdata[3]}<extra></extra>", showlegend: true });

    const xyz = (idx) => ({ x: idx.map((i) => R.e[i]), y: idx.map((i) => R.n[i]), z: idx.map((i) => R[zKey][i]) });
    const vals = P.values[S.element] || [];
    if (S.mode !== "collars" && range) {
      let idx = F.valid;
      if (S.mode === "anomaly" && S.thr != null) {
        const ctx = F.valid.filter((i) => vals[i] < S.thr);
        idx = F.valid.filter((i) => vals[i] >= S.thr);
        traces.push(Object.assign({ type: "scatter3d", mode: "markers", name: `< ${fmt(S.thr)} ppm`,
          marker: { size: Math.max(2, S.size - 2), color: C.lod, opacity: 0.25 }, hoverinfo: "skip" }, xyz(ctx)));
      }
      if (S.mode === "traces") {
        const half = (S.cfg.defaults || {}).point_reading_half_length_m || 0.25;
        const x = [], y = [], z = [], col = [], cd = [];
        for (const i of idx) {
          const tr = tmap.get(R.hole[i]); if (!tr) continue;
          const a = R.from[i] != null && R.to[i] != null ? R.from[i] : R.depth[i] - half;
          const b = R.from[i] != null && R.to[i] != null ? R.to[i] : R.depth[i] + half;
          const p1 = posAt(tr, a), p2 = posAt(tr, b);
          if (!p1 || !p2) continue;
          const c = cval(vals[i]); const cu = pointCustom(i);
          x.push(p1[0], p2[0], null); y.push(p1[1], p2[1], null); z.push(p1[2], p2[2], null);
          col.push(c, c, range[0]); cd.push(cu, cu, cu);
        }
        traces.push({ type: "scatter3d", mode: "lines", x, y, z, customdata: cd, name: `${S.element} (ppm)`,
          line: { width: 10, color: col, colorscale: COLORSCALE, cmin: range[0], cmax: range[1], showscale: true, colorbar: colorbar(range) },
          hovertemplate: HOVER });
      } else if (idx.length) {
        const c = idx.map((i) => cval(vals[i]));
        let size = S.size;
        if (S.mode === "spheres") size = c.map((v) => S.size + 3 * S.size * Math.max(0, Math.min(1, (v - range[0]) / (range[1] - range[0]))));
        traces.push(Object.assign({ type: "scatter3d", mode: "markers", name: `${S.element} (ppm)`, customdata: idx.map(pointCustom),
          marker: { size, color: c, colorscale: COLORSCALE, cmin: range[0], cmax: range[1], showscale: true, colorbar: colorbar(range),
            opacity: S.mode === "spheres" ? 0.85 : 1, line: { width: 0 } }, hovertemplate: HOVER }, xyz(idx)));
      }
    }
    if (S.mode !== "collars" && F.lod.length) {
      traces.push(Object.assign({ type: "scatter3d", mode: "markers", name: t("lod_legend"), customdata: F.lod.map(pointCustom),
        marker: { size: Math.max(2, S.size - 1), color: C.lod, symbol: "circle-open" }, hovertemplate: HOVER }, xyz(F.lod)));
    }
    const qcTrace = (idx, name, color, symbol) => {
      const cd = idx.map((i) => { const c = pointCustom(i); c[3] = P.reasons[R.reason[i]] || P.statuses[R.status[i]]; return c; });
      traces.push(Object.assign({ type: "scatter3d", mode: "markers", name, customdata: cd,
        marker: { size: S.size + 1, color, symbol },
        hovertemplate: "<b>%{customdata[1]}</b> @ %{customdata[2]} m<br>%{customdata[3]}<extra></extra>" }, xyz(idx)));
    };
    if (S.mode !== "collars" && F.qc.length) qcTrace(F.qc, t("st_qc"), C.serious, "x");
    if (S.mode !== "collars" && F.excl.length) qcTrace(F.excl, t("st_excl"), C.critical, "cross");
    const geo = extent(cx, cy, cz, tx, ty, tz);
    if (geo) traces.push(...northAndScale(geo));
    return { traces, F, geo };
  }
  function extent(...arrs) {
    const [cx, cy, cz, tx, ty, tz] = arrs;
    const xs = cx.concat(tx).filter((v) => v != null), ys = cy.concat(ty).filter((v) => v != null), zs = cz.concat(tz).filter((v) => v != null);
    if (!xs.length) return null;
    const mm = (a) => [Math.min(...a), Math.max(...a)];
    return { x: mm(xs), y: mm(ys), z: mm(zs) };
  }
  function northAndScale(g) {
    const span = Math.max(g.x[1] - g.x[0], g.y[1] - g.y[0], 10);
    const L = niceStep(span);
    const x0 = g.x[0] - span * 0.08, y0 = g.y[0] - span * 0.08, z0 = g.z[1];
    return [
      { type: "scatter3d", mode: "lines", x: [x0, x0, null, x0, x0 + L], y: [y0, y0 + L, null, y0, y0], z: [z0, z0, null, z0, z0],
        line: { color: C.accent, width: 5 }, hoverinfo: "skip", showlegend: false, name: "north/scale" },
      { type: "scatter3d", mode: "text", x: [x0, x0 + L / 2], y: [y0 + L * 1.12, y0 - span * 0.03], z: [z0, z0],
        text: ["N ↑", `${fmt(L)} m`], textfont: { color: C.accent, size: 13 }, hoverinfo: "skip", showlegend: false, name: "labels" },
    ];
  }
  const CAMERAS = {
    iso: { eye: { x: 1.5, y: -1.5, z: 1.1 }, up: { x: 0, y: 0, z: 1 } },
    top: { eye: { x: 0, y: 0, z: 2.4 }, up: { x: 0, y: 1, z: 0 } },
    north: { eye: { x: 0, y: -2.4, z: 0.2 }, up: { x: 0, y: 0, z: 1 } },
    east: { eye: { x: 2.4, y: 0, z: 0.2 }, up: { x: 0, y: 0, z: 1 } },
  };
  function render3D() {
    const vp = $("viewport");
    const { traces, F, geo } = build3D();
    let aspect = { x: 1, y: 1, z: 0.6 };
    if (geo) {
      const dx = geo.x[1] - geo.x[0] || 1, dy = geo.y[1] - geo.y[0] || 1, dz = (geo.z[1] - geo.z[0] || 1) * S.ve;
      const m = Math.max(dx, dy, dz);
      aspect = { x: dx / m, y: dy / m, z: Math.max(dz / m, 0.05) };
    }
    const axis = (title) => ({ title: { text: title, font: { color: C.ink2 } }, color: C.ink2, gridcolor: C.grid,
      zerolinecolor: C.grid, backgroundcolor: C.navy, showbackground: true, tickfont: { size: 10 },
      tickformat: ",.0f", nticks: 6 }); // full grid coordinates, never "5.1M"
    const d = S.P.dataset || {};
    const layout = {
      paper_bgcolor: C.navy, plot_bgcolor: C.navy, font: { color: C.ink, family: "system-ui, Segoe UI, sans-serif" },
      margin: { l: 0, r: 0, t: 0, b: 0 }, uirevision: `${d.source_id}/${d.processed_at}/${S.relative}`,
      legend: { x: 0.01, y: 0.06, bgcolor: "rgba(18,38,63,.8)", font: { color: C.ink, size: 11 }, orientation: "h" },
      scene: { xaxis: axis(`${t("easting")} (m)`), yaxis: axis(`${t("northing")} (m)`),
        // a short (true-scale) vertical axis gets fewer ticks so labels never overlap
        zaxis: Object.assign(axis(S.relative ? t("rel_axis") : `${t("elevation")} (m)`),
          { nticks: Math.max(2, Math.min(6, Math.round(aspect.z * 12))) }),
        aspectmode: "manual", aspectratio: aspect, bgcolor: C.navy, camera: CAMERAS.iso },
    };
    if (S.plotKind !== "3d") { Plotly.purge(vp); S.plotKind = "3d"; }
    Plotly.react(vp, traces, layout, { displaylogo: false, responsive: true, modeBarButtonsToRemove: ["toImage"] });
    bindClick(vp);
    info(F);
  }
  function renderSection() {
    const vp = $("viewport");
    const { P } = S; const R = P.readings; const F = filtered(); const range = colorRange();
    const az = S.secAz * Math.PI / 180, ux = Math.sin(az), uy = Math.cos(az), wx = Math.cos(az), wy = -Math.sin(az);
    const vis = P.holes.map((h, i) => i).filter(holeVisible);
    if (!vis.length) { Plotly.purge(vp); S.plotKind = null; info(F); return; }
    const ce = vis.reduce((s, i) => s + P.holes[i].e, 0) / vis.length, cn = vis.reduce((s, i) => s + P.holes[i].n, 0) / vis.length;
    const proj = (e, n) => [(e - ce) * ux + (n - cn) * uy, (e - ce) * wx + (n - cn) * wy];
    const zKey = S.relative ? "rz" : "z";
    const tx = [], ty = [];
    for (const [h, tr] of holeTraces()) {
      if (!holeVisible(h)) continue;
      let open = false;
      for (let k = 0; k < tr.depth.length; k++) {
        const [a, o] = proj(tr.e[k], tr.n[k]);
        if (Math.abs(o) <= S.secHalf && tr[zKey][k] != null) { tx.push(a); ty.push(tr[zKey][k]); open = true; }
        else if (open) { tx.push(null); ty.push(null); open = false; }
      }
      tx.push(null); ty.push(null);
    }
    const vals = P.values[S.element] || [];
    const idx = F.valid.filter((i) => Math.abs(proj(R.e[i], R.n[i])[1]) <= S.secHalf);
    const traces = [{ type: "scatter", mode: "lines", x: tx, y: ty, line: { color: C.trace, width: 2 }, hoverinfo: "skip", name: t("drillholes"), showlegend: false }];
    if (range) traces.push({ type: "scatter", mode: "markers", name: `${S.element} (ppm)`, x: idx.map((i) => proj(R.e[i], R.n[i])[0]),
      y: idx.map((i) => R[zKey][i]), customdata: idx.map(pointCustom), hovertemplate: HOVER,
      marker: { size: S.size + 3, color: idx.map((i) => cval(vals[i])), colorscale: COLORSCALE, cmin: range[0], cmax: range[1], showscale: true, colorbar: colorbar(range) } });
    const layout = { paper_bgcolor: C.navy, plot_bgcolor: C.navy, font: { color: C.ink }, margin: { l: 70, r: 20, t: 40, b: 50 },
      title: { text: `${t("m_section")} az ${S.secAz}° · ±${S.secHalf} m · VE ${S.ve}×`, font: { size: 13, color: C.ink2 } },
      xaxis: { title: { text: t("sec_distance") }, gridcolor: C.grid, zerolinecolor: C.grid, color: C.ink2 },
      yaxis: { title: { text: S.relative ? t("rel_axis") : `${t("elevation")} (m)` }, gridcolor: C.grid, zerolinecolor: C.grid, color: C.ink2,
        scaleanchor: "x", scaleratio: S.ve }, showlegend: false };
    if (S.plotKind !== "2d") { Plotly.purge(vp); S.plotKind = "2d"; }
    Plotly.react(vp, traces, layout, { displaylogo: false, responsive: true, modeBarButtonsToRemove: ["toImage"] });
    bindClick(vp);
    info(F);
  }
  function bindClick(vp) {
    if (vp._ngmBound) return;
    vp._ngmBound = true;
    vp.on("plotly_click", (ev) => {
      if (!S.P) return;
      const p = ev.points && ev.points[0]; if (!p || p.customdata == null) return;
      const cd = p.customdata;
      if (Array.isArray(cd) && typeof cd[0] === "number" && cd.length === 5) { // reading
        S.point = cd[0];
        const h = S.P.readings.hole[cd[0]];
        if (!S.focus.includes(h)) toggleFocus(h); else renderBottom();
      } else if (Array.isArray(cd) && cd.length === 4) toggleFocus(cd[0]); // collar
      else if (typeof cd === "number") toggleFocus(cd);
    });
  }
  function info(F) {
    const P = S.P; const nrel = P.holes.filter((h) => h.mode === "RELATIVE").length;
    const parts = [`${F.valid.length.toLocaleString("en-US")} ${t("readings_shown")}`];
    if (F.lod.length) parts.push(`${F.lod.length} <LOD`);
    if (!S.relative && nrel) parts.push(`${nrel}: ${t("rel_notice")}`);
    const crs = (P.dataset || {}).crs || {};
    parts.push(crs.epsg ? `CRS EPSG:${crs.epsg}` : t("crs_unknown"));
    if (P.holes.some((h) => h.method === "STRAIGHT_ASSUMED")) parts.push(t("straight_note"));
    $("vpInfo").textContent = parts.join(" · ");
    const d = P.dataset || {};
    $("vpTitle").innerHTML = `<b>${esc(d.project_name)}</b><br>${esc(d.source_name)} · ${esc(S.element || "")}${d.synthetic ? ` · <span class="tag">${esc(t("demo_banner"))}</span>` : ""}`;
  }
  function renderViewport() {
    document.querySelectorAll("#cModes button").forEach((b) => b.classList.toggle("active", b.dataset.mode === S.mode));
    $("secCtl").style.display = S.mode === "section" ? "" : "none";
    $("vSize").textContent = S.size; $("vVe").textContent = `${S.ve}×`;
    if (S.mode === "section") renderSection(); else render3D();
  }

  // ------------------------------------------------------------------ bottom panels
  const chartLayout = (extra) => Object.assign({ paper_bgcolor: C.panel, plot_bgcolor: C.panel, font: { color: C.ink, size: 11 },
    margin: { l: 55, r: 15, t: 28, b: 40 }, xaxis: { gridcolor: C.grid, zerolinecolor: C.grid, color: C.ink2 },
    yaxis: { gridcolor: C.grid, zerolinecolor: C.grid, color: C.ink2 } }, extra || {});
  const CFG2D = { displaylogo: false, responsive: true, modeBarButtonsToRemove: ["toImage"] };

  function liveStats(values) {
    const s = values.slice().sort((a, b) => a - b), n = s.length;
    if (!n) return null;
    const mean = s.reduce((a, b) => a + b, 0) / n;
    const sd = n > 1 ? Math.sqrt(s.reduce((a, b) => a + (b - mean) ** 2, 0) / (n - 1)) : 0;
    return { n, min: s[0], max: s[n - 1], mean, median: percentile(s, 50), sd, p90: percentile(s, 90), p95: percentile(s, 95), p99: percentile(s, 99) };
  }
  function renderStats(F) {
    const vals = S.P.values[S.element] || [];
    const v = F.valid.map((i) => vals[i]);
    const st = liveStats(v);
    const rows = (S.P.stats || []).filter((r) => r.Element === S.element);
    const statRow = (label, r) => `<tr><td>${esc(label)}</td>${["Valid_Count", "LOD_Count", "Min", "Max", "Mean", "Median", "Std", "P90", "P95", "P99"]
      .map((k) => `<td class="n">${esc(k.endsWith("Count") ? (r[k] ?? "—") : fmt(r[k]))}</td>`).join("")}</tr>`;
    let html = `<table class="grid"><tr><th>${esc(S.element)} (ppm)</th><th>n</th><th>LOD</th><th>Min</th><th>Max</th><th>Mean</th><th>Median</th><th>SD</th><th>P90</th><th>P95</th><th>P99</th></tr>`;
    if (st) html += statRow(t("current_filter"), { Valid_Count: st.n, LOD_Count: F.lod.length, Min: st.min, Max: st.max, Mean: st.mean, Median: st.median, Std: st.sd, P90: st.p90, P95: st.p95, P99: st.p99 });
    for (const r of rows) html += statRow(r.Group_Type === "ALL" ? t("all_valid") : `${r.Group_Type.toLowerCase()}: ${r.Group}`, r);
    html += "</table>";
    if (!st) html += `<div class="notice">${esc(t("no_values"))}</div>`;
    html += `<div class="muted small">${esc(t("pxrf_disclaimer"))}</div>`;
    $("statTable").innerHTML = html;
    const lg = S.scale === "log";
    const xs = v.filter((x) => !lg || x > 0).map((x) => (lg ? Math.log10(x) : x));
    if (xs.length) {
      const lo = Math.min(...xs), hi = Math.max(...xs), nb = Math.min(40, Math.max(8, Math.round(Math.sqrt(xs.length))));
      const w = (hi - lo) / nb || 1, counts = new Array(nb).fill(0);
      xs.forEach((x) => { counts[Math.min(nb - 1, Math.floor((x - lo) / w))]++; });
      const centers = counts.map((_, k) => lo + w * (k + 0.5));
      const label = (x) => fmt(lg ? Math.pow(10, x) : x);
      Plotly.react("chHist", [{ type: "bar", x: centers, y: counts, marker: { color: SLOTS[0] },
        customdata: centers.map((c) => `${label(c - w / 2)} – ${label(c + w / 2)}`),
        hovertemplate: "%{customdata} ppm<br>n = %{y}<extra></extra>" }],
        chartLayout({ title: { text: `${t("histogram")} · ${S.element}`, font: { size: 12 } }, bargap: 0.08,
          xaxis: { gridcolor: C.grid, color: C.ink2, title: { text: `${S.element} (ppm)${lg ? " log" : ""}` },
            tickvals: lg ? logTicks(lo, hi) : undefined,
            ticktext: lg ? logTicks(lo, hi).map((lv) => fmtTick(Math.pow(10, lv))) : undefined },
          yaxis: { gridcolor: C.grid, color: C.ink2, title: { text: t("count") } } }), CFG2D);
    } else Plotly.purge("chHist");
    const byHole = new Map();
    F.valid.forEach((i) => { const h = S.P.readings.hole[i]; if (!byHole.has(h)) byHole.set(h, []); byHole.get(h).push(vals[i]); });
    const holes = [...byHole.keys()].sort((a, b) => byHole.get(b).length - byHole.get(a).length).slice(0, 15);
    const pos = F.valid.map((i) => vals[i]).filter((x) => x > 0);
    let boxTicks;
    if (lg && pos.length) {
      const lv = logTicks(Math.log10(Math.min(...pos)), Math.log10(Math.max(...pos)));
      boxTicks = { tickvals: lv.map((x) => Math.pow(10, x)), ticktext: lv.map((x) => fmtTick(Math.pow(10, x))) };
    }
    Plotly.react("chBox", holes.map((h) => ({ type: "box", y: byHole.get(h), name: S.P.holes[h].id, marker: { color: SLOTS[0], size: 3 },
      line: { color: SLOTS[0], width: 1.5 }, boxpoints: false, hovertemplate: `${esc(S.P.holes[h].id)}<br>%{y} ppm<extra></extra>` })),
      chartLayout({ title: { text: `${t("boxplot")} · ${S.element}`, font: { size: 12 } }, showlegend: false,
        yaxis: Object.assign({ type: lg ? "log" : "linear", gridcolor: C.grid, color: C.ink2, title: { text: "ppm" } }, boxTicks || {}) }), CFG2D);
  }
  function renderProfile(F) {
    const P = S.P, vals = P.values[S.element] || [], R = P.readings;
    let holes = S.focus.slice();
    if (!holes.length) {
      const vis = P.holes.map((_, i) => i).filter(holeVisible);
      if (vis.length <= 8) { holes = vis; holes.forEach((h) => { if (!S.slotMap.has(h)) { const used = new Set(S.slotMap.values()); S.slotMap.set(h, SLOTS.findIndex((_, s) => !used.has(s))); } }); }
    }
    if (!holes.length) { Plotly.purge("chProfile"); $("chProfile").innerHTML = `<div class="notice">${esc(t("profile_hint"))}</div>`; return; }
    $("chProfile").innerHTML = "";
    const traces = holes.map((h) => {
      const idx = F.valid.filter((i) => R.hole[i] === h).sort((a, b) => R.depth[a] - R.depth[b]);
      const color = SLOTS[S.slotMap.get(h) ?? 0];
      return { type: "scatter", mode: "lines+markers", name: P.holes[h].id, x: idx.map((i) => vals[i]), y: idx.map((i) => R.depth[i]),
        line: { color, width: 2 }, marker: { color, size: 8 }, customdata: idx.map((i) => [i]),
        hovertemplate: `<b>${esc(P.holes[h].id)}</b> @ %{y} m<br>%{x} ppm<extra></extra>` };
    });
    const shapes = S.thr != null ? [{ type: "line", xref: "x", yref: "paper", x0: S.thr, x1: S.thr, y0: 0, y1: 1, line: { color: C.ink2, dash: "dot", width: 1 } }] : [];
    Plotly.react("chProfile", traces, chartLayout({ title: { text: `${t("t_profile")} · ${S.element} (ppm)`, font: { size: 12 } },
      xaxis: { type: S.scale === "log" ? "log" : "linear", gridcolor: C.grid, color: C.ink2, title: { text: `${S.element} (ppm)` } },
      yaxis: { autorange: "reversed", gridcolor: C.grid, color: C.ink2, title: { text: t("depth") } }, shapes,
      annotations: S.thr != null ? [{ x: S.scale === "log" ? Math.log10(S.thr) : S.thr, y: 1, xref: "x", yref: "paper", text: t("anomaly_note"), showarrow: false,
        font: { size: 10, color: C.ink2 }, xanchor: "left", yanchor: "bottom" }] : [],
      legend: { orientation: "h", y: -0.2, font: { color: C.ink } }, showlegend: traces.length > 1 }), CFG2D);
  }
  function renderCorr(F) {
    const P = S.P;
    const els = P.elements.filter((e) => e.valid >= 10).slice(0, 15).map((e) => e.id);
    const logs = els.map((e) => F.all.map((i) => { const v = (P.values[e] || [])[i]; return v != null && v > 0 ? Math.log10(v) : null; }));
    const m = els.map((_, a) => els.map((__, b) => {
      let n = 0, sa = 0, sb = 0, saa = 0, sbb = 0, sab = 0;
      for (let k = 0; k < F.all.length; k++) {
        const x = logs[a][k], y = logs[b][k]; if (x == null || y == null) continue;
        n++; sa += x; sb += y; saa += x * x; sbb += y * y; sab += x * y;
      }
      if (n < 3) return null;
      const cov = sab / n - (sa / n) * (sb / n), va = saa / n - (sa / n) ** 2, vb = sbb / n - (sb / n) ** 2;
      return va > 0 && vb > 0 ? cov / Math.sqrt(va * vb) : null;
    }));
    Plotly.react("chCorr", [{ type: "heatmap", z: m, x: els, y: els, zmin: -1, zmax: 1, colorscale: DIVERGING,
      text: m.map((r) => r.map((v) => (v == null ? "" : v.toFixed(2)))), texttemplate: "%{text}", textfont: { size: 10, color: C.ink },
      hovertemplate: "%{y} – %{x}: r = %{z:.2f}<extra></extra>", colorbar: { title: { text: "r (log10)" }, tickfont: { color: C.ink2 }, outlinewidth: 0 } }],
      chartLayout({ title: { text: t("corr_title"), font: { size: 12 } },
        yaxis: { autorange: "reversed", color: C.ink2 }, xaxis: { color: C.ink2 } }), CFG2D);
  }
  function renderPlan(F) {
    const P = S.P, R = P.readings, vals = P.values[S.element] || [], range = colorRange();
    const tx = [], ty = [];
    for (const [h, tr] of holeTraces()) { if (!holeVisible(h)) continue; tx.push(...tr.e, null); ty.push(...tr.n, null); }
    const vis = P.holes.map((_, i) => i).filter(holeVisible);
    const traces = [{ type: "scatter", mode: "lines", x: tx, y: ty, line: { color: C.trace, width: 1.5 }, hoverinfo: "skip", showlegend: false },
      { type: "scatter", mode: "markers+text", x: vis.map((i) => P.holes[i].e), y: vis.map((i) => P.holes[i].n), text: vis.map((i) => P.holes[i].id),
        textposition: "top center", textfont: { color: vis.map((i) => (S.focus.includes(i) ? C.accent : C.ink)), size: 10 },
        marker: { symbol: "diamond", size: 8, color: vis.map((i) => (S.focus.includes(i) ? C.accent : C.ink)) }, customdata: vis,
        hovertemplate: "%{text}<extra></extra>", showlegend: false }];
    if (range && S.mode !== "collars") traces.push({ type: "scatter", mode: "markers", x: F.valid.map((i) => R.e[i]), y: F.valid.map((i) => R.n[i]),
      customdata: F.valid.map(pointCustom), hovertemplate: HOVER, showlegend: false,
      marker: { size: 6, color: F.valid.map((i) => cval(vals[i])), colorscale: COLORSCALE, cmin: range[0], cmax: range[1], showscale: true, colorbar: colorbar(range) } });
    Plotly.react("chPlan", traces, chartLayout({ title: { text: `${t("t_plan")} · ${S.element}`, font: { size: 12 } },
      xaxis: { title: { text: `${t("easting")} (m)` }, gridcolor: C.grid, color: C.ink2 },
      yaxis: { title: { text: `${t("northing")} (m)` }, gridcolor: C.grid, color: C.ink2, scaleanchor: "x", scaleratio: 1 } }), CFG2D);
    const el = $("chPlan");
    if (!el._ngmBound) {
      el._ngmBound = true;
      el.on("plotly_click", (ev) => { if (!S.P) return; const p = ev.points && ev.points[0]; if (!p) return;
        if (typeof p.customdata === "number") toggleFocus(p.customdata);
        else if (Array.isArray(p.customdata)) { S.point = p.customdata[0]; const h = S.P.readings.hole[p.customdata[0]]; if (!S.focus.includes(h)) toggleFocus(h); else renderBottom(); } });
    }
  }
  function renderQaqc() {
    const qa = S.qa || {}, sm = qa.summary || {};
    const badge = (cls, label, n) => `<span class="badge ${cls}">${esc(label)}: <b class="num">${esc(n ?? 0)}</b></span>`;
    let html = `<div class="badges">
      ${badge("good", "VALID", sm.readings_valid)} ${badge("warning", "RELATIVE_ONLY", sm.readings_relative_only)}
      ${badge("serious", "QC", sm.readings_qc)} ${badge("critical", "EXCLUDED", sm.readings_excluded)}
      <span class="badge">${esc(t("dups_removed"))}: <b class="num">${esc(sm.export_duplicates_removed ?? 0)}</b></span>
      <span class="badge">${esc(t("repeats_kept"))}: <b class="num">${esc(sm.repeat_readings ?? 0)}</b></span>
      <span class="badge">${esc(t("unit_unknown"))}: <b class="num">${esc(sm.values_unit_unknown ?? 0)}</b></span>
      <button type="button" id="btnReport">${esc(t("validation_report"))}</button></div>`;
    const ex = qa.exclusions_by_reason || {};
    html += `<div class="split"><div><h2>${esc(t("exclusions"))}</h2><table class="grid"><tr><th>${esc(t("reason"))}</th><th>n</th></tr>${Object.entries(ex)
      .map(([k, v]) => `<tr><td>${esc(k)}</td><td class="n">${esc(v)}</td></tr>`).join("") || "<tr><td>—</td><td></td></tr>"}</table>`;
    if ((qa.unit_hints || []).length) html += `<h2>${esc(t("unit_hints"))}</h2><table class="grid"><tr><th>${esc(t("file"))}</th><th>El.</th><th>ratio</th><th>${esc(t("suggest"))}</th></tr>${qa.unit_hints
      .map((h) => `<tr><td>${esc(h.file)}</td><td>${esc(h.element)}</td><td class="n">${esc(h.ratio)}</td><td>${esc(h.suggested_unit_to_confirm || "—")}</td></tr>`).join("")}</table>`;
    html += `<h2>${esc(t("issues"))}</h2><table class="grid"><tr><th></th><th>Code</th><th>${esc(t("drillhole"))}</th><th>${esc(t("source"))}</th><th>${esc(t("message"))}</th></tr>${(qa.issues || []).slice(0, 300)
      .map((i) => `<tr><td><span class="badge ${i.severity === "ERROR" ? "critical" : i.severity === "WARNING" ? "warning" : "good"}">${esc(i.severity)}</span></td><td>${esc(i.code)}</td><td>${esc(i.hole_id || "")}</td><td>${esc(i.source || "")}</td><td>${esc(i.message)}${i.count ? ` (${esc(i.count)})` : ""}</td></tr>`).join("")}</table></div>`;
    const comp = S.P.completeness || [];
    const cols = ["Hole_ID", "Area", "Has_Elevation", "Has_Azimuth", "Has_Dip", "Has_Total_Depth", "Survey_Stations", "pXRF_Readings", "Valid_Readings", "Excluded_Readings", "Trajectory_Method", "Coordinate_Mode", "Issues"];
    html += `<div><h2>${esc(t("completeness"))}</h2><table class="grid"><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>${comp
      .map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c] === true ? "✓" : r[c] === false ? "✗" : r[c])}</td>`).join("")}</tr>`).join("")}</table></div></div>`;
    $("qaqcBody").innerHTML = html;
    $("btnReport").onclick = async () => {
      const txt = await getText("api/report").catch((e) => `${t("failed")} (${e.message})`);
      showText(t("validation_report"), txt);
    };
  }
  function renderSource() {
    const P = S.P, R = P.readings, m = (S.session && S.session.model) || {}, sm = m.summary || {};
    let html = `<div class="split"><div><h2>${esc(t("source_summary"))}</h2><dl class="kv">
      <dt>${esc(t("source_folder"))}</dt><dd>${esc((m.source || {}).name)}</dd>
      <dt>${esc(t("processed_at"))}</dt><dd>${esc(m.processed_at)}</dd>
      <dt>${esc(t("files"))}</dt><dd>${esc(sm.source_files)}</dd>
      <dt>${esc(t("tables_by_kind"))}</dt><dd>${esc(Object.entries(sm.tables_by_kind || {}).map(([k, v]) => `${k}: ${v}`).join(" · "))}</dd>
      <dt>${esc(t("areas"))}</dt><dd>${esc((sm.areas || []).join(", "))}</dd>
      <dt>${esc(t("holes_3d"))}</dt><dd>${esc(sm.holes_in_3d)} / ${esc(sm.holes_collar)}</dd>
      <dt>${esc(t("readings"))}</dt><dd>${esc(sm.readings_total)} (${esc(t("valid_of"))} ${esc(sm.readings_valid)})</dd>
      <dt>${esc(t("element_values"))}</dt><dd>${esc(sm.pxrf_values)}</dd>
      <dt>${esc(t("survey_holes"))}</dt><dd>${esc(sm.survey_holes)}</dd>
      <dt>${esc(t("elements"))}</dt><dd>${esc((sm.elements || []).join(", "))}</dd></dl>
      <p class="muted small">${esc(t("live_note"))}</p></div><div>`;
    if (S.point != null) {
      const i = S.point, h = P.holes[R.hole[i]];
      const vals = P.elements.map((e) => [e.id, (P.values[e.id] || [])[i]]).filter(([, v]) => v != null);
      html += `<h2>${esc(t("selected_point"))}</h2><dl class="kv">
        <dt>${esc(t("drillhole"))}</dt><dd>${esc(h.id)}</dd><dt>${esc(t("depth"))}</dt><dd>${esc(R.depth[i])}${R.from[i] != null ? ` (${esc(R.from[i])}–${esc(R.to[i])})` : ""}</dd>
        <dt>Sample ID</dt><dd>${esc(R.sample[i])}</dd><dt>Measurement ID</dt><dd>${esc(R.mid[i])}</dd>
        <dt>${esc(t("instrument"))}</dt><dd>${esc(P.instruments[R.inst[i]])} · ${esc(P.methods[R.method[i]])} ${esc(P.beams[R.beam[i]] || "")}</dd>
        <dt>${esc(t("status"))}</dt><dd>${esc(P.statuses[R.status[i]])} ${esc(P.reasons[R.reason[i]] || "")} ${esc(R.repeat[i])}</dd>
        <dt>${esc(t("trajectory"))}</dt><dd>${esc(h.method)} · ${esc(h.mode)}</dd>
        <dt>XYZ</dt><dd class="num">${esc(R.e[i])}, ${esc(R.n[i])}, ${esc(R.z[i] ?? "—")}</dd>
        <dt>${esc(t("source"))}</dt><dd>${esc(P.sources[R.src[i]])} ${R.sheet[i] ? `[${esc(R.sheet[i])}]` : ""} row ${esc(R.row[i])}</dd>
        <dt>ppm</dt><dd>${vals.map(([e, v]) => `${esc(e)} ${esc(fmt(v))}`).join(" · ")}</dd></dl>`;
    } else html += `<div class="muted">${esc(t("click_point_hint"))}</div>`;
    const files = (S.manifest && S.manifest.discovery) || [];
    html += `</div></div><h2>${esc(t("source_files"))} (${files.length})</h2><table class="grid"><tr><th>${esc(t("file"))}</th><th>${esc(t("status"))}</th><th>${esc(t("tables"))}</th></tr>${files
      .map((f) => `<tr><td>${esc(f.path)}</td><td>${esc(f.status)}</td><td>${esc((f.tables || []).map((x) => `${x.kind}${x.sheet ? "@" + x.sheet : ""} (${x.rows})`).join(", "))}</td></tr>`).join("")}</table>`;
    $("sourceBody").innerHTML = html;
  }
  function renderBottom() {
    if (!S.P) return;
    document.querySelectorAll("#btabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === S.tab));
    document.querySelectorAll(".bpanel").forEach((p) => p.classList.toggle("active", p.id === "p-" + S.tab));
    const F = filtered();
    if (S.tab === "stats") renderStats(F);
    else if (S.tab === "profile") renderProfile(F);
    else if (S.tab === "corr") renderCorr(F);
    else if (S.tab === "plan") renderPlan(F);
    else if (S.tab === "qaqc") renderQaqc();
    else if (S.tab === "source") renderSource();
  }
  function renderAll() { if (!S.P) return; renderViewport(); renderBottom(); }
  const update = debounce(renderAll, 120);

  // ------------------------------------------------------------------ schema mapping dialog
  let MAP = null; // { schema, request } while the dialog is open (memory only)
  function sel(name, options, value, attrs) {
    return `<select data-k="${esc(name)}" ${attrs || ""}>${options.map(([v, l]) => `<option value="${esc(v)}"${String(v) === String(value ?? "") ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  }
  function openMapping(schema, request, discovery) {
    if (!schema) return;
    MAP = { schema, request: request || (S.session && S.session.request) || currentInputs() };
    const prev = MAP.request.mapping || {};
    const items = schema.items || [];
    const fieldOpts = [["", t("map_ignore_col")], ...schema.fields.map((f) => [f, f])];
    const kindOpts = [["", t("map_not_confirmed")], ...schema.kinds.map((k) => [k, t("kind_" + k)])];
    const unitOpts = [["", t("map_not_confirmed")], ...schema.units.map((u) => [u, u])];
    let html = `<p class="muted">${esc(t("map_intro"))}</p>`;
    if (!items.length) html += `<div class="notice ok">${esc(t("map_nothing"))}</div>`;
    items.forEach((it, n) => {
      const flag = it.blocking ? `<span class="badge warning">${esc(t("map_required"))}</span>` : `<span class="badge">${esc(t("map_optional"))}</span>`;
      if (it.type === "missing") {
        html += `<div class="map-item">${flag} ${esc(t("map_missing_" + it.kind))}</div>`;
      } else if (it.type === "table") {
        const prevKind = ((prev.kinds || []).find((k) => k.file === it.file && (k.sheet || "") === (it.sheet || "")) || {}).kind;
        const prevCols = ((prev.columns || []).find((c) => c.file === it.file) || {}).map || {};
        const detected = it.kind && it.kind !== "unknown" ? it.kind : "";
        html += `<div class="map-item" data-n="${n}" data-type="table">${flag} <b>${esc(it.file)}</b>${it.sheet ? ` [${esc(it.sheet)}]` : ""} · ${esc(it.rows)} ${esc(t("rows"))}
          <div class="muted small">${esc(t("map_reason_" + (it.reason || "unknown_table")))}${(it.missing || []).length ? ` — ${esc(t("map_missing_fields"))}: ${esc(it.missing.join(", "))}` : ""}</div>
          <div class="optrow"><label>${esc(t("map_table_kind"))}</label>${sel("kind", kindOpts, prevKind || detected)}</div>
          <table class="grid"><tr><th>${esc(t("map_column"))}</th><th>${esc(t("map_role"))}</th></tr>${it.columns.map((c) =>
            `<tr><td>${esc(c)}</td><td>${sel("col", fieldOpts, prevCols[c] || it.mapped[c] || "", `data-col="${esc(c)}"`)}</td></tr>`).join("")}</table>
          ${it.elements.length ? `<div class="muted small">${esc(t("map_elements_found"))}: ${esc(it.elements.join(", "))}</div>` : ""}</div>`;
      } else if (it.type === "unit") {
        const hint = Object.entries(it.hints || {}).map(([e, u]) => `${e}→${u}`).join(", ");
        const prevUnit = ((prev.units || []).find((u) => u.file === it.file) || {}).unit;
        html += `<div class="map-item" data-n="${n}" data-type="unit">${flag} <b>${esc(it.file)}</b> · ${esc(it.instrument || "")} · ${esc(it.values)} ${esc(t("values"))}
          <div class="muted small">${esc(t("elements"))}: ${esc(it.elements.join(", "))}</div>
          <div class="optrow"><label>${esc(t("map_unit"))}</label>${sel("unit", unitOpts, prevUnit)}</div>
          ${hint ? `<div class="muted small">${esc(t("map_unit_hint"))}: ${esc(hint)}</div>` : ""}</div>`;
      } else if (it.type === "xy_order") {
        html += `<div class="map-item" data-n="${n}" data-type="xy">${flag} <b>${esc(it.file)}</b> · ${esc(it.status)} (${esc(it.holes)})
          <label class="chk"><input type="checkbox" data-k="xy"${prev.xy_confirmed ? " checked" : ""}> ${esc(t("map_xy_confirm"))}</label>
          <div class="muted small">${esc(t(it.status === "SWAPPED_BY_MAGNITUDE" ? "map_xy_swapped" : "map_xy_help"))}</div></div>`;
      } else if (it.type === "dip_convention") {
        html += `<div class="map-item" data-n="${n}" data-type="dip">${flag} ${esc(t("map_dip"))}
          <div class="optrow">${sel("dip", [["", t("map_not_confirmed")], ...schema.dip_conventions.map((d) => [d, t("dip_" + d)])], prev.dip_convention)}</div></div>`;
      } else if (it.type === "crs") {
        html += `<div class="map-item" data-n="${n}" data-type="crs">${flag} CRS: ${esc(it.status)} ${esc(it.text || "")}
          <div class="optrow"><label>EPSG</label><input type="number" data-k="epsg" min="1024" value="${esc((prev.crs || {}).epsg || "")}"></div>
          <div class="muted small">${esc(t("map_crs_help"))}</div></div>`;
      }
    });
    if (discovery && discovery.length) {
      html += `<details><summary>${esc(t("source_files"))} (${discovery.length})</summary><table class="grid">${discovery
        .map((f) => `<tr><td>${esc(f.path)}</td><td>${esc(f.status)}</td><td>${esc((f.tables || []).map((x) => `${x.kind}${x.sheet ? "@" + x.sheet : ""}`).join(", "))}</td></tr>`).join("")}</table></details>`;
    }
    $("mapBody").innerHTML = html;
    $("mapModal").classList.add("open");
  }
  function collectMapping() {
    const prev = JSON.parse(JSON.stringify(MAP.request.mapping || {}));
    const items = MAP.schema.items || [];
    const out = { units: prev.units || [], columns: prev.columns || [], kinds: prev.kinds || [] };
    if (prev.xy_confirmed) out.xy_confirmed = true;
    if (prev.dip_convention) out.dip_convention = prev.dip_convention;
    if (prev.crs) out.crs = prev.crs;
    document.querySelectorAll("#mapBody .map-item[data-n]").forEach((box) => {
      const it = items[+box.dataset.n];
      const type = box.dataset.type;
      if (type === "table") {
        const kind = box.querySelector('select[data-k="kind"]').value;
        out.kinds = out.kinds.filter((k) => !(k.file === it.file && (k.sheet || "") === (it.sheet || "")));
        if (kind) out.kinds.push({ file: it.file, sheet: it.sheet || null, kind });
        const map = {};
        box.querySelectorAll('select[data-k="col"]').forEach((s) => { if (s.value && s.value !== (it.mapped[s.dataset.col] || "")) map[s.dataset.col] = s.value; });
        out.columns = out.columns.filter((c) => c.file !== it.file);
        if (Object.keys(map).length) out.columns.push({ file: it.file, map });
      } else if (type === "unit") {
        const unit = box.querySelector('select[data-k="unit"]').value;
        out.units = out.units.filter((u) => u.file !== it.file);
        if (unit) out.units.push({ file: it.file, elements: it.elements, unit });
      } else if (type === "xy") {
        if (box.querySelector('input[data-k="xy"]').checked) out.xy_confirmed = true; else delete out.xy_confirmed;
      } else if (type === "dip") {
        const v = box.querySelector('select[data-k="dip"]').value;
        if (v) out.dip_convention = v; else delete out.dip_convention;
      } else if (type === "crs") {
        const v = box.querySelector('input[data-k="epsg"]').value.trim();
        if (v) out.crs = { epsg: +v, text: `EPSG:${v}` }; else delete out.crs;
      }
    });
    return out;
  }
  async function applyMapping() {
    if (!MAP) return;
    const mapping = collectMapping();
    const req = MAP.request;
    $("mapModal").classList.remove("open");
    $("fUrl").value = req.source_url || $("fUrl").value;
    $("fHoles").value = Array.isArray(req.holes) ? req.holes.join(",") : (req.holes || "");
    $("fProject").value = req.project_name || "";
    MAP = null;
    await run("api/process", Object.assign(currentInputs(), { mapping }), false);
  }

  // ------------------------------------------------------------------ hash parameters (no data)
  function hashParams() {
    const h = location.hash.replace(/^#/, "");
    const out = {};
    h.split("&").forEach((kv) => { const [k, v] = kv.split("="); if (k) out[decodeURIComponent(k)] = decodeURIComponent(v || ""); });
    return out;
  }

  // ------------------------------------------------------------------ wiring
  function wire() {
    document.querySelectorAll(".lang button").forEach((b) => { b.onclick = () => setLang(b.dataset.lang); });
    $("srcForm").addEventListener("submit", (ev) => { ev.preventDefault(); generate(); });
    $("btnSignIn").onclick = signIn;
    $("btnSignOut").onclick = signOut;
    $("btnNew").onclick = loadNew;
    $("btnRefresh").onclick = refresh;
    $("btnClear").onclick = clearSession;
    $("btnMapping").onclick = () => openMapping(S.schema, S.session && Object.assign({}, S.session.request, { mapping: S.session.mapping }), S.manifest && S.manifest.discovery);
    $("mapApply").onclick = applyMapping;
    $("mapCancel").onclick = () => { $("mapModal").classList.remove("open"); MAP = null; };
    $("cArea").onchange = (e) => { S.area = e.target.value; renderHoleList(); update(); };
    $("hAll").onclick = () => { if (!S.P) return; S.P.holes.forEach((h, i) => { if (S.area === "" || String(h.area) === S.area) S.holes.add(i); }); renderHoleList(); update(); };
    $("hNone").onclick = () => { if (!S.P) return; S.P.holes.forEach((h, i) => { if (S.area === "" || String(h.area) === S.area) S.holes.delete(i); }); renderHoleList(); update(); };
    $("cElement").onchange = (e) => { S.element = e.target.value; setThresholdDefault(); update(); };
    $("cInst").onchange = (e) => { S.inst = e.target.value; update(); };
    $("cMethod").onchange = (e) => { S.method = e.target.value; update(); };
    for (const [id, key] of [["cDmin", "dmin"], ["cDmax", "dmax"], ["cGmin", "gmin"], ["cGmax", "gmax"], ["cThr", "thr"], ["cSecAz", "secAz"], ["cSecHalf", "secHalf"]])
      $(id).addEventListener("input", () => { S[key] = num(id); if (key === "secAz" && S.secAz == null) S.secAz = 0; if (key === "secHalf" && !S.secHalf) S.secHalf = 50; update(); });
    $("cScale").onchange = (e) => { S.scale = e.target.value; prefs.scale = S.scale; savePrefs(); update(); };
    $("cSize").oninput = (e) => { S.size = +e.target.value; prefs.size = S.size; savePrefs(); update(); };
    $("cVe").oninput = (e) => { S.ve = +e.target.value; update(); };
    for (const [id, key] of [["sValid", "valid"], ["sLod", "lod"], ["sQc", "qc"], ["sExcl", "excl"]])
      $(id).onchange = (e) => { S.show[key] = e.target.checked; update(); };
    $("cRel").onchange = (e) => { S.relative = e.target.checked; update(); };
    document.querySelectorAll("#cModes button").forEach((b) => { b.onclick = () => { S.mode = b.dataset.mode; renderAll(); }; });
    document.querySelectorAll("#btabs button").forEach((b) => { b.onclick = () => { S.tab = b.dataset.tab; renderBottom(); }; });
    document.querySelectorAll(".toolbar [data-cam]").forEach((b) => {
      b.onclick = () => {
        if (S.plotKind !== "3d") return;
        const cam = CAMERAS[b.dataset.cam === "reset" ? "iso" : b.dataset.cam];
        if (b.dataset.cam === "reset") Plotly.relayout("viewport", { "scene.camera": cam, "scene.xaxis.autorange": true, "scene.yaxis.autorange": true, "scene.zaxis.autorange": true });
        else Plotly.relayout("viewport", { "scene.camera": cam });
      };
    });
    $("btnFull").onclick = () => { const w = $("vpWrap"); (document.fullscreenElement ? document.exitFullscreen() : w.requestFullscreen()).catch(() => {}); };
    document.addEventListener("fullscreenchange", () => setTimeout(() => { if (S.plotKind) Plotly.Plots.resize("viewport"); }, 100));
    $("modalClose").onclick = () => $("modal").classList.remove("open");
  }

  async function start() {
    if (!window.Plotly) {
      document.body.insertAdjacentHTML("afterbegin", '<div class="notice error">plotly.min.js is missing (vendor/). Install the "plotly" Python package in the dashboard environment.</div>');
    }
    wire();
    applyI18n();
    let hp = hashParams();
    if (!hp.source) {
      try { const ret = sessionStorage.getItem("ngm3d.return"); sessionStorage.removeItem("ngm3d.return"); if (ret && !hp.auth_error) { history.replaceState(null, "", ret); hp = hashParams(); } }
      catch (e) { /* ignore */ }
    }
    if (hp.lang && window.NGM_I18N[hp.lang]) setLang(hp.lang);
    if (TABS.includes(hp.tab)) S.tab = hp.tab;
    await loadSession();
    renderEmpty();
    if (hp.auth_error) {
      const key = "auth_" + String(hp.auth_error).toLowerCase().replace(/[^a-z_]/g, "");
      setStatus("error", I18N[key] || t("auth_failed"));
    }
    if (S.session && S.session.model) {
      try { await loadModel(); setStatus("ok", t("restored")); } catch (e) { /* model gone */ }
    }
    if (hp.source) {
      $("fUrl").value = hp.source;
      if (hp.holes) $("fHoles").value = hp.holes;
      const same = S.session && S.session.request && S.session.request.source_url === hp.source && S.P;
      if (!same && canProcess()) await generate();
      else if (!canProcess()) setStatus("info", t("sign_in_first"), S.session && S.session.auth_mode === "oauth" ? linkButton(t("sign_in"), signIn) : null);
    }
  }
  start();
})();
