#!/usr/bin/env python3
"""Local test GTFS-Realtime server with stateful tracking (127.0.0.1 only).

A background thread polls the public live endpoint every 5 s and appends every new fix to rec/vehicles-<date>.jsonl and feeds tracker.Tracker, which follows each
bus through the day and scores candidate trips (see tracker.py). The feeds serve:
- VehiclePositions: every tracked bus; trip descriptor only when the bus has an accepted trip, one bus per trip.
- TripUpdates: predicted delay at each remaining stop, from measured stop-to-stop times (predict.py) and the tracker's delay.
Endpoints: /gtfs.zip, /vehicle-positions.{pb,json}, /trip-updates.{pb,json}, /health
Every ETA_EVERY s a second thread asks the app API for the minutes to the next bus at ETA_STOPS stops (what the app shows) and writes
them, with this server's own prediction for the same stop and line, to rec/eta-<date>.jsonl (scored later by eta_eval.py).
Run: python rt_live.py [port]
"""
import glob, gzip, json, os, sys, threading, time, urllib.request, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import api as A, rt_server as R, tracker as T, predict as P
from arrivals import load_feed
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from google.protobuf.json_format import MessageToDict
from google.transit import gtfs_realtime_pb2 as rt

TK = T.Tracker(); LOCK = threading.Lock(); SEEN = set(); ASG = [{}]
MODEL = None   # predict.Model, set at start up
HISTORY_DAYS = 7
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
                ASG[0] = TK.assignment()            # once per poll: the tracker debounces trip changes over polls
                if MODEL:
                    for o in obs: MODEL.fix(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd'])
            STATE.update(polls=STATE['polls'] + 1, last_poll=datetime.now(R.TZ).isoformat(timespec='seconds'), error=None)
        except Exception as e:
            STATE['error'] = f'{type(e).__name__}: {e}'
        time.sleep(5)

def running(now):
    """Buses the tracker holds with a trip: (track, (trip, delay, anchored, margin, status), progress m on the trip)."""
    asg = ASG[0]
    for tr in TK.tracks:
        if now - tr.last[0] > 180: continue
        a = asg.get(tr.id)
        h = tr.hyp.get(a[0]) if a else None
        # a trip still published after the tracker dropped its history keeps the bus's progress (a layover entry has none: 0)
        yield tr, a, h.prog if h else tr.lastprog.get(a[0].split('_')[1], 0.0) if a and a[4] != 'layover' else 0.0

def stop_delays(model, tid, prog, t, delay, status, now):
    """(index of the next stop, delay in s at it and at each later stop). Without a model the tracker's delay is repeated."""
    P, sched = T.trip_prog(tid); seq = R.ST[tid]
    if model is None:
        nxt = next((i for i, ps in enumerate(P) if ps >= prog - 30), len(P) - 1)
        return nxt, [delay] * (len(seq) - nxt)
    d = datetime.fromtimestamp(t, R.TZ)
    midnight = d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    nxt, times = model.times([s for s, _ in seq], P, sched, prog, t, midnight, delay, status == 'layover', now)
    return nxt, [x - midnight - sched[nxt + j] for j, x in enumerate(times)]

def build():
    now = time.time(); ts = int(now)
    vp, tu = rt.FeedMessage(), rt.FeedMessage()
    for f in (vp, tu):
        f.header.gtfs_realtime_version = '2.0'; f.header.incrementality = rt.FeedHeader.FULL_DATASET; f.header.timestamp = ts
    matched = anchored = active = layover = relaxed = 0
    with LOCK:
        for tr, a, hp in running(now):
            active += 1
            t, lat, lon, spd = tr.last
            e = vp.entity.add(); e.id = f'bus-{tr.id}'
            p = e.vehicle
            p.position.latitude, p.position.longitude, p.position.speed = lat, lon, spd / 3.6
            p.timestamp = int(t)
            p.trip.route_id = tr.line
            if not a: continue
            tid, delay, anch, margin, status = a
            matched += 1; anchored += 1 if anch else 0; layover += status == 'layover'; relaxed += status == 'relaxed'
            d = datetime.fromtimestamp(t, R.TZ)
            p.trip.trip_id = tid; p.trip.start_date = d.strftime('%Y%m%d')
            p.trip.schedule_relationship = rt.TripDescriptor.SCHEDULED
            seq = R.ST[tid]
            nxt, delays = stop_delays(MODEL, tid, hp, t, delay, status, now)
            p.stop_id = seq[nxt][0]; p.current_stop_sequence = nxt + 1
            if status == 'layover': p.current_status = rt.VehiclePosition.STOPPED_AT
            u = tu.entity.add(); u.id = e.id
            u.trip_update.trip.CopyFrom(p.trip); u.trip_update.timestamp = int(t)
            for i, late in enumerate(delays, nxt):
                s = u.trip_update.stop_time_update.add()
                s.stop_sequence = i + 1; s.stop_id = seq[i][0]
                s.arrival.delay = int(late); s.departure.delay = int(late)
    return vp, tu, dict(active=active, matched=matched, anchored=anchored, layover=layover, relaxed=relaxed)

ETA_STOPS, ETA_EVERY = 50, 60

def eta_stops():
    """A fixed set of ETA_STOPS stops: on each route's busiest trayecto the stops a third and two thirds of the way along, then the
    stops with most trips."""
    trips_at, by_tray = {}, {}
    for tid, seq in R.ST.items():
        for st, _ in seq: trips_at[st] = trips_at.get(st, 0) + 1
        by_tray.setdefault((R.TRIPS[tid]['route_id'], tid.split('_')[1]), []).append(tid)
    out = []
    for r in sorted({r for r, _ in by_tray}):
        tray = max((k for k in by_tray if k[0] == r), key=lambda k: (len(by_tray[k]), k))
        seq = R.ST[by_tray[tray][0]]
        out += [seq[len(seq) // 3][0], seq[2 * len(seq) // 3][0]]
    for st in sorted(trips_at, key=lambda x: (-trips_at[x], x)):
        if len(set(out)) >= ETA_STOPS: break
        out.append(st)
    return sorted(set(out))[:ETA_STOPS]

def our_etas(now):
    """(stop, route) -> seconds until the earliest arrival predicted by this server's trip updates (at least -30 s)."""
    _, tu, _ = build_cached(); out = {}
    for e in tu.entity:
        u = e.trip_update; tid = u.trip.trip_id; seq = R.ST.get(tid)
        if not seq: continue
        midnight = datetime.strptime(u.trip.start_date, '%Y%m%d').replace(tzinfo=R.TZ).timestamp()
        for s in u.stop_time_update:
            eta = midnight + seq[s.stop_sequence - 1][1] + s.arrival.delay - now
            k = (s.stop_id, u.trip.route_id)
            if eta >= -30 and eta < out.get(k, 1e9): out[k] = eta
    return out

def eta_loop():
    stops = eta_stops(); wanted = set(stops)
    while True:
        t0 = time.time()
        try:
            op = A.etas(stops); now = time.time(); ours = our_etas(now); nowd = datetime.fromtimestamp(now, R.TZ)
            rows, listed = [], set()
            for x in op:
                k = (x['codigoParada'], x['codigoLinea']); listed.add(k)
                rows.append({'t': nowd.isoformat(timespec='seconds'), 'stop': k[0], 'line': k[1], 'op_min': x.get('minutos'),
                             'op_time': x.get('fechaTiempos'), 'ours_s': None if k not in ours else round(ours[k])})
            for k, v in ours.items():
                if k[0] in wanted and k not in listed:
                    rows.append({'t': nowd.isoformat(timespec='seconds'), 'stop': k[0], 'line': k[1], 'op_min': None, 'op_time': None, 'ours_s': round(v)})
            with open(f'{R.ROOT}/rec/eta-{nowd.date()}.jsonl', 'a') as fh: fh.write(''.join(json.dumps(r) + '\n' for r in rows))
            STATE.update(eta_polls=STATE.get('eta_polls', 0) + 1, eta_error=None)
        except Exception as e:
            STATE['eta_error'] = f'{type(e).__name__}: {e}'
        time.sleep(max(1.0, ETA_EVERY - (time.time() - t0)))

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

def load_model():
    """The travel-time model with the segment times of the recordings of the last HISTORY_DAYS days before today."""
    stops, shapes = feed()
    model = P.Model(shapes, stops)
    today = str(datetime.now(R.TZ).date())
    files = sorted(glob.glob(f'{R.ROOT}/rec/vehicles-*.jsonl*'))
    for f in [f for f in files if os.path.basename(f)[9:19] < today][-HISTORY_DAYS:]:
        with (gzip.open if f.endswith('.gz') else open)(f, 'rt') as fh: model.load(json_lines(fh))
    return model

def json_lines(fh):
    """Records of a recording, skipping a line cut short by a restart."""
    for l in fh:
        try: yield json.loads(l)
        except ValueError: pass

def feed():
    shapes, stops = load_feed(zipfile.ZipFile(R.ZIP))
    return stops, shapes

def preload():
    """Replay today's recorded fixes (rec/vehicles-<date>.jsonl) so identities carry over from earlier in the day."""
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
        if MODEL:
            for o in obs: MODEL.fix(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd'])
    return n

if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    try: MODEL = load_model()
    except Exception as e: print(f'no travel-time model, repeating the delay: {type(e).__name__}: {e}', flush=True)
    print('preloaded fixes:', preload(), flush=True)
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=eta_loop, daemon=True).start()
    print(f'serving on http://127.0.0.1:{port}', flush=True)
    ThreadingHTTPServer(('127.0.0.1', port), H).serve_forever()
