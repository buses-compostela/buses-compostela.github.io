#!/usr/bin/env python3
"""Score arrival predictions against the buses that actually came. Inputs: rec/eta-<date>.jsonl (written by rt_live.py: the app's
minutes to the next bus, and this server's prediction, for the same stop and line at the same time) and rec/vehicles-<date>.jsonl.

Actual arrivals: a bus of the line, on a trayecto whose stops include the stop, comes within NEAR m of it; fixes of the line within
NEAR m less than 90 s apart are one arrival, timed at the first of them (a bus waiting at the stop has arrived). A prediction made at time t is scored against the first
arrival after t - 30 s, if one comes within an hour. The app's prediction is fechaTiempos + minutos; ours is t + seconds.
Prints, by actual time to arrival, the number of pairs where both predicted, and for each source the median error (positive:
predicted later than the bus came), the mean absolute error, and the share within 60 s.
Usage: eta_eval.py DATE [DATE ...] (files under rec/, plain or .gz), with out/gtfs.zip for stops and trayectos."""
import bisect, collections, csv, gzip, io, json, math, os, sys, zipfile
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
from zoneinfo import ZoneInfo
TZ = ZoneInfo('Europe/Madrid'); NEAR = 60
BUCKETS = [(0, 120), (120, 300), (300, 600), (600, 1200), (1200, 3600)]

def lines_of(path):
    for p in (path, path + '.gz'):
        if os.path.exists(p): return (gzip.open if p.endswith('.gz') else open)(p, 'rt')
    sys.exit(f'missing {path}')

def ts(s): return datetime.fromisoformat(s).replace(tzinfo=TZ).timestamp() if s[-6] not in '+-' else datetime.fromisoformat(s).timestamp()

def main():
    z = zipfile.ZipFile(f'{HOME}/out/gtfs.zip'); rd = lambda n: csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8'))
    stop_xy = {r['stop_id']: (float(r['stop_lat']), float(r['stop_lon'])) for r in rd('stops.txt')}
    tray = {r['trip_id']: (r['route_id'], r['shape_id']) for r in rd('trips.txt')}
    serves = collections.defaultdict(set)                      # stop -> {(line, trayecto)}
    for r in rd('stop_times.txt'): serves[r['stop_id']].add(tray[r['trip_id']])
    kx = 111320 * math.cos(math.radians(42.88))
    dist = lambda a, b: math.hypot((a[0] - b[0]) * 110540, (a[1] - b[1]) * kx)
    stats = {src: collections.defaultdict(list) for src in ('app', 'ours')}
    for day in sys.argv[1:]:
        preds = [json.loads(l) for l in lines_of(f'{HOME}/rec/eta-{day}.jsonl')]
        want = {(p['stop'], p['line']) for p in preds}
        near = collections.defaultdict(list)                   # (stop, line) -> [(t, distance)]
        by_line = collections.defaultdict(list)
        for s, l in want: by_line[l].append(s)
        seen = set()
        for l in lines_of(f'{HOME}/rec/vehicles-{day}.jsonl'):
            r = json.loads(l); k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in seen or r['line'] not in by_line: continue
            seen.add(k)
            for s in by_line[r['line']]:
                if (r['line'], r['tray']) in serves[s]:
                    d = dist((r['lat'], r['lon']), stop_xy[s])
                    if d <= NEAR: near[(s, r['line'])].append((ts(r['pos_time']), d))
        arr = {}
        for k, v in near.items():                              # group fixes into arrivals
            v.sort(); out, last = [v[0][0]], v[0][0]
            for x in v[1:]:
                if x[0] - last >= 90: out.append(x[0])
                last = x[0]
            arr[k] = out
        for p in preds:
            a = arr.get((p['stop'], p['line']))
            if not a: continue
            t = ts(p['t']); i = bisect.bisect_left(a, t - 30)
            if i == len(a) or a[i] - t > 3600: continue
            h = a[i] - t; b = next((b for b in BUCKETS if b[0] <= h < b[1]), BUCKETS[0])
            app = None if p['op_min'] is None else ts(p['op_time'] or p['t']) + 60 * p['op_min'] - a[i]
            ours = None if p['ours_s'] is None else t + p['ours_s'] - a[i]
            if app is not None and ours is not None:
                stats['app'][b].append(app); stats['ours'][b].append(ours)
    print(f'{" ".join(sys.argv[1:])}: predictions scored against the next bus to pass within {NEAR} m (both sources present)')
    print('time to arrival    pairs | app: median error, MAE, within 60 s | ours: median error, MAE, within 60 s')
    for b in BUCKETS:
        n = len(stats['app'][b])
        if not n: continue
        f = lambda e: f'{sorted(e)[len(e) // 2]:+5.0f} s {sum(map(abs, e)) / len(e):5.0f} s {100 * sum(abs(x) <= 60 for x in e) / len(e):4.0f}%'
        print(f'{b[0] // 60:3d} to {b[1] // 60:2d} min    {n:6d} | {f(stats["app"][b])} | {f(stats["ours"][b])}')

if __name__ == '__main__':
    main()
