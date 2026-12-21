"""GTFS service calendar from the per-date timetable signatures in data/.

A trip is one service id of the API on one line (its stops and times do not depend on the date). It runs on every date whose
timetable lists it (duplicates removed, see trips_of). Trips with the same set of dates share one GTFS service, so a timetable split such as "Monday to Friday,
plus a night service Wednesday to Friday" becomes two services without repeated trips. Each set of dates is written as weekday
flags (a weekday is on when the service runs on more than half of those weekdays in its date range) plus calendar_dates for
the dates that differ; a set with no such weekday is written as calendar_dates only.

Service ids name the weekdays (MON_FRI, SAT, SUN, WED_FRI, DATES), the date range when it is shorter than the feed
(MON_FRI_20270701_20270831, MON_FRI_TO_20271221, SAT_FROM_20270703), and a number when two sets would otherwise share a name (MON_FRI_2).

Holidays (gtfs_parts/calendar/holidays.json, used only when "apply" is true): every line runs its timetable of the Sunday
after the holiday (the Sunday before, past the horizon), so lines without Sunday service do not run.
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

def effective(sigs, start, end, hol=None):
    """line -> {date: sig} for start..end (ISO dates), with holidays mapped to a Sunday timetable when hol['apply']."""
    out = {l: {d: s for d, s in m.items() if start <= d <= end} for l, m in sigs.items()}
    if hol and hol.get('apply'):
        for h in hol['dates']:
            dh = date.fromisoformat(h)
            if not start <= h <= end or dh.weekday() == 6: continue
            after, before = (dh + timedelta(6 - dh.weekday())).isoformat(), (dh - timedelta(dh.weekday() + 1)).isoformat()
            for l, m in out.items():
                ref = after if after in sigs[l] else before
                m[h] = sigs[l].get(ref, 'none')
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
    eff = effective(sigs, start, end, hol)
    runs = collections.defaultdict(set)
    for l, m in eff.items():
        for d, s in m.items():
            if s == 'none': continue
            for sid in trips_of(l, s): runs[(l, sid)].add(date.fromisoformat(d))
    groups = collections.defaultdict(list)
    for k, ds in runs.items(): groups[frozenset(ds)].append(k)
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
