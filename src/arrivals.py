"""When buses passed each stop, rebuilt from recorded positions and the route shapes of the feed. A pass counts whether or not the
bus stopped.

The API has no vehicle id, so fixes of one line and trayecto are chained by progress along the shape: a fix extends the chain whose
speed best predicts its progress. Between two fixes of a chain (at most MAX_GAP s apart) the time at a stop's shape_dist_traveled is
interpolated with a monotone cubic through both fixes, with the reported speeds as end slopes: it reduces to constant speed when the
speeds agree with the mean speed, and bends when the bus is leaving or approaching a standstill. A chain that begins just after a
stop, or ends just before it, passes it at that fix. A route's first stop is timed at departure. Fixes farther than OFF m from the shape are ignored.

holdout() scores the interpolation: hide each middle fix of a chain and predict when the bus reached that point."""
import bisect, collections, csv, io, math
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Europe/Madrid')
OFF = 40          # m from the shape
MAX_GAP = 180     # s between chained fixes
VMAX = 25         # m/s
JOIN_GAP = 600    # s without a usable position after which two pieces are not joined into one run
BACK = 300        # m a run may seem to go back where two pieces join
EDGE = 60         # m: chain ends this close to a stop count as passing it
DEP = 40          # m past the first stop: the bus has left
KX, KY = 111320 * math.cos(math.radians(42.88)), 110540

def ts(s):
    d = datetime.fromisoformat(s)
    return (d if d.tzinfo else d.replace(tzinfo=TZ)).timestamp()

def load_feed(z):
    """z: the GTFS zip. Returns shapes {tray: [(x, y, m)]} and stops {(line, tray): [(stop_id, m)]}."""
    rd = lambda n: csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8'))
    pts = collections.defaultdict(list)
    for r in rd('shapes.txt'):
        pts[r['shape_id']].append((int(r['shape_pt_sequence']), float(r['shape_pt_lon']) * KX, float(r['shape_pt_lat']) * KY,
                                   float(r['shape_dist_traveled'])))
    shapes = {k: [p[1:] for p in sorted(v)] for k, v in pts.items()}
    trip = {r['trip_id']: (r['route_id'], r['shape_id']) for r in rd('trips.txt')}
    stops = collections.defaultdict(set)
    for r in rd('stop_times.txt'): stops[trip[r['trip_id']]].add((r['stop_id'], float(r['shape_dist_traveled'])))
    return shapes, {k: sorted(v, key=lambda s: s[1]) for k, v in stops.items()}

CELL = 100        # m, grid of shape pieces for project()
_grids = {}

def grid(shape):
    g = _grids.get(id(shape))
    if g is None or g[0] is not shape:
        cells = collections.defaultdict(list)
        for i, ((ax, ay, _), (bx, by, _)) in enumerate(zip(shape, shape[1:])):
            for cx in range(int((min(ax, bx) - OFF) // CELL), int((max(ax, bx) + OFF) // CELL) + 1):
                for cy in range(int((min(ay, by) - OFF) // CELL), int((max(ay, by) + OFF) // CELL) + 1):
                    cells[(cx, cy)].append(i)
        g = _grids[id(shape)] = (shape, cells)
    return g[1]

def project(shape, x, y):
    """Progress (m) of each place where the shape passes within OFF m of (x, y): several on loops and repeated roads."""
    out, run, last = [], None, -2
    for i in grid(shape).get((int(x // CELL), int(y // CELL)), ()):
        (ax, ay, am), (bx, by, bm) = shape[i], shape[i + 1]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        u = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / L)) if L else 0
        d = math.hypot(x - ax - u * dx, y - ay - u * dy)
        if d > OFF: continue
        c = (d, am + u * (bm - am))
        if run and (i != last + 1 or c[1] - run[1] > 150):      # a new visit of the shape
            out.append(run[0]); run = None
        if run is None: run = [c, c[1]]
        else: run[0] = min(run[0], c)
        last = i
    if run: out.append(run[0])
    return [m for _, m in out]

class Chain(list):
    last = None      # (stop index, time) of its latest pass, kept by predict.Model

class Chainer:
    """Chains fixes one at a time (in the order they arrive). Each chain is a list of (t, progress m, speed m/s, x, y)."""
    def __init__(self, shapes):
        self.shapes, self.live = shapes, collections.defaultdict(list)
        self.recent = collections.defaultdict(collections.deque)     # line -> (t, x, y, speed) of the last MAX_GAP s

    def add(self, line, tray, t, lat, lon, spd_kmh):
        """Returns (chain, extended): the chain the fix went to, and whether it has an earlier fix. (None, False) if off the shape."""
        if tray not in self.shapes: return None, False
        x, y, spd = lon * KX, lat * KY, (spd_kmh or 0) / 3.6
        seen = self.recent[line]
        while seen and t - seen[0][0] > MAX_GAP: seen.popleft()
        stood = list(seen); seen.append((t, x, y, spd))
        cand = project(self.shapes[tray], x, y)
        if not cand: return None, False
        live = self.live[(line, tray)] = [c for c in self.live[(line, tray)] if t - c[-1][0] <= MAX_GAP]
        best = None
        for c in live:
            t0, m0, v0 = c[-1][:3]
            dt = t - t0
            if dt <= 0: continue
            for m in cand:
                if -40 <= m - m0 <= VMAX * dt + 80:
                    cost = abs(m - m0 - (v0 + spd) / 2 * dt) / (50 + 3 * dt)
                    if best is None or cost < best[0]: best = (cost, c, max(m, m0))
        if best:
            best[1].append((t, best[2], spd, x, y)); return best[1], True
        live.append(Chain([(t, cand[0], spd, x, y)]))
        x0, y0, m0 = self.shapes[tray][0]
        if m0 + DEP < cand[0] <= m0 + 800:       # first seen just after leaving: find the fix where it stood at the start
            for t1, x1, y1, v1 in reversed(stood):
                if 0 < t - t1 and math.hypot(x1 - x0, y1 - y0) <= 80:
                    live[-1].insert(0, (t1, m0, v1, x1, y1)); return live[-1], True
        return live[-1], False

def chains(rows, shapes):
    """rows: recorded fixes. Returns {(line, tray): [chain, ...]}."""
    ch, out, seen, known = Chainer(shapes), collections.defaultdict(list), set(), set()
    for r in sorted(rows, key=lambda r: r['pos_time']):
        k = (r['line'], r['tray'], r['pos_time'], r['lat'], r['lon'])
        if k in seen: continue
        seen.add(k)
        c, _ = ch.add(r['line'], r['tray'], ts(r['pos_time']), r['lat'], r['lon'], r['spd'])
        if c and id(c) not in known: known.add(id(c)); out[(r['line'], r['tray'])].append(c)
    return {k: join(v, shapes[k[1]][-1][2]) for k, v in out.items()}

def join(cs, length):
    """Chaining live cuts a run in pieces when a position jumps back, leaves the shape, or is missing for a while. Looking back, the
    pieces of one bus are one run: each end is joined to the nearest start that a bus could have reached, closest in time first."""
    pairs = []
    for i, a in enumerate(cs):
        for j, b in enumerate(cs):
            dt, dm = b[0][0] - a[-1][0], b[0][1] - a[-1][1]
            if i != j and 0 < dt <= JOIN_GAP and -BACK <= dm <= VMAX * dt and a[-1][1] < length - BACK: pairs.append((dt + max(0, -dm), i, j))
    after, before = {}, {}
    for _, i, j in sorted(pairs):
        if i not in after and j not in before: after[i] = j; before[j] = i
    out = []
    for i in range(len(cs)):
        if i in before: continue
        run, k = Chain(cs[i]), i
        while k in after:
            k = after[k]; m = run[-1][1]
            run += [(p[0], max(m, p[1]), *p[2:]) for p in cs[k]]
            for x in range(len(run) - len(cs[k]) + 1, len(run)):           # progress never decreases
                if run[x][1] < run[x - 1][1]: run[x] = (run[x][0], run[x - 1][1], *run[x][2:])
        out.append(run)
    return out

def time_at(a, b, m, speeds=True):
    """Time the bus was at progress m between fixes a and b (a[1] < m <= b[1])."""
    (t0, m0, v0), (t1, m1, v1) = a[:3], b[:3]
    dt, ds = t1 - t0, m1 - m0
    if not speeds: return t0 + dt * (m - m0) / ds
    mean = ds / dt
    d0, d1 = min(v0, 3 * mean), min(v1, 3 * mean)       # Fritsch-Carlson bound: progress stays monotone
    def pos(u):
        return (m0 + (u**3 - 2 * u**2 + u) * dt * d0 + (-2 * u**3 + 3 * u**2) * ds + (u**3 - u**2) * dt * d1)
    lo, hi = 0.0, 1.0
    for _ in range(20):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if pos(mid) < m else (lo, mid)
    return t0 + dt * hi

def passes(a, b, stops):
    """[(stop index, time)] of the stops passed between fixes a and b of a chain. The first stop of a route counts when the bus
    leaves it (DEP m past it), so waiting there is not an arrival."""
    out = []
    for i, (_, m) in enumerate(stops):
        g = m + DEP if i == 0 else m
        if a[1] < g <= b[1]: out.append((i, time_at(a, b, g)))
    return out

def arrivals(ch, stops):
    """{(stop_id, line): [(time, seconds between the two fixes around it, is a first-stop departure, is a last-stop arrival)]},
    sorted. Passes mid-route, departures at first stops."""
    raw = collections.defaultdict(list)
    for key, cs in ch.items():
        S = stops.get(key, [])
        for c in cs:
            for a, b in zip(c, c[1:]):
                for i, t in passes(a, b, S): raw[(S[i][0], key[0])].append((t, b[0] - a[0], i == 0, i == len(S) - 1))
            for i, (stop, m) in enumerate(S):
                if i == 0: continue
                if m <= c[0][1] <= m + EDGE: raw[(stop, key[0])].append((c[0][0], 0, False, i == len(S) - 1))
                if m - EDGE <= c[-1][1] < m: raw[(stop, key[0])].append((c[-1][0], 0, False, i == len(S) - 1))
    out = {}
    for k, v in raw.items():
        v.sort(); keep = [v[0]]
        for x in v[1:]:
            if x[0] - keep[-1][0] >= 90 or x[2] != keep[-1][2]: keep.append(x)
        out[k] = keep
    return out

SLOW = 2.5        # m/s, stops included: a bus out of sight is given this long to have passed

def unseen(ch, stops):
    """{(stop_id, line): [(from, to)]}: times when a bus may have passed without being seen. It was between two positions far apart in
    time, or its run begins or ends mid-route (signal lost, or the driver set the next route early)."""
    out = collections.defaultdict(list)
    for key, cs in ch.items():
        S = stops.get(key, [])
        for c in cs:
            for a, b in zip(c, c[1:]):
                if b[0] - a[0] > MAX_GAP:
                    for i, _ in passes(a, b, S): out[(S[i][0], key[0])].append((a[0], b[0]))
            if c[-1][1] - c[0][1] < 500: continue           # stood somewhere: not a run
            for stop, m in S:
                if m > c[-1][1] + EDGE: out[(stop, key[0])].append((c[-1][0], c[-1][0] + (m - c[-1][1]) / SLOW + 120))
                if m < c[0][1] - EDGE: out[(stop, key[0])].append((c[0][0] - (c[0][1] - m) / SLOW - 120, c[0][0]))
    return out

def next_pass(times, windows, t, end, horizon=3600):
    """Next pass at or after t - 30 s, from sorted times. None if there is none within the horizon, or if another bus may have passed
    before it unseen: then the answer is not known. The same goes for the last hour before `end`, the end of the recording: only the
    buses that came soon would count. A pass within 30 s of t gives no answer either: fixes are 29 s apart (median), so the recording
    cannot tell whether that bus had already gone."""
    if t > end - horizon: return None
    i = bisect.bisect_left(times, t - 30)
    if i == len(times) or times[i] - t > horizon or times[i] <= t + 30: return None
    return None if any(lo < times[i] and hi > t - 30 for lo, hi in windows) else times[i]

def holdout(ch):
    """Absolute error (s) of three interpolations at hidden fixes: straight line, along the shape, along the shape with speeds."""
    err = {'straight line': [], 'along shape': [], 'shape and speeds': []}
    for cs in ch.values():
        for c in cs:
            for a, h, b in zip(c, c[1:], c[2:]):
                if not (a[1] + 20 < h[1] < b[1] - 20 and b[0] - a[0] <= MAX_GAP): continue
                dx, dy = b[3] - a[3], b[4] - a[4]
                L = dx * dx + dy * dy
                u = max(0, min(1, ((h[3] - a[3]) * dx + (h[4] - a[4]) * dy) / L)) if L else 0
                err['straight line'].append(abs(a[0] + u * (b[0] - a[0]) - h[0]))
                err['along shape'].append(abs(time_at(a, b, h[1], speeds=False) - h[0]))
                err['shape and speeds'].append(abs(time_at(a, b, h[1]) - h[0]))
    return err
