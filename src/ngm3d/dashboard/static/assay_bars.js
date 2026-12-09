/* NGM | v5.2 downhole assay bars - the bar scale, without the page (no DOM, no data request).
 * Shared by the 3D bars and the 2D assay section in app.js and tested with Node (tests/test_assay_bars.py).
 * A bar's length is its concentration on the bar scale. Values that cannot be a bar are never turned into one:
 * a missing value (null) or a below-LOD reading is not in `idx` (the page draws below-LOD readings as markers of
 * their own and counts missing values); on a log scale a value of 0 or less has no position and is counted as
 * not drawn. Nothing is interpolated and nothing is clipped: a value above a manual full-length value gives a
 * bar longer than the full length.
 */
(function (root) {
  "use strict";
  function amin(a) { let m = Infinity; for (const v of a) if (v != null && v < m) m = v; return m; }
  function amax(a) { let m = -Infinity; for (const v of a) if (v != null && v > m) m = v; return m; }

  /**
   * idx: reading indices to draw (valid readings with a value); vals: the element's values by reading index;
   * holeOf(i): the reading's hole; opt: {axis: "linear" | "log", vmax: number | null (manual full length),
   * shared: boolean (one scale for every hole)}.
   * Returns {frac: Map(i -> fraction of the full length), notDrawn, legend: {lo, hi, log} | null, perHole}.
   */
  function barScale(idx, vals, holeOf, opt) {
    const log = opt.axis === "log";
    const groups = new Map();
    for (const i of idx) {
      const g = opt.shared ? -1 : holeOf(i);
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(i);
    }
    const frac = new Map();
    let notDrawn = 0, legend = null;
    for (const [g, ids] of groups) {
      const pos = ids.map((i) => vals[i]).filter((v) => v > 0);
      const hi = opt.vmax > 0 ? opt.vmax : (pos.length ? amax(pos) : null);
      if (hi == null) { // every value is 0 (or less): zero-length bars on a linear scale, nothing on a log scale
        if (log) notDrawn += ids.length; else ids.forEach((i) => frac.set(i, 0));
        continue;
      }
      // log: the decade strictly below the smallest value, so every measured value has a visible length
      const lo = log ? Math.floor(Math.log10(pos.length ? amin(pos) : hi) - 1e-9) : 0;
      let lhi = log ? Math.log10(hi) : hi;
      if (log && lhi <= lo) lhi = lo + 1;
      for (const i of ids) {
        const v = vals[i];
        if (v == null) { notDrawn++; continue; } // never a zero bar for a missing value
        if (log && !(v > 0)) { notDrawn++; continue; }
        frac.set(i, log ? (Math.log10(v) - lo) / (lhi - lo) : Math.max(0, v) / hi);
      }
      if (g === -1 || groups.size === 1) legend = { lo: log ? Math.pow(10, lo) : 0, hi, log };
    }
    return { frac, notDrawn, legend, perHole: !opt.shared && groups.size > 1 };
  }

  /** Readings of `all` (shown, valid status) without a value: below LOD (own markers) or missing (not drawn). */
  function barCounts(all, vals, lodSet, keep) {
    let missing = 0, lod = 0;
    for (const i of all) {
      if (keep && !keep(i)) continue;
      if (vals[i] == null) { if (lodSet.has(i)) lod++; else missing++; }
    }
    return { lod, missing };
  }

  /** Automatic section plane for several drillholes: the azimuth (0-180 deg, clockwise from north) of the
   *  principal axis of their collars (least total distance to the plane). null when fewer than two collars
   *  or they all sit within 1 m of each other - the caller then uses a chosen azimuth. */
  function sectionAzimuth(pts) {
    if (!pts || pts.length < 2) return null;
    const ce = pts.reduce((s, p) => s + p[0], 0) / pts.length, cn = pts.reduce((s, p) => s + p[1], 0) / pts.length;
    let sxx = 0, syy = 0, sxy = 0;
    for (const [e, n] of pts) { const dx = e - ce, dy = n - cn; sxx += dx * dx; syy += dy * dy; sxy += dx * dy; }
    if (sxx + syy < 1) return null;
    const th = 0.5 * Math.atan2(2 * sxy, sxx - syy); // counter-clockwise from east
    const az = (((90 - (th * 180) / Math.PI) % 180) + 180) % 180;
    return Math.round(az * 10) / 10;
  }

  const api = { barScale, barCounts, sectionAzimuth };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.NGM_BARS = api;
})(typeof window !== "undefined" ? window : this);
