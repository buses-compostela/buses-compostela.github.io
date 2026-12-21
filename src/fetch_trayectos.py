#!/usr/bin/env python3
"""Cache the trayecto (route variant) descriptions of every active line: cache/trayectos.json. Guest token, 0.6 s between requests."""
import json, os, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
API = 'https://webapi005.timebus.es/api'; UA = 'gtfs-test-builder/0.1 (non-commercial test)'
def req(url, body=None, tok=None):
    h = {'User-Agent': UA, 'Content-Type': 'application/json'}
    if tok: h['Authorization'] = 'Bearer ' + tok
    return json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode() if body else None, h), timeout=30))
tok = req(API + '/v3/ventas/auth/invitado', {'codigoEmpresa': '0001', 'codigoTerminal': '0223'})['data']['token']
out = {}
for l in json.load(open(f'{HOME}/cache/lineas_activas.json'))['data']['lineas']:
    for t in req(f"{API}/Buskbus/TrayectosLinea?codigoEmpresa=0001&codigoLinea={l['codigo']}", tok=tok)['data']:
        out[t['codigo']] = {'line': l['codigo'], 'descripcion': t['descripcion'], 'idTrayecto': t['idTrayecto']}
    time.sleep(0.6)
json.dump(out, open(f'{HOME}/cache/trayectos.json', 'w'), ensure_ascii=False, indent=0)
print(len(out), 'trayectos')
