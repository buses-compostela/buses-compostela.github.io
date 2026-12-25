"""GTFS service calendar from the per-date timetable signatures in data/.

A trip is one service id of the API on one line (its stops and times do not depend on the date). It runs on every date whose
timetable lists it (duplicates removed, see trips_of), or the day after when it leaves after midnight (runs()). Trips with the same set of dates share one GTFS service, so a timetable split such as "Monday to Friday,
plus a night service Wednesday to Friday" becomes two services without repeated trips. Each set of dates is written as weekday
flags (a weekday is on when the service runs on more than half of those weekdays in its date range) plus calendar_dates for
the dates that differ; a set with no such weekday is written as calendar_dates only.

Service ids name the weekdays (MON_FRI, SAT, SUN, WED_FRI, DATES), the date range when it is shorter than the feed
(MON_FRI_20270701_20270831, MON_FRI_TO_20271221, SAT_FROM_20270703), and a number when two sets would otherwise share a name (MON_FRI_2).

Holidays (gtfs_parts/calendar/holidays.json, used only when "apply" is true): every line runs its timetable of the Sunday
after the holiday (the Sunday before, past the horizon), so lines without Sunday service do not run. "special" has the dates that
end early or start late.
"""
import collections, json, os, sys
from datetime import date, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import store
from home import HOME

DAYS = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']

def holidays():
    p = f'{HOME}/gtfs_parts/calendar/holidays.json'
    return json.load(open(p, encoding='utf-8')) if os.path.exists(p) else {'apply': False, 'dates': {}}

def is_night(start): return start < '05:30'

def runs(sigs, start, end, hol=None):
    """line -> {date: set of service ids that leave on it} for start..end (ISO dates). The API lists a departure after midnight under
    the evening before it: night buses listed Wednesday to Saturday run in the small hours of Thursday to Sunday (seen 2026-12-23 and
    -24). With hol['apply'], holidays run the timetable of a Sunday, with their own night buses, and hol['special'] cuts days short."""
    from build_gtfs import directions
    end = min(end, max(d for m in sigs.values() for d in m))
    on = bool(hol and hol.get('apply')); dates = hol['dates'] if on else {}; special = hol.get('special', {}) if on else {}
    dirs = directions(store.read('trayectos.json')) if special else {}
    out = {l: collections.defaultdict(set) for l in sigs}
    def add(l, day, sid):
        if start <= day <= end: out[l][day].add(sid)
    for l, m in sigs.items():
        info = {}
        for d, sig in m.items():
            dd = date.fromisoformat(d); after = (dd + timedelta(1)).isoformat()
            if not start <= after or d > end: continue
            by_day = sig
            if d in dates and dd.weekday() != 6:
                ref = (dd + timedelta(6 - dd.weekday())).isoformat()
                by_day = m[ref] if ref in m else m.get((dd - timedelta(dd.weekday() + 1)).isoformat(), 'none')
            sp = special.get(d, {})
            for which, night in ((by_day, False), (sig, True)):
                if which not in info:
                    kept = set(trips_of(l, which))
                    info[which] = [x for x in store.services_of(store.timetable(l, which)) if x[0] in kept] if kept else []
                for sid, tray, at in info[which]:
                    if is_night(at) != night: continue
                    if night:
                        if 'last' not in sp or at >= sp.get('night', {}).get(l, '99'): add(l, after, sid)
                        continue
                    way = dirs.get(tray, 0)
                    if l in sp.get('last', {}) and at > sp['last'][l][way] or l in sp.get('first', {}) and at < sp['first'][l][way]: continue
                    add(l, d, sid)
    return out

def encode(ds):
    """Weekday flags, first and last date, dates to add, dates to remove (all date objects) for a set of dates."""
    a, b = min(ds), max(ds)
    total, k = [0] * 7, [0] * 7
    d = a
    while d <= b: total[d.weekday()] += 1; d += timedelta(1)
    for d in ds: k[d.weekday()] += 1
    flags = [int(2 * k[w] > total[w]) for w in range(7)]
    add = sorted(d for d in ds if not flags[d.weekday()])
    rem, d = [], a
    while d <= b:
        if flags[d.weekday()] and d not in ds: rem.append(d)
        d += timedelta(1)
    return flags, a, b, add, rem

def label(flags):
    if not any(flags): return 'DATES'
    if all(flags): return 'DAILY'
    runs, w = [], 0
    while w < 7:
        if flags[w]:
            v = w
            while v + 1 < 7 and flags[v + 1]: v += 1
            runs.append(DAYS[w] if v == w else f'{DAYS[w]}_{DAYS[v]}'); w = v + 1
        else: w += 1
    return '_'.join(runs)

_trips = {}
def trips_of(line, sig):
    """Service ids of a timetable, without duplicates: when two services of the same trayecto have identical pass times, only the
    lowest id is kept. On line 1 the weekday timetable lists 7 such pairs (an id near 3000 next to an older id); on 2026-12-21
    one bus left at each of the 5 pairs recorded."""
    if (line, sig) not in _trips:
        if sig == 'none': _trips[(line, sig)] = []
        else:
            pts, seen, out = store.passtimes(line), {}, []
            for sid, tray, _ in sorted(store.services_of(store.timetable(line, sig)), key=lambda x: int(x[0])):
                k = (tray, json.dumps(pts.get(sid)))
                if pts.get(sid) is None or k not in seen: seen[k] = sid; out.append(sid)
            _trips[(line, sig)] = out
    return _trips[(line, sig)]

def generate(sigs, start, end, hol=None):
    """Returns (services, trip_service). services: list of dicts id, flags, start, end, add, remove (dates as YYYYMMDD);
    trip_service: (line, service id) -> GTFS service id."""
    on = collections.defaultdict(set)
    for l, m in runs(sigs, start, end, hol).items():
        for d, sids in m.items():
            for sid in sids: on[(l, sid)].add(date.fromisoformat(d))
    groups = collections.defaultdict(list)
    for k, ds in on.items(): groups[frozenset(ds)].append(k)
    f0, f1 = date.fromisoformat(start), max(max(ds) for ds in groups)
    named = collections.defaultdict(list)
    for ds in groups:
        flags, a, b, add, rem = encode(ds)
        early, late = (a - f0).days < 7, (f1 - b).days < 7
        name = label(flags) + ('' if early and late else f'_TO_{b:%Y%m%d}' if early else f'_FROM_{a:%Y%m%d}' if late else f'_{a:%Y%m%d}_{b:%Y%m%d}')
        named[name].append((-len(ds), sorted(ds), ds, (flags, a, b, add, rem)))
    services, trip_service = [], {}
    for name in sorted(named):
        for i, (_, _, ds, (flags, a, b, add, rem)) in enumerate(sorted(named[name], key=lambda x: x[:2])):
            sid = name if i == 0 else f'{name}_{i + 1}'
            services.append(dict(id=sid, flags=flags, start=f'{a:%Y%m%d}', end=f'{b:%Y%m%d}', add=[f'{d:%Y%m%d}' for d in add], remove=[f'{d:%Y%m%d}' for d in rem]))
            for k in groups[ds]: trip_service[k] = sid
    return services, trip_service
