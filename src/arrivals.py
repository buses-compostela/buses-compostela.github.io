"""When buses passed each stop, rebuilt from recorded positions and the route shapes of the feed. A pass counts whether or not the
bus stopped.

The API has no vehicle id, so fixes of one line and trayecto are chained by progress along the shape (shapes.visits gives the places
where the shape passes a fix): a fix extends the chain whose speed best predicts its progress. Between two fixes of a chain (at most MAX_GAP s apart) the time at a stop's shape_dist_traveled is
interpolated with a monotone cubic through both fixes, with the reported speeds as end slopes: it reduces to constant speed when the
speeds agree with the mean speed, and bends when the bus is leaving or approaching a standstill. A chain that begins just after a
stop, or ends just before it, passes it at that fix. A route's first stop is timed at departure (left()). Fixes farther than OFF m from the shape are ignored.

holdout() scores the interpolation: hide each middle fix of a chain and predict when the bus reached that point."""
import bisect, collections, math, os, sys
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gtfs as G, shapes as SH

TZ = G.TZ
OFF = 40          # m from the shape
MAX_GAP = 180     # s between chained fixes
VMAX = 25         # m/s
MARGIN = 8        # m/s over the faster reported speed of two fixes that the truth allows between them (reach)
HEADING = 45      # degrees between the heading of a moving bus and the shape where it is
JOIN_GAP = 600    # s without a usable position after which two pieces are not joined into one run
BACK = 300        # m a run may seem to go back where two pieces join
EDGE = 60         # m: chain ends this close to a stop count as passing it
DEP = 40          # m past the first stop: the bus has left
LEFT = 150        # m past the first stop: a bus that stands up to here is still waiting to leave

def ts(s):
    d = datetime.fromisoformat(s)
    return (d if d.tzinfo else d.replace(tzinfo=TZ)).timestamp()

def route_stops():
    """{(line, trayecto): [(stop_id, m along the shape)]} of the feed, in order."""
    stops = collections.defaultdict(set)
    for tid, seq in G.ST.items(): stops[(G.TRIPS[tid]['route_id'], G.TRIPS[tid]['shape_id'])].update(zip((s for s, _ in seq), G.trip_prog(tid)[0]))
    return {k: sorted(v, key=lambda s: s[1]) for k, v in stops.items()}

def reach(v0, v1, dt):
    """m a bus can have gone in dt s between two fixes that report v0 and v1 m/s. VMAX, or more where a fix says the bus is fast:
    on the motorway buses of lines 2 and 6 cover over 1,590 m in 60 s, and VMAX cut their runs (2026-12-22 to -26, the mean speed
    between two fixes is over the faster reported one by 8.4 m/s in 1 of 1,000 cases)."""
    return max(VMAX, max(v0, v1) + MARGIN) * dt

class Chain(list):
    last = None      # (stop index, time) of its latest pass, kept by predict.Model

class Chainer:
    """Chains fixes one at a time (in the order they arrive). Each chain is a list of (t, progress m, speed m/s, x, y)."""
    fast = False     # the truth allows more than VMAX where the reported speeds do (reach); predict.Model keeps VMAX
    def __init__(self):
        self.live = collections.defaultdict(list)
        self.recent = collections.defaultdict(collections.deque)     # line -> (t, x, y, speed) of the last MAX_GAP s

    def add(self, line, tray, t, lat, lon, spd_kmh, hdg=None):
        """Returns (chain, extended): the chain the fix went to, and whether it has an earlier fix. (None, False) if off the shape.
        With hdg, a moving bus is only where the shape runs the way it is heading (anywhere if it does so nowhere)."""
        if SH.shape(tray) is None: return None, False
        (x, y), spd = SH.xy(lat, lon), (spd_kmh or 0) / 3.6
        seen = self.recent[line]
        while seen and t - seen[0][0] > MAX_GAP: seen.popleft()
        stood = list(seen); seen.append((t, x, y, spd))
        vis = SH.visits(tray, x, y, OFF)
        if spd and hdg is not None: vis = [v for v in vis if along(tray, v[2], hdg)] or vis
        cand = [m for _, m, _ in vis]
        if not cand: return None, False
        live = self.live[(line, tray)] = [c for c in self.live[(line, tray)] if t - c[-1][0] <= MAX_GAP]
        best = None
        for c in live:
            t0, m0, v0 = c[-1][:3]
            dt = t - t0
            if dt <= 0: continue
            for m in cand:
                if -40 <= m - m0 <= (reach(v0, spd, dt) if self.fast else VMAX * dt) + 80:
                    cost = abs(m - m0 - (v0 + spd) / 2 * dt) / (50 + 3 * dt)
                    if best is None or cost < best[0]: best = (cost, c, max(m, m0))
        if best:
            best[1].append((t, best[2], spd, x, y)); return best[1], True
        live.append(Chain([(t, cand[0], spd, x, y)]))
        (x0, y0), m0 = SH.xys(tray)[0], 0.0
        if m0 + DEP < cand[0] <= m0 + 800:       # first seen just after leaving: find the fix where it stood at the start
            for t1, x1, y1, v1 in reversed(stood):
                if 0 < t - t1 and math.hypot(x1 - x0, y1 - y0) <= 80:
                    live[-1].insert(0, (t1, m0, v1, x1, y1)); return live[-1], True
        return live[-1], False

def along(tray, seg, hdg):
    """Does the shape run the way hdg at its segment seg?"""
    return abs((hdg - SH.bearing(tray, seg) + 180) % 360 - 180) <= HEADING

def fixes(rows):
    """Recorded fixes in the order of their time, each once."""
    seen = set()
    for r in sorted(rows, key=lambda r: r['pos_time']):
        k = (r['line'], r['tray'], r['pos_time'], r['lat'], r['lon'])
        if k not in seen: seen.add(k); yield r

def chained(rows):
    """{(line, tray): [chain, ...]} of fixes in order, before join()."""
    ch, out, known = Chainer(), collections.defaultdict(list), set()
    ch.fast = True
    for r in rows:
        c, _ = ch.add(r['line'], r['tray'], ts(r['pos_time']), r['lat'], r['lon'], r['spd'], r['hdg'])
        if c and id(c) not in known: known.add(id(c)); out[(r['line'], r['tray'])].append(c)
    return out

def chains(rows):
    """rows: recorded fixes. Returns {(line, tray): [chain, ...]}."""
    return {k: join(turns(v), SH.length(k[1])) for k, v in chained(fixes(rows)).items()}

def strays(rows):
    """{(line, tray): [chain, ...]} of moving buses on another trayecto of their line than the one they report: over OFF m from the
    reported one or heading against it, and on this one, heading along it. On 2026-12-25 a line 6 bus drove three trips that way."""
    lines = collections.defaultdict(list)
    for line, tray in G.INDEX: lines[line].append(tray)
    def fits(tray, r): return any(along(tray, v[2], r['hdg']) for v in SH.visits(tray, *SH.xy(r['lat'], r['lon']), OFF))
    return chained(dict(r, tray=tray) for r in fixes(rows) if r['spd'] and r['hdg'] is not None and SH.shape(r['tray']) and not fits(r['tray'], r)
                   for tray in lines[r['line']] if tray != r['tray'] and fits(tray, r))

def turns(cs):
    """When a fix is out of reach of its bus's chain (put on the wrong pass of a street used twice), it begins a second chain, and both
    then take the bus's fixes in turn. Two chains that overlap in time are one bus when every change from one to the other fits one
    bus: at most BACK m back, and no farther ahead than it can drive."""
    cs = sorted(cs, key=lambda c: c[0][0]); i = 0
    while i < len(cs):
        for j in range(i + 1, len(cs)):
            if cs[j][0][0] > cs[i][-1][0]: j = None; break
            both = sorted([(p, 0) for p in cs[i]] + [(p, 1) for p in cs[j]])
            if all(p[0] < q[0] and -BACK <= q[1] - p[1] <= reach(p[2], q[2], q[0] - p[0]) + 80 for (p, a), (q, b) in zip(both, both[1:]) if a != b): break
        else: j = None
        if j is None: i += 1; continue
        cs[i] = forward(Chain(p for p, _ in both)); del cs[j]
    return cs

def forward(run):
    """The run with progress that never decreases."""
    for x in range(1, len(run)):
        if run[x][1] < run[x - 1][1]: run[x] = (run[x][0], run[x - 1][1], *run[x][2:])
    return run

def join(cs, length):
    """Chaining live cuts a run in pieces when a position jumps back, leaves the shape, or is missing for a while. Looking back, the
    pieces of one bus are one run: each end is joined to the nearest start that a bus could have reached, closest in time first."""
    pairs = []
    for i, a in enumerate(cs):
        for j, b in enumerate(cs):
            dt, dm = b[0][0] - a[-1][0], b[0][1] - a[-1][1]
            if i != j and 0 < dt <= JOIN_GAP and -BACK <= dm <= reach(a[-1][2], b[0][2], dt) and a[-1][1] < length - BACK: pairs.append((dt + max(0, -dm), i, j))
    after, before = {}, {}
    for _, i, j in sorted(pairs):
        if i not in after and j not in before: after[i] = j; before[j] = i
    out = []
    for i in range(len(cs)):
        if i in before: continue
        run, k = Chain(cs[i]), i
        while k in after:
            k = after[k]; run += cs[k]
        out.append(forward(run))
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

def left(c, t, m0):
    """When the run c left its first stop (at m0), given the time t it was DEP m past it. That time, unless the bus then stood
    within LEFT m of the stop (speed 0, 60 s within 30 m): then the time it moved on. On lines 2, 8, 10 and 8A buses wait for
    their departure 45 to 120 m past the stop, 7% of all runs for over 2 min (2026-12-22 to -26), and leave that place by the
    timetable. Until 2026-12-27 those runs counted as gone when they got there, up to 30 min before."""
    k = None
    for j in range(bisect.bisect_left(c, (t,)), len(c) - 1):
        if c[j][1] >= m0 + LEFT: break
        if not c[j][2] and any(c[j][0] - q[0] >= 60 and c[j][1] - q[1] < 30 for q in c[max(0, j - 20):j]): k = j
    if k is None: return t
    return time_at(c[k], c[k + 1], min(c[k + 1][1], c[k][1] + DEP)) if c[k + 1][1] > c[k][1] else c[k + 1][0]

def run_passes(c, S):
    """[(stop index, time, seconds between the two fixes around it)] of a whole run, its first stop timed by left()."""
    return [(i, left(c, t, S[0][1]) if i == 0 else t, b[0] - a[0]) for a, b in zip(c, c[1:]) for i, t in passes(a, b, S)]

def arrivals(ch, stops):
    """{(stop_id, line): [(time, seconds between the two fixes around it, is a first-stop departure, is a last-stop arrival)]},
    sorted. Passes mid-route, departures at first stops."""
    raw = collections.defaultdict(list)
    for key, cs in ch.items():
        S = stops.get(key, [])
        for c in cs:
            for i, t, gap in run_passes(c, S): raw[(S[i][0], key[0])].append((t, gap, i == 0, i == len(S) - 1))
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

def unseen(ch, stops, strays={}):
    """{(stop_id, line): [(from, to)]}: times when a bus may have passed without being seen. It was between two positions far apart in
    time, or its run begins or ends mid-route (signal lost, or the driver set the next route early). Also when a bus of strays() passed,
    30 s to either side: whether it serves the stops is not known."""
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
    for key, cs in strays.items():
        S = stops.get(key, [])
        for c in cs:
            for a, b in zip(c, c[1:]):
                for i, t in passes(a, b, S): out[(S[i][0], key[0])].append((t - 30, t + 30))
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
