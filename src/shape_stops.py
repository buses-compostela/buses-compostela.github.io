#!/usr/bin/env python3
"""Check stops against route shapes in a built zip. Per shape: trips and stop sequences on it, length, whether shape_dist_traveled
strictly increases along the shape and never decreases along each trip, and the largest distance from a stop to the shape point at the
stop's shape_dist_traveled and to the shape itself. Run it after writing route corrections (gtfs_parts/shapes/).
Usage: shape_stops.py [ZIP] [SHAPE_ID...]   (defaults: out/gtfs.zip and the corrected shapes)"""
import sys, os, zipfile, csv, io, collections, math, bisect
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
from shapes import xy

zpath = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HOME, 'out/gtfs.zip')
shapes = set(sys.argv[2:]) or {f[:-5] for f in os.listdir(os.path.join(HOME, 'gtfs_parts/shapes')) if f.endswith('.json')}
z = zipfile.ZipFile(zpath)
rd = lambda n: csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8'))
shp = collections.defaultdict(list)
for r in rd('shapes.txt'):
    if r['shape_id'] in shapes:
        shp[r['shape_id']].append((int(r['shape_pt_sequence']), xy(float(r['shape_pt_lat']), float(r['shape_pt_lon'])), float(r['shape_dist_traveled'])))
shp = {k: sorted(v) for k, v in shp.items()}
stops = {r['stop_id']: xy(float(r['stop_lat']), float(r['stop_lon'])) for r in rd('stops.txt')}
trips = {r['trip_id']: r['shape_id'] for r in rd('trips.txt') if r['shape_id'] in shapes}
st = collections.defaultdict(list)
for r in rd('stop_times.txt'):
    if r['trip_id'] in trips: st[r['trip_id']].append((int(r['stop_sequence']), r['stop_id'], float(r['shape_dist_traveled'])))

def at(pts, d):
    D = [p[2] for p in pts]; i = min(max(0, bisect.bisect_right(D, d) - 1), len(pts) - 2)
    a, b = pts[i][1], pts[i + 1][1]; u = (d - D[i]) / ((D[i + 1] - D[i]) or 1)
    return (a[0] + u * (b[0] - a[0]), a[1] + u * (b[1] - a[1]))

def segd(a, b, p):
    dx, dy = b[0] - a[0], b[1] - a[1]; L = dx * dx + dy * dy
    u = 0 if L == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return math.hypot(p[0] - a[0] - u * dx, p[1] - a[1] - u * dy)

for t in sorted(shapes):
    if t not in shp: print(t, 'not in the zip'); continue
    pts = shp[t]; sd = [p[2] for p in pts]
    inc = all(b > a for a, b in zip(sd, sd[1:]))
    w_at = w_near = 0; mono = True; ntrip = 0; seqs = set()
    for tid, shape in trips.items():
        if shape != t: continue
        ntrip += 1; rows = sorted(st[tid]); seqs.add(tuple(r[1] for r in rows))
        for a, b in zip(rows, rows[1:]): mono &= b[2] >= a[2]
        for _, s, d in rows:
            w_at = max(w_at, math.dist(at(pts, d), stops[s]))
            w_near = max(w_near, min(segd(pts[i][1], pts[i + 1][1], stops[s]) for i in range(len(pts) - 1)))
    print(t, f'trips {ntrip}, stop sequences {len(seqs)}, length {sd[-1]:.0f} m, shape_dist_traveled strictly increasing {inc}, '
          f'non-decreasing on trips {mono}, max stop distance: to the point at its shape_dist_traveled {w_at:.1f} m, to the shape {w_near:.1f} m')
