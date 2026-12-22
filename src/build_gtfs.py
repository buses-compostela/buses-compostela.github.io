#!/usr/bin/env python3
"""Build out/gtfs.zip from data/ (see store.py) and gtfs_parts/ (fares, holidays).

Usage: build_gtfs.py [--start YYYY-MM-DD] [--out PATH]
The feed runs from --start (default: yesterday in Madrid, so trips past midnight stay visible, or the first stored day if later)
to the last day the API serves.
Calendar: services.py. Times: the API gives minutes; the first stop of a trip stays on the minute, later stops get +30 s (refine()).
Transfers: transfers(). Fares: every fare of gtfs_parts/fares/fare_attributes.txt on every route but line 2 (airport), whose fare
is not published. Unofficial feed.
"""
import argparse, csv, io, math, os, sys, zipfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shapes as SH, services as SV, store
from home import HOME as ROOT

PARTS = f'{ROOT}/gtfs_parts'
NO_FARE = {'000002'}      # line 2 (airport): own fare, amount not published
TRANSFER_M = 150          # see transfers()

def hhmm_to_s(t, prev):
    h, m = map(int, t.split(':')[:2])
    s = h * 3600 + m * 60
    while prev is not None and s < prev: s += 86400
    return s

def fmt(s): return f'{int(s) // 3600:02d}:{int(s) % 3600 // 60:02d}:{int(s) % 60:02d}'

def refine(times):
    """Seconds for each stop. The API gives minutes. The planner's second-resolution times for the same trips
    (1,073 stop times, 36 trips, 2026-12-21) lie about uniformly inside the minute (median +29 s over the raw minute),
    and a flat +30 s matched them as well as distance-based smoothing (mean error 26 s for both). So: the first stop
    stays on the minute and every later stop gets +30 s, kept non-decreasing."""
    out = [float(times[0])] + [float(t) + 30.0 for t in times[1:]]
    for k in range(1, len(out)): out[k] = max(out[k], out[k - 1])
    return [int(round(x)) for x in out]

def directions(tray_info):
    """direction_id per trayecto: 0 for the base trayecto (lowest code of the line) and trayectos that run the same way, 1 for the reverse."""
    def dist(a, b): return math.hypot((a[0] - b[0]) * 110540, (a[1] - b[1]) * 81000)
    by_line = {}
    for code, t in tray_info.items():
        if SH.shape(code): by_line.setdefault(t['line'], []).append(code)
    out = {}
    for line, codes in by_line.items():
        codes.sort(); bp = SH.shape(codes[0])[0]; bf, bl = bp[0], bp[-1]
        for c in codes:
            pts = SH.shape(c)[0]; f, l = pts[0], pts[-1]
            if dist(bf, bl) < 400: out[c] = 0; continue          # loop line
            same = min(dist(f, bf), dist(l, bl)); rev = min(dist(f, bl), dist(l, bf))
            out[c] = 0 if same <= rev else 1
    return out

def transfers(stops, trips, stop_times):
    """Row a -> b (transfer_type 0) when b is within TRANSFER_M meters (straight line) and serves a route that a does not serve,
    unless a and b are consecutive stops of a route they share. min_transfer_time: the distance at 1.0 m/s rounded up to 30 s,
    at least 60 s. 150 m is a judgment call: the planner's own transfers were 19 to 93 m, and beyond 150 m pairs cross to other streets."""
    route = {t[2]: t[0] for t in trips}
    serves, consec, prev = {}, set(), None
    for tid, _, _, s, _, _ in stop_times:
        r = route[tid]; serves.setdefault(s, set()).add(r)
        if prev and prev[0] == tid: consec |= {(prev[1], s, r), (s, prev[1], r)}
        prev = (tid, s)
    kx, ky = 111320 * math.cos(math.radians(42.88)), 110540
    P = {s: ((float(stops[s][2]) + 8.54) * kx, (float(stops[s][1]) - 42.88) * ky) for s in serves}
    rows = []
    for a in sorted(P):
        for b in sorted(P):
            if a == b or not serves[b] - serves[a]: continue
            d = math.hypot(P[a][0] - P[b][0], P[a][1] - P[b][1])
            if d > TRANSFER_M or any((a, b, r) in consec for r in serves[a] & serves[b]): continue
            rows.append([a, b, 0, max(60, math.ceil(d / 30) * 30)])
    return rows

def csvs(rows_, header):
    b = io.StringIO(); w = csv.writer(b, lineterminator='\n'); w.writerow(header); w.writerows(rows_); return b.getvalue()

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--start'); ap.add_argument('--out', default=f'{ROOT}/out/gtfs.zip')
    a = ap.parse_args()
    sigs = store.sigs()
    start = a.start or max((datetime.now(ZoneInfo('Europe/Madrid')).date() - timedelta(1)).isoformat(), min(min(m) for m in sigs.values()))
    lines = store.read('lines.json'); stops = store.read('stops.json'); tray_info = store.read('trayectos.json')
    services, trip_service = SV.generate(sigs, start, '9999-12-31', SV.holidays())
    dirs = directions(tray_info)
    trips, stop_times, used = [], [], set()
    skipped = 0
    for l in sorted(sigs):
        pts = store.passtimes(l); seen = set()
        for s in sorted(set(sigs[l].values()) - {'none'}):
            for sid, tray, _ in store.services_of(store.timetable(l, s)):
                if (l, sid) in seen or (l, sid) not in trip_service: continue
                seen.add((l, sid))
                seq, prev, last = [], None, None
                for code, hora in pts.get(sid, []):
                    if code not in stops or code == last: continue
                    t = hhmm_to_s(hora, prev); prev, last = t, code; seq.append((code, t))
                if len(seq) < 2 or not SH.shape(tray): skipped += 1; continue
                prog = SH.stop_progress(tray, [(stops[c][1], stops[c][2]) for c, _ in seq])
                desc = tray_info.get(tray, {}).get('descripcion', '')
                tid = f'{l}_{tray}_{sid}'   # stable across rebuilds: the service name changes as dates pass
                trips.append([l, trip_service[(l, sid)], tid, desc.split(' - ')[-1].strip() if desc else stops[seq[-1][0]][0], dirs.get(tray, ''), tray])
                for i, ((c, _), t, p) in enumerate(zip(seq, refine([t for _, t in seq]), prog), 1):
                    stop_times.append([tid, fmt(t), fmt(t), c, i, round(p, 1)]); used.add(c)
    trips.sort(key=lambda r: r[2])
    used_services = {t[1] for t in trips}
    services = [s for s in services if s['id'] in used_services]
    routes = [l for l in lines if any(t[0] == l['codigo'] for t in trips)]
    end = max(s['end'] for s in services)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    z = zipfile.ZipFile(a.out, 'w', zipfile.ZIP_DEFLATED)
    def put(name, text): z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), text, zipfile.ZIP_DEFLATED)   # fixed time: same input, same bytes
    put('agency.txt', csvs([['STELA', 'STELA Santiago de Compostela (UTE Urbanos de Santiago)', 'https://bus.stela.gal', 'Europe/Madrid', 'gl', '+34900100209', 'https://bus.stela.gal', 'bonobus@stela.gal']],
                           ['agency_id', 'agency_name', 'agency_url', 'agency_timezone', 'agency_lang', 'agency_phone', 'agency_fare_url', 'agency_email']))
    put('routes.txt', csvs([[l['codigo'], 'STELA', l['codigoPanel'], l['nombre'], 3, l['colorFondo'].lstrip('#').upper(), l['colorTexto'].lstrip('#').upper()] for l in routes],
                           ['route_id', 'agency_id', 'route_short_name', 'route_long_name', 'route_type', 'route_color', 'route_text_color']))
    put('stops.txt', csvs([[c, c, *stops[c]] for c in sorted(used)], ['stop_id', 'stop_code', 'stop_name', 'stop_lat', 'stop_lon']))
    put('calendar.txt', csvs([[s['id'], *s['flags'], s['start'], s['end']] for s in services if any(s['flags'])],
                             ['service_id', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday', 'start_date', 'end_date']))
    cd = sorted([s['id'], d, 1] for s in services for d in s['add']) + sorted([s['id'], d, 2] for s in services for d in s['remove'])
    if cd: put('calendar_dates.txt', csvs(sorted(cd, key=lambda r: (r[0], r[1])), ['service_id', 'date', 'exception_type']))
    put('trips.txt', csvs(trips, ['route_id', 'service_id', 'trip_id', 'trip_headsign', 'direction_id', 'shape_id']))
    put('stop_times.txt', csvs(stop_times, ['trip_id', 'arrival_time', 'departure_time', 'stop_id', 'stop_sequence', 'shape_dist_traveled']))
    shape_rows = []
    for tray in sorted({t[5] for t in trips}):
        pts, cum = SH.shape(tray)
        shape_rows += [[tray, f'{la:.7f}', f'{lo:.7f}', i + 1, round(c, 1)] for i, ((la, lo), c) in enumerate(zip(pts, cum))]
    put('shapes.txt', csvs(shape_rows, ['shape_id', 'shape_pt_lat', 'shape_pt_lon', 'shape_pt_sequence', 'shape_dist_traveled']))
    put('transfers.txt', csvs(transfers(stops, trips, stop_times), ['from_stop_id', 'to_stop_id', 'transfer_type', 'min_transfer_time']))
    fares = list(csv.reader(open(f'{PARTS}/fares/fare_attributes.txt', encoding='utf-8')))
    put('fare_attributes.txt', csvs([r + ['STELA'] for r in fares[1:]], fares[0] + ['agency_id']))
    put('fare_rules.txt', csvs([[f[0], l['codigo']] for f in fares[1:] for l in routes if l['codigo'] not in NO_FARE], ['fare_id', 'route_id']))
    put('feed_info.txt', csvs([['Unofficial build (buses-compostela.github.io)', 'https://buses-compostela.github.io', 'gl', start.replace('-', ''), end, start, 'https://github.com/buses-compostela/buses-compostela.github.io']],
                              ['feed_publisher_name', 'feed_publisher_url', 'feed_lang', 'feed_start_date', 'feed_end_date', 'feed_version', 'feed_contact_url']))
    z.close()
    print(f'{a.out}: {start} to {end}, routes {len(routes)}, stops {len(used)}, trips {len(trips)}, stop_times {len(stop_times)}, '
          f'services {len(services)}, calendar_dates {len(cd)}, skipped {skipped}, corrected shapes {SH.OVERRIDES["applied"] or "none"}'
          + (f', STALE corrections ignored (API shape changed): {SH.OVERRIDES["stale"]}' if SH.OVERRIDES['stale'] else ''))

if __name__ == '__main__':
    main()
