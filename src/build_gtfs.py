#!/usr/bin/env python3
"""Build a test GTFS zip for the Santiago de Compostela urban buses from cached Timebus data.

Inputs (cache/): lineas_activas.json, paradas_empresa.json, trayectos.json, horarios/<date>/<line>.json,
horaspaso/<date>/<line>_<service>.json, itinerario/ (shapes, via shapes.py).
Optional parts (gtfs_parts/): calendar/services.json (service patterns and calendar_dates),
transfers/transfers.txt, transfers/stops_extra.csv, fares/fare_*.txt.
Output: out/gtfs.zip

Defaults when gtfs_parts/calendar/services.json is absent (unverified outside the sampled week):
Mon-Fri is the 2027-01-11 timetable, Wed-Fri adds the services of 2027-01-13 that Monday lacks,
Saturday is 2027-01-16, Sunday is 2027-01-17, valid 2026-12-21 to 2027-03-31, no holidays.
Times: the API gives minutes. The first stop of a trip stays on the minute, later stops get +30 s (see refine()).
Test build, not an official feed.
"""
import csv, glob, io, json, math, os, shutil, sys, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shapes as SH
from datetime import date

from home import HOME as ROOT
C = f'{ROOT}/cache'
OUT = f'{ROOT}/out'
PARTS = f'{ROOT}/gtfs_parts'
DEFAULT_SERVICES = [  # id, sampled date, weekday flags Mon..Sun, base service whose trips are skipped, start, end
    dict(id='WEEKDAY', date='2027-01-11', flags=[1, 1, 1, 1, 1, 0, 0], base=None, start='20261221', end='20270331'),
    dict(id='WED_FRI_EXTRA', date='2027-01-13', flags=[0, 0, 1, 1, 1, 0, 0], base='WEEKDAY', start='20261221', end='20270331'),
    dict(id='SAT', date='2027-01-16', flags=[0, 0, 0, 0, 0, 1, 0], base=None, start='20261221', end='20270331'),
    dict(id='SUN', date='2027-01-17', flags=[0, 0, 0, 0, 0, 0, 1], base=None, start='20261221', end='20270331'),
]

def load(p): return json.load(open(p))

def hhmm_to_s(t, prev):
    h, m = map(int, t.split(':')[:2])
    s = h * 3600 + m * 60
    while prev is not None and s < prev: s += 86400
    return s

def fmt(s): return f'{int(s) // 3600:02d}:{int(s) % 3600 // 60:02d}:{int(s) % 60:02d}'

def refine(times, prog):
    """Seconds for each stop. The API gives minutes. The planner's second-resolution times for the same trips
    (1,073 stop times, 36 trips, 2026-12-21) lie about uniformly inside the minute (median +29 s over the raw minute),
    and a flat +30 s matched them as well as distance-based smoothing (mean error 26 s for both). So: the first stop
    stays on the minute and every later stop gets +30 s, kept non-decreasing. `prog` is unused."""
    out = [float(times[0])] + [float(t) + 30.0 for t in times[1:]]
    for k in range(1, len(out)): out[k] = max(out[k], out[k - 1])
    return [int(round(x)) for x in out]

def services_of(d):
    out = {}
    for f in sorted(glob.glob(f'{C}/horarios/{d}/*.json')):
        j = load(f)['data']
        for t in j['trayectos']:
            for s in t['modelosServicioDetalle']:
                out[(j['codigoLinea'], s['idModeloServicioDetalle'])] = t
    return out

def directions(tray_info):
    """direction_id per trayecto: 0 for the base trayecto (lowest code of the line) and trayectos that run the same way, 1 for the reverse."""
    def dist(a, b): return math.hypot((a[0] - b[0]) * 110540, (a[1] - b[1]) * 81000)
    by_line = {}
    for code, t in tray_info.items(): by_line.setdefault(t['line'], []).append(code)
    out = {}
    for line, codes in by_line.items():
        codes.sort(); base = codes[0]
        bp = SH.shape(base)[0]; bf, bl = bp[0], bp[-1]
        for c in codes:
            pts = SH.shape(c)
            if pts is None: continue
            f, l = pts[0][0], pts[0][-1]
            if dist(bf, bl) < 400: out[c] = 0; continue          # loop line
            same = min(dist(f, bf), dist(l, bl)); rev = min(dist(f, bl), dist(l, bf))
            out[c] = 0 if same <= rev else 1
    return out

def csvs(rows_, header):
    b = io.StringIO(); w = csv.writer(b, lineterminator='\n'); w.writerow(header); w.writerows(rows_); return b.getvalue()

def read_part(path):
    return open(path, encoding='utf-8').read() if os.path.exists(path) else None

def main():
    lines = load(f'{C}/lineas_activas.json')['data']['lineas']
    stops = load(f'{C}/paradas_empresa.json')['data']['paradas']
    stop_by = {s['codigo']: s for s in stops}
    tray_info = load(f'{C}/trayectos.json')
    dirs = directions(tray_info)
    svc_path = f'{PARTS}/calendar/services.json'
    cfg = load(svc_path) if os.path.exists(svc_path) else {'services': DEFAULT_SERVICES, 'calendar_dates': []}
    services = cfg['services']
    seen = {}      # service id -> set of (line, service id) it contains, for base-skipping
    rows = {'trips': [], 'stop_times': []}
    used_stops, skipped, missing_pass = set(), 0, 0
    sp_cache = {}
    for svc in services:
        sv = services_of(svc['date'])
        base = seen.get(svc['base'], set()) if svc.get('base') else set()
        mine = set()
        for (linea, sid), tray in sorted(sv.items()):
            if (linea, sid) in base: continue
            if svc.get('lines') and linea not in svc['lines']: continue
            if linea in svc.get('exclude_lines', []): continue
            p = f"{C}/horaspaso/{svc['date']}/{linea}_{sid}.json"
            if not os.path.exists(p): missing_pass += 1; continue
            hp = load(p).get('paradas') or []
            seq, prev, last = [], None, None
            for x in hp:
                if x['codigo'] not in stop_by or x['codigo'] == last: continue
                s = hhmm_to_s(x['hora'], prev); prev, last = s, x['codigo']; seq.append((x['codigo'], s))
            if len(seq) < 2: skipped += 1; continue
            code = tray['codigoTrayecto']
            key = (code, tuple(c for c, _ in seq))
            if key not in sp_cache: sp_cache[key] = SH.stop_progress(code, [(stop_by[c]['latitud'], stop_by[c]['longitud']) for c, _ in seq])
            prog = sp_cache[key]
            times = refine([s for _, s in seq], prog)
            trip_id = f"{linea}_{code}_{sid}_{svc['id']}"
            desc = tray_info.get(code, {}).get('descripcion', '')
            headsign = desc.split(' - ')[-1].strip() if desc else stop_by[seq[-1][0]]['nombreLargo']
            rows['trips'].append([linea, svc['id'], trip_id, headsign, dirs.get(code, ''), code])
            for i, ((sc, _), t, pg) in enumerate(zip(seq, times, prog), 1):
                rows['stop_times'].append([trip_id, fmt(t), fmt(t), sc, i, round(pg, 1)])
                used_stops.add(sc)
            mine.add((linea, sid))
        seen[svc['id']] = mine | base
    os.makedirs(OUT, exist_ok=True)
    extra = {}
    t = read_part(f'{PARTS}/transfers/stops_extra.csv')
    if t:
        for r in csv.DictReader(io.StringIO(t)): extra[r['stop_id']] = r
    z = zipfile.ZipFile(f'{OUT}/gtfs.zip', 'w', zipfile.ZIP_DEFLATED)
    z.writestr('agency.txt', csvs([['STELA', 'STELA Santiago de Compostela (UTE Urbanos de Santiago)', 'https://bus.stela.gal', 'Europe/Madrid', 'gl', '+34900100209', 'https://bus.stela.gal', 'bonobus@stela.gal']],
                                  ['agency_id', 'agency_name', 'agency_url', 'agency_timezone', 'agency_lang', 'agency_phone', 'agency_fare_url', 'agency_email']))
    z.writestr('routes.txt', csvs([[l['codigo'], 'STELA', l['codigoPanel'], l['nombre'], 3, l['colorFondo'].lstrip('#').upper(), l['colorTexto'].lstrip('#').upper()] for l in lines],
                                  ['route_id', 'agency_id', 'route_short_name', 'route_long_name', 'route_type', 'route_color', 'route_text_color']))
    has_wc = any(extra.get(s, {}).get('wheelchair_boarding') in ('1', '2') for s in used_stops)   # '0' means unknown: no column
    srows = []
    for s in sorted(stops, key=lambda s: s['codigo']):
        if s['codigo'] not in used_stops: continue
        r = [s['codigo'], s['codigo'], s['nombreLargo'], s['latitud'], s['longitud']]
        if has_wc: r.append(extra.get(s['codigo'], {}).get('wheelchair_boarding', ''))
        srows.append(r)
    z.writestr('stops.txt', csvs(srows, ['stop_id', 'stop_code', 'stop_name', 'stop_lat', 'stop_lon'] + (['wheelchair_boarding'] if has_wc else [])))
    z.writestr('calendar.txt', csvs([[s['id'], *s['flags'], s['start'], s['end']] for s in services],
                                    ['service_id', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday', 'start_date', 'end_date']))
    if cfg.get('calendar_dates'):
        z.writestr('calendar_dates.txt', csvs(cfg['calendar_dates'], ['service_id', 'date', 'exception_type']))
    z.writestr('trips.txt', csvs([[r[0], r[1], r[2], r[3], r[4], r[5]] for r in rows['trips']],
                                 ['route_id', 'service_id', 'trip_id', 'trip_headsign', 'direction_id', 'shape_id']))
    z.writestr('stop_times.txt', csvs(rows['stop_times'], ['trip_id', 'arrival_time', 'departure_time', 'stop_id', 'stop_sequence', 'shape_dist_traveled']))
    shape_rows = []
    for tray in sorted({r[5] for r in rows['trips']}):
        pts, cum = SH.shape(tray)
        shape_rows += [[tray, f'{la:.7f}', f'{lo:.7f}', i + 1, round(c, 1)] for i, ((la, lo), c) in enumerate(zip(pts, cum))]
    z.writestr('shapes.txt', csvs(shape_rows, ['shape_id', 'shape_pt_lat', 'shape_pt_lon', 'shape_pt_sequence', 'shape_dist_traveled']))
    start = min(s['start'] for s in services); end = max(s['end'] for s in services)
    z.writestr('feed_info.txt', csvs([['Unofficial test build', 'https://bus.stela.gal', 'gl', start, end, 'test-' + date.today().isoformat(), 'https://bus.stela.gal']],
                                     ['feed_publisher_name', 'feed_publisher_url', 'feed_lang', 'feed_start_date', 'feed_end_date', 'feed_version', 'feed_contact_url']))
    added = []
    for name, path in [('transfers.txt', f'{PARTS}/transfers/transfers.txt')] + [(n, f'{PARTS}/fares/{n}') for n in
                       ('fare_attributes.txt', 'fare_rules.txt', 'fare_products.txt', 'fare_media.txt', 'fare_leg_rules.txt', 'fare_transfer_rules.txt', 'networks.txt', 'route_networks.txt')]:
        t = read_part(path)
        if t and name == 'fare_rules.txt':   # L2 (airport) has its own fare, amount not published: leave it out of the ordinary fares
            fr = list(csv.reader(io.StringIO(t)))
            t = csvs([r for r in fr[1:] if r[1] != '000002'], fr[0])
        if t and name == 'fare_attributes.txt':   # single agency: say which one (validator recommends it)
            fr = list(csv.reader(io.StringIO(t)))
            t = csvs([r + ['STELA'] for r in fr[1:]], fr[0] + ['agency_id'])
        if t: z.writestr(name, t); added.append(name)
    z.close()
    print(f"routes {len(lines)}, stops {len(used_stops)}, trips {len(rows['trips'])}, stop_times {len(rows['stop_times'])}, skipped {skipped}, missing pass times {missing_pass}, optional files {added}")

if __name__ == '__main__':
    main()
