#!/usr/bin/env python3
"""What the official API said about a special day, against the feed (which follows the operator's notice) and the buses.
Usage: holiday_log.py snapshot DAY ... > file.json    the API's timetable of every line for those dates, as served now
       STELA_HOME=home holiday_log.py DAY             needs home/out/gtfs.zip and home/rec/
For each line and direction: first and last departure in the API's timetable, in the feed, and as recorded (a bus leaving the first
stop of the route; the last one can be a bus on its way to the depot). Then the official app: where its countdown is
30 min or more, so that no bus is near yet, does it name a time of the API's timetable or of the feed's?"""
import bisect, collections, json, os, sys
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

def snapshot(days):
    import api, store
    out = {'taken': datetime.now().astimezone().isoformat(timespec='seconds'), 'days': {}}
    for d in days:
        for l in api.lines():
            r = api.timetable(l['codigo'], d)
            out['days'].setdefault(d, {})[l['codigo']] = sorted((t, h, s) for s, t, h in store.services_of(r))
    print(json.dumps(out, separators=(',', ':')))

def main(day):
    import bench as B, services as SV, store
    from build_gtfs import directions
    R = B.R; sigs = store.sigs(); dirs = directions(store.read('trayectos.json')); panel = {l['codigo']: l['codigoPanel'] for l in store.read('lines.json')}
    plan = {'API': SV.runs(sigs, day, day), 'feed': SV.runs(sigs, day, day, SV.holidays())}
    d0 = datetime.fromisoformat(day).replace(tzinfo=R.TZ).timestamp(); hm = lambda t: datetime.fromtimestamp(t, R.TZ).strftime('%H:%M')
    deps, at = {k: collections.defaultdict(set) for k in plan}, {k: collections.defaultdict(list) for k in plan}
    for name, lines in plan.items():
        for l, by_day in lines.items():
            pts = store.passtimes(l); tray = {s: t for sig in set(sigs[l].values()) - {'none'} for s, t, _ in store.services_of(store.timetable(l, sig))}
            for sid in by_day.get(day, ()):
                deps[name][(l, dirs.get(tray[sid], 0))].add(pts[sid][0][1][:5]); prev = 0
                for stop, x in pts[sid]:
                    h, m = map(int, x.split(':')[:2]); s = h * 3600 + m * 60; s += 86400 * (s < prev - 43200); prev = s; at[name][(stop, l)].append(d0 + s)
    seen = collections.defaultdict(set)
    try: recs = B.rows('vehicles', day)
    except FileNotFoundError: recs = []
    ch = B.chains(recs, B.SHAPES)
    for key, cs in ch.items():
        for c in cs:
            if c[-1][1] - c[0][1] < 1000: continue
            for a, b in zip(c, c[1:]): seen[(key[0], dirs.get(key[1], 0))] |= {hm(t) for i, t in B.passes(a, b, B.STOPS.get(key, [])) if i == 0}
    span = lambda s: f'{min(s)}-{max(s)} ({len(s)})' if s else 'none'
    late = lambda s: {x for x in s if not SV.is_night(x)}
    print(f'{day}, departures from 05:30: first-last (number)\n line dir  API                  feed                 recorded')
    for k in sorted(set(deps['API']) | set(deps['feed']) | set(seen)):
        print(f'  {panel.get(k[0], k[0]):>3} {k[1]}    ' + ''.join(f'{span(late(x[k])):21s}' for x in (deps['API'], deps['feed'], seen)))
    night = lambda s: {(panel.get(k[0], k[0]), x) for k, v in s.items() for x in v if SV.is_night(x)}
    print('before 05:30: API', len(night(deps['API'])), 'feed', len(night(deps['feed'])), 'recorded', len(night(seen)))
    n = collections.defaultdict(collections.Counter)
    for r in B.rows('eta', day):
        if r['op_min'] is None or r['op_min'] < 30: continue
        t = B.ts(r['t']) + 60 * r['op_min']
        if not d0 <= t < d0 + 86400: continue
        hit = {}
        for name in plan:
            v = sorted(at[name][(r['stop'], r['line'])]); i = bisect.bisect_left(v, t - 90); hit[name] = i < len(v) and v[i] <= t + 90
        n[int(r['t'][11:13]) // 3 * 3]['both' if all(hit.values()) else 'only API' if hit['API'] else 'only feed' if hit['feed'] else 'neither'] += 1
    print('official app, countdowns of 30 min or more: the time named is in the timetable of')
    for h in sorted(n): print(f'  asked {h:02d}-{h + 3:02d} h ({sum(n[h].values())}):', ', '.join(f'{k} {100 * v / sum(n[h].values()):.0f}%' for k, v in n[h].most_common()))

if __name__ == '__main__': snapshot(sys.argv[2:]) if sys.argv[1] == 'snapshot' else main(sys.argv[1])
