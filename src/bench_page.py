#!/usr/bin/env python3
"""Data for the prediction benchmark page (site/bench/, not linked from the site): bench.py scores and the segment times the model
has learned. Usage: bench_page.py 'DAY|FROM_HOUR-TO_HOUR|LABEL|NOTE' ... (NOTE: whether the design saw this data; streams made by bench.py prepare; the last day's model is mapped)."""
import collections, concurrent.futures, json, os, statistics, sys
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench as B, predict as P
from arrivals import KX, KY

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'site', 'bench', 'data.json')
SRC = ['app', 'current', 'new', 'timetable']
HORIZON = [(0, 2), (2, 5), (5, 10), (10, 15), (15, 20), (20, 30), (30, 60)]
AHEAD = [(1, 2), (3, 5), (6, 10), (11, 15), (16, 20), (21, 30), (31, 99)]

# riders see the timetable for trips without prediction, so the page shows the *_feed scores under the short names
FEED = {'current': 'current_feed', 'new': 'new_feed'}
def st(rows, srcs, feed=True): return {s: B.stats(rows, FEED.get(s, s) if feed else s) for s in srcs}

def day_data(spec):
    day, hours, label, note = spec.split('|'); since, until = map(float, hours.split('-'))
    d = B.Day(day); S, X = B.run(d, since=since, until=until)
    C = S       # every case with a known answer; a source without one counts as wrong
    lines = {l['codigo']: l['codigoPanel'] for l in json.load(open(os.path.join(os.path.dirname(OUT), '..', '..', 'data', 'lines.json')))}
    slices = [('All', C), ('First stop of a route (departures)', [r for r in C if r['first']]), ('Bus waiting at its first stop', [r for r in C if r['waiting']]),
              ('Mid-route stops', [r for r in C if not r['first']])]
    hour = lambda r: datetime.fromtimestamp(r['now'], B.R.TZ).hour
    return dict(day=day, since=int(since), label=label, n=len(C), coverage={s: 100 * sum(r[s] is not None for r in S) / len(S) for s in SRC[:3]},
                slices=[dict(name=n, stats=st(v, SRC)) for n, v in slices],
                horizon=[dict(x=f'{a}–{b}', stats=st([r for r in C if (a * 60 if a else -1e9) <= r['actual'] < b * 60], SRC[:3])) for a, b in HORIZON],
                rides=[dict(x=f'{a}–{b}' if b < 99 else f'{a}+', stats=st([r for r in X if a <= r['ahead'] <= b], ['current', 'new'], feed=False)) for a, b in AHEAD],
                hours=[dict(x=f'{h:02d}', stats=st([r for r in C if hour(r) == h], SRC[:3])) for h in sorted({hour(r) for r in C}) if sum(hour(r) == h for r in C) >= 200],
                lines=[dict(x=lines.get(l, l), stats=st([r for r in C if r['line'] == l], SRC[:3])) for l in sorted({r['line'] for r in C})],
                note=note,
                jitter={s: B.jitter(C, FEED.get(s, s)) for s in SRC[:3]})

def ablation(job):
    spec, name = job; day, hours = spec.split('|')[:2]
    return B.ablation(B.Day(day), name, *map(float, hours.split('-')))

def segments(day):
    """Every learned segment after replaying a day's stream, with its geometry."""
    m = P.Model(B.SHAPES, B.STOPS)
    for e in day.stream:
        if e[0] == 'obs': m.observe(*e[2:])
    geo, sched, names, lines = {}, collections.defaultdict(list), {}, collections.defaultdict(set)
    for tid, seq in B.R.ST.items():
        line, tray = tid.split('_')[0], tid.split('_')[1]
        S = B.STOPS.get((line, tray))
        if not S or len(S) != len(seq): continue
        for i in range(1, len(seq)):
            k = (seq[i - 1][0], seq[i][0]); sched[k].append(seq[i][1] - seq[i - 1][1]); lines[k].add(line)
            if k not in geo: geo[k] = (tray, S[i - 1][1], S[i][1])
    import csv, io, zipfile
    for r in csv.DictReader(io.TextIOWrapper(zipfile.ZipFile(B.R.ZIP).open('stops.txt'), encoding='utf-8')): names[r['stop_id']] = r['stop_name']
    panel = {l['codigo']: l['codigoPanel'] for l in json.load(open(os.path.join(os.path.dirname(OUT), '..', '..', 'data', 'lines.json')))}
    out = []
    for k, v in m.obs.items():
        if k not in geo or len(v) < 5: continue
        tray, a, b = geo[k]
        pts = [[round(x / KX, 5), round(y / KY, 5)] for x, y, mm in B.SHAPES[tray] if a <= mm <= b]     # [lon, lat]
        if len(pts) < 2: continue
        d = sorted(x for _, x in v); med = statistics.median(d)
        out.append(dict(a=names.get(k[0], k[0]), b=names.get(k[1], k[1]), len=round(b - a), n=len(d), med=round(med), lo=round(d[len(d) // 5]),
                        hi=round(d[4 * len(d) // 5]), sched=round(statistics.median(sched[k])), kmh=round(3.6 * (b - a) / med, 1),
                        lines=sorted(panel.get(l, l) for l in lines[k]), pts=pts))
    return out

def main():
    specs, names = sys.argv[1:], [*B.ABLATIONS, *B.OPTIONS]
    with concurrent.futures.ProcessPoolExecutor(max(1, min(12, (os.cpu_count() or 2) - 2))) as pool:
        segs = pool.submit(segments, B.Day(specs[-1].split('|')[0])); days = pool.map(day_data, specs)
        parts = pool.map(ablation, [(s, n) for s in specs for n in names])
        days = [dict(d, ablations={n: next(parts) for n in names}) for d in days]; segs = segs.result()
    with open(OUT, 'w') as fh: json.dump(dict(params=P.P, days=days, segments=segs), fh, separators=(',', ':'), ensure_ascii=False)
    print(OUT, f'{os.path.getsize(OUT) / 1e3:.0f} kB, {len(segs)} segments')

if __name__ == '__main__':
    main()
