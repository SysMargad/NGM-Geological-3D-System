"""The OPTIONAL Google Maps view (v4.9; off by default since v5.0) in a real browser (Chrome / Edge via
Playwright), SYNTHETIC data only.

    python -m tests.bench.maps_browser --channel msedge            # local (Windows: Edge)
    python -m tests.bench.maps_browser --channel chrome            # CI

The script starts two dashboard servers in this process (demo mode: synthetic fixture folders, no sign-in,
no Google Drive), both with a PLACEHOLDER key: one without NGM_GOOGLE_MAPS_ENABLED (the v5.0 default - the map
is off even with a key) and one with NGM_GOOGLE_MAPS_ENABLED=1. The Maps JavaScript API is
replaced by tests/bench/google_maps_stub.js through request interception, so nothing is sent to Google, no key
is needed and nothing is billed. Every other request leaving 127.0.0.1 is blocked and reported.

What is checked (each case prints one JSON line; the exit status is 1 when one fails):
  map_off_by_default    key but not enabled -> no map controls, model and 3D viewer unaffected, no request
                        to Google (v5.0: Google Maps is never required)
  consent               nothing is loaded from Google before the user agrees; then collars + traces drawn
  privacy               no drillhole name or geological value is handed to the Maps API objects; the API
                        URL carries only key / version / loading / callback / referrer policy / language
  sync_selection        map click -> drillhole focused in the geological view; list / 3D focus -> map
  missing_elevation     a collar without RL is an open marker, counted UNKNOWN, never given a value
  elevation_estimate    on request only, the unknown collar's position is sent; the estimate is shown,
                        labelled, and never posted to the server
  elevation_errors      quota / denied errors are reported, the model stays
  map_type_no_rebuild   satellite <-> hybrid and element changes never rebuild or refetch the model
  google_3d             3D surface markers clamped to the ground, no names; underground not drawn there
  g3d_missing / g3d_reject / g3d_silent   3D unavailable -> automatic 2D satellite fallback / notice
  auth_failure          refused key (gm_authFailure) -> notice; model, filters and charts keep working
  load_error            the API script cannot load -> notice + retry, which then works
  session_continuity    reload -> model restored, consent remembered for this session, map drawn again
No screenshot is taken and nothing is written to disk.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

STUB = Path(__file__).with_name("google_maps_stub.js").read_text(encoding="utf-8")
KEY = "placeholder-browser-key-not-a-real-key"
EXPECTED_QUERY = ["auth_referrer_policy", "callback", "key", "language", "loading", "v"]


def start_servers() -> tuple[str, str, list]:
    os.environ["NGM_RASTER_TERRAIN"] = "0"  # the v4.9 raster-free map workflow
    os.environ.pop("NGM_LEGACY_RASTER_TERRAIN", None)
    os.environ.pop("NGM_DEM_REPOSITORY_URLS", None)
    from ngm3d.dashboard.server import make_server

    out = []
    for env in ({"NGM_AUTH_MODE": "demo", "NGM_GOOGLE_MAPS_API_KEY": KEY},
                {"NGM_AUTH_MODE": "demo", "NGM_GOOGLE_MAPS_API_KEY": KEY, "NGM_GOOGLE_MAPS_ENABLED": "1"}):
        srv = make_server("127.0.0.1", 0, env)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        out.append(srv)
    return (f"http://127.0.0.1:{out[0].server_address[1]}/", f"http://127.0.0.1:{out[1].server_address[1]}/", out)


class Case:
    def __init__(self, name: str):
        self.name, self.checks, self.failed = name, [], []

    def check(self, ok: bool, what: str) -> None:
        self.checks.append(what)
        if not ok:
            self.failed.append(what)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="chrome", help="installed browser: chrome, msedge")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--skip-slow", action="store_true", help="skip the 30 s 'Google 3D never responds' case")
    a = ap.parse_args()

    from playwright.sync_api import sync_playwright

    from tests.fixtures import synthetic as syn

    base_nokey, base_key, servers = start_servers()
    results: list[Case] = []
    external: list[str] = []

    def context(browser, stub_cfg: dict | None = None, maps: str = "stub"):
        ctx = browser.new_context()
        # seeded on the first load only: a reload keeps the user's choices (v5.0: the map view is one of them)
        ctx.add_init_script("if (!localStorage.getItem('ngm3d.prefs')) localStorage.setItem('ngm3d.prefs', JSON.stringify({lang: 'en'}));"
                            f"window.__stubCfg = {json.dumps(stub_cfg or {})};")

        def route(r):
            url = r.request.url
            if url.startswith("http://127.0.0.1"):
                return r.continue_()
            if url.startswith("https://maps.googleapis.com/maps/api/js?") and maps == "stub":
                return r.fulfill(status=200, content_type="text/javascript", body=STUB)
            external.append(url.split("?")[0])
            return r.abort()
        ctx.route("**/*", route)
        return ctx

    def open_page(ctx, base: str):
        page = ctx.new_page()
        page.errors = []  # type: ignore[attr-defined]
        page.posts = []  # type: ignore[attr-defined]
        page.gets = []  # type: ignore[attr-defined]
        page.on("pageerror", lambda e: page.errors.append(str(e)[:200]))
        page.on("request", lambda r: (page.posts.append((r.url, r.post_data or "")) if r.method == "POST"
                                      else page.gets.append(r.url)))
        page.goto(base)
        page.wait_for_selector("#fUrl")
        return page

    def generate(page, url: str = syn.ALPHA_URL) -> None:
        page.fill("#fUrl", url)
        page.click("#btnGenerate")
        page.wait_for_function("() => document.getElementById('emptyState').hidden && "
                               "!document.getElementById('btnGenerate').disabled", timeout=180_000)
        time.sleep(1.0)

    def model_ok(page) -> bool:
        return page.evaluate("() => { const v = document.getElementById('viewport');"
                             " return !!(v && v.data && v.data.length > 0) && document.getElementById('emptyState').hidden; }")

    def notice(page) -> str:
        return page.evaluate("() => { const n = document.getElementById('gmNotice'); return n.hidden ? '' : n.textContent; }")

    def dots(page) -> list[dict]:
        return page.evaluate("() => Array.from(document.querySelectorAll('#gmCanvas .gm-dot')).map(d => "
                             "({id: d.dataset.hole, open: d.classList.contains('open'), sel: d.classList.contains('sel')}))")

    def gm(page) -> dict:
        return page.evaluate("() => window.__gm || null") or {}

    def open_map(page) -> None:  # v5.0: the geological 3D view is the default; the map is chosen by the user
        if page.is_hidden("#gmPane"):
            page.click("#cViewMode button[data-vm=split]")

    def consent(page) -> None:
        open_map(page)
        page.wait_for_selector("#gmConsentChk", timeout=30_000)
        page.check("#gmConsentChk")
        page.click("#gmConsentBtn")

    def wait_dots(page, n: int, timeout: float = 30.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if len(dots(page)) == n:
                return True
            time.sleep(0.25)
        return False

    def wait_for(fn: Callable[[], Any], timeout: float = 30.0) -> Any:
        end = time.time() + timeout
        while time.time() < end:
            v = fn()
            if v:
                return v
            time.sleep(0.25)
        return fn()

    def holes_with_xy() -> int:
        return len(syn.ALPHA_HOLES)

    def run(name: str, fn: Callable[[Case], None]) -> None:
        c = Case(name)
        t0 = time.time()
        try:
            fn(c)
        except Exception as exc:  # noqa: BLE001 - reported as a failed case
            c.failed.append(f"exception {type(exc).__name__}: {str(exc)[:1500]}")
        results.append(c)
        print(json.dumps({"case": name, "ok": not c.failed, "checks": len(c.checks), "failed": c.failed,
                          "seconds": round(time.time() - t0, 1)}), flush=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=a.channel, headless=not a.headed)

        def map_off_by_default(c: Case) -> None:
            ctx = context(browser)
            page = open_page(ctx, base_nokey)
            generate(page)
            time.sleep(0.5)
            cfg = page.evaluate("async () => (await fetch('api/maps-config', {cache: 'no-store'})).json()")
            c.check(not cfg.get("configured") and not cfg.get("key"), f"maps-config: off, no key served {sorted(cfg)}")
            c.check(model_ok(page), "model drawn without the map")
            c.check(page.is_hidden("#cViewMode"), "no map / split view switch")
            c.check(page.is_hidden("#gmGrp"), "no map controls")
            c.check(not any("googleapis" in u for u in page.gets), "no request to Google")
            c.check(gm(page) == {}, "Maps API never loaded")
            c.check(not page.errors, f"no page error {page.errors}")
            ctx.close()
        run("map_off_by_default", map_off_by_default)

        # one session for the main flow (consent -> map -> selection -> elevation -> 3D -> reload)
        ctx = context(browser)
        page = open_page(ctx, base_key)
        generate(page)

        def consent_case(c: Case) -> None:
            c.check(model_ok(page), "model drawn")
            c.check(page.is_hidden("#gmPane") and page.is_visible("#cViewMode"),
                    "geological 3D view by default; the enabled map is offered, not opened")
            c.check(not any("googleapis" in u for u in page.gets) and gm(page) == {}, "nothing loaded before the map is chosen")
            open_map(page)
            c.check(wait_for(lambda: page.is_visible("#gmConsentChk")), "consent asked")
            c.check(not any("googleapis" in u for u in page.gets) and gm(page) == {}, "nothing loaded from Google before consent")
            c.check(page.is_disabled("#gmConsentBtn"), "agree button disabled until the box is ticked")
            consent(page)
            c.check(wait_dots(page, holes_with_xy()), f"all collars placed ({len(dots(page))})")
            g = gm(page)
            c.check(g.get("maps") == 1 and g.get("Polyline", 0) >= 1 and g.get("Rectangle", 0) >= 1, f"map, traces, area bounds {g.get('Polyline')} {g.get('Rectangle')}")
            c.check(page.is_visible("#gmLegend"), "legend shown")
            c.check(not page.errors, f"no page error {page.errors}")
        run("consent", consent_case)

        def privacy(c: Case) -> None:
            g = gm(page)
            handed = "\n".join(g.get("handed") or [])
            c.check(g.get("query") == EXPECTED_QUERY, f"Maps API URL parameters {g.get('query')}")
            c.check("FXDH" not in handed, "no drillhole name handed to the Maps API")
            c.check("ppm" not in handed and "Cu" not in handed.replace("Custom", ""), "no element / value handed to the Maps API")
            c.check(not g.get("unserialisable"), "every handed option was inspected")
            consent_posts = [d for u, d in page.posts if "map-consent" in u]
            c.check(consent_posts == ['{"given":true}'], f"consent post {consent_posts}")
        run("privacy", privacy)

        def sync_selection(c: Case) -> None:
            page.click('#gmCanvas .gm-dot[data-hole="FXDH2601"]')
            c.check(wait_for(lambda: page.is_visible("#gmCard") and "FXDH2601" in page.text_content("#gmCard h4")),
                    "map click shows the drillhole card")
            w = page.evaluate("() => { const s = Array.from(document.querySelectorAll('#cHoles span')).find(x => x.textContent === 'FXDH2601'); return s && s.style.fontWeight; }")
            c.check(w == "700", "map click focuses the drillhole in the geological view")
            page.evaluate("() => Array.from(document.querySelectorAll('#cHoles span')).find(x => x.textContent === 'FXDH2603').click()")
            c.check(wait_for(lambda: any(d["id"] == "FXDH2603" and d["sel"] for d in dots(page))),
                    "a drillhole focused in the geological view is highlighted on the map")
            col = page.evaluate("""() => { const tr = (document.getElementById('viewport').data || [])
                .find(t => Array.isArray(t.text) && t.text.includes('FXDH2603'));
              if (!tr) return null; const c = tr.marker.color;
              return {focused: c[tr.text.indexOf('FXDH2603')], other: c[tr.text.indexOf('FXDH2605')]}; }""")
            c.check(bool(col) and col["focused"] != col["other"], f"the geological 3D viewer highlights the focused collar {col}")
        run("sync_selection", sync_selection)

        def missing_elevation(c: Case) -> None:
            d = {x["id"]: x for x in dots(page)}
            c.check(d["FXDH2604"]["open"] and not d["FXDH2601"]["open"], "collar without RL drawn open")
            txt = page.text_content("#gmElev") or ""
            c.check("MEASURED5" in txt.replace(" ", "").replace("\n", "") and "UNKNOWN1" in txt.replace(" ", "").replace("\n", ""),
                    f"elevation counts {txt[:120]!r}")
            page.click('#gmCanvas .gm-dot[data-hole="FXDH2604"]')
            c.check(wait_for(lambda: "unknown" in (page.text_content("#gmCard") or "")), "card says unknown")
        run("missing_elevation", missing_elevation)

        def elevation_estimate(c: Case) -> None:
            before = len(page.posts)
            page.click("#gmElevBtn")
            c.check(wait_for(lambda: gm(page).get("elevationRequests") == 1), "one elevation request")
            req = [h for h in gm(page)["handed"] if h.startswith("Elevation ")]
            locs = json.loads(req[-1][len("Elevation "):])["locations"]
            c.check(len(locs) == 1 and set(locs[0]) == {"lat", "lng"}, f"only the unknown collar's position is sent {locs}")
            txt = wait_for(lambda: "≈" in (page.text_content("#gmElev") or "") and page.text_content("#gmElev"))
            c.check(bool(txt) and "FXDH2604" in txt, "estimate listed")
            card = page.text_content("#gmCard") or ""
            c.check("GOOGLE_ELEVATION_ESTIMATED" in card and "not a survey" in card, "estimate labelled in the card")
            new_posts = page.posts[before:]
            c.check(all(u.endswith("/api/activity") and "elev" not in (d or "").lower() for u, d in new_posts),
                    f"estimate never posted to the server {[u.rsplit('/', 1)[-1] for u, _ in new_posts]}")
        run("elevation_estimate", elevation_estimate)

        def elevation_errors(c: Case) -> None:
            for code in ("OVER_QUERY_LIMIT", "REQUEST_DENIED"):
                page.evaluate(f"() => {{ window.__stubCfg.elevation = '{code}'; }}")
                page.click("#gmElevBtn")
                c.check(wait_for(lambda: code in (page.text_content("#gmElev") or "")), f"{code} reported")
            c.check(model_ok(page) and len(dots(page)) == holes_with_xy(), "model and map unaffected")
            page.evaluate("() => { window.__stubCfg.elevation = 'ok'; }")
        run("elevation_errors", elevation_errors)

        def map_type_no_rebuild(c: Case) -> None:
            v0 = page.evaluate("async () => (await (await fetch('api/session')).json()).model.model_version")
            maps0 = sum(1 for u in page.gets if u.endswith("/api/map"))
            models0 = sum(1 for u in page.gets if u.endswith("/api/model"))
            page.click("#cMapType button[data-mt=hybrid]")
            c.check(wait_for(lambda: any(h == 'Map.setMapTypeId "hybrid"' for h in gm(page)["handed"])), "hybrid selected")
            opts = page.evaluate("() => Array.from(document.querySelectorAll('#cElement option')).map(o => o.value)")
            if len(opts) > 1:
                page.select_option("#cElement", opts[1])
            page.click("#cMapType button[data-mt=satellite]")
            time.sleep(1.0)
            v1 = page.evaluate("async () => (await (await fetch('api/session')).json()).model.model_version")
            c.check(v0 == v1, "model not rebuilt")
            c.check(sum(1 for u in page.gets if u.endswith("/api/map")) == maps0, "map payload not refetched")
            c.check(sum(1 for u in page.gets if u.endswith("/api/model")) == models0, "model not refetched")
            c.check(len(dots(page)) == holes_with_xy() and gm(page)["maps"] == 1, "same map, markers restyled")
            c.check(not page.errors, f"no page error {page.errors}")
        run("map_type_no_rebuild", map_type_no_rebuild)

        def google_3d(c: Case) -> None:
            page.click("#cViewMode button[data-vm=g3d]")
            c.check(wait_for(lambda: page.evaluate("() => !!document.querySelector('stub-gmp-map-3d')")), "3D element created")
            g = wait_for(lambda: gm(page).get("markers3d", 0) >= holes_with_xy() and gm(page))
            c.check(bool(g), "3D collar markers")
            m3 = [h for h in gm(page)["handed"] if h.startswith(("Marker3D", "Polyline3DElement "))]
            c.check(all('"altitudeMode":"CLAMP_TO_GROUND"' in h for h in m3), "surface (clamped) only")
            c.check(all("FXDH" not in h for h in gm(page)["handed"]), "no drillhole name handed to Google 3D")
            c.check(wait_for(lambda: "not an underground" in notice(page)), "surface-only statement shown")
            c.check(page.is_hidden("#gmCanvas"), "2D map hidden behind the 3D view")
            page.click("#cViewMode button[data-vm=split]")
            c.check(wait_for(lambda: page.is_visible("#gmCanvas") and len(dots(page)) == holes_with_xy()), "back to 2D")
        run("google_3d", google_3d)

        def session_continuity(c: Case) -> None:
            page.reload()
            page.wait_for_function("() => document.getElementById('emptyState').hidden", timeout=60_000)
            c.check(model_ok(page), "model restored after reload")
            c.check(wait_dots(page, holes_with_xy()), "map drawn again")
            c.check(not page.is_visible("#gmConsentChk"), "consent remembered for this session")
        run("session_continuity", session_continuity)
        ctx.close()

        def g3d_fallback(mode: str, expect: str, wait: float = 30.0) -> Callable[[Case], None]:
            def case(c: Case) -> None:
                cx = context(browser, {"maps3d": mode})
                pg = open_page(cx, base_key)
                generate(pg)
                consent(pg)
                wait_dots(pg, holes_with_xy())
                pg.click("#cViewMode button[data-vm=g3d]")
                c.check(wait_for(lambda: expect in notice(pg), wait), f"notice: {notice(pg)[:160]!r}")
                if mode != "silent":
                    c.check(pg.is_visible("#gmCanvas") and len(dots(pg)) == holes_with_xy(), "2D satellite fallback shown")
                c.check(model_ok(pg), "model unaffected")
                c.check(not pg.errors, f"no page error {pg.errors}")
                cx.close()
            return case
        run("g3d_missing", g3d_fallback("missing", "The 2D satellite map is shown instead"))
        run("g3d_reject", g3d_fallback("reject", "The 2D satellite map is shown instead"))
        if not a.skip_slow:
            run("g3d_silent", g3d_fallback("silent", "did not load within 30 s", 45.0))

        def auth_failure(c: Case) -> None:
            cx = context(browser, {"auth": "fail"})
            pg = open_page(cx, base_key)
            generate(pg)
            consent(pg)
            c.check(wait_for(lambda: "Google Maps refused the key" in notice(pg)), "refused-key notice")
            c.check(model_ok(pg), "model kept")
            opts = pg.evaluate("() => Array.from(document.querySelectorAll('#cElement option')).map(o => o.value)")
            if len(opts) > 1:
                pg.select_option("#cElement", opts[-1])
            pg.click("#cViewMode button[data-vm=model]")
            time.sleep(0.5)
            c.check(model_ok(pg), "filters / element change still work")
            c.check(not pg.errors, f"no page error {pg.errors}")
            cx.close()
        run("auth_failure", auth_failure)

        def load_error(c: Case) -> None:
            cx = context(browser, maps="abort")
            pg = open_page(cx, base_key)
            generate(pg)
            consent(pg)
            c.check(wait_for(lambda: "Google Maps did not load" in notice(pg)), "load-error notice")
            c.check(model_ok(pg), "model kept")
            cx.unroute("**/*")
            cx.route("**/*", lambda r: r.fulfill(status=200, content_type="text/javascript", body=STUB)
                     if r.request.url.startswith("https://maps.googleapis.com/maps/api/js?")
                     else (r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort()))
            pg.click("#gmRetry")
            c.check(wait_dots(pg, holes_with_xy()), "retry draws the map")
            c.check(not pg.errors, f"no page error {pg.errors}")
            cx.close()
        run("load_error", load_error)
        browser.close()

    for s in servers:
        s.shutdown()
        s.server_close()
    blocked = sorted(set(external) - {"https://maps.googleapis.com/maps/api/js"})
    print(json.dumps({"external_requests_blocked": blocked}))
    failed = [c.name for c in results if c.failed]
    print(json.dumps({"cases": len(results), "failed": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
