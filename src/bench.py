#!/usr/bin/env python3
"""Benchmark of arrival predictions on recorded days, without seeing the future. Inputs: rec/vehicles-<date>.jsonl and
rec/eta-<date>.jsonl under STELA_HOME, and out/gtfs.zip.

prepare() replays a day once through the live server's tracker (rt_live.py) and writes down, in time order, every segment time the
model would learn, every bus the server would publish at the moment of each recorded app query, and sample positions. run() then
scores any model parameters on that stream in seconds.

Two tests:
- stops: the server's "next bus at this stop" against the app's (from the eta recording), the current constant delay, and the
  timetable, all scored on the same rows. Truth: the next pass, or at a route's first stop the next departure.
- rides: from a bus's position, when it reaches the stops ahead (same bus, no trip matching in the truth).
Usage: bench.py prepare DAY [--history DAY ...] | tune DAY FROM_HOUR | run DAY [DAY ...] [--json FILE]"""
import bisect, collections, gzip, json, math, os, pickle, sys, zipfile
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
from arrivals import ts, load_feed, chains, arrivals, passes, Chainer
import predict as P, rt_server as R, rt_live as L, tracker as T

SHAPES, STOPS = load_feed(zipfile.ZipFile(f'{HOME}/out/gtfs.zip'))

def rows(name, day):
    p = f'{HOME}/rec/{name}-{day}.jsonl'
    with (open(p) if os.path.exists(p) else gzip.open(p + '.gz', 'rt')) as fh: return [json.loads(l) for l in fh]

def midnight(t):
    return datetime.fromtimestamp(t, R.TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

class Recorder(P.Model):
    """A model that writes its observations to a stream."""
    def __init__(self, out): super().__init__(SHAPES, STOPS); self.out, self.now = out, 0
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
    events = sorted([(ts(k), 0, k) for k in polls] + [(ts(k), 1, k) for k in app])
    L.TK = T.Tracker(); L.ASG[0] = {}; L.MODEL = None
    seen, n = set(), 0
    for now, kind, key in events:
        if kind == 0:
            obs = []
            for r in polls[key]:
                k = (r['line'], r['pos_time'], r['lat'], r['lon'])
                if k in seen: continue
                seen.add(k)
                obs.append(dict(line=r['line'], tray=r['tray'], lat=r['lat'], lon=r['lon'], spd=r['spd'] or 0, hdg=r['hdg'] or 0, t=ts(r['pos_time'])))
            L.TK.associate(obs, now); L.ASG[0] = L.TK.assignment()
            rec.now = now
            for o in obs:
                rec.fix(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd'])
                n += 1
                if n % 3: continue
                for ch in rec.chainer.live.get((o['line'], o['tray']), []):
                    if ch[-1][0] == o['t'] and len(ch) > 1: stream.append(('ride', now, (o['line'], o['tray']), id(ch), ch[-1][1], o['t']))
        else:
            buses = [(tr.line, tr.last[0], a[0], a[1], a[4], hp) for tr, a, hp in L.running(now) if a]
            stream.append(('query', now, buses, list(app[key].values())))
    with open(f'{HOME}/bench-{day}.pkl', 'wb') as fh: pickle.dump(stream, fh)
    print(day, {k: sum(e[0] == k for e in stream) for k in ('obs', 'query', 'ride')})

class Truth:
    """Passes of a day from all its fixes (only used for scoring)."""
    def __init__(self, day):
        rs = rows('vehicles', day)
        ch = chains(rs, SHAPES)
        arr = arrivals(ch, STOPS)
        first = {(S[0][0], k[0]) for k, S in STOPS.items()}
        self.times = {}
        for k, v in arr.items():
            # where routes start, riders wait for departures: arrivals of buses ending there do not count
            self.times[k] = [t for t, _, dep, last in v if not (k in first and last)]
        self.first = first

    def next(self, k, t):
        a = self.times.get(k)
        if not a: return None
        i = bisect.bisect_left(a, t - 30)
        return a[i] if i < len(a) and a[i] - t <= 3600 else None

def rides_truth(stream, day):
    """Replays the chainer of prepare() to give each sampled position the later passes of the same chain."""
    rec = P.Model(SHAPES, STOPS)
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

def run(day, params=None, since=0, rides=True):
    """Predictions of one day with the given model parameters. Returns (stop rows, ride rows)."""
    model = P.Model(SHAPES, STOPS, params)
    t0 = midnight(next(e[1] for e in day.stream if e[0] == 'query')) + since * 3600
    live_started = False
    S, X = [], []
    for e in day.stream:
        if e[0] == 'obs':
            if e[1] and not live_started: live_started = True; model.recent.clear()
            model.observe(*e[2:])
        elif e[0] == 'ride':
            _, now, key, _, prog, t = e
            later = day.rides.get((key, round(prog, 1), t))
            if not rides or not later or now < t0: continue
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
            if now < t0: continue
            want = {(q['stop'], q['line']) for q in queries}
            lines = {q['line'] for q in queries}
            new, cur = {}, {}
            covered = {tid for _, _, tid, _, _, _ in buses}
            for line, t, tid, delay, status, hp in buses:
                if line not in lines: continue
                seq = R.ST[tid]; d0 = midnight(t)
                for out, m in ((cur, None), (new, model)):
                    nxt, delays = L.stop_delays(m, tid, hp, t, delay, status, now)
                    for i, late in enumerate(delays, nxt):
                        k = (seq[i][0], line); eta = d0 + seq[i][1] + int(late) - now
                        if i == len(seq) - 1 and k in day.truth.first: continue    # an arrival where routes start: no departure
                        if k in want and eta >= -30 and (k not in out or eta < out[k][0]):
                            out[k] = (eta, i == 0, status == 'layover' or hp < T.trip_prog(tid)[0][0] + 40)
            for q in queries:
                k = (q['stop'], q['line'])
                a = day.truth.next(k, now)
                if a is None: continue
                def feed(rt):   # what a reader of the feed shows: its predictions, and the timetable for trips without one
                    sch = timetable(k, now, covered)
                    c = [x for x in (rt[k][0] if k in rt else None, sch) if x is not None]
                    return min(c) if c else None
                S.append(dict(current_feed=feed(cur), new_feed=feed(new), now=now, stop=k[0], line=k[1], actual=a - now, first=k in day.truth.first,
                              waiting=bool(k in new and new[k][2]),
                              app=None if q['op_min'] is None else ts(q['op_time'] or q['t']) + 60 * q['op_min'] - now,
                              logged=q['ours_s'], current=cur[k][0] if k in cur else None, new=new[k][0] if k in new else None,
                              timetable=timetable(k, now)))
    return S, X

_tt = {}
def timetable(k, now, skip=()):
    """Seconds to the next scheduled pass of the line at the stop."""
    d = datetime.fromtimestamp(now, R.TZ); key = (k, d.date())
    first = k in {(S[0][0], r[0]) for r, S in STOPS.items()}     # where routes start, a trip's last stop is not a departure
    v = _tt.get(key)
    if v is None:
        v = _tt[key] = sorted((midnight(now) + s, tid) for tid, seq in R.ST.items() if R.TRIPS[tid]['route_id'] == k[1]
                              and R.active(R.TRIPS[tid]['service_id'], d) for i, (st, s) in enumerate(seq) if st == k[0] and not (first and i == len(seq) - 1))
    i = bisect.bisect_left(v, (now - 30,))
    while i < len(v) and v[i][1] in skip: i += 1
    return v[i][0] - now if i < len(v) else None

def stats(rows, src):
    """Error is predicted minus actual. reliable: Caltrans window, in minutes to the predicted arrival."""
    rows = [r for r in rows if r.get(src) is not None]
    if not rows: return None
    e = sorted(r[src] - r['actual'] for r in rows); a = sorted(map(abs, e)); n = len(e)
    ok = 0
    for r in rows:
        ttp = max(0.0, r[src] / 60); err = (r['actual'] - r[src]) / 60      # actual minus predicted
        ok += -60 * math.log(ttp + 1.3) <= err * 60 <= 60 * math.log(ttp + 1.5)
    return dict(n=n, bias=e[n // 2], median=a[n // 2], p90=a[int(.9 * n)], capped=sum(min(x, 600) for x in a) / n,
                within60=100 * sum(x <= 60 for x in a) / n, over300=100 * sum(x > 300 for x in a) / n, reliable=100 * ok / n)

def common(rows, srcs): return [r for r in rows if all(r[s] is not None for s in srcs)]
SCORED = ['app', 'current', 'new', 'timetable', 'current_feed', 'new_feed']     # all scored on the rows where each has a value

def show(title, rows, srcs):
    print(title)
    for s in srcs:
        v = stats(rows, s)
        if v: print(f'   {s:9s} n {v["n"]:6d} bias {v["bias"]:+5.0f}  median {v["median"]:4.0f}  p90 {v["p90"]:5.0f}  '
                    f'capped mean {v["capped"]:5.0f}  <=60s {v["within60"]:4.1f}%  >5min {v["over300"]:4.1f}%  reliable {v["reliable"]:4.1f}%')

ABLATIONS = {'full model': {}, 'without recent runs (live)': dict(k_live=None), 'without city-wide factor': dict(beta=0),
             'history only (no live, no city)': dict(k_live=None, beta=0), 'timetable segment times only': dict(k=1e9, k_live=None, beta=0),
             'distance prior instead of timetable': dict(prior='dist'), 'half blend with constant delay': dict(alpha=0.5)}

def jitter(rows, src):
    """Median, over arrivals with 3 or more predictions made in their last 10 minutes, of the range of the predicted times."""
    g = collections.defaultdict(list)
    for r in rows:
        if r['actual'] <= 600: g[(r['stop'], r['line'], round((r['now'] + r['actual']) / 5))].append(r['now'] + r[src])
    v = sorted(max(x) - min(x) for x in g.values() if len(x) >= 3)
    return v[len(v) // 2] if v else None

def ablations(day, since):
    out = {}
    for name, params in ABLATIONS.items():
        S, X = run(day, params, since)
        B = common(S, SCORED)
        out[name] = dict(stops=stats(B, 'new'), rides=stats(X, 'new'))
    return out

def report(S, X):
    B = common(S, SCORED)
    show('stops, all', B, ['app', 'current', 'new', 'timetable', 'current_feed', 'new_feed'])
    for lo, hi in ((0, 5), (5, 10), (10, 20), (20, 60)):
        show(f'stops, app says {lo}-{hi} min', [r for r in B if (lo * 60 if lo else -1e9) <= r['app'] < hi * 60], ['app', 'current', 'new'])
    show('stops, first stop of a route (departures)', [r for r in B if r['first']], ['app', 'current', 'new', 'timetable', 'current_feed', 'new_feed'])
    show('stops, bus still waiting at its first stop', [r for r in B if r['waiting']], ['app', 'current', 'new', 'current_feed', 'new_feed'])
    for lo, hi in ((1, 2), (3, 5), (6, 10), (11, 20), (21, 99)):
        show(f'rides, {lo}-{hi} stops ahead', [r for r in X if lo <= r['ahead'] <= hi], ['current', 'new'])

def objective(day, params, since):
    S, X = run(day, params, since)
    B = common(S, SCORED)
    return (stats(B, 'new')['capped'] + stats(X, 'new')['capped']) / 2

GRID = dict(prior=['dist', 'sched', 'mix'], alpha=[0.25, 0.5, 0.75, 0.9, 1.0], k=[1, 3, 8, 20], k_live=[None, 0.5, 2, 5, 12],
            beta=[0, 0.25, 0.5, 1.0], window=[900, 1800, 3600], late=[0, 30, 60, 90], ready=[0, 45, 120])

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

if __name__ == '__main__':
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == 'prepare':
        i = args.index('--history') if '--history' in args else len(args)
        prepare(args[0], args[i + 1:])
    elif cmd == 'tune': tune(Day(args[0]), float(args[1]))
    elif cmd == 'run':
        out = None
        if '--json' in args: i = args.index('--json'); out = args[i + 1]; del args[i:i + 2]
        since = 0
        if '--since' in args: i = args.index('--since'); since = float(args[i + 1]); del args[i:i + 2]
        for d in args:
            print(f'\n===== {d}')
            day = Day(d)
            S, X = run(day, since=since)
            report(S, X)
            B = common(S, SCORED)
            print('jitter s', {k: round(jitter(B, k)) for k in ('app', 'current', 'new')})
            for name, v in ablations(day, since).items():
                print(f'   ablation {name:38s} stops median {v["stops"]["median"]:4.0f} capped {v["stops"]["capped"]:4.0f} | rides median {v["rides"]["median"]:4.0f} capped {v["rides"]["capped"]:4.0f}')
