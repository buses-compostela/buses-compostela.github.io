#!/usr/bin/env python3
"""Cache Buskbus/ItinerarioServicioDetalle (route geometry) for the first and last service of every trayecto.
Output: cache/itinerario/<date>_<trayecto>_<service>.json. Resumable. App guest token, 0.3 s between requests."""
import json, glob, os, time, urllib.request
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
BASE = f'{HOME}/cache'; API = 'https://webapi005.timebus.es/api'
UA = 'gtfs-test-builder/0.1 (non-commercial test)'
def req(url, body=None, tok=None):
    h = {'User-Agent': UA, 'Content-Type': 'application/json'}
    if tok: h['Authorization'] = 'Bearer ' + tok
    return json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode() if body else None, h), timeout=40))
tok = req(API + '/v3/ventas/auth/invitado', {'codigoEmpresa': '0001', 'codigoTerminal': '0223'})['data']['token']
todo = {}
for d in sorted({v['date'] for v in json.load(open(f'{HOME}/gtfs_parts/calendar/services.json'))['services']}):
    for f in sorted(glob.glob(f'{BASE}/horarios/{d}/*.json')):
        for t in json.load(open(f))['data']['trayectos']:
            ids = [s['idModeloServicioDetalle'] for s in t['modelosServicioDetalle']]
            for sid in {ids[0], ids[-1]} if ids else []:
                todo.setdefault((t['codigoTrayecto'], sid), d)
print(len(todo), 'requests', flush=True)
os.makedirs(f'{BASE}/itinerario', exist_ok=True)
cached = {os.path.basename(f).split('_')[1] for f in glob.glob(f'{BASE}/itinerario/*.json')}   # geometry is the same for every service of a trayecto
for (tray, sid), d in sorted(todo.items()):
    p = f'{BASE}/itinerario/{d}_{tray}_{sid}.json'
    if os.path.exists(p) or tray in cached: continue
    try:
        r = req(f'{API}/Buskbus/ItinerarioServicioDetalle?codigoEmpresa=0001&IdModeloServicioDetalle={sid}&fecha={d}', tok=tok)
        json.dump(r, open(p, 'w'))
    except Exception as e: print('failed', tray, sid, e, flush=True)
    time.sleep(0.3)
print('done', flush=True)
