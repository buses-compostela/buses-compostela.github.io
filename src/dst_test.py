#!/usr/bin/env python3
"""Offline test of the days the clocks change. GTFS counts a trip's times from 12 h before noon, which is not 00:00 on those two days.
- forecast.midnight() is 00:00 on every other day of the feed.
- At the same time of day, a trip without a bus and a bus halfway along its route get the same delays on a day the clocks change as a
  week before or after, and the times of the trip update are the timetable's plus those delays.
Usage: STELA_HOME=home dst_test.py   (home/out/gtfs.zip must reach the tested dates)"""
import os, sys
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import forecast as F, predict as P, rt_server as R, tracker as T
from arrivals import load_feed
import zipfile

shapes, stops = load_feed(zipfile.ZipFile(R.ZIP))
end = max(c['end_date'] for c in R.CAL.values()); last = datetime.strptime(end, '%Y%m%d').date()
d, odd, bad = datetime.now(R.TZ).date(), [], 0
while d <= last:
    at = lambda h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=R.TZ)
    if at(0, 0).utcoffset() != at(23, 59).utcoffset(): odd.append(d)
    else: bad += any(F.midnight(at(h, 30).timestamp()) != at(0, 0).timestamp() for h in (0, 1, 2, 3, 4, 12, 23))
    d += timedelta(1)
print('days the clocks change:', ', '.join(map(str, odd)) or 'none', '| other days with a service day not starting at 00:00:', bad)
for day in odd:
    for other in (day - timedelta(7), day + timedelta(7)):
        if other > last or other < datetime.now(R.TZ).date(): continue
        both = [tid for tid, tr in R.TRIPS.items() if all(R.active(tr['service_id'], datetime(x.year, x.month, x.day, 12, tzinfo=R.TZ)) for x in (day, other))]
        tid = min((t for t in both if 10 * 3600 <= R.ST[t][0][1] <= 11 * 3600), key=lambda t: R.ST[t][0][1])
        seq = R.ST[tid]; prg, sched = T.trip_prog(tid); mid = len(seq) // 2; got = []
        for x in (day, other):
            wall = lambda s: datetime(x.year, x.month, x.day, s // 3600, s % 3600 // 60, s % 60, tzinfo=R.TZ).timestamp()
            model = P.Model(shapes, stops)
            now = wall(seq[0][1] - 600)                     # 10 min before it leaves: a trip without a bus
            f = F.forecast(model, [], now).get(tid) or F.Forecast(None, 0, [float('nan')], 0)        # not within the hour: fails below
            ok = abs(f.day + seq[0][1] + f.delays[0] - wall(seq[0][1]) - P.P['late']) < 1
            now = wall(seq[mid][1])                         # on time halfway, reported just now
            lat, lon = R.STOPS[seq[mid][0]]
            b = F.Bus(1, tid.split('_')[0], tid.split('_')[1], (now, lat, lon, 20), tid, 0.0, 'running', prg[mid], None)
            g = F.forecast(model, [b], now)[tid]
            ok &= abs(g.day + seq[g.nxt][1] + g.delays[0] - now) < 60 and abs(g.delays[0]) < 60
            got.append(([round(v, 1) for v in f.delays], [round(v, 1) for v in g.delays])); bad += not ok
        same = got[0] == got[1]; bad += not same
        print(f'{day} against {other}, trip {tid}: delays {"equal" if same else "DIFFER"}; first stop {got[0][0][0]:+.0f} s without a bus, {got[0][1][0]:+.0f} s for a bus on time')
print('FAILED' if bad else 'passed'); sys.exit(1 if bad else 0)
