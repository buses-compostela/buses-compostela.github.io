#!/usr/bin/env python3
"""Check the live feeds against a GTFS zip and against each other. Needs gtfs-realtime-bindings.
- Trip updates: every trip id is in the zip, and every stop_time_update names the stop the zip has at that stop_sequence.
- Vehicle positions and trip updates: a vehicle on a trip has an update with the same entity id, route and start date, and the other
  way around (an update without a vehicle is a trip that has not left or one that is over, id trip-...); the vehicle is near the stretch of route before its
  next stop; the update does not put that stop in the past, or an earlier one in the future, by more than SLACK s; and it has every
  earlier stop whose timetable time is still over SLACK s ahead (readers show the timetable at a stop without an update).
- A canceled trip (a line that has stopped running) has no vehicle and no stop updates.
- Arrivals by stop: at ten stops, the same trips and scheduled times as the zip, and the trip updates' times.
Usage: check_rt.py [zip_url_or_path] [folder_url_of_the_feeds] [polls, 5 s apart, default 6]. Exit code 1 if ids, stops or pairs do not
match. The other lines are shares to compare over time: a bus on a diversion or without a recent position can miss them."""
import sys, io, csv, json, math, time, zipfile, collections, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
from google.transit import gtfs_realtime_pb2 as rt
SLACK, NEAR = 60, 150      # s, m
arg = dict(enumerate(sys.argv))
zsrc, base, polls = arg.get(1, 'https://buses-compostela.github.io/gtfs.zip'), arg.get(2, 'https://manueldeprada.com/stela-gtfs-rt').rstrip('/'), int(arg.get(3, 6))
get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'gtfs-test-builder/0.1 (non-commercial test)'}), timeout=60).read() if u.startswith('http') else open(u, 'rb').read()
z = zipfile.ZipFile(io.BytesIO(get(zsrc))); rd = lambda n: csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8'))
shape_of = {r['trip_id']: r['shape_id'] for r in rd('trips.txt')}
xy = lambda lat, lon: (float(lon) * 111320 * math.cos(math.radians(42.88)), float(lat) * 110540)
seq, shape = collections.defaultdict(dict), collections.defaultdict(list)       # (stop, s, shape distance); (shape distance, x, y)
for r in rd('stop_times.txt'):
    h, m, s = map(int, r['arrival_time'].split(':'))
    seq[r['trip_id']][int(r['stop_sequence'])] = (r['stop_id'], h * 3600 + m * 60 + s, float(r['shape_dist_traveled']))
for r in sorted(rd('shapes.txt'), key=lambda r: int(r['shape_pt_sequence'])):
    shape[r['shape_id']].append((float(r['shape_dist_traveled']), *xy(r['shape_pt_lat'], r['shape_pt_lon'])))

def feed(name):
    m = rt.FeedMessage(); m.ParseFromString(get(f'{base}/{name}.pb')); return m

def off(tid, n, p):
    """Meters from a position to the route between the stops before and at stop_sequence n, with NEAR more on both ends."""
    lo, hi = seq[tid].get(n - 1, seq[tid][n])[2] - NEAR, seq[tid][n][2] + NEAR
    x, y = xy(p.latitude, p.longitude); best = math.inf; pts = shape[shape_of[tid]]
    for (d0, ax, ay), (d1, bx, by) in zip(pts, pts[1:]):
        if d1 < lo or d0 > hi: continue
        dx, dy = bx - ax, by - ay; q = dx * dx + dy * dy
        u = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / q)) if q else 0
        best = min(best, math.hypot(x - ax - u * dx, y - ay - u * dy))
    return best

n, wrong = collections.Counter(), collections.defaultdict(collections.Counter)
for i in range(polls):
    if i: time.sleep(5)
    for _ in range(5):       # both feeds of one build
        vp, tu = feed('vehicle-positions'), feed('trip-updates')
        if vp.header.timestamp == tu.header.timestamp: break
    else: sys.exit('no two feeds of the same moment')
    now, upd = tu.header.timestamp, {e.trip_update.trip.trip_id: e for e in tu.entity}
    n['updates'] += len(tu.entity); n['vehicles'] += len(vp.entity)
    if len(upd) < len(tu.entity): wrong['trip with two updates']['?'] += 1
    for t, e in upd.items():
        if t not in shape_of: wrong['trip id not in the zip'][t] += 1; continue
        for u in e.trip_update.stop_time_update:
            n['stop updates'] += 1
            if seq[t].get(u.stop_sequence, ('',))[0] != u.stop_id: wrong['stop not the one in the zip'][t] += 1
    on = {e.vehicle.trip.trip_id: e for e in vp.entity if e.vehicle.trip.trip_id}
    for t, e in upd.items():
        if t not in on and not e.id.startswith('trip-'): wrong['update of a bus without a vehicle'][t] += 1
        if e.trip_update.trip.schedule_relationship == rt.TripDescriptor.CANCELED:        # a line that has stopped (forecast.Quiet)
            n['canceled'] += 1
            if t in on or e.trip_update.stop_time_update: wrong['canceled trip with a vehicle or with stop updates'][t] += 1
    for t, e in on.items():
        v, u = e.vehicle, upd.get(t); n['pairs'] += 1
        if not u: wrong['vehicle without an update'][t] += 1; continue
        a, b = v.trip, u.trip_update.trip
        if (e.id, a.route_id, a.start_date) != (u.id, b.route_id, b.start_date): wrong['vehicle and update describe the trip differently'][t] += 1; continue
        if t not in shape_of: continue
        k = v.current_stop_sequence
        if seq[t].get(k, ('',))[0] != v.stop_id: wrong['vehicle stop not the one in the zip'][t] += 1; continue
        day = datetime.strptime(b.start_date, '%Y%m%d').replace(tzinfo=ZoneInfo('Europe/Madrid')).timestamp()
        at = {x.stop_sequence: day + seq[t][x.stop_sequence][1] + x.arrival.delay - now for x in u.trip_update.stop_time_update}
        if off(t, k, v.position) > NEAR: wrong[f'share: over {NEAR} m from the route before its next stop'][t] += 1
        if k < max(seq[t]) and at.get(k, 0) < -SLACK: wrong['share: next stop already passed in the update'][t] += 1
        if max((s for q, s in at.items() if q < k), default=0) > SLACK: wrong['share: passed a stop still ahead in the update'][t] += 1
        if any(q < k and q not in at and day + s[1] - now > SLACK for q, s in seq[t].items()): wrong['share: a passed stop with its timetable time ahead is not in the update'][t] += 1
def dues(updates):        # {stop: {(trip, scheduled): time}} of the trip updates, to compare arrivals/STOP.json with
    due = collections.defaultdict(dict)
    for t, e in updates.items():
        day = datetime.strptime(e.trip_update.trip.start_date, '%Y%m%d').replace(tzinfo=ZoneInfo('Europe/Madrid')).timestamp()
        for u in e.trip_update.stop_time_update:
            if t in seq: due[u.stop_id][(t, int(day + seq[t][u.stop_sequence][1]))] = u.departure.time
    return due
read = lambda: dues({e.trip_update.trip.trip_id: e for e in feed('trip-updates').entity})
due = read(); before = due
for st in sorted(due, key=lambda s: -len(due[s]))[:10]:
    page, after = json.loads(get(f'{base}/arrivals/{st}.json')), read()       # a forecast can change at any moment: a time is wrong when it is in neither
    for a in page:
        n['arrivals'] += 1; k = (a['trip_id'], a['scheduled']); times = [d[st][k] for d in (before, after) if k in d[st]]
        if not times: n['arrivals new since'] += 1
        elif min(abs(a['estimated'] - t) for t in times) > SLACK: wrong['arrival time not the one of the trip update'][a['trip_id']] += 1
    before = after
if n['arrivals new since'] > n['arrivals'] / 10: wrong['arrivals not in the trip updates']['?'] += n['arrivals new since']
if due and not n['arrivals']: wrong['no arrivals at stops with trip updates']['?'] += 1
print(f"{n['arrivals']} arrivals at ten stops, {n['arrivals new since']} not in the trip updates read around them")
print(f"{polls} polls: {n['updates']} trip updates ({n['canceled']} canceled), {n['stop updates']} stop updates, {n['vehicles']} vehicles, {n['pairs']} on a trip")
for w in sorted(wrong): print(f"  {w}: {sum(wrong[w].values())} ({100 * sum(wrong[w].values()) / max(1, n['pairs']):.1f}% of pairs)  {', '.join(t for t, _ in wrong[w].most_common(6))}")
hard = [w for w in wrong if not w.startswith('share')]
print('FAIL: ' + '; '.join(hard) if hard else 'ids, stops and pairs match')
sys.exit(bool(hard))
