#!/usr/bin/env python3
"""Bring data/ up to date with the API (store.py describes the files). Writes only what changed and prints a summary.

Timetables: the signature of every (line, date) from today to the API's horizon is kept in data/sigs.json. Each run fetches
- every line on the next NEAR days,
- every line on one date in ROLL of the remaining dates (the whole horizon is rescanned every ROLL days),
- every (line, date) without a signature (new lines, dates past the old horizon), probing a few days past the horizon,
and when a stored signature changes it rescans that line on every date. --full scans everything.
Pass times: fetched for every service without them, and re-fetched for one service in PT_ROLL each run; a change re-fetches the
whole line. The shape of a trayecto comes from the same request for its lowest service id.
Usage: update.py [--full] [--today YYYY-MM-DD] | update.py --prune   (drop signatures from before the day before yesterday, no requests)"""
import argparse, hashlib, os, sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import api, store

NEAR, ROLL, PT_ROLL, PROBE = 10, 21, 28, 3
day = lambda s: date.fromisoformat(s)

def bucket(key, n): return int(hashlib.md5(key.encode()).hexdigest()[:8], 16) % n

def listed(active, stored, S, today):
    """The lines to follow. The API lists the lines that run today (on a Sunday not 12, 1A, 5A, 8A), so a stored line it leaves out
    stays while a date from today on has a timetable for it."""
    lines = {l['codigo']: {k: l[k] for k in ('codigo', 'codigoPanel', 'nombre', 'colorFondo', 'colorTexto')} for l in active}
    for l in stored:
        if l['codigo'] not in lines and any(s != 'none' for d, s in S.get(l['codigo'], {}).items() if d >= today.isoformat()): lines[l['codigo']] = l
    return sorted(lines.values(), key=lambda x: x['codigo'])

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--full', action='store_true'); ap.add_argument('--today'); ap.add_argument('--prune', action='store_true')
    a = ap.parse_args()
    today = day(a.today) if a.today else datetime.now(ZoneInfo('Europe/Madrid')).date()
    S = store.sigs()
    if a.prune:                                            # drop past days, and timetables and pass times no remaining day uses
        cut = (today - timedelta(2)).isoformat()           # the feed starts yesterday, and yesterday's trips after midnight are listed under the day before it
        S = {l: {d: s for d, s in m.items() if d >= cut} for l, m in S.items()}
        store.write_sigs(S)
        for l, m in S.items():
            keep = set(m.values()); sids = set()
            if not os.path.isdir(f'{store.D}/timetables/{l}'): continue
            for f in os.listdir(f'{store.D}/timetables/{l}'):
                if f[:-5] not in keep: os.remove(f'{store.D}/timetables/{l}/{f}')
                else: sids |= {sid for sid, _, _ in store.services_of(store.timetable(l, f[:-5]))}
            store.write({k: v for k, v in store.passtimes(l).items() if k in sids}, 'passtimes', f'{l}.json', rows=True)
        return
    notes = []

    # lines and stops (3 requests)
    lines = listed(api.lines(), store.read('lines.json', default=[]), S, today)
    if store.write(lines, 'lines.json'): notes.append('lines changed')
    if store.write({s['codigo']: [s['nombreLargo'], s['latitud'], s['longitud']] for s in api.stops()}, 'stops.json', rows=True): notes.append('stops changed')
    codes = [l['codigo'] for l in lines]

    # timetable signatures
    got = {}
    def fetch(line, d):
        if (line, d) not in got:
            tt = api.timetable(line, d); s = api.signature(tt); got[(line, d)] = s
            if s != 'none' and not store.has_timetable(line, s):
                x = dict(tt); x.pop('fecha', None); store.write(x, 'timetables', line, f'{s}.json'); notes.append(f'new timetable {line} {s} ({d})')
        return got[(line, d)]
    served = [d for m in S.values() for d, s in m.items() if s != 'none']
    horizon = day(max(served)) if served else today
    probe = max(codes, key=lambda l: sum(s != 'none' for s in S.get(l, {}).values()))
    d, empty = horizon + timedelta(1), 0
    while empty < PROBE:                                   # the horizon may have moved
        if fetch(probe, d.isoformat()) == 'none': empty += 1
        else: empty, horizon = 0, d
        d += timedelta(1)
    if not (today <= horizon) or fetch(probe, horizon.isoformat()) == 'none':   # the last known day vanished: rescan everything
        a.full = True; notes.append('horizon shrank')
    dates = [(today + timedelta(i)).isoformat() for i in range((horizon - today).days + 1)]
    plan = [(l, d) for d in dates for l in codes
            if a.full or d <= (today + timedelta(NEAR - 1)).isoformat() or day(d).toordinal() % ROLL == today.toordinal() % ROLL or d not in S.get(l, {})]
    rescanned = set(); i = 0
    while i < len(plan):
        l, d = plan[i]; i += 1
        s = fetch(l, d); old = S.get(l, {}).get(d)
        if old is not None and old != s and l not in rescanned:
            notes.append(f'line {l} changed on {d}: {old} -> {s}, rescanning the line'); rescanned.add(l)
            plan += [(l, x) for x in dates]
    for (l, d), s in got.items():
        if d >= today.isoformat(): S.setdefault(l, {})[d] = s
    for l in S:                                            # days past a shrunken horizon
        for d in [d for d in S[l] if d > horizon.isoformat()]: del S[l][d]
    if store.write_sigs(S): notes.append('signatures changed')

    # trayectos, pass times, shapes for every service from today on
    need = {}                                              # (line, sid) -> (trayecto, a date it runs)
    for l, m in S.items():
        for d, s in sorted(m.items(), reverse=True):
            if d >= today.isoformat() and s != 'none':
                for sid, tray, _ in store.services_of(store.timetable(l, s)): need[(l, sid)] = (tray, d)
    trays = store.read('trayectos.json', default={})
    for l in sorted({l for (l, _), (t, _) in need.items() if t not in trays}):
        for t in api.trayectos(l): trays[t['codigo']] = {'line': l, 'descripcion': t['descripcion']}
        notes.append(f'trayectos of {l} fetched')
    store.write(trays, 'trayectos.json', rows=True)
    ref = {}                                               # trayecto -> lowest service id (its shape source)
    for (l, sid), (t, _) in need.items(): ref[t] = min(ref.get(t, (l, sid)), (l, sid), key=lambda x: int(x[1]))
    have_shape = set(store.shape_codes())
    pts = {l: store.passtimes(l) for l in {l for l, _ in need}}
    todo = [k for k in need if k[1] not in pts[k[0]] or bucket(f'{k[0]}|{k[1]}', PT_ROLL) == today.toordinal() % PT_ROLL
            or (ref[need[k][0]] == k and need[k][0] not in have_shape) or a.full]
    refetched, done = set(), set(); i = 0
    while i < len(todo):
        l, sid = todo[i]; i += 1
        if (l, sid) in done: continue
        done.add((l, sid)); tray, d = need[(l, sid)]
        poly = api.itinerary(sid, d)
        stops = [[x['codigoParada'], x['horaPaso']] for x in poly if x.get('codigoParada') and x.get('horaPaso')]
        old = pts[l].get(sid)
        if old != stops:
            pts[l][sid] = stops
            if old is not None and l not in refetched:
                notes.append(f'pass times of line {l} changed (service {sid}), re-fetching the line'); refetched.add(l)
                todo += [k for k in need if k[0] == l]
        if ref[tray] == (l, sid) and store.write([[p['latitud'], p['longitud']] for p in poly], 'shapes', f'{tray}.json'): notes.append(f'shape {tray} written')
    for l, m in pts.items():
        if store.write(m, 'passtimes', f'{l}.json', rows=True): notes.append(f'pass times of {l} written')
    print(f'{today}: {api.COUNT} requests, horizon {horizon}, {len(got)} timetables and {len(done)} itineraries fetched')
    for n in notes: print(' ', n)

if __name__ == '__main__':
    main()
