#!/usr/bin/env python3
"""Compare the service of two GTFS zips date by date, irrespective of trip and service ids.
A trip is compared by route, shape, headsign, direction, and its stop times; the other files by their rows (feed_info excluded).
Usage: compare.py OLD NEW [--from YYYY-MM-DD] [--max-age DAYS]. Exit status 0 when both run the same service on every date
from --from (default: the later feed start) to the later feed end, 1 otherwise, and also 1 when OLD starts more than DAYS days
before NEW (so a published feed is renewed now and then even when nothing changed)."""
import argparse, collections, csv, io, sys, urllib.request, zipfile
from datetime import date, timedelta

DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
SAME = ['agency.txt', 'routes.txt', 'stops.txt', 'shapes.txt', 'transfers.txt', 'fare_attributes.txt', 'fare_rules.txt']

def load(src):
    raw = urllib.request.urlopen(src, timeout=60).read() if src.startswith('http') else open(src, 'rb').read()
    z = zipfile.ZipFile(io.BytesIO(raw))
    rd = lambda n: list(csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8'))) if n in z.namelist() else []
    st = collections.defaultdict(list)
    for r in rd('stop_times.txt'): st[r['trip_id']].append((int(r['stop_sequence']), r['stop_id'], r['arrival_time'], r['departure_time']))
    key = {t['trip_id']: (t['route_id'], t['shape_id'], t['trip_headsign'], t['direction_id'], tuple(x[1:] for x in sorted(st[t['trip_id']]))) for t in rd('trips.txt')}
    by_service = collections.defaultdict(list)
    for t in rd('trips.txt'): by_service[t['service_id']].append(key[t['trip_id']])
    cal = {r['service_id']: r for r in rd('calendar.txt')}
    cd = {(r['service_id'], r['date']): r['exception_type'] for r in rd('calendar_dates.txt')}
    def active(s, d):
        ds = d.strftime('%Y%m%d'); e = cd.get((s, ds))
        if e: return e == '1'
        c = cal.get(s); return bool(c) and c['start_date'] <= ds <= c['end_date'] and c[DAYS[d.weekday()]] == '1'
    fi = rd('feed_info.txt')[0]
    rows = {n: sorted(tuple(sorted(r.items())) for r in rd(n)) for n in SAME}
    return dict(by_service=by_service, active=active, rows=rows, start=fi['feed_start_date'], end=fi['feed_end_date'])

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('old'); ap.add_argument('new'); ap.add_argument('--from', dest='frm'); ap.add_argument('--max-age', type=int)
    a = ap.parse_args()
    A, B = load(a.old), load(a.new)
    iso = lambda s: date(int(s[:4]), int(s[4:6]), int(s[6:]))
    d = date.fromisoformat(a.frm) if a.frm else max(iso(A['start']), iso(B['start']))
    end = max(iso(A['end']), iso(B['end']))
    diff = 0
    for n in SAME:
        if A['rows'][n] != B['rows'][n]:
            diff += 1; print(f'{n}: {len(set(A["rows"][n]) - set(B["rows"][n]))} rows only in old, {len(set(B["rows"][n]) - set(A["rows"][n]))} only in new')
    days = 0
    while d <= end:
        ta, tb = (collections.Counter(k for s, ks in X['by_service'].items() if X['active'](s, d) for k in ks) for X in (A, B))
        if ta != tb:
            days += 1
            if days <= 15:
                r = collections.Counter(k[0] for k in (ta - tb)), collections.Counter(k[0] for k in (tb - ta))
                print(f'{d} {d:%a}: trips only in old {dict(r[0])}, only in new {dict(r[1])}')
        d += timedelta(1)
    age = (iso(B['start']) - iso(A['start'])).days
    print(f'dates with different trips: {days}; files with different rows: {diff}; old feed starts {age} days before the new one')
    sys.exit(1 if days or diff or (a.max_age is not None and age > a.max_age) else 0)

if __name__ == '__main__':
    main()
