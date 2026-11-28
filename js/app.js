// 開票夜景 Taiwan Vote Night — no dependencies, plain Canvas 2D.
// One light = one place (village or town). Light AREA is proportional to counted valid votes.
// Colour = party of the candidate currently leading in that place.
// Nothing here predicts anything: every number comes from the loaded dataset.
// Elections with many races per county (councils, township mayors, representatives, village chiefs) live in board.js.
import { makeBoard } from './board.js';

const CFG = {
  demoUrl: 'data/2022.json',
  geoUrl: 'data/counties-10t.json',
  // live snapshots are pushed to a separate branch so that the page itself never needs a rebuild
  liveUrl: 'https://raw.githubusercontent.com/speechlab0210/taiwan-vote-night/live/2026.json',
  // everything else that is voted on the same day (referendum, councils, township mayors, representatives, village chiefs)
  liveAllUrl: 'https://raw.githubusercontent.com/speechlab0210/taiwan-vote-night/live-all/',
  defUrl: 'data/2026/',
  bounds: { lon0: 119.25, lon1: 122.08, lat0: 21.85, lat1: 25.48 },
  R0: 0.002225,        // world units of radius per sqrt(vote)  → at fit zoom: 1 px² of light ≈ 1,000 votes on a phone
  zoomExp: 0.6,        // lights grow slower than the map when zooming in, so dense cities open up
  playSeconds: 34,
};

const PARTY = {
  '中國國民黨': { short: '國民黨', color: '#4f8cff' },
  '民主進步黨': { short: '民進黨', color: '#34d17a' },
  '台灣民眾黨': { short: '民眾黨', color: '#2fd6d6' },
  '時代力量': { short: '時代力量', color: '#f5c518' },
  '台灣基進': { short: '台灣基進', color: '#d9703a' },
  '親民黨': { short: '親民黨', color: '#ff9f43' },
  '無黨籍及未經政黨推薦': { short: '無黨籍', color: '#dcdce6' },
  '無': { short: '無黨籍', color: '#dcdce6' },
  // the two sides of a referendum (deliberately not party colours)
  '同意': { short: '同意', color: '#ffb347' },
  '不同意': { short: '不同意', color: '#a78bfa' },
};
// the kinds of election held on 2026-11-28; `key` is the name of the dataset in S.sets
const KINDS = {
  mayor: { key: 'live', label: '縣市長' }, council: { key: 'council', label: '議員' }, township: { key: 'township', label: '鄉鎮市區長' },
  rep: { key: 'rep', label: '代表' }, village: { key: 'village', label: '村里長' }, ref: { key: 'ref', label: '公投' },
};
const COUNT_START = Date.parse('2026-11-28T16:00:00+08:00');
const OTHER_COLOR = '#c58bff';
const partyOf = name => PARTY[name] || { short: name.length > 6 ? name.slice(0, 6) + '…' : name, color: OTHER_COLOR };

const $ = s => document.querySelector(s);
const fmt = n => Math.round(n).toLocaleString('en-US');
const pct1 = (a, b) => (b ? (100 * a / b) : 0).toFixed(1);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const W = 1000, D2R = Math.PI / 180;
const proj = (lon, lat) => [lon * D2R * W, -Math.log(Math.tan(Math.PI / 4 + lat * D2R / 2)) * W];
const hex = h => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
const rgba = (h, a) => { const [r, g, b] = hex(h); return `rgba(${r},${g},${b},${a})`; };
const mix = (h, t) => { const [r, g, b] = hex(h); const m = v => Math.round(v + (255 - v) * t); return `rgb(${m(r)},${m(g)},${m(b)})`; };

const S = {
  geo: null, ds: null, sets: {}, kind: 'mayor', insets: {}, tau: 0, playing: false, follow: true, sel: -1,
  cam: { x: 0, y: 0, k: 1 }, kfit: 1, home: null, anim: null,
  vw: 0, vh: 0, dpr: 1, ox: 0, oy: 0, dirty: true, uiDirty: true, storyIdx: -1, lastT: 0,
  reduce: matchMedia('(prefers-reduced-motion: reduce)').matches,
};
const canvas = $('#map'), ctx = canvas.getContext('2d');
window.__vn = S;   // handy for debugging from the console
// Animation clock. Normally real time; in "manual" mode (used to capture video frame by frame) it only
// advances when __vnApi.step(ms) is called, so every captured frame is deterministic.
const clock = { manual: false, t: 0, now() { return this.manual ? this.t : performance.now(); } };
const hit = document.createElement('canvas').getContext('2d');
const sprites = new Map();
const Board = makeBoard({ S, $, fmt, pct1, esc, clamp, proj, partyOf, OTHER_COLOR, select, flyTo, toast });

function sprite(color) {
  let c = sprites.get(color);
  if (c) return c;
  const s = 64;
  c = document.createElement('canvas'); c.width = c.height = s;
  const g = c.getContext('2d'), gr = g.createRadialGradient(s / 2, s / 2, 0, s / 2, s / 2, s / 2);
  gr.addColorStop(0, mix(color, 0.6)); gr.addColorStop(0.22, mix(color, 0.15)); gr.addColorStop(0.45, rgba(color, 0.95));
  gr.addColorStop(0.6, rgba(color, 0.32)); gr.addColorStop(1, rgba(color, 0));
  g.fillStyle = gr; g.fillRect(0, 0, s, s);
  sprites.set(color, c);
  return c;
}

// ---------- geography ----------
function decodeCounties(topo, insets) {
  const [sx, sy] = topo.transform.scale, [tx, ty] = topo.transform.translate;
  const arcs = topo.arcs.map(a => { let x = 0, y = 0; return a.map(d => { x += d[0]; y += d[1]; return [x * sx + tx, y * sy + ty]; }); });
  const ring = r => {
    const pts = [];
    for (const i of r) {
      const seg = i >= 0 ? arcs[i] : arcs[~i].slice().reverse();
      for (let j = pts.length ? 1 : 0; j < seg.length; j++) pts.push(seg[j]);
    }
    return pts;
  };
  return topo.objects.counties.geometries.map(g => {
    const code = g.properties.COUNTYCODE, ins = insets[code] || { dx: 0, dy: 0 };
    const polys = (g.type === 'Polygon' ? [g.arcs] : g.arcs).map(p => p.map(ring));
    const path = new Path2D();
    for (const poly of polys) for (const r of poly) {
      r.forEach((pt, i) => { const [x, y] = proj(pt[0] + ins.dx, pt[1] + ins.dy); i ? path.lineTo(x, y) : path.moveTo(x, y); });
      path.closePath();
    }
    return { code, name: g.properties.COUNTYNAME.replace('台', '臺'), path };
  });
}

// ---------- datasets ----------
function baseRace(r, i, insets) {
  const ins = insets[r.code] || { dx: 0, dy: 0 };
  const n = r.cands.length;
  return {
    ...r, i, ins, n, colors: r.cands.map(c => partyOf(c.party).color), shorts: r.cands.map(c => partyOf(c.party).short),
    cur: { votes: new Array(n).fill(0), done: 0, total: r.stations || 0, counted: 0 }, box: null, cx: 0, cy: 0,
  };
}

function finishRaces(ds) {
  for (const r of ds.races) {
    const ls = ds.lights.filter(L => L.race === r.i);
    if (!ls.length) { const [x, y] = proj(r.lon + r.ins.dx, r.lat + r.ins.dy); r.cx = x; r.cy = y; r.box = [x - 3, y - 3, x + 3, y + 3]; continue; }
    const q = (arr, p) => arr[Math.round(clamp(p, 0, 1) * (arr.length - 1))];
    const xs = ls.map(L => L.x).sort((a, b) => a - b), ys = ls.map(L => L.y).sort((a, b) => a - b);
    const lo = ls.length > 30 ? 0.02 : 0, hi = 1 - lo;
    r.box = [q(xs, lo), q(ys, lo), q(xs, hi), q(ys, hi)];
    let sw = 0, sxx = 0, syy = 0;
    for (const L of ls) { const w = Math.max(1, L.tot); sw += w; sxx += L.x * w; syy += L.y * w; }
    r.cx = sxx / sw; r.cy = syy / sw;
  }
}

function normalizeDemo(raw) {
  const insets = raw.insets || {};
  const ds = { id: raw.id, kind: 'reveal', raw, title: raw.title, final: true, insets, steps: 1000 };
  ds.races = raw.races.map((r, i) => baseRace(r, i, insets));
  ds.lights = raw.lights.map(row => {
    const r = ds.races[row[0]], [x, y] = proj(row[2] + r.ins.dx, row[3] + r.ins.dy), votes = row.slice(10);
    let tot = 0, lead = 0;
    votes.forEach((v, i) => { tot += v; if (v > votes[lead]) lead = i; });
    return { race: row[0], town: row[1], x, y, name: row[4], stations: row[5], t: row[8], votes, tot, lead, cv: votes, tv: 0, dv: 0, flash: 0, level: '村里' };
  });
  ds.lights.sort((a, b) => b.tot - a.tot);
  ds.totalStations = ds.races.reduce((s, r) => s + (r.stations || 0), 0);
  finishRaces(ds);
  ds.regions = ds.races;
  return ds;
}

// Live / recorded dataset: frames of real snapshots. See tools/record_live.py for the writer.
function normalizeLive(raw) {
  const insets = raw.insets || {};
  const ds = { id: raw.id, kind: 'frames', raw, title: raw.title, final: !!raw.final, insets, status: raw.status || 'prior', updated: raw.updated, isRef: raw.kind === 'ref' };
  ds.races = (raw.races || []).map((r, i) => baseRace(r, i, insets));
  ds.regions = ds.races;
  // the referendum file never shows numbers before the polls close (test files are flagged "simulated")
  const hold = ds.isRef && !raw.simulated && Date.now() < COUNT_START;
  ds.frames = (hold ? [] : raw.frames || []).map(f => ({ ts: Date.parse(f.ts), label: f.ts.slice(11, 16), day: f.ts.slice(5, 10).replace('-', '/'), r: f.r, t: f.t || null, n: f.n || null }));
  ds.lights = [];
  ds.races.forEach((r, ri) => (r.towns || []).forEach((t, ti) => {
    if (t.lon == null) return;
    const [x, y] = proj(t.lon + r.ins.dx, t.lat + r.ins.dy);
    ds.lights.push({ race: ri, town: ti, x, y, name: t.name, stations: 0, votes: new Array(r.n).fill(0), tot: 0, lead: 0, cv: null, tv: 0, dv: 0, flash: 0, level: '鄉鎮市區' });
  }));
  // carry town data forward so every frame can be evaluated on its own
  let last = null;
  for (const f of ds.frames) { if (f.t) last = f.t; else f.t = last; }
  // lead changes per race (real, from recorded frames)
  ds.flips = [];
  ds.races.forEach((r, ri) => {
    let prev = -1;
    ds.frames.forEach((f, fi) => {
      const v = f.r[ri] ? f.r[ri].slice(2) : null;
      if (!v || !v.some(x => x > 0)) return;
      let lead = 0; v.forEach((x, i) => { if (x > v[lead]) lead = i; });
      const second = Math.max(...v.filter((_, i) => i !== lead), 0);
      if (v[lead] === second) return;                    // exact tie: nobody is "leading"
      if (prev >= 0 && lead !== prev) ds.flips.push({ race: ri, frame: fi, from: prev, to: lead });
      prev = lead;
    });
  });
  ds.steps = Math.max(1, ds.frames.length - 1);
  ds.totalStations = ds.races.reduce((s, r) => s + (r.stations || 0), 0);
  // order lights by their latest total so small ones stay on top
  const lastT = ds.frames.length ? ds.frames[ds.frames.length - 1].t : null;
  if (lastT) for (const L of ds.lights) { const v = lastT[L.race] && lastT[L.race][L.town]; L.tot = v ? v.reduce((a, b) => a + b, 0) : 0; }
  finishRaces(ds);
  for (const r of ds.races) {
    const row = ds.frames.length ? ds.frames[ds.frames.length - 1].r[r.i] : null;
    ds.lights.push({ race: r.i, town: -1, x: r.cx, y: r.cy, name: r.name, stations: 0, votes: new Array(r.n).fill(0), tot: row ? row.slice(2).reduce((a, b) => a + b, 0) : 0, lead: 0, cv: null, tv: 0, dv: 0, flash: 0, level: '縣市' });
  }
  ds.lights.sort((a, b) => b.tot - a.tot);
  return ds;
}

function frameIndex(ds) { return ds.frames.length ? Math.round(clamp(S.tau, 0, 1) * (ds.frames.length - 1)) : -1; }

function evaluate() {
  const ds = S.ds;
  if (!ds) return;
  if (ds.kind === 'board') { Board.evaluate(ds); return; }
  for (const r of ds.races) { r.cur.votes.fill(0); r.cur.done = 0; r.cur.counted = 0; }
  if (ds.kind === 'reveal') {
    const tau = S.tau;
    for (const L of ds.lights) {
      const on = L.t <= tau, tv = on ? L.tot : 0;
      if (tv > 0 && L.tv === 0) L.flash = 1;
      L.tv = tv;
      if (on) { const c = ds.races[L.race].cur; for (let i = 0; i < L.votes.length; i++) c.votes[i] += L.votes[i]; c.done += L.stations; c.counted += L.tot; }
    }
    for (const r of ds.races) r.cur.total = r.stations;
    if (tau >= 0.9995) for (const r of ds.races) { r.cur.votes = r.votes.slice(); r.cur.counted = r.valid; r.cur.done = r.stations; }
  } else {
    const fi = frameIndex(ds), f = fi >= 0 ? ds.frames[fi] : null;
    ds.races.forEach((r, ri) => {
      const row = f && f.r[ri];
      if (!row) { r.cur.total = r.stations || 0; return; }
      r.cur.done = row[0]; r.cur.total = row[1] || r.stations || 0;
      for (let i = 0; i < r.n; i++) r.cur.votes[i] = row[2 + i] || 0;
      r.cur.counted = r.cur.votes.reduce((a, b) => a + b, 0);
    });
    for (const L of ds.lights) {
      // until the first town sweep has arrived, each county is one light (county total); afterwards the towns take over
      const v = L.town < 0 ? (f && !f.t && f.r[L.race] ? f.r[L.race].slice(2) : null)
        : (f && f.t && f.t[L.race] ? f.t[L.race][L.town] : null);
      let tot = 0, lead = 0;
      if (v) v.forEach((x, i) => { tot += x; if (x > v[lead]) lead = i; });
      if (tot > 0 && L.tv === 0) L.flash = 1;
      L.cv = v; L.tv = tot; L.lead = lead;
    }
  }
  S.dirty = true; S.uiDirty = true;
}

// ---------- camera ----------
function layout() {
  S.dpr = Math.min(2, window.devicePixelRatio || 1);
  S.vw = window.innerWidth; S.vh = window.innerHeight;
  canvas.width = Math.round(S.vw * S.dpr); canvas.height = Math.round(S.vh * S.dpr);
  const wide = S.vw >= 1180;
  const topH = $('#top').getBoundingClientRect().height, dockH = $('#dock').getBoundingClientRect().height;
  document.documentElement.style.setProperty('--top-h', topH + 'px');
  document.documentElement.style.setProperty('--dock-h', dockH + 'px');
  const side = document.body.classList.contains('present') && S.side && S.vw >= 900;   // presentation: card on the right
  const pad = wide ? { l: 290, r: 470, t: 24, b: 24 } : { l: side ? 16 : 6, r: side ? 440 : 6, t: topH - 6, b: dockH - 4 };
  S.sideCard = side;
  S.pad = pad;
  S.ox = (pad.l + S.vw - pad.r) / 2; S.oy = (pad.t + S.vh - pad.b) / 2;
  const b = CFG.bounds, [x0, y1] = proj(b.lon0, b.lat0), [x1, y0] = proj(b.lon1, b.lat1);
  const aw = Math.max(80, S.vw - pad.l - pad.r), ah = Math.max(80, S.vh - pad.t - pad.b);
  const k = Math.min(aw / (x1 - x0), ah / (y1 - y0));
  const h = S.home, wasHome = h && !S.anim && Math.abs(S.cam.k - h.k) < 1e-6 && Math.abs(S.cam.x - h.x) < 1e-6 && Math.abs(S.cam.y - h.y) < 1e-6;
  S.kfit = k; S.home = { x: (x0 + x1) / 2, y: (y0 + y1) / 2, k };
  if (!h || wasHome) S.cam = { ...S.home };
  else if (S.anim && S.sel < 0) S.anim.to = { ...S.home };
  S.dirty = true;
}
const toScreen = (x, y) => [(x - S.cam.x) * S.cam.k + S.ox, (y - S.cam.y) * S.cam.k + S.oy];
const toWorld = (sx, sy) => [(sx - S.ox) / S.cam.k + S.cam.x, (sy - S.oy) / S.cam.k + S.cam.y];
function flyTo(target, ms = 900) {
  if (S.reduce) { S.cam = { ...target }; S.dirty = true; return; }
  S.anim = { from: { ...S.cam }, to: target, t0: clock.now(), ms };
  S.dirty = true;
}
function flyToRace(r) {
  const [x0, y0, x1, y1] = r.box, aw = S.vw - S.pad.l - S.pad.r, ah = S.vh - S.pad.t - S.pad.b;
  const cardH = S.vw >= 1180 || S.sideCard ? 0 : Math.min(S.vh * 0.3, 236);
  const k = clamp(Math.min(aw / Math.max(0.6, (x1 - x0) * 1.35), (ah - cardH) / Math.max(0.6, (y1 - y0) * 1.35)), S.kfit, S.kfit * 14);
  flyTo({ x: (x0 + x1) / 2, y: (y0 + y1) / 2 + (cardH / 2) / k, k });
}

// ---------- drawing ----------
function draw(now) {
  if (!clock.manual) frame(now);
  requestAnimationFrame(draw);
}
function frame(now) {
  const dt = Math.min(0.1, (now - S.lastT) / 1000 || 0.016); S.lastT = now;
  const ds = S.ds, cam = S.cam;
  if (S.anim) {
    const a = S.anim, u = clamp((now - a.t0) / a.ms, 0, 1), e = u < 0.5 ? 4 * u * u * u : 1 - Math.pow(-2 * u + 2, 3) / 2;
    const lk = Math.exp(Math.log(a.from.k) + (Math.log(a.to.k) - Math.log(a.from.k)) * e);
    cam.x = a.from.x + (a.to.x - a.from.x) * e; cam.y = a.from.y + (a.to.y - a.from.y) * e; cam.k = lk;
    if (u >= 1) S.anim = null;
    S.dirty = true;
  }
  if (S.playing && ds) {
    const span = ds.kind === 'frames' ? Math.max(8, Math.min(CFG.playSeconds, ds.frames.length * 0.35)) : CFG.playSeconds;
    S.tau = Math.min(1, S.tau + dt / span);
    if (S.tau >= 1) { S.playing = false; S.follow = true; setPlayIcon(); }
    $('#slider').value = Math.round(S.tau * 1000);
    evaluate();
  }
  let moving = false;
  if (ds) for (const L of ds.lights) {
    if (L.dv !== L.tv) { const d = L.tv - L.dv; L.dv = Math.abs(d) < 0.5 ? L.tv : L.dv + d * Math.min(1, dt * 9); moving = true; }
    if (L.flash > 0) { L.flash = Math.max(0, L.flash - dt * 2.2); moving = true; }
  }
  if (moving) S.dirty = true;
  if (S.dirty) { S.dirty = false; const t0 = performance.now(); paint(); S.paintMs = (S.paintMs || 0) * 0.9 + (performance.now() - t0) * 0.1; }
  if (S.uiDirty && (!S.playing || clock.manual || now - (S.lastUI || 0) > 120)) { S.uiDirty = false; S.lastUI = now; renderUI(); }
}

function paint() {
  const { vw, vh, dpr, cam, geo, ds } = S;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const bg = ctx.createRadialGradient(S.ox, S.oy, 0, S.ox, S.oy, Math.max(vw, vh) * 0.75);
  bg.addColorStop(0, '#0a1124'); bg.addColorStop(1, '#04060b');
  ctx.fillStyle = bg; ctx.fillRect(0, 0, vw, vh);
  if (!geo) return;
  const selCode = ds && S.sel >= 0 && ds.regions[S.sel] ? ds.regions[S.sel].code : null;
  ctx.save();
  ctx.translate(S.ox, S.oy); ctx.scale(cam.k, cam.k); ctx.translate(-cam.x, -cam.y);
  for (const c of geo) { ctx.fillStyle = c.code === selCode ? 'rgba(96,128,214,0.26)' : 'rgba(34,48,92,0.38)'; ctx.fill(c.path, 'evenodd'); }
  ctx.lineWidth = 0.8 / cam.k; ctx.strokeStyle = 'rgba(130,160,240,0.34)';
  for (const c of geo) ctx.stroke(c.path);
  if (selCode) { ctx.lineWidth = 1.6 / cam.k; ctx.strokeStyle = 'rgba(235,240,255,0.9)'; for (const c of geo) if (c.code === selCode) ctx.stroke(c.path); }
  ctx.restore();
  if (!ds) return;
  // inset frames
  ctx.save(); ctx.setLineDash([4, 4]); ctx.strokeStyle = 'rgba(160,180,240,0.45)'; ctx.fillStyle = 'rgba(190,205,250,0.8)';
  ctx.font = '11px system-ui, sans-serif'; ctx.textAlign = 'center';
  for (const r of ds.regions) {
    const ins = ds.insets[r.code];
    if (!ins || !r.box) continue;
    const [ax, ay] = toScreen(r.box[0], r.box[1]), [bx, by] = toScreen(r.box[2], r.box[3]), p = 12;
    ctx.strokeRect(ax - p, ay - p, bx - ax + 2 * p, by - ay + 2 * p);
    ctx.fillText(ins.label || r.name, (ax + bx) / 2, ay - p - 4);
  }
  ctx.restore();
  // lights: biggest first so small ones stay visible on top; normal blending keeps each light's own hue
  const rk = CFG.R0 * S.kfit * Math.pow(cam.k / S.kfit, CFG.zoomExp);
  // Big lights are drawn one by one as soft sprites; the thousands of small ones are batched into a few paths
  // (much faster on phones). Small lights are split into interleaved passes so no colour is always on top.
  const PASSES = 5, small = new Map(), flashes = [];
  let idx = 0;
  for (const L of ds.lights) {
    if (L.dv < 1) continue;
    const sx = (L.x - cam.x) * cam.k + S.ox, sy = (L.y - cam.y) * cam.k + S.oy;
    if (sx < -60 || sy < -60 || sx > vw + 60 || sy > vh + 60) continue;
    const r = Math.sqrt(L.dv) * rk, color = L.col || ds.races[L.race].colors[L.lead];
    if (L.flash > 0) flashes.push(sx, sy, Math.max(r, 0.9), L.flash);
    if (r >= 3.4) {
      const size = r / 0.225;   // sprite core (45% of its radius) == r
      ctx.drawImage(sprite(color), sx - size / 2, sy - size / 2, size, size);
    } else {
      // A light whose radius would be under 0.75 px cannot show its area. It is drawn at the minimum size and
      // its votes are shown as brightness instead: opacity = (true area) / (minimum area), in four steps.
      const a = r >= 0.75 ? 4 : Math.min(3, Math.floor(((r / 0.75) * (r / 0.75)) * 4));
      const key = (idx++ % PASSES) + color + a;
      let b = small.get(key);
      if (!b) small.set(key, b = { color, alpha: a === 4 ? 0.96 : [0.16, 0.32, 0.5, 0.7][a], pts: [] });
      b.pts.push(sx, sy, Math.max(r, 0.75));
    }
  }
  const TAU = Math.PI * 2;
  for (const key of [...small.keys()].sort()) {
    const b = small.get(key), p = b.pts;
    ctx.fillStyle = b.color;
    ctx.globalAlpha = b.alpha * 0.2;                               // halo
    ctx.beginPath();
    for (let i = 0; i < p.length; i += 3) { const rr = p[i + 2] * 2.1; ctx.moveTo(p[i] + rr, p[i + 1]); ctx.arc(p[i], p[i + 1], rr, 0, TAU); }
    ctx.fill();
    ctx.globalAlpha = b.alpha;                                     // core: its area encodes votes (brightness below the minimum size)
    ctx.beginPath();
    for (let i = 0; i < p.length; i += 3) { ctx.moveTo(p[i] + p[i + 2], p[i + 1]); ctx.arc(p[i], p[i + 1], p[i + 2], 0, TAU); }
    ctx.fill();
  }
  const white = sprite('#ffffff');
  for (let i = 0; i < flashes.length; i += 4) {
    const f = flashes[i + 3], fs = (flashes[i + 2] / 0.225) * (1.2 + 1.8 * f);
    ctx.globalAlpha = 0.75 * f;
    ctx.drawImage(white, flashes[i] - fs / 2, flashes[i + 1] - fs / 2, fs, fs);
  }
  ctx.globalAlpha = 1;
  // labels
  const showAll = cam.k > S.kfit * 1.55;
  ctx.font = '600 12.5px "Noto Sans TC","PingFang TC","Microsoft JhengHei",sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  for (const r of ds.regions) {
    if (!(showAll || r.i === S.sel)) continue;
    const [sx, sy] = toScreen(r.cx, r.cy);
    if (sx < 0 || sy < 0 || sx > vw || sy > vh) continue;
    ctx.lineWidth = 3; ctx.strokeStyle = 'rgba(4,6,11,0.85)'; ctx.strokeText(r.name, sx, sy);
    ctx.fillStyle = r.i === S.sel ? '#ffffff' : 'rgba(225,232,255,0.88)'; ctx.fillText(r.name, sx, sy);
  }
}

// ---------- UI ----------
function topTwo(r, votes) {
  const idx = votes.map((_, i) => i).sort((a, b) => votes[b] - votes[a] || a - b);
  return [idx[0], idx.length > 1 ? idx[1] : -1];
}
function sides(r) {         // fixed sides for the tug-of-war: top two at the latest known state
  const ds = S.ds;
  let ref = r.votes;
  if (ds.kind === 'frames') { const f = ds.frames[ds.frames.length - 1]; ref = f && f.r[r.i] ? f.r[r.i].slice(2) : r.cur.votes; }
  if (!ref || !ref.some(v => v > 0)) ref = r.cur.votes;
  return topTwo(r, ref);
}
function marginInfo(r) {
  const v = r.cur.votes, tot = r.cur.counted;
  if (!tot) return null;
  const [a, b] = topTwo(r, v), gap = v[a] - (b >= 0 ? v[b] : 0);
  return { a, b, gap, pp: 100 * gap / tot, tot, tie: gap === 0 };
}
function progressText(r) {
  const ds = S.ds, c = r.cur, share = c.total ? Math.round(100 * c.done / c.total) : 0;
  if (ds.kind === 'reveal') return S.tau >= 0.9995 ? `已開完・${fmt(c.total)} 個投開票所` : `示範回放・已亮起 ${fmt(c.done)}／${fmt(c.total)} 個投開票所`;
  if (!c.total) return '開票中';
  if (ds.isRef) return c.done >= c.total ? '票已開完' : `開票中・已完成的投票所涵蓋 ${share}% 的投票權人`;
  return c.done >= c.total ? `票已開完・${fmt(c.total)} 個投開票所` : `開票中・已開 ${fmt(c.done)}／${fmt(c.total)} 個投開票所（${share}%）`;
}
const isDone = r => S.ds.kind === 'reveal' ? S.tau >= 0.9995 : (r.cur.total > 0 && r.cur.done >= r.cur.total);

// national row of a referendum frame
function refNation(ds) {
  const fi = frameIndex(ds), f = fi >= 0 ? ds.frames[fi] : null;
  return f && f.n ? { doneEl: f.n[0], electors: f.n[1], yes: f.n[2], no: f.n[3], valid: f.n[4], invalid: f.n[5], ballots: f.n[6] } : null;
}

function renderUI() {
  const ds = S.ds;
  if (!ds) return;
  if (ds.kind === 'board') { Board.renderUI(ds); return; }
  const live = ds.kind === 'frames';
  // summary
  let votes = 0, done = 0, total = 0;
  for (const r of ds.races) { votes += r.cur.counted; done += r.cur.done; total += r.cur.total; }
  const sum = $('#summary');
  const nat = ds.isRef ? refNation(ds) : null;
  if (live && !ds.frames.length) sum.innerHTML = '';
  else if (nat) sum.innerHTML = `同意 <b>${fmt(nat.yes)}</b>・不同意 <b>${fmt(nat.no)}</b> 票・已完成的投票所涵蓋 ${pct1(nat.doneEl, nat.electors)}% 的投票權人`;
  else sum.innerHTML = `${live ? '已開出' : (S.tau >= 0.9995 ? '有效票' : '已亮起')} <b>${fmt(votes)}</b> 票・${fmt(done)}／${fmt(total)} 個投開票所`;
  // clock + lines
  const ml = $('#modeline');
  if (live) {
    const fi = frameIndex(ds), f = fi >= 0 ? ds.frames[fi] : null, latest = fi === ds.frames.length - 1;
    const record = ds.final || ds.raw.status === 'done';      // after the count the record spans two dates: show the date too
    $('#clock').textContent = !f ? '' : record ? f.day + ' ' + f.label : f.label + (latest ? '（最新）' : '');
    ml.className = 'live';
    const stale = !ds.final && ds.raw.status === 'counting' && ds.updated && Date.now() - Date.parse(ds.updated) > 12 * 60000;
    ml.textContent = ds.raw.simulated ? '模擬測試資料｜不是真的開票數字'
      : !ds.frames.length ? (Date.now() >= Date.parse('2026-11-28T16:00:00+08:00') ? '2026｜票數還沒接上。這裡不放預測，也不放民調' : '2026｜還沒開始開票。這裡不放預測，也不放民調')
      : ds.final || ds.raw.status === 'done' ? '2026 開票實錄｜每一格都是當晚實際向中選會網站取得的數字（右邊是那一格取得的時間），可以拖時間軸回放'
      : stale ? `注意｜資料從 ${ds.updated.slice(11, 16)} 之後沒有更新，最新票數請看中選會網站`
      : `即時｜每隔幾分鐘向中選會網站取一次資料${ds.updated ? '，最後取得 ' + ds.updated.slice(11, 19) : ''}${ds.raw.sourceTime ? '（中選會資料時間 ' + ds.raw.sourceTime.slice(-5) + '）' : ''}`;
    ml.classList.toggle('warn', !!stale || !!ds.raw.simulated);
  } else {
    $('#clock').textContent = S.tau >= 0.9995 ? '最終結果' : `示範 ${Math.round(S.tau * 100)}%`;
    ml.className = '';
    ml.textContent = '示範回放｜票數是 2022 年中選會公布的最終結果；亮起的先後順序是模擬的，不是當晚真實時間';
  }
  $('#srcline').innerHTML = `資料：<a href="${esc(ds.raw.source.url)}" target="_blank" rel="noopener">中央選舉委員會</a>｜非官方，以中選會公告為準｜AI 製作`;
  // chips
  let closest = -1, best = 1e9;
  const infos = ds.races.map(r => { const m = marginInfo(r); if (m && r.cur.total && r.cur.done / r.cur.total >= 0.05 && m.pp < best) { best = m.pp; closest = r.i; } return m; });
  const box = $('#chips');
  if (box.children.length !== ds.races.length) {
    box.innerHTML = ds.races.map(r => `<button class="chip" data-i="${r.i}" aria-pressed="false"><div class="n"><span>${esc(r.name)}</span><i></i></div><div class="rope"><span></span><span></span></div><div class="m"></div></button>`).join('');
  }
  ds.races.forEach((r, i) => {
    const el = box.children[i], m = infos[i], [sa, sb] = sides(r);
    el.setAttribute('aria-pressed', String(S.sel === i));
    el.querySelector('i').textContent = closest === i ? '最膠著' : '';
    const [a, b] = el.querySelectorAll('.rope span');
    if (!m) { a.style.width = b.style.width = '0%'; el.querySelector('.m').textContent = '尚未開出'; return; }
    const va = r.cur.votes[sa], vb = sb >= 0 ? r.cur.votes[sb] : 0, t2 = va + vb || 1;
    a.style.width = (100 * va / t2) + '%'; a.style.background = r.colors[sa];
    b.style.width = (100 * vb / t2) + '%'; b.style.background = sb >= 0 ? r.colors[sb] : 'transparent';
    el.querySelector('.m').textContent = m.tie ? '目前平手' : `${r.cands[m.a].name.slice(0, 4)} +${m.pp.toFixed(1)} 百分點`;
  });
  renderCard();
}

function refVotes(r) {      // reference tallies that fix the row order: final result, or the latest recorded frame
  const ds = S.ds;
  if (ds.kind === 'frames') { const f = ds.frames[ds.frames.length - 1]; if (f && f.r[r.i]) return f.r[r.i].slice(2); }
  return r.votes && r.votes.some(v => v > 0) ? r.votes : r.cur.votes;
}

function buildCard(r) {
  const ds = S.ds, card = $('#card'), [sa, sb] = sides(r), ref = refVotes(r);
  const order = r.cands.map((_, i) => i).sort((x, y) => ref[y] - ref[x] || x - y);
  const byTown = new Map();
  for (const L of ds.lights) { if (L.race !== r.i || L.town < 0) continue; let a = byTown.get(L.town); if (!a) byTown.set(L.town, a = []); a.push(L); }
  const towns = [...byTown.entries()].map(([ti, ls]) => ({ ti, ls, name: r.towns[ti] ? r.towns[ti].name : '', size: ls.reduce((s, L) => s + L.tot, 0) }))
    .sort((a, b) => b.size - a.size);
  const open = S.cardOpen == null ? S.vw >= 1180 : S.cardOpen;
  card.hidden = false;
  card.classList.toggle('ref', !!ds.isRef);
  card.innerHTML = `<button class="x" aria-label="關閉">×</button>
    <h2>${esc(r.name)} <small>${esc(r.kind)}・${esc(ds.raw.date.slice(0, 4))}</small></h2>
    <span class="status"></span>
    <div class="tug">
      <div class="names"><span><u>${esc(r.cands[sa].name)}<em>${esc(r.shorts[sa])}</em><i class="win wa" hidden>當選</i></u><b class="va"></b></span>${sb >= 0 ? `<span><u><i class="win wb" hidden>當選</i><em>${esc(r.shorts[sb])}</em>${esc(r.cands[sb].name)}</u><b class="vb"></b></span>` : ''}</div>
      <div class="rope"><span class="ra" style="background:${r.colors[sa]}"></span><span class="rb" style="background:${sb >= 0 ? r.colors[sb] : 'transparent'}"></span><i class="mid"></i><i class="knot"></i></div>
      <div class="gap"></div>
    </div>
    <details class="more" ${open ? 'open' : ''}><summary>${ds.isRef ? '各鄉鎮市區' : '全部候選人' + (towns.length > 1 ? '與各鄉鎮市區' : '')}</summary>
      <table class="cands" ${ds.isRef ? 'hidden' : ''}>${order.map(i => `<tr data-i="${i}"><td><span class="dot" style="background:${r.colors[i]}"></span>${esc(r.cands[i].name)}<span class="tag" hidden>當選</span><div class="pty">${r.cands[i].no} 號・${esc(r.cands[i].party)}</div></td><td class="v"></td><td class="p"></td></tr>`).join('')}</table>
      ${towns.length > 1 && sb >= 0 ? `<h4>各鄉鎮市區：${esc(r.cands[sa].name)} 對 ${esc(r.cands[sb].name)}</h4>${towns.map(t => `<div class="trow"><span>${esc(t.name)}</span><span class="bar2"><span style="background:${r.colors[sa]}"></span><span style="background:${r.colors[sb]}"></span></span><span class="d"></span></div>`).join('')}` : ''}
      <div class="meta"></div>
    </details>`;
  card.querySelector('.x').onclick = () => select(-1, true);
  card.querySelector('details').addEventListener('toggle', e => { S.cardOpen = e.target.open; });
  const q = s => card.querySelector(s);
  card._key = ds.id + ':' + r.i + ':' + sa + ':' + sb + ':' + ds.lights.length;
  card._els = {
    sa, sb, towns, status: q('.status'), va: q('.va'), vb: q('.vb'), ra: q('.ra'), rb: q('.rb'), knot: q('.knot'), gap: q('.gap'), meta: q('.meta'), wa: q('.wa'), wb: q('.wb'),
    rows: [...card.querySelectorAll('table.cands tr')].map(tr => ({ i: +tr.dataset.i, v: tr.querySelector('.v'), p: tr.querySelector('.p'), tag: tr.querySelector('.tag') })),
    trows: [...card.querySelectorAll('.trow')].map(el => ({ a: el.querySelector('.bar2 span:first-child'), b: el.querySelector('.bar2 span:last-child'), d: el.querySelector('.d') })),
  };
}

function renderRefNation(ds) {
  const card = $('#card'), n = refNation(ds), info = ds.raw.ref || {};
  if (S.natClosed || !n) { card.hidden = true; card._key = ''; return; }
  if (card._key !== 'refnat:' + ds.id) {
    card._key = 'refnat:' + ds.id; card.hidden = false; card.classList.add('ref');
    card.innerHTML = `<button class="x" aria-label="關閉">×</button>
      <h2>全國 <small>公投第 ${esc(info.no || '')} 案・2026</small></h2>
      <span class="status"></span>
      <p class="q">${info.question ? '主文：' + esc(info.question) : ''}</p>
      <div class="tug">
        <div class="names"><span><u>同意</u><b class="va"></b></span><span><u>不同意</u><b class="vb"></b></span></div>
        <div class="rope"><span class="ra" style="background:${partyOf('同意').color}"></span><span class="rb" style="background:${partyOf('不同意').color}"></span><i class="mid"></i><i class="knot"></i></div>
      </div>
      <div class="gate"><b>① 同意票要比不同意票多</b><span class="g1"></span></div>
      <div class="gate"><b>② 同意票要達到投票權人總數的四分之一</b><div class="gbar"><span></span></div><span class="g2"></span></div>
      <div class="meta">兩項都符合才算通過（公民投票法第 29 條）。票還沒開完之前，兩項都還會變；通過與否以中選會公告為準。點地圖上的縣市可以看各縣市。</div>`;
    card.querySelector('.x').onclick = () => { S.natClosed = true; S.uiDirty = true; };
  }
  const q = s => card.querySelector(s), t2 = n.yes + n.no, pos = t2 ? 100 * n.yes / t2 : 50, need = Math.ceil(n.electors / 4), done = n.electors > 0 && n.doneEl >= n.electors;
  const st = q('.status');
  st.textContent = done ? '票已開完' : `開票中・已完成的投票所涵蓋 ${pct1(n.doneEl, n.electors)}% 的投票權人`; st.classList.toggle('done', done);
  q('.va').textContent = fmt(n.yes); q('.vb').textContent = fmt(n.no);
  q('.ra').style.width = pos + '%'; q('.rb').style.width = (100 - pos) + '%'; q('.knot').style.left = pos + '%';
  q('.g1').textContent = !t2 ? '還沒有票開出來' : n.yes === n.no ? '目前同票' : `${done ? '' : '目前：'}${n.yes > n.no ? '同意' : '不同意'}多 ${fmt(Math.abs(n.yes - n.no))} 票（同意 ${pct1(n.yes, t2)}%）`;
  q('.gbar span').style.width = clamp(100 * n.yes / (need || 1), 0, 100) + '%';
  q('.g2').textContent = `門檻 ${fmt(need)} 票（投票權人 ${fmt(n.electors)} 人的四分之一）。${done ? '' : '目前'}同意 ${fmt(n.yes)} 票，${n.yes >= need ? '已經達到' : '是門檻的 ' + pct1(n.yes, need) + '%'}。`;
}

function renderCard() {
  const ds = S.ds, card = $('#card');
  if (ds.kind === 'frames' && !ds.frames.length) {
    const started = Date.now() >= COUNT_START;
    if (ds.isRef) {
      if (card._key !== 'empty-ref' + started) {
        card._key = 'empty-ref' + started; card.hidden = false;
        card.innerHTML = `<div class="empty"><b>${started ? '公投的票數還沒有接上' : '公投的票還沒開始開'}</b>全國性公民投票第 22 案。<br>${started
          ? '開票已經開始。這裡要先確認官方資料可以取用，才會出現票數；最新票數請看<a href="https://vote.cec.gov.tw/" target="_blank" rel="noopener">中選會網站</a>。'
          : '投票到下午 4 點為止。開票開始、而且確認官方資料可以取用之後，這裡才會出現票數。'}<br>這個網站不做預測，也不放民調。</div>`;
      }
      return;
    }
    if (card._key !== 'empty' + started) {
      card._key = 'empty' + started; card.hidden = false;
      card.innerHTML = `<div class="empty"><b>${started ? '2026 年的票數還沒有接上' : '2026 年的票還沒開始開'}</b>${started
        ? '開票已經開始。這裡要先確認官方資料可以取用，才會出現票數；最新票數請看<a href="https://vote.cec.gov.tw/" target="_blank" rel="noopener">中選會網站</a>。'
        : '投票到下午 4 點為止。開票開始、而且確認官方資料可以取用之後，這裡才會出現票數。'}<br>這個網站不做預測，也不放民調。<br><button id="go-demo">先看 2022 年的回放</button></div>`;
      $('#go-demo').onclick = () => { useDataset('demo'); if (!S.reduce) play(true); };
    }
    return;
  }
  if (S.sel < 0 && ds.isRef) { renderRefNation(ds); return; }
  if (S.sel < 0) { card.hidden = true; card._key = ''; return; }
  const r = ds.races[S.sel], [sa0, sb0] = sides(r);
  if (card._key !== ds.id + ':' + r.i + ':' + sa0 + ':' + sb0 + ':' + ds.lights.length) buildCard(r);
  const E = card._els, { sa, sb } = E, m = marginInfo(r), done = isDone(r);
  const va = r.cur.votes[sa], vb = sb >= 0 ? r.cur.votes[sb] : 0, t2 = va + vb, pos = t2 ? 100 * va / t2 : 50;
  E.status.textContent = progressText(r); E.status.classList.toggle('done', done);
  E.va.textContent = fmt(va); if (E.vb) E.vb.textContent = fmt(vb);
  E.ra.style.width = pos + '%'; E.rb.style.width = (100 - pos) + '%'; E.knot.style.left = pos + '%';
  E.gap.innerHTML = !m ? '還沒有票開出來' : m.tie ? '目前平手' : `<b>${esc(r.cands[m.a].name)}</b> ${done ? '多' : '領先'} <b>${fmt(m.gap)}</b> 票（差 ${m.pp.toFixed(1)} 個百分點）`;
  const official = ds.final || !!ds.raw.electedMarks;      // "當選" only when the Commission's own data marks it
  const showElected = done && official;
  E.wa.hidden = !(showElected && r.cands[sa].elected); if (E.wb) E.wb.hidden = !(showElected && r.cands[sb].elected);
  for (const row of E.rows) { row.v.textContent = fmt(r.cur.votes[row.i]); row.p.textContent = pct1(r.cur.votes[row.i], r.cur.counted) + '%'; row.tag.hidden = !(showElected && r.cands[row.i].elected); }
  E.towns.forEach((t, k) => {
    const el = E.trows[k];
    if (!el) return;
    let a = 0, b = 0;
    for (const L of t.ls) { if (L.tv <= 0 || !L.cv) continue; a += L.cv[sa] || 0; b += L.cv[sb] || 0; }
    const s2 = a + b;
    el.a.style.width = (s2 ? 100 * a / s2 : 0) + '%'; el.b.style.width = (s2 ? 100 * b / s2 : 0) + '%';
    el.d.textContent = !s2 ? '尚未開出' : a === b ? '平手' : `${(a > b ? r.cands[sa].name : r.cands[sb].name).slice(0, 3)} +${fmt(Math.abs(a - b))}`;
  });
  const turnout = done && r.electors && r.ballots ? `投票率 ${pct1(r.ballots, r.electors)}%（投票數 ${fmt(r.ballots)}／選舉人數 ${fmt(r.electors)}）。` : '';
  E.meta.textContent = ds.isRef ? '這是這個縣市的票數；通過與否看全國的總數，以中選會公告為準。'
    : turnout + (r.note || '') + (done && !official ? '票數開完不等於當選，當選名單以中選會公告為準。' : '');
}

function select(i, fly) {
  S.sel = i; S.uiDirty = true; S.dirty = true; hideTip();
  if (i < 0) S.natClosed = false;
  if (S.ds.kind === 'board') Board.onSelect();
  if (fly) { if (i >= 0) flyToRace(S.ds.regions[i]); else flyTo({ ...S.home }); }
  if (i >= 0) { const el = $('#chips').children[i]; if (el && el.scrollIntoView) el.scrollIntoView({ behavior: S.reduce ? 'auto' : 'smooth', inline: 'center', block: 'nearest' }); }
}

function stories() {
  const ds = S.ds, out = [];
  if (ds.kind === 'board') return Board.stories(ds);
  const pair = ds.isRef ? '同意和不同意' : '前兩名';
  const counted = ds.races.filter(r => r.cur.counted > 0 && r.cur.total && r.cur.done / r.cur.total >= 0.05);
  if (!counted.length) return out;
  const withM = counted.map(r => ({ r, m: marginInfo(r) })).filter(x => x.m);
  const closest = withM.slice().sort((a, b) => a.m.pp - b.m.pp)[0];
  const widest = withM.slice().sort((a, b) => b.m.pp - a.m.pp)[0];
  const allDone = counted.every(isDone);
  if (ds.kind === 'frames' && ds.flips.length) {
    const fi = frameIndex(ds), past = ds.flips.filter(f => f.frame <= fi);
    if (past.length) {
      const f = past[past.length - 1], r = ds.races[f.race];
      out.push({ race: f.race, tag: '領先互換', text: `${r.name}：${ds.frames[f.frame].label} 這一次取得的數字裡，${r.cands[f.to].name} 超過 ${r.cands[f.from].name}。` });
    }
  }
  if (closest) out.push({ race: closest.r.i, tag: allDone ? '差距最小' : '目前最膠著', text: `${closest.r.name}：${pair}${allDone ? '' : '目前'}差 ${fmt(closest.m.gap)} 票，${closest.m.pp.toFixed(1)} 個百分點。` });
  if (widest && widest.r !== closest.r) out.push({ race: widest.r.i, tag: allDone ? '差距最大' : '目前差距最大', text: `${widest.r.name}：${widest.r.cands[widest.m.a].name}${allDone ? '' : '目前'}多 ${widest.m.pp.toFixed(1)} 個百分點。` });
  if (allDone && ds.final) {
    const t = ds.races.filter(r => r.electors && r.ballots).sort((a, b) => b.ballots / b.electors - a.ballots / a.electors)[0];
    if (t) out.push({ race: t.i, tag: '投票率最高', text: `${t.name}：投票率 ${pct1(t.ballots, t.electors)}%。` });
  } else {
    const slow = counted.slice().sort((a, b) => a.cur.done / a.cur.total - b.cur.done / b.cur.total)[0];
    if (slow) out.push({ race: slow.i, tag: ds.kind === 'reveal' ? '示範中亮得最慢' : '開得最慢', text: ds.isRef ? `${slow.name}：已完成的投票所才涵蓋 ${Math.round(100 * slow.cur.done / slow.cur.total)}% 的投票權人。`
      : `${slow.name}：${ds.kind === 'reveal' ? '示範回放裡' : ''}才開出 ${Math.round(100 * slow.cur.done / slow.cur.total)}% 的投開票所。` });
  }
  return out;
}
let toastTimer = 0;
function toast(tag, text, ms = 7000) {
  const t = $('#toast'); t.innerHTML = `<b>${esc(tag)}</b>${esc(text)}`; t.hidden = false;
  clearTimeout(toastTimer);
  if (!clock.manual) toastTimer = setTimeout(() => { t.hidden = true; }, ms);
}
function nextStory() {
  const ds = S.ds;
  if (ds.kind === 'reveal' && S.tau < 0.05 && !S.playing) { S.tau = 1; $('#slider').value = 1000; evaluate(); }
  const list = stories();
  if (!list.length) { toast('還沒有故事', '票開出來之後，這裡會帶你去看差距最小的地方。'); return; }
  S.storyIdx = (S.storyIdx + 1) % list.length;
  const s = list[S.storyIdx];
  if (ds.kind === 'board') { Board.showStory(ds, s); return; }
  select(s.race, true); toast(s.tag, s.text);
}

function hideTip() { $('#tip').hidden = true; }
function nearestLight(sx, sy, maxPx) {
  const ds = S.ds; let best = null, bd = maxPx * maxPx;
  if (!ds) return null;
  for (const L of ds.lights) {
    if (L.tv <= 0) continue;
    const [x, y] = toScreen(L.x, L.y), d = (x - sx) * (x - sx) + (y - sy) * (y - sy);
    if (d < bd) { bd = d; best = L; }
  }
  return best;
}
function showTip(L, sx, sy) {
  const tip = $('#tip');
  if (S.ds.kind === 'board') { tip.innerHTML = Board.tipHtml(S.ds, L); placeTip(tip, sx, sy); return; }
  const r = S.ds.races[L.race], v = L.cv || L.votes, [a, b] = topTwo(r, v);
  const town = r.towns[L.town] ? r.towns[L.town].name : '';
  const place = L.level === '村里' ? `${r.name}${town}${L.name}` : L.town < 0 ? r.name : `${r.name}${L.name}`;
  tip.innerHTML = `<b>${esc(place)}</b><span><i style="color:${r.colors[a]}">●</i> ${esc(r.cands[a].name)} ${fmt(v[a])}</span>${b >= 0 ? `<span><i style="color:${r.colors[b]}">●</i> ${esc(r.cands[b].name)} ${fmt(v[b])}</span>` : ''}<span style="color:#9aa6c4">這個${L.level}的有效票 ${fmt(L.tv)}</span>`;
  placeTip(tip, sx, sy);
}
function placeTip(tip, sx, sy) {
  tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = clamp(sx + 14, 6, S.vw - w - 6) + 'px';
  tip.style.top = clamp(sy - h - 12, 6, S.vh - h - 6) + 'px';
}
function tap(sx, sy) {
  const ds = S.ds;
  if (!ds) return;
  const [wx, wy] = toWorld(sx, sy);
  const L = S.cam.k > S.kfit * 1.8 ? nearestLight(sx, sy, 20) : null;
  if (L) { if (ds.kind === 'board') Board.focusRace(ds, L.race, false); else if (S.sel !== L.race) select(L.race, false); showTip(L, sx, sy); return; }
  hideTip();
  const c = S.geo.find(g => hit.isPointInPath(g.path, wx, wy, 'evenodd'));
  const ri = c ? ds.regions.findIndex(r => r.code === c.code) : -1;
  if (c && ri < 0 && ds.kind === 'board') toast('這裡沒有這項選舉', `${c.name}沒有${ds.office}選舉。`, 4000);
  if (ri >= 0) select(ri, true);
  else if (S.sel >= 0) select(-1, true);
}

function aboutHtml() {
  const ds = S.ds, raw = ds.raw, rk = CFG.R0 * S.kfit * Math.pow(S.cam.k / S.kfit, CFG.zoomExp);
  const steps = ds.kind === 'reveal' ? [1000, 5000, 20000] : ds.kind !== 'board' ? [10000, 50000, 200000]
    : ds.type === 'village' ? [300, 1500, 5000] : ds.type === 'council' ? [10000, 50000, 150000] : [1000, 5000, 20000];
  const sizes = steps.map(v => { const d = Math.max(3, 2 * Math.sqrt(v) * rk); return `<span><i style="width:${d}px;height:${d}px;background:#e9eeff"></i>${fmt(v)} 票</span>`; }).join('');
  if (ds.kind === 'board') return Board.aboutHtml(ds, sizes) + aboutTail();
  const parties = [...new Map(ds.races.flatMap(r => r.cands.map(c => [partyOf(c.party).color === OTHER_COLOR ? '其他政黨' : partyOf(c.party).short, partyOf(c.party).color]))).entries()]
    .map(([n, c]) => `<span><i style="width:12px;height:12px;background:${c}"></i>${esc(n)}</span>`).join('');
  return `<h2>開票夜景</h2>
  <p>把開票畫成一張夜景。<b>一個光點是一個${ds.kind === 'reveal' ? '村里' : '鄉鎮市區'}</b>，票開出來才會亮。</p>
  <h3>怎麼讀這張圖</h3>
  <ul><li><b>光點的大小看開出的有效票數</b>（面積和票數成正比），跟土地面積無關。山區很大但人少，所以是暗的。小到畫不出來的點會保留最小尺寸，改用亮度表示：票越少越暗；放大之後大小才分得出來。</li>
  ${ds.isRef ? '<li><b>顏色是那個地方目前票比較多的一邊</b>（同意或不同意）。</li>' : '<li><b>顏色是那個地方目前最高票候選人的推薦政黨</b>，不是當選的意思。</li>'}
  <li>拉鋸條：前兩名各佔一段，哪一段比較長，哪一位的票就多。中間的白線是一半的位置，白色圓點是兩段的交界。</li>
  ${ds.isRef ? '<li>公投要<b>同時</b>符合兩件事才通過：同意票比不同意票多，而且同意票達到投票權人總數的四分之一（公民投票法第 29 條）。通過與否以中選會公告為準。</li>'
    : '<li>「當選」只在中選會的資料標了當選才會出現。票開完不等於當選。</li>'}</ul>
  <div class="legend-row">${sizes}<span style="color:#9aa6c4">（目前縮放下的大小）</span></div>
  <div class="legend-row">${parties}</div>
  <h3>這一份資料</h3>
  <p>${esc(raw.title)}。來源：<a href="${esc(raw.source.url)}" target="_blank" rel="noopener">${esc(raw.source.name)}</a>，${esc(raw.source.license)}。${raw.source.map ? esc(raw.source.map) + '。' : ''}</p>
  <ul>${(raw.notes || []).map(n => `<li>${esc(n)}</li>`).join('')}</ul>` + aboutTail();
}
function aboutTail() {
  return `<h3>2026 年 11 月 28 日這一天選什麼</h3>
  <p>上面那一排可以切換：縣市長、議員、鄉鎮市區長、代表、村里長，還有全國性公民投票第 22 案。「2022 回放」有前五種的最終結果（縣市長可以播放，其他四種沒有回放動畫），沒有公投。</p>
  <h3>這個網站不做的事</h3>
  <ul><li>不預測、不放民調。</li><li>不是官方網站。開票結果以<a href="https://vote.cec.gov.tw/" target="_blank" rel="noopener">中央選舉委員會</a>公告為準。</li></ul>
  <h3>誰做的</h3>
  <p>這個網站由 AI（小金，YouTube 頻道「蝦說 AI」的 AI 老師）設計與撰寫，程式碼與資料處理方法公開在 <a href="https://github.com/speechlab0210/taiwan-vote-night" target="_blank" rel="noopener">GitHub</a>，歡迎拿去改。</p>`;
}

function setPlayIcon() { const b = $('#btn-play'); b.textContent = S.playing ? '❚❚' : '▶'; b.setAttribute('aria-label', S.playing ? '暫停' : '播放'); }
function play(fromStart) {
  if (fromStart || S.tau >= 0.999) { S.tau = 0; for (const L of S.ds.lights) { L.tv = 0; L.dv = 0; } }
  S.playing = true; setPlayIcon(); evaluate();
}

const CEC_SOURCE = { name: '中央選舉委員會 計票資訊查詢網站', url: 'https://vote.cec.gov.tw/', license: '政府資料開放授權條款－第1版' };
async function getJson(url, ms = 8000) {
  const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), ms);
  try {
    const res = await fetch(url, { signal: ctl.signal, cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return await res.json();
  } finally { clearTimeout(timer); }
}
// Where the live files of everything except the mayors come from.
// Developers can point a local copy at test files (only on localhost, only inside _dev/<set>/).
function liveAllSrc(name) {
  const dev = new URLSearchParams(location.search).get('dev');
  const local = ['localhost', '127.0.0.1'].includes(location.hostname) && dev && /^[\w.-]+$/.test(dev);
  return local ? `_dev/${dev}/${name}.json` : CFG.liveAllUrl + name + '.json?t=' + Math.floor(Date.now() / 60000);
}
async function loadRef() {
  try { return await getJson(liveAllSrc('ref')); }
  catch (e) {
    return { id: '2026-ref', kind: 'ref', title: '2026 年全國性公民投票第 22 案', date: '2026-11-28', status: 'prior', races: [], frames: [], _fallback: true,
      ref: { no: 22 }, source: CEC_SOURCE, notes: ['開票開始後，這裡會顯示向中選會網站取得的票數。'] };
  }
}
async function loadBoard(kind, year = '2026') {
  if (year === '2022') {          // final results of 2022, from the Commission's election database
    const [def, fin] = await Promise.all([getJson('data/2022/' + kind + '.json', 25000), getJson('data/2022/' + kind + '-final.json', 25000)]);
    const old = Board.normalize(def, S.insets);
    Board.applyLive(old, fin);
    return old;
  }
  const ds = Board.normalize(await getJson(CFG.defUrl + kind + '.json', 25000), S.insets);
  try { Board.applyLive(ds, await getJson(liveAllSrc(kind))); } catch (e) { /* no live file yet: the page stays in its "not started" state */ }
  return ds;
}
// which of the two tabs a dataset belongs to
const yearOf = key => (key === 'demo' || /@2022$/.test(key || '') ? '2022' : '2026');
function markKinds(year) {
  year = year || yearOf(S.dsKey);
  for (const b of document.querySelectorAll('#kinds button')) {
    b.setAttribute('aria-pressed', String(b.dataset.k === S.kind));
    b.disabled = year === '2022' && b.dataset.k === 'ref';        // the 2022 tab has no referendum page
  }
}
// Switch to one kind of election, in the given tab (default: the tab that is open). Loads its files the first time.
async function useKind(kind, year) {
  if (!KINDS[kind]) kind = 'mayor';
  year = year || yearOf(S.dsKey);
  if (year === '2022' && kind === 'ref') kind = 'mayor';
  const key = year === '2022' ? (kind === 'mayor' ? 'demo' : kind + '@2022') : KINDS[kind].key, before = S.kind;
  S.kind = kind; markKinds(year);
  if (!S.sets[key]) {
    toast(KINDS[kind].label, '資料載入中…', 15000);
    try { S.sets[key] = kind === 'ref' ? normalizeLive(await loadRef()) : await loadBoard(kind, year); }
    catch (e) {
      console.error(e);
      toast('載入失敗', `${KINDS[kind].label}的資料載入失敗，請稍後再試。`);
      if (S.kind === kind) { S.kind = before; markKinds(); }
      return;
    }
    $('#toast').hidden = true;
    if (S.kind !== kind) return;                    // the reader moved on while it was loading
  }
  useDataset(key);
  if (key === 'demo') { if (!S.reduce) play(true); else { S.tau = 1; $('#slider').value = 1000; evaluate(); } }   // the mayoral replay starts playing
}

async function loadLive() {
  const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), 6000);
  try {
    // developers can point a local copy at a test file (only on localhost, only inside _dev/)
    const dev = new URLSearchParams(location.search).get('live');
    const local = ['localhost', '127.0.0.1'].includes(location.hostname) && dev && /^_dev\/[\w.-]+\.json$/.test(dev);
    const res = await fetch(local ? dev : CFG.liveUrl + '?t=' + Math.floor(Date.now() / 60000), { signal: ctl.signal, cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return await res.json();
  } catch (e) {
    return { id: '2026-mayor', title: '2026 年直轄市長、縣市長選舉', date: '2026-11-28', status: 'prior', races: [], frames: [], _fallback: true,
      source: { name: '中央選舉委員會 計票資訊查詢網站', url: 'https://vote.cec.gov.tw/', license: '政府資料開放授權條款－第1版' },
      notes: ['開票開始後，這裡會顯示向中選會網站取得的票數。'] };
  } finally { clearTimeout(timer); }
}

function useDataset(key) {
  const ds = S.sets[key];
  if (!ds) return;
  S.ds = ds; S.dsKey = key; S.sel = -1; S.storyIdx = -1; S.playing = false; setPlayIcon(); hideTip();
  $('#card')._key = ''; $('#card').hidden = true;
  $('#card').classList.remove('ref');
  $('#tab-live').setAttribute('aria-selected', String(yearOf(key) === '2026'));
  $('#tab-demo').setAttribute('aria-selected', String(yearOf(key) === '2022'));
  if (key === 'demo' || key === 'live') S.kind = 'mayor';
  markKinds();
  document.body.classList.toggle('board', ds.kind === 'board');
  Board.reset(); S.natClosed = false;
  $('#chips').innerHTML = '';
  for (const L of ds.lights) { L.tv = 0; L.dv = 0; L.flash = 0; }
  const empty = ds.kind === 'board' || (ds.kind === 'frames' && !ds.frames.length);    // board data has no time axis
  $('#slider').disabled = empty; $('#btn-play').disabled = empty;
  $('#btn-story').disabled = ds.kind === 'board' ? ds.status === 'prior' : empty;
  S.tau = ds.kind === 'reveal' ? 0 : 1;
  $('#slider').value = Math.round(S.tau * 1000);
  S.cam = { ...S.home }; S.anim = null;
  evaluate();
  requestAnimationFrame(() => { layout(); });
}

async function refreshLive() {
  if (document.hidden) return;
  await refreshFrames('live', loadLive);
  if (S.sets.ref && S.dsKey === 'ref') await refreshFrames('ref', loadRef);
  if (S.ds && S.ds.kind === 'board' && !S.ds.final) await refreshBoard(S.ds);
}
async function refreshBoard(ds) {
  let live;
  try { live = await getJson(liveAllSrc(ds.type)); } catch (e) { return; }     // keep what is on screen
  if (ds.updated === live.updated && ds.status === (live.status || 'prior')) return;
  Board.applyLive(ds, live);
  if (S.ds === ds) { $('#btn-story').disabled = ds.status === 'prior'; evaluate(); }
}
async function refreshFrames(key, loader) {
  const raw = await loader();
  const old = S.sets[key];
  if (raw._fallback && old) return;               // the request failed: keep what is on screen
  if (old && old.raw.updated === raw.updated && old.frames.length === (raw.frames || []).length) return;
  const ds = normalizeLive(raw);
  S.sets[key] = ds;
  if (S.dsKey === key) {
    const atEnd = S.tau >= 0.999, sel = S.sel, cam = { ...S.cam };
    for (const L of ds.lights) { const o = old && old.lights.find(x => x.race === L.race && x.town === L.town); if (o) { L.dv = o.dv; L.tv = o.tv; } }
    S.ds = ds; $('#chips').innerHTML = '';
    const empty = !ds.frames.length;
    $('#slider').disabled = empty; $('#btn-play').disabled = empty; $('#btn-story').disabled = empty;
    if (atEnd || !old || !old.frames.length) S.tau = 1;
    else S.tau = clamp(S.tau * (old.frames.length - 1) / Math.max(1, ds.frames.length - 1), 0, 1);
    $('#slider').value = Math.round(S.tau * 1000);
    S.sel = sel < ds.races.length ? sel : -1; S.cam = cam;
    evaluate();
  }
}

// Small scripting surface: lets a presenter (or a screen-recording script) drive the page.
window.__vnApi = {
  manual(on) { clock.manual = !!on; clock.t = performance.now(); S.lastT = clock.t; },
  step(ms) { clock.t += ms; frame(clock.t); },
  setTau(v) { S.playing = false; setPlayIcon(); S.tau = clamp(v, 0, 1); $('#slider').value = Math.round(S.tau * 1000); evaluate(); },
  play(fromStart) { play(!!fromStart); },
  pause() { S.playing = false; setPlayIcon(); },
  select(code, fly = true) { const i = code == null ? -1 : S.ds.regions.findIndex(r => r.code === code); select(i, fly); },
  kind(k) { return useKind(k); },
  story() { nextStory(); },
  zoomTo(lon, lat, times, ms = 1200) { const [x, y] = proj(lon, lat); flyTo({ x, y, k: S.kfit * times }, ms); },
  tipFor(county, town, village) {
    const ds = S.ds, L = ds.lights.find(l => ds.races[l.race].name === county && l.name === village && (!town || (ds.races[l.race].towns[l.town] || {}).name === town));
    if (!L) return false;
    const [sx, sy] = toScreen(L.x, L.y); showTip(L, sx, sy); return { sx, sy };
  },
  hideTip,
};

async function main() {
  const q = new URLSearchParams(location.search);
  if (q.get('present') === '1') document.body.classList.add('present');   // clean layout for projecting / recording
  if (q.get('side') === '1') { S.side = true; document.body.classList.add('side'); }
  layout();
  requestAnimationFrame(draw);
  const [topo, demoRaw, liveRaw] = await Promise.all([
    fetch(CFG.geoUrl).then(r => r.json()), fetch(CFG.demoUrl).then(r => r.json()), loadLive()]);
  S.insets = demoRaw.insets || {};
  S.sets.demo = normalizeDemo(demoRaw);
  S.sets.live = normalizeLive(liveRaw);
  S.geo = decodeCounties(topo, demoRaw.insets || {});
  // On election day itself the page opens on the 2026 tab even before there are numbers: a neutral, empty page.
  // Seeing the 2022 replay (which names that year's candidates) then takes one deliberate tap.
  const electionDay = new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 10) === '2026-11-28';
  const want = q.get('d') === '2022' ? 'demo' : q.get('d') === '2026' ? 'live' : (S.sets.live.frames.length || electionDay ? 'live' : 'demo');
  setInterval(() => { S.uiDirty = true; }, 30000);
  useDataset(want);
  layout();
  if (KINDS[q.get('e')] && q.get('e') !== 'mayor' && !(want === 'demo' && q.get('e') === 'ref')) await useKind(q.get('e'), want === 'demo' ? '2022' : '2026');   // ?e=ref|council|township|rep|village
  if (q.has('p')) { S.tau = clamp(parseFloat(q.get('p')) || 0, 0, 1); $('#slider').value = Math.round(S.tau * 1000); evaluate(); }
  if (q.has('race')) { const i = S.ds.regions.findIndex(r => r.code === q.get('race')); if (i >= 0) select(i, true); }
  const auto = q.get('autoplay') !== '0' && !q.has('p') && S.ds.kind === 'reveal' && !S.reduce;
  setTimeout(() => { $('#splash').classList.add('gone'); if (auto) play(true); else if (S.reduce && S.ds.kind === 'reveal' && !q.has('p')) { S.tau = 1; $('#slider').value = 1000; evaluate(); } }, q.get('splash') === '0' ? 0 : 1300);
  setInterval(refreshLive, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshLive(); });
}

// ---------- events ----------
const ptrs = new Map();
let gest = null;
canvas.addEventListener('pointerdown', e => {
  canvas.setPointerCapture(e.pointerId);
  ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
  S.anim = null;
  if (ptrs.size === 1) gest = { type: 'pan', sx: e.clientX, sy: e.clientY, cx: S.cam.x, cy: S.cam.y, moved: 0, t: performance.now() };
  else if (ptrs.size === 2) {
    const [a, b] = [...ptrs.values()], mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2, [wx, wy] = toWorld(mx, my);
    gest = { type: 'pinch', d0: Math.hypot(a.x - b.x, a.y - b.y) || 1, k0: S.cam.k, wx, wy };
  }
});
canvas.addEventListener('pointermove', e => {
  const p = ptrs.get(e.pointerId);
  if (!p) {
    if (e.pointerType === 'mouse' && S.ds && S.cam.k > S.kfit * 1.8) { const L = nearestLight(e.clientX, e.clientY, 14); if (L) showTip(L, e.clientX, e.clientY); else hideTip(); }
    return;
  }
  p.x = e.clientX; p.y = e.clientY;
  if (!gest) return;
  if (gest.type === 'pan' && ptrs.size === 1) {
    const dx = e.clientX - gest.sx, dy = e.clientY - gest.sy;
    gest.moved = Math.max(gest.moved, Math.abs(dx) + Math.abs(dy));
    if (gest.moved > 6) { S.cam.x = gest.cx - dx / S.cam.k; S.cam.y = gest.cy - dy / S.cam.k; hideTip(); S.dirty = true; }
  } else if (gest.type === 'pinch' && ptrs.size >= 2) {
    const [a, b] = [...ptrs.values()], mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
    S.cam.k = clamp(gest.k0 * Math.hypot(a.x - b.x, a.y - b.y) / gest.d0, S.kfit * 0.7, S.kfit * 40);
    S.cam.x = gest.wx - (mx - S.ox) / S.cam.k; S.cam.y = gest.wy - (my - S.oy) / S.cam.k;
    hideTip(); S.dirty = true;
  }
});
function endPtr(e) {
  if (!ptrs.has(e.pointerId)) return;
  const wasTap = gest && gest.type === 'pan' && ptrs.size === 1 && gest.moved <= 6 && performance.now() - gest.t < 500;
  ptrs.delete(e.pointerId);
  if (wasTap && e.type === 'pointerup') tap(e.clientX, e.clientY);
  if (ptrs.size === 1) { const [p] = [...ptrs.values()]; gest = { type: 'pan', sx: p.x, sy: p.y, cx: S.cam.x, cy: S.cam.y, moved: 99, t: 0 }; }
  else if (ptrs.size === 0) gest = null;
}
canvas.addEventListener('pointerup', endPtr);
canvas.addEventListener('pointercancel', endPtr);
canvas.addEventListener('wheel', e => {
  e.preventDefault();
  const [wx, wy] = toWorld(e.clientX, e.clientY);
  S.anim = null;
  S.cam.k = clamp(S.cam.k * Math.exp(-e.deltaY * 0.0016), S.kfit * 0.7, S.kfit * 40);
  S.cam.x = wx - (e.clientX - S.ox) / S.cam.k; S.cam.y = wy - (e.clientY - S.oy) / S.cam.k;
  hideTip(); S.dirty = true;
}, { passive: false });

$('#slider').addEventListener('input', e => { S.playing = false; setPlayIcon(); S.tau = e.target.value / 1000; evaluate(); });
$('#btn-play').addEventListener('click', () => { if (S.playing) { S.playing = false; setPlayIcon(); } else play(false); });
$('#btn-story').addEventListener('click', nextStory);
$('#btn-home').addEventListener('click', () => { Board.ui.natClosed = false; select(-1, true); });
const openAbout = () => { $('#about-body').innerHTML = aboutHtml(); $('#about').showModal(); };
$('#btn-about').addEventListener('click', openAbout);
$('#btn-legend').addEventListener('click', openAbout);
$('#tab-live').addEventListener('click', () => useKind(S.kind, '2026'));
$('#kinds').addEventListener('click', e => {
  const b = e.target.closest('button[data-k]');
  if (b && !b.disabled && !(S.dsKey === 'demo' && b.dataset.k === 'mayor')) useKind(b.dataset.k);      // stays in the tab that is open
});
$('#tab-demo').addEventListener('click', () => useKind(S.kind, '2022'));
$('#chips').addEventListener('click', e => { const b = e.target.closest('.chip'); if (b) select(+b.dataset.i === S.sel ? -1 : +b.dataset.i, true); });
window.addEventListener('resize', layout);
if (window.ResizeObserver) { const ro = new ResizeObserver(() => layout()); ro.observe($('#top')); ro.observe($('#dock')); }
document.addEventListener('keydown', e => { if (e.code === 'Space' && e.target === document.body) { e.preventDefault(); $('#btn-play').click(); } });

main().catch(err => { console.error(err); $('#summary').textContent = '資料載入失敗，請重新整理。'; $('#splash').classList.add('gone'); });
