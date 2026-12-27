#!/usr/bin/env python3
"""Stateful trip tracker for Santiago urban buses.

Follows each bus over time and keeps, per bus, a running cost for every candidate trip of its line.
Evidence per position fix:
- distance to the trip's stop polyline (or its shape, when shapes exist),
- delay plausibility (buses are rarely early; late up to a few minutes),
- smooth delay change between fixes,
- progress along the trip does not run backward,
- the trayecto the API reports: other trayectos are not considered,
- how late the bus left the first stop: a cost fixed at departure.
The other costs decay (factor 0.9 per fix). A bus parked away from its route holds no trip it would be on the road for (fits()).
The API has no vehicle id: associate() joins positions into buses, by their movement along the route.
Usage as a replay:  venv/bin/python tracker.py rec/vehicles-YYYY-MM-DD.jsonl
"""
import json, math, os, sys
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gtfs as R, shapes as SH
from gtfs import trip_prog, sched_at
from shapes import xy

LOOP_BAND = 1500   # meters at either end of a loop shape searched for the two readings (start of lap, end of lap)
START_M = 100      # m into the trip: up to here the bus has not left
START_SD, START_CAP = 300, 4.0   # s late at departure that cost 1, and the most a late start can cost
OTHER_ROUTE = 300  # m added to the distance between a bus and a fix that reports another trayecto
FALLBACK = (-600, 3600)          # for a bus nothing else fits: s before a trip's departure it can have left, and s late it can run
LATE0 = 1500   # seconds late before the delay prior starts to penalize (heavy traffic in the center on 2026-12-21)
STILL, PARKED, OFF_ROUTE = 100, 300, 150   # a bus that stays within STILL m for PARKED s, over OFF_ROUTE m from its route, is parked
VMAX = 25          # m/s along the route, as in arrivals.py
ASTRAY = 3         # moving positions in a row that say whether a bus drives the trayecto it reports or another one of its line
ON_TIME = (-300, 900)            # s of delay at which a bus on another trayecto than it reports can take a free trip of that one
ARRIVED, SKIPPED = 300, 1000     # m before the end of a route that count as its end; m of its next route a bus can have skipped there
TERMINAL = 200       # m around a trip's first stop, straight
SOON = 60            # s: a bus there this much before the departure has not left, wherever its position projects on the shape
HEADING = 45       # degrees between a moving bus's heading and its route: under it for 97% of the positions the truth chains
def plausible(h):
    """Limits on the delay of an accepted trip: at most 5 min early (15 min while waiting at the first stop) and 40 min late. They
    do not apply to the trip a bus was seen leaving on (Track.left): on an empty road at night a bus gains 14 min in a lap, and of
    the buses seen leaving, those 5 to 10 min early had the right trip 64% of the time, those over 10 min early 4% (2026-12-22 to -24)."""
    return not h.done and (-900 if h.prog < 150 else -300) <= h.delay <= 2400

class Hyp:
    __slots__ = ('start', 'cost', 'delay', 'prog', 'anchored', 't', 'done')
    def __init__(s, cost, delay, prog, t): s.start, s.cost, s.delay, s.prog, s.anchored, s.t, s.done = 0.0, cost, delay, prog, False, t, False
    @property
    def total(s): return s.cost + s.start

class Track:
    _n = 0
    hdg = None       # last reported heading, degrees
    still = None     # (t, x, y) of the first position of its standstill: every position since is within STILL m of it
    far = None       # (last position, trayectos of its candidate trips, is it over OFF_ROUTE m from all of them), for Tracker.parked
    on = None        # (trayecto, progress m) of the last position, when the bus can be on that route there (Tracker.passes)
    placed = None    # {trayecto: time of its last place on it}
    waits = None     # the trip published for it while it stood at that trip's first stop
    lab = None       # the trayecto it reported last
    miss = hits = 0  # moving positions in a row off, and on, that trayecto
    astray = False   # it drives another trayecto than it reports (Tracker.stray)
    on_others = {}   # {other trayecto of its line: moving positions in a row on it}
    others = frozenset()     # its candidate trips of those
    path = math.inf  # m driven since it was last at the end of a route
    left = None      # the trip it left the first stop on (Tracker.assignment): no delay limit applies to it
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
    def __init__(self):
        self.tracks = []
        self.cand_cache = {}

    def candidates(self, line, d):
        k = (line, d.date())
        if k not in self.cand_cache:
            self.cand_cache[k] = [(tid, R.TRIPS[tid]['service_id']) for (ln, _), ts in R.INDEX.items() if ln == line for tid in ts
                                  if R.active(R.TRIPS[tid]['service_id'], d)]
        return [t for t, _ in self.cand_cache[k]]

    def associate(self, obs, t_poll):
        """obs: list of dicts with line, tray, t, lat, lon, spd. The API has no vehicle id. A position continues the track whose bus
        would be there by now, going on along its route at the reported speeds (arrivals.Chainer chains the truth the same way).
        Any other position goes to the track with the nearest last position within a gate, as all did until 2026-12-27: then a bus
        took the positions of another one of its line where two met, about 1,000 times a day, and each time lost its trip history."""
        pairs = []
        for oi, o in enumerate(obs):
            x, y = xy(o['lat'], o['lon'])
            vis = self.passes(o, o['tray'], x, y) if SH.shape(o['tray']) is not None else []
            for tr in self.tracks:
                if tr.line != o['line'] or t_poll - tr.last[0] > 420: continue
                dt = o['t'] - tr.last[0]
                if dt <= 0: continue
                c = self.along(o['tray'], vis, tr.on[1], dt, (tr.last[3] + o['spd']) / 7.2) if vis and tr.on and tr.on[0] == o['tray'] else None
                if c is not None: pairs.append((0, c[0], oi, tr)); continue
                d = math.hypot(*[a - b for a, b in zip((x, y), xy(tr.last[1], tr.last[2]))])
                gate = 120 + (max(o['spd'], tr.last[3]) / 3.6) * dt * 1.5
                if d <= gate: pairs.append((1, d + (OTHER_ROUTE if tr.tray != o['tray'] else 0), oi, tr))
        pairs.sort(key=lambda p: p[:2])
        assigned = {}
        taken = set()
        for _, _, oi, tr in pairs:
            if oi in assigned or tr.id in taken: continue
            assigned[oi] = tr; taken.add(tr.id)
        for oi, o in enumerate(obs):
            if oi in assigned:
                tr = assigned[oi]; tr.tray = o['tray']; tr.hdg = o.get('hdg'); tr.pts.append((o['t'], o['lat'], o['lon'], o['spd']))
                self.step(tr, o)
            else:
                tr = Track(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd']); self.tracks.append(tr); tr.hdg = o.get('hdg')
                self.step(tr, o)
        self.tracks = [t for t in self.tracks if t_poll - t.last[0] <= 900]

    @staticmethod
    def passes(o, tray, x, y):
        """Where the bus can be on the trayecto: the places where its shape passes within OFF_ROUTE m ([(m away, progress m, segment)],
        shapes.visits), and for a moving bus only those that run the way it is heading. A bus driving to the start of its next route
        reports that trayecto from the other side of the street; a moving bus's heading is 2 degrees from its route (median), under
        45 for 97%, and 0 when it stands."""
        vis = SH.visits(tray, x, y, OFF_ROUTE)
        if o['spd'] and o.get('hdg') is not None: vis = [p for p in vis if abs((o['hdg'] - SH.bearing(tray, p[2]) + 180) % 360 - 180) <= HEADING]
        return vis

    @staticmethod
    def along(tray, vis, m0, dt, v):
        """Of the places a position can be on the trayecto (vis, from passes()), the one a bus at progress m0 would be at after dt s at
        v m/s: (m between the position and the point m0 + v * dt of the route, over the uncertainty after that time; the place). None
        when the bus can be at none: over 150 m back, or faster than VMAX. On a loop the route goes on into the next lap."""
        reach = VMAX * dt + 150; L = SH.length(tray) if SH.is_loop(tray) else None; best = None
        for p in vis:
            dm = p[1] - m0
            if L and dm < -150: dm += L
            if -150 <= dm <= reach:
                c = math.hypot(dm - v * dt, p[0]) / (50 + 3 * dt)
                if best is None or c < best[0]: best = (c, p)
        return best

    @staticmethod
    def proj(tr, tray, x, y, o):
        """Where the position is on the trayecto: (m from its shape, progress m). A shape can pass a place several times: a loop, a
        street used in both directions. Of the places the bus can be at (passes()), the one it can have reached from its last place
        is taken (arrivals.Chainer places the truth the same way), else the nearest. With none, off the route or driving against it:
        the closest point of the shape, searched near the last place first."""
        vis = Tracker.passes(o, tray, x, y); last = tr.lastprog.get(tray); at = (tr.placed or {}).get(tray)
        if vis:
            b = Tracker.along(tray, vis, last, max(1.0, o['t'] - at[0]), (at[1] + o['spd']) / 7.2) if at else None
            b = b[1] if b else min(vis)
        elif last is None: b = SH.nearest(tray, x, y)
        else:
            dt = max(1.0, o['t'] - tr.pts[-2][0]) if len(tr.pts) > 1 else 30.0
            b = SH.nearest(tray, x, y, lo=max(0.0, last - 300), hi=last + max(1500.0, o['spd'] / 3.6 * dt * 3))
            g = SH.nearest(tray, x, y)
            if b is None or g[0] < b[0] - 50: b = g
        tr.lastprog[tray] = b[1]
        if tr.placed is None: tr.placed = {}
        tr.placed[tray] = (o['t'], o['spd'])
        if tray == o['tray']: tr.on = (tray, b[1]) if vis else None
        return b[0], b[1]

    def stray(self, tr, o, x, y, cands):
        """Does the bus drive the trayecto it reports? 2.7 to 4.4% of the moving bus-minutes fit only another one of the line (2026-12-22 to
        -26). About half of that time is trips in service: a driver keeps the label of the way out for the way back, or a new driver on the way
        already sets the next trayecto. Such a bus can take a free trip of the trayecto it drives (_strays()): tr.others. The others
        drive to the start of their next trip."""
        shape = SH.shape(o['tray'])
        if tr.lab != o['tray']:
            e = getattr(self, '_pub', {}).get(tr.id); h = tr.hyp.get(e[0]) if e else None
            if h and h.prog >= trip_prog(e[0])[0][-2]: tr.path = 0.0       # the label changes by itself just before the last stop
            tr.lab = o['tray']; tr.miss = tr.hits = 0; tr.astray = False
        if len(tr.pts) > 1: tr.path += math.hypot(*[a - b for a, b in zip((x, y), xy(*tr.pts[-2][1:3]))])
        for t in {o['tray'], *(c.split('_')[1] for c in tr.others)}:
            if SH.shape(t) is not None and any(p[1] >= SH.length(t) - ARRIVED for p in self.passes(o, t, x, y)): tr.path = 0.0
        if o['spd']:
            on = shape is None or bool(self.passes(o, o['tray'], x, y))
            tr.miss, tr.hits = (0, tr.hits + 1) if on else (tr.miss + 1, 0)
            if tr.miss >= ASTRAY: tr.astray = True
            elif tr.hits >= ASTRAY: tr.astray = False
            tr.on_others = {t: tr.on_others.get(t, 0) + 1 for t in {c.split('_')[1] for c in cands} - {o['tray']} if self.passes(o, t, x, y)}
            if tr.astray and shape and math.dist((x, y), xy(*shape[0][0])) < OFF_ROUTE: tr.astray = False; tr.miss = 0       # at its start
        own = any(c.split('_')[1] == o['tray'] for c in cands)             # else step() takes every trip of the line anyway
        tr.others = frozenset(c for c in cands if tr.on_others.get(c.split('_')[1], 0) >= ASTRAY or c in tr.hyp and c in tr.others) if tr.astray and own else frozenset()

    def step(self, tr, o):
        s, d = seconds_of_day(o['t'])
        x, y = xy(o['lat'], o['lon'])
        if tr.still is None or math.hypot(x - tr.still[1], y - tr.still[2]) > STILL: tr.still = (o['t'], x, y)
        seen = set(); projs = {}; tr.on = None
        if SH.shape(o['tray']) is not None: projs[o['tray']] = self.proj(tr, o['tray'], x, y, o)
        n_prev = len(tr.pts) - 1
        best_prior = min((h.cost for h in tr.hyp.values()), default=0.0)
        cands = self.candidates(tr.line, d); own = [t for t in cands if t.split('_')[1] == o['tray']]
        self.stray(tr, o, x, y, cands)
        for tid in [*(own or cands), *tr.others]:       # the API names the trayecto: another one only if this has no trips today, or stray()
            seq = R.ST[tid]; left = tid == tr.left
            if not (seq[0][1] - 1500 <= s <= seq[-1][1] + 1500 or left and s > seq[0][1]): continue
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
            if not SH.is_loop(tray) and s < seq[0][1] - SOON and math.hypot(*[a - b for a, b in zip((x, y), xy(*R.STOPS[seq[0][0]]))]) < TERMINAL: opts = [(dist0, 0.0)]
            h = tr.hyp.get(tid)
            if h is not None and h.done:
                seen.add(tid); continue
            pick = None
            for dist, prog in opts:
                sched, total = sched_at(tid, prog)
                delay = s - sched
                c = min(25.0, (dist / 120.0) ** 2)
                lo = -900 if prog < 150 else -60
                if delay < lo and not left: c += min(25.0, ((lo - delay) / 120.0) ** 2)      # how early or late a bus runs says nothing
                if delay > LATE0 and not left: c += min(25.0, ((delay - LATE0) / 450.0) ** 2)    # against the trip it was seen leaving on
                if h is not None:
                    dt = max(1.0, o['t'] - h.t)
                    c += min(25.0, ((delay - h.delay) / (30.0 + 0.4 * dt)) ** 2)
                    if prog < h.prog - 150 and total > 0: c += 8.0
                if pick is None or c < pick[0]: pick = (c, delay, prog, dist)
            c, delay, prog, dist = pick
            if h is not None and SH.is_loop(tray) and h.prog > SH.length(tray) - LOOP_BAND and prog < 0.2 * SH.length(tray):
                h.done = True          # the lap is over and the bus has wrapped to the start: this trip is finished
                seen.add(tid); continue
            if h is None: h = Hyp(max(best_prior + (1.0 if n_prev >= 3 else 0.0) + 0.1 * c, c), delay, prog, o['t'])     # its only evidence so far: at full weight
            else: h.cost = 0.9 * h.cost + 0.1 * c
            # Buses leave close to the timetable, whatever happens later. This cost is fixed at departure and does not fade.
            if prog < START_M: h.start = min(START_CAP, (max(0.0, delay - 60) / START_SD) ** 2 + (max(0.0, -delay - 600) / 600) ** 2)
            elif tid not in tr.hyp: h.start = min(START_CAP, ((delay - 60) / (3 * START_SD)) ** 2)     # first seen on the road
            if prog < 250 and -300 <= delay <= LATE0 and dist < 150:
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
        r = sorted((kv for kv in tr.hyp.items() if not kv[1].done), key=lambda kv: kv[1].total)
        if not r: return None
        margin = (r[1][1].total - r[0][1].total) if len(r) > 1 else 99.0
        return r[0][0], r[0][1], margin

    UNMATCHED_COST = 9.0   # cost of leaving a bus without a trip; trips above this cost are not assigned in the first pass

    def assignment(self):
        """Bus-to-trip assignment, one bus per trip. Returns {track id: (trip, delay, anchored, margin, status)}: optimal per line,
        then relaxed delay limits for leftover buses, buses waiting linked to their next departure, and a fallback."""
        self.idle = {tr.id for tr in self.tracks if self.parked(tr)}
        for tr in self.tracks:         # the trip a bus left on counts until it arrives, leaves that route, or stops fitting
            h = tr.hyp.get(tr.left) if tr.left else None
            if (h is None or h.done or h.total > self.UNMATCHED_COST or tr.tray != tr.left.split('_')[1] or not self.fits(tr, h)
                    or h.prog >= trip_prog(tr.left)[0][-1] - START_M): tr.left = None
        out = self._hungarian(); self._relaxed(out)
        strays = self._strays(out)
        if strays: out = {**self._hungarian(strays), **strays}; self._relaxed(out)
        self._layover(out)
        self._fallback(out)
        pub = self._debounce(out)
        for tr in self.tracks:
            e = pub.get(tr.id); h = tr.hyp.get(e[0]) if e else None
            if e and e[4] == 'layover' or h and h.prog <= START_M: tr.waits = e[0]
            elif h and tr.waits == e[0] and h.anchored and e[4] != 'fallback' and tr.left is None: tr.left = e[0]
        return pub

    idle = frozenset()   # ids of the parked buses, set by assignment()

    @staticmethod
    def parked(tr):
        """A bus standing away from the route of every trip it could be on: in a depot, out of service, or on a break before its
        next departure. A bus on a diversion moves."""
        if not tr.hyp or tr.still is None or tr.last[0] - tr.still[0] < PARKED: return False
        trays = frozenset(tid.split('_')[1] for tid in tr.hyp)
        if tr.far is None or tr.far[:2] != (tr.last, trays):       # once per position, not per poll
            x, y = xy(*tr.last[1:3]); tr.far = (tr.last, trays, all(SH.nearest(t, x, y)[0] > OFF_ROUTE for t in trays))
        return tr.far[2]

    def fits(self, tr, h):
        """May the bus hold the trip? A parked bus only one it has not left on: the nearest place on the route says nothing about a
        bus that is not driving it. Buses parked 340 to 720 m from line 1 held its trips, 3 km along, for 2.6 to 3.4 h on each of
        2026-12-22, -23, -24 and -26. A bus waiting off the route near its start keeps its trip, and with it the trip's delay."""
        return h.prog < START_M or tr.id not in self.idle

    DEBOUNCE = 3   # polls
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
                e2 = out.get(drop); res[drop] = e2 if e2 and e2[0] not in held else None
                held[e[0]] = keep
                if res[drop]: held[e2[0]] = drop
            else: held[e[0]] = k
        self._pub = {k: e for k, e in res.items() if e}
        return dict(self._pub)

    def _entry(self, tr, tid, status='running'):
        h = tr.hyp[tid]
        b = self.best(tr)
        return (tid, h.delay, h.anchored, b[2] if b else 0.0, status)

    def _strays(self, out):
        """{bus: entry} for the buses that drive another trayecto than they report: a trip of that one that nobody holds and that they run
        on time. A bus that has just ended a route and joins the other one far along is on its way to its next start."""
        res = {}
        for tr in self.tracks:
            if not tr.others: continue
            taken = {e[0] for k, e in [*out.items(), *res.items()] if k != tr.id}; held = getattr(self, '_pub', {}).get(tr.id)
            v = [(h.total, tid) for tid, h in tr.hyp.items() if tid in tr.others and tid not in taken and not h.done and h.total <= self.UNMATCHED_COST
                 and START_M < h.prog < trip_prog(tid)[0][-1] - START_M and self.fits(tr, h)
                 and (held and held[0] == tid and plausible(h) or ON_TIME[0] <= h.delay <= ON_TIME[1] and h.prog <= tr.path + SKIPPED)]
            if v: res[tr.id] = self._entry(tr, min(v)[1])
        return res

    def _hungarian(self, skip=()):
        out, by_line, U = {}, {}, self.UNMATCHED_COST
        gone = {e[0] for e in skip.values()} if skip else ()       # the trips _strays() gave away
        ok = lambda tr, tid, h: tid not in tr.others and tid not in gone and (plausible(h) or tid == tr.left) and self.fits(tr, h)
        for tr in self.tracks:
            if tr.hyp and tr.id not in skip: by_line.setdefault(tr.line, []).append(tr)
        for line, trs in by_line.items():
            trips = sorted({tid for tr in trs for tid, h in tr.hyp.items() if ok(tr, tid, h) and h.total <= U})
            if not trips: continue
            col = {t: j for j, t in enumerate(trips)}
            n, m = len(trs), len(trips) + len(trs)
            cost = [[1e6] * m for _ in range(n)]
            for i, tr in enumerate(trs):
                for tid, h in tr.hyp.items():
                    if tid in col and ok(tr, tid, h): cost[i][col[tid]] = h.total     # plausible for this bus, not only for another
                cost[i][len(trips) + i] = U
            for i, j in enumerate(hungarian(cost)):
                if j < len(trips): out[trs[i].id] = self._entry(trs[i], trips[j])
        return out

    def _relaxed(self, out):
        """Leftover buses: allow up to 60 min late (heavy traffic) and a higher cost, among trips nobody holds."""
        taken = {e[0] for e in out.values()}
        for tr in sorted(self.tracks, key=lambda t: t.id):
            if tr.id in out or not tr.hyp: continue
            for tid, h in sorted(tr.hyp.items(), key=lambda kv: kv[1].total):
                if tid in taken or tid in tr.others or h.done or h.total > self.UNMATCHED_COST + 3.0 or not self.fits(tr, h): continue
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

    def _fallback(self, out):
        """A bus on the road that nothing fits still gets a trip: the free one of its trayecto it is closest to in time, of those it
        can have left on (no more than 10 min before their departure) and is under an hour late for."""
        taken = {e[0] for e in out.values()}
        for tr in self.tracks:
            m = tr.lastprog.get(tr.tray)
            if tr.id in out or m is None: continue
            t = tr.last[0]; s, d = seconds_of_day(t); best = None
            if not START_M < m < SH.length(tr.tray) - 300: continue
            if SH.nearest(tr.tray, *xy(*tr.last[1:3]))[0] > 150: continue
            for tid in self.candidates(tr.line, d):
                if tid in taken or tid.split('_')[1] != tr.tray or (tid in tr.hyp and tr.hyp[tid].done): continue
                delay = s - sched_at(tid, m)[0]       # how early it runs has no limit, only how early it can have left
                if FALLBACK[0] <= s - R.ST[tid][0][1] and delay <= FALLBACK[1] and (best is None or abs(delay) < abs(best[1])): best = (tid, delay)
            if best: taken.add(best[0]); out[tr.id] = (*best, False, 0.0, 'fallback')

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
