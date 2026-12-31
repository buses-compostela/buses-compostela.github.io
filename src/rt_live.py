#!/usr/bin/env python3
"""Local test GTFS-Realtime server with stateful tracking (127.0.0.1 only).

A background thread polls the public live endpoint every 5 s and appends every new fix to rec/vehicles-<date>.jsonl and feeds tracker.Tracker, which follows each
bus through the day and scores candidate trips (see tracker.py). The feeds serve:
- VehiclePositions: every tracked bus where it should be now (forecast.place); trip descriptor only when it has an accepted trip.
  vehicle-positions-raw has the last reported positions and times instead.
- TripUpdates: predicted delay at each remaining stop of the trips with a bus, and of the trips that leave within the hour (forecast.py).
  Close buses are up to a minute early on purpose (forecast.published).
Endpoints: /gtfs.zip, /vehicle-positions.{pb,json}, /vehicle-positions-raw.{pb,json}, /trip-updates.{pb,json}, /health
/arrivals/STOP.json: the trip updates of one stop, for apps that show a board (arrivals()).
Every ETA_EVERY s a second thread asks the app API for the minutes to the next bus at ETA_STOPS stops (what the app shows) and writes
them, with this server's own prediction for the same stop and line, to rec/eta-<date>.jsonl (scored later by eta_eval.py).
Run: python rt_live.py [port]
     python rt_live.py --warm     builds the state a start without saved state would build and saves it for the next start (warm())
"""
import csv, glob, gzip, io, json, os, pickle, signal, socket, sys, threading, time, urllib.request, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import api as A, forecast as F, gtfs as R, tracker as T, predict as P
from arrivals import route_stops
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from google.protobuf.json_format import MessageToDict
from google.transit import gtfs_realtime_pb2 as rt

LIVE = 'https://bus.stela.gal/wp-json/timebus/v1/tiempo-real/vehiculos'      # line, trayecto, position, heading, speed, time: no trip, no bus id
TK = T.Tracker(); LOCK = threading.Lock(); SEEN = {}; ASG = [{}]
MODEL = None   # predict.Model, set at start up
HISTORY_DAYS = 7
STATE = {'polls': 0, 'failed': 0, 'unreadable': 0, 'last_poll': None, 'error': None}      # failed: polls; unreadable: entries of the list, every poll

SHOWN = {}         # bus id -> (trip, progress) last published, for forecast.place

STOP = threading.Event()
LISTED = {}        # fix -> last poll that listed it, for note_parked()
PARKED = 60        # s

def note_parked(keys, now):
    """vehicles-*.jsonl has each fix once, so a bus standing still looks like a bus that is gone. A fix listed for over PARKED s is
    written to rec/parked-<date>.jsonl when it leaves the list, with the last poll that listed it."""
    rows = []
    for k in [k for k in LISTED if k not in keys]:
        last = LISTED.pop(k)
        if last.timestamp() - datetime.fromisoformat(k[1]).replace(tzinfo=R.TZ).timestamp() > PARKED:
            rows.append(json.dumps({'line': k[0], 'pos_time': k[1], 'lat': k[2], 'lon': k[3], 'until': last.isoformat(timespec='seconds')}))
    for k in keys: LISTED[k] = now
    if rows:
        with open(f'{R.ROOT}/rec/parked-{now.date()}.jsonl', 'a') as fh: fh.write('\n'.join(rows) + '\n')

def forget():
    """Drops the oldest half once 50,000 fixes are remembered. The recent ones must stay: a parked bus repeats its fix on every
    poll, and taking it again would start a second track for it."""
    if len(SEEN) > 50000:
        for k in list(SEEN)[:len(SEEN) - 25000]: del SEEN[k]

def read(vs, nowd):
    """The new fixes of one answer: for the tracker, for the recording, those without a route variant (since 2026-12-29 some buses have
    none: only recorded, apart), and the keys of every fix listed. An entry that cannot be read is left out: it must not cost the others."""
    obs = []; rec = []; bare = []; keys = set()
    for v in vs:
        try:
            if v.get('codigoEmpresa') != '0001': continue
            k = (v['codigoLinea'], v['fechaPosicion'], v['latitud'], v['longitud']); tray = v.get('codigoTrayecto')
            row = json.dumps({'poll': nowd.isoformat(timespec='seconds'), 'line': k[0], 'tray': tray, 'lat': k[2], 'lon': k[3],
                              'hdg': v.get('rumbo'), 'spd': v.get('velocidad'), 'pos_time': k[1]})
            o = dict(line=k[0], tray=tray, lat=k[2], lon=k[3], spd=v.get('velocidad') or 0, hdg=v.get('rumbo') or 0,
                     t=datetime.fromisoformat(k[1]).replace(tzinfo=R.TZ).timestamp())
        except (AttributeError, KeyError, TypeError, ValueError): STATE['unreadable'] += 1; continue
        keys.add(k)
        if k in SEEN: continue
        SEEN[k] = None
        if tray: rec.append(row); obs.append(o)
        else: bare.append(row)
    return obs, rec, bare, keys

def poll_loop():
    saved = time.time()
    while not STOP.is_set():
        try:
            req = urllib.request.Request(LIVE, headers={'User-Agent': A.UA})
            with urllib.request.urlopen(req, timeout=20) as r: vs = json.load(r)['data']['vehiculos']
            nowd = datetime.now(R.TZ); obs, rec, bare, keys = read(vs, nowd)
            if rec:
                with open(f'{R.ROOT}/rec/vehicles-{nowd.date()}.jsonl', 'a') as fh: fh.write('\n'.join(rec) + '\n')
            if bare:
                with open(f'{R.ROOT}/rec/unlabeled-{nowd.date()}.jsonl', 'a') as fh: fh.write('\n'.join(bare) + '\n')
            note_parked(keys, nowd)
            forget()
            with LOCK:
                TK.associate(obs, time.time())
                ASG[0] = TK.assignment()            # once per poll: the tracker debounces trip changes over polls
                if rec: STATE['last_fix_poll'] = nowd.isoformat(timespec='seconds')
                if MODEL:
                    for o in obs: MODEL.fix(o['line'], o['tray'], o['t'], o['lat'], o['lon'], o['spd'])
            STATE.update(polls=STATE['polls'] + 1, last_poll=datetime.now(R.TZ).isoformat(timespec='seconds'), error=None)
        except Exception as e:
            STATE.update(failed=STATE['failed'] + 1, error=f'{type(e).__name__}: {e}')
        if time.time() - saved > SAVE_EVERY: save_state(); saved = time.time()
        STOP.wait(5)

def describe(trip, tid, day):
    trip.trip_id, trip.route_id = tid, R.TRIPS[tid]['route_id']
    trip.start_date = datetime.fromtimestamp(day, R.TZ).strftime('%Y%m%d')
    trip.schedule_relationship = rt.TripDescriptor.SCHEDULED

def finish(vp, e, at):
    """Copies a reported position to the feed vp, moved to its estimated place."""
    raw = e.vehicle; p = vp.entity.add(id=e.id).vehicle; p.CopyFrom(raw)
    p.position.latitude, p.position.longitude, p.timestamp = at.lat, at.lon, int(at.t)
    if at.bearing is not None: p.position.bearing = at.bearing
    if at.m is None or not raw.HasField('trip') or not raw.trip.trip_id: return
    seq, prg = R.ST[raw.trip.trip_id], T.trip_prog(raw.trip.trip_id)[0]
    nxt = max(raw.current_stop_sequence - 1, next((i for i, m in enumerate(prg) if m >= at.m), len(prg) - 1))
    p.stop_id, p.current_stop_sequence = seq[nxt][0], nxt + 1

DUE = [None, []]   # a date and the first and last times of its trips
def due(now):
    """How many trips the timetable has under way: buses on their way to or from the depot come on top of these (the alerts use it)."""
    d = datetime.fromtimestamp(now, R.TZ).date()
    if DUE[0] != d:
        day = F.midnight(now)
        DUE[:] = d, [(day + R.ST[tid][0][1], day + R.ST[tid][-1][1]) for tid, r in R.TRIPS.items() if R.active(r['service_id'], d)]
    return sum(a <= now <= b for a, b in DUE[1])

QUIET = [[]]       # the lines whose trips without a bus are canceled now (forecast.Quiet), to log every change

def build():
    now = time.time(); ts = int(now)
    vp, raw, tu = rt.FeedMessage(), rt.FeedMessage(), rt.FeedMessage()
    for f in (vp, raw, tu):
        f.header.gtfs_realtime_version = '2.0'; f.header.incrementality = rt.FeedHeader.FULL_DATASET; f.header.timestamp = ts
    matched = active = layover = relaxed = upcoming = canceled = 0
    with LOCK:
        bs = F.buses(TK, ASG[0], MODEL)
        fc = F.forecast(MODEL, bs, now)
    for b in bs:
        if now - b.fix[0] > F.STALE: continue
        active += 1
        t, lat, lon, spd = b.fix
        at = F.place(b, fc.get(b.trip), now, SHOWN)
        e = raw.entity.add(id=f'bus-{b.id}'); p = e.vehicle
        p.position.latitude, p.position.longitude, p.position.speed = lat, lon, spd / 3.6
        if b.hdg is not None and spd: p.position.bearing = b.hdg
        p.timestamp = int(t)
        p.trip.route_id = b.line
        if not b.trip: finish(vp, e, at); continue
        matched += 1; layover += b.status == 'layover'; relaxed += b.status in ('relaxed', 'fallback')
        describe(p.trip, b.trip, fc[b.trip].day)
        nxt = fc[b.trip].nxt
        p.stop_id = R.ST[b.trip][nxt][0]; p.current_stop_sequence = nxt + 1
        if b.status == 'layover': p.current_status = rt.VehiclePosition.STOPPED_AT
        finish(vp, e, at)
    for tid, f in F.published(fc, now).items():
        u = tu.entity.add(id=f'bus-{f.bus.id}' if f.bus else f'trip-{tid}').trip_update
        t = f.bus.fix[0] if f.bus else now
        describe(u.trip, tid, f.day); u.timestamp = int(t)
        if f.bus is None and not f.delays: u.trip.schedule_relationship = rt.TripDescriptor.CANCELED; canceled += 1; continue       # forecast.Quiet: the line has stopped
        for i, late in (*F.passed(tid, f), *enumerate(f.delays, f.nxt)):
            x = u.stop_time_update.add(stop_sequence=i + 1, stop_id=R.ST[tid][i][0])
            x.arrival.delay = x.departure.delay = int(late)
            x.arrival.time = x.departure.time = int(f.day) + R.ST[tid][i][1] + int(late)     # MOTIS cuts a delay twice, a time once
        upcoming += f.bus is None and f.day + R.ST[tid][-1][1] + f.delays[-1] >= now
    for k in SHOWN.keys() - {b.id for b in bs}: del SHOWN[k]
    quiet = sorted({tid.split('_')[0] for tid, f in fc.items() if f.bus is None and not f.delays})
    if quiet != QUIET[0]: QUIET[0] = quiet; print(f"lines that have stopped: {' '.join(quiet) or 'none'} ({canceled} trips canceled)", flush=True)
    return vp, raw, tu, dict(active=active, due=due(now), matched=matched, layover=layover, relaxed=relaxed, upcoming=upcoming, canceled=canceled)

def line_names():
    with zipfile.ZipFile(R.ZIP).open('routes.txt') as fh:
        return {r['route_id']: r['route_short_name'] for r in csv.DictReader(io.TextIOWrapper(fh, encoding='utf-8'))}

def arrivals(tu, names):
    """stop -> its predicted passes in the trip updates tu, soonest first. Times are Unix seconds; `bus` is false for a trip that has not
    left and has no bus yet. A loop line can pass a stop twice on one trip: `scheduled` tells the passes apart."""
    out = {st: [] for st in R.STOPS}
    for e in tu.entity:
        u = e.trip_update; tid = u.trip.trip_id
        for x in u.stop_time_update:
            if x.departure.time < u.timestamp: continue       # a stop the bus has passed (forecast.passed, finished)
            out[x.stop_id].append({'trip_id': tid, 'start_date': u.trip.start_date, 'line': names[u.trip.route_id], 'headsign': R.TRIPS[tid]['trip_headsign'],
                                   'scheduled': x.departure.time - x.departure.delay, 'estimated': x.departure.time, 'bus': e.id.startswith('bus-')})
    for v in out.values(): v.sort(key=lambda a: a['estimated'])
    return out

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
    _, _, tu, _ = build_cached(); out = {}
    for e in tu.entity:
        u = e.trip_update; tid = u.trip.trip_id; seq = R.ST.get(tid)
        if not seq: continue
        midnight = F.midnight(datetime.strptime(u.trip.start_date, '%Y%m%d').replace(hour=12, tzinfo=R.TZ).timestamp())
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

_BUILD = {'t': 0.0, 'v': None}; BUILDING = threading.Lock()
def build_cached(ttl=2.0):
    """Build the feeds at most once per `ttl` seconds, whatever the number of readers."""
    with BUILDING:
        now = time.time()
        if _BUILD['v'] is None or now - _BUILD['t'] > ttl: _BUILD['v'] = build(); _BUILD['t'] = now; _BUILD['stops'] = None
        return _BUILD['v']

def arrivals_cached():
    tu = build_cached()[2]
    with BUILDING:
        if 'names' not in _BUILD: _BUILD['names'] = line_names()
        if _BUILD['stops'] is None: _BUILD['stops'] = arrivals(tu, _BUILD['names'])
        return _BUILD['stops']

class H(BaseHTTPRequestHandler):
    def do_HEAD(self): self._serve(True)
    def do_GET(self): self._serve()
    def _serve(self, head=False):
        path = self.path.split('?')[0]
        if path == '/gtfs.zip': body, ct = open(R.ZIP, 'rb').read(), 'application/zip'
        elif path == '/health':
            *_, st = build_cached(); st = dict(st); st.update(STATE); body, ct = json.dumps(st).encode(), 'application/json'
        elif path in [f'/{n}.{x}' for n in ('vehicle-positions', 'vehicle-positions-raw', 'trip-updates') for x in ('pb', 'json')]:
            vp, raw, tu, _ = build_cached(); msg = tu if path.startswith('/trip') else raw if '-raw' in path else vp
            if path.endswith('.pb'): body, ct = msg.SerializeToString(), 'application/x-protobuf'
            else: body, ct = json.dumps(MessageToDict(msg), indent=1).encode(), 'application/json'
        elif path.startswith('/arrivals/') and path.endswith('.json') and path[10:-5] in R.STOPS:
            body, ct = json.dumps(arrivals_cached()[path[10:-5]], ensure_ascii=False).encode(), 'application/json; charset=utf-8'
        else: self.send_error(404); return
        try:
            self.send_response(200); self.send_header('Content-Type', ct); self.send_header('Content-Length', str(len(body))); self.send_header('Cache-Control', 'no-cache'); self.end_headers()
            if not head: self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError): pass       # the reader went away
    def log_message(self, *a): pass

def load_model():
    """The travel-time model with the segment times of the recordings of the last HISTORY_DAYS days before today."""
    model = P.Model(route_stops())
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

# Saved state: what the tracker and the model hold, so that a restart continues where it stopped.
STATE_VERSION, SAVE_EVERY, TRACK_HISTORY = 4, 60, 7200
NEXT_MAX = 900      # s: an older state-next.pkl is left over from a deploy that did not finish
SAVE_LOCK = threading.Lock()

def state_file(): return f'{R.ROOT}/rec/state.pkl'
def next_file(): return f'{R.ROOT}/rec/state-next.pkl'      # written by warm() for the code about to be installed

def save_state(path=None):
    path = path or state_file()
    try:
        with SAVE_LOCK:
            with LOCK:
                if not STATE.get('last_fix_poll'): return
                blob = pickle.dumps(dict(version=STATE_VERSION, poll=STATE['last_fix_poll'], tk=TK, tracks=T.Track._n, asg=ASG[0],
                                         model=MODEL, seen=SEEN), protocol=pickle.HIGHEST_PROTOCOL)
            with open(path + '.tmp', 'wb') as fh: fh.write(blob)
            os.replace(path + '.tmp', path)
    except Exception as e:
        print(f'state not saved: {type(e).__name__}: {e}', flush=True)

def memory():
    """What the process before knew that recordings do not give back: the trips that ran and the lines that have stopped
    (forecast.finished, forecast.Quiet). Without it a new zip announced canceled trips again (2026-12-29 22:11)."""
    try:
        with open(state_file(), 'rb') as fh: s = pickle.load(fh)
        if s['version'] != STATE_VERSION or time.time() - os.path.getmtime(state_file()) > NEXT_MAX: return {}
        return {k: v for k, v in s['model'].__dict__.items() if k in ('ran', 'quiet', 'began')}
    except Exception: return {}

def restore_state(now):
    """Takes over the saved state if it is from today, or younger than the tracker keeps a bus. Returns its last poll or None.
    The file is written by this service only, into its own recording folder."""
    global TK, MODEL, SEEN
    old = {}
    try:
        if os.path.exists(next_file()):       # built for this code while the code before it was still serving: use it once
            if time.time() - os.path.getmtime(next_file()) < NEXT_MAX: old = memory(); os.replace(next_file(), state_file())
            else: os.remove(next_file())
        with open(state_file(), 'rb') as fh: s = pickle.load(fh)
        t = datetime.fromisoformat(s['poll'])
        if s['version'] != STATE_VERSION or (t.date() != now.date() and now.timestamp() - t.timestamp() > 900): return None
        TK, SEEN, T.Track._n = s['tk'], s['seen'], s['tracks']
        TK.cand_cache.clear()
        for tr in TK.tracks:            # a newer feed may have dropped trips
            tr.hyp = {k: v for k, v in tr.hyp.items() if k in R.ST}
        for d in (getattr(TK, '_pub', {}), s['asg']):
            for k in [k for k, e in d.items() if e and e[0] not in R.ST]: del d[k]
        ASG[0] = s['asg']
        MODEL = s['model']
        if MODEL:
            MODEL.__dict__.update(old)
            MODEL.ran = {k: v for k, v in getattr(MODEL, 'ran', {}).items() if k in R.ST}
            MODEL.attach(route_stops())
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

def warm():
    """A new STATE_VERSION cannot take over the saved state, and building one takes minutes (172 s with 6 recorded days). deploy.sh
    runs this with the new code while the old code still serves: the state is built from the recordings, as a start without one
    would, and saved as state-next.pkl. The next start takes it and replays only the fixes since. Nothing is polled or served."""
    global MODEL
    t0 = time.time(); MODEL = load_model(); n = preload(); save_state(next_file())
    print(f'state as of {STATE.get("last_fix_poll")} from {n} fixes of today, in {time.time() - t0:.0f} s', flush=True)

def listen(server):
    """Under systemd with deploy/stela-gtfs-rt.socket the listening socket belongs to systemd and outlives the process: requests
    that arrive during a restart wait for the new process instead of failing. Without it the server opens its own."""
    if os.environ.get('LISTEN_PID') == str(os.getpid()) and os.environ.get('LISTEN_FDS') == '1':
        server.socket.close(); server.socket = socket.socket(fileno=3); server.server_address = server.socket.getsockname()
    else: server.server_bind(); server.server_activate()

if __name__ == '__main__':
    if sys.argv[1:] == ['--warm']: warm(); sys.exit(0)
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    start()
    server = ThreadingHTTPServer(('127.0.0.1', port), H, bind_and_activate=False); listen(server)
    def stop(*_):
        STOP.set(); threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=eta_loop, daemon=True).start()
    print(f'serving on http://127.0.0.1:{port}', flush=True)
    server.serve_forever()
    save_state()
    print('state saved, stopped', flush=True)
