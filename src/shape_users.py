#!/usr/bin/env python3
"""Who drives each corrected stretch (gtfs_parts/shapes/). Per stretch: positions of the line on the removed API road (its inner part,
more than 40 m from the new path) and on the new path, by reported trayecto, with the times seen, and how much of the removed road each
of those trayectos' own API shapes covers. Positions on the removed road from a trayecto whose own shape covers it are that variant
driving its own route; positions from the corrected trayecto itself would argue against the correction.
Usage: shape_users.py REC.jsonl[.gz]..."""
import sys, os, json, gzip, math, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
import shapes as SH

xy = SH.xy
P = lambda *a: os.path.join(HOME, *a)
def dist(p, q): (a, b), (c, d) = xy(*p), xy(*q); return math.hypot(a - c, b - d)
def cum(pts):
    out = [0.0]
    for p, q in zip(pts, pts[1:]): out.append(out[-1] + dist(p, q))
    return out
def seg_d(pts, q):
    x, y = xy(*q); best = 1e9
    for p1, p2 in zip(pts, pts[1:]):
        (ax, ay), (bx, by) = xy(*p1), xy(*p2); dx, dy = bx - ax, by - ay; LL = dx * dx + dy * dy
        u = 0 if LL == 0 else max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / LL)); best = min(best, math.hypot(x - ax - u * dx, y - ay - u * dy))
    return best

seen, fixes = set(), []
for path in sys.argv[1:]:
    for l in (gzip.open(path, 'rt') if path.endswith('.gz') else open(path)):
        r = json.loads(l); k = (r['line'], r['pos_time'], r['lat'], r['lon'])
        if k not in seen: seen.add(k); fixes.append(r)
trayectos = json.load(open(P('data/trayectos.json')))
for t in sorted(f[:-5] for f in os.listdir(P('gtfs_parts/shapes')) if f.endswith('.json')):
    api = [tuple(p) for p in json.load(open(P(f'data/shapes/{t}.json')))]; o = json.load(open(P(f'gtfs_parts/shapes/{t}.json')))
    cor = [tuple(p) for p in o['points']]; ca, cc = cum(api), cum(cor); line = trayectos[t]['line']
    shift = 0.0
    for x0, x1 in o['changed']:
        y0 = x0 + shift
        # end of the new stretch: first corrected point after y0 that is back on the API road beyond x1
        y1 = next(cc[i] for i in range(len(cor)) if cc[i] > y0 + 20 and seg_d([p for p, d in zip(api, ca) if d >= x1 - 5], cor[i]) < 2)
        shift = y1 - x1
        old = [p for p, d in zip(api, ca) if x0 + 80 <= d <= x1 - 80]; new = [p for p, d in zip(cor, cc) if y0 + 40 <= d <= y1 - 40]
        on_old = collections.defaultdict(list); on_new = collections.Counter()
        for r in fixes:
            if r['line'] != line: continue
            q = (r['lat'], r['lon']); do, dn = seg_d(old, q), seg_d(new, q)
            if do <= 25 and dn > 40 and seg_d(cor, q) > 40: on_old[r['tray']].append(r['pos_time'][5:16])
            elif dn <= 25 and do > 40: on_new[r['tray']] += 1
        own = {tt: f"{sum(seg_d([tuple(p) for p in json.load(open(P(f'data/shapes/{tt}.json')))], p) <= 15 for p in old[::2]) / max(1, len(old[::2])):.0%}"
               for tt in sorted(set(on_old) | set(on_new)) if os.path.exists(P(f'data/shapes/{tt}.json'))}
        print(f'{t} API {x0}-{x1} m (new path {y1 - y0:.0f} m):')
        print('   on the removed API road:', {k: f'{len(v)} fixes, {min(v)} to {max(v)}' for k, v in sorted(on_old.items())} or 'none')
        print('   on the new path:', dict(on_new) or 'none', "| share of the removed road in each trayecto's own API shape:", own)
