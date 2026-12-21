#!/usr/bin/env python3
"""Cache stop-by-stop pass times for every service in the cached timetables.
Source: Buskbus/ItinerarioServicioDetalle (app guest token), which accepts any date and returned the same stop times as the website's
horas-paso (10,562 of 10,562 stop visits compared). The website route only accepts dates up to 90 days ahead. Resumable, 0.6 s between requests.
Dates and services come from gtfs_parts/calendar/services.json."""
import json, glob, os, time, urllib.request, urllib.error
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
API = 'https://webapi005.timebus.es/api'; UA = 'gtfs-test-builder/0.1 (non-commercial test)'
def call(url, body=None, tok=None):
    h = {'User-Agent': UA, 'Content-Type': 'application/json'}
    if tok: h['Authorization'] = 'Bearer ' + tok
    return json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode() if body else None, h), timeout=40))
tok = call(API + '/v3/ventas/auth/invitado', {'codigoEmpresa': '0001', 'codigoTerminal': '0223'})['data']['token']
done = 0
for date, linea, sid in todo:
    p = f'{BASE}/horaspaso/{date}/{linea}_{sid}.json'
    if os.path.exists(p): continue
    os.makedirs(os.path.dirname(p), exist_ok=True)
    for attempt in range(4):
        try:
            pts = call(f'{API}/Buskbus/ItinerarioServicioDetalle?codigoEmpresa=0001&IdModeloServicioDetalle={sid}&fecha={date}', tok=tok)['data']
            stops = [{'codigo': x['codigoParada'], 'nombre': x.get('nombreParada', ''), 'hora': x['horaPaso']} for x in pts if x.get('codigoParada') and x.get('horaPaso')]
            json.dump({'linea': linea, 'fecha': date, 'servicio': sid, 'paradas': stops}, open(p, 'w')); break
        except urllib.error.HTTPError as e:
            time.sleep(60 if e.code == 429 else 3 * (attempt + 1))
        except Exception:
            time.sleep(3 * (attempt + 1))
    else:
        print('failed', date, linea, sid, flush=True)
    done += 1
    if done % 100 == 0: print(done, flush=True)
    time.sleep(0.6)
print('done', flush=True)
