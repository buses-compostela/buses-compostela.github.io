#!/usr/bin/env python3
"""Score arrival predictions against the buses that actually came. Inputs: rec/eta-<date>.jsonl (written by rt_live.py: the app's
minutes to the next bus, and this server's prediction, for the same stop and line at the same time) and rec/vehicles-<date>.jsonl.

Actual arrivals come from arrivals.py: the time a bus of the line passed the stop, stopping or not. A prediction made at time t is
scored against the first pass after t - 30 s, if one comes within an hour. The app's prediction is fechaTiempos + minutos; ours is
t + seconds. Error is predicted minus actual (negative: the bus came later than predicted).
Prints the interpolation holdout error, the share of passes each source had a prediction for, and the errors over all cases (no
prediction counts as an infinite error) by the actual time to arrival, which is the same for both sources.
Usage: eta_eval.py DATE [DATE ...] (files under rec/, plain or .gz), with out/gtfs.zip for shapes and stops."""
import collections, gzip, json, os, statistics, sys, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
from arrivals import ts, load_feed, chains, arrivals, holdout, unseen, next_pass
BUCKETS = [(0, 2), (2, 5), (5, 10), (10, 20), (20, 60)]

def lines_of(path):
    for p in (path, path + '.gz'):
        if os.path.exists(p): return (gzip.open if p.endswith('.gz') else open)(p, 'rt')
    sys.exit(f'missing {path}')

def summary(rows, src):
    e = [r[src] - r['actual'] for r in rows if r[src] is not None]; a = [abs(x) for x in e] + [float('inf')] * (len(rows) - len(e))
    if not e: return 'none'
    return (f'{statistics.median(e):+5.0f} s {statistics.median(a):4.0f} s {100 * sum(x <= 60 for x in a) / len(a):4.0f}% '
            f'{100 * sum(x > 300 for x in a) / len(a):4.0f}%')

def show(name, rows):
    if rows: print(f'{name:14s} {len(rows):6d} | {summary(rows, "app")} | {summary(rows, "ours")}')

def main():
    shapes, stops = load_feed(zipfile.ZipFile(f'{HOME}/out/gtfs.zip'))
    for day in sys.argv[1:]:
        ch = chains((json.loads(l) for l in lines_of(f'{HOME}/rec/vehicles-{day}.jsonl')), shapes)
        arr = arrivals(ch, stops)
        times = {k: [x[0] for x in v] for k, v in arr.items()}; hidden = unseen(ch, stops)
        end = max(c[-1][0] for cs in ch.values() for c in cs)
        rows, log = [], collections.defaultdict(dict)
        for l in lines_of(f'{HOME}/rec/eta-{day}.jsonl'):
            p = json.loads(l); log[p['t']][(p['stop'], p['line'])] = p
        at = {k[0] for v in log.values() for k in v}
        asked = sorted({(s, line) for (line, _), S in stops.items() for s, _ in S if s in at})
        for key, got in log.items():
            t = ts(key)
            for k in asked:        # also the ones the log lacks because neither source had an answer
                a, p = next_pass(times.get(k, []), hidden.get(k, []), t, end), got.get(k, dict(op_min=None, ours_s=None))
                if a is None: continue
                rows.append(dict(actual=a - t, app=None if p['op_min'] is None else ts(p['op_time'] or p['t']) + 60 * p['op_min'] - t,
                                 ours=p['ours_s']))
        print(f'\n== {day}')
        gaps = sorted(x[1] for v in arr.values() for x in v)
        print(f'{len(gaps)} stop passes; fixes around a pass are {gaps[len(gaps) // 2]:.0f} s apart (median), {gaps[int(.9 * len(gaps))]:.0f} s (p90)')
        for name, e in holdout(ch).items():
            e.sort()
            print(f'  holdout, {name:17s} n {len(e)}: median {e[len(e) // 2]:.1f} s, mean {sum(e) / len(e):.1f} s, p90 {e[int(.9 * len(e))]:.0f} s')
        pc = lambda src: 100 * sum(r[src] is not None for r in rows) / len(rows)
        print(f'predictions before a pass: {len(rows)}; app had one for {pc("app"):.1f}%, ours for {pc("ours"):.1f}%')
        print('                pairs | app: median error, median abs, within 60 s, over 300 s | ours: same')
        show('all', rows)
        for lo, hi in BUCKETS:
            show(f'{lo} to {hi} min', [r for r in rows if (lo * 60 if lo else -3600) <= r['actual'] < hi * 60])

if __name__ == '__main__':
    main()
