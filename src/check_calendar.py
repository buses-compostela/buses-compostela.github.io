#!/usr/bin/env python3
"""Calendar sanity check of a GTFS zip: for every date from the feed start to the feed end and every route, exactly one primary
timetable must be active (night extras are allowed on top). Reports gaps (no trips) and overlaps (two primaries).
Usage: check_calendar.py [feed.zip]   (default: out/gtfs.zip under the data folder)
Known gaps in the 2026 feed: lines 12, 31, 35, 38 have no Sunday service in the API."""
import sys, os, csv, io, zipfile, collections
from datetime import date, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
path = sys.argv[1] if len(sys.argv) > 1 else f'{HOME}/out/gtfs.zip'
z = zipfile.ZipFile(path); rd = lambda n: list(csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8'))) if n in z.namelist() else []
cal = {r['service_id']: r for r in rd('calendar.txt')}
cd = {(r['service_id'], r['date']): r['exception_type'] for r in rd('calendar_dates.txt')}
lines_of = collections.defaultdict(set)
for t in rd('trips.txt'): lines_of[t['service_id']].add(t['route_id'])
DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
EXTRA = {s for s in cal if s.endswith('EXTRA')}
def active(s, d):
    ds = d.strftime('%Y%m%d'); e = cd.get((s, ds))
    if e: return e == '1'
    c = cal[s]; return c['start_date'] <= ds <= c['end_date'] and c[DAYS[d.weekday()]] == '1'
fi = rd('feed_info.txt')[0]
d0 = date.fromisoformat('-'.join([fi['feed_start_date'][:4], fi['feed_start_date'][4:6], fi['feed_start_date'][6:]]))
d1 = date.fromisoformat('-'.join([fi['feed_end_date'][:4], fi['feed_end_date'][4:6], fi['feed_end_date'][6:]]))
routes = sorted({r['route_id'] for r in rd('routes.txt')})
gaps = collections.Counter(); overlaps = []; n = 0
d = d0
while d <= d1:
    for r in routes:
        prim = [s for s in cal if s not in EXTRA and r in lines_of[s] and active(s, d)]
        n += 1
        if not prim: gaps[(r[-2:], DAYS[d.weekday()])] += 1
        elif len(prim) > 1: overlaps.append((d.isoformat(), r[-2:], prim))
    d += timedelta(1)
print(f'{path}: {n} (date, route) pairs from {d0} to {d1}')
print('gaps by (line, weekday):', dict(gaps) or 'none')
print('overlapping primary timetables:', len(overlaps), overlaps[:3])
