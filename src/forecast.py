"""What the feed predicts at one moment, from what the tracker holds. The server publishes it and bench.py scores it, so both run the
same code.

- A trip with a bus: predict.py from the bus's position. Without a model the tracker's delay is repeated. A bus standing ahead of
  its timetable waits for it (holding()).
- A trip without a bus yet, leaving within HORIZON: it leaves as late as the line's trips did today (usual_late()), or about now
  when that has passed (in ABSENT s when no bus of the line is near the first stop).
  GRACE s after the timetable its first stop goes back to the timetable. LINGER s after it only the stops whose timetable time
  is still ahead are predicted: without a prediction a reader shows that time there, too early for a bus that has not left yet.
  No stop of it is reached before a bus of the line can be there: see forecast() and previous().
- A trip without a bus on a line that has stopped running: canceled (Quiet), a Forecast without delays.

Worse than that (2026-12-27): moving the whole trip by the delay its bus is expected to arrive with (+2.1 to +2.9 s for riders on
2026-12-22). previous() names the bus that makes the trip in about half of the weekday turnarounds."""
import bisect, collections, math, statistics
from datetime import datetime, timedelta
import arrivals as A, gtfs as R, shapes as SH, tracker as T

STALE = 180          # s without a new position: no longer a running bus
HORIZON = 3600       # s
GRACE = 600          # s: 90% of the departures seen left within 4 to 8 min (dep_check.py). Longer keeps saying "now" at first stops
ABSENT = 180         # s: with no bus of the line near its first stop, a trip leaves no sooner than this from now
HOLD = 120           # s a bus stands ahead of its timetable before it is taken to wait for it (holding())
NEAR = 150           # m
LINGER = 1200        # s: later stops keep an overdue trip until then (fixed 2026-12-22, judged on 2026-12-23)
RAN = 180            # s a bus held a trip on the road: the trip has left, and is over once that bus is given something else
TURN = 60            # s from the end of a trip to the departure of the bus's next one
END = 300            # m from the end of a trip to the first stop of the next one
SLACK, WAIT = 180, 2400      # s: the timetable may have a bus leave before it arrives (line 1: by 2 min), or wait this long
EARLY_ON = 2000      # m into a trip: the delay of a bus first seen on it before this is how late it left
TODAY, FEW = 0.7, 4  # weight of the line's lateness today, and the trips today at which half of that weight counts
QUICK = 0.25         # the pace of a bus in a hurry: this quantile of each segment's times (predict.Model.soonest)

Bus = collections.namedtuple('Bus', 'id line tray fix trip delay status prog hdg still pace', defaults=(0.0, None))
# fix: (t, lat, lon, km/h); trip may be None; still: s the bus has stood within tracker.STILL m; pace: predict.Model.pace()
Forecast = collections.namedtuple('Forecast', 'bus nxt delays day')  # bus None: not running yet. delays: s, at stop nxt and each later
# one. day: POSIX time of the midnight that starts the trip's service day

def buses(tk, asg, model=None):
    """Every bus the tracker remembers, also those without a recent position."""
    out = []
    for tr in tk.tracks:
        a = asg.get(tr.id)
        h = tr.hyp.get(a[0]) if a and a[4] != 'fallback' else None
        # a fallback trip, and one still published after the tracker dropped its history, take the bus's own progress (a layover: 0)
        prog = h.prog if h else tr.lastprog.get(a[0].split('_')[1], 0.0) if a and a[4] != 'layover' else 0.0
        out.append(Bus(tr.id, tr.line, tr.tray, tr.last, a and a[0], a and a[1], a and a[4], prog, tr.hdg, tr.last[0] - tr.still[0] if tr.still else 0.0,
                       model.pace(tr.line, tr.tray, tr.last[0]) if model else None))
    return out

def midnight(t):
    """POSIX time from which GTFS counts the times of the service day of t: 12 h before its noon. That is 00:00, except on the two
    days a year the clocks change (01:00 or 23:00 the evening before); from 00:00, every delay of those days would be an hour off."""
    return datetime.fromtimestamp(t, R.TZ).replace(hour=12, minute=0, second=0, microsecond=0).timestamp() - 43200

def holding(model, b, P, d0):
    """s until a standing bus drives on, when it stands ahead of its timetable: it leaves when the timetable at its place is due.
    Line 10 (100001), three trayectos of line 8 and 8A pass their first stop and wait 40 to 150 m on (a median of 10 min on line 10,
    98% of its runs); loop lines wait at points on the way. Such a bus counts at once before its second stop, elsewhere after HOLD s.
    Until 2026-12-27 it was predicted as driving on now: 6 to 8% of the riders' error in 2.5% of the cases."""
    if b.fix[3] or b.status == 'layover' or b.prog < P[0] + 40 or not (b.still >= HOLD or len(P) > 1 and b.prog < P[1]): return 0.0
    return max(0.0, d0 + T.sched_at(b.trip, b.prog)[0] + model.p['late'] - b.fix[0])

def running_delays(model, b, now):
    P, sched = T.trip_prog(b.trip)
    if model is None:
        nxt = next((i for i, m in enumerate(P) if m >= b.prog - 30), len(P) - 1)
        return nxt, [b.delay] * (len(P) - nxt)
    d0 = midnight(b.fix[0]); wait = holding(model, b, P, d0)
    nxt, times = model.times([s for s, _ in R.ST[b.trip]], P, sched, b.prog, b.fix[0], d0, b.delay, b.status == 'layover', now, pace=None if wait else b.pace)
    times = [t + wait for t in times]
    if nxt == 1 and not b.fix[3] and b.prog < P[0] + A.LEFT:       # it stands just past its first stop: it has not left (arrivals.left)
        nxt, times = 0, [min(times[0], max(d0 + sched[0] + model.p['late'], now + model.p['ready'])), *times]
    return nxt, [t - d0 - sched[nxt + j] for j, t in enumerate(times)]

def standing(bs, tid, now):
    """Is a bus of the line near the trip's first stop? Positions up to LINGER s old count: a parked bus reports less often."""
    line, tray = tid.split('_')[:2]; x, y = T.xy(*SH.shape(tray)[0][0])
    return any(b.line == line and now - b.fix[0] < LINGER and math.dist(T.xy(b.fix[1], b.fix[2]), (x, y)) < NEAR for b in bs)

_days = {}
def departures(now):
    """[(departure, trip, midnight of its service day)] of the service days within reach: two around midnight."""
    out = []
    for day in sorted({datetime.fromtimestamp(t, R.TZ).date() for t in (now - LINGER, now + HORIZON)}):
        if day not in _days:
            for old in [k for k in _days if k < day - timedelta(days=1)]: del _days[old]
            d = datetime(day.year, day.month, day.day, 12, tzinfo=R.TZ); d0 = midnight(d.timestamp())
            _days[day] = [(d0 + seq[0][1], tid, d0) for tid, seq in R.ST.items() if R.active(R.TRIPS[tid]['service_id'], d)]
        out += _days[day]
    return out

def finished(model, bs, out, now):
    """{trip: Forecast} of the trips that are over: a bus ran the trip for RAN s or more (past its start, not as a fallback) and now
    holds another trip or none. Every stop of such a trip is passed, and the trip update says so for the stops whose timetable
    time is not over (as passed() does). Without it the trip has no update: a reader shows its timetable again where that is still
    ahead (the bus arrived early), and the feed announced it once more as a trip without a bus when its departure was under
    LINGER s ago. A bus that stops reporting keeps its trip: nothing is known then. A bus that takes the trip later has it again."""
    done = model.__dict__.setdefault('ran', {})        # trip: [first, last position time of the bus on it, day, delay, bus id, over]
    for tid, f in out.items():
        b = f.bus
        if b.prog > T.START_M and b.status != 'fallback':
            r = done.get(tid)
            if r is None or r[2] != f.day or r[4] != b.id: r = done[tid] = [b.fix[0], b.fix[0], f.day, 0.0, b.id, False]
            r[1], r[3], r[5] = b.fix[0], f.delays[0], False
    fresh = {b.id: b.trip for b in bs if now - b.fix[0] <= STALE}
    res = {}
    for tid, r in list(done.items()):
        sched = T.trip_prog(tid)[1]
        if now > r[2] + sched[-1] + LINGER: del done[tid]; continue        # the timetable of its last stop is long over
        if tid in out or r[1] - r[0] < RAN: continue
        if fresh.get(r[4], tid) != tid: r[5] = True
        if not r[5]: continue
        t = r[1] - r[2]; late = min(0.0, r[3]); j = next((i for i, s in enumerate(sched) if s > t - PAST), len(sched) - 1)
        res[tid] = Forecast(None, j, [math.floor(min(s + late, t - 1) - s) for s in sched[j:]], r[2])
    return res

def began(model, out, now):
    """Remembers in the model how late the trips of the day left: {trip: [day, bus id, first and last position time of the bus on it,
    delay when first seen on the road]}, for buses first seen in its first EARLY_ON m. As in finished(), RAN s on it make it a run."""
    v = model.__dict__.setdefault('began', {})
    for tid in [t for t, r in v.items() if r[0] < midnight(now)]: del v[tid]
    for tid, f in out.items():
        b = f.bus; r = v.get(tid)
        if r and r[:2] == [f.day, b.id]: r[3] = b.fix[0]
        elif T.START_M < b.prog < EARLY_ON and b.status != 'fallback': v[tid] = [f.day, b.id, b.fix[0], b.fix[0], b.delay]

def usual_late(model, line, day):
    """s after the timetable that a trip of the line leaves: the median of its trips today, drawn to P['late'], and never less than that.
    A line that runs late does so for hours. Another line's lateness, all lines' together, or a larger constant did not help riders on every
    day of 2026-12-22 to -26."""
    x = [r[4] for tid, r in model.began.items() if tid.split('_')[0] == line and r[0] == day and r[3] - r[2] >= RAN]; late = model.p['late']
    return max(late, late + TODAY * len(x) / (len(x) + FEW) * (statistics.median(x) - late)) if x else late

def forecast(model, bs, now, pretrip=True, turn=True, ran=True, quiet=True):
    """{trip: Forecast}. A canceled trip has no delays."""
    out = {}
    for b in sorted(bs, key=lambda b: b.fix[0]):       # should two buses share a trip, the latest position wins
        if b.trip and now - b.fix[0] <= STALE:
            out[b.trip] = Forecast(b, *running_delays(model, b, now), midnight(b.fix[0]))
    if model is None or not pretrip: return out
    over = finished(model, bs, out, now) if ran else {}
    began(model, out, now); lates = {}
    left = {b.trip for b in bs if b.trip and b.prog > T.START_M}       # also of buses that stopped reporting
    deps = sorted(departures(now)); before = previous(deps) if turn else {}
    # Each line's buses, with where and when each can start another trip at the earliest: TURN s after the end of its trip at the
    # pace of a bus in a hurry; a bus without a trip, where it stands, now.
    pool = collections.defaultdict(list)
    if turn:
        for tid, f in out.items():
            P, sched = T.trip_prog(tid); b = f.bus
            t0, m = (max(f.day + sched[0], now), 0.0) if b.status == 'layover' or b.prog < P[0] + 40 else (b.fix[0] + holding(model, b, P, f.day), b.prog)
            pool[b.line].append([model.soonest([s for s, _ in R.ST[tid]], P, sched, m, t0, now, QUICK)[-1] + TURN, T.xy(*R.STOPS[R.ST[tid][-1][0]])])
        for b in bs:
            if not b.trip and now - b.fix[0] < LINGER: pool[b.line].append([now, T.xy(b.fix[1], b.fix[2])])
    held = set(out)        # trips with a bus, and below those that were given one
    for t, tid, d0 in deps:
        if tid in out or tid in left or tid in over or t > now + HORIZON or d0 + R.ST[tid][-1][1] <= now - PAST and t < now - LINGER: continue
        P, sched = T.trip_prog(tid); ids = [s for s, _ in R.ST[tid]]; k = (tid.split('_')[0], d0)
        if k not in lates: lates[k] = usual_late(model, *k)
        _, times = model.times(ids, P, sched, 0.0, now, d0, 0.0, True, now, ABSENT if t < now + ABSENT and not standing(bs, tid, now) else None, lates[k])
        # No stop is reached before a bus can be there. The departures of a line are served in order by its buses on their way to
        # the terminal: a trip that follows another one in the timetable (previous(); the others start with a bus from the depot)
        # takes the bus that can be at its first stop soonest, which is then busy until the trip ends. Its times move only when
        # the trip before it has a bus, and only up to the earliest possible ones (Model.soonest).
        # On 2026-12-26 line 1's 19:00 from Hospital Clínico left at 19:13, when its bus arrived; the feed had said "in 6 min"
        # at the next stop for 14 min.
        c = min((c for c in pool[tid.split('_')[0]] if math.dist(c[1], T.xy(*R.STOPS[ids[0]])) <= END), default=None) if tid in before and t >= now - LINGER else None
        if c:
            soon = model.soonest(ids, P, sched, 0.0, max(d0 + sched[0], now, c[0]), now, QUICK)
            if before[tid] in held: times = [max(x, y) for x, y in zip(times, soon)]; held.add(tid)
            c[0], c[1] = soon[-1] + TURN, T.xy(*R.STOPS[ids[-1]])
        nxt = int(t < now - GRACE)       # long overdue: the first stop goes back to the timetable
        if t < now - LINGER: nxt = next(i for i, x in enumerate(sched) if d0 + x > now - PAST)      # and here only the stops still ahead in it
        out[tid] = Forecast(None, nxt, [x - d0 - sched[i] for i, x in enumerate(times)][nxt:], d0)
    out.update(over)
    if quiet:
        if not getattr(model, 'quiet', None): model.quiet = Quiet()       # also after restoring a state saved before 2026-12-28
        stopped = model.quiet.trips(bs, deps, now)
        for t, tid, d0 in deps:
            if tid in stopped and t <= now + HORIZON and d0 + R.ST[tid][-1][1] > now - 30 and tid not in over and not (tid in out and out[tid].bus):
                out[tid] = Forecast(None, len(R.ST[tid]), [], d0)
    return out

SILENT = 900         # s without a position of the line
MISSED = 2           # departures without a bus in that time
BREAK = 3600         # s without a departure of the line: what comes after is another service (night buses, the next morning)

class Quiet:
    """Which lines have stopped running: a day that ends early without a notice (2026-12-24: the timetable ran to 23:00, the buses to
    21:00). A line is quiet when no bus of it reported for SILENT s, its service began that long ago or more, and MISSED or more of its
    departures came due in that time without a bus. A position of the line ends it. The silence counts only while buses of other lines
    report: when the source fails every line is silent, and nothing is known. Departures on the two sides of a BREAK in the line's
    timetable are apart: the night buses that did not run say nothing about the first bus of the morning."""
    def __init__(self): self.clock, self.t, self.heard, self.served = 0.0, None, {}, {}
    # clock: s with positions coming in; heard: {line: (clock, time) of its last position}; served: {trip a bus had: when}
    def trips(self, bs, deps, now):
        """The trips of the quiet lines, up to the next BREAK. deps: departures(), sorted."""
        last = {}
        for b in bs:
            last[b.line] = max(last.get(b.line, 0), b.fix[0])
            if b.trip and now - b.fix[0] <= STALE: self.served[b.trip] = now
        self.served = {k: t for k, t in self.served.items() if now - t < 43200}
        if self.t and any(now - t < STALE for t in last.values()): self.clock += now - self.t
        self.t = now
        service = collections.defaultdict(list)       # line: its departures of the service under way, or of the next one before the first
        for t, tid, _ in deps:
            v = service[tid.split('_')[0]]
            if v and t - v[-1][0] > BREAK:
                if t > now: v.append((math.inf, None))
                else: v.clear()
            if not v or v[-1][1]: v.append((t, tid))
        out = set()
        for l, v in service.items():
            if l not in self.heard or last.get(l, 0) > self.heard[l][1]:
                t = last.get(l, now); self.heard[l] = (self.clock - max(0.0, now - t), t)
            c, t0 = self.heard[l]
            if min(self.clock - c, now - v[0][0]) >= SILENT and sum(t0 - 60 < t <= now and tid not in self.served for t, tid in v) >= MISSED:
                out |= {tid for _, tid in v}
        return out

_before = {}
def previous(deps):
    """{trip: the trip its bus runs before it}, read from the timetable: a trip of the line that ends within END m of where this one
    starts, from SLACK s after its departure to WAIT s before it. Each trip is followed by one trip: the pairs with the shortest
    wait first. A trip left without a pair starts with a bus from the depot. deps: departures(), sorted."""
    key = tuple(sorted({d0 for _, _, d0 in deps}))
    if key not in _before:
        _before.clear(); by = collections.defaultdict(list)
        for t, tid, d0 in deps:
            seq = R.ST[tid]; by[tid.split('_')[0]].append((d0 + seq[-1][1], t, tid, T.xy(*R.STOPS[seq[0][0]]), T.xy(*R.STOPS[seq[-1][0]])))
        pairs = []
        for v in by.values():
            v.sort(); ends = [a[0] for a in v]
            for _, t, tid, x0, _ in v:
                for a in v[bisect.bisect_left(ends, t - WAIT):bisect.bisect_right(ends, t + SLACK)]:
                    if a[2] != tid and math.dist(a[4], x0) <= END: pairs.append((t - a[0], a[0], a[2], tid))
        nxt, prv = {}, {}
        for _, _, a, d in sorted(pairs):
            if a not in nxt and d not in prv: nxt[a] = d; prv[d] = a
        _before[key] = prv
    return _before[key]

PAST = 60            # s

def passed(tid, f):
    """[(stop index, delay)]: the stops the bus is past whose timetable time is not over (PAST s of margin). They stay in the trip
    update, as the GTFS Realtime best practices ask. A reader that gets no time for a stop keeps the timetable's there, and MOTIS
    lets no later stop come before it: on 2026-12-27 at 14:10 a bus 17 min early was listed at 14:26 at the stop it had passed
    and at the next 13, where the feed said 14:10 to 14:26. Their time: the timetable's with the delay at the next stop, before
    the bus's last position."""
    if not f.bus or not f.nxt: return []
    sched = T.trip_prog(tid)[1]; t = f.bus.fix[0] - f.day; late = min(0.0, f.delays[0])
    return [(i, math.floor(min(sched[i] + late, t - 1) - sched[i])) for i in range(f.nxt) if sched[i] > t - PAST]

# Missing a bus is worse than waiting a minute for it, and a close bus can suddenly be quick. So the trip updates say up to a minute less
# for buses 2 to 5 min away. Never under 2 min because of this: Transitous reads us 40 to 100 s late and drops a trip whose minute is over.
EARLY = ((120, 120), (180, 120), (240, 180), (300, 300))       # (s to the predicted pass, s to the published one), linear in between

def early(w):
    for (a, x), (b, y) in zip(EARLY, EARLY[1:]):
        if a < w <= b: return x + (y - x) * (w - a) / (b - a)
    return w

def published(fc, now):
    """The forecasts as the trip updates give them. Positions (place) and the choice of settings (bench.py) use the forecasts themselves."""
    out = {}
    for tid, f in fc.items():
        delays, last = [], -math.inf
        for i, late in enumerate(f.delays, f.nxt):
            s = f.day + R.ST[tid][i][1]; t = s + late
            last = max(now + early(t - now), min(t, last + 1))         # each stop after the one before
            delays.append(last - s)
        out[tid] = f._replace(delays=delays)
    return out

# Where a bus is now. A moving bus reports every 24 s (median) and at least once a minute, so its last position is 25 s old on average
# and it stands still in a viewer in between. The shown position moves on along the route so as to pass each stop when the trip update
# says. On 2026-12-21 and -22 it was 50 m from the real one on average, the last reported one 90 to 100 m.
AHEAD = 60           # s: a bus silent for longer is not moved on
ON_ROUTE = 50        # m from the route: farther away, the reported position is shown
HOLD = 150           # m: a bus shown too far ahead waits there for the next positions instead of moving back

Place = collections.namedtuple('Place', 'lat lon bearing t m')       # t: the time it is for; m: progress on the trip, None as reported

def point(tray, m):
    """(lat, lon, bearing) at a progress of the route."""
    pts, cum = SH.shape(tray)
    i = min(max(bisect.bisect_right(cum, m) - 1, 0), len(pts) - 2)
    (la, lo), (lb, lp) = pts[i], pts[i + 1]
    u = max(0.0, min(1.0, (m - cum[i]) / (cum[i + 1] - cum[i])))
    (ax, ay), (bx, by) = T.xy(la, lo), T.xy(lb, lp)
    return la + u * (lb - la), lo + u * (lp - lo), math.degrees(math.atan2(bx - ax, by - ay)) % 360

def place(b, f, now, shown):
    """The bus's Place now. f: its Forecast or None; shown: {bus id: (trip, progress)} of the last call, updated here."""
    t, lat, lon, spd = b.fix
    raw = Place(lat, lon, b.hdg if spd else None, t, None)
    before = shown.pop(b.id, None)
    if not f or b.status == 'layover': return raw
    prg, sched = T.trip_prog(b.trip); tray = b.trip.split('_')[1]
    if b.prog < prg[0] + 40 or f.nxt == 0: return raw             # waiting to leave
    la, lo, _ = point(tray, b.prog)
    (ax, ay), (bx, by) = T.xy(lat, lon), T.xy(la, lo)
    if math.hypot(ax - bx, ay - by) > ON_ROUTE: return raw
    until = max(t, min(now, t + AHEAD)); m, at = b.prog, t
    for i, late in enumerate(f.delays, f.nxt):
        t1, m1 = f.day + sched[i] + late, max(m, prg[i])
        if until < t1: m += (m1 - m) * (until - at) / (t1 - at); break
        m, at = m1, max(at, t1)
    if before and before[0] == b.trip and 0 < before[1] - m <= HOLD: m = before[1]
    shown[b.id] = (b.trip, m)
    return Place(*point(tray, m), until, m)
