#!/usr/bin/env python3
"""Local test GTFS-Realtime server for the Santiago urban buses. Binds to 127.0.0.1 only.

Run: python rt_server.py [port]
Endpoints: /gtfs.zip, /vehicle-positions.{pb,json}, /trip-updates.{pb,json}

Live source: https://bus.stela.gal/wp-json/timebus/v1/tiempo-real/vehiculos (public, cached 10 s).
It gives line, trayecto (route variant), position, heading, speed, timestamp, but no trip id.
Trip matching (inferred, not authoritative): for each vehicle, candidate trips are those of the same
line and trayecto active today whose time window contains now (+/- 20 min). Each candidate is a
polyline through its stops with scheduled times. The vehicle is projected onto the polyline (straight
segments between stops, no shapes). Delay = now - scheduled time at the projection. The candidate with
the smallest |delay| is chosen if the projection distance is under 250 m and |delay| under 20 min.
TripUpdates repeat that delay for the remaining stops (no prediction model).
"""
import csv, io, json, math, os, sys, time, urllib.request, zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo
from google.protobuf.json_format import MessageToDict
from google.transit import gtfs_realtime_pb2 as rt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME as ROOT   # holds out/ and rec/
ZIP = f'{ROOT}/out/gtfs.zip'
TZ = ZoneInfo('Europe/Madrid')
LIVE = 'https://bus.stela.gal/wp-json/timebus/v1/tiempo-real/vehiculos'
UA = 'gtfs-test-builder/0.1 (non-commercial test)'
MAX_DIST_M, MAX_DELAY_S, WINDOW_S = 250, 1200, 1200

def load_gtfs():
    z = zipfile.ZipFile(ZIP)
    rd = lambda n: list(csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8')))
    stops = {r['stop_id']: (float(r['stop_lat']), float(r['stop_lon'])) for r in rd('stops.txt')}
    cal = {r['service_id']: r for r in rd('calendar.txt')}
    trips = {r['trip_id']: r for r in rd('trips.txt')}
    st = {}
    for r in rd('stop_times.txt'):
        h, m, s = map(int, r['arrival_time'].split(':'))
        st.setdefault(r['trip_id'], []).append((r['stop_id'], h * 3600 + m * 60 + s))
    index = {}  # (line, trayecto) -> [trip ids]
    for tid, t in trips.items():
        _, tray, _, _ = tid.split('_', 3)
        index.setdefault((t['route_id'], tray), []).append(tid)
    return stops, cal, trips, st, index

STOPS, CAL, TRIPS, ST, INDEX = load_gtfs()
def _load_cd():
    z = zipfile.ZipFile(ZIP)
    if 'calendar_dates.txt' not in z.namelist(): return {}
    return {(r['service_id'], r['date']): r['exception_type'] for r in csv.DictReader(io.TextIOWrapper(z.open('calendar_dates.txt'), encoding='utf-8'))}
CD = _load_cd()
DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']

def active(service, d):
    e = CD.get((service, d.strftime('%Y%m%d')))
    if e == '1': return True
    if e == '2': return False
    c = CAL.get(service)   # services defined only by calendar_dates have no calendar row
    return bool(c) and c['start_date'] <= d.strftime('%Y%m%d') <= c['end_date'] and c[DAYS[d.weekday()]] == '1'

def xy(lat, lon, lat0):
    return lon * 111320 * math.cos(math.radians(lat0)), lat * 110540

def project(vlat, vlon, seq):
    """Return (distance_m, scheduled_seconds, index of next stop) for the closest point on the stop polyline."""
    best = None
    vx, vy = xy(vlat, vlon, vlat)
    for i in range(len(seq) - 1):
        (a, ta), (b, tb) = seq[i], seq[i + 1]
        ax, ay = xy(*STOPS[a], vlat); bx, by = xy(*STOPS[b], vlat)
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        u = 0 if L == 0 else max(0, min(1, ((vx - ax) * dx + (vy - ay) * dy) / L))
        px, py = ax + u * dx, ay + u * dy
        dist = math.hypot(vx - px, vy - py)
        if best is None or dist < best[0]:
            best = (dist, ta + u * (tb - ta), i + 1 if u > 0 else i)
    return best

_cache = {'t': 0, 'v': []}
def vehicles():
    if time.time() - _cache['t'] > 10:
        req = urllib.request.Request(LIVE, headers={'User-Agent': UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            _cache['v'] = json.load(r)['data']['vehiculos']
        _cache['t'] = time.time()
    return _cache['v']

def match(v, now):
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    secs = (now - day0).total_seconds()
    cands = []
    for dayoff, d in ((0, now), (86400, datetime.fromtimestamp(now.timestamp() - 86400, TZ))):  # after-midnight trips of yesterday
        for tid in INDEX.get((v['codigoLinea'], v['codigoTrayecto']), []):
            if not active(TRIPS[tid]['service_id'], d): continue
            seq = ST[tid]
            t = secs + dayoff
            if not (seq[0][1] - WINDOW_S <= t <= seq[-1][1] + WINDOW_S): continue
            dist, sched, nxt = project(v['latitud'], v['longitud'], seq)
            delay = t - sched
            if dist <= MAX_DIST_M and abs(delay) <= MAX_DELAY_S:
                cands.append((abs(delay), (tid, delay, nxt, d, dayoff)))
    return cands

def build():
    now = datetime.now(TZ)
    ts = int(now.timestamp())
    vp, tu = rt.FeedMessage(), rt.FeedMessage()
    for f in (vp, tu):
        f.header.gtfs_realtime_version = '2.0'
        f.header.incrementality = rt.FeedHeader.FULL_DATASET
        f.header.timestamp = ts
    matched = 0
    vs = [v for v in vehicles() if v.get('codigoEmpresa') == '0001']
    # One trip per vehicle: take (vehicle, trip) pairs by smallest |delay| first.
    pairs = sorted(((a, i, c) for i, v in enumerate(vs) for a, c in match(v, now)), key=lambda x: x[0])
    assigned, taken = {}, set()
    for a, i, c in pairs:
        if i in assigned or c[0] in taken: continue
        assigned[i] = c; taken.add(c[0])
    for i, v in enumerate(vs):
        m = assigned.get(i)
        e = vp.entity.add(); e.id = str(v.get('idVehiculo') or f"{v['codigoLinea']}-{len(vp.entity)}")
        p = e.vehicle
        p.position.latitude, p.position.longitude = v['latitud'], v['longitud']
        p.position.bearing = v.get('rumbo') or 0
        p.position.speed = (v.get('velocidad') or 0) / 3.6
        p.timestamp = int(datetime.fromisoformat(v['fechaPosicion']).replace(tzinfo=TZ).timestamp())
        p.trip.route_id = v['codigoLinea']
        if m:
            matched += 1
            tid, delay, nxt, d, dayoff = m
            p.trip.trip_id = tid
            p.trip.start_date = d.strftime('%Y%m%d')
            p.trip.schedule_relationship = rt.TripDescriptor.SCHEDULED
            seq = ST[tid]
            p.stop_id = seq[min(nxt, len(seq) - 1)][0]
            p.current_stop_sequence = min(nxt, len(seq) - 1) + 1
            u = tu.entity.add(); u.id = e.id
            u.trip_update.trip.CopyFrom(p.trip)
            u.trip_update.timestamp = ts
            for i in range(min(nxt, len(seq) - 1), len(seq)):
                s = u.trip_update.stop_time_update.add()
                s.stop_sequence = i + 1; s.stop_id = seq[i][0]
                s.arrival.delay = int(delay); s.departure.delay = int(delay)
    return vp, tu, matched

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/gtfs.zip':
            body, ct = open(ZIP, 'rb').read(), 'application/zip'
        elif path in ('/vehicle-positions.pb', '/vehicle-positions.json', '/trip-updates.pb', '/trip-updates.json'):
            try: vp, tu, matched = build()
            except Exception as e:
                self.send_error(502, f'live source failed: {type(e).__name__}'); return
            msg = vp if path.startswith('/vehicle') else tu
            if path.endswith('.pb'): body, ct = msg.SerializeToString(), 'application/x-protobuf'
            else: body, ct = json.dumps(MessageToDict(msg), indent=1).encode(), 'application/json'
        else:
            self.send_error(404); return
        self.send_response(200); self.send_header('Content-Type', ct); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'check':
        vp, tu, matched = build()
        print(f'vehicles {len(vp.entity)}, matched to a trip {matched}, trip updates {len(tu.entity)}')
    else:
        port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
        print(f'serving on http://127.0.0.1:{port}', flush=True)
        ThreadingHTTPServer(('127.0.0.1', port), H).serve_forever()
