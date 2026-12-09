/* A STUB of the Google Maps JavaScript API for browser tests (v4.9). It is served by Playwright's request
 * interception in place of https://maps.googleapis.com/maps/api/js, so a test never contacts Google, needs no
 * key and is not billed. It implements only what the dashboard uses, draws nothing from Google, and records
 * every option the page hands to "Google" objects (window.__gm.handed) so a test can prove that no drillhole
 * name or geological value is given to the Maps API.
 *
 * Behaviour is chosen by window.__stubCfg (set before the page loads; can be changed later):
 *   auth:      "ok" | "fail"        - "fail" calls window.gm_authFailure() after loading (refused key)
 *   maps3d:    "ok" | "missing" | "reject" | "silent"   - Map3DElement present / absent / import fails / never steady
 *   elevation: "ok" | <status code> - e.g. "OVER_QUERY_LIMIT", "REQUEST_DENIED" (rejects with that code)
 */
(function () {
  "use strict";
  const cfg = () => Object.assign({ auth: "ok", maps3d: "ok", elevation: "ok" }, window.__stubCfg || {});
  const rec = (window.__gm = window.__gm || { handed: [], libraries: [], maps: 0, elevationRequests: 0, markers3d: 0, polylines3d: 0 });
  // the map object itself is not serialised (cyclic); every other option value is - strings included
  const hand = (kind, o) => {
    try { rec.handed.push(kind + " " + JSON.stringify(o, (k, v) => (v instanceof Node ? "[node]" : v && v.__isStubMap ? "[map]" : v))); }
    catch (e) { rec.handed.push(kind + " [unserialisable]"); rec.unserialisable = (rec.unserialisable || 0) + 1; }
  };

  class LatLng {
    constructor(lat, lng) { this._lat = typeof lat === "object" ? lat.lat : lat; this._lng = typeof lat === "object" ? lat.lng : lng; }
    lat() { return this._lat; }
    lng() { return this._lng; }
  }
  const ll = (p) => (p instanceof LatLng ? { lat: p.lat(), lng: p.lng() } : { lat: p.lat, lng: p.lng });

  class MVCObject {
    constructor() { this._listeners = {}; }
    addListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); return { remove() {} }; }
    trigger(ev, arg) { (this._listeners[ev] || []).forEach((fn) => fn(arg)); }
  }

  class StubMap extends MVCObject {
    constructor(el, opts) {
      super();
      hand("Map", opts);
      rec.maps += 1;
      this.el = el; this.opts = Object.assign({}, opts);
      this.center = { lat: 0, lng: 0 }; this.span = { lat: 1, lng: 1 };
      this.pane = document.createElement("div");
      this.pane.className = "stub-pane";
      this.pane.style.cssText = "position:absolute;inset:0;overflow:hidden;background:#20303a";
      el.appendChild(this.pane);
      this.overlays = [];
      this.typeId = opts && opts.mapTypeId;
      this.__isStubMap = true;
    }
    setMapTypeId(t) { this.typeId = t; hand("Map.setMapTypeId", t); }
    getMapTypeId() { return this.typeId; }
    fitBounds(b, pad) {
      hand("Map.fitBounds", { b, pad });
      // like the real fitBounds: the bounds fill the map minus the padding (a number or {top, right, bottom, left})
      this.pad = typeof pad === "number" ? { top: pad, right: pad, bottom: pad, left: pad } : Object.assign({ top: 0, right: 0, bottom: 0, left: 0 }, pad || {});
      this.center = { lat: (b.south + b.north) / 2, lng: (b.west + b.east) / 2 };
      this.span = { lat: Math.max(1e-6, b.north - b.south), lng: Math.max(1e-6, b.east - b.west) };
      this.overlays.forEach((o) => o.draw());
    }
    panTo(p) { hand("Map.panTo", ll(p)); this.center = ll(p); this.overlays.forEach((o) => o.draw()); }
    getBounds() {
      const c = this.center, s = this.span;
      return { contains: (p) => { const q = ll(p); return Math.abs(q.lat - c.lat) <= s.lat / 2 && Math.abs(q.lng - c.lng) <= s.lng / 2; } };
    }
    project(p) {
      const w = this.el.clientWidth || 600, h = this.el.clientHeight || 400, q = ll(p), d = this.pad || { top: 0, right: 0, bottom: 0, left: 0 };
      const iw = Math.max(10, w - d.left - d.right), ih = Math.max(10, h - d.top - d.bottom);
      return { x: d.left + iw / 2 + ((q.lng - this.center.lng) / this.span.lng) * iw, y: d.top + ih / 2 - ((q.lat - this.center.lat) / this.span.lat) * ih };
    }
  }

  class OverlayView extends MVCObject {
    setMap(map) {
      if (this._map && !map) { this.onRemove && this.onRemove(); this._map.overlays = this._map.overlays.filter((o) => o !== this); }
      this._map = map;
      if (map) { map.overlays.push(this); this.onAdd && this.onAdd(); this.draw && this.draw(); }
    }
    getMap() { return this._map; }
    getPanes() { return { overlayMouseTarget: this._map.pane, overlayLayer: this._map.pane, floatPane: this._map.pane }; }
    getProjection() { const m = this._map; return m ? { fromLatLngToDivPixel: (p) => m.project(p) } : null; }
    static preventMapHitsAndGesturesFrom() {}
  }

  class Shape extends MVCObject {
    constructor(kind, opts) { super(); hand(kind, opts); this.opts = opts; this.kind = kind; rec[kind] = (rec[kind] || 0) + 1; }
    setMap(m) { this.map = m; if (!m) rec[this.kind + "Removed"] = (rec[this.kind + "Removed"] || 0) + 1; }
  }
  class Polyline extends Shape { constructor(o) { super("Polyline", o); } }
  class Rectangle extends Shape { constructor(o) { super("Rectangle", o); } }

  class ElevationService {
    getElevationForLocations(req) {
      rec.elevationRequests += 1;
      hand("Elevation", req);
      const mode = cfg().elevation;
      if (mode !== "ok") {
        const e = new Error(`stub elevation ${mode}`); e.name = "MapsRequestError"; e.code = mode;
        return Promise.reject(e);
      }
      // deterministic, obviously synthetic values: 1000 m + 100 x latitude fraction
      return Promise.resolve({ results: req.locations.map((p) => ({ elevation: 1000 + 100 * (ll(p).lat % 1), resolution: 30, location: new LatLng(ll(p).lat, ll(p).lng) })) });
    }
  }

  // ---- 3D (custom elements, like the real Map3DElement family)
  const def = (name, cls) => { if (!customElements.get(name)) customElements.define(name, cls); return customElements.get(name); };
  const Map3DElement = def("stub-gmp-map-3d", class extends HTMLElement {
    constructor(o) { super(); hand("Map3DElement", o); Object.assign(this, o || {}); this.style.cssText = "display:block;position:absolute;inset:0;background:#123"; }
    connectedCallback() {
      if (cfg().maps3d === "silent") return; // never becomes steady (no 3D coverage / no WebGL)
      setTimeout(() => { const ev = new Event("gmp-steadychange"); ev.isSteady = true; this.dispatchEvent(ev); }, 30);
    }
  });
  const Marker3DInteractiveElement = def("stub-gmp-marker-3d", class extends HTMLElement {
    constructor(o) { super(); hand("Marker3DInteractiveElement", o); Object.assign(this, o || {}); rec.markers3d += 1; }
  });
  const Polyline3DElement = def("stub-gmp-polyline-3d", class extends HTMLElement {
    constructor(o) { super(); hand("Polyline3DElement", o); Object.assign(this, o || {}); rec.polylines3d += 1; }
    set path(v) { hand("Polyline3DElement.path", v); this._path = v; }
    get path() { return this._path; }
  });

  function importLibrary(name) {
    rec.libraries.push(name);
    if (name === "maps") return Promise.resolve({ Map: StubMap, OverlayView, Polyline, Rectangle });
    if (name === "elevation") return Promise.resolve({ ElevationService });
    if (name === "maps3d") {
      const m = cfg().maps3d;
      if (m === "reject") return Promise.reject(Object.assign(new Error("stub: maps3d not available"), { name: "MapsNetworkError" }));
      if (m === "missing") return Promise.resolve({});
      return Promise.resolve({ Map3DElement, Marker3DInteractiveElement, Polyline3DElement });
    }
    return Promise.reject(new Error(`stub: unknown library ${name}`));
  }

  window.google = window.google || {};
  window.google.maps = { importLibrary, LatLng, OverlayView, Polyline, Rectangle, MVCObject, __stub: true };

  const src = (document.currentScript && document.currentScript.src) || "";
  const q = new URL(src || "https://maps.googleapis.com/maps/api/js").searchParams;
  rec.query = Array.from(q.keys()).sort();
  const cb = q.get("callback");
  setTimeout(() => {
    if (cb && typeof window[cb] === "function") window[cb]();
    if (cfg().auth === "fail") setTimeout(() => { if (typeof window.gm_authFailure === "function") window.gm_authFailure(); }, 50);
  }, 10);
})();
