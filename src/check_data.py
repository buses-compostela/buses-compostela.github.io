#!/usr/bin/env python3
"""Data for the route and tracking check page (site/check/).

Replays a recording of vehicle fixes through the tracker as rt_live.py does, with the route shapes and corrections the build uses,
and writes index.json plus one <line>.json per line: API and corrected routes, stops, every fix with its distance to the routes
and the trip the realtime feed published right after it, and the tracks (the tracker's buses) with their suspect events:
- jump: the delay of the same trip changes by more than JUMP_S between consecutive fixes of the track,
- off: fixes with a trip lie more than OFF_M from that trip's route (one event per run of such fixes),
- switch: the trip changes mid-route (the old trip was more than END_M from its end, or the new one more than END_M from its start),
- tray (not in the default definition): fixes whose trip runs on another trayecto than the one the bus reports (one event per run).
A track is suspect with any jump, off, or switch event, unmatched when none of its fixes got a trip, good otherwise. The page
recomputes these classes for the time window and the event kinds selected. index.json also lists stretches to check: corrected
stretches, KNOWN, and gaps (stretches with no position nearby), each with the positions near it and the count expected.

Usage: python src/check_data.py REC.jsonl[.gz] [--out site/check/data]
Reads $STELA_HOME/out/gtfs.zip (build it for the recording's date first), data/, and gtfs_parts/shapes/.
Times are seconds since midnight (Madrid) of the recording's first day.
"""
import argparse, bisect, csv, glob, gzip, io, json, math, os, statistics, sys, time, zipfile
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
import rt_server as R, shapes as SH, tracker as T

JUMP_S, OFF_M, END_M, NEAR_M = 600, 100, 800, 30
GAP_M, GAP_N = 300, 20   # stretches to check: at least GAP_M of route with no position within NEAR_M where GAP_N were expected
DEFAULT = ('jump', 'off', 'switch')   # event kinds in the default suspect definition
STATUS = ['', 'running', 'relaxed', 'layover', 'fallback']   # how Tracker.assignment found the trip
KNOWN = [('000021', '210001', 6850, 8300, 'API route leaves the road the buses use')]   # stretches to inspect (line, trayecto, m, m)
r5 = lambda v: round(v, 5)

class Poly:
    """Polyline in the metric frame of shapes.py: nearest point and slices by progress (m)."""
    def __init__(s, pts):
        s.pts = [tuple(p) for p in pts]
        s.xy = [SH.xy(*p) for p in s.pts]
        s.cum = [0.0]
        for a, b in zip(s.xy, s.xy[1:]): s.cum.append(s.cum[-1] + math.dist(a, b))

    def near(s, lat, lon, lo=0.0):
        """(distance m, progress m) of the closest point at progress >= lo."""
        x, y = SH.xy(lat, lon); best = (1e9, 0.0)
        for i in range(max(0, bisect.bisect_right(s.cum, lo) - 1), len(s.xy) - 1):
            (ax, ay), (bx, by) = s.xy[i], s.xy[i + 1]
            dx, dy = bx - ax, by - ay; L = dx * dx + dy * dy
            u = 0 if L == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L))
            d = math.hypot(x - ax - u * dx, y - ay - u * dy)
            if d < best[0]: best = (d, s.cum[i] + u * (s.cum[i + 1] - s.cum[i]))
        return best

    def at(s, m):
        i = min(max(bisect.bisect_right(s.cum, m) - 1, 0), len(s.pts) - 2)
        u = 0 if s.cum[i + 1] == s.cum[i] else max(0.0, min(1.0, (m - s.cum[i]) / (s.cum[i + 1] - s.cum[i])))
        (a, b), (c, d) = s.pts[i], s.pts[i + 1]
        return (a + u * (c - a), b + u * (d - b))

    def slice(s, a, b):
        return [[r5(v) for v in p] for p in [s.at(a)] + [p for p, m in zip(s.pts, s.cum) if a < m < b] + [s.at(b)]]

    def coords(s): return [[r5(a), r5(b)] for a, b in s.pts]

def load(path):
    """Fixes of a recording (plain or .gz), without repeats of (line, pos_time, lat, lon), in poll order."""
    seen, rows = set(), []
    with (gzip.open if path.endswith('.gz') else open)(path, 'rt') as fh:
        for l in fh:
            r = json.loads(l); k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in seen: continue
            seen.add(k); r['t'] = datetime.fromisoformat(r['pos_time']).replace(tzinfo=R.TZ).timestamp(); rows.append(r)
    rows.sort(key=lambda r: (r['poll'], r['pos_time']))
    return rows

def replay(rows):
    """Feeds the tracker poll by poll and returns, per fix, its track and the trip the feed publishes after that poll:
    {(line, t, lat, lon): (track id, trip or None, delay s, status index, progress m on the trip)}."""
    tk, fix, seen, polls = T.Tracker(), {}, {}, {}
    for r in rows: polls.setdefault(r['poll'], []).append(r)
    for poll, rs in polls.items():
        tk.associate([dict(line=r['line'], tray=r['tray'], lat=r['lat'], lon=r['lon'], spd=r['spd'] or 0, hdg=r['hdg'] or 0, t=r['t'])
                      for r in rs], datetime.fromisoformat(poll).timestamp())
        asg = tk.assignment()
        for tr in tk.tracks:
            n = seen.get(tr.id, 0)
            if len(tr.pts) == n: continue
            e = asg.get(tr.id); h = tr.hyp.get(e[0]) if e else None
            for t, la, lo, _ in tr.pts[n:]:
                fix[(tr.line, t, la, lo)] = (tr.id, e[0], e[1], STATUS.index(e[4]), h.prog if h else 0.0) if e else (tr.id, None, None, 0, 0.0)
            seen[tr.id] = len(tr.pts)
    return fix

def fix_stretch(api, cor, a, b):
    """Stretch of the corrected route between the points of the API route at a and b m (both lie on it when it was cut there)."""
    da, ma = cor.near(*api.at(a))
    db, mb = cor.near(*api.at(b), lo=ma)
    return cor.slice(ma, mb) if da < 30 and db < 30 and mb > ma else None

def corrections(api):
    """Corrections in gtfs_parts/shapes/, with their status in the build (applied, or stale when the API shape changed) and the
    changed stretches cut from both routes."""
    SH.trayectos()   # loads the shapes and fills SH.OVERRIDES
    out = {}
    for f in sorted(glob.glob(f'{HOME}/gtfs_parts/shapes/*.json')):
        tray = os.path.basename(f)[:-5]
        if tray not in api: continue
        c = json.load(open(f)); cor = Poly(c['points'])
        parts_api, parts_fix = [], []
        for a, b in c.get('changed', []):
            parts_api.append(api[tray].slice(a, b))
            f_ = fix_stretch(api[tray], cor, a, b)
            if f_: parts_fix.append(f_)
        out[tray] = dict(poly=cor, status='applied' if tray in SH.OVERRIDES['applied'] else 'stale', note=c.get('note', ''),
                         changed=c.get('changed', []), api_parts=parts_api, fix_parts=parts_fix)
    return out

def gaps(poly, pts, step=10.0):
    """Stretches (from m, to m) of a route with no position within NEAR_M, at least GAP_M long and long enough to expect GAP_N
    positions if they were spread evenly along the route. The route is sampled every `step` m."""
    cell = {}
    for la, lo in pts:
        x, y = SH.xy(la, lo); cell.setdefault((x // NEAR_M, y // NEAR_M), []).append((x, y))
    def covered(x, y):
        return any(math.hypot(x - px, y - py) <= NEAR_M for i in (-1, 0, 1) for j in (-1, 0, 1)
                   for px, py in cell.get((x // NEAR_M + i, y // NEAR_M + j), ()))
    out, start, L = [], None, poly.cum[-1]
    for k in range(int(L // step) + 2):
        m = min(k * step, L)
        if not covered(*SH.xy(*poly.at(m))): start = m if start is None else start
        elif start is not None: out.append((start, m)); start = None
    if start is not None: out.append((start, L))
    return [(a, b) for a, b in out if b - a >= GAP_M and len(pts) * (b - a) / L >= GAP_N]

def dist_stats(ds):
    ds = [d for d in ds if d >= 0]
    return dict(n=len(ds), median=round(statistics.median(ds)), over30=round(sum(d > 30 for d in ds) / len(ds), 4),
                over100=round(sum(d > 100 for d in ds) / len(ds), 4)) if ds else None

def events(idx, c, on_trip, prog, trips, act, trip_tray):
    """Suspect events of one track (fix indices idx, in time order) as ['jump', fix, delay change s], ['off', first fix, max m,
    fixes], ['switch', fix, old trip index], ['tray', first fix, fixes]."""
    ev, prev, run, run_j, trun, trun_j = [], None, None, -2, None, -2
    for j, i in enumerate(idx):
        p = c['trip'][i]
        if p >= 0 and on_trip[i] > OFF_M:
            if run_j == j - 1: run[2] = max(run[2], round(on_trip[i])); run[3] += 1
            else: run = ['off', i, round(on_trip[i]), 1]; ev.append(run)
            run_j = j
        if p >= 0 and c['tray'][i] >= 0 and trip_tray[p] != c['tray'][i]:
            if trun_j == j - 1: trun[2] += 1
            else: trun = ['tray', i, 1]; ev.append(trun)
            trun_j = j
        if p < 0: continue
        if prev is not None:
            q = c['trip'][prev]
            if p == q and abs(c['delay'][i] - c['delay'][prev]) > JUMP_S: ev.append(['jump', i, c['delay'][i] - c['delay'][prev]])
            elif p != q:
                old = act.get(trips[q].split('_')[1])
                if not (old and prog[prev] >= old.cum[-1] - END_M and prog[i] <= END_M): ev.append(['switch', i, q])
        prev = i
    return ev

def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('rec'); ap.add_argument('--out', default=f'{HOME}/site/check/data')
    a = ap.parse_args()
    t_start = time.time()
    rows = load(a.rec)
    day0 = datetime.fromisoformat(rows[0]['poll'][:10]).replace(tzinfo=R.TZ).timestamp()
    rows = [r for r in rows if r['t'] >= day0]       # the first poll can still list a position from before midnight
    day = datetime.fromtimestamp(day0, R.TZ)
    sod = lambda t: int(round(t - day0))
    fix = replay(rows)
    print(f'{len(rows)} fixes replayed in {time.time() - t_start:.0f} s', flush=True)

    lines = {l['codigo']: l for l in json.load(open(f'{HOME}/data/lines.json'))}
    trays = json.load(open(f'{HOME}/data/trayectos.json'))
    api = {os.path.basename(f)[:-5]: Poly(json.load(open(f))) for f in glob.glob(f'{HOME}/data/shapes/*.json')}
    cor = corrections(api)
    act = {k: (cor[k]['poly'] if k in cor and cor[k]['status'] == 'applied' else p) for k, p in api.items()}   # the route the build uses
    names = {r['stop_id']: r['stop_name'] for r in csv.DictReader(io.TextIOWrapper(zipfile.ZipFile(R.ZIP).open('stops.txt'), encoding='utf-8'))}

    os.makedirs(a.out, exist_ok=True)
    for f in glob.glob(f'{a.out}/*.json'): os.remove(f)
    index = dict(recording=os.path.basename(a.rec), date=str(day.date()), generated=datetime.now(R.TZ).isoformat(timespec='seconds'),
                 t0=sod(min(r['t'] for r in rows)), t1=sod(max(r['t'] for r in rows)), fixes=len(rows), tracks=0,
                 rules=dict(jump_s=JUMP_S, off_m=OFF_M, end_m=END_M, near_m=NEAR_M, gap_m=GAP_M, gap_n=GAP_N), lines=[], focus=[])
    order = lambda c: ((1 if lines[c]['codigoPanel'][0] == 'C' else 0 if lines[c]['codigoPanel'].strip('L').isdigit() else 2), len(lines[c]['codigoPanel']), lines[c]['codigoPanel'])
    for code in sorted(lines, key=order):
        L = lines[code]
        rs = sorted((r for r in rows if r['line'] == code), key=lambda r: r['t'])
        fs = [fix.get((code, r['t'], r['lat'], r['lon'])) for r in rs]
        tl = sorted(k for k, v in trays.items() if v['line'] == code and k in api)
        ti = {k: i for i, k in enumerate(tl)}
        trips = sorted({f[1] for f in fs if f and f[1]}, key=lambda t: (R.ST[t][0][1], t)); pi = {t: i for i, t in enumerate(trips)}
        tks = sorted({f[0] for f in fs if f}); ki = {t: i for i, t in enumerate(tks)}
        c = {k: [] for k in ('t', 'lat', 'lon', 'tray', 'spd', 'hdg', 'da', 'dc', 'm', 'track', 'trip', 'delay', 'st')}
        on_trip, prog = [], []   # per fix: distance to the route of its trip (-1 without one), progress on that trip
        for r, f in zip(rs, fs):
            tray = r['tray'] if r['tray'] in api else None
            da, m = api[tray].near(r['lat'], r['lon']) if tray else (-1, 0)
            trip = f and f[1]
            route = trip and act.get(trip.split('_')[1])
            on_trip.append(route.near(r['lat'], r['lon'])[0] if route else -1); prog.append(f[4] if trip else 0.0)
            for k, v in (('t', sod(r['t'])), ('lat', r5(r['lat'])), ('lon', r5(r['lon'])), ('tray', ti.get(tray, -1)), ('spd', r['spd'] or 0),
                         ('hdg', r['hdg'] or 0), ('da', round(da)), ('dc', round(cor[tray]['poly'].near(r['lat'], r['lon'])[0]) if tray in cor else -1),
                         ('m', round(m)), ('track', ki[f[0]] if f else -1), ('trip', pi[trip] if trip else -1),
                         ('delay', round(f[2]) if trip else None), ('st', f[3] if f else 0)):
                c[k].append(v)
        by_track = {}
        for i, k in enumerate(c['track']): by_track.setdefault(k, []).append(i)
        tracks = []
        for k, tid in enumerate(tks):
            idx = by_track[k]; ev = events(idx, c, on_trip, prog, trips, act, [ti.get(t.split('_')[1], -1) for t in trips])
            matched = sum(c['trip'][i] >= 0 for i in idx)
            cls = 'suspect' if any(e[0] in DEFAULT for e in ev) else 'good' if matched else 'unmatched'
            tracks.append(dict(id=tid, cls=cls, n=len(idx), matched=matched, ev=ev))
        stops, tray_out = {}, []
        for k in tl:
            seq = max((R.ST[t] for t in R.INDEX.get((code, k), [])), key=len, default=[])
            for s, _ in seq: stops[s] = [names.get(s, s), r5(R.STOPS[s][0]), r5(R.STOPS[s][1])]
            x, sel = cor.get(k), [i for i, v in enumerate(c['tray']) if v == ti[k]]
            tray_out.append(dict(code=k, desc=trays[k]['descripcion'], loop=SH.is_loop(k), len=round(api[k].cum[-1]), api=api[k].coords(),
                                 stops=[s for s, _ in seq], dist=dist_stats([c['da'][i] for i in sel]),
                                 fix=x and dict(status=x['status'], note=x['note'], changed=x['changed'], pts=x['poly'].coords(),
                                                api_parts=x['api_parts'], fix_parts=x['fix_parts'], len=round(x['poly'].cum[-1]),
                                                dist=dist_stats([c['dc'][i] for i in sel]))))
            # stretches to check (m along the API route, or along the corrected one): corrected stretches, KNOWN, and gaps without
            # positions; with the positions of this trayecto within NEAR_M of each stretch and the count expected from its length
            spans = [('api', a_, b_, f"corrected stretch ({x['status']})") for a_, b_ in (x['changed'] if x else [])]
            spans += [('api', a_, b_, lab) for ln, kk, a_, b_, lab in KNOWN if ln == code and kk == k and not any(a_ < b2 and a2 < b_ for _, a2, b2, _ in spans)]
            pts = [(c['lat'][i], c['lon'][i]) for i in sel]
            api_gaps = [Poly(api[k].slice(a_, b_)) for a_, b_ in gaps(api[k], pts)]
            for route, poly in [('api', api[k])] + ([('fix', x['poly'])] if x else []):
                spans += [(route, a_, b_, f'no positions within {NEAR_M} m of the {"API" if route == "api" else "corrected"} route')
                          for a_, b_ in gaps(poly, pts) if not any(r == route and a_ < b2 and a2 < b_ for r, a2, b2, _ in spans)
                          and not (route == 'fix' and any(g.near(*poly.at((a_ + b_) / 2))[0] <= NEAR_M for g in api_gaps))]
            def near(p, route):   # (positions within NEAR_M of the stretch p, count expected from its length) or None
                if not p: return None, None
                q = Poly(p); return sum(q.near(la, lo)[0] <= NEAR_M for la, lo in pts), round(len(pts) * q.cum[-1] / route.cum[-1])
            for route, a_, b_, lab in spans:
                na, ea = near(api[k].slice(a_, b_), api[k]) if route == 'api' else (None, None)
                nf, ef = near(fix_stretch(api[k], x['poly'], a_, b_) if route == 'api' else x['poly'].slice(a_, b_), x['poly']) if x else (None, None)
                index['focus'].append(dict(line=code, tray=k, route=route, a=round(a_), b=round(b_), label=lab, near_api=na, exp_api=ea, near_fix=nf, exp_fix=ef))
        doc = dict(line=code, panel=L['codigoPanel'], name=L['nombre'], trayectos=tray_out, stops=stops, tracks=tracks, fixes=c,
                   trips=[dict(id=t, tray=ti.get(t.split('_')[1], -1), dep=R.ST[t][0][1], arr=R.ST[t][-1][1], head=R.TRIPS[t].get('trip_headsign', ''))
                          for t in trips])
        with open(f'{a.out}/{code}.json', 'w') as fh: json.dump(doc, fh, separators=(',', ':'), ensure_ascii=False)
        index['lines'].append(dict(code=code, panel=L['codigoPanel'], name=L['nombre'], color=L['colorFondo'], text=L['colorTexto'], fixes=len(rs),
                                   classes={s: sum(t['cls'] == s for t in tracks) for s in ('good', 'suspect', 'unmatched')},
                                   events={e: sum(v[0] == e for t in tracks for v in t['ev']) for e in DEFAULT + ('tray',)},
                                   trayectos=[dict(code=t['code'], desc=t['desc'], dist=t['dist'], fix=t['fix'] and dict(status=t['fix']['status'], dist=t['fix']['dist']))
                                              for t in tray_out]))
        index['tracks'] += len(tracks)
    with open(f'{a.out}/index.json', 'w') as fh: json.dump(index, fh, separators=(',', ':'), ensure_ascii=False)
    size = sum(os.path.getsize(f) for f in glob.glob(f'{a.out}/*.json'))
    print(f'{a.out}: {len(index["lines"])} lines, {index["tracks"]} tracks, {size / 1e6:.2f} MB, corrections '
          f'{ {k: v["status"] for k, v in cor.items()} or "none"}, {time.time() - t_start:.0f} s')

if __name__ == '__main__':
    main()
