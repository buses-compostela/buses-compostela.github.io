#!/usr/bin/env python3
"""How much of the ground truth at first stops exists: scheduled departures that arrivals.py sees, and how late they leave.
Usage: STELA_HOME=home dep_check.py DAY:FROM_HOUR ..."""
import collections, os, sys
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench as B

for spec in sys.argv[1:]:
    date, hour = spec.split(':')
    hour = int(hour)
    recs = B.rows('vehicles', date)
    arr = B.arrivals(B.chains(recs, B.SHAPES), B.STOPS)
    d = datetime.fromisoformat(f'{date}T{hour:02d}:00').replace(tzinfo=B.R.TZ)
    mid = d.replace(hour=0).timestamp()
    end = max(B.ts(r['pos_time']) for r in recs)
    tot, off = collections.Counter(), []
    for key, S in B.STOPS.items():
        dep = [t for t, _, isdep, _ in arr.get((S[0][0], key[0]), []) if isdep]
        for tid in B.R.INDEX.get(key, []):
            s = B.R.ST[tid][0][1] + mid
            if B.R.active(B.R.TRIPS[tid]['service_id'], d) and d.timestamp() < s < end - 900:
                tot['scheduled'] += 1
                near = [x - s for x in dep if -240 <= x - s <= 900]
                if near: tot['seen'] += 1; off.append(min(near, key=abs))
                else: tot['miss ' + key[0][-2:]] += 1
    off.sort()
    print(date, tot.most_common(9))
    print(' departure minus timetable s: p10 %d p25 %d median %d p75 %d p90 %d' % tuple(off[int(q * len(off))] for q in (.1, .25, .5, .75, .9)))
