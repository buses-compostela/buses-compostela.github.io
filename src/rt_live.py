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
import glob, gzip, json, os, pickle, signal, sys, threading, time, urllib.request, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import api as A, rt_server as R, tracker as T, predict as P
from arrivals import load_feed
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from google.protobuf.json_format import MessageToDict
from google.transit import gtfs_realtime_pb2 as rt

TK = T.Tracker(); LOCK = threading.Lock(); SEEN = {}; ASG = [{}]
MODEL = None   # predict.Model, set at start up
HISTORY_DAYS = 7
STATE = {'polls': 0, 'last_poll': None, 'error': None}

STOP = threading.Event()

def forget():
    """Drops the oldest half once 50,000 fixes are remembered. The recent ones must stay: a parked bus repeats its fix on every
    poll, and taking it again would start a second track for it."""
    if len(SEEN) > 50000:
        for k in list(SEEN)[:len(SEEN) - 25000]: del SEEN[k]

def poll_loop():
    saved = time.time()
    while not STOP.is_set():
        try:
            req = urllib.request.Request(R.LIVE, headers={'User-Agent': R.UA})
            with urllib.request.urlopen(req, timeout=20) as r: vs = json.load(r)['data']['vehiculos']
            obs = []; rec = []
            nowd = datetime.now(R.TZ)
            for v in vs:
                if v.get('codigoEmpresa') != '0001': continue
                k = (v['codigoLinea'], v['fechaPosicion'], v['latitud'], v['longitud'])
                if k in SEEN: continue
                SEEN[k] = None
                rec.append(json.dumps({'poll': nowd.isoformat(timespec='seconds'), 'line': v['codigoLinea'], 'tray': v['codigoTrayecto'], 'lat': v['latitud'],
                                       'lon': v['longitud'], 'hdg': v.get('rumbo'), 'spd': v.get('velocidad'), 'pos_time': v['fechaPosicion']}))
                obs.append(dict(line=v['codigoLinea'], tray=v['codigoTrayecto'], lat=v['latitud'], lon=v['longitud'], spd=v.get('velocidad') or 0,
                                hdg=v.get('rumbo') or 0, t=datetime.fromisoformat(v['fechaPosicion']).replace(tzinfo=R.TZ).timestamp()))
            if rec:
                with open(f'{R.ROOT}/rec/vehicles-{nowd.date()}.jsonl', 'a') as fh: fh.write('\n'.join(rec) + '\n')
            forget()
            with LOCK:
                TK.associate(obs, time.time())
                ASG[0] = TK.assignment()            # once per poll: the tracker debounces trip changes over polls
                if rec: STATE['last_fix_poll'] = nowd.isoformat(timespec='seconds')
                if MODEL:
                    for o in obs: MODEL.fix(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd'])
            STATE.update(polls=STATE['polls'] + 1, last_poll=datetime.now(R.TZ).isoformat(timespec='seconds'), error=None)
        except Exception as e:
            STATE['error'] = f'{type(e).__name__}: {e}'
        if time.time() - saved > SAVE_EVERY: save_state(); saved = time.time()
        STOP.wait(5)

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

# Saved state: what the tracker and the model hold, so that a restart continues where it stopped.
STATE_VERSION, SAVE_EVERY, TRACK_HISTORY = 2, 60, 7200
SAVE_LOCK = threading.Lock()

def state_file(): return f'{R.ROOT}/rec/state.pkl'

def save_state():
    try:
        with SAVE_LOCK:
            with LOCK:
                if not STATE.get('last_fix_poll'): return
                blob = pickle.dumps(dict(version=STATE_VERSION, poll=STATE['last_fix_poll'], tk=TK, tracks=T.Track._n, asg=ASG[0],
                                         model=MODEL, seen=SEEN), protocol=pickle.HIGHEST_PROTOCOL)
            with open(state_file() + '.tmp', 'wb') as fh: fh.write(blob)
            os.replace(state_file() + '.tmp', state_file())
    except Exception as e:
        print(f'state not saved: {type(e).__name__}: {e}', flush=True)

def restore_state(now):
    """Takes over the saved state if it is from today, or younger than the tracker keeps a bus. Returns its last poll or None.
    The file is written by this service only, into its own recording folder."""
    global TK, MODEL, SEEN
    try:
        with open(state_file(), 'rb') as fh: s = pickle.load(fh)
        t = datetime.fromisoformat(s['poll'])
        if s['version'] != STATE_VERSION or (t.date() != now.date() and now.timestamp() - t.timestamp() > 900): return None
        stops, shapes = feed()
        TK, SEEN, T.Track._n = s['tk'], s['seen'], s['tracks']
        TK.cand_cache.clear()
        for tr in TK.tracks:            # a newer feed may have dropped trips
            tr.hyp = {k: v for k, v in tr.hyp.items() if k in R.ST}
        for d in (getattr(TK, '_pub', {}), s['asg']):
            for k in [k for k, e in d.items() if e and e[0] not in R.ST]: del d[k]
        ASG[0] = s['asg']
        MODEL = s['model']
        if MODEL: MODEL.attach(shapes, stops)
        STATE['last_fix_poll'] = s['poll']
        return s['poll']
    except FileNotFoundError: return None
    except Exception as e:
        print(f'saved state not used: {type(e).__name__}: {e}', flush=True)
        TK, MODEL, SEEN = T.Tracker(), None, {}; ASG[0] = {}
        return None

def preload(since=None, now=None):
    """Replays today's recorded fixes after the poll `since` (all of them for None) so identities carry over. Without a saved state
    the tracker only needs the last TRACK_HISTORY s (longer than a trip); the model takes the whole day."""
    now = now or datetime.now(R.TZ)
    f = f'{R.ROOT}/rec/vehicles-{now.date()}.jsonl'
    if not os.path.exists(f): return 0
    polls = {}
    with open(f) as fh:
        for r in json_lines(fh):
            if since is None or r['poll'] > since: polls.setdefault(r['poll'], []).append(r)
    order = sorted(polls)
    n = 0
    for j, poll in enumerate(order):
        obs = []
        for r in polls[poll]:
            k = (r['line'], r['pos_time'], r['lat'], r['lon'])
            if k in SEEN: continue      # recorded twice: taking it again would start a second track
            SEEN[k] = None; n += 1
            obs.append(dict(line=r['line'], tray=r['tray'], lat=r['lat'], lon=r['lon'], spd=r['spd'] or 0, hdg=r['hdg'] or 0,
                            t=datetime.fromisoformat(r['pos_time']).replace(tzinfo=R.TZ).timestamp()))
        tp = datetime.fromisoformat(poll).timestamp()
        if MODEL:
            for o in obs: MODEL.fix(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd'])
        if since is not None or now.timestamp() - tp <= TRACK_HISTORY:
            TK.associate(obs, tp)
            if since is not None or j >= len(order) - 10: ASG[0] = TK.assignment()     # warms the debounce of published trips
        STATE['last_fix_poll'] = poll
    forget()
    return n

def start():
    """Saved state plus the fixes since, or else the history of earlier days plus today's recording."""
    global MODEL
    t0 = time.time()
    since = restore_state(datetime.now(R.TZ))
    if since is None or MODEL is None:
        try: MODEL = load_model()
        except Exception as e: print(f'no travel-time model, repeating the delay: {type(e).__name__}: {e}', flush=True)
    n = preload(since)
    print(f'{"restored state of " + since if since else "no saved state"}; replayed {n} fixes; ready in {time.time() - t0:.1f} s', flush=True)

if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    start()
    server = ThreadingHTTPServer(('127.0.0.1', port), H)
    def stop(*_):
        STOP.set(); threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=eta_loop, daemon=True).start()
    print(f'serving on http://127.0.0.1:{port}', flush=True)
    server.serve_forever()
    save_state()
    print('state saved, stopped', flush=True)
