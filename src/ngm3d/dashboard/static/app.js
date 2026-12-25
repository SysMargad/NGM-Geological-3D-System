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
  const CHARTS = ["viewport", "chHist", "chBox", "chProfile", "chCorr", "chPlan", "chAssay"];
  const TABS = ["stats", "profile", "assay", "qaqc", "source", "corr", "plan", "discovery", "audit"];

  // ------------------------------------------------------------------ state (memory only)
  const prefs = Object.assign({ lang: "mn", scale: "log", size: 4 },
    JSON.parse(localStorage.getItem("ngm3d.prefs") || "{}")); // display preferences only - never data
  const S = { session: null, cfg: null, P: null, qa: null, manifest: null, schema: null,
    area: "", holes: new Set(), focus: [], slotMap: new Map(), element: null, inst: "", method: "",
    dmin: null, dmax: null, gmin: null, gmax: null, scale: prefs.scale, thr: null, size: prefs.size, ve: 1,
    mode: "points", show: { valid: true, lod: false, qc: false, excl: false }, relative: false, secAz: 0, secHalf: 50,
    vm: prefs.vm || null, mapType: prefs.mapType === "hybrid" ? "hybrid" : "satellite", // v4.9 view mode / map type
    point: null, tab: "stats", plotKind: null, busy: false, poll: null, candidate: null, lastFailure: null,
    showAll: false, labels: true, lith: true, lithOff: new Set(), ip: { info: null, blocks: {}, prop: "eta", thr: {}, opacity: 60, on: true, running: false, msg: "" }, view: "real", T: null, TR: null, AU: null, DS: null, origin: { x: 0, y: 0 },
    ter: { on: true, ov: true, ortho: true, hs: false, opacity: 100, res: 1, cutAxis: "n", cut: 50 },
    // v5.2 downhole assay bars: side (+1 right / -1 left of the 3D direction), 3D direction azimuth, bar axis,
    // full-length value (null = automatic) and length in metres (null = automatic), thickness, colour mode
    bar: { side: 1, az: 90, axis: "linear", vmax: null, len: null, thick: 4, colour: "conc", shared: true, anom: true, base: true },
    assay: { mode: "single", hole: null, az: null }, barInfo: null };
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

  // v4.9: a failed request says which endpoint, HTTP status and server error code (actionable diagnostics)
  class LoadError extends Error {
    constructor(endpoint, status, code, stage) { super(`${endpoint} HTTP ${status}${code ? ` ${code}` : ""}`); Object.assign(this, { endpoint: String(endpoint || "").replace(/^api\//, "").split("?")[0], status, code: code || "", stage: stage || "fetch" }); this.name = "LoadError"; }
  }
  async function failOf(url, r) { let code = ""; try { code = (await r.json()).error_code || ""; } catch (e) { /* not JSON */ } return new LoadError(url.replace(/^api\//, ""), r.status, code); }
  async function getJSON(url) {
    let r;
    try { r = await fetch(url, { cache: "no-store", credentials: "same-origin" }); }
    catch (e) { throw new LoadError(url.replace(/^api\//, ""), 0, "NETWORK"); }
    if (!r.ok) throw await failOf(url, r);
    return r.json();
  }
  const amin = (a) => { let m = Infinity; for (const v of a) if (v != null && v < m) m = v; return m; }; // no spread: large arrays
  const amax = (a) => { let m = -Infinity; for (const v of a) if (v != null && v > m) m = v; return m; };
  async function getText(url) {
    const r = await fetch(url, { cache: "no-store", credentials: "same-origin" });
    if (!r.ok) throw new Error(`${r.status}`);
    return r.text();
  }
  async function getGzJSON(url) {
    let r;
    try { r = await fetch(url, { cache: "no-store", credentials: "same-origin" }); }
    catch (e) { throw new LoadError(url.replace(/^api\//, ""), 0, "NETWORK"); }
    if (!r.ok) throw await failOf(url, r);
    try {
      const buf = await r.arrayBuffer();
      const bytes = new Uint8Array(buf);
      if (bytes[0] === 0x1f && bytes[1] === 0x8b) {
        const stream = new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"));
        return JSON.parse(await new Response(stream).text());
      }
      return JSON.parse(new TextDecoder().decode(bytes)); // a proxy already decoded it
    } catch (e) { throw new LoadError(url.replace(/^api\//, ""), r.status, `DECODE_${e.name || "ERROR"}`, "decode"); }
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
    renderAuth(); renderMappingButton(); if (S.P) { renderInfo(); renderAll(); renderGmNotice(); renderGmGroup(); } else renderEmpty();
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
  function renderProgress(p) {
    if (p && p.early) { S.lastEarly = p.early; renderEarly(p.early, p.pending_crs); }
    if (!p || !p.running) return;
    const rs = p.run_stages;
    renderSteps(rs);
    if (rs && rs.stages) { // v5.2: share of the eight stages that have ended (a running stage counts half)
      const fin = rs.stages.filter((x) => RUN_FINAL.includes(x.state)).length, run = rs.stages.filter((x) => x.state === "RUNNING").length;
      $("progressBar").style.width = `${Math.min(99, Math.round(((fin + 0.5 * run) / rs.stages.length) * 100))}%`;
    }
    const a = p.auto || {};
    const batch = a.enabled && a.batches ? ` · ${t("auto_batch")} ${a.batches}${a.files_waiting ? `, ${t("auto_waiting")} ${a.files_waiting}` : ""}` : "";
    const cur = rs && rs.current ? `${t("rsg_" + rs.current)} — ` : "";
    const label = `${cur}${tr("st_" + p.stage, p.stage)}${p.detail ? ` (${p.detail})` : ""}${batch}`;
    $("vpLoadingText").textContent = label;
    setStatus("busy", p.phase === "drillholes" || p.phase === "partial" ? `${t("drillholes_ready")} ${label}` : `${t("processing")}: ${label}`);
  }
  // v5.2: the eight stages of one Generate exactly as the backend's stage tracker reports them (p.run_stages
  // while running, the job result's run_stages at the end). Nothing is mapped or decided here: the state, the
  // current operation, files, batch, duration and the reason of every stage come from the server.
  const RUN_STAGES = ["discovery", "collars", "dem", "ortho", "geometry", "pxrf", "unified", "validation"];
  const RUN_FINAL = ["COMPLETED", "PARTIAL", "BLOCKED", "FAILED", "SKIPPED"];
  const STAGE_CLASS = { PENDING: "pending", RUNNING: "active", COMPLETED: "done", PARTIAL: "warn", BLOCKED: "fail", FAILED: "fail", SKIPPED: "skip" };
  function fmtSecs(v) {
    const n = Math.max(0, Math.round(Number(v) || 0));
    return n >= 60 ? `${Math.floor(n / 60)} min ${String(n % 60).padStart(2, "0")} s` : `${n} s`;
  }
  function renderSteps(rs) {
    const box = $("runSteps");
    if (!rs || !Array.isArray(rs.stages)) { if (rs === null) box.hidden = true; return; }
    S.runStages = rs;
    const conc = rs.concurrent || [];
    const by = {};
    rs.stages.forEach((x) => { by[x.key] = x; });
    const items = RUN_STAGES.map((k, i) => {
      const x = by[k] || { state: "PENDING" };
      const bits = [];
      if (x.state === "RUNNING" && x.step) bits.push(`${tr("st_" + x.step, x.step)}${x.detail ? ` (${x.detail})` : ""}`);
      if (x.files_total) bits.push(`${t("prog_files")} ${x.files_done || 0}/${x.files_total}${x.files_total > (x.files_done || 0) ? ` (${t("prog_remaining")} ${x.files_total - (x.files_done || 0)})` : ""}`);
      if (x.batch && rs.batch > 1) bits.push(`${t("auto_batch")} ${x.batch}`);
      if (x.seconds) bits.push(fmtSecs(x.seconds));
      const why = x.state !== "COMPLETED" && x.state !== "RUNNING" ? (x.reason || "") : "";
      const state = tr("rss_" + String(x.state).toLowerCase(), x.state);
      const full = [`${i + 1}. ${t("rsg_" + k)}`, state, ...bits, why].filter(Boolean).join(" · ");
      return `<li class="rs ${STAGE_CLASS[x.state] || "pending"}${conc.includes(k) ? " conc" : ""}" data-stage="${esc(k)}" data-state="${esc(x.state)}" title="${esc(full)}">`
        + `<span class="rs-n">${i + 1}</span><span class="rs-l">${esc(t("rsg_" + k))}</span>`
        + `<span class="rs-m"><span class="rs-s">${esc(state)}</span>${bits.length ? ` · ${esc(bits.join(" · "))}` : ""}</span>`
        + (why ? `<span class="rs-r">${esc(why)}</span>` : "") + "</li>";
    });
    const nWhy = rs.stages.filter((x) => x.state !== "COMPLETED" && x.state !== "RUNNING" && x.reason).length;
    const foot = [`${t("prog_elapsed")} ${fmtSecs(rs.elapsed_s)}`];
    if (conc.length > 1) foot.push(`${t("prog_concurrent")}: ${conc.map((k) => t("rsg_" + k)).join(" + ")}`);
    if (rs.batch > 1) foot.push(`${t("auto_batch")} ${rs.batch}`);
    const mem = rs.memory || {};
    if (mem.used_mb != null) foot.push(`${t("prog_memory")} ${Math.round(mem.used_mb)} MB${mem.peak_mb != null ? ` (${t("prog_peak")} ${Math.round(mem.peak_mb)} MB)` : ""}`);
    if ((rs.errors || []).length) foot.push(`${t("prog_errors")}: ${rs.errors.map((e) => `${t("rsg_" + e.stage)} — ${e.reason}`).join("; ")}`);
    if (!rs.finished) foot.push(t("prog_not_final"));
    const more = nWhy ? `<button type="button" class="link rs-more">${esc(t(S.stepsOpen ? "prog_less" : "prog_reasons"))} (${nWhy})</button> ` : "";
    setHtml(box, items.join("") + `<li class="rs-foot">${more}${esc(foot.join(" · "))}</li>`);
    box.classList.toggle("open", !!S.stepsOpen);
    const mb = box.querySelector(".rs-more");
    if (mb) mb.onclick = () => { S.stepsOpen = !S.stepsOpen; renderSteps(S.runStages); };
    box.hidden = false;
  }
  async function pollProgress() {
    try { renderProgress(await getJSON("api/progress")); } catch (e) { /* transient */ }
  }
  function setBusy(on, poll) {
    S.busy = on;
    ["btnGenerate", "btnRefresh", "btnClear", "btnNew", "mapApply"].forEach((id) => { $(id).disabled = on; });
    $("btnCancel").hidden = !on;
    if (on) $("btnContinue").hidden = true;
    showProgress(on);
    if (on && poll !== false) { S.poll = setInterval(pollProgress, 700); pollProgress(); }
    else if (S.poll) { clearInterval(S.poll); S.poll = null; }
  }

  // ------------------------------------------------------------------ session / auth
  async function loadSession() {
    try { S.session = await getJSON("api/session"); }
    catch (e) { S.session = null; setStatus("error", t("server_unreachable")); }
    renderAuth();
    if (S.session) { setTiming(S.session.timing); renderServer(S.session.server); startKeepAlive(); }
    return S.session;
  }

  // v4.7 session lifetime: remaining time, a warning before the end, a keep-alive heartbeat that
  // never renews the idle timeout, and activity pings (the user working in the page renews it).
  // Nothing about the model is kept in the browser.
  function setTiming(tm) {
    S.timing = tm ? Object.assign({}, tm, { at: Date.now() }) : null;
    renderTiming();
  }
  function timeLeft() {
    const tm = S.timing;
    return tm ? Math.max(0, tm.expires_in_s - Math.round((Date.now() - tm.at) / 1000)) : null;
  }
  const mins = (sec) => (sec >= 3600 ? `${Math.floor(sec / 3600)} ${t("u_h")} ${Math.floor((sec % 3600) / 60)} ${t("u_min")}` : `${Math.max(0, Math.ceil(sec / 60))} ${t("u_min")}`);
  function renderTiming() {
    const box = $("sessionTimer"), warn = $("sessionWarn");
    const left = timeLeft(), tm = S.timing;
    const on = left != null && S.session && S.session.authenticated && !S.session.demo;
    box.hidden = !on;
    warn.hidden = true;
    if (!on) return;
    box.textContent = `${t("session_left")}: ${mins(left)}`;
    if (left <= (tm.warn_before_s || 600) && !(S.busy)) {
      warn.hidden = false;
      warn.textContent = `${t(tm.ends_by === "MAX_LIFETIME" ? "session_warn_max" : "session_warn_idle")} ${mins(left)}. `;
      warn.appendChild(tm.ends_by === "MAX_LIFETIME" ? linkButton(t("session_resign"), signIn) : linkButton(t("session_stay"), () => activity(true)));
    }
  }
  let lastActivity = 0, activeSince = 0;
  async function activity(force) {
    if (!(S.session && S.session.authenticated)) return;
    const now = Date.now();
    if (!force && (now - lastActivity < 60000 || activeSince <= lastActivity)) return;
    lastActivity = now;
    try { const r = await apiPost("api/activity", {}); if (r.status === 200 && r.data.timing) setTiming(r.data.timing); } catch (e) { /* next heartbeat */ }
  }
  function startKeepAlive() {
    if (S.keepAlive) return;
    ["pointerdown", "keydown", "wheel"].forEach((ev) => document.addEventListener(ev, () => { activeSince = Date.now(); activity(false); }, { passive: true }));
    S.keepAlive = setInterval(heartbeat, Math.max(60, ((S.session && S.session.timing && S.session.timing.heartbeat_s) || 240)) * 1000);
    S.tick = setInterval(renderTiming, 30000);
  }
  // v4.8: this server process (boot ID) and its memory state - numbers only. A restart shows a new boot
  // ID; a refused / stopped job because of memory is reported separately (the server keeps running).
  function renderServer(server) {
    const box = $("serverInfo");
    if (!server || !server.boot_id) { box.hidden = true; return; }
    const m = server.memory || {};
    const st = m.state || "NOT_MEASURED";
    box.hidden = false;
    box.textContent = `${t("srv_boot")} ${server.boot_id}` + (m.used_mb != null
      ? ` · ${t("srv_memory")} ${Math.round(m.used_mb)}/${m.container_limit_mb ? Math.round(m.container_limit_mb) : "?"} MB (${tr("srv_mem_state_" + st.toLowerCase(), st)})` : "");
    box.classList.toggle("warn-text", st === "SOFT_LIMIT" || st === "HARD_LIMIT");
    if (S.bootId && S.bootId !== server.boot_id) S.restartSeen = true;
    S.bootId = server.boot_id;
  }
  async function heartbeat() {
    if (!(S.session && S.session.authenticated)) return; // nothing to keep: the instance may sleep
    let h;
    try { h = await getJSON("api/heartbeat"); } catch (e) { return; }
    renderServer(h.server);
    if (h.alive) { setTiming(h.timing); return; }
    S.session.authenticated = false;
    showSessionLost(h.session_lost, h.server);
    await loadSession();
  }
  // why the session behind this browser's cookie no longer exists - exactly as the server knows it
  function showSessionLost(lost, server) {
    if (!lost) return;
    const r = String(lost.reason || "");
    let msg = tr("lost_" + r.toLowerCase(), t("lost_unknown_to_this_server"));
    if (r === "UNKNOWN_TO_THIS_SERVER" && server && server.started_at) msg += ` ${t("lost_server_started")} ${new Date(server.started_at).toLocaleString()}.`;
    if (r === "UNKNOWN_TO_THIS_SERVER" && server && server.boot_id) msg += ` ${t("lost_boot")} ${server.boot_id}.`;
    if (S.P) resetView();
    setStatus("warn", `${msg} ${t("lost_no_persistence")}`, S.session && S.session.auth_mode === "oauth" ? linkButton(t("sign_in"), signIn) : null);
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
      document.querySelectorAll('input[name="ds"]').forEach((c) => { c.checked = (req.datasets || []).includes(c.value); });
    }
    renderContinue();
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
    const datasets = [...document.querySelectorAll('input[name="ds"]:checked')].map((c) => c.value);
    return { source_url: $("fUrl").value.trim(), holes: $("fHoles").value.trim(), project_name: $("fProject").value.trim(),
      datasets: datasets.length ? datasets : null };
  }
  // Continue processing (v4.5): the selected files the last run did not reach, read in this session
  // without repeating the files already read
  async function continueRun() {
    if (S.busy) return;
    setStatus("busy", t("continue_running"));
    await run("api/continue", {}, "continue");
  }
  function renderContinue() {
    const m = (S.session && S.session.model) || {};
    const n = (S.session && S.session.pending_files_waiting) || m.files_waiting || 0;
    $("btnContinue").hidden = !(n > 0) || S.busy;
    $("btnContinue").title = n > 0 ? `${n} ${t("continue_hint")}` : "";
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
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  // Processing runs as a background job on the server: the page polls its stage, draws the
  // drillhole model as soon as it exists (terrain is still being read) and then collects the
  // final answer. Losing contact (e.g. the server restarted after running out of memory) is
  // reported as such - never shown as success.
  async function run(path, body, isRefresh) {
    if (S.busy) return;
    setBusy(true, false);
    if (isRefresh === "terrain" || isRefresh === "continue" || isRefresh === "crs") showProgress(false); // the model stays usable meanwhile
    setStatus("busy", t(isRefresh === "terrain" ? "terrain_running" : isRefresh === "continue" ? "continue_running" : isRefresh === "crs" ? "crs_running" : "processing"));
    let res;
    try {
      res = await apiPost(path, Object.assign({}, body, { async: true }));
      if (res.status === 202 && res.data && res.data.job_id) res = await waitForJob(res.data.job_id, isRefresh);
    } catch (e) { res = { status: 0, data: { message: t("server_unreachable") } }; }
    await finishRun(res, isRefresh);
  }
  async function follow(jobId) { // a job that was running when the page was (re)loaded
    if (S.busy) return;
    setBusy(true, false);
    setStatus("busy", t("processing"));
    let res;
    try { res = await waitForJob(jobId, true); }
    catch (e) { res = { status: 0, data: { message: t("server_unreachable") } }; }
    await finishRun(res, false);
  }
  async function waitForJob(jobId, isRefresh) {
    let shown = 0, misses = 0;
    const lost = { status: 0, data: { error_code: "JOB_LOST", message: t("job_lost") } };
    for (;;) {
      await sleep(800);
      let p;
      try { p = await getJSON("api/progress"); misses = 0; }
      catch (e) {
        if (e.status === 401) return { status: 401, data: { error_code: "NOT_SIGNED_IN", message: t("sign_in_first") } };
        if (++misses >= 45) return lost; // about half a minute without an answer
        continue;
      }
      const j = p.job;
      if (!j || j.id !== jobId) return lost;
      if (j.state === "done") {
        try { const r = await getJSON("api/job"); return { status: r.http_status || 500, data: r.result || {} }; }
        catch (e) { return lost; }
      }
      renderProgress(p);
      if ((p.phase === "drillholes" || p.phase === "partial") && p.model_version && p.model_version !== shown) {
        shown = p.model_version;
        try {
          await loadSession();
          if (!isRefresh) S.tab = "discovery";
          await loadModel(); // the drillhole + pXRF model; the overlay stays hidden while terrain is read
          renderProgress(p);
        } catch (e) { /* the final answer loads the model again */ }
      }
    }
  }
  async function finishRun(res, isRefresh) {
    setBusy(false);
    const d = res.data || {};
    if (d.ok && typeof d.applied === "string" && d.applied.startsWith("PENDING")) { // a CRS kept for the next import:
      await loadSession(); renderGmGroup(); // nothing was rebuilt - never reported as applied to the model
      setStatus("warn", d.message || t("crs_pending_regenerate"));
      return;
    }
    if (d.ok) {
      await loadSession();
      if (!isRefresh) S.tab = "discovery"; // show what the run discovered first
      let loaded = true;
      try { await loadModel(); }
      catch (e) { loaded = false; await modelLoadFailed(e); }
      // v4.9: a CRS confirmed while this run was building the model is applied now (rebuild from session
      // memory) - never left "accepted" while the model shows CRS UNKNOWN; also when drawing failed
      const cp = d.crs_pending;
      if (cp && cp.epsg && cp.rebuild) { await run("api/crs", { crs_epsg: cp.epsg }, "crs"); return; }
      if (cp && cp.epsg && !cp.rebuild) { setStatus("warn", `${t("crs_pending_regenerate")} EPSG:${cp.epsg}`); return; }
      if (!loaded) return;
      if (S.P && ((S.P.dataset || {}).crs || {}).epsg) $("earlyBox").hidden = true;
      const note = isRefresh === "terrain" ? t("terrain_done") : isRefresh === "continue" ? t("continue_done") : isRefresh === "crs" ? t("crs_done")
        : isRefresh ? (d.source_unchanged ? t("refreshed_unchanged") : t("refreshed")) : t("generated");
      const au = d.auto || null;
      const sm = (d.model && d.model.summary) || {};
      const partial = String(sm.run_status || "").startsWith("PARTIAL") || !!(au && au.stopped);
      let dg = d.diagnostic && d.diagnostic.terrain ? linkButton(t("diag_btn"), () => showHtml(t("diag_title"), diagHtml(d.diagnostic.terrain))) : null;
      let extra = "";
      if (au) { // v5.0: what the one Generate did, and why it ended where it did
        extra = ` ${t("auto_summary")}: ${au.steps.length} ${t("auto_steps")}, ${au.batches} ${t("auto_batches")}${au.terrain_retries ? `, ${t("auto_terrain_retry")}` : ""}${au.crs_steps ? `, ${t("auto_crs_applied")}` : ""}.`;
        if (au.stopped) extra += ` ${tr("auto_stop_" + String(au.stopped.reason || "").toLowerCase(), au.stopped.reason)}${au.stopped.message ? ` (${au.stopped.message})` : ""}`;
        if (au.stopped && au.files_waiting > 0) dg = linkButton(`${t("btn_continue")} (${au.files_waiting})`, continueRun);
      }
      setStatus(partial ? "warn" : "ok", `${note} ${d.message || ""}${extra}`, dg);
      renderSteps(d.run_stages || sm.run_stages || null);
      S.candidate = null;
      if ((S.schema && S.schema.needs_confirmation)) renderMappingButton();
      const pc = S.session && S.session.pending_crs, mm = S.session && S.session.model;
      if (pc && pc.epsg && mm && mm.rebuild && !(mm.crs && mm.crs.epsg === pc.epsg)) { // confirmed after the run: apply it now
        await run("api/crs", { crs_epsg: pc.epsg }, "crs");
      }
      return;
    }
    await loadSession();
    renderSteps(d.run_stages || null);
    handleFailure(res.status, d);
  }
  function handleFailure(status, d) {
    const kept = S.P ? ` ${t("previous_kept")}` : "";
    if (!S.P && (d.discovery_steps || d.audit)) { // no model: still show what was discovered and why
      S.DS = d.discovery_steps || null; S.TR = d.terrain_report || null;
      S.AU = d.audit ? { summary: (d.candidate && d.candidate.summary) || {}, holes: d.audit } : null;
      S.tab = "discovery"; renderHoleSummary(); renderBottom();
    }
    const code = d.error_code || "";
    let diag = d.discovery_steps && (d.discovery_steps.access_issues || []).length
      ? linkButton(t("access_diag_btn"), () => showHtml(t("access_title"), accessHtml(d.discovery_steps, true))) : null;
    if (diag && S.session && !S.session.demo) { // a Google Drive outcome: the connection test is one click away
      const both = document.createElement("span"); both.appendChild(diag); both.appendChild(linkButton(t("drive_test"), driveTest)); diag = both;
    }
    if (status === 401) {
      setStatus("error", `${d.message || t("sign_in_first")}${kept}`, S.session && S.session.auth_mode === "oauth" ? linkButton(t("sign_in"), signIn) : diag);
    } else if (code === "ACCESS_DENIED" || code === "NOT_FOUND" || code === "SHARED_DRIVE_ACCESS") {
      setStatus("error", `${d.message}${kept}`, diag || linkButton(t("access_help_btn"), () => showText(t("access_help_title"), t("access_help"))));
    } else if (diag) { // any other Google Drive outcome: the exact status, reason and resolution
      setStatus(status === 429 ? "warn" : "error", `${d.message || t("failed")}${kept}`, diag);
    } else if (code === "NEEDS_MAPPING") {
      S.candidate = d;
      setStatus("warn", `${d.message}${kept}`, linkButton(t("open_mapping"), () => openMapping(d.schema, d.candidate.request, d.discovery)));
      openMapping(d.schema, d.candidate.request, d.discovery);
    } else if (code === "MEMORY_BUDGET") { // v4.8: not started / stopped to keep the server alive (no restart)
      if (d.memory && S.session && S.session.server) renderServer(Object.assign({}, S.session.server, { memory: d.memory }));
      setStatus("warn", `${t("memory_budget_title")} ${d.message || ""}${kept}`, null);
    } else if (code === "READ_INCOMPLETE" && d.files_waiting > 0) { // read stage stopped before a model existed
      S.lastFailure = d;
      setStatus("warn", `${d.message}${kept}`, linkButton(t("btn_continue"), continueRun));
    } else if (code === "NO_MODEL" || code === "NO_HOLES_MATCH_FILTER" || code === "EMPTY_SOURCE") {
      S.lastFailure = d;
      setStatus("error", `${d.message}${kept}`, d.report ? linkButton(t("view_findings"), () => showText(t("validation_report"), d.report)) : null);
    } else {
      const dg = d.diagnostic && d.diagnostic.id && d.diagnostic.category !== "ok"
        ? linkButton(t("diag_btn"), () => showHtml(t("diag_title"), diagHtml(d.diagnostic))) : null;
      setStatus(status === 409 || status === 429 ? "warn" : "error", `${d.message || d.error || t("failed")}${kept}`, dg);
    }
  }
  // Diagnostic report of a failed (or partly failed) run: what failed, where, and what to do. The
  // code location is only in the server log, under the same diagnostic ID.
  function diagHtml(dg) {
    if (!dg || !dg.id) return "";
    const stage = (k) => (k ? `${tr("st_" + k, k)} (${k})` : "—");
    const rows = [
      ["diag_id", dg.id], ["diag_category", tr("dcat_" + (dg.category || ""), dg.category || "—")],
      ["diag_stage", stage(dg.stage)], ["diag_last_ok", stage(dg.last_ok)],
      ["diag_exception", dg.exception_type || dg.code || "—"], ["diag_item", dg.item || "—"],
      ["diag_files", `${dg.files_read ?? "—"} / ${dg.files_listed ?? "—"}`],
      ["diag_time", dg.seconds != null ? `${dg.seconds} s` : "—"],
      ["diag_memory", dg.rss_mb != null || dg.container_mb != null ? `${dg.rss_mb ?? "—"} MB (${t("diag_peak")} ${dg.peak_rss_mb ?? "—"} MB)` + (dg.container_mb != null ? ` · container ${dg.container_mb} MB (${t("diag_peak")} ${dg.container_peak_mb ?? "—"} / ${dg.container_limit_mb ?? "—"} MB)` : "") : "—"],
      ["diag_message", dg.message || "—"],
      ["diag_resolution", tr("dres_" + (dg.category || ""), dg.resolution || "—")]];
    if (dg.drive_request) rows.push(["diag_drive_request", `${reqText(dg.drive_request)} — ${errText(dg.drive_request)}`]);
    if ((dg.drive_strategies_tried || []).length) rows.push(["diag_drive_strategies", dg.drive_strategies_tried.map((m) => `${m.mode}: ${m.http_status ?? "—"} ${m.reason || ""}`.trim()).join(" · ")]);
    if (dg.drive_requests != null) rows.push(["diag_drive_counts", `${dg.drive_requests} / ${dg.drive_backend_errors ?? 0}${dg.drive_circuit_open ? ` · ${t("sc_circuit")}` : ""}`]);
    let html = `<table class="grid diag">${rows.map(([k, v]) => `<tr><th>${esc(t(k))}</th><td>${esc(v)}</td></tr>`).join("")}</table>`;
    html += `<p class="muted small">${esc(t("diag_note"))}</p>`;
    if (dg.terrain) html += `<h4>${esc(t("diag_terrain"))}</h4>${diagHtml(dg.terrain)}`;
    if ((dg.stages || []).length) html += `<h4>${esc(t("stages_title"))}</h4>${stagesHtml(dg.stages)}`;
    return html;
  }
  // Per-stage performance (A-G): where the time went - Drive requests, retry/throttle waits,
  // processing - and what each stage read. Counts only.
  const STG_CLASS = { DONE: "good", PARTIAL_TIME_BUDGET: "warning", SKIPPED_TIME_BUDGET: "warning", FAILED: "critical", CANCELLED: "warning",
    BLOCKED: "critical", SKIPPED: "" };
  function stagesHtml(stages) {
    const n = (v, d) => (v == null ? "—" : Number(v).toFixed(d == null ? 0 : d));
    let html = `<table class="grid stages"><tr><th>${esc(t("stg_stage"))}</th><th>${esc(t("stg_status"))}</th><th>${esc(t("stg_seconds"))}</th>
      <th>${esc(t("stg_api"))}</th><th>${esc(t("stg_waits"))}</th><th>${esc(t("stg_compute"))}</th><th>${esc(t("stg_requests"))}</th>
      <th>${esc(t("stg_folders"))}</th><th>${esc(t("stg_files"))}</th><th>${esc(t("stg_downloads"))}</th><th>${esc(t("stg_mb"))}</th><th>${esc(t("stg_peak"))}</th></tr>`;
    for (const p of stages) {
      html += `<tr><td>${esc(tr("stg_" + String(p.key || "").toLowerCase(), p.name || p.key))}</td>
        <td><span class="badge ${STG_CLASS[p.status] || ""}">${esc(tr("sts_" + String(p.status || "").toLowerCase(), p.status))}</span>${p.reason ? `<div class="muted small">${esc(p.reason)}</div>` : ""}</td>
        <td class="n">${esc(n(p.seconds, 1))}</td><td class="n">${esc(n(p.api_s, 1))}</td>
        <td class="n">${esc(n((p.retry_wait_s || 0) + (p.throttle_wait_s || 0), 1))}${p.retries ? ` <span class="muted small">(${esc(p.retries)}×)</span>` : ""}</td>
        <td class="n">${esc(n(p.compute_s, 1))}</td><td class="n">${esc(n(p.requests))}</td><td class="n">${esc(n(p.folders))}</td>
        <td class="n">${esc(n(p.files))}</td><td class="n">${esc(n(p.downloads))}</td><td class="n">${esc(n((p.bytes || 0) / 1048576, 1))}</td>
        <td class="n">${esc(n(p.peak_rss_mb))}</td></tr>`;
    }
    html += `</table><p class="muted small">${esc(t("stages_note"))}</p>`;
    const b = (stages.find((p) => p.key === "B") || {}).breakdown_s;
    if (b && Object.keys(b).length) {
      const keys = ["download", "open_workbook", "sheet_rows", "header_detection", "classification", "normalisation",
        "qaqc_dedupe", "coordinates", "serialisation"].filter((k) => b[k] != null);
      html += `<h4>${esc(t("b_breakdown"))}</h4><table class="grid stages"><tr>${keys.map((k) => `<th>${esc(tr("bk_" + k, k))}</th>`).join("")}</tr>
        <tr>${keys.map((k) => `<td class="n">${esc(n(b[k], 1))}</td>`).join("")}</tr></table>`;
    }
    return html;
  }
  // Source datasets (v4.5): what the model read by default and what it listed but did not read
  function datasetsHtml(D) {
    const P = D && D.provenance;
    if (!P) return "";
    const cnt = P.files_by_dataset || {};
    let html = `<h3>${esc(t("datasets_title"))}</h3><p class="muted small">${esc(t("datasets_note"))}</p><ul>`;
    for (const k of ["actual", "actual_earlier", "planned", "historical", "derived", "review"]) {
      if (!cnt[k]) continue;
      html += `<li>${esc(tr("dset_" + k, k))}: <b class="num">${esc(cnt[k])}</b>${k === "actual" && P.latest_year ? ` · ${esc(t("latest_year"))} ${esc(P.latest_year)}` : ""}</li>`;
    }
    if ((P.equivalent_exports || []).length) html += `<li>${esc(t("dset_equivalent_exports"))}: <b class="num">${esc(P.equivalent_exports.length)}</b></li>`;
    html += "</ul>";
    for (const [k, arr] of Object.entries(P.excluded || {})) {
      html += `<details><summary>${esc(tr("dset_" + k, k))} (${arr.length})</summary><table class="grid"><tr><th>${esc(t("file"))}</th><th>${esc(t("status"))}</th></tr>${
        arr.map((f) => `<tr><td>${driveLink(f)}<span class="muted small"> ${esc(f.path || "")}</span></td><td>${esc(f.status)}<div class="muted small">${esc(f.reason || "")}</div></td></tr>`).join("")}</table></details>`;
    }
    return html;
  }
  function planHtml(D) {
    const P = (D && D.plan) || {};
    if (!P.mode) return "";
    const TL = D.terrain_listing || {};
    const list = (title, arr) => (arr && arr.length ? `<details><summary>${esc(title)} (${arr.length})</summary><ul>${arr.slice(0, 300).map((x) => `<li>${esc(x || "/")}</li>`).join("")}</ul></details>` : "");
    return `<h3>${esc(t("ds_plan"))}</h3><p>${esc(t("plan_mode_" + P.mode))}</p>`
      + list(t("plan_drilling"), P.drilling_folders) + list(t("plan_terrain"), P.terrain_folders)
      + list(t("plan_other"), P.other_topics) + list(t("plan_unscanned"), P.unscanned_folders)
      + list(t("plan_unlisted"), (D.unlisted_paths || []).concat(TL.unlisted_paths || []))
      + list(t("plan_photo"), TL.photo_folders);
  }
  // ------------------------------------------------------------------ Google Drive connection test
  // Six independent minimal steps on the server (POST api/drive-test); the page shows which
  // request fails. Request shapes carry parameter names and sizes only, never IDs or values.
  function reqText(q) {
    if (!q || !q.method) return "—";
    return [q.method, q.strategy ? `${t("dt_strategy")} ${q.strategy}` : "", q.corpus ? `corpora=${q.corpus}` : "",
      q.page_size ? `pageSize=${q.page_size}` : "", q.q_parents ? `${t("dt_parents")} ${q.q_parents}` : "",
      q.field_count ? `${t("dt_fields")} ${q.field_count}` : "",
      q.attempt ? `${t("a_attempt")} ${q.attempt}/${q.max_attempts ?? "—"}` : "", q.ms != null && q.attempt ? `${q.ms} ms` : "",
      q.fallback ? `→ ${t("a_fallback")} ${q.fallback}` : ""].filter(Boolean).join(" · ");
  }
  function errText(e) {
    if (!e || (e.http_status == null && !e.reason && !e.code)) return "";
    return `HTTP ${e.http_status ?? "—"}${e.reason ? ` · ${e.reason}` : ""}${e.message ? ` — ${e.message}` : ""}`
      + (e.request_id ? ` (${t("a_request_id")}: ${e.request_id})` : "");
  }
  const DT_CLASS = { OK: "good", WARNING: "warning", FAILED: "critical", SKIPPED: "" };
  function driveTestHtml(d) {
    const badge = (s) => `<span class="badge ${DT_CLASS[s] || ""}">${esc(tr("dtr_" + String(s || "").toLowerCase(), s))}</span>`;
    const c = d.conclusion || {};
    const cell = (x) => `<td>${x.index ?? ""}</td><td>${x.label}</td><td>${badge(x.status)}</td><td class="small">${esc(reqText(x.request))}</td>
      <td class="small">${esc(errText(x.error))}</td><td class="n">${x.ms != null ? `${esc(x.ms)} ms` : "—"}</td><td class="small">${esc(x.detail || "")}</td>`;
    let html = `<p class="${d.ok ? "" : "warn"}"><b>${esc(tr("dtc_" + String(c.code || "").toLowerCase(), c.message || ""))}</b></p>
      <table class="grid dtest"><tr><th>#</th><th>${esc(t("dt_step"))}</th><th>${esc(t("dt_result"))}</th><th>${esc(t("dt_request"))}</th>
      <th>${esc(t("dt_http"))}</th><th>${esc(t("dt_time"))}</th><th>${esc(t("dt_detail"))}</th></tr>`;
    (d.steps || []).forEach((s, i) => {
      html += `<tr>${cell({ ...s, index: i + 1, label: esc(tr("dts_" + s.key, s.key)) })}</tr>`;
      for (const v of s.variants || []) {
        const items = v.items != null ? `${v.items} ${t("dt_items")}${v.more_pages ? " +" : ""}` : v.detail || "";
        html += `<tr class="variant">${cell({ ...v, label: `↳ ${esc(tr("dtv_" + v.variant, v.variant))}`, detail: items })}</tr>`;
      }
    });
    html += `</table><p class="muted small">${esc(t("diag_id"))}: <b>${esc(d.diagnostic_id || "—")}</b> · ${esc(d.seconds ?? "—")} s. ${esc(t("drive_test_note"))}</p>`;
    return html;
  }
  async function driveTest() {
    const url = $("fUrl").value.trim();
    if (!url) { setStatus("error", t("enter_url")); $("fUrl").focus(); return; }
    if (!canProcess()) { setStatus("error", t("sign_in_first"), S.session && S.session.auth_mode === "oauth" ? linkButton(t("sign_in"), signIn) : null); return; }
    if (S.testing) return;
    S.testing = true; $("btnDriveTest").disabled = true;
    if (!S.busy) setStatus("busy", t("drive_test_running"));
    let r;
    try { r = await apiPost("api/drive-test", { source_url: url }); } catch (e) { r = { status: 0, data: {} }; }
    S.testing = false; $("btnDriveTest").disabled = false;
    const d = r.data || {};
    if (r.status === 200 && d.steps) {
      const c = d.conclusion || {};
      const show = () => showHtml(t("drive_test_title"), driveTestHtml(d));
      if (!S.busy) setStatus(c.code === "ALL_OK" ? "ok" : d.ok ? "warn" : "error",
        `${t("drive_test_done")}: ${tr("dtc_" + String(c.code || "").toLowerCase(), c.message || "")}`, linkButton(t("drive_test_show"), show));
      show();
    } else if (r.status === 401) {
      await loadSession();
      setStatus("error", d.message || t("sign_in_first"), S.session && S.session.auth_mode === "oauth" ? linkButton(t("sign_in"), signIn) : null);
    } else if (!S.busy) setStatus("error", d.message || d.error || (r.status ? `${t("failed")} (HTTP ${r.status})` : t("server_unreachable")));
  }
  async function cancelRun() {
    const r = await apiPost("api/cancel", {});
    if (r.status === 200) setStatus("warn", t("cancelling"));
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
    $("modalTitle").textContent = title; $("modalBody").textContent = text;
    $("modalBody").hidden = false; $("modalHtml").hidden = true; $("modalHtml").innerHTML = "";
    $("modal").classList.add("open");
  }
  function showHtml(title, html) { // html built with esc() only
    $("modalTitle").textContent = title; $("modalBody").textContent = ""; $("modalBody").hidden = true;
    $("modalHtml").innerHTML = html; $("modalHtml").hidden = false; $("modal").classList.add("open");
  }

  // ------------------------------------------------------------------ model load / reset
  // v4.9: loading and drawing are separate steps. A failed request or payload says which endpoint, HTTP
  // status and error code (and is logged on the server with a diagnostic ID); a part of the view that
  // cannot be drawn is reported on its own while the rest of the model stays usable.
  async function loadModel() {
    showProgress(true);
    $("vpLoadingText").textContent = t("loading_model");
    try {
      const [cfg, P] = await Promise.all([getJSON("api/model_config"), getGzJSON("api/model")]);
      if (cfg.template_id !== TEMPLATE) console.warn("Model built for template", cfg.template_id);
      if (!P || !Array.isArray(P.holes) || !P.readings || !P.traces) throw new LoadError("model", 200, "PAYLOAD_SHAPE", "decode");
      const [qa, manifest, schema] = await Promise.all([getJSON("api/qaqc").catch(() => null),
        getJSON("api/manifest").catch(() => null), getJSON("api/schema").catch(() => null)]);
      const pending = (((S.session || {}).model || {}).summary || {}).terrain_status === "PENDING"; // still being read
      const [AU, DS, TR, T] = await Promise.all([getJSON("api/audit").catch(() => null), getJSON("api/discovery").catch(() => null),
        getJSON("api/terrain_report").catch(() => null), pending || !(((S.session || {}).model || {}).summary || {}).terrain_patches ? null : getGzJSON("api/terrain").catch(() => null)]);
      Object.assign(S, { cfg, P, qa, manifest, schema, AU, DS, TR, T, point: null, focus: [], slotMap: new Map(), _traceIdx: null, _lithIdx: null });
      S.origin = localOrigin(P);
    } finally { showProgress(false); }
    S.renderErrorShown = false;
    resetMap();
    [["controls", initControls], ["info", renderInfo], ["holes", renderHoleSummary], ["terrain", renderTerrainStatus],
      ["mapping", renderMappingButton]].forEach(([k, fn]) => guard(k, fn));
    $("emptyState").hidden = true;
    renderAll();
    mapRefresh();
    ipAfterModel(); // v5.4: IP grids (listed once per source; loaded when they lie at the drillholes)
  }
  function guard(stage, fn) {
    try { fn(); return true; }
    catch (e) {
      console.error(e);
      if (!S.renderErrorShown) {
        S.renderErrorShown = true;
        reportClientError({ stage: `render_${stage}`, exception: (e && e.name) || "Error" }).then((id) =>
          setStatus("warn", `${t("render_part_failed")} (${tr("ld_render_" + stage, stage)}: ${(e && e.name) || "Error"}${id ? ` · ${t("diag_id")} ${id}` : ""}). ${t("render_part_kept")}`));
      }
      return false;
    }
  }
  async function modelLoadFailed(e) {
    const d = { stage: (e && e.stage) || "unknown", endpoint: e && e.endpoint, http: e && e.status, code: e && e.code,
      exception: (e && e.name) || "Error", kind: "model_load" };
    const id = await reportClientError(d);
    const hint = d.http === 401 ? "auth" : d.http === 404 ? "gone" : d.http === 0 ? "network" : d.http >= 500 ? "server" : d.stage === "decode" ? "decode" : "other";
    const txt = `${t("model_load_failed")} ${t("ld_where")}: ${d.endpoint || d.stage}${d.http != null ? ` · HTTP ${d.http}` : ""}${d.code ? ` · ${d.code}` : ""}`
      + `${id ? ` · ${t("diag_id")} ${id}` : ""}. ${t("ld_hint_" + hint)}`;
    setStatus("error", txt, linkButton(t("retry_load"), async () => {
      try { await loadSession(); await loadModel(); setStatus("ok", t("restored")); } catch (x) { await modelLoadFailed(x); }
    }));
  }
  function resetView() {
    Object.assign(S, { cfg: null, P: null, qa: null, manifest: null, schema: null, point: null, focus: [], slotMap: new Map(),
      candidate: null, lastFailure: null, _traceIdx: null, plotKind: null, T: null, TR: null, AU: null, DS: null });
    CHARTS.forEach((id) => { try { Plotly.purge(id); } catch (e) { /* not plotted */ } $(id).innerHTML = ""; });
    ["statTable", "qaqcBody", "sourceBody", "cHoles", "dsInfo", "vpInfo", "vpTitle", "discoveryBody", "auditBody", "holeSummary",
      "terrainStatus", "primaryDem"].forEach((id) => { $(id).innerHTML = ""; });
    ["cArea", "cElement", "cInst", "cMethod"].forEach((id) => { $(id).innerHTML = ""; });
    $("emptyState").hidden = false;
    S.ip = ipFresh(); renderIpPanel(); $("ipBody").innerHTML = "";
    renderMappingButton();
    renderEmpty();
    resetMap();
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
    S.ve = [1, 2, 3, 5].includes(d.vertical_exaggeration) ? d.vertical_exaggeration : 1; $("cVe").value = String(S.ve);
    // realistic terrain by default when a real (non-flat) terrain patch exists, else drillholes only
    S.view = S.T && (S.T.patches || []).some((p) => !p.flat) ? "real" : (S.T && (S.T.patches || []).length ? "top" : "holes");
    S.relative = false; S.showAll = false; $("cShowAll").checked = false;
    S.lith = !!lithData(); S.lithOff = new Set(); $("cLith").checked = S.lith; $("cLith").disabled = !lithData();
    $("cLithWrap").title = lithData() ? "" : t("lith_none");
    S.ter.opacity = 100; $("tOpacity").value = 100;
    S.mode = d.display_mode || "bars";
    S.assay.hole = null; S.point = null;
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
      [t("elements"), (sm.elements || []).length], ["CRS", crs.epsg ? `EPSG:${crs.epsg} (${tr("crs_st_" + String(crs.status || "").toLowerCase(), crs.status || "")})` : t("crs_unknown_short")],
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
  // "Show all discovered drillholes" ignores the hole/area/instrument/method/depth/grade filters
  function holeListed(h) {
    if (S.showAll) return true;
    const hole = S.P.holes[h];
    return S.holes.has(h) && (S.area === "" || String(hole.area) === S.area);
  }
  function holeVisible(h) {
    const hole = S.P.holes[h];
    if (!holeListed(h)) return false;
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
      const free = S.showAll;
      if (!free && S.inst !== "" && R.inst[i] !== +S.inst) continue;
      if (!free && S.method !== "" && R.method[i] !== +S.method) continue;
      const d = R.depth[i];
      if (!free && S.dmin != null && (d == null || d < S.dmin)) continue;
      if (!free && S.dmax != null && (d == null || d > S.dmax)) continue;
      const st = statusName[R.status[i]];
      const z = S.relative ? R.rz[i] : R.z[i];
      if (z == null) continue;
      if (st === "VALID" || (st === "RELATIVE_ONLY" && S.relative)) {
        out.all.push(i);
        const v = vals[i];
        if (v != null) {
          if (!free && S.gmin != null && v < S.gmin) continue;
          if (!free && S.gmax != null && v > S.gmax) continue;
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

  // ------------------------------------------------------------------ v5.3 lithology of the geological logs
  // One log per hole, chosen on the server (the interval-log sheet of the latest revision; every choice is in the
  // lithology report). Drawn as coloured intervals along the trajectories - one trace per lithology code, never one
  // per interval - in the 2D section and in the lithology tab. A depth outside the logged intervals has no
  // lithology: gaps are never filled. static/lithology.js holds the interval logic (Node-tested).
  function lithData() {
    const L = S.P && S.P.lithology;
    return L && Array.isArray(L.codes) && L.codes.length && L.intervals && L.intervals.hole ? L : null;
  }
  function lithIndex() {
    const L = lithData(); if (!L) return null;
    if (!S._lithIdx || S._lithIdx.P !== S.P) S._lithIdx = { P: S.P, map: window.NGM_LITH.indexByHole(L.intervals) };
    return S._lithIdx.map;
  }
  const safeColor = (c) => (/^#[0-9a-fA-F]{6}$/.test(c || "") ? c : C.ink2);
  function lithLabel(c) {
    const e = lithData().codes[c] || {}, nm = (e.names || [])[0];
    return nm && nm.toUpperCase() !== String(e.key).toUpperCase() ? `${e.key} · ${nm}` : String(e.key);
  }
  function wrapHover(s, w) { // escaped, broken into lines of about w characters
    const out = []; let line = "";
    for (const word of String(s).split(/\s+/)) {
      if (!word) continue;
      if (line && line.length + word.length + 1 > w) { out.push(line); line = word; } else line = line ? `${line} ${word}` : word;
    }
    if (line) out.push(line);
    return out.map(esc).join("<br>");
  }
  function lithAt(i) { // the lithology at reading i: "—" when its hole has no log, "not logged" in a gap
    const L = lithData(); if (!L) return "—";
    const R = S.P.readings, ix = lithIndex();
    const k = window.NGM_LITH.atDepth(ix, L.intervals, R.hole[i], window.NGM_LITH.readingDepth(R, i));
    return k >= 0 ? lithLabel(L.intervals.code[k]) : ix.has(R.hole[i]) ? t("lith_not_logged") : "—";
  }
  function lithCustomFn() { // per interval, computed once per drawing
    const L = lithData(), I = L.intervals, memo = new Map();
    return (k) => {
      if (k == null) return null;
      if (!memo.has(k)) {
        const e = L.codes[I.code[k]] || {};
        memo.set(k, [esc((S.P.holes[I.hole[k]] || {}).id || ""), `${fmt(I.from[k])}–${fmt(I.to[k])} m (${fmt(I.to[k] - I.from[k])} m)`,
          esc(e.key), esc((e.names || []).join(" / ") || ""), I.desc[k] ? wrapHover(I.desc[k], 70) : esc(t("lith_no_desc"))]);
      }
      return memo.get(k);
    };
  }
  function lithHover() {
    return `<b>%{customdata[0]}</b> · %{customdata[1]}<br><b>%{customdata[2]}</b> %{customdata[3]}<br>%{customdata[4]}<extra>${esc(t("lith_layer"))}</extra>`;
  }
  function lith3D(tmap) {
    const L = lithData(); if (!S.lith || !L) return [];
    const LI = window.NGM_LITH, cdOf = lithCustomFn();
    const segs = LI.segments(L.intervals, L.codes.length, (h) => holeVisible(h) && tmap.has(h),
      (h, a, b) => { const tr = tmap.get(h); return LI.pointsAlong(tr.depth, (d) => posAt(tr, d), a, b); });
    const width = S.mode === "traces" ? 5 : 9;
    // the legend is the page's own chip list (#vpLith, a code can be hidden there): a plotly legend group of
    // many codes would cover the 3D view
    return segs.filter((g) => !S.lithOff.has(g.code)).map((g) => ({ type: "scatter3d", mode: "lines", name: esc(lithLabel(g.code)),
      legendgroup: "lith", x: g.x.map((v) => (v == null ? null : lx(v))), y: g.y.map((v) => (v == null ? null : ly(v))), z: g.z,
      customdata: g.k.map(cdOf), line: { color: safeColor(L.codes[g.code].color), width }, hovertemplate: lithHover(), showlegend: false }));
  }
  function renderLithLegend() { // the 3D view's lithology legend: one chip per code of the shown holes
    const box = $("vpLith"), L = lithData();
    const on = !!(L && S.lith && S.mode !== "section");
    box.hidden = !on;
    if (!on) { box.innerHTML = ""; return; }
    const I = L.intervals, present = new Set();
    for (let k = 0; k < I.hole.length; k++) if (holeVisible(I.hole[k])) present.add(I.code[k]);
    const codes = L.codes.map((_, c) => c).filter((c) => present.has(c));
    box.innerHTML = `<b>${esc(t("lith_layer"))}</b>` + codes.map((c) => `<button type="button" data-lc="${c}"${S.lithOff.has(c) ? " class=\"off\"" : ""}`
      + ` aria-pressed="${!S.lithOff.has(c)}" title="${esc(t("lith_toggle_code"))}"><i class="lith-sw" style="background:${safeColor(L.codes[c].color)}"></i>`
      + `${esc(lithLabel(c))}</button>`).join("") + (codes.length ? "" : ` <span class="muted">${esc(t("lith_no_shown"))}</span>`);
  }
  function lithSwatches(codes) {
    const L = lithData();
    return codes.map((c) => `<span class="lith-key"><i class="lith-sw" style="background:${safeColor(L.codes[c].color)}"></i>${esc(lithLabel(c))}</span>`).join(" ");
  }

  // ------------------------------------------------------------------ terrain (real DEM + orthophoto only)
  // Large projected coordinates lose precision in WebGL: the scene is drawn relative to a local
  // origin and the axes are labelled with the true coordinates.
  function localOrigin(P) {
    const es = P.holes.map((h) => h.e).filter((v) => v != null), ns = P.holes.map((h) => h.n).filter((v) => v != null);
    if (!es.length) return { x: 0, y: 0 };
    return { x: Math.floor(amin(es) / 1000) * 1000, y: Math.floor(amin(ns) / 1000) * 1000 };
  }
  const lx = (v) => (v == null ? null : v - S.origin.x);
  const ly = (v) => (v == null ? null : v - S.origin.y);
  function b64bytes(s) {
    const b = atob(s), u = new Uint8Array(b.length);
    for (let i = 0; i < b.length; i++) u[i] = b.charCodeAt(i);
    return u;
  }
  function patchBytes(p, key) {
    if (!p[key]) return null;
    p._dec = p._dec || {};
    if (!p._dec[key]) p._dec[key] = b64bytes(p[key]);
    return p._dec[key];
  }
  function terrainPatches() {
    if (!S.T || !S.ter.on || S.relative || S.view === "holes") return [];
    return (S.T.patches || []).filter((p) => (p.overview ? S.ter.ov : true)).filter((p) => p.overview || S.showAll || S.area === "" ||
      p.holes.some((id) => { const i = S.P.holes.findIndex((h) => h.id === id); return i >= 0 && String(S.P.holes[i].area) === S.area; }));
  }
  function patchStep(p) {
    return p.overview ? Math.max(S.ter.res, Math.ceil(Math.max(p.nx, p.ny) / 200)) : S.ter.res;
  }
  function terrainMesh(p, flatZ) {
    const st = patchStep(p), nx = p.nx, ny = p.ny;
    const key = `${st}/${p.flat ? flatZ : ""}`;
    p._mesh = p._mesh || {};
    if (p._mesh[key]) return p._mesh[key];
    const cols = Math.floor((nx - 1) / st) + 1, rows = Math.floor((ny - 1) / st) + 1;
    const alpha = p.flat ? patchBytes(p, "a") : null;
    const idx = new Int32Array(cols * rows).fill(-1);
    const x = [], y = [], z = [], src = [];
    for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) {
      const gi = r * st * nx + c * st;
      const zz = p.flat ? (alpha && alpha[gi] ? flatZ : null) : p.z[gi];
      if (zz == null) continue;
      idx[r * cols + c] = x.length;
      x.push(p.x0 + c * st * p.cell - S.origin.x); y.push(p.y0 - r * st * p.cell - S.origin.y); z.push(zz); src.push(gi);
    }
    const I = [], J = [], K = [];
    for (let r = 0; r < rows - 1; r++) for (let c = 0; c < cols - 1; c++) {
      const a = idx[r * cols + c], b = idx[r * cols + c + 1], d = idx[(r + 1) * cols + c], e = idx[(r + 1) * cols + c + 1];
      if (a >= 0 && b >= 0 && d >= 0) { I.push(a); J.push(b); K.push(d); }
      if (b >= 0 && e >= 0 && d >= 0) { I.push(b); J.push(e); K.push(d); }
    }
    const m = { x, y, z, I, J, K, src, idx, cols, rows };
    p._mesh[key] = m;
    return m;
  }
  function terrainColors(p, m) {
    const rgb = S.ter.ortho ? patchBytes(p, "rgb") : null, a = rgb ? patchBytes(p, "a") : null, hs = patchBytes(p, "hs");
    const zmin = p.z_min ?? 0, zr = ((p.z_max ?? 1) - zmin) || 1;
    const cl = (v) => Math.max(0, Math.min(255, Math.round(v)));
    return m.src.map((gi, k) => {
      const shade = hs ? hs[gi] / 255 : 0.8;
      let r, g, b;
      if (rgb && a[gi]) {
        r = rgb[3 * gi]; g = rgb[3 * gi + 1]; b = rgb[3 * gi + 2];
        if (S.ter.hs && hs) { const f = 0.45 + 0.75 * shade; r *= f; g *= f; b *= f; }
      } else { // shaded relief from the DEM (no orthophoto here): neutral earth tone by elevation
        const tz = p.flat ? 0.5 : (m.z[k] - zmin) / zr, f = hs ? 0.3 + 0.95 * shade : 1;
        r = (112 + 70 * tz) * f; g = (110 + 52 * tz) * f; b = (98 + 38 * tz) * f;
      }
      return `rgb(${cl(r)},${cl(g)},${cl(b)})`;
    });
  }
  function cutPosition(patches) {
    const ax = S.ter.cutAxis;
    let lo = Infinity, hi = -Infinity;
    const detailed = patches.filter((p) => !p.overview);
    (detailed.length ? detailed : patches).forEach((p) => {
      const a = ax === "n" ? [p.y0 - (p.ny - 1) * p.cell - S.origin.y, p.y0 - S.origin.y] : [p.x0 - S.origin.x, p.x0 + (p.nx - 1) * p.cell - S.origin.x];
      lo = Math.min(lo, a[0]); hi = Math.max(hi, a[1]);
    });
    return lo + (hi - lo) * S.ter.cut / 100;
  }
  function terrainTraces(patches, flatZ) {
    const out = [], ext = { x: [], y: [], z: [] };
    const cut = S.view === "cut" && patches.length ? cutPosition(patches) : null;
    const opacity = S.ter.opacity / 100;
    patches.forEach((p) => {
      const m = terrainMesh(p, flatZ);
      if (!m.x.length) return;
      let I = m.I, J = m.J, K = m.K;
      if (cut != null) {
        const keep = (v) => (S.ter.cutAxis === "n" ? m.y[v] <= cut : m.x[v] <= cut);
        I = []; J = []; K = [];
        for (let f = 0; f < m.I.length; f++) if (keep(m.I[f]) && keep(m.J[f]) && keep(m.K[f])) { I.push(m.I[f]); J.push(m.J[f]); K.push(m.K[f]); }
        // terrain profile along the cutting plane
        const px = [], py = [], pz = [];
        const st = patchStep(p);
        if (S.ter.cutAxis === "n") {
          const r = Math.round((p.y0 - S.origin.y - cut) / (p.cell * st));
          if (r >= 0 && r < m.rows) for (let c = 0; c < m.cols; c++) { const v = m.idx[r * m.cols + c]; px.push(v >= 0 ? m.x[v] : null); py.push(v >= 0 ? m.y[v] : null); pz.push(v >= 0 ? m.z[v] : null); }
        } else {
          const c = Math.round((cut - (p.x0 - S.origin.x)) / (p.cell * st));
          if (c >= 0 && c < m.cols) for (let r = 0; r < m.rows; r++) { const v = m.idx[r * m.cols + c]; px.push(v >= 0 ? m.x[v] : null); py.push(v >= 0 ? m.y[v] : null); pz.push(v >= 0 ? m.z[v] : null); }
        }
        if (px.length) out.push({ type: "scatter3d", mode: "lines", x: px, y: py, z: pz, line: { color: C.accent, width: 5 },
          name: t("terrain_profile"), hoverinfo: "skip", showlegend: false });
      }
      const name = p.overview ? `${t("terrain_overview")} (${fmt(p.cell)} m)` : `${p.flat ? t("flat_preview") : t("terrain")} · ${p.label || p.id}`;
      out.push({ type: "mesh3d", x: m.x, y: m.y, z: m.z, i: I, j: J, k: K, vertexcolor: terrainColors(p, m), opacity,
        flatshading: false, lighting: { ambient: 0.85, diffuse: 0.3, specular: 0.02, roughness: 1, fresnel: 0 },
        name, showlegend: true, showscale: false, hovertemplate: `${esc(name)}<br>%{z:.1f} m<extra></extra>` });
      if (p.flat) {
        const cx = p.x0 + (p.nx - 1) * p.cell / 2 - S.origin.x, cy = p.y0 - (p.ny - 1) * p.cell / 2 - S.origin.y;
        out.push({ type: "scatter3d", mode: "text", x: [cx], y: [cy], z: [flatZ], text: [t("flat_label")],
          textfont: { color: C.warning, size: 13 }, hoverinfo: "skip", showlegend: false, name: "flat" });
      }
      const xs = m.x, ys = m.y, zs = m.z;
      ext.x.push(amin(xs), amax(xs)); ext.y.push(amin(ys), amax(ys)); ext.z.push(amin(zs), amax(zs));
    });
    return { traces: out, ext };
  }

  // ------------------------------------------------------------------ 3D viewport
  function pointCustom(i) {
    const R = S.P.readings, H = S.P.holes;
    const v = (S.P.values[S.element] || [])[i];
    const lith = lithData() ? `<br>${esc(t("lith_short"))}: ${esc(lithAt(i))}` : "";
    return [i, H[R.hole[i]].id, R.depth[i], v == null ? "<LOD / n.a." : fmt(v),
      `${S.P.instruments[R.inst[i]] || ""} · ${S.P.methods[R.method[i]] || ""}${lith}`];
  }
  const HOVER = "<b>%{customdata[1]}</b> @ %{customdata[2]} m<br>" + "%{customdata[3]} ppm<br>%{customdata[4]}<extra></extra>";

  // ------------------------------------------------------------------ v5.2 downhole assay bars (3D + 2D section)
  // A bar starts at the validated measurement position; its length is the concentration on the bar scale
  // (linear or log; one scale for every hole or one per hole). Missing and below-LOD values are never bars of
  // zero length: below-LOD readings keep their own open markers and missing values are counted, not drawn.
  // Nothing is interpolated. All bars of a view are one batched trace (never one trace per bar). Changing the
  // element or a bar setting redraws from the model already in this page - no request to the server or Drive.
  function unitOf(el, i) {
    const m = S.P.elements.find((e) => e.id === el) || {};
    const us = m.units || [];
    if (!us.length) return null;
    const k = us.length === 1 ? 0 : ((S.P.units || {})[el] || [])[i];
    if (k == null || k < 0) return null;
    return { unit: us[k], factor: (m.unit_factors || [])[k] };
  }
  function barCustom(i) {
    const P = S.P, R = P.readings, h = P.holes[R.hole[i]] || {};
    const v = (P.values[S.element] || [])[i];
    const u = v == null ? null : unitOf(S.element, i);
    const orig = u && u.factor ? `${fmt(v / u.factor)} ${u.unit}` : u ? `${u.unit} (${t("bar_unit_unknown")})` : "—";
    const z = S.relative ? R.rz[i] : R.z[i];
    const src = `${P.sources[R.src[i]] || ""}${R.sheet[i] ? ` [${R.sheet[i]}]` : ""}${R.row[i] != null ? ` · ${t("bar_row")} ${R.row[i]}` : ""}`;
    return [i, h.id, R.depth[i], v == null ? "<LOD / n.a." : fmt(v), `${P.instruments[R.inst[i]] || ""} · ${P.methods[R.method[i]] || ""}`,
      R.from[i] != null && R.to[i] != null ? `${R.from[i]}–${R.to[i]} m` : "—", z == null ? "—" : `${fmt(z)} m`, S.element, orig,
      P.statuses[R.status[i]] || "", src, esc(lithAt(i))];
  }
  function barHover() {
    return `<b>%{customdata[1]}</b> · %{customdata[7]}<br>${esc(t("bar_depth"))} %{customdata[2]} m (${esc(t("bar_from_to"))} %{customdata[5]})<br>`
      + `${esc(S.relative ? t("bar_rel_z") : t("elevation"))} %{customdata[6]}<br><b>%{customdata[3]} ppm</b> · ${esc(t("bar_original"))} %{customdata[8]}<br>`
      + `%{customdata[4]}<br>${esc(t("lith_short"))}: %{customdata[11]}<br>QA/QC: %{customdata[9]}<br>%{customdata[10]}<extra></extra>`;
  }
  const isReadingCd = (cd) => Array.isArray(cd) && typeof cd[0] === "number" && (cd.length === 5 || cd.length === 12);
  // the bar scale of the readings drawn (static/assay_bars.js): fraction of the full bar length per reading
  function barScale(idx, vals) {
    const R = S.P.readings;
    return window.NGM_BARS.barScale(idx, vals, (i) => R.hole[i], { axis: S.bar.axis, vmax: S.bar.vmax, shared: S.bar.shared });
  }
  function barLength(tmap) {
    if (S.bar.len > 0) return S.bar.len;
    const deps = [];
    for (const [h, tr] of tmap) if (holeVisible(h) && tr.depth.length) deps.push(tr.depth[tr.depth.length - 1]);
    deps.sort((a, b) => a - b);
    const med = deps.length ? deps[Math.floor(deps.length / 2)] : 50;
    return Math.max(2, niceStep(med * 1.25)); // about a quarter of the median hole length
  }
  // counts for the legend: drawn bars, below-LOD markers, readings without a value (never drawn as zero)
  function barCounts(holes, F, bs) {
    const R = S.P.readings, inSet = holes ? new Set(holes) : null;
    const c = window.NGM_BARS.barCounts(F.all, S.P.values[S.element] || [], new Set(S.P.lod[S.element] || []),
      inSet ? (i) => inSet.has(R.hole[i]) : null);
    return { drawn: bs.frac.size, lod: c.lod, missing: c.missing, notDrawn: bs.notDrawn };
  }
  function barLegendHtml(bs, L, n) {
    const g = bs.legend;
    const scale = bs.perHole ? `${t("bar_per_hole")}: ${fmt(L)} m = ${t("bar_hole_max")}`
      : g ? (g.log ? `log · ${fmt(L)} m = ${fmt(g.hi)} ppm · 0 m = ${fmt(g.lo)} ppm` : `${t("linear")} · ${fmt(L)} m = ${fmt(g.hi)} ppm · 0 m = 0 ppm`) : "—";
    const ticks = !bs.perHole && g ? [0.25, 0.5, 0.75].map((f) => `${fmt(f * L)} m = ${fmt(g.log ? Math.pow(10, Math.log10(g.lo) + f * (Math.log10(g.hi) - Math.log10(g.lo))) : f * g.hi)}`).join(" · ") : "";
    const parts = [`${n.drawn} ${t("bar_drawn")}`];
    if (n.lod) parts.push(`${n.lod} <LOD — ${t(S.show.lod ? "bar_lod_markers" : "bar_lod_hidden")}`);
    if (n.missing) parts.push(`${n.missing} ${t("bar_missing")}`);
    if (n.notDrawn) parts.push(`${n.notDrawn} ${t("bar_not_log")}`);
    return `<b>${esc(S.element)} · ${esc(t("bar_scale"))}</b>: ${esc(scale)}${ticks ? `<br><span class="muted">${esc(ticks)} ppm</span>` : ""}<br>${esc(parts.join(" · "))}`;
  }
  // 3D bars: one batched line trace in a consistent horizontal world direction (+ an anomaly halo trace)
  function bars3D(idx, vals, tmap, zKey, range, F) {
    const R = S.P.readings, out = [];
    const bs = barScale(idx, vals), L = barLength(tmap);
    const a = ((S.bar.az || 0) * Math.PI) / 180, dx = S.bar.side * Math.sin(a), dy = S.bar.side * Math.cos(a);
    const x = [], y = [], z = [], col = [], cd = [], hx = [], hy = [], hz = [], hcd = [];
    for (const i of idx) {
      const f = bs.frac.get(i);
      if (f == null || R.e[i] == null || R.n[i] == null || R[zKey][i] == null) continue;
      const len = L * f, x0 = lx(R.e[i]), y0 = ly(R.n[i]), x1 = lx(R.e[i] + dx * len), y1 = ly(R.n[i] + dy * len), zz = R[zKey][i];
      const c = cval(vals[i]), cu = barCustom(i);
      x.push(x0, x1, null); y.push(y0, y1, null); z.push(zz, zz, null); col.push(c, c, c); cd.push(cu, cu, null);
      if (S.bar.anom && S.thr != null && vals[i] >= S.thr) { hx.push(x1); hy.push(y1); hz.push(zz); hcd.push(cu); }
    }
    const w = 2 * S.bar.thick;

    const line = S.bar.colour === "conc" && range
      ? { width: w, color: col, colorscale: COLORSCALE, cmin: range[0], cmax: range[1], showscale: true, colorbar: colorbar(range) }
      : { width: w, color: SLOTS[0] };
    out.push({ type: "scatter3d", mode: "lines", x, y, z, customdata: cd, name: `${S.element} ${t("bar_bars")}`, line, hovertemplate: barHover() });
    if (hx.length) out.push({ type: "scatter3d", mode: "markers", x: hx, y: hy, z: hz, customdata: hcd, hovertemplate: barHover(),
      marker: { size: 4, color: C.ink, symbol: "diamond" }, name: `≥ ${fmt(S.thr)} ppm (${t("bar_anomaly")})`, showlegend: true });
    S.barInfo = { bs, L, dx, dy };
    $("barLegend").innerHTML = barLegendHtml(bs, L, barCounts(null, F, bs));
    return out;
  }
  // a reference bar of full length in the bar direction, labelled with its value (numeric legend in the scene)
  function barReference(g) {
    const bi = S.barInfo;
    if (!bi || !bi.bs || !bi.bs.legend || bi.bs.perHole) return [];
    const sx = g.x[1] - g.x[0], sy = g.y[1] - g.y[0];
    // south-east corner, inside the view box whatever the bar direction
    const x0 = bi.dx >= 0 ? g.x[1] - sx * 0.05 - bi.dx * bi.L : g.x[1] - sx * 0.05;
    const y0 = bi.dy >= 0 ? g.y[0] + sy * 0.05 : g.y[0] + sy * 0.05 - bi.dy * bi.L;
    const z0 = g.z[1] - (g.z[1] - g.z[0]) * 0.02;
    const x1 = x0 + bi.dx * bi.L, y1 = y0 + bi.dy * bi.L;
    return [{ type: "scatter3d", mode: "lines+text", x: [x0, x1], y: [y0, y1], z: [z0, z0], text: ["0", `${fmt(bi.bs.legend.hi)} ppm (${fmt(bi.L)} m)`],
      textposition: "top center", textfont: { color: C.ink, size: 11 }, line: { color: C.ink, width: 2 * S.bar.thick },
      hoverinfo: "skip", showlegend: false, name: "bar scale" }];
  }
  function selectedTrace3D(zKey) {
    const i = S.point, R = S.P.readings;
    if (i == null || R.hole[i] == null || R.hole[i] < 0 || !holeVisible(R.hole[i]) || R[zKey][i] == null) return [];
    return [{ type: "scatter3d", mode: "markers", x: [lx(R.e[i])], y: [ly(R.n[i])], z: [R[zKey][i]], customdata: [barCustom(i)],
      marker: { size: S.size + 9, color: C.ink, symbol: "circle-open", line: { color: C.ink, width: 3 } },
      name: t("selected_point"), hovertemplate: barHover(), showlegend: false }];
  }

  // the 3D legend sits a fixed ~34 px above the view's bottom edge, clear of the count line (.vp-info) at any height
  function legendY3D() {
    const h = ($("viewport") && $("viewport").clientHeight) || 500;
    return Math.min(0.3, 34 / Math.max(h, 120));
  }
  // 2D assay section: actual DEM profile, collar, projected trajectory and horizontal bars
  function assayHoles() {
    const P = S.P, vis = P.holes.map((_, i) => i).filter(holeVisible);
    if (S.assay.mode === "single") {
      let h = S.assay.hole != null && vis.includes(S.assay.hole) ? S.assay.hole : null;
      if (h == null) h = S.focus.slice().reverse().find((f) => vis.includes(f));
      if (h == null) h = vis[0];
      return h == null ? [] : [h];
    }
    const foc = S.focus.filter((f) => vis.includes(f));
    return foc.length ? foc : vis;
  }
  // the loaded DEM's own value at a point: nearest cell of the finest patch covering it (null outside / NoData)
  function demAt(e, n) {
    let best = null;
    for (const p of (S.T && S.T.patches) || []) {
      if (p.flat || !p.z) continue;
      const c = Math.round((e - p.x0) / p.cell), r = Math.round((p.y0 - n) / p.cell);
      if (c < 0 || r < 0 || c >= p.nx || r >= p.ny) continue;
      const z = p.z[r * p.nx + c];
      if (z == null) continue;
      if (!best || p.cell < best.cell) best = { z, cell: p.cell, label: p.label || p.id };
    }
    return best;
  }
  function renderAssayBar(hs) {
    $("aMode").value = S.assay.mode;
    const vis = S.P.holes.map((h, i) => [i, h]).filter(([i]) => holeVisible(i));
    fillSelect($("aHole"), vis.map(([i, h]) => [String(i), h.id]), hs.length === 1 ? String(hs[0]) : "");
    $("aHole").hidden = S.assay.mode !== "single";
    $("aAzWrap").hidden = S.assay.mode === "single" && hs.length === 1 && S.P.holes[hs[0]].az != null;
    $("aAz").value = S.assay.az == null ? "" : S.assay.az;
  }
  function renderAssay(F) {
    const P = S.P, R = P.readings, box = $("chAssay");
    const hs = assayHoles();
    renderAssayBar(hs);
    if (!hs.length) { Plotly.purge(box); $("assayNote").textContent = t("bar_no_holes"); return; }
    const one = hs.length === 1, h0 = P.holes[hs[0]];
    const vertical = h0.dip != null && Math.abs(Math.abs(h0.dip) - 90) < 0.5;
    let az, azSrc;
    if (one && h0.az != null && !vertical) { az = h0.az; azSrc = t("bar_plane_collar"); }
    else if (S.assay.az != null) { az = S.assay.az; azSrc = t("bar_plane_chosen"); }
    else {
      // automatic: the line through the selected collars (least projection distance); else the section azimuth
      const fit = one ? null : window.NGM_BARS.sectionAzimuth(hs.map((i) => [P.holes[i].e, P.holes[i].n]));
      if (fit != null) { az = fit; azSrc = t("bar_plane_fit"); } else { az = S.secAz || 0; azSrc = t("bar_plane_chosen"); }
    }
    const ar = (az * Math.PI) / 180, ux = Math.sin(ar), uy = Math.cos(ar);
    const ce = hs.reduce((s, i) => s + P.holes[i].e, 0) / hs.length, cn = hs.reduce((s, i) => s + P.holes[i].n, 0) / hs.length;
    const U = (e, n) => (e - ce) * ux + (n - cn) * uy, W = (e, n) => (e - ce) * uy - (n - cn) * ux;
    const zKey = S.relative ? "rz" : "z", tmap = holeTraces(), hset = new Set(hs);
    const vals = P.values[S.element] || [], range = colorRange();
    const traces = [];
    // projected trajectories (and the largest distance of any point from the plane, stated as a projection)
    const tx = [], ty = [], dl = { x: [], y: [], t: [] };
    let wmax = 0, umin = Infinity, umax = -Infinity, dmax = 0;
    for (const h of hs) {
      const tr = tmap.get(h); if (!tr) continue;
      for (let k = 0; k < tr.depth.length; k++) {
        if (tr[zKey][k] == null) continue;
        const u = U(tr.e[k], tr.n[k]);
        tx.push(u); ty.push(tr[zKey][k]); umin = Math.min(umin, u); umax = Math.max(umax, u);
        wmax = Math.max(wmax, Math.abs(W(tr.e[k], tr.n[k])));
      }
      tx.push(null); ty.push(null);
      dmax = Math.max(dmax, tr.depth[tr.depth.length - 1] || 0);
    }
    const step = niceStep(dmax || 10);
    for (const h of hs) {
      const tr = tmap.get(h); if (!tr || !tr.depth.length) continue;
      for (let d = step; d <= tr.depth[tr.depth.length - 1] + 1e-6; d += step) {
        const p = posAt(tr, d); if (!p || p[2] == null) continue;
        dl.x.push(U(p[0], p[1])); dl.y.push(p[2]); dl.t.push(`${fmt(d)} m`);
      }
    }
    // bars of the readings shown (same filters as the 3D view)
    const idx = F.valid.filter((i) => hset.has(R.hole[i]) && R[zKey][i] != null);
    const bs = barScale(idx, vals), L = barLength(tmap), side = S.bar.side;
    const spacing = new Map();
    for (const h of hs) {
      const zs = idx.filter((i) => R.hole[i] === h).map((i) => R[zKey][i]).sort((a, b) => b - a);
      const gaps = [];
      for (let k = 1; k < zs.length; k++) if (zs[k - 1] - zs[k] > 1e-6) gaps.push(zs[k - 1] - zs[k]);
      gaps.sort((a, b) => a - b);
      spacing.set(h, gaps.length ? gaps[Math.floor(gaps.length / 2)] : 1);
    }
    const bx = [], by = [], bb = [], bw = [], bc = [], bcd = [], ax = [], ay = [], acd = [];
    for (const i of idx) {
      const f = bs.frac.get(i); if (f == null) continue;
      const u = U(R.e[i], R.n[i]);
      bx.push(side * L * f); bb.push(u); by.push(R[zKey][i]);
      bw.push(spacing.get(R.hole[i]) * (S.bar.thick / 5)); bc.push(cval(vals[i])); bcd.push(barCustom(i));
      if (S.bar.anom && S.thr != null && vals[i] >= S.thr) { ax.push(u + side * L * f); ay.push(R[zKey][i]); acd.push(bcd[bcd.length - 1]); }
      umin = Math.min(umin, u + Math.min(0, side * L * f)); umax = Math.max(umax, u + Math.max(0, side * L * f));
    }
    if (!Number.isFinite(umin)) { umin = -L; umax = L; }
    // actual DEM profile along the section line (absolute frame only; never an artificial surface)
    let demNote = "";
    if (!S.relative) {
      const cells = ((S.T && S.T.patches) || []).filter((p) => !p.flat && p.z).map((p) => p.cell);
      if (cells.length) {
        const pad = Math.max(L, (umax - umin) * 0.1), ds = Math.max(amin(cells), (umax - umin + 2 * pad) / 600);
        const px = [], pz = [];
        let cell = null, label = "";
        for (let u = umin - pad; u <= umax + pad; u += ds) {
          const hit = demAt(ce + u * ux, cn + u * uy);
          if (hit) { px.push(u); pz.push(hit.z); cell = cell == null ? hit.cell : Math.min(cell, hit.cell); label = hit.label; }
          else if (px.length && px[px.length - 1] != null) { px.push(null); pz.push(null); }
        }
        if (px.some((v) => v != null)) {
          traces.push({ type: "scatter", mode: "lines", x: px, y: pz, line: { color: C.accent, width: 1.5 }, name: `${t("terrain_profile")} · ${label}`,
            hovertemplate: `${esc(t("terrain_profile"))} %{y:.1f} m<extra></extra>`, showlegend: false });
          demNote = `${t("terrain_profile")}: ${label} · ${t("bar_cell")} ${fmt(cell)} m`;
        } else demNote = t("bar_no_profile_cover");
      } else demNote = t("bar_no_profile");
    }
    traces.push({ type: "scatter", mode: "lines", x: tx, y: ty, line: { color: C.trace, width: 2 }, name: t("bar_trajectory"), hoverinfo: "skip", showlegend: false });
    let lithNote = "";
    if (S.lith && lithData()) { // v5.3 lithology band along the projected trajectories (bars are drawn over it)
      const Ld = lithData(), LI = window.NGM_LITH, cdOf = lithCustomFn();
      const segs = LI.segments(Ld.intervals, Ld.codes.length, (h) => hset.has(h) && tmap.has(h), (h, a, b) => {
        const tr = tmap.get(h);
        return LI.pointsAlong(tr.depth, (d) => { const p = posAt(tr, d); return p && p[0] != null && p[2] != null ? [U(p[0], p[1]), p[2], 0] : null; }, a, b);
      }).filter((g) => !S.lithOff.has(g.code));
      for (const g of segs) traces.push({ type: "scatter", mode: "lines", x: g.x, y: g.y, customdata: g.k.map(cdOf), name: esc(lithLabel(g.code)), legendgroup: "lith",
        line: { color: safeColor(Ld.codes[g.code].color), width: 9 }, hovertemplate: lithHover(), showlegend: false });
      lithNote = segs.length ? `<br><span class="small">${esc(t("lith_layer"))}: ${lithSwatches(segs.map((g) => g.code))}</span>` : `<br><span class="small muted">${esc(t("lith_none_here"))}</span>`;
    }
    if (S.bar.base && bb.length) { // the bars' zero line: through the bar origins of each hole
      const zx = [], zy = [];
      for (const h of hs) {
        const pts = idx.filter((i) => R.hole[i] === h && bs.frac.has(i)).map((i) => [U(R.e[i], R.n[i]), R[zKey][i]]).sort((a, b) => b[1] - a[1]);
        pts.forEach((p) => { zx.push(p[0]); zy.push(p[1]); }); zx.push(null); zy.push(null);
      }
      traces.push({ type: "scatter", mode: "lines", x: zx, y: zy, line: { color: C.ink2, width: 1, dash: "dot" }, hoverinfo: "skip", showlegend: false, name: "baseline" });
    }
    traces.push({ type: "bar", orientation: "h", x: bx, y: by, base: bb, width: bw, customdata: bcd, hovertemplate: barHover(), name: `${S.element} ${t("bar_bars")}`,
      marker: S.bar.colour === "conc" && range ? { color: bc, colorscale: COLORSCALE, cmin: range[0], cmax: range[1], showscale: true, colorbar: colorbar(range),
        line: { width: 0 } } : { color: SLOTS[0], line: { width: 0 } } });
    if (ax.length) traces.push({ type: "scatter", mode: "markers", x: ax, y: ay, customdata: acd, hovertemplate: barHover(), showlegend: false,
      name: `≥ ${fmt(S.thr)} ppm (${t("bar_anomaly")})`, marker: { symbol: side > 0 ? "triangle-right" : "triangle-left", size: 7, color: C.ink } });
    const lodIdx = F.lod.filter((i) => hset.has(R.hole[i]) && R[zKey][i] != null);
    if (lodIdx.length) traces.push({ type: "scatter", mode: "markers", x: lodIdx.map((i) => U(R.e[i], R.n[i])), y: lodIdx.map((i) => R[zKey][i]),
      customdata: lodIdx.map(barCustom), hovertemplate: barHover(), name: t("lod_legend"), marker: { size: 7, color: C.lod, symbol: "circle-open" }, showlegend: false });
    traces.push({ type: "scatter", mode: "markers+text", x: dl.x, y: dl.y, text: dl.t, textposition: side > 0 ? "middle left" : "middle right",
      textfont: { color: C.ink2, size: 10 }, marker: { symbol: "line-ew-open", size: 8, color: C.ink2 }, hoverinfo: "skip", showlegend: false, name: "depth" });
    const ch = hs.map((h) => P.holes[h]).filter((h) => h.e != null && h.n != null);
    traces.push({ type: "scatter", mode: "markers+text", x: ch.map((h) => U(h.e, h.n)), y: ch.map((h) => (S.relative ? 0 : h.z)), text: ch.map((h) => h.id),
      textposition: "top center", textfont: { color: C.ink, size: 12 }, marker: { symbol: "triangle-down", size: 11, color: C.ink },
      customdata: hs.filter((h) => P.holes[h].e != null && P.holes[h].n != null),
      hovertemplate: `%{text}<br>${esc(t("collars"))} %{y:.1f} m<extra></extra>`, showlegend: false, name: t("collars") });
    if (S.point != null && hset.has(R.hole[S.point]) && R[zKey][S.point] != null) {
      const i = S.point;
      traces.push({ type: "scatter", mode: "markers", x: [U(R.e[i], R.n[i])], y: [R[zKey][i]], customdata: [barCustom(i)], hovertemplate: barHover(),
        marker: { size: 16, color: "rgba(0,0,0,0)", line: { color: C.ink, width: 2.5 } }, showlegend: false, name: t("selected_point") });
    }
    const n = barCounts(hs, F, bs);
    const proj = wmax > 0.5 ? `${t("bar_projected")} ≤ ${fmt(wmax)} m` : t("bar_in_plane");
    $("assayNote").innerHTML = `${barLegendHtml(bs, L, n)}<br>${esc(`${t("bar_plane")} az ${fmt(az)}° (${azSrc}) · ${proj}${demNote ? ` · ${demNote}` : ""}`)}${lithNote}`;
    const title = `${one ? h0.id : `${hs.length} ${t("bar_holes_n")}`} · ${S.element} · ${S.bar.axis === "log" ? "log" : t("linear")} · ${fmt(L)} m = ${bs.legend && !bs.perHole ? `${fmt(bs.legend.hi)} ppm` : t("bar_hole_max")}`;
    const layout = { paper_bgcolor: C.navy, plot_bgcolor: C.navy, font: { color: C.ink }, margin: { l: 70, r: 20, t: 36, b: 46 }, barmode: "overlay", bargap: 0,
      title: { text: esc(title), font: { size: 13, color: C.ink2 } }, showlegend: false, uirevision: `${(P.dataset || {}).processed_at}/${hs.join(",")}/${az}`,
      xaxis: { title: { text: `${t("sec_distance")} · az ${fmt(az)}°` }, gridcolor: C.grid, zerolinecolor: C.grid, color: C.ink2 },
      yaxis: { title: { text: S.relative ? t("rel_axis") : `${t("elevation")} (m)` }, gridcolor: C.grid, zerolinecolor: C.grid, color: C.ink2,
        scaleanchor: "x", scaleratio: S.ve } };
    Plotly.react(box, traces, layout, { displaylogo: false, responsive: true, modeBarButtonsToRemove: ["toImage"] });
    if (!box._ngmBound) {
      box._ngmBound = true;
      box.on("plotly_click", (ev) => {
        const p = ev.points && ev.points[0]; if (!p || !S.P) return;
        if (isReadingCd(p.customdata)) selectReading(p.customdata[0]);
        else if (typeof p.customdata === "number") { S.assay.hole = p.customdata; toggleFocus(p.customdata); }
      });
    }
  }
  // linked selection: a reading picked in the 3D view or the 2D section is shown in both
  function selectReading(i) {
    S.point = i;
    const h = S.P.readings.hole[i];
    if (S.assay.mode === "single") S.assay.hole = h;
    if (!S.focus.includes(h)) toggleFocus(h); else renderAll();
  }
  function syncBarCtl() {
    const on = S.mode === "bars" || S.tab === "assay";
    $("barCtl").style.display = on ? "" : "none";
    $("vThick").textContent = S.bar.thick;
  }

  function build3D() {
    const { P } = S;
    const F = filtered();
    const range = colorRange();
    const R = P.readings;
    const traces = [];
    const tmap = holeTraces();
    const zKey = S.relative ? "rz" : "z";
    S.barInfo = null;
    const tx = [], ty = [], tz = [], tc = [];
    for (const [h, tr] of tmap) {
      if (!holeVisible(h)) continue;
      for (let k = 0; k < tr.depth.length; k++) { tx.push(lx(tr.e[k])); ty.push(ly(tr.n[k])); tz.push(tr[zKey][k]); tc.push(h); }
      tx.push(null); ty.push(null); tz.push(null); tc.push(null);
    }
    traces.push({ type: "scatter3d", mode: "lines", x: tx, y: ty, z: tz, customdata: tc, name: t("drillholes"),
      line: { color: C.trace, width: 3 }, hoverinfo: "skip", showlegend: false });
    traces.push(...lith3D(tmap)); // v5.3 lithology intervals along the trajectories
    const cx = [], cy = [], cz = [], ct = [], cc = [], ccol = [], dsym = [];
    P.holes.forEach((h, i) => {
      if (!holeVisible(i)) return;
      cx.push(lx(h.e)); cy.push(ly(h.n)); cz.push(S.relative ? 0 : h.z); ct.push(h.id);
      cc.push([i, h.id, `${h.method} · ${h.mode}`, h.zsrc ? `Z: ${h.zsrc}` : ""]);
      ccol.push(S.focus.includes(i) ? C.accent : C.ink);
      dsym.push(!S.relative && h.zsrc === "DEM_DERIVED" ? "diamond-open" : "diamond");
    });
    traces.push({ type: "scatter3d", mode: S.labels ? "markers+text" : "markers", x: cx, y: cy, z: cz, text: ct, customdata: cc, name: t("collars"),
      textposition: "top center", textfont: { color: ccol, size: 11 }, marker: { size: 4, color: ccol, symbol: dsym },
      hovertemplate: "<b>%{customdata[1]}</b><br>%{customdata[2]}<br>%{customdata[3]}<extra></extra>", showlegend: true });

    const xyz = (idx) => ({ x: idx.map((i) => lx(R.e[i])), y: idx.map((i) => ly(R.n[i])), z: idx.map((i) => R[zKey][i]) });
    const vals = P.values[S.element] || [];
    if (S.mode !== "collars" && range) {
      let idx = F.valid;
      if (S.mode === "anomaly" && S.thr != null) {
        const ctx = F.valid.filter((i) => vals[i] < S.thr);
        idx = F.valid.filter((i) => vals[i] >= S.thr);
        traces.push(Object.assign({ type: "scatter3d", mode: "markers", name: `< ${fmt(S.thr)} ppm`,
          marker: { size: Math.max(2, S.size - 2), color: C.lod, opacity: 0.25 }, hoverinfo: "skip" }, xyz(ctx)));
      }
      if (S.mode === "bars") traces.push(...bars3D(idx, vals, tmap, zKey, range, F));
      else if (S.mode === "traces") {
        const half = (S.cfg.defaults || {}).point_reading_half_length_m || 0.25;
        const x = [], y = [], z = [], col = [], cd = [];
        for (const i of idx) {
          const tr = tmap.get(R.hole[i]); if (!tr) continue;
          const a = R.from[i] != null && R.to[i] != null ? R.from[i] : R.depth[i] - half;
          const b = R.from[i] != null && R.to[i] != null ? R.to[i] : R.depth[i] + half;
          const p1 = posAt(tr, a), p2 = posAt(tr, b);
          if (!p1 || !p2) continue;
          const c = cval(vals[i]); const cu = pointCustom(i);
          x.push(lx(p1[0]), lx(p2[0]), null); y.push(ly(p1[1]), ly(p2[1]), null); z.push(p1[2], p2[2], null);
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

    // terrain: real DEM geometry + orthophoto texture (absolute frame only)
    const holesGeo = extent(cx, cy, cz, tx, ty, tz);
    const patches = terrainPatches();
    const flatZ = holesGeo ? holesGeo.z[1] : 0;
    const terr = terrainTraces(patches, flatZ);
    traces.push(...terr.traces);
    traces.push(...ip3D()); // v5.4 IP 3D inversion cells (absolute frame only)
    let geo = holesGeo;
    if (terr.ext.x.length) {
      const g0 = geo || { x: [Infinity, -Infinity], y: [Infinity, -Infinity], z: [Infinity, -Infinity] };
      geo = { x: [Math.min(g0.x[0], amin(terr.ext.x)), Math.max(g0.x[1], amax(terr.ext.x))],
        y: [Math.min(g0.y[0], amin(terr.ext.y)), Math.max(g0.y[1], amax(terr.ext.y))],
        z: [Math.min(g0.z[0], amin(terr.ext.z)), Math.max(g0.z[1], amax(terr.ext.z))] };
    }
    // discovered holes that cannot be placed in absolute 3D are never silently hidden: position
    // known, elevation unknown -> dashed vertical marker; no trajectory -> open collar marker
    if (!S.relative && geo) {
      const gx = [], gy = [], gz = [], gt = [], ox = [], oy = [], oz = [], ot = [];
      P.holes.forEach((h, i) => {
        if (!holeListed(i) || h.mode === "ABSOLUTE" || h.e == null || h.n == null) return;
        if (h.z == null) { gx.push(lx(h.e), lx(h.e), null); gy.push(ly(h.n), ly(h.n), null); gz.push(geo.z[1], geo.z[0], null); gt.push(`${h.id} · Z?`, "", ""); }
        else { ox.push(lx(h.e)); oy.push(ly(h.n)); oz.push(h.z); ot.push(h.id); }
      });
      if (gx.length) traces.push({ type: "scatter3d", mode: S.labels ? "lines+text" : "lines", x: gx, y: gy, z: gz, text: gt,
        textposition: "top center", textfont: { color: C.ink2, size: 10 }, line: { color: C.warning, width: 2, dash: "dash" },
        name: t("ghost_legend"), hovertemplate: `%{text}<br>${esc(t("ghost_hover"))}<extra></extra>`, showlegend: true });
      if (ox.length) traces.push({ type: "scatter3d", mode: S.labels ? "markers+text" : "markers", x: ox, y: oy, z: oz, text: ot,
        textposition: "top center", textfont: { color: C.ink2, size: 10 }, marker: { size: 5, color: C.ink2, symbol: "circle-open" },
        name: t("excluded_collars"), hovertemplate: `%{text}<br>${esc(t("excluded_hover"))}<extra></extra>`, showlegend: true });
    }
    // v5.2 camera auto-fit: the drawn drillholes (never planned / historical / unplaced holes) with their bars and
    // a margin; the DEM around them stays visible inside that box (plotly clips to the axis ranges). "Whole terrain"
    // shows the full loaded extent.
    let fit = null;
    if (holesGeo) {
      const L = S.barInfo ? S.barInfo.L : 0;
      const span = Math.max(holesGeo.x[1] - holesGeo.x[0], holesGeo.y[1] - holesGeo.y[0], 50);
      const m = Math.max(0.15 * span, 25) + L;
      const fx = [holesGeo.x[0] - m, holesGeo.x[1] + m], fy = [holesGeo.y[0] - m, holesGeo.y[1] + m];
      let z0 = holesGeo.z[0], z1 = holesGeo.z[1];
      for (const tt of terr.traces) {
        if (tt.type !== "mesh3d") continue;
        for (let k = 0; k < tt.x.length; k++) {
          const x = tt.x[k], y = tt.y[k], z = tt.z[k];
          if (z == null || x < fx[0] || x > fx[1] || y < fy[0] || y > fy[1]) continue;
          if (z < z0) z0 = z; if (z > z1) z1 = z;
        }
      }
      const mz = Math.max(0.05 * (z1 - z0), 5);
      fit = { x: fx, y: fy, z: [z0 - mz, z1 + mz] };
    }
    const view = !S.extentAll && fit ? fit : geo;
    if (view) traces.push(...northAndScale(view));
    if (view && S.mode === "bars") traces.push(...barReference(view));
    traces.push(...selectedTrace3D(zKey));
    return { traces, F, geo, view, fitted: view === fit && !!fit };
  }
  function extent(...arrs) {
    const [cx, cy, cz, tx, ty, tz] = arrs;
    const xs = cx.concat(tx).filter((v) => v != null), ys = cy.concat(ty).filter((v) => v != null), zs = cz.concat(tz).filter((v) => v != null);
    if (!xs.length || !zs.length) return null;
    const mm = (a) => [amin(a), amax(a)];
    return { x: mm(xs), y: mm(ys), z: mm(zs) };
  }
  function northAndScale(g) {
    const span = Math.max(g.x[1] - g.x[0], g.y[1] - g.y[0], 10);
    const L = niceStep(span);
    const x0 = g.x[0] + span * 0.05, y0 = g.y[1] - span * 0.08 - L, z0 = g.z[1] - (g.z[1] - g.z[0]) * 0.02;
    return [
      { type: "scatter3d", mode: "lines", x: [x0, x0, null, x0, x0 + L], y: [y0, y0 + L, null, y0, y0], z: [z0, z0, null, z0, z0],
        line: { color: C.accent, width: 5 }, hoverinfo: "skip", showlegend: false, name: "north/scale" },
      { type: "scatter3d", mode: "text", x: [x0, x0 + L / 2], y: [y0 + L * 1.12, y0 - span * 0.03], z: [z0, z0],
        text: ["N ↑", `${fmt(L)} m`], textfont: { color: C.accent, size: 13 }, hoverinfo: "skip", showlegend: false, name: "labels" },
    ];
  }
  const CAMERAS = {
    iso: { eye: { x: 1.5, y: -1.5, z: 1.1 }, up: { x: 0, y: 0, z: 1 }, projection: { type: "perspective" } },
    top: { eye: { x: 0, y: 0, z: 2.4 }, up: { x: 0, y: 1, z: 0 }, projection: { type: "orthographic" } },
    north: { eye: { x: 0, y: -2.4, z: 0.2 }, up: { x: 0, y: 0, z: 1 }, projection: { type: "perspective" } },
    east: { eye: { x: 2.4, y: 0, z: 0.2 }, up: { x: 0, y: 0, z: 1 }, projection: { type: "perspective" } },
  };
  // a flat scene (terrain patch kilometres wide, holes tens of metres deep) is viewed from closer
  function camera(name) {
    const c = CAMERAS[name], z = (S.aspect && S.aspect.z) || 0.6;
    const k = name === "top" ? 0.75 : z < 0.3 ? 0.7 + z : 1;
    return Object.assign({}, c, { eye: { x: c.eye.x * k, y: c.eye.y * k, z: c.eye.z * k } });
  }
  // true-coordinate tick labels for an axis drawn relative to the local origin
  function trueTicks(lo, hi, off) {
    const step = niceStep(hi - lo || 1), vals = [];
    for (let v = Math.ceil((lo + off) / step) * step; v <= hi + off + 1e-6 && vals.length < 12; v += step) vals.push(v - off);
    return { tickmode: "array", tickvals: vals, ticktext: vals.map((v) => Math.round(v + off).toLocaleString("en-US")) };
  }
  function render3D() {
    const vp = $("viewport");
    const { traces, F, view: geo, fitted } = build3D();
    let aspect = { x: 1, y: 1, z: 0.6 };
    if (geo) {
      const dx = geo.x[1] - geo.x[0] || 1, dy = geo.y[1] - geo.y[0] || 1, dz = (geo.z[1] - geo.z[0] || 1) * S.ve;
      const m = Math.max(dx, dy, dz);
      aspect = { x: dx / m, y: dy / m, z: Math.max(dz / m, 0.05) };
    }
    S.aspect = aspect;
    const axis = (title) => ({ title: { text: title, font: { color: C.ink2 } }, color: C.ink2, gridcolor: C.grid,
      zerolinecolor: C.grid, backgroundcolor: C.navy, showbackground: true, tickfont: { size: 10 },
      tickformat: ",.0f", nticks: 6 }); // full grid coordinates, never "5.1M"
    const d = S.P.dataset || {};
    const xa = axis(`${t("easting")} (m)`), ya = axis(`${t("northing")} (m)`);
    if (geo) { Object.assign(xa, trueTicks(geo.x[0], geo.x[1], S.origin.x)); Object.assign(ya, trueTicks(geo.y[0], geo.y[1], S.origin.y)); }
    if (fitted) { xa.range = geo.x.slice(); ya.range = geo.y.slice(); xa.autorange = false; ya.autorange = false; }
    const top = S.view === "top" && !S.relative;
    const layout = {
      paper_bgcolor: C.navy, plot_bgcolor: C.navy, font: { color: C.ink, family: "system-ui, Segoe UI, sans-serif" },
      margin: { l: 0, r: 0, t: 0, b: 0 }, uirevision: `${d.source_id}/${d.processed_at}/${S.relative}/${top}/${!!S.extentAll}`,
      legend: { x: 0.01, y: legendY3D(), yanchor: "bottom", bgcolor: "rgba(18,38,63,.8)", font: { color: C.ink, size: 11 }, orientation: "h" },
      scene: { xaxis: xa, yaxis: ya,
        // a short (true-scale) vertical axis gets fewer ticks so labels never overlap
        zaxis: Object.assign(axis(top ? "" : S.relative ? t("rel_axis") : `${t("elevation")} (m)`),
          { nticks: Math.max(2, Math.min(6, Math.round(aspect.z * 12))), showticklabels: !top },
          fitted ? { range: geo.z.slice(), autorange: false } : {}),
        aspectmode: "manual", aspectratio: aspect, bgcolor: C.navy, camera: camera(top ? "top" : "iso") },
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
    for (const p of terrainPatches()) { // terrain surface profile in the section band (real DEM only)
      if (p.flat) continue;
      const pts = [], st = S.ter.res, tol = p.cell * st * 0.75;
      for (let r = 0; r < p.ny; r += st) for (let c = 0; c < p.nx; c += st) {
        const z = p.z[r * p.nx + c]; if (z == null) continue;
        const [a, o] = proj(p.x0 + c * p.cell, p.y0 - r * p.cell);
        if (Math.abs(o) <= tol) pts.push([a, z]);
      }
      pts.sort((u, v) => u[0] - v[0]);
      const px = [], pz = [];
      pts.forEach((q, k) => { if (k && q[0] - pts[k - 1][0] > 3 * p.cell * st) { px.push(null); pz.push(null); } px.push(q[0]); pz.push(q[1]); });
      if (px.length) traces.push({ type: "scatter", mode: "lines", x: px, y: pz, line: { color: C.accent, width: 1.5 },
        name: `${t("terrain_profile")} · ${p.label || p.id}`, hovertemplate: "%{y:.1f} m<extra></extra>", showlegend: false });
    }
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
      if (isReadingCd(cd)) selectReading(cd[0]); // a reading (point, trace segment or assay bar): shown in 3D and 2D
      else if (Array.isArray(cd) && cd.length === 4) toggleFocus(cd[0]); // collar
      else if (typeof cd === "number") toggleFocus(cd);
    });
  }
  function info(F) {
    const P = S.P; const nrel = P.holes.filter((h) => h.mode === "RELATIVE").length;
    const parts = [`${F.valid.length.toLocaleString("en-US")} ${t("readings_shown")}`];
    if (F.lod.length) parts.push(`${F.lod.length} <LOD`);
    if (S.relative) parts.unshift(t("rel_banner"));
    else if (nrel) parts.push(`${nrel}: ${t("rel_notice")}`);
    if (S.showAll) parts.push(t("show_all_on"));
    if (!S.relative && terrainPatches().some((p) => p.flat)) parts.push(t("flat_notice"));
    if (S.relative && S.T && (S.T.patches || []).length) parts.push(t("terrain_abs_only"));
    const crs = (P.dataset || {}).crs || {};
    parts.push(crs.epsg ? `CRS EPSG:${crs.epsg}` : t("crs_unknown"));
    if (P.holes.some((h) => h.method === "STRAIGHT_ASSUMED")) parts.push(t("straight_note"));
    $("vpInfo").textContent = parts.join(" · ");
    const d = P.dataset || {};
    $("vpTitle").innerHTML = `<b>${esc(d.project_name)}</b><br>${esc(d.source_name)} · ${esc(S.element || "")}${d.synthetic ? ` · <span class="tag">${esc(t("demo_banner"))}</span>` : ""}`;
  }
  function renderViewport() {
    document.querySelectorAll("#cModes button").forEach((b) => b.classList.toggle("active", b.dataset.mode === S.mode));
    document.querySelectorAll("#cFrame button").forEach((b) => b.classList.toggle("active", b.dataset.frame === (S.relative ? "rel" : "abs")));
    document.querySelectorAll("#cView button[data-view]").forEach((b) => b.classList.toggle("active", b.dataset.view === S.view));
    $("secCtl").style.display = S.mode === "section" ? "" : "none";
    syncBarCtl();
    $("cutCtl").style.display = S.view === "cut" ? "" : "none";
    $("vSize").textContent = S.size; $("vVe").textContent = `${S.ve}×`; $("vOpacity").textContent = `${S.ter.opacity}%`;
    $("vpWrap").classList.toggle("relative-mode", S.relative);
    if (S.mode === "section") renderSection(); else render3D();
    renderLithLegend();
  }

  // ------------------------------------------------------------------ hole summary + terrain status (sidebar)
  function renderHoleSummary() {
    const a = (S.AU && S.AU.summary) || {};
    const box = $("holeSummary");
    if (!S.AU) { box.innerHTML = ""; return; }
    const b = (cls, key, n) => `<button type="button" class="badge ${cls}" data-goto="audit">${esc(t(key))}: <b class="num">${esc(n ?? 0)}</b></button>`;
    box.innerHTML = `<label>${esc(t("hole_inclusion"))}</label><div class="badges">
      ${b("", "h_discovered", a.holes_discovered)} ${b("good", "h_absolute", a.holes_absolute_3d)}
      ${b("warning", "h_relative", a.holes_relative_only)} ${b("critical", "h_excluded", a.holes_excluded)}
      ${a.collars_dem_derived ? b("", "h_dem_derived", a.collars_dem_derived) : ""}</div>`;
    box.querySelectorAll("[data-goto]").forEach((n) => { n.onclick = () => { S.tab = "audit"; renderBottom(); }; });
  }
  function renderTerrainStatus() {
    const r = S.TR || {};
    const rasters = r.rasters || [];
    const used = (what) => rasters.filter((x) => (x.used_for || []).includes(what)).map((x) => x.name);
    const found = (roles) => rasters.filter((x) => roles.includes(x.role)).map((x) => x.name);
    const dem = used("terrain geometry"), tex = used("terrain texture");
    const cc = r.collar_crs || {};
    const rows = [
      [t("ts_enabled"), r.status ? `${t("tstat_" + String(r.status).toLowerCase())}` : t("tstat_no_terrain")],
      [t("ts_dem"), dem.length ? dem.join(", ") : (found(["dem", "dsm"]).length ? `${t("ts_found_not_used")}: ${found(["dem", "dsm"]).join(", ")}` : t("ts_none"))
        + (!dem.length && r.dem_diagnosis && r.dem_diagnosis.reason ? ` — ${r.dem_diagnosis.reason}` : "")],
      [t("ts_ortho"), tex.length ? tex.join(", ") : (found(["ortho"]).length ? `${t("ts_found_not_used")}: ${found(["ortho"]).join(", ")}` : t("ts_none"))],
      [t("ts_crs"), `${cc.status || "—"}${cc.epsg ? ` · EPSG:${cc.epsg}` : ""}`],
      [t("ts_alignment"), r.message || "—"],
    ];
    // v5.1: separate statuses - DEM, orthophoto, collar elevation recovery, unified 3D
    const sx = Object.assign({}, r.statuses || {}, (((S.session && S.session.model) || {}).summary || {}).statuses || {});
    const code = (o) => (o && o.status ? tr("tout_" + String(o.status).toLowerCase(), o.status) : "—");
    if (sx.dem) rows.push([t("sx_dem"), code(sx.dem)]);
    if (sx.ortho) rows.push([t("sx_ortho"), code(sx.ortho) + (sx.ortho.reason ? ` — ${sx.ortho.reason}` : "")]);
    const ce = sx.collar_elevation;
    if (ce && ce.status) rows.push([t("sx_collar_elevation"), `${tr("cst_" + String(ce.status).toLowerCase(), ce.status)}${ce.missing ? ` (${ce.recovered || 0} / ${ce.missing})` : ""}${ce.reason ? ` — ${ce.reason}` : ""}`]);
    if (sx.unified && sx.unified.status) rows.push([t("sx_unified"), sx.unified.status]);
    $("terrainStatus").innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
    $("primaryDem").innerHTML = r.status && r.status !== "DISABLED" ? primaryDemHtml(r, false) : "";
    renderTerrainActions(r);
    const has = S.T && (S.T.patches || []).length;
    ["tOn", "tOv", "tOrtho", "tHs", "tOpacity", "tRes", "tCutAxis", "tCut"].forEach((id) => { $(id).disabled = !has; });
    $("terrainGrp").hidden = r.status === "DISABLED" && !has; // v4.9: project rasters are not read (Google Maps)
  }

  // Area-based terrain (v4.4): the initial import loads the terrain of one area (the largest collar
  // group); "Load terrain" adds the area selected in the Area filter, "Retry terrain" repeats an
  // incomplete terrain stage - both without re-reading the drillhole files.
  function selectedArea() { return S.P && S.area !== "" ? S.P.areas[Number(S.area)] : null; }
  function renderTerrainActions(r) {
    const box = $("terrainActions");
    if (!box) return;
    const m = (S.session && S.session.model) || {};
    const sm = m.summary || {};
    const groups = r.groups || [];
    const incomplete = (sm.incomplete_stages || []).some((k) => "DEFG".includes(k))
      || ["FAILED", "CANCELLED", "NOT_STARTED"].includes(String(r.status || ""));
    let html = groups.length ? `<div class="muted">${esc(t("terrain_groups"))}: ${groups.map((g) =>
      `${esc(g.label || g.id)} (${esc((g.holes || []).length)}) ${g.loaded ? "✓ " + esc(t("terrain_loaded")) : esc(t("terrain_not_loaded"))}`).join(" · ")}</div>` : "";
    if ((sm.incomplete_stages || []).length) html += `<div class="muted">${esc(t("incomplete_stages"))}: ${esc(sm.incomplete_stages.map((k) => tr("stg_" + k.toLowerCase(), k)).join(", "))}</div>`;
    const adv = $("advTerrain"); // v5.0: retry / load terrain are exceptional - Advanced options only
    if (adv) {
      adv.innerHTML = m.terrain_retry && !S.busy ? `<button type="button" id="btnTerrain">${esc(t(incomplete ? "terrain_retry" : "terrain_load"))}</button>
        <span class="muted">${esc(t("terrain_area"))}: ${esc(selectedArea() || t("terrain_area_default"))}</span>` : "";
      const b = $("btnTerrain");
      if (b) b.onclick = () => loadTerrain(selectedArea());
    }
    if (m.terrain_retry && !S.busy) html += demChoiceHtml(r) + crsConfirmHtml(r);
    box.innerHTML = html;
    box.querySelectorAll("[data-dem]").forEach((n) => { n.onclick = () => loadTerrain(selectedArea(), { dem: n.dataset.dem }); });
    box.querySelectorAll("[data-epsg]").forEach((n) => { n.onclick = () => confirmCrs(n.dataset.epsg); });
    const ce = $("btnCrsConfirm");
    if (ce) ce.onclick = () => confirmCrs($("crsEpsg").value);
  }
  // v4.6: several repository DEMs match differently named projects - the user picks one.
  function demChoiceHtml(r) {
    const ch = r.dem_choices || [];
    if (!ch.length) return "";
    return `<div class="notice"><b>${esc(t("dem_choice_title"))}</b><div class="muted small">${esc(t("dem_choice_help"))}</div>${ch.map((c) =>
      `<div>${esc(c.name)} <span class="muted small">${esc(c.crs || "")}${c.res ? ` · ${esc(fmt(c.res))} m` : ""}${c.size_mb != null ? ` · ${esc(c.size_mb)} MB` : ""} · ${esc(t("tr_collars"))} ${esc(c.collars_in_bounds ?? 0)}</span>
        <button type="button" data-dem="${esc(c.file_id)}">${esc(t("dem_choice_use"))}</button></div>`).join("")}</div>`;
  }
  // v4.6: the collar CRS is never taken from a DEM by name; the user confirms a suggestion or an EPSG code.
  function crsConfirmHtml(r) {
    const cc = r.collar_crs || {};
    if (cc.epsg && cc.status !== "PARTIAL") return "";
    const sug = r.crs_suggestions || [];
    let html = `<div class="notice"><b>${esc(t("crs_confirm_title"))}</b><div class="muted small">${esc(t("crs_confirm_help"))}</div>`;
    for (const g of sug) {
      html += `<div>EPSG:${esc(g.epsg)} <span class="muted small">${esc(t("crs_sug_inside"))} ${esc(g.collars_inside)} / ${esc(g.collars_total)} · ${esc(g.basis || "")}${
        g.source_text ? ` · ${esc(t("crs_sug_text"))}: ${esc(g.source_text)} (${esc(t(g.consistent_with_source_text ? "crs_sug_consistent" : "crs_sug_not_consistent"))})` : ""}</span>
        <button type="button" data-epsg="${esc(g.epsg)}">${esc(t("crs_confirm_use"))}</button></div>`;
    }
    html += `<div><label for="crsEpsg">EPSG</label> <input id="crsEpsg" inputmode="numeric" pattern="[0-9]{4,5}" size="7">
      <button type="button" id="btnCrsConfirm">${esc(t("crs_confirm_manual"))}</button></div></div>`;
    return html;
  }
  function renderEarly(e, pending) {
    const box = $("earlyBox");
    if (!e) { box.hidden = true; return; }
    const c = e.crs || {};
    const rep = e.repository || {};
    let html = `<b>${esc(t("early_title"))}</b><div>${esc(t("ts_crs"))}: ${esc(c.status || "—")}${c.epsg ? ` · EPSG:${esc(c.epsg)}` : ""}${c.text && !c.epsg ? ` · ${esc(c.text)}` : ""}</div>`;
    const legacy = rep.configured || (G.cfg && G.cfg.legacy_raster_terrain); // v4.9: no DEM repository line by default
    if (legacy) {
      html += `<div>${esc(t("repo_title"))}: ${rep.configured ? esc((rep.statuses || []).map((x) => tr("repo_st_" + String(x).toLowerCase(), x)).join(", ") || "—") : esc(t("repo_not_configured"))}`;
      html += (e.dem_candidates || []).length ? ` · ${esc(t("early_dems"))}: ${esc(e.dem_candidates.map((d) => `${d.name} (${tr("rm_" + d.match, d.match)})`).join(", "))}` : (rep.searched ? ` · ${esc(t("early_no_dems"))}` : "");
      html += "</div>";
    }
    if (pending && pending.epsg) html += `<div class="ok">${esc(t("early_crs_pending"))} EPSG:${esc(pending.epsg)}</div>`;
    else if (e.needs_crs_confirmation) {
      // v5.0: the DEM headers say inside which DEM the collars fall in its CRS - evidence offered with the one
      // question at the start (pre-filled, never applied without the user's confirmation)
      const cands = e.crs_candidates || [];
      if (cands.length || (e.dem_footprints || []).length) {
        html += `<div class="early-cands"><b>${esc(t("early_cand_title"))}</b>`;
        html += cands.length ? cands.slice(0, 3).map((c) => `<div>EPSG:${esc(c.epsg)} · ${esc(c.collars_inside)}/${esc(c.collars_total)} ${esc(t("early_cand_inside"))} · ${esc((c.rasters || []).slice(0, 2).join(", "))}${c.consistent_with_source_text ? ` · ${esc(t("early_cand_agrees"))}` : ""}
          <button type="button" class="early-use" data-epsg="${esc(c.epsg)}">${esc(t("early_cand_use"))}</button></div>`).join("")
          : `<div class="muted">${esc(t("early_cand_none"))}</div>`;
        html += `<div class="muted small">${esc(t("early_cand_basis"))}</div></div>`;
      }
      html += `<div class="muted small">${esc(legacy ? t("early_crs_help") : t("early_crs_help_map"))}</div><div><label for="earlyEpsg">EPSG</label> <input id="earlyEpsg" inputmode="numeric" pattern="[0-9]{4,5}" size="7">
        <button type="button" id="btnEarlyCrs">${esc(t("crs_confirm_manual"))}</button></div>`;
    }
    const fresh = box.__html !== html;
    setHtml(box, html); // a typed EPSG code is never reset by a progress refresh
    box.hidden = false;
    const b = $("btnEarlyCrs");
    if (b) b.onclick = () => confirmCrs($("earlyEpsg").value);
    box.querySelectorAll(".early-use").forEach((u) => { u.onclick = () => confirmCrs(u.dataset.epsg); });
    const top = (e.crs_candidates || [])[0];
    if (fresh && top && $("earlyEpsg") && !$("earlyEpsg").value) $("earlyEpsg").value = String(top.epsg);
  }
  async function confirmCrs(epsg) {
    const code = String(epsg || "").trim();
    if (!/^[0-9]{4,5}$/.test(code)) { setStatus("error", t("crs_invalid")); return; }
    if (!window.confirm(`${t("crs_confirm_q")} EPSG:${code}`)) return;
    if (S.busy) { // an import is running: the CRS is applied to it (before the model / terrain)
      const r = await apiPost("api/crs", { crs_epsg: Number(code) });
      if (r.status === 200) { renderEarly(S.lastEarly, { epsg: Number(code) }); setStatus("busy", r.data.message || t("early_crs_pending")); }
      else setStatus("error", (r.data && r.data.message) || t("crs_invalid"));
      return;
    }
    G.showCrsForm = false;
    if (!(S.session && S.session.model)) { // no model yet: kept in the session for the next import
      const r = await apiPost("api/crs", { crs_epsg: Number(code) });
      setStatus(r.status === 200 ? "ok" : "error", (r.data && r.data.message) || t("failed"));
      return;
    }
    await run("api/crs", { crs_epsg: Number(code), area: selectedArea() }, "crs"); // rebuild from session memory
  }
  // v5.0: choosing an area loads its finer terrain automatically when it is not loaded yet (no Load terrain click)
  function autoAreaTerrain() {
    const area = selectedArea();
    const m = (S.session && S.session.model) || {};
    if (!area || S.busy || !m.terrain_retry || !S.P) return;
    const holes = new Set(S.P.holes.filter((h) => S.P.areas[h.area] === area).map((h) => h.id));
    const groups = (S.TR && S.TR.groups) || [];
    const loaded = groups.some((g) => g.loaded && (g.holes || []).some((h) => holes.has(h)));
    const covered = groups.some((g) => (g.holes || []).some((h) => holes.has(h)));
    if (covered && !loaded) loadTerrain(area);
  }
  async function loadTerrain(area, extra) {
    if (S.busy) return;
    setStatus("busy", t("terrain_running"));
    await run("api/terrain", Object.assign({ area: area || null }, extra || {}), "terrain");
  }

  // ------------------------------------------------------------------ discovery & processing panel
  function driveLink(f) {
    const src = (S.DS && S.DS.source_type) || "";
    if (src !== "google_drive" || !f.file_id) return esc(f.name);
    return `<a href="https://drive.google.com/file/d/${encodeURIComponent(f.file_id)}/view" target="_blank" rel="noopener noreferrer">${esc(f.name)}</a>`;
  }
  // Google Drive access diagnostics: every folder, shortcut or file the run could not read, with
  // the actual HTTP status, Google reason, operation, retries and what to do (never guessed).
  const tr = (k, fallback) => I18N[k] || fallback || k;
  const RUN_CLASS = { COMPLETE_SUCCESS: "good", SUCCESS: "good", PARTIAL_SUCCESS: "warning", FAILED: "critical" };
  function runBadge(rs) {
    return rs ? `<span class="badge ${RUN_CLASS[rs] || ""}">${esc(t("run_" + String(rs).toLowerCase()))}</span>` : "";
  }
  function safeDriveUrl(u) {
    return typeof u === "string" && /^https:\/\/drive\.google\.com\/(drive\/folders|file\/d)\/[A-Za-z0-9_-]+(\/view)?$/.test(u) ? u : null;
  }
  function accessHtml(D, standalone) {
    const issues = (D && D.access_issues) || [], L = (D && D.listing) || {};
    const failed = D && D.run_status === "FAILED";
    let html = `<div class="access"><h3>${standalone ? "" : esc(t("access_title"))} ${issues.length ? runBadge(D && D.run_status) : ""}</h3>`;
    if (!issues.length) html += `<p class="muted">✓ ${esc(t("access_all_ok"))}</p>`;
    else {
      html += `<p class="muted small">${esc(t(failed ? "access_help_failed" : "access_help_short"))}</p>
        <table class="grid access-issues"><tr><th>${esc(t("a_item"))}</th><th>${esc(t("a_operation"))}</th><th>${esc(t("a_http"))}</th>
        <th>${esc(t("a_category"))}</th><th>${esc(t("a_retries"))}</th><th>${esc(t("a_status"))}</th><th>${esc(t("a_resolution"))}</th></tr>`;
      for (const i of issues.slice(0, 300)) {
        const url = safeDriveUrl(i.link);
        const label = esc(i.name || i.path || "—");
        const name = url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${label}</a>` : label;
        const modes = (i.modes_tried || []).map((m) => `${m.mode}: ${m.http_status ?? "—"} ${m.reason || ""}`.trim()).join(" · ");
        html += `<tr class="${i.essential ? "essential" : ""}">
          <td>${name} <span class="muted small">(${esc(t("ak_" + (i.kind || "folder")))}${i.essential ? `, ${esc(t("a_essential"))}` : ""})</span>
            <div class="muted small">${esc(i.path || "")}</div></td>
          <td>${esc(tr("op_" + (i.operation || ""), i.operation || "—"))}</td>
          <td><span class="reason">${i.http_status != null ? `HTTP ${esc(i.http_status)}` : "—"}${i.reason ? ` · ${esc(i.reason)}` : ""}</span>
            ${i.google_message ? `<div class="muted small">${esc(i.google_message)}</div>` : ""}
            ${modes ? `<div class="muted small">${esc(t("a_modes"))}: ${esc(modes)}</div>` : ""}
            ${i.request ? `<div class="muted small">${esc(t("a_request"))}: ${esc(reqText(i.request))}${i.request.request_id ? ` · ${esc(t("a_request_id"))}: ${esc(i.request.request_id)}` : ""}</div>` : ""}</td>
          <td>${esc(tr("cat_" + (i.category || "other"), i.category))}<div class="muted small">${esc(i.code || "")}</div></td>
          <td class="n">${esc(i.retries ?? 0)}</td>
          <td>${esc(tr("fs_" + String(i.final_status || "").toLowerCase(), i.final_status))}</td>
          <td>${esc(tr("res_" + (i.category === "backend" && i.code === "DRIVE_ERROR" ? "drive_backend_error" : String(i.code || "").toLowerCase()), i.resolution || ""))}</td></tr>`;
      }
      html += "</table>";
      if (issues.length > 300) html += `<p class="muted">+${issues.length - 300}</p>`;
    }
    if (!standalone) {
      const tiers = L.folders_by_tier || [];
      const rq = L.requests || {};
      const parts = [
        tiers.length ? `${t("sc_priority")} ${tiers[0] ?? 0} · ${t("sc_neutral")} ${tiers[1] ?? 0} · ${t("sc_other")} ${tiers[2] ?? 0}` : "",
        `${t("sc_skipped_folders")} ${L.skipped_folders ?? 0}`, `${t("sc_not_relevant")} ${L.not_relevant ?? 0}`,
        `${t("sc_duplicates")} ${L.duplicates ?? 0}`,
        L.listing_mode ? `${t("sc_mode")} ${L.listing_mode}` : "",
        rq.requests != null ? `${t("sc_requests")} ${rq.requests} · ${t("sc_retries")} ${rq.retries ?? 0} · ${t("sc_rate_limited")} ${rq.rate_limited ?? 0}` : "",
        rq.backend_errors ? `${t("sc_backend")} ${rq.backend_errors} · ${t("sc_fallback_count")} ${rq.fallbacks ?? 0}` : "",
        (L.strategies_disabled || []).length ? `${t("sc_disabled")}: ${L.strategies_disabled.join(", ")}` : "",
        L.circuit_open ? t("sc_circuit") : "", L.folders_not_listed ? `${t("sc_not_listed")} ${L.folders_not_listed}` : "",
        L.media_skipped ? `${t("sc_media")} ${L.media_skipped}` : "",
        L.incomplete_search ? t("sc_incomplete") : "",
      ].filter(Boolean);
      html += `<p class="muted small">${esc(t("sc_title"))}: ${esc(parts.join(" · "))}</p>`;
      const list = (title, arr) => (arr && arr.length ? `<details><summary>${esc(title)} (${arr.length})</summary><ul>${arr.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></details>` : "");
      html += list(t("sc_not_relevant_list"), L.other_skipped) + list(t("sc_duplicates_list"), L.duplicate_paths);
      if ((L.mode_fallbacks || []).length) html += `<p class="muted small">${esc(t("sc_fallbacks"))}: ${esc(L.mode_fallbacks.map((f) => `${(f.tried || []).map((x) => x.mode).join(", ")} → ${f.used}`).join("; "))}</p>`;
    }
    return html + "</div>";
  }
  function renderDiscovery() {
    const D = S.DS;
    if (!D) { $("discoveryBody").innerHTML = `<div class="muted">${esc(t("no_dataset"))}</div>`; return; }
    const icon = { done: "✓", warning: "!", missing: "✕", pending: "…" };
    let html = `<h2>${esc(t("discovery_title"))} ${runBadge(D.run_status)}</h2>`;
    if (!(D.steps || []).length) { $("discoveryBody").innerHTML = html + accessHtml(D, true); return; }
    html += `<table class="grid steps"><tr><th></th><th>${esc(t("step"))}</th><th>n</th><th>${esc(t("details"))}</th></tr>`;
    for (const st of D.steps || []) {
      const fst = (f) => f.outcome ? tr("tout_" + String(f.outcome).toLowerCase(), f.outcome) : f.status;
      const files = (st.files || []).slice(0, 40).map((f) => `${driveLink(f)}${f.status ? ` <span class="muted">(${esc(fst(f))}${f.used ? `, ${esc(t("used"))}` : ""})</span>` : ""}<span class="muted small"> ${esc(f.path || "")}</span>`).join("<br>");
      const outcome = st.outcome ? `<b>${esc(tr("tout_" + String(st.outcome).toLowerCase(), st.outcome))}</b>${st.detail || files ? " · " : ""}` : "";
      const more = (st.files || []).length > 40 ? `<br><span class="muted">+${(st.files || []).length - 40}</span>` : "";
      html += `<tr class="st-${esc(st.state)}"><td class="state">${icon[st.state] || ""}</td><td>${esc(t("ds_" + st.key))}</td>
        <td class="n">${esc(st.count ?? "")}</td><td>${outcome}${st.detail ? esc(st.detail) : ""}${files ? `<div class="files">${files}${more}</div>` : (st.state === "missing" && !st.detail && !st.outcome ? esc(t("ds_missing")) : "")}</td></tr>`;
    }
    html += "</table>";
    html += planHtml(D);
    html += datasetsHtml(D);
    if ((D.stages || []).length) html += `<h3>${esc(t("stages_title"))}</h3>${stagesHtml(D.stages)}`;
    html += accessHtml(D, false);
    if (D.diagnostic && D.diagnostic.id) html += `<h3>${esc(t("diag_title"))}</h3>${diagHtml(Object.assign({}, D.diagnostic, { stages: null }))}`;
    if ((D.table_failures || []).length) {
      html += `<h3>${esc(t("ds_table_failures"))}</h3><table class="grid"><tr><th>${esc(t("file"))}</th><th>${esc(t("tables"))}</th><th>${esc(t("diag_exception"))}</th></tr>${
        D.table_failures.map((f) => `<tr><td>${esc(f.file)}${f.sheet ? ` [${esc(f.sheet)}]` : ""}</td><td>${esc(f.kind || "")}</td><td>${esc(f.exception_type || "")}</td></tr>`).join("")}</table>`;
    }
    if ((D.file_reports || []).length) html += `<details><summary>${esc(t("ds_files_read"))} (${D.file_reports.length})</summary>${filesTable(D.file_reports)}</details>`;
    const sm = ((S.session || {}).model || {}).summary || {};
    html += `<p class="muted small">${esc(t("ds_resources"))}: ${esc(t("ds_read_mb"))} ${esc(sm.terrain_read_mb ?? "—")} MB · ${esc(t("ds_peak_mb"))} ${esc(sm.peak_rss_mb ?? "—")} MB</p>`;
    $("discoveryBody").innerHTML = html;
  }

  // ------------------------------------------------------------------ data completeness / inclusion audit / terrain source
  const yes = (v) => (v === true ? "✓" : v === false ? "✗" : v ?? "");
  function reasonText(codes) {
    return String(codes || "").split(";").map((c) => c.trim()).filter(Boolean).map((c) => t("reason_" + c)).join("; ");
  }
  function renderAudit() {
    const A = S.AU, holes = (A && A.holes) || [], a = (A && A.summary) || {};
    let html = `<div class="badges">
      <span class="badge">${esc(t("h_discovered"))}: <b class="num">${esc(a.holes_discovered ?? 0)}</b></span>
      <span class="badge good">${esc(t("h_absolute"))}: <b class="num">${esc(a.holes_absolute_3d ?? 0)}</b></span>
      <span class="badge warning">${esc(t("h_relative"))}: <b class="num">${esc(a.holes_relative_only ?? 0)}</b></span>
      <span class="badge critical">${esc(t("h_excluded"))}: <b class="num">${esc(a.holes_excluded ?? 0)}</b></span>
      <span class="badge">${esc(t("h_filtered"))}: <b class="num">${esc(a.holes_filtered_out ?? 0)}</b></span>
      <span class="badge">${esc(t("h_dem_derived"))}: <b class="num">${esc(a.collars_dem_derived ?? 0)}</b></span></div>
      <div class="badges">
      <span class="badge good">${esc(t("h_verified"))}: <b class="num">${esc(a.holes_verified_drilled ?? 0)}</b></span>
      <span class="badge">${esc(t("h_planned"))}: <b class="num">${esc(a.holes_planned ?? 0)}</b></span>
      <span class="badge">${esc(t("h_historical"))}: <b class="num">${esc(a.holes_historical ?? 0)}</b></span>
      <span class="badge warning">${esc(t("h_unverified"))}: <b class="num">${esc(a.holes_unverified ?? 0)}</b></span>
      <span class="badge warning">${esc(t("h_duplicates"))}: <b class="num">${esc(a.holes_duplicate_ids ?? 0)}</b></span></div>`;
    // data completeness: how many discovered holes have each input
    const fields = [["pXRF_File_Found", "c_pxrf"], ["Collar_Easting_Found", "c_e"], ["Collar_Northing_Found", "c_n"],
      ["Collar_Elevation_Found", "c_z"], ["Azimuth_Found", "c_az"], ["Dip_Found", "c_dip"], ["EOH_Found", "c_eoh"], ["Downhole_Survey_Found", "c_survey"]];
    html += `<h2>${esc(t("data_completeness"))}</h2><table class="grid completeness"><tr>${fields.map(([, k]) => `<th>${esc(t(k))}</th>`).join("")}</tr><tr>${fields
      .map(([f]) => `<td class="n">${holes.filter((h) => h[f]).length} / ${holes.length}</td>`).join("")}</tr></table>`;
    // inclusion report, with a live column for holes hidden by the current filters
    const idxOf = new Map((S.P ? S.P.holes : []).map((h, i) => [h.id, i]));
    // v5.2: pXRF depth coverage per hole (first / last depth, candidate missing depths, invalid readings) and render status
    const cov = new Map(((S.P && S.P.completeness) || []).map((r) => [r.Hole_ID, r]));
    const cols = [["Hole_ID", "c_hole"], ["Area", "area"], ["Hole_Class", "c_class"], ["Hole_Status", "c_status"], ["pXRF_File_Found", "c_pxrf"],
      ["Collar_Easting_Found", "c_e"], ["Collar_Northing_Found", "c_n"], ["Collar_Elevation_Found", "c_z"], ["Azimuth_Found", "c_az"],
      ["Dip_Found", "c_dip"], ["EOH_Found", "c_eoh"], ["Downhole_Survey_Found", "c_survey"], ["pXRF_Readings", "readings"],
      ["First_Depth", "c_first"], ["Last_Depth", "c_last"], ["Candidate_Missing_Depths", "c_cand_missing"], ["Invalid_Readings", "c_invalid"],
      ["Included_Absolute_3D", "c_abs"],
      ["Relative_Preview_Only", "c_rel"], ["Elevation_Source", "c_zsrc"], ["Measured_Elevation", "c_zmeas"], ["DEM_Elevation", "c_zdem"],
      ["DEM_Discrepancy_m", "c_dz"], ["Exclusion_Reason", "c_reason"], ["Notes", "c_notes"], ["Duplicate_ID", "c_dup"]];
    html += `<h2>${esc(t("inclusion_report"))} (${holes.length})</h2><div class="muted small">${esc(t("inclusion_help"))}</div>
      <table class="grid audit"><tr>${cols.map(([, k]) => `<th>${esc(t(k))}</th>`).join("")}<th>${esc(t("c_render"))}</th><th>${esc(t("c_hidden"))}</th></tr>`;
    for (const h of holes) {
      const i = idxOf.get(h.Hole_ID);
      const drawn = h.Included_Absolute_3D || h.Relative_Preview_Only;
      const hidden = !S.P || !drawn || i == null ? "" : !holeListed(i) ? t("yes_filter")
        : h.Relative_Preview_Only && !S.relative ? t("yes_rel_frame") : "";
      const cls = h.Included_Absolute_3D ? "row-ok" : h.Relative_Preview_Only ? "row-warn" : "row-bad";
      const cv = cov.get(h.Hole_ID) || {};
      const render = hidden ? t("render_hidden") : t(h.Included_Absolute_3D ? "render_abs" : h.Relative_Preview_Only ? "render_rel" : "render_none");
      html += `<tr class="${cls}">${cols.map(([f]) => {
        let v = ["First_Depth", "Last_Depth", "Candidate_Missing_Depths", "Invalid_Readings"].includes(f) ? cv[f] : h[f];
        if (f === "Exclusion_Reason" || f === "Notes") v = reasonText(v) + (f === "Notes" && h.Possible_Typo_Of ? `${v ? "; " : ""}${t("typo_of")} ${h.Possible_Typo_Of}` : "");
        else if (f === "Hole_Status") v = v ? t("hs_" + String(v).toLowerCase()) : "";
        else if (f === "Hole_Class") v = v ? tr("hc_" + String(v).toLowerCase(), v) : "";
        else if (typeof v === "number") v = fmt(v);
        return `<td>${esc(yes(v))}</td>`;
      }).join("")}<td>${esc(render)}</td><td>${esc(hidden)}</td></tr>`;
    }
    html += "</table>";
    html += renderTerrainSource();
    $("auditBody").innerHTML = html;
    const apply = $("btnRoles");
    if (apply) apply.onclick = applyRoles;
  }
  function demDiagnosisHtml(dd) {
    if (!dd || !(dd.checks || []).length) return "";
    const icon = { OK: "✓", FAILED: "✕", "N/A": "–" };
    return `<h3>${esc(t("dem_diag_title"))}</h3>${dd.reason ? `<div class="notice"><b>${esc(t("dem_diag_reason"))}:</b> ${esc(dd.reason)}</div>` : ""}
      <table class="grid"><tr><th></th><th>${esc(t("step"))}</th><th>${esc(t("details"))}</th></tr>${dd.checks.map((c) =>
      `<tr class="st-${c.status === "OK" ? "done" : c.status === "FAILED" ? "missing" : "pending"}"><td>${icon[c.status] || ""}</td><td>${esc(tr("ddc_" + c.check, c.check))}</td><td class="small">${esc(c.detail)}</td></tr>`).join("")}</table>`;
  }
  function repositoryHtml(rep) {
    if (!rep || !rep.configured) return "";
    let html = `<h3>${esc(t("repo_title"))}</h3><div class="muted small">${esc(t("repo_projects"))}: ${esc((rep.projects || []).map((p) => `${p.name} (${p.source})`).join("; ") || "—")}</div>
      <table class="grid"><tr><th>#</th><th>${esc(t("status"))}</th><th>${esc(t("repo_rasters"))}</th><th>${esc(t("repo_matched"))}</th><th>${esc(t("repo_spatial"))}</th><th>${esc(t("repo_not_matched"))}</th><th>${esc(t("tr_note"))}</th></tr>`;
    for (const x of rep.repositories || []) {
      html += `<tr><td>${esc(x.index)}</td><td>${esc(tr("repo_st_" + String(x.status || "").toLowerCase(), x.status))}</td><td class="n">${esc(x.rasters)}</td>
        <td>${esc((x.matched || []).join(", ") || "—")}</td><td>${esc((x.spatial_candidates || []).join(", ") || "—")}</td><td class="n">${esc(x.not_matched)}</td>
        <td class="small">${esc(x.message || "")}${x.unlisted ? ` · ${esc(t("repo_unlisted"))} ${esc(x.unlisted)}` : ""}</td></tr>`;
    }
    html += "</table>";
    if (rep.ambiguous) html += `<div class="notice">${esc(t("repo_ambiguous"))}: ${esc((rep.match_groups || []).join(", "))}</div>`;
    return html;
  }
  function rasterChecksHtml(x) {
    let h = "";
    const nc = x.name_check || {};
    const bad = Object.entries(nc).filter(([, v]) => v && v.status && v.status !== "MATCH");
    if (Object.keys(nc).length) h += `<div>${esc(t("name_check"))}: ${bad.length ? esc(bad.map(([k, v]) => `${k} ${v.status}${v.metadata != null ? ` (${v.metadata})` : ""}`).join("; ")) : esc(t("name_check_ok"))}</div>`;
    const L = x.layout;
    if (L) h += `<div>${esc(t("layout"))}: ${esc(L.kind)}${L.block ? ` · ${esc(L.block.join("×"))}` : ""}${(L.overviews || []).length ? ` · ov ${esc(L.overviews.join(","))}` : ""}</div>`;
    if (L && L.cog_hint) h += `<div class="notice">${esc(t("cog_required"))}<pre class="small">${esc(L.cog_hint)}</pre></div>`;
    return h;
  }
  // v5.1: the primary DEM (highest-priority candidate): decision, first failed check, bytes and budget left
  function primaryDemHtml(r, full) {
    const c = (r.dem_candidates || [])[0];
    if (!c) return (r.rasters || []).length || (r.repository || {}).configured ? `<div class="pdem"><b>${esc(t("pd_title"))}</b>: ${esc(t("pd_none"))}</div>` : "";
    const dec = c.decision === "SELECTED" ? t("pd_selected") : c.decision === "REJECTED" ? t("pd_rejected") : t("pd_not_used");
    let h = `<div class="pdem ${c.decision === "SELECTED" ? "ok" : c.decision === "REJECTED" ? "bad" : ""}"><b>${esc(t("pd_title"))}</b>: ${driveLink(c)}
      <span class="muted small">${esc(c.tier_label || "")}${c.size_mb != null ? ` · ${esc(c.size_mb)} MB` : ""}</span>
      <div>${esc(dec)}${c.first_failed ? ` — ${esc(t("pd_first_failed"))}: <b>${esc(tr("chk_" + c.first_failed, c.first_failed))}</b>` : ""}</div>
      <div class="small">${esc(c.reason || "")}</div>
      <div class="muted small">${esc(t("pd_read"))} ${esc(c.bytes_read_mb ?? 0)} MB${c.budget_remaining_mb != null ? ` · ${esc(t("pd_budget_left"))} ${esc(c.budget_remaining_mb)} MB` : ""}${c.layout ? ` · ${esc(c.layout)}` : ""}${c.crs ? ` · ${esc(c.crs)}` : ""}</div>`;
    if (full) h += checksHtml(c.checks);
    return h + "</div>";
  }
  function checksHtml(checks) {
    return `<ol class="checks small">${(checks || []).map((k) => `<li class="${k.status === "FAILED" ? "bad" : k.status === "WARNING" ? "warn" : ""}">${esc(tr("chk_" + k.check, k.check))}: ${esc(k.status)}${k.detail ? ` — ${esc(k.detail)}` : ""}</li>`).join("")}</ol>`;
  }
  function demCandidatesHtml(cands) {
    if (!cands || !cands.length) return "";
    return `<h2>${esc(t("pd_candidates"))}</h2><table class="grid"><tr><th>${esc(t("pd_rank"))}</th><th>${esc(t("file"))}</th><th>MB</th><th>${esc(t("layout"))}</th><th>CRS</th>
      <th>${esc(t("tr_collars"))}</th><th>${esc(t("tr_content"))}</th><th>${esc(t("pd_read"))} MB</th><th>${esc(t("pd_decision"))}</th><th>${esc(t("pd_checks"))}</th></tr>${cands.map((c) => {
        const smp = c.sample || {};
        return `<tr><td class="n">${esc(c.rank)}</td><td>${driveLink(c)}<div class="muted small">${esc(c.tier_label || "")} · ${esc(c.source || "")}</div></td><td class="n">${esc(c.size_mb ?? "—")}</td>
        <td class="small">${esc(c.driver || "")} ${esc(c.width ?? "")}×${esc(c.height ?? "")} ${esc(c.dtype || "")}<div>${esc(c.layout || "")}${c.res ? ` · ${esc(fmt(c.res))} m` : ""}</div></td>
        <td class="small">${esc(c.crs || "—")}${(c.vertical || {}).metadata || (c.vertical || {}).name ? `<div>${esc(t("chk_vertical_datum"))}: ${esc((c.vertical || {}).metadata || "—")} / ${esc((c.vertical || {}).name || "—")}</div>` : ""}</td>
        <td class="n">${esc(c.collars_valid ?? 0)} / ${esc(c.collars_in_bounds ?? 0)}</td>
        <td class="small">${esc(c.content || "—")}${smp.p2 != null ? `<div>p2 ${esc(smp.p2)} · p98 ${esc(smp.p98)}</div>` : ""}${smp.windows ? `<div>${esc(smp.windows_with_data)}/${esc(smp.windows)}</div>` : ""}</td>
        <td class="n">${esc(c.bytes_read_mb ?? 0)}${c.budget_remaining_mb != null ? `<div class="muted small">${esc(t("pd_budget_left"))} ${esc(c.budget_remaining_mb)}</div>` : ""}</td>
        <td>${esc(c.decision === "SELECTED" ? t("pd_selected") : c.decision === "REJECTED" ? t("pd_rejected") : t("pd_not_used"))}${c.first_failed ? `<div class="small"><b>${esc(tr("chk_" + c.first_failed, c.first_failed))}</b></div>` : ""}</td>
        <td><details><summary class="small">${esc(c.reason || "")}</summary>${checksHtml(c.checks)}</details></td></tr>`;
      }).join("")}</table>`;
  }
  function budgetsHtml(b) {
    const keys = Object.keys(b || {});
    if (!keys.length) return "";
    return `<h3>${esc(t("bud_title"))}</h3><table class="grid"><tr><th>${esc(t("bud_purpose"))}</th><th>${esc(t("bud_budget"))}</th><th>${esc(t("bud_used"))}</th><th>${esc(t("bud_left"))}</th><th>${esc(t("stg_requests"))}</th><th>${esc(t("stg_seconds"))}</th><th>${esc(t("bud_stopped"))}</th></tr>${keys
      .map((k) => { const x = b[k]; return `<tr><td>${esc(tr("bud_" + k, k))}</td><td class="n">${esc(x.budget_mb ?? "—")}</td><td class="n">${esc(x.used_mb)}</td><td class="n">${esc(x.remaining_mb ?? "—")}</td><td class="n">${esc(x.requests)}</td><td class="n">${esc(x.seconds)}</td><td>${esc(x.exhausted || "")}</td></tr>`; }).join("")}</table>`;
  }
  function collarElevHtml(rows) {
    if (!rows || !rows.length) return "";
    const n = (v) => (v == null ? "—" : fmt(v));
    return `<details><summary><b>${esc(t("ce_title"))}</b> (${esc(rows.length)})</summary><table class="grid"><tr><th>${esc(t("ce_hole"))}</th><th>E</th><th>N</th><th>${esc(t("ce_coverage"))}</th><th>${esc(t("ce_original"))}</th>
      <th>${esc(t("ce_sampled"))}</th><th>${esc(t("ce_vertical"))}</th><th>${esc(t("ce_final"))}</th><th>${esc(t("ce_reason"))}</th></tr>${rows.map((c) =>
      `<tr><td>${esc(c.hole)}</td><td class="n">${esc(n(c.easting))}</td><td class="n">${esc(n(c.northing))}</td><td>${esc(c.coverage)}</td>
        <td class="n">${esc(n(c.original_elevation))}${c.original_source ? ` <span class="muted small">${esc(c.original_source)}</span>` : ""}</td>
        <td class="n">${esc(n(c.sampled_elevation))}</td><td>${esc(c.vertical_status || "—")}${c.dz_m != null ? ` <span class="muted small">ΔZ ${esc(c.dz_m)}</span>` : ""}</td>
        <td>${esc(c.final_source)}${c.final_elevation != null ? ` ${esc(fmt(c.final_elevation))}` : ""}</td><td class="small">${esc(c.reason || "")}</td></tr>`).join("")}</table></details>`;
  }
  // v5.0: why each DEM / orthophoto of the 3D scene was selected - from its verified metadata
  function selectionHtml(sel) {
    if (!sel || !sel.length) return "";
    const why = (w) => {
      const lbl = tr("sel_" + String(w.code).toLowerCase(), w.code);
      const bits = [w.text, w.n != null ? (w.code === "RESOLUTION" ? `${fmt(w.n)} m` : w.n) : null,
        w.valid != null ? `${t("sel_valid")} ${w.valid}` : null, w.alignment, w.status, w.range_reads,
        w.cog_required ? t("sel_cog_required") : null].filter((x) => x != null && x !== "");
      return `${esc(lbl)}${bits.length ? `: ${esc(bits.join(" · "))}` : ""}`;
    };
    return `<h2>${esc(t("sel_title"))}</h2><table class="grid"><tr><th>${esc(t("file"))}</th><th>${esc(t("tr_used"))}</th><th>${esc(t("sel_reasons"))}</th></tr>${sel
      .map((x) => `<tr><td>${esc(x.name)}<div class="muted small">${esc(x.source || "")}</div></td><td>${esc((x.used_for || []).join(", "))}</td><td class="small"><ul>${(x.reasons || []).map((w) => `<li>${why(w)}</li>`).join("")}</ul></td></tr>`).join("")}</table>`;
  }
  function renderTerrainSource() {
    const r = S.TR;
    if (!r) return "";
    const cc = r.collar_crs || {};
    let html = `<h2>${esc(t("terrain_source"))}</h2><dl class="kv"><dt>${esc(t("ts_enabled"))}</dt><dd>${esc(t("tstat_" + String(r.status || "NO_TERRAIN").toLowerCase()))}</dd>
      <dt>${esc(t("ts_alignment"))}</dt><dd>${esc(r.message || "—")}</dd>
      <dt>${esc(t("ts_crs"))}</dt><dd>${esc(cc.status || "—")}${cc.epsg ? ` · EPSG:${esc(cc.epsg)}` : ""}</dd>
      <dt>${esc(t("ts_read"))}</dt><dd>${esc(r.bytes_read_mb ?? 0)} MB · ${esc(r.requests ?? 0)} · ${esc(r.seconds ?? 0)} s</dd></dl>`;
    (r.hints || []).forEach((h) => { html += `<div class="notice">${esc(h)}</div>`; });
    html += primaryDemHtml(r, true);
    html += selectionHtml(r.selection);
    html += demCandidatesHtml(r.dem_candidates);
    html += demDiagnosisHtml(r.dem_diagnosis);
    html += budgetsHtml(r.budgets);
    html += collarElevHtml(r.collar_elevations);
    html += repositoryHtml(r.repository);
    const prev = ((S.session && S.session.mapping) || {}).terrain_roles || {};
    const roleOpts = [["", t("role_auto")], ["dem", "DEM/DTM"], ["dsm", "DSM"], ["ortho", t("role_ortho")], ["ignore", t("role_ignore")]];
    html += `<table class="grid"><tr><th>${esc(t("file"))}</th><th>MB</th><th>${esc(t("tr_content"))}</th><th>${esc(t("tr_role"))}</th><th>${esc(t("status"))}</th>
      <th>CRS</th><th>${esc(t("tr_alignment"))}</th><th>${esc(t("tr_collars"))}</th><th>${esc(t("tr_used"))}</th><th>${esc(t("tr_note"))}</th><th>${esc(t("tr_override"))}</th></tr>`;
    for (const x of r.rasters || []) {
      html += `<tr><td>${driveLink(x)}<div class="muted small">${esc(x.path)}</div></td><td class="n">${esc(x.size_mb)}</td><td>${esc(x.content || "")}</td>
        <td>${esc(x.role || "—")}${x.name_role ? ` <span class="muted small">(${esc(t("tr_name"))}: ${esc(x.name_role)})</span>` : ""}</td><td>${esc(x.status)}</td>
        <td>${esc(x.crs || "—")}</td><td>${esc(x.alignment || "")}</td><td class="n">${esc(x.collars_valid ?? 0)} / ${esc(x.collars_in_bounds ?? 0)}</td>
        <td>${esc((x.used_for || []).join(", "))}</td><td class="small">${esc(x.note || "")}${rasterChecksHtml(x)}</td>
        <td>${sel("role", roleOpts, prev[x.file_id] || "", `data-fid="${esc(x.file_id)}"`)}</td></tr>`;
    }
    html += `</table><button type="button" id="btnRoles">${esc(t("apply_roles"))}</button>`;
    if ((r.vertical || []).length) html += `<h2>${esc(t("vertical_check"))}</h2><table class="grid"><tr><th>${esc(t("file"))}</th><th>${esc(t("tr_role"))}</th><th>n</th><th>median ΔZ</th><th>max |ΔZ|</th><th>${esc(t("status"))}</th></tr>${r.vertical
      .map((v) => `<tr><td>${esc(v.file)}</td><td>${esc(v.role)}</td><td class="n">${esc(v.reference_collars)}</td><td class="n">${esc(v.median_dz_m ?? "—")}</td><td class="n">${esc(v.max_abs_dz_m ?? "—")}</td><td>${esc(v.status)}</td></tr>`).join("")}</table>`;
    if ((r.other_files || []).length) html += `<h2>${esc(t("other_geo_files"))}</h2><table class="grid">${r.other_files
      .map((f) => `<tr><td>${driveLink(f)}</td><td>${esc(f.kind)}</td><td>${esc(f.status)}</td><td class="small">${esc(f.note)}</td></tr>`).join("")}</table>`;
    return html;
  }
  async function applyRoles() {
    const roles = {};
    document.querySelectorAll('#auditBody select[data-k="role"]').forEach((s) => { if (s.value) roles[s.dataset.fid] = s.value; });
    const req = (S.session && S.session.request) || currentInputs();
    const mapping = Object.assign({}, (S.session && S.session.mapping) || {}, { terrain_roles: roles });
    $("fUrl").value = req.source_url || $("fUrl").value;
    await run("api/process", Object.assign(currentInputs(), { mapping }), false);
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
      const lo = amin(xs), hi = amax(xs), nb = Math.min(40, Math.max(8, Math.round(Math.sqrt(xs.length))));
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
      const lv = logTicks(Math.log10(amin(pos)), Math.log10(amax(pos)));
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
    const cols = ["Hole_ID", "Area", "Total_Depth", "First_Depth", "Last_Depth", "Unique_Depths", "Expected_Spacing_m", "Candidate_Missing_Depths", "Candidate_Missing_List",
      "Irregular_Gaps", "Irregular_Gap_List", "pXRF_Readings", "Valid_Readings", "Invalid_Readings", "Beyond_EOH_Readings", "Collar_Elevation", "Elevation_Source",
      "Has_Azimuth", "Has_Dip", "Survey_Stations", "Trajectory_Method", "Placement", "Data_Gap", "Issues"];
    html += `<div><h2>${esc(t("completeness"))}</h2><div class="muted small">${esc(t("completeness_help"))}</div><table class="grid"><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>${comp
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
    html += `</div></div><h2>${esc(t("source_files"))} (${files.length})</h2>${filesTable(files)}`;
    $("sourceBody").innerHTML = html;
  }
  // Every file the run looked at, with its status - and, for a table beyond this server's limits,
  // the exact limitation (nothing of such a table is used: never silently truncated).
  function filesTable(files) {
    const notes = (f) => [f.limit, f.reason, ...(f.limits || []).map((l) => (typeof l === "string" ? l : l.message)),
      ...(f.sheet_errors || []).map((e) => `${e.sheet || ""}: ${e.error}`),
      ...(f.skipped_sheets || []).map((s) => `${t("skipped_sheets")}: ${s.sheet || ""} (${s.reason})`)].filter(Boolean)
      .map((x) => `<div class="muted small">${esc(x)}</div>`).join("");
    const tables = (f) => (Array.isArray(f.tables) ? f.tables.map((x) => `${x.kind}${x.sheet ? "@" + x.sheet : ""} (${x.rows})`).join(", ") : f.tables ?? "");
    return `<table class="grid"><tr><th>${esc(t("file"))}</th><th>${esc(t("status"))}</th><th>${esc(t("tables"))}</th></tr>${files.slice(0, 2000)
      .map((f) => `<tr><td>${esc(f.path)}</td><td>${esc(f.status)}${notes(f)}</td><td>${esc(tables(f))}</td></tr>`).join("")}</table>`;
  }
  function renderBottom() {
    const noModelTab = S.tab === "discovery" || S.tab === "audit";
    if (!S.P && !(noModelTab && (S.DS || S.AU))) return;
    document.querySelectorAll("#btabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === S.tab));
    document.querySelectorAll(".bpanel").forEach((p) => p.classList.toggle("active", p.id === "p-" + S.tab));
    if (S.tab === "discovery") return renderDiscovery();
    if (S.tab === "audit") return renderAudit();
    if (!S.P) return;
    const F = filtered();
    syncBarCtl();
    const lay = document.querySelector(".layout");
    if (lay && lay.classList.contains("assay-open") !== (S.tab === "assay")) {
      lay.classList.toggle("assay-open", S.tab === "assay");
      if (S.plotKind) setTimeout(() => { try {
        Plotly.Plots.resize("viewport");
        if (S.plotKind === "3d") Plotly.relayout("viewport", { "legend.y": legendY3D() });
      } catch (e) { /* not plotted */ } }, 60);
    }
    if (S.tab === "stats") renderStats(F);
    else if (S.tab === "profile") renderProfile(F);
    else if (S.tab === "assay") renderAssay(F);
    else if (S.tab === "corr") renderCorr(F);
    else if (S.tab === "plan") renderPlan(F);
    else if (S.tab === "qaqc") renderQaqc();
    else if (S.tab === "source") renderSource();
    else if (S.tab === "lith") renderLith(F);
    else if (S.tab === "ip") renderIpTab();
  }
  // v5.3 lithology tab: strip logs of the shown holes, legend, pXRF of the selected element by lithology and the
  // log report (which file and sheet were used for each hole and why; gaps, overlaps, invalid intervals)
  function renderLith(F) {
    const P = S.P, box = $("lithBody"), L = lithData();
    const st = ((((S.session || {}).model || {}).summary || {}).statuses || {}).lithology;
    let head = "";
    if (st) head += `<div class="small"><b>${esc(t("lith_status"))}:</b> ${esc(t(`lith_st_${st.status}`))} (${esc(st.status)})`
      + `${st.holes != null ? ` · ${esc(t("lith_holes_logged"))} ${esc(st.holes)} · ${esc(t("lith_intervals"))} ${esc(st.intervals)}` : ""}`
      + `${st.reason ? `<br>${esc(st.reason)}` : ""}</div>`;
    if (!L) {
      Plotly.purge("chLith");
      $("lithTables").innerHTML = "";
      box.innerHTML = head + `<div class="notice">${esc(t("lith_none"))}</div>`;
      return;
    }
    const I = L.intervals, cdOf = lithCustomFn();
    // strip logs: one bar per interval, one trace per code (legend), depth downwards
    const shown = new Set(P.holes.map((_, i) => i).filter(holeVisible));
    const order = [...lithIndex().keys()].filter((h) => shown.has(h)).sort((a, b) => P.holes[a].id.localeCompare(P.holes[b].id)).slice(0, 60);
    const oset = new Set(order), per = L.codes.map(() => ({ x: [], y: [], base: [], cd: [] }));
    for (let k = 0; k < I.hole.length; k++) {
      if (!oset.has(I.hole[k])) continue;
      const g = per[I.code[k]]; if (!g) continue;
      g.x.push(P.holes[I.hole[k]].id); g.base.push(I.from[k]); g.y.push(I.to[k] - I.from[k]); g.cd.push(cdOf(k));
    }
    const bars = per.map((g, c) => ({ type: "bar", x: g.x, y: g.y, base: g.base, customdata: g.cd, name: esc(lithLabel(c)), legendgroup: "lith",
      marker: { color: safeColor(L.codes[c].color), line: { width: 0 } }, hovertemplate: lithHover(), width: 0.6 })).filter((b) => b.x.length);
    if (bars.length) {
      Plotly.react("chLith", bars, chartLayout({ title: { text: `${t("lith_strip")}${order.length < lithIndex().size ? ` (${order.length})` : ""}`, font: { size: 12 } },
        barmode: "overlay", showlegend: true, legend: { font: { size: 10 } },
        xaxis: { type: "category", color: C.ink2, categoryorder: "array", categoryarray: order.map((h) => P.holes[h].id) },
        yaxis: { autorange: "reversed", gridcolor: C.grid, color: C.ink2, title: { text: t("lith_depth") } } }), CFG2D);
    } else Plotly.purge("chLith");
    head += bars.length ? "" : `<div class="notice">${esc(t("lith_no_shown"))}</div>`;
    box.innerHTML = head;
    // legend + pXRF by lithology (the readings of the current view; the grade filter applies to values only)
    const vals = P.values[S.element] || [], lodAll = new Set(P.lod[S.element] || []), vset = new Set(F.valid);
    const base = F.all.filter((i) => (vals[i] == null ? true : vset.has(i)));
    const s = window.NGM_LITH.statsByLithology(I, lithIndex(), P.readings, base, base.filter((i) => vals[i] != null),
      base.filter((i) => vals[i] == null && lodAll.has(i)), vals, L.codes.length);
    const byCode = new Map(s.rows.map((r) => [r.code, r]));
    const num = (v) => `<td class="n">${v == null ? "—" : esc(fmt(v))}</td>`;
    let html = `<table class="grid"><tr><th></th><th>${esc(t("lith_code"))}</th><th>${esc(t("lith_names"))}</th><th>${esc(t("lith_thick"))}</th><th>${esc(t("lith_holes"))}</th>`
      + `<th>${esc(t("lith_readings"))}</th><th>${esc(S.element)} n</th><th>LOD</th><th>${esc(t("lith_missing"))}</th><th>Median</th><th>Mean</th><th>P90</th><th>Max</th></tr>`;
    L.codes.forEach((e, c) => {
      const r = byCode.get(c) || {};
      html += `<tr><td><i class="lith-sw" style="background:${safeColor(e.color)}"></i></td><td>${esc(e.key)}</td><td>${esc((e.names || []).join(" / "))}</td>`
        + `${num(e.thickness_m)}<td class="n">${esc(e.holes)}</td><td class="n">${esc(r.readings || 0)}</td><td class="n">${esc(r.valid || 0)}</td>`
        + `<td class="n">${esc(r.lod || 0)}</td><td class="n">${esc(r.missing || 0)}</td>${num(r.median)}${num(r.mean)}${num(r.p90)}${num(r.max)}</tr>`;
    });
    html += `</table><div class="muted small">${esc(`${t("lith_stats_note")} ${t("lith_no_log_n")}: ${s.no_log} · ${t("lith_not_logged_n")}: ${s.not_logged}`)}</div>`;
    // the log report
    const choice = (c) => t(`lith_choice_${c}`);
    const baseName = (p) => String(p || "").split(/[\\/]/).pop();
    html += `<h4>${esc(t("lith_report"))}</h4><table class="grid"><tr><th>${esc(t("lith_hole"))}</th><th>${esc(t("lith_file"))}</th><th>${esc(t("lith_sheet"))}</th>`
      + `<th>${esc(t("lith_intervals"))}</th><th>${esc(t("lith_range"))}</th><th>${esc(t("lith_gaps"))}</th><th>${esc(t("lith_overlaps"))}</th><th>${esc(t("lith_invalid"))}</th>`
      + `<th>${esc(t("lith_beyond"))}</th><th>${esc(t("lith_choice"))}</th><th>${esc(t("lith_superseded"))}</th><th>${esc(t("lith_other_sheets"))}</th></tr>`;
    for (const r of L.report || []) {
      const warn = r.invalid || r.overlaps || r.beyond_eoh_m ? " class=\"warn\"" : "";
      html += `<tr${warn}><td>${esc(r.hole)}</td><td title="${esc(r.file)}">${esc(baseName(r.file))}</td><td>${esc(r.sheet || "")}</td>`
        + `<td class="n">${esc(r.intervals)}</td><td class="n">${esc(`${fmt(r.from_m)}–${fmt(r.to_m)} m`)}${r.eoh_m != null ? ` <span class="muted">(EOH ${esc(fmt(r.eoh_m))})</span>` : ""}</td>`
        + `<td class="n">${esc(r.gaps)}${r.gaps ? ` (${esc(fmt(r.gap_m))} m)` : ""}</td><td class="n">${esc(r.overlaps)}</td><td class="n">${esc(r.invalid)}</td>`
        + `<td class="n">${r.beyond_eoh_m ? esc(`${fmt(r.beyond_eoh_m)} m`) : "0"}</td><td>${esc(choice(r.choice))}</td>`
        + `<td title="${esc((r.superseded || []).join("\n"))}">${esc((r.superseded || []).map(baseName).join(", ") || "—")}</td>`
        + `<td>${esc((r.other_sheets || []).join(", ") || "—")}</td></tr>`;
    }
    html += `</table><div class="muted small">${esc(t("lith_report_note"))}</div>`;
    $("lithTables").innerHTML = html;
  }


  // ------------------------------------------------------------------ v5.4 IP 3D inversion grids
  // The server lists the geophysics folders after the model is ready and loads the grids that lie at the
  // drillholes (streamed, masks applied). The page asks for ONE property above a threshold (eta) or below it
  // (rho: the conductive end) and draws the cell centres; nothing is interpolated. Absolute frame only.
  const ipFresh = () => ({ info: null, blocks: {}, prop: "eta", thr: {}, opacity: 60, on: true, running: false, msg: "" });
  const IPX = () => window.NGM_IP;
  const ipBelow = () => S.ip.prop === "rho";
  function ipStats(prop) { // statistics of the first loaded grid that has this property
    const ents = ((S.ip.info || {}).entries || []).filter((e) => e.state === "loaded" && e.report);
    for (const e of ents) { const st = e.report[prop === "rho" ? "lrho_stats" : "eta_stats"]; if (st) return { st, report: e.report }; }
    return null;
  }
  function ipThreshold() {
    if (S.ip.thr[S.ip.prop] != null) return S.ip.thr[S.ip.prop];
    const s = ipStats(S.ip.prop);
    return s ? IPX().defaultThreshold(s.report, S.ip.prop, ipBelow()) : null;
  }
  async function ipFetchInfo() {
    try { S.ip.info = await getJSON("api/ip"); } catch (e) { S.ip.info = null; }
    renderIpPanel();
    return S.ip.info;
  }
  async function ipWait() { // a scan / load runs on the server: poll (bounded, about 15 minutes)
    for (let k = 0; k < 600; k++) {
      const info = await ipFetchInfo();
      if (!info || (info.state !== "scanning" && info.state !== "loading")) return info;
      await sleep(1500);
    }
    return S.ip.info;
  }
  async function ipAction(body) {
    S.ip.msg = "";
    const r = await apiPost("api/ip", body);
    if (r.status === 202) { S.ip.info = r.data; renderIpPanel(); return ipWait(); }
    if (r.status === 200) { S.ip.info = r.data; renderIpPanel(); return r.data; }
    const code = (r.data || {}).error_code;
    S.ip.msg = code === "BUSY" ? t("ip_busy") : ((r.data && r.data.message) || t("failed"));
    renderIpPanel();
    return null;
  }
  async function ipRefreshBlocks() {
    const loaded = new Set((S.ip.info || {}).loaded || []);
    for (const k of Object.keys(S.ip.blocks)) if (!loaded.has(k)) delete S.ip.blocks[k];
    const thr = ipThreshold();
    for (const k of loaded) {
      try {
        const q = `api/ip_grid?key=${encodeURIComponent(k)}&prop=${S.ip.prop}${thr != null ? `&vmin=${thr}` : ""}${ipBelow() ? "&below=1" : ""}`;
        const b = await getGzJSON(q);
        S.ip.blocks[k] = { b, d: IPX().decode(b) };
      } catch (e) { delete S.ip.blocks[k]; }
    }
    // the cells lie below the ground: the first time they are drawn an opaque terrain becomes see-through (said so)
    if (!S.ip.viewSet && Object.values(S.ip.blocks).some((x) => x.b.n > 0)) {
      S.ip.viewSet = true;
      if (S.view === "real" && S.ter.on) { S.view = "transparent"; S.ter.opacity = 45; $("tOpacity").value = 45; S.ip.msg = t("ip_view_transparent"); }
    }
    renderIpPanel();
    if (S.P) update();
  }
  async function ipAfterModel() { // after a model is shown: list the grids once, load those at the drillholes
    if (S.ip.running || S.busy) return;
    S.ip.running = true;
    try {
      let info = await ipFetchInfo();
      if (!info || info.state === "no_model") return;
      if (info.state === "scanning" || info.state === "loading") info = await ipWait();
      if (info && !info.scan && !(info.entries || []).length && (info.folders || []).length) {
        info = await ipAction({ action: "scan" });
        for (const key of info ? IPX().autoPick(info.entries, info.auto_load_max, info.loaded) : []) {
          if (S.busy) break;
          const r = await ipAction({ action: "load", key });
          if (!r) break;
          info = r;
        }
      }
      await ipRefreshBlocks();
    } finally { S.ip.running = false; }
  }
  const ipThrChanged = debounce(() => { ipRefreshBlocks(); }, 350);
  function ipFmt(prop, v) { return prop === "rho" ? fmt(Math.pow(10, v)) : fmt(v); }
  function renderIpPanel() {
    const grp = $("ipGrp"); if (!grp) return;
    const info = S.ip.info;
    const show = !!(S.P && info && info.state !== "no_model" && ((info.entries || []).length || (info.folders || []).length || info.scan));
    grp.hidden = !show;
    document.querySelectorAll("#ipProp button").forEach((b) => b.classList.toggle("active", b.dataset.prop === S.ip.prop));
    $("ipOn").checked = S.ip.on;
    $("ipOpacity").value = S.ip.opacity;
    const st = ipStats(S.ip.prop), thr = ipThreshold();
    $("ipThr").disabled = !st;
    if (st) {
      const lo = st.st.min, hi = st.st.max;
      $("ipThr").min = 0; $("ipThr").max = 100;
      if (thr != null && hi > lo) $("ipThr").value = String(Math.round(100 * (thr - lo) / (hi - lo)));
    }
    $("ipThrVal").textContent = thr == null ? "" : `${ipBelow() ? "≤" : "≥"} ${ipFmt(S.ip.prop, thr)} ${S.ip.prop === "rho" ? "Ω·m" : "mV/V"}`;
    $("ipThrNote").textContent = t(ipBelow() ? "ip_thr_note_rho" : "ip_thr_note_eta");
    if (!info) { $("ipList").innerHTML = ""; $("ipMsg").textContent = ""; return; }
    const working = info.state === "scanning" ? t("ip_scanning") : info.state === "loading" ? t("ip_loading") : "";
    const rows = (info.entries || []).map((e) => {
      const blk = S.ip.blocks[e.key];
      const pos = e.position || {};
      const btn = e.state === "loaded" ? `<button type="button" data-ipk="${esc(e.key)}" data-ipa="unload">${esc(t("ip_unload"))}</button>`
        : e.state === "available" ? `<button type="button" data-ipk="${esc(e.key)}" data-ipa="load"${info.state === "scanning" || info.state === "loading" ? " disabled" : ""}>${esc(t("ip_load"))}</button>` : "";
      const drawn = blk ? ` · ${esc(t("ip_drawn"))} ${esc(blk.b.n)}${blk.b.left_out ? ` (+${esc(blk.b.left_out)} ${esc(t("ip_left_out"))})` : ""}` : "";
      return `<div class="ip-row ${esc(e.state)}" title="${esc(e.folder || "")}"><div><b>${esc(e.name)}</b> <span class="muted">${esc(e.size_mb)} MB</span></div>`
        + `<div class="muted">${esc(tr("ip_state_" + e.state, e.state))} · ${esc(tr("ip_pos_" + (pos.status || "NOT_CHECKED"), pos.status || ""))}`
        + `${pos.distance_km != null && pos.distance_km > 0 ? ` (${esc(pos.distance_km)} km)` : ""}${info.working === e.key ? ` · ${esc(working)}` : ""}${drawn}</div>`
        + `${e.reason ? `<div class="muted">${esc(e.reason)}</div>` : ""}${btn}</div>`;
    }).join("");
    const sc = info.scan || {}, left = (sc.unscanned || []).length;
    const none = info.scan && !(info.entries || []).length ? `<div class="muted">${esc(t("ip_none"))}</div>` : "";
    const limit = left || sc.stopped ? `<div class="notice small">${esc(`${t("ip_search_limit")} ${left}`)}</div>` : "";
    const issues = (sc.issues || []).length ? `<div class="notice small">${esc(`${t("ip_folder_issues")} ${sc.issues.length}`)}</div>` : "";
    $("ipList").innerHTML = rows + none + limit + issues;
    const err = info.error ? `${tr("ip_err_" + info.error.code, info.error.message || info.error.code)}` : "";
    $("ipMsg").textContent = [working && !info.working ? working : "", S.ip.msg, err, S.relative && Object.keys(S.ip.blocks).length ? t("ip_abs_only") : ""].filter(Boolean).join(" · ");
  }
  const IP_SCALES = { // sequential, one hue family: light (low) -> dark (high); rho reversed so conductive is dark
    eta: [[0, "#fde7c8"], [0.35, "#f9b16e"], [0.7, "#e2603a"], [1, "#9b1d1d"]],
    rho: [[0, "#123c69"], [0.35, "#2f6fa8"], [0.7, "#7fb2d9"], [1, "#dcecf7"]],
  };
  function ip3D() {
    if (!S.ip.on || S.relative) return [];
    const keys = Object.keys(S.ip.blocks).filter((k) => S.ip.blocks[k].b.n > 0 && S.ip.blocks[k].b.prop === S.ip.prop);
    if (!keys.length) return [];
    let lo = Infinity, hi = -Infinity;
    for (const k of keys) { const r = IPX().range(S.ip.blocks[k].d.v); lo = Math.min(lo, r[0]); hi = Math.max(hi, r[1]); }
    const prop = S.ip.prop, unit = prop === "rho" ? "Ω·m" : "mV/V";
    return keys.map((k, idx) => {
      const { b, d } = S.ip.blocks[k];
      const n = b.n, x = new Array(n), y = new Array(n), cd = new Array(n);
      for (let i = 0; i < n; i++) {
        x[i] = lx(d.e[i]); y[i] = ly(d.n[i]);
        cd[i] = [Math.round(d.e[i]), Math.round(d.n[i]), d.depth ? fmt(d.depth[i]) : "—", ipFmt(prop, d.v[i])];
      }
      const ticks = prop === "rho" ? (() => { const vals = []; for (let e = Math.ceil(lo); e <= Math.floor(hi); e++) vals.push(e); return vals.length >= 2 ? { tickvals: vals, ticktext: vals.map((e) => fmt(Math.pow(10, e))) } : {}; })() : {};
      return { type: "scatter3d", mode: "markers", name: esc(b.name || "IP"), legendgroup: "ip", showlegend: false,
        x, y, z: Array.from(d.z), customdata: cd,
        marker: { symbol: "square", size: 3.2, color: Array.from(d.v), colorscale: IP_SCALES[prop], cmin: lo, cmax: hi, opacity: S.ip.opacity / 100,
          showscale: idx === 0, colorbar: Object.assign({ title: { text: prop === "rho" ? `ρ (${unit})` : `η (${unit})`, font: { color: C.ink2, size: 11 } },
            x: 0.9, xanchor: "left", len: 0.45, y: 0.5, thickness: 12, outlinewidth: 0, tickfont: { color: C.ink2, size: 10 } }, ticks) },
        hovertemplate: `<b>${esc(b.name || "IP")}</b><br>E %{customdata[0]} · N %{customdata[1]}<br>${esc(t("elevation"))} %{z:.1f} m · ${esc(t("ip_depth"))} %{customdata[2]} m`
          + `<br><b>${prop === "rho" ? "ρ" : "η"} %{customdata[3]} ${unit}</b><extra></extra>` };
    });
  }
  function renderIpTab() {
    const box = $("ipBody"), info = S.ip.info;
    if (!info || info.state === "no_model") { box.innerHTML = `<div class="notice">${esc(t("ip_none"))}</div>`; return; }
    const sc = info.scan || {};
    let html = `<div class="small">${esc(t("ip_note"))}</div>`;
    html += `<div class="small"><b>${esc(t("ip_folders"))}:</b> ${esc((info.folders || []).join(", ") || t("ip_no_folder"))}`
      + `${sc.folders_listed != null ? ` · ${esc(t("ip_folders_listed"))} ${esc(sc.folders_listed)}` : ""}`
      + `${(sc.skipped || []).length ? ` · ${esc(t("ip_skipped"))} ${esc(sc.skipped.length)}` : ""}`
      + `${(sc.unscanned || []).length ? ` · ${esc(t("ip_unscanned"))} ${esc(sc.unscanned.length)}` : ""}`
      + `${sc.stopped ? ` · ${esc(t("ip_stopped"))}` : ""}</div>`;
    if (info.plan_mode === "drilling_root" && !(info.folders || []).length) html += `<div class="notice">${esc(t("ip_drilling_root"))}</div>`;
    const num = (v) => `<td class="n">${v == null ? "—" : esc(Number.isInteger(v) ? v.toLocaleString("en-US") : fmt(v))}</td>`;
    html += `<table class="grid"><tr><th>${esc(t("ip_file"))}</th><th>${esc(t("ip_state"))}</th><th>${esc(t("ip_position"))}</th><th>MB</th>`
      + `<th>${esc(t("ip_rows"))}</th><th>${esc(t("ip_kept"))}</th><th>${esc(t("ip_out_lateral"))}</th><th>${esc(t("ip_below_doi"))}</th><th>${esc(t("ip_no_value"))}</th>`
      + `<th>${esc(t("ip_off_grid"))}</th><th>${esc(t("ip_spacing"))}</th><th>η P50 / P90 / max</th><th>ρ P10 / P50 (Ω·m)</th><th>${esc(t("ip_masks"))}</th><th>s</th></tr>`;
    for (const e of info.entries || []) {
      const r = e.report || {}, es = r.eta_stats, rs = r.lrho_stats, pos = e.position || {};
      const warn = e.state === "not_drawn" || r.off_grid ? " class=\"warn\"" : "";
      html += `<tr${warn}><td title="${esc(e.folder || "")}">${esc(e.name)}</td><td>${esc(tr("ip_state_" + e.state, e.state))}${e.reason ? `<br><span class="muted">${esc(e.reason)}</span>` : ""}</td>`
        + `<td>${esc(tr("ip_pos_" + (pos.status || "NOT_CHECKED"), pos.status || ""))}${pos.distance_km != null ? ` (${esc(pos.distance_km)} km)` : ""}</td>`
        + `${num(e.size_mb)}${num(r.rows)}${num(r.cells)}${num(r.outside_lateral)}${num(r.below_doi)}${num(r.no_value)}${num(r.off_grid)}`
        + `<td>${esc((r.spacing || e.spacing || []).filter((v) => v != null).join(" × ") || "—")}</td>`
        + `<td class="n">${es ? esc(`${fmt(es.p50)} / ${fmt(es.p90)} / ${fmt(es.max)}`) : "—"}</td>`
        + `<td class="n">${rs ? esc(`${fmt(Math.pow(10, rs.min))}–${fmt(Math.pow(10, rs.p50))}`) : "—"}</td>`
        + `<td>${esc((r.masks || []).join(", ") || (e.report ? t("ip_no_masks") : "—"))}</td>${num(r.seconds)}</tr>`;
    }
    html += `</table>`;
    if ((sc.skipped || []).length) html += `<details class="small"><summary>${esc(t("ip_skipped"))}</summary>${sc.skipped.map((p) => `<div>${esc(p)}</div>`).join("")}</details>`;
    box.innerHTML = html;
  }

  function renderAll() { if (!S.P) return; guard("viewport", renderViewport); guard("bottom", renderBottom); guard("map", mapUpdate); }
  const update = debounce(renderAll, 120);

  // ------------------------------------------------------------------ v4.9 Google Maps (browser)
  // The satellite map runs in this browser with the Maps JavaScript API (a browser key restricted to this
  // website). The server only converts collar coordinates to WGS84 (pyproj) and never calls Google Maps.
  // Nothing geological is sent to Google: markers, names and colours are drawn by this page. Google receives
  // the map area being viewed (the project location) and - only when the user asks for elevation estimates -
  // the positions of those collars. Results stay in this page's memory. A map failure never touches the model.
  const G = { cfg: null, state: "IDLE", detail: "", data: null, dataFor: null, loader: null, map: null, overlay: null,
    lines: [], rects: [], fitted: null, fitArea: null, c3d: null, g3d: null, g3dItems: [], g3dState: "IDLE", g3dDetail: "",
    elev: new Map(), elevState: "", elevCompare: false, csp: [], idx: null, colors: new Map(), lastFocus: [], showCrsForm: false };
  const vmHasMap = () => S.vm === "map" || S.vm === "split" || S.vm === "g3d";
  const modelKey = () => `${(S.session && S.session.model && S.session.model.model_version) || 0}/${S.P ? (S.P.dataset || {}).processed_at : ""}`;
  document.addEventListener("securitypolicyviolation", (e) => { // the page's CSP blocked something (shown in map diagnostics)
    let host = ""; try { host = new URL(e.blockedURI).host; } catch (x) { host = String(e.blockedURI || "").slice(0, 40); }
    if (G.csp.length < 20) G.csp.push(`${e.effectiveDirective || e.violatedDirective} ${host}`);
  });
  async function reportClientError(d) { // one log line on the server (fixed tokens only) - returns its diagnostic ID
    try {
      const tok = (v, bad = /[^A-Za-z0-9_]/g) => String(v == null ? "" : v).replace(bad, "_").slice(0, 40) || "-";
      const r = await apiPost("api/client-error", { stage: tok(d.stage), kind: tok(d.kind || "page"), endpoint: tok(d.endpoint, /[^a-z0-9_-]/g),
        http_status: d.http || 0, exception: tok(d.exception), code: tok(d.code) });
      return r.status === 200 ? r.data.diagnostic_id : null;
    } catch (e) { return null; }
  }
  function setVm(vm) {
    S.vm = vm; prefs.vm = vm; savePrefs();
    applyVm();
    if (S.P) mapRefresh();
    setTimeout(() => { try { if (S.plotKind) Plotly.Plots.resize("viewport"); } catch (e) { /* not plotted */ } }, 60);
  }
  function applyVm() {
    const w = $("vpWrap");
    ["model", "map", "split", "g3d"].forEach((v) => w.classList.toggle("vm-" + v, S.vm === v));
    document.querySelectorAll("#cViewMode button").forEach((b) => b.classList.toggle("active", b.dataset.vm === S.vm));
    $("gmPane").hidden = !(S.P && vmHasMap());
    const show3d = S.vm === "g3d" && !!G.g3d && G.g3dState !== "UNAVAILABLE";
    if (G.c3d) G.c3d.hidden = !show3d;
    $("gmCanvas").hidden = show3d;
  }
  function gmError(code, detail) { const e = new Error(code); e.gm = code; e.detail = detail || ""; return e; }
  function gmSet(state, detail) { G.state = state; G.detail = detail || ""; renderGmNotice(); renderGmGroup(); }
  // a panel is rebuilt only when its content changed: a ticked box or a typed EPSG code is never reset by a refresh
  function setHtml(el, html) { if (el.__html !== html) { el.innerHTML = html; el.__html = html; } }
  async function mapRefresh() {
    applyVm();
    renderGmGroup();
    if (!S.P || !vmHasMap()) { renderGmNotice(); return; }
    try {
      if (!G.cfg) G.cfg = await getJSON("api/maps-config");
      if (!G.data || G.dataFor !== modelKey()) {
        G.data = await getJSON("api/map"); G.dataFor = modelKey(); G.fitted = null; G.elev.clear(); G.elevState = "";
        G.idx = new Map(S.P.holes.map((h, i) => [h.id, i]));
      }
      if (!G.cfg.configured) return gmSet("NOT_CONFIGURED");
      if (G.data.status === "CRS_UNKNOWN" || G.data.status === "CRS_UNSUPPORTED") return gmSet("CRS_REQUIRED", G.data.message);
      if (!(G.data.holes || []).length) return gmSet("NO_COLLARS", G.data.message);
      if (!G.data.consent) return gmSet("CONSENT_REQUIRED");
      if (G.state === "AUTH_ERROR") return renderGmNotice();
      if (!(window.google && google.maps && google.maps.importLibrary)) gmSet("LOADING");
      await loadGoogle();
      if (S.vm === "g3d" && G.cfg.maps3d && G.g3dState !== "UNAVAILABLE") await draw3D();
      else await draw2D();
    } catch (e) { gmFail(e); }
  }
  function gmFail(e) {
    if (e && e.gm) return gmSet(e.gm, e.detail);
    console.error(e);
    const d = { stage: "map", kind: "google_maps", exception: (e && e.name) || "Error", http: e && e.status, endpoint: e && e.endpoint, code: e && e.code };
    reportClientError(d).then((id) => gmSet("ERROR", `${d.exception}${d.endpoint ? ` · ${d.endpoint}` : ""}${d.http ? ` · HTTP ${d.http}` : ""}${id ? ` · ${t("diag_id")} ${id}` : ""}`));
  }
  function loadGoogle() {
    if (window.google && google.maps && google.maps.importLibrary) return Promise.resolve();
    if (G.loader) return G.loader;
    G.loader = new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(gmError("LOAD_TIMEOUT")), 25000);
      window.__ngmMapsReady = () => { clearTimeout(timer); resolve(); };
      // documented hook: Google calls it when the key is refused (website restriction, API not enabled, billing)
      window.gm_authFailure = () => { clearTimeout(timer); reportClientError({ stage: "map_auth", kind: "google_maps", code: "AUTH_FAILURE" }); gmSet("AUTH_ERROR"); reject(gmError("AUTH_ERROR")); };
      const q = new URLSearchParams({ key: G.cfg.key, v: G.cfg.version || "weekly", loading: "async", callback: "__ngmMapsReady",
        auth_referrer_policy: "origin", language: prefs.lang === "mn" ? "mn" : "en" });
      const s = document.createElement("script");
      s.src = `https://maps.googleapis.com/maps/api/js?${q}`;
      s.async = true;
      s.onerror = () => { clearTimeout(timer); reject(gmError("LOAD_ERROR")); };
      document.head.appendChild(s);
    }).catch((e) => { G.loader = null; throw e; });
    return G.loader;
  }
  // ---- 2D satellite / hybrid map
  async function draw2D() {
    const { Map } = await google.maps.importLibrary("maps");
    if (!G.map) {
      G.map = new Map($("gmCanvas"), Object.assign({ mapTypeId: S.mapType, tilt: 0, heading: 0, streetViewControl: false,
        mapTypeControl: false, fullscreenControl: false, rotateControl: false, clickableIcons: false, gestureHandling: "greedy",
        backgroundColor: C.navy }, G.cfg.map_id ? { mapId: G.cfg.map_id } : {}));
      G.overlay = makeOverlay(); G.overlay.setMap(G.map);
    }
    G.map.setMapTypeId(S.mapType);
    if (G.state === "AUTH_ERROR") return renderGmNotice();
    gmSet(G.data.status === "OUTSIDE_CRS_AREA" ? "OUTSIDE_CRS_AREA" : "READY", G.data.status === "OUTSIDE_CRS_AREA" ? G.data.message : "");
    drawMapLayers();
  }
  function makeOverlay() {
    class CollarOverlay extends google.maps.OverlayView {
      constructor() { super(); this.box = document.createElement("div"); this.box.style.position = "absolute"; this.nodes = []; }
      onAdd() { this.getPanes().overlayMouseTarget.appendChild(this.box); }
      onRemove() { this.box.remove(); }
      draw() {
        const pr = this.getProjection(); if (!pr) return;
        for (const n of this.nodes) {
          const p = pr.fromLatLngToDivPixel(n.ll); if (!p) continue;
          n.dot.style.left = n.lbl.style.left = `${p.x}px`; n.dot.style.top = n.lbl.style.top = `${p.y}px`;
        }
      }
      setHoles(rows) {
        this.box.textContent = ""; this.nodes = [];
        for (const r of rows) {
          const dot = document.createElement("div"), lbl = document.createElement("div");
          dot.className = `gm-dot${r.open ? " open" : ""}${r.sel ? " sel" : ""}`;
          dot.style.background = r.color; dot.style.color = r.color; dot.title = r.title; dot.setAttribute("role", "button");
          dot.dataset.hole = r.id;
          lbl.className = `gm-lbl${r.sel ? " sel" : ""}`; lbl.textContent = S.labels ? r.id : "";
          dot.addEventListener("click", (ev) => { ev.stopPropagation(); selectFromMap(r.i); });
          google.maps.OverlayView.preventMapHitsAndGesturesFrom(dot);
          this.box.append(dot, lbl);
          this.nodes.push({ ll: new google.maps.LatLng(r.lat, r.lon), dot, lbl });
        }
        this.draw();
      }
    }
    return new CollarOverlay();
  }
  function hexRgb(h) { const n = parseInt(h.slice(1), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; }
  function rampColor(v, range) {
    const x = Math.max(0, Math.min(1, (cval(v) - range[0]) / ((range[1] - range[0]) || 1))) * (RAMP.length - 1);
    const k = Math.min(RAMP.length - 2, Math.floor(x)), f = x - k, a = hexRgb(RAMP[k]), b = hexRgb(RAMP[k + 1]);
    return `rgb(${a.map((c, j) => Math.round(c + (b[j] - c) * f)).join(",")})`;
  }
  function holeMax(F) { // the selected element's highest valid concentration per hole, under the current filters
    const out = new Map(), vals = S.P.values[S.element] || [], R = S.P.readings;
    for (const i of F.valid) { const h = R.hole[i], v = vals[i]; if (v == null) continue; const c = out.get(h); if (c == null || v > c) out.set(h, v); }
    return out;
  }
  function mapRows() {
    const F = filtered(), range = colorRange(), mx = holeMax(F), rows = [];
    G.colors = mx;
    for (const h of G.data.holes || []) {
      const i = G.idx.get(h.id);
      if (i == null || !holeListed(i)) continue;
      const v = mx.get(i), colored = $("gmColor").checked && range && v != null;
      const ph = S.P.holes[i];
      rows.push({ i, id: h.id, lat: h.lat, lon: h.lon, sel: S.focus.includes(i), open: h.z_status === "UNKNOWN",
        color: colored ? rampColor(v, range) : (v == null && $("gmColor").checked ? C.lod : "#ffffff"),
        title: `${h.id} · ${ph.n_valid} ${t("readings_shown")}${v != null ? ` · max ${S.element} ${fmt(v)} ppm` : ""} · Z ${t("zs_" + h.z_status.toLowerCase())}` });
    }
    return rows;
  }
  function drawMapLayers() {
    if (!G.map || !G.data) return;
    const rows = mapRows();
    G.overlay.setHoles($("gmCollars").checked ? rows : []);
    G.lines.forEach((l) => l.setMap(null)); G.lines = [];
    if ($("gmTraces").checked) for (const r of rows) {
      const pts = (G.data.traces || {})[r.id]; if (!pts) continue;
      const line = new google.maps.Polyline({ path: pts.map(([lat, lng]) => ({ lat, lng })), map: G.map, clickable: true,
        strokeColor: r.sel ? C.accent : "#ffffff", strokeOpacity: 0.9, strokeWeight: r.sel ? 4 : 2, zIndex: r.sel ? 3 : 1 });
      line.addListener("click", () => selectFromMap(r.i));
      G.lines.push(line);
    }
    G.rects.forEach((x) => x.setMap(null)); G.rects = [];
    const groups = new Map();
    for (const h of G.data.holes || []) { const i = G.idx.get(h.id); if (i == null) continue; const a = S.P.holes[i].area; if (a == null) continue;
      if (!groups.has(a)) groups.set(a, []); groups.get(a).push(h); }
    if ($("gmAreas").checked) for (const [a, hs] of groups) {
      const b = boundsOf(hs, 60), sel = S.area !== "" && String(a) === S.area;
      const rect = new google.maps.Rectangle({ bounds: b, map: G.map, clickable: true, fillOpacity: 0.04, fillColor: SLOTS[a % 8],
        strokeColor: a < 8 ? SLOTS[a] : C.ink2, strokeOpacity: 0.95, strokeWeight: sel ? 3 : 1.5 });
      rect.addListener("click", () => { $("cArea").value = String(a); S.area = String(a); renderHoleList(); update(); renderTerrainStatus(); fitMap(); });
      G.rects.push(rect);
    }
    if (G.fitted !== modelKey() || G.fitArea !== S.area) fitMap();
    panToNewFocus();
    renderLegend(); renderCard();
  }
  function boundsOf(hs, padM) {
    let s = Infinity, w = Infinity, n = -Infinity, e = -Infinity;
    for (const h of hs) { s = Math.min(s, h.lat); n = Math.max(n, h.lat); w = Math.min(w, h.lon); e = Math.max(e, h.lon); }
    const dLat = (padM || 0) / 111320, dLon = dLat / Math.max(0.2, Math.cos(((s + n) / 2) * Math.PI / 180));
    return { south: s - dLat, west: w - dLon, north: n + dLat, east: e + dLon };
  }
  function fitMap() {
    if (!G.map || !G.data) return;
    const hs = (G.data.holes || []).filter((h) => { const i = G.idx.get(h.id); return i != null && (S.area === "" || String(S.P.holes[i].area) === S.area); });
    if (!hs.length) return;
    G.map.fitBounds(boundsOf(hs, 80), { top: 56, right: 270, bottom: 120, left: 40 }); // clear of the legend and the hole card
    G.fitted = modelKey(); G.fitArea = S.area;
  }
  function panToNewFocus() { // a drillhole selected in the geological viewer is brought into the map view
    const added = S.focus.filter((i) => !G.lastFocus.includes(i));
    G.lastFocus = S.focus.slice();
    if (!added.length || !G.map || !G.map.getBounds()) return;
    const h = (G.data.holes || []).find((x) => G.idx.get(x.id) === added[added.length - 1]);
    if (h && !G.map.getBounds().contains({ lat: h.lat, lng: h.lon })) G.map.panTo({ lat: h.lat, lng: h.lon });
  }
  function selectFromMap(i) { toggleFocus(i); }
  function renderLegend() {
    const box = $("gmLegend"), range = colorRange();
    if (!G.data || !(G.state === "READY" || G.state === "OUTSIDE_CRS_AREA") || S.vm === "g3d") { box.hidden = true; return; }
    const ramp = `linear-gradient(90deg, ${RAMP.join(",")})`;
    const lo = range ? (S.scale === "log" ? Math.pow(10, range[0]) : range[0]) : null, hi = range ? (S.scale === "log" ? Math.pow(10, range[1]) : range[1]) : null;
    box.innerHTML = ($("gmColor").checked && range ? `<b>${esc(t("gm_legend_max"))} ${esc(S.element)} (ppm${S.scale === "log" ? ", log" : ""})</b>
      <div class="ramp" style="background:${ramp}"></div><div class="row"><span>${esc(fmt(lo))}</span><span style="margin-left:auto">${esc(fmt(hi))}</span></div>
      <div class="row"><span class="gm-dot" style="position:static;margin:0;background:${C.lod}"></span>${esc(t("gm_legend_none"))}</div>` : "")
      + `<div class="row"><span class="gm-dot open" style="position:static;margin:0;color:#fff"></span>${esc(t("gm_legend_open"))}</div>
      <div class="row">${esc(t("gm_legend_traces"))}</div><div class="row">EPSG:${esc(G.data.crs.epsg)} → WGS84 (PROJ)</div>`;
    box.hidden = false;
  }
  function renderCard() {
    const box = $("gmCard");
    const i = S.focus.length ? S.focus[S.focus.length - 1] : null;
    const h = i == null || !G.data ? null : (G.data.holes || []).find((x) => G.idx.get(x.id) === i);
    if (!h || !vmHasMap() || !(G.state === "READY" || G.state === "OUTSIDE_CRS_AREA")) { box.hidden = true; return; }
    const ph = S.P.holes[i], ge = G.elev.get(h.id), v = G.colors.get(i);
    const zRow = h.z_status === "UNKNOWN" ? t("zs_unknown") : `${fmt(h.z)} m · ${t("zs_" + h.z_status.toLowerCase())}`;
    box.innerHTML = `<h4>${esc(h.id)}</h4><dl class="kv">
      <dt>${esc(t("area"))}</dt><dd>${esc(ph.area != null ? S.P.areas[ph.area] : "—")}</dd>
      <dt>E / N</dt><dd class="num">${esc(fmt(ph.e))} / ${esc(fmt(ph.n))} (EPSG:${esc(G.data.crs.epsg)})</dd>
      <dt>${esc(t("gm_latlon"))}</dt><dd class="num">${esc(h.lat.toFixed(6))}, ${esc(h.lon.toFixed(6))}</dd>
      <dt>${esc(t("gm_collar_z"))}</dt><dd>${esc(zRow)}</dd>
      ${ge ? `<dt>${esc(t("gm_google_z"))}</dt><dd>≈ ${esc(fmt(ge.z))} m · GOOGLE_ELEVATION_ESTIMATED<div class="muted small">${esc(t("gm_google_z_note"))}</div></dd>` : ""}
      <dt>${esc(t("trajectory"))}</dt><dd>${esc(ph.method)} · ${esc(ph.mode)}</dd>
      <dt>${esc(t("readings"))}</dt><dd>${esc(ph.n_valid)}${v != null ? ` · max ${esc(S.element)} ${esc(fmt(v))} ppm` : ""}</dd></dl>
      <div class="muted small">${esc(t("gm_card_note"))}</div>`;
    box.hidden = false;
  }
  // ---- Google 3D (Map3DElement): only where the API loads it; surface overlays only, never underground
  function g3dUnavailable(reason, detail) {
    G.g3dState = "UNAVAILABLE"; G.g3dDetail = `${reason}${detail ? ` · ${detail}` : ""}`;
    reportClientError({ stage: "map_3d", kind: "google_maps", code: reason, exception: detail });
    applyVm();
    return draw2D(); // satellite fallback in the same pane
  }
  async function draw3D() {
    let lib;
    try { lib = await google.maps.importLibrary("maps3d"); } catch (e) { return g3dUnavailable("IMPORT_FAILED", e && e.name); }
    if (!lib || !lib.Map3DElement) return g3dUnavailable("NOT_IN_API");
    if (!G.c3d) { G.c3d = document.createElement("div"); G.c3d.className = "gm-canvas"; $("gmPane").insertBefore(G.c3d, $("gmNotice")); }
    const b = G.data.bounds, lat = (b.south + b.north) / 2, lng = (b.west + b.east) / 2;
    const span = Math.max(400, 111320 * Math.max(b.north - b.south, (b.east - b.west) * Math.cos(lat * Math.PI / 180)));
    if (G.g3d && G.g3dFor !== modelKey()) { G.g3d.center = { lat, lng, altitude: 0 }; G.g3d.range = span * 2.5; G.g3dFor = modelKey(); }
    if (!G.g3d) {
      let el;
      try {
        el = new lib.Map3DElement({ center: { lat, lng, altitude: 0 }, range: span * 2.5, tilt: 55, heading: 0 });
        try { el.mode = S.mapType === "hybrid" ? "HYBRID" : "SATELLITE"; } catch (e) { /* older API: no mode */ }
      } catch (e) { return g3dUnavailable("CREATE_FAILED", e && e.name); }
      el.addEventListener("gmp-error", (ev) => { g3dUnavailable("MAP_ERROR", ev && ev.type); });
      el.addEventListener("gmp-steadychange", (ev) => { if (ev && ev.isSteady && G.g3dState === "LOADING") { G.g3dState = "LOADED"; renderGmNotice(); renderGmGroup(); } });
      G.c3d.appendChild(el); G.g3d = el; G.g3dFor = modelKey(); G.g3dState = "LOADING";
      setTimeout(() => { if (G.g3dState === "LOADING") { G.g3dState = "NO_RESPONSE"; renderGmNotice(); renderGmGroup(); } }, 30000);
    }
    applyVm();
    gmSet("READY");
    draw3DLayers(lib);
  }
  function draw3DLayers(lib) {
    if (!G.g3d) return;
    G.g3dItems.forEach((x) => x.remove()); G.g3dItems = [];
    const rows = mapRows();
    const Marker = lib.Marker3DInteractiveElement || lib.Marker3DElement;
    if (Marker && $("gmCollars").checked) for (const r of rows) {
      // no drillhole name is handed to Google's elements: the name is shown in this page's own card (gmCard)
      const m = new Marker(Object.assign({ position: { lat: r.lat, lng: r.lon }, altitudeMode: "CLAMP_TO_GROUND" }, r.sel ? { label: "●" } : {}));
      m.addEventListener("gmp-click", () => selectFromMap(r.i));
      G.g3d.appendChild(m); G.g3dItems.push(m);
    }
    if (lib.Polyline3DElement && $("gmTraces").checked) for (const r of rows) {
      const pts = (G.data.traces || {})[r.id]; if (!pts) continue;
      const path = pts.map(([lat, lng]) => ({ lat, lng }));
      const pl = new lib.Polyline3DElement({ altitudeMode: "CLAMP_TO_GROUND", strokeColor: r.sel ? C.accent : "#ffffff", strokeWidth: r.sel ? 6 : 3 });
      pl.path = path; if (!pl.path) pl.coordinates = path;
      G.g3d.appendChild(pl); G.g3dItems.push(pl);
    }
  }
  function mapUpdate() { // filters / selection / element changed: restyle only (no server call, no model rebuild)
    if (!G.data || !vmHasMap()) return;
    if (S.vm === "g3d" && G.g3d && G.g3dState !== "UNAVAILABLE") google.maps.importLibrary("maps3d").then(draw3DLayers).catch(() => {});
    else if (G.map && (G.state === "READY" || G.state === "OUTSIDE_CRS_AREA")) drawMapLayers();
    renderGmGroup();
  }
  // ---- notices: what the map needs or why it is not shown (the geological model is unaffected)
  function renderGmNotice() {
    const box = $("gmNotice");
    if (!S.P || !vmHasMap()) { box.hidden = true; return; }
    const st = G.state;
    let cls = "", html = "";
    if (st === "NOT_CONFIGURED") html = `<p><b>${esc(t("gm_nc_title"))}</b></p><p>${esc(t("gm_nc_text"))}</p>`;
    else if (st === "CONSENT_REQUIRED") {
      html = `<p><b>${esc(t("gm_consent_title"))}</b></p><p>${esc(t("gm_consent_text"))}</p><ul><li>${esc(t("gm_consent_sent"))}</li>
        <li>${esc(t("gm_consent_not_sent"))}</li><li>${esc(t("gm_consent_elev"))}</li><li>${esc(t("gm_consent_terms"))}</li></ul>
        <label class="chk"><input type="checkbox" id="gmConsentChk"> ${esc(t("gm_consent_check"))}</label>
        <div class="actions"><button type="button" class="primary" id="gmConsentBtn" disabled>${esc(t("gm_consent_btn"))}</button>
        <button type="button" id="gmConsentNo">${esc(t("gm_consent_no"))}</button></div>`;
    } else if (st === "CRS_REQUIRED") { cls = "warn"; html = `<p><b>${esc(t("gm_crs_title"))}</b></p><p>${esc(t("gm_crs_text"))}</p>${crsFormHtml("gmN")}`; }
    else if (st === "NO_COLLARS") { cls = "warn"; html = `<p>${esc(t("gm_no_collars"))}</p>`; }
    else if (st === "LOADING") html = `<p>${esc(t("gm_loading"))}</p>`;
    else if (st === "AUTH_ERROR") { cls = "err"; html = `<p><b>${esc(t("gm_auth_title"))}</b></p><p>${esc(t("gm_auth_text"))}</p><p class="muted small">${esc(t("gm_kept"))}</p>`; }
    else if (st === "LOAD_ERROR" || st === "LOAD_TIMEOUT") {
      cls = "err"; html = `<p><b>${esc(t("gm_load_title"))}</b> (${esc(st)})</p><p>${esc(t("gm_load_text"))}</p>${G.csp.length ? `<p class="muted small">CSP: ${esc(G.csp.join(" · "))}</p>` : ""}
        <p class="muted small">${esc(t("gm_kept"))}</p><div class="actions"><button type="button" id="gmRetry">${esc(t("gm_retry"))}</button></div>`;
    } else if (st === "ERROR") { cls = "err"; html = `<p><b>${esc(t("gm_error_title"))}</b> ${esc(G.detail)}</p><p class="muted small">${esc(t("gm_kept"))}</p><div class="actions"><button type="button" id="gmRetry">${esc(t("gm_retry"))}</button></div>`; }
    else if (st === "OUTSIDE_CRS_AREA") { cls = "warn"; html = `<p><b>${esc(t("gm_outside_title"))}</b></p><p>${esc(G.detail)}</p>`; }
    if (S.vm === "g3d" && (st === "READY" || st === "OUTSIDE_CRS_AREA")) {
      if (G.g3dState === "UNAVAILABLE") { cls = "warn"; html += `<p><b>${esc(t("gm_3d_unavailable"))}</b> ${esc(G.g3dDetail)}</p><p>${esc(t("gm_3d_fallback"))}</p>`; }
      else if (G.g3dState === "NO_RESPONSE") { cls = "warn"; html += `<p>${esc(t("gm_3d_no_response"))}</p><div class="actions"><button type="button" id="gmTo2d">${esc(t("vm_map"))}</button></div>`; }
      else if (G.g3dState === "LOADING") html += `<p>${esc(t("gm_3d_loading"))}</p>`;
      if (G.g3dState !== "UNAVAILABLE") html += `<p class="muted small">${esc(t("gm_3d_surface_only"))}</p>`;
    }
    box.className = `gm-notice ${cls}`;
    setHtml(box, html);
    box.hidden = !html;
    const chk = $("gmConsentChk"), btn = $("gmConsentBtn");
    if (chk && btn) chk.onchange = () => { btn.disabled = !chk.checked; };
    if (btn) btn.onclick = giveConsent;
    const no = $("gmConsentNo"); if (no) no.onclick = () => setVm("model");
    const rt = $("gmRetry"); if (rt) rt.onclick = () => { G.state = "IDLE"; G.csp = []; mapRefresh(); };
    const to2 = $("gmTo2d"); if (to2) to2.onclick = () => setVm("map");
    bindCrsForm("gmN");
    if (S.vm === "g3d" && G.g3dState === "LOADED") box.hidden = !html;
  }
  async function giveConsent() {
    const r = await apiPost("api/map-consent", { given: true });
    if (r.status !== 200) { setStatus("error", (r.data && r.data.message) || t("failed")); return; }
    if (G.data) G.data.consent = true;
    G.state = "IDLE";
    mapRefresh();
  }
  // ---- collar CRS: needed to place the drillholes (never guessed; the user confirms an EPSG code)
  function crsFormHtml(p) {
    return `<div class="optrow"><label for="${p}Epsg">EPSG</label> <input id="${p}Epsg" list="${p}List" inputmode="numeric" pattern="[0-9]{4,5}" size="8">
      <datalist id="${p}List"><option value="32646">WGS 84 / UTM 46N</option><option value="32647">WGS 84 / UTM 47N</option>
      <option value="32648">WGS 84 / UTM 48N</option><option value="32649">WGS 84 / UTM 49N</option><option value="4326">WGS 84 (lat/lon)</option></datalist>
      <button type="button" id="${p}CrsBtn">${esc(t("crs_confirm_manual"))}</button></div><div class="muted small">${esc(t("gm_crs_help"))}</div>`;
  }
  function bindCrsForm(p) { const b = $(`${p}CrsBtn`); if (b) b.onclick = () => confirmCrs($(`${p}Epsg`).value); }
  function renderGmGroup() {
    const st = $("gmState");
    if (!st) return;
    const has = !!S.P && !!(G.cfg && G.cfg.configured); // v5.0: optional, off unless enabled with a key
    $("gmGrp").hidden = !has;
    if (!has) return;
    const label = tr("gms_" + String(G.state).toLowerCase(), G.state);
    setHtml(st, `<span class="st">${esc(label)}</span>${S.vm === "g3d" ? ` · ${esc(t("vm_g3d"))}: ${esc(tr("g3s_" + String(G.g3dState).toLowerCase(), G.g3dState))}` : ""}`);
    document.querySelectorAll("#cMapType button").forEach((b) => b.classList.toggle("active", b.dataset.mt === S.mapType));
    const crs = (S.P.dataset || {}).crs || {};
    let ch = "";
    if (!crs.epsg || G.showCrsForm) {
      ch = `<div class="notice"><b>${esc(t("gm_crs_title"))}</b>${crs.epsg ? "" : `<div class="muted small">${esc(t("gm_crs_text"))}</div>`}${crsFormHtml("gmS")}</div>`;
    } else {
      ch = `<div class="small">CRS: EPSG:${esc(crs.epsg)} · ${esc(tr("crs_st_" + String(crs.status || "").toLowerCase(), crs.status || ""))} <button type="button" class="link" id="gmCrsChange">${esc(t("gm_crs_change"))}</button></div>`;
    }
    setHtml($("gmCrs"), ch);
    bindCrsForm("gmS");
    const cc = $("gmCrsChange"); if (cc) cc.onclick = () => { G.showCrsForm = true; renderGmGroup(); };
    setHtml($("gmElev"), elevHtml());
    const eb = $("gmElevBtn"); if (eb) eb.onclick = () => estimateElevations($("gmElevCmp") && $("gmElevCmp").checked);
  }
  // ---- collar elevations: MEASURED / GOOGLE_ELEVATION_ESTIMATED (approximate, on request) / UNKNOWN
  function elevHtml() {
    if (!G.data || !(G.data.holes || []).length) return "";
    const hs = G.data.holes, n = (s) => hs.filter((h) => h.z_status === s).length;
    const unknown = hs.filter((h) => h.z_status === "UNKNOWN"), est = unknown.filter((h) => G.elev.has(h.id));
    let html = `<table class="grid gm-elev"><tr><th>${esc(t("gm_collar_z"))}</th><th>n</th></tr>
      <tr><td>MEASURED</td><td class="n">${n("MEASURED")}</td></tr>${n("DEM_DERIVED") ? `<tr><td>DEM_DERIVED</td><td class="n">${n("DEM_DERIVED")}</td></tr>` : ""}
      <tr><td>UNKNOWN</td><td class="n">${unknown.length}</td></tr><tr><td>GOOGLE_ELEVATION_ESTIMATED</td><td class="n">${est.length}</td></tr></table>`;
    const ready = (G.state === "READY" || G.state === "OUTSIDE_CRS_AREA") && G.cfg && G.cfg.elevation;
    if (ready && unknown.length) {
      html += `<button type="button" id="gmElevBtn"${G.elevState === "RUNNING" ? " disabled" : ""}>${esc(t("gm_elev_btn"))}</button>
        ${n("MEASURED") ? `<label class="chk"><input type="checkbox" id="gmElevCmp"${G.elevCompare ? " checked" : ""}> ${esc(t("gm_elev_compare"))}</label>` : ""}`;
    }
    if (G.elevState && G.elevState !== "DONE") html += `<div class="muted small">${esc(tr("gme_" + G.elevState.split(":")[0].toLowerCase(), G.elevState))}${G.elevState.includes(":") ? ` (${esc(G.elevState.split(":")[1])})` : ""}</div>`;
    if (est.length) html += `<table class="grid gm-elev"><tr><th>${esc(t("drillhole"))}</th><th>≈ m</th></tr>${est.map((h) => `<tr><td>${esc(h.id)}</td><td class="n">${esc(fmt(G.elev.get(h.id).z))}</td></tr>`).join("")}</table>`;
    const cmp = hs.filter((h) => h.z_status === "MEASURED" && G.elev.has(h.id)).map((h) => G.elev.get(h.id).z - h.z).sort((a, b) => a - b);
    if (cmp.length) html += `<div class="small">${esc(t("gm_elev_offset"))}: ${esc(fmt(percentile(cmp, 50)))} m (n=${cmp.length}, ${esc(fmt(cmp[0]))} … ${esc(fmt(cmp[cmp.length - 1]))} m)</div>`;
    if (est.length || cmp.length || (ready && unknown.length)) html += `<div class="muted small">${esc(t("gm_google_z_note"))}</div>`;
    return html;
  }
  async function estimateElevations(compare) {
    if (!(window.google && google.maps && G.data)) return;
    G.elevCompare = !!compare;
    const hs = G.data.holes.filter((h) => h.z_status === "UNKNOWN" || (compare && h.z_status === "MEASURED"));
    if (!hs.length) return;
    G.elevState = "RUNNING"; renderGmGroup();
    try {
      const { ElevationService } = await google.maps.importLibrary("elevation");
      const svc = new ElevationService();
      for (let k = 0; k < hs.length; k += 256) { // well below the documented 512 locations per request
        const batch = hs.slice(k, k + 256);
        const r = await svc.getElevationForLocations({ locations: batch.map((h) => ({ lat: h.lat, lng: h.lon })) });
        (r && r.results ? r.results : []).forEach((x, j) => { if (x && Number.isFinite(x.elevation)) G.elev.set(batch[j].id, { z: x.elevation, res: x.resolution }); });
      }
      G.elevState = "DONE";
    } catch (e) {
      const code = (e && (e.code || e.name)) || "UNKNOWN_ERROR";
      G.elevState = `ERROR:${code}`;
      reportClientError({ stage: "map_elevation", kind: "google_maps", code, exception: e && e.name });
    }
    renderGmGroup(); renderCard();
  }
  function resetMap() { // a new model / cleared session: nothing of the previous project stays on the map
    G.data = null; G.dataFor = null; G.fitted = null; G.elev.clear(); G.elevState = ""; G.colors = new Map(); G.lastFocus = []; G.showCrsForm = false;
    if (G.overlay) G.overlay.setHoles([]);
    G.lines.forEach((l) => l.setMap(null)); G.lines = []; G.rects.forEach((x) => x.setMap(null)); G.rects = [];
    G.g3dItems.forEach((x) => x.remove()); G.g3dItems = [];
    if (G.state !== "AUTH_ERROR") G.state = "IDLE";
    $("gmCard").hidden = true; $("gmLegend").hidden = true; $("gmNotice").hidden = true;
    ["gmNotice", "gmCrs", "gmElev"].forEach((id) => { $(id).__html = null; }); // a new project's questions start blank
    applyVm(); renderGmGroup();
  }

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
    $("btnContinue").onclick = continueRun;
    $("btnClear").onclick = clearSession;
    $("btnDriveTest").onclick = driveTest;
    $("btnMapping").onclick = () => openMapping(S.schema, S.session && Object.assign({}, S.session.request, { mapping: S.session.mapping }), S.manifest && S.manifest.discovery);
    $("mapApply").onclick = applyMapping;
    $("mapCancel").onclick = () => { $("mapModal").classList.remove("open"); MAP = null; };
    $("cArea").onchange = (e) => { S.area = e.target.value; renderHoleList(); update(); renderTerrainStatus(); autoAreaTerrain(); };
    $("hAll").onclick = () => { if (!S.P) return; S.P.holes.forEach((h, i) => { if (S.area === "" || String(h.area) === S.area) S.holes.add(i); }); renderHoleList(); update(); };
    $("hNone").onclick = () => { if (!S.P) return; S.P.holes.forEach((h, i) => { if (S.area === "" || String(h.area) === S.area) S.holes.delete(i); }); renderHoleList(); update(); };
    $("cElement").onchange = (e) => { S.element = e.target.value; setThresholdDefault(); update(); };
    $("cInst").onchange = (e) => { S.inst = e.target.value; update(); };
    $("cMethod").onchange = (e) => { S.method = e.target.value; update(); };
    for (const [id, key] of [["cDmin", "dmin"], ["cDmax", "dmax"], ["cGmin", "gmin"], ["cGmax", "gmax"], ["cThr", "thr"], ["cSecAz", "secAz"], ["cSecHalf", "secHalf"]])
      $(id).addEventListener("input", () => { S[key] = num(id); if (key === "secAz" && S.secAz == null) S.secAz = 0; if (key === "secHalf" && !S.secHalf) S.secHalf = 50; update(); });
    $("cScale").onchange = (e) => { S.scale = e.target.value; prefs.scale = S.scale; savePrefs(); update(); };
    $("cSize").oninput = (e) => { S.size = +e.target.value; prefs.size = S.size; savePrefs(); update(); };
    $("cVe").onchange = (e) => { S.ve = +e.target.value; update(); };
    $("btnCancel").onclick = cancelRun;
    document.querySelectorAll("#cFrame button").forEach((b) => { b.onclick = () => { S.relative = b.dataset.frame === "rel"; renderAll(); }; });
    $("cShowAll").onchange = (e) => { S.showAll = e.target.checked; renderHoleList(); update(); };
    $("cLabels").onchange = (e) => { S.labels = e.target.checked; update(); };
    $("cLith").onchange = (e) => { S.lith = e.target.checked; update(); };
    $("vpLith").onclick = (e) => { // a code chip hides / shows that lithology in 3D and in the 2D section
      const b = e.target.closest("button[data-lc]"); if (!b) return;
      const c = Number(b.dataset.lc);
      if (S.lithOff.has(c)) S.lithOff.delete(c); else S.lithOff.add(c);
      update();
    };
    $("ipOn").onchange = (e) => { S.ip.on = e.target.checked; update(); };
    $("ipOpacity").oninput = (e) => { S.ip.opacity = +e.target.value; update(); };
    document.querySelectorAll("#ipProp button").forEach((b) => { b.onclick = () => { S.ip.prop = b.dataset.prop; renderIpPanel(); ipRefreshBlocks(); }; });
    $("ipThr").oninput = (e) => {
      const st = ipStats(S.ip.prop); if (!st) return;
      S.ip.thr[S.ip.prop] = st.st.min + (st.st.max - st.st.min) * (+e.target.value) / 100;
      renderIpPanel(); ipThrChanged();
    };
    $("ipList").onclick = async (e) => {
      const b = e.target.closest("button[data-ipk]"); if (!b || S.ip.running) return;
      S.ip.running = true; b.disabled = true;
      try { await ipAction({ action: b.dataset.ipa, key: b.dataset.ipk }); await ipRefreshBlocks(); if (S.tab === "ip") renderIpTab(); }
      finally { S.ip.running = false; }
    };
    document.querySelectorAll("#cView button[data-view]").forEach((b) => {
      b.onclick = () => {
        S.view = b.dataset.view;
        if (S.view === "transparent" && S.ter.opacity > 60) S.ter.opacity = 45;
        if (S.view === "real") S.ter.opacity = 100;
        if (S.view !== "holes") S.ter.on = true;
        $("tOpacity").value = S.ter.opacity; $("tOn").checked = S.ter.on;
        if (S.view !== "holes" && S.relative) S.relative = false; // terrain is absolute: leave the relative preview
        if (S.mode === "section" && S.view === "top") S.mode = "points";
        renderAll();
      };
    });
    $("tReset").onclick = () => { if (S.plotKind === "3d") Plotly.relayout("viewport", { "scene.camera": camera(S.view === "top" ? "top" : "iso") }); };
    $("tOn").onchange = (e) => { S.ter.on = e.target.checked; if (!S.ter.on && S.view !== "holes") S.view = "holes"; else if (S.ter.on && S.view === "holes") S.view = "real"; renderAll(); };
    $("tOrtho").onchange = (e) => { S.ter.ortho = e.target.checked; update(); };
    $("tOv").onchange = (e) => { S.ter.ov = e.target.checked; update(); };
    $("tHs").onchange = (e) => { S.ter.hs = e.target.checked; update(); };
    $("tOpacity").oninput = (e) => { S.ter.opacity = +e.target.value; update(); };
    $("tRes").onchange = (e) => { S.ter.res = +e.target.value; update(); };
    $("tCutAxis").onchange = (e) => { S.ter.cutAxis = e.target.value; update(); };
    $("tCut").oninput = (e) => { S.ter.cut = +e.target.value; update(); };
    for (const [id, key] of [["sValid", "valid"], ["sLod", "lod"], ["sQc", "qc"], ["sExcl", "excl"]])
      $(id).onchange = (e) => { S.show[key] = e.target.checked; update(); };
    document.querySelectorAll("#cModes button").forEach((b) => { b.onclick = () => { S.mode = b.dataset.mode; renderAll(); }; });
    // v5.2 assay bars: display settings only - redrawn from this page's model, never re-imported
    $("bSide").onchange = (e) => { S.bar.side = +e.target.value; update(); };
    $("bAz").addEventListener("input", () => { const v = num("bAz"); S.bar.az = v == null ? 90 : ((v % 360) + 360) % 360; update(); });
    $("bAxis").onchange = (e) => { S.bar.axis = e.target.value; update(); };
    $("bColour").onchange = (e) => { S.bar.colour = e.target.value; update(); };
    $("bVmax").addEventListener("input", () => { S.bar.vmax = num("bVmax"); update(); });
    $("bLen").addEventListener("input", () => { S.bar.len = num("bLen"); update(); });
    $("bThick").oninput = (e) => { S.bar.thick = +e.target.value; syncBarCtl(); update(); };
    $("bShared").onchange = (e) => { S.bar.shared = e.target.checked; update(); };
    $("bAnom").onchange = (e) => { S.bar.anom = e.target.checked; update(); };
    $("bBase").onchange = (e) => { S.bar.base = e.target.checked; update(); };
    $("aMode").onchange = (e) => { S.assay.mode = e.target.value; renderBottom(); };
    $("aHole").onchange = (e) => { S.assay.hole = e.target.value === "" ? null : +e.target.value; renderBottom(); };
    $("aAz").addEventListener("input", () => { S.assay.az = num("aAz"); renderBottom(); });
    document.querySelectorAll("#btabs button").forEach((b) => { b.onclick = () => { S.tab = b.dataset.tab; renderBottom(); }; });
    document.querySelectorAll(".toolbar [data-cam]").forEach((b) => {
      b.onclick = () => {
        if (S.plotKind !== "3d") return;
        if (b.dataset.cam === "extent") { S.extentAll = !S.extentAll; b.classList.toggle("active", S.extentAll); render3D(); return; }
        const cam = camera(b.dataset.cam === "reset" ? "iso" : b.dataset.cam);
        if (b.dataset.cam === "reset") {
          if (S.extentAll) { S.extentAll = false; document.querySelectorAll('.toolbar [data-cam="extent"]').forEach((x) => x.classList.remove("active")); render3D(); }
          Plotly.relayout("viewport", { "scene.camera": cam });
        } else Plotly.relayout("viewport", { "scene.camera": cam });
      };
    });
    $("btnFull").onclick = () => { const w = $("vpWrap"); (document.fullscreenElement ? document.exitFullscreen() : w.requestFullscreen()).catch(() => {}); };
    document.addEventListener("fullscreenchange", () => setTimeout(() => { if (S.plotKind) Plotly.Plots.resize("viewport"); }, 100));
    $("modalClose").onclick = () => $("modal").classList.remove("open");
    // v4.9 view mode (3D model / satellite map / split / Google 3D), map type and map layers - display only
    document.querySelectorAll("#cViewMode button").forEach((b) => { b.onclick = () => setVm(b.dataset.vm); });
    document.querySelectorAll("#cMapType button").forEach((b) => {
      b.onclick = () => {
        S.mapType = b.dataset.mt; prefs.mapType = S.mapType; savePrefs();
        if (G.map) G.map.setMapTypeId(S.mapType);
        if (G.g3d) { try { G.g3d.mode = S.mapType === "hybrid" ? "HYBRID" : "SATELLITE"; } catch (e) { /* older API */ } }
        renderGmGroup();
      };
    });
    ["gmCollars", "gmTraces", "gmAreas", "gmColor"].forEach((id) => { $(id).onchange = () => guard("map", mapUpdate); });
  }

  async function start() {
    if (!window.Plotly) {
      document.body.insertAdjacentHTML("afterbegin", '<div class="notice error">plotly.min.js is missing (vendor/). Install the "plotly" Python package in the dashboard environment.</div>');
    }
    wire();
    applyI18n();
    let hp = hashParams();
    const recovered = "recovered" in hp; // the same account signed in again and kept its session
    if (!hp.source) {
      try { const ret = sessionStorage.getItem("ngm3d.return"); sessionStorage.removeItem("ngm3d.return"); if (ret && !hp.auth_error) { history.replaceState(null, "", ret); hp = hashParams(); } }
      catch (e) { /* ignore */ }
    }
    if (hp.lang && window.NGM_I18N[hp.lang]) setLang(hp.lang);
    if (TABS.includes(hp.tab)) S.tab = hp.tab;
    await loadSession();
    renderEmpty();
    if (S.session && S.session.authenticated) { // v4.9: the default view is split (map + model) when Google Maps is set up
      try { G.cfg = await getJSON("api/maps-config"); } catch (e) { G.cfg = null; }
    }
    // v5.0: the geological 3D view (project DEM + orthophoto + drillholes) is the view; the Google map exists only
    // when the deployment enabled it with a key - never a preference left from v4.9
    const mapsOn = !!(G.cfg && G.cfg.configured);
    $("cViewMode").hidden = !mapsOn;
    if (!mapsOn || !S.vm) S.vm = "model";
    applyVm();
    if (hp.auth_error) {
      const key = "auth_" + String(hp.auth_error).toLowerCase().replace(/[^a-z_]/g, "");
      setStatus("error", I18N[key] || t("auth_failed"));
    }
    if (S.session && S.session.session_lost && !(S.session.authenticated && S.session.model)) showSessionLost(S.session.session_lost, S.session.server);
    if (S.session && S.session.early) renderEarly(S.session.early, S.session.pending_crs);
    if (S.session && S.session.model) {
      try { await loadModel(); setStatus("ok", t(recovered ? "recovered" : "restored")); } catch (e) { /* model gone */ }
    }
    if (recovered && location.hash.includes("recovered")) history.replaceState(null, "", location.pathname);
    if (S.session && S.session.resume && S.session.authenticated && !S.session.busy) { // interrupted by an expired sign-in
      setStatus("busy", t("resuming"));
      await run("api/resume", {}, S.session.resume.kind === "continue" ? "continue" : "terrain");
    }
    if (S.session && S.session.busy) { // a job of this session is still running: follow it
      try { const p = await getJSON("api/progress"); if (p.job && p.job.state === "running") await follow(p.job.id); }
      catch (e) { /* nothing to follow */ }
    }
    // v5.3: the deployment's default project (NGM_DEFAULT_SOURCE_URL) opens without typing the link - generated once
    // per session; a link in the address (#source=) or a model already in the session takes precedence
    if (!hp.source && S.session && !S.session.busy) {
      const dflt = S.session.default_source;
      if (dflt && !S.P && !(S.session.model) && canProcess()) { $("fUrl").value = dflt; setStatus("busy", t("default_source_opening")); await generate(); }
      else if (dflt && !$("fUrl").value) $("fUrl").value = (S.session.request && S.session.request.source_url) || dflt;
      else if (S.session.default_source_set && !canProcess() && S.session.auth_mode === "oauth")
        setStatus("info", t("default_source_sign_in"), linkButton(t("sign_in"), signIn));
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
