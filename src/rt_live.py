#!/usr/bin/env python3
"""Local test GTFS-Realtime server with stateful tracking (127.0.0.1 only).

A background thread polls the public live endpoint every 5 s and appends every new fix to rec/vehicles-<date>.jsonl and feeds tracker.Tracker, which follows each
bus through the day and scores candidate trips (see tracker.py). The feeds serve:
- VehiclePositions: every tracked bus; trip descriptor only when the bus has an accepted trip, one bus per trip.
- TripUpdates: the delay of that trip, repeated for the remaining stops (progress along the shape).
Endpoints: /gtfs.zip, /vehicle-positions.{pb,json}, /trip-updates.{pb,json}, /health
Run: python rt_live.py [port]
"""
import json, os, sys, threading, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rt_server as R, tracker as T
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from google.protobuf.json_format import MessageToDict
from google.transit import gtfs_realtime_pb2 as rt

TK = T.Tracker(); LOCK = threading.Lock(); SEEN = set()
STATE = {'polls': 0, 'last_poll': None, 'error': None}

def poll_loop():
    while True:
        try:
            req = urllib.request.Request(R.LIVE, headers={'User-Agent': R.UA})
            with urllib.request.urlopen(req, timeout=20) as r: vs = json.load(r)['data']['vehiculos']
            obs = []; rec = []
            nowd = datetime.now(R.TZ)
            for v in vs:
                if v.get('codigoEmpresa') != '0001': continue
                k = (v['codigoLinea'], v['fechaPosicion'], v['latitud'], v['longitud'])
                if k in SEEN: continue
                SEEN.add(k)
                rec.append(json.dumps({'poll': nowd.isoformat(timespec='seconds'), 'line': v['codigoLinea'], 'tray': v['codigoTrayecto'], 'lat': v['latitud'],
                                       'lon': v['longitud'], 'hdg': v.get('rumbo'), 'spd': v.get('velocidad'), 'pos_time': v['fechaPosicion']}))
                obs.append(dict(line=v['codigoLinea'], tray=v['codigoTrayecto'], lat=v['latitud'], lon=v['longitud'], spd=v.get('velocidad') or 0,
                                hdg=v.get('rumbo') or 0, t=datetime.fromisoformat(v['fechaPosicion']).replace(tzinfo=R.TZ).timestamp()))
            if rec:
                with open(f'{R.ROOT}/rec/vehicles-{nowd.date()}.jsonl', 'a') as fh: fh.write('\n'.join(rec) + '\n')
            if len(SEEN) > 50000: SEEN.clear()
            with LOCK:
                TK.associate(obs, time.time())
                for tr in TK.tracks:   # heading of the latest fix, for the feed
                    pass
            STATE.update(polls=STATE['polls'] + 1, last_poll=datetime.now(R.TZ).isoformat(timespec='seconds'), error=None)
        except Exception as e:
            STATE['error'] = f'{type(e).__name__}: {e}'
        time.sleep(5)

def build():
    now = time.time(); ts = int(now)
    vp, tu = rt.FeedMessage(), rt.FeedMessage()
    for f in (vp, tu):
        f.header.gtfs_realtime_version = '2.0'; f.header.incrementality = rt.FeedHeader.FULL_DATASET; f.header.timestamp = ts
    matched = anchored = active = layover = relaxed = 0
    with LOCK:
        asg = TK.assignment()
        for tr in TK.tracks:
            if now - tr.last[0] > 180: continue
            active += 1
            t, lat, lon, spd = tr.last
            e = vp.entity.add(); e.id = f'bus-{tr.id}'
            p = e.vehicle
            p.position.latitude, p.position.longitude, p.position.speed = lat, lon, spd / 3.6
            p.timestamp = int(t)
            p.trip.route_id = tr.line
            a = asg.get(tr.id)
            if not a: continue
            tid, delay, anch, margin, status = a
            h = tr.hyp.get(tid)
            hp = h.prog if h else 0.0
            matched += 1; anchored += 1 if anch else 0; layover += status == 'layover'; relaxed += status == 'relaxed'
            d = datetime.fromtimestamp(t, R.TZ)
            p.trip.trip_id = tid; p.trip.start_date = d.strftime('%Y%m%d')
            p.trip.schedule_relationship = rt.TripDescriptor.SCHEDULED
            P, _ = T.trip_prog(tid); seq = R.ST[tid]
            nxt = next((i for i, ps in enumerate(P) if ps >= hp - 30), len(P) - 1)
            p.stop_id = seq[nxt][0]; p.current_stop_sequence = nxt + 1
            if status == 'layover': p.current_status = rt.VehiclePosition.STOPPED_AT
            u = tu.entity.add(); u.id = e.id
            u.trip_update.trip.CopyFrom(p.trip); u.trip_update.timestamp = int(t)
            for i in range(nxt, len(seq)):
                s = u.trip_update.stop_time_update.add()
                s.stop_sequence = i + 1; s.stop_id = seq[i][0]
                s.arrival.delay = int(delay); s.departure.delay = int(delay)
    return vp, tu, dict(active=active, matched=matched, anchored=anchored, layover=layover, relaxed=relaxed)

_BUILD = {'t': 0.0, 'v': None}
def build_cached(ttl=2.0):
    """Build the feeds at most once per `ttl` seconds, whatever the number of readers."""
    now = time.time()
    if _BUILD['v'] is None or now - _BUILD['t'] > ttl: _BUILD['v'] = build(); _BUILD['t'] = now
    return _BUILD['v']

class H(BaseHTTPRequestHandler):
    def do_HEAD(self): self._serve(True)
    def do_GET(self): self._serve()
    def _serve(self, head=False):
        path = self.path.split('?')[0]
        if path == '/gtfs.zip': body, ct = open(R.ZIP, 'rb').read(), 'application/zip'
        elif path == '/health':
            _, _, st = build_cached(); st = dict(st); st.update(STATE); body, ct = json.dumps(st).encode(), 'application/json'
        elif path in ('/vehicle-positions.pb', '/vehicle-positions.json', '/trip-updates.pb', '/trip-updates.json'):
            vp, tu, _ = build_cached(); msg = vp if path.startswith('/vehicle') else tu
            if path.endswith('.pb'): body, ct = msg.SerializeToString(), 'application/x-protobuf'
            else: body, ct = json.dumps(MessageToDict(msg), indent=1).encode(), 'application/json'
        else: self.send_error(404); return
        self.send_response(200); self.send_header('Content-Type', ct); self.send_header('Content-Length', str(len(body))); self.send_header('Cache-Control', 'public, max-age=5'); self.end_headers()
        if not head: self.wfile.write(body)
    def log_message(self, *a): pass

def preload():
    """Replay today's recorded fixes (rec/vehicles-<date>.jsonl) so identities carry over from earlier in the day."""
    import glob, os
    f = f'{R.ROOT}/rec/vehicles-{datetime.now(R.TZ).date()}.jsonl'
    if not os.path.exists(f): return 0
    polls = {}
    for l in open(f):
        r = json.loads(l); polls.setdefault(r['poll'], []).append(r)
    n = 0
    for poll in sorted(polls):
        obs = []
        for r in polls[poll]:
            SEEN.add((r['line'], r['pos_time'], r['lat'], r['lon'])); n += 1
            obs.append(dict(line=r['line'], tray=r['tray'], lat=r['lat'], lon=r['lon'], spd=r['spd'] or 0, hdg=r['hdg'] or 0,
                            t=datetime.fromisoformat(r['pos_time']).replace(tzinfo=R.TZ).timestamp()))
        TK.associate(obs, datetime.fromisoformat(poll).timestamp())
    return n

if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    print('preloaded fixes:', preload(), flush=True)
    threading.Thread(target=poll_loop, daemon=True).start()
    print(f'serving on http://127.0.0.1:{port}', flush=True)
    ThreadingHTTPServer(('127.0.0.1', port), H).serve_forever()
