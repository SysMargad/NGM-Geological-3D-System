/* NGM | v5.3 lithology of the geological logs - without the page (no DOM, no data request).
 * Shared by the 3D view, the 2D assay section and the lithology tab in app.js and tested with Node
 * (tests/test_v53_lithology.py). The intervals come from one log per hole chosen on the server
 * (payload `lithology.intervals`: hole index, from, to, legend index, description). Nothing is interpolated
 * between intervals: a depth outside every logged interval has no lithology (-1), and a gap stays a gap.
 */
(function (root) {
  "use strict";

  /** Per hole the interval numbers sorted by From (then To): Map(hole index -> [k, ...]). */
  function indexByHole(I) {
    const m = new Map();
    const n = I && I.hole ? I.hole.length : 0;
    for (let k = 0; k < n; k++) {
      const h = I.hole[k];
      if (!m.has(h)) m.set(h, []);
      m.get(h).push(k);
    }
    for (const ks of m.values()) ks.sort((a, b) => I.from[a] - I.from[b] || I.to[a] - I.to[b]);
    return m;
  }

  /** The interval at depth d of a hole: From <= d < To (the hole's last interval includes its To), else -1.
   * Overlapping intervals (reported on the server) -> the first by From. */
  function atDepth(index, I, hole, d) {
    const ks = index.get(hole);
    if (!ks || d == null || !isFinite(d)) return -1;
    let lo = 0, hi = ks.length - 1, cand = -1;
    while (lo <= hi) { // last interval whose From <= d
      const mid = (lo + hi) >> 1;
      if (I.from[ks[mid]] <= d) { cand = mid; lo = mid + 1; } else hi = mid - 1;
    }
    const last = ks[ks.length - 1];
    let best = -1;
    for (let j = cand; j >= 0 && j >= cand - 16; j--) { // a few back: an overlapping interval can start earlier
      const k = ks[j];
      if (d >= I.from[k] && (d < I.to[k] || (k === last && d === I.to[k]))) best = k; // keeps the earliest
    }
    return best;
  }

  /** The depth of a reading used for its lithology: the middle of its From-To, else its depth. */
  function readingDepth(R, i) {
    if (R.from && R.to && R.from[i] != null && R.to[i] != null) return (R.from[i] + R.to[i]) / 2;
    return R.depth[i];
  }

  /**
   * 3D / 2D line segments, ONE group per legend entry (never one trace per interval).
   * visible(h): whether the hole is drawn; along(h, from, to): points [[x, y, z], ...] along the trace between
   * the two depths (null when the hole has no trace there). Returns [{code, x, y, z, k}] with null separators;
   * k holds the interval number at each point (null at separators), for hover text.
   */
  function segments(I, nCodes, visible, along) {
    const out = [];
    for (let c = 0; c < nCodes; c++) out.push({ code: c, x: [], y: [], z: [], k: [] });
    const n = I && I.hole ? I.hole.length : 0;
    for (let k = 0; k < n; k++) {
      const h = I.hole[k], c = I.code[k];
      if (c == null || c < 0 || c >= nCodes || !visible(h)) continue;
      const pts = along(h, I.from[k], I.to[k]);
      if (!pts || pts.length < 2) continue;
      const g = out[c];
      for (const p of pts) { g.x.push(p[0]); g.y.push(p[1]); g.z.push(p[2]); g.k.push(k); }
      g.x.push(null); g.y.push(null); g.z.push(null); g.k.push(null);
    }
    return out.filter((g) => g.x.length);
  }

  /** Station points of a trace between depths a and b: the position at a, every station strictly inside, b.
   * D: station depths (ascending); pos(d) -> [x, y, z] | null. */
  function pointsAlong(D, pos, a, b) {
    if (!D || D.length < 2 || b <= a) return null;
    const pts = [];
    const p0 = pos(a);
    if (!p0 || p0.some((v) => v == null)) return null;
    pts.push(p0);
    for (let s = 0; s < D.length; s++) {
      if (D[s] > a && D[s] < b) {
        const p = pos(D[s]);
        if (p && !p.some((v) => v == null)) pts.push(p);
      }
    }
    const p1 = pos(b);
    if (!p1 || p1.some((v) => v == null)) return null;
    pts.push(p1);
    return pts;
  }

  function pct(sorted, p) {
    if (!sorted.length) return null;
    const x = (p / 100) * (sorted.length - 1), lo = Math.floor(x), hi = Math.ceil(x);
    return sorted[lo] + (sorted[hi] - sorted[lo]) * (x - lo);
  }

  /**
   * pXRF readings of the selected element by lithology. all: placed readings of the current view (valid status);
   * valid: those with a value; lod: those below LOD; vals: values by reading index. Readings of a hole without
   * a log are counted as `no_log`; readings of a logged hole outside every interval as `not_logged`.
   * Returns {rows: [{code, readings, valid, lod, missing, holes, median, mean, p90, max}], no_log, not_logged}.
   * Missing values (neither a value nor below LOD) are counted, never replaced; below-LOD values never enter
   * the statistics.
   */
  function statsByLithology(I, index, R, all, valid, lod, vals, nCodes) {
    const rows = [];
    for (let c = 0; c < nCodes; c++) rows.push({ code: c, readings: 0, valid: 0, lod: 0, missing: 0, holes: new Set(), v: [] });
    const validSet = new Set(valid), lodSet = new Set(lod);
    let noLog = 0, notLogged = 0;
    for (const i of all) {
      const h = R.hole[i];
      if (!index.has(h)) { noLog++; continue; }
      const k = atDepth(index, I, h, readingDepth(R, i));
      if (k < 0) { notLogged++; continue; }
      const r = rows[I.code[k]];
      if (!r) continue;
      r.readings++; r.holes.add(h);
      if (validSet.has(i) && vals[i] != null) { r.valid++; r.v.push(vals[i]); }
      else if (lodSet.has(i)) r.lod++;
      else r.missing++;
    }
    const out = [];
    for (const r of rows) {
      if (!r.readings) continue;
      const s = r.v.slice().sort((a, b) => a - b);
      out.push({ code: r.code, readings: r.readings, valid: r.valid, lod: r.lod, missing: r.missing, holes: r.holes.size,
        median: pct(s, 50), mean: s.length ? s.reduce((a, b) => a + b, 0) / s.length : null, p90: pct(s, 90),
        max: s.length ? s[s.length - 1] : null });
    }
    return { rows: out, no_log: noLog, not_logged: notLogged };
  }

  const api = { indexByHole, atDepth, readingDepth, segments, pointsAlong, statsByLithology };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.NGM_LITH = api;
})(typeof window !== "undefined" ? window : this);
