"""Arrival prediction from measured stop-to-stop times.

A segment is a pair of consecutive stops, shared by every line that runs it. Its expected duration, at time now:

    hist  = (n * median of its past durations + k * prior) / (n + k) * hour
    live  = n_r / (n_r + k_live) * mean of (duration - hist) over the n_r runs of the last `window` s
            * exp(-(s until the bus gets there) / window)
    T     = (hist + live) * city ** beta

prior is the mean of the timetable's time for the segment and a + b * length fitted on the history (only the latter when the
timetable puts both stops in one minute), and city is the ratio of
observed to expected time over all segments in the last `window` s (traffic everywhere). hour is the usual ratio at that time of day,
from earlier days of the same kind (Monday to Friday, Saturday, Sunday and holidays), 1 without any: see Model.hour(). At 06:50 buses take 20% less
time than usual, and before the first runs of the day nothing else says so. A bus on the road arrives at a stop after
the sum of T ahead of it; the published time is alpha times that plus (1 - alpha) times the timetable plus the current delay. A bus
waiting at its first stop leaves at max(departure + late, now + ready). Durations only come from fixes already received.
The deviations of two runs of a segment correlate by 0.13 to 0.15 when they are 15 min apart (weekdays), 0.07 to 0.10 at an hour, and 0 at two to
three hours (2026-12-22 to -26), so a bus that gets there in 40 min keeps half of the live correction.
soonest() gives the earliest a bus can be at each stop: every segment in the 25% quantile of its durations (a late bus takes less
than the median: line 9's bus left 5.5 min late on 2026-12-22 and arrived on time, in 24 min for the usual 27 to 31).

Model: add fixes with fix() in the order they arrive, ask times() for a trip. State is bounded: HISTORY durations per segment."""
import bisect, collections, json, math, os, statistics
from datetime import datetime
from arrivals import TZ, Chainer, passes, ts

# Chosen on 2026-12-21 after 19:00 (bench.py tune); 2026-12-22 was held out. hour: added on 2026-12-23 at 12:12, 8 like k, not tuned.
P = dict(k=8, k_live=2, window=3600, beta=1.0, alpha=1.0, prior='mix', late=30, ready=45, hour=8, pace=(0.2, 0.3))
# pace: a bus that took x times the expected time on its last segments takes 1 + 0.2 * (x - 1) times the expected time on the stops
# ahead, for x within 0.3 of 1 (fitted on the rides of 2026-12-22 to -25; None: off)
HISTORY = 300
SLOT = 1800          # s, for the time of day

def holidays():
    """Dates of gtfs_parts/calendar/holidays.json; on the server the file is next to the code."""
    here = os.path.dirname(os.path.abspath(__file__))
    for f in (f'{here}/holidays.json', f'{here}/../gtfs_parts/calendar/holidays.json'):
        if os.path.exists(f):
            with open(f, encoding='utf-8') as fh: return set(json.load(fh)['dates'])
    return set()

HOLIDAYS = holidays()
def kind(d): return 2 if d.date().isoformat() in HOLIDAYS else max(0, d.weekday() - 4)      # 0 Monday to Friday, 1 Saturday, 2 Sunday or holiday

class Model:
    def __init__(self, stops, params=None):
        self.stops, self.p = stops, dict(P, **(params or {}))      # stops: arrivals.route_stops()
        self.chainer = Chainer()
        self.obs = collections.defaultdict(list)     # (stop a, stop b) -> [(end time, duration)], by end time
        self.med = {}
        self.recent = collections.deque()            # (end time, duration, expected then) over the last window
        self.fit = [0, 0.0, 0.0, 0.0, 0.0]           # n, sum x, sum y, sum xx, sum xy of (length, duration)
        self.a, self.b = 15.0, 0.15                  # prior s and s/m until there is data (about 24 km/h plus 15 s)
        self.ran = {}                                # the trips buses have been on today (forecast.finished)

    def __getstate__(self):
        """Everything learned, without the feed's stops: attach() puts the current ones back."""
        return {k: v for k, v in dict(self.__dict__, stops=None).items() if k != 'usual'}      # usual is rebuilt from obs

    def attach(self, stops):
        self.stops = stops
        self.p = dict(P)

    def fix(self, line, tray, t, lat, lon, spd_kmh):
        c, extended = self.chainer.add(line, tray, t, lat, lon, spd_kmh)
        if not extended: return
        S = self.stops.get((line, tray), [])
        for i, tp in passes(c[-2], c[-1], S):
            last, c.last = c.last, (i, tp)
            if last and last[0] == i - 1:
                t0 = last[1]
                if i == 1:       # a wait just past the first stop is not running time: count from the end of the last standstill of 60 s
                    for k in range(len(c) - 2, 0, -1):
                        if c[k][0] <= t0: break
                        if not c[k][2] and any(c[k][0] - q[0] >= 60 and c[k][1] - q[1] < 30 for q in c[max(0, k - 20):k]): t0 = c[k][0]; break
                seg, dur, length = (S[i - 1][0], S[i][0]), tp - t0, S[i][1] - S[i - 1][1]
                # the bus's own latest segments against what was expected of them; not the first one, where buses wait
                if i > 1 and 0 < dur < 900: c.runs = [*(getattr(c, 'runs', None) or ())[-4:], (dur, self.duration(seg, length, None, tp))]
                self.observe(seg, tp, dur, length)
            else: c.runs = None

    def observe(self, seg, t, dur, length):
        if not (0 < dur < 900 and length / dur < 25): return
        expected = self.duration(seg, length, None, t, city=False)
        v = self.obs[seg]
        bisect.insort(v, (t, dur))
        if len(v) > HISTORY: del v[0]
        self.med.pop(seg, None)
        if getattr(self, 'qk', None): self.qk.pop(seg, None)
        self.recent.append((t, dur, expected))
        f = self.fit
        f[0] += 1; f[1] += length; f[2] += dur; f[3] += length * length; f[4] += length * dur
        if f[0] >= 200 and f[0] % 50 == 0:
            den = f[0] * f[3] - f[1] ** 2
            if den > 0:
                self.b = max(0.05, (f[0] * f[4] - f[1] * f[2]) / den)
                self.a = max(0.0, (f[2] - self.b * f[1]) / f[0])

    def duration(self, seg, length, sched, now, city=True, at=None):
        """Expected at time now for a bus that runs the segment at time `at` (default now)."""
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
            r, here = [], hist * self.hour(seg, now, now)
            hist *= self.hour(seg, at or now, now)
            for t, d in reversed(v):
                if now - t > p['window']: break
                r.append(max(-here, min(2 * here, d - here)))
            if r and p['k_live'] is not None: live = sum(r) / (len(r) + p['k_live'])
            if at and at > now: live *= math.exp((now - at) / p['window'])      # what slows the runs of the last hour fades: see above
        T = max(3.0, hist + live)
        return T * self.city(now) ** p['beta'] if city and p['beta'] else T

    def hour(self, seg, at, now):
        """Usual time at the time of day of `at` over the usual time of the whole day: city-wide within an hour of it, and then the
        segment's own runs within an hour of it, which count as much as the city once there are p['hour'] of them."""
        k = self.p['hour']
        if k is None: return 1.0
        u = getattr(self, 'usual', None)
        if u is None or not u['from'] <= now < u['to']: u = self.usual = self.usual_day(now)
        slot = int(at // SLOT); v = u['ratio'].get((seg, slot))
        if v is not None: return v
        d = datetime.fromtimestamp(slot * SLOT, TZ); b = (d.hour * 3600 + d.minute * 60) // SLOT; n = 86400 // SLOT
        x = [u['city'].get((b + i) % n, (0, 0)) for i in (-1, 0, 1)]
        v = (sum(a for a, _ in x) / u['mean'] + 7200) / (sum(b for _, b in x) + 7200)      # 2 h of running time count as a ratio of 1
        med, runs = u['seg'].get(seg, (1, ())); mid = (b + .5) * SLOT
        near = [y for s, y in runs if abs((s - mid + 43200) % 86400 - 43200) <= 3600]
        if near: v = (len(near) * statistics.median(near) / med + k * v) / (len(near) + k)
        u['ratio'][(seg, slot)] = v
        return v

    def usual_day(self, now):
        """What hour() needs on the day of `now`, from the runs of earlier days of the same kind."""
        d = datetime.fromtimestamp(now, TZ).replace(hour=0, minute=0, second=0, microsecond=0); start = d.timestamp()
        same, city, segs = {}, collections.defaultdict(lambda: [0.0, 0.0]), {}
        for seg, v in self.obs.items():
            runs = []
            for t, x in v:
                if t >= start: break
                h = int(t // 3600)
                if h not in same: e = datetime.fromtimestamp(h * 3600, TZ); same[h] = e.hour * 3600 if kind(e) == kind(d) else None
                if same[h] is not None: runs.append((same[h] + t % 3600, x))
            if len(runs) < 8: continue
            med = statistics.median(x for _, x in runs); segs[seg] = (med, runs)
            for s, x in runs: c = city[int(s // SLOT)]; c[0] += min(x, 3 * med); c[1] += med
        return dict(city=city, seg=segs, ratio={}, mean=sum(a for a, _ in city.values()) / max(1.0, sum(b for _, b in city.values())) or 1.0,
                    **{'from': start, 'to': start + 86400})

    def pace(self, line, tray, t):
        """Own time over expected time on the last 3 to 5 segments of the bus whose latest position is of time t. None if not known."""
        for c in self.chainer.live.get((line, tray), ()):
            r = getattr(c, 'runs', None)
            if c[-1][0] == t and r and len(r) >= 3: return (sum(d for d, _ in r) + 30) / (sum(e for _, e in r) + 30)
        return None

    def city(self, now):
        q = self.recent
        while q and now - q[0][0] > self.p['window']: q.popleft()
        if len(q) < 30: return 1.0
        if getattr(self, '_city_at', None) != (len(q), q[-1][0]):
            self._city_at = (len(q), q[-1][0])
            self._city = min(1.4, max(0.7, sum(d for _, d, _ in q) / max(1.0, sum(e for _, _, e in q))))
        return self._city

    def times(self, stops, progress, sched, prog, t_fix, midnight, delay, waiting, now, ready=None, late=None, pace=None):
        """Predicted POSIX time at each stop from index nxt on. stops: ids; progress: m along the shape; sched: timetable seconds
        after midnight; prog: the bus's progress at t_fix; delay: the tracker's delay; ready:
        s until a waiting bus can leave, P['ready'] by default; late: s after the timetable it leaves, P['late'] by default. Returns (nxt, [times])."""
        p = self.p
        waiting = waiting or prog < progress[0] + 40
        nxt = 0 if waiting else next((i for i, m in enumerate(progress) if m >= prog - 30), len(progress) - 1)
        out = []
        if waiting:
            t = max(midnight + sched[0] + (p['late'] if late is None else late), now + (p['ready'] if ready is None else ready))
            out.append(t)
            for i in range(1, len(stops)):
                t += self.duration((stops[i - 1], stops[i]), progress[i] - progress[i - 1], sched[i] - sched[i - 1], now, at=t)
                out.append(t)
            start, base = 1, out[0] - midnight - sched[0]      # delay carried down the line by the constant-delay estimate
        else:
            t = t_fix
            for i in range(nxt, len(stops)):
                if i:
                    length = progress[i] - progress[i - 1]
                    share = 1.0 if i > nxt else max(0.0, min(1.0, (progress[i] - prog) / length)) if length > 0 else 0.0
                    t += share * self.duration((stops[i - 1], stops[i]), length, sched[i] - sched[i - 1], now, at=t)
                out.append(t)
            if pace is not None and p['pace']:
                g = 1 + p['pace'][0] * max(-p['pace'][1], min(p['pace'][1], pace - 1))
                out = [t_fix + (x - t_fix) * g for x in out]
            start, base = 0, delay
        a = p['alpha']
        for j in range(start, len(out)):
            i = nxt + j
            out[j] = a * out[j] + (1 - a) * (midnight + sched[i] + base)
        for j in range(1, len(out)): out[j] = max(out[j], out[j - 1])
        return nxt, out

    def quick(self, seg, q):
        """The q-quantile of the segment's durations over their median: how much less than usual a bus in a hurry takes. With
        under 20 runs, the median of that ratio over the other segments."""
        c = getattr(self, 'qk', None)
        if c is None: c = self.qk = {}
        r = c.get(seg, {}).get(q, 0)
        if r == 0:
            v = self.obs.get(seg)
            if v and len(v) >= 20: d = sorted(x for _, x in v); r = d[int(q * (len(d) - 1))] / statistics.median(d)
            else: r = None
            c.setdefault(seg, {})[q] = r
        if r is not None: return r
        g = getattr(self, 'qk_all', None)
        if g is None or g[0] != q or self.fit[0] - g[1] > 5000:
            rs = [x for x in (self.quick(s, q) for s, v in list(self.obs.items()) if len(v) >= 20) if x is not None]
            g = self.qk_all = (q, self.fit[0], statistics.median(rs) if rs else 0.8)
        return g[2]

    def soonest(self, stops, progress, sched, prog, t, now, q):
        """The earliest a bus at progress prog at time t can be at each stop from there on: every segment at the pace of quick()."""
        nxt = next((i for i, m in enumerate(progress) if m >= prog - 30), len(progress) - 1)
        out = []
        for i in range(nxt, len(stops)):
            if i:
                length = progress[i] - progress[i - 1]; seg = (stops[i - 1], stops[i])
                share = 1.0 if i > nxt else max(0.0, min(1.0, (progress[i] - prog) / length)) if length > 0 else 0.0
                t += share * self.duration(seg, length, sched[i] - sched[i - 1], now, at=t) * self.quick(seg, q)
            out.append(t)
        return out

    def load(self, rows):
        """Recorded fixes of earlier days (dicts as in rec/vehicles-*.jsonl), in file order."""
        seen = set()
        for r in rows:
            k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in seen: continue
            seen.add(k)
            self.fix(r['line'], r['tray'], ts(r['pos_time']), r['lat'], r['lon'], r['spd'])
        self.recent.clear()
