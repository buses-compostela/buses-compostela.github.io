#!/usr/bin/env python3
"""How far the published bus positions (forecast.place) are from the real ones, and how smoothly they move, against the last reported
positions. Replays a recording as the server runs, after every 5 s poll. The real position is interpolated between the fixes before
and after that moment, at most 90 s apart. Usage: STELA_HOME=home place_eval.py DAY FROM_HOUR TO_HOUR [HISTORY_DAY ...]"""
import bisect, collections, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench as B, forecast as F, predict as P, tracker as T
from arrivals import time_at, ts

def real(run, now):
    """Progress of a run at a moment, or None where the recording cannot tell."""
    j = bisect.bisect_right([p[0] for p in run], now)
    if j in (0, len(run)) or run[j][0] - run[j - 1][0] > 90: return None
    a, b = run[j - 1], run[j]; lo, hi = a[1], b[1]
    if hi - lo < 1: return hi
    for _ in range(14):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if time_at(a, b, mid) < now else (lo, mid)
    return hi

def main():
    day, since, until = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
    truth, model, tk = B.Truth(day), P.Model(B.SHAPES, B.STOPS), T.Tracker()
    for h in sys.argv[4:]: model.load(B.rows('vehicles', h))
    polls = collections.defaultdict(list)
    for r in B.rows('vehicles', day): polls[r['poll']].append(r)
    d0 = F.midnight(ts(min(polls))); t0, t1 = d0 + since * 3600, d0 + until * 3600
    seen, shown, last, off, steps, back = set(), {}, {}, collections.defaultdict(list), collections.defaultdict(list), [0, 0]
    for key in sorted(polls):
        now, obs = ts(key), []
        if now > t1: break
        for r in polls[key]:
            k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in seen: continue
            seen.add(k)
            obs.append(dict(line=r['line'], tray=r['tray'], lat=r['lat'], lon=r['lon'], spd=r['spd'] or 0, hdg=r['hdg'], t=ts(r['pos_time'])))
            model.fix(r['line'], r['tray'], ts(r['pos_time']), r['lat'], r['lon'], r['spd'])
        if now < t0 - 5400: continue        # warm-up: longer than a trip
        tk.associate(obs, now); asg = tk.assignment()
        if now < t0: continue
        bs = [b for b in F.buses(tk, asg) if now - b.fix[0] <= F.STALE]
        fc = F.forecast(model, bs, now, pretrip=False)
        for b in bs:
            at = F.place(b, fc.get(b.trip), now, shown)
            xy = {'estimated': T.xy(at.lat, at.lon), 'as reported': T.xy(*b.fix[1:3])}
            if b.id in last:
                before, trip, m = last[b.id]
                for n in xy: steps[n].append(math.dist(xy[n], before[n]))
                if at.m is not None and m is not None and trip == b.trip: back[at.m < m - 5] += 1
            last[b.id] = (xy, b.trip, at.m)
            n = truth.run_of(b.line, b.fix)[0]
            m = real(truth.runs[n][1], now) if n is not None else None
            if m is None: continue
            here = T.xy(*F.point(truth.runs[n][0][1], m)[:2])
            for k in xy: off[k].append(math.dist(xy[k], here))
    print(f'{day} {since:g} to {until:g} h; estimate goes back in {100 * back[1] / max(1, sum(back)):.1f}% of updates')
    for n, v in off.items():
        v.sort(); s = sorted(steps[n]); mv = [x for x in s if x > 3]
        print(f'  {n:12s} off by mean {sum(v) / len(v):4.0f} m, median {v[len(v) // 2]:3.0f}, p90 {v[int(.9 * len(v))]:4.0f}, over 200 m {100 * sum(x > 200 for x in v) / len(v):4.1f}% | '
              f'moves in {100 * len(mv) / len(s):3.0f}% of updates, step median {mv[len(mv) // 2]:3.0f} m, over 150 m {100 * sum(x > 150 for x in s) / len(s):.1f}%')

if __name__ == '__main__':
    main()
