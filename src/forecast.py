"""What the feed predicts at one moment, from what the tracker holds. The server publishes it and bench.py scores it, so both run the
same code.

- A trip with a bus: predict.py from the bus's position. Without a model the tracker's delay is repeated.
- A trip without a bus yet, leaving within HORIZON: it leaves on time plus the usual start delay, or about now when that has passed
  (in ABSENT s when no bus of the line is near the first stop).
  GRACE s after the timetable its first stop goes back to the timetable, and LINGER s after it the other stops do.

Tried on 2026-12-21 and -22 without a measurable gain: bounding a departure by the arrival of the bus expected to make it."""
import bisect, collections, math
from datetime import datetime, timedelta
import rt_server as R, shapes as SH, tracker as T

STALE = 180          # s without a new position: no longer a running bus
HORIZON = 3600       # s
GRACE = 600          # s: 90% of the departures seen left within 4 to 8 min (dep_check.py). Longer keeps saying "now" at first stops
ABSENT = 180         # s: with no bus of the line near its first stop, a trip leaves no sooner than this from now
NEAR = 150           # m
LINGER = 1200        # s: later stops keep an overdue trip until then (fixed 2026-12-22, judged on 2026-12-23)

Bus = collections.namedtuple('Bus', 'id line tray fix trip delay status prog hdg')      # fix: (t, lat, lon, km/h); trip may be None
Forecast = collections.namedtuple('Forecast', 'bus nxt delays day')  # bus None: not running yet. delays: s, at stop nxt and each later
# one. day: POSIX time of the midnight that starts the trip's service day

def buses(tk, asg):
    """Every bus the tracker remembers, also those without a recent position."""
    out = []
    for tr in tk.tracks:
        a = asg.get(tr.id)
        h = tr.hyp.get(a[0]) if a and a[4] != 'fallback' else None
        # a fallback trip, and one still published after the tracker dropped its history, take the bus's own progress (a layover: 0)
        prog = h.prog if h else tr.lastprog.get(a[0].split('_')[1], 0.0) if a and a[4] != 'layover' else 0.0
        out.append(Bus(tr.id, tr.line, tr.tray, tr.last, a and a[0], a and a[1], a and a[4], prog, tr.hdg))
    return out

def midnight(t):
    """POSIX time from which GTFS counts the times of the service day of t: 12 h before its noon. That is 00:00, except on the two
    days a year the clocks change (01:00 or 23:00 the evening before); from 00:00, every delay of those days would be an hour off."""
    return datetime.fromtimestamp(t, R.TZ).replace(hour=12, minute=0, second=0, microsecond=0).timestamp() - 43200

def running_delays(model, b, now):
    P, sched = T.trip_prog(b.trip)
    if model is None:
        nxt = next((i for i, m in enumerate(P) if m >= b.prog - 30), len(P) - 1)
        return nxt, [b.delay] * (len(P) - nxt)
    d0 = midnight(b.fix[0])
    nxt, times = model.times([s for s, _ in R.ST[b.trip]], P, sched, b.prog, b.fix[0], d0, b.delay, b.status == 'layover', now)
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

def forecast(model, bs, now, pretrip=True):
    """{trip: Forecast}"""
    out = {}
    for b in sorted(bs, key=lambda b: b.fix[0]):       # should two buses share a trip, the latest position wins
        if b.trip and now - b.fix[0] <= STALE:
            out[b.trip] = Forecast(b, *running_delays(model, b, now), midnight(b.fix[0]))
    if model is None or not pretrip: return out
    left = {b.trip for b in bs if b.trip and b.prog > T.START_M}       # also of buses that stopped reporting
    for t, tid, d0 in departures(now):
        if tid in out or tid in left or not now - LINGER <= t <= now + HORIZON: continue
        P, sched = T.trip_prog(tid)
        _, times = model.times([s for s, _ in R.ST[tid]], P, sched, 0.0, now, d0, 0.0, True, now,
                               ABSENT if t < now + ABSENT and not standing(bs, tid, now) else None)
        nxt = int(t < now - GRACE)       # long overdue: the first stop goes back to the timetable
        out[tid] = Forecast(None, nxt, [x - d0 - sched[i] for i, x in enumerate(times)][nxt:], d0)
    return out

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
    if b.prog < prg[0] + 40: return raw             # waiting to leave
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
