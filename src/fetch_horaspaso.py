#!/usr/bin/env python3
"""Cache stop-by-stop pass times for every service in the cached timetables.
Source: bus.stela.gal/wp-json/timebus/v1/horas-paso (public, no auth). Resumable, 0.3 s between requests.
Dates and services come from gtfs_parts/calendar/services.json."""
import json, glob, os, time, urllib.request, urllib.parse
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
BASE = f'{HOME}/cache'
def services(date):
    out = {}
    for f in sorted(glob.glob(f'{BASE}/horarios/{date}/*.json')):
        d = json.load(open(f))['data']
        for t in d['trayectos']:
            for s in t['modelosServicioDetalle']:
                out[(d['codigoLinea'], s['idModeloServicioDetalle'])] = (t['codigoTrayecto'], s['horaInicio'])
    return out
# same selection as build_gtfs.py: each service of gtfs_parts/calendar/services.json, minus its base service, filtered by line
cfg = json.load(open(f'{HOME}/gtfs_parts/calendar/services.json'))['services']
sets, todo = {}, []
for svc in cfg:
    base = sets.get(svc.get('base'), set()); mine = set()
    for (line, sid) in services(svc['date']):
        if (line, sid) in base or (svc.get('lines') and line not in svc['lines']) or line in svc.get('exclude_lines', []): continue
        todo.append((svc['date'], line, sid)); mine.add((line, sid))
    sets[svc['id']] = mine | base
print(len(todo), 'requests', flush=True)
done = 0
for date, linea, sid in todo:
    p = f'{BASE}/horaspaso/{date}/{linea}_{sid}.json'
    if os.path.exists(p): continue
    os.makedirs(os.path.dirname(p), exist_ok=True)
    q = urllib.parse.urlencode({'linea': linea, 'fecha': date, 'servicio': sid})
    for attempt in range(3):
        try:
            req = urllib.request.Request(f'https://bus.stela.gal/wp-json/timebus/v1/horas-paso?{q}', headers={'User-Agent': 'gtfs-test-builder/0.1 (non-commercial test)'})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            json.loads(data); open(p, 'wb').write(data); break
        except Exception as e:
            time.sleep(2 * (attempt + 1))
    else:
        print('failed', date, linea, sid, flush=True)
    done += 1
    if done % 100 == 0: print(done, flush=True)
    time.sleep(0.3)
print('done', flush=True)
