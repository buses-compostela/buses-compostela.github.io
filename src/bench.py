#!/usr/bin/env python3
"""Benchmark of what riders are shown, on recorded days, without seeing the future. Inputs: rec/vehicles-<date>.jsonl and
rec/eta-<date>.jsonl under STELA_HOME, and out/gtfs.zip.

prepare() replays a day once through the live tracker and writes down, in time order, every segment time the model would learn, every
bus the tracker holds at the moment of each recorded app query, and sample positions. run() scores forecast.py (the code the server
runs) on that stream in seconds.

The truth never uses the tracker or the predictions: it comes from the recorded positions, the route shapes and the timetable.
1. Riders (the score to improve): the next bus of a line at a stop, for every case with a known answer. Apps read trip updates only,
   so "new_feed" is what they show: our predictions, and the timetable for trips we say nothing about. A source without an answer
   gets an error over 10 minutes, so skipping hard cases does not help.
   "published_feed" has the same predictions as the trip updates give them, early on purpose when the bus is close (forecast.published).
   Settings are chosen on new_feed: a deliberate shift must not reward predictions that are late.
2. Rides: from a bus's position, when it reaches the stops ahead. Travel times alone, no trips involved.
3. Trips: for buses seen leaving a first stop when only one scheduled departure fits, is that the trip the tracker says?
4. Causes: which errors come from the travel time of the right bus, and which from another bus.
Usage: bench.py prepare DAY [--history DAY ...] | tune DAY FROM_HOUR | run DAY [DAY ...] [--since HOUR] [--save FILE]
       bench.py compare FILE_BEFORE FILE_AFTER      (paired, the same cases, with a confidence interval)
       bench.py cv DAY:FROM-TO [DAY:FROM-TO ...]    (settings chosen without the block or day they are scored on)"""
import bisect, collections, concurrent.futures, gzip, json, math, os, pickle, random, sys
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
from arrivals import ts, route_stops, chains, strays, arrivals, passes, run_passes, unseen, next_pass
import forecast as F, predict as P, gtfs as R, shapes as SH, tracker as T
from forecast import midnight

# Days looked at while choosing settings or designing the method. Scores on them are not evidence: judge on later days.
SEEN_DAYS = {'2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24', '2026-12-25', '2026-12-26', '2026-12-27', '2026-12-28'}     # Dec 25 and 26: tracker.parked; Dec 27: the changes of 2026-12-28

STOPS = route_stops()

def rows(name, day):
    p = f'{HOME}/rec/{name}-{day}.jsonl'
    with (open(p) if os.path.exists(p) else gzip.open(p + '.gz', 'rt')) as fh: return [json.loads(l) for l in fh]

class Recorder(P.Model):
    """A model that writes its observations to a stream."""
    def __init__(self, out): super().__init__(STOPS); self.out, self.now = out, 0
    def observe(self, seg, t, dur, length):
        self.out.append(('obs', self.now, seg, t, dur, length)); super().observe(seg, t, dur, length)

def schedule_near(line, tray, prog, t):
    """(trip, scheduled time at prog) of the trip of this route that the timetable puts closest to prog at time t."""
    d = datetime.fromtimestamp(t, R.TZ); best = None
    for tid in R.INDEX.get((line, tray), []):
        if not R.active(R.TRIPS[tid]['service_id'], d): continue
        s = midnight(t) + T.sched_at(tid, prog)[0]
        if best is None or abs(s - t) < abs(best[1] - t): best = (tid, s)
    return best

def prepare(day, history):
    stream = []
    rec = Recorder(stream)
    for h in history:
        for r in sorted(rows('vehicles', h), key=lambda r: r['poll']):
            rec.now = 0
            rec.fix(r['line'], r['tray'], ts(r['pos_time']), r['lat'], r['lon'], r['spd'])
    rec.recent.clear()
    polls = collections.defaultdict(list)
    for r in rows('vehicles', day): polls[r['poll']].append(r)
    app = collections.defaultdict(dict)
    for p in rows('eta', day): app[p['t']][(p['stop'], p['line'])] = p
    at = {k[0] for v in app.values() for k in v}
    asked = sorted({(s, line) for (line, _), S in STOPS.items() for s, _ in S if s in at})
    events = sorted([(ts(k), 0, k) for k in polls] + [(ts(k), 1, k) for k in app])
    tk, asg = T.Tracker(), {}
    seen, n = set(), 0
    for now, kind, key in events:
        if kind == 0:
            obs = []
            for r in polls[key]:
                k = (r['line'], r['pos_time'], r['lat'], r['lon'])
                if k in seen: continue
                seen.add(k)
                obs.append(dict(line=r['line'], tray=r['tray'], lat=r['lat'], lon=r['lon'], spd=r['spd'] or 0, hdg=r['hdg'] or 0, t=ts(r['pos_time'])))
            tk.associate(obs, now); asg = tk.assignment()
            rec.now = now
            for o in obs:
                rec.fix(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd'])
                n += 1
                if n % 3: continue
                for ch in rec.chainer.live.get((o['line'], o['tray']), []):
                    if ch[-1][0] == o['t'] and len(ch) > 1: stream.append(('ride', now, (o['line'], o['tray']), id(ch), ch[-1][1], o['t']))
        else:
            # Every line at every stop asked about that day. The log has only the ones somebody had an answer for.
            q = [app[key].get(k) or dict(stop=k[0], line=k[1], op_min=None, op_time=None, ours_s=None) for k in asked]
            stream.append(('query', now, F.buses(tk, asg, rec), q))
    with open(f'{HOME}/bench-{day}.pkl', 'wb') as fh: pickle.dump(stream, fh)
    print(day, {k: sum(e[0] == k for e in stream) for k in ('obs', 'query', 'ride')})

class Truth:
    """What the buses of a day did, from all its fixes (only used for scoring)."""
    def __init__(self, day):
        fixes = rows('vehicles', day)
        self.runs = [(key, c) for key, cs in chains(fixes).items() for c in cs]
        by_key = collections.defaultdict(list)
        for key, c in self.runs: by_key[key].append(c)
        self.first = {(S[0][0], k[0]) for k, S in STOPS.items()}
        # where routes start, riders wait for departures: arrivals of buses ending there do not count
        self.times = {k: [t for t, _, dep, last in v if not (k in self.first and last)] for k, v in arrivals(by_key, STOPS).items()}
        self.unseen = unseen(by_key, STOPS, strays(fixes))
        self.end = max(c[-1][0] for _, c in self.runs)
        self.at, self.passes, self.trip = {}, collections.defaultdict(list), {}
        for n, (key, c) in enumerate(self.runs):
            S = STOPS.get(key, []); left = None
            for p in c: self.at[(key[0], p[0], round(p[3]), round(p[4]))] = (n, p[1])
            for i, t, _ in run_passes(c, S):
                self.passes[(S[i][0], key[0])].append((t, n))
                if i == 0: left = t
            if left is None: continue
            d = datetime.fromtimestamp(left, R.TZ)
            fit = [(left - midnight(left) - R.ST[tid][0][1], tid) for tid in R.INDEX.get(key, []) if R.active(R.TRIPS[tid]['service_id'], d)]
            fit = [x for x in fit if -300 <= x[0] <= 1200]
            if len(fit) == 1: self.trip[n] = (fit[0][1], fit[0][0])      # (trip, s late at departure)
        claims = collections.Counter(t for t, _ in self.trip.values())
        self.trip = {n: v for n, v in self.trip.items() if claims[v[0]] == 1}       # two buses, one departure: unknown

    def next(self, k, t):
        return next_pass(self.times.get(k, []), self.unseen.get(k, []), t, self.end)

    def run_of(self, line, fix):
        """(run, progress) of a tracker's bus, by its last fix."""
        return self.at.get((line, fix[0], *map(round, SH.xy(fix[1], fix[2]))), (None, None))

    def run_passing(self, k, t): return next((n for x, n in self.passes[k] if abs(x - t) < 1), None)

def rides_truth(stream, day):
    """Replays the chainer of prepare() to give each sampled position the later passes of the same chain."""
    rec = P.Model(STOPS)
    polls = collections.defaultdict(list)
    for r in rows('vehicles', day): polls[r['poll']].append(r)
    seen, n, out, later = set(), 0, [], collections.defaultdict(list)
    for poll in sorted(polls):
        for r in polls[poll]:
            k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in seen: continue
            seen.add(k)
            key = (r['line'], r['tray']); t = ts(r['pos_time'])
            c, extended = rec.chainer.add(r['line'], r['tray'], t, r['lat'], r['lon'], r['spd'])
            if extended:
                for i, tp in passes(c[-2], c[-1], STOPS.get(key, [])): later[id(c)].append((i, tp))
            n += 1
            if n % 3 == 0 and extended: out.append((key, id(c), c, c[-1][1], t))
    # ids may repeat once a chain is dropped, so match each sample to the passes of its own chain after its time
    return [(key, prog, t, [(i, tp) for i, tp in later[cid] if tp > t and STOPS[key][i][1] > prog + 30]) for key, cid, c, prog, t in out]

class Day:
    def __init__(self, day):
        with open(f'{HOME}/bench-{day}.pkl', 'rb') as fh: self.stream = pickle.load(fh)
        self.day, self.truth = day, Truth(day)
        self.rides = {(key, round(prog, 1), t): later for key, prog, t, later in rides_truth(self.stream, day)}

def next_buses(fc, want, now, first):
    """{(stop, line): (s to the next bus, forecast, is its first stop)} for the wanted stops."""
    out = {}
    for tid, f in fc.items():
        seq, line = R.ST[tid], R.TRIPS[tid]['route_id']; d0 = f.day
        for i, late in enumerate(f.delays, f.nxt):
            k = (seq[i][0], line)
            if k not in want or i == len(seq) - 1 and k in first: continue        # an arrival where routes start: no departure
            eta = d0 + seq[i][1] + int(late) - now
            if eta >= -30 and (k not in out or eta < out[k][0]): out[k] = (eta, tid, f)
    return out

def run(day, params=None, since=0, rides=True, until=24, starts=False, **options):
    """Predictions of one day with the given model parameters. Returns (stop rows, ride rows). starts: also ask about every first stop of
    a route (rows with extra=True, no app); the app was asked about 50 stops, of which few are first stops."""
    model = P.Model(STOPS, params)
    t0 = midnight(next(e[1] for e in day.stream if e[0] == 'query')) + since * 3600
    t1 = t0 + (until - since) * 3600
    live_started = False
    S, X = [], []
    for e in day.stream:
        if e[0] == 'obs':
            if e[1] and not live_started: live_started = True; model.recent.clear()
            model.observe(*e[2:])
        elif e[0] == 'ride':
            _, now, key, _, prog, t = e
            later = day.rides.get((key, round(prog, 1), t))
            if not rides or not later or not t0 <= now < t1: continue
            best = schedule_near(key[0], key[1], prog, t)
            if not best: continue
            tid, sched_now = best
            prg, sched = T.trip_prog(tid)
            if prog < prg[0] + 40: continue
            ids = [s for s, _ in R.ST[tid]]
            if len(ids) != len(STOPS[key]): continue
            nxt, times = model.times(ids, prg, sched, prog, t, midnight(t), t - sched_now, False, now)
            for i, tp in later:
                if i >= nxt:
                    X.append(dict(now=now, ahead=i - nxt + 1, actual=tp - now, new=times[i - nxt] - now,
                                  current=midnight(t) + sched[i] + (t - sched_now) - now))
        else:
            _, now, buses, queries = e
            if not t0 <= now < t1: continue
            want = {(q['stop'], q['line']) for q in queries}
            if starts:
                more = sorted(day.truth.first - want); want |= set(more)
                queries = queries + [dict(stop=a, line=b, op_min=None, op_time=None, ours_s=None, extra=True) for a, b in more]
            fcs = {'current': F.forecast(None, buses, now), 'new': F.forecast(model, buses, now, **options)}
            fcs['published'] = F.published(fcs['new'], now)
            pred = {s: next_buses(fc, want, now, day.truth.first) for s, fc in fcs.items()}
            for q in queries:
                k = (q['stop'], q['line'])
                a = day.truth.next(k, now)
                if a is None: continue
                r = dict(now=now, stop=k[0], line=k[1], actual=a - now, first=k in day.truth.first, extra='extra' in q, timetable=timetable(k, now), logged=q['ours_s'],
                         app=None if q['op_min'] is None else 60 * q['op_min'])      # as read when asked; op_time is older (22 s, median)
                for s, fc in fcs.items():
                    r[s] = pred[s][k][0] if k in pred[s] else None
                    both = [x for x in (r[s], timetable(k, now, fc)) if x is not None]
                    r[s + '_feed'] = min(both) if both else None
                f = pred['new'][k][2] if k in pred['new'] else None
                r['waiting'] = bool(f and f.bus and f.bus.prog < T.trip_prog(f.bus.trip)[0][0] + 40)
                r['cause'] = cause(day.truth, k, a, now, r, f, buses)
                S.append(r)
    return S, X

def cause(truth, k, actual, now, r, f, buses):
    """Which bus the shown time belongs to, against the one that came."""
    n = truth.run_passing(k, actual)
    if r['new_feed'] is not None and r['new_feed'] != r['new']: shown = None; what = 'timetable of a trip without prediction'
    elif f is None: return 'nothing shown'
    else: shown = truth.run_of(k[1], f.bus.fix)[0] if f.bus else None; what = 'a bus on the road' if f.bus else 'a trip without a bus'
    if n is not None and shown == n: return 'right bus, travel time'
    if n is None: return 'the bus that came is unclear'
    c = truth.runs[n][1]
    b = next((b for b in buses if now - b.fix[0] <= F.STALE and truth.run_of(b.line, b.fix)[0] == n), None)
    came = ('not on its route yet' if c[0][1] < 300 else 'that appeared mid-route') if c[0][0] > now else 'without recent position' if not b else 'without a trip' if not b.trip else 'on another trayecto' if b.trip.split('_')[1] != truth.runs[n][0][1] else 'on the road'
    return f'came: a bus {came}; shown: {what}'

_tt = {}
def timetable(k, now, skip=()):
    """Seconds to the next scheduled pass of the line at the stop."""
    d = datetime.fromtimestamp(now, R.TZ); key = (k, d.date())
    first = k in {(S[0][0], r[0]) for r, S in STOPS.items()}     # where routes start, a trip's last stop is not a departure
    v = _tt.get(key)
    if v is None:
        v = _tt[key] = []
        for day in (d, d + timedelta(days=1)):       # after the last bus, the next one is tomorrow's first
            d0 = midnight(day.replace(hour=12).timestamp())
            v += [(d0 + s, tid) for tid, seq in R.ST.items() if R.TRIPS[tid]['route_id'] == k[1] and R.active(R.TRIPS[tid]['service_id'], day)
                  for i, (st, s) in enumerate(seq) if st == k[0] and not (first and i == len(seq) - 1)]
        v.sort()
    i = bisect.bisect_left(v, (now - 30,))
    while i < len(v) and v[i][1] in skip: i += 1
    return v[i][0] - now if i < len(v) else None

def stats(rows, src):
    """Error is predicted minus actual, over every row: without a prediction it is infinite. bias: over the predicted ones. capped:
    mean with errors over 600 s counted as 600. reliable: Caltrans window, in minutes to the predicted arrival."""
    if not rows: return None
    e = sorted(r[src] - r['actual'] for r in rows if r.get(src) is not None); n = len(rows)
    if not e: return None
    a = sorted(map(abs, e)) + [math.inf] * (n - len(e))
    ok = 0
    for r in rows:
        if r.get(src) is None: continue
        ttp = max(0.0, r[src] / 60); err = (r['actual'] - r[src]) / 60      # actual minus predicted
        ok += -60 * math.log(ttp + 1.3) <= err * 60 <= 60 * math.log(ttp + 1.5)
    q = lambda i: a[i] if a[i] < math.inf else None
    return dict(n=n, answered=100 * len(e) / n, bias=e[len(e) // 2], median=q(n // 2), p90=q(int(.9 * n)), capped=sum(min(x, 600) for x in a) / n,
                within60=100 * sum(x <= 60 for x in a) / n, over300=100 * sum(x > 300 for x in a) / n, reliable=100 * ok / n)

SCORED = ['app', 'timetable', 'current_feed', 'new_feed', 'published_feed', 'new']

def show(title, rows, srcs):
    print(f'{title} ({len(rows)})')
    s1 = lambda x: 'none' if x is None else f'{x:.0f}'
    for s in srcs:
        v = stats(rows, s)
        if v: print(f'   {s:12s} answered {v["answered"]:5.1f}%  bias {v["bias"]:+5.0f}  median {s1(v["median"]):>4s}  p90 {s1(v["p90"]):>5s}  '
                    f'capped mean {v["capped"]:5.0f}  <=60s {v["within60"]:4.1f}%  >5min {v["over300"]:4.1f}%  reliable {v["reliable"]:4.1f}%')

LATE = [(-300, -60, 'over 1 min early'), (-60, 120, 'on time to 2 min late'), (120, 300, '2-5 min late'), (300, 600, '5-10 min late'), (600, 1201, '10-20 min late')]

def trips(day, since=0):
    """Tracker's trips against known departures, by how late the bus left: {label: Counter}, and other tracker figures."""
    out, total, no_trip, live, changes, last = collections.defaultdict(collections.Counter), collections.Counter(), 0, 0, 0, {}
    when = {n: [p[0] for p in day.truth.runs[n][1]] for n in day.truth.trip}
    t0 = midnight(next(e[1] for e in day.stream if e[0] == 'query')) + since * 3600
    for e in day.stream:
        if e[0] != 'query' or e[1] < t0: continue
        held = set()
        for b in e[2]:
            if e[1] - b.fix[0] > F.STALE: continue
            n, m = day.truth.run_of(b.line, b.fix)
            if b.trip and last.get(b.id, b.trip) != b.trip: changes += 1
            if b.trip: last[b.id] = b.trip
            if n is None: continue
            held.add(n)
            key = day.truth.runs[n][0]; end = STOPS[key][-1][1] if key in STOPS else 0
            if 100 < m < end - 300: live += 1; no_trip += not b.trip
            if n not in day.truth.trip: continue
            tid, late = day.truth.trip[n]
            label = next(l for a, z, l in LATE if a <= late < z)
            what = 'none' if not b.trip else 'right' if b.trip == tid else 'other trayecto' if b.trip.split('_')[1] != tid.split('_')[1] else 'earlier' if R.ST[b.trip][0][1] < R.ST[tid][0][1] else 'later'
            out[label][what] += 1; total[what] += 1
        for n, (tid, late) in day.truth.trip.items():       # buses that report but that the tracker does not hold
            i = bisect.bisect_right(when[n], e[1] - 30)
            if n not in held and i and e[1] - when[n][i - 1] < 60:
                total['bus not held'] += 1; out[next(l for a, z, l in LATE if a <= late < z)]['bus not held'] += 1
    return dict(by_late=out, total=total, no_trip=100 * no_trip / max(1, live), changes=changes)

ABLATIONS = {'full model': {}, 'without recent runs (live)': dict(k_live=None), 'without city-wide factor': dict(beta=0), 'without time of day': dict(hour=None),
             'history only (no live, no city)': dict(k_live=None, beta=0), 'timetable segment times only': dict(k=1e9, k_live=None, beta=0),
             'distance prior instead of timetable': dict(prior='dist'), 'half blend with constant delay': dict(alpha=0.5)}
OPTIONS = {'no trips without a bus': dict(pretrip=False), 'departures do not wait for a bus': dict(turn=False), 'a trip that ran is not over': dict(ran=False), 'no line is quiet': dict(quiet=False)}

def jitter(rows, src):
    """Median, over arrivals with 3 or more predictions made in their last 10 minutes, of the range of the predicted times."""
    g = collections.defaultdict(list)
    for r in rows:
        if r['actual'] <= 600 and r[src] is not None: g[(r['stop'], r['line'], round((r['now'] + r['actual']) / 5))].append(r['now'] + r[src])
    v = sorted(max(x) - min(x) for x in g.values() if len(x) >= 3)
    return v[len(v) // 2] if v else None

def ablation(day, name, since, until=24):
    S, X = run(day, None, since, until=until, **OPTIONS[name]) if name in OPTIONS else run(day, ABLATIONS[name], since, until=until)
    return dict(stops=stats(S, 'new_feed'), rides=stats(X, 'new'))

def ablations(day, since, until=24): return {name: ablation(day, name, since, until) for name in (*ABLATIONS, *OPTIONS)}

def report(day, S, X, since=0, starts=()):
    print('SEEN while choosing settings: not evidence that a change works' if day.day in SEEN_DAYS else 'clean day')
    show('Riders, all', S, SCORED)
    for lo, hi in ((0, 5), (5, 10), (10, 20), (20, 60)):
        show(f'Riders, bus came {lo}-{hi} min later', [r for r in S if (lo * 60 if lo else -1e9) <= r['actual'] < hi * 60], ['app', 'new_feed', 'published_feed'])
    show('Riders, first stop of a route (departures)', [r for r in S if r['first']], SCORED)
    if starts: show('Every first stop of a route', starts, SCORED[1:])
    for lo, hi in ((1, 2), (3, 5), (6, 10), (11, 20), (21, 99)):
        show(f'Rides, {lo}-{hi} stops ahead', [r for r in X if lo <= r['ahead'] <= hi], ['current', 'new'])
    t = trips(day, since); n = sum(t['total'].values())
    print(f'Trips on known departures ({n}):', {k: f'{100 * v / n:.1f}%' for k, v in t['total'].most_common()}, f'; buses on the road without a trip {t["no_trip"]:.1f}%, trip changes {t["changes"]}')
    for _, _, l in LATE:
        c = t['by_late'].get(l)
        if c: print(f'   left {l:22s} right {100 * c["right"] / sum(c.values()):3.0f}% of {sum(c.values())}')
    print('Causes, share of cases and of the capped error of new_feed')
    g = collections.defaultdict(list)
    for r in S: g[r['cause']].append(600 if r['new_feed'] is None else min(600, abs(r['new_feed'] - r['actual'])))
    tot = sum(map(sum, g.values()))
    for k, v in sorted(g.items(), key=lambda kv: -sum(kv[1])): print(f'   {k:90s} {100 * len(v) / len(S):5.1f}% {100 * sum(v) / tot:5.1f}%')

def compare(a, b, src='new_feed', block=1800, rounds=2000):
    """Change of the capped mean error from file a to file b on the same cases. The interval is a bootstrap over half-hour blocks:
    neighboring cases share a bus and a traffic jam, so they are not independent."""
    A, B = ({(r['now'], r['stop'], r['line']): r for r in pickle.load(open(f, 'rb'))} for f in (a, b))
    if A.keys() != B.keys(): print(f'only the {len(A.keys() & B.keys())} shared cases of {len(A)} and {len(B)}')
    e = lambda r: 600 if r[src] is None else min(600, abs(r[src] - r['actual']))
    g = collections.defaultdict(list)
    for k in A.keys() & B.keys(): g[int(k[0] // block)].append(e(B[k]) - e(A[k]))
    v = [(sum(x), len(x)) for x in g.values()]; rnd = random.Random(0)
    boot = sorted((lambda s: sum(x for x, _ in s) / sum(n for _, n in s))(rnd.choices(v, k=len(v))) for _ in range(rounds))
    mean = sum(x for x, _ in v) / sum(n for _, n in v)
    print(f'{src}: capped mean error {mean:+.1f} s (95% {boot[int(.025 * rounds)]:+.1f} to {boot[int(.975 * rounds)]:+.1f}; {len(v)} half hours); negative is better')

def objective(day, params, since):
    S, X = run(day, params, since)
    return (stats(S, 'new_feed')['capped'] + stats(X, 'new')['capped']) / 2

GRID = dict(prior=['dist', 'sched', 'mix'], alpha=[0.25, 0.5, 0.75, 0.9, 1.0], k=[1, 3, 8, 20], k_live=[None, 0.5, 2, 5, 12],
            beta=[0, 0.25, 0.5, 1.0], window=[900, 1800, 3600], late=[0, 30, 60, 90], ready=[0, 45, 120], hour=[None, 3, 8, 20])

def tune(day, since, rounds=2):
    """Coordinate descent over GRID on the queries of one day from the hour `since`."""
    best = dict(P.P); score = objective(day, best, since)
    print('start', round(score, 2), best)
    for _ in range(rounds):
        for k, values in GRID.items():
            for v in values:
                if v == best[k]: continue
                s = objective(day, dict(best, **{k: v}), since)
                print(f'  {k}={v}: {s:.2f}', flush=True)
                if s < score - 0.2: best, score = dict(best, **{k: v}), s
            print(k, '->', best[k], round(score, 2), flush=True)
    print('best', score, best)

GRACES, LINGERS = [0, 180, 300, 900, 1200], [900, 1200, 1800]        # s, for forecast.GRACE and LINGER
USUAL = F.GRACE, F.LINGER         # a worker process scores several settings in turn, so not read from there

def cv_scores(job):
    """{(view, half hour): [sum of capped errors, cases]} of each setting on one day. A setting is a tuple of (name, value)."""
    spec, settings = job
    d, hours = spec.split(':'); since, until = map(float, hours.split('-')); day, out = Day(d), {}
    for x in settings:
        params = dict(x); F.GRACE = params.pop('grace', USUAL[0]); F.LINGER = max(F.GRACE, params.pop('linger', USUAL[1]))
        c = out[x] = collections.defaultdict(lambda: [0, 0])
        for r in run(day, params, since, rides=False, until=until, starts=True)[0]:
            e = 600 if r['new_feed'] is None else min(600, abs(r['new_feed'] - r['actual']))
            for v in ['riders'] * (not r['extra']) + ['first stops'] * r['first']:
                k = c[(v, d, int(r['now'] // 1800))]; k[0] += e; k[1] += 1
        out[x] = dict(c)
    F.GRACE, F.LINGER = USUAL
    return out

def cv(specs, block=4):
    """Cross-validation over recorded days. Each setting that differs from the current ones in one value competes. For every held-out
    block (2 h, or a day) the best one on the rest is scored on it; the sum says what choosing on such data is worth on other data.
    Predictions never use later fixes, whichever block is scored."""
    now = (); settings = [now] + [((k, v),) for k, vs in GRID.items() for v in vs if v != P.P[k]] + [(('grace', g),) for g in GRACES] + [(('linger', g),) for g in LINGERS]
    jobs = [(s, settings[i::6]) for s in specs for i in range(6)]
    E = collections.defaultdict(dict)
    with concurrent.futures.ProcessPoolExecutor(max(1, min(12, (os.cpu_count() or 2) - 2))) as ex:
        for part in ex.map(cv_scores, jobs):
            for x, c in part.items(): E[x].update(c)
    rnd = random.Random(0); name = lambda x: ', '.join(f'{k} {v}' for k, v in x) or 'current'
    for view in ('riders', 'first stops'):
        keys = [k for k in E[now] if k[0] == view]; mean = lambda x, ks: sum(E[x][k][0] for k in ks) / sum(E[x][k][1] for k in ks)
        def change(pick):
            v = [(E[pick(k)][k][0] - E[now][k][0], E[now][k][1]) for k in keys]; f = lambda s: sum(a for a, _ in s) / sum(n for _, n in s)
            b = sorted(f(rnd.choices(v, k=len(v))) for _ in range(2000))
            return f'{f(v):+5.1f} s (95% {b[50]:+.1f} to {b[1949]:+.1f})'
        print(f'\n{view}: {sum(E[now][k][1] for k in keys)} cases, capped mean {mean(now, keys):.1f} s with the current settings')
        for what, fold in (('2 h block', lambda k: (k[1], k[2] // block)), ('day', lambda k: k[1])):
            folds = {fold(k) for k in keys}
            if len(folds) < 2: continue
            best = {f: min(settings, key=lambda x: mean(x, [k for k in keys if fold(k) != f])) for f in folds}
            print(f'  chosen without the {what}: {change(lambda k: best[fold(k)])}  {dict(collections.Counter(map(name, best.values())))}')
        days = sorted({k[1] for k in keys})
        for x in sorted(settings[1:], key=lambda x: mean(x, keys)):
            print(f'  {name(x):16s} {change(lambda k: x)}  by day', *(f'{mean(x, z) - mean(now, z):+.1f}' for z in ([k for k in keys if k[1] == d] for d in days)))

if __name__ == '__main__':
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == 'prepare':
        i = args.index('--history') if '--history' in args else len(args)
        prepare(args[0], args[i + 1:])
    elif cmd == 'tune': tune(Day(args[0]), float(args[1]))
    elif cmd == 'compare': compare(*args[:2])
    elif cmd == 'cv': cv(args)
    elif cmd == 'run':
        opt = {}
        for o in ('--save', '--since'):
            if o in args: i = args.index(o); opt[o] = args[i + 1]; del args[i:i + 2]
        since, kept = float(opt.get('--since', 0)), []
        for d in args:
            print(f'\n===== {d}')
            day = Day(d); S, X = run(day, since=since); kept += S
            report(day, S, X, since, [r for r in run(day, since=since, rides=False, starts=True)[0] if r['first']])
            print('jitter s', {k: round(jitter(S, k)) for k in ('app', 'current_feed', 'new_feed')})
            if '--save' in opt: continue
            for name, v in ablations(day, since).items():
                print(f'   ablation {name:40s} riders capped {v["stops"]["capped"]:4.0f} | rides capped {v["rides"]["capped"]:4.0f}')
        if '--save' in opt: pickle.dump(kept, open(opt['--save'], 'wb'))
