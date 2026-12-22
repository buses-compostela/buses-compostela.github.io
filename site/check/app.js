'use strict';
// Route and tracking check. Data: data/index.json and data/<line>.json, written by src/check_data.py.

const COL = {ramp: ['#84b9f3', '#338ced', '#1b64be', '#0e3d7e'], none: '#b0b0b0', api: '#7a7a7a', fix: '#00b894', fixCase: '#00745c',
  ink: '#191919', ink2: '#666666', suspect: '#dc3c3d', focus: '#fbb315', series: '#257de0', grid: '#e7e7e7', axis: '#c2c2c2'};
// Categorical slots for trayectos in the line view (fixed order; trayectos with the most positions take the first slots; a 9th
// and later trayecto folds into "other"). Context positions (other trayectos, other lines) are gray.
const CAT = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'], CAT_OTHER = '#8a8a8a';
const CTX = {tray: '#8a8a8a', lines: '#c4c4c4'};
const BINS = [20, 50, 100];
const BIN_LABELS = ['under 20 m', '20 to 50 m', '50 to 100 m', '100 m and over'];
const KIND = {jump: ['delay jump', 'delay jumps'], off: ['off route', 'off route'], switch: ['trip change', 'trip changes'],
  tray: ['other trayecto', 'other trayecto']};
const CLS = {suspect: '!', unmatched: '?', good: '✓'};
const STATUS = ['', 'running', 'relaxed', 'layover', 'fallback'];
const TRACK_LAYERS = ['tr-good', 'tr-unmatched', 'tr-suspect', 'sel-line'];

const S = {idx: null, doc: null, docs: {}, tray: -1, from: 0, to: 0, track: -1, dist: 'da', focus: null,
  kinds: {jump: true, off: true, switch: true, tray: false}, classes: {suspect: true, unmatched: true, good: true},
  show: {api: true, fix: true, stops: true, km: true, pos: true, other: false, lines: false, tracks: true, events: false}, byTrack: [],
  iso: -1, color: [], others: null};

const $ = id => document.getElementById(id);
const p2 = n => String(n).padStart(2, '0');
const hm = s => `${p2(Math.floor(s / 3600) % 24)}:${p2(Math.floor(s / 60) % 60)}`;
const hms = s => `${hm(s)}:${p2(s % 60)}`;
const mmss = s => { const a = Math.round(Math.abs(s)); return `${s < 0 ? '−' : '+'}${Math.floor(a / 60)}:${p2(a % 60)}`; };
const km = m => `${(m / 1000).toFixed(2)} km`;
const pct = x => `${(100 * x).toFixed(1)}%`;
const fmt = n => n.toLocaleString('en-US');
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const plural = (n, [one, many]) => `${fmt(n)} ${n === 1 ? one : many}`;
const fc = features => ({type: 'FeatureCollection', features});
const lineF = (coords, props = {}) => ({type: 'Feature', properties: props, geometry: {type: 'LineString', coordinates: coords.map(([a, b]) => [b, a])}});
const ptF = (la, lo, props = {}) => ({type: 'Feature', properties: props, geometry: {type: 'Point', coordinates: [lo, la]}});
const parseHM = v => { const m = /^(\d+):(\d+)$/.exec(v || ''); return m ? +m[1] * 3600 + +m[2] * 60 : null; };

// Progress along a polyline, in the metric frame of src/shapes.py (so kilometers match the generator's).
const KX = 111320 * Math.cos(42.88 * Math.PI / 180), KY = 110540;
function cumul(c) { const r = [0]; for (let i = 1; i < c.length; i++) r.push(r[i - 1] + Math.hypot((c[i][1] - c[i - 1][1]) * KX, (c[i][0] - c[i - 1][0]) * KY)); return r; }
function at(c, cum, m) {
  let i = 0; while (i < c.length - 2 && cum[i + 1] < m) i++;
  const u = cum[i + 1] > cum[i] ? Math.max(0, Math.min(1, (m - cum[i]) / (cum[i + 1] - cum[i]))) : 0;
  return [c[i][0] + u * (c[i + 1][0] - c[i][0]), c[i][1] + u * (c[i + 1][1] - c[i][1])];
}
function slice(c, a, b) { const cum = cumul(c); return [at(c, cum, a), ...c.filter((_, i) => cum[i] > a && cum[i] < b), at(c, cum, b)]; }
function bounds(c) { const b = new maplibregl.LngLatBounds(); c.forEach(([a, o]) => b.extend([o, a])); return b; }

const map = new maplibregl.Map({container: 'map', style: 'https://tiles.openfreemap.org/styles/positron', center: [-8.54, 42.88], zoom: 12.5,
  attributionControl: false});
map.addControl(new maplibregl.AttributionControl({compact: false, customAttribution: 'Bus data: Concello de Santiago de Compostela, STELA (CC BY-SA 4.0)'}));
map.addControl(new maplibregl.NavigationControl({showCompass: false}), 'top-right');
map.addControl(new maplibregl.ScaleControl({unit: 'metric'}), 'bottom-right');
const popup = new maplibregl.Popup({maxWidth: '340px', className: 'pop'});

function setupLayers() {
  const src = id => map.addSource(id, {type: 'geojson', data: fc([])});
  ['others', 'focus', 'api', 'apichg', 'route', 'fix', 'fixchg', 'stops', 'tracks', 'sel', 'pos', 'events', 'km', 'focusends'].forEach(src);
  const L = (id, source, type, paint, layout = {}, filter) => map.addLayer({id, source, type, paint, layout, ...(filter ? {filter} : {})});
  const round = {'line-cap': 'round', 'line-join': 'round'};
  // context positions under everything: other lines, then other trayectos of this line
  L('ctx-lines', 'others', 'circle', {'circle-radius': 2.5, 'circle-color': CTX.lines});
  L('ctx-tray', 'pos', 'circle', {'circle-radius': 2.5, 'circle-color': CTX.tray});
  L('focus', 'focus', 'line', {'line-color': COL.focus, 'line-width': 20, 'line-opacity': 0.5}, round);
  L('api', 'api', 'line', {'line-color': COL.api, 'line-width': 7, 'line-opacity': 0.45}, round);
  L('apichg', 'apichg', 'line', {'line-color': COL.ink, 'line-width': 2, 'line-dasharray': [2, 2]});
  L('route-case', 'route', 'line', {'line-color': '#ffffff', 'line-width': 5}, round);   // line view: route in use, by trayecto
  L('route', 'route', 'line', {'line-color': ['get', 'c'], 'line-width': 2.5}, round);
  L('tr-good', 'tracks', 'line', {'line-color': COL.ink, 'line-width': 1.5, 'line-opacity': 0.45}, round, ['==', ['get', 'cls'], 'good']);
  L('tr-unmatched', 'tracks', 'line', {'line-color': COL.ink, 'line-width': 2, 'line-opacity': 0.8, 'line-dasharray': [2, 2]}, {}, ['==', ['get', 'cls'], 'unmatched']);
  L('tr-suspect', 'tracks', 'line', {'line-color': COL.suspect, 'line-width': 1.75, 'line-opacity': 0.6}, round, ['==', ['get', 'cls'], 'suspect']);
  L('sel-case', 'sel', 'line', {'line-color': '#ffffff', 'line-width': 7}, round);
  L('sel-line', 'sel', 'line', {'line-color': ['match', ['get', 'cls'], 'suspect', COL.suspect, COL.ink], 'line-width': 3.5}, round);
  L('stops', 'stops', 'circle', {'circle-radius': 3.5, 'circle-color': '#ffffff', 'circle-stroke-color': COL.ink, 'circle-stroke-width': 1.5});
  L('pos', 'pos', 'circle', {'circle-radius': 4, 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 0.75});
  // the selected trayecto's corrected route, above the positions so they never hide it
  // (thinner than the 8 px position dots, which stay visible on both sides)
  L('fix-case', 'fix', 'line', {'line-color': '#ffffff', 'line-width': 4.5}, round);
  L('fix', 'fix', 'line', {'line-color': COL.fix, 'line-width': 2.5}, round);
  L('fix-stale', 'fix', 'line', {'line-color': COL.fixCase, 'line-width': 2.5, 'line-dasharray': [1.5, 1.5]});
  L('fixchg-case', 'fixchg', 'line', {'line-color': '#ffffff', 'line-width': 8}, round);
  L('fixchg', 'fixchg', 'line', {'line-color': COL.fix, 'line-width': 5.5}, round);
  L('events', 'events', 'circle', {'circle-radius': 8, 'circle-color': 'rgba(0,0,0,0)', 'circle-stroke-color': COL.suspect, 'circle-stroke-width': 2.5});
  const text = {'text-font': ['Noto Sans Regular'], 'text-size': 12, 'text-field': ['get', 'label'], 'text-allow-overlap': true};
  L('km', 'km', 'circle', {'circle-radius': 2.5, 'circle-color': COL.ink});
  L('km-label', 'km', 'symbol', {'text-color': COL.ink, 'text-halo-color': '#ffffff', 'text-halo-width': 1.5}, {...text, 'text-offset': [0, -1], 'text-anchor': 'bottom'});
  L('focusends', 'focusends', 'symbol', {'text-color': COL.ink, 'text-halo-color': '#ffffff', 'text-halo-width': 2},
    {...text, 'text-size': 13, 'text-offset': [0, 1.1], 'text-anchor': 'top'});
  map.on('click', onMapClick);
  map.on('mousemove', e => {
    const b = [[e.point.x - 6, e.point.y - 6], [e.point.x + 6, e.point.y + 6]];
    const layers = ['events', 'pos', 'stops', ...TRACK_LAYERS, 'ctx-tray', 'ctx-lines'].filter(l => map.getLayer(l) && map.getLayoutProperty(l, 'visibility') !== 'none');
    map.getCanvas().style.cursor = map.queryRenderedFeatures(b, {layers}).length ? 'pointer' : '';
  });
}

// ---------- data ----------
async function getDoc(code) {
  if (!S.docs[code]) S.docs[code] = await (await fetch(`data/${code}.json`)).json();
  return S.docs[code];
}

async function selectLine(code, opt = {}) {
  const doc = await getDoc(code);
  S.doc = doc; S.track = -1; S.byTrack = doc.tracks.map(() => []);
  doc.fixes.t.forEach((_, i) => { const k = doc.fixes.track[i]; if (k >= 0) S.byTrack[k].push(i); });
  doc.trayectos.forEach(t => { t.cum = cumul(t.api); });
  $('line').value = code;
  $('tray').innerHTML = '<option value="-1">All trayectos</option>' + doc.trayectos.map((t, i) =>
    `<option value="${i}">${t.code}: ${esc(t.desc)}${t.fix ? (t.fix.status === 'applied' ? ' (corrected)' : ' (correction stale)') : ''}</option>`).join('');
  let ti = opt.tray != null ? doc.trayectos.findIndex(t => t.code === opt.tray) : -1;
  if (opt.focus && ti < 0) {   // a stretch without a trayecto: take the trayecto of the listed stretch it matches
    const f = S.idx.focus.find(f => f.line === code && Math.abs(f.a - opt.focus.a) < 5 && Math.abs(f.b - opt.focus.b) < 5 && f.route === (opt.focus.route || 'api'));
    if (f) ti = doc.trayectos.findIndex(t => t.code === f.tray);
  }
  S.tray = ti; $('tray').value = String(ti); S.iso = -1;
  S.focus = opt.focus && ti >= 0 ? opt.focus : null;
  // trayecto colors: by positions over the whole recording, so the window and filters never repaint them
  const cnt = doc.trayectos.map((_, i) => 0); doc.fixes.tray.forEach(v => { if (v >= 0) cnt[v]++; });
  S.count = cnt; S.color = doc.trayectos.map(() => CAT_OTHER);
  cnt.map((n, i) => [n, i]).filter(([n]) => n > 0).sort((a, b) => b[0] - a[0] || a[1] - b[1]).slice(0, CAT.length).forEach(([, i], j) => { S.color[i] = CAT[j]; });
  if (opt.from != null) S.from = opt.from;
  if (opt.to != null) S.to = opt.to;
  const pos = fc(doc.fixes.t.map((t, i) => ptF(doc.fixes.lat[i], doc.fixes.lon[i],
    {i, t, k: doc.fixes.track[i], tr: doc.fixes.tray[i], da: doc.fixes.da[i], dc: doc.fixes.dc[i]})));
  map.getSource('pos').setData(pos);
  const stops = Object.entries(doc.stops).map(([c, [n, la, lo]]) => ptF(la, lo, {c, n, trs: `,${doc.trayectos.map((t, i) => t.stops.includes(c) ? i : -1).filter(i => i >= 0).join(',')},`}));
  map.getSource('stops').setData(fc(stops));
  map.getSource('api').setData(fc(doc.trayectos.map((t, i) => lineF(t.api, {tr: i}))));
  map.getSource('apichg').setData(fc(doc.trayectos.flatMap((t, i) => t.fix ? t.fix.api_parts.map(p => lineF(p, {tr: i})) : [])));
  map.getSource('route').setData(fc(doc.trayectos.map((t, i) => lineF(t.fix && t.fix.status === 'applied' ? t.fix.pts : t.api, {tr: i, c: S.color[i]}))));
  map.getSource('fix').setData(fc(doc.trayectos.flatMap((t, i) => t.fix ? [lineF(t.fix.pts, {tr: i, status: t.fix.status})] : [])));
  map.getSource('fixchg').setData(fc(doc.trayectos.flatMap((t, i) => t.fix ? t.fix.fix_parts.map(p => lineF(p, {tr: i, status: t.fix.status})) : [])));
  const hasFix = doc.trayectos.some(t => t.fix);
  document.querySelectorAll('#distto input').forEach(r => { r.disabled = r.value === 'dc' && !hasFix; });
  if (!hasFix && S.dist === 'dc') { S.dist = 'da'; document.querySelector('#distto input[value="da"]').checked = true; }
  popup.remove();
  if (opt.track != null) { const k = doc.tracks.findIndex(t => t.id === +opt.track); if (k >= 0) S.track = k; }
  refresh();
  if (S.focus) fitFocus(); else if (S.track >= 0 && opt.zoomTrack !== false) zoomTrack(); else fitRoutes();
}

function focusRoute() { const t = S.doc.trayectos[S.tray]; return S.focus.route === 'fix' && t.fix ? t.fix.pts : t.api; }
function routesShown() { return fTray() >= 0 ? [S.doc.trayectos[fTray()]] : S.doc.trayectos; }
function fitRoutes() { const b = bounds(routesShown().flatMap(t => t.api)); if (!b.isEmpty()) map.fitBounds(b, {padding: 40, duration: 0}); }
function fitFocus() {   // the stretch with a margin of half its size around it, so the roads next to it show
  const b = bounds(slice(focusRoute(), S.focus.a, S.focus.b)), sw = b.getSouthWest(), ne = b.getNorthEast();
  const dx = Math.max((ne.lng - sw.lng) / 2, 0.003), dy = Math.max((ne.lat - sw.lat) / 2, 0.002);
  map.fitBounds([[sw.lng - dx, sw.lat - dy], [ne.lng + dx, ne.lat + dy]], {padding: 20, duration: 0});
}

const fTray = () => S.tray >= 0 ? S.tray : S.iso;   // the trayecto selected, or isolated in the line view (-1: all)

// A track's state in the current window: its positions, events of the selected kinds, and class.
function trackInfo(k) {
  const F = S.doc.fixes, ft = fTray();
  const idx = S.byTrack[k].filter(i => F.t[i] >= S.from && F.t[i] <= S.to);
  const onTray = ft < 0 ? idx : idx.filter(i => F.tray[i] === ft);
  if (!onTray.length) return null;
  const ev = S.doc.tracks[k].ev.filter(e => S.kinds[e[0]] && F.t[e[1]] >= S.from && F.t[e[1]] <= S.to);
  const matched = idx.filter(i => F.trip[i] >= 0).length;
  return {k, idx, onTray, ev, matched, cls: ev.length ? 'suspect' : matched ? 'good' : 'unmatched', t0: F.t[idx[0]], t1: F.t[idx[idx.length - 1]]};
}

// Polyline pieces of a track: break at gaps over 5 minutes or 500 m (a straight line would cut across the map) and, when a
// trayecto is selected, at positions reported on another trayecto.
function pieces(idx) {
  const F = S.doc.fixes, ft = fTray(), out = []; let cur = [];
  const far = (i, j) => Math.hypot((F.lon[i] - F.lon[j]) * KX, (F.lat[i] - F.lat[j]) * KY) > 500;
  for (const i of idx) {
    const prev = cur[cur.length - 1];
    if (prev != null && (F.t[i] - F.t[prev] > 300 || far(i, prev) || (ft >= 0 && F.tray[i] !== ft))) { if (cur.length > 1) out.push(cur); cur = []; }
    if (ft < 0 || F.tray[i] === ft) cur.push(i);
  }
  if (cur.length > 1) out.push(cur);
  return out.map(p => p.map(i => [F.lat[i], F.lon[i]]));
}

// ---------- refresh ----------
function refresh() {
  const D = S.doc, F = D.fixes;
  const vis = (id, on) => map.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');
  const lineView = S.tray < 0, win = [['>=', ['get', 't'], S.from], ['<=', ['get', 't'], S.to]];
  const trF = S.tray >= 0 ? ['==', ['get', 'tr'], S.tray] : S.iso >= 0 ? ['==', ['get', 'tr'], S.iso] : true;
  ['api', 'apichg', 'route-case', 'route'].forEach(id => map.setFilter(id, trF));
  ['fix', 'fixchg-case', 'fixchg'].forEach(id => map.setFilter(id, ['all', trF, ['==', ['get', 'status'], 'applied']]));
  map.setFilter('fix-case', trF);
  map.setFilter('fix-stale', ['all', trF, ['==', ['get', 'status'], 'stale']]);
  map.setFilter('stops', fTray() >= 0 ? ['in', `,${fTray()},`, ['get', 'trs']] : null);
  ['api', 'apichg'].forEach(id => vis(id, S.show.api));
  ['fix-case', 'fix', 'fix-stale', 'fixchg-case', 'fixchg'].forEach(id => vis(id, S.show.fix && !lineView));
  ['route-case', 'route'].forEach(id => vis(id, S.show.fix && lineView));
  vis('stops', S.show.stops); vis('pos', S.show.pos);
  vis('ctx-tray', S.show.other && !lineView); vis('ctx-lines', S.show.lines && !!S.others);
  map.setFilter('ctx-tray', ['all', ...win, ['!=', ['get', 'tr'], S.tray]]);
  map.setFilter('ctx-lines', ['all', ...win, ['!=', ['get', 'line'], D.line]]);
  $('distto').disabled = lineView;
  document.querySelector('[data-show="other"]').disabled = lineView;
  $('fixlabel').textContent = lineView ? 'Routes by trayecto (corrected where applied)' : 'Corrected route';
  vis('km', S.show.km && !lineView); vis('km-label', S.show.km && !lineView);
  ['tr-good', 'tr-unmatched', 'tr-suspect', 'sel-case', 'sel-line'].forEach(id => vis(id, S.show.tracks));
  map.setFilter('pos', ['all', ...win, trF]);
  const d = S.dist === 'dc' ? ['case', ['>=', ['get', 'dc'], 0], ['get', 'dc'], ['get', 'da']] : ['get', 'da'];
  map.setPaintProperty('pos', 'circle-color', lineView ? ['match', ['get', 'tr'], ...S.color.flatMap((c, i) => [i, c]), CAT_OTHER]
    : ['case', ['<', ['get', 'da'], 0], COL.none, ['step', d, COL.ramp[0], BINS[0], COL.ramp[1], BINS[1], COL.ramp[2], BINS[2], COL.ramp[3]]]);
  map.setPaintProperty('pos', 'circle-radius', lineView ? 3.5 : ['step', d, 4, BINS[2], 5]);
  const sel = S.track >= 0 ? ['case', ['==', ['get', 'k'], S.track], 1, 0.15] : 0.9;
  map.setPaintProperty('pos', 'circle-opacity', sel); map.setPaintProperty('pos', 'circle-stroke-opacity', sel);
  ['tr-good', 'tr-unmatched', 'tr-suspect'].forEach((id, j) => map.setPaintProperty(id, 'line-opacity',
    S.track >= 0 ? ['case', ['==', ['get', 'k'], S.track], 0, 0.12] : [0.45, 0.8, 0.6][j]));

  // km marks and the focus stretch on the selected trayecto
  const t = S.tray >= 0 ? D.trayectos[S.tray] : null;
  const marks = [];
  if (t) for (let m = 1000; m < t.len; m += 1000) { const [la, lo] = at(t.api, t.cum, m); marks.push(ptF(la, lo, {label: `${m / 1000} km`})); }
  map.getSource('km').setData(fc(marks));
  if (S.focus && t) {
    const p = slice(focusRoute(), S.focus.a, S.focus.b), a = p[0], b = p[p.length - 1];
    map.getSource('focus').setData(fc([lineF(p)]));
    map.getSource('focusends').setData(fc([ptF(a[0], a[1], {label: `${t.code}: ${km(S.focus.a)}`}), ptF(b[0], b[1], {label: `${t.code}: ${km(S.focus.b)}`})]));
  } else { map.getSource('focus').setData(fc([])); map.getSource('focusends').setData(fc([])); }

  // tracks in the window
  S.info = D.tracks.map((_, k) => trackInfo(k));
  const shown = S.info.filter(x => x && S.classes[x.cls]);
  map.getSource('tracks').setData(fc(shown.flatMap(x => pieces(x.idx).map(c => lineF(c, {k: x.k, cls: x.cls})))));
  const si = S.track >= 0 ? S.info[S.track] : null;
  map.getSource('sel').setData(fc(si ? pieces(si.idx).map(c => lineF(c, {k: si.k, cls: si.cls})) : []));
  const evs = si ? [si] : S.show.events ? shown : [];
  map.getSource('events').setData(fc(evs.flatMap(x => x.ev.map((e, j) => ptF(F.lat[e[1]], F.lon[e[1]], {k: x.k, j, kind: e[0], i: e[1]})))));

  $('fromv').textContent = hm(S.from); $('tov').textContent = hm(S.to);
  $('from').value = S.from; $('to').value = S.to;
  focusList(); traySummary(); trayLegend(); legend(); trackList(); panel(); writeHash();
}

// Stretches to check on this line (from index.json), with the positions near them and the count expected from their length.
function focusList() {
  const I = S.idx, R = I.rules, D = S.doc;
  const items = I.focus.map((f, j) => [f, j]).filter(([f]) => f.line === D.line);
  $('focus').innerHTML = `<p class="note">${items.length ? 'Stretches to check on this line' : 'No stretches to check on this line'}: corrections, known problems, ` +
    `and stretches of at least ${R.gap_m} m with no position of the trayecto within ${R.near_m} m where ${R.gap_n} or more were expected. ` +
    'Expected counts assume positions spread evenly along the route.</p>' + items.map(([f, j]) => {
    const on = S.focus && S.tray >= 0 && D.trayectos[S.tray].code === f.tray && S.focus.a === f.a && S.focus.b === f.b && (S.focus.route || 'api') === f.route;
    const near = [f.near_api != null && `the API stretch ${fmt(f.near_api)} (about ${fmt(f.exp_api)} expected)`,
      f.near_fix != null && `the corrected stretch ${fmt(f.near_fix)} (about ${fmt(f.exp_fix)} expected)`].filter(Boolean).join(', ');
    return `<button type="button" data-f="${j}" class="${on ? 'on' : ''}">${trayName(f.tray)}<br>${km(f.a)} to ${km(f.b)}${f.route === 'fix' ? ' of the corrected route' : ''}: ${esc(f.label)}` +
      `<br><span class="note">Positions within ${R.near_m} m of ${near}.</span></button>`;
  }).join('');
}

const trayName = code => { const t = S.doc.trayectos.find(x => x.code === code); return `<b>${code}</b> (${t ? esc(t.desc) : 'unknown'})`; };

// Line view: one row per trayecto with its color and position count; a click shows that trayecto only, "View" selects it.
function trayLegend() {
  const D = S.doc;
  if (S.tray >= 0) { $('traylegend').innerHTML = ''; return; }
  const sw = c => `<svg width="26" height="12" viewBox="0 0 26 12"><line x1="1" x2="25" y1="6" y2="6" stroke="#fff" stroke-width="5" stroke-linecap="round"/>` +
    `<line x1="1" x2="25" y1="6" y2="6" stroke="${c}" stroke-width="2.5" stroke-linecap="round"/><circle cx="13" cy="6" r="3.5" fill="${c}" stroke="#fff" stroke-width="0.75"/></svg>`;
  const order = D.trayectos.map((t, i) => i).sort((a, b) => S.count[b] - S.count[a] || a - b);
  $('traylegend').innerHTML = '<p class="note">Positions and routes by reported trayecto. Click a trayecto to show it alone.</p>' + order.map(i => {
    const t = D.trayectos[i];
    return `<div class="tl ${S.iso >= 0 && S.iso !== i ? 'dim' : ''}"><button type="button" class="iso ${S.iso === i ? 'on' : ''}" data-i="${i}">${sw(S.color[i])}` +
      `<span><b>${t.code}</b> ${esc(t.desc)}${t.fix ? (t.fix.status === 'applied' ? ', corrected' : ', correction stale') : ''}</span>` +
      `<span class="n num">${fmt(S.count[i])}</span></button><button type="button" class="view" data-i="${i}">View</button></div>`;
  }).join('');
}

// Positions of every other line, loaded once when the toggle is first turned on (all line files, about 3.5 MB).
async function loadOthers() {
  const docs = await Promise.all(S.idx.lines.map(l => getDoc(l.code)));
  S.others = fc(docs.flatMap(d => d.fixes.t.map((t, i) => ptF(d.fixes.lat[i], d.fixes.lon[i], {t, line: d.line, i}))));
  map.getSource('others').setData(S.others);
}

function traySummary() {
  const D = S.doc, F = D.fixes, out = [];
  const ft = fTray(), sel = F.t.map((_, i) => i).filter(i => F.t[i] >= S.from && F.t[i] <= S.to && (ft < 0 || F.tray[i] === ft));
  const stat = key => {
    const ds = sel.map(i => key === 'dc' && F.dc[i] < 0 ? F.da[i] : F[key][i]).filter(v => v >= 0).sort((a, b) => a - b);
    if (!ds.length) return 'no positions';
    return `median ${ds[ds.length >> 1]} m, ${pct(ds.filter(v => v > 30).length / ds.length)} over 30 m, <b>${pct(ds.filter(v => v > 100).length / ds.length)} over 100 m</b>`;
  };
  out.push(`${fmt(sel.length)} positions ${S.tray >= 0 ? 'reported on this trayecto' : ft >= 0 ? `reported on ${trayName(S.doc.trayectos[ft].code)}` : 'on this line'} in the window. Distance to the API route: ${stat('da')}.`);
  const fixes = routesShown().filter(t => t.fix);
  if (fixes.length) out.push(`Distance to the corrected route${S.tray < 0 ? ' (API route where there is no correction)' : ''}: ${stat('dc')}.`);
  for (const t of fixes) {
    const ch = t.fix.changed.map(([a, b]) => `${km(a)} to ${km(b)}`).join(', ');
    out.push(t.fix.status === 'applied' ? `Correction of ${trayName(t.code)} applied in the build${ch ? `, changed ${ch} of the API route` : ''}. ${esc(t.fix.note || '')}`
      : `Correction of ${trayName(t.code)} is stale: the API route changed after it was made, so the build ignores it.`);
  }
  $('traysum').innerHTML = out.map(s => `<p>${s}</p>`).join('');
}

const badge = cls => `<span class="badge ${cls}"><i aria-hidden="true">${CLS[cls]}</i>${cls}</span>`;
function evCounts(ev) {
  const c = {}; ev.forEach(e => { c[e[0]] = (c[e[0]] || 0) + 1; });
  return Object.keys(KIND).filter(k => c[k]).map(k => plural(c[k], KIND[k])).join(', ');
}

function trackList() {
  const order = {suspect: 0, unmatched: 1, good: 2};
  const rows = S.info.filter(x => x && S.classes[x.cls]).sort((a, b) => order[a.cls] - order[b.cls] || b.ev.length - a.ev.length || a.t0 - b.t0);
  const n = {suspect: 0, unmatched: 0, good: 0}; S.info.forEach(x => { if (x) n[x.cls]++; });
  $('clsfilter').innerHTML = Object.keys(CLS).map(c => `<label><input type="checkbox" data-cls="${c}" ${S.classes[c] ? 'checked' : ''}> ${badge(c)} <span class="num">${n[c]}</span></label>`).join('');
  $('tracks').tBodies[0].innerHTML = rows.map(x => `<tr data-k="${x.k}" class="${x.k === S.track ? 'sel' : ''}"><td>${badge(x.cls)}</td>
    <td>${S.doc.tracks[x.k].id}</td><td class="num">${hm(x.t0)} to ${hm(x.t1)}</td><td class="r">${fmt(x.onTray.length)}</td><td>${evCounts(x.ev) || (x.cls === 'unmatched' ? 'no trip' : '')}</td></tr>`).join('')
    || '<tr><td colspan="5" class="note">No tracks in this window.</td></tr>';
}

// ---------- selected track panel ----------
function panel() {
  const x = S.track >= 0 ? S.info[S.track] : null;
  $('panel').hidden = !x;
  if (!x) return;
  const D = S.doc, F = D.fixes;
  const trips = new Set(x.idx.map(i => F.trip[i]).filter(p => p >= 0));
  $('pbadge').innerHTML = badge(x.cls);
  $('ptitle').textContent = `Track ${D.tracks[x.k].id}`;
  $('psub').textContent = `${hm(x.t0)} to ${hm(x.t1)}, ${fmt(x.idx.length)} positions, ${fmt(x.matched)} with a trip, ${plural(trips.size, ['trip', 'trips'])}`;
  drawChart(x);
  $('evlist').innerHTML = x.ev.length ? `<table><thead><tr><th>Time</th><th>Event</th><th>Detail</th></tr></thead><tbody>${
    x.ev.map((e, j) => `<tr data-i="${e[1]}"><td class="num">${hms(F.t[e[1]])}</td><td>${KIND[e[0]][0]}</td><td>${evText(e)}</td></tr>`).join('')}</tbody></table>`
    : `<p class="note">${x.cls === 'unmatched' ? 'No position of this track got a trip in the window.' : 'No suspect events of the selected kinds in the window.'}</p>`;
}

const tripName = p => { const T = S.doc.trips[p]; return `${hm(T.dep)} ${S.doc.trayectos[T.tray] ? S.doc.trayectos[T.tray].code : T.id.split('_')[1]}`; };
function evText(e) {
  const F = S.doc.fixes, i = e[1];
  if (e[0] === 'jump') return `delay ${mmss(F.delay[i] - e[2])} to ${mmss(F.delay[i])} on trip ${tripName(F.trip[i])}`;
  if (e[0] === 'off') return `${plural(e[3], ['position', 'positions'])}, up to ${fmt(e[2])} m from the route of trip ${tripName(F.trip[i])}`;
  if (e[0] === 'tray') return `${plural(e[2], ['position', 'positions'])} on trip ${tripName(F.trip[i])} while the bus reports ${S.doc.trayectos[F.tray[i]].code}`;
  return `trip ${tripName(e[2])} to ${tripName(F.trip[i])}`;
}

function ticks(lo, hi, n) {
  const span = Math.max(hi - lo, 1e-9), raw = span / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map(s => s * mag).find(s => s >= raw);
  const out = []; for (let v = Math.floor(lo / step) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(6));
  if (out[out.length - 1] < hi) out.push(out[out.length - 1] + step);
  return out;
}

function drawChart(x) {
  const D = S.doc, F = D.fixes, T = D.trips;
  const W = 480, L = 104, R = 10, top = 18, Hd = 120;
  const t0 = x.t0, t1 = Math.max(x.t1, x.t0 + 60);
  const X = t => L + (t - t0) / (t1 - t0) * (W - L - R);
  const wd = x.idx.filter(i => F.trip[i] >= 0);
  const ds = wd.map(i => F.delay[i] / 60);
  const ys = ticks(Math.min(0, ...ds), Math.max(1, ...ds), 4), lo = ys[0], hi = ys[ys.length - 1];
  const Y = v => top + (hi - v) / (hi - lo) * Hd;
  const rows = [...new Set(wd.map(i => F.trip[i]))].sort((a, b) => T[a].dep - T[b].dep || a - b);
  const rowH = 14, laneTop = top + Hd + 34, H = laneTop + rows.length * rowH + 6;
  const tstep = [300, 600, 900, 1800, 3600, 7200].find(s => (t1 - t0) / s <= 6) || 7200;
  const svg = [`<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="Delay and published trip over time">`];
  svg.push(`<text x="${L}" y="${top - 6}" fill="${COL.ink2}" font-size="12">Delay of the published trip (min)</text>`);
  for (const v of ys) svg.push(`<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="${v === 0 ? COL.axis : COL.grid}"/>`,
    `<text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end" fill="${COL.ink2}" font-size="11">${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v)}</text>`);
  for (let t = Math.ceil(t0 / tstep) * tstep; t <= t1; t += tstep) svg.push(`<line x1="${X(t)}" x2="${X(t)}" y1="${top + Hd}" y2="${top + Hd + 4}" stroke="${COL.axis}"/>`,
    `<text x="${X(t)}" y="${top + Hd + 16}" text-anchor="middle" fill="${COL.ink2}" font-size="11">${hm(t)}</text>`);
  let d = '';
  wd.forEach((i, j) => { const p = wd[j - 1]; const cont = p != null && F.trip[p] === F.trip[i] && F.t[i] - F.t[p] <= 180;
    d += `${cont ? 'L' : 'M'}${X(F.t[i]).toFixed(1)},${Y(F.delay[i] / 60).toFixed(1)}`; });
  svg.push(`<path d="${d}" fill="none" stroke="${COL.series}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`);
  for (const e of x.ev) { const i = e[1]; svg.push(`<circle cx="${X(F.t[i])}" cy="${F.trip[i] >= 0 ? Y(F.delay[i] / 60) : Y(0)}" r="4.5" fill="#fff" stroke="${COL.suspect}" stroke-width="2"/>`); }
  svg.push(`<text x="${L}" y="${laneTop - 8}" fill="${COL.ink2}" font-size="12">Published trip (scheduled departure, trayecto)</text>`);
  rows.forEach((p, r) => {
    const y = laneTop + r * rowH;
    svg.push(`<text x="${L - 6}" y="${y + 10}" text-anchor="end" fill="${COL.ink}" font-size="11">${tripName(p)}</text>`,
      `<line x1="${L}" x2="${W - R}" y1="${y + rowH / 2}" y2="${y + rowH / 2}" stroke="${COL.grid}"/>`);
    let a = null, b = null;
    const flush = () => { if (a != null) svg.push(`<rect x="${X(F.t[a])}" y="${y + 3}" width="${Math.max(2, X(F.t[b]) - X(F.t[a]))}" height="${rowH - 6}" rx="2" fill="${COL.series}"/>`); a = b = null; };
    for (const i of wd) {
      if (F.trip[i] !== p) { flush(); continue; }
      if (b != null && F.t[i] - F.t[b] > 180) flush();
      if (a == null) a = i; b = i;
    }
    flush();
  });
  svg.push(`<line id="xh" y1="${top}" y2="${H - 4}" stroke="${COL.ink}" stroke-width="1" visibility="hidden"/>`,
    `<circle id="xd" r="4" fill="${COL.series}" stroke="#fff" stroke-width="2" visibility="hidden"/>`,
    `<rect x="${L}" y="${top}" width="${W - L - R}" height="${H - top}" fill="transparent" id="hit"/>`, '</svg>');
  $('chart').innerHTML = svg.join('');
  const hit = $('hit'), xh = $('xh'), xd = $('xd'), tip = $('tip');
  const nearest = ev => {
    const r = hit.getBoundingClientRect(), t = t0 + (ev.clientX - r.left) / r.width * (t1 - t0);
    let best = x.idx[0]; for (const i of x.idx) if (Math.abs(F.t[i] - t) < Math.abs(F.t[best] - t)) best = i;
    return best;
  };
  hit.addEventListener('mousemove', ev => {
    const i = nearest(ev), cx = X(F.t[i]);
    xh.setAttribute('x1', cx); xh.setAttribute('x2', cx); xh.setAttribute('visibility', 'visible');
    if (F.trip[i] >= 0) { xd.setAttribute('cx', cx); xd.setAttribute('cy', Y(F.delay[i] / 60)); xd.setAttribute('visibility', 'visible'); } else xd.setAttribute('visibility', 'hidden');
    tip.innerHTML = `${hms(F.t[i])}<br>${F.trip[i] >= 0 ? `trip ${tripName(F.trip[i])}, delay ${mmss(F.delay[i])}, ${STATUS[F.st[i]]}` : 'no trip'}<br>${F.da[i] >= 0 ? `${F.da[i]} m from the API route` : ''}`;
    const pr = $('panel').getBoundingClientRect();
    tip.hidden = false; tip.style.left = `${ev.clientX - pr.left + 14}px`; tip.style.top = `${ev.clientY - pr.top + $('panel').scrollTop + 10}px`;
  });
  hit.addEventListener('mouseleave', () => { xh.setAttribute('visibility', 'hidden'); xd.setAttribute('visibility', 'hidden'); tip.hidden = true; });
  hit.addEventListener('click', ev => focusFix(nearest(ev)));
}

function selectTrack(k, zoom = false) {
  S.track = k; popup.remove(); refresh();
  if (zoom && k >= 0) zoomTrack();
}
function zoomTrack() { const x = S.info[S.track]; if (x) map.fitBounds(bounds(x.idx.map(i => [S.doc.fixes.lat[i], S.doc.fixes.lon[i]])), {padding: 60, maxZoom: 16}); }
function focusFix(i) {
  const F = S.doc.fixes;
  map.easeTo({center: [F.lon[i], F.lat[i]], zoom: Math.max(map.getZoom(), 15.5)});
  fixPopup(i, [F.lon[i], F.lat[i]]);
}

// ---------- popups ----------
function fixHTML(i) {
  const D = S.doc, F = D.fixes, t = D.trayectos[F.tray[i]], k = F.track[i];
  const rows = [['Reported trayecto', t ? `${t.code}: ${esc(t.desc)}` : 'unknown'], ['Speed', `${F.spd[i]} km/h, heading ${F.hdg[i]}°`]];
  if (F.da[i] >= 0) rows.push(['API route', `${fmt(F.da[i])} m away, nearest point at ${km(F.m[i])}`]);
  if (F.dc[i] >= 0) rows.push(['Corrected route', `${fmt(F.dc[i])} m away`]);
  if (F.trip[i] >= 0) { const T = D.trips[F.trip[i]]; rows.push(['Published trip', `${tripName(F.trip[i])} to ${esc(T.head)} (${hm(T.dep)} to ${hm(T.arr)})`],
    ['Delay', `${mmss(F.delay[i])} (${STATUS[F.st[i]]})`]); }
  else rows.push(['Published trip', 'none']);
  return `<strong class="num">${hms(F.t[i])}</strong> ${k >= 0 ? `<a data-k="${k}">track ${D.tracks[k].id}</a>` : ''}<dl>${rows.map(([a, b]) => `<dt>${a}</dt><dd>${b}</dd>`).join('')}</dl>`;
}
function fixPopup(i, lngLat, head = '') {
  popup.setLngLat(lngLat).setHTML(head + fixHTML(i)).addTo(map);
  popup.getElement().querySelectorAll('a[data-k]').forEach(a => a.addEventListener('click', () => selectTrack(+a.dataset.k)));
}
function onMapClick(e) {
  const b = [[e.point.x - 7, e.point.y - 7], [e.point.x + 7, e.point.y + 7]];
  const near = fs => fs.reduce((best, f) => { const p = map.project(f.geometry.coordinates), d = Math.hypot(p.x - e.point.x, p.y - e.point.y); return !best || d < best[0] ? [d, f] : best; }, null)[1];
  const q = layers => map.queryRenderedFeatures(b, {layers: layers.filter(l => map.getLayoutProperty(l, 'visibility') !== 'none')});
  let f = q(['events']);
  if (f.length) { const p = near(f).properties, ev = S.info[p.k].ev[p.j]; return fixPopup(p.i, e.lngLat, `<p><span class="badge suspect"><i>!</i>${KIND[ev[0]][0]}</span>: ${evText(ev)}</p>`); }
  f = q(['pos']);
  if (f.length) return fixPopup(near(f).properties.i, e.lngLat);
  f = q(['stops']);
  if (f.length) {
    const p = near(f).properties, D = S.doc;
    const where = D.trayectos.map(t => [t.code, t.stops.indexOf(p.c)]).filter(([, j]) => j >= 0).map(([c, j]) => `${c} stop ${j + 1}`).join(', ');
    return popup.setLngLat(e.lngLat).setHTML(`<strong>${esc(p.n)}</strong><dl><dt>Code</dt><dd>${p.c}</dd><dt>Order</dt><dd>${where}</dd></dl>`).addTo(map);
  }
  f = q(TRACK_LAYERS);
  if (f.length) return selectTrack(f[0].properties.k);
  f = q(['ctx-tray']);
  if (f.length) return fixPopup(near(f).properties.i, e.lngLat, '<p class="note">Position of another trayecto of this line</p>');
  f = q(['ctx-lines']);
  if (f.length) {
    const p = near(f).properties, d = S.docs[p.line], F = d.fixes, t = d.trayectos[F.tray[p.i]];
    return popup.setLngLat(e.lngLat).setHTML(`<p class="note">Position of another line</p><strong class="num">${hms(F.t[p.i])}</strong>` +
      `<dl><dt>Line</dt><dd>${d.panel}: ${esc(d.name)}</dd><dt>Trayecto</dt><dd>${t ? `${t.code}: ${esc(t.desc)}` : 'unknown'}</dd>` +
      `${F.da[p.i] >= 0 ? `<dt>Its API route</dt><dd>${fmt(F.da[p.i])} m away</dd>` : ''}</dl>`).addTo(map);
  }
}

// ---------- controls ----------
function legend() {
  const lineView = S.tray < 0;
  const sw = s => `<svg width="30" height="14" viewBox="0 0 30 14">${s}</svg>`;
  const ln = (c, w, extra = '') => sw(`<line x1="2" x2="28" y1="7" y2="7" stroke="${c}" stroke-width="${w}" stroke-linecap="round" ${extra}/>`);
  const cased = (c, w, cw) => sw(`<line x1="3" x2="27" y1="7" y2="7" stroke="#fff" stroke-width="${cw}" stroke-linecap="round"/><line x1="3" x2="27" y1="7" y2="7" stroke="${c}" stroke-width="${w}" stroke-linecap="round"/>`);
  const dot = (c, r = 4) => sw(`<circle cx="15" cy="7" r="${r}" fill="${c}" stroke="#fff" stroke-width="0.75"/>`);
  const items = [['h', 'Routes'], [ln(COL.api, 7, 'stroke-opacity="0.45"'), 'API route'],
    ...(lineView ? [[cased(CAT[0], 2.5, 5), 'Route the build uses, in the color of its trayecto (list above)']]
      : [[cased(COL.fix, 2.5, 4.5), 'Corrected route'], [ln(COL.fixCase, 2.5, 'stroke-dasharray="4.5 4.5" stroke-linecap="butt"'), 'Corrected route, stale (the build ignores it)'],
         [cased(COL.fix, 5.5, 8), 'New stretch of the corrected route']]),
    [ln(COL.ink, 2, 'stroke-dasharray="4 4" stroke-linecap="butt"'), 'API stretch a correction replaces'],
    [ln(COL.focus, 12, 'stroke-opacity="0.5"'), 'Stretch to check'],
    [sw(`<circle cx="15" cy="7" r="3.5" fill="#fff" stroke="${COL.ink}" stroke-width="1.5"/>`), 'Stop'],
    ...(lineView ? [['h', 'Positions, colored by reported trayecto (list above)']]
      : [['h', 'Positions of this trayecto, by distance to its route'], ...COL.ramp.map((c, j) => [dot(c, j === 3 ? 5 : 4), BIN_LABELS[j]]),
         [dot(COL.none), 'no route for the reported trayecto']]),
    ...(S.show.other && !lineView ? [[dot(CTX.tray, 2.5), 'positions of other trayectos of this line']] : []),
    ...(S.show.lines ? [[dot(CTX.lines, 2.5), 'positions of other lines']] : []),
    ['h', 'Tracks (the tracker’s buses), in the time window'],
    [ln(COL.suspect, 2.5), 'suspect'], [ln(COL.ink, 2, 'stroke-dasharray="4 4" stroke-linecap="butt"'), 'unmatched'],
    [ln(COL.ink, 1.5, 'stroke-opacity="0.45"'), 'good'],
    [sw(`<circle cx="15" cy="7" r="5.5" fill="none" stroke="${COL.suspect}" stroke-width="2.5"/>`), 'suspect event (selected track)']];
  $('legend').innerHTML = items.map(([a, b]) => a === 'h' ? `<div class="h">${b}</div>` : `<span>${a}</span><span>${b}</span>`).join('');
}

function setupControls() {
  const I = S.idx, R = I.rules;
  $('period').textContent = `Bus positions recorded on ${I.date} from ${hm(I.t0)} to ${hm(I.t1)} (Madrid time), ${fmt(I.fixes)} positions, replayed through the realtime tracker. ` +
    'Each position carries the trip the realtime feed published for it. A track is the tracker’s guess at one bus.';
  $('k-jump').textContent = `Delay jump over ${R.jump_s / 60} min`;
  $('k-off').textContent = `Position over ${R.off_m} m from its trip’s route`;
  $('k-switch').textContent = 'Trip change mid-route';
  $('k-tray').textContent = 'Also: trip on another trayecto than the bus reports';
  $('rule').textContent = `A track is suspect when, in the time window, the delay of its published trip jumps by more than ${R.jump_s / 60} min between consecutive positions, ` +
    `a position with a trip lies more than ${R.off_m} m from that trip’s route, or its trip changes more than ${R.end_m} m from the end of the old trip or the start of the new one. ` +
    'Unmatched: no position in the window got a trip. Good: neither.';
  $('about').textContent = `Unofficial check page for the STELA GTFS feeds. Recording ${I.recording}, data generated ${I.generated.replace('T', ' ')} by src/check_data.py.`;
  $('line').innerHTML = I.lines.map(l => `<option value="${l.code}">${l.panel}: ${esc(l.name)}</option>`).join('');
  for (const id of ['from', 'to']) { $(id).min = I.t0 - I.t0 % 60; $(id).max = I.t1 + 60 - I.t1 % 60; }
  S.from = +$('from').min; S.to = +$('to').max;
  $('focus').addEventListener('click', e => {
    const b = e.target.closest('button'), f = b && S.idx.focus[+b.dataset.f];
    if (f) selectLine(f.line, {tray: f.tray, focus: {a: f.a, b: f.b, route: f.route}});
  });
  $('line').addEventListener('change', e => selectLine(e.target.value));
  $('tray').addEventListener('change', e => { S.tray = +e.target.value; S.iso = -1; S.focus = null; refresh(); fitRoutes(); });
  $('from').addEventListener('input', e => { S.from = Math.min(+e.target.value, S.to - 60); refresh(); });
  $('to').addEventListener('input', e => { S.to = Math.max(+e.target.value, S.from + 60); refresh(); });
  $('whole').addEventListener('click', () => { S.from = +$('from').min; S.to = +$('to').max; refresh(); });
  document.querySelectorAll('[data-show]').forEach(c => c.addEventListener('change', async () => {
    S.show[c.dataset.show] = c.checked;
    if (c.dataset.show === 'lines' && c.checked && !S.others) { c.disabled = true; await loadOthers(); c.disabled = false; }
    refresh();
  }));
  $('traylegend').addEventListener('click', e => {
    const b = e.target.closest('button[data-i]'); if (!b) return;
    const i = +b.dataset.i;
    if (b.classList.contains('view')) { S.tray = i; S.iso = -1; S.focus = null; $('tray').value = String(i); refresh(); fitRoutes(); }
    else { S.iso = S.iso === i ? -1 : i; refresh(); }
  });
  document.querySelectorAll('[data-kind]').forEach(c => c.addEventListener('change', () => { S.kinds[c.dataset.kind] = c.checked; refresh(); }));
  document.querySelectorAll('#distto input').forEach(r => r.addEventListener('change', () => { S.dist = r.value; refresh(); }));
  $('clsfilter').addEventListener('change', e => { if (e.target.dataset.cls) { S.classes[e.target.dataset.cls] = e.target.checked; refresh(); } });
  $('tracks').addEventListener('click', e => { const r = e.target.closest('tr[data-k]'); if (r) selectTrack(+r.dataset.k === S.track ? -1 : +r.dataset.k, true); });
  $('evlist').addEventListener('click', e => { const r = e.target.closest('tr[data-i]'); if (r) focusFix(+r.dataset.i); });
  $('pclose').addEventListener('click', () => selectTrack(-1));
  $('pzoom').addEventListener('click', zoomTrack);
  $('overview').querySelector('tbody').innerHTML = I.lines.map(l => {
    const n = l.trayectos.reduce((s, t) => s + (t.dist ? t.dist.n : 0), 0), o = l.trayectos.reduce((s, t) => s + (t.dist ? t.dist.n * t.dist.over100 : 0), 0);
    return `<tr data-line="${l.code}"><td>${l.panel}</td><td class="r">${fmt(l.fixes)}</td><td class="r">${n ? pct(o / n) : ''}</td>` +
      `<td class="r">${I.focus.filter(f => f.line === l.code).length || ''}</td>` +
      `<td class="r">${l.classes.suspect}</td><td class="r">${l.classes.unmatched}</td><td class="r">${l.classes.good}</td></tr>`;
  }).join('') + '<tr><td colspan="7" class="note">Whole recording; tracks classed with the three default suspect criteria.</td></tr>';
  $('overview').addEventListener('click', e => { const r = e.target.closest('tr[data-line]'); if (r) selectLine(r.dataset.line); });
}

function writeHash() {
  const p = new URLSearchParams({line: S.doc.line});
  if (S.tray >= 0) p.set('tray', S.doc.trayectos[S.tray].code);
  if (S.from > +$('from').min || S.to < +$('to').max) { p.set('from', hm(S.from)); p.set('to', hm(S.to)); }
  if (S.track >= 0) p.set('track', S.doc.tracks[S.track].id);
  if (S.focus) { p.set('km', `${S.focus.a / 1000}-${S.focus.b / 1000}`); if (S.focus.route === 'fix') p.set('on', 'fix'); }
  if (S.show.other) p.set('other', '1');
  if (S.show.lines) p.set('lines', '1');
  history.replaceState(null, '', `#${p}`);
}

Promise.all([fetch('data/index.json').then(r => r.json()), new Promise(r => map.on('load', r))]).then(async ([idx]) => {
  S.idx = idx; setupLayers(); setupControls();
  const h = new URLSearchParams(location.hash.slice(1)), kmr = (h.get('km') || '').split('-').map(Number);
  for (const k of ['other', 'lines']) if (h.get(k) === '1') { S.show[k] = true; document.querySelector(`[data-show="${k}"]`).checked = true; }
  if (S.show.lines) await loadOthers();
  const line = idx.lines.some(l => l.code === h.get('line')) ? h.get('line') : idx.lines[0].code;
  selectLine(line, {tray: h.get('tray'), track: h.get('track'), from: parseHM(h.get('from')), to: parseHM(h.get('to')),
    focus: kmr.length === 2 && kmr.every(v => v >= 0) ? {a: kmr[0] * 1000, b: kmr[1] * 1000, route: h.get('on') === 'fix' ? 'fix' : 'api'} : null});
}).catch(err => { $('period').textContent = `Could not load the data: ${err}`; console.error(err); });
