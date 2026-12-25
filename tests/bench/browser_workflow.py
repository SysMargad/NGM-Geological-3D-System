"""The full dashboard workflow in a real browser against the benchmark server, with the container's
memory sampled throughout (v4.8). SYNTHETIC workload only (tests.bench.serve_workload).

    python -m tests.bench.browser_workflow http://127.0.0.1:8080 --container ngm --report /tmp/report.json

v5.0 default - ONE click, as a user does it: open the page -> paste the folder link -> Generate 3D Model
ONCE -> answer the compact CRS prompt once while the run goes on (the collar table states no CRS) -> wait.
Nothing else is clicked: no Continue processing, no Load / Retry terrain, no DEM choice. The run must end with
every table file read (several automatic batches: --read-budget on the server), the confirmed CRS in the model,
the project DEM (1.3 GB in CI, read in byte ranges) as terrain with the RGB orthophoto as texture, the ECW
reported as unsupported, DEM-derived collar elevations, the model redrawn while the run went on, and the
terrain drawn in the 3D view. Then choosing another area in the Area filter loads its terrain by itself.
v5.1: Generate draws the coarse DEM overview (shaded relief + elevation colours) around every collar group and
reads the project DEM first (the primary DEM candidate must be SELECTED although 65 unrelated rasters sit in the
project folder and the DEM has NoData at its centre); the orthophoto texture and the detailed terrain of a group
are read when its area is selected. The ECW must be reported with ORTHOPHOTO_CONVERSION_REQUIRED, 0 bytes read.
v5.2: the eight stages come from the backend (`run_stages`): every stage ends in a final state, the page lists
the eight stages with their states, the DEM is read before the pXRF tables when the CRS is known in time, and the
run is COMPLETE_SUCCESS only with the DEM terrain and the orthophoto texture. The ECW is never decoded: it is
ECW_DECODER_UNAVAILABLE (conversion required) or SUPERSEDED_BY_COG (its RGB COG equivalent is used), 0 bytes
read. The default 3D scene shows the downhole assay bars (one batched trace); the 2D assay section shows the
bars with the actual DEM profile; a reading picked in 2D is selected in 3D; switching elements makes no data
request (only the page's own model is redrawn).
--raster-free: the v4.9 mode (satellite map in split view with the Maps API stub; terrain DISABLED).

Memory comes from the server's /healthz (container cgroup: working set, memory.peak) every second and,
with --container, from `docker inspect` at the end (OOMKilled, restarts). The run fails when the
process restarted (boot ID changed), the container was OOM-killed, a step failed, or the peak reached
--max-peak-mb. Screenshots only with --screenshots DIR (synthetic data; a directory outside the repository).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Any

from tests.fixtures import workload as wl

STUB = (__import__("pathlib").Path(__file__).with_name("google_maps_stub.js")).read_text(encoding="utf-8")


class Sampler(threading.Thread):
    """/healthz memory every `period` s: the server measures its own container (cgroup)."""

    def __init__(self, base: str, period: float = 1.0):
        super().__init__(daemon=True)
        self.base, self.period = base.rstrip("/"), period
        self.samples: list[dict[str, Any]] = []
        self.failures = 0
        self.step = "start"
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                with urllib.request.urlopen(self.base + "/healthz", timeout=10) as r:
                    m = json.loads(r.read()).get("memory") or {}
                self.samples.append({"t": time.time(), "step": self.step, **m})
            except Exception:
                self.failures += 1
                self.samples.append({"t": time.time(), "step": self.step, "unreachable": True})
            self._stop.wait(self.period)

    def stop(self) -> None:
        self._stop.set()

    def first(self, step: str, key: str = "used_mb") -> float | None:
        v = [s[key] for s in self.samples if s.get(key) is not None and s["step"] == step]
        return v[0] if v else None

    def peak(self, step: str | None = None, key: str = "used_mb") -> float | None:
        v = [s[key] for s in self.samples if s.get(key) is not None and (step is None or s["step"] == step)]
        return max(v) if v else None


def session(page) -> dict:
    return page.evaluate("async () => (await fetch('api/session', {cache: 'no-store'})).json()")


# area index (the #cArea option value) -> hole IDs from the model payload (gzip JSON, decoded as the page does)
AREA_HOLES_JS = """async () => {
  const r = await fetch('api/model', {cache: 'no-store'});
  const buf = await r.arrayBuffer(); const b = new Uint8Array(buf);
  const txt = (b[0] === 0x1f && b[1] === 0x8b)
    ? await new Response(new Blob([buf]).stream().pipeThrough(new DecompressionStream('gzip'))).text()
    : new TextDecoder().decode(b);
  const P = JSON.parse(txt); const out = {};
  for (const h of P.holes || []) { if (h.area == null) continue; const k = String(h.area); (out[k] = out[k] || []).push(h.id); }
  return out;
}"""


def groups_of(page, holes: set[str]) -> list[dict]:
    """The terrain groups that contain any of `holes` (terrain report)."""
    tr = page.evaluate("async () => { const r = await fetch('api/terrain_report'); return r.ok ? r.json() : {}; }")
    return [g for g in tr.get("groups") or [] if holes & set(g.get("holes") or [])]


def busy(page) -> bool:
    return page.evaluate("() => document.getElementById('btnGenerate').disabled")


def wait_idle(page, timeout_s: float, on_tick=None, quiet_s: float = 4.0) -> None:
    """Until the page has been idle for `quiet_s` (a finished import may start the CRS terrain job)."""
    end = time.time() + timeout_s
    idle_since = None
    time.sleep(1.0)
    while True:
        if busy(page):
            idle_since = None
        elif idle_since is None:
            idle_since = time.time()
        elif time.time() - idle_since >= quiet_s:
            return
        if on_tick:
            on_tick()
        if time.time() > end:
            raise TimeoutError("the step did not finish in time")
        time.sleep(0.5)


def status(page) -> dict:
    return page.evaluate("() => { const s = document.getElementById('statusLine');"
                         " return {kind: s.className.replace('status', '').trim(), text: s.textContent}; }")


def visible(page, sel: str) -> bool:
    el = page.query_selector(sel)
    return bool(el and el.is_visible())


STAGES8 = ["discovery", "collars", "dem", "ortho", "geometry", "pxrf", "unified", "validation"]
# the page's plotted traces, read from the Plotly graph div (counts only - no data values leave the page)
TRACES_JS = """(id) => { const g = document.getElementById(id); return (g && g.data ? g.data : []).map(t => ({
  type: t.type, name: String(t.name || ''), n: (t.x || []).filter(v => v != null).length,
  bar_hover: String(t.hovertemplate || '').includes('customdata[10]'), mode: t.mode || '',
  profile: t.type === 'scatter' && t.mode === 'lines' && String(t.hovertemplate || '').includes('%{y:.1f} m'),
  selected: t.type === 'scatter3d' && t.marker && t.marker.symbol === 'circle-open' && (t.x || []).length === 1,
  lith: String(t.legendgroup || '') === 'lith', ip: String(t.legendgroup || '') === 'ip',
  colorbar: t.marker && t.marker.colorbar && t.marker.colorbar.title ? String(t.marker.colorbar.title.text || '') : '' })); }"""
DATA_PATHS = ("api/model", "api/terrain", "api/generate", "api/refresh", "api/continue", "api/crs", "api/job",
              "api/progress", "api/audit", "api/discovery", "api/qaqc", "api/manifest", "api/schema")


def v52_checks(page, shots: str | None) -> dict[str, Any]:
    """Stage list, assay bars (3D + 2D section), linked selection and element switching without data requests."""
    import os
    out: dict[str, Any] = {}
    out["ui_stages"] = page.evaluate("() => Array.from(document.querySelectorAll('#runSteps li[data-stage]'))"
                                     ".map(n => [n.dataset.stage, n.dataset.state])")
    out["job_run_stages"] = page.evaluate("async () => { const r = await (await fetch('api/job', {cache: 'no-store'})).json();"
                                          " const s = (r.result || {}).run_stages || {}; return {finished: s.finished,"
                                          " stages: (s.stages || []).map(x => [x.key, x.state, x.order])}; }")
    tr3 = page.evaluate(TRACES_JS, "viewport")
    out["bars_3d"] = sum(t["n"] // 2 for t in tr3 if t["bar_hover"] and t["type"] == "scatter3d" and t["mode"] == "lines")
    out["bar_traces_3d"] = sum(1 for t in tr3 if t["bar_hover"] and t["type"] == "scatter3d" and t["mode"] == "lines")
    out["traces_3d"] = len(tr3)
    if shots:
        os.makedirs(shots, exist_ok=True)
        page.screenshot(path=os.path.join(shots, "v52_3d_bars.png"))
        # one drillhole: the camera fits it and its bars (display filter only; restored afterwards)
        page.click("#hNone")
        page.locator("#cHoles input[type=checkbox]").first.check()
        time.sleep(2.0)
        page.screenshot(path=os.path.join(shots, "v52_3d_bars_one_hole.png"))
        page.click("#hAll")
        time.sleep(1.5)
    # element switch: only the page's model is redrawn (no data request of any kind)
    reqs: list[str] = []
    listener = lambda r: reqs.append(r.url)  # noqa: E731
    page.on("request", listener)
    opts = page.evaluate("() => Array.from(document.querySelectorAll('#cElement option')).map(o => o.value)")
    first = page.input_value("#cElement")
    for el in [x for x in opts if x != first][:3] + [first]:
        page.select_option("#cElement", el)
        time.sleep(0.8)
    page.remove_listener("request", listener)
    out["element_switch_data_requests"] = sorted({u.split("?")[0] for u in reqs if any(p in u for p in DATA_PATHS)})
    out["element_switch_bars"] = sum(t["n"] // 2 for t in page.evaluate(TRACES_JS, "viewport") if t["bar_hover"])
    # 2D assay section (single hole along its collar azimuth, then the selected / shown holes)
    page.click("#btabs button[data-tab=assay]")
    page.wait_for_function("() => { const g = document.getElementById('chAssay'); return g && g.data && g.data.length; }",
                           timeout=60_000)
    a2 = page.evaluate(TRACES_JS, "chAssay")
    out["bars_2d_single"] = sum(t["n"] for t in a2 if t["type"] == "bar")
    out["bar_traces_2d"] = sum(1 for t in a2 if t["type"] == "bar")
    out["dem_profile_2d"] = any(t["profile"] for t in a2)
    out["assay_note"] = page.evaluate("() => document.getElementById('assayNote').textContent.length")
    if shots:
        page.screenshot(path=os.path.join(shots, "v52_2d_assay_single.png"))
    # linked selection: a bar picked in the 2D section is selected in the 3D view
    page.evaluate("""() => { const g = document.getElementById('chAssay');
      const t = g.data.find(x => x.type === 'bar'); if (!t || !t.customdata.length) return;
      g.emit('plotly_click', {points: [{customdata: t.customdata[Math.floor(t.customdata.length / 2)]}]}); }""")
    time.sleep(1.5)
    out["linked_selection_3d"] = any(t["selected"] for t in page.evaluate(TRACES_JS, "viewport"))
    # selected holes: the picked hole plus its two nearest neighbours (from the 3D collar markers), focused by
    # name in the hole list as a user would; the section plane is then fitted through their collars
    near = page.evaluate("""() => { const g = document.getElementById('viewport');
      const c = (g.data || []).find(t => Array.isArray(t.customdata) && Array.isArray(t.customdata[0])
                                         && t.customdata[0].length === 4 && String(t.mode).includes('markers'));
      if (!c) return [];
      const pick = Array.from(document.querySelectorAll('#cHoles label > span:not(.hint)'))
        .find(s => s.style.fontWeight === '700');
      const k0 = c.customdata.findIndex(d => pick && d[1] === pick.textContent);
      if (k0 < 0) return [];
      return c.customdata.map((d, k) => [Math.hypot(c.x[k] - c.x[k0], c.y[k] - c.y[k0]), d[1]])
        .filter((_, k) => k !== k0).sort((a, b) => a[0] - b[0]).slice(0, 2).map(x => x[1]); }""")
    out["neighbours"] = len(near)
    for name in near:
        page.locator("#cHoles").get_by_text(name, exact=True).first.click()
        time.sleep(0.6)
    out["focused_holes"] = page.evaluate("() => Array.from(document.querySelectorAll('#cHoles label > span:not(.hint)'))"
                                         ".filter(s => s.style.fontWeight === '700').length")
    page.select_option("#aMode", "multi")
    time.sleep(1.5)
    out["bars_2d_multi"] = sum(t["n"] for t in page.evaluate(TRACES_JS, "chAssay") if t["type"] == "bar")
    if shots:
        page.screenshot(path=os.path.join(shots, "v52_2d_assay_multi.png"))
    page.select_option("#aMode", "single")
    page.click("#btabs button[data-tab=discovery]")
    return out


def v52_errors(v: dict[str, Any], seen: dict[str, Any]) -> list[str]:
    errs = []
    ui = v.get("ui_stages") or []
    if [k for k, _ in ui] != STAGES8:
        errs.append(f"v5.2: the page does not list the eight stages in order: {ui}")
    if any(st in ("PENDING", "RUNNING") for _, st in ui):
        errs.append(f"v5.2: a stage is still pending / running after the run: {ui}")
    js = v.get("job_run_stages") or {}
    if not js.get("finished"):
        errs.append(f"v5.2: the job's run_stages are not finished: {js}")
    st = {k: s for k, s, _ in js.get("stages") or []}
    if st.get("validation") != "COMPLETED" or st.get("dem") != "COMPLETED" or st.get("ortho") != "COMPLETED":
        errs.append(f"v5.2: final stage states {st}")
    if not v.get("bars_3d") or v.get("bar_traces_3d") != 1:
        errs.append(f"v5.2: 3D assay bars {v.get('bars_3d')} in {v.get('bar_traces_3d')} trace(s) (one batched trace expected)")
    if v.get("element_switch_data_requests"):
        errs.append(f"v5.2: switching elements requested data: {v['element_switch_data_requests']}")
    if not v.get("bars_2d_single") or v.get("bar_traces_2d") != 1:
        errs.append(f"v5.2: 2D assay section bars {v.get('bars_2d_single')} in {v.get('bar_traces_2d')} trace(s)")
    if not v.get("dem_profile_2d"):
        errs.append("v5.2: the 2D assay section has no DEM profile although the DEM is loaded")
    if not v.get("linked_selection_3d"):
        errs.append("v5.2: a reading picked in the 2D section is not selected in the 3D view")
    if (v.get("focused_holes") or 0) < 2:
        errs.append(f"v5.2: selecting holes in the hole list focused {v.get('focused_holes')} hole(s)")
    elif (v.get("bars_2d_multi") or 0) <= (v.get("bars_2d_single") or 0):
        errs.append(f"v5.2: the section of {v.get('focused_holes')} selected holes has no more bars than one hole: "
                    f"{v.get('bars_2d_multi')}")
    if seen.get("ui_stage_items") != 8:
        errs.append(f"v5.2: the progress list showed {seen.get('ui_stage_items')} stages while running")
    return errs


def v53_checks(page, shots: str | None) -> dict[str, Any]:
    """v5.3 lithology: coloured log intervals along the 3D traces (one trace per code), the layer switch, the band in
    the 2D section, the lithology at a reading in the bar hover, the lithology tab - and no data request for any of it."""
    import os
    out: dict[str, Any] = {}
    reqs: list[str] = []
    listener = lambda r: reqs.append(r.url)  # noqa: E731
    page.on("request", listener)
    page.click("#btabs button[data-tab=discovery]")
    time.sleep(1.0)
    tr3 = page.evaluate(TRACES_JS, "viewport")
    out["lith_traces_3d"] = sum(1 for t in tr3 if t["lith"])
    out["lith_points_3d"] = sum(t["n"] for t in tr3 if t["lith"])
    out["vp_legend_chips"] = page.evaluate("() => document.getElementById('vpLith').hidden ? 0 : "
                                           "document.querySelectorAll('#vpLith button[data-lc]').length")
    out["plotly_legend_lith"] = page.evaluate("() => { const g = document.getElementById('viewport'); "
                                              "return (g.data || []).filter(t => t.legendgroup === 'lith' && t.showlegend !== false).length; }")
    page.click("#vpLith button[data-lc]")  # one code hidden from the chip list, then shown again
    time.sleep(1.2)
    out["lith_traces_3d_one_hidden"] = sum(1 for t in page.evaluate(TRACES_JS, "viewport") if t["lith"])
    page.click("#vpLith button[data-lc]")
    time.sleep(1.2)
    out["lith_enabled"] = page.evaluate("() => !document.getElementById('cLith').disabled && document.getElementById('cLith').checked")
    out["reading_hover_lith"] = page.evaluate("""() => { const g = document.getElementById('viewport');
      const t = (g.data || []).find(x => String(x.hovertemplate || '').includes('customdata[11]'));
      if (!t) return null; const cd = (t.customdata || []).filter(Boolean);
      return cd.length ? cd.filter(c => c[11] && c[11] !== '—').length : 0; }""")
    if shots:
        os.makedirs(shots, exist_ok=True)
        page.screenshot(path=os.path.join(shots, "v53_3d_lithology.png"))
    page.uncheck("#cLith")
    time.sleep(1.5)
    out["lith_traces_3d_off"] = sum(1 for t in page.evaluate(TRACES_JS, "viewport") if t["lith"])
    page.check("#cLith")
    time.sleep(1.5)
    # the lithology tab: strip logs, legend + pXRF by lithology, the log report
    page.click("#btabs button[data-tab=lith]")
    page.wait_for_function("() => { const g = document.getElementById('chLith'); return g && g.data && g.data.length; }",
                           timeout=60_000)
    out["strip_traces"] = sum(1 for t in page.evaluate(TRACES_JS, "chLith") if t["lith"])
    out["report_rows"] = page.evaluate("() => { const t = document.querySelectorAll('#lithTables table'); "
                                       "return t.length > 1 ? t[1].querySelectorAll('tr').length - 1 : 0; }")
    out["legend_rows"] = page.evaluate("() => { const t = document.querySelector('#lithTables table'); "
                                       "return t ? t.querySelectorAll('tr').length - 1 : 0; }")
    first = page.evaluate("() => { const t = document.querySelectorAll('#lithTables table'); "
                          "const r = t.length > 1 ? t[1].querySelector('tr:nth-child(2) td') : null; return r ? r.textContent : null; }")
    if shots:
        page.screenshot(path=os.path.join(shots, "v53_lith_tab.png"))
    opts = page.evaluate("() => Array.from(document.querySelectorAll('#cElement option')).map(o => o.value)")
    el0 = page.input_value("#cElement")
    for el in [x for x in opts if x != el0][:2] + [el0]:  # statistics by lithology follow the element
        page.select_option("#cElement", el)
        time.sleep(0.8)
    # 2D section of a logged hole: lithology band under the bars
    page.click("#btabs button[data-tab=assay]")
    page.select_option("#aMode", "single")
    time.sleep(0.8)
    if first:
        val = page.evaluate("(name) => { const o = Array.from(document.querySelectorAll('#aHole option')).find(x => x.textContent === name);"
                            " return o ? o.value : null; }", first)
        if val is not None:
            page.select_option("#aHole", val)
            time.sleep(1.5)
    a2 = page.evaluate(TRACES_JS, "chAssay")
    out["lith_traces_2d"] = sum(1 for t in a2 if t["lith"])
    out["bars_2d_logged_hole"] = sum(t["n"] for t in a2 if t["type"] == "bar")
    if shots:
        page.screenshot(path=os.path.join(shots, "v53_2d_lithology.png"))
    page.remove_listener("request", listener)
    out["data_requests"] = sorted({u.split("?")[0] for u in reqs if any(p in u for p in DATA_PATHS if p != "api/progress")})
    out["summary"] = ((session(page).get("model") or {}).get("summary") or {}).get("lithology")
    page.click("#btabs button[data-tab=discovery]")
    return out


def v54_checks(page, shots: str | None) -> dict[str, Any]:
    """v5.4 IP 3D inversion grids: after the model the page lists the grids (server scan) and loads the one at the
    drillholes by itself; the far grid is listed, not drawn; eta / rho switch, layer switch, relative frame, IP tab."""
    import os
    out: dict[str, Any] = {}
    t0 = time.time()
    try:
        page.wait_for_function("() => (document.getElementById('viewport').data || []).some(t => t.legendgroup === 'ip')",
                               timeout=180_000)
    except Exception:  # reported below (no IP cells drawn)
        pass
    out["seconds_to_cells"] = round(time.time() - t0, 1)
    info = page.evaluate("async () => (await fetch('api/ip', {cache: 'no-store'})).json()")
    out["entries"] = [{k: e.get(k) for k in ("name", "state", "status")} | {"position": (e.get("position") or {}).get("status"),
                       "cells": (e.get("report") or {}).get("cells")} for e in info.get("entries") or []]
    out["loaded"] = info.get("loaded")
    out["error"] = info.get("error")
    tr3 = page.evaluate(TRACES_JS, "viewport")
    out["ip_traces"] = sum(1 for t in tr3 if t["ip"])
    out["ip_points"] = sum(t["n"] for t in tr3 if t["ip"])
    out["colorbar_eta"] = next((t["colorbar"] for t in tr3 if t["ip"] and t["colorbar"]), "")
    out["panel_rows"] = page.evaluate("() => document.getElementById('ipGrp').hidden ? -1 : "
                                      "document.querySelectorAll('#ipList .ip-row').length")
    if shots:
        os.makedirs(shots, exist_ok=True)
        page.screenshot(path=os.path.join(shots, "v54_3d_ip.png"))
    page.click("#ipProp button[data-prop=rho]")
    time.sleep(2.5)
    tr3 = page.evaluate(TRACES_JS, "viewport")
    out["ip_points_rho"] = sum(t["n"] for t in tr3 if t["ip"])
    out["colorbar_rho"] = next((t["colorbar"] for t in tr3 if t["ip"] and t["colorbar"]), "")
    page.click("#ipProp button[data-prop=eta]")
    time.sleep(2.5)
    page.uncheck("#ipOn")
    time.sleep(1.2)
    out["ip_traces_off"] = sum(1 for t in page.evaluate(TRACES_JS, "viewport") if t["ip"])
    page.check("#ipOn")
    time.sleep(1.2)
    page.click("#cFrame button[data-frame=rel]")
    time.sleep(1.5)
    out["ip_traces_relative"] = sum(1 for t in page.evaluate(TRACES_JS, "viewport") if t["ip"])
    page.click("#cFrame button[data-frame=abs]")
    time.sleep(1.5)
    out["ip_traces_back"] = sum(1 for t in page.evaluate(TRACES_JS, "viewport") if t["ip"])
    page.click("#btabs button[data-tab=ip]")
    time.sleep(1.0)
    out["tab_rows"] = page.evaluate("() => { const t = document.querySelector('#ipBody table'); "
                                    "return t ? t.querySelectorAll('tr').length - 1 : 0; }")
    if shots:
        page.screenshot(path=os.path.join(shots, "v54_ip_tab.png"))
    page.click("#btabs button[data-tab=discovery]")
    return out


def v54_errors(v: dict[str, Any]) -> list[str]:
    errs = []
    ents = {e["name"]: e for e in v.get("entries") or []}
    near, far = ents.get(wl.IP_NAME) or {}, ents.get(wl.IP_FAR_NAME) or {}
    if near.get("state") != "loaded" or near.get("position") != "AT_DRILLHOLES":
        errs.append(f"v5.4: the IP grid at the drillholes was not loaded by itself: {near} (error {v.get('error')})")
    elif near.get("cells") != wl.ip_expected()["cells"]:
        errs.append(f"v5.4: IP cells kept {near.get('cells')} (expected {wl.ip_expected()['cells']})")
    if far.get("state") != "not_drawn" or far.get("position") != "AWAY_FROM_DRILLHOLES":
        errs.append(f"v5.4: the far IP grid is not listed as not drawn: {far}")
    if wl.IP_DECOY.rsplit("/", 1)[-1] in ents:
        errs.append("v5.4: a 2D section CSV was offered as a 3D grid")
    if not v.get("ip_traces") or not v.get("ip_points"):
        errs.append(f"v5.4: no IP cells in the 3D view ({v.get('ip_traces')} traces)")
    if v.get("panel_rows") != 2:
        errs.append(f"v5.4: IP panel rows {v.get('panel_rows')} (2 grids listed expected)")
    if "η" not in (v.get("colorbar_eta") or "") or "ρ" not in (v.get("colorbar_rho") or "") or not v.get("ip_points_rho"):
        errs.append(f"v5.4: eta / rho switch: colourbars {v.get('colorbar_eta')!r} / {v.get('colorbar_rho')!r}, "
                    f"rho cells {v.get('ip_points_rho')}")
    if v.get("ip_traces_off") or v.get("ip_traces_relative") or not v.get("ip_traces_back"):
        errs.append(f"v5.4: IP layer switch / relative frame: off {v.get('ip_traces_off')}, relative "
                    f"{v.get('ip_traces_relative')}, back {v.get('ip_traces_back')}")
    if v.get("tab_rows") != 2:
        errs.append(f"v5.4: IP tab rows {v.get('tab_rows')}")
    return errs


def v53_errors(v: dict[str, Any]) -> list[str]:
    errs = []
    s = v.get("summary") or {}
    if s.get("status") not in ("LITHOLOGY_READY", "LITHOLOGY_PARTIAL") or not s.get("holes"):
        errs.append(f"v5.3: lithology status {s}")
        return errs
    if not v.get("lith_enabled"):
        errs.append("v5.3: the lithology layer is not switched on although logs were read")
    n3 = v.get("lith_traces_3d") or 0
    if not n3 or not v.get("lith_points_3d"):
        errs.append(f"v5.3: no lithology intervals in the 3D view ({n3} traces)")
    if n3 > (v.get("legend_rows") or 0):
        errs.append(f"v5.3: {n3} lithology traces for {v.get('legend_rows')} codes (one trace per code expected)")
    if v.get("vp_legend_chips") != n3 or v.get("plotly_legend_lith"):
        errs.append(f"v5.3: 3D lithology legend chips {v.get('vp_legend_chips')} for {n3} traces "
                    f"(plotly legend entries {v.get('plotly_legend_lith')})")
    if n3 and v.get("lith_traces_3d_one_hidden") != n3 - 1:
        errs.append(f"v5.3: hiding one code left {v.get('lith_traces_3d_one_hidden')} of {n3} traces")
    if v.get("lith_traces_3d_off"):
        errs.append("v5.3: switching the lithology layer off left intervals in the 3D view")
    if not v.get("reading_hover_lith"):
        errs.append("v5.3: no reading's hover names its lithology")
    if not v.get("strip_traces") or v.get("report_rows") != s.get("holes"):
        errs.append(f"v5.3: lithology tab strip traces {v.get('strip_traces')}, report rows {v.get('report_rows')} "
                    f"for {s.get('holes')} logged holes")
    if not v.get("lith_traces_2d"):
        errs.append("v5.3: the 2D section of a logged hole has no lithology band")
    if v.get("data_requests"):
        errs.append(f"v5.3: lithology display requested data: {v['data_requests']}")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("--channel", default="chrome", help="installed browser: chrome, msedge")
    ap.add_argument("--container", help="docker container name: OOMKilled / restart check at the end")
    ap.add_argument("--report", help="JSON report path (outside the repository)")
    ap.add_argument("--max-peak-mb", type=float, default=480.0)
    ap.add_argument("--step-timeout", type=float, default=1500.0)
    ap.add_argument("--areas", type=int, default=2, help="areas to select (each must show its terrain afterwards)")
    ap.add_argument("--expect-area-load", action="store_true",
                    help="at least one area selection must load terrain by itself (server --cluster-m 1000)")
    ap.add_argument("--legacy-terrain", action="store_true", help="(v4.9 name) the v5.0 default")
    ap.add_argument("--raster-free", action="store_true", help="the v4.9 raster-free map workflow")
    ap.add_argument("--screenshots", help="directory OUTSIDE the repository for screenshots of the synthetic run")
    a = ap.parse_args()

    from playwright.sync_api import sync_playwright

    base = a.base.rstrip("/") + "/"
    smp = Sampler(base)
    smp.start()
    steps: list[dict[str, Any]] = []
    errors: list[str] = []
    events: list[dict[str, Any]] = []
    crs_done = {"v": False}
    seen = {"versions": set(), "phases": set(), "auto_batches": 0, "steps_ui": False, "continue_visible": False,
            "stage_first_running": [], "max_concurrent": 0, "ui_stage_items": 0}

    def confirm_crs_early() -> None:
        if not crs_done["v"] and visible(page, "#earlyEpsg"):
            # v5.0: the DEM footprint evidence pre-fills the field and offers "Use this EPSG" (never applied alone)
            prefilled = page.input_value("#earlyEpsg")
            offered = page.evaluate("() => Array.from(document.querySelectorAll('#earlyBox .early-use')).map(b => b.dataset.epsg)")
            page.fill("#earlyEpsg", str(wl.EPSG))
            page.click("#btnEarlyCrs")
            crs_done["v"] = True
            events.append({"event": "crs_confirmed_during_import", "at_s": round(time.time() - t_start, 1),
                           "prefilled": prefilled, "offered": offered})

    def watch_run() -> None:  # the compact CRS prompt + what the page shows while the one run goes on
        confirm_crs_early()
        p = page.evaluate("async () => { try { return await (await fetch('api/progress', {cache: 'no-store'})).json(); }"
                          " catch (e) { return {}; } }")
        if p.get("running"):
            seen["versions"].add(p.get("model_version"))
            seen["phases"].add(p.get("phase"))
            seen["auto_batches"] = max(seen["auto_batches"], int((p.get("auto") or {}).get("batches") or 0))
        seen["steps_ui"] = seen["steps_ui"] or visible(page, "#runSteps")
        rs = p.get("run_stages") or {}
        for x in rs.get("stages") or []:  # v5.2: the order in which the backend started each stage
            if x.get("state") == "RUNNING" and x["key"] not in seen["stage_first_running"]:
                seen["stage_first_running"].append(x["key"])
        seen["max_concurrent"] = max(seen["max_concurrent"], len(rs.get("concurrent") or []))
        seen["ui_stage_items"] = max(seen["ui_stage_items"], page.evaluate(
            "() => document.querySelectorAll('#runSteps li[data-stage]').length"))
        seen["continue_visible"] = seen["continue_visible"] or visible(page, "#btnContinue")

    def step(name: str, action, tick=None) -> None:
        smp.step = name
        t0 = time.time()
        action()
        wait_idle(page, a.step_timeout, tick)
        st = status(page)
        s = session(page)
        m = (s.get("model") or {}).get("summary") or {}
        rec = {"step": name, "seconds": round(time.time() - t0, 1), "status": st["kind"],
               "message": st["text"][:300], "start_used_mb": smp.first(name), "peak_used_mb": smp.peak(name),
               "peak_container_mb": smp.peak(name, "container_mb"), "run_status": m.get("run_status"),
               "terrain_status": m.get("terrain_status"), "readings_total": m.get("readings_total"),
               "boot_id": (s.get("server") or {}).get("boot_id")}
        steps.append(rec)
        print(json.dumps(rec), flush=True)
        if st["kind"] == "error":
            errors.append(f"{name}: {st['text'][:200]}")

    t_start = time.time()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=a.channel, headless=True)
        ctx = browser.new_context(**({"viewport": {"width": 1600, "height": 1000}} if a.screenshots else {}))
        external: list[str] = []

        def route(r):  # the Maps JavaScript API -> local stub; nothing else leaves the runner
            url = r.request.url
            if url.startswith("https://maps.googleapis.com/maps/api/js?"):
                return r.fulfill(status=200, content_type="text/javascript", body=STUB)
            if url.startswith(base.rstrip("/")):
                return r.continue_()
            external.append(url.split("?")[0])
            return r.abort()
        ctx.route("**/*", route)
        page = ctx.new_page()
        page.on("dialog", lambda d: d.accept())  # the EPSG confirmation dialog
        page.goto(base)
        page.wait_for_selector("#fUrl")
        boot0 = (session(page).get("server") or {}).get("boot_id")

        def generate():
            page.fill("#fUrl", wl.URL)
            page.click("#btnGenerate")
        step("generate_once", generate, watch_run)
        clicks_after_generate = 0  # v5.0: nothing else is clicked for a normal valid-data import

        s = session(page)
        m = s.get("model") or {}
        map_info: dict[str, Any] = {}
        one_click: dict[str, Any] = {}
        if not a.raster_free:
            tr = page.evaluate("async () => { const r = await fetch('api/terrain_report'); return r.ok ? r.json() : {}; }")
            ras = {x.get("name"): x for x in tr.get("rasters") or []}
            drawn = page.evaluate("() => { const v = document.getElementById('viewport'); return (v && v.data ? v.data : [])"
                                  ".filter(t => t.type === 'mesh3d' || t.type === 'surface').length; }")
            one_click = {"clicks_after_generate": clicks_after_generate,
                         "files_waiting": (m or {}).get("files_waiting"),
                         "auto_batches_seen": seen["auto_batches"],
                         "model_versions_while_running": sorted(v for v in seen["versions"] if v is not None),
                         "phases_seen": sorted(x for x in seen["phases"] if x),
                         "steps_ui_shown": seen["steps_ui"], "continue_button_needed": seen["continue_visible"],
                         "ortho_after_generate": (ras.get(wl.ORTHO_NAME) or {}).get("used_for"),
                         "ortho_status_at_generate": (tr.get("statuses") or {}).get("ortho"),
                         "ortho_note_at_generate": (ras.get(wl.ORTHO_NAME) or {}).get("note"),
                         "ecw": {k: (ras.get(wl.ECW_NAME) or {}).get(k) for k in ("status", "note", "bytes_read_mb",
                                                                                   "equivalent_of")},
                         "ecw_capability": (tr.get("ecw") or {}).get("status"),
                         "ecw_conversion": ((ras.get(wl.ECW_NAME) or {}).get("conversion") or {}).get("code"),
                         "primary_dem": {k: ((tr.get("dem_candidates") or [{}])[0]).get(k)
                                         for k in ("name", "decision", "first_failed", "reason")},
                         "budgets": {k: (v or {}).get("used_mb") for k, v in (tr.get("budgets") or {}).items()},
                         "selection": [x.get("name") for x in tr.get("selection") or []],
                         "terrain_traces_drawn": drawn, "groups": [(g.get("id"), g.get("loaded")) for g in tr.get("groups") or []]}
            one_click["v52"] = v52_checks(page, a.screenshots)
            one_click["v53"] = v53_checks(page, a.screenshots)
            one_click["v54"] = v54_checks(page, a.screenshots)
            loaded0 = sum(1 for g in tr.get("groups") or [] if g.get("loaded"))
            area_holes = page.evaluate(AREA_HOLES_JS)  # area name -> hole IDs, from the model payload
            areas = page.evaluate("() => Array.from(document.querySelectorAll('#cArea option')).map(o => o.value)")
            per_area = []
            for idx, v in enumerate([x for x in areas if x != ""][: a.areas]):  # selection loads its terrain itself
                holes_v = set(area_holes.get(v) or [])
                before = {g.get("id"): bool(g.get("loaded")) for g in groups_of(page, holes_v)}

                def choose(v=v):
                    page.select_option("#cArea", v)
                step(f"area_{idx}", choose)
                if a.screenshots and idx == 0:  # the selected area's drillholes with their assay bars, closer
                    page.screenshot(path=__import__("os").path.join(a.screenshots, "v52_3d_bars_area.png"))
                after = {g.get("id"): bool(g.get("loaded")) for g in groups_of(page, holes_v)}
                per_area.append({"area": idx, "groups": len(after), "loaded_before": sum(before.values()),
                                 "loaded_after": sum(after.values()),
                                 "loaded_by_selection": sum(1 for k, x in after.items() if x and not before.get(k))})
            tr2 = page.evaluate("async () => { const r = await fetch('api/terrain_report'); return r.ok ? r.json() : {}; }")
            ras2 = {x.get("name"): x for x in tr2.get("rasters") or []}
            one_click["ortho"] = (ras2.get(wl.ORTHO_NAME) or {}).get("used_for")  # read with the area's terrain
            one_click["areas_loaded_before"] = loaded0
            one_click["areas_loaded_after"] = sum(1 for g in tr2.get("groups") or [] if g.get("loaded"))
            one_click["area_selection"] = per_area
            print(json.dumps({"one_click": one_click}), flush=True)
        if a.raster_free:
            if not crs_done["v"] and visible(page, "#gmSEpsg"):  # confirmed after the import instead (map group)
                def crs_after_map():
                    page.fill("#gmSEpsg", str(wl.EPSG))
                    page.click("#gmSCrsBtn")
                step("crs_confirm", crs_after_map)
                crs_done["v"] = True

            def show_map():
                page.click("#cViewMode button[data-vm=split]")
                page.wait_for_selector("#gmConsentChk", timeout=60_000)
                page.check("#gmConsentChk")
                page.click("#gmConsentBtn")
            step("map_consent", show_map)
            smp.step = "map_draw"
            placed = page.evaluate("async () => (await (await fetch('api/map')).json()).holes.length")
            t_map = time.time()
            while time.time() - t_map < 120 and page.evaluate("() => document.querySelectorAll('#gmCanvas .gm-dot').length") != placed:
                time.sleep(0.5)
            dots = page.evaluate("() => document.querySelectorAll('#gmCanvas .gm-dot').length")
            v0 = session(page)["model"]["model_version"]
            page.click("#cMapType button[data-mt=hybrid]")
            opts = page.evaluate("() => Array.from(document.querySelectorAll('#cElement option')).map(o => o.value)")
            for el in opts[1:4]:  # recolour the map by other elements (browser only)
                page.select_option("#cElement", el)
                time.sleep(0.5)
            page.click("#cMapType button[data-mt=satellite]")
            time.sleep(1.0)
            mp = page.evaluate("async () => { const r = await (await fetch('api/map')).json(); return {status: r.status, epsg: r.crs.epsg, holes: r.holes.length, traces: Object.keys(r.traces).length}; }")
            map_info = {"placed": placed, "dots": dots, **mp, "model_version_unchanged": session(page)["model"]["model_version"] == v0,
                        "notice": page.evaluate("() => { const n = document.getElementById('gmNotice'); return n.hidden ? '' : n.textContent.slice(0, 160); }"),
                        "external_requests": sorted(set(external))}
            print(json.dumps({"map": map_info}), flush=True)


        smp.step = "model_fetch"
        size = page.evaluate("async () => { const r = await fetch('api/model'); return r.ok ? (await r.arrayBuffer()).byteLength : -r.status; }")
        tsize = page.evaluate("async () => { const r = await fetch('api/terrain'); return r.ok ? (await r.arrayBuffer()).byteLength : -r.status; }")
        final = session(page)
        browser.close()

    time.sleep(3)
    smp.stop()
    boot1 = (final.get("server") or {}).get("boot_id")
    summ = ((final.get("model") or {}).get("summary") or {})
    exp = wl.expected_counts()
    docker: dict[str, Any] = {}
    if a.container:
        out = subprocess.run(["docker", "inspect", a.container, "--format",
                              "{{.State.Running}} {{.State.OOMKilled}} {{.RestartCount}} {{.HostConfig.Memory}}"],
                             capture_output=True, text=True).stdout.split()
        if len(out) == 4:
            docker = {"running": out[0] == "true", "oom_killed": out[1] == "true", "restarts": int(out[2]),
                      "memory_limit_mb": int(out[3]) / 1048576}
        peak = subprocess.run(["docker", "exec", a.container, "cat", "/sys/fs/cgroup/memory.peak"],
                              capture_output=True, text=True).stdout.strip()
        ev_text = subprocess.run(["docker", "exec", a.container, "cat", "/sys/fs/cgroup/memory.events"],
                                capture_output=True, text=True).stdout
        docker["cgroup_memory_peak_mb"] = round(int(peak) / 1048576, 1) if peak.isdigit() else None
        docker["cgroup_events"] = dict(line.split() for line in ev_text.splitlines() if len(line.split()) == 2)

    peak_used = smp.peak()
    peak_cg = docker.get("cgroup_memory_peak_mb") or smp.peak(key="container_peak_mb")
    report = {
        "workload": {"holes": exp["holes"], "readings": exp["readings"], "elements": exp["elements"]},
        "steps": steps, "events": events, "seconds_total": round(time.time() - t_start, 1),
        "model_bytes": size, "terrain_bytes": tsize,
        "final": {k: summ.get(k) for k in ("run_status", "run_label", "terrain_status", "holes_discovered", "holes_absolute_3d",
                                          "readings_total", "readings_valid", "collars_dem_derived",
                                          "terrain_dem_used", "statuses")},
        "boot_unchanged": boot0 is not None and boot0 == boot1,
        "mode": "raster_free_google_maps" if a.raster_free else "one_click_project_dem_orthophoto",
        "crs": (final.get("model") or {}).get("crs"), "map": map_info, "one_click": one_click,
        "stages_seen": {"first_running_order": seen["stage_first_running"], "max_concurrent": seen["max_concurrent"],
                        "ui_stage_items": seen["ui_stage_items"]},
        # baseline: the idle server with the benchmark's own fixture files in memory (not in production)
        "baseline_used_mb": smp.peak("start"),
        "peak_used_mb": peak_used,  # sampled working set (what an out-of-memory kill is decided on)
        "peak_container_cgroup_mb": peak_cg,  # memory.peak: also counts reclaimable file cache
        "budget": {k: (smp.samples[-1] if smp.samples else {}).get(k) for k in ("target_mb", "soft_mb", "hard_mb",
                                                                                 "container_limit_mb")},
        "healthz_unreachable": smp.failures, "docker": docker,
        "per_step_peak_used_mb": {s["step"]: s["peak_used_mb"] for s in steps},
    }
    if a.report:
        with open(a.report, "w", encoding="utf-8") as fh:
            json.dump({**report, "samples": smp.samples}, fh, indent=1)
    print(json.dumps(report, indent=1))

    if not report["boot_unchanged"]:
        errors.append("the server process restarted during the workflow (boot ID changed)")
    if docker.get("oom_killed") or docker.get("restarts") or (docker and not docker.get("running")):
        errors.append(f"container: {docker}")
    if summ.get("readings_total") != exp["readings"]:
        errors.append(f"readings {summ.get('readings_total')} != {exp['readings']} (a valid measurement was lost)")
    crs = (final.get("model") or {}).get("crs") or {}
    if crs.get("epsg") != wl.EPSG or crs.get("status") != "CONFIRMED_BY_USER":
        errors.append(f"the confirmed EPSG:{wl.EPSG} is not the model's CRS: {crs}")
    if not a.raster_free:  # v5.0 one click
        oc = one_click
        if summ.get("terrain_status") != "READY":
            errors.append(f"terrain {summ.get('terrain_status')}")
        if oc.get("files_waiting") != 0:
            errors.append(f"files still waiting after one Generate: {oc.get('files_waiting')}")
        if not oc.get("ortho") or "terrain texture" not in oc["ortho"]:
            errors.append(f"orthophoto not applied: {oc.get('ortho')}")
        ecw = oc.get("ecw") or {}
        if ecw.get("status") not in ("ECW_DECODER_UNAVAILABLE", "SUPERSEDED_BY_COG"):  # never decoded in this image
            errors.append(f"ECW not reported as undecodable / superseded by its COG: {ecw}")
        if ecw.get("status") == "ECW_DECODER_UNAVAILABLE" and oc.get("ecw_conversion") != "ORTHOPHOTO_CONVERSION_REQUIRED":
            errors.append(f"ECW: conversion {oc.get('ecw_conversion')}")
        if ecw.get("bytes_read_mb"):
            errors.append(f"ECW bytes were read: {ecw.get('bytes_read_mb')} MB")
        if not oc.get("ortho_after_generate") or "terrain texture" not in oc["ortho_after_generate"]:
            errors.append(f"v5.2: the orthophoto is not the terrain texture at Generate: {oc.get('ortho_after_generate')} "
                          f"- status {oc.get('ortho_status_at_generate')}, note {oc.get('ortho_note_at_generate')}")
        if summ.get("run_status") != "COMPLETE_SUCCESS":
            errors.append(f"v5.2: run status {summ.get('run_status')} / {summ.get('run_label')} (DEM + orthophoto are available)")
        errors.extend(v52_errors(oc.get("v52") or {}, seen))
        errors.extend(v53_errors(oc.get("v53") or {}))
        errors.extend(v54_errors(oc.get("v54") or {}))
        pd = oc.get("primary_dem") or {}
        if pd.get("name") != wl.DEM_NAME or pd.get("decision") != "SELECTED":
            errors.append(f"the project DEM is not the selected primary DEM: {pd}")
        unified = ((summ.get("statuses") or {}).get("unified") or {}).get("status")
        if unified != "MODEL_READY_WITH_TERRAIN":
            errors.append(f"unified status {unified}")
        if not summ.get("collars_dem_derived"):
            errors.append("no DEM-derived collar elevation")
        if not oc.get("terrain_traces_drawn"):
            errors.append("the terrain is not drawn in the 3D view")
        ev = next((x for x in events if x.get("event") == "crs_confirmed_during_import"), {})
        if ev and (ev.get("prefilled") != str(wl.EPSG) or str(wl.EPSG) not in (ev.get("offered") or [])):
            errors.append(f"the DEM footprint evidence did not offer EPSG:{wl.EPSG} early: {ev}")
        if not oc.get("steps_ui_shown"):
            errors.append("the progress steps were not shown")
        sel = oc.get("area_selection") or []
        if a.areas and len(sel) < min(a.areas, 2):
            errors.append(f"fewer areas than requested to select: {len(sel)}")
        for x in sel:  # the selected area's terrain group(s) are loaded afterwards - automatically
            if x["groups"] and x["loaded_after"] < x["groups"]:
                errors.append(f"area {x['area']}: terrain not loaded after selection ({x})")
        if a.expect_area_load and not any(x["loaded_by_selection"] for x in sel):
            errors.append(f"no area selection loaded terrain by itself: {sel}")
    if a.raster_free:
        if summ.get("terrain_status") != "DISABLED" or summ.get("terrain_dem_used"):
            errors.append(f"raster-free run read terrain: {summ.get('terrain_status')} {summ.get('terrain_dem_used')}")
        if map_info.get("status") != "OK" or not map_info.get("placed") or map_info.get("dots") != map_info.get("placed"):
            errors.append(f"map: {map_info}")
        if not map_info.get("model_version_unchanged"):
            errors.append("a map type / element change rebuilt the model")
        if map_info.get("external_requests"):
            errors.append(f"requests leaving the runner: {map_info['external_requests']}")
    if not (isinstance(size, int) and size > 0):
        errors.append(f"model fetch {size}")
    if int((docker.get("cgroup_events") or {}).get("oom_kill", 0)):
        errors.append(f"out-of-memory kill in the container: {docker['cgroup_events']}")
    if peak_used is not None and peak_used >= a.max_peak_mb:
        errors.append(f"memory peak {peak_used} MB >= {a.max_peak_mb} MB")
    for e in errors:
        print("FAIL:", e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
