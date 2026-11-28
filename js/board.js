// Board datasets: the elections that have many races inside one county —
// councils, township mayors, township representatives and village chiefs.
// One light = one race (a constituency, a township, a village). Light area ∝ valid votes counted in that race
// (lights too small to draw keep a minimum size and show their votes as brightness instead — see paint() in app.js).
// Colour = party of the candidate with the most votes (single-seat races) or the party whose candidates have the
// most votes together (multi-seat races). Nothing here predicts anything; "當選" appears only when the
// Commission's own page marks it.

export function makeBoard(env) {
  const { S, $, fmt, pct1, esc, clamp, proj, partyOf, select, flyTo, toast } = env;
  const NEUTRAL = '#8f9bbd';
  const UI = { q: '', focus: -1, open: new Set(), openTowns: new Set(), natClosed: false, key: '' };

  const q01 = (arr, p) => arr[Math.round(clamp(p, 0, 1) * (arr.length - 1))];
  const named = c => !!c[1];

  function normalize(def, insets) {
    const year = (def.date || '2026').slice(0, 4);
    const ds = {
      id: year + '-' + def.type, year, kind: 'board', type: def.type, def, title: def.title, final: false, insets,
      multi: !!def.multi, office: def.office, unit: def.unit, status: 'prior', updated: null, warn: [], hist: [],
      frames: [], steps: 1, totalStations: 0, mismatch: false,
      raw: { title: def.title, date: def.date, status: 'prior', notes: [],
        source: { name: '中央選舉委員會 計票資訊查詢網站', url: 'https://vote.cec.gov.tw/', license: '政府資料開放授權條款－第1版',
          ...(year === '2022' ? def.source || {} : {}),
          map: def.type === 'village' ? '村里位置：2022 年同名村里的位置（內政部國土測繪中心村里界圖），找不到同名的放在所屬鄉鎮市區中心附近'
            : '位置：2022 年該鄉鎮市區各村里以票數加權的中心（村里界圖來自內政部國土測繪中心）' } },
    };
    ds.parties = def.parties.map(name => ({ name, ...partyOf(name) }));
    ds.groups = def.groups.map((g, i) => ({ i, code: g.code, name: g.name, ins: insets[g.code] || { dx: 0, dy: 0 }, races: [], towns: [], box: null, cx: 0, cy: 0, agg: null }));
    ds.towns = def.towns.map((t, i) => ({ i, g: t.g, name: t.name, races: [] }));
    ds.towns.forEach(t => ds.groups[t.g].towns.push(t.i));
    ds.races = def.races.map((r, i) => {
      const g = ds.groups[r.g], [x, y] = proj(r.lon + g.ins.dx, r.lat + g.ins.dy);
      g.races.push(i);
      ds.towns[r.t[0]].races.push(i);
      return { i, g: r.g, t: r.t, name: r.name, tag: r.tag || '', c: r.c, x, y, row: null, v: null, tot: 0, done: 0, total: 0,
        order: r.c.map((_, k) => k).filter(k => named(r.c[k])), lead: -1, leadParty: -1, margin: 0, el: null, seats: 0 };
    });
    ds.lights = ds.races.map(r => ({ race: r.i, town: -1, x: r.x, y: r.y, name: r.name, tot: 0, tv: 0, dv: 0, flash: 0, col: NEUTRAL, level: def.unit }));
    for (const g of ds.groups) {
      const ls = g.races.map(i => ds.races[i]);
      const xs = ls.map(L => L.x).sort((a, b) => a - b), ys = ls.map(L => L.y).sort((a, b) => a - b);
      const lo = ls.length > 30 ? 0.02 : 0, hi = 1 - lo;
      g.box = [q01(xs, lo) - 1.5, q01(ys, lo) - 1.5, q01(xs, hi) + 1.5, q01(ys, hi) + 1.5];
      g.cx = xs.reduce((a, b) => a + b, 0) / xs.length; g.cy = ys.reduce((a, b) => a + b, 0) / ys.length;
    }
    ds.regions = ds.groups;
    ds.nCands = ds.races.reduce((s, r) => s + r.order.length, 0);
    ds.nSolo = ds.races.filter(r => r.order.length === 1).length;
    applyLive(ds, null);
    return ds;
  }

  function applyLive(ds, live) {
    if (live && live.ver && live.ver !== ds.def.ver) { ds.mismatch = true; live = null; } else if (live) ds.mismatch = false;
    // nothing of the real count is shown before the polls close (test files are flagged "simulated")
    if (live && ds.year === '2026' && !live.simulated && Date.now() < Date.parse('2026-11-28T16:00:00+08:00')) live = { ...live, status: 'prior', r: [], el: {}, seats: {} };
    if (live) ds.final = !!live.final;
    if (live) {
      ds.status = live.status || 'prior'; ds.updated = live.updated || null; ds.warn = live.warn || []; ds.hist = live.hist || [];
      ds.raw.status = ds.status; ds.raw.simulated = !!live.simulated; ds.raw.updated = ds.updated;
    }
    const rows = (live && live.r) || [], el = (live && live.el) || {}, seats = (live && live.seats) || {}, pend = (live && live.pend) || {};
    for (const r of ds.races) {
      if (!live && r.row) continue;                 // a failed refresh keeps the numbers already shown
      const row = rows[r.i] || null;
      r.row = row; r.el = el[r.i] || null; r.seats = seats[r.i] || 0; r.pend = pend[r.i] || null;
      if (!row) { r.v = null; r.tot = 0; r.done = 0; r.total = 0; r.lead = -1; r.leadParty = -1; r.margin = 0; continue; }
      const v = row.slice(2);
      let tot = 0; for (const x of v) tot += x || 0;
      r.v = v; r.tot = tot; r.done = row[0] || 0; r.total = row[1] || 0;
      r.order = r.c.map((_, k) => k).filter(k => named(r.c[k])).sort((a, b) => v[b] - v[a] || a - b);
      r.lead = tot > 0 ? r.order[0] : -1;
      r.margin = r.order.length > 1 ? v[r.order[0]] - v[r.order[1]] : (v[r.order[0]] || 0);
      r.tie = tot > 0 && r.order.length > 1 && v[r.order[0]] === v[r.order[1]];
      if (ds.multi) {
        const pv = new Map();
        r.c.forEach((c, k) => { if (named(c)) pv.set(c[2], (pv.get(c[2]) || 0) + v[k]); });
        let bp = -1, bv = -1;
        for (const [p, x] of pv) if (x > bv) { bv = x; bp = p; }
        r.leadParty = tot > 0 ? bp : -1;
      } else r.leadParty = r.lead >= 0 && !r.tie ? r.c[r.lead][2] : -1;
    }
    aggregate(ds);
  }

  function emptyAgg() { return { n: 0, withData: 0, done: 0, votes: 0, pv: new Map(), lead: new Map(), elected: new Map(), nElected: 0 }; }
  function addRace(a, r) {
    a.n++;
    if (r.tot > 0) { a.withData++; a.votes += r.tot; a.lead.set(r.leadParty, (a.lead.get(r.leadParty) || 0) + 1); }
    if (r.total > 0 && r.done >= r.total) a.done++;
    if (r.v) r.c.forEach((c, k) => { if (named(c) && r.v[k]) a.pv.set(c[2], (a.pv.get(c[2]) || 0) + r.v[k]); });
    if (r.el) for (const k of r.el) { const p = r.c[k] ? r.c[k][2] : -1; a.elected.set(p, (a.elected.get(p) || 0) + 1); a.nElected++; }
  }
  function aggregate(ds) {
    ds.agg = emptyAgg();
    for (const g of ds.groups) g.agg = emptyAgg();
    for (const t of ds.towns) t.agg = emptyAgg();
    for (const r of ds.races) { addRace(ds.agg, r); addRace(ds.groups[r.g].agg, r); addRace(ds.towns[r.t[0]].agg, r); }
  }

  function evaluate(ds) {
    for (const L of ds.lights) {
      const r = ds.races[L.race];
      if (r.tot > 0 && L.tv === 0) L.flash = 1;
      L.tv = r.tot; L.tot = r.tot;
      L.col = r.leadParty >= 0 ? ds.parties[r.leadParty].color : NEUTRAL;
    }
    S.dirty = true; S.uiDirty = true;
  }

  // ---------- small pieces ----------
  const pcolor = (ds, p) => p >= 0 && ds.parties[p] ? ds.parties[p].color : NEUTRAL;
  const pshort = (ds, p) => p >= 0 && ds.parties[p] ? ds.parties[p].short : '同票';
  const byValue = m => [...m.entries()].sort((a, b) => b[1] - a[1] || a[0] - b[0]);

  // which measure the coloured bar of an area shows
  function measure(ds, a) {
    if (a.nElected > 0 && a.done === a.n) return { kind: 'elected', label: '中選會標註當選', data: byValue(a.elected), total: a.nElected, unit: ds.multi ? '席' : '個' };
    if (ds.multi) return { kind: 'votes', label: '各黨候選人得票', data: byValue(a.pv), total: a.votes, unit: '票' };
    return { kind: 'lead', label: `目前最高票的${ds.unit}數`, data: byValue(a.lead), total: a.n, unit: '個' };
  }
  function barHtml(ds, a) {
    const m = measure(ds, a);
    if (!m.total) return '';
    return m.data.map(([p, x]) => `<span style="width:${100 * x / m.total}%;background:${pcolor(ds, p)}"></span>`).join('');
  }
  function partyLine(ds, a) {
    const m = measure(ds, a);
    if (!a.withData) return '';
    const top = m.data.slice(0, 5).map(([p, x]) => `<span><i style="background:${pcolor(ds, p)}"></i>${esc(pshort(ds, p))} ${m.kind === 'votes' ? pct1(x, m.total) + '%' : fmt(x)}</span>`).join('');
    const rest = m.kind === 'lead' && a.n - a.withData > 0 ? `<span class="dim">還沒票 ${fmt(a.n - a.withData)}</span>` : '';
    return `<div class="plist"><em>${esc(m.label)}</em>${top}${m.data.length > 5 ? `<span class="dim">其他 ${m.data.length - 5} 個黨</span>` : ''}${rest}</div>`;
  }
  function statusText(ds, a) {
    if (!a.withData) return ds.status === 'prior' ? '還沒開始開票' : '還沒有票開出來';
    if (ds.final) return `最終結果・${fmt(a.n)} 個${ds.unit}`;
    if (a.done === a.n) return `票已開完・${fmt(a.n)} 個${ds.unit}`;
    return `開票中・${fmt(a.n)} 個${ds.unit}，${fmt(a.withData)} 個已有票數，${fmt(a.done)} 個開完`;
  }
  function raceStatus(r) {
    if (!r.row) return ['還沒取得', ''];
    if (!r.tot) return ['尚未開出', ''];
    if (r.total > 0 && r.done >= r.total) return [S.ds && S.ds.final ? '' : '已開完', 'done'];
    return [r.total ? `已開 ${fmt(r.done)}／${fmt(r.total)} 所` : '開票中', 'run'];
  }
  // level 2 = with county, 1 = inside a county, 0 = inside a township list (shortest)
  function placeName(ds, r, level) {
    const g = ds.groups[r.g], t = ds.towns[r.t[0]];
    if (level === 0) return ds.type === 'rep' ? r.name.replace(t.name, '') || r.name : r.name;
    const mid = ds.type === 'village' ? t.name : '';
    return (level === 2 || level === true ? g.name : '') + mid + r.name;
  }
  function raceSummary(ds, r, level) {
    const [st, cls] = raceStatus(r);
    let lead = '';
    if (r.tot > 0) {
      const show = r.order.slice(0, ds.multi ? 3 : 2);
      lead = show.map(k => `<span class="who"><i style="background:${pcolor(ds, r.c[k][2])}"></i>${esc(r.c[k][1])}${r.el && r.el.includes(k) ? '<b class="tag">當選</b>' : ''} <u>${fmt(r.v[k])}</u></span>`).join('');
    } else if (r.order.length === 1) lead = '<span class="who dim">只有一位候選人</span>';
    return `<summary><span class="rn">${esc(placeName(ds, r, level))}</span><span class="st ${cls}">${st}</span><span class="lead">${lead}</span></summary>`;
  }
  function raceBody(ds, r) {
    const v = r.v || r.c.map(() => 0), seats = ds.multi ? r.seats : 0;
    const rows = r.order.map((k, pos) => {
      const c = r.c[k];
      const cut = seats && !r.el && pos === seats && r.order.length > seats ? `<tr class="cut"><td colspan="3">以上 ${seats} 位目前排在應選名額（${seats} 席）以內</td></tr>` : '';
      return `${cut}<tr><td><span class="dot" style="background:${pcolor(ds, c[2])}"></span>${esc(c[1])}${r.el && r.el.includes(k) ? '<span class="tag">當選</span>' : ''}${r.pend && r.pend.includes(k) ? '<span class="tag tie">同票</span>' : ''}<div class="pty">${c[0]} 號・${esc(ds.parties[c[2]] ? ds.parties[c[2]].name : '')}</div></td><td class="v">${r.row ? fmt(v[k]) : '—'}</td><td class="p">${r.tot ? pct1(v[k], r.tot) + '%' : ''}</td></tr>`;
    }).join('');
    const notes = [];
    const nowWord = ds.final ? '' : '目前';
    if (r.pend) notes.push(`有 ${r.pend.length} 位候選人同票，資料庫裡沒有標出其中誰當選（同票依法抽籤決定）。`);
    else if (r.tot > 0 && !ds.multi && r.order.length > 1) notes.push(r.tie ? `前兩名${nowWord}同票${ds.final && !r.el ? '，資料庫裡沒有標出當選人（同票依法抽籤決定）' : ''}。` : `第一名${nowWord}多 ${fmt(r.margin)} 票（${pct1(r.margin, r.tot)} 個百分點）。`);
    if (ds.multi && seats && r.el) notes.push(`應選 ${seats} 席。當選註記照中選會的資料；有婦女保障名額等規定，所以不一定是票數最高的 ${seats} 位。`);
    else if (ds.multi && seats) notes.push('排在名額內不等於當選：婦女保障名額等規定會影響名單。');
    if (r.total > 0 && r.done >= r.total && !r.el && !r.pend) notes.push('票開完不等於當選，當選名單以中選會公告為準。');
    if (r.c.length > r.order.length) notes.push('這個選舉有號次從缺（候選人登記後退出），不列在表裡。');
    return `<table class="cands">${rows}</table>${notes.length ? `<div class="meta">${notes.join('')}</div>` : ''}`;
  }
  function raceBlock(ds, r, level) {
    const open = UI.open.has(r.i) || UI.focus === r.i;
    return `<details class="race" data-r="${r.i}" data-l="${+level}" ${open ? 'open' : ''}>${raceSummary(ds, r, +level)}<div class="rbody">${open ? raceBody(ds, r) : ''}</div></details>`;
  }
  function townBlock(ds, t) {
    const a = t.agg, open = UI.openTowns.has(t.i);
    const cap = ds.final ? `${fmt(a.n)} 個${ds.unit}` : a.withData ? `${fmt(a.withData)}／${fmt(a.n)} 個已有票數` : '還沒有票';
    return `<details class="town" data-t="${t.i}" ${open ? 'open' : ''}><summary><span class="rn">${esc(t.name)}</span><span class="tbar">${barHtml(ds, a)}</span><span class="st">${cap}</span></summary><div class="tbody">${open ? t.races.map(i => raceBlock(ds, ds.races[i], 0)).join('') : ''}</div></details>`;
  }
  const grouped = ds => ds.type === 'village' || ds.type === 'rep';

  function searchRaces(ds, text, scope) {
    const q = text.replace(/\s+/g, '').replace(/台/g, '臺');
    if (!q) return null;
    const out = [];
    for (const i of scope) {
      const r = ds.races[i], g = ds.groups[r.g];
      const hay = g.name + r.t.map(ti => ds.towns[ti].name).join('') + r.name + r.tag;
      if (hay.includes(q) || (ds.status !== 'prior' && r.c.some(c => c[1].replace(/\s+/g, '').includes(q)))) { out.push(r); if (out.length >= 40) break; }
    }
    return out;
  }

  // ---------- card ----------
  function emptyCard(ds) {
    const started = Date.now() >= Date.parse('2026-11-28T16:00:00+08:00');
    const what = ds.title.replace(/^2026 年/, '').replace(/選舉$/, '');
    return `<div class="empty"><b>${started ? `${esc(ds.office)}的票數還沒有接上` : `${esc(ds.office)}的票還沒開始開`}</b>${esc(what)}：全國 ${fmt(ds.races.length)} 個${esc(ds.unit)}。<br>${started
      ? '開票已經開始。這裡要先確認官方資料可以取用，才會出現票數；最新票數請看<a href="https://vote.cec.gov.tw/" target="_blank" rel="noopener">中選會網站</a>。'
      : '投票到下午 4 點為止。開票開始、而且確認官方資料可以取用之後，這裡才會出現票數。'}<br>這個網站不做預測，也不放民調。</div>`;
  }

  // The card is drawn in two layers. The frame (close button, search box, empty containers) is built once per
  // page and county; everything that changes — the heading, the list, the footnote — is filled in afterwards.
  // The search box must never be rebuilt while someone is typing in it: a phone's zhuyin keyboard (any input
  // method, in fact) loses the syllable it is composing when the <input> it is typing into is replaced.
  function cardParts(ds) {
    const g = S.sel >= 0 ? ds.groups[S.sel] : null, a = g ? g.agg : ds.agg;
    const scope = g ? g.races : ds.races.map(r => r.i);
    const found = searchRaces(ds, UI.q, scope);
    const focus = UI.focus >= 0 && (!g || ds.races[UI.focus].g === g.i) ? ds.races[UI.focus] : null;
    let list = '';
    if (found) list = found.length ? found.map(r => raceBlock(ds, r, g ? 1 : 2)).join('') + (found.length >= 40 ? '<div class="meta">只列出前 40 筆，請多打幾個字。</div>' : '') : '<div class="meta">找不到。可以打鄉鎮市區、村里或候選人的名字。</div>';
    else if (g) list = (focus ? `<div class="focus">${raceBlock(ds, focus, 1)}</div>` : '') + (grouped(ds) ? g.towns.filter(ti => ds.towns[ti].races.length).map(ti => townBlock(ds, ds.towns[ti])).join('') : g.races.map(i => raceBlock(ds, ds.races[i], 1)).join(''));
    else list = (focus ? `<div class="focus">${raceBlock(ds, focus, 2)}</div>` : '') + `<div class="meta">點地圖上的縣市，或上面那一排縣市，看裡面每一個${esc(ds.unit)}。</div>`;
    const bar = barHtml(ds, a);
    const upd = ds.final ? `${ds.year} 年的最終結果，來自中選會選舉資料庫。` : ds.updated ? `最後取得 ${ds.updated.slice(11, 16)}。` : '';
    const slow = ds.type === 'village' && !ds.final ? `村里長有 ${fmt(ds.races.length)} 個，為了不給中選會網站添負擔，不是每一頁都一直重取：先看各鄉鎮市區的選舉概況頁，哪個村里有新票才去取那一頁，所以會比官方網站慢。` : '';
    return {
      head: `<h2>${esc(g ? g.name : '全國')} <small>${esc(ds.office)}・${esc(ds.year)}</small></h2>
      <span class="status ${a.withData && a.done === a.n ? 'done' : ''}">${statusText(ds, a)}</span>
      ${bar ? `<div class="pbar">${bar}</div>` : ''}${partyLine(ds, a)}`,
      list,
      meta: `${upd}${slow}${ds.warn.map(esc).join('')}`,
    };
  }

  function frameHtml(ds) {
    const what = ds.type === 'council' ? '選舉區、鄉鎮市區' : ds.type === 'township' ? '鄉鎮市區' : '鄉鎮市區、' + ds.unit;
    return `<button class="x" aria-label="關閉">×</button>
      <div class="chead"></div>
      <input class="bq" type="search" inputmode="search" enterkeyhint="search" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" placeholder="${esc('找' + what + '或候選人')}" aria-label="搜尋">
      <div class="rlist"></div>
      <div class="meta cmeta"></div>`;
  }

  // While the search box has the focus on a phone, the on-screen keyboard covers the lower half of the screen,
  // which is where the card normally sits. The card moves to the top of what is still visible for that time.
  function fitTyping() {
    const card = $('#card'), vv = window.visualViewport;
    if (!card.classList.contains('typing')) return;
    card.style.setProperty('--vv-h', Math.round(vv ? vv.height : window.innerHeight) + 'px');
    card.style.setProperty('--vv-top', Math.round(vv ? vv.offsetTop : 0) + 'px');
  }
  function setTyping(on) {
    const card = $('#card');
    if (card.classList.contains('typing') === on) return;
    card.classList.toggle('typing', on);
    fitTyping();
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', fitTyping);
    window.visualViewport.addEventListener('scroll', fitTyping);
  }
  // another page (mayors, the referendum) draws its own card into the same element: the search states go with the box
  new MutationObserver(() => { const card = $('#card'); if (!card.querySelector('.bq')) card.classList.remove('typing', 'searching'); }).observe($('#card'), { childList: true });

  function wireSearch(input) {
    let composing = false;
    const push = () => { if (UI.q !== input.value) { UI.q = input.value; S.uiDirty = true; } };
    // a syllable that is still being composed (ㄉ, ㄉㄚ, ㄉㄚˋ …) is not searched for; the chosen character is
    input.addEventListener('compositionstart', () => { composing = true; });
    input.addEventListener('compositionend', () => { composing = false; push(); });
    input.addEventListener('input', e => { if (!composing && !e.isComposing) push(); });
    input.addEventListener('change', push);
    input.addEventListener('search', push);             // the field's own clear button, and the keyboard's search key
    input.addEventListener('keydown', e => {
      if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229) return;
      push();
      if (window.matchMedia && window.matchMedia('(pointer:coarse)').matches) input.blur();      // on a touch screen: put the keyboard away so the results show
    });
    input.addEventListener('focus', () => setTyping(true));
    // the keyboard is on its way out; wait until a tap on a result has landed before the card moves back down
    input.addEventListener('blur', () => { composing = false; push(); setTimeout(() => { if (document.activeElement !== input) setTyping(false); }, 250); });
  }

  function renderCard(ds) {
    const card = $('#card');
    if (ds.status === 'prior' || ds.mismatch) {
      const key = 'b-empty:' + ds.id + ds.mismatch + (Date.now() >= Date.parse('2026-11-28T16:00:00+08:00'));
      if (card._key !== key) {
        card._key = key; card.hidden = false; setTyping(false);
        card.innerHTML = ds.mismatch ? '<div class="empty"><b>資料版本對不上</b>這一頁的候選人名單和票數檔不是同一版，請重新整理網頁。</div>' : emptyCard(ds);
      }
      return;
    }
    if (S.sel < 0 && UI.natClosed && UI.focus < 0) { card.hidden = true; card._key = ''; setTyping(false); return; }
    const key = ['b', ds.id, S.sel, ds.updated, UI.q, UI.focus].join(':');
    if (card._key === key) return;
    const scope = ds.id + ':' + S.sel, top = card.scrollTop;
    let input = card.querySelector('.bq');
    const fresh = card._scope !== scope || !input || !card.querySelector('.chead');
    card._key = key; card.hidden = false;
    if (fresh) {
      const typing = !!input && document.activeElement === input;
      card._scope = scope;
      card.innerHTML = frameHtml(ds);
      card.querySelector('.x').onclick = () => { UI.focus = -1; UI.q = ''; setTyping(false); if (S.sel >= 0) select(-1, true); else { UI.natClosed = true; S.uiDirty = true; } };
      input = card.querySelector('.bq');
      input.value = UI.q;
      wireSearch(input);
      if (typing) input.focus(); else setTyping(false);
    }
    const parts = cardParts(ds);
    card.querySelector('.chead').innerHTML = parts.head;
    card.querySelector('.rlist').innerHTML = parts.list;
    card.querySelector('.cmeta').innerHTML = parts.meta;
    if (document.activeElement !== input && input.value !== UI.q) input.value = UI.q;      // the query was cleared from somewhere else
    card.classList.toggle('searching', !!UI.q.trim());
    card.scrollTop = fresh ? 0 : top;
    if (UI.focus >= 0 && !UI.q && card._focusShown !== UI.focus) { card._focusShown = UI.focus; card.scrollTop = 0; }
  }

  // open / close of a race or a township: fill the body the first time it opens
  function onToggle(e) {
    const ds = S.ds, el = e.target;
    if (!ds || ds.kind !== 'board' || !el.matches) return;
    if (el.matches('details.race')) {
      const i = +el.dataset.r;
      if (el.open) { UI.open.add(i); const body = el.querySelector('.rbody'); if (!body.innerHTML) body.innerHTML = raceBody(ds, ds.races[i]); }
      else { UI.open.delete(i); if (UI.focus === i) UI.focus = -1; }
    } else if (el.matches('details.town')) {
      const i = +el.dataset.t;
      if (el.open) { UI.openTowns.add(i); const body = el.querySelector('.tbody'); if (!body.innerHTML) body.innerHTML = ds.towns[i].races.map(k => raceBlock(ds, ds.races[k], 0)).join(''); }
      else UI.openTowns.delete(i);
    }
  }
  $('#card').addEventListener('toggle', onToggle, true);

  // ---------- top of the page ----------
  function renderUI(ds) {
    const a = ds.agg, sum = $('#summary');
    sum.innerHTML = ds.status === 'prior' || !a.withData ? '' : ds.final ? `有效票 <b>${fmt(a.votes)}</b> 票・${fmt(a.n)} 個${esc(ds.unit)}`
      : `已開出 <b>${fmt(a.votes)}</b> 票・${fmt(a.n)} 個${esc(ds.unit)}中 ${fmt(a.withData)} 個有票、${fmt(a.done)} 個開完`;
    $('#clock').textContent = ds.final ? '最終結果' : ds.updated && ds.status !== 'prior' ? '最新一次取得 ' + ds.updated.slice(11, 16) : '';
    const ml = $('#modeline');
    const stale = ds.status === 'counting' && ds.updated && Date.now() - Date.parse(ds.updated) > 20 * 60000;
    ml.className = ds.final ? '' : 'live';
    ml.textContent = ds.final ? `${ds.year} 年最終結果｜票數與當選註記是中選會選舉資料庫公布的。這一類沒有回放動畫`
      : ds.raw.simulated ? '模擬測試資料｜不是真的開票數字'
      : ds.status === 'prior' ? (Date.now() >= Date.parse('2026-11-28T16:00:00+08:00') ? `2026｜${ds.office}的票數還沒接上。這裡不放預測，也不放民調` : '2026｜還沒開始開票。這裡不放預測，也不放民調')
      : ds.status === 'done' ? `2026 ${ds.office}選舉｜全部開完。數字是向中選會網站取得的，當選名單以中選會公告為準`
      : stale ? `注意｜資料從 ${ds.updated.slice(11, 16)} 之後沒有更新，最新票數請看中選會網站`
      : `即時｜隔一段時間向中選會網站取一次資料${ds.updated ? '，最後取得 ' + ds.updated.slice(11, 19) : ''}。這一類只顯示最新數字，沒有時間軸`;
    ml.classList.toggle('warn', !!stale || !!ds.raw.simulated);
    $('#srcline').innerHTML = `資料：<a href="${esc(ds.raw.source.url)}" target="_blank" rel="noopener">中央選舉委員會</a>｜非官方，以中選會公告為準｜AI 製作`;
    const box = $('#chips');
    if (box.dataset.for !== ds.id || box.children.length !== ds.groups.length) {
      box.dataset.for = ds.id;
      box.innerHTML = ds.groups.map(g => `<button class="chip board" data-i="${g.i}" aria-pressed="false"><div class="n"><span>${esc(g.name)}</span><i></i></div><div class="rope"></div><div class="m"></div></button>`).join('');
    }
    ds.groups.forEach((g, i) => {
      const el = box.children[i], ag = g.agg;
      el.setAttribute('aria-pressed', String(S.sel === i));
      el.querySelector('.rope').innerHTML = ds.status === 'prior' ? '' : barHtml(ds, ag);
      el.querySelector('.m').textContent = ds.status === 'prior' || ds.final ? `${fmt(ag.n)} 個${ds.unit}` : !ag.withData ? '尚未開出' : ag.done === ag.n ? `${fmt(ag.n)} 個都開完` : `有票 ${fmt(ag.withData)}／${fmt(ag.n)}`;
    });
    renderCard(ds);
  }

  // ---------- map interaction ----------
  function tipHtml(ds, L) {
    const r = ds.races[L.race], [st] = raceStatus(r);
    const rows = r.order.slice(0, 3).map(k => `<span><i style="color:${pcolor(ds, r.c[k][2])}">●</i> ${esc(r.c[k][1])} ${fmt(r.v[k])}</span>`).join('');
    return `<b>${esc(placeName(ds, r, 2))}</b>${rows}${r.order.length > 3 ? `<span style="color:#9aa6c4">…共 ${r.order.length} 位候選人</span>` : ''}<span style="color:#9aa6c4">${st}・有效票 ${fmt(r.tot)}</span>`;
  }
  function focusRace(ds, i, fly) {
    const r = ds.races[i];
    UI.focus = i; UI.q = ''; UI.natClosed = false; UI.open.add(i);
    if (S.sel !== r.g) select(r.g, false);
    if (fly) flyTo({ x: r.x, y: r.y, k: Math.max(S.cam.k, S.kfit * (ds.type === 'village' ? 9 : 4)) });
    S.uiDirty = true;
  }
  function onSelect() { UI.q = ''; UI.natClosed = false; if (S.sel >= 0 && UI.focus >= 0 && S.ds.races[UI.focus].g !== S.sel) UI.focus = -1; if (S.sel < 0) UI.focus = -1; }
  function reset() { UI.q = ''; UI.focus = -1; UI.open.clear(); UI.openTowns.clear(); UI.natClosed = false; }

  function stories(ds) {
    const out = [], counted = ds.races.filter(r => r.tot > 0);
    if (!counted.length) return out;
    const where = r => placeName(ds, r, 2);
    if (!ds.multi) {
      const ok = counted.filter(r => r.order.length > 1 && r.total > 0 && r.done / r.total >= 0.5 && r.tot >= 200);
      const done = ok.filter(r => r.done >= r.total), live = ok.filter(r => r.done < r.total);
      const closest = arr => arr.slice().sort((a, b) => a.margin / a.tot - b.margin / b.tot)[0];
      const c1 = closest(done), c2 = closest(live);
      if (c1) out.push({ race: c1.i, tag: ds.final ? '差距最小' : '已開完裡差距最小', text: `${where(c1)}：前兩名${c1.tie ? '同票' : `只差 ${fmt(c1.margin)} 票`}。` });
      if (c2) out.push({ race: c2.i, tag: '目前最膠著', text: `${where(c2)}：前兩名目前${c2.tie ? '同票' : `差 ${fmt(c2.margin)} 票`}，還沒開完。` });
      const big = counted.slice().sort((a, b) => b.tot - a.tot)[0];
      if (big) out.push({ race: big.i, tag: '票數最多', text: `${where(big)}：${ds.final ? '' : '已開出 '}${fmt(big.tot)} 張有效票，是${ds.final ? '' : '目前'}票數最多的${ds.unit}。` });
      if (ds.nSolo) out.push({ race: -1, tag: '只有一位候選人', text: `全國 ${fmt(ds.races.length)} 個${ds.unit}裡，有 ${fmt(ds.nSolo)} 個只有一位候選人登記。` });
    } else {
      let best = null;
      for (const r of counted) { const k = r.order[0]; if (!best || r.v[k] > best.v) best = { r, k, v: r.v[k] }; }
      if (best) out.push({ race: best.r.i, tag: ds.final ? '票數最多的候選人' : '目前票數最多的候選人', text: `${where(best.r)}：${best.r.c[best.k][1]}，${fmt(best.v)} 票。` });
      const seated = counted.filter(r => r.seats && r.order.length > r.seats && r.total > 0 && r.done / r.total >= 0.5);
      const edge = seated.map(r => ({ r, gap: r.v[r.order[r.seats - 1]] - r.v[r.order[r.seats]] })).sort((a, b) => a.gap - b.gap)[0];
      if (edge) out.push({ race: edge.r.i, tag: '名額邊緣最接近', text: `${where(edge.r)}：票數第 ${edge.r.seats} 名和第 ${edge.r.seats + 1} 名${ds.final ? '' : '目前'}差 ${fmt(edge.gap)} 票。` });
      const big = counted.slice().sort((a, b) => b.tot - a.tot)[0];
      if (big) out.push({ race: big.i, tag: '票數最多', text: `${where(big)}：已開出 ${fmt(big.tot)} 張有效票。` });
    }
    return out;
  }
  function showStory(ds, s) {
    if (s.race >= 0) focusRace(ds, s.race, true); else select(-1, true);
    toast(s.tag, s.text);
  }

  function aboutHtml(ds, sizes) {
    const parties = ds.parties.slice(0, 7).map(p => `<span><i style="width:12px;height:12px;background:${p.color}"></i>${esc(p.color === env.OTHER_COLOR ? '其他政黨' : p.short)}</span>`);
    const seen = new Set(), uniq = parties.filter(x => { const k = x.replace(/.*<\/i>/, ''); if (seen.has(k)) return false; seen.add(k); return true; }).join('');
    return `<h2>開票夜景</h2>
    <p>把開票畫成一張夜景。這一頁是 <b>${esc(ds.title.replace(/^2026 年/, ''))}</b>：<b>一個光點是一個${esc(ds.unit)}</b>，票開出來才會亮。</p>
    <h3>怎麼讀這張圖</h3>
    <ul><li><b>光點的大小看那個${esc(ds.unit)}開出的有效票數</b>（面積和票數成正比），跟土地面積無關。小到畫不出來的點會保留最小尺寸，改用亮度表示：票越少越暗；放大之後大小才分得出來。</li>
    <li>${ds.multi ? `一個${esc(ds.unit)}要選出好幾位${esc(ds.office)}，所以<b>顏色是那裡「各黨候選人得票加起來」最多的政黨</b>，不代表那個黨拿到最多席次。` : `<b>顏色是那裡目前最高票候選人的推薦政黨</b>，不是當選的意思。前兩名同票時是灰色。`}</li>
    <li>上面那一排縣市的色條：${ds.final ? '各黨當選的數目（照中選會的當選註記）。' : (ds.multi ? '各黨候選人的得票比例。' : `各黨候選人目前最高票的${esc(ds.unit)}數；灰底是還沒有票的。`) + '中選會標出當選之後，改成各黨當選的數目。'}</li>
    <li>「當選」只在中選會的資料標了當選才會出現。票開完不等於當選${ds.multi ? '，排在應選名額內也不等於當選（有婦女保障名額等規定）' : ''}。</li>
    <li>${ds.final ? '這一類是最終結果，沒有回放動畫。' : '這一類只顯示最新一次取得的數字，沒有時間軸。'}</li></ul>
    <div class="legend-row">${sizes}<span style="color:#9aa6c4">（目前縮放下的大小）</span></div>
    <div class="legend-row">${uniq}<span><i style="width:12px;height:12px;background:${NEUTRAL}"></i>同票</span></div>
    <h3>這一份資料</h3>
    <p>${esc(ds.title)}：${fmt(ds.races.length)} 個${esc(ds.unit)}、${fmt(ds.nCands)} 位候選人。來源：<a href="${esc(ds.raw.source.url)}" target="_blank" rel="noopener">${esc(ds.raw.source.name)}</a>，${esc(ds.raw.source.license)}。${esc(ds.raw.source.map)}。</p>
    <ul>${ds.final ? `<li>票數與當選註記是中選會選舉資料庫公布的最終結果。每一個${esc(ds.unit)}的候選人票數加總、候選人數、當選人數都和資料庫裡的官方合計核對過才採用。</li>`
      : `<li>票數是隔一段時間向中選會計票資訊查詢網站取得的，取得時間寫在畫面上；每一頁都先和官方候選人名單核對過號次與姓名才採用。</li>
    <li>沒有內插，也沒有預測。還沒取得的${esc(ds.unit)}就是空的。</li>`}
    ${ds.type === 'village' && !ds.final ? `<li>村里長有 ${fmt(ds.races.length)} 個，為了不給中選會網站添負擔，不是每一頁都一直重取：先看各鄉鎮市區的選舉概況頁，哪個村里有新票才去取那一頁，會比官方網站慢。</li>` : ''}
    ${!ds.final && ds.def && ds.def.leftOut && ds.def.leftOut.length ? `<li>有 ${ds.def.leftOut.length} 個${esc(ds.unit)}沒有放進來：${esc(ds.def.leftOut.join('、'))}。開票當天中選會網站上這幾頁還是 11 月 13 日演練留下的資料（候選人姓名是「○零一」「○零二」，鄉鎮市區的選舉概況頁也沒有列這幾個${esc(ds.unit)}），不是這次選舉的結果。</li>` : ''}
    ${ds.type === 'township' || ds.type === 'rep' ? '<li>直轄市的區（山地原住民區除外）和基隆、新竹、嘉義三個市的區沒有這項選舉，所以那些地方不會亮。</li>' : ''}</ul>`;
  }

  return { normalize, applyLive, evaluate, renderUI, tipHtml, focusRace, onSelect, reset, stories, showStory, aboutHtml, ui: UI };
}
