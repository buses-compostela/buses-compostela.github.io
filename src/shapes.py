"""Route shapes per trayecto, and all geometry on them: one flat frame in meters (xy), the closest point of a shape (nearest), every
place where a shape passes a position (visits), and the progress of stops along a shape (stop_progress). The tracker, the truth
(arrivals.py) and the build all measure with these.

The shapes are data/shapes/ when it exists (the build), else shapes.txt of out/gtfs.zip (the realtime server, which then uses exactly
the shapes of the feed it serves).

Corrections: gtfs_parts/shapes/<trayecto>.json ({"points": [[lat, lon], ...], "api_md5": md5 of the data/shapes file it corrects,
"changed": [[from m, to m], ...] of the API shape, "note": ...}) replaces the API shape in the build while the API shape is the one
it was made for. A changed API shape makes the build ignore the correction (listed in OVERRIDES['stale']).

shape(tray) -> (points [(lat, lon)], cumulative meters)
stop_progress(tray, stop coords) -> progress in meters along the shape for each stop, monotone non-decreasing
(search for each stop starts at the segment of the previous stop, so loops and repeated places stay in order).
"""
import csv, hashlib, io, json, math, os, bisect, zipfile

import sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
LAT0, LON0 = 42.88, -8.54
KX, KY = 111320 * math.cos(math.radians(LAT0)), 110540
def xy(lat, lon): return ((lon - LON0) * KX, (lat - LAT0) * KY)

OVERRIDES = {'applied': [], 'stale': []}

def _raw():
    d, o = f'{HOME}/data/shapes', f'{HOME}/gtfs_parts/shapes'
    if os.path.isdir(d):
        raw = {f[:-5]: [tuple(p) for p in json.load(open(f'{d}/{f}'))] for f in sorted(os.listdir(d)) if f.endswith('.json')}
        for f in sorted(os.listdir(o)) if os.path.isdir(o) else []:
            if not f.endswith('.json') or f[:-5] not in raw: continue
            ov = json.load(open(f'{o}/{f}'))
            if ov.get('api_md5') == hashlib.md5(open(f'{d}/{f}', 'rb').read()).hexdigest():
                raw[f[:-5]] = [tuple(p) for p in ov['points']]; OVERRIDES['applied'].append(f[:-5])
            else: OVERRIDES['stale'].append(f[:-5])
        return raw
    rows = {}
    for r in csv.DictReader(io.TextIOWrapper(zipfile.ZipFile(f'{HOME}/out/gtfs.zip').open('shapes.txt'), encoding='utf-8')):
        rows.setdefault(r['shape_id'], []).append((int(r['shape_pt_sequence']), float(r['shape_pt_lat']), float(r['shape_pt_lon'])))
    return {k: [(la, lo) for _, la, lo in sorted(v)] for k, v in rows.items()}

_shapes = {}
def _load():
    if _shapes: return
    for tray, pts in _raw().items():
        out = [pts[0]]
        for p in pts[1:]:   # drop points within 0.5 m of the previous kept point (duplicate shape_dist_traveled otherwise)
            a, b = xy(*out[-1]), xy(*p)
            if math.hypot(a[0] - b[0], a[1] - b[1]) >= 0.5: out.append(p)
        xys = [xy(*p) for p in out]
        cum = [0.0]
        for a, b in zip(xys, xys[1:]): cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
        _shapes[tray] = (out, xys, cum)

def trayectos():
    _load(); return list(_shapes)

def shape(tray):
    _load(); s = _shapes.get(tray)
    return None if s is None else (s[0], s[2])

def xys(tray):
    _load(); return _shapes[tray][1]

def nearest(tray, x, y, lo=0.0, hi=None, start_seg=0):
    """Closest point on the shape within progress range [lo, hi]. Returns (distance m, progress m, segment index)."""
    _load()
    pts, xs, cum = _shapes[tray]
    best = None
    i0 = max(0, bisect.bisect_right(cum, lo) - 1, start_seg)
    for i in range(i0, len(xs) - 1):
        if hi is not None and cum[i] > hi: break
        ax, ay = xs[i]; bx, by = xs[i + 1]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        u = 0 if L == 0 else max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / L))
        d = math.hypot(x - (ax + u * dx), y - (ay + u * dy))
        if best is None or d < best[0]: best = (d, cum[i] + u * (cum[i + 1] - cum[i]), i)
    return best

CELL = 100        # m, grid of shape segments for visits()
_grids = {}

def visits(tray, x, y, off):
    """Every place where the shape passes within off m of (x, y), in order of progress: [(distance m, progress m, segment index)], the
    closest point of each pass. Several on loops and where a street is used twice."""
    _load()
    pts, xs, cum = _shapes[tray]
    g = _grids.get((tray, off))
    if g is None:
        g = _grids[(tray, off)] = {}
        for i, ((ax, ay), (bx, by)) in enumerate(zip(xs, xs[1:])):
            for cx in range(int((min(ax, bx) - off) // CELL), int((max(ax, bx) + off) // CELL) + 1):
                for cy in range(int((min(ay, by) - off) // CELL), int((max(ay, by) + off) // CELL) + 1): g.setdefault((cx, cy), []).append(i)
    out, run, last = [], None, -2
    for i in g.get((int(x // CELL), int(y // CELL)), ()):
        (ax, ay), (bx, by) = xs[i], xs[i + 1]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        u = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / L)) if L else 0
        d = math.hypot(x - ax - u * dx, y - ay - u * dy)
        if d > off: continue
        c = (d, cum[i] + u * (cum[i + 1] - cum[i]), i)
        if run and (i != last + 1 or c[1] - run[1] > 2 * off + 70):      # not the next segment, or longer than a pass can be: a new one
            out.append(run[0]); run = None
        if run is None: run = [c, c[1]]
        else: run[0] = min(run[0], c)
        last = i
    if run: out.append(run[0])
    return out

def bearing(tray, i):
    """Degrees from north of segment i of the shape."""
    _load(); xs = _shapes[tray][1]
    return math.degrees(math.atan2(xs[i + 1][0] - xs[i][0], xs[i + 1][1] - xs[i][1])) % 360

def stop_progress(tray, coords):
    """Monotone progress (m) of an ordered list of (lat, lon) stops along the shape of tray."""
    _load()
    out, seg, last = [], 0, 0.0
    for lat, lon in coords:
        x, y = xy(lat, lon)
        # look ahead from the previous stop, but not past the point where a nearer match exists much later
        b = nearest(tray, x, y, lo=last, start_seg=seg)
        d, p, i = b
        out.append(max(p, last)); last, seg = max(p, last), i
    return out


_loops = {}
def is_loop(tray, thr=200.0):
    """True when the first and last point of the shape are within `thr` meters (circular lines)."""
    if tray not in _loops:
        _load(); xs = _shapes[tray][1]
        _loops[tray] = math.hypot(xs[0][0] - xs[-1][0], xs[0][1] - xs[-1][1]) < thr
    return _loops[tray]

def length(tray):
    _load(); return _shapes[tray][2][-1]

def end_xy(tray, last):
    """Coordinates (meters, local frame) of the last (or first) shape point."""
    _load(); xs = _shapes[tray][1]; return xs[-1] if last else xs[0]
