"""What the feed predicts at one moment, from what the tracker holds. The server publishes it and bench.py scores it, so both run the
same code.

- A trip with a bus: predict.py from the bus's position. Without a model the tracker's delay is repeated.
- A trip without a bus yet, leaving within HORIZON: it leaves on time plus the usual start delay, or about now when that has passed.
  GRACE s after the timetable it is given up, and apps show the timetable again.

Tried on 2026-12-21 and -22 without a measurable gain: bounding a departure by the arrival of the bus expected to make it."""
import collections
from datetime import datetime, timedelta
import rt_server as R, tracker as T

STALE = 180          # s without a new position: no longer a running bus
HORIZON = 3600       # s
GRACE = 600          # s: 90% of the departures seen left within 4 to 8 min (dep_check.py). Longer keeps saying "now" at first stops

Bus = collections.namedtuple('Bus', 'id line tray fix trip delay status prog')      # fix: (t, lat, lon, km/h); trip may be None
Forecast = collections.namedtuple('Forecast', 'bus nxt delays day')  # bus None: not running yet. delays: s, at stop nxt and each later
# one. day: POSIX time of the midnight that starts the trip's service day

def buses(tk, asg):
    """Every bus the tracker remembers, also those without a recent position."""
    out = []
    for tr in tk.tracks:
        a = asg.get(tr.id)
        h = tr.hyp.get(a[0]) if a else None
        # a trip still published after the tracker dropped its history keeps the bus's progress (a layover entry has none: 0)
        prog = h.prog if h else tr.lastprog.get(a[0].split('_')[1], 0.0) if a and a[4] != 'layover' else 0.0
        out.append(Bus(tr.id, tr.line, tr.tray, tr.last, a and a[0], a and a[1], a and a[4], prog))
    return out

def midnight(t): return datetime.fromtimestamp(t, R.TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

def running_delays(model, b, now):
    P, sched = T.trip_prog(b.trip)
    if model is None:
        nxt = next((i for i, m in enumerate(P) if m >= b.prog - 30), len(P) - 1)
        return nxt, [b.delay] * (len(P) - nxt)
    d0 = midnight(b.fix[0])
    nxt, times = model.times([s for s, _ in R.ST[b.trip]], P, sched, b.prog, b.fix[0], d0, b.delay, b.status == 'layover', now)
    return nxt, [t - d0 - sched[nxt + j] for j, t in enumerate(times)]

_days = {}
def departures(now):
    """[(departure, trip, midnight of its service day)] of the service days within reach: two around midnight."""
    out = []
    for day in sorted({datetime.fromtimestamp(t, R.TZ).date() for t in (now - GRACE, now + HORIZON)}):
        if day not in _days:
            for old in [k for k in _days if k < day - timedelta(days=1)]: del _days[old]
            d = datetime(day.year, day.month, day.day, tzinfo=R.TZ); d0 = d.timestamp()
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
        if tid in out or tid in left or not now - GRACE <= t <= now + HORIZON: continue
        P, sched = T.trip_prog(tid)
        _, times = model.times([s for s, _ in R.ST[tid]], P, sched, 0.0, now, d0, 0.0, True, now)
        out[tid] = Forecast(None, 0, [x - d0 - sched[i] for i, x in enumerate(times)], d0)
    return out
