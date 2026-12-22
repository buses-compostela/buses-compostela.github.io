"""Arrival prediction from measured stop-to-stop times.

A segment is a pair of consecutive stops, shared by every line that runs it. Its expected duration, at time now:

    hist  = (n * median of its past durations + k * prior) / (n + k)
    live  = n_r / (n_r + k_live) * mean of (duration - hist) over the n_r runs of the last `window` s
    T     = (hist + live) * city ** beta

prior is the mean of the timetable's time for the segment and a + b * length fitted on the history (only the latter when the
timetable puts both stops in one minute), and city is the ratio of
observed to expected time over all segments in the last `window` s (traffic everywhere). A bus on the road arrives at a stop after
the sum of T ahead of it; the published time is alpha times that plus (1 - alpha) times the timetable plus the current delay. A bus
waiting at its first stop leaves at max(departure + late, now + ready). Durations only come from fixes already received.

Model: add fixes with fix() in the order they arrive, ask times() for a trip. State is bounded: HISTORY durations per segment."""
import bisect, collections, json, math, statistics
from arrivals import Chainer, passes, ts

# Chosen on 2026-12-21 after 19:00 (bench.py tune); 2026-12-22 was held out.
P = dict(k=8, k_live=2, window=3600, beta=1.0, alpha=1.0, prior='mix', late=30, ready=45)
HISTORY = 300

class Model:
    def __init__(self, shapes, stops, params=None):
        self.stops, self.p = stops, dict(P, **(params or {}))
        self.chainer = Chainer(shapes)
        self.obs = collections.defaultdict(list)     # (stop a, stop b) -> [(end time, duration)], by end time
        self.med = {}
        self.recent = collections.deque()            # (end time, duration, expected then) over the last window
        self.fit = [0, 0.0, 0.0, 0.0, 0.0]           # n, sum x, sum y, sum xx, sum xy of (length, duration)
        self.a, self.b = 15.0, 0.15                  # prior s and s/m until there is data (about 24 km/h plus 15 s)

    def __getstate__(self):
        """Everything learned, without the feed's shapes and stops: attach() puts the current ones back."""
        d = dict(self.__dict__, stops=None)
        d['chainer'] = dict(self.chainer.__dict__, shapes=None)
        return d

    def __setstate__(self, d):
        ch = Chainer(None); ch.__dict__.update(d.pop('chainer'))
        self.__dict__.update(d, chainer=ch)

    def attach(self, shapes, stops):
        self.chainer.shapes, self.stops = shapes, stops
        self.p = dict(P)

    def fix(self, line, tray, t, lat, lon, spd_kmh):
        c, extended = self.chainer.add(line, tray, t, lat, lon, spd_kmh)
        if not extended: return
        S = self.stops.get((line, tray), [])
        for i, tp in passes(c[-2], c[-1], S):
            last, c.last = c.last, (i, tp)
            if last and last[0] == i - 1:
                self.observe((S[i - 1][0], S[i][0]), tp, tp - last[1], S[i][1] - S[i - 1][1])

    def observe(self, seg, t, dur, length):
        if not (0 < dur < 900 and length / dur < 25): return
        expected = self.duration(seg, length, None, t, city=False)
        v = self.obs[seg]
        bisect.insort(v, (t, dur))
        if len(v) > HISTORY: del v[0]
        self.med.pop(seg, None)
        self.recent.append((t, dur, expected))
        f = self.fit
        f[0] += 1; f[1] += length; f[2] += dur; f[3] += length * length; f[4] += length * dur
        if f[0] >= 200 and f[0] % 50 == 0:
            den = f[0] * f[3] - f[1] ** 2
            if den > 0:
                self.b = max(0.05, (f[0] * f[4] - f[1] * f[2]) / den)
                self.a = max(0.0, (f[2] - self.b * f[1]) / f[0])

    def duration(self, seg, length, sched, now, city=True):
        p = self.p
        prior = self.a + self.b * length
        # the timetable is in whole minutes: two stops in one minute are 0 s apart there, which says nothing
        if p['prior'] == 'sched' and sched: prior = sched
        elif p['prior'] == 'mix' and sched: prior = (prior + sched) / 2
        v = self.obs.get(seg)
        hist, live = prior, 0.0
        if v:
            med = self.med.get(seg)
            if med is None: med = self.med[seg] = statistics.median(d for _, d in v)
            hist = (len(v) * med + p['k'] * prior) / (len(v) + p['k'])
            r = []
            for t, d in reversed(v):
                if now - t > p['window']: break
                r.append(max(-hist, min(2 * hist, d - hist)))
            if r and p['k_live'] is not None: live = sum(r) / (len(r) + p['k_live'])
        T = max(3.0, hist + live)
        return T * self.city(now) ** p['beta'] if city and p['beta'] else T

    def city(self, now):
        q = self.recent
        while q and now - q[0][0] > self.p['window']: q.popleft()
        if len(q) < 30: return 1.0
        if getattr(self, '_city_at', None) != (len(q), q[-1][0]):
            self._city_at = (len(q), q[-1][0])
            self._city = min(1.4, max(0.7, sum(d for _, d, _ in q) / max(1.0, sum(e for _, _, e in q))))
        return self._city

    def times(self, stops, progress, sched, prog, t_fix, midnight, delay, waiting, now):
        """Predicted POSIX time at each stop from index nxt on. stops: ids; progress: m along the shape; sched: timetable seconds
        after midnight; prog: the bus's progress at t_fix; delay: the tracker's delay. Returns (nxt, [times])."""
        p = self.p
        waiting = waiting or prog < progress[0] + 40
        nxt = 0 if waiting else next((i for i, m in enumerate(progress) if m >= prog - 30), len(progress) - 1)
        out = []
        if waiting:
            t = max(midnight + sched[0] + p['late'], now + p['ready'])
            out.append(t)
            for i in range(1, len(stops)):
                t += self.duration((stops[i - 1], stops[i]), progress[i] - progress[i - 1], sched[i] - sched[i - 1], now)
                out.append(t)
            start, base = 1, out[0] - midnight - sched[0]      # delay carried down the line by the constant-delay estimate
        else:
            t = t_fix
            for i in range(nxt, len(stops)):
                if i:
                    length = progress[i] - progress[i - 1]
                    share = 1.0 if i > nxt else max(0.0, min(1.0, (progress[i] - prog) / length)) if length > 0 else 0.0
                    t += share * self.duration((stops[i - 1], stops[i]), length, sched[i] - sched[i - 1], now)
                out.append(t)
            start, base = 0, delay
        a = p['alpha']
        for j in range(start, len(out)):
            i = nxt + j
            out[j] = a * out[j] + (1 - a) * (midnight + sched[i] + base)
        for j in range(1, len(out)): out[j] = max(out[j], out[j - 1])
        return nxt, out

    def load(self, rows):
        """Recorded fixes of earlier days (dicts as in rec/vehicles-*.jsonl), in file order."""
        seen = set()
        for r in rows:
            k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in seen: continue
            seen.add(k)
            self.fix(r['line'], r['tray'], ts(r['pos_time']), r['lat'], r['lon'], r['spd'])
        self.recent.clear()
