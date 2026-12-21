#!/usr/bin/env python3
"""Which timetable did the buses run on a recorded day? For each line, compares the observed activity per hour (position fixes
recorded by rt_live.py) with the buses in service per hour under two timetables from data/: the weekday one (Monday to Friday)
and the Sunday one, each taken from the nearest such date the API serves. Prints the Pearson correlation of the hourly profiles
over the hours the recording covers (between 06:00 and 24:00) and the ratio of fixes to scheduled bus-hours in those hours. Lines without Sunday service show whether they ran at all.
Usage: holiday_check.py rec/vehicles-YYYY-MM-DD.jsonl [...]   (also reads .jsonl.gz)"""
import collections, gzip, json, math, os, re, sys
from datetime import date, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import services as SV, store


def observed(path):
    op = gzip.open if path.endswith('.gz') else open
    seen, out = set(), collections.defaultdict(lambda: [0] * 24)
    with op(path, 'rt') as f:
        for l in f:
            r = json.loads(l); k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in seen: continue
            seen.add(k); out[r['line']][int(r['pos_time'][11:13])] += 1
    return out

def nearest(m, d, want):
    """The date in m closest to d whose weekday satisfies want, and its signature."""
    ds = sorted((abs((date.fromisoformat(x) - d).days), x) for x in m if want(date.fromisoformat(x).weekday()))
    return (ds[0][1], m[ds[0][1]]) if ds else (None, 'none')

def in_service(line, sig):
    """Scheduled buses in service per hour of the day (fraction of the hour each trip is on the road)."""
    pts = store.passtimes(line); prof = [0.0] * 30
    for sid in SV.trips_of(line, sig):
        st = pts.get(sid)
        if not st: continue
        s = [int(h) * 60 + int(m) for h, m in (x[1].split(':')[:2] for x in (st[0], st[-1]))]
        if s[1] < s[0]: s[1] += 1440
        for minute in range(s[0], s[1]): prof[minute // 60 % 30] += 1 / 60
    return prof[:24]

def corr(a, b, hours):
    a, b = [a[h] for h in hours], [b[h] for h in hours]; n = len(a); ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a); vb = sum((x - mb) ** 2 for x in b)
    return float('nan') if not va or not vb else sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)

def main():
    sigs = store.sigs(); panel = {l['codigo']: l['codigoPanel'] for l in store.read('lines.json')}
    for path in sys.argv[1:]:
        d = date.fromisoformat(re.search(r'\d{4}-\d{2}-\d{2}', os.path.basename(path)).group())
        obs = observed(path)
        tot = [sum(o[h] for o in obs.values()) for h in range(24)]; med = sorted(x for x in tot if x)[len([x for x in tot if x]) // 2]
        hours = [h for h in range(6, 24) if tot[h] > 0.2 * med]
        print(f'\n{path} ({d:%a} {d}), hours {hours[0]:02d} to {hours[-1] + 1:02d}   line: fixes | weekday timetable: corr, fixes per bus-hour | Sunday timetable: corr, fixes per bus-hour')
        for l in sorted(sigs):
            wd, sw = nearest(sigs[l], d, lambda w: w < 5); su, ss = nearest(sigs[l], d, lambda w: w == 6)
            o = obs.get(l, [0] * 24); pw, ps = in_service(l, sw), in_service(l, ss)
            f = lambda p: f'{corr(o, p, hours):5.2f} {sum(o[h] for h in hours) / sum(p[h] for h in hours):6.0f}' if sum(p[h] for h in hours) else '   no service '
            print(f'  {panel.get(l, l):>3}: {sum(o[h] for h in hours):6} | {f(pw)} ({wd}) | {f(ps)} ({su})')

if __name__ == '__main__':
    main()
