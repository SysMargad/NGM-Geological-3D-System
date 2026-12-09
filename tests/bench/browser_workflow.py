"""The full dashboard workflow in a real browser against the benchmark server, with the container's
memory sampled throughout (v4.8). SYNTHETIC workload only (tests.bench.serve_workload).

    python -m tests.bench.browser_workflow http://127.0.0.1:8080 --container ngm --report /tmp/report.json

Steps, as a user does them: open the page -> paste the folder link -> Generate -> confirm the collar
EPSG while the import runs (the collar table states none) -> Continue processing until every file is
read -> then
  v4.9 default (raster-free): the satellite map in split view - consent, collars placed from the confirmed
      EPSG (the Maps JavaScript API is replaced by tests/bench/google_maps_stub.js: nothing reaches Google)
      -> map type / element changes; the model must carry the confirmed CRS (the v4.8 production defect
      was a confirmed CRS with a model showing CRS UNKNOWN), terrain DISABLED, no DEM read;
  --legacy-terrain (v4.8): terrain (retry if needed) -> load the terrain of two more areas;
-> read the model.

Memory comes from the server's /healthz (container cgroup: working set, memory.peak) every second and,
with --container, from `docker inspect` at the end (OOMKilled, restarts). The run fails when the
process restarted (boot ID changed), the container was OOM-killed, a step failed, or the peak reached
--max-peak-mb. Screenshots are never taken.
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("--channel", default="chrome", help="installed browser: chrome, msedge")
    ap.add_argument("--container", help="docker container name: OOMKilled / restart check at the end")
    ap.add_argument("--report", help="JSON report path (outside the repository)")
    ap.add_argument("--max-peak-mb", type=float, default=480.0)
    ap.add_argument("--step-timeout", type=float, default=1500.0)
    ap.add_argument("--areas", type=int, default=2, help="additional area terrain requests")
    ap.add_argument("--legacy-terrain", action="store_true", help="the v4.8 raster terrain workflow")
    a = ap.parse_args()

    from playwright.sync_api import sync_playwright

    base = a.base.rstrip("/") + "/"
    smp = Sampler(base)
    smp.start()
    steps: list[dict[str, Any]] = []
    errors: list[str] = []
    events: list[dict[str, Any]] = []
    crs_done = {"v": False}

    def confirm_crs_early() -> None:
        if not crs_done["v"] and visible(page, "#earlyEpsg"):
            page.fill("#earlyEpsg", str(wl.EPSG))
            page.click("#btnEarlyCrs")
            crs_done["v"] = True
            events.append({"event": "crs_confirmed_during_import", "at_s": round(time.time() - t_start, 1)})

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
        ctx = browser.new_context()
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
        step("import", generate, confirm_crs_early)

        for i in range(12):  # Continue processing until every selected file is read
            if not visible(page, "#btnContinue"):
                break
            step(f"continue_{i + 1}", lambda: page.click("#btnContinue"))

        s = session(page)
        m = s.get("model") or {}
        map_info: dict[str, Any] = {}
        if not a.legacy_terrain:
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
        else:
            if not crs_done["v"] and visible(page, "#crsEpsg"):  # confirmed after the import instead
                def crs_after():
                    page.fill("#crsEpsg", str(wl.EPSG))
                    page.click("#btnCrsConfirm")
                step("crs_confirm", crs_after)
                crs_done["v"] = True
            elif (m.get("summary") or {}).get("terrain_status") != "READY" and visible(page, "#btnTerrain"):
                step("terrain_retry", lambda: page.click("#btnTerrain"))

            areas = page.evaluate("() => Array.from(document.querySelectorAll('#cArea option')).map(o => o.value)")
            for v in [x for x in areas if x != ""][: a.areas]:
                page.select_option("#cArea", v)
                time.sleep(0.5)
                if visible(page, "#btnTerrain"):
                    step(f"terrain_area_{v}", lambda: page.click("#btnTerrain"))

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
        "final": {k: summ.get(k) for k in ("run_status", "terrain_status", "holes_discovered", "holes_absolute_3d",
                                          "readings_total", "readings_valid", "collars_dem_derived",
                                          "terrain_dem_used")},
        "boot_unchanged": boot0 is not None and boot0 == boot1,
        "mode": "legacy_raster_terrain" if a.legacy_terrain else "raster_free_google_maps",
        "crs": (final.get("model") or {}).get("crs"), "map": map_info,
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
    if a.legacy_terrain and summ.get("terrain_status") != "READY":
        errors.append(f"terrain {summ.get('terrain_status')}")
    if not a.legacy_terrain:
        crs = (final.get("model") or {}).get("crs") or {}
        if summ.get("terrain_status") != "DISABLED" or summ.get("terrain_dem_used"):
            errors.append(f"raster-free run read terrain: {summ.get('terrain_status')} {summ.get('terrain_dem_used')}")
        if crs.get("epsg") != wl.EPSG or crs.get("status") != "CONFIRMED_BY_USER":
            errors.append(f"the confirmed EPSG:{wl.EPSG} is not the model's CRS: {crs}")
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
