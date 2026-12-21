#!/usr/bin/env python3
"""Check a GTFS-Realtime trip-updates feed against a GTFS zip: every trip id must exist and every stop_time_update must name the stop
that the zip has at that stop_sequence. Usage: check_rt.py [zip_url_or_path] [trip_updates_url]
Defaults: the public feeds. Needs gtfs-realtime-bindings."""
import sys, io, csv, zipfile, collections, urllib.request
from google.transit import gtfs_realtime_pb2 as rt
zsrc = sys.argv[1] if len(sys.argv) > 1 else 'https://buses-compostela.github.io/gtfs.zip'
usrc = sys.argv[2] if len(sys.argv) > 2 else 'https://manueldeprada.com/stela-gtfs-rt/trip-updates.pb'
get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'gtfs-test-builder/0.1 (non-commercial test)'}), timeout=60).read() if u.startswith('http') else open(u, 'rb').read()
z = zipfile.ZipFile(io.BytesIO(get(zsrc))); rd = lambda n: list(csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8')))
trips = {r['trip_id'] for r in rd('trips.txt')}; seq = collections.defaultdict(dict)
for r in rd('stop_times.txt'): seq[r['trip_id']][int(r['stop_sequence'])] = r['stop_id']
m = rt.FeedMessage(); m.ParseFromString(get(usrc))
miss = bad = tot = 0
for e in m.entity:
    t = e.trip_update.trip.trip_id
    if t not in trips: miss += 1; continue
    for u in e.trip_update.stop_time_update:
        tot += 1; bad += seq[t].get(u.stop_sequence) != u.stop_id
print(f'trip updates {len(m.entity)}: trip ids missing from the zip {miss}; stop updates {tot}, mismatched {bad}')
