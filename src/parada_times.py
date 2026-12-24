#!/usr/bin/env python3
"""Scheduled times for site/parada, which adds the delays of the trip updates to them.

Run: python parada_times.py GTFS_ZIP -> site/parada/horas.json: {"perfiles": [[s from the first stop, ...]], "viajes":
{trip_id: [s of the first stop, profile]}}. Times are GTFS arrival times; position i is stop_sequence i + 1."""
import csv, io, json, os, sys, zipfile

trips = {}
with zipfile.ZipFile(sys.argv[1]) as z:
    for r in csv.DictReader(io.TextIOWrapper(z.open('stop_times.txt'), encoding='utf-8')):
        h, m, s = map(int, r['arrival_time'].split(':'))
        trips.setdefault(r['trip_id'], []).append((int(r['stop_sequence']), h * 3600 + m * 60 + s))
profiles, out = {}, {}
for tid, seq in sorted(trips.items()):
    seq.sort()
    assert [i for i, _ in seq] == list(range(1, len(seq) + 1)), tid
    rel = tuple(t - seq[0][1] for _, t in seq)
    out[tid] = [seq[0][1], profiles.setdefault(rel, len(profiles))]
path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'site', 'parada', 'horas.json')
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path, 'w') as fh: json.dump({'perfiles': list(profiles), 'viajes': out}, fh, separators=(',', ':'))
print(f'{len(out)} trips, {len(profiles)} profiles, {os.path.getsize(path)} bytes')
