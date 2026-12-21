#!/usr/bin/env python3
"""Stateful trip tracker for Santiago urban buses.

Follows each bus over time and keeps, per bus, a running cost for every candidate trip of its line.
Evidence per position fix:
- distance to the trip's stop polyline (or its shape, when shapes exist),
- delay plausibility (buses are rarely early; late up to a few minutes),
- smooth delay change between fixes,
- progress along the trip does not run backward,
- anchor bonus: at the first stop of a trip with a small delay against its departure time.
Costs decay (factor 0.9 per fix), so the best trip can change when a bus starts its next trip.
Usage as a replay:  venv/bin/python tracker.py rec/vehicles-YYYY-MM-DD.jsonl
"""
import json, math, os, sys
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rt_server as R

LAT0, LON0 = 42.88, -8.54
ANCHOR = True   # False: the anchor bonus is not applied (only used to test the prior)
LOOP_BAND = 1500   # meters at either end of a loop shape searched for the two readings (start of lap, end of lap)
LATE0 = 1500   # seconds late before the delay prior starts to penalize (heavy traffic in the center on 2026-12-21)
KX, KY = 111320 * math.cos(math.radians(LAT0)), 110540
def xy(lat, lon): return ((lon - LON0) * KX, (lat - LAT0) * KY)

import bisect
import shapes as SH
_sp, _tp = {}, {}
def trip_prog(tid):
    """(stop progress along the trayecto shape in m, scheduled seconds) for a trip."""
    v = _tp.get(tid)
    if v is None:
        seq = R.ST[tid]; tray = tid.split('_')[1]
        key = (tray, tuple(st for st, _ in seq))
        if key not in _sp: _sp[key] = SH.stop_progress(tray, [R.STOPS[st] for st, _ in seq])
        v = _tp[tid] = (_sp[key], [t for _, t in seq])
    return v

def sched_at(tid, prog):
    """(scheduled seconds at a progress, total length m): linear in progress between stops."""
    P, T = trip_prog(tid)
    i = bisect.bisect_right(P, prog) - 1
    if i < 0: return T[0], P[-1]
    if i >= len(P) - 1: return T[-1], P[-1]
    span = P[i + 1] - P[i]
    return (T[i] if span <= 0 else T[i] + (prog - P[i]) / span * (T[i + 1] - T[i])), P[-1]

def plausible(h):
    """Hard limits on the delay of an accepted trip: at most 5 min early (15 min while waiting at the first stop) and 40 min late."""
    return not h.done and (-900 if h.prog < 150 else -300) <= h.delay <= 2400

class Hyp:
    __slots__ = ('cost', 'delay', 'prog', 'anchored', 't', 'done')
    def __init__(s, cost, delay, prog, t): s.cost, s.delay, s.prog, s.anchored, s.t, s.done = cost, delay, prog, False, t, False

class Track:
    _n = 0
    def __init__(s, line, tray, t, lat, lon, spd):
        Track._n += 1; s.id = Track._n
        s.line, s.tray = line, tray
        s.pts = [(t, lat, lon, spd)]
        s.hyp = {}
        s.log = []   # (t, best trip, delay, anchored)
        s.lastprog = {}
    @property
    def last(s): return s.pts[-1]

def seconds_of_day(t):
    d = datetime.fromtimestamp(t, R.TZ)
    return (d - d.replace(hour=0, minute=0, second=0, microsecond=0)).total_seconds(), d

class Tracker:
    def __init__(self, anchor=True):
        self.anchor = anchor   # False: no anchor bonus (used to test the prior against anchored ground truth)
        self.tracks = []
        self.cand_cache = {}

    def candidates(self, line, d):
        k = (line, d.date())
        if k not in self.cand_cache:
            self.cand_cache[k] = [(tid, R.TRIPS[tid]['service_id']) for (ln, _), ts in R.INDEX.items() if ln == line for tid in ts
                                  if R.active(R.TRIPS[tid]['service_id'], d)]
        return [t for t, _ in self.cand_cache[k]]

    def associate(self, obs, t_poll):
        """obs: list of dicts with line, tray, t, lat, lon, spd. Greedy nearest within a gate."""
        used = set()
        pairs = []
        for oi, o in enumerate(obs):
            for tr in self.tracks:
                if tr.line != o['line'] or t_poll - tr.last[0] > 420: continue
                dt = o['t'] - tr.last[0]
                if dt <= 0: continue
                d = math.hypot(*[a - b for a, b in zip(xy(o['lat'], o['lon']), xy(tr.last[1], tr.last[2]))])
                gate = 120 + (max(o['spd'], tr.last[3]) / 3.6) * dt * 1.5
                if d <= gate: pairs.append((d, oi, tr))
        pairs.sort(key=lambda p: p[0])
        assigned = {}
        taken = set()
        for d, oi, tr in pairs:
            if oi in assigned or tr.id in taken: continue
            assigned[oi] = tr; taken.add(tr.id)
        for oi, o in enumerate(obs):
            if oi in assigned:
                tr = assigned[oi]; tr.pts.append((o['t'], o['lat'], o['lon'], o['spd']))
                self.step(tr, o)
            else:
                tr = Track(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd']); self.tracks.append(tr)
                self.step(tr, o)
        self.tracks = [t for t in self.tracks if t_poll - t.last[0] <= 900]

    @staticmethod
    def proj(tr, tray, x, y, o):
        """Closest point on the trayecto shape, searched near the previous progress first (keeps laps of loops apart)."""
        last = tr.lastprog.get(tray)
        if last is None: b = SH.nearest(tray, x, y)
        else:
            dt = max(1.0, o['t'] - tr.pts[-2][0]) if len(tr.pts) > 1 else 30.0
            b = SH.nearest(tray, x, y, lo=max(0.0, last - 300), hi=last + max(1500.0, o['spd'] / 3.6 * dt * 3))
            if b is None or b[0] > 150:
                g = SH.nearest(tray, x, y)
                if b is None or g[0] < b[0] - 50: b = g
        tr.lastprog[tray] = b[1]
        return b[0], b[1]

    def step(self, tr, o):
        s, d = seconds_of_day(o['t'])
        x, y = xy(o['lat'], o['lon'])
        seen = set(); projs = {}
        n_prev = len(tr.pts) - 1
        best_prior = min((h.cost for h in tr.hyp.values()), default=0.0)
        for tid in self.candidates(tr.line, d):
            seq = R.ST[tid]
            if not (seq[0][1] - 1500 <= s <= seq[-1][1] + 1500): continue
            tray = tid.split('_')[1]
            if tray not in projs: projs[tray] = self.proj(tr, tray, x, y, o)
            dist0, prog0 = projs[tray]
            # A loop line starts and ends at the same place. Near that place the bus is either finishing a lap (progress near
            # the end) or starting one (progress near 0). Score this trip under both readings and keep the better one.
            opts = [(dist0, prog0)]
            if SH.is_loop(tray):
                Lt = SH.length(tray)
                head = SH.nearest(tray, x, y, lo=0.0, hi=LOOP_BAND)           # reading as the start of a lap
                tail = SH.nearest(tray, x, y, lo=Lt - LOOP_BAND, hi=Lt)       # reading as the end of a lap
                if head and tail and head[0] <= 150 and tail[0] <= 150:   # keep the reading near the last progress too: C2 passes
                    opts += [(head[0], head[1]), (tail[0], tail[1])]       # within 150 m of its terminal 4.2 km into the lap
            h = tr.hyp.get(tid)
            if h is not None and h.done:
                seen.add(tid); continue
            pick = None
            for dist, prog in opts:
                sched, total = sched_at(tid, prog)
                delay = s - sched
                c = min(25.0, (dist / 120.0) ** 2)
                lo = -900 if prog < 150 else -60
                if delay < lo: c += min(25.0, ((lo - delay) / 120.0) ** 2)
                if delay > LATE0: c += min(25.0, ((delay - LATE0) / 450.0) ** 2)
                if tray == o['tray']: c -= 0.3
                if h is not None:
                    dt = max(1.0, o['t'] - h.t)
                    c += min(25.0, ((delay - h.delay) / (30.0 + 0.4 * dt)) ** 2)
                    if prog < h.prog - 150 and total > 0: c += 8.0
                if pick is None or c < pick[0]: pick = (c, delay, prog, dist)
            c, delay, prog, dist = pick
            if h is not None and SH.is_loop(tray) and h.prog > SH.length(tray) - LOOP_BAND and prog < 0.2 * SH.length(tray):
                h.done = True          # the lap is over and the bus has wrapped to the start: this trip is finished
                seen.add(tid); continue
            if h is None: h = Hyp(best_prior + (1.0 if n_prev >= 3 else 0.0) + 0.1 * c, delay, prog, o['t'])
            else: h.cost = 0.9 * h.cost + 0.1 * c
            if prog < 250 and -300 <= delay <= LATE0 and dist < 150:
                if self.anchor: h.cost -= 0.15
                h.anchored = True
            h.delay, h.prog, h.t = delay, max(prog, h.prog - 150) if h.prog is not None else prog, o['t']
            tr.hyp[tid] = h; seen.add(tid)
        for tid in list(tr.hyp):
            if tid not in seen or tr.hyp[tid].cost > 12: del tr.hyp[tid]
        b = self.best(tr)
        if b: tr.log.append((o['t'], b[0], b[1].delay, b[1].anchored, b[2], b[1].prog))

    @staticmethod
    def best(tr):
        if not tr.hyp: return None
        r = sorted((kv for kv in tr.hyp.items() if not kv[1].done), key=lambda kv: kv[1].cost)
        if not r: return None
        margin = (r[1][1].cost - r[0][1].cost) if len(r) > 1 else 99.0
        return r[0][0], r[0][1], margin

    UNMATCHED_COST = 9.0   # cost of leaving a bus without a trip; trips above this cost are not assigned in the first pass

    def assignment(self, mode='full'):
        """Bus-to-trip assignment, one bus per trip. Returns {track id: (trip, delay, anchored, margin, status)}.
        Modes: 'greedy' (old), 'hungarian' (optimal per line), 'full' (default) = hungarian + relaxed delay limits for leftover
        buses + layover buses linked to their next departure, 'order' = full + order repair (not better on ground truth)."""
        if mode == 'greedy': return self._greedy()
        out = self._hungarian()
        if mode == 'hungarian': return out
        if mode == 'order': self._repair_order(out)   # optional: scored slightly worse on anchored ground truth, so off by default
        self._relaxed(out)
        self._layover(out)
        return self._debounce(out)

    DEBOUNCE = 3   # polls; on 2026-12-21: 44% fewer flip-backs of a bus's published trip, right trip 94.0% -> 93.4%
    def _debounce(self, out):
        """Publish a bus's new trip only once the assignment has chosen it DEBOUNCE times in a row (call assignment() once per
        poll); until then keep the trip published before, unless another bus now publishes it (one bus per trip)."""
        if not hasattr(self, '_pub'): self._pub, self._cand = {}, {}
        live = {t.id for t in self.tracks}
        for k in list(self._pub):
            if k not in live: del self._pub[k]
        res = {}
        for k in live:
            new = out.get(k); old = self._pub.get(k)
            if (new and new[0]) == (old and old[0]): self._cand.pop(k, None); res[k] = new; continue
            c = self._cand.get(k)
            n = c[1] + 1 if c and c[0] == (new and new[0]) else 1
            self._cand[k] = ((new and new[0]), n)
            res[k] = new if n >= self.DEBOUNCE or old is None else old
        held = {}
        for k, e in res.items():
            if not e: continue
            if e[0] in held:   # two buses on one trip: keep it with the bus the assignment gives it to
                other = held[e[0]]
                keep = k if out.get(k) and out[k][0] == e[0] else other
                drop = other if keep == k else k
                res[drop] = out.get(drop) if out.get(drop) and out[drop][0] != e[0] else None
                held[e[0]] = keep
            else: held[e[0]] = k
        self._pub = {k: e for k, e in res.items() if e}
        return dict(self._pub)

    def _entry(self, tr, tid, status='running'):
        h = tr.hyp[tid]
        b = self.best(tr)
        return (tid, h.delay, h.anchored, b[2] if b else 0.0, status)

    def _greedy(self):
        order = []
        for tr in self.tracks:
            b = self.best(tr) if tr.hyp else None
            if b: order.append((b[2] + (0.5 if any(h.anchored for h in tr.hyp.values()) else 0), tr))
        order.sort(key=lambda x: -x[0])
        taken, out = set(), {}
        for _, tr in order:
            for tid, h in sorted(tr.hyp.items(), key=lambda kv: kv[1].cost):
                if tid in taken or h.cost > 6.0 or not plausible(h): continue
                taken.add(tid); out[tr.id] = self._entry(tr, tid); break
        return out

    def _hungarian(self):
        out, by_line, U = {}, {}, self.UNMATCHED_COST
        for tr in self.tracks:
            if tr.hyp: by_line.setdefault(tr.line, []).append(tr)
        for line, trs in by_line.items():
            trips = sorted({tid for tr in trs for tid, h in tr.hyp.items() if plausible(h) and h.cost <= U})
            if not trips: continue
            col = {t: j for j, t in enumerate(trips)}
            n, m = len(trs), len(trips) + len(trs)
            cost = [[1e6] * m for _ in range(n)]
            for i, tr in enumerate(trs):
                for tid, h in tr.hyp.items():
                    if tid in col: cost[i][col[tid]] = h.cost
                cost[i][len(trips) + i] = U
            for i, j in enumerate(hungarian(cost)):
                if j < len(trips): out[trs[i].id] = self._entry(trs[i], trips[j])
        return out

    def _repair_order(self, out, tol=2.5):
        """Buses on the same trayecto do not overtake: the bus furthest along has the earliest trip. Swap the trips of an
        inverted pair when that raises the total cost by at most `tol`."""
        byid = {t.id: t for t in self.tracks}
        for _ in range(4):
            changed = False
            groups = {}
            for tid_, e in out.items():
                if e[4] == 'running': groups.setdefault(e[0].split('_')[1], []).append(tid_)
            for tray, ids in groups.items():
                for x in range(len(ids)):
                    for y in range(x + 1, len(ids)):
                        i, j = ids[x], ids[y]
                        ti, tj = out[i][0], out[j][0]
                        hi, hj = byid[i].hyp[ti], byid[j].hyp[tj]
                        si, sj = R.ST[ti][0][1], R.ST[tj][0][1]
                        if hi.prog - hj.prog > 150 and si - sj >= 120:      # i is ahead on the road but holds the later trip
                            lo_i, lo_j = byid[i], byid[j]
                            if tj in lo_i.hyp and ti in lo_j.hyp and plausible(lo_i.hyp[tj]) and plausible(lo_j.hyp[ti]):
                                new = lo_i.hyp[tj].cost + lo_j.hyp[ti].cost; old = hi.cost + hj.cost
                                if new <= old + tol:
                                    out[i] = self._entry(lo_i, tj); out[j] = self._entry(lo_j, ti); changed = True
                        elif hj.prog - hi.prog > 150 and sj - si >= 120:
                            lo_i, lo_j = byid[i], byid[j]
                            if tj in lo_i.hyp and ti in lo_j.hyp and plausible(lo_i.hyp[tj]) and plausible(lo_j.hyp[ti]):
                                new = lo_i.hyp[tj].cost + lo_j.hyp[ti].cost; old = hi.cost + hj.cost
                                if new <= old + tol:
                                    out[i] = self._entry(lo_i, tj); out[j] = self._entry(lo_j, ti); changed = True
            if not changed: break

    def _relaxed(self, out):
        """Leftover buses: allow up to 60 min late (heavy traffic) and a higher cost, among trips nobody holds."""
        taken = {e[0] for e in out.values()}
        for tr in sorted(self.tracks, key=lambda t: t.id):
            if tr.id in out or not tr.hyp: continue
            for tid, h in sorted(tr.hyp.items(), key=lambda kv: kv[1].cost):
                if tid in taken or h.cost > self.UNMATCHED_COST + 3.0: continue
                if not ((-1200 if h.prog < 150 else -600) <= h.delay <= 3600): continue
                taken.add(tid); out[tr.id] = self._entry(tr, tid, 'relaxed'); break

    def _layover(self, out):
        """A bus that has not moved for 5 minutes at the first stop of a trayecto of its line waits for its next departure:
        link it to the earliest untaken trip that starts there within the next 40 minutes (delay counted only once the
        scheduled time has passed)."""
        taken = {e[0] for e in out.values()}
        for tr in self.tracks:
            if tr.id in out: continue
            t, la, lo, sp = tr.last
            recent = [p for p in tr.pts if t - p[0] <= 300]
            if len(recent) < 3 or t - recent[0][0] < 120: continue
            moved = sum(math.hypot(*[a - b for a, b in zip(xy(p[1], p[2]), xy(q[1], q[2]))]) for p, q in zip(recent, recent[1:]))
            if moved > 150: continue
            s, d = seconds_of_day(t)
            best = None
            for tid in self.candidates(tr.line, d):
                if tid in taken: continue
                seq = R.ST[tid]
                x0, y0 = xy(*R.STOPS[seq[0][0]])
                if math.hypot(x0 - xy(la, lo)[0], y0 - xy(la, lo)[1]) > 200: continue
                if -300 <= seq[0][1] - s <= 2400 and (best is None or seq[0][1] < best[0]): best = (seq[0][1], tid)
            if best:
                taken.add(best[1])
                out[tr.id] = (best[1], max(0.0, s - best[0]), False, 0.0, 'layover')

def hungarian(cost):
    """Minimum-cost assignment of every row to a distinct column (rows <= columns). Returns the column of each row."""
    n, m = len(cost), len(cost[0])
    INF = float('inf')
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i; j0 = 0
        minv = [INF] * (m + 1); used = [False] * (m + 1)
        while True:
            used[j0] = True; i0 = p[j0]; delta = INF; j1 = 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]: minv[j] = cur; way[j] = j0
                    if minv[j] < delta: delta = minv[j]; j1 = j
            for j in range(m + 1):
                if used[j]: u[p[j]] += delta; v[j] -= delta
                else: minv[j] -= delta
            j0 = j1
            if p[j0] == 0: break
        while True:
            j1 = way[j0]; p[j0] = p[j1]; j0 = j1
            if j0 == 0: break
    res = [0] * n
    for j in range(1, m + 1):
        if p[j]: res[p[j] - 1] = j - 1
    return res

def replay(path):
    rows = [json.loads(l) for l in open(path)]
    rows.sort(key=lambda r: (r['poll'], r['pos_time']))
    tk = Tracker()
    polls = {}
    for r in rows: polls.setdefault(r['poll'], []).append(r)
    stats = []
    for poll, rs in polls.items():
        t_poll = datetime.fromisoformat(poll).timestamp()
        obs = [dict(line=r['line'], tray=r['tray'], lat=r['lat'], lon=r['lon'], spd=r['spd'] or 0,
                    t=datetime.fromisoformat(r['pos_time']).replace(tzinfo=R.TZ).timestamp()) for r in rs]
        tk.associate(obs, t_poll)
        a = tk.assignment()
        active = [t for t in tk.tracks if t_poll - t.last[0] <= 90]
        stats.append((poll, len(active), sum(1 for t in active if t.id in a), sum(1 for t in active if t.id in a and a[t.id][2])))
    return tk, stats

if __name__ == '__main__':
    tk, stats = replay(sys.argv[1])
    print('poll  active matched anchored  (every 10th)')
    for s in stats[::10]: print(*s)
    last = stats[-1]
    print(f'last poll: {last[2]} of {last[1]} active buses matched, {last[3]} of them anchored')
    a = tk.assignment()
    print(f'\ntracks {len(tk.tracks)}')
    for tr in sorted(tk.tracks, key=lambda t: (t.line, t.pts[0][0])):
        if len(tr.pts) < 5: continue
        info = a.get(tr.id)
        delays = [l[2] for l in tr.log]
        step = max((abs(b[2] - c[2]) / max(1, b[0] - c[0]) for c, b in zip(tr.log, tr.log[1:])), default=0)
        print(f"L{tr.line[-2:]} fixes {len(tr.pts):3} span {int(tr.pts[-1][0]-tr.pts[0][0]):4}s "
              + (f"trip {info[0].split('_',2)[1]}_{info[0].split('_')[2]} delay {int(info[1]):+5d}s anchored {info[2]} margin {info[3]:.1f} max|d delay/dt| {step:.2f}" if info else 'unmatched'))
