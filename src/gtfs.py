"""The published feed, out/gtfs.zip under STELA_HOME, loaded once: stops, calendar, trips, and stop times, for the realtime server and
the evaluation scripts. Route shapes and all geometry are in shapes.py.

STOPS {stop id: (lat, lon)}, CAL and CD (calendar.txt and calendar_dates.txt), TRIPS {trip id: row}, ST {trip id: [(stop id, seconds)]},
INDEX {(line, trayecto): [trip ids]}. A trip id is <line>_<trayecto>_<service id of the API>."""
import bisect, csv, io, os, sys, zipfile
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME as ROOT   # holds out/ and rec/
import shapes as SH

ZIP = f'{ROOT}/out/gtfs.zip'
TZ = ZoneInfo('Europe/Madrid')
DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']

def load():
    z = zipfile.ZipFile(ZIP)
    rd = lambda n: list(csv.DictReader(io.TextIOWrapper(z.open(n), encoding='utf-8')))
    stops = {r['stop_id']: (float(r['stop_lat']), float(r['stop_lon'])) for r in rd('stops.txt')}
    cal = {r['service_id']: r for r in rd('calendar.txt')}
    cd = {(r['service_id'], r['date']): r['exception_type'] for r in rd('calendar_dates.txt')} if 'calendar_dates.txt' in z.namelist() else {}
    trips = {r['trip_id']: r for r in rd('trips.txt')}
    st = {}
    for r in rd('stop_times.txt'):
        h, m, s = map(int, r['arrival_time'].split(':'))
        st.setdefault(r['trip_id'], []).append((r['stop_id'], h * 3600 + m * 60 + s))
    index = {}
    for tid, t in trips.items(): index.setdefault((t['route_id'], tid.split('_')[1]), []).append(tid)
    return stops, cal, cd, trips, st, index

STOPS, CAL, CD, TRIPS, ST, INDEX = load()

def active(service, d):
    """Does the service run on the date of d?"""
    e = CD.get((service, d.strftime('%Y%m%d')))
    if e == '1': return True
    if e == '2': return False
    c = CAL.get(service)   # services defined only by calendar_dates have no calendar row
    return bool(c) and c['start_date'] <= d.strftime('%Y%m%d') <= c['end_date'] and c[DAYS[d.weekday()]] == '1'

_sp, _tp = {}, {}
def trip_prog(tid):
    """(stop progress along the trayecto shape in m, scheduled seconds) for a trip."""
    v = _tp.get(tid)
    if v is None:
        seq = ST[tid]; tray = tid.split('_')[1]
        key = (tray, tuple(st for st, _ in seq))
        if key not in _sp: _sp[key] = SH.stop_progress(tray, [STOPS[st] for st, _ in seq])
        v = _tp[tid] = (_sp[key], [t for _, t in seq])
    return v

def sched_at(tid, prog):
    """(scheduled seconds at a progress, total length m): linear in progress between stops."""
    P, T = trip_prog(tid)
    i = bisect.bisect_right(P, prog) - 1
    if i < 0: return T[0], P[-1]
    if i >= len(P) - 1: return T[-1], P[-1]
    span = P[i + 1] - P[i]
    return (T[i] if span <= 0 else T[i] + (prog - P[i]) / span * (T[i + 1] - T[i])), P[-1]
