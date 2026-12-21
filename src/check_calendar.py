#!/usr/bin/env python3
"""Check a built zip against data/: on every date of the feed, every line runs exactly the services of the API timetable for
that date, less duplicates (services.trips_of; on holidays, when gtfs_parts/calendar/holidays.json applies, the timetable of a Sunday). Prints the days without
service by (line, weekday). Usage: check_calendar.py [feed.zip] (default out/gtfs.zip). Exit status 1 on any mismatch."""
import collections, csv, io, os, sys, zipfile
from datetime import date, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import services as SV, store
from home import HOME
path = sys.argv[1] if len(sys.argv) > 1 else f'{HOME}/out/gtfs.zip'
z = zipfile.ZipFile(path); rd = lambda n: list(csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8'))) if n in z.namelist() else []
cal = {r['service_id']: r for r in rd('calendar.txt')}
cd = {(r['service_id'], r['date']): r['exception_type'] for r in rd('calendar_dates.txt')}
DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
def active(s, ds, wd):
    e = cd.get((s, ds))
    if e: return e == '1'
    c = cal.get(s); return bool(c) and c['start_date'] <= ds <= c['end_date'] and c[DAYS[wd]] == '1'
by_service = collections.defaultdict(list)
for t in rd('trips.txt'): by_service[t['service_id']].append((t['route_id'], t['trip_id'].split('_')[2]))
fi = rd('feed_info.txt')[0]; iso = lambda s: f'{s[:4]}-{s[4:6]}-{s[6:]}'
start, end = iso(fi['feed_start_date']), iso(fi['feed_end_date'])
hol = SV.holidays(); eff = SV.effective(store.sigs(), start, end, hol)
sids = {}
def expected(l, s):
    if (l, s) not in sids: sids[(l, s)] = set(SV.trips_of(l, s))
    return sids[(l, s)]
bad, gaps, n = [], collections.Counter(), 0
d = date.fromisoformat(start)
while d.isoformat() <= end:
    ds = d.strftime('%Y%m%d'); got = collections.defaultdict(set)
    for s, ts in by_service.items():
        if active(s, ds, d.weekday()):
            for l, sid in ts: got[l].add(sid)
    for l in eff:
        n += 1; want = expected(l, eff[l].get(d.isoformat(), 'none'))
        if got[l] != want: bad.append((d.isoformat(), l, len(want - got[l]), len(got[l] - want)))
        if not want: gaps[(l[-2:], DAYS[d.weekday()][:3])] += 1
    d += timedelta(1)
print(f'{path}: {n} (date, line) pairs from {start} to {end}, holidays applied: {bool(hol.get("apply"))}')
print('days without service by (line, weekday):', dict(sorted(gaps.items())) or 'none')
print('(date, line) pairs that differ from the API timetable:', len(bad), bad[:5])
sys.exit(1 if bad else 0)
