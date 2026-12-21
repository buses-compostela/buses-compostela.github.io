#!/usr/bin/env python3
"""Find stretches of the API route shapes (data/shapes/) that buses do not drive, from recorded fixes (rec/vehicles-*.jsonl[.gz]).

Fixes are chained into buses per (line, trayecto) and matched to the trayecto's shape (Viterbi): a fix is on the shape when a point
within NEAR m runs in the direction of a moving bus, else off. Progress runs forward; a backward jump (two buses swapped by the
chaining) restarts the match. Between two consecutive on-shape fixes of a bus, at most 10 minutes apart, the shape is not driven if
- 'skip': the progress gained is longer than the bus can drive at VMAX in the time (the shape has a loop that the bus cuts), or
- 'detour': there are fixes in between, at least 80% of them off the shape.
A gap with no fixes in between and a feasible speed is sparse sampling, not evidence. Skips and detours whose entries and exits lie
within 300 m of each other form a stretch. It is confirmed when
- it has MIN_TRAV traversals or more, and at most 10% of bus passes run on the shape inside it (fixes within TIGHT m over 50 m);
- the fixes trace one path: each traversal's fixes in between lie at a median of CONSISTENT m or less from the path traced by all,
  90% of steps between consecutive fixes run forward along it, and it turns by at most MAX_TURN degrees at any point;
- it is not a layover: it ends past where it starts, away from the ends of a non-loop shape.
The API shape is kept up to the last point where every traversal was within TIGHT m of it and from the first point where every
traversal was back within TIGHT m. In between, the new path is a principal curve of the fixes (Gaussian-weighted means along the
curve, fixes matched in their direction of travel), simplified to SIMPLIFY m; when another API shape runs along that path within
DONOR_MED/DONOR_MAX m (another variant or line on the same road), its stretch replaces the traced path, which cuts corners between fixes.

--write saves gtfs_parts/shapes/<trayecto>.json (format in shapes.py) with the confirmed stretches whose new path keeps every stop of
the trayecto's trips (from --zip) within STOP_M m, then checks the corrected shape again (3 rounds at most). It writes nothing for a
trayecto when a stretch with enough traversals but no single traced path remains (a partial fix can put a second pass of a loop
on the first one's road). A trayecto without a written correction keeps its file. Then propagate() gives the same new path to other trayectos whose API shape
repeats the removed stretch, when their own buses agree. --corrected checks the shapes as built (corrections whose API shape is unchanged).

Usage: shape_check.py REC [REC ...] [--zip site/gtfs.zip] [--tray T ...] [--write | --corrected]
"""
import argparse, bisect, collections, csv, gzip, hashlib, io, json, math, os, statistics as stt, sys, zipfile
from datetime import datetime
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shapes import xy, KX, KY, LAT0, LON0
from home import HOME

NEAR, TIGHT, VMAX, MIN_TRAV, CONSISTENT, SIMPLIFY, STOP_M = 30.0, 15.0, 25.0, 5, 25.0, 5.0, 30.0   # NEAR 60 m let a parallel street 50 m away (C3, Avda. Xoan XXIII) count as on the shape
MAX_TURN = 150   # degrees; L1 turns 147 degrees to serve the Boisaca cemetery stop
TZ = ZoneInfo('Europe/Madrid')

def angdiff(a, b): return abs((a - b + 180) % 360 - 180)
def against(f, brg): return f['spd'] >= 5 and angdiff(f['hdg'], brg) > 75   # a moving bus heading the other way
def bearing(a, b): return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360

def seg_dist(a, b, x, y):
    """(distance, fraction along a-b) of the closest point of segment a-b to (x, y)."""
    dx, dy = b[0] - a[0], b[1] - a[1]; L = dx * dx + dy * dy
    u = 0 if L == 0 else max(0, min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / L))
    return math.hypot(x - a[0] - u * dx, y - a[1] - u * dy), u

class Shape:
    def __init__(s, pts):
        s.xy = [xy(*p) for p in pts]; s.cum = [0.0]
        for a, b in zip(s.xy, s.xy[1:]): s.cum.append(s.cum[-1] + math.dist(a, b))
        s.L = s.cum[-1]; s.loop = math.dist(s.xy[0], s.xy[-1]) < 200
        s.brg = [bearing(a, b) for a, b in zip(s.xy, s.xy[1:])]
        s.grid = collections.defaultdict(list)   # 100 m cells -> segments within NEAR of the cell
        for i, (a, b) in enumerate(zip(s.xy, s.xy[1:])):
            for gx in range(int((min(a[0], b[0]) - NEAR) // 100), int((max(a[0], b[0]) + NEAR) // 100) + 1):
                for gy in range(int((min(a[1], b[1]) - NEAR) // 100), int((max(a[1], b[1]) + NEAR) // 100) + 1): s.grid[gx, gy].append(i)
    def seg(s, i, x, y):
        d, u = seg_dist(s.xy[i], s.xy[i + 1], x, y); return d, s.cum[i] + u * (s.cum[i + 1] - s.cum[i])
    def cands(s, f):
        """[(distance, progress)]: closest point of each run of segments within NEAR that the bus is not driving against."""
        out, run = [], None
        for i in sorted(s.grid.get((int(f['x'] // 100), int(f['y'] // 100)), ())):
            d, p = s.seg(i, f['x'], f['y'])
            if d > NEAR or (against(f, s.brg[i]) and s.cum[i + 1] - s.cum[i] > 1): continue
            if run and i == run[2] + 1:
                run[:] = [d, p, i] if d < run[0] else [run[0], run[1], i]; continue
            run = [d, p, i]; out.append(run)
        return [(d, p) for d, p, _ in out]
    def dist(s, x, y): return min(s.seg(i, x, y)[0] for i in range(len(s.xy) - 1))
    def at(s, p):
        p = max(0.0, min(s.L, p)); i = min(max(0, bisect.bisect_right(s.cum, p) - 1), len(s.xy) - 2)
        u = (p - s.cum[i]) / ((s.cum[i + 1] - s.cum[i]) or 1)
        return (s.xy[i][0] + u * (s.xy[i + 1][0] - s.xy[i][0]), s.xy[i][1] + u * (s.xy[i + 1][1] - s.xy[i][1]))
    def advance(s, p1, p2):
        if s.loop and p1 > s.L - 1500 and p2 < 1500: return p2 + s.L - p1   # next lap
        return p2 - p1 if p2 >= p1 - 60 else None

def load_fixes(paths):
    seen, by = set(), collections.defaultdict(list)
    for path in paths:
        for l in (gzip.open(path, 'rt') if path.endswith('.gz') else open(path)):
            r = json.loads(l); k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in seen: continue
            seen.add(k); x, y = xy(r['lat'], r['lon'])
            by[r['line'], r['tray']].append(dict(t=datetime.fromisoformat(r['pos_time']).replace(tzinfo=TZ).timestamp(), x=x, y=y,
                                                 hdg=r.get('hdg') or 0, spd=r.get('spd') or 0, time=r['pos_time']))
    return by

def chain(fixes):
    """Buses: a fix joins the bus seen 0 to 180 s before within reach at VMAX whose position, carried forward along its heading,
    is nearest; 180 s without a fix ends a bus. Then despike()."""
    done, live = [], []
    for f in sorted(fixes, key=lambda f: f['t']):
        live = [b for b in live if f['t'] - b[-1]['t'] <= 180 or done.append(b)]
        best = None
        for b in live:
            g, dt = b[-1], f['t'] - b[-1]['t']
            if dt <= 0 or math.dist((f['x'], f['y']), (g['x'], g['y'])) > 50 + VMAX * dt: continue
            v = g['spd'] / 3.6 * dt if g['spd'] >= 5 else 0; h = math.radians(g['hdg'])
            d = math.dist((f['x'], f['y']), (g['x'] + v * math.sin(h), g['y'] + v * math.cos(h)))
            if best is None or d < best[0]: best = (d, b)
        if best: best[1].append(f)
        else: live.append([f])
    return [despike(b) for b in done + live]

def despike(bus):
    """Drop fixes off the line between their neighbors (> 30 m) that would need more than twice the reported speed plus 3 m/s."""
    out = bus[:1]
    for f, g in zip(bus[1:], bus[2:]):
        e, P = out[-1], lambda h: (h['x'], h['y'])
        v = (math.dist(P(e), P(f)) + math.dist(P(f), P(g))) / max(1, g['t'] - e['t'])
        if not (seg_dist(P(e), P(g), *P(f))[0] > 30 and v > 2 * max(e['spd'], f['spd'], g['spd']) / 3.6 + 3): out.append(f)
    return out + bus[len(bus) - 1:] if len(bus) > 1 else out

def match(sh, bus):
    """Progress per fix (None = off; f['d'] = distance to the shape). Viterbi costs: on (d/30)^2, off 5, skip 12, restart 25."""
    layers = []
    for f in bus:
        f['c'] = sh.cands(f); prev, layer = layers[-1] if layers else None, []
        for d, p in f['c'] + [(None, None)]:
            best = (0.0, None) if prev is None else (math.inf, None)
            for j, (c0, _, lp, lt, *_) in enumerate(prev or []):
                a = None if d is None or lp is None else sh.advance(lp, p)
                tc = 0.0 if d is None or lp is None else 25.0 if a is None else 12.0 if a > VMAX * (f['t'] - lt) + 150 else 0.0
                if c0 + tc < best[0]: best = (c0 + tc, j)
            lp, lt = (p, f['t']) if d is not None else (prev[best[1]][2:4] if prev else (None, None))
            layer.append((best[0] + (5.0 if d is None else (d / 30) ** 2), p, lp, lt, best[1], d))
        layers.append(layer)
    k, out = min(range(len(layers[-1])), key=lambda k: layers[-1][k][0]), []
    for f, layer in zip(reversed(bus), reversed(layers)): out.append(layer[k][1]); f['d'] = layer[k][5]; k = layer[k][4]
    return out[::-1]

def traversals(sh, bus, prog):
    """Between consecutive on-shape fixes i < j: (kind, entry progress, exit progress, bus, prog, i, j)."""
    on = [i for i, p in enumerate(prog) if p is not None]
    for i, j in zip(on, on[1:]):
        a, dt, offs = sh.advance(prog[i], prog[j]), bus[j]['t'] - bus[i]['t'], bus[i + 1:j]
        if a is None or dt > 600: continue
        kind = 'skip' if a > VMAX * dt + 150 else 'follow' if not offs else 'detour' if sum(not f['c'] for f in offs) >= 0.8 * len(offs) else None
        if kind: yield kind, prog[i], prog[i] + a, bus, prog, i, j

def resample(c, step):
    out = [c[0]]
    for a, b in zip(c, c[1:]):
        n = max(1, int(math.dist(a, b) // step)); out += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(1, n + 1)]
    return out

def project(c, f):
    """(distance, arc length) of the closest point of polyline c on a segment that the fix is not driving against."""
    best, s = None, 0.0
    for a, b in zip(c, c[1:]):
        L = math.dist(a, b)
        if L > 0 and not against(f, bearing(a, b)):
            d, u = seg_dist(a, b, f['x'], f['y'])
            if best is None or d < best[0]: best = (d, s + u * L)
        s += L
    return best

def principal(E, X, skel, fixes, h=20.0):
    """Curve from E to X through the fixes: start from skel, then 8 rounds of Gaussian-weighted means along the curve."""
    c = resample([E] + skel + [X], 10)
    for _ in range(8):
        acc = [[0.0, 0.0, 0.0] for _ in c]; s = [0.0]
        for a, b in zip(c, c[1:]): s.append(s[-1] + math.dist(a, b))
        for f in fixes:
            pr = project(c, f)
            if pr is None or pr[0] > NEAR: continue   # outliers
            for k in range(bisect.bisect_left(s, pr[1] - 2 * h), bisect.bisect_right(s, pr[1] + 2 * h)):
                w = math.exp(-0.5 * ((s[k] - pr[1]) / h) ** 2); acc[k][0] += w * f['x']; acc[k][1] += w * f['y']; acc[k][2] += w
        c = resample([E] + [(ax / w, ay / w) if w > 0.3 else c[k] for k, (ax, ay, w) in enumerate(acc)][1:-1] + [X], 10)
    return c

def simplify(c, tol):
    """Douglas-Peucker."""
    if len(c) < 3: return c
    a, b = c[0], c[-1]
    k, d = max(((k, seg_dist(a, b, *p)[0]) for k, p in enumerate(c[1:-1], 1)), key=lambda v: v[1])
    return simplify(c[:k + 1], tol)[:-1] + simplify(c[k:], tol) if d > tol else [a, b]

def latlon(p): return [round(p[1] / KY + LAT0, 7), round(p[0] / KX + LON0, 7)]

DONOR_MED, DONOR_MAX = 10.0, 40.0   # another API shape's stretch replaces the traced path when its points lie at a median of
                                    # DONOR_MED m and at most DONOR_MAX m from it (both ways), with a length within 20%
_api = {}
def api_shapes():
    if not _api:
        D = f'{HOME}/data/shapes'
        _api.update({f[:-5]: Shape(json.load(open(f'{D}/{f}'))) for f in sorted(os.listdir(D)) if f.endswith('.json')})
    return _api

def passes_near(S, x, y, maxd=25.0):
    """Progress of each pass of S within maxd m of (x, y)."""
    out, run = [], None
    for i in range(len(S.xy) - 1):
        d, p = S.seg(i, x, y)
        if d <= maxd: run = (d, p) if run is None or d < run[0] else run
        elif run: out.append(run[1]); run = None
    return out + ([run[1]] if run else [])

def gaps(c1, c2):
    """Distances from points every 10 m along c1 to c2, and from c2 to c1."""
    near = lambda pts, c: [min(seg_dist(a, b, *p)[0] for a, b in zip(c, c[1:])) for p in resample(pts, 10)]
    return near(c1, c2) + near(c2, c1)

def donor(curve):
    """(trayecto, path): the stretch of an API shape, in either direction, that runs along curve from its first to its last point
    (DONOR_MED, DONOR_MAX). The traced path cuts corners between fixes about 80 m apart; an API shape that already uses the road
    follows it, and comes from the same source as the rest of the feed. None when no API shape covers the road."""
    L = sum(map(math.dist, curve, curve[1:])); best = None
    for t, S in api_shapes().items():
        for a in passes_near(S, *curve[0]):
            for b in passes_near(S, *curve[-1]):
                if not 0.8 * L <= abs(b - a) <= 1.25 * L + 30: continue
                lo, hi = min(a, b), max(a, b)
                path = [S.at(lo)] + [p for p, c in zip(S.xy, S.cum) if lo < c < hi] + [S.at(hi)]
                path = path if a <= b else path[::-1]
                g = gaps(curve, path); med = stt.median(g)
                if med <= DONOR_MED and max(g) <= DONOR_MAX and (best is None or med < best[0]): best = (med, t, path)
    return None if best is None else (best[1], [curve[0]] + best[2][1:-1] + [curve[-1]])

def stop_seqs(zpath):
    z = zipfile.ZipFile(zpath); rd = lambda n: csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8'))
    stops = {r['stop_id']: (r['stop_name'], float(r['stop_lat']), float(r['stop_lon'])) for r in rd('stops.txt')}
    shape_of = {r['trip_id']: r['shape_id'] for r in rd('trips.txt')}; seq = collections.defaultdict(list)
    for r in rd('stop_times.txt'): seq[r['trip_id']].append((int(r['stop_sequence']), r['stop_id']))
    out = collections.defaultdict(set)
    for t, s in seq.items(): out[shape_of[t]].add(tuple(st for _, st in sorted(s)))
    return stops, out

def stop_prog(sh, seq, stops):
    """[(distance, progress)] per stop, searching each stop from the previous one's segment as shapes.stop_progress does."""
    out, i0, lo = [], 0, 0.0
    for st in seq:
        x, y = xy(*stops[st][1:])
        d, p, i0 = min(sh.seg(i, x, y) + (i,) for i in range(i0, len(sh.xy) - 1) if sh.cum[i + 1] >= lo)
        out.append((d, p)); lo = max(lo, p)
    return out

def q(v): v = sorted(v); return f'{stt.median(v):.0f}/{v[int(0.9 * (len(v) - 1))]:.0f}'

def check(tray, fixes, sh, api, seqs, stops):
    """Report the stretches of one trayecto. Returns the confirmed ones as (from m, to m, new path, note), and the stretches that
    pass every test but the path tests (the traversals agree that the shape is wrong, not on the path) as (from m, to m)."""
    trav, onprog, n = [], [], 0
    for line, t in fixes:
        if t != tray: continue
        for bus in chain(fixes[line, t]):
            prog = match(sh, bus); n += len(bus); onprog.append((bus, prog)); trav += traversals(sh, bus, prog)
    ev = sorted((v for v in trav if v[0] != 'follow'), key=lambda v: v[1]); groups = []
    for v in ev:   # single linkage on (entry, exit)
        g = next((g for g in groups if any(abs(v[1] - w[1]) <= 300 and abs(v[2] - w[2]) <= 300 for w in g)), None)
        (g.append(v) if g else groups.append([v]))
    head, out, pending = f'{tray} ({"corrected, " if sh is not api else ""}{sh.L:.0f} m, {n} fixes)', [], []
    for g in groups:
        if len(g) < 2: continue
        ends = []   # per traversal: fixes within TIGHT m of the shape that bound it (up to 10 on-shape fixes before and after)
        for _, pa, _, bus, prog, i, j in g:
            ki = next((k for k in range(i, max(-1, i - 10), -1) if prog[k] is None or bus[k]['d'] <= TIGHT), i)
            kj = next((k for k in range(j, min(len(bus), j + 10)) if prog[k] is None or bus[k]['d'] <= TIGHT), j)
            ki, kj = (ki if prog[ki] is not None else i), (kj if prog[kj] is not None and sh.advance(pa, prog[kj]) is not None else j)
            ends.append((ki, kj, prog[ki], pa + sh.advance(pa, prog[kj])))
        lo, hi = max(e[2] for e in ends), min(e[3] for e in ends)
        if hi - lo < 50: lo, hi = stt.median(e[2] for e in ends), stt.median(e[3] for e in ends)
        inside = lambda p: p is not None and lo + 50 < p < hi - 50
        passes = 0   # buses on the shape inside: runs of fixes within TIGHT m of it spanning 50 m or more
        for bus, pr in onprog:
            run = []
            for f, p in zip(bus + [None], pr + [None]):
                if inside(p) and f['d'] <= TIGHT: run.append(p)
                elif not inside(p): passes += bool(run) and max(run) - min(run) >= 50; run = []
        offs = [f for v in g for f in v[3][v[5] + 1:v[6]]]; kinds = collections.Counter(v[0] for v in g)
        msg = f'{head}: {lo:.0f}-{hi:.0f} m, {len(g)} traversals {dict(kinds)}, {len(offs)} fixes in between, {passes} passes on the shape inside'
        if len(g) < MIN_TRAV or not offs: print(msg + ', not confirmed (too few traversals or no fixes in between)'); continue
        if hi - lo < 50 or not sh.loop and (lo < 30 or hi > sh.L - 30): print(msg + ', not a stretch (bus off the shape at a terminal or back where it left)'); continue
        use = [[f for k, f in enumerate(v[3][ki:kj + 1], ki) if v[4][k] is None or lo <= v[1] + (sh.advance(v[1], v[4][k]) or -1e9) <= hi]
               for v, (ki, kj, _, _) in zip(g, ends)]   # per traversal, its fixes in the stretch
        dedup = lambda u: [p for k, p in enumerate(u) if all(math.dist(p, r) > 15 for r in u[:k])]   # one point per place
        skel = max((dedup([(f['x'], f['y']) for f in u]) for u in use), key=len)   # first path: the traversal with most fixes
        flat = [f for u in use for f in u]
        curve = simplify(principal(sh.at(lo), sh.at(hi), skel, flat), SIMPLIFY)
        dn = donor(curve); src = f'path from the API shape of {dn[0]}' if dn else 'path traced from the fixes'
        if dn: curve = dn[1]
        per = sorted(stt.median(project(curve, f)[0] if project(curve, f) else 999 for f in v[3][v[5] + 1:v[6]]) for v in g if v[6] > v[5] + 1)
        proj = [[project(curve, f) for f in u] for u in use]
        fwd = [bool(e and f and f[1] >= e[1] - 30) for u in proj for e, f in zip(u, u[1:])]; fwd = sum(fwd) / max(1, len(fwd))
        spliced = Shape([latlon(p) for p in [p for p, c in zip(sh.xy, sh.cum) if c < lo] + curve + [p for p, c in zip(sh.xy, sh.cum) if c > hi]])
        dirdist = lambda c: [(project(c, f) or (999,))[0] for f in offs]   # distance along the bus's direction of travel
        before, after = dirdist(sh.xy), dirdist(spliced.xy)
        in_stops = sorted({stops[st][0] for seq in seqs.get(tray, ()) for st, (d, p) in zip(seq, stop_prog(api, seq, stops)) if lo < p < hi})
        turn = max((angdiff(bearing(a, b), bearing(b, c)) for a, b, c in zip(curve, curve[1:], curve[2:])), default=0)
        ok = passes <= 0.1 * (len(g) + passes) and per[-1] <= CONSISTENT and fwd >= 0.9 and turn <= MAX_TURN
        note = (f'{len(g)} traversals ({", ".join(f"{c} {k}" for k, c in kinds.items())}), {len(offs)} fixes in between at median/p90 {q(before)} m '
                f'from the {"API" if sh is api else "corrected"} shape and {q(after)} m from the new path in their direction; {passes} passes on the shape inside; {src}')
        print(f'{msg}, {"CONFIRMED" if ok else "not confirmed"}: fixes in between at median/p90 {q(before)} m from the shape and {q(after)} m from the '
              f'new path in their direction (traversal medians {per[0]:.0f} to {per[-1]:.0f} m, {100 * fwd:.0f}% of steps forward, sharpest turn {turn:.0f} degrees), '
              f'path {sum(map(math.dist, curve, curve[1:])):.0f} m for {hi - lo:.0f} m of shape ({src}), stops inside: {", ".join(in_stops) or "none"}')
        if ok: out.append((lo, hi, curve, note))
        elif passes <= 0.1 * (len(g) + passes): pending.append((lo, hi))
    return out, pending

def splice(sh, tags, A, B, curve):
    """Shape sh with [A, B] m replaced by curve (which starts and ends on sh), and the tags of the points kept."""
    ka, kb = [k for k, c in enumerate(sh.cum) if c < A], [k for k, c in enumerate(sh.cum) if c > B]
    return (Shape([latlon(p) for p in [sh.xy[k] for k in ka] + curve + [sh.xy[k] for k in kb]]),
            [tags[k] for k in ka] + [None] * len(curve) + [tags[k] for k in kb])

def to_api(sh, tags, m, end):
    """API meters of position m on sh: exact on a kept API segment, else the kept API point before (start) or after (end)."""
    i = bisect.bisect_right(sh.cum, m) - 1
    if 0 <= i < len(tags) - 1 and tags[i] is not None and tags[i + 1] is not None and tags[i + 1] > tags[i]: return tags[i] + m - sh.cum[i]
    ks = [k for k, t in enumerate(tags) if t is not None and (sh.cum[k] >= m if end else sh.cum[k] <= m)]
    return tags[ks[0] if end else ks[-1]] if ks else (tags[-1] if end else 0.0)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('rec', nargs='+'); ap.add_argument('--zip', default=f'{HOME}/site/gtfs.zip')
    ap.add_argument('--tray', nargs='*'); ap.add_argument('--write', action='store_true'); ap.add_argument('--corrected', action='store_true')
    a = ap.parse_args()
    stops, seqs = stop_seqs(a.zip); fixes = load_fixes(a.rec); D, O = f'{HOME}/data/shapes', f'{HOME}/gtfs_parts/shapes'
    span = sorted(f['time'] for v in fixes.values() for f in v); print(f'{len(span)} fixes, {span[0]} to {span[-1]}'); written = {}
    for tray in sorted({t for _, t in fixes} & {f[:-5] for f in os.listdir(D)}):
        if a.tray and tray not in a.tray: continue
        raw = open(f'{D}/{tray}.json', 'rb').read(); md5 = hashlib.md5(raw).hexdigest(); api = sh = Shape(json.loads(raw))
        ov = json.load(open(f'{O}/{tray}.json')) if os.path.exists(f'{O}/{tray}.json') else None
        if a.corrected and ov and ov['api_md5'] == md5: sh = Shape(ov['points'])
        elif a.corrected and ov: print(f'{tray}: correction is stale (the API shape changed), checking the API shape')
        new, pending = check(tray, fixes, sh, api, seqs, stops)
        if not a.write or sh is not api: continue
        work, tags, changed, notes = api, list(api.cum), [], []   # tags: API meters of the points kept from the API shape
        for _ in range(3):   # a correction can uncover the next stretch, so check the corrected shape again
            done = False
            for A, B, curve, note in sorted(new, key=lambda s: -s[0]):   # from the end, so earlier positions stay valid
                w, t = splice(work, tags, A, B, curve); worst = max((d for seq in seqs.get(tray, ()) for d, _ in stop_prog(w, seq, stops)), default=0)
                if worst > STOP_M: print(f'  {A:.0f}-{B:.0f} m not written: a stop is {worst:.0f} m from the new shape'); continue
                changed.append([round(to_api(work, tags, A, False)), round(to_api(work, tags, B, True))]); notes.append(note); work, tags, done = w, t, True
            if not done: break
            new, pending = check(tray, fixes, work, api, seqs, stops)
        if work is api: continue
        if pending: print(f'  not written: the corrected shape still has {[(round(x), round(y)) for x, y in pending]} m without one traced path'); continue
        os.makedirs(O, exist_ok=True)
        order = sorted(range(len(changed)), key=lambda k: changed[k])
        json.dump(dict(points=[latlon(p) for p in work.xy], api_md5=md5, changed=[changed[k] for k in order],
                       note=f'fixes {span[0][:10]} to {span[-1][:10]}: ' + '; '.join(f'{changed[k][0]}-{changed[k][1]} m: {notes[k]}' for k in order)),
                  open(f'{O}/{tray}.json', 'w'))
        print(f'  wrote {O}/{tray}.json: {work.L:.0f} m (API {api.L:.0f} m), API meters changed {[changed[k] for k in order]}')
        written[tray] = (api, work, [changed[k] for k in order])
    if a.write: propagate(written, fixes, seqs, stops, span)

def propagate(written, fixes, seqs, stops, span):
    """The API repeats a wrong road in every shape that shares it (L1, C2, and L12 near the Clínico). Give another trayecto the same
    new path when its API shape runs along the removed stretch in the same direction (90% of it within 15 m), its own buses show 3
    or more fixes on the new path and at most 10% of their fixes there on the removed road, no stop of its trips lies on the removed
    stretch, and the trayecto has no correction file and no stretch without one traced path (check())."""
    D, O = f'{HOME}/data/shapes', f'{HOME}/gtfs_parts/shapes'
    for src, (api, work, changed) in written.items():
        for x0, x1 in changed:
            old = [api.at(p) for p in range(int(x0) + 30, int(x1) - 30, 10)]; olddir = [bearing(api.at(p), api.at(p + 5)) for p in range(int(x0) + 30, int(x1) - 30, 10)]
            e0, e1 = api.at(x0), api.at(x1)
            k0 = min(range(len(work.xy)), key=lambda k: math.dist(work.xy[k], e0)); k1 = min(range(len(work.xy)), key=lambda k: math.dist(work.xy[k], e1))
            new = work.xy[k0:k1 + 1]
            for t, S in api_shapes().items():
                if t == src or os.path.exists(f'{O}/{t}.json') or t in written: continue
                near = [min((S.seg(i, *p)[0], i) for i in range(len(S.xy) - 1)) for p in old]
                if sum(d <= 15 and angdiff(S.brg[i], b) <= 45 for (d, i), b in zip(near, olddir)) < 0.9 * len(old): continue
                own = [f for (_, tt), v in fixes.items() if tt == t for f in v]
                on_new = sum(min(seg_dist(a, b, f['x'], f['y'])[0] for a, b in zip(new, new[1:])) <= 25 for f in own)
                on_old = sum(min(seg_dist(a, b, f['x'], f['y'])[0] for a, b in zip(old, old[1:])) <= 25 and min(seg_dist(a, b, f['x'], f['y'])[0] for a, b in zip(new, new[1:])) > 40 for f in own)
                p0, p1 = (min(passes_near(S, *e, maxd=30), key=lambda p: abs(p - S.L / 2), default=None) for e in (e0, e1))
                head = f'  {t} shares {src} {x0}-{x1} m: {on_new} fixes on the new path, {on_old} on the removed road'
                if p0 is None or p1 is None or p1 <= p0: print(head + ', not propagated (ends not found in order)'); continue
                if on_new < 3 or on_old > 0.1 * (on_new + on_old): print(head + ', not propagated (evidence)'); continue
                if any(p0 < p < p1 for seq in seqs.get(t, ()) for _, p in stop_prog(S, seq, stops)): print(head + ', not propagated (a stop on it)'); continue
                if check(t, fixes, S, S, seqs, stops)[1]: print(head + ', not propagated (the trayecto has a stretch without one traced path)'); continue
                sh, tags = splice(S, list(S.cum), p0, p1, new)
                raw = open(f'{D}/{t}.json', 'rb').read()
                json.dump(dict(points=[latlon(p) for p in sh.xy], api_md5=hashlib.md5(raw).hexdigest(), changed=[[round(p0), round(p1)]],
                               note=f'fixes {span[0][:10]} to {span[-1][:10]}: {round(p0)}-{round(p1)} m: same stretch as the {src} correction; '
                                    f'{on_new} fixes of {t} on the new path, {on_old} on the removed road'), open(f'{O}/{t}.json', 'w'))
                print(head + f', wrote {O}/{t}.json ({round(p0)}-{round(p1)} m)')

if __name__ == '__main__':
    main()
