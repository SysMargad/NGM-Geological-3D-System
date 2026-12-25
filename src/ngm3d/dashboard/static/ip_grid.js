/* NGM | v5.4 IP 3D inversion grids - without the page (no DOM, no data request).
 * Used by app.js (3D cells, IP panel, IP tab) and tested with Node (tests/test_v54_ip.py). A block from
 * GET /api/ip_grid holds the cells of ONE property at or above (or below) a threshold: plan grid indices
 * (uint16 i, j), elevation (float32), value (float32) and depth below surface (float32), little-endian, base64.
 * Positions are the cell centres the file gives (origin + index x spacing): nothing is interpolated or invented.
 */
(function (root) {
  "use strict";

  function bytesOf(b64) {
    if (typeof Buffer !== "undefined" && typeof atob === "undefined") return new Uint8Array(Buffer.from(b64, "base64"));
    const s = atob(b64), u = new Uint8Array(s.length);
    for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i);
    return u;
  }
  function typed(b64, Kind) {
    if (!b64) return null;
    const u = bytesOf(b64);
    return new Kind(u.buffer, u.byteOffset, u.byteLength / Kind.BYTES_PER_ELEMENT);
  }

  /** Cell centres and values: {e, n, z, v, depth} as arrays (true projected coordinates). */
  function decode(block) {
    const n = block.n || 0, out = { e: new Float64Array(n), n: new Float64Array(n), z: new Float32Array(0), v: new Float32Array(0), depth: null };
    if (!n) return out;
    const ij = typed(block.ij, Uint16Array);
    const o = block.origin, sp = block.spacing;
    for (let k = 0; k < n; k++) { out.e[k] = o[0] + ij[2 * k] * sp[0]; out.n[k] = o[1] + ij[2 * k + 1] * sp[1]; }
    out.z = typed(block.z, Float32Array);
    out.v = typed(block.v, Float32Array);
    out.depth = typed(block.depth, Float32Array);
    return out;
  }

  /** The value shown to people: eta in mV/V; rho in ohm m (the block carries log10 rho). */
  function display(prop, v) { return prop === "rho" ? Math.pow(10, v) : v; }

  /** Default threshold from the grid's statistics: eta P90 (chargeable), rho P10 of log10 rho (conductive). */
  function defaultThreshold(report, prop, below) {
    const st = report && report[prop === "rho" ? "lrho_stats" : "eta_stats"];
    if (!st) return null;
    if (below) return st.min + (st.p50 - st.min) * 0.35; // the conductive end (about the lower fifth)
    return st.p90;
  }

  /** Keys of the grids to load without a click: at the drillholes, readable, nearest first, then smaller files. */
  function autoPick(entries, max, loaded) {
    const have = new Set(loaded || []);
    return (entries || []).filter((e) => e.state === "available" && e.status === "READY" && e.position
      && e.position.status === "AT_DRILLHOLES" && !have.has(e.key))
      .sort((a, b) => ((a.position.distance_km || 0) - (b.position.distance_km || 0)) || ((a.size_mb || 0) - (b.size_mb || 0)))
      .slice(0, Math.max(0, (max || 0) - have.size)).map((e) => e.key);
  }

  /** Colour range of the drawn cells (robust: 2nd-98th percentile of the drawn values). */
  function range(v) {
    if (!v || !v.length) return [0, 1];
    const s = Array.from(v).filter((x) => Number.isFinite(x)).sort((a, b) => a - b);
    if (!s.length) return [0, 1];
    const q = (p) => s[Math.min(s.length - 1, Math.max(0, Math.round((s.length - 1) * p)))];
    const lo = q(0.02), hi = q(0.98);
    return hi > lo ? [lo, hi] : [s[0], s[s.length - 1] > s[0] ? s[s.length - 1] : s[0] + 1];
  }

  const api = { decode, display, defaultThreshold, autoPick, range };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.NGM_IP = api;
})(typeof window !== "undefined" ? window : this);
